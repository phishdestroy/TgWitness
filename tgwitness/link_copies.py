"""Copies of the pages people link to, made by urlscan.io or the Internet Archive as soon as a link arrives.
TgWitness itself never opens a linked page."""
import asyncio
import json
import logging
import re
import time
from typing import Literal
from urllib.parse import quote, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import indicators, netclient
from .workers import complete_in_thread

LOG = logging.getLogger(__name__)
SETTINGS, CURSOR, SECRET = "link_copies", "link_copies.cursor", "link_copies"
KINDS = ("message.new", "message.edited", "message.recovered")
SERVICES = {"urlscan": "urlscan.io", "wayback": "web.archive.org"}
OWN_HOSTS = ("urlscan.io", "archive.org", "archive.today", "archive.ph")
KNOWN_SITES = ("youtube.com", "youtu.be", "instagram.com", "tiktok.com", "x.com", "twitter.com", "facebook.com",
               "vk.com", "wikipedia.org", "google.com")
SITE = re.compile(r"(?=.{4,253}$)[a-z0-9-]+(\.[a-z0-9-]+)+")
BATCH, MAX_WAITING, KEPT = 500, 2000, 5000
AGAIN_AFTER = 24 * 3600
GAP = {"urlscan": 3, "wayback": 15}
POLL, MAX_POLLS, MAX_ATTEMPTS = 15, 24, 5
JOBS = """
CREATE TABLE IF NOT EXISTS link_copy_jobs(
  id INTEGER PRIMARY KEY, service TEXT NOT NULL, url TEXT NOT NULL, chat_id INTEGER, message_id INTEGER,
  event_seq INTEGER NOT NULL, event_hash TEXT NOT NULL, status TEXT NOT NULL, visibility TEXT, ticket TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, polls INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, sent REAL,
  next_attempt REAL NOT NULL DEFAULT 0, copy_url TEXT, error TEXT, record INTEGER);
CREATE INDEX IF NOT EXISTS link_copy_due ON link_copy_jobs(status, next_attempt);
CREATE INDEX IF NOT EXISTS link_copy_url ON link_copy_jobs(service, url, created)
"""
OPEN = ("waiting", "sent")
NO_KEY = "Add a free key for urlscan.io or the Internet Archive first."
MEANING = ("The named service opened the address and keeps this copy. TgWitness did not open the page; what the copy "
           "shows and when it was made is the service's own statement.")


class Refused(Exception):
    """The service will not copy this address; asking again does not help."""


class Later(Exception):
    def __init__(self, seconds, reason):
        super().__init__(reason)
        self.seconds = seconds


class Sites(BaseModel):
    """Which links an outside lookup may take."""
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    chats: Literal["starred", "all"] = "starred"
    daily_limit: int = Field(default=100, ge=1, le=5000)
    skip: list[str] = Field(default_factory=lambda: list(KNOWN_SITES), max_length=500)

    @field_validator("skip")
    @classmethod
    def sites(cls, value):
        found = []
        for item in value:
            item = re.sub(r"^https?://", "", item.strip().lower()).split("/")[0].removeprefix("www.")
            if not item:
                continue
            if not SITE.fullmatch(item):
                raise ValueError("Write one site per line, for example youtube.com.")
            found.append(item)
        return list(dict.fromkeys(found))


class Settings(Sites):
    visibility: Literal["unlisted", "private", "public"] = "unlisted"


def chats_of(store, saved):
    return {target["chat_id"] for target in store.targets()
            if target["enabled"] and (saved.chats == "all" or target["priority"])}


def settings(store):
    return Settings.model_validate(store.get_setting(SETTINGS, None) or {})


class Update(Settings):
    urlscan_key: str = Field(default="", pattern=r"^([A-Za-z0-9-]{16,100})?$")
    wayback_key: str = Field(default="", pattern=r"^([A-Za-z0-9]{8,64}:[A-Za-z0-9]{8,64})?$")
    forget: list[Literal["urlscan", "wayback"]] = Field(default_factory=list, max_length=2)


