"""Brings together what several workspaces recorded about one public channel.

Every workspace is a witness of its own: it reads the channel from its web page or through its account and keeps its own
signed journal. Nothing here joins these journals. Records about the same thing, a text, its removal or its return, are
only matched, so the page can show who recorded it, when, and who has no record of it."""
import json
import time
from datetime import datetime, timedelta, timezone

from .group_overview import allowed_silence, interruptions, iso, observed
from .public_channels import CHANNEL_EVENTS, FEED, SOURCE
from .verify import parse_time

CONTENT = ("message.new", "message.snapshot", "message.edited", "message.recovered")
GONE = ("message.missing_on_recheck", "message.deleted")
ROOT, PARTIAL = "default", "partial"
# A witness is given this long to receive what another one has already recorded.
GRACE = timedelta(seconds=60)
# Telegram sends nothing by itself from a channel the account has not joined: the account asks for it at the interval
# Telegram sets, two minutes at most, and waits longer when Telegram tells it to.
ASKED = timedelta(minutes=5)
# Two edits that leave the text as it was are taken for the same one only when they were noticed close together.
CLOSE = timedelta(hours=1)
WINDOW = timedelta(days=7)
BATCH, REACH, SECONDS = 200, 4000, 4
GAPS = 20
FOLLOWED = ("target.changed", "source.added", "target.removed")


class Witness:
    """One workspace as a witness of the channels this access may read in it."""
    def __init__(self, workspace, label, app, allowed):
        self.workspace, self.label, self.app, self.allowed = workspace, label, app, allowed
        self.store, self.pages = app.state.store, app.state.public_channels
        with self.store.reading() as db:
            self.recorded = {row[0] for row in db.execute("SELECT chat_id FROM known_chat_index")}
        self.targets = {item["chat_id"]: item for item in self.store.targets()}
        self.periods, self.starts, self.spans = None, {}, {}

    def opens(self, chat_id):
        return self.allowed is None or chat_id in self.allowed

    def kind(self, chat_id):
        """How this workspace follows the channel now, or None."""
        target = self.targets.get(chat_id)
        if target and target["enabled"]:
            return "account"
        return "page" if chat_id in self.pages.entries else None

    def knows(self, chat_id):
        return self.opens(chat_id) and (chat_id in self.recorded or self.kind(chat_id) is not None)

    def head(self, chat_id):
        with self.store.reading() as db:
            return db.execute("SELECT max(seq) FROM events WHERE chat_id=?", (chat_id,)).fetchone()[0] or 0

    def state(self, chat_id):
        """Whether it is watching now: "watching", "paused", "stopped", "signed_out" or "unavailable"."""
        if self.kind(chat_id) == "page":
            return self.pages.watched({chat_id})[str(chat_id)]
        collector = self.app.state.collector
        return "signed_out" if collector.authorization_required else "watching" if collector.running else "stopped"

    def since(self, chat_id):
        """When it began to follow the channel, as far as its journal says."""
        if chat_id not in self.starts:
            page, found = self.kind(chat_id) == "page", None
            if page:
                found = self.pages.entries[chat_id]["added_at"]
            else:
                with self.store.reading() as db:
                    rows = db.execute("SELECT observed_at,kind='target.removed' OR json_extract(payload,'$.enabled')=0 AS off "
                                      "FROM events WHERE chat_id=? AND kind IN (?,?,?) ORDER BY seq", (chat_id, *FOLLOWED))
                    for row in rows:
                        found = None if row["off"] else found or row["observed_at"]
                    if found is None:
                        first = db.execute("SELECT observed_at FROM events WHERE chat_id=? ORDER BY seq LIMIT 1", (chat_id,)).fetchone()
                        found = first and first[0]
            self.starts[chat_id] = found and parse_time(found)
        return self.starts[chat_id]

    def page_read(self, chat_id, moment):
        """When the page of this channel was read without interruption, from a week before this moment at the latest."""
        if chat_id not in self.spans or self.spans[chat_id][0] > moment - WINDOW:
            since = moment - 2 * WINDOW
            self.spans[chat_id] = since, page_periods(self, chat_id, since, datetime.now(timezone.utc))
        return self.spans[chat_id][1]

    def account_periods(self, moment):
        """When the account was observing, from a week before this moment at the latest."""
        if self.periods is None or self.periods[0] > moment - WINDOW:
            # Read with a reserve, so that a list going back in time does not read the journal again for every line.
            since = moment - 2 * WINDOW
            self.periods = since, observed(self.store, iso(since))
        return self.periods[1]

    def looked(self, chat_id, number, at):
        """Whether it was following the channel at that moment and has looked at this post since: only then does the lack
        of a record say something."""
        kind, since = self.kind(chat_id), self.since(chat_id) if self.kind(chat_id) else None
        if since is None or since > at:
            return False
        if kind == "account":
            collector, grace = self.app.state.collector, GRACE
            if chat_id in collector.read_without_joining():
                grace = ASKED
                if any(item["chat_id"] == chat_id for item in (getattr(collector, "short_poll_state", None) or {}).get("waiting", ())):
                    return False
            return datetime.now(timezone.utc) - at > grace and any(
                low <= at and at + grace <= high for low, high in self.account_periods(at))
        entry = self.pages.entries[chat_id]
        if entry["paused"] or entry.get("low") is None or not any(
                low <= at and at + GRACE <= high for low, high in self.page_read(chat_id, at)):
            return False
        # The newest posts are on the page of every check; older ones are read again in turn.
        seen = entry.get("checked_at") if number >= entry["low"] else entry.get("reread")
        return bool(seen) and parse_time(seen) > at + GRACE


