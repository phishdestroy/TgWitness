"""An investigation timeline for Timesketch and other DFIR tools.

Each journal record gives one row per kind of time it carries, and each kind is named, never substituted: the time
Telegram states for the message, the time the update reached the collector, the time the record was written to the
signed journal, the time an independent RFC 3161 authority stamped a checkpoint covering it, and the time an analyst
wrote an annotation. Every row carries the record's portable evidence reference, its provenance and the limits of its
time. The package holds the timeline as JSONL (Timesketch's import format) and CSV, and a manifest signed with the
workspace key over both files."""
import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .store import canonical, utcnow
from .verify import evidence_ref, fingerprint, ref_text

FORMAT = "tgwitness-timeline-v2"
TYPES = {
    "source": ("Telegram source time", "Stated by Telegram for the message; TgWitness does not control that clock."),
    "observation": ("Received by the collector", "The collector's clock when the update arrived."),
    "commit": ("Written to the journal", "The collector's clock when the signed record was written; the hash chain "
                                         "fixes the order of records, not the accuracy of the clock."),
    "independent": ("Independent time stamp", "An RFC 3161 authority's time for a checkpoint covering every record up "
                                              "to the one named; it shows the records existed by then."),
    "annotation": ("Analyst annotation", "When an analyst wrote a note on the Case Board; an opinion, not an "
                                         "observation."),
}
BASES = {
    "registered": ("Registered time", "A time as its source stated it and the signed journal or Case Board kept it; the "
                                      "signature shows what was recorded, not that the clock was right."),
    "verified": ("Independently verified time", "An RFC 3161 time stamp this export checked: the authority's signature "
                                                "chains to a trusted root, and the token covers a checkpoint signed by "
                                                "the workspace key whose head is the journal record it names. The "
                                                "package holds the token and the checkpoint for an offline check."),
}
SCOPES = {
    "case_board": "A record a card of the case points to, or an annotation of the case.",
    "linked_chat": "A record of a chat the case links that no card of the case points to.",
    "chosen_chat": "A record of a chat chosen for the timeline.",
    "journal": "An independent time stamp over a checkpoint of the whole journal.",
}
WINDOW = ("A row is kept when its own time lies within the start and the end, both included. A record is selected when "
          "any time it carries lies within them, whichever kinds of time are shown.")
FIELDS = ("datetime", "timestamp_desc", "message", "time_type", "event_type", "data_type", "source_reference",
          "evidence_reference", "provenance", "limitations", "tgwitness_seq", "chat_id", "message_id", "record_hash",
          "time_basis", "scope")
MESSAGE_KINDS = ("message.new", "message.edited", "message.deleted", "message.missing_on_recheck", "message.recovered")


class TimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chats: list[int] = Field(default_factory=list, max_length=200)
    case_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    case_scope: Literal["linked_chats", "case_board"] = "linked_chats"
    since: datetime | None = None
    until: datetime | None = None
    times: list[str] = Field(default_factory=lambda: list(TYPES), max_length=5)
    annotations: bool = True
    all_records: bool = False
    include_text: bool = False

    @model_validator(mode="after")
    def valid(self):
        if not self.chats and not self.case_id:
            raise ValueError("Choose chats or a case for the timeline.")
        if self.case_scope == "case_board" and not self.case_id:
            raise ValueError("Choose a case for the Case Board scope.")
        if set(self.times) - set(TYPES) or not self.times:
            raise ValueError("Choose the kinds of time to include.")
        for value in (self.since, self.until):
            if value is not None and value.tzinfo is None:
                raise ValueError("Include a timezone in timeline dates.")
        if self.since and self.until and self.since > self.until:
            raise ValueError("The start must precede the end.")
        return self


