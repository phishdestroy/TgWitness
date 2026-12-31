"""What the registry says about the domains people link to, written down while the domain still exists.
Only domain registries are asked; the linked site is never contacted."""
import asyncio
import hashlib
import json
import logging
import re
import time

from . import indicators, netclient
from .link_copies import KINDS, SITE, Later, Sites, chats_of, links_of, plain, suitable
from .workers import complete_in_thread

LOG = logging.getLogger(__name__)
SETTINGS, CURSOR = "domain_facts", "domain_facts.cursor"
TLDS, REGISTRIES = "https://data.iana.org/TLD/tlds-alpha-by-domain.txt", "https://data.iana.org/rdap/dns.json"
WHOIS_ROOT = "whois.iana.org"
# Names under a country code that are open for registration one level lower, as in example.co.uk.
SECOND_LEVEL = {"ac", "co", "com", "edu", "gob", "gov", "go", "in", "net", "ne", "nom", "or", "org", "web"}
BATCH, MAX_WAITING, KEPT = 500, 2000, 5000
AGAIN_AFTER, LISTS_FOR = 7 * 24 * 3600, 24 * 3600
GAP, MAX_ATTEMPTS, TIMEOUT, GIVE_UP = 3, 4, 30, 24 * 3600
JOBS = """
CREATE TABLE IF NOT EXISTS domain_fact_jobs(
  id INTEGER PRIMARY KEY, domain TEXT NOT NULL, host TEXT NOT NULL, chat_id INTEGER, message_id INTEGER,
  event_seq INTEGER NOT NULL, event_hash TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, asked REAL, next_attempt REAL NOT NULL DEFAULT 0, facts TEXT, error TEXT, record INTEGER);
CREATE INDEX IF NOT EXISTS domain_fact_due ON domain_fact_jobs(status, next_attempt);
CREATE INDEX IF NOT EXISTS domain_fact_name ON domain_fact_jobs(domain, created)
"""
NO_DETAILS = "No details could be read from the registry of this domain."
UNREACHABLE = "The registry could not be reached."
UNEXPECTED = "The registry gave an unexpected answer."
BUSY = "The registry asks to wait: too many requests."
MEANING = ("The named registry gave these details about the domain at that time. They are the registry's own statement; "
           "TgWitness did not contact the linked site.")
MISSING = re.compile(r"(?im)^\W*(no match|not found|no entries found|no data found|domain not found|no object found|"
                     r"(domain )?status:\s*(free|available)\b|the queried object does not exist|"
                     r"[^\n:]{0,80}\b(is available for|has not been registered|no match for|not found)\b)")
BUSY_WORDS = re.compile(r"(?i)(limit exceeded|too many (requests|queries)|quota exceeded|exceeded the maximum)")
WHOIS_FIELDS = {
    "registered_at": ("creation date", "created", "created on", "domain created", "registered", "registered on", "registration time",
                      "domain registration date", "registration date"),
    "changed_at": ("updated date", "changed", "last updated", "modified", "last modified", "last-update"),
    "expires_at": ("registry expiry date", "expiry date", "expiration date", "expires", "paid-till", "expiration time",
                   "registrar registration expiration date"),
    "registrar": ("registrar", "registrar name", "sponsoring registrar", "current registrar"),
    "registrar_id": ("registrar iana id",),
    "abuse_email": ("registrar abuse contact email",),
    "abuse_phone": ("registrar abuse contact phone",),
    "contact": ("admin-contact",),
}


class NoDetails(Exception):
    """The registry has nothing to say; asking again does not help."""


class Settings(Sites):
    pass


def settings(store):
    return Settings.model_validate(store.get_setting(SETTINGS, None) or {})


def ascii_host(host):
    """The name as registries know it, or None when it cannot be a domain."""
    try:
        host = host.rstrip(".").lower().encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return host if SITE.fullmatch(host) and all(label.strip("-") == label for label in host.split(".")) else None


def registered_domain(host):
    """The part of a host name that somebody registered."""
    labels = host.split(".")
    deep = len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL
    return ".".join(labels[-3 if deep else -2:])


def when(value):
    """An ISO date in UTC form, or None: registries write dates in many ways and a guess would be worse than nothing."""
    found = re.match(r"(\d{4})[-./](\d{2})[-./](\d{2})(?:[T ](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*(Z|UTC|[+-]00:?00)?)?",
                     str(value or "").strip())
    if not found or not 1 <= int(found[2]) <= 12 or not 1 <= int(found[3]) <= 31:
        return None
    day = "-".join(found.group(1, 2, 3))
    return day + "T" + found[4] + "Z" if found[4] and found[5] else day