def crowd(app, principal):
    """The workspaces this access opens, the one the page belongs to first."""
    registry = getattr(app.state, "profiles", None)
    entries = list(registry.entries.items()) if registry else [(ROOT, {"label": "", "app": app})]
    return [Witness(key, entry["label"], entry["app"], principal.chats(key))
            for key, entry in entries if entry.get("app") is not None and principal.opens(key)]


def words(record):
    """The text of a record for comparison, None when it cannot be compared: the page withholds some posts and shows the
    caption of an album under its first item."""
    if record["withheld"] or record["grouped_id"] and not record["text"]:
        return None
    return " ".join((record["text"] or "").split())


def matched(records):
    """Facts about one post out of the records of all witnesses. Each fact holds at most one record of a witness."""
    facts, state, had = [], {}, set()
    for one in sorted(records, key=lambda one: (one["at"], one["workspace"], one["seq"])):
        who, text = one["workspace"], None
        last = state.get(who)
        if one["kind"] in GONE:
            sort = "gone"
            state[who] = (last[0] if last else None, True)
        else:
            text = words(one)
            sort = "text" if last is None else "back" if last[1] else \
                "same" if text is None or last[0] is None or text == last[0] else "text"
            state[who] = (text, False)
            had.add(who)
        one["sort"] = sort
        for fact in reversed(facts):
            if fact["sort"] == sort and all(other["workspace"] != who for other in fact["records"]) and (
                    sort not in ("text", "same") or text is None or fact["text"] in (None, text)) and (
                    sort != "same" or one["at"] - fact["records"][0]["at"] <= CLOSE):
                fact["records"].append(one)
                fact["text"] = fact["text"] if text is None else text
                break
        else:
            facts.append({"sort": sort, "text": text, "was": last[0] if last and sort == "gone" else None, "records": [one],
                          "had": frozenset(had)})
    for fact in facts:
        # An edit says more than the text alone, and history read later says less; among equals the first one counts.
        fact["lead"] = min(fact["records"], key=lambda one: (
            {"message.edited": 0, "message.snapshot": 2}.get(one["kind"], 1), one["at"], one["workspace"]))
    return facts


def records(witness, posts):
    """What this workspace recorded about these (channel, post) pairs, by pair."""
    found, posts = {}, [pair for pair in posts if witness.opens(pair[0])]
    kinds = CONTENT + GONE
    with witness.store.reading() as db:
        for start in range(0, len(posts), 400):
            for row in db.execute(
                    "SELECT e.seq,e.hash,e.kind,e.chat_id,e.message_id,e.observed_at,e.source_at,json_extract(e.payload,'$.text') AS text,"
                    "json_extract(e.payload,'$.source') AS source,json_extract(e.payload,'$.grouped_id') AS grouped_id,"
                    "json_extract(e.payload,'$.public_page.withheld') AS withheld FROM json_each(?) p CROSS JOIN events e ON "
                    "e.chat_id=json_extract(p.value,'$[0]') AND e.message_id=json_extract(p.value,'$[1]') WHERE e.kind IN ("
                    + ",".join("?" * len(kinds)) + ")", (json.dumps(posts[start:start + 400]), *kinds)):
                found.setdefault((row["chat_id"], row["message_id"]), []).append({
                    **{key: row[key] for key in ("seq", "hash", "kind", "observed_at", "source_at", "text", "source", "grouped_id",
                                              "withheld")},
                    "workspace": witness.workspace, "at": parse_time(row["observed_at"])})
    return found


