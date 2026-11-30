import asyncio
import hashlib
import hmac
import json
import secrets
import time
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import netclient
from .store import utcnow
from .workers import complete_in_thread

EVENTS = {"collector.error": "collector", "coverage.gap": "collector", "connection.restored": "collector",
          "observation.started": "collector", "media.failed": "media", "media.recovered": "media",
          "media.missing_after_restart": "media",
          "chat_export.completed": "export", "export.completed": "export",
          "message.new": "changes", "message.edited": "changes", "message.deleted": "changes",
          "message.missing_on_recheck": "changes", "message.recovered": "changes"}
MAX_PENDING = 1000
MAX_DEFERRED = 100
MAX_ATTEMPTS = 8
MAX_FAILED = 10000
FAILED_DAYS = 30
FINAL = ("exhausted", "rejected")
JOBS = """
CREATE TABLE IF NOT EXISTS webhook_jobs(
  destination TEXT NOT NULL, event_id TEXT NOT NULL, kind TEXT NOT NULL, event_seq INTEGER, event_hash TEXT,
  payload TEXT, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, round INTEGER NOT NULL DEFAULT 0,
  replays INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, first_attempt_at TEXT, last_attempt_at TEXT,
  next_attempt REAL NOT NULL DEFAULT 0, last_error TEXT, final_at TEXT, final_epoch REAL,
  PRIMARY KEY(destination, event_id));
CREATE INDEX IF NOT EXISTS webhook_due ON webhook_jobs(status, next_attempt);
CREATE INDEX IF NOT EXISTS webhook_final ON webhook_jobs(status, final_epoch);
"""
FAILURE_FIELDS = ("event_id", "destination", "kind", "event_seq", "event_hash", "status", "attempts", "replays",
                  "created_at", "first_attempt_at", "last_attempt_at", "final_at", "last_error")


class HookSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(max_length=2048)
    events: list[Literal["collector", "media", "export", "changes"]] = Field(default_factory=lambda: ["collector", "media", "export"], min_length=1, max_length=4)
    chats: list[int] = Field(default_factory=list, max_length=1000)
    include_text: bool = False

    @model_validator(mode="after")
    def valid(self):
        parsed = urlsplit(self.url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query
                or parsed.fragment or any(ord(c) < 33 or ord(c) > 126 for c in self.url)):
            raise ValueError("Use an HTTPS webhook URL without credentials, query or fragment.")
        if "changes" in self.events and not self.chats:
            raise ValueError("Choose the chats whose changes may be sent.")
        self.events, self.chats = sorted(set(self.events)), sorted(set(self.chats))
        return self


def lock(store):
    if not hasattr(store, "webhook_lock"):
        store.webhook_lock = asyncio.Lock()
    return store.webhook_lock


def state(store):
    return store.get_setting("webhook_delivery", {"cursor": (store.stats()["head"] or {}).get("seq", 0),
                                                 "pending": [], "history": [], "last_error": None})


def public(entry):
    return {k: v for k, v in entry.items() if k != "secret"}


def prepare(store):
    """Creates the delivery table once per open journal and moves jobs that older versions kept in the settings row
    into it. A journal-based job keeps only its record reference; its body is rebuilt from the journal when sent."""
    if getattr(store, "webhook_jobs_ready", False):
        return
    with store.transaction():
        for statement in JOBS.split(";"):
            if statement.strip():
                store.db.execute(statement)
        data = state(store)
        if data.get("pending"):
            for job in data["pending"]:
                add_job(store.db, job["destination"], job["payload"], attempts=job.get("attempts", 0),
                        next_attempt=job.get("next_attempt", 0), created_at=job.get("created_at"))
            data["pending"] = []
            store.set_setting("webhook_delivery", data)
    store.webhook_jobs_ready = True


