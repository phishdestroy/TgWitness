import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import weakref
from bisect import bisect_right
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from . import keyboard
from . import message_content
from . import message_details
from . import continuity
from . import storage_schema
from .fulltext import FullText
from .journal_index import CHAT_KINDS, MEDIA_KINDS, STORED_MEDIA_KINDS, TEXT_KINDS, JournalIndex, nul_text, search_text
from .journal_index import GONE_KINDS as GONE_KINDS
from .journal_index import NUL_PAYLOAD, REACTION_EDIT, TIMER_REMOVAL
from .journal_index import media_transfer_key
from .people import observed_names

LOG = logging.getLogger("tgwitness.store")

ZERO = "0" * 64
ADMIN_RECORDS = "kind NOT GLOB 'access.*' AND kind NOT GLOB 'profile.*'"
EVENT_FIELDS = ("seq", "observed_at", "source_at", "kind", "chat_id", "message_id",
                "actor_id", "payload", "previous_hash")
JOURNAL_KIND_GROUPS = {"membership": ("membership.",), "media": ("media.",), "actions": ("interaction.",),
    "messages": ("message.new", "message.snapshot", "message.recovered"),
    "coverage": ("coverage.", "connection.", "collector.", "process.", "observation.", "snapshot.", "target.",
                 "capture.", "monitoring.", "source.", "scope.", "telegram.", "clock.", "media.failed",
                 "media.retry", "media.recovered", "media.missing_after_restart", "deletion.unscoped", "session.",)}
# What a person looks for under these words. The kinds alone would add reactions to the edits and timers to the deletions.
JOURNAL_KIND_GROUPS.update(edits=("message.edited",), deletions=GONE_KINDS, timer_deletions=GONE_KINDS,
                           reactions=("reaction.snapshot",))
NARROWED = {"edits": "(kind='message.edited' AND NOT (" + REACTION_EDIT + "))",
            "reactions": "(kind='reaction.snapshot' OR " + REACTION_EDIT + ")",
            "deletions": "(kind IN ('message.deleted','message.missing_on_recheck') AND NOT (" + TIMER_REMOVAL + "))",
            "timer_deletions": "(" + TIMER_REMOVAL + ")"}
RECEPTION = ContextVar("journal_reception", default=None)
CHAT_SETTINGS = ("recheck_last", "recheck_floor", "recheck_walked", "recheck_cursor")

SEARCH_PROBE = 2000
INDEX_BATCH = 2000
INDEX_REPORT = 20000
# Kinds with fewer records than this are found through their index; a scan would read the whole journal for them.
RARE_KINDS = 10000