def under(host, sites):
    return any(host == site or host.endswith("." + site) for site in sites)


def suitable(url, skip=()):
    """Whether a page can be sent to a public service: a normal web address, not Telegram, not a private host and
    without a password in it."""
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").rstrip(".").lower(), parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or parts.username or parts.password or len(url) > 2000 or port == 0:
        return False
    if host in indicators.TELEGRAM_HOSTS or under(host, (*OWN_HOSTS, *skip)):
        return False
    if address := netclient.literal(host):
        return not netclient.internal(address)
    return "." in host and not host.endswith((".onion", ".local", ".localhost", ".internal", ".lan", ".home", ".test",
                                              ".invalid", ".example", ".arpa", ".t.me"))


def links_of(text, details=None):
    """The addresses one message names, also those written without http://."""
    one = indicators.Indicators()
    one.message(text, details, {}, None)
    urls = [item["value"] for item in one.found.values() if item["kind"] == "url"]
    known = {indicators.host_of(url) for url in urls}
    mail = {item["value"].split("@", 1)[1] for item in one.found.values() if item["kind"] == "email"}
    domains = {item["value"] for item in one.found.values() if item["kind"] == "domain"} - known - mail
    for match in indicators.by_word(indicators.HOST, text or ""):
        if (host := match.group(1).lower()) in domains:
            domains.discard(host)
            urls.append("http://" + host + indicators.strip(match.group(2) or ""))
    return list(dict.fromkeys(urls))


def plain(error):
    return "".join(char for char in str(error) if char.isprintable())[:300]


def service_message(exc):
    """What the service said about an HTTP error, without markup."""
    try:
        said = json.loads(exc.body)
        said = said.get("description") or said.get("message")
    except (AttributeError, TypeError, ValueError):
        said = None
    return plain(said or "The service answered HTTP " + str(exc.status) + ".")


