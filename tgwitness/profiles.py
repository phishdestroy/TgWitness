import asyncio
from collections import Counter
from contextlib import ExitStack, contextmanager
import contextvars
import hashlib
import logging
import re
import shutil
import sqlite3
import threading
import time
import uuid

from starlette.responses import JSONResponse

from . import health
from .account_import import session_key
from .export_history import confirmed, saved_evidence


OPEN_AT_ONCE = 6
COPY_UNCONFIRMED = ("Confirm that you keep a copy of the signed evidence archive outside this workspace before "
                    "deleting it.")
UNREADABLE = ("This workspace could not start, so its journal cannot be exported here. Preserve its data directory: "
              "deleting it would lose records that are not in a signed evidence ZIP.")
GROUP_SECTIONS = {
    "parameters": ("parameters",),
    "reports": ("report_options",),
    "capture": ("capture", "monitoring"),
    "recheck": ("recheck_minutes", "recheck_other_minutes"),
    "route": ("route_policy",),
}


LOG = logging.getLogger(__name__)
STATES = ("creating", "ready", "quiescing", "awaiting_export", "deleting", "deletion_failed")
REMOVING = ("deleting", "deletion_failed")
QUIESCING = "This workspace is being prepared for deletion and accepts no new operations. Try again if deletion is cancelled."
HELD = contextvars.ContextVar("workspace_leases", default=None)


class JournalNotExported(ValueError):
    pass


class WorkspaceClosing(ValueError):
    pass


class Leases:
    def __init__(self):
        self.lock, self.active, self.refusal = threading.Lock(), {}, None

    def take(self, kind):
        with self.lock:
            if self.refusal:
                raise WorkspaceClosing(self.refusal)
            token = object()
            self.active[token] = kind
            return token

    def give(self, token):
        with self.lock:
            self.active.pop(token, None)

    def check(self):
        with self.lock:
            if self.refusal:
                raise WorkspaceClosing(self.refusal)

    @contextmanager
    def held(self, kind):
        token = self.take(kind)
        try:
            yield
        finally:
            self.give(token)

    def kinds(self):
        with self.lock:
            return Counter(kind for kind in self.active.values() if kind != "stream")

    def refuse(self, reason):
        with self.lock:
            self.refusal = reason

    def admit(self):
        with self.lock:
            self.refusal = None


def hold(state, kind):
    leases = getattr(state, "leases", None)
    if leases is None:
        return
    bag = HELD.get()
    if bag is None:
        leases.check()
    elif not any(item is leases for item, _ in bag):
        bag.append((leases, leases.take(kind)))


class LeaseScope:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        bag = []
        mark = HELD.set(bag)
        try:
            await self.app(scope, receive, send)
        finally:
            HELD.reset(mark)
            for leases, token in bag:
                leases.give(token)


