"""A lasting catalog of the evidence packages this workspace produced.

The cache of prepared exports keeps the twenty newest files; this catalog keeps a row for every package: what it
covers, its digests, how it was asked for, where its file is, when it was last checked and against which earlier
package it was made. For an unencrypted ZIP or ASiC-E package it also keeps the list of journal records inside, so two
packages can be compared without unpacking either. Signed packages are never changed; a check writes its result here."""
import gzip
import hashlib
import json
import logging
import re
import zipfile
from datetime import datetime, timedelta, timezone

from . import export_history

LOG = logging.getLogger(__name__)
TABLE = ("CREATE TABLE IF NOT EXISTS export_catalog(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, entry TEXT NOT NULL, "
         "request TEXT, previous TEXT, manifest_sha256 TEXT, records INTEGER, verification TEXT)")
SAMPLE = 100
PAGE = 50
PAGE_LIMIT = 200
FORMAT = re.compile(r"[a-z0-9]{1,16}")
NOT_IDENTICAL = ("A new package of the same scope is a new file: its creation time, signatures and packing differ, "
                 "so its SHA-256 differs even when it holds the same records.")


def prepare(store):
    if getattr(store, "export_catalog_ready", False):
        return
    with store.transaction():
        store.db.execute(TABLE)
    store.export_catalog_ready = True


def folder(store):
    path = store.root / "export-catalog"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def composition(path, target):
    """Writes the journal records of a package, in sequence order, as compressed lines; returns the manifest digest
    and the number of records."""
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        manifest = hashlib.sha256(archive.read("manifest.json")).hexdigest() if "manifest.json" in names else None
        count = 0
        if "events.jsonl" not in names:
            return manifest, None
        with archive.open("events.jsonl") as stream, gzip.open(target, "wt", encoding="utf-8") as out:
            for line in stream:
                if not line.strip():
                    continue
                event = json.loads(line)
                out.write(json.dumps([event["seq"], event["hash"], event["kind"], event.get("chat_id"),
                                      event.get("message_id")]) + "\n")
                count += 1
    return manifest, count


def record(store, entry, path, request=None):
    """Adds a prepared package to the catalog. A failure here never fails the export itself."""
    try:
        prepare(store)
        manifest, records = None, None
        if entry.get("format") in ("zip", "asice") and not entry.get("encrypted"):
            manifest, records = composition(path, folder(store) / (entry["id"] + ".records.gz"))
        with store.transaction():
            store.db.execute("INSERT OR REPLACE INTO export_catalog VALUES(?,?,?,?,?,?,?,?)",
                             (entry["id"], entry["created_at"], json.dumps(entry, ensure_ascii=False),
                              json.dumps(request, ensure_ascii=False) if request else None,
                              (request or {}).get("previous"), manifest, records, None))
    except Exception:
        LOG.exception("Export %s was not added to the catalog", entry.get("id"))


def row(item, store):
    entry = json.loads(item["entry"])
    saved = store.root / "prepared-exports" / item["id"]
    cached = export_history.metadata(store, item["id"]) is not None and saved.is_file() and not entry.get("cache_warning")
    request = json.loads(item["request"]) if item["request"] else None
    return {"id": item["id"], "created_at": item["created_at"], "workspace": entry.get("workspace"),
            "format": entry.get("format"), "encrypted": entry.get("encrypted"), "about": entry.get("about"),
            "covers": entry.get("covers"), "artifact_sha256": entry.get("sha256"), "artifact_bytes": entry.get("bytes"),
            "manifest_sha256": item["manifest_sha256"], "records": item["records"],
            "profile": (request or {}).get("profile"), "previous": item["previous"],
            "repeatable": bool(request) and not entry.get("encrypted"),
            "storage": "saved on this server" if cached else "saved copy removed; keep the downloaded file",
            "verification": json.loads(item["verification"]) if item["verification"] else None,
            "composition": item["records"] is not None}


def digest_prefix(value):
    text = (value or "").strip().lower()
    if not text:
        return None
    if not 8 <= len(text) <= 64 or any(c not in "0123456789abcdef" for c in text):
        raise ValueError("Enter at least 8 hexadecimal characters of a SHA-256.")
    return text


def day(value, after=False):
    if not value:
        return None
    try:
        found = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("Enter a date such as 2026-10-01.") from None
    return (found + timedelta(days=1) if after else found).isoformat(timespec="seconds")


def filters(fmt=None, sha256=None, since=None, until=None):
    clauses, values = [], []
    if fmt:
        if not FORMAT.fullmatch(fmt):
            raise ValueError("Choose one of the listed formats.")
        clauses.append("json_extract(entry,'$.format')=?")
        values.append(fmt)
    prefix = digest_prefix(sha256)
    if prefix:
        clauses.append("(substr(json_extract(entry,'$.sha256'),1,?)=? OR substr(manifest_sha256,1,?)=?)")
        values += [len(prefix), prefix, len(prefix), prefix]
    for bound, operator, after in ((since, ">=", False), (until, "<", True)):
        if day(bound, after):
            clauses.append("created_at" + operator + "?")
            values.append(day(bound, after))
    return clauses, values, prefix


