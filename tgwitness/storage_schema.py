import json
import re
import shutil
import sqlite3
from datetime import datetime, timezone

from .journal_index import READ_GROUPS

PRIMARY_VERSION = 1
DERIVED_VERSION = 1
JOURNAL = "journal.sqlite3"
CATCH_UP_GROUPS = ("state", "people_v1", "search", "payload_search")
OPTIONAL_GROUPS = ("search", "payload_search")
SPACE_CHECK_FROM = 20000
SPACE_RESERVE = 128 * 1024**2
UNCHANGED = " Nothing in the data directory was changed."
GUARD = "A storage migration would change signed journal records"
GUARDED = ("INSERT", "UPDATE", "DELETE")

BASE = (
    "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, observed_at TEXT NOT NULL, source_at TEXT,"
    " kind TEXT NOT NULL, chat_id INTEGER, message_id INTEGER, actor_id INTEGER, payload TEXT NOT NULL,"
    " previous_hash TEXT NOT NULL, hash TEXT NOT NULL, signature TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS event_chat ON events(chat_id, seq)",
    "CREATE INDEX IF NOT EXISTS event_message ON events(chat_id, message_id, seq)",
    "CREATE INDEX IF NOT EXISTS event_kind ON events(kind, seq)",
    "CREATE INDEX IF NOT EXISTS event_observed ON events(observed_at, seq)",
    "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS chat_settings (name TEXT NOT NULL, chat_id INTEGER NOT NULL, value TEXT NOT NULL,"
    " PRIMARY KEY (name, chat_id)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS targets (chat_id INTEGER PRIMARY KEY, title TEXT NOT NULL, enabled INTEGER NOT NULL,"
    " kind TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS media_jobs (message_event INTEGER PRIMARY KEY REFERENCES events(seq),"
    " account_id INTEGER NOT NULL, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, descriptor BLOB NOT NULL,"
    " descriptor_hash TEXT NOT NULL, max_bytes INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'queued',"
    " attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0, last_error TEXT)",
    "CREATE INDEX IF NOT EXISTS media_ready ON media_jobs(state, next_attempt, message_event)",
    "CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON events"
    " BEGIN SELECT RAISE(ABORT, 'Journal is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON events"
    " BEGIN SELECT RAISE(ABORT, 'Journal is append-only'); END",
)


class StorageRefused(RuntimeError):
    pass