def facts_by_post(witnesses, posts):
    """Every fact about these (channel, post) pairs, with the number of its post."""
    together = {}
    for witness in witnesses:
        for pair, found in records(witness, posts).items():
            together.setdefault(pair, []).extend(found)
    return [(pair[1], fact) for pair, found in together.items() for fact in matched(found)]


def facts_of(witnesses, posts):
    """The fact each lead record stands for, by (workspace, seq)."""
    return {(fact["lead"]["workspace"], fact["lead"]["seq"]): fact for _, fact in facts_by_post(witnesses, posts)}


def absent(fact, witnesses, chat_id, number):
    """Witnesses that were watching and have no record of this. Captions of albums, edits that leave the text as it was
    and history are not compared: the page and an account show them differently. A post is missed only by those who had it."""
    if fact["sort"] == "same" or fact["lead"]["kind"] == "message.snapshot" \
            or fact["sort"] == "text" and any(one["grouped_id"] or one["withheld"] for one in fact["records"]):
        return []
    have = {one["workspace"] for one in fact["records"]}
    return [one.workspace for one in witnesses if one.workspace not in have and one.opens(chat_id)
            and (fact["sort"] != "gone" or one.workspace in fact["had"])
            and one.kind(chat_id) and one.looked(chat_id, number, fact["lead"]["at"])]


def described(fact, missing):
    """Who recorded a fact: the first one with its time, the others with how much later they noticed it."""
    live = [one["at"] for one in fact["records"] if one["kind"] != "message.snapshot"]
    first = min(live) if live else None
    return {"witnesses": [{
        "workspace": one["workspace"], "kind": "page" if one["source"] == SOURCE else "account", "at": one["observed_at"],
        "seq": one["seq"], "history": one["kind"] == "message.snapshot",
        "later": None if one["kind"] == "message.snapshot" or first is None else round((one["at"] - first).total_seconds(), 1)}
        for one in sorted(fact["records"], key=lambda one: (one["kind"] == "message.snapshot", one["at"]))], "absent": missing}


def shared(witnesses, chat_ids):
    """The channels that more than one workspace has something to say about."""
    return {chat_id for chat_id in chat_ids if sum(one.knows(chat_id) for one in witnesses) > 1}


def search(witnesses, chat_ids, text, allowed):
    """The posts with these words in any journal."""
    found, more = {}, False
    for one in witnesses:
        those = [chat_id for chat_id in chat_ids if one.knows(chat_id)]
        if those:
            posts, further = one.pages.search(those, text, allowed)
            found.update(dict.fromkeys(posts))
            more = more or further
    return list(found), more


def place(value):
    """The place a list was read to: time, sequence number and workspace."""
    if not value:
        return None
    at, seq, *workspace = value.split("|")
    return at, int(seq), workspace[0] if workspace else ROOT