def add_job(db, destination, payload, attempts=0, next_attempt=0, created_at=None):
    """Queues one delivery; a journal event is stored by sequence and hash instead of a copy of its body."""
    source = payload.get("source") or {}
    journal = not payload.get("synthetic") and type(source.get("event_seq")) is int and isinstance(source.get("hash"), str)
    db.execute("INSERT OR IGNORE INTO webhook_jobs(destination,event_id,kind,event_seq,event_hash,payload,status,"
               "attempts,round,created_at,next_attempt) VALUES(?,?,?,?,?,?,'pending',?,?,?,?)",
               (destination, payload["event_id"], payload["type"], source.get("event_seq") if journal else None,
                source.get("hash") if journal else None, None if journal else json.dumps(payload, ensure_ascii=False),
                attempts, attempts, created_at or utcnow(), next_attempt))


def pending_count(db):
    return db.execute("SELECT count(*) FROM webhook_jobs WHERE status='pending'").fetchone()[0]


def sanitized(error):
    return "".join(char for char in str(error) if char.isprintable())[:300] if error else error


def body_of(db, row, hooks, workspace):
    """The payload of a queued delivery: stored for deliveries without a journal record, otherwise rebuilt from the
    record, which keeps its event ID."""
    if row["payload"] is not None:
        return json.loads(row["payload"])
    found = db.execute("SELECT * FROM events WHERE seq=?", (row["event_seq"],)).fetchone()
    if not found or found["hash"] != row["event_hash"]:
        return None
    event = dict(found)
    event["payload"] = json.loads(event["payload"])
    return envelope(event, workspace, hooks[row["destination"]])


def lost_completions(data):
    count = data.get("lost_completions", 0)
    return (str(count) + " export completion notice(s) were never queued because the delivery queue was full."
            if count else None)


def completion_jobs(hooks, workspace, completion):
    jobs = []
    for hook in hooks:
        event = {"event_id": hashlib.sha256((workspace + ":" + hook["id"] + ":export.completed:"
                                             + completion["id"]).encode()).hexdigest(),
                 "kind": "export.completed", "observed_at": completion["observed_at"], "payload": {}}
        jobs.append(queued(hook, envelope(event, workspace, hook)))
    return jobs


def release_deferred(data, hooks, workspace, db):
    targets = [hook for hook in hooks if "export" in hook["events"]]
    while data.get("deferred") and pending_count(db) + len(targets) <= MAX_PENDING:
        for job in completion_jobs(targets, workspace, data["deferred"].pop(0)):
            add_job(db, job["destination"], job["payload"])


def create(store, vault, body):
    prepare(store)
    entries = vault.read("webhooks").get("entries", [])
    if len(entries) >= 10:
        raise ValueError("At most ten webhook destinations are supported per workspace.")
    item = {**body.model_dump(), "id": secrets.token_hex(16), "secret": secrets.token_urlsafe(32),
            "start_seq": (store.stats()["head"] or {}).get("seq", 0), "created_at": utcnow()}
    entries.append(item)
    vault.save("webhooks", {"entries": entries})
    store.set_setting("webhook_delivery", state(store))
    return {"connection": public(item), "secret": item["secret"]}


async def check_destination(url, network):
    host = urlsplit(url).hostname
    if netclient.private_allowed():
        return
    if address := netclient.literal(host):
        netclient.refuse_internal(host, [address])
        return
    if network.kind == "none" or network.telegram_only:
        return
    try:
        if network.kind == "direct":
            addresses = await asyncio.wait_for(netclient.resolve(host, 443), 10)
        else:
            addresses = await netclient.public_proxy_addresses(host, network, 10)
    except netclient.InternalDestination:
        raise
    except Exception:
        return
    netclient.refuse_internal(host, addresses)


def envelope(event, workspace, hook):
    kind = event["kind"]
    payload = {"schema": "tgwitness.webhook/1", "event_id": event.get("event_id") or hashlib.sha256(
        (workspace + ":" + hook["id"] + ":" + str(event["seq"]) + ":" + event["hash"]).encode()).hexdigest(),
        "timestamp": event["observed_at"], "workspace": workspace, "type": kind, "synthetic": False,
        "source": {"chat_id": event.get("chat_id"), "message_id": event.get("message_id"),
                   "event_seq": event.get("seq"), "hash": event.get("hash")}, "counts": {"events": 1}}
    if kind == "message.deleted":
        payload["deletion_notice"] = True
    if kind == "message.missing_on_recheck":
        payload["missing_on_recheck"] = True
    if hook["include_text"] and EVENTS.get(kind) == "changes" and isinstance(event["payload"].get("text"), str):
        payload["text"] = event["payload"]["text"][:1000]
        payload["text_truncated"] = len(event["payload"]["text"]) > 1000
    return payload