class Profiles:

    MAX_PROFILES = None
    QUIESCE_SECONDS = 30

    def __init__(self, app, root, factory):
        self.app, self.root, self.factory = app, root, factory
        label = app.state.store.get_setting("profile_label", "Main workspace")
        self.entries = {"default": {"id": "default", "label": label, "app": app, "cm": None, "state": "ready"}}
        self.opening = {}
        self.session_reservations = {}
        self.account_reservations = {}
        self.lock = asyncio.Lock()
        app.state.collector.account_guard = self.check_account
        app.state.group_link = lambda: self.inheritance("default")
        app.state.workspace_registry = self
        app.state.collector.profiling.registry = self

    def inheritance(self, profile_id):
        from .group_settings import member_view
        return member_view(self, profile_id)

    def holder(self, account_id=None, key=None, collector=None):
        for entry in self.entries.values():
            other = entry["app"]
            if not other or other.state.collector is collector:
                continue
            account = other.state.store.get_setting("account", {}) or {}
            if account_id is not None and account.get("id") == account_id:
                return entry
            pending = other.state.vault.read("independent_login")
            if pending and (account_id is not None and pending.get("account_id") == account_id
                            or key and (pending.get("donor") == hashlib.sha256(key).hexdigest()
                                        or session_key(pending.get("session")) == key)):
                return entry
            if key:
                try:
                    held = session_key(other.state.vault.read("credentials").get("session"))
                except Exception:
                    held = None
                if held == key:
                    return entry
        return None

    def check_account(self, account_id, collector, key=None):
        if self.holder(account_id, key, collector):
            raise ValueError("This Telegram account already belongs to another profile. Use its existing workspace.")
        if key:
            return self.reserve_session(key, collector)
        if account_id is not None:
            return self.reserve_account(account_id, collector)

    @staticmethod
    def _reserve(reservations, identity, owner):
        existing = reservations.get(identity)
        if existing is not None:
            if existing["owner"] is owner:
                return lambda: None
            raise ValueError("This Telegram account is being imported right now.")
        lease = {"owner": owner}
        reservations[identity] = lease

        def release():
            if reservations.get(identity) is lease:
                del reservations[identity]
        return release

    def reserve_session(self, key, owner):
        if not key:
            raise ValueError("These files hold no login session. Add the .session or TData of the account.")
        if self.holder(key=key, collector=owner):
            raise ValueError("This Telegram account already belongs to another profile. Use its existing workspace.")
        return self._reserve(self.session_reservations, key, owner)

    def reserve_account(self, account_id, owner):
        if self.holder(account_id=account_id, collector=owner):
            raise ValueError("This Telegram account already belongs to another profile. Use its existing workspace.")
        return self._reserve(self.account_reservations, account_id, owner)

    def transfer_session(self, key, owner, collector, account_id=None):
        lease = self.session_reservations.get(key)
        if lease is None or lease["owner"] is not owner:
            raise ValueError("The account import no longer holds its session reservation.")
        account = self.account_reservations.get(account_id) if account_id is not None else None
        if account_id is not None and (account is None or account["owner"] is not owner):
            raise ValueError("The account import no longer holds its session reservation.")
        lease["owner"] = collector
        if account is not None:
            account["owner"] = collector

    async def open(self):
        stored = list(self.app.state.store.get_setting("profiles", []))
        before, slots = list(self.entries), asyncio.Semaphore(OPEN_AT_ONCE)

        async def opened(entry):
            async with slots:
                await self.open_entry(entry)
        try:
            await asyncio.gather(*(opened(entry) for entry in stored))
        except BaseException:
            await self.close()
            raise
        order = [*before, *(entry["id"] for entry in stored)]
        self.entries = {key: self.entries[key] for key in [*order, *(k for k in self.entries if k not in order)]
                        if key in self.entries}
        for entry in list(self.entries.values()):
            if entry.get("state") == "creating":
                await self.finish_creation(entry)
            elif entry.get("state") == "quiescing":
                self.mark(entry, "ready")
            elif entry.get("state") == "deleting":
                try:
                    await self.remove(entry)
                except ValueError:
                    pass
        from .group_settings import migrate
        migrate(self)

    @staticmethod
    def state_of(entry):
        state = entry.get("state")
        return state if state in STATES else "deleting" if entry.get("deleting") else "ready"

    def mark(self, entry, state, **extra):
        store = self.app.state.store
        with store.transaction():
            items = store.get_setting("profiles", [])
            for item in items:
                if item["id"] == entry["id"]:
                    item["state"] = state
                    if state in REMOVING:
                        item["deleting"] = True
                    else:
                        item.pop("deleting", None)
            store.set_setting("profiles", items)
            for kind, payload in extra.items():
                store.append(kind, payload)
        entry["state"] = state
        if state in REMOVING:
            entry["deleting"] = True
        else:
            entry.pop("deleting", None)

    async def open_entry(self, entry):
        if not re.fullmatch(r"[a-f0-9]{32}", entry["id"]):
            raise ValueError("Invalid stored profile ID")
        state = self.state_of(entry)
        if state in REMOVING:
            self.entries[entry["id"]] = {**entry, "state": state, "deleting": True, "app": None, "cm": None,
                                         "error_type": "DeletionPending", "leases": Leases()}
            return False
        child = self.factory(self.root / "profiles" / entry["id"],
                             token_override=self.app.state.vault.token, allow_profiles=False,
                             account_guard=self.check_account)
        cm = child.router.lifespan_context(child)
        self.opening[entry["id"]] = entry["label"]
        try:
            await cm.__aenter__()
        except Exception as exc:
            self.entries[entry["id"]] = {**entry, "state": state, "app": None, "cm": None,
                                         "error_type": type(exc).__name__, "leases": Leases()}
            self.app.state.store.append("profile.unavailable", {
                "profile_id": entry["id"], "error_type": type(exc).__name__})
            return False
        finally:
            self.opening.pop(entry["id"], None)
        child.state.leases = Leases()
        self.entries[entry["id"]] = {**entry, "state": state, "app": child, "cm": cm, "leases": child.state.leases}
        child.state.group_link = lambda: self.inheritance(entry["id"])
        child.state.workspace_registry = self
        child.state.collector.profiling.registry = self
        return True

    async def finish_creation(self, entry):
        if entry.get("app") is not None:
            self.mark(entry, "ready", **{"profile.created": {k: v for k, v in entry.items()
                                                              if k in ("id", "group")}})
            return True
        cm = entry.get("cm")
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:
                LOG.exception("A workspace that did not finish starting could not be closed")
        directory = self.root / "profiles" / entry["id"]
        try:
            if directory.is_dir() and directory.resolve() == directory:
                shutil.rmtree(directory)
        except OSError:
            LOG.exception("The files of a workspace that did not finish starting could not be removed")
        store = self.app.state.store
        with store.transaction():
            store.set_setting("profiles", [e for e in store.get_setting("profiles", []) if e["id"] != entry["id"]])
            store.append("profile.creation_failed", {"profile_id": entry["id"],
                                                     "error_type": entry.get("error_type") or "Interrupted"})
        self.entries.pop(entry["id"], None)
        return False

    async def create(self, label, group=None):
        async with self.lock:
            if self.MAX_PROFILES is not None and len(self.entries) >= self.MAX_PROFILES:
                raise ValueError("This installation allows up to " + str(self.MAX_PROFILES) + " account workspaces.")
            if group is not None:
                self._group(group)
            entry = {"id": uuid.uuid4().hex, "label": label, **({"group": group} if group else {}), "state": "creating"}
            with self.app.state.store.transaction():
                items = self.app.state.store.get_setting("profiles", [])
                self.app.state.store.set_setting("profiles", [*items, entry])
            try:
                await self.open_entry(entry)
            except BaseException:
                self.entries.setdefault(entry["id"], {**entry, "app": None, "cm": None})
                await self.finish_creation(self.entries[entry["id"]])
                raise
            opened = self.entries[entry["id"]]
            if not await self.finish_creation(opened):
                raise ValueError("The new workspace could not start (" + str(opened.get("error_type")) + "). Nothing was kept.")
            entry = {k: v for k, v in entry.items() if k != "state"}
            if group is not None:
                from .group_settings import adopt_all
                await adopt_all(self, entry["id"], self._group(group))
            return entry

    async def rename(self, profile_id, label):
        async with self.lock:
            entry = self.entries.get(profile_id)
            if not entry:
                raise ValueError("Unknown account profile.")
            entry["label"] = label
            with self.app.state.store.transaction():
                if profile_id == "default":
                    self.app.state.store.set_setting("profile_label", label)
                else:
                    items = self.app.state.store.get_setting("profiles", [])
                    for item in items:
                        if item["id"] == profile_id:
                            item["label"] = label
                    self.app.state.store.set_setting("profiles", items)
                self.app.state.store.append("profile.renamed", {"profile_id": profile_id})
            return {"id": profile_id, "label": label}

    def deletion_blocked(self, profile_id):
        entry = self.entries.get(profile_id)
        if profile_id == "default" or not entry or entry.get("deleting"):
            return None
        if entry.get("app") is not None:
            store = entry["app"].state.store
            with store.reading() as db:
                return saved_evidence(db)["blocked"]
        journal = self.root / "profiles" / profile_id / "journal.sqlite3"
        if not journal.is_file():
            return None
        try:
            db = sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)
            try:
                return UNREADABLE if saved_evidence(db)["blocked"] else None
            finally:
                db.close()
        except (sqlite3.Error, ValueError, KeyError, TypeError):
            return UNREADABLE

    def kept_copy(self, profile_id):
        entry = self.entries.get(profile_id)
        if profile_id == "default" or not entry:
            return None
        if entry.get("app") is not None:
            store = entry["app"].state.store
            with store.reading() as db:
                verdict = saved_evidence(db, store.root / "prepared-exports")
            return verdict if verdict["needed"] else None
        journal = self.root / "profiles" / profile_id / "journal.sqlite3"
        if not journal.is_file():
            return None
        try:
            db = sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)
            try:
                verdict = saved_evidence(db, journal.parent / "prepared-exports")
                return verdict if verdict["needed"] else None
            finally:
                db.close()
        except (sqlite3.Error, ValueError, KeyError, TypeError):
            return None

    def unfinished(self, entry):
        child = entry.get("app")
        if child is None:
            return []
        state, tasks = child.state, Counter(entry["leases"].kinds())
        multi = getattr(self.app.state, "multi_export", None)
        for name, busy in (("download", bool(getattr(state, "account_downloads", None))),
                           ("chat export", bool(state.collector.export_claim)),
                           ("account export", bool(getattr(state, "account_export", None)) and state.account_export.busy()),
                           ("disclosure packaging", bool(getattr(state, "disclosures", None)) and state.disclosures.busy()),
                           ("multi-account export", bool(multi and multi.uses(entry["id"])))):
            if busy:
                tasks[name] += 1
        return [{"kind": kind, "count": count} for kind, count in sorted(tasks.items())]

    async def delete(self, profile_id, require_export=True, kept_copy=None):
        async with self.lock:
            if profile_id == "default":
                raise ValueError("The main account workspace cannot be deleted.")
            entry = self.entries.get(profile_id)
            if not entry:
                raise ValueError("Unknown account profile.")
            directory = self.root / "profiles" / profile_id
            if not re.fullmatch(r"[a-f0-9]{32}", profile_id) or directory.resolve() != directory:
                raise ValueError("Refusing to delete a workspace through a filesystem link. Inspect its data directory.")
            if self.state_of(entry) not in REMOVING:
                await self.quiesce(entry, require_export, kept_copy)
            await self.remove(entry)
            return {"id": profile_id, "deleted": True}

    async def quiesce(self, entry, require_export, kept_copy):
        profile_id, child = entry["id"], entry.get("app")
        progress = entry["progress"] = {"stage": "checking", "unfinished": [], "error": None}
        if require_export:
            reason = self.deletion_blocked(profile_id)
            copy = None if reason else self.kept_copy(profile_id)
            if reason or copy is not None and not confirmed(copy, kept_copy):
                progress.update(stage="refused", error=reason or COPY_UNCONFIRMED)
                raise JournalNotExported(reason or COPY_UNCONFIRMED)
        if child is None:
            self.mark(entry, "deleting", **{"profile.deletion_started": {"profile_id": profile_id}})
            return
        leases, deadline = entry["leases"], time.monotonic() + self.QUIESCE_SECONDS
        progress["stage"] = "quiescing"
        self.mark(entry, "quiescing")
        leases.refuse(QUIESCING)
        try:
            while pending := self.unfinished(entry):
                progress["unfinished"] = pending
                if time.monotonic() >= deadline:
                    names = ", ".join(item["kind"] + (" x" + str(item["count"]) if item["count"] > 1 else "")
                                      for item in pending)
                    raise ValueError("Deletion stopped: these tasks did not finish within " + str(self.QUIESCE_SECONDS)
                                     + " s: " + names + ". Nothing was deleted and the workspace works as before.")
                await asyncio.sleep(0.1)
            progress.update(stage="stopping", unfinished=[])
            async with asyncio.timeout(max(1.0, deadline - time.monotonic())):
                async with child.state.operation_lock:
                    await child.state.collector.pause()
            progress["stage"] = "final_check"
            store = child.state.store
            with store.reading() as db:
                verdict = saved_evidence(db, store.root / "prepared-exports")
                head = verdict["boundary"]["journal"]
                row = db.execute("SELECT hash FROM events WHERE seq=?", (head,)).fetchone()
            boundary = {"journal_seq": head, "journal_hash": row[0] if row else None,
                        "annotations_seq": verdict["boundary"]["annotations"]}
            progress.update(boundary=boundary, receipts=verdict["receipts"], missing=verdict["missing"])
            if require_export and verdict["needed"] and not (verdict["sufficient"] and confirmed(verdict, kept_copy)):
                leases.admit()
                self.mark(entry, "awaiting_export")
                text = (verdict["blocked"] or COPY_UNCONFIRMED) + " Observation is stopped, so the journal no longer grows."
                progress.update(stage="awaiting_export", error=text)
                raise JournalNotExported(text)
            self.mark(entry, "deleting", **{"profile.deletion_started": {
                "profile_id": profile_id, "boundary": boundary,
                **({"saved_copies": [item["sha256"] for item in verdict["receipts"]]} if verdict["needed"] else {})}})
        except BaseException as exc:
            if entry.get("state") == "quiescing":
                leases.admit()
                self.mark(entry, "ready")
                progress.update(stage="cancelled", error=str(exc) if isinstance(exc, ValueError) else
                                "Deletion stopped: " + type(exc).__name__ + ". Nothing was deleted.")
            if isinstance(exc, TimeoutError):
                raise ValueError("Deletion stopped: observation did not stop in time. Nothing was deleted.") from None
            raise

    async def remove(self, entry):
        profile_id, child, cm = entry["id"], entry.get("app"), entry.get("cm")
        progress = entry.setdefault("progress", {})
        progress.update(stage="deleting", error=None)
        directory = self.root / "profiles" / profile_id
        if not re.fullmatch(r"[a-f0-9]{32}", profile_id) or directory.resolve() != directory:
            raise ValueError("Refusing to delete a workspace through a filesystem link. Inspect its data directory.")
        if entry.get("leases"):
            entry["leases"].refuse("This workspace is being deleted.")
        if child:
            child.state.closing = True
        entry.update(app=None, error_type="DeletionPending")
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:
                LOG.exception("A deleted workspace did not close cleanly")
        entry.update(app=None, cm=None, error_type="DeletionPending")
        try:
            if directory.exists():
                shutil.rmtree(directory)
        except OSError as exc:
            self.mark(entry, "deletion_failed", **{"profile.deletion_failed": {
                "profile_id": profile_id, "error_type": type(exc).__name__}})
            text = ("Could not delete all workspace files. Close programs using them and retry deleting this account. "
                    "Its observation remains stopped.")
            progress.update(stage="deletion_failed", error=text)
            raise ValueError(text) from None
        with self.app.state.store.transaction():
            items = [e for e in self.app.state.store.get_setting("profiles", []) if e["id"] != profile_id]
            self.app.state.store.set_setting("profiles", items)
            self.app.state.store.append("profile.deleted", {"profile_id": profile_id})
        self.entries.pop(profile_id, None)
        progress["stage"] = "deleted"

    def groups(self):
        return self.app.state.store.get_setting("profile_groups", [])

    def group_of(self, profile_id):
        if profile_id == "default":
            return self.app.state.store.get_setting("profile_group", None)
        return self.entries.get(profile_id, {}).get("group")

    def members(self, group_id):
        return [pid for pid in self.entries if self.group_of(pid) == group_id]

    def _group(self, group_id):
        group = next((g for g in self.groups() if g["id"] == group_id), None)
        if group is None:
            raise ValueError("Unknown account group.")
        return group

    async def save_group(self, group_id, label, template=None, sections=None):
        async with self.lock:
            if not label.strip():
                raise ValueError("Enter a group label.")
            if sections is not None and set(sections) - set(GROUP_SECTIONS):
                raise ValueError("Unknown shared setting.")
            if template is not None and template not in self.entries:
                raise ValueError("Unknown account profile.")
            with self.app.state.store.transaction():
                groups = self.groups()
                if group_id is None:
                    group = {"id": uuid.uuid4().hex, "label": label, "template": template,
                             "sections": list(sections if sections is not None else ("parameters", "reports"))}
                    groups.append(group)
                    self.app.state.store.append("profile_group.created", {"group_id": group["id"]})
                else:
                    group = next((g for g in groups if g["id"] == group_id), None)
                    if group is None:
                        raise ValueError("Unknown account group.")
                    group.update(label=label, template=template)
                    if sections is not None:
                        group["sections"] = list(sections)
                    self.app.state.store.append("profile_group.changed", {"group_id": group_id})
                self.app.state.store.set_setting("profile_groups", groups)
            return group

    async def delete_group(self, group_id):
        async with self.lock:
            self._group(group_id)
            for profile_id in self.members(group_id):
                self._assign(profile_id, None)
            with self.app.state.store.transaction():
                self.app.state.store.set_setting("profile_groups", [g for g in self.groups() if g["id"] != group_id])
                self.app.state.store.append("profile_group.deleted", {"group_id": group_id})
            access = getattr(self.app.state, "access", None)
            if hasattr(access, "forget_group"):
                access.forget_group(group_id)
            return {"id": group_id, "deleted": True}

    def _assign(self, profile_id, group_id):
        store = self.app.state.store
        if profile_id == "default":
            store.set_setting("profile_group", group_id)
            return
        items = store.get_setting("profiles", [])
        for item in items:
            if item["id"] == profile_id:
                item["group"] = group_id
        store.set_setting("profiles", items)
        self.entries[profile_id]["group"] = group_id

    async def assign(self, profile_id, group_id):
        async with self.lock:
            if profile_id not in self.entries:
                raise ValueError("Unknown account profile.")
            if group_id is not None:
                self._group(group_id)
            with self.app.state.store.transaction():
                self._assign(profile_id, group_id)
                self.app.state.store.append("profile_group.assigned", {"profile_id": profile_id, "group_id": group_id})
            return {"id": profile_id, "group": group_id}

    async def apply_group(self, group_id):
        from .network import RoutePolicy
        async with self.lock:
            group = self._group(group_id)
            template = self.entries.get(group.get("template") or "")
            if not template or template.get("app") is None:
                raise ValueError("Choose a running template workspace for this group.")
            source = template["app"].state.store
            settings = {key: source.get_setting(key, None)
                        for section in group.get("sections", []) for key in GROUP_SECTIONS[section]}
            from .group_settings import read
            template_ip = read(template["app"], ["ip"])["ip"]
            results = []
            for profile_id in self.members(group_id):
                entry = self.entries[profile_id]
                if profile_id == template["id"]:
                    continue
                if entry.get("app") is None:
                    results.append({"id": profile_id, "label": entry["label"], "status": "unavailable"})
                    continue
                store, collector = entry["app"].state.store, entry["app"].state.collector
                applied, skipped = [], []
                for section in group.get("sections", []):
                    if section == "route":
                        if collector.running:
                            skipped.append(section)
                            continue
                        saved = settings["route_policy"]
                        try:
                            await collector.set_route_policy(RoutePolicy.model_validate(saved or {}), None, False)
                        except ValueError:
                            skipped.append(section)
                            continue
                        store.set_setting("ip_choice", template_ip)
                        applied.append(section)
                        continue
                    with store.transaction():
                        for key in GROUP_SECTIONS[section]:
                            value = settings[key]
                            if value is None:
                                store.db.execute("DELETE FROM settings WHERE key=?", (key,))
                            else:
                                store.set_setting(key, value)
                    applied.append(section)
                store.append("group.settings_applied", {"group_id": group_id, "group": group["label"],
                                                        "from_workspace": template["label"], "sections": applied,
                                                        "settings": {key: settings[key] for section in applied
                                                                     for key in GROUP_SECTIONS[section]},
                                                        "skipped_while_observing": skipped})
                results.append({"id": profile_id, "label": entry["label"], "status": "applied" if applied else "skipped",
                                "applied": applied, "skipped": skipped})
            from .group_settings import SECTION_KEYS, read, save_values
            current = read(template["app"], [k for section in group.get("sections", []) for k in SECTION_KEYS[section]])
            shared = {**group.get("values", {}),
                      **{k: v for k, v in current.items() if v is not None and not (k == "files" and v == "custom")}}
            with self.app.state.store.transaction():
                save_values(self, group_id, shared)
                self.app.state.store.append("profile_group.applied", {"group_id": group_id, "members": len(results),
                                                                     "shared": sorted(current)})
            return {"group": {**group, "values": shared}, "results": results}

    def summary(self):
        with ExitStack() as snapshots:
            result, pools = [], set()
            for profile in self.entries.values():
                app = profile["app"]
                pool = getattr(app.state.collector, "proxy_pool", None) if app else None
                if pool is not None and id(pool) not in pools:
                    snapshots.enter_context(pool.read_snapshot())
                    pools.add(id(pool))
                status = app.state.collector.status() if app else None
                sources = app.state.store.target_counts() if app else None
                result.append({
                    "id": profile["id"], "label": profile["label"], "group": self.group_of(profile["id"]),
                    "collector": status, "health": health.collector_of(app.state, status) if app else None,
                    "stats": app.state.store.stats() if app else None,
                    "sources_enabled": sources["enabled"] if sources else None,
                    "sources_total": sources["total"] if sources else None,
                    "error_type": profile.get("error_type"),
                    "deletion_blocked": self.deletion_blocked(profile["id"]),
                    "evidence_copy": self.kept_copy(profile["id"]),
                    "lifecycle": {"state": self.state_of(profile), **(profile.get("progress") or {}),
                                  **({"unfinished": self.unfinished(profile)}
                                     if profile.get("state") == "quiescing" else {})},
                })
            return result

    async def close(self):
        for profile_id, entry in list(self.entries.items()):
            if profile_id == "default":
                continue
            if entry.get("leases"):
                entry["leases"].refuse("The panel is shutting down.")
            cm = entry.get("cm")
            if cm is not None:
                try:
                    await cm.__aexit__(None, None, None)
                except Exception:
                    LOG.exception("A workspace did not close cleanly at shutdown")