def version_key(version):
    return tuple(int(part) for part in re.findall(r"\d+", str(version).split("+", 1)[0])[:3])


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def size_text(count):
    return "%d MB" % max(1, -(-count // 1024**2))


def read_only(path):
    query = "mode=ro" if path.with_name(path.name + "-wal").exists() else "immutable=1"
    db = sqlite3.connect(path.resolve().as_uri() + "?" + query, uri=True)
    db.execute("PRAGMA query_only=ON")
    return db


def inspect(root, software=None, allow_downgrade=False):
    path = root / JOURNAL
    if not path.is_file():
        return {"exists": False, "public_key": None, "pending": 0}
    db = read_only(path)
    try:
        primary = db.execute("PRAGMA user_version").fetchone()[0]
        if primary > PRIMARY_VERSION:
            raise StorageRefused("This journal was written by a newer TgWitness (storage schema %d; this program knows %d)."
                                 " Start that version or newer. Older versions can damage data they do not know."
                                 % (primary, PRIMARY_VERSION) + UNCHANGED)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        def first(sql, needs):
            return (db.execute(sql).fetchone() or (None,))[0] if needs in tables else None

        identity = first("SELECT value FROM settings WHERE key='public_key'", "settings")
        head = first("SELECT coalesce(max(seq),0) FROM events", "events") or 0
        started = first("SELECT payload FROM events WHERE kind='process.started' ORDER BY seq DESC LIMIT 1", "events")
        derived = first("SELECT version FROM storage_schema WHERE component='derived'", "storage_schema")
        positions = dict(db.execute("SELECT name,seq FROM journal_read_index")) if "journal_read_index" in tables else {}
    finally:
        db.close()
    try:
        last = json.loads(started).get("version") if started else None
    except (ValueError, AttributeError):
        last = None
    last = last if isinstance(last, str) else None
    if software and last and version_key(last) > version_key(software) and not allow_downgrade:
        raise StorageRefused("This journal was last opened by TgWitness " + last + ", newer than this " + software
                             + ". Start " + last + " or newer. To go back on purpose, restore the backup made before the "
                             "update (tgwitness backup), or set TGWITNESS_ALLOW_DOWNGRADE=1 for this start." + UNCHANGED)
    marks = [0]
    if derived in (None, DERIVED_VERSION):
        marks = [positions[name] if positions[name] <= head else 0 for name in CATCH_UP_GROUPS if name in positions]
        marks += [0 for name in CATCH_UP_GROUPS if name not in positions
                  and (name not in OPTIONAL_GROUPS or any(table in tables for table in READ_GROUPS[name]))]
    pending = head - min(marks + [head])
    if pending >= SPACE_CHECK_FROM:
        need = path.stat().st_size * pending // max(head, 1) + SPACE_RESERVE
        free = shutil.disk_usage(root).free
        if free < need:
            raise StorageRefused("Rebuilding the journal indexes for %d records needs about %s of free disk space; %s is "
                                 "free. Free space and start again." % (pending, size_text(need), size_text(free))
                                 + UNCHANGED)
    return {"exists": True, "primary": primary, "derived": derived, "head": head, "last_version": last,
            "public_key": json.loads(identity) if identity else None, "pending": pending}


def check_keys(root, found):
    if found.get("public_key") and not (root / "signing.enc").exists():
        raise StorageRefused("This journal is signed with a key whose file signing.enc is missing from the data directory. "
                             "Restore signing.enc together with its vault key from the same backup." + UNCHANGED)


def check_identity(found, public_key):
    if found.get("public_key") not in (None, public_key):
        raise StorageRefused("Signing key does not match this journal. Restore the original vault." + UNCHANGED)


def base_schema(db):
    for statement in BASE:
        db.execute(statement)


def target_columns(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(targets)")}
    if "origin" not in columns:
        db.execute("ALTER TABLE targets ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual'")
    if "priority" not in columns:
        db.execute("ALTER TABLE targets ADD COLUMN priority INTEGER NOT NULL DEFAULT 1")


def message_id_index(db):
    db.execute("CREATE INDEX IF NOT EXISTS event_message_id ON events(message_id)")


def board_schema(db):
    from .board import initialize
    initialize(db)


def media_lanes(db):
    from .journal_index import migrate_media
    migrate_media(db)


def chat_settings(db):
    from .store import CHAT_SETTINGS, chat_rows
    for name in CHAT_SETTINGS:
        row = db.execute("SELECT value FROM settings WHERE key=?", (name,)).fetchone()
        if row is not None:
            db.executemany("INSERT OR REPLACE INTO chat_settings VALUES (?,?,?)", chat_rows(name, json.loads(row[0])))
            db.execute("DELETE FROM settings WHERE key=?", (name,))


MIGRATIONS = (
    ("journal.base", (), base_schema),
    ("targets.origin_priority", ("targets",), target_columns),
    ("events.message_id_index", ("events",), message_id_index),
    ("board.annotations", ("events",), board_schema),
    ("media_jobs.lanes", ("events", "media_jobs"), media_lanes),
    ("settings.chat_settings", ("settings", "chat_settings"), chat_settings),
)


def tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def journal_state(db):
    if "events" not in tables(db):
        return None
    return tuple(db.execute("SELECT count(*), coalesce(max(seq),0), (SELECT hash FROM events ORDER BY seq DESC LIMIT 1) "
                            "FROM events").fetchone())


def reset_derived(db):
    for names in READ_GROUPS.values():
        for table in names:
            db.execute("DROP TABLE IF EXISTS " + table)
    if "journal_read_index" in tables(db):
        db.execute("DELETE FROM journal_read_index")


def migrate(db):
    if not db.in_transaction:
        raise sqlite3.OperationalError("Storage migrations run inside a transaction")
    db.execute("CREATE TABLE IF NOT EXISTS storage_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS storage_schema (component TEXT PRIMARY KEY, version INTEGER NOT NULL)")
    done = {row[0] for row in db.execute("SELECT name FROM storage_migrations")}
    pending = [step for step in MIGRATIONS if step[0] not in done]
    if pending:
        before = journal_state(db)
        try:
            for name, requires, apply in pending:
                missing = [table for table in requires if table not in tables(db)]
                if missing:
                    raise StorageRefused("Storage migration " + name + " cannot run: " + ", ".join(missing)
                                         + " is missing from this journal." + UNCHANGED)
                if "events" in tables(db):
                    for action in GUARDED:
                        db.execute("CREATE TEMP TRIGGER IF NOT EXISTS migration_guard_" + action.lower() + " BEFORE "
                                   + action + " ON main.events BEGIN SELECT RAISE(ABORT, '" + GUARD + "'); END")
                try:
                    apply(db)
                except sqlite3.IntegrityError as exc:
                    if GUARD in str(exc):
                        raise StorageRefused(GUARD + "; it was not applied." + UNCHANGED) from None
                    raise
                db.execute("INSERT INTO storage_migrations VALUES (?,?)", (name, utcnow()))
        finally:
            for action in GUARDED:
                db.execute("DROP TRIGGER IF EXISTS temp.migration_guard_" + action.lower())
        triggers = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        if not {"immutable_update", "immutable_delete"} <= triggers or before not in (None, journal_state(db)):
            raise StorageRefused(GUARD + "; it was not applied." + UNCHANGED)
    derived = (db.execute("SELECT version FROM storage_schema WHERE component='derived'").fetchone() or (None,))[0]
    if derived != DERIVED_VERSION:
        if derived is not None:
            reset_derived(db)
        db.execute("INSERT OR REPLACE INTO storage_schema VALUES ('derived',?)", (DERIVED_VERSION,))
    if db.execute("PRAGMA user_version").fetchone()[0] < PRIMARY_VERSION:
        db.execute("PRAGMA user_version=%d" % PRIMARY_VERSION)
