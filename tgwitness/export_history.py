import contextvars
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from datetime import datetime, timezone
from .replica import filesystem_link

LIMIT = 20
MAX_CACHE_BYTES = 2 * 1024**3
KEY = "prepared_exports"
CLEANUP_KEY = "prepared_exports_cleanup"
EVIDENCE_KEY = "evidence_exported"
RECEIPTS_KEY = "export_receipts"
DELIVERIES_KEY = "export_deliveries"
RECEIPT_LIMIT = 100
DELIVERY_LIMIT = 300
DELIVERY = contextvars.ContextVar("export_delivery", default=None)
SETUP_KINDS = ("process.*", "network.*", "connection.*", "account.authorized", "account.connection_checked",
               "export.failed", "settings.changed",
               "parameters.changed", "capture.changed", "monitoring.changed", "scope.changed", "recheck.changed",
               "alerts.changed", "workspace.mode_changed", "setup.applied", "group.settings_applied",
               "group.settings_inherited", "anchor.*", "evidence_record.*")
JOURNAL_UNSAVED = ("Export evidence before deleting: the journal has records that are not in a signed evidence ZIP yet. "
                   "Pause observation and download the signed ZIP under Export records.")
BOARD_UNSAVED = ("Export evidence before deleting: the Case Board has annotations that are not in a delivered signed "
                 "evidence ZIP with the Case Board. Download the signed ZIP under Export records with Case Board access.")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def receipt(db, entry):
    covers = entry["covers"]
    board = covers.get("board", (covers.get("annotations") or 0) > 0) is True
    row = db.execute("SELECT hash FROM events WHERE seq=?", (covers["seq"],)).fetchone()
    about = entry.get("about") or {}
    return {"id": entry["id"], "sha256": entry["sha256"], "bytes": entry["bytes"], "format": entry["format"],
            "encrypted": entry["encrypted"], "created_at": entry["created_at"], "scope": "workspace journal",
            "journal": {"seq": covers["seq"], "hash": row[0] if row else None},
            "annotations": {"seq": (covers.get("annotations") or 0) if board else 0, "included": board},
            "contents": {"case_board": board, "media": "partial" if about.get("absent") else "complete",
                         "report_selection": bool(about.get("selection"))}}


def remember(store, entry):
    with store.transaction():
        receipts = store.get_setting(RECEIPTS_KEY, [])
        if not any(item.get("id") == entry["id"] for item in receipts):
            with store.reading() as db:
                receipts = [receipt(db, entry)] + receipts[:RECEIPT_LIMIT - 1]
            store.set_setting(RECEIPTS_KEY, receipts)
        return receipts


def covered(entry):
    covers = (entry or {}).get("covers")
    return isinstance(covers, dict) and type(covers.get("seq")) is int and bool(entry.get("sha256"))


def delivered(store, entry):
    if not covered(entry):
        return
    how = DELIVERY.get() or {}
    operation = how.get("operation") or secrets.token_hex(16)
    with store.transaction():
        kept = {item["id"] for item in remember(store, entry)}
        deliveries = store.get_setting(DELIVERIES_KEY, [])
        if any(item.get("operation") == operation for item in deliveries):
            return
        store.set_setting(DELIVERIES_KEY, [{"receipt": entry["id"], "sha256": entry["sha256"], "operation": operation,
                                            "how": how.get("how", "sent"), "at": now()}]
                          + [item for item in deliveries if item.get("receipt") in kept][:DELIVERY_LIMIT - 1])


def annotations_head(db):
    try:
        row = db.execute("SELECT MAX(seq) FROM annotations").fetchone()
    except sqlite3.OperationalError:
        return 0
    return row[0] or 0


def later(db, seq):
    return db.execute("SELECT 1 FROM events WHERE seq>? AND " + " AND ".join("kind NOT GLOB ?" for _ in SETUP_KINDS)
                      + " LIMIT 1", (seq, *SETUP_KINDS)).fetchone() is not None