class ProfileDispatch:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope["path"]
        root = scope.get("root_path", "")
        relative = path[len(root):] if path.startswith(root) else path
        profile_id = relative.lstrip("/").split("/", 1)[0]
        registry = getattr(self.app.state, "profiles", None)
        entry = registry.entries.get(profile_id) if registry else None
        if not entry or profile_id == "default":
            await JSONResponse({"detail": "Unknown account profile"}, status_code=404)(scope, receive, send)
            return
        if entry["app"] is None:
            detail = ("Workspace deletion is incomplete. Retry Delete from Accounts." if entry.get("deleting") else
                      "This profile could not start. Preserve its data directory for inspection.")
            await JSONResponse({"detail": detail},
                               status_code=503)(scope, receive, send)
            return
        child_scope = {**scope, "root_path": root + "/" + profile_id}
        rest = relative.lstrip("/").split("/", 1)[1] if "/" in relative.lstrip("/") else ""
        parts = rest.split("/")
        kind = "stream" if rest == "api/stream" else parts[1] if len(parts) > 1 and parts[0] == "api" else "request"
        try:
            token = entry["leases"].take(kind) if entry.get("leases") else None
        except WorkspaceClosing as exc:
            await JSONResponse({"detail": str(exc), "lifecycle": entry.get("state")}, status_code=503)(
                scope, receive, send)
            return
        try:
            await entry["app"](child_scope, receive, send)
        finally:
            if token is not None:
                entry["leases"].give(token)
