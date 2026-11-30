"""One view of the long-running work of the panel: account, chat and multi-account exports, history acquisition,
history forwarding, media downloads, AI analysis and journal verification.

Every subsystem keeps its own scheduler, state and controls; this module only reads them into one contract and names
the controls each one really supports, as calls to its existing routes; an action path is relative to the API of the
operation's workspace. Resume is offered only where the subsystem
continues from saved state; restart only where it starts over."""
import contextlib
import secrets
import time
from datetime import datetime, timezone

ACTIVE = ("running", "waiting", "preparing", "packaging", "pausing", "cancelling", "queued")


def operation(kind, native, workspace, *, title, status, phase=None, scope=None, started_at=None, done=None,
              total=None, unit=None, processed_bytes=None, retry=None, recoverable=False, actions=(), result=None,
              error=None):
    fraction = round(done / total, 4) if isinstance(done, int) and isinstance(total, int) and total > 0 else None
    return {"id": kind + ":" + workspace + ":" + str(native), "type": kind, "native_id": native, "workspace": workspace,
            "title": title, "scope": scope or {}, "status": status, "phase": phase or status,
            "active": status in ACTIVE, "started_at": started_at,
            "progress": {"done": done, "total": total, "unit": unit, "fraction": fraction},
            "processed_bytes": processed_bytes, "retry": retry, "recoverable": recoverable,
            "actions": [{"name": action[0], "method": action[1], "path": action[2],
                         **({"body": action[3]} if len(action) > 3 else {})} for action in actions],
            "result": result, "error": error}


def wait_retry(until):
    return {"state": "waiting", "until": datetime.fromtimestamp(until, timezone.utc).isoformat()} \
        if isinstance(until, (int, float)) and until > time.time() else None


def account_exports(app, workspace):
    found = []
    for job in app.state.account_export.list_jobs()[:20]:
        phase, path = job.get("phase", "unknown"), "account-export/" + str(job.get("id"))
        status = "waiting" if phase == "waiting" else "done" if phase in ("done", "partial") else phase
        if job.get("terminal") and phase != "failed" and not job.get("active"):
            status = "done"
        counts, discovery = job.get("counts") or {}, job.get("discovery") or {}
        actions = []
        if job.get("active") and phase in ("preparing", "running", "waiting", "packaging"):
            actions.append(("pause", "POST", path + "/pause"))
        if not job.get("active") and phase == "paused":
            actions += [("resume", "POST", path + "/resume"), ("finish", "POST", path + "/finish")]
        if not job.get("active"):
            actions.append(("remove", "DELETE", path))
        found.append(operation(
            "account_export", job.get("id"), workspace, title="Account export", status=status, phase=job.get("stage") or phase,
            started_at=job.get("created_at"),
            done=counts.get("messages_exported") if phase != "preparing" else discovery.get("done"),
            total=None if phase != "preparing" else discovery.get("total"),
            unit="messages" if phase != "preparing" else discovery.get("stage") or "chats",
            processed_bytes=counts.get("bytes_saved"), retry=wait_retry(job.get("wait_until")), recoverable=True,
            actions=actions, error=job.get("error"),
            result={"download": path + "/download"} if job.get("ready") else None))
    return found


def chat_export(app, workspace):
    state = app.state.collector.export_public()
    if not state:
        return []
    path = "chat-export/" + state["id"]
    running = state.get("phase") == "running"
    return [operation(
        "chat_export", state["id"], workspace, title="Chat export", status=state.get("phase", "unknown"),
        phase=state.get("stage") or state.get("phase"), scope={"chat_id": state.get("chat_id"), "title": state.get("title")},
        started_at=state.get("started_at"), done=state.get("captured"), total=state.get("total"), unit="messages",
        recoverable=False, actions=[("cancel", "POST", path + "/cancel")] if running else [],
        error=state.get("error"), result={"download": path + "/download"} if state.get("ready") else None)]


def history(app, workspace):
    state = app.state.collector.history.status()
    if state.get("phase") in (None, "none"):
        return []
    phase, path = state["phase"], "history/"
    actions = []
    if phase == "running":
        actions += [("pause", "POST", path + "pause"), ("cancel", "POST", path + "cancel")]
    elif phase == "paused":
        actions += [("resume", "POST", path + "resume"), ("cancel", "POST", path + "cancel")]
    done_sources = sum(count for name, count in (state.get("sources_by_phase") or {}).items()
                       if name in ("done", "skipped", "failed", "complete"))
    return [operation(
        "history", state.get("id"), workspace, title="History acquisition", status=phase, phase=phase,
        started_at=state.get("created_at"), done=done_sources, total=state.get("sources_total"), unit="chats",
        retry=wait_retry(state.get("wait_until")), recoverable=True, actions=actions,
        error=state.get("reason") if phase == "paused" and state.get("reason") not in (None, "operator") else None,
        result={"report": path + "report"} if phase in ("completed", "cancelled") else None)]


