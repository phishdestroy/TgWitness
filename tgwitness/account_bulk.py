import asyncio
import json
import os
import secrets
import time
from pathlib import Path

from fastapi import HTTPException

from .access import Refused, check as access_check
from .collector import STORAGE_START_REFUSED, storage_failed

ACTIONS = ("start", "stop")
RULE = ("collect", None)
LIMITS = {"start": 180, "stop": 60}
AT_ONCE = 4
KEEP = 50
FILE = "account-bulk.json"


class Busy(Exception):
    pass


class AccountBulk:
    def __init__(self, app, root):
        self.app, self.path = app, Path(root) / FILE
        self.jobs, self.tasks, self.saved_at = {}, {}, 0.0
        self.load()

    def entries(self):
        registry = getattr(self.app.state, "profiles", None)
        return registry.entries if registry else {}

    def load(self):
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        now = time.time()
        for job in saved.get("jobs", []) if isinstance(saved, dict) else []:
            if not isinstance(job, dict) or not isinstance(job.get("id"), str) or not isinstance(job.get("items"), list):
                continue
            for item in job["items"]:
                if item.get("state") == "working":
                    item.update(state="failed", code="interrupted", message=None)
            if job.get("finished_at") is None:
                job.update(finished_at=now, interrupted=True)
            self.jobs[job["id"]] = job

    def save(self):
        self.saved_at = time.monotonic()
        data = json.dumps({"version": 1, "jobs": list(self.jobs.values())}, ensure_ascii=False, separators=(",", ":"))
        temporary = self.path.with_name(self.path.name + ".tmp")
        try:
            temporary.write_text(data, encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            temporary.unlink(missing_ok=True)

    def owned(self, principal, operation_id):
        job = self.jobs.get(operation_id)
        if job is None or job["owner"] != principal.owner:
            raise KeyError(operation_id)
        return job

    def public(self, job):
        items = [dict(item) for item in job["items"]]
        counts = {state: sum(item["state"] == state for item in items)
                  for state in ("pending", "working", "done", "skipped", "failed")}
        return {"id": job["id"], "action": job["action"], "created_at": job["created_at"],
                "updated_at": job["updated_at"], "finished_at": job["finished_at"],
                "running": job["id"] in self.tasks, "cancelled": job["cancelled"], "interrupted": job["interrupted"],
                "dismissed": job["dismissed"], "attempt": job["attempt"], "counts": counts, "items": items}

    def listing(self, principal):
        return [self.public(job) for job in reversed(self.jobs.values()) if job["owner"] == principal.owner]

    def get(self, principal, operation_id):
        return self.public(self.owned(principal, operation_id))

    def begin(self, principal, action, profiles):
        if action not in ACTIONS:
            raise ValueError("Unknown action.")
        entries, chosen = self.entries(), list(dict.fromkeys(profiles))
        if not chosen:
            raise ValueError("Choose at least one account workspace.")
        if any(profile not in entries for profile in chosen):
            raise ValueError("Unknown account workspace.")
        for profile in chosen:
            access_check(principal, profile, RULE, {})
        if any(self.jobs[key]["owner"] == principal.owner for key in self.tasks):
            raise Busy("Another bulk operation is still running. Wait for it to finish or cancel it.")
        now = time.time()
        job = {"id": secrets.token_hex(12), "action": action, "owner": principal.owner, "created_at": now,
               "updated_at": now, "finished_at": None, "cancelled": False, "interrupted": False, "dismissed": False,
               "attempt": 1, "items": [{"profile": p, "label": entries[p].get("label") or p, "state": "pending",
                                        "code": None, "message": None, "attempts": 0} for p in chosen]}
        for older in [key for key, value in self.jobs.items() if value["owner"] == principal.owner and key not in self.tasks]:
            self.jobs[older]["dismissed"] = True
        self.jobs[job["id"]] = job
        finished = [key for key in self.jobs if key not in self.tasks and key != job["id"]]
        for key in finished[:max(0, len(self.jobs) - KEEP)]:
            self.jobs.pop(key)
        self.launch(job, principal, list(job["items"]))
        return self.public(job)

    def retry(self, principal, operation_id):
        job = self.owned(principal, operation_id)
        if operation_id in self.tasks:
            raise Busy("This operation is still running.")
        if any(self.jobs[key]["owner"] == principal.owner for key in self.tasks):
            raise Busy("Another bulk operation is still running. Wait for it to finish or cancel it.")
        chosen = [item for item in job["items"] if item["state"] in ("failed", "pending")]
        if not chosen:
            raise ValueError("No failed or unfinished actions are left to retry.")
        for item in chosen:
            item.update(state="pending", code=None, message=None)
        job.update(finished_at=None, cancelled=False, interrupted=False, dismissed=False, attempt=job["attempt"] + 1,
                   updated_at=time.time())
        self.launch(job, principal, chosen)
        return self.public(job)

    def cancel(self, principal, operation_id):
        job = self.owned(principal, operation_id)
        if operation_id in self.tasks:
            job["cancelled"] = True
            for item in job["items"]:
                if item["state"] == "pending":
                    item.update(state="skipped", code="cancelled", message=None)
            job["updated_at"] = time.time()
            self.save()
        return self.public(job)

    def dismiss(self, principal, operation_id):
        job = self.owned(principal, operation_id)
        job["dismissed"] = True
        self.save()
        return self.public(job)

    def launch(self, job, principal, items):
        task = asyncio.create_task(self.run(job, principal, items))
        self.tasks[job["id"]] = task
        self.save()

        def forget(done, key=job["id"]):
            if self.tasks.get(key) is done:
                self.tasks.pop(key)

        task.add_done_callback(forget)

    async def run(self, job, principal, items):
        queue = list(items)

        async def worker():
            while queue:
                item = queue.pop(0)
                if item["state"] == "pending" and not job["cancelled"]:
                    await self.one(job, principal, item)

        try:
            await asyncio.gather(*(worker() for _ in range(max(1, min(AT_ONCE, len(queue))))))
        except asyncio.CancelledError:
            job["interrupted"] = True
            raise
        finally:
            job["finished_at"] = job["updated_at"] = time.time()
            self.tasks.pop(job["id"], None)
            self.save()

    async def one(self, job, principal, item):
        item.update(state="working", code=None, message=None, attempts=item.get("attempts", 0) + 1)
        job["updated_at"] = time.time()
        try:
            result = await self.act(principal, item["profile"], job["action"])
        except asyncio.CancelledError:
            item.update(state="failed", code="interrupted", message=None)
            raise
        except Exception as exc:
            result = {"state": "failed", "code": "error", "message": type(exc).__name__}
        item.update(result)
        job["updated_at"] = time.time()
        if time.monotonic() - self.saved_at >= 0.5:
            self.save()

    def signed_in(self, collector):
        return bool((collector.vault.read("credentials") or {}).get("session"))

    async def act(self, principal, profile_id, action):
        try:
            current = self.app.state.access.refresh(principal)
            access_check(current, profile_id, RULE, {})
        except Refused as exc:
            return {"state": "failed", "code": "refused", "message": str(exc)}
        entry = self.entries().get(profile_id) or {}
        workspace = entry.get("app")
        if workspace is None or entry.get("error_type"):
            return {"state": "failed", "code": "unavailable", "message": None}
        collector, ctx = workspace.state.collector, workspace.state.api_context
        if action == "start":
            if collector.running or collector.observation_starting:
                return {"state": "skipped", "code": "already_running", "message": None}
            if not self.signed_in(collector):
                return {"state": "skipped", "code": "no_session", "message": None}
            if collector.authorization_required:
                return {"state": "skipped", "code": "sign_in", "message": None}
            call = collector.start
        else:
            if not (collector.running or collector.observation_starting):
                return {"state": "skipped", "code": "not_running", "message": None}
            call = collector.pause
        try:
            await asyncio.wait_for(ctx.operation(call), LIMITS[action])
        except asyncio.TimeoutError:
            return {"state": "failed", "code": "timeout", "message": None}
        except HTTPException as exc:
            return {"state": "failed", "code": "refused" if exc.status_code == 403 else "error", "message": str(exc.detail)}
        except ValueError as exc:
            return {"state": "failed", "code": "error", "message": str(exc)}
        except Exception as exc:
            if storage_failed(exc):
                return {"state": "failed", "code": "error", "message": STORAGE_START_REFUSED}
            raise
        return {"state": "done", "code": "started" if action == "start" else "paused", "message": None}

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.save()
