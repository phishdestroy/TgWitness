"""Indexed projection of the Case Board for its feed, card details and access checks.

The signed annotations chain stays the source of truth. Every annotation updates the projection in the transaction that
appends it, using the replay rules of the verifier one record at a time; when the projection is missing, of another
version, behind the chain or unreadable, it is rebuilt from the chain."""
import json
import logging
import sqlite3
from datetime import datetime

from .verify import board_apply, board_replay, board_scope, board_start

LOG = logging.getLogger(__name__)
VERSION = 1
CARD_KINDS = ("board.bookmark", "board.highlight", "board.slice")
CARDS = "kind IN ('board.bookmark','board.highlight','board.slice')"
SCHEMA = """
CREATE TABLE IF NOT EXISTS board_items(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_seq INTEGER NOT NULL, annotation_seq INTEGER NOT NULL,
  at_epoch REAL NOT NULL, access_id TEXT NOT NULL, access_label TEXT NOT NULL, state TEXT NOT NULL,
  collection_id TEXT, removed INTEGER NOT NULL, root_id TEXT NOT NULL, scoped INTEGER NOT NULL,
  event_hash TEXT, peer INTEGER, media_sha256 TEXT, search TEXT NOT NULL, item TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS board_feed ON board_items(annotation_seq) WHERE removed=0 AND {cards};
CREATE INDEX IF NOT EXISTS board_feed_collection ON board_items(collection_id, annotation_seq) WHERE removed=0 AND {cards};
CREATE INDEX IF NOT EXISTS board_feed_author ON board_items(access_id, annotation_seq) WHERE removed=0 AND {cards};
CREATE INDEX IF NOT EXISTS board_feed_state ON board_items(state, annotation_seq) WHERE removed=0 AND {cards};
CREATE INDEX IF NOT EXISTS board_thread ON board_items(root_id, created_seq);
CREATE INDEX IF NOT EXISTS board_target ON board_items(event_hash) WHERE event_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS board_peer ON board_items(peer) WHERE peer IS NOT NULL;
CREATE INDEX IF NOT EXISTS board_media ON board_items(media_sha256) WHERE media_sha256 IS NOT NULL;
CREATE TABLE IF NOT EXISTS board_item_chats(chat_id INTEGER NOT NULL, item_id TEXT NOT NULL, PRIMARY KEY(chat_id, item_id));
CREATE INDEX IF NOT EXISTS board_item_chat_items ON board_item_chats(item_id);
CREATE TABLE IF NOT EXISTS board_item_labels(label TEXT NOT NULL, item_id TEXT NOT NULL, PRIMARY KEY(label, item_id));
CREATE INDEX IF NOT EXISTS board_item_label_items ON board_item_labels(item_id);
CREATE TABLE IF NOT EXISTS board_history(seq INTEGER PRIMARY KEY, card_id TEXT NOT NULL, entry TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS board_history_card ON board_history(card_id, seq);
CREATE TABLE IF NOT EXISTS board_actions(id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS board_projection(key TEXT PRIMARY KEY, value TEXT NOT NULL);
""".replace("{cards}", CARDS)
TABLES = ("board_items", "board_item_chats", "board_item_labels", "board_history", "board_actions", "board_projection")


def initialize(db):
    """Creates the projection tables; statement by statement, so that it also runs inside an open transaction."""
    for statement in SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)


def chain_head(connection):
    row = connection.execute("SELECT seq,hash FROM annotations ORDER BY seq DESC LIMIT 1").fetchone()
    return {"seq": row[0], "hash": row[1]} if row else {"seq": 0, "hash": "0" * 64}


def state(connection):
    rows = dict(connection.execute("SELECT key,value FROM board_projection"))
    return {"version": int(rows.get("version", 0)), "seq": int(rows.get("seq", 0)), "hash": rows.get("hash", "0" * 64),
            "items": int(rows.get("items", -1))}


def current(connection):
    """Whether the projection matches the signed chain: same version, head and number of items. A projection written
    by another version, missing annotations appended without it or rows lost from it is rebuilt."""
    found = state(connection)
    head = chain_head(connection)
    return (found["version"] == VERSION and (found["seq"], found["hash"]) == (head["seq"], head["hash"])
            and found["items"] == connection.execute("SELECT count(*) FROM board_items").fetchone()[0])