def moment(value):
    if not value:
        return None
    found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (found if found.tzinfo else found.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def iso(value):
    found = moment(value)
    return found.isoformat() if found else None


def inside(body, value):
    found = moment(value)
    return found is not None and (body.since is None or found >= body.since) and (body.until is None or found <= body.until)


def near(body, column):
    parts, args = [], []
    if body.since:
        parts.append("julianday(" + column + ") >= julianday(?)")
        args.append((body.since - timedelta(days=1)).astimezone(timezone.utc).isoformat())
    if body.until:
        parts.append("julianday(" + column + ") <= julianday(?)")
        args.append((body.until + timedelta(days=1)).astimezone(timezone.utc).isoformat())
    return "(" + " AND ".join(parts) + ")", args


def describe(event, title, include_text):
    payload = event["payload"]
    parts = [event["kind"].replace(".", " "), "in " + (title or str(event["chat_id"]))]
    if event.get("message_id") is not None:
        parts.append("message #" + str(event["message_id"]))
    sender = event.get("actor_id") if event.get("actor_id") is not None else payload.get("sender_id")
    if sender is not None:
        parts.append("from " + str(sender))
    text = " ".join(parts)
    if include_text and isinstance(payload.get("text"), str) and payload["text"]:
        text += ": " + payload["text"][:200]
    return text


def stamp_proof(db, store, vault, checkpoint, result, roots):
    from .anchoring import service_name
    from .verify import timestamp_reply_summary, timestamp_signature, verify_checkpoint
    name = checkpoint.get("file")
    if not isinstance(name, str) or not re.fullmatch(r"checkpoint-\d{12}\.json", name):
        return None, "the record names no retained checkpoint"
    folder = store.root / "checkpoints"
    stem = name[:-len(".json")] + "." + service_name(str(result.get("service") or ""))
    try:
        data, reply = (folder / name).read_bytes(), (folder / "anchors" / (stem + ".tsr")).read_bytes()
        query = (folder / "anchors" / (stem + ".tsq")).read_bytes() if (folder / "anchors" / (stem + ".tsq")).is_file() \
            else None
    except OSError:
        return None, "the token or its checkpoint is not retained"
    head = db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]

    def hash_at(seq):
        found = db.execute("SELECT hash FROM events WHERE seq=?", (seq,)).fetchone()
        return found[0] if found else None
    try:
        signed = json.loads(data)
        verify_checkpoint(signed, vault.public_key, head, hash_at)
        summary = timestamp_reply_summary(reply, hashlib.sha256(data).digest(), query, data)
        authority = timestamp_signature(reply, roots)
    except Exception as exc:
        return None, "the token did not verify: " + (str(exc) or type(exc).__name__)[:200]
    statement = signed["statement"]
    if (moment(summary["time"]) != moment(result.get("time")) or statement["event_count"] != checkpoint.get("event_count")
            or statement["head_hash"] != checkpoint.get("head_hash")):
        return None, "the token differs from the recorded result"
    members = {"anchors/" + name: data, "anchors/" + stem + ".tsr": reply,
               **({"anchors/" + stem + ".tsq": query} if query is not None else {})}
    return {"time": iso(summary["time"]), "service": result.get("service"), "checkpoint": "anchors/" + name,
            "token": "anchors/" + stem + ".tsr", "query": "anchors/" + stem + ".tsq" if query is not None else None,
            "event_count": statement["event_count"], "head_hash": statement["head_hash"],
            "authority": authority.get("signer"), "authority_root_sha256": authority.get("root_sha256"),
            "members": members}, None