def queued(hook, payload):
    return {"destination": hook["id"], "event_id": payload["event_id"], "payload": payload,
            "attempts": 0, "next_attempt": 0, "created_at": utcnow()}


def signature(secret, body, timestamp):
    digest = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()
    return "t=" + str(timestamp) + ",v1=" + digest


async def send(hook, payload, network):
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    async with asyncio.timeout(12):
        await netclient.request("POST", hook["url"], network, headers={"Content-Type": "application/json",
            "X-TgWitness-Signature": signature(hook["secret"], body, int(time.time())),
            "X-TgWitness-Event-ID": payload["event_id"]}, body=body, timeout=10, limit=4096)


def note_error(store, error):
    data = state(store)
    data["last_error"] = error
    store.set_setting("webhook_delivery", data)


def expire(db, data):
    """Retention of failed deliveries: older than FAILED_DAYS or beyond MAX_FAILED are removed and counted."""
    expired = db.execute("DELETE FROM webhook_jobs WHERE status IN ('exhausted','rejected') AND final_epoch<?",
                         (time.time() - FAILED_DAYS * 86400,)).rowcount
    over = db.execute("SELECT count(*) FROM webhook_jobs WHERE status IN ('exhausted','rejected')").fetchone()[0] - MAX_FAILED
    if over > 0:
        expired += db.execute("DELETE FROM webhook_jobs WHERE rowid IN (SELECT rowid FROM webhook_jobs WHERE status IN "
                              "('exhausted','rejected') ORDER BY final_epoch LIMIT ?)", (over,)).rowcount
    if expired:
        data["expired_failures"] = data.get("expired_failures", 0) + expired


def due_jobs(store, vault, workspace):
    """Queue new journal events for each destination and pick the jobs due now. Runs in a worker thread."""
    prepare(store)
    hooks = vault.read("webhooks").get("entries", [])
    with store.transaction():
        db, data = store.db, state(store)
        if not hooks:
            data["cursor"] = (store.stats()["head"] or {}).get("seq", 0)
            data["deferred"] = []
            db.execute("DELETE FROM webhook_jobs WHERE status='pending'")
            store.set_setting("webhook_delivery", data)
            return []
        expire(db, data)
        release_deferred(data, hooks, workspace, db)
        for event in store.events_after(data["cursor"], 200):
            targets = [hook for hook in hooks if event["seq"] > hook["start_seq"]
                       and EVENTS.get(event["kind"]) in hook["events"]
                       and (EVENTS[event["kind"]] != "changes" or event["chat_id"] in hook["chats"])]
            if pending_count(db) + len(targets) > MAX_PENDING:
                data["last_error"] = "Delivery queue is full; journal scanning will resume after delivery."
                break
            for hook in targets:
                add_job(db, hook["id"], envelope(event, workspace, hook))
            data["cursor"] = event["seq"]
        destinations = {h["id"]: h for h in hooks}
        due, now = [], time.time()
        rows = [dict(row) for row in db.execute("SELECT * FROM webhook_jobs WHERE status='pending' AND next_attempt<=? "
                                                "ORDER BY next_attempt, created_at LIMIT 5", (now,))]
        for row in rows:
            if row["destination"] not in destinations:
                db.execute("DELETE FROM webhook_jobs WHERE destination=? AND event_id=?", (row["destination"], row["event_id"]))
                continue
            payload = body_of(db, row, destinations, workspace)
            stamp = utcnow()
            if payload is None:
                db.execute("UPDATE webhook_jobs SET status='exhausted', last_error=?, final_at=?, final_epoch=? "
                           "WHERE destination=? AND event_id=?", ("The journal record of this event is missing.", stamp,
                                                                  now, row["destination"], row["event_id"]))
                continue
            # The attempt is counted before sending, so a crash mid-delivery still backs off.
            row.update(attempts=row["attempts"] + 1, round=row["round"] + 1)
            db.execute("UPDATE webhook_jobs SET attempts=?, round=?, first_attempt_at=COALESCE(first_attempt_at,?), "
                       "last_attempt_at=?, next_attempt=? WHERE destination=? AND event_id=?",
                       (row["attempts"], row["round"], stamp, stamp, now + min(3600, 15 * 2 ** (row["round"] - 1)),
                        row["destination"], row["event_id"]))
            due.append((destinations[row["destination"]], {"destination": row["destination"], "event_id": row["event_id"],
                                                            "attempts": row["attempts"], "round": row["round"],
                                                            "payload": payload}))
        store.set_setting("webhook_delivery", data)
    return due