def listing(store, principal, profile_id, limit=PAGE, before=None, fmt=None, sha256=None, since=None, until=None):
    prepare(store)
    if type(limit) is not int or not 1 <= limit <= PAGE_LIMIT:
        raise ValueError("Choose a page size from 1 to %d." % PAGE_LIMIT)
    clauses, values, prefix = filters(fmt, sha256, since, until)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    paged = clauses + (["rowid<?"] if before is not None else [])
    page, more, total, formats = [], False, 0, set()
    with store.reading() as db:
        for item in db.execute("SELECT rowid AS position, * FROM export_catalog"
                               + (" WHERE " + " AND ".join(paged) if paged else "") + " ORDER BY rowid DESC",
                               values + ([before] if before is not None else [])):
            if not export_history.permitted(json.loads(item["entry"]), principal, profile_id):
                continue
            if len(page) == limit:
                more = True
                break
            page.append(dict(item))
        for item in db.execute("SELECT entry FROM export_catalog" + where, values):
            entry = json.loads(item["entry"])
            if export_history.permitted(entry, principal, profile_id):
                total += 1
                formats.add(entry.get("format"))
    items = []
    for item in page:
        shown = row(item, store)
        if prefix:
            shown["matched"] = [name for name, value in (("package", shown["artifact_sha256"]),
                                                         ("manifest", shown["manifest_sha256"]))
                                if isinstance(value, str) and value.startswith(prefix)]
        items.append(shown)
    return {"exports": items, "total": total, "next": page[-1]["position"] if more else None,
            "formats": sorted(f for f in formats if isinstance(f, str)), "limit": limit}


def entry_of(store, ident, principal, profile_id):
    prepare(store)
    if not export_history.valid_id(ident):
        raise ValueError("Unknown export.")
    with store.reading() as db:
        item = db.execute("SELECT * FROM export_catalog WHERE id=?", (ident,)).fetchone()
    if not item or not export_history.permitted(json.loads(item["entry"]), principal, profile_id):
        raise ValueError("Unknown export.")
    return dict(item)


def records_of(store, ident):
    path = folder(store) / (ident + ".records.gz")
    if not path.is_file():
        raise ValueError("This package has no record list: it is encrypted or not an evidence package.")
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def compare(store, first, second, principal, profile_id):
    """Records only in the earlier package, only in the later one, and records with the same sequence but another hash,
    which only a different or rewritten journal produces. Both record lists are in sequence order and are merged."""
    a, b = entry_of(store, first, principal, profile_id), entry_of(store, second, principal, profile_id)
    left, right = records_of(store, first), records_of(store, second)
    found = {"missing": [], "added": [], "different": []}
    counts = {"missing": 0, "added": 0, "different": 0, "same": 0}
    chats = {}

    def note(key, value):
        counts[key] += 1
        chats.setdefault(str(value[3]), {"missing": 0, "added": 0, "different": 0})[key] += 1
        if len(found[key]) < SAMPLE:
            found[key].append({"seq": value[0], "hash": value[1], "kind": value[2], "chat_id": value[3],
                               "message_id": value[4]})
    x, y = next(left, None), next(right, None)
    while x is not None or y is not None:
        if y is None or x is not None and x[0] < y[0]:
            note("missing", x)
            x = next(left, None)
        elif x is None or y[0] < x[0]:
            note("added", y)
            y = next(right, None)
        else:
            if x[1] == y[1]:
                counts["same"] += 1
            else:
                note("different", y)
            x, y = next(left, None), next(right, None)
    known = bool(a["manifest_sha256"]) and bool(b["manifest_sha256"])
    same = a["manifest_sha256"] == b["manifest_sha256"] if known else None
    return {"format": "tgwitness-export-comparison-v1", "first": row(a, store), "second": row(b, store),
            "counts": counts, "samples": found, "by_chat": chats, "sample_limit": SAMPLE,
            "same_manifest": same, "manifest_match": "missing" if not known else "same" if same else "different",
            "note": NOT_IDENTICAL}


def verify(store, ident, principal, profile_id, public_key):
    """Checks the saved copy with the standalone verifier and writes the result to the catalog, not to the package."""
    entry_of(store, ident, principal, profile_id)
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        path, entry = export_history.locate(store, ident, verify=True)
    except ValueError as exc:
        result = {"status": "unavailable", "checked_at": checked_at, "detail": str(exc)}
    else:
        if entry.get("encrypted"):
            result = {"status": "unavailable", "checked_at": checked_at,
                      "detail": "An encrypted package is checked after it is opened with its password."}
        elif entry.get("format") not in ("zip", "asice"):
            result = {"status": "digest_only", "checked_at": checked_at,
                      "detail": "The saved file still has the SHA-256 recorded when it was made."}
        else:
            from .verify import verify_bundle
            try:
                checked = verify_bundle(path, expected_fingerprint=None)
                from .verify import fingerprint
                result = {"status": "verified" if checked.get("fingerprint") == fingerprint(public_key) else "other_key",
                          "checked_at": checked_at, "events": checked.get("events"),
                          "fingerprint": checked.get("fingerprint"), "head_hash": checked.get("head_hash")}
            except Exception as exc:
                result = {"status": "failed", "checked_at": checked_at,
                          "detail": (str(exc) or type(exc).__name__)[:500]}
    with store.transaction():
        store.db.execute("UPDATE export_catalog SET verification=? WHERE id=?", (json.dumps(result), ident))
    return result


def request_of(store, ident, principal, profile_id):
    item = entry_of(store, ident, principal, profile_id)
    request = json.loads(item["request"]) if item["request"] else None
    if not request or json.loads(item["entry"]).get("encrypted"):
        raise ValueError("This package cannot be made again from the catalog: it is encrypted or was made before the "
                         "catalog recorded its scope. Choose the same options in Exports.")
    return request