def build(store, vault, principal, workspace, body):
    """The rows of the timeline, oldest first, within the chats or case an access may read in this workspace."""
    from . import board_projection, evidence_refs
    from .tsa_roots import trusted_roots
    allowed = principal.chats(workspace)
    if body.case_id and not principal.may("board.read"):
        raise ValueError("This access cannot read the Case Board, so it cannot export the timeline of a case.")
    chosen = set(body.chats)
    chats, linked, materials, cards = set(chosen), set(), set(), []
    if body.case_id:
        with store.reading() as db:
            lookup = board_projection.Lookup(db)
            case = lookup.get(body.case_id)
            if not case or case["kind"] != "board.collection" or case.get("removed"):
                raise ValueError("The case is missing.")
            cards = [lookup.get(key) for key in case.get("card_ids", [])]
            cards += [json.loads(row[0]) for row in db.execute(
                "SELECT item FROM board_items WHERE collection_id=? AND removed=0", (body.case_id,))]
        cards = list({card["id"]: card for card in cards if card and not card.get("removed")}.values())
        for card in cards:
            target = card.get("target") or {}
            if target.get("chat_id") is not None:
                linked.add(target["chat_id"])
                if target.get("event_hash"):
                    materials.add(target["event_hash"])
            linked |= set((card.get("query") or {}).get("chat_ids") or [])
        chats |= linked
    if not chats or allowed is not None and not chats <= allowed:
        raise ValueError("The timeline includes a chat this access cannot read.")
    window = body.since is not None or body.until is not None
    journal, signer = evidence_refs.journal_identity(store), fingerprint(vault.public_key)
    rows, limits, selected, pinned = [], {key: TYPES[key][1] for key in body.times}, [], set()
    scope_chats = chosen | (linked if body.case_scope == "linked_chats" else set())
    with store.reading() as db:
        titles = {row[0]: row[1] for row in db.execute("SELECT chat_id, title FROM targets")}
        where, args = ["chat_id IN (SELECT value FROM json_each(?))"], [json.dumps(sorted(scope_chats))]
        if not body.all_records:
            where.append("kind IN (%s)" % ",".join("?" * len(MESSAGE_KINDS)))
            args += list(MESSAGE_KINDS)
        condition = "(" + " AND ".join(where) + ")"
        if materials:
            condition = ("(" + condition + " OR (hash IN (SELECT value FROM json_each(?)) "
                         "AND chat_id IN (SELECT value FROM json_each(?))))")
            args += [json.dumps(sorted(materials)), json.dumps(sorted(chats))]
        if window:
            clauses = [near(body, column) for column in ("observed_at", "source_at", "json_extract(payload, '$.received_at')")]
            condition += " AND (" + " OR ".join(clause for clause, _ in clauses) + ")"
            args += [value for _, values in clauses for value in values]
        for row in db.execute("SELECT * FROM events WHERE " + condition + " ORDER BY seq", args):
            event = dict(row)
            event["payload"] = json.loads(event["payload"])
            times = (("source", event.get("source_at")), ("observation", event["payload"].get("received_at")),
                     ("commit", event["observed_at"]))
            if window and not any(inside(body, value) for _, value in times):
                continue
            selected.append(event["seq"])
            if event["hash"] in materials:
                pinned.add(event["hash"])
            scope = ("case_board" if event["hash"] in materials else "chosen_chat" if event["chat_id"] in chosen
                     else "linked_chat")
            ref = ref_text(evidence_ref(journal, signer, event)) if journal else None
            base = {"message": describe(event, titles.get(event["chat_id"]), body.include_text),
                    "event_type": event["kind"], "data_type": "tgwitness:" + event["kind"],
                    "source_reference": "chat " + str(event["chat_id"]) + (" / message " + str(event["message_id"])
                                                                           if event["message_id"] is not None else ""),
                    "evidence_reference": ref, "provenance": event["payload"].get("source") or "not stated",
                    "tgwitness_seq": event["seq"], "chat_id": event["chat_id"], "message_id": event["message_id"],
                    "record_hash": event["hash"], "time_basis": "registered", "scope": scope}
            for key, value in times:
                if key in body.times and value and (not window or inside(body, value)):
                    rows.append({**base, "datetime": iso(value), "timestamp_desc": TYPES[key][0], "time_type": key,
                                 "limitations": limits[key]})
        if "independent" in body.times and selected:
            first, roots = min(selected), trusted_roots()
            for row in db.execute("SELECT * FROM events WHERE kind='anchor.completed' AND seq>? ORDER BY seq", (first,)):
                payload = json.loads(row["payload"])
                checkpoint = payload.get("checkpoint") or {}
                covered = checkpoint.get("event_count")
                if type(covered) is not int or covered < first:
                    continue
                for result in payload.get("results") or []:
                    if result.get("kind") != "rfc3161" or not result.get("ok") or not result.get("time"):
                        continue
                    proof, reason = stamp_proof(db, store, vault, checkpoint, result, roots)
                    when = proof["time"] if proof else iso(result["time"])
                    if window and not inside(body, when):
                        continue
                    rows.append({"datetime": when, "timestamp_desc": TYPES["independent"][0],
                                 "time_type": "independent",
                                 "message": "RFC 3161 time stamp by " + str(result.get("service")) + " over records 1-"
                                            + str(covered) + ("; token checked by this export" if proof else
                                                              "; as recorded in the journal, not checked: " + reason),
                                 "event_type": "anchor.completed", "data_type": "tgwitness:anchor",
                                 "source_reference": "checkpoint of " + str(covered) + " records",
                                 "evidence_reference": ref_text(evidence_ref(journal, signer, dict(row))) if journal else None,
                                 "provenance": "independent time-stamp authority", "limitations": limits["independent"],
                                 "tgwitness_seq": row["seq"], "chat_id": None, "message_id": None, "record_hash": row["hash"],
                                 "time_basis": "verified" if proof else "registered", "scope": "journal", "proof": proof})
        if body.annotations and "annotation" in body.times and principal.may("board.read"):
            seen, seen_args = board_projection.visibility(allowed)
            members = {card["id"] for card in cards}
            for row in db.execute("SELECT item FROM board_items WHERE removed=0 AND " + seen + " ORDER BY created_seq",
                                  seen_args):
                item = json.loads(row[0])
                scope = set(item.get("chat_ids") or []) | ({item["target"]["chat_id"]}
                                                           if (item.get("target") or {}).get("chat_id") is not None else set())
                if body.case_id and (item["id"] in members or item.get("case_id") == body.case_id):
                    place = "case_board"
                elif scope & chosen:
                    place = "chosen_chat"
                else:
                    continue
                if window and not inside(body, item["at"]):
                    continue
                target = item.get("target") or {}
                rows.append({"datetime": iso(item["at"]), "timestamp_desc": TYPES["annotation"][0], "time_type": "annotation",
                             "message": item["kind"].replace("board.", "Case Board ") + ": "
                                        + (item.get("title") or item.get("relation") or item.get("text") or "")[:200],
                             "event_type": item["kind"], "data_type": "tgwitness:annotation",
                             "source_reference": "annotation " + item["id"],
                             "evidence_reference": "annotation " + item["annotation_hash"],
                             "provenance": "analyst " + item["access_label"], "limitations": limits["annotation"],
                             "tgwitness_seq": target.get("seq"), "chat_id": target.get("chat_id"),
                             "message_id": target.get("message_id"), "record_hash": target.get("event_hash"),
                             "time_basis": "registered", "scope": place})
    rows.sort(key=lambda row: (row["datetime"] or "", row["tgwitness_seq"] or 0, row["time_type"]))
    return rows, sorted(chats), {"records": len(selected), "case_board_records": len(pinned)}


