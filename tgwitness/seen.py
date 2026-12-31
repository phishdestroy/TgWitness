import json
import sqlite3

from .journal_index import GONE_KINDS, REACTION_EDIT, TEXT_KINDS, TIMER_REMOVAL

SETTING = "seen_chats"
ARRIVED = ("message.new", "message.recovered")
SCAN = 400
PER_CHAT = 3
TEXT_LIMIT = 400


def totals(db):
    marks = ",".join("?" * len(ARRIVED + GONE_KINDS))
    found = {}
    for row in db.execute("SELECT chat_id,kind,total FROM chat_event_kind_counts WHERE kind IN (" + marks + ")",
                          ARRIVED + GONE_KINDS):
        found.setdefault(row[0], [0, 0])[row[1] in GONE_KINDS] += row[2]
    for row in db.execute("SELECT chat_id,count(*) FROM events INDEXED BY event_timer_removal WHERE " + TIMER_REMOVAL
                          + " GROUP BY chat_id"):
        if row[0] in found:
            found[row[0]][1] -= row[1]
    newest = dict(db.execute("SELECT chat_id,text_id FROM chat_state_index WHERE text_id IS NOT NULL").fetchall())
    head = db.execute("SELECT max(seq) FROM events").fetchone()[0] or 0
    return {chat: [*found.get(chat, (0, 0)), newest.get(chat), head] for chat in {*found, *newest}}


def looked(store, owner):
    every = store.get_setting(SETTING, {})
    if owner in every:
        return every[owner]
    with store.reading() as db:
        now = {str(chat): value for chat, value in totals(db).items()}
    try:
        with store.transaction():
            every = store.get_setting(SETTING, {})
            if owner not in every:
                store.set_setting(SETTING, {**every, owner: now})
            return every.get(owner, now)
    except sqlite3.OperationalError:
        return now


def newest_record(store):
    with store.reading() as db:
        return db.execute("SELECT max(seq) FROM events").fetchone()[0] or 0


def later(db, through):
    """What came to each chat after a record: how many messages, how many deletions and the numbers of the messages."""
    found = {}
    for chat, kind, message in db.execute(
            "SELECT chat_id,kind,message_id FROM events WHERE seq>? AND chat_id IS NOT NULL AND kind IN ("
            + ",".join("?" * len(ARRIVED + GONE_KINDS)) + ") AND NOT (" + TIMER_REMOVAL + ")",
            (through, *ARRIVED, *GONE_KINDS)):
        entry = found.setdefault(chat, [0, 0, []])
        entry[kind in GONE_KINDS] += 1
        if kind in ARRIVED and message is not None:
            entry[2].append(message)
    return found


def mark(store, owner, chats=None, through=None):
    """Marks chats as seen. With `through`, records that came after it stay new: the panel had not shown them yet."""
    looked(store, owner)
    with store.transaction():
        every, now = store.get_setting(SETTING, {}), totals(store.db)
        rest = {} if through is None else later(store.db, through)
        for chat, value in now.items():
            if chats is not None and chat not in chats:
                continue
            if chat in rest:
                before, (arrived, gone, messages) = every[owner].get(str(chat)) or [0, 0, None, 0], rest[chat]
                fresh = [number for number in messages if before[2] is None or number > before[2]]
                value = [min(value[0], max(before[0], value[0] - arrived)), min(value[1], max(before[1], value[1] - gone)),
                         min(value[2], min(fresh) - 1) if fresh and value[2] is not None else value[2],
                         max(before[3], min(value[3], through))]
            every[owner][str(chat)] = value
        store.set_setting(SETTING, every)


def news(store, owner):
    before = looked(store, owner)
    with store.reading() as db:
        now = totals(db)
    result = {}
    for chat, (arrived, gone, _, _) in now.items():
        seen = before.get(str(chat)) or [0, 0, None, 0]
        result[chat] = {"new": max(0, arrived - seen[0]), "new_deleted": max(0, gone - seen[1]), "seen_message": seen[2]}
    return result


def text_of(payload):
    value = payload.get("text")
    return value[:TEXT_LIMIT] if isinstance(value, str) and value.strip() else None


def content(db, chat, message, before):
    row = db.execute("SELECT payload FROM events WHERE chat_id=? AND message_id=? AND seq<? AND kind IN ("
                     + ",".join("?" * len(TEXT_KINDS)) + ") ORDER BY seq DESC LIMIT 1",
                     (chat, message, before, *TEXT_KINDS)).fetchone()
    return json.loads(row[0]) if row else None


def described(row, kind, payload, before=None, times=1):
    sender = payload.get("sender_observation") or {}
    return {"kind": kind, "seq": row["seq"], "chat_id": row["chat_id"], "message_id": row["message_id"],
            "at": row["observed_at"], "sender": sender.get("display_name"), "text": text_of(payload),
            "before": before, "saved": bool(payload), "times": times}


def latest(db, kinds, chats, skip):
    where, params = "kind IN (" + ",".join("?" * len(kinds)) + ") AND message_id IS NOT NULL AND NOT (" + skip + ")", list(kinds)
    if chats is not None:
        where += " AND chat_id IN (" + ",".join("?" * len(chats)) + ")"
        params += sorted(chats)
    return db.execute("SELECT seq,chat_id,message_id,observed_at,payload FROM events WHERE " + where
                      + " ORDER BY seq DESC LIMIT ?", (*params, SCAN)).fetchall()


def changes(store, owner, chats=None, limit=8):
    if chats is not None and not chats:
        return {"deleted": [], "edited": []}
    before, result = looked(store, owner), {}
    with store.reading() as db:
        for name, kinds, skip in (("deleted", ("message.deleted",), TIMER_REMOVAL), ("edited", ("message.edited",), REACTION_EDIT)):
            rows, times, taken, items = latest(db, kinds, chats, skip), {}, {}, []
            for row in rows:
                key = row["chat_id"], row["message_id"]
                times[key] = times.get(key, 0) + 1
            for row in rows:
                key = row["chat_id"], row["message_id"]
                count = times.pop(key, None)
                if count is None or taken.get(row["chat_id"], 0) >= PER_CHAT:
                    continue
                earlier = content(db, *key, row["seq"])
                if name == "deleted":
                    item = described(row, name, earlier or {})
                else:
                    payload = json.loads(row["payload"])
                    old = text_of(earlier) if earlier else None
                    if earlier and old == text_of(payload) and "media" not in ((payload.get("previous_version") or {}).get("changed") or ()):
                        continue
                    item = described(row, name, payload, old if old != text_of(payload) else None, count)
                item["new"] = row["seq"] > (before.get(str(row["chat_id"])) or [0, 0, None, 0])[3]
                taken[row["chat_id"]] = taken.get(row["chat_id"], 0) + 1
                items.append(item)
                if len(items) == limit:
                    break
            result[name] = items
    return result
