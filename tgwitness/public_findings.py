"""Wallets, links, domains and accounts named in saved posts and in the pictures of these posts, kept up to date as
records arrive."""
import json
import threading
import time

from . import indicators, public_patterns, watchlists

CONTENT = ("message.new", "message.snapshot", "message.edited", "message.recovered")
GROUPS = {"wallets": ("wallet", "transaction", "payment-uri"), "domains": ("domain",), "links": ("url",),
          "accounts": ("telegram", "telegram-invite"), "contacts": ("phone", "email")}
GROUP_OF = {kind: group for group, kinds in GROUPS.items() for kind in kinds}
# How a found value is written on a watchlist; anything else is looked for as plain text.
WATCHED_AS = {"wallet": "wallet", "domain": "domain", "url": "url", "telegram-invite": "url", "telegram": "username",
              "phone": "phone"}
ORIGIN, LIST_NAME = "public_channels", "Public channels"
QR, RECOGNIZED = "qr code", "recognized text"
BATCH = 500
TURN_SECONDS = 0.5


def as_entry(kind, value, normalized=None):
    """The watchlist entry for a found value. A TON account has several spellings, so its raw form is watched."""
    wanted = normalized if kind == "wallet" and normalized and not normalized.startswith("0x") else value
    return watchlists.Entry(kind=WATCHED_AS.get(kind, "term"), value=wanted,
                            note=value if wanted != value else "")


def recognise(text):
    """The first value of a known kind in what the operator typed, or the words themselves."""
    reader = indicators.Indicators()
    reader.text(text, "text", None, "")
    kinds = ("wallet", "transaction", "payment-uri", "url", "telegram", "telegram-invite", "email", "domain", "phone")
    found = sorted((item for item in reader.found.values() if item["value"].lower() == text.lower()),
                   key=lambda item: kinds.index(item["kind"]))
    return as_entry(found[0]["kind"], found[0]["value"], found[0].get("normalized")) if found else \
        watchlists.Entry(kind="term", value=text)