def package(store, vault, principal, workspace, body):
    import tempfile
    from pathlib import Path
    rows, chats, selection = build(store, vault, principal, workspace, body)
    directory = store.root / "temporary-exports"
    directory.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="tgwitness-timeline-", suffix=".zip", dir=directory, delete=False) as temp:
        target = Path(temp.name)
    jsonl = "".join(json.dumps({key: row.get(key) for key in FIELDS}, ensure_ascii=False) + "\n" for row in rows).encode()
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(FIELDS)
    from .evidence import safe_cell
    for row in rows:
        writer.writerow([safe_cell(row.get(key)) for key in FIELDS])
    table = text.getvalue().encode("utf-8")
    members, independent = {}, []
    for row in rows:
        proof = row.get("proof")
        if proof:
            members.update(proof["members"])
            independent.append({**{key: value for key, value in proof.items() if key != "members"},
                                "record_hash": row["record_hash"], "record_seq": row["tgwitness_seq"]})
    statement = {"format": FORMAT, "created_at": utcnow(), "workspace": workspace, "public_key": vault.public_key,
                 "fingerprint": fingerprint(vault.public_key), "scope": {**json.loads(body.model_dump_json()), "chats": chats},
                 "rows": len(rows), "time_types": {key: {"label": TYPES[key][0], "limitation": TYPES[key][1]}
                                                   for key in body.times},
                 "time_bases": {key: {"label": label, "meaning": meaning} for key, (label, meaning) in BASES.items()},
                 "scopes": SCOPES, "window": WINDOW, "selection": selection, "independent": independent,
                 "annotations_withheld": bool(body.annotations and "annotation" in body.times
                                              and not principal.may("board.read")),
                 "files": {"timeline.jsonl": hashlib.sha256(jsonl).hexdigest(), "timeline.csv": hashlib.sha256(table).hexdigest(),
                           **{name: hashlib.sha256(data).hexdigest() for name, data in sorted(members.items())}},
                 "meaning": "Each row names one kind of time of one record; kinds are never substituted for each other. "
                            "The evidence reference of a row resolves in the signed evidence archive. A registered time "
                            "shows what was recorded; only a row marked independently verified rests on an authority "
                            "token this export checked, and the package holds that token for an offline check."}
    manifest = {"statement": statement, "signature": vault.sign(canonical(statement))}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("timeline.jsonl", jsonl)
        archive.writestr("timeline.csv", table)
        for name, data in sorted(members.items()):
            archive.writestr(name, data)
        archive.writestr("timeline-manifest.json", canonical(manifest))
    return target