def record_results(store, results):
    prepare(store)
    with store.transaction():
        data, now = state(store), time.time()
        for job, error, rejected in results:
            error = sanitized(error)
            final = error is None or rejected or job.get("round", job["attempts"]) >= MAX_ATTEMPTS
            status = "delivered" if error is None else "rejected" if rejected else "exhausted" if final else "retrying"
            data["history"].append({"destination": job["destination"], "event_id": job["event_id"],
                "timestamp": utcnow(), "attempt": job["attempts"], "status": status, "error": error})
            data["last_error"] = error or lost_completions(data)
            key = (job["destination"], job["event_id"])
            if error is None:
                store.db.execute("DELETE FROM webhook_jobs WHERE destination=? AND event_id=?", key)
            elif final:
                store.db.execute("UPDATE webhook_jobs SET status=?, last_error=?, final_at=?, final_epoch=? "
                                 "WHERE destination=? AND event_id=?", (status, error, utcnow(), now, *key))
            else:
                store.db.execute("UPDATE webhook_jobs SET last_error=? WHERE destination=? AND event_id=?", (error, *key))
        data["history"] = data["history"][-100:]
        store.set_setting("webhook_delivery", data)


def chosen_failures(db, event_ids, destination):
    where, args = ["status IN ('exhausted','rejected')"], []
    if event_ids is not None:
        where.append("event_id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(list(event_ids)))
    if destination:
        where.append("destination=?")
        args.append(destination)
    return " AND ".join(where), args


def retry_failures(store, event_ids=None, destination=None):
    """Queues failed deliveries again with their event IDs, so receivers can deduplicate. Only as many as the queue
    has room for are queued; the rest stay listed."""
    prepare(store)
    with store.transaction():
        where, args = chosen_failures(store.db, event_ids, destination)
        room = max(0, MAX_PENDING - pending_count(store.db))
        rows = store.db.execute("SELECT destination,event_id FROM webhook_jobs WHERE " + where
                                + " ORDER BY final_epoch", args).fetchall()
        chosen = rows[:room]
        store.db.executemany("UPDATE webhook_jobs SET status='pending', round=0, next_attempt=0, replays=replays+1, "
                             "final_at=NULL, final_epoch=NULL WHERE destination=? AND event_id=?",
                             [tuple(row) for row in chosen])
    return {"queued": len(chosen), "left": len(rows) - len(chosen)}


def discard_failures(store, event_ids=None, destination=None):
    prepare(store)
    with store.transaction():
        where, args = chosen_failures(store.db, event_ids, destination)
        removed = store.db.execute("DELETE FROM webhook_jobs WHERE " + where, args).rowcount
        data = state(store)
        data["discarded_failures"] = data.get("discarded_failures", 0) + removed
        store.set_setting("webhook_delivery", data)
    return {"discarded": removed}


def failures(store, destination=None, limit=50, before=None):
    """Failed deliveries, newest first, without payloads: what was meant for whom, how often it was tried and why it
    failed."""
    prepare(store)
    with store.reading() as db:
        where, args = chosen_failures(db, None, destination)
        if before is not None:
            where += " AND final_epoch<?"
            args.append(before)
        rows = db.execute("SELECT " + ",".join(FAILURE_FIELDS) + ",final_epoch FROM webhook_jobs WHERE " + where
                          + " ORDER BY final_epoch DESC LIMIT ?", (*args, limit + 1)).fetchall()
        counts = dict(db.execute("SELECT destination, count(*) FROM webhook_jobs WHERE status IN ('exhausted','rejected') "
                                 "GROUP BY destination").fetchall())
    items = [dict(zip((*FAILURE_FIELDS, "final_epoch"), row)) for row in rows[:limit]]
    return {"items": [{k: v for k, v in item.items() if k != "final_epoch"} for item in items],
            "next_before": items[-1]["final_epoch"] if len(rows) > limit else None,
            "counts": counts, "total": sum(counts.values()), "retention_days": FAILED_DAYS, "limit": MAX_FAILED}


def overview(store):
    prepare(store)
    data = state(store)
    with store.reading() as db:
        pending = pending_count(db)
        failed = db.execute("SELECT count(*) FROM webhook_jobs WHERE status IN ('exhausted','rejected')").fetchone()[0]
    return {"pending": pending + len(data.get("deferred", [])), "failed": failed, "history": data["history"],
            "last_error": data["last_error"] or lost_completions(data),
            "expired_failures": data.get("expired_failures", 0), "retention_days": FAILED_DAYS}


def forget_destination(store, hook_id):
    prepare(store)
    with store.transaction():
        store.db.execute("DELETE FROM webhook_jobs WHERE destination=?", (hook_id,))


async def pump(store, vault, network, workspace):
    # Journal reads and writes run in a worker thread: waiting for the journal lock on the event loop would stop the
    # collector and the panel.
    async with lock(store):
        due = await complete_in_thread(due_jobs, store, vault, workspace)
    # Deliveries run outside the lock: a slow receiver must not block editing or removing destinations.
    results = []
    for hook, job in due:
        error, rejected = None, False
        try:
            await send(hook, job["payload"], network)
        except Exception as exc:
            error = str(exc)[:300] if isinstance(exc, netclient.RouteError) else type(exc).__name__
            rejected = isinstance(exc, netclient.InternalDestination)
            if isinstance(exc, netclient.HTTPError):
                error = "HTTP " + str(exc.status)
        results.append((job, error, rejected))
    if not results:
        return
    async with lock(store):
        await complete_in_thread(record_results, store, results)


def queue_test(store, hook, workspace):
    prepare(store)
    with store.transaction():
        if pending_count(store.db) >= MAX_PENDING:
            raise ValueError("The webhook queue is full.")
        payload = {"schema": "tgwitness.webhook/1", "event_id": secrets.token_hex(32), "timestamp": utcnow(),
                   "workspace": workspace, "type": "test", "synthetic": True, "counts": {"events": 0}}
        add_job(store.db, hook["id"], payload)
    return {"queued": True, "event_id": payload["event_id"], "synthetic": True}


async def enqueue_test(store, vault, workspace, ident):
    async with lock(store):
        hook = next((h for h in vault.read("webhooks").get("entries", []) if h["id"] == ident), None)
        if not hook:
            raise ValueError("Webhook destination not found.")
        return await complete_in_thread(queue_test, store, hook, workspace)


def queue_completion(store, hooks, workspace, export_id):
    prepare(store)
    with store.transaction():
        data = state(store)
        completion = {"id": export_id or secrets.token_hex(16), "observed_at": utcnow()}
        data.setdefault("deferred", [])
        if not data["deferred"] and pending_count(store.db) + len(hooks) <= MAX_PENDING:
            for job in completion_jobs(hooks, workspace, completion):
                add_job(store.db, job["destination"], job["payload"])
        elif len(data["deferred"]) < MAX_DEFERRED:
            data["deferred"].append(completion)
            data["last_error"] = "The delivery queue is full; export completion will be sent when it drains."
        else:
            data["lost_completions"] = data.get("lost_completions", 0) + 1
            data["last_error"] = lost_completions(data)
        store.set_setting("webhook_delivery", data)


async def export_completed(store, vault, workspace, export_id=None):
    async with lock(store):
        hooks = [h for h in vault.read("webhooks").get("entries", []) if "export" in h["events"]]
        if hooks:
            await complete_in_thread(queue_completion, store, hooks, workspace, export_id)
