"""Collects public channels from their web page, without a Telegram account, into the same signed journal."""
import asyncio
import hashlib
import importlib.util
import json
import logging
import random
import secrets
import shutil
import threading
import time
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from . import channel_search, crypto_ids, netclient, public_page, public_patterns, qr_codes, watchlists
from .alerts import alert_settings
from .fulltext import Query as SearchQuery
from .indicators import ton_valid
from .journal_index import SHOWN_AT
from .media_jobs import durable_replace, sync_file
from .media_preview import content_type
from .monitoring import capture_settings, media_action
from .network import NetworkConfig
from .public_findings import Findings, as_entry, recognise
from .store import utcnow
from .workers import complete_in_thread

LOG = logging.getLogger("tgwitness.public_channels")
SETTING, DIRECT, SOURCE = "public_channels", "public_channels_direct", public_page.SOURCE
MAX_CHANNELS = 200
AGENT = "Mozilla/5.0 (compatible)"
PAGE_BYTES, PAGE_SECONDS, PAUSE = 4 * 1024 * 1024, 30, 0.5
CATCH_UP, BACKFILL, RECHECK, LATE = 10, 10, 2, 60
# How much of a long history is read at a time while other channels wait for their newest posts.
BACKFILL_LATE = 2
FILE_WORKERS = 3
CODES, PICTURES = "public_channels_codes", 50
READ_SECONDS = 4
# Telegram now and then answers "no such page" for a channel that has one, and shows it a second later.
REFUSED_AGAIN = (1, 3)
CONFIRM, FILE_ATTEMPTS, LOOKED = 30, 3, 2000
FILE_WAITS, LONGEST_WAIT = 14, 6 * 3600
FREE_BYTES = 64 * 1024 * 1024
SEARCH_PAGE, SEARCH_REACH = 200, 1000
SUMMARY_SECONDS = 3600
RHYTHM = ((3600, 60), (86400, 180), (7 * 86400, 600))
QUIET, OFFLINE, OVERDUE = 1800, 300, 900
FEED = {"all": ("message.new", "message.snapshot", "message.edited", "message.recovered", "message.missing_on_recheck",
                "message.deleted"),
        "edited": ("message.edited",), "missing": ("message.missing_on_recheck", "message.deleted"), "new": ("message.new",)}
CHANNEL_EVENTS = ("public_channel.changed", "public_channel.available", "coverage.gap")
NOT_FOUND = "Post not found"
NO_PAGE = ("This channel has no public web page: it is private, does not exist, is a group, or its owner turned the "
           "preview off. A connected account can still collect it.")
OTHER_CHANNEL = "This @name now belongs to another channel. Nothing from it was saved; add it again to follow the new one."
UNCONFIRMED = ("The page shows no posts, so it cannot confirm that this is still the same channel. Nothing was marked as "
               "removed.")
BY_ACCOUNT = "This channel is already collected through the connected account, which sees more than the web page."
MISSING = ("The public page no longer shows this post and its own link answers that the post was not found. It was "
           "deleted or hidden between two checks; the page does not say when or by whom.")
COPY = ("The copy published on the channel's public page. Telegram re-encodes photos for the page, so its hash differs "
        "from the hash of the original file.")
READING = ("Read from the channel's public web page, without an account. Edits and removals between two checks are seen "
           "only as their result; counters are rounded by the page.")
ASLEEP = "TgWitness was not running: messages sent and deleted in this time could not be recorded."
READ_LATE = "The page was read much later than planned: many channels were waiting, or Telegram asked to slow down."
HISTORY = {"page": 0, "100": 5, "500": 25, "all": None}


class NewChannel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    link: str = Field(min_length=1, max_length=300)
    history: Literal["page", "100", "500", "all"] = "100"


class Glance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    link: str = Field(min_length=1, max_length=300)


class DirectRoute(BaseModel):
    model_config = ConfigDict(extra="forbid")
    direct: StrictBool