class Lookup:
    """Projected board items by identifier, read on demand; board_scope and board_apply use it like a dictionary."""

    def __init__(self, connection, items=None):
        self.connection, self.found = connection, dict(items or {})

    def get(self, identifier, default=None):
        if identifier is None or not isinstance(identifier, str):
            return default
        if identifier not in self.found:
            row = self.connection.execute("SELECT item FROM board_items WHERE id=?", (identifier,)).fetchone()
            self.found[identifier] = json.loads(row[0]) if row else None
        value = self.found[identifier]
        return default if value is None else value

    def __contains__(self, identifier):
        return self.get(identifier) is not None

    def __getitem__(self, identifier):
        value = self.get(identifier)
        if value is None:
            raise KeyError(identifier)
        return value

    def __setitem__(self, identifier, value):
        self.found[identifier] = value

    def values(self):
        return [value for value in self.found.values() if value is not None]

    def load_members(self, collection_id):
        for row in self.connection.execute("SELECT id,item FROM board_items WHERE collection_id=?", (collection_id,)):
            self.found.setdefault(row[0], json.loads(row[1]))


def target_facts(connection, item):
    """Peer and saved file of the record a bookmark or highlight points to, for the related-cards lookup."""
    target = item.get("target") or {}
    if not target.get("event_hash"):
        return None, None, None
    row = connection.execute("SELECT actor_id,payload FROM events WHERE hash=?", (target["event_hash"],)).fetchone()
    if not row:
        return target["event_hash"], None, None
    try:
        payload = json.loads(row[1])
    except ValueError:
        payload = {}
    payload = payload if isinstance(payload, dict) else {}
    peer = row[0] if row[0] is not None else payload.get("sender_id")
    media = payload.get("media_sha256")
    return (target["event_hash"], peer if type(peer) is int else None, media if isinstance(media, str) else None)


def write(connection, item, lookup, facts=None, created=None):
    """Stores one replayed item with the columns the feed filters, sorts and checks access on."""
    root, trail = item, set()
    while root["kind"] == "board.comment" and root.get("parent_id") and root["id"] not in trail:
        trail.add(root["id"])
        parent = lookup.get(root["parent_id"])
        if parent is None:
            break
        root = parent
    scope = board_scope(root, lookup)
    previous = connection.execute("SELECT created_seq,event_hash,peer,media_sha256 FROM board_items WHERE id=?",
                                  (item["id"],)).fetchone()
    if facts is None:
        facts = tuple(previous[1:]) if previous and item["kind"] in ("board.bookmark", "board.highlight") \
            and (item.get("target") or {}).get("event_hash") == previous[1] else target_facts(connection, item)
    search = " ".join([item.get("title", ""), item.get("note", ""), (item.get("range") or {}).get("quote", "")]).casefold()
    connection.execute(
        "INSERT OR REPLACE INTO board_items VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (item["id"], item["kind"], previous[0] if previous else created or item["annotation_seq"], item["annotation_seq"],
         datetime.fromisoformat(item["at"].replace("Z", "+00:00")).timestamp(), item["access_id"], item["access_label"],
         item.get("state", "open"), item.get("collection_id"), int(bool(item.get("removed"))), root["id"],
         int(scope is not None), *facts, search, json.dumps(item, ensure_ascii=False, separators=(",", ":"))))
    connection.execute("DELETE FROM board_item_chats WHERE item_id=?", (item["id"],))
    connection.execute("DELETE FROM board_item_labels WHERE item_id=?", (item["id"],))
    if root is item and scope:
        connection.executemany("INSERT OR IGNORE INTO board_item_chats VALUES(?,?)", [(chat, item["id"]) for chat in scope])
    connection.executemany("INSERT OR IGNORE INTO board_item_labels VALUES(?,?)",
                           [(label, item["id"]) for label in item.get("labels") or [] if isinstance(label, str)])


def head_rows(connection, count, previous):
    items = connection.execute("SELECT count(*) FROM board_items").fetchone()[0]
    return [("version", str(VERSION)), ("seq", str(count)), ("hash", previous), ("items", str(items))]