def feed(witnesses, chat_ids, kind="all", before=None, limit=40, posts=None):
    """The feed of the page out of all journals, newest first: every fact once, under the record that says most about it."""
    kinds, own = FEED["all" if kind == PARTIAL else kind], witnesses[0].workspace
    crowded, position, items, scanned = shared(witnesses, chat_ids), place(before), [], 0
    until, size = time.monotonic() + SECONDS, max(BATCH if kind == PARTIAL else limit + 1, 2)
    while True:
        batch = []
        for one in witnesses:
            chats = [chat_id for chat_id in chat_ids if one.opens(chat_id) and (one.workspace == own or chat_id in crowded)]
            if kind == PARTIAL:
                chats = [chat_id for chat_id in chats if chat_id in crowded]
            wanted = kinds + (CHANNEL_EVENTS if kind == "all" and posts is None and one.workspace == own else ())
            batch += [(row["at"], row["seq"], one.workspace, one, row) for row in one.pages.rows(
                chats, wanted, position and position[:2], size, posts, position is not None and one.workspace < position[2])]
        # Only as many as one journal gives at a time are in the right order across all of them.
        batch.sort(key=lambda item: item[:3], reverse=True)
        more, batch = len(batch) > size - 1, batch[:size - 1]
        facts = facts_of(witnesses, sorted({(row["chat_id"], row["message_id"]) for *_, row in batch
                                            if row["message_id"] and row["chat_id"] in crowded}))
        for at, seq, workspace, one, row in batch:
            scanned, extra = scanned + 1, None
            if row["message_id"] and row["chat_id"] in crowded:
                fact = facts.get((workspace, seq))
                if fact is not None:
                    missing = absent(fact, witnesses, row["chat_id"], row["message_id"])
                    extra = described(fact, missing)
                if fact is None or kind == PARTIAL and not missing:
                    position = at, seq, workspace
                    continue
            position = at, seq, workspace
            shown = one.pages.shown([row], crowded)[0]
            items.append({**shown, **(extra or {}), **({"workspace": workspace} if workspace != own else {})})
            if len(items) == limit:
                break
        full = len(items) == limit
        if full or not more or scanned >= REACH or time.monotonic() > until:
            rest = more or full and position != batch[-1][:3]
            return {"items": items, "next_before": "|".join(map(str, position)) if rest and position else None,
                    "labels": {one.workspace: one.label for one in witnesses}}


def listed(witnesses, listing):
    """Adds to each channel of the list who else keeps a record of it, and marks that change with their records."""
    if len(witnesses) < 2:
        return listing
    for channel in listing["channels"]:
        chat_id = channel["chat_id"]
        those = [one for one in witnesses if one.knows(chat_id)]
        if len(those) > 1:
            channel["witnesses"] = [{"workspace": one.workspace, "label": one.label, "kind": one.kind(chat_id),
                                     "state": one.state(chat_id) if one.kind(chat_id) else None} for one in those]
            channel["heads"] = [one.head(chat_id) for one in those[1:]]
    return listing


def held_before(db, chat_id, start):
    """What already kept the page from being read at this moment: a loss of the page or a pause with no end before it."""
    held = set()
    for name, ends, begins in (("page", ("public_channel.available",), "kind='coverage.gap' AND json_extract(payload,'$.source')='"
                                + SOURCE + "'"),
                               ("pause", ("public_channel.resumed",), "kind='public_channel.paused'")):
        # A channel put on the list again starts afresh.
        ends += ("public_channel.added",)
        last = db.execute("SELECT kind FROM events WHERE chat_id=? AND observed_at<? AND (kind IN (?,?) OR " + begins
                          + ") ORDER BY seq DESC LIMIT 1", (chat_id, iso(start), *ends)).fetchone()
        if last and last[0] not in ends:
            held.add(name)
    return held


def page_periods(witness, chat_id, start, now):
    """When the web page was read without interruption: between a loss of the page, a pause or a stop and its end."""
    periods, begun = [], start
    with witness.store.reading() as db:
        rows = db.execute(
            "SELECT kind,observed_at,payload,(SELECT p.observed_at FROM events p WHERE p.seq=events.seq-1) AS before FROM events WHERE observed_at>=? AND (chat_id=? AND kind IN ("
            "'coverage.gap','public_channel.available','public_channel.paused','public_channel.resumed','public_channel.added') OR kind IN "
            "('process.started','process.stopped')) ORDER BY seq", (iso(start), chat_id)).fetchall()
        held = held_before(db, chat_id, start)
    for row in rows:
        payload, at = json.loads(row["payload"]), parse_time(row["observed_at"])
        if row["kind"] == "public_channel.added":
            # Put on the list again: what held it before no longer counts.
            if held and not held - {"page", "pause"}:
                begun = at
            held -= {"page", "pause"}
            continue
        if row["kind"] == "coverage.gap":
            if payload.get("source") != SOURCE:
                continue
            # The page is given up after several failures; what was missed begins after the last good check.
            at, change = parse_time(payload.get("last_check") or row["observed_at"]), ("page", True)
        else:
            change = {"public_channel.available": ("page", False), "public_channel.paused": ("pause", True),
                      "public_channel.resumed": ("pause", False), "process.stopped": ("process", True),
                      "process.started": ("process", False)}[row["kind"]]
        if change == ("process", False) and "process" not in held:
            # The program ended without a last record; the one before this start is the last sign of it.
            at = parse_time(row["before"] or row["observed_at"])
            if not held:
                periods.append((begun, max(begun, at)))
            held.add("process")
        elif change[1] and not held:
            periods.append((begun, max(begun, at)))
        stopped = bool(held)
        (held.add if change[1] else held.discard)(change[0])
        if stopped and not held:
            begun = parse_time(row["observed_at"])
    if not held:
        periods.append((begun, now))
    return periods