def message_text(payload):
    return ("CASE WHEN instr(" + payload + ",'\\u0000')>0 AND json_type(" + payload + ",'$.text')='text' "
            "THEN nul_text(" + payload + ") ELSE COALESCE(json_extract(" + payload + ",'$.text'),'') END")


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def reception_fields(reception):
    received = datetime.fromtimestamp(reception["wall_ns"] / 1e9, timezone.utc)
    return {"received_at": received.isoformat(timespec="milliseconds"),
            "processing_delay_ms": max(0, (time.monotonic_ns() - reception["monotonic_ns"]) // 1_000_000)}


def chat_rows(name, values):
    if not isinstance(values, dict):
        return []
    return [(name, int(key), json.dumps(value)) for key, value in values.items()
            if str(key).lstrip("-").isdigit()]


class ReadConnection:
    __slots__ = ("db", "__weakref__")

    def __init__(self, path):
        db = sqlite3.connect(path, check_same_thread=False)
        weakref.finalize(self, db.close)
        db.create_function("search_text", 1, search_text, deterministic=True)
        db.create_function("nul_text", 1, nul_text, deterministic=True)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA query_only=ON")
        self.db = db


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def event_hash(event):
    return hashlib.sha256(canonical({k: event[k] for k in EVENT_FIELDS})).hexdigest()


def reply_chat(payload, chat_id):
    reply = (payload.get("raw") or {}).get("reply_to") if isinstance(payload.get("raw"), dict) else None
    peer = reply.get("reply_to_peer_id") if isinstance(reply, dict) else None
    if not isinstance(peer, dict):
        return None
    for field, factor, offset in (("user_id", 1, 0), ("chat_id", -1, 0), ("channel_id", -1, -1000000000000)):
        if type(peer.get(field)) is int:
            found = peer[field] * factor + offset
            return found if found != chat_id else None
    return None


def preview_media(raw):
    media = raw.get("media") if isinstance(raw, dict) and isinstance(raw.get("media"), dict) else None
    info = message_details.media_info(media) or {}
    document = media.get("document") if media and isinstance(media.get("document"), dict) else {}
    attributes = [item for item in document.get("attributes") or [] if isinstance(item, dict)]
    names = {item.get("_") for item in attributes}
    if info.get("sticker_emoji") or "DocumentAttributeSticker" in names:
        return "sticker", info
    if any(item.get("_") == "DocumentAttributeAudio" and item.get("voice") for item in attributes):
        return "voice", info
    if "DocumentAttributeVideo" in names:
        return "video", info
    return info.get("kind"), info


WAL_SIZE_LIMIT = 64 * 1024**2


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.RLock()
        storage_schema.inspect(root)
        self.db = sqlite3.connect(root / "journal.sqlite3", check_same_thread=False)
        try:
            self.prepare()
        except BaseException:
            self.db.close()
            raise

    def prepare(self):
        self.db.create_function("search_text", 1, search_text, deterministic=True)
        self.db.create_function("nul_text", 1, nul_text, deterministic=True)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA busy_timeout=5000;")
        # A reader holding an old snapshot (an export, a full check) lets the write-ahead log grow. Once it is copied
        # back, SQLite writes the file again from the start but keeps its size; the limit returns that space to the disk.
        self.db.execute("PRAGMA journal_size_limit=%d" % WAL_SIZE_LIMIT)
        self.signer = None
        self.targets_revision = 0
        self.listeners = []
        self.committed = []
        self.transaction_depth = 0
        self.readers = threading.local()
        self.read_connections = weakref.WeakSet()
        with self.transaction():
            storage_schema.migrate(self.db)
            continuity.initialize(self.db)
            self.read_index = JournalIndex(self.db)
        self.rebuild_indexes()
        self.fulltext = FullText(self)

    def rebuild_indexes(self):
        index, done = self.read_index, 0
        total = index.pending()
        if total >= INDEX_REPORT:
            LOG.info("Rebuilding journal indexes for %d records; an interrupted rebuild continues where it stopped", total)
        while True:
            with self.transaction():
                moved = index.catch_up(INDEX_BATCH)
            if not moved:
                break
            done += moved
            if total >= INDEX_REPORT:
                LOG.info("Rebuilding journal indexes: %d of %d records (%d%%)", min(done, total), total,
                         100 * min(done, total) // total)
        with self.transaction():
            index.finish()

    @contextmanager
    def reading(self):
        if self.lock._is_owned():
            yield self.db
            return
        reader = getattr(self.readers, "connection", None)
        if reader is not None and reader.db.in_transaction:
            yield reader.db
            return
        if self.db.in_transaction and self.lock.acquire(blocking=False):
            try:
                pending = self.db.in_transaction
                if pending:
                    yield self.db
            finally:
                self.lock.release()
            if pending:
                return
        if reader is None:
            reader = self.readers.connection = ReadConnection(self.root / "journal.sqlite3")
            self.read_connections.add(reader)
        db = reader.db
        db.execute("BEGIN")
        try:
            yield db
        finally:
            db.rollback()

    @contextmanager
    def transaction(self):
        with self.lock:
            if self.transaction_depth and not self.db.in_transaction:
                raise sqlite3.OperationalError("Journal transaction ended before commit")
            outer, mark = not self.db.in_transaction, len(self.committed)
            if outer:
                self.db.execute("BEGIN IMMEDIATE")
            else:
                self.db.execute("SAVEPOINT journal_nested")
            self.transaction_depth += 1
            try:
                yield
                if not self.db.in_transaction:
                    raise sqlite3.OperationalError("Journal transaction ended before commit")
                if outer:
                    self.db.commit()
                else:
                    self.db.execute("RELEASE journal_nested")
            except BaseException:
                try:
                    if outer:
                        self.db.rollback()
                    elif self.db.in_transaction:
                        self.db.execute("ROLLBACK TO journal_nested")
                        self.db.execute("RELEASE journal_nested")
                finally:
                    del self.committed[mark:]
                raise
            finally:
                self.transaction_depth -= 1
            if outer:
                events, self.committed = self.committed, []
                for event in events:
                    for listen in self.listeners:
                        try:
                            listen(event)
                        except Exception:
                            LOG.exception("Journal listener %s failed for event #%d",
                                          getattr(listen, "__qualname__", type(listen).__qualname__), event["seq"])

    def bind(self, vault):
        identity = self.get_setting("public_key", None)
        if identity is not None and identity != vault.public_key:
            raise RuntimeError("Signing key does not match this journal. Restore the original vault.")
        self.set_setting("public_key", vault.public_key)
        self.signer = vault

    def append(self, kind, payload, chat_id=None, message_id=None, actor_id=None, source_at=None,
               media_job=None):
        payload = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
        reception = RECEPTION.get()
        if reception and isinstance(payload, dict) and "received_at" not in payload:
            payload.update(reception_fields(reception))
        with self.transaction():
            tail = self.db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            event = dict(seq=tail["seq"] + 1 if tail else 1, observed_at=utcnow(),
                         source_at=source_at, kind=kind, chat_id=chat_id, message_id=message_id,
                         actor_id=actor_id, payload=payload, previous_hash=tail["hash"] if tail else ZERO)
            event["hash"] = event_hash(event)
            event["signature"] = self.signer.sign(bytes.fromhex(event["hash"]))
            self.db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            tuple(canonical(event[k]).decode() if k == "payload" else event[k]
                                  for k in (*EVENT_FIELDS, "hash", "signature")))
            continuity.index_event(self.db, event["seq"], event["hash"])
            self.read_index.append(event)
            if media_job:
                self.db.execute(
                    "INSERT INTO media_jobs(message_event,account_id,chat_id,message_id,"
                    "descriptor,descriptor_hash,max_bytes,priority,estimated_bytes,transfer_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (event["seq"], media_job["account_id"], chat_id, message_id,
                     media_job["descriptor"], hashlib.sha256(media_job["descriptor"]).hexdigest(),
                     media_job["max_bytes"], media_job.get("priority", 10), media_job.get("estimated_bytes"),
                     media_transfer_key(payload)))
            self.committed.append(event)
            return event

    @staticmethod
    def decode(row):
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        return result

    def chat_overview(self):
        with self.reading() as db:
            rows = db.execute(
                "SELECT c.*,e.payload FROM chat_state_index c LEFT JOIN events e ON e.seq=c.text_seq "
                "WHERE c.last_observed_at IS NOT NULL").fetchall()
            result = {}
            for row in rows:
                payload = json.loads(row["payload"]) if row["payload"] is not None else {}
                sender = payload.get("sender_observation") or {}
                kind, media = preview_media(payload.get("raw"))
                caption = ((media.get("poll") or {}).get("question") or (media.get("location") or {}).get("title")
                           or media.get("file_name") or media.get("title"))
                result[row["chat_id"]] = {
                    "messages": row["messages"], "edited": row["edited"], "deleted": row["deleted"],
                    "missing": row["missing"], "saved": row["saved"], "deleted_saved": row["deleted_saved"],
                    "deleted_unsaved": row["deleted"] - row["deleted_saved"],
                    "last_observed_at": row["last_observed_at"],
                    "last_text": payload.get("text"),
                    "last_sender": sender.get("display_name"),
                    "last_media": kind,
                    "last_quiz": bool((media.get("poll") or {}).get("quiz")),
                    "last_caption": caption if isinstance(caption, str) else None,
                    "last_service": bool(payload.get("service_action")),
                }
        return result

    def chat_authors(self, chat_id):
        text_marks = ",".join("?" * len(TEXT_KINDS))
        with self.reading() as db:
            rows = db.execute(
                "SELECT message_id, kind, json_extract(payload,'$.sender_id') AS sender_id,"
                " json_extract(payload,'$.sender_observation.display_name') AS name,"
                " json_extract(payload,'$.sender_observation.username') AS username,"
                " coalesce(json_extract(payload,'$.sent_at'), source_at) AS sent_at"
                " FROM events WHERE chat_id=? AND message_id IS NOT NULL AND kind IN (" + text_marks + ")"
                " ORDER BY seq", (chat_id, *TEXT_KINDS)).fetchall()
            deleted = {r[0] for r in db.execute(
                "SELECT DISTINCT message_id FROM events WHERE chat_id=? AND kind='message.deleted'", (chat_id,))}
            missing = {r[0] for r in db.execute(
                "SELECT message_id FROM message_state_index WHERE chat_id=? AND missing=1",
                (chat_id,))} - deleted
            reacted = {r[0] for r in db.execute("SELECT m.message_id FROM message_state_index m WHERE m.chat_id=? AND m.edited=0 "
                                                "AND m.message_id IN (SELECT message_id FROM events WHERE chat_id=? AND "
                                                + REACTION_EDIT + ")", (chat_id, chat_id))}
        people, edited, owner = {}, set(), {}
        for row in rows:
            if row["kind"] == "message.edited" and row["message_id"] not in reacted:
                edited.add(row["message_id"])
            person = people.setdefault(row["sender_id"], {
                "id": row["sender_id"], "name": None, "username": None, "message_ids": set(),
                "first_message_at": None, "last_message_at": None})
            person["name"] = row["name"] or person["name"]
            person["username"] = row["username"] or person["username"]
            person["message_ids"].add(row["message_id"])
            owner.setdefault(row["message_id"], row["sender_id"])
            when = row["sent_at"]
            if when and (person["first_message_at"] is None or when < person["first_message_at"]):
                person["first_message_at"] = when
            if when and (person["last_message_at"] is None or when > person["last_message_at"]):
                person["last_message_at"] = when
        result = []
        for person in people.values():
            ids = person.pop("message_ids")
            person.update(messages=len(ids), deleted=len(ids & deleted), missing=len(ids & missing),
                          edited=sum(1 for i in ids & edited if owner.get(i) == person["id"]))
            result.append(person)
        result.sort(key=lambda p: (-p["messages"], -p["deleted"], str(p["id"])))
        return {"authors": result, "deleted_without_author": len(deleted - set(owner))}

    def last_message_id(self, chat_id):
        with self.reading() as db:
            row = db.execute("SELECT message_id FROM message_state_index INDEXED BY message_text WHERE chat_id=? "
                                  "AND text_seq IS NOT NULL ORDER BY message_id DESC LIMIT 1", (chat_id,)).fetchone()
        return row[0] if row else None

    def saved_message_ids(self, chat_id, message_ids):
        ids = sorted({m for m in message_ids if isinstance(m, int)})
        found = set()
        with self.reading() as db:
            for start in range(0, len(ids), 500):
                part = ids[start:start + 500]
                found.update(row[0] for row in db.execute(
                    "SELECT message_id FROM message_state_index WHERE chat_id=? AND text_seq IS NOT NULL "
                    "AND message_id IN (" + ",".join("?" * len(part)) + ")", (chat_id, *part)))
        return found

    def watchlist_hits(self, lowest, highest):
        with self.reading() as db:
            rows = db.execute(
                "SELECT json_extract(payload,'$.entry_id') AS entry_id,"
                "json_extract(payload,'$.record') AS record FROM events INDEXED BY event_kind "
                "WHERE kind='watchlist.hit' AND json_extract(payload,'$.record') BETWEEN ? AND ?",
                (lowest, highest)).fetchall()
        return {(row["entry_id"], row["record"]) for row in rows if isinstance(row["entry_id"], str)}

    def message_state(self, chat_id, message_id):
        with self.reading() as db:
            row = db.execute(
                "SELECT e.seq,e.hash,json_extract(e.payload,'$.text') AS text,"
                "json_extract(e.payload,'$.edited_at') AS edited_at,"
                "json_extract(e.payload,'$.outgoing') AS outgoing,json_extract(e.payload,'$.sent_at') AS sent_at,"
                "json_extract(e.payload,'$.raw.ttl_period') AS ttl_period,json_extract(e.payload,'$.source') AS source,"
                "json_extract(e.payload,'$.grouped_id') AS grouped_id,"
                "json_extract(e.payload,'$.public_page.withheld') AS withheld,"
                "e.payload,m.deleted,m.missing "
                "FROM message_state_index m LEFT JOIN events e ON e.seq=m.text_seq "
                "WHERE m.chat_id=? AND m.message_id=?", (chat_id, message_id)).fetchone()
        content = {key: row[key] for key in ("seq", "hash", "text", "edited_at", "outgoing", "sent_at", "ttl_period",
                                             "source", "grouped_id", "withheld", "payload")} if row and row["seq"] is not None else None
        if content:
            payload = json.loads(content.pop("payload"))
            content.update(observable=message_content.of_payload(payload), edited_at=message_content.edited_at(payload),
                           reactions=message_content.reaction_counts(payload.get("raw")))
            if later := self.last_reactions(chat_id, message_id, content["seq"]):
                content["reactions"] = message_content.reaction_counts(later.get("raw"))
                content["edited_at"] = later.get("edited_at", content["edited_at"])
            content["buttons"] = content["observable"]["buttons"]
        return {"content": content,
                "deleted": bool(row and row["deleted"]), "missing": bool(row and row["missing"])}

    def alive_message_ids(self, chat_id, below=None, limit=200, *, include_missing=False):
        where, params = "chat_id=? AND text_seq IS NOT NULL AND deleted=0", [chat_id]
        if not include_missing:
            where += " AND missing=0"
        index = "message_text" if include_missing else "message_alive"
        if below is not None:
            where += " AND message_id<?"
            params.append(below)
        with self.reading() as db:
            return [r[0] for r in db.execute(
                "SELECT message_id FROM message_state_index INDEXED BY " + index + " WHERE " + where +
                " ORDER BY message_id DESC LIMIT ?", (*params, limit))]

    def _chat_selection(self, chat_id, mode, author_id):
        where, params = "m.chat_id=?", [chat_id]
        if mode not in {"all", "deleted", "edited", "media", "missing"}:
            raise ValueError("Unknown message filter.")
        text_marks = ",".join("?" * len(TEXT_KINDS))
        related = "e.chat_id=m.chat_id AND e.message_id=m.message_id"
        if mode == "deleted":
            where += " AND m.deleted=1"
        elif mode == "missing":
            where += " AND m.missing=1 AND m.deleted=0"
        elif mode == "edited":
            where += (" AND (m.edited=1 OR EXISTS(SELECT 1 FROM events e WHERE " + related
                      + " AND e.kind IN (" + text_marks + ") AND json_extract(e.payload,'$.edited_at') IS NOT NULL "
                      "AND coalesce(json_extract(e.payload,'$.raw.edit_hide'),0)=0))")
            params.extend(TEXT_KINDS)
        elif mode == "media":
            where += (" AND EXISTS(SELECT 1 FROM events e WHERE " + related
                      + " AND ((e.kind IN (" + text_marks + ") AND json_extract(e.payload,'$.has_media')=1)"
                      + " OR (e.kind='media.saved' AND json_extract(e.payload,'$.media_sha256') IS NOT NULL)))")
            params.extend(TEXT_KINDS)
        if author_id is not None:
            where += (" AND (SELECT coalesce(json_extract(e.payload,'$.sender_id'),"
                      "json_extract(e.payload,'$.sender_observation.id')) FROM events e WHERE " + related
                      + " AND e.kind IN (" + text_marks + ") AND coalesce(json_extract(e.payload,'$.sender_id'),"
                      "json_extract(e.payload,'$.sender_observation.id')) IS NOT NULL ORDER BY e.seq LIMIT 1)=?")
            params.extend((*TEXT_KINDS, author_id))
        return where, params

    def _search_hits(self, db, chat_id, search):
        """Every message of one chat whose saved text contains the search, as a JSON list for json_each."""
        test = ("e.kind IN (" + ",".join("?" * len(TEXT_KINDS)) + ") AND instr(search_text("
                + message_text("e.payload") + "), ?)>0")
        values = (*TEXT_KINDS, search_text(search))
        candidate = self.read_index.candidate(search, text_only=True)
        if candidate is None:
            rows = db.execute("SELECT DISTINCT e.message_id FROM events e WHERE e.chat_id=? AND " + test,
                              (chat_id, *values))
        else:
            # The text index answers for every chat. CROSS JOIN keeps its hits as the outer loop, so the small
            # (chat, seq) index drops the other chats' hits before their records are read; otherwise SQLite may walk
            # the whole chat and test every message.
            rows = db.execute(
                "SELECT DISTINCT e.message_id FROM (SELECT rowid AS seq FROM event_text_search WHERE event_text_search"
                " MATCH ? UNION SELECT seq FROM events INDEXED BY event_text_nul WHERE " + NUL_PAYLOAD + ") AS hit"
                " CROSS JOIN events e INDEXED BY event_chat ON e.chat_id=? AND e.seq=hit.seq WHERE " + test,
                (candidate, chat_id, *values))
        return json.dumps([row[0] for row in rows if row[0] is not None])

    def _chat_page(self, db, chat_id, where, params, direction, count, search, hits):
        """The first `count` messages of the selection in `direction`.

        With a search, the next SEARCH_PROBE messages are checked one by one first: a common word fills the page there.
        Otherwise every hit of the chat is collected once into hits[0] and reused for the neighbouring pages."""
        order = " ORDER BY m.message_id " + direction + " LIMIT ?"
        if not search:
            return db.execute("SELECT m.* FROM message_state_index m WHERE " + where + order,
                              (*params, count)).fetchall()
        if hits[0] is None:
            window = db.execute("SELECT m.message_id FROM message_state_index m WHERE " + where + order,
                                (*params, SEARCH_PROBE)).fetchall()
            if not window:
                return []
            low, high = sorted((window[0][0], window[-1][0]))
            rows = db.execute(
                "SELECT m.* FROM message_state_index m WHERE " + where + " AND m.message_id BETWEEN ? AND ?"
                " AND EXISTS(SELECT 1 FROM events e WHERE e.chat_id=m.chat_id AND e.message_id=m.message_id AND e.kind IN ("
                + ",".join("?" * len(TEXT_KINDS)) + ") AND instr(search_text(" + message_text("e.payload") + "), ?)>0)"
                + order, (*params, low, high, *TEXT_KINDS, search_text(search), count)).fetchall()
            if len(rows) == count or len(window) < SEARCH_PROBE:
                return rows
            hits[0] = self._search_hits(db, chat_id, search)
        return db.execute("SELECT m.* FROM message_state_index m WHERE " + where
                          + " AND m.message_id IN (SELECT value FROM json_each(?))" + order,
                          (*params, hits[0], count)).fetchall()

    def chat_messages(self, chat_id, before_id=None, limit=60, *, after_id=None,
                      mode="all", search=None, author_id=None):
        if before_id is not None and after_id is not None:
            raise ValueError("Choose one message cursor.")
        if not 1 <= limit <= 200:
            raise ValueError("Limit must be 1–200.")
        marks = ",".join("?" * len(CHAT_KINDS))
        scope, scope_params = self._chat_selection(chat_id, mode, author_id)
        where, params = scope, list(scope_params)
        if before_id is not None:
            where += " AND m.message_id<?"
            params.append(before_id)
        if after_id is not None:
            where += " AND m.message_id>?"
            params.append(after_id)
        direction = "ASC" if after_id is not None else "DESC"
        hits = [None]
        with self.reading() as db:
            states = {r["message_id"]: r for r in self._chat_page(db, chat_id, where, params, direction, limit, search, hits)}
            ids = list(states)
            if not ids:
                return {"messages": [], "next_before": None, "next_after": None}
            older = self._chat_page(db, chat_id, scope + " AND m.message_id<?", (*scope_params, min(ids)), "DESC", 1,
                                    search, hits)
            newer = self._chat_page(db, chat_id, scope + " AND m.message_id>?", (*scope_params, max(ids)), "ASC", 1,
                                    search, hits)
            rows = db.execute(
                "SELECT seq, hash, observed_at, source_at, kind, message_id, payload FROM events"
                " WHERE chat_id=? AND message_id IN (" + ",".join("?" * len(ids)) + ") AND kind IN (" + marks + ")"
                " ORDER BY +seq", (chat_id, *ids, *CHAT_KINDS)).fetchall()
            slots = ",".join("?" * len(ids))
            outcomes = {r["message_id"]: (r["kind"], json.loads(r["payload"])) for r in db.execute(
                "SELECT message_id, kind, payload FROM events WHERE chat_id=? AND message_id IN (" + slots + ")"
                " AND kind IN ('media.skipped','media.failed','media.retry') ORDER BY +seq", (chat_id, *ids))}
            reacted = {r["message_id"]: (r["seq"], json.loads(r["payload"])) for r in db.execute(
                "SELECT message_id, seq, payload FROM events WHERE chat_id=? AND message_id IN (" + slots + ")"
                " AND kind='reaction.snapshot' ORDER BY +seq", (chat_id, *ids))}
            copies = {}
            for row in db.execute("SELECT message_id, payload FROM events WHERE chat_id=? AND message_id IN (" + slots + ")"
                                  " AND kind='link.copied' ORDER BY +seq", (chat_id, *ids)):
                payload = json.loads(row["payload"])
                copies.setdefault(row["message_id"], []).append(
                    {"url": payload["url"], "service": payload["service"], "copy_url": payload["copy_url"]})
            domains = {}
            for row in db.execute("SELECT message_id, payload FROM events WHERE chat_id=? AND message_id IN (" + slots + ")"
                                  " AND kind='domain.facts' ORDER BY +seq", (chat_id, *ids)):
                payload = json.loads(row["payload"])
                domains.setdefault(row["message_id"], []).append({name: payload.get(name) for name in (
                    "domain", "registered", "registered_at", "registrar", "abuse_email", "abuse_phone", "contact",
                    "name_servers", "asked_at")})
            queued = {r[0] for r in db.execute(
                "SELECT message_id FROM media_jobs WHERE chat_id=? AND message_id IN (" + slots + ")"
                " AND state IN ('queued','retry')", (chat_id, *ids))}
        messages = {}
        for row in rows:
            payload = json.loads(row["payload"])
            item = messages.setdefault(row["message_id"], {
                "message_id": row["message_id"], "first_seq": row["seq"],
                "reference": {"event_hash": row["hash"], "seq": row["seq"], "kind": row["kind"]}, "sender": None, "sent_at": None,
                "reply_to": None, "reply_to_chat": None, "has_media": False, "service_action": None, "service_title": None, "grouped_id": None,
                "versions": [], "current_version": None, "media": [], "deleted": False, "deleted_observed_at": None,
                "missing": False, "missing_observed_at": None, "auto_deleted": False,
                "telegram_edited_at": None, "from_scheduled": False, "origins": [], "details": {}})
            kind = row["kind"]
            if kind in GONE_KINDS and isinstance(payload.get("auto_delete"), dict) and payload["auto_delete"].get("expected"):
                item["auto_deleted"] = True
            if kind in TEXT_KINDS:
                current = row["seq"] == states[row["message_id"]]["text_seq"]
                if current:
                    item["missing"], item["missing_observed_at"], item["auto_deleted"] = False, None, False
                observed = payload.get("sender_observation") or {}
                if item["sender"] is None and (payload.get("sender_id") is not None or observed):
                    item["sender"] = {"id": payload.get("sender_id", observed.get("id")),
                                      "name": observed.get("display_name"), "username": observed.get("username")}
                item["sent_at"] = item["sent_at"] or payload.get("sent_at") or row["source_at"]
                item["reply_to"] = item["reply_to"] or payload.get("reply_to_message_id")
                item["reply_to_chat"] = item["reply_to_chat"] or reply_chat(payload, chat_id)
                item["has_media"] = item["has_media"] or bool(payload.get("has_media"))
                item["service_action"] = item["service_action"] or payload.get("service_action")
                action = (payload.get("raw") or {}).get("action")
                if isinstance(action, dict) and isinstance(action.get("title"), str) and action["title"]:
                    item["service_title"] = item["service_title"] or action["title"][:200]
                item["grouped_id"] = item["grouped_id"] or payload.get("grouped_id")
                item["telegram_edited_at"] = message_content.edited_at(payload) or item["telegram_edited_at"]
                item["from_scheduled"] = item["from_scheduled"] or bool((payload.get("raw") or {}).get("from_scheduled"))
                shown = message_details.details(payload.get("raw"))
                picked = {key: shown[key] for key in ("forwarded_from", "reactions", "views", "forwards", "via_bot_id", "author") if key in shown}
                kept = {key: value for key, value in (shown.get("media_info") or {}).items()
                        if key in ("sticker_emoji", "poll", "location", "contact", "dice")}
                media_info = shown.get("media_info") or {}
                if media_info.get("kind") == "MessageMediaWebPage":
                    kept.update({key: media_info[key] for key in ("url", "site_name", "title") if key in media_info})
                if kept:
                    picked["media_info"] = kept
                item["details"] = picked or item["details"]
                origin = {"message.new": "live", "message.snapshot": "history", "message.edited": "edit",
                          "message.recovered": "recheck"}[kind]
                if origin not in item["origins"]:
                    item["origins"].append(origin)
                text, buttons = payload.get("text") or "", keyboard.of_payload(payload)
                observable = message_content.of_payload(payload)
                content_hash = hashlib.sha256(canonical(observable)).hexdigest()
                version = {"text": text, "buttons": buttons, "observed_at": row["observed_at"], "event_hash": row["hash"],
                           "entities": observable["entities"], "content_hash": content_hash,
                           "edited_at": message_content.edited_at(payload), "kind": kind, "seq": row["seq"],
                           "matches_search": bool(search and search_text(search) in search_text(text))}
                if current:
                    item["current_version"] = version
                if not item["versions"] or item["versions"][-1]["content_hash"] != content_hash \
                        or item["versions"][-1]["edited_at"] != version["edited_at"]:
                    item["versions"].append(version)
                elif current:
                    item["versions"][-1] = version
            elif kind == "message.deleted":
                item["deleted"] = True
                item["deleted_observed_at"] = item["deleted_observed_at"] or row["observed_at"]
            elif kind == "message.missing_on_recheck":
                item["missing"] = True
                item["missing_observed_at"] = item["missing_observed_at"] or row["observed_at"]
            elif payload.get("media_sha256"):
                item["media"].append({"sha256": payload["media_sha256"], "mime_type": payload.get("mime_type"),
                                      "name": payload.get("original_name"), "size": payload.get("size")})
        unnamed = {m["sender"]["id"] for m in messages.values()
                   if m["sender"] and not m["sender"]["name"] and type(m["sender"]["id"]) is int}
        if unnamed:
            with self.reading() as db:
                known = observed_names(db, chat_id, unnamed)
            for item in messages.values():
                names = known.get(item["sender"]["id"]) if item["sender"] and not item["sender"]["name"] else None
                if names:
                    found = next((n for n in reversed(names) if n["seq"] <= item["first_seq"]), names[0])
                    item["sender"].update(name=found["name"], username=item["sender"]["username"] or found["username"])
        result = []
        for item in sorted(messages.values(), key=lambda m: m["message_id"]):
            item["captured"] = bool(item["versions"])
            current = item["current_version"]
            item["text"] = current["text"] if current else None
            item["buttons"] = current["buttons"] if current else None
            item["missing"] = bool(states[item["message_id"]]["missing"])
            item["edited"] = bool(states[item["message_id"]]["edited"] or item["telegram_edited_at"])
            newer_reactions = reacted.get(item["message_id"])
            if newer_reactions and current and newer_reactions[0] > current["seq"]:
                shown = message_details.details(newer_reactions[1].get("raw")).get("reactions")
                item["details"] = {**{k: v for k, v in item["details"].items() if k != "reactions"},
                                   **({"reactions": shown} if shown else {})}
            item["link_copies"] = copies.get(item["message_id"], [])
            item["domain_facts"] = domains.get(item["message_id"], [])
            outcome = outcomes.get(item["message_id"])
            item["file"] = ({"state": "saved"} if item["media"] else {"state": "queued"} if item["message_id"] in queued
                            else {"state": outcome[0].removeprefix("media."), "kind": outcome[0],
                                  "reason": outcome[1].get("reason"), "error_type": outcome[1].get("error_type")}
                            if outcome else None) if item["has_media"] or item["media"] else None
            result.append(item)
        return {"messages": result, "next_before": min(ids) if older else None,
                "next_after": max(ids) if newer else None}

    def events_after(self, seq, limit):
        with self.reading() as db:
            return [self.decode(r) for r in db.execute(
                "SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT ?", (seq, limit))]

    def counts_since(self, observed_at, kinds):
        with self.reading() as db:
            return {(r[0], r[1]): r[2] for r in db.execute(
                "SELECT chat_id, kind, count(*) FROM events WHERE observed_at>=? AND kind IN ("
                + ",".join("?" * len(kinds)) + ") GROUP BY chat_id, kind", (observed_at, *kinds))}

    def media_saved_after(self, seq):
        with self.reading() as db:
            return [(r[0], r[1]) for r in db.execute(
                "SELECT seq, json_extract(payload,'$.media_sha256') FROM events WHERE kind IN ("
                + ",".join("?" * len(STORED_MEDIA_KINDS)) + ") AND seq>? ORDER BY seq",
                (*STORED_MEDIA_KINDS, seq)) if r[1]]

    def media_in_chats(self, sha256, chat_ids):
        marks, kinds = ",".join("?" * len(chat_ids)), MEDIA_KINDS + ("webapp.file",)
        with self.reading() as db:
            return db.execute(
                "SELECT 1 FROM events WHERE kind IN (" + ",".join("?" * len(kinds)) + ") AND chat_id IN (" + marks + ")"
                " AND json_extract(payload,'$.media_sha256')=? LIMIT 1",
                (*kinds, *sorted(chat_ids), sha256)).fetchone() is not None

    def stored_media(self, identity):
        if not identity:
            return None
        with self.reading() as db:
            row = db.execute("SELECT sha256,bytes,seq FROM media_identity_index WHERE identity=?",
                             (identity,)).fetchone()
        return dict(row) if row else None

    def account_loss_statement(self, since=None):
        with self.reading() as db:
            row = db.execute(
                "SELECT seq,hash,observed_at,payload FROM events WHERE kind='coverage.gap' AND observed_at>=? "
                "AND json_extract(payload,'$.reason')='authorization_required' ORDER BY seq DESC LIMIT 1",
                (since or "",)).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload"])
        return {"cause": payload.get("cause"), "telegram_error": payload.get("telegram_error"),
                "operation": payload.get("operation"), "observed_at": row["observed_at"],
                "meaning": payload.get("meaning"), "journal_record": {"seq": row["seq"], "hash": row["hash"]}}

    def sender_in_chats(self, sender_id, chat_ids):
        marks = ",".join("?" * len(chat_ids))
        with self.reading() as db:
            return db.execute(
                "SELECT 1 FROM events WHERE chat_id IN (" + marks + ") AND message_id IS NOT NULL"
                " AND json_extract(payload,'$.sender_id')=? LIMIT 1", (*sorted(chat_ids), sender_id)).fetchone() is not None

    def events(self, chat_id=None, message_id=None, kind=None, before=None, limit=100, search=None, chat_ids=None,
               *, since=None, until=None, message_min=None, message_max=None, timeout_s=None,
               text_only=False, message_only=False, hide_system=False, after=None, hide_admin=False):
        source, order, where, params = self._event_selection(
            chat_id, message_id, kind, before, search, chat_ids, since=since, until=until,
            message_min=message_min, message_max=message_max, text_only=text_only,
            message_only=message_only, hide_system=hide_system, after=after, hide_admin=hide_admin)
        sql = "SELECT events.* FROM " + source + where + " ORDER BY " + order
        sql += " ASC LIMIT ?" if after is not None else " DESC LIMIT ?"
        records = [self.decode(r) for r in self.bounded_read(sql, [*params, limit], timeout_s)]
        return list(reversed(records)) if after is not None else records

    def coverage_records(self, chat_id, kinds, *, since=None, until=None, hide_admin=False, limit=2000, timeout_s=2):
        where = ["kind IN (" + ",".join("?" * len(kinds)) + ")", "(chat_id=? OR chat_id IS NULL)"]
        params = [*kinds, chat_id]
        if hide_admin:
            where.append(ADMIN_RECORDS)
        for comparison, value in (("observed_at>=?", since), ("observed_at<=?", until)):
            if value is not None:
                where.append(comparison)
                params.append(value.astimezone(timezone.utc).isoformat(timespec="milliseconds"))
        rows = self.bounded_read(
            "SELECT seq,kind,chat_id,observed_at,json_extract(payload,'$.reason') AS reason,"
            "json_extract(payload,'$.previous_observation.observed_at') AS previous FROM events INDEXED BY event_kind WHERE "
            + " AND ".join(where) + " ORDER BY seq DESC LIMIT ?", [*params, limit + 1], timeout_s)
        records = []
        for row in reversed(rows[:limit]):
            payload = {}
            if row["reason"] is not None:
                payload["reason"] = row["reason"]
            if row["previous"] is not None:
                payload["previous_observation"] = {"observed_at": row["previous"]}
            records.append({"seq": row["seq"], "kind": row["kind"], "chat_id": row["chat_id"],
                            "observed_at": row["observed_at"], "payload": payload})
        return {"events": records, "limited": len(rows) > limit}

    def group_counts(self, groups, *, chat_ids=None, hide_system=False, hide_admin=False):
        counts = {kind: total for kind, total in self.stats(chat_ids)["counts"].items()
                  if not (hide_admin and kind.startswith(("access.", "profile.")))
                  and not (hide_system and kind in ("collector.heartbeat", "host.state"))}
        uncertain = hide_system and counts.get("media.skipped", 0) > 0
        result = {"*": None if uncertain else sum(counts.values())}
        narrowed = self.change_counts(chat_ids, counts) if any(group in NARROWED for group in groups) else {}
        for group in groups:
            if group in NARROWED:
                result[group] = narrowed[group]
                continue
            matches = JOURNAL_KIND_GROUPS.get(group, (group,))
            kinds = [kind for kind in counts if any(kind.startswith(m) if m.endswith(".") else kind == m for m in matches)]
            result[group] = None if uncertain and "media.skipped" in kinds else sum(counts[kind] for kind in kinds)
        return result

    def change_counts(self, chat_ids=None, counts=None):
        """Edits without the updates that only carried reactions, and deletions without those of auto-delete timers."""
        counts = self.stats(chat_ids)["counts"] if counts is None else counts
        chats = "" if chat_ids is None else " AND chat_id IN (" + ",".join("?" * len(chat_ids)) + ")"
        params = [] if chat_ids is None else sorted(chat_ids)
        with self.reading() as db:
            reacted, timed = (db.execute("SELECT count(*) FROM events INDEXED BY " + index + " WHERE " + rule + chats,
                                         params).fetchone()[0]
                              for index, rule in (("event_reaction_edit", REACTION_EDIT),
                                                  ("event_timer_removal", TIMER_REMOVAL)))
        return {"edits": counts.get("message.edited", 0) - reacted,
                "reactions": counts.get("reaction.snapshot", 0) + reacted,
                "deletions": sum(counts.get(kind, 0) for kind in GONE_KINDS) - timed, "timer_deletions": timed}

    def daily_changes(self, since):
        """Messages, edits and deletions of each day. Only a day whose records do not stand in one row, because the
        clock was set back, needs the records themselves; otherwise the indexes are enough."""
        groups = {"message.new": "messages", "message.snapshot": "messages", "message.recovered": "messages",
                  "message.edited": "edits", "message.deleted": "deletions", "message.missing_on_recheck": "deletions"}
        kinds, series = "kind IN (" + ",".join("?" * len(groups)) + ")", {}
        with self.reading() as db:
            days = db.execute("SELECT substr(observed_at,1,10),min(seq),max(seq),count(*) FROM events "
                              "INDEXED BY event_observed WHERE observed_at>=? GROUP BY 1 ORDER BY 1", (since,)).fetchall()
            if any(last - first + 1 != count for _, first, last, count in days):
                rows = db.execute(
                    "SELECT substr(observed_at,1,10),kind,count(*) FROM events WHERE observed_at>=? AND " + kinds
                    + " AND NOT (" + REACTION_EDIT + ") AND NOT (" + TIMER_REMOVAL + ") GROUP BY 1,2",
                    (since, *groups)).fetchall()
            else:
                rows = [(day, *row) for day, first, last, _ in days for row in db.execute(
                    "SELECT kind,count(*) FROM events INDEXED BY event_kind WHERE " + kinds
                    + " AND seq BETWEEN ? AND ? GROUP BY 1", (*groups, first, last))]
                starts = [first for _, first, _, _ in days]
                for index, rule, kind in (("event_reaction_edit", REACTION_EDIT, "message.edited"),
                                          ("event_timer_removal", TIMER_REMOVAL, "message.deleted")):
                    rows += [(days[bisect_right(starts, seq) - 1][0], kind, -1) for seq, in db.execute(
                        "SELECT seq FROM events INDEXED BY " + index + " WHERE " + rule + " AND seq BETWEEN ? AND ?",
                        (days[0][1], days[-1][2]))] if days else []
        for day, kind, count in rows:
            series.setdefault(day, {"day": day, "messages": 0, "edits": 0, "deletions": 0})[groups[kind]] += count
        return [series[day] for day in sorted(series) if any(series[day][name] for name in ("messages", "edits", "deletions"))]

    def last_reactions(self, chat_id, message_id, after):
        """The newest reactions recorded for a message since the given copy of it was saved."""
        with self.reading() as db:
            row = db.execute("SELECT payload FROM events WHERE chat_id=? AND message_id=? AND kind='reaction.snapshot' "
                             "AND seq>? ORDER BY seq DESC LIMIT 1", (chat_id, message_id, after)).fetchone()
        return json.loads(row["payload"]) if row else None

    def count_events(self, *, timeout_s=2, **filters):
        source, _, where, params = self._event_selection(**filters)
        return self.bounded_read("SELECT count(*) FROM " + source + where, params, timeout_s)[0][0]

    def _event_selection(self, chat_id=None, message_id=None, kind=None, before=None, search=None, chat_ids=None,
                         *, since=None, until=None, message_min=None, message_max=None,
                         text_only=False, message_only=False, hide_system=False, after=None, hide_admin=False):
        filters, params = [], []
        source, order = "events", "seq"
        if hide_admin:
            filters.append(ADMIN_RECORDS)
        if chat_ids is not None:
            filters.append("chat_id IN (" + ",".join("?" * len(chat_ids)) + ")")
            params.extend(sorted(chat_ids))
        for key, value in (("chat_id", chat_id), ("message_id", message_id)):
            if value is not None:
                filters.append(key + "=?")
                params.append(value)
        if kind:
            groups = JOURNAL_KIND_GROUPS
            kinds = list(dict.fromkeys(value.strip() for value in kind.split(",") if value.strip()))
            choices, named, values = [], [], []
            for value in kinds:
                matches = groups.get(value, (value,))
                # "media." stands for every kind between "media." and "media/", the next character.
                rule = " OR ".join("(kind>=? AND kind<?)" if match.endswith(".") else "kind=?" for match in matches)
                bounds = [bound for match in matches
                          for bound in ((match, match[:-1] + "/") if match.endswith(".") else (match,))]
                named.append(rule)
                values.extend(bounds)
                if value in NARROWED:
                    choices.append(NARROWED[value])
                else:
                    choices.append(rule)
                    params.extend(bounds)
            if choices:
                filters.append("(" + " OR ".join(choices) + ")")
            if choices and message_id is None and not search and "reactions" not in kinds:
                with self.reading() as db:
                    total = db.execute("SELECT coalesce(sum(total),0) FROM event_kind_counts WHERE " + " OR ".join(named),
                                       values).fetchone()[0]
                if total < RARE_KINDS:
                    source = "events NOT INDEXED"
                    filters.append("seq IN (SELECT seq FROM events INDEXED BY event_kind WHERE " + " OR ".join(named) + ")")
                    params.extend(values)
        if hide_system:
            filters.append("kind NOT IN ('collector.heartbeat','host.state') AND NOT "
                           "(kind='media.skipped' AND COALESCE(json_extract(payload,'$.reason'),'')='media download disabled')")
        if before is not None:
            filters.append("seq<?")
            params.append(before)
        if after is not None:
            filters.append("seq>?")
            params.append(after)
        if search:
            candidate = self.read_index.candidate(search, text_only=text_only)
            if candidate is not None:
                table = "event_text_search" if text_only else "event_payload_search"
                if text_only:
                    source = ("(SELECT rowid FROM event_text_search WHERE event_text_search MATCH ? "
                              "UNION SELECT seq AS rowid FROM events INDEXED BY event_text_nul WHERE "
                              + NUL_PAYLOAD + ") AS candidates JOIN events ON events.seq=candidates.rowid")
                    order = "candidates.rowid"
                    params.insert(0, candidate)
                else:
                    source = table + " JOIN events ON events.seq=" + table + ".rowid"
                    order = table + ".rowid"
                    filters.append(table + " MATCH ?")
                    params.append(candidate)
            value = message_text("payload") if text_only else "payload"
            filters.append("instr(search_text(" + value + "), ?)>0")
            params.append(search_text(search))
        if message_only:
            filters.append("kind IN (" + ",".join("?" * len(CHAT_KINDS)) + ")")
            params.extend(CHAT_KINDS)
        for comparison, value in (("observed_at>=?", since), ("observed_at<=?", until)):
            if value is not None:
                filters.append(comparison)
                params.append(value.astimezone(timezone.utc).isoformat(timespec="milliseconds"))
        for comparison, value in (("message_id>=?", message_min), ("message_id<=?", message_max)):
            if value is not None:
                filters.append(comparison)
                params.append(value)
        return source, order, " WHERE " + " AND ".join(filters) if filters else "", params

    def archive_chats(self, offset, limit, chat_ids):
        sql = ("WITH known AS (SELECT chat_id,title,kind,enabled FROM targets UNION ALL "
               "SELECT chat_id,NULL,NULL,0 FROM known_chat_index "
               "WHERE chat_id NOT IN (SELECT chat_id FROM targets)) SELECT * FROM known")
        params = []
        if chat_ids is not None:
            sql += " WHERE chat_id IN (" + ",".join("?" * len(chat_ids)) + ")"
            params.extend(sorted(chat_ids))
        sql += " ORDER BY chat_id LIMIT ? OFFSET ?"
        return [dict(r) for r in self.bounded_read(sql, [*params, limit, offset], 3)]

    def bounded_read(self, sql, params, timeout_s):
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        with self.reading() as db:
            if deadline is None:
                return db.execute(sql, params).fetchall()
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            try:
                return db.execute(sql, params).fetchall()
            except sqlite3.OperationalError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Archive search timed out. Narrow the query.") from None
                raise exc
            finally:
                db.set_progress_handler(None, 0)

    def all_events(self):
        with self.reading() as db:
            return [self.decode(r) for r in db.execute("SELECT * FROM events ORDER BY seq")]

    @contextmanager
    def snapshot(self, through=None):
        connection = sqlite3.connect(self.root / "journal.sqlite3")
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        try:
            if through is None:
                head = connection.execute("SELECT seq,hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            else:
                head = connection.execute("SELECT seq,hash FROM events WHERE seq<=? ORDER BY seq DESC LIMIT 1",
                                          (int(through),)).fetchone()
            yield JournalSnapshot(connection, dict(head) if head else None, through)
        finally:
            connection.rollback()
            connection.close()

    def verify(self, public_key, progress=None):
        from .verify import verify_events, verify_checkpoint
        retained = self.retained_checkpoint()
        with self.snapshot() as snapshot:
            events = snapshot.events()
            if progress is not None:
                progress.update(checked=0, total=snapshot.head["seq"] if snapshot.head else 0)
                events = (progress.update(checked=event["seq"]) or event for event in events)
            result = verify_events(events, public_key)
            if retained:
                verify_checkpoint(retained, public_key, result["events"], snapshot.hash_at)
            return result

    def verify_since_checkpoint(self, public_key):
        """Startup check: the signed retained checkpoint and every record after it are verified in full.
        Records before the checkpoint are fixed by its signed head hash; exports and the Verify action
        still recompute the whole chain before anything is packaged."""
        retained = self.retained_checkpoint()
        if not retained:
            return self.verify(public_key)
        from .verify import EventChain, verify_checkpoint
        with self.snapshot() as snapshot:
            verify_checkpoint(retained, public_key, snapshot.head["seq"] if snapshot.head else 0, snapshot.hash_at)
            statement = retained["statement"]
            chain = EventChain(public_key)
            chain.count, chain.previous = statement["event_count"], statement["head_hash"]
            rows = snapshot.connection.execute("SELECT * FROM events WHERE seq>? ORDER BY seq", (chain.count,))
            return chain.run(self.decode(row) for row in rows)

    def retained_checkpoint(self):
        path = self.root / "checkpoints" / "latest.json"
        return json.loads(path.read_bytes()) if path.exists() else None

    def media_stats(self, chat_ids=None):
        clause = " WHERE chat_id IN (" + ",".join("?" * len(chat_ids)) + ")" if chat_ids is not None else ""
        with self.reading() as db:
            return {r[0]: r[1] for r in db.execute(
                "SELECT state,count(*) FROM media_jobs" + clause + " GROUP BY state", sorted(chat_ids or []))}

    def media_oldest(self, chat_ids=None):
        clause = " AND j.chat_id IN (" + ",".join("?" * len(chat_ids)) + ")" if chat_ids is not None else ""
        with self.reading() as db:
            row = db.execute(
                "SELECT min(e.observed_at) FROM media_jobs j JOIN events e ON e.seq=j.message_event "
                "WHERE j.state IN ('queued','retry','running')" + clause, sorted(chat_ids or [])).fetchone()
        return row[0]

    @staticmethod
    def priority_filter(filters, params, min_priority, max_priority, expedited):
        bounds = []
        for operator, value in ((">=", min_priority), ("<=", max_priority)):
            if value is not None:
                bounds.append("j.priority" + operator + "?")
                params.append(value)
        if bounds:
            filters.append("(" + " AND ".join(bounds) + (" OR j.expedite=1)" if expedited else ")"))

    def expedite_media(self, chat_id, message_id):
        with self.transaction():
            return self.db.execute("UPDATE media_jobs SET expedite=1,next_attempt=0 WHERE chat_id=? AND message_id=? "
                                   "AND state IN ('queued','retry')", (chat_id, message_id)).rowcount

    def claim_media(self, account_id, now=None, *, min_priority=None, max_priority=None, history_run=None,
                    allow_takeout=False, exclude_history_run=None, expedited=False, exclude_active=False):
        filters, params = [], [account_id, time.time() if now is None else now]
        if exclude_active:
            filters.append("(j.transfer_key IS NULL OR NOT EXISTS (SELECT 1 FROM media_jobs a "
                           "WHERE a.account_id=j.account_id AND a.transfer_key=j.transfer_key AND a.state='running'))")
        if not allow_takeout:
            filters.append("NOT EXISTS (SELECT 1 FROM events e WHERE e.seq=j.message_event "
                           "AND json_extract(e.payload,'$.acquisition.source_mode')='takeout')")
        if history_run is not None:
            filters.append("EXISTS (SELECT 1 FROM history_items h WHERE h.message_event=j.message_event AND h.run_id=?)")
            params.append(history_run)
        if exclude_history_run is not None:
            filters.append("NOT EXISTS (SELECT 1 FROM history_items h WHERE h.message_event=j.message_event "
                           "AND h.run_id=?)")
            params.append(exclude_history_run)
        self.priority_filter(filters, params, min_priority, max_priority, expedited)
        with self.transaction():
            row = self.db.execute(
                "SELECT j.* FROM media_jobs j JOIN targets t USING(chat_id) "
                "WHERE j.account_id=? AND t.enabled=1 AND j.state IN ('queued','retry') "
                "AND j.next_attempt<=? " + ("AND " + " AND ".join(filters) if filters else "") +
                " ORDER BY j.expedite DESC,j.priority,j.message_event LIMIT 1", params).fetchone()
            if not row:
                return None
            self.db.execute("UPDATE media_jobs SET state='running',attempts=attempts+1 WHERE message_event=?",
                            (row["message_event"],))
            job = dict(row)
            job["attempts"] += 1
            return job

    def next_history_media_attempt(self, account_id, run_id, *, min_priority=None, max_priority=None, expedited=False):
        filters, params = [], [run_id, account_id]
        self.priority_filter(filters, params, min_priority, max_priority, expedited)
        with self.reading() as db:
            return db.execute("SELECT min(j.next_attempt) FROM media_jobs j "
                "JOIN history_items h ON h.message_event=j.message_event JOIN targets t USING(chat_id) "
                "WHERE h.run_id=? AND j.account_id=? AND t.enabled=1 AND j.state IN ('queued','retry')"
                + (" AND " + " AND ".join(filters) if filters else ""), params).fetchone()[0]

    def clear_media_queue(self, through_seq):
        if type(through_seq) is not int or not 0 <= through_seq < 2**53:
            raise ValueError("Invalid queue cutoff")
        with self.transaction():
            rows = self.db.execute(
                "SELECT message_event,chat_id,message_id FROM media_jobs "
                "WHERE state IN ('queued','retry') AND message_event<=? ORDER BY message_event",
                (through_seq,)).fetchall()
            for row in rows:
                self.append("media.skipped", {"message_event": row["message_event"],
                                              "reason": "waiting download cancelled by operator",
                                              **self.ephemeral_outcome(row["message_event"], "not_saved")},
                            row["chat_id"], row["message_id"])
            self.db.execute("UPDATE media_jobs SET state='cancelled',next_attempt=0,last_error='operator_cancelled' "
                            "WHERE state IN ('queued','retry') AND message_event<=?", (through_seq,))
            return len(rows)

    def recover_media(self):
        with self.transaction():
            count = self.db.execute("SELECT count(*) FROM media_jobs WHERE state='running'").fetchone()[0]
            if count:
                self.db.execute("UPDATE media_jobs SET state='retry',next_attempt=0,"
                                "last_error='interrupted' WHERE state='running'")
                self.append("media.recovered", {"jobs": count, "reason": "previous attempt interrupted"})
            return count

    def unclean_stop(self):
        with self.reading() as db:
            started = db.execute("SELECT max(seq) FROM events WHERE kind='process.started'").fetchone()[0]
            stopped = db.execute("SELECT max(seq) FROM events WHERE kind='process.stopped'").fetchone()[0]
        return started if started is not None and (stopped is None or stopped < started) else None

    def reconcile_saved_media(self, after_seq, remote=frozenset()):
        with self.reading() as db:
            rows = db.execute(
                "SELECT e.seq,e.chat_id,e.message_id,e.payload FROM events e JOIN media_jobs j "
                "ON j.message_event=json_extract(e.payload,'$.message_event') "
                "WHERE e.kind='media.saved' AND e.seq>? AND j.state='done' ORDER BY e.seq", (after_seq,)).fetchall()
        media, damaged, checked, found = self.root / "media", self.root / "media-damaged", {}, []
        for seq, chat_id, message_id, raw in rows:
            payload = json.loads(raw)
            digest, size = payload.get("media_sha256"), payload.get("size")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or digest in remote:
                continue
            if digest not in checked:
                path = media / digest
                if path.is_symlink() or not path.is_file():
                    checked[digest] = ("absent", None)
                elif path.stat().st_size != size:
                    checked[digest] = ("different_size", path)
                else:
                    with path.open("rb") as stream:
                        same = hashlib.file_digest(stream, "sha256").hexdigest() == digest
                    checked[digest] = (None, None) if same else ("different_bytes", path)
                problem, path = checked[digest]
                if path is not None:
                    damaged.mkdir(exist_ok=True)
                    kept = damaged / (digest + "." + str(seq))
                    path.replace(kept)
                    checked[digest] = (problem, kept)
            problem, kept = checked[digest]
            if problem is None:
                continue
            with self.transaction():
                self.db.execute("UPDATE media_jobs SET state='retry',next_attempt=0,last_error='missing_after_restart' "
                                "WHERE message_event=? AND state='done'", (payload.get("message_event"),))
                found.append(self.append("media.missing_after_restart", {
                    "message_event": payload.get("message_event"), "media_event": seq, "media_sha256": digest,
                    "size": size, "found": problem, "kept_as": kept.relative_to(self.root).as_posix() if kept else None,
                    "action": "download_again",
                    "meaning": "The previous collector process ended without an orderly stop. This attachment was "
                               "recorded as saved, but its file is missing or its bytes do not match the recorded "
                               "SHA-256. Its download is queued again; differing bytes are kept apart."},
                    chat_id, message_id))
        return found

    def ephemeral_outcome(self, message_event, status):
        from . import ephemeral
        with self.reading() as db:
            row = db.execute("SELECT payload FROM events WHERE seq=?", (message_event,)).fetchone()
        original = json.loads(row[0]) if row else {}
        facts = original.get("ephemeral_media") or ephemeral.describe((original.get("raw") or {}).get("media"))
        return ephemeral.outcome(facts, status) if facts else {}

    def finish_media(self, job, state, payload, delay=0):
        if state not in ("done", "hashed", "retry", "failed", "skipped"):
            raise ValueError("Invalid media outcome")
        payload = {**payload, **self.ephemeral_outcome(job["message_event"], {
            "done": "saved", "hashed": "hashed", "retry": "retry"}.get(state, "not_saved"))}
        with self.transaction():
            self.append({"done": "media.saved", "hashed": "media.hashed", "retry": "media.retry", "failed": "media.failed",
                         "skipped": "media.skipped"}[state],
                        {"message_event": job["message_event"], "attempt": job["attempts"], **payload},
                        job["chat_id"], job["message_id"])
            self.db.execute("UPDATE media_jobs SET state=?,next_attempt=?,last_error=? WHERE message_event=?",
                            (state, time.time() + delay, payload.get("error_type"), job["message_event"]))

    def stats(self, chat_ids=None):
        with self.reading() as db:
            if chat_ids is None:
                rows = db.execute("SELECT kind,total FROM event_kind_counts")
            else:
                rows = db.execute("SELECT kind,sum(total) FROM chat_event_kind_counts "
                                  "WHERE chat_id IN (" + ",".join("?" * len(chat_ids)) + ") GROUP BY kind",
                                  sorted(chat_ids))
            counts = {r[0]: r[1] for r in rows}
            tail = db.execute("SELECT seq,hash,observed_at FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return {"counts": counts, "total": sum(counts.values()), "head": dict(tail) if tail else None}

    def sequence_batch(self, batch_id):
        """The coverage.sequence record written for an update-sequence batch, None when the journal holds only the
        batch's gap closures, False when it holds nothing of the batch."""
        with self.reading() as db:
            rows = db.execute("SELECT seq,kind FROM events WHERE kind IN ('coverage.sequence','coverage.gap_closed') "
                              "AND json_extract(payload,'$.batch')=? ORDER BY seq", (batch_id,)).fetchall()
        if not rows:
            return False
        return next((row[0] for row in rows if row[1] == "coverage.sequence"), None)

    def get_setting(self, key, default=None):
        if key in CHAT_SETTINGS:
            values = self.chat_settings(key)
            return {str(chat_id): value for chat_id, value in values.items()} if values else default
        with self.reading() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        with self.transaction():
            if key in CHAT_SETTINGS:
                self.db.execute("DELETE FROM chat_settings WHERE name=?", (key,))
                self.db.executemany("INSERT INTO chat_settings VALUES (?,?,?)", chat_rows(key, value))
            else:
                self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))

    def chat_setting(self, name, chat_id, default=None):
        with self.reading() as db:
            row = db.execute("SELECT value FROM chat_settings WHERE name=? AND chat_id=?", (name, chat_id)).fetchone()
        return json.loads(row[0]) if row else default

    def chat_settings(self, name):
        with self.reading() as db:
            return {row[0]: json.loads(row[1])
                    for row in db.execute("SELECT chat_id,value FROM chat_settings WHERE name=?", (name,))}

    def set_chat_settings(self, name, values):
        with self.transaction():
            self.db.executemany("INSERT OR REPLACE INTO chat_settings VALUES (?,?,?)",
                                [(name, chat_id, json.dumps(value)) for chat_id, value in values.items()])

    def targets(self, enabled_only=False):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM targets" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY title")]

    def target_counts(self):
        with self.lock:
            row = self.db.execute("SELECT count(*),coalesce(sum(enabled=1),0) FROM targets").fetchone()
        return {"total": row[0], "enabled": row[1]}

    def set_target(self, chat_id, title, kind, enabled, origin=None, priority=None):
        with self.transaction():
            self.db.execute(
                "INSERT INTO targets(chat_id,title,enabled,kind,origin,priority) VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, enabled=excluded.enabled,"
                " kind=excluded.kind" + (", origin=excluded.origin" if origin else "")
                + (", priority=excluded.priority" if priority is not None else ""),
                (chat_id, title, int(enabled), kind, origin or "manual",
                 1 if priority is None else int(priority)))
            self.targets_revision += 1

    def rename_target(self, chat_id, title):
        if not isinstance(title, str) or not title.strip():
            return False
        with self.transaction():
            changed = self.db.execute("UPDATE targets SET title=? WHERE chat_id=? AND title IS NOT ?",
                                      (title, chat_id, title)).rowcount
            if changed:
                self.targets_revision += 1
        return bool(changed)

    def remove_target(self, chat_id):
        with self.transaction():
            removed = self.db.execute("DELETE FROM targets WHERE chat_id=?", (chat_id,)).rowcount
            waiting = self.db.execute("SELECT * FROM media_jobs WHERE chat_id=? AND state IN ('queued','retry')"
                                      " ORDER BY message_event", (chat_id,)).fetchall()
            for job in waiting:
                self.finish_media(dict(job), "failed", {
                    "error_type": "source_removed", "meaning": "the source was removed before this file was downloaded"})
            self.targets_revision += 1
        return bool(removed)

    def account_message_chat(self, message_id):
        with self.reading() as db:
            chats = [r[0] for r in db.execute(
                "SELECT chat_id FROM message_state_index WHERE message_id=? AND text_seq IS NOT NULL"
                " AND chat_id>-1000000000000 LIMIT 2", (message_id,))]
        return chats[0] if len(chats) == 1 else None

    def latest_reply_keyboard(self, chat_id, window=500, before_message_id=None):
        with self.reading() as db:
            row = db.execute(
                "SELECT seq, json_extract(payload,'$.raw.reply_markup') FROM (SELECT seq, message_id, payload FROM events"
                " WHERE chat_id=? ORDER BY seq DESC LIMIT ?) WHERE"
                " json_extract(payload,'$.raw.reply_markup._')='ReplyKeyboardMarkup'"
                " AND (? IS NULL OR message_id<?) ORDER BY seq DESC LIMIT 1",
                (chat_id, window, before_message_id, before_message_id)).fetchone()
        if not row:
            return None
        markup = json.loads(row[1])
        labels = [b.get("text") for r in markup.get("rows", []) for b in r.get("buttons", []) if b.get("text")]
        return row[0], labels

    def events_of(self, kinds, limit=50, after=None, before=None, *, chat_ids=None):
        if not kinds or chat_ids is not None and not chat_ids:
            return []
        where, params = "kind IN (" + ",".join("?" * len(kinds)) + ")", list(kinds)
        if chat_ids is not None:
            where += " AND chat_id IN (" + ",".join("?" * len(chat_ids)) + ")"
            params.extend(sorted(chat_ids))
        if after is not None:
            where += " AND seq>?"
            params.append(after)
        if before is not None:
            where += " AND seq<?"
            params.append(before)
        with self.reading() as db:
            return [self.decode(r) for r in db.execute(
                "SELECT * FROM events WHERE " + where + " ORDER BY seq DESC LIMIT ?", (*params, limit))]

    def family_records(self, family, limit, *, after=None, before=None):
        """Records whose kind starts with a family such as "secret_chat.", newest first, read through the index of kinds."""
        where, params = "kind>=? AND kind<?", [family, family[:-1] + chr(ord(family[-1]) + 1)]
        for comparison, value in (("seq>?", after), ("seq<?", before)):
            if value is not None:
                where += " AND " + comparison
                params.append(value)
        with self.reading() as db:
            records = [self.decode(r) for r in db.execute(
                "SELECT * FROM events INDEXED BY event_kind WHERE " + where + " ORDER BY seq "
                + ("DESC" if after is None else "ASC") + " LIMIT ?", (*params, limit))]
        return records if after is None else records[::-1]

    def chat_records(self, chat_id, kinds):
        with self.reading() as db:
            return [self.decode(r) for r in db.execute(
                "SELECT * FROM events WHERE chat_id=? AND kind IN (" + ",".join("?" * len(kinds)) + ")"
                " ORDER BY seq", (chat_id, *kinds))]

    def sender_chats(self, sender_ids, *, allowed_chats=None):
        if not sender_ids or allowed_chats is not None and not allowed_chats:
            return {}
        marks = ",".join("?" * len(TEXT_KINDS))
        wanted = set(sender_ids)
        sender_filter = "json_extract(payload,'$.sender_id') IN (" + ",".join("?" * len(wanted)) + ")"
        if None in wanted:
            sender_filter = "(" + sender_filter + " OR json_extract(payload,'$.sender_id') IS NULL)"
        params = [*TEXT_KINDS, *wanted]
        if allowed_chats is not None:
            sender_filter += " AND chat_id IN (" + ",".join("?" * len(allowed_chats)) + ")"
            params.extend(allowed_chats)
        result = {}
        with self.reading() as db:
            for chat_id, sender, count in db.execute(
                    "SELECT chat_id, json_extract(payload,'$.sender_id') AS sender, count(DISTINCT message_id) FROM events"
                    " WHERE kind IN (" + marks + ") AND chat_id IS NOT NULL"
                    " AND " + sender_filter +
                    " GROUP BY chat_id, sender", params):
                result.setdefault(sender, {})[chat_id] = count
        return result

    def close(self):
        try:
            for reader in list(self.read_connections):
                reader.db.close()
            self.fulltext.close()
        finally:
            self.db.close()


class JournalSnapshot:
    def __init__(self, connection, head, through=None):
        self.connection, self.head = connection, head
        self.through = None if through is None else int(through)

    def events(self):
        if self.through is None:
            rows = self.connection.execute("SELECT * FROM events ORDER BY seq")
        else:
            rows = self.connection.execute("SELECT * FROM events WHERE seq<=? ORDER BY seq", (self.through,))
        for row in rows:
            yield Store.decode(row)

    def hash_at(self, seq):
        if seq == 0:
            return ZERO
        if self.through is not None and seq > self.through:
            return None
        row = self.connection.execute("SELECT hash FROM events WHERE seq=?", (seq,)).fetchone()
        return row[0] if row else None