def rebuild(connection, records, public_key):
    """Replays the whole signed chain, verifying every signature, and writes the projection anew."""
    records = list(records)
    replayed = board_replay(records, public_key)
    initialize(connection)
    created, actions = {}, []
    for record in records:
        if record["kind"] in ("board.status", "board.move", "board.remove"):
            actions.append((record["payload"]["id"],))
        else:
            created.setdefault(record["payload"]["id"], record["seq"])
    for table in TABLES:
        connection.execute("DELETE FROM " + table)
    lookup = Lookup(connection, {item["id"]: item for item in replayed["items"]})
    for item in replayed["items"]:
        write(connection, item, lookup, created=created[item["id"]])
    connection.executemany("INSERT INTO board_history VALUES(?,?,?)",
                           [(entry["annotation_seq"], entry["card_id"], json.dumps(entry, ensure_ascii=False))
                            for entry in replayed["status_history"]])
    connection.executemany("INSERT INTO board_actions VALUES(?)", actions)
    head = replayed["annotations_head"]
    connection.executemany("INSERT OR REPLACE INTO board_projection VALUES(?,?)",
                           head_rows(connection, head["seq"], head["hash"]))
    return head


def apply(connection, record):
    """Checks the next annotation against the projection with the verifier's replay rules and updates the items it
    changes. The caller holds the write transaction that appends the record."""
    found = state(connection)
    board = board_start()
    board["previous"], board["count"] = found["hash"], found["seq"]
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    lookup = Lookup(connection)
    for key in ("id", "card_id", "collection_id", "parent_id"):
        lookup.get(payload.get(key))
    for key in payload.get("card_ids") or []:
        lookup.get(key)
    target = lookup.get(payload.get("card_id"))
    if record.get("kind") == "board.remove" and target and target["kind"] == "board.collection":
        lookup.load_members(target["id"])
    if isinstance(payload.get("id"), str) and connection.execute("SELECT 1 FROM board_actions WHERE id=?",
                                                                (payload["id"],)).fetchone():
        board["action_ids"].add(payload["id"])
    board["items"] = lookup
    changed = board_apply(board, record)
    for identifier in dict.fromkeys(changed):
        write(connection, lookup[identifier], lookup)
    for entry in board["status_history"]:
        connection.execute("INSERT INTO board_history VALUES(?,?,?)",
                           (entry["annotation_seq"], entry["card_id"], json.dumps(entry, ensure_ascii=False)))
    if record["kind"] in ("board.status", "board.move", "board.remove"):
        connection.execute("INSERT INTO board_actions VALUES(?)", (payload["id"],))
    connection.executemany("INSERT OR REPLACE INTO board_projection VALUES(?,?)",
                           head_rows(connection, board["count"], board["previous"]))


def ensure(store, force=False):
    """Brings the projection up to the signed chain: nothing to do when it is current; otherwise, or when force is
    set, the chain is replayed with every signature checked and the projection rewritten in one transaction."""
    if not force:
        with store.reading() as db:
            try:
                if current(db):
                    return False
            except (sqlite3.Error, ValueError):
                LOG.warning("Case Board projection unreadable; rebuilding it from the signed annotations")
    if not store.signer:
        return False
    from .board import records
    with store.transaction():
        if not force and current(store.db):
            return False
        head = rebuild(store.db, records(store.db), store.signer.public_key)
    LOG.info("Case Board projection rebuilt from %d signed annotations", head["seq"])
    return True


def visibility(allowed):
    """SQL condition for the items an access sees: everything without a chat limit; with one, only items whose chat
    scope (that of the thread's card for a comment) lies inside the chats it opens."""
    if allowed is None:
        return "1", []
    return ("(scoped=1 AND NOT EXISTS (SELECT 1 FROM board_item_chats v WHERE v.item_id=board_items.root_id "
            "AND v.chat_id NOT IN (SELECT value FROM json_each(?))))", [json.dumps(sorted(allowed))])


def visible_collections(connection, seen, seen_args):
    return {row[0] for row in connection.execute(
        "SELECT id FROM board_items WHERE kind='board.collection' AND " + seen, seen_args)}