class Findings:
    """Each chat keeps the last record it has read, so a request reads only what was saved since the previous one."""
    def __init__(self, store):
        self.store, self.lock, self.chats, self.jobs = store, threading.Lock(), {}, {}
        self.alike = None, [], 0

    def read(self, chat_id, until=None):
        """Reads the new records of a chat; past the time limit it stops and leaves the rest for the next request."""
        from .report import shown_details
        state = self.state(chat_id)
        while True:
            with self.store.reading() as db:
                rows = db.execute(
                    "SELECT seq,hash,kind,message_id,payload,observed_at,CASE kind WHEN 'message.edited' THEN observed_at ELSE "
                    "coalesce(source_at,observed_at) END AS at FROM events WHERE chat_id=? AND seq>? AND kind IN ("
                    + ",".join("?" * (len(CONTENT) + 1 + len(public_patterns.GONE))) + ") ORDER BY seq LIMIT ?",
                    (chat_id, state["seq"], *CONTENT, "media.qr_decoded", *public_patterns.GONE, BATCH)).fetchall()
            for row in rows:
                payload, number, one = json.loads(row["payload"]), row["message_id"], indicators.Indicators()
                ref = {"chat": chat_id, "message": number, "seq": row["seq"], "hash": row["hash"],
                       "record_kind": row["kind"]}
                if row["kind"] in public_patterns.GONE:
                    state["patterns"].removed(row, payload)
                elif row["kind"] == "media.qr_decoded":
                    for code in payload.get("codes") or []:
                        one.text(code.get("text"), QR, ref, row["at"])
                    self.keep(state, number, one.found, QR)
                else:
                    one.message(payload.get("text"), shown_details(payload), ref, row["at"])
                    named = {key: state["items"][key] for key in state["named"].get((number, "post"), ())}
                    state["patterns"].content(row, payload, self.earlier(row, payload), named, one.found)
                    self.keep(state, number, one.found, "post")
                    if "media" in ((payload.get("previous_version") or {}).get("changed") or ()):
                        self.keep(state, number, {}, QR)
                state["seq"] = row["seq"]
                if until is not None and time.monotonic() > until:
                    state["done"] = False
                    return state
            if len(rows) < BATCH:
                state["done"] = True
                return state

    def state(self, chat_id):
        return self.chats.setdefault(chat_id, {"seq": 0, "items": {}, "named": {}, "done": False,
                                               "patterns": public_patterns.ChatPatterns()})

    def earlier(self, row, payload):
        """The text an edit replaced, if the version before it was saved."""
        link = payload.get("previous_version") if row["kind"] == "message.edited" else None
        if not isinstance(link, dict) or type(link.get("seq")) is not int:
            return None
        with self.store.reading() as db:
            found = db.execute("SELECT payload FROM events WHERE seq=?", (link["seq"],)).fetchone()
        text = json.loads(found[0]).get("text") if found else None
        return text if isinstance(text, str) else None

    @staticmethod
    def keep(state, number, found, source):
        """Adds what one version of a post, or its picture, names; a value none of them names any more is marked as
        taken out."""
        items, named = state["items"], state["named"]
        before = named.get((number, source), ())
        for key, item in found.items():
            known = items.setdefault(key, {**item, "posts": {}})
            known["first_seen"] = min(known["first_seen"], item["first_seen"])
            known["last_seen"] = max(known["last_seen"], item["last_seen"])
            known["sources"] = list(dict.fromkeys(known["sources"] + item["sources"]))
            if known["refs"] != item["refs"]:
                known["refs"] = (known["refs"] + item["refs"])[:indicators.MAX_REFS]
        if found or before:
            named[number, source] = tuple(found)
        for key in {*before, *found}:
            items[key]["posts"][number] = any(key in named.get((number, one), ()) for one in ("post", QR, RECOGNIZED))

    def recognized(self):
        """Adds what finished text recognition read in the pictures; each result is read once."""
        jobs = [job for job in self.store.fulltext.derived.completed() if job["id"] not in self.jobs]
        if not jobs:
            return
        self.store.fulltext.derived.acquire(time.monotonic() + 5)
        try:
            self.store.fulltext.derived.refresh()
            texts = {item["job_id"]: item for item in self.store.fulltext.derived.items.values()}
        finally:
            self.store.fulltext.derived.lock.release()
        for job in jobs:
            self.jobs[job["id"]] = True
            item = texts.get(job["id"])
            if item is None or type(item["event_seq"]) is not int:
                continue
            with self.store.reading() as db:
                row = db.execute("SELECT seq,hash,kind,message_id,observed_at FROM events WHERE seq=? AND chat_id=?",
                                 (item["event_seq"], item["chat_id"])).fetchone()
            if row is None or row["message_id"] is None:
                continue
            one = indicators.Indicators()
            one.text(item["text"], RECOGNIZED, {
                "chat": item["chat_id"], "message": row["message_id"], "seq": row["seq"], "hash": row["hash"],
                "record_kind": row["kind"]}, row["observed_at"])
            self.keep(self.state(item["chat_id"]), row["message_id"], one.found, RECOGNIZED)

    def gone(self, chat_id):
        with self.store.reading() as db:
            return {row[0] for row in db.execute(
                "SELECT message_id FROM message_state_index WHERE chat_id=? AND (missing OR deleted)", (chat_id,))}

    def collected(self, names, seconds=None, forwards=True):
        """One entry per value across these chats {chat_id: @name or ""}, most widespread first, and how many chats are
        not read to the end yet. A channel's links to itself are left out, and without forwards also what only its
        forwarded posts name."""
        merged, waiting = {}, 0
        until = None if seconds is None else time.monotonic() + seconds
        with self.lock:
            self.recognized()
            for chat_id, name in names.items():
                gone, name = self.gone(chat_id), (name or "").lower()
                own = ("telegram:@" + name, "domain:" + name + ".t.me") if name else ()
                links = tuple(start + name for start in ("https://t.me/", "http://t.me/", "https://t.me/s/")) if name else ()
                state = self.read(chat_id, until)
                waiting += not state["done"]
                skipped = () if forwards else state["patterns"].forwarded
                for key, item in state["items"].items():
                    if key in own or item["kind"] == "url" and any(
                            item["value"].lower() == link or item["value"].lower().startswith((link + "/", link + "?"))
                            for link in links):
                        continue
                    posts = {number: stays for number, stays in item["posts"].items() if number not in skipped}
                    if not posts:
                        continue
                    one = merged.get(key)
                    if one is None:
                        one = merged[key] = {**item, "count": 0, "removed": 0, "chats": [], "refs": []}
                        del one["posts"]
                    one["count"] += len(posts)
                    one["removed"] += sum(not stays or number in gone for number, stays in posts.items())
                    one["chats"].append(chat_id)
                    one["first_seen"] = min(one["first_seen"], item["first_seen"])
                    one["last_seen"] = max(one["last_seen"], item["last_seen"])
                    one["sources"] = list(dict.fromkeys(one["sources"] + item["sources"]))
                    one["refs"] = (one["refs"] + item["refs"])[:indicators.MAX_REFS]
        items = sorted(merged.values(), key=lambda item: item["last_seen"], reverse=True)
        items.sort(key=lambda item: (-len(item["chats"]), -item["count"]))
        return items, waiting

    def page(self, names, group, limit, text="", chats=None, seconds=None):
        """One group of found values, or the watched ones. chats limits whose watchlists and matches are shown."""
        (items, waiting), totals, text = self.collected(names, seconds), dict.fromkeys(GROUPS, 0), text.strip().lower()
        watched = self.watched(chats)
        if text:
            items = [item for item in items if text in item["value"].lower()
                     or text in indicators.defang(item["kind"], item["value"]).lower()]
        # A payment link of a wallet that is listed itself says nothing new here; the CSV file keeps both.
        wallets = {item["value"].lower() for item in items if item["kind"] == "wallet"}
        items = [item for item in items if item["kind"] != "payment-uri"
                 or (item.get("address") or "").lower() not in wallets]
        for item in items:
            totals[GROUP_OF[item["kind"]]] += 1
        if group == "watched":
            chosen = self.with_findings(watched, items, text)
        else:
            chosen = [item for item in items if GROUP_OF[item["kind"]] == group]
        return {"totals": {"watched": len(watched), **totals}, "more": len(chosen) > limit, "waiting_chats": waiting,
                "items": self.marked(chosen[:limit], chats, watched)}

    def marked(self, items, chats, watched=None):
        """Values as the page shows them, those that are watched with their matches."""
        marks = {(entry["kind"], entry["value"].lower()): entry for entry in (self.watched(chats) if watched is None else watched)}
        return [self.shown(item, marks) for item in items]

    @staticmethod
    def shown(item, marks):
        entry = item.get("entry") or marks.get(Findings.mark(item))
        return {**{key: item.get(key) for key in ("identity", "kind", "value", "chain", "count", "removed", "chats",
                                                  "first_seen", "last_seen", "sources")},
                "shown": indicators.defang(item["kind"], item["value"]),
                "watched": entry and {key: entry[key] for key in ("id", "count", "last_at", "last_chat", "last_hit")}}

    @staticmethod
    def mark(item):
        try:
            entry = as_entry(item["kind"], item["value"], item.get("normalized"))
        except ValueError:
            return None
        return entry.kind, entry.value.lower()

    def with_findings(self, watched, items, text):
        """The watched values, each with what the saved posts say about it; the ones seen again come first."""
        known = {self.mark(item): item for item in items}
        found = []
        for entry in watched:
            item = known.get((entry["kind"], entry["value"].lower()))
            if item is None and text and text not in entry["value"].lower():
                continue
            kind = "telegram" if entry["kind"] == "username" else entry["kind"]
            value = "@" + entry["value"] if entry["kind"] == "username" else entry["note"] or entry["value"]
            found.append({**(item or {"kind": kind, "value": value, "count": 0, "removed": 0, "chats": []}), "entry": entry})
        return sorted(found, key=lambda item: item["entry"]["last_hit"] or 0, reverse=True)

    # Watched values ---------------------------------------------------------------------------------------------------

    def own_list(self, chats):
        wanted = [] if chats is None else sorted(set(chats))
        return next((item for item in watchlists.lists(self.store)
                     if item.get("origin") == ORIGIN and item["chat_ids"] == wanted), None)

    def watched(self, chats=None):
        """The values added on this page, each with its matches since then."""
        found = self.own_list(chats)
        if found is None or not found["entries"] or not found["enabled"]:
            return []
        hits = {}
        for hit in watchlists.hits(self.store, list_id=found["id"], chats=chats, limit=None):
            one = hits.setdefault(hit["entry_id"], {"count": 0, "last_at": hit["at"], "last_chat": hit["chat_id"],
                                                    "last_hit": hit["hit_record"]})
            one["count"] += 1
        none = {"count": 0, "last_at": None, "last_chat": None, "last_hit": None}
        return [{**entry, **hits.get(entry["id"], none)} for entry in found["entries"]]

    def watch(self, entry, on, actor, chats=None):
        """Starts or stops reporting a value. Only records saved from now on count as matches."""
        with self.store.transaction():
            found = self.own_list(chats)
            if not on:
                known = next((item for item in (found or {"entries": []})["entries"]
                              if (item["kind"], item["value"]) == (entry.kind, entry.value)), None)
                if known:
                    watchlists.remove_entry(self.store, found["id"], known["id"], actor, chats)
                return
            head = (self.store.stats()["head"] or {}).get("seq", 0)
            if not any(item["enabled"] and item["entries"] for item in watchlists.lists(self.store)):
                # Nothing was looked for so far: the first look starts here, not at the beginning of the journal.
                self.store.set_setting(watchlists.CURSOR, head)
            if found is None:
                found = watchlists.add_list(self.store, watchlists.Listing(
                    name=LIST_NAME, chat_ids=[] if chats is None else sorted(set(chats))), actor, chats, origin=ORIGIN)
            elif not found["enabled"]:
                # Turned off in the full panel; asking to be told about a value turns it on again.
                watchlists.update_list(self.store, found["id"], watchlists.Listing(**{
                    **{key: found[key] for key in watchlists.Listing.model_fields if key in found}, "enabled": True}), actor, chats)
            watchlists.add_entries(self.store, found["id"], [entry], actor, chats, after=head)

    def catch_up(self, chat_ids):
        """Reads these chats to the end in short turns, so a page asked for meanwhile does not wait for all of it."""
        left = list(chat_ids)
        while left:
            with self.lock:
                until = time.monotonic() + TURN_SECONDS
                while left and time.monotonic() < until and self.read(left[-1], until)["done"]:
                    left.pop()
            if left:
                time.sleep(0.01)

    def csv(self, names):
        self.catch_up(names)
        items, _ = self.collected(names)
        items.sort(key=lambda item: indicators.KINDS.index(item["kind"]))
        return indicators.csv_bytes(items)

    def posts(self, chat_ids, identity):
        """The posts that name this value in any saved version or picture, or that make up a pattern."""
        self.catch_up(chat_ids)
        with self.lock:
            self.recognized()
            found = public_patterns.posts(self, chat_ids, identity)
            return found if found is not None else [(chat_id, number) for chat_id in chat_ids
                    for number in self.read(chat_id)["items"].get(identity, {"posts": ()})["posts"]]
