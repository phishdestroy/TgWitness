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
import zipfile
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .store import canonical, utcnow
from .verify import evidence_ref, fingerprint, ref_text

FORMAT = "tgwitness-timeline-v1"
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
FIELDS = ("datetime", "timestamp_desc", "message", "time_type", "event_type", "data_type", "source_reference",
          "evidence_reference", "provenance", "limitations", "tgwitness_seq", "chat_id", "message_id", "record_hash")
MESSAGE_KINDS = ("message.new", "message.edited", "message.deleted", "message.missing_on_recheck", "message.recovered")


class TimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chats: list[int] = Field(default_factory=list, max_length=200)
    case_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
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
        if set(self.times) - set(TYPES) or not self.times:
            raise ValueError("Choose the kinds of time to include.")
        for value in (self.since, self.until):
            if value is not None and value.tzinfo is None:
                raise ValueError("Include a timezone in timeline dates.")
        if self.since and self.until and self.since > self.until:
            raise ValueError("The start must precede the end.")
        return self


def iso(value):
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()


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


def build(store, vault, principal, workspace, body):
    """The rows of the timeline, oldest first, within the chats or case an access may read in this workspace."""
    from . import board_projection, evidence_refs
    allowed = principal.chats(workspace)
    chats = set(body.chats)
    cards = []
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
            if card.get("target", {}).get("chat_id") is not None:
                chats.add(card["target"]["chat_id"])
            chats |= set((card.get("query") or {}).get("chat_ids") or [])
    if not chats or allowed is not None and not chats <= allowed:
        raise ValueError("The timeline includes a chat this access cannot read.")
    journal, signer = evidence_refs.journal_identity(store), fingerprint(vault.public_key)
    rows, limits = [], {key: TYPES[key][1] for key in body.times}
    with store.reading() as db:
        titles = {row[0]: row[1] for row in db.execute("SELECT chat_id, title FROM targets")}
        where, args = ["chat_id IN (SELECT value FROM json_each(?))"], [json.dumps(sorted(chats))]
        if not body.all_records:
            where.append("kind IN (%s)" % ",".join("?" * len(MESSAGE_KINDS)))
            args += list(MESSAGE_KINDS)
        if body.since:
            where.append("julianday(observed_at) >= julianday(?)")
            args.append(body.since.isoformat())
        if body.until:
            where.append("julianday(observed_at) <= julianday(?)")
            args.append(body.until.isoformat())
        for row in db.execute("SELECT * FROM events WHERE " + " AND ".join(where) + " ORDER BY seq", args):
            event = dict(row)
            event["payload"] = json.loads(event["payload"])
            ref = ref_text(evidence_ref(journal, signer, event)) if journal else None
            base = {"message": describe(event, titles.get(event["chat_id"]), body.include_text),
                    "event_type": event["kind"], "data_type": "tgwitness:" + event["kind"],
                    "source_reference": "chat " + str(event["chat_id"]) + (" / message " + str(event["message_id"])
                                                                           if event["message_id"] is not None else ""),
                    "evidence_reference": ref, "provenance": event["payload"].get("source") or "not stated",
                    "tgwitness_seq": event["seq"], "chat_id": event["chat_id"], "message_id": event["message_id"],
                    "record_hash": event["hash"]}
            for key, value in (("source", event.get("source_at")), ("observation", event["payload"].get("received_at")),
                               ("commit", event["observed_at"])):
                if key in body.times and value:
                    rows.append({**base, "datetime": iso(value), "timestamp_desc": TYPES[key][0], "time_type": key,
                                 "limitations": limits[key]})
        if "independent" in body.times:
            selected = {row["tgwitness_seq"] for row in rows}
            for row in db.execute("SELECT * FROM events WHERE kind='anchor.completed' ORDER BY seq"):
                payload = json.loads(row["payload"])
                covered = (payload.get("checkpoint") or {}).get("event_count")
                if not isinstance(covered, int) or not any(seq <= covered for seq in selected):
                    continue
                for result in payload.get("results") or []:
                    if result.get("kind") != "rfc3161" or not result.get("ok") or not result.get("time"):
                        continue
                    rows.append({"datetime": iso(result["time"]), "timestamp_desc": TYPES["independent"][0],
                                 "time_type": "independent",
                                 "message": "RFC 3161 time stamp by " + str(result.get("service")) + " over records 1-"
                                            + str(covered),
                                 "event_type": "anchor.completed", "data_type": "tgwitness:anchor",
                                 "source_reference": "checkpoint of " + str(covered) + " records",
                                 "evidence_reference": ref_text(evidence_ref(journal, signer, dict(row))) if journal else None,
                                 "provenance": "independent time-stamp authority", "limitations": limits["independent"],
                                 "tgwitness_seq": row["seq"], "chat_id": None, "message_id": None, "record_hash": row["hash"]})
        if body.annotations and "annotation" in body.times:
            seen, seen_args = board_projection.visibility(allowed)
            for row in db.execute("SELECT item FROM board_items WHERE removed=0 AND " + seen + " ORDER BY created_seq",
                                  seen_args):
                item = json.loads(row[0])
                scope = set(item.get("chat_ids") or []) | ({item["target"]["chat_id"]}
                                                           if (item.get("target") or {}).get("chat_id") is not None else set())
                if body.case_id and item["id"] not in {card["id"] for card in cards} and item.get("case_id") != body.case_id:
                    continue
                if not body.case_id and not scope & chats:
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
                             "message_id": target.get("message_id"), "record_hash": target.get("event_hash")})
    rows.sort(key=lambda row: (row["datetime"] or "", row["tgwitness_seq"] or 0, row["time_type"]))
    return rows, sorted(chats)


def package(store, vault, principal, workspace, body):
    import tempfile
    from pathlib import Path
    rows, chats = build(store, vault, principal, workspace, body)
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
    statement = {"format": FORMAT, "created_at": utcnow(), "workspace": workspace, "public_key": vault.public_key,
                 "fingerprint": fingerprint(vault.public_key), "scope": {**json.loads(body.model_dump_json()), "chats": chats},
                 "rows": len(rows), "time_types": {key: {"label": TYPES[key][0], "limitation": TYPES[key][1]}
                                                   for key in body.times},
                 "files": {"timeline.jsonl": hashlib.sha256(jsonl).hexdigest(), "timeline.csv": hashlib.sha256(table).hexdigest()},
                 "meaning": "Each row names one kind of time of one record; kinds are never substituted for each other. "
                            "The evidence reference of a row resolves in the signed evidence archive."}
    manifest = {"statement": statement, "signature": vault.sign(canonical(statement))}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("timeline.jsonl", jsonl)
        archive.writestr("timeline.csv", table)
        archive.writestr("timeline-manifest.json", canonical(manifest))
    return target