def forwarding(app, workspace):
    job = (app.state.history_forward.status() or {}).get("job") if hasattr(app.state, "history_forward") else None
    if not job:
        return []
    state, path = job.get("state", "unknown"), "history-forward/" + str(job.get("id")) + "/"
    actions = []
    if state in ("running", "waiting"):
        actions += [("pause", "POST", path + "pause"), ("cancel", "POST", path + "cancel")]
    elif state == "paused":
        actions += [("resume", "POST", path + "resume"), ("cancel", "POST", path + "cancel")]
    created = job.get("created_at")
    return [operation("history_forward", job.get("id"), workspace, title="History forwarding", status=state,
                      started_at=datetime.fromtimestamp(created, timezone.utc).isoformat()
                      if isinstance(created, (int, float)) else created, done=job.get("forwarded"), total=job.get("total"),
                      unit="messages", retry=wait_retry(job.get("wait_until")), recoverable=True, actions=actions,
                      error=job.get("error"))]


def media(app, workspace):
    with app.state.store.reading() as db:
        counts = dict(db.execute("SELECT state, count(*) FROM media_jobs WHERE state IN ('queued','retry','running') "
                                 "GROUP BY state").fetchall())
        due = db.execute("SELECT min(next_attempt) FROM media_jobs WHERE state='retry'").fetchone()[0]
        head = db.execute("SELECT max(seq) FROM events").fetchone()[0] or 0
    pending = sum(counts.values())
    if not pending:
        return []
    return [operation("media_downloads", "queue", workspace, title="Media downloads",
                      status="running" if counts.get("running") else "queued", done=None, total=pending, unit="files",
                      retry=wait_retry(due) if counts.get("retry") else None, recoverable=True,
                      actions=[("cancel", "POST", "media/queue/clear", {"through_seq": head})])]


def multi_exports(app, visible):
    service = getattr(app.state, "multi_export", None)
    if service is None:
        return []
    found = []
    for job in service.list_jobs()[:20]:
        if not visible(job["id"]):
            continue
        phase, path = job.get("phase", "unknown"), "multi-export/" + job["id"]
        actions = []
        if phase in ("preparing", "running", "packaging", "waiting"):
            actions += [("pause", "POST", path + "/pause"), ("cancel", "POST", path + "/cancel")]
        elif phase == "paused":
            actions += [("resume", "POST", path + "/resume"), ("cancel", "POST", path + "/cancel")]
        found.append(operation("multi_export", job["id"], "default", title="Export with several accounts",
                               status=phase, scope={"chat_id": job.get("chat_id"), "title": job.get("title")},
                               started_at=job.get("started_at"), done=job.get("ranges_done"),
                               total=job.get("ranges_total"), unit="ranges", recoverable=True, actions=actions,
                               error=job.get("error"),
                               result={"download": path + "/download"} if job.get("ready") else None))
    return found


def transient(app, workspace):
    return [dict(item) for item in getattr(app.state, "running_operations", {}).values()]


@contextlib.contextmanager
def running(state, kind, workspace, title, scope=None):
    """Lists work that lives only as long as its request, such as an AI answer or a journal check, on the workspace's
    app state. It cannot be paused, resumed or recovered after a restart."""
    if not hasattr(state, "running_operations"):
        state.running_operations = {}
    key = secrets.token_hex(8)
    state.running_operations[key] = operation(kind, key, workspace, title=title, status="running", scope=scope,
                                              started_at=datetime.now(timezone.utc).isoformat(), recoverable=False)
    try:
        yield
    finally:
        state.running_operations.pop(key, None)


READERS = (account_exports, chat_export, history, forwarding, media, transient)


def workspace_operations(app, workspace):
    found = []
    for reader in READERS:
        try:
            found += reader(app, workspace)
        except Exception as exc:
            found.append(operation(reader.__name__, "state", workspace, title=reader.__name__, status="unknown",
                                   error="State unavailable: " + type(exc).__name__))
    return found


def ordered(items):
    """Active work first, then work waiting for the operator, then finished work; newest first within each."""
    newest = sorted(items, key=lambda item: item.get("started_at") or "", reverse=True)
    return sorted(newest, key=lambda item: 0 if item["active"] else 1 if item["status"] in ("paused", "waiting") else 2)