def feed(connection, allowed, *, collection=None, chat=None, author=None, label=None, state=None, q="", kind=None,
         comments=False, bounds=None, after=None, offset=0, limit=50, order="newest"):
    """One page of cards (bookmarks, highlights, slices) newest or oldest first, filtered in SQL on the projection.
    after continues from the annotation sequence of the last card shown; offset remains for older clients."""
    seen, seen_args = visibility(allowed)
    rows = connection.execute("SELECT id,removed,item FROM board_items WHERE kind='board.collection' AND " + seen,
                              seen_args).fetchall()
    filed = {row[0] for row in rows}
    collections = sorted((json.loads(row[2]) for row in rows if not row[1]),
                         key=lambda item: (item.get("order", 0), item["title"]))
    condition, args = card_filter(allowed, filed, collection=collection, chat=chat, author=author, label=label,
                                  state=state, q=q, kind=kind, comments=comments, bounds=bounds)
    total = connection.execute("SELECT count(*) FROM board_items WHERE " + condition, args).fetchone()[0]
    newest = order == "newest"
    page_where, page_args = condition, list(args)
    if after is not None:
        page_where += " AND annotation_seq " + ("<" if newest else ">") + " ?"
        page_args.append(after)
    skip = after is None and offset
    sql = ("SELECT item FROM board_items WHERE " + page_where + " ORDER BY annotation_seq " + ("DESC" if newest else "ASC")
           + " LIMIT ?" + (" OFFSET ?" if skip else ""))
    page_args += [limit + 1] + ([offset] if skip else [])
    cards = [json.loads(row[0]) for row in connection.execute(sql, page_args)]
    more, cards = len(cards) > limit, cards[:limit]
    counts = comment_counts(connection, [card["id"] for card in cards])
    for card in cards:
        if card.get("collection_id") not in filed:
            card["collection_id"] = None
        card["comment_count"] = counts.get(card["id"], 0)
    authors = [{"id": row[0], "label": row[1]} for row in connection.execute(
        "SELECT access_id, access_label, max(created_seq) FROM board_items WHERE " + seen
        + " GROUP BY access_id ORDER BY min(created_seq)", seen_args)]
    cursor, card_count, comment_count = connection.execute(
        "SELECT max(annotation_seq), sum(removed=0 AND kind<>'board.comment'), sum(removed=0 AND kind='board.comment') "
        "FROM board_items WHERE " + seen, seen_args).fetchone()
    return {"cards": cards, "total": total,
            "next_offset": offset + len(cards) if more and after is None else None,
            "next_cursor": cards[-1]["annotation_seq"] if more and cards else None,
            "collections": collections, "authors": authors, "cursor": cursor or 0,
            "counts": {"cards": card_count or 0, "comments": comment_count or 0}}


def card_filter(allowed, filed, *, collection=None, chat=None, author=None, label=None, state=None, q="", kind=None,
                comments=False, bounds=None):
    seen, seen_args = visibility(allowed)
    where, args = ["removed=0", CARDS, seen], list(seen_args)
    if collection == "inbox":
        where.append("(collection_id IS NULL OR collection_id NOT IN (SELECT value FROM json_each(?)))")
        args.append(json.dumps(sorted(filed)))
    elif collection:
        where.append("collection_id=?")
        args.append(collection if collection in filed else "")
    if chat is not None:
        where.append("EXISTS (SELECT 1 FROM board_item_chats c WHERE c.item_id=board_items.id AND c.chat_id=?)")
        args.append(chat)
    if author:
        where.append("access_id=?")
        args.append(author)
    if label:
        where.append("EXISTS (SELECT 1 FROM board_item_labels l WHERE l.item_id=board_items.id AND l.label=?)")
        args.append(label)
    if state:
        where.append("state=?")
        args.append(state)
    if kind:
        where.append("kind=?")
        args.append("board." + kind)
    if q:
        where.append("instr(search, ?) > 0")
        args.append(q.casefold())
    for key, operator in (("from", ">="), ("to", "<=")):
        if (bounds or {}).get(key) is not None:
            where.append("at_epoch " + operator + " ?")
            args.append(bounds[key].timestamp())
    if comments:
        where.append("EXISTS (SELECT 1 FROM board_items c WHERE c.root_id=board_items.id AND c.kind='board.comment' "
                     "AND c.removed=0)")
    return " AND ".join(where), args


def comment_counts(connection, identifiers):
    if not identifiers:
        return {}
    return dict(connection.execute(
        "SELECT root_id, count(*) FROM board_items WHERE kind='board.comment' AND removed=0 AND root_id IN (SELECT value "
        "FROM json_each(?)) GROUP BY root_id", (json.dumps(list(identifiers)),)))


