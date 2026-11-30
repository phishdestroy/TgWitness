"""Compares how the accounts of several workspaces observed one Telegram message.

Each workspace keeps its own signed journal; nothing here merges their records. The comparison is a derived mapping
that names every original record by workspace, sequence and hash, groups the versions by their content, and states
where sources agree, where they differ, how far apart they received the same version, which source has no record and
when matching is ambiguous. A missing record is not taken as evidence of deletion or concealment."""
import hashlib
import json
from datetime import datetime

from .store import canonical, utcnow
from .verify import fingerprint

KINDS = ("message.new", "message.edited", "message.deleted", "message.missing_on_recheck", "message.recovered")
CONTENT = ("message.new", "message.edited", "message.recovered")
FORMAT = "tgwitness-observation-comparison-v1"
LIMITATIONS = (
    "Each source is a separate account's journal, signed with its own key; the comparison links their records and "
    "does not create a new source record.",
    "A source without a record of the message may not have been observing the chat then, may not have received the "
    "update, or may lack access; absence alone shows neither deletion nor concealment.",
    "Times are each collector's clock when it received the update; their difference includes delivery and clock "
    "differences.")
AMBIGUOUS = ("Message numbers in private chats, bots and basic groups belong to each account, so the same number in "
             "two accounts need not be the same message.")


def shared_numbering(chat_id):
    return isinstance(chat_id, int) and chat_id <= -1000000000000


def content_digest(payload):
    """What a reader sees of one version: text, caption and the saved file, ignoring how the update arrived."""
    seen = {key: payload.get(key) for key in ("text", "caption", "media_sha256", "media_type") if payload.get(key)}
    return hashlib.sha256(canonical(seen)).hexdigest()


def source_records(app, workspace, chat_id, message_id):
    store = app.state.store
    with store.reading() as db:
        rows = [dict(row) for row in db.execute(
            "SELECT seq, hash, kind, observed_at, source_at, payload FROM events WHERE chat_id=? AND message_id=? "
            "AND kind IN (%s) ORDER BY seq" % ",".join("?" * len(KINDS)), (chat_id, message_id, *KINDS))]
        target = db.execute("SELECT title, enabled FROM targets WHERE chat_id=?", (chat_id,)).fetchone()
        first = db.execute("SELECT min(observed_at) FROM events WHERE chat_id=?", (chat_id,)).fetchone()[0]
    for row in rows:
        row["payload"] = json.loads(row["payload"])
    account = (store.get_setting("account", {}) or {}).get("id")
    return {"workspace": workspace, "collector_fingerprint": fingerprint(app.state.vault.public_key),
            "account_id": account, "observes_chat": bool(target and target[1]), "chat_title": target[0] if target else None,
            "chat_first_observed_at": first, "records": rows}


def compare(sources, chat_id, message_id):
    """The derived mapping of one message across sources."""
    versions, mapping, absent = {}, [], []
    for source in sources:
        refs = []
        for row in source["records"]:
            ref = {"workspace": source["workspace"], "seq": row["seq"], "hash": row["hash"], "kind": row["kind"],
                   "observed_at": row["observed_at"], "source_at": row["source_at"]}
            if row["kind"] in CONTENT:
                ref["content_sha256"] = content_digest(row["payload"])
                versions.setdefault(ref["content_sha256"], []).append(ref)
            refs.append(ref)
        mapping.append({"workspace": source["workspace"], "collector_fingerprint": source["collector_fingerprint"],
                        "account_id": source["account_id"], "observes_chat": source["observes_chat"],
                        "records": refs, "deleted_notice": any(r["kind"] == "message.deleted" for r in refs),
                        "missing_on_recheck": any(r["kind"] == "message.missing_on_recheck" for r in refs)})
        if not refs:
            absent.append({"workspace": source["workspace"], "observes_chat": source["observes_chat"],
                           "chat_first_observed_at": source["chat_first_observed_at"],
                           "meaning": "No record of this message in this source." if source["observes_chat"] else
                           "This source does not observe the chat."})
    with_records = [entry["workspace"] for entry in mapping if entry["records"]]
    groups = []
    for digest, refs in versions.items():
        times = sorted(datetime.fromisoformat(ref["observed_at"]) for ref in refs)
        seen_by = sorted({ref["workspace"] for ref in refs})
        groups.append({"content_sha256": digest, "seen_by": seen_by,
                       "not_seen_by": [workspace for workspace in with_records if workspace not in seen_by],
                       "first_observed_at": refs[0]["observed_at"] if len(refs) == 1 else min(r["observed_at"] for r in refs),
                       "reception_spread_seconds": round((times[-1] - times[0]).total_seconds(), 3),
                       "records": refs})
    groups.sort(key=lambda group: group["first_observed_at"])
    ambiguous = not shared_numbering(chat_id) and len(with_records) > 1
    multiple = [entry["workspace"] for entry in mapping
                if len({r.get("content_sha256") for r in entry["records"] if r.get("content_sha256")}) > 1]
    return {"chat_id": chat_id, "message_id": message_id, "sources": len(sources), "sources_with_records": with_records,
            "versions": groups, "mapping": mapping, "absent": absent,
            "findings": {"matching": [g["content_sha256"] for g in groups if not g["not_seen_by"] and len(g["seen_by"]) > 1],
                         "differing": [g["content_sha256"] for g in groups if g["not_seen_by"]],
                         "largest_reception_spread_seconds": max((g["reception_spread_seconds"] for g in groups), default=0),
                         "absent": [item["workspace"] for item in absent],
                         "edited_in": multiple, "ambiguous": ambiguous,
                         "ambiguity": AMBIGUOUS if ambiguous else None},
            "limitations": list(LIMITATIONS)}


def gather(entries, principal, chat_id, message_id):
    """Sources are the workspaces this access opens with this chat in its reach."""
    sources = []
    for workspace, app in entries:
        allowed = principal.chats(workspace)
        if app is None or not principal.opens(workspace) or allowed is not None and chat_id not in allowed:
            continue
        sources.append(source_records(app, workspace, chat_id, message_id))
    return sources


def signed(vault, result):
    statement = {"format": FORMAT, "created_at": utcnow(), "public_key": vault.public_key, **result,
                 "meaning": "A derived comparison that references each source's own signed records."}
    return {"statement": statement, "signature": vault.sign(canonical(statement))}