def legacy(setting):
    saved = setting(EVIDENCE_KEY, None) or {}
    archive = saved.get("archive") if isinstance(saved.get("archive"), dict) else {}
    if type(saved.get("seq")) is not int or saved["seq"] <= 0 or not archive.get("sha256"):
        return None
    notes = saved.get("annotations") or 0
    if notes:
        entry = next((item for item in setting(KEY, []) if item.get("sha256") == archive["sha256"]), None)
        covers = (entry or {}).get("covers") or {}
        if covers.get("seq") != saved["seq"] or covers.get("annotations") != notes:
            return None
    return {"id": "legacy", "legacy": True, "sha256": archive["sha256"], "bytes": archive.get("bytes"),
            "format": archive.get("format"), "encrypted": bool(archive.get("encrypted")),
            "created_at": archive.get("created_at"), "journal": {"seq": saved["seq"], "hash": None},
            "annotations": {"seq": notes, "included": notes > 0}, "contents": {"case_board": notes > 0},
            "delivery": {"how": "legacy", "at": saved.get("at")}}


def public(item):
    return {"id": item["id"], "sha256": item["sha256"], "bytes": item.get("bytes"), "format": item.get("format"),
            "encrypted": item.get("encrypted", False), "created_at": item.get("created_at"),
            "journal_seq": item["journal"]["seq"], "annotations_seq": item["annotations"]["seq"],
            "case_board": item["annotations"]["included"], "legacy": item.get("legacy", False),
            "delivered": {"how": item["delivery"]["how"], "at": item["delivery"].get("at")},
            "kept_here": item.get("kept_here", False)}


def saved_evidence(db, folder=None):
    def setting(key, default):
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    receipts = {item["id"]: item for item in setting(RECEIPTS_KEY, []) if isinstance(item, dict) and item.get("id")}
    sent = {}
    for item in setting(DELIVERIES_KEY, []):
        known = receipts.get(item.get("receipt"))
        if known and item.get("sha256") == known["sha256"] and (
                item["receipt"] not in sent
                or item.get("how") == "received" and sent[item["receipt"]].get("how") != "received"):
            sent[item["receipt"]] = item
    cached = {item.get("id") for item in setting(KEY, []) if not item.get("cache_warning")}
    candidates = [{**receipts[ident], "delivery": item,
                   "kept_here": ident in cached and (folder is None or (folder / ident).is_file())}
                  for ident, item in sent.items()]
    old = legacy(setting)
    if old and not any(item["sha256"] == old["sha256"] for item in candidates):
        candidates.append(old)
    candidates.sort(key=lambda item: (item["journal"]["seq"], item["delivery"].get("at") or ""), reverse=True)
    notes = annotations_head(db)
    head = db.execute("SELECT MAX(seq) FROM events").fetchone()[0] or 0
    verdict = {"needed": bool(notes) or later(db, 0), "boundary": {"journal": head, "annotations": notes},
               "candidates": len(candidates)}
    if not verdict["needed"]:
        return {**verdict, "sufficient": True, "receipts": [], "missing": [], "blocked": None}

    def journal_ok(item):
        seq, digest = item["journal"]["seq"], item["journal"].get("hash")
        if seq <= 0 or later(db, seq):
            return False
        row = db.execute("SELECT hash FROM events WHERE seq=?", (seq,)).fetchone()
        return row is not None and (digest is None or row[0] == digest)

    def notes_ok(item):
        return not notes or item["annotations"]["included"] and item["annotations"]["seq"] >= notes

    journals = [item for item in candidates if journal_ok(item)]
    single = next((item for item in journals if notes_ok(item)), None)
    boards = [item for item in candidates if notes and notes_ok(item)]
    chosen = [single] if single else [journals[0], boards[0]] if journals and boards else []
    missing = [] if chosen else ["journal"] * (not journals) + ["annotations"] * (bool(notes) and not boards)
    return {**verdict, "sufficient": bool(chosen), "receipts": [public(item) for item in chosen], "missing": missing,
            "blocked": None if chosen else JOURNAL_UNSAVED if "journal" in missing else BOARD_UNSAVED}