def listed(value):
    return value if isinstance(value, list) else []


def card(entity):
    """Name, e-mail and phone from the contact card of an RDAP entity."""
    found = {}
    fields = listed(entity.get("vcardArray"))
    for field in listed(fields[1] if len(fields) > 1 else None):
        if isinstance(field, list) and len(field) > 3 and isinstance(field[3], str) and field[3].strip():
            found.setdefault(field[0], plain(field[3]).removeprefix("tel:").removeprefix("mailto:"))
    return found


def from_rdap(answer):
    events = {item.get("eventAction"): item.get("eventDate") for item in listed(answer.get("events")) if isinstance(item, dict)}
    facts = {"registered_at": when(events.get("registration")), "changed_at": when(events.get("last changed")),
             "expires_at": when(events.get("expiration")),
             "status": [plain(item) for item in listed(answer.get("status"))][:20],
             "name_servers": [plain(item.get("ldhName") or "").rstrip(".").lower()
                              for item in listed(answer.get("nameservers")) if isinstance(item, dict)][:20]}
    for entity in listed(answer.get("entities")):
        if not isinstance(entity, dict) or "registrar" not in listed(entity.get("roles")):
            continue
        facts["registrar"] = card(entity).get("fn") or plain(entity.get("handle") or "")
        facts["registrar_id"] = next((plain(item.get("identifier")) for item in listed(entity.get("publicIds"))
                                      if isinstance(item, dict) and item.get("identifier")), None)
        for inner in listed(entity.get("entities")):
            if isinstance(inner, dict) and "abuse" in listed(inner.get("roles")):
                contact = card(inner)
                facts.update(abuse_email=contact.get("email"), abuse_phone=contact.get("tel"))
    return {name: value for name, value in facts.items() if value}


def from_whois(text):
    """The common fields of a WHOIS answer. Details of the owner are never kept."""
    facts, servers, status, part = {}, [], [], ""
    for line in text.splitlines():
        name, colon, value = line.partition(":")
        name, value = name.strip(" .\t").lower(), plain(value.strip())
        if not colon or line.startswith(("%", "#", ">")) or value.upper().startswith(("REDACTED", "[REDACTED")):
            if part == "name servers" and line[:1].isspace() and SITE.fullmatch(line.strip().lower()):
                servers.append(line.strip().lower())
            continue
        if not value:
            # A heading; the lines that belong to it are indented.
            part = name
            continue
        if line[:1].isspace() and part == "registrar" and name == "name":
            name = "registrar"
        if name in ("nserver", "name server", "nameserver", "name servers"):
            servers.append(value.split()[0].rstrip(".,").lower())
        elif name in ("status", "state", "domain status"):
            status.append(value.split(" http")[0])
        for key, names in WHOIS_FIELDS.items():
            if name in names and (value := when(value) if key.endswith("_at") else value):
                facts.setdefault(key, value)
    return {**facts, **({"status": status[:20]} if status else {}),
            **({"name_servers": list(dict.fromkeys(servers))[:20]} if servers else {})}