def matching_cards(connection, allowed, limit, **filters):
    seen, seen_args = visibility(allowed)
    condition, args = card_filter(allowed, visible_collections(connection, seen, seen_args), **filters)
    return [json.loads(row[0]) for row in connection.execute(
        "SELECT item FROM board_items WHERE " + condition + " ORDER BY annotation_seq LIMIT ?", (*args, limit + 1))]


def chosen_cards(connection, allowed, identifiers):
    seen, seen_args = visibility(allowed)
    return {row[0]: json.loads(row[1]) for row in connection.execute(
        "SELECT id,item FROM board_items WHERE removed=0 AND " + CARDS + " AND id IN (SELECT value FROM json_each(?)) AND "
        + seen, (json.dumps(list(identifiers)), *seen_args))}


def visible_card(connection, allowed, identifier, lookup=None):
    """The card or comment an access may open, as the board shows it, or None."""
    lookup = lookup or Lookup(connection)
    seen, seen_args = visibility(allowed)
    if not connection.execute("SELECT 1 FROM board_items WHERE id=? AND " + seen, (identifier, *seen_args)).fetchone():
        return None
    card = json.loads(json.dumps(lookup[identifier]))
    filed = visible_collections(connection, seen, seen_args)
    if card["kind"] == "board.collection":
        cards = {row[0] for row in connection.execute(
            "SELECT id FROM board_items WHERE id IN (SELECT value FROM json_each(?)) AND " + seen,
            (json.dumps(card.get("card_ids", [])), *seen_args))}
        card["card_ids"] = [key for key in card.get("card_ids", []) if key in cards]
    if card.get("collection_id") not in filed:
        card["collection_id"] = None
    return card


def thread(connection, card):
    """Comments under a card or comment, in the order they were first written."""
    root = connection.execute("SELECT root_id FROM board_items WHERE id=?", (card["id"],)).fetchone()[0]
    ids, found = {card["id"]}, []
    for row in connection.execute("SELECT item FROM board_items WHERE root_id=? AND kind='board.comment' "
                                  "ORDER BY created_seq", (root,)):
        item = json.loads(row[0])
        if item.get("parent_id") in ids:
            found.append(item)
            ids.add(item["id"])
    return found


def status_history(connection, card_id):
    return [json.loads(row[0]) for row in connection.execute(
        "SELECT entry FROM board_history WHERE card_id=? ORDER BY seq", (card_id,))]


def related(connection, allowed, card, target, limit=30):
    """Other visible cards on the same record, the same peer or the same saved file."""
    if not target:
        return []
    peer = target.get("actor_id") if target.get("actor_id") is not None else target["payload"].get("sender_id")
    media = target["payload"].get("media_sha256")
    seen, seen_args = visibility(allowed)
    clauses, args = ["event_hash=?"], [target["hash"]]
    if type(peer) is int:
        clauses.append("peer=?")
        args.append(peer)
    if isinstance(media, str) and media:
        clauses.append("media_sha256=?")
        args.append(media)
    return [row[0] for row in connection.execute(
        "SELECT id FROM board_items WHERE id<>? AND removed=0 AND event_hash IS NOT NULL AND (" + " OR ".join(clauses)
        + ") AND " + seen + " ORDER BY created_seq LIMIT ?", (card["id"], *args, *seen_args, limit))]



def links(connection, allowed, case=None):
    """Analysts' links an access may see, oldest first, optionally of one case."""
    seen, seen_args = visibility(allowed)
    where, args = "kind='board.link' AND removed=0 AND " + seen, list(seen_args)
    if case:
        where += " AND json_extract(item,'$.case_id')=?"
        args.append(case)
    return [json.loads(row[0]) for row in connection.execute(
        "SELECT item FROM board_items WHERE " + where + " ORDER BY created_seq", args)]


def collections(connection, allowed):
    seen, seen_args = visibility(allowed)
    return sorted((json.loads(row[0]) for row in connection.execute(
        "SELECT item FROM board_items WHERE kind='board.collection' AND removed=0 AND " + seen, seen_args)),
        key=lambda item: (item.get("order", 0), item["title"]))