class Watched(BaseModel):
    """A found value with its kind, or words the operator typed."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: str = Field(default="", max_length=20)
    value: str = Field(min_length=1, max_length=500)
    on: StrictBool = True


def permitted(store, setting):
    """Whether the operator's permission still stands. It ends with any change of the workspace's connection policy and does
    not come back when the old policy does."""
    saved = store.get_setting(setting, None)
    if saved and saved["policy"] != store.get_setting("route_policy", None):
        store.set_setting(setting, None)
        return False
    return bool(saved)


class Refused(ValueError):
    pass


def posted_seconds(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return 0


def interval(entry, now):
    """Seconds to the next check: short while the channel is posting, longer the quieter it is."""
    age = now - posted_seconds(entry.get("last_post"))
    return next((pause for limit, pause in RHYTHM if age < limit), QUIET)


def saved_payloads(store, chat_id, ids):
    """The newest saved content of these posts with the state the journal holds for each."""
    found, ids = {}, sorted(ids)
    with store.reading() as db:
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            for row in db.execute(
                    "SELECT m.message_id,m.deleted,m.missing,e.seq,e.hash,e.payload FROM message_state_index m "
                    "JOIN events e ON e.seq=m.text_seq WHERE m.chat_id=? AND m.message_id IN ("
                    + ",".join("?" * len(part)) + ")", (chat_id, *part)):
                # The state keeps a deletion for good; a post seen after it is not gone any more.
                gone = bool(row["missing"]) or bool(row["deleted"]) and db.execute(
                    "SELECT 1 FROM events WHERE chat_id=? AND message_id=? AND seq>? AND kind='message.deleted' LIMIT 1",
                    (chat_id, row["message_id"], row["seq"])).fetchone() is not None
                found[row["message_id"]] = {"seq": row["seq"], "hash": row["hash"], "payload": json.loads(row["payload"]),
                                            "gone": gone}
    return found


def files_of(saved, row, payload, link, gone):
    """The file this version of the post had and, for an edit that replaced it, the file it had before."""
    def newest(low, high):
        those = [item for item in reversed(saved) if low < (item.get("message_event") or 0) <= high]
        # The original an account saved comes before the page's copy of it.
        found = next((item for item in those if not item.get("baseline")), those[0] if those else None)
        return [{"sha256": found.get("media_sha256"), "mime_type": found.get("mime_type"),
                 "size": found.get("size")}] if found else []

    if gone:
        return newest(-1, link["seq"] if link else row["seq"]), []
    if row["kind"] != "message.edited" or not link:
        return newest(-1, row["seq"]), []
    before = newest(-1, link["seq"])
    # A replaced file that is still on its way is not shown as the old one.
    files = newest(link["seq"] if "media" in (link.get("changed") or []) else -1, row["seq"])
    return files, before if "media" in (link.get("changed") or []) or files != before else []


class PublicChannels:
    def __init__(self, collector):
        self.collector, self.store = collector, collector.store
        self.entries = {int(key): value for key, value in (self.store.get_setting(SETTING, {}) or {}).items()}
        self.guard, self.adding, self.locks = threading.RLock(), asyncio.Lock(), {}
        # The file queued last goes first: a fresh post's photo does not wait behind a long history.
        self.wakeup, self.queue, self.asked = asyncio.Event(), asyncio.LifoQueue(), 0.0
        self.offers, self.downloading = {}, set()
        self.findings, self.pictures = Findings(self.store), asyncio.Event()
        self.catalogue = channel_search.ChannelSearch(self)
        self.held_until, self.now, self.begun = 0.0, None, time.time()
        self.awake, self.slept = self.begun, (0.0, 0.0)

    def save(self):
        with self.guard:
            kept = json.loads(json.dumps({str(key): value for key, value in self.entries.items()}))
        self.store.set_setting(SETTING, kept)

    def lock(self, chat_id):
        return self.locks.setdefault(chat_id, asyncio.Lock())

    # Requests -----------------------------------------------------------------------------------------------------

    def route(self):
        """The route for requests outside Telegram's protocol. Without one, a direct connection the operator allowed
        for public channels alone; that permission ends when the workspace's connection policy is changed."""
        route = self.collector.outside_route()
        if route.kind == "none" and permitted(self.store, DIRECT) and self.can_allow():
            return NetworkConfig(kind="direct")
        return route

    def can_allow(self):
        saved = self.store.get_setting("route_policy", None)
        return saved is None or saved["exposure"] != "hide"

    def allow_direct(self, direct):
        with self.store.transaction():
            self.store.set_setting(DIRECT, {"policy": self.store.get_setting("route_policy", None)} if direct else None)
            self.store.append("public_channel.route", {
                "direct": direct, "source": SOURCE,
                "meaning": "The operator allowed t.me and its file servers to be opened directly from this computer, for "
                           "public channels only; they see its IP address." if direct
                           else "Direct requests for public channels were turned off."})
        self.hurry(self.entries.values())
        self.wakeup.set()

    @staticmethod
    def hurry(entries):
        """Checks these channels now. One that is late already keeps the time it was due, so the delay is not forgotten."""
        for entry in entries:
            entry["next"] = min(entry["next"], time.time())

    def pulse(self, expected=0):
        """Notices that the computer slept: far more time has passed since the last sign of work than was planned."""
        now = time.time()
        if now - self.awake > OVERDUE + expected:
            self.slept = self.awake, now
        self.awake = now

    async def ask(self, path):
        """One polite request to t.me through the route for requests outside Telegram's own protocol."""
        now = time.monotonic()
        self.asked = max(now, self.asked + PAUSE)
        await asyncio.sleep(self.asked - now)
        self.pulse()
        try:
            _, _, data = await netclient.request(
                "GET", "https://t.me/" + path, self.route(),
                headers={"User-Agent": AGENT, "Accept": "text/html", "Accept-Language": "en"},
                timeout=PAGE_SECONDS, limit=PAGE_BYTES)
        except netclient.HTTPError as exc:
            if 300 <= exc.status < 400 or exc.status == 404:
                raise public_page.PageError(NO_PAGE) from None
            if exc.status == 429:
                wait = exc.headers.get("retry-after", "")
                self.held_until = time.time() + min(3600, max(60, int(wait) if wait.isdigit() else 300))
            raise
        finally:
            self.pulse()
        return await asyncio.to_thread(public_page.page, data.decode("utf-8", "replace"))

    async def window(self, name, chat_id=None, before=None):
        path = "s/" + name + ("?before=" + str(before) if before else "")
        for wait in (*REFUSED_AGAIN, None):
            try:
                found = await self.ask(path)
                break
            except public_page.PageError:
                if wait is None:
                    raise
            await asyncio.sleep(wait)
        if not found["channel"] and not found["posts"]:
            raise public_page.PageError(NO_PAGE)
        owners = {post["channel_id"] for post in found["posts"]} - {None}
        if chat_id is not None and owners and owners != {public_page.CHANNEL_BASE - chat_id}:
            raise public_page.PageError(OTHER_CHANNEL)
        if chat_id is not None and not owners and (found["posts"] or before is None):
            raise public_page.PageError(UNCONFIRMED)
        return found

    async def removed(self, name, message_id):
        """True when the post's own page says it does not exist, False when it shows it, None when it says neither."""
        found = await self.ask(name + "/" + str(message_id) + "?embed=1&mode=tme")
        if found["error"] == NOT_FOUND:
            return True
        shown = {number for post in found["posts"] for number in (post["id"], *post["album"])}
        return False if message_id in shown else None

    # Journal ------------------------------------------------------------------------------------------------------

    def record(self, chat_id, entry, found, after=None, history=False):
        """Saves what is new or different on one page: posts above the ID after as new ones, older unsaved posts only
        while history is loaded. Returns the IDs the page shows and the files worth downloading."""
        with self.guard:
            kept = json.loads(json.dumps(entry))
            try:
                with self.store.transaction():
                    result = self.compare(chat_id, entry, found, after, history)
                    self.save()
                return result
            except BaseException:
                entry.clear()
                entry.update(kept)
                raise

    def compare(self, chat_id, entry, found, after, history):
        records = [item for post in found["posts"] for item in public_page.messages(post)]
        settings, shown, files = capture_settings(self.store), set(), {}
        captions, saved_captions = {}, {}
        sender = {"id": chat_id, "username": entry["name"], "display_name": entry["title"], "partial": True,
                  "meaning": "channel title on its public page at observation; names are mutable"}
        saved = saved_payloads(self.store, chat_id, [item["id"] for item in records])
        for item in records:
            if group := item["grouped_id"]:
                text = saved[item["id"]]["payload"].get("text") if item["id"] in saved else None
                captions[group] = captions.get(group) or item["text"]
                saved_captions.setdefault(group, set()).update([text] if text else [])
        for item in records:
            number, before = item["id"], saved.get(item["id"])
            shown.add(number)
            if before is None and not history and not (after is not None and number > after):
                continue
            payload = public_page.payload(item, chat_id)
            payload.update(sender_observation=sender, source=SOURCE, collector_account_id=None,
                           run_id=self.collector.run_id, meaning=READING)
            group = item["grouped_id"]
            changed = public_page.changes(before["payload"], payload, saved_captions.get(group, set()),
                                          captions.get(group, "")) if before else []
            # Once the first item of an album is deleted, its caption and label pass to the next one: a new reading, not
            # an edit of that item.
            passed = bool(changed) and "media" not in changed and bool(before["payload"].get("public_page")) \
                and before["payload"].get("grouped_id") != group
            if before is None:
                event = "message.snapshot" if after is None else "message.new"
            elif passed:
                event = "message.snapshot"
            elif changed:
                event = "message.edited"
                payload.update(editor_id=None, editor_visibility="the public page does not name the editor",
                               previous_version={"seq": before["seq"], "hash": before["hash"], "changed": changed})
            elif before["gone"]:
                event = "message.recovered"
            else:
                self.want(entry, item, None, settings, files)
                self.suspect(entry, item, settings, files, public_page.unsure_photo(before["payload"], payload))
                continue
            written = self.store.append(event, payload, chat_id, number,
                                        chat_id if event != "message.edited" else None, item["sent_at"])
            entry["tally"][event] = entry["tally"].get(event, 0) + 1
            if before is None or event == "message.recovered" or "media" in changed:
                self.want(entry, item, written, settings, files, chat_id)
            else:
                self.suspect(entry, item, settings, files, public_page.unsure_photo(before["payload"], payload))
        if found["posts"]:
            newest, low = found["posts"][-1], self.lowest(found, shown)
            entry["seen"] = max(entry.get("seen") or 0, *shown)
            if after is not None and low > after + 1:
                # Saved together with the newest post: a stop before the posts in between are read does not lose them.
                entry["behind"] = [(entry.get("behind") or [after])[0], low]
            if posted_seconds(newest["sent_at"]) > posted_seconds(entry.get("last_post")):
                entry["last_post"] = newest["sent_at"]
        return shown, files

    @staticmethod
    def lowest(found, shown):
        """The first post ID this stretch of the channel accounts for."""
        return min(shown) if shown and found["before"] is not None else 1

    def want(self, entry, item, event, settings, files, chat_id=None):
        """Queues a file the page offers under the workspace's download rules, or records why it is not saved."""
        media, number = item["media"], str(item["id"])
        waiting = entry["files"].get(number)
        if media is None or media["type"] not in public_page.FILES:
            return
        if event is None:
            if waiting and media["url"] and self.due(waiting):
                files[item["id"]] = {**media, "event": waiting[0]}
            return
        rule, reason = settings["types"][media["type"]], None
        if media_action(settings, rule, None) != "download":
            reason = ("media download disabled" if not settings["download_media"]
                      else "attachment type not collected by policy: " + media["type"])
            if not settings["record_disabled_media"]:
                return
        elif not media["url"]:
            reason = "the public page does not offer this file; open the post in Telegram to see it"
        if reason:
            self.store.append("media.skipped", {"message_event": event["seq"], "reason": reason, "source": SOURCE},
                              chat_id, item["id"])
            return
        entry["files"][number] = [event["seq"], 0]
        files[item["id"]] = {**media, "event": event["seq"]}
        if mark := self.file_mark(item):
            self.look(entry, number, mark)

    @staticmethod
    def due(waiting):
        """A file held back by a connection or disk problem is asked for again after a growing pause."""
        return len(waiting) < 4 or waiting[3] <= time.time()

    @staticmethod
    def file_mark(item, unsure=False):
        path = json.dumps(item["media"]["mark"]) if unsure else public_page.unnamed_file(item)
        return path and hashlib.sha256(path.encode()).hexdigest()[:16]

    @staticmethod
    def look(entry, number, mark):
        looked = entry.setdefault("looked", {})
        looked.pop(number, None)
        looked[number] = mark
        for old in list(looked)[:-LOOKED]:
            del looked[old]

    def suspect(self, entry, item, settings, files, unsure=False):
        """Queues a file for comparison with the saved copy when the page has no ID to tell them apart."""
        mark, number = self.file_mark(item, unsure), str(item["id"])
        if unsure and not item["media"]["url"]:
            return
        if mark and number not in entry["files"] and mark != entry.get("looked", {}).get(number) \
                and media_action(settings, settings["types"][item["media"]["type"]], None) == "download":
            files[item["id"]] = {**item["media"], "compare": mark}

    def alive(self, chat_id, low, high):
        found, below = [], None if high is None else high + 1
        while True:
            part = self.store.alive_message_ids(chat_id, below=below, limit=200)
            found += [number for number in part if number >= low]
            if len(part) < 200 or part[-1] < low:
                return found
            below = part[-1]

    async def missing(self, chat_id, entry, shown, low, high):
        """Records saved posts that this stretch of the page skips and whose own link says they do not exist."""
        absent = [number for number in await complete_in_thread(self.alive, chat_id, low, high) if number not in shown]
        # Any of them, so that posts whose own link says neither do not keep the others from being asked about.
        asked = absent if len(absent) <= CONFIRM else sorted(random.sample(absent, CONFIRM), reverse=True)
        gone = [number for number in asked if await self.removed(entry["name"], number)]
        if gone:
            # The name may have passed to another channel, or the posts come back, while their links were being asked.
            again = await self.window(entry["name"], chat_id)
            back = {number for post in again["posts"] for number in (post["id"], *post["album"])}
            gone = [number for number in gone if number not in back]
        for number in gone:
            def write(number=number):
                state = self.store.message_state(chat_id, number)
                if state["deleted"] or state["missing"] or not state["content"]:
                    return
                with self.guard:
                    entry["tally"]["message.missing_on_recheck"] = entry["tally"].get("message.missing_on_recheck", 0) + 1
                    entry["files"].pop(str(number), None)
                self.store.append("message.missing_on_recheck", {
                    "method": "public page read again, then the post requested by its own link", "source": SOURCE,
                    "last_saved_event": {"seq": state["content"]["seq"], "hash": state["content"]["hash"]},
                    "meaning": MISSING}, chat_id, number)

            await complete_in_thread(write)
        # A channel that wiped many posts is asked about the rest at once, not after its usual pause.
        entry["wiping"] = bool(gone) and len(absent) > len(asked)

    # Files --------------------------------------------------------------------------------------------------------

    def offer(self, chat_id, wanted):
        """Puts files in the queue: one place for each version of a post, with the newest address the page gave."""
        for number, media in wanted.items():
            key = (chat_id, number, media.get("event"))
            if key in self.downloading:
                continue
            if key not in self.offers:
                self.queue.put_nowait(key)
            self.offers[key] = media

    async def files_loop(self):
        while True:
            await self.fetch(await self.queue.get())

    async def fetch(self, key):
        media, entry = self.offers.pop(key, None), self.entries.get(key[0])
        if media is None or entry is None:
            return
        self.downloading.add(key)
        try:
            await self.download(key[0], entry, key[1], media)
        except Exception:
            LOG.exception("A file from a public channel could not be saved")
        finally:
            self.downloading.discard(key)

    def settle(self, entry, number, seq, state=None):
        """Changes what is known about a waiting file, unless a newer version of the post is already waiting for its own."""
        with self.guard:
            if (entry["files"].get(str(number)) or [None])[0] != seq:
                return
            if state is None:
                del entry["files"][str(number)]
            else:
                entry["files"][str(number)] = [seq, *state]

    def saved_file(self, chat_id, number):
        """The last copy of this file from the page. An original saved by an account always differs from it."""
        with self.store.reading() as db:
            row = db.execute("SELECT payload FROM events WHERE chat_id=? AND message_id=? AND kind='media.saved' AND "
                             "json_extract(payload,'$.source')=? ORDER BY seq DESC LIMIT 1", (chat_id, number, SOURCE)).fetchone()
        return json.loads(row[0])["media_sha256"] if row else None

    @staticmethod
    def passing(exc):
        """Whether a file failed because of the connection, the file server or the disk rather than the file itself."""
        if isinstance(exc, netclient.HTTPError):
            return exc.status == 429 or exc.status >= 500
        return isinstance(exc, (netclient.RouteError, OSError, EOFError))

    def replaced(self, chat_id, entry, number, media, earlier, outcome):
        """Records an edit when the file of an edited post is no longer the saved one."""
        with self.guard:
            if outcome["media_sha256"] != earlier:
                with self.store.transaction():
                    before = saved_payloads(self.store, chat_id, [number]).get(number)
                    if before is None or before["gone"]:
                        return
                    payload = {**before["payload"], "run_id": self.collector.run_id, "editor_id": None,
                               "editor_visibility": "the public page does not name the editor",
                               "previous_version": {"seq": before["seq"], "hash": before["hash"], "changed": ["media"],
                                                    "media_sha256": earlier}}
                    event = self.store.append("message.edited", payload, chat_id, number, None, payload.get("sent_at"))
                    self.store.append("media.saved", {"message_event": event["seq"], "source": SOURCE, **outcome},
                                      chat_id, number)
                entry["tally"]["message.edited"] = entry["tally"].get("message.edited", 0) + 1
            self.look(entry, str(number), media["compare"])

    async def download(self, chat_id, entry, number, media):
        earlier, waiting, comparing = None, entry["files"].get(str(number)), media.get("compare")
        if comparing:
            if waiting or entry.get("looked", {}).get(str(number)) == comparing:
                return
            earlier = await complete_in_thread(self.saved_file, chat_id, number)
            content = (await complete_in_thread(saved_payloads, self.store, chat_id, [number])).get(number)
            if content is None:
                return
            waiting = [content["seq"], 0]
        if not waiting or waiting[0] != media.get("event", waiting[0]):
            return
        (seq, attempts), waits = waiting[:2], waiting[2] if len(waiting) > 2 else 0
        rule = capture_settings(self.store)["types"][media["type"]]
        limit, folder = rule["max_mb"] * 1024 ** 2, self.store.root / "media"
        folder.mkdir(exist_ok=True)
        temp, received, kind, outcome = folder / ("part-public-" + secrets.token_hex(8)), 0, "media.saved", {}
        try:
            if shutil.disk_usage(folder).free < limit + FREE_BYTES:
                raise OSError("insufficient_free_space")
            with temp.open("wb") as stream:
                async def sink(chunk):
                    nonlocal received
                    received += len(chunk)
                    if received > limit:
                        raise OverflowError
                    stream.write(chunk)

                await asyncio.wait_for(netclient.request(
                    "GET", media["url"], self.route(), headers={"User-Agent": AGENT}, sink=sink,
                    timeout=PAGE_SECONDS), 60 + limit // (64 * 1024))
            if not received:
                raise ValueError("empty_file")
            digest, mime = await complete_in_thread(self.keep, temp, folder)
            attribute = next((a for a in (media["media"].get("document") or {}).get("attributes") or []
                              if a.get("duration") is not None), {})
            outcome = {"media_sha256": digest, "size": received, "original_name": None, "mime_type": mime,
                       "media_kind": media["type"], "duration_seconds": attribute.get("duration"), "meaning": COPY}
        except OverflowError:
            kind, outcome = "media.skipped", {"reason": "attachment above the size limit", "limit_bytes": limit}
        except Exception as exc:
            if comparing:
                return
            passing = self.passing(exc)
            attempts, waits = attempts + (not passing), waits + passing
            self.settle(entry, number, seq, [attempts, waits, time.time() + min(LONGEST_WAIT, 60 * 2 ** (waits - 1))]
                        if passing else [attempts, waits, 0])
            if attempts < FILE_ATTEMPTS and waits < FILE_WAITS:
                return
            kind, outcome = "media.failed", {"error_type": type(exc).__name__}
        finally:
            temp.unlink(missing_ok=True)
        if comparing and kind != "media.saved":
            return
        if earlier:
            await complete_in_thread(self.replaced, chat_id, entry, number, media, earlier, outcome)
            self.pictures.set()
            return
        # Without an earlier copy from the page there is nothing to compare with yet: this one is what later ones meet.
        await complete_in_thread(self.store.append, kind, {"message_event": seq, "source": SOURCE, **outcome,
                                                           **({"baseline": True} if comparing else {})}, chat_id, number)
        if comparing:
            with self.guard:
                self.look(entry, str(number), comparing)
        else:
            self.settle(entry, number, seq)
        self.pictures.set()

    def keep(self, temp, folder):
        sync_file(temp)
        with temp.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        mime, target = content_type(temp), folder / digest
        if not target.exists():
            durable_replace(temp, target)
            if self.collector.media_library is not None:
                self.collector.media_library.adopt(target, digest)
        return digest, mime

    # Pictures -----------------------------------------------------------------------------------------------------

    def read_codes(self, chat_id):
        """Reads QR codes in the next saved pictures of a channel. The place is saved before a picture is opened, so
        one that stops the program is not opened again after a restart. Returns False when nothing is left."""
        done = self.store.get_setting(CODES, {}) or {}
        with self.store.reading() as db:
            rows = db.execute("SELECT seq,hash,observed_at,message_id,payload FROM events WHERE chat_id=? AND seq>? AND "
                              "kind='media.saved' ORDER BY seq LIMIT ?",
                              (chat_id, done.get(str(chat_id), 0), PICTURES)).fetchall()
        for row in rows:
            done[str(chat_id)] = row["seq"]
            payload = json.loads(row["payload"])
            digest = payload.get("media_sha256")
            if payload.get("mime_type") not in qr_codes.IMAGE_TYPES or not isinstance(digest, str):
                continue
            with self.store.reading() as db:
                known = db.execute("SELECT 1 FROM events WHERE chat_id=? AND message_id=? AND kind='media.qr_decoded' AND "
                                   "json_extract(payload,'$.media_sha256')=?", (chat_id, row["message_id"], digest)).fetchone()
            data = None if known else qr_codes.bytes_of(self.store.root / "media", digest)
            if data is None:
                continue
            self.store.set_setting(CODES, done)
            try:
                found = qr_codes.decode(data)
            except ValueError:
                continue
            if found:
                qr_codes.record(self.store, digest, found, {"seq": row["seq"], "hash": row["hash"]}, row["observed_at"],
                                chat_id, row["message_id"])
        if rows:
            self.store.set_setting(CODES, done)
        return len(rows) == PICTURES

    async def codes_loop(self):
        while importlib.util.find_spec("cv2") is not None:
            self.pictures.clear()
            for chat_id in list(self.entries):
                try:
                    while await complete_in_thread(self.read_codes, chat_id):
                        pass
                except LookupError:
                    return
                except Exception:
                    LOG.exception("QR codes in saved pictures could not be read")
            await self.look_for_watched()
            await self.pictures.wait()

    async def look_for_watched(self):
        """Compares what was saved since the last look with the watchlists, whether or not notifications are on."""
        try:
            await complete_in_thread(watchlists.scan_new, self.store, False)
        except Exception:
            LOG.exception("New records could not be compared with the watchlists")

    # Checks -------------------------------------------------------------------------------------------------------

    async def read(self, chat_id, entry, before=None, after=None, history=False):
        """Reads one stretch of the channel: saves it, confirms what is gone from it and queues its files."""
        found = await self.window(entry["name"], chat_id, before)
        shown, wanted = await complete_in_thread(self.record, chat_id, entry, found, after, history)
        low = self.lowest(found, shown)
        entry["pages"] += 1
        if shown or before is None:
            await self.missing(chat_id, entry, shown, low, None if before is None else before - 1)
        self.offer(chat_id, wanted)
        return found, low

    async def check(self, chat_id, entry):
        previous = entry.get("seen") or 0
        found, low = await self.read(chat_id, entry, after=previous)
        entry["low"] = low
        self.describe(chat_id, entry, found)
        if entry.get("wiping"):
            return
        # Posts published since the last check that no longer fit on the newest page.
        if entry.get("behind"):
            floor = entry["behind"][0]
            for _ in range(CATCH_UP):
                _, reached = await self.read(chat_id, entry, entry["behind"][1], after=floor)
                entry["behind"][1] = reached
                if reached <= floor + 1 or reached == 1:
                    entry["behind"] = None
                    break
        # When other channels wait for their check, their newest posts come before this one's history.
        late = any(not other["paused"] and time.time() - other["next"] > LATE
                   for key, other in list(self.entries.items()) if key != chat_id and other["next"])
        if entry.get("back"):
            for _ in range(BACKFILL_LATE if late else BACKFILL):
                if entry["left"] == 0 or not entry["back"]:
                    break
                _, reached = await self.read(chat_id, entry, entry["back"], history=True)
                entry["back"] = reached if reached > 1 and reached < entry["back"] else None
                entry["left"] = None if entry["left"] is None else entry["left"] - 1
            if entry["left"] == 0 or not entry["back"]:
                entry["back"] = None
            return
        # Older saved posts are read again in turn, so an edit or removal deep in the history is noticed too. When other
        # channels wait, only one check in ten looks back.
        for _ in range(RECHECK if not late or random.random() < .1 else 0):
            start = entry.get("cursor") or low
            if not entry.get("cursor"):
                entry["round"] = utcnow()
            older = await complete_in_thread(self.store.alive_message_ids, chat_id, start, 1)
            if not older:
                entry.update(cursor=None, reread=entry.get("round"))
                break
            _, reached = await self.read(chat_id, entry, before=older[0] + 1)
            if entry.get("wiping"):
                break
            entry["cursor"] = reached if 1 < reached < start else None
            if entry["cursor"] is None:
                entry["reread"] = entry.get("round")
                break

    def describe(self, chat_id, entry, found):
        facts = found["channel"] or {}
        before = {key: entry.get(key) for key in ("title", "about", "name")}
        for key in ("title", "about", "subscribers"):
            # A page with the channel's title but without a description shows that the description was removed.
            if facts.get(key) or key == "about" and facts.get("title"):
                entry[key] = facts.get(key)
        if facts.get("username") and public_page.NAME.fullmatch(facts["username"]):
            entry["name"] = facts["username"]
        after = {key: entry.get(key) for key in before}
        if after != before:
            with self.store.transaction():
                self.store.append("public_channel.changed", {
                    "before": before, "after": after, "source": SOURCE,
                    "meaning": "the public page shows a different title, description or @name"}, chat_id)
                self.store.rename_target(chat_id, entry["title"])

    def target(self, chat_id):
        return next((item for item in self.store.targets() if item["chat_id"] == chat_id), None)

    async def visit(self, chat_id):
        """One full check of a channel. Never raises: a failure becomes the channel's state and one gap record."""
        async with self.lock(chat_id):
            entry = self.entries.get(chat_id)
            if entry is None:
                return
            target = await complete_in_thread(self.target, chat_id)
            if target is None:
                self.entries.pop(chat_id)
                await complete_in_thread(self.save)
                return
            now, self.now = time.time(), chat_id
            try:
                if target["enabled"]:
                    entry.update(state="account", error=BY_ACCOUNT, next=now + 60)
                    return
                self.overdue(chat_id, entry, now)
                await self.check(chat_id, entry)
                if entry.get("state") == "unavailable":
                    self.store.append("public_channel.available", {
                        "unavailable_since": entry.get("since"), "source": SOURCE,
                        "meaning": "the public page answers again; posts published and removed meanwhile are unknown"}, chat_id)
                entry.update(state="watching", error=None, since=None, failures=0, checked_at=utcnow())
                if entry.pop("offline", None):
                    self.reconnected()
                pause = 0 if entry.get("back") or entry.get("behind") or entry.pop("wiping", None) \
                    else interval(entry, now) * random.uniform(.85, 1.15)
                entry["next"] = time.time() + pause
            except Exception as exc:
                self.failed(chat_id, entry, exc)
            finally:
                self.now = None
                self.pulse()
                self.summarise(chat_id, entry)
                await complete_in_thread(self.save)

    def overdue(self, chat_id, entry, now):
        """Records that nothing was read since the last check when this one comes long after its time: the computer slept, or
        the channels before it took too long. A stop of the program has a record of its own."""
        self.pulse()
        if entry.get("state") != "watching" or not entry["next"]:
            return
        due = max(entry["next"], self.begun)
        asleep = self.slept[1] - max(self.slept[0], due) >= OVERDUE
        # A quiet channel is read every half an hour, so a delay that short is nothing unusual by itself.
        if not asleep and now - due < QUIET:
            return
        entry.update(state="unavailable", since=utcnow())
        self.store.append("coverage.gap", {
            "reason": "public_page_not_checked", "detail": ASLEEP if asleep else READ_LATE, "last_check": entry.get("checked_at"),
            "late_seconds": round(now - due), "source": SOURCE,
            "meaning": ("The page was not read on time because the computer slept. " if asleep else
                        "The page was not read on time because other channels were read first or Telegram limited the requests. ")
                       + "New posts are read now; what was removed or edited meanwhile is seen only as its result."}, chat_id)

    def reconnected(self):
        """The connection works again: channels that only waited for it are checked now, not after their own pause."""
        self.hurry([other for other in list(self.entries.values()) if other.get("offline")])

    def failed(self, chat_id, entry, exc):
        entry["failures"] = entry.get("failures", 0) + 1
        known = isinstance(exc, (public_page.PageError, netclient.RouteError))
        entry["offline"] = not known and not isinstance(exc, netclient.HTTPError)
        if not known and not isinstance(exc, (OSError, ValueError, TimeoutError, EOFError)):
            LOG.exception("Public channel check failed")
        entry["error"] = str(exc) if known else "HTTP " + str(exc.status) if isinstance(exc, netclient.HTTPError) \
            else "Telegram's web page did not answer."
        longest = OFFLINE if entry["offline"] else 3600
        entry["next"] = max(time.time() + min(longest, 60 * 2 ** min(entry["failures"] - 1, 6)), self.held_until)
        # One lost connection is retried first; what the page itself says is recorded at once.
        if entry.get("state") == "unavailable" or not known and entry["failures"] < 3:
            return
        entry.update(state="unavailable", since=utcnow())
        self.store.append("coverage.gap", {
            "reason": "public_page_unavailable", "error_type": type(exc).__name__, "detail": entry["error"],
            "last_check": entry.get("checked_at"), "source": SOURCE,
            "meaning": "The channel's public page could not be read. Its posts were not marked missing."}, chat_id)

    def summarise(self, chat_id, entry, force=False):
        now = time.time()
        if not entry["pages"] or not force and now - entry["reported"] < SUMMARY_SECONDS:
            return
        self.store.append("public_channel.checked", {
            "pages_read": entry["pages"], "events": entry["tally"], "last_check": entry.get("checked_at"),
            "since": datetime.fromtimestamp(entry["reported"], timezone.utc).isoformat(timespec="seconds"),
            "newest_post": entry.get("seen"), "source": SOURCE, "meaning": READING}, chat_id)
        entry.update(pages=0, tally={}, reported=now)

    async def loop(self):
        while True:
            try:
                now = time.time()
                due = [key for key, entry in self.entries.items() if not entry["paused"] and entry["next"] <= now]
                for chat_id in due:
                    if time.time() < self.held_until:
                        break
                    await self.visit(chat_id)
                if due:
                    await self.look_for_watched()
                waits = [entry["next"] for entry in self.entries.values() if not entry["paused"]]
                pause = max(self.held_until, min(waits)) - time.time() if waits else 3600
            except Exception:
                LOG.exception("Public channels could not be checked")
                pause = 60
            self.wakeup.clear()
            pause = max(1, min(pause, 3600))
            try:
                await asyncio.wait_for(self.wakeup.wait(), pause)
            except TimeoutError:
                pass
            self.pulse(pause)

    async def close(self):
        for chat_id, entry in self.entries.items():
            self.summarise(chat_id, entry, force=True)
        self.save()

    # Actions ------------------------------------------------------------------------------------------------------

    async def glance(self, link):
        """The newest posts of a channel that may not be on the list, for a look before adding it. Nothing is saved."""
        found = await self.window(public_page.channel_name(link))
        return {"posts": [{"text": post["text"][:400], "sent_at": post["sent_at"], "media": (post["media"] or {}).get("type")}
                          for post in reversed([post for post in found["posts"] if not post["service"]][-3:])]}

    async def add(self, body):
        name = public_page.channel_name(body.link)
        async with self.adding:
            if any(entry["name"].lower() == name.lower() for entry in self.entries.values()):
                raise Refused("This channel is already on the list.")
            if len(self.entries) >= MAX_CHANNELS:
                raise Refused("The list holds 200 channels at most. Remove one first.")
            found = await self.window(name)
            channel = next((post["channel_id"] for post in found["posts"] if post["channel_id"]), None)
            if channel is None:
                raise Refused("This channel has no posts on its public page yet, so its ID is unknown. Add it after its "
                              "first post.")
            chat_id, facts = public_page.CHANNEL_BASE - channel, found["channel"] or {}
            if chat_id in self.entries:
                raise Refused("This channel is already on the list.")
            target = self.target(chat_id)
            if target and target["enabled"]:
                raise Refused(BY_ACCOUNT)
            now, name = time.time(), facts.get("username") or name
            entry = {"name": name, "title": facts.get("title") or name, "about": facts.get("about"),
                     "subscribers": facts.get("subscribers"), "added_at": utcnow(), "paused": False, "state": "watching",
                     "error": None, "next": 0, "checked_at": utcnow(), "files": {}, "tally": {}, "pages": 1, "reported": now,
                     "back": found["before"] if HISTORY[body.history] != 0 else None, "left": HISTORY[body.history]}

            def write():
                with self.guard, self.store.transaction():
                    if target is None:
                        self.store.set_target(chat_id, entry["title"], "channel", False, origin=SOURCE, priority=0)
                    self.store.append("public_channel.added", {
                        "username": name, "title": entry["title"], "about": entry["about"], "history": body.history,
                        "subscribers": entry["subscribers"], "source": SOURCE, "meaning": READING}, chat_id)
                    return self.record(chat_id, entry, found, history=True)

            # A scheduled check waits for the source to be saved: a listed channel without one counts as removed.
            async with self.lock(chat_id):
                self.entries[chat_id] = entry
                try:
                    _, wanted = await complete_in_thread(write)
                except BaseException:
                    self.entries.pop(chat_id, None)
                    raise
        self.offer(chat_id, wanted)
        self.wakeup.set()
        return chat_id

    async def act(self, chat_id, action):
        entry = self.entries[chat_id]
        if action == "check":
            await self.visit(chat_id)
            return
        if entry["paused"] == (action == "pause"):
            return
        entry.update(paused=action == "pause", next=0)
        self.store.append("public_channel." + ("paused" if entry["paused"] else "resumed"), {
            "title": entry["title"], "source": SOURCE,
            "coverage": "No observations promised while the channel is paused."}, chat_id)
        await complete_in_thread(self.save)
        self.wakeup.set()

    async def remove(self, chat_id):
        async with self.lock(chat_id):
            entry = self.entries.pop(chat_id, None)
            if entry is None:
                return

            def write():
                with self.guard, self.store.transaction():
                    self.summarise(chat_id, entry, force=True)
                    target = self.target(chat_id)
                    if target and target["origin"] == SOURCE and not target["enabled"]:
                        self.store.remove_target(chat_id)
                    self.store.append("public_channel.removed", {
                        "title": entry["title"], "source": SOURCE,
                        "journal": "records already saved for this channel stay in the append-only journal"}, chat_id)
                    self.save()

            await complete_in_thread(write)

    def listing(self, allowed=None):
        shown = [(key, entry) for key, entry in list(self.entries.items()) if allowed is None or key in allowed]
        counts = {}
        with self.store.reading() as db:
            for row in db.execute("SELECT chat_id,count(*) AS posts,sum(edited) AS edited,sum(missing OR deleted) AS missing "
                                  "FROM message_state_index WHERE text_seq IS NOT NULL AND chat_id IN ("
                                  + ",".join("?" * len(shown)) + ") GROUP BY chat_id", [key for key, _ in shown]):
                counts[row["chat_id"]] = {"posts": row["posts"], "edited": row["edited"], "missing": row["missing"]}
        channels = [{"chat_id": key, **{name: entry.get(name) for name in (
            "name", "title", "about", "subscribers", "added_at", "paused", "state", "error", "checked_at", "last_post")},
            "next_check": None if entry["paused"] else entry["next"], "checking": self.now == key,
            "loading_history": bool(entry.get("back")), "waiting_files": sum(self.due(waiting) for waiting in list(entry["files"].values())),
            "counts": counts.get(key, {"posts": 0, "edited": 0, "missing": 0})} for key, entry in shown]
        channels.sort(key=lambda item: item["last_post"] or "", reverse=True)
        route = self.route()
        seen = [item for item in self.findings.watched(allowed) if item["last_hit"]]
        latest = max(seen, key=lambda item: item["last_hit"], default=None)
        return {"channels": channels, "problem": str(route.error) if route.kind == "none" else None,
                "can_allow": self.can_allow(), "can_search": self.catalogue.allowed(), "direct": permitted(self.store, DIRECT),
                "proxied": route.kind not in ("none", "direct"), "journal": self.journal(),
                "seen_again": latest and {key: latest[key] for key in ("value", "note", "last_hit", "last_at", "last_chat")}}

    def journal(self):
        """Tells this journal from another one opened at the same address."""
        with self.store.reading() as db:
            first = db.execute("SELECT hash FROM events WHERE seq=1").fetchone()
        return first and first[0][:16]

    def every_chat(self, allowed=None):
        """Every chat with saved messages, public channels with their @name."""
        with self.store.reading() as db:
            known = {row[0] for row in db.execute("SELECT chat_id FROM known_chat_index")}
        return {key: self.entries[key]["name"] if key in self.entries else "" for key in sorted(known | set(self.entries))
                if allowed is None or key in allowed}

    def titles(self, chat_ids):
        known = {item["chat_id"]: item["title"] for item in self.store.targets()}
        return {str(key): self.entries[key]["title"] if key in self.entries
                else known.get(key) or self.last_title(key) or str(key) for key in chat_ids}

    def last_title(self, chat_id):
        """The title of a public channel that is no longer watched."""
        with self.store.reading() as db:
            row = db.execute("SELECT json_extract(payload,'$.title') FROM events WHERE chat_id=? AND "
                             "kind='public_channel.removed' ORDER BY seq DESC LIMIT 1", (chat_id,)).fetchone()
        return row and row[0]

    def watched(self, allowed=None):
        """The channels read from their web pages by number, each as "watching", "paused" or "unavailable"."""
        return {str(key): "paused" if entry["paused"] else "unavailable" if entry.get("error") else "watching"
                for key, entry in list(self.entries.items()) if allowed is None or key in allowed}

    def search(self, chat_ids, text, public):
        """The posts with these words in any saved version, and whether there are more than one search reaches."""
        found, offset, snapshot = {}, 0, None
        while offset is not None and offset < SEARCH_REACH:
            result = self.store.fulltext.search(SearchQuery(text), chat_ids=set(chat_ids), order="newest",
                                                limit=SEARCH_PAGE, offset=offset, public=public, snapshot=snapshot)
            for hit in result["hits"]:
                found[hit["event"]["chat_id"], hit["event"]["message_id"]] = None
            offset, snapshot = result["next_offset"], result["snapshot"]
        return list(found), offset is not None or result["truncated"]

    def feed(self, chat_ids, kind="all", before=None, limit=40, posts=None):
        """Saved events newest first: one entry per post version or removal, with the text it replaced or lost. History
        read from the page stands at the time of its posts, everything else at the time it was noticed. What happened to a
        channel itself is among all events. With posts, only what happened to these (channel, post) pairs."""
        at, _, last = (before or "").rpartition("|")
        rows = self.rows(chat_ids, FEED[kind] + (CHANNEL_EVENTS if kind == "all" and posts is None else ()),
                         (at, int(last)) if before else None, limit + 1, posts)
        more = len(rows) > limit
        return {"items": self.shown(rows[:limit]),
                "next_before": rows[limit - 1]["at"] + "|" + str(rows[limit - 1]["seq"]) if more else None}

    def rows(self, chat_ids, kinds, before=None, limit=40, posts=None, including=False):
        """Saved events of these kinds, newest first, before the place (time, sequence number) or from it."""
        if not chat_ids or posts is not None and not posts:
            return []
        # Only gaps of the public page belong here; an account's gaps are in the full panel.
        chosen = " AND (kind!='coverage.gap' OR json_extract(payload,'$.source')=?)" if posts is None else (
            " AND (chat_id,message_id) IN (SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?))")
        with self.store.reading() as db:
            return db.execute(
                "SELECT seq,hash,observed_at,kind,chat_id,message_id,payload," + SHOWN_AT + " AS at FROM events "
                + ("INDEXED BY event_shown " if posts is None else "") + "WHERE kind IN ("
                + ",".join("?" * len(kinds)) + ") AND chat_id IN (" + ",".join("?" * len(chat_ids)) + ")" + chosen
                + (" AND (" + SHOWN_AT + ",seq)" + ("<=" if including else "<") + "(?,?)" if before else "")
                + " ORDER BY " + SHOWN_AT + " DESC,seq DESC LIMIT ?",
                (*kinds, *chat_ids, SOURCE if posts is None else json.dumps(posts), *(before or ()), limit)).fetchall()

    def shown(self, rows, channels=()):
        """What the page shows of these events. The posts of channels are not signed with a sender's name."""
        items = []
        with self.store.reading() as db:
            for row in rows:
                payload = json.loads(row["payload"])
                if row["kind"] in CHANNEL_EVENTS:
                    items.append({**{key: row[key] for key in ("seq", "hash", "kind", "observed_at", "chat_id")},
                                  "before": payload.get("before"), "after": payload.get("after"),
                                  "detail": payload.get("detail")})
                    continue
                link = payload.get("previous_version") or payload.get("last_saved_event") or payload.get("deleted_content")
                older = db.execute("SELECT payload FROM events WHERE seq=?", (link["seq"],)).fetchone() if link else None
                older = json.loads(older[0]) if older else None
                gone = row["kind"] in ("message.missing_on_recheck", "message.deleted")
                shown = (older if gone else payload) or {}
                saved = [json.loads(item[0]) for item in db.execute(
                    "SELECT payload FROM events WHERE chat_id=? AND message_id=? AND kind='media.saved' ORDER BY seq",
                    (row["chat_id"], row["message_id"]))]
                files, replaced = files_of(saved, row, payload, link, gone)
                raw, page = shown.get("raw") or {}, shown.get("public_page") or {}
                web = (raw.get("media") or {}).get("webpage") or {}
                items.append({
                    "seq": row["seq"], "hash": row["hash"], "kind": row["kind"], "observed_at": row["observed_at"],
                    "chat_id": row["chat_id"], "message_id": row["message_id"], "sent_at": shown.get("sent_at"),
                    "album": shown.get("grouped_id"),
                    "text": shown.get("text") or (raw.get("action") or {}).get("message") or "",
                    "service": bool(raw.get("action")), "views": raw.get("views"), "author": raw.get("post_author") or (
                        None if row["chat_id"] in self.entries or row["chat_id"] in channels
                        else (shown.get("sender_observation") or {}).get("display_name")),
                    "before": (older or {}).get("text") if row["kind"] == "message.edited" else None,
                    "changed": (payload.get("previous_version") or {}).get("changed"),
                    "edited_label": bool(page.get("edited_label")), "media": page.get("media"),
                    "preview": {key: web[key] for key in ("title", "site_name") if web.get(key)} or None,
                    "files": files, "files_before": replaced})
        return items


def watched_entry(body):
    """The watchlist entry for a value of the page: one that was found comes with its kind, a typed one does not."""
    if not body.kind:
        return recognise(body.value)
    return as_entry(body.kind, body.value, crypto_ids.normalise(body.value, "TON") if ton_valid(body.value) else None)


def register(app, authenticate, require_live, visible_chats):
    from fastapi import Depends, HTTPException, Query, Request
    from fastapi.responses import Response
    from fastapi import Path as ApiPath
    from typing import Annotated

    from . import channel_witnesses

    ChatId = Annotated[int, ApiPath(ge=-(2 ** 63), le=2 ** 63 - 1)]
    guarded = [Depends(authenticate)]

    def channels():
        return app.state.public_channels

    def witnesses(request):
        return channel_witnesses.crowd(app, request.state.principal)

    async def listing(request):
        return await asyncio.to_thread(lambda: channel_witnesses.listed(
            witnesses(request), channels().listing(visible_chats(request))))

    async def answered(work):
        """The result of a request to the public page, or the reason there is none."""
        try:
            return await work
        except (public_page.PageError, Refused, netclient.RouteError) as exc:
            raise HTTPException(409, str(exc)) from None
        except netclient.HTTPError as exc:
            LOG.info("The public page answered HTTP %s", exc.status)
            raise HTTPException(502, "Telegram's web page refused the request. Try again later.") from None
        except (OSError, ValueError, TimeoutError, EOFError):
            raise HTTPException(502, "Telegram's web page did not answer.") from None

    def known(chat_id):
        if chat_id not in channels().entries:
            raise HTTPException(404, "This channel is not on the list.")

    @app.get("/api/public-channels", dependencies=guarded)
    async def overview(request: Request):
        return await listing(request)

    def chosen(request, chat_id, everywhere=False):
        allowed = visible_chats(request)
        if everywhere and chat_id is None:
            return channels().every_chat(allowed)
        return {key: entry["name"] for key, entry in list(channels().entries.items())
                if (allowed is None or key in allowed) and chat_id in (None, key)}

    def notifications():
        saved = alert_settings(app.state.store)
        return saved["enabled"] and saved["watchlists"] and bool(app.state.vault.read("alerts").get("urls"))

    @app.get("/api/public-channels/findings", dependencies=guarded)
    async def findings(request: Request, chat_id: int | None = None,
                       group: Literal["watched", "wallets", "domains", "links", "accounts", "contacts"] = "wallets",
                       limit: Annotated[int, Query(ge=1, le=2000)] = 100,
                       q: Annotated[str, Query(max_length=500)] = "", everywhere: bool = False):
        def read():
            allowed = visible_chats(request)
            page = channels().findings.page(chosen(request, chat_id, everywhere), group, limit, q, allowed, READ_SECONDS)
            used = {key for item in page["items"] for key in item["chats"]} | {
                item["watched"]["last_chat"] for item in page["items"] if item["watched"] and item["watched"]["last_chat"]}
            return {**page, "titles": channels().titles(used), "other_chats": len(
                channels().every_chat(allowed)) > len(chosen(request, None)), "notifications": notifications(),
                "reads_codes": importlib.util.find_spec("cv2") is not None}

        try:
            return await asyncio.to_thread(read)
        except TimeoutError as exc:
            raise HTTPException(503, str(exc)) from None

    @app.get("/api/public-channels/patterns", dependencies=guarded)
    async def patterns(request: Request, chat_id: int | None = None,
                       group: Literal["texts", "swaps", "wipes", "contacts"] = "texts",
                       limit: Annotated[int, Query(ge=1, le=1000)] = 50,
                       q: Annotated[str, Query(max_length=500)] = "", everywhere: bool = False):
        def read():
            # A chosen channel is still compared with the others: only what it takes part in is shown.
            allowed, names = visible_chats(request), chosen(request, None, everywhere)
            if chat_id is not None and chat_id not in names:
                names = {}
            page = public_patterns.page(channels().findings, names, group, limit, q, allowed, chat_id, READ_SECONDS)
            return {**page, "titles": channels().titles({key for item in page["items"] for key in item["chats"]}),
                    "other_chats": len(channels().every_chat(allowed)) > len(chosen(request, None))}

        try:
            return await asyncio.to_thread(read)
        except TimeoutError as exc:
            raise HTTPException(503, str(exc)) from None

    @app.post("/api/public-channels/findings/watch", dependencies=guarded)
    async def watch(request: Request, body: Watched):
        require_live()
        allowed = visible_chats(request)

        def write():
            entry = watched_entry(body)
            channels().findings.watch(entry, body.on, watchlists.owner_of(request), allowed)

        try:
            await asyncio.to_thread(write)
        except watchlists.OutOfScope:
            raise HTTPException(403, "This chat is not open to this access.") from None
        except ValidationError as exc:
            raise HTTPException(422, exc.errors()[0]["msg"].removeprefix("Value error, ")) from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"watching": body.on}

    @app.get("/api/public-channels/findings.csv", dependencies=guarded)
    async def findings_csv(request: Request, chat_id: int | None = None, everywhere: bool = False):
        data = await asyncio.to_thread(channels().findings.csv, chosen(request, chat_id, everywhere))
        return Response(data, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="tgwitness-findings.csv"'})

    @app.get("/api/public-channels/feed", dependencies=guarded)
    async def feed(request: Request, chat_id: int | None = None,
                   kind: Literal["all", "edited", "missing", "new", "partial"] = "all",
                   before: Annotated[str | None, Query(max_length=100, pattern=r"^[0-9T:.+Z-]+\|[0-9]{1,18}(\|[a-z0-9]{1,32})?$")] = None,
                   limit: Annotated[int, Query(ge=1, le=100)] = 40,
                   q: Annotated[str, Query(max_length=500)] = "",
                   value: Annotated[str, Query(max_length=4000)] = "", everywhere: bool = False):
        ids = list(chosen(request, chat_id, everywhere and bool(value)))
        public = visible_chats(request) is not None

        def read():
            posts, more = None, False
            those = witnesses(request)
            crowded = kind == "partial" or len(those) > 1 and channel_witnesses.shared(those, ids)
            if value:
                posts = channels().findings.posts(ids, value)
            elif q.strip():
                posts, more = ([], False) if not ids else channel_witnesses.search(those, ids, q, public) if crowded \
                    else channels().search(ids, q, public)
            found = channel_witnesses.feed(those, ids, kind, before, limit, posts) if crowded \
                else channels().feed(ids, kind, before, limit, posts)
            found["titles"] = channels().titles({item["chat_id"] for item in found["items"]})
            return found if posts is None else {**found, "matched": len(posts), "more_matches": more}

        try:
            return await asyncio.to_thread(read)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except TimeoutError as exc:
            raise HTTPException(503, str(exc)) from None

    @app.get("/api/public-channels/{chat_id}/witnesses", dependencies=guarded)
    async def witness_list(request: Request, chat_id: ChatId):
        known(chat_id)
        return await asyncio.to_thread(lambda: channel_witnesses.detail(witnesses(request), chat_id))

    @app.get("/api/public-channels/{chat_id}/agreement", dependencies=guarded)
    async def agreement(request: Request, chat_id: ChatId, days: Annotated[int | None, Query(ge=1, le=3650)] = None,
                        language: Annotated[str, Query(max_length=16)] = "en"):
        from . import witness_agreement
        from .downloads import TemporaryDownload, build_file
        from .i18n import LANGUAGES
        known(chat_id)
        if not request.state.principal.may("export"):
            raise HTTPException(403, "This access may not export.")
        chat = {key: channels().entries[chat_id][key] for key in ("name", "title")}
        try:
            path = await build_file(lambda: witness_agreement.package(
                witnesses(request), chat_id, chat, days, language if language in LANGUAGES else "en"))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return TemporaryDownload(path, filename="tgwitness-witnesses-" + chat["name"] + ".zip", media_type="application/zip")

    @app.post("/api/public-channels/glance", dependencies=guarded)
    async def glance(request: Request, body: Glance):
        require_live()
        if visible_chats(request) is not None:
            raise HTTPException(403, "This access opens only chosen chats; it cannot add another channel.")
        return await answered(channels().glance(body.link))

    @app.post("/api/public-channels", dependencies=guarded)
    async def add(request: Request, body: NewChannel):
        require_live()
        if visible_chats(request) is not None:
            raise HTTPException(403, "This access opens only chosen chats; it cannot add another channel.")
        chat_id = await answered(channels().add(body))
        return {"chat_id": chat_id, **await listing(request)}

    @app.post("/api/public-channels/route", dependencies=guarded)
    async def route(request: Request, body: DirectRoute):
        require_live()
        if body.direct and not channels().can_allow():
            raise HTTPException(409, "“Hide the address” is on for this workspace. Set a proxy for requests outside Telegram "
                                     "under Connection settings.")
        channels().allow_direct(body.direct)
        return await listing(request)

    @app.post("/api/public-channels/search", dependencies=guarded)
    async def search(request: Request, body: channel_search.Words):
        require_live()
        if visible_chats(request) is not None:
            raise HTTPException(403, "This access opens only chosen chats; it cannot add another channel.")
        try:
            return {"channels": await channels().catalogue.find(body.words)}
        except (channel_search.SearchError, netclient.RouteError) as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/public-channels/search/permission", dependencies=guarded)
    async def search_permission(request: Request, body: channel_search.Permission):
        require_live()
        if body.on and channels().route().kind == "none":
            raise HTTPException(409, str(channels().route().error))
        channels().catalogue.allow(body.on)
        return await listing(request)

    @app.post("/api/public-channels/{chat_id}/{action}", dependencies=guarded)
    async def act(request: Request, chat_id: ChatId, action: Literal["check", "pause", "resume"]):
        require_live()
        known(chat_id)
        await channels().act(chat_id, action)
        return await listing(request)

    @app.delete("/api/public-channels/{chat_id}", dependencies=guarded)
    async def remove(request: Request, chat_id: ChatId):
        require_live()
        known(chat_id)
        await channels().remove(chat_id)
        return await listing(request)