class DomainFacts:
    def __init__(self, store, network):
        self.store, self.network = store, network
        self.wake, self.lock = asyncio.Event(), asyncio.Lock()
        self.last_asked, self.hold, self.lists_hold = 0.0, 0.0, 0.0
        self.tlds, self.rdap, self.whois, self.lists_at, self.problem = frozenset(), {}, {}, 0.0, None
        with store.transaction():
            for statement in JOBS.split(";"):
                store.db.execute(statement)

    # Settings and state -----------------------------------------------------------------------------------------------

    def save(self, body):
        before = settings(self.store)
        with self.store.transaction():
            if body.enabled and not before.enabled:
                # Only domains that arrive from now on are looked up.
                self.store.set_setting(CURSOR, (self.store.stats()["head"] or {}).get("seq", 0))
            self.store.set_setting(SETTINGS, body.model_dump())
            self.store.append("domain_facts.settings", body.model_dump())
        self.prune()
        self.lists_hold = 0.0
        self.wake.set()

    def prune(self):
        """Domains that wait follow the settings of now, not those of the moment they arrived."""
        saved = settings(self.store)
        with self.store.reading() as db:
            rows = db.execute("SELECT id,host,chat_id FROM domain_fact_jobs WHERE status='waiting'").fetchall()
        if not rows:
            return
        chats = chats_of(self.store, saved)
        dropped = [(row["id"],) for row in rows if not saved.enabled or row["chat_id"] not in chats
                   or not suitable("http://" + row["host"], saved.skip)]
        if dropped:
            with self.store.transaction():
                self.store.db.executemany("DELETE FROM domain_fact_jobs WHERE id=? AND status='waiting'", dropped)

    def public(self, limit=30):
        with self.store.reading() as db:
            counts = dict(db.execute("SELECT status,count(*) FROM domain_fact_jobs GROUP BY status").fetchall())
            rows = db.execute("SELECT * FROM domain_fact_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        targets = self.store.targets()
        titles = {target["chat_id"]: target["title"] for target in targets}
        network = self.network()
        return {"settings": settings(self.store).model_dump(),
                "problem": str(network.error) if network.kind == "none" else self.problem,
                "counts": {name: counts.get(name, 0) for name in ("waiting", "saved", "failed")},
                "starred": sum(bool(target["priority"] and target["enabled"]) for target in targets),
                "domains": [{"domain": indicators.defang("domain", row["domain"]), "status": row["status"],
                             "facts": json.loads(row["facts"]) if row["facts"] else None, "error": row["error"],
                             "chat_id": row["chat_id"], "chat": titles.get(row["chat_id"]),
                             "message_id": row["message_id"], "at": row["created"]} for row in rows]}

    # Finding domains --------------------------------------------------------------------------------------------------

    def collect(self):
        """Queues the domains of new records; returns whether more records wait."""
        from .report import shown_details
        saved, cursor = settings(self.store), self.store.get_setting(CURSOR, None)
        if not saved.enabled or not self.tlds or cursor is None:
            return False
        with self.store.reading() as db:
            head = db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
            rows = db.execute("SELECT seq,hash,chat_id,message_id,payload FROM events WHERE seq>? AND kind IN (?,?,?) "
                              "ORDER BY seq LIMIT ?", (cursor, *KINDS, BATCH)).fetchall()
        chats, now, found = chats_of(self.store, saved), time.time(), []
        for row in rows:
            if row["chat_id"] in chats:
                payload = json.loads(row["payload"])
                for url in links_of(payload.get("text"), shown_details(payload)):
                    host = ascii_host(indicators.host_of(url)) if suitable(url, saved.skip) else None
                    # Words that only look like an address have an ending that does not exist.
                    if host and host.rsplit(".", 1)[-1].upper() in self.tlds:
                        found.append((row, host, registered_domain(host)))
        with self.store.transaction():
            db = self.store.db
            waiting = db.execute("SELECT count(*) FROM domain_fact_jobs WHERE status='waiting'").fetchone()[0]
            for row, host, domain in found:
                if waiting >= MAX_WAITING:
                    break
                if db.execute("SELECT 1 FROM domain_fact_jobs WHERE domain=? AND created>?",
                              (domain, now - AGAIN_AFTER)).fetchone():
                    continue
                db.execute("INSERT INTO domain_fact_jobs(domain,host,chat_id,message_id,event_seq,event_hash,status,created)"
                           " VALUES(?,?,?,?,?,?,'waiting',?)",
                           (domain, host, row["chat_id"], row["message_id"], row["seq"], row["hash"], now))
                waiting += 1
            db.execute("DELETE FROM domain_fact_jobs WHERE status!='waiting' AND id<=(SELECT coalesce(max(id),0) "
                       "FROM domain_fact_jobs)-?", (KEPT,))
            self.store.set_setting(CURSOR, rows[-1]["seq"] if len(rows) == BATCH else max(head, cursor))
        return len(rows) == BATCH

    # Registries -------------------------------------------------------------------------------------------------------

    async def fetch(self, url, accept):
        return (await netclient.request("GET", url, self.network(), {"Accept": accept}, timeout=TIMEOUT))[2]

    async def load_lists(self):
        """The endings that exist and the registry of each, from IANA. An older copy serves while IANA cannot be asked."""
        if self.tlds and time.time() - self.lists_at < LISTS_FOR:
            return
        if (left := self.lists_hold - time.time()) > 0:
            # New messages wake this up, and IANA is not asked again for each of them.
            raise Later(left, UNREACHABLE)
        try:
            names = (await self.fetch(TLDS, "text/plain")).decode("ascii").split("\n")
            tlds = frozenset(name.strip() for name in names if name.strip() and not name.startswith("#"))
            services = json.loads(await self.fetch(REGISTRIES, "application/json"))["services"]
            rdap = {name.upper(): next((url for url in urls if url.startswith("https://")), None)
                    for ends, urls in services for name in ends}
            if len(tlds) < 100:
                raise ValueError(UNEXPECTED)
            self.tlds, self.rdap, self.lists_at, self.problem = tlds, rdap, time.time(), None
            self.whois.clear()
        except (netclient.RouteError, OSError, ValueError, KeyError, TypeError, asyncio.IncompleteReadError) as exc:
            if not self.tlds:
                self.problem = UNREACHABLE
                self.lists_hold = 0.0 if isinstance(exc, netclient.RouteError) else time.time() + 300
                raise Later(60 if isinstance(exc, netclient.RouteError) else 300, UNREACHABLE) from None
            self.lists_at = time.time() - LISTS_FOR + 3600

    async def ask_whois(self, server, query):
        """One WHOIS question. The protocol has no encryption."""
        async def work(method, url, network, *_):
            reader, writer = await netclient.open_stream(url, network, TIMEOUT)
            try:
                writer.write(query.encode("ascii") + b"\r\n")
                await asyncio.wait_for(writer.drain(), TIMEOUT)
                data = b""
                while len(data) < 65536 and (piece := await asyncio.wait_for(reader.read(65536), TIMEOUT)):
                    data += piece
                return None, {}, data
            finally:
                writer.close()

        from .network_observer import observe_request
        return (await observe_request(work, "GET", "http://" + server + ":43", self.network()))[2]

    async def lookup(self, domain):
        """What the registry of this domain publishes now. Its WHOIS answers where RDAP is missing or refuses."""
        ending = domain.rsplit(".", 1)[-1].upper()
        base = self.rdap.get(ending)
        if not base:
            return await self.by_whois(domain, ending)
        try:
            return await self.by_rdap(domain, base.rstrip("/") + "/domain/" + domain)
        except netclient.RouteError:
            raise
        except (Later, NoDetails, OSError, TimeoutError, ValueError, asyncio.IncompleteReadError) as refusal:
            try:
                return await self.by_whois(domain, ending)
            except (Later, NoDetails, OSError, TimeoutError, ValueError, asyncio.IncompleteReadError):
                raise refusal from None

    async def by_rdap(self, domain, source):
        try:
            data = await self.fetch(source, "application/rdap+json, application/json")
        except netclient.HTTPError as exc:
            if exc.status == 404:
                return self.absent(domain, source)
            if exc.status == 429:
                wait = str(exc.headers.get("retry-after", ""))
                raise Later(min(max(int(wait) if wait.isdigit() else 60, 30), 3600), BUSY) from None
            if exc.status in (400, 401, 403, 422, 501):
                raise NoDetails(NO_DETAILS) from None
            raise ValueError(UNEXPECTED) from None
        answer = json.loads(data)
        if not isinstance(answer, dict):
            raise ValueError(UNEXPECTED)
        return self.present(from_rdap(answer), source, data)

    async def by_whois(self, domain, ending):
        if ending not in self.whois:
            about = (await self.ask_whois(WHOIS_ROOT, ending.lower())).decode("utf-8", "replace")
            found = re.search(r"(?im)^whois:[ \t]*(\S+)", about)
            self.whois[ending] = found[1].lower() if found and SITE.fullmatch(found[1].lower()) else None
        source = self.whois[ending]
        if not source:
            raise NoDetails(NO_DETAILS)
        data = await self.ask_whois(source, ("-T dn " if ending == "DE" else "") + domain)
        text = data.decode("utf-8", "replace")
        facts = from_whois(text)
        if not set(facts) - {"status"}:
            if MISSING.search(text):
                return self.absent(domain, source)
            if BUSY_WORDS.search(text):
                raise Later(300, BUSY)
        return self.present(facts, source, data)

    def present(self, facts, source, data):
        if not facts:
            raise NoDetails(NO_DETAILS)
        return {"registered": True, **facts, "source": source, "answer_sha256": hashlib.sha256(data).hexdigest()}

    def absent(self, domain, source):
        if domain.count(".") > 1:
            # The registry may not manage names this deep, so its silence proves nothing.
            raise NoDetails(NO_DETAILS)
        return {"registered": False, "source": source}

    # Queue ------------------------------------------------------------------------------------------------------------

    def due(self):
        """The next domain to ask about, and seconds until the one after it."""
        saved, now = settings(self.store), time.time()
        with self.store.reading() as db:
            asked = db.execute("SELECT count(*) FROM domain_fact_jobs WHERE asked>=?", (now - now % 86400,)).fetchone()[0]
            job = db.execute("SELECT * FROM domain_fact_jobs WHERE status='waiting' ORDER BY next_attempt,id LIMIT 1").fetchone()
        if not job or not saved.enabled or asked >= saved.daily_limit:
            return None, 60.0
        ready = max(job["next_attempt"], self.last_asked + GAP, self.hold)
        return (dict(job), 0.0) if ready <= now else (None, min(60.0, max(1.0, ready - now)))

    def change(self, job, **values):
        with self.store.transaction():
            self.store.db.execute("UPDATE domain_fact_jobs SET " + ",".join(name + "=?" for name in values) + " WHERE id=?",
                                  (*values.values(), job["id"]))

    def finish(self, job, facts=None, reason=None):
        """Writes the outcome to the journal next to the message that named the domain."""
        payload = {"domain": job["domain"], "host": job["host"], "message_event": job["event_seq"],
                   "message_event_hash": job["event_hash"],
                   "asked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(job["asked"]))}
        with self.store.transaction():
            record = (self.store.append("domain.facts", {**payload, **facts, "meaning": MEANING}, job["chat_id"],
                                        job["message_id"]) if facts else
                      self.store.append("domain.facts_failed", {**payload, "reason": reason}, job["chat_id"],
                                        job["message_id"]))
            self.change(job, status="saved" if facts else "failed", error=reason, record=record["seq"],
                        facts=json.dumps(facts, ensure_ascii=False) if facts else None)

    async def work(self, job):
        now = self.last_asked = time.time()
        job.update(asked=now, attempts=job["attempts"] + 1)
        await complete_in_thread(lambda: self.change(job, asked=now, attempts=job["attempts"]))
        try:
            await complete_in_thread(self.finish, job, await self.lookup(job["domain"]))
            return
        except NoDetails as exc:
            await complete_in_thread(self.finish, job, None, str(exc))
            return
        except Later as exc:
            # Nothing was answered, so no try is spent, but the pauses grow and end after a day.
            waited = now - job["created"]
            if waited > GIVE_UP:
                await complete_in_thread(self.finish, job, None, str(exc))
                return
            pause, reason, spent = max(exc.seconds, min(waited, 3600)), str(exc), 0
        except netclient.RouteError as exc:
            pause, reason, spent = 300, plain(exc), 0
            self.hold = now + pause
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            pause, reason, spent = 60 * 2 ** job["attempts"], UNREACHABLE, 1
        except (ValueError, TypeError, AttributeError, RecursionError):
            pause, reason, spent = 60 * 2 ** job["attempts"], UNEXPECTED, 1
        if spent and job["attempts"] >= MAX_ATTEMPTS:
            await complete_in_thread(self.finish, job, None, reason)
            return
        await complete_in_thread(lambda: self.change(job, next_attempt=now + pause, error=reason, **(
            {} if spent else {"attempts": job["attempts"] - 1, "asked": None})))

    async def turn(self):
        async with self.lock:
            try:
                await self.load_lists()
            except Later as exc:
                return float(exc.seconds)
            await complete_in_thread(self.prune)
            while await complete_in_thread(self.collect):
                await asyncio.sleep(0)
            job, pause = await complete_in_thread(self.due)
            if job:
                await self.work(job)
                return float(GAP)
            return pause

    async def loop(self):
        while True:
            pause = 30.0
            try:
                self.wake.clear()
                pause = await self.turn() if settings(self.store).enabled else 3600.0
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("Looking up domains failed")
            try:
                await asyncio.wait_for(self.wake.wait(), pause)
                await asyncio.sleep(1)
            except TimeoutError:
                pass


def register(app, authenticate, require_live):
    from fastapi import Depends, HTTPException

    from .settings_hub import values as settings_values

    async def admin(who=Depends(authenticate)):
        if not who.admin:
            raise HTTPException(403, "Only the main administrator can change domain details.")

    @app.get("/api/domain-facts", dependencies=[Depends(admin)])
    async def overview():
        return await complete_in_thread(app.state.domain_facts.public)

    @app.post("/api/domain-facts", dependencies=[Depends(admin)])
    async def change(body: Settings):
        require_live()
        state = app.state
        if body.enabled and not state.collector.route_policy()["outside_enabled"]:
            async with state.operation_lock:
                await state.settings_apply({**settings_values(app), "outside": True}, keep_conflicts=True)
        await complete_in_thread(state.domain_facts.save, body)
        return await complete_in_thread(state.domain_facts.public)