class LinkCopies:
    def __init__(self, store, vault, network):
        self.store, self.vault, self.network = store, vault, network
        self.wake, self.lock, self.last_sent = asyncio.Event(), asyncio.Lock(), {}
        with store.transaction():
            for statement in JOBS.split(";"):
                store.db.execute(statement)

    def keys(self):
        return self.vault.read(SECRET)

    def services(self):
        keys = self.keys()
        return [name for name in SERVICES if keys.get(name)]

    # Settings and state -----------------------------------------------------------------------------------------------

    def save(self, body, urlscan_key="", wayback_key="", forget=()):
        keys = {**self.keys(), **({"urlscan": urlscan_key} if urlscan_key else {}),
                **({"wayback": wayback_key} if wayback_key else {})}
        for name in forget:
            keys.pop(name, None)
        if body.enabled and not any(keys.get(name) for name in SERVICES):
            raise ValueError(NO_KEY)
        before = settings(self.store)
        self.vault.save(SECRET, keys)
        with self.store.transaction():
            if body.enabled and not before.enabled:
                # Only links that arrive from now on are sent.
                self.store.set_setting(CURSOR, (self.store.stats()["head"] or {}).get("seq", 0))
            self.store.set_setting(SETTINGS, body.model_dump())
            self.store.append("link_copies.settings", {**body.model_dump(), "services": [
                SERVICES[name] for name in SERVICES if keys.get(name)]})
        self.prune()
        self.wake.set()

    def prune(self):
        """Links that wait follow the settings of now, not those of the moment they arrived."""
        saved, services = settings(self.store), self.services()
        with self.store.reading() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM link_copy_jobs WHERE status IN (?,?)", OPEN)]
        if not rows:
            return
        chats, waiting = chats_of(self.store, saved), [row for row in rows if row["status"] == "waiting"]
        kept = [row for row in waiting if saved.enabled and row["service"] in services and row["chat_id"] in chats
                and suitable(row["url"], saved.skip)]
        dropped = {row["id"] for row in waiting} - {row["id"] for row in kept}
        changed = [row["id"] for row in kept if row["service"] == "urlscan" and row["visibility"] != saved.visibility]
        lost = [row for row in rows if row["status"] == "sent" and row["service"] not in services]
        if dropped or changed or lost:
            with self.store.transaction():
                self.store.db.executemany("DELETE FROM link_copy_jobs WHERE id=? AND status='waiting'",
                                          [(number,) for number in dropped])
                self.store.db.executemany("UPDATE link_copy_jobs SET visibility=? WHERE id=?",
                                          [(saved.visibility, number) for number in changed])
                for job in lost:
                    self.finish(job, None, "The key was removed before the copy was ready.")

    def public(self, limit=30):
        with self.store.reading() as db:
            counts = dict(db.execute("SELECT status,count(*) FROM link_copy_jobs GROUP BY status").fetchall())
            rows = db.execute("SELECT * FROM link_copy_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        titles = {target["chat_id"]: target["title"] for target in self.store.targets()}
        network = self.network()
        return {"settings": settings(self.store).model_dump(), "services": self.services(),
                "problem": str(network.error) if network.kind == "none" else None,
                "counts": {"waiting": sum(counts.get(name, 0) for name in OPEN), "saved": counts.get("saved", 0),
                           "failed": counts.get("failed", 0)},
                "starred": sum(bool(target["priority"] and target["enabled"]) for target in self.store.targets()),
                "links": [{"url": indicators.defang("url", row["url"]), "service": SERVICES[row["service"]],
                           "status": "waiting" if row["status"] in OPEN else row["status"], "copy_url": row["copy_url"],
                           "error": row["error"], "chat_id": row["chat_id"], "chat": titles.get(row["chat_id"]),
                           "message_id": row["message_id"], "at": row["created"]} for row in rows]}

    async def check_key(self, service, key):
        """Refuses a new key the service does not know. A service that cannot be asked now does not stop saving."""
        url, headers = (("https://urlscan.io/user/quotas/", {"API-Key": key}) if service == "urlscan" else
                        ("https://web.archive.org/save/status/user", {"Authorization": "LOW " + key}))
        try:
            await self.call("GET", url, headers)
        except netclient.HTTPError as exc:
            if exc.status in (401, 403):
                raise ValueError(SERVICES[service] + " does not accept this key. Copy it again from your account there.") from None
        except (netclient.RouteError, Later, OSError, TimeoutError, ValueError, asyncio.IncompleteReadError):
            pass

    # Finding links ----------------------------------------------------------------------------------------------------

    def collect(self):
        """Queues the links of new records; returns whether more records wait."""
        from .report import shown_details
        saved, services = settings(self.store), self.services()
        cursor = self.store.get_setting(CURSOR, None)
        if not saved.enabled or not services or cursor is None:
            return False
        with self.store.reading() as db:
            head = db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
            rows = db.execute("SELECT seq,hash,chat_id,message_id,payload FROM events WHERE seq>? AND kind IN (?,?,?) "
                              "ORDER BY seq LIMIT ?", (cursor, *KINDS, BATCH)).fetchall()
        chosen = chats_of(self.store, saved)
        now, found = time.time(), []
        for row in rows:
            if row["chat_id"] in chosen:
                payload = json.loads(row["payload"])
                found += [(row, url) for url in links_of(payload.get("text"), shown_details(payload))
                          if suitable(url, saved.skip)]
        with self.store.transaction():
            db = self.store.db
            waiting = db.execute("SELECT count(*) FROM link_copy_jobs WHERE status IN (?,?)", OPEN).fetchone()[0]
            for row, url in found:
                for service in services:
                    if waiting >= MAX_WAITING:
                        break
                    if db.execute("SELECT 1 FROM link_copy_jobs WHERE service=? AND url=? AND created>?",
                                  (service, url, now - AGAIN_AFTER)).fetchone():
                        continue
                    db.execute("INSERT INTO link_copy_jobs(service,url,chat_id,message_id,event_seq,event_hash,status,"
                               "visibility,created) VALUES(?,?,?,?,?,?,'waiting',?,?)",
                               (service, url, row["chat_id"], row["message_id"], row["seq"], row["hash"],
                                saved.visibility if service == "urlscan" else "public", now))
                    waiting += 1
            db.execute("DELETE FROM link_copy_jobs WHERE status IN ('saved','failed') AND id<=(SELECT coalesce(max(id),0) "
                       "FROM link_copy_jobs)-?", (KEPT,))
            self.store.set_setting(CURSOR, rows[-1]["seq"] if len(rows) == BATCH else max(head, cursor))
        return len(rows) == BATCH

    # Services ---------------------------------------------------------------------------------------------------------

    async def call(self, method, url, headers, body=b"", limit=1024 * 1024):
        try:
            _, _, data = await netclient.request(method, url, self.network(), {"Accept": "application/json", **headers},
                                                 body, timeout=60, limit=limit)
            return json.loads(data)
        except netclient.HTTPError as exc:
            if exc.status == 429:
                wait = next((exc.headers[name] for name in ("x-rate-limit-reset-after", "retry-after")
                             if str(exc.headers.get(name, "")).isdigit()), 60)
                raise Later(min(max(int(wait), 30), 3600), "The service asks to wait: too many requests.") from None
            raise

    async def send(self, job):
        """Asks the service for a copy and returns its ticket."""
        key = self.keys()[job["service"]]
        if job["service"] == "urlscan":
            found = await self.call("POST", "https://urlscan.io/api/v1/scan/",
                                    {"API-Key": key, "Content-Type": "application/json"},
                                    json.dumps({"url": job["url"], "visibility": job["visibility"]}).encode())
            ticket = found.get("uuid")
        else:
            found = await self.call("POST", "https://web.archive.org/save",
                                    {"Authorization": "LOW " + key, "Content-Type": "application/x-www-form-urlencoded"},
                                    urlencode({"url": job["url"], "capture_all": "1", "skip_first_archive": "1"}).encode())
            ticket = found.get("job_id")
            if not ticket and found.get("message"):
                raise Refused(plain(found["message"]))
        if not isinstance(ticket, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,100}", ticket):
            raise ValueError("The service gave an unexpected answer.")
        return ticket

    async def check(self, job):
        """The finished copy, or None while the service still works on it."""
        key, ticket = self.keys()[job["service"]], job["ticket"]
        if job["service"] == "urlscan":
            try:
                # The result lists every request of the page, so it can be large.
                found = await self.call("GET", "https://urlscan.io/api/v1/result/" + ticket + "/", {"API-Key": key},
                                        limit=32 * 1024 * 1024)
            except netclient.HTTPError as exc:
                if exc.status == 404:
                    return None
                raise
            page = found.get("page") if isinstance(found.get("page"), dict) else {}
            return {"copy_url": "https://urlscan.io/result/" + ticket + "/",
                    "screenshot_url": "https://urlscan.io/screenshots/" + ticket + ".png",
                    "copied_at": plain((found.get("task") or {}).get("time") or "") or None,
                    "page": {name: plain(page[name]) for name in ("url", "domain", "ip", "country", "asnname", "server",
                                                                  "title", "status") if page.get(name)}}
        found = await self.call("GET", "https://web.archive.org/save/status/" + ticket, {"Authorization": "LOW " + key})
        if found.get("status") == "error":
            raise Refused(plain(found.get("message") or "The Internet Archive could not open the page."))
        stamp = str(found.get("timestamp") or "")
        if found.get("status") != "success" or not re.fullmatch(r"\d{14}", stamp):
            return None
        address = str(found.get("original_url") or job["url"])
        return {"copy_url": "https://web.archive.org/web/" + stamp + "/" + quote(address, safe="!#$%&'()*+,/:;=?@[]~"),
                "copied_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.strptime(stamp, "%Y%m%d%H%M%S")), "page": {}}

    # Queue ------------------------------------------------------------------------------------------------------------

    def due(self):
        """The next link to work on for each service that may be asked now, and seconds until the next one."""
        saved, services, now = settings(self.store), self.services(), time.time()
        chosen, pause = [], 60.0
        day = now - now % 86400
        with self.store.reading() as db:
            for service in services:
                job = db.execute("SELECT * FROM link_copy_jobs WHERE service=? AND status='sent' ORDER BY next_attempt "
                                 "LIMIT 1", (service,)).fetchone()
                if job and job["next_attempt"] <= now:
                    chosen.append(dict(job))
                    continue
                if job:
                    pause = min(pause, job["next_attempt"] - now)
                if not saved.enabled or db.execute("SELECT count(*) FROM link_copy_jobs WHERE service=? AND sent>=?",
                                                   (service, day)).fetchone()[0] >= saved.daily_limit:
                    continue
                job = db.execute("SELECT * FROM link_copy_jobs WHERE service=? AND status='waiting' ORDER BY next_attempt,"
                                 "id LIMIT 1", (service,)).fetchone()
                if job:
                    ready = max(job["next_attempt"], self.last_sent.get(service, 0) + GAP[service])
                    if ready <= now:
                        chosen.append(dict(job))
                    else:
                        pause = min(pause, ready - now)
        return chosen, max(1.0, pause)

    def change(self, job, **values):
        with self.store.transaction():
            self.store.db.execute("UPDATE link_copy_jobs SET " + ",".join(name + "=?" for name in values) + " WHERE id=?",
                                  (*values.values(), job["id"]))

    def finish(self, job, copy=None, reason=None):
        """Writes the outcome to the journal next to the message that named the link."""
        payload = {"url": job["url"], "service": SERVICES[job["service"]], "visibility": job["visibility"],
                   "message_event": job["event_seq"], "message_event_hash": job["event_hash"],
                   "requested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(job["sent"])) if job["sent"] else None}
        with self.store.transaction():
            if copy:
                record = self.store.append("link.copied", {**payload, **copy, "meaning": MEANING}, job["chat_id"],
                                           job["message_id"])
            else:
                record = self.store.append("link.copy_failed", {**payload, "reason": reason}, job["chat_id"],
                                           job["message_id"])
            self.change(job, status="saved" if copy else "failed", copy_url=(copy or {}).get("copy_url"), error=reason,
                        record=record["seq"])

    async def work(self, job):
        now, waiting = time.time(), job["status"] == "waiting"
        try:
            if waiting:
                self.last_sent[job["service"]] = now
                # Counted before the answer, so a lost answer cannot spend the daily limit twice.
                await complete_in_thread(lambda: self.change(job, sent=now, attempts=job["attempts"] + 1))
                job.update(sent=now, attempts=job["attempts"] + 1)
                ticket = await self.send(job)
                await complete_in_thread(lambda: self.change(job, status="sent", ticket=ticket, error=None,
                                                             next_attempt=time.time() + POLL))
                return
            copy = await self.check(job)
            if copy:
                await complete_in_thread(self.finish, job, copy)
            elif job["polls"] + 1 >= MAX_POLLS:
                await complete_in_thread(self.finish, job, None, "The service did not finish the copy in time.")
            else:
                await complete_in_thread(lambda: self.change(job, polls=job["polls"] + 1, next_attempt=now + POLL))
        except Refused as exc:
            await complete_in_thread(self.finish, job, None, str(exc))
        except Later as exc:
            pause, reason = exc.seconds, str(exc)
            self.last_sent[job["service"]] = now + pause
            await complete_in_thread(lambda: self.change(job, next_attempt=now + pause, error=reason, **(
                {"attempts": max(0, job["attempts"] - 1)} if waiting else {})))
        except netclient.HTTPError as exc:
            reason = service_message(exc)
            if exc.status in (401, 403):
                reason = "The service did not accept the key. " + reason
            if exc.status in (400, 401, 403, 404, 410, 422):
                await complete_in_thread(self.finish, job, None, reason)
            else:
                await self.again(job, reason)
        except netclient.RouteError as exc:
            await self.again(job, plain(exc), spend=False)
        except (OSError, TimeoutError, ValueError, AttributeError, asyncio.IncompleteReadError) as exc:
            await self.again(job, plain(exc) if isinstance(exc, ValueError) else "The service could not be reached.")

    async def again(self, job, reason, spend=True):
        """Another try later. Without a route nothing was asked, so no try is spent."""
        tries = job["attempts"] if job["status"] == "waiting" else job["polls"] + 1
        if spend and tries >= (MAX_ATTEMPTS if job["status"] == "waiting" else MAX_POLLS):
            await complete_in_thread(self.finish, job, None, reason)
            return
        pause = 60 * 2 ** min(tries, 5) if spend else 300
        values = {"error": reason, "next_attempt": time.time() + pause}
        if job["status"] == "sent":
            values["polls"] = tries
        elif not spend:
            values.update(attempts=max(0, job["attempts"] - 1), sent=None)
        await complete_in_thread(lambda: self.change(job, **values))

    async def turn(self):
        async with self.lock:
            await complete_in_thread(self.prune)
            while await complete_in_thread(self.collect):
                await asyncio.sleep(0)
            jobs, pause = await complete_in_thread(self.due)
            await asyncio.gather(*(self.work(job) for job in jobs))
            return 1.0 if jobs else pause

    async def loop(self):
        while True:
            pause = 30.0
            try:
                self.wake.clear()
                active = settings(self.store).enabled or await complete_in_thread(self.unfinished)
                pause = await self.turn() if active else 3600.0
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("Saving copies of links failed")
            try:
                await asyncio.wait_for(self.wake.wait(), pause)
                await asyncio.sleep(1)
            except TimeoutError:
                pass

    def unfinished(self):
        with self.store.reading() as db:
            return db.execute("SELECT 1 FROM link_copy_jobs WHERE status='sent' LIMIT 1").fetchone() is not None


def register(app, authenticate, require_live):
    from fastapi import Depends, HTTPException

    from .settings_hub import values as settings_values

    async def admin(who=Depends(authenticate)):
        if not who.admin:
            raise HTTPException(403, "Only the main administrator can change where copies of links are kept.")

    @app.get("/api/link-copies", dependencies=[Depends(admin)])
    async def overview():
        return await complete_in_thread(app.state.link_copies.public)

    @app.post("/api/link-copies", dependencies=[Depends(admin)])
    async def change(body: Update):
        require_live()
        copies, state = app.state.link_copies, app.state
        chosen = Settings(**body.model_dump(include=set(Settings.model_fields)))
        keys = {**copies.keys(), **{name: key for name, key in (("urlscan", body.urlscan_key), ("wayback", body.wayback_key))
                                    if key}}
        if chosen.enabled and not any(keys.get(name) and name not in body.forget for name in SERVICES):
            raise HTTPException(422, NO_KEY)
        if chosen.enabled and not state.collector.route_policy()["outside_enabled"]:
            async with state.operation_lock:
                await state.settings_apply({**settings_values(app), "outside": True}, keep_conflicts=True)
        try:
            for name, key in (("urlscan", body.urlscan_key), ("wayback", body.wayback_key)):
                if key:
                    await copies.check_key(name, key)
            await complete_in_thread(copies.save, chosen, body.urlscan_key, body.wayback_key, body.forget)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return await complete_in_thread(copies.public)