def confirmed(verdict, answer):
    wanted = {item["sha256"] for item in verdict["receipts"]}
    return bool(wanted) and wanted <= set((answer or "").split(","))


def about(kind, options=None, selection=None, records=None):
    """What a prepared export holds, for its card: kind, case, records and the report selection as configured."""
    options = options or {}
    value = {"kind": kind}
    case = {key: options.get(name) for key, name in (("title", "case_title"), ("id", "case_id"))
            if isinstance(options.get(name), str) and options.get(name)}
    if case:
        value["case"] = case
    if type(records) is int:
        value["records"] = records
    if isinstance(selection, dict) and selection.get("enabled") is True:
        value["selection"] = {"chats": len(selection.get("chats") or []) + len(selection.get("secret_chats") or []),
                              "messages": len(selection.get("messages") or []),
                              "from": selection.get("date_from") or "", "to": selection.get("date_to") or ""}
    return value


def prepared(store, path, fmt, encrypted, *, owner=None, workspace=None, required_permissions=None, chat_ids=None,
             encryption="zip", covers=None, described=None, request=None):
    if encryption not in ("zip", "tgwpw"):
        raise ValueError("Unknown password-encryption format")
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        size = os.fstat(source.fileno()).st_size
    folder = store.root / "prepared-exports"
    if filesystem_link(folder):
        raise ValueError("Prepared exports directory must not be a filesystem link.")
    folder.mkdir(exist_ok=True, mode=0o700)
    ident = secrets.token_hex(16)
    cached = folder / ident
    entry = {"id": ident, "format": fmt, "encrypted": bool(encrypted), "bytes": size, "sha256": digest,
             "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if fmt == "asice":
        with zipfile.ZipFile(path) as archive:
            entry["members"] = len(archive.infolist())
    if encrypted and encryption == "tgwpw":
        entry["encryption"] = encryption
    if covers is not None:
        entry["covers"] = covers
    if described is not None:
        entry["about"] = described
    if owner is not None and workspace is not None and required_permissions:
        entry.update(owner=owner, workspace=workspace, required_permissions=sorted(set(required_permissions)),
                     chat_ids=sorted(set(chat_ids)) if chat_ids is not None else None)
    oversized = size > MAX_CACHE_BYTES
    with store.transaction():
        keep, remove = retain(store, 0 if oversized else size)
        store.set_setting(CLEANUP_KEY, sorted(remove))
        store.set_setting(KEY, keep)
    retry = sweep(store, folder, remove)
    if oversized:
        entry["cache_warning"] = "This export exceeds the saved-copy cache limit. Download it now; prepare it again later."
    elif not retry:
        try:
            if os.name == "nt":
                shutil.copy2(path, cached)
            else:
                try:
                    os.link(path, cached)
                except OSError:
                    shutil.copy2(path, cached)
        except OSError:
            try:
                cached.unlink(missing_ok=True)
            except OSError:
                retry.append(ident)
            entry["cache_warning"] = "A saved copy is unavailable. Download this export now; prepare it again later to retry."
    else:
        entry["cache_warning"] = "Saved-copy cleanup is pending. Download this export now; prepare it again later to retry."
    with store.transaction():
        keep, remove = retain(store, 0 if entry.get("cache_warning") else size, entry)
        remove.update(retry)
        store.set_setting(CLEANUP_KEY, sorted(remove))
        store.set_setting(KEY, keep)
        if covered(entry):
            remember(store, entry)
    sweep(store, folder, remove.difference(retry))
    from . import export_catalog
    export_catalog.record(store, entry, path, request)
    return entry


def retain(store, reserved, entry=None):
    remove = {item for item in store.get_setting(CLEANUP_KEY, []) if valid_id(item)}
    keep, count, used = [entry] if entry else [], 1, reserved
    for old in store.get_setting(KEY, []):
        old_size = 0 if old.get("cache_warning") else old["bytes"]
        if count < LIMIT and used + old_size <= MAX_CACHE_BYTES:
            keep.append(old)
            count, used = count + 1, used + old_size
        elif valid_id(old.get("id", "")):
            remove.add(old["id"])
    return keep, remove


def sweep(store, folder, ids):
    done, failed = set(), []
    for old_id in ids:
        stale = folder / old_id
        try:
            if stale.parent.resolve() == folder.resolve() and not filesystem_link(stale):
                stale.unlink(missing_ok=True)
            done.add(old_id)
        except OSError:
            failed.append(old_id)
    if done:
        with store.transaction():
            store.set_setting(CLEANUP_KEY, [i for i in store.get_setting(CLEANUP_KEY, []) if i not in done])
    return failed


def permitted(entry, principal, profile_id):
    if principal.admin:
        return True
    permissions = entry.get("required_permissions")
    if entry.get("format") == "group" or entry.get("owner") != principal.owner \
            or entry.get("workspace") != profile_id or not principal.opens(profile_id) \
            or not isinstance(permissions, list) or not permissions \
            or not all(isinstance(p, str) and principal.may(p) for p in permissions):
        return False
    allowed = principal.chats(profile_id)
    chats = entry.get("chat_ids")
    return allowed is None or isinstance(chats, list) and set(chats) <= allowed


def metadata(store, ident):
    if not valid_id(ident):
        return None
    return next((e for e in store.get_setting(KEY, []) if e.get("id") == ident), None)


def listing(store, *, principal=None, profile_id=None):
    folder = store.root / "prepared-exports"
    return {"exports": [{**e, "available": bool(not e.get("cache_warning") and valid_id(e.get("id", "")) and not filesystem_link(folder)
                          and not filesystem_link(folder / e["id"]) and (folder / e["id"]).is_file())}
                        for e in store.get_setting(KEY, [])[:LIMIT]
                        if principal is None or permitted(e, principal, profile_id)], "limit": LIMIT}


def headers(entry):
    return {"X-TgWitness-Export-SHA256": entry["sha256"], "X-TgWitness-Export-Created": entry["created_at"],
            "X-TgWitness-Export-ID": entry["id"], "X-TgWitness-Export-Kept": "no" if entry.get("cache_warning") else "yes"}


def valid_id(ident):
    return isinstance(ident, str) and len(ident) == 32 and all(c in "0123456789abcdef" for c in ident)


def locate(store, ident, verify=True):
    if not valid_id(ident):
        raise ValueError("This prepared export is unavailable.")
    entry = metadata(store, ident)
    if entry and entry.get("cache_warning"):
        raise ValueError("This export was not retained for another download. Prepare it again.")
    path = store.root / "prepared-exports" / ident
    if not entry or filesystem_link(path.parent) or filesystem_link(path) or not path.is_file() or path.resolve().parent != Path(store.root / "prepared-exports").resolve():
        raise ValueError("This prepared export has expired. Prepare it again.")
    if verify:
        try:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                    raise ValueError("The saved export changed. Prepare a new export.")
        except OSError:
            raise ValueError("The prepared export could not be read. Prepare it again.") from None
    return path, entry


def download_copy(store, ident):
    source, entry = locate(store, ident, False)
    directory = store.root / "temporary-exports"
    if filesystem_link(directory) or directory.resolve().parent != store.root.resolve():
        raise ValueError("Temporary export directory must belong to this workspace.")
    directory.mkdir(mode=0o700, exist_ok=True)
    path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="tgwitness-export-download-", suffix=".zip",
                                         dir=directory, delete=False) as target:
            path = Path(target.name)
            digest, size = hashlib.sha256(), 0
            with source.open("rb") as incoming:
                while chunk := incoming.read(1024 * 1024):
                    size += len(chunk)
                    if size > entry["bytes"]:
                        raise ValueError("The saved export changed. Prepare a new export.")
                    digest.update(chunk)
                    target.write(chunk)
        if size != entry["bytes"] or digest.hexdigest() != entry["sha256"]:
            raise ValueError("The saved export changed. Prepare a new export.")
        return path, entry
    except BaseException as exc:
        if path is not None:
            path.unlink(missing_ok=True)
        if isinstance(exc, OSError):
            raise ValueError("The prepared export could not be read. Prepare it again.") from None
        raise