def covered(low, high, periods, allowed):
    return not interruptions(periods, low, high, allowed)


def stretches(witness, chat_id, start, end):
    """When this witness was watching the channel between two moments."""
    if witness.kind(chat_id) == "page":
        found = page_periods(witness, chat_id, start, end)
    else:
        found = observed(witness.store, iso(start - WINDOW))
    return [(max(low, start), min(high, end)) for low, high in found if high > start and low < end]


def gaps_of(witness, witnesses, periods, chat_id, start, end, last=None):
    """The interruptions of one witness, who of the others was watching meanwhile and how much they recorded."""
    gaps = []
    for low, high in interruptions(periods[witness.workspace], start, end, timedelta(seconds=allowed_silence(witness.store)))[-(last or 0):]:
        others = [other for other in witnesses if other is not witness and other.workspace in periods and covered(
            low, high, periods[other.workspace], timedelta(seconds=allowed_silence(other.store)))]
        gaps.append({"from": iso(low), "to": None if high == end else iso(high), "seconds": round((high - low).total_seconds()),
                     "covered_by": [other.workspace for other in others],
                     "records": max((recorded_between(other, chat_id, low, high) for other in others), default=0)})
    return gaps


def detail(witnesses, chat_id):
    """Each witness of a channel with its interruptions over the last week, and who was watching meanwhile."""
    now = datetime.now(timezone.utc)
    those, periods, starts = [one for one in witnesses if one.knows(chat_id)], {}, {}
    for one in those:
        if one.kind(chat_id) is None:
            continue
        start = starts[one.workspace] = max(now - WINDOW, one.since(chat_id) or now)
        periods[one.workspace] = stretches(one, chat_id, start, now)
    result = []
    for one in those:
        with one.store.reading() as db:
            count, last = db.execute("SELECT count(*),max(observed_at) FROM events WHERE chat_id=? AND kind IN ("
                                     + ",".join("?" * len(CONTENT + GONE)) + ")", (chat_id, *CONTENT, *GONE)).fetchone()
        item = {"workspace": one.workspace, "label": one.label, "kind": one.kind(chat_id), "records": count, "last_at": last,
                "state": one.state(chat_id) if one.kind(chat_id) else None, "since": None, "gaps": []}
        if one.kind(chat_id):
            start = one.since(chat_id)
            item["since"] = start and iso(start)
            item["gaps"] = gaps_of(one, those, periods, chat_id, starts[one.workspace], now, GAPS)[::-1]
        result.append(item)
    known = {one.workspace for one in those if one.kind(chat_id)}
    return {"witnesses": result, "window_days": WINDOW.days, "available": [
        {"workspace": one.workspace, "label": one.label, "signed_in": signed_in(one), "read_before": chat_id in one.recorded}
        for one in witnesses if one.workspace != ROOT and one.workspace not in known and one.allowed is None]}


def signed_in(witness):
    collector = witness.app.state.collector
    return bool(collector.vault.read("credentials").get("session")) and not collector.authorization_required


def recorded_between(witness, chat_id, low, high):
    with witness.store.reading() as db:
        return db.execute("SELECT count(*) FROM events WHERE chat_id=? AND observed_at>=? AND observed_at<=? AND kind IN ("
                          + ",".join("?" * len(CONTENT + GONE)) + ") AND kind!='message.snapshot'",
                          (chat_id, iso(low), iso(high), *CONTENT, *GONE)).fetchone()[0]
