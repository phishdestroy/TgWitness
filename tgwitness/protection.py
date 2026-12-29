from dataclasses import asdict, dataclass

from .health import age, now_utc

GOALS = ("copy", "watch", "evidence")
OLD_GOALS = {"personal": "copy", "investigation": "watch"}


@dataclass(frozen=True)
class Layer:
    id: str
    goal: str | None
    name: str
    place: str | None


# goal: the first goal that needs the layer; None means it makes any goal stronger but none asks for it.
LAYERS = (
    Layer("journal", "copy", "Every record signed and chained into the journal", None),
    Layer("run_receipt", "copy", "Signed run receipt with the program's hashes", None),
    Layer("checkpoints", "copy", "Signed checkpoints of the journal head", None),
    Layer("media", "copy", "Attachments saved with their SHA-256", "sources:capture"),
    Layer("tsa", "copy", "RFC 3161 timestamps", "wizard:timestamps"),
    Layer("ots", "copy", "OpenTimestamps proofs anchored in Bitcoin", "wizard:timestamps"),
    Layer("timestamp_verified", "copy", "Latest timestamp verified", "wizard:timestamps"),
    Layer("recheck", "watch", "Rechecks for missed edits and deletions", "sources:recheck"),
    Layer("alerts", "watch", "Alerts when collection has a problem", "extras:alerts"),
    Layer("case_details", "evidence", "Reports name the case and the examiner", "exports:settings"),
    Layer("hidden_ip", "evidence", "Telegram never sees this machine's IP address", "connection"),
    Layer("replica", None, "Encrypted off-site copy", "extras:evidence"),
    Layer("object_lock", None, "Off-site copy locked against deletion", "extras:evidence"),
    Layer("witness_token", None, "Read-only access for an independent witness", "extras:bot"),
    Layer("witness_checking", None, "A witness checks the journal on schedule", "extras:bot"),
    Layer("code_check", None, "Running code matches a public GitHub commit", "extras:github"),
    Layer("outside_proxy", None, "Timestamps, copies and alerts leave through a proxy", "connection"),
    Layer("sealed_server", None, "Sealed 24/7 server with provider records", "extras:cloud"),
)


def texts():
    return [layer.name for layer in LAYERS]


def goal(store):
    """The one goal of this workspace. Answers of the earlier setup form still count."""
    saved = (store.get_setting("goal_preset", None) or store.get_setting("setup", None) or {}).get("goal")
    saved = OLD_GOALS.get(saved, saved)
    return saved if saved in GOALS else None


def recent(value, seconds, now):
    elapsed = age(value, now)
    return elapsed is not None and elapsed <= seconds


def measure(facts, now=None):
    now = now or now_utc()
    witness = facts["witness"]
    polled = [t for t in witness if t.get("last_poll")]
    checking = any(t["overdue"] is False or t["overdue"] is None and recent(t["last_poll"]["at"], 86400, now)
                   for t in polled)
    evidence, stamps = facts["evidence"], facts["timestamps"]
    # Turned on but unable to leave this machine is not protection.
    outside = facts["outside_route"] != "none"
    tsa = evidence["enabled"] and outside and bool(evidence["tsa_urls"])
    ots = evidence["enabled"] and outside and bool(evidence["ots_calendars"])
    verified = tsa and stamps.get("last_verified_at") and stamps["state"] not in ("off", "failed", "unknown")
    replica, last = facts["replica"], facts["replica_last"] or {}
    locked = (last.get("object_lock") or {}).get("verified") is True
    report, alerts, source = facts["report"], facts["alerts"], facts["source_check"]
    checked = source.get("last") or {}
    recheck = facts["recheck"]

    def state(on, pending=False):
        return "on" if on else "pending" if pending else "off"

    return {
        "journal": "on",
        "run_receipt": "on",
        "media": state(facts["media"]),
        "checkpoints": state(facts["checkpoint"]),
        "recheck": state(recheck["recheck_minutes"] > 0 or recheck["recheck_other_minutes"] > 0),
        "alerts": state(outside and alerts["enabled"] and alerts["problems"] and alerts["destinations"] > 0),
        "witness_token": state(bool(witness)),
        "witness_checking": state(checking, bool(witness) and not polled),
        "tsa": state(tsa),
        "ots": state(ots),
        "timestamp_verified": state(verified, tsa),
        "replica": state(outside and replica["enabled"]),
        "case_details": state(bool((report.get("case_id") or report.get("case_title")) and report.get("examiner"))),
        "code_check": state(bool(checked) and source.get("current") and checked.get("matches") is True),
        "hidden_ip": state(facts["route"]["exposure"] == "hide" and facts["network"] != "direct"
                           and not facts["direct_fallback"]),
        "outside_proxy": state(facts["outside_route"] in ("socks5", "http")),
        "object_lock": state(replica["enabled"] and locked, replica["enabled"] and replica["retention_days"] > 0),
        "sealed_server": state(facts["assurance"]),
    }


def state(store, facts, now=None):
    measured, chosen = measure(facts, now), goal(store)
    wanted = GOALS[:GOALS.index(chosen) + 1] if chosen else GOALS
    layers = [{**asdict(layer), "needed": layer.goal in wanted, "state": measured[layer.id]} for layer in LAYERS]
    needed = [layer for layer in layers if layer["needed"]]
    return {"goal": chosen, "layers": layers, "active": sum(layer["state"] == "on" for layer in needed),
            "total": len(needed)}
