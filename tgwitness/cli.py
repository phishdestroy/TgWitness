import argparse
import base64
import errno
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

COMMANDS = ("index", "search", "context", "messages", "stats", "export", "backup", "verify-backup", "renew")
SQLITE_HEADER = b"SQLite format 3\x00"
BACKUP_SKIP_SUFFIXES = ("-wal", "-shm", "-journal", ".tmp", ".pid")
BACKUP_SKIP_NAMES = (".instance.lock", "fulltext.sqlite3", "backup-manifest.json")
BACKUP_SKIP_DIRS = ("temporary-exports",)
EXPORT_STATEMENTS = ("partial.json", "file-results.json")
RESTORE_OK = ("\nFit for a restore: no problem found in the journal, its checkpoint, attachments, vault key "
              "or unfinished exports.")
EXIT_FAILURE, EXIT_USAGE, EXIT_BUSY, EXIT_REFUSED = 1, 2, 3, 4
HTTP_EXITS = {401: EXIT_REFUSED, 403: EXIT_REFUSED, 404: EXIT_USAGE, 409: EXIT_USAGE, 422: EXIT_USAGE, 429: EXIT_BUSY, 503: EXIT_BUSY}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


class Failure(Exception):
    def __init__(self, message, code=EXIT_FAILURE):
        super().__init__(message)
        self.code = code


def default_root():
    if os.environ.get("TGWITNESS_DATA"):
        return Path(os.environ["TGWITNESS_DATA"])
    local = Path("data/live")
    if local.is_dir():
        return local
    for folder in list(Path(sys.prefix).resolve().parents)[:3]:
        config = folder / "panel.json"
        try:
            if config.is_file():
                return Path(json.loads(config.read_text(encoding="utf-8"))["data"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if (folder / "data" / "live" / "journal.sqlite3").is_file():
            return folder / "data" / "live"
    return local


def workspaces(root, selected=None):
    found = [("default", root)] if (root / "journal.sqlite3").is_file() else []
    profiles = root / "profiles"
    if profiles.is_dir():
        found += [(p.name, p) for p in sorted(profiles.iterdir()) if p.is_dir() and (p / "journal.sqlite3").is_file()]
    if selected not in (None, "all"):
        found = [item for item in found if item[0] == selected]
    return found


def labels(root):
    result = {}
    try:
        journal = sqlite3.connect(root / "journal.sqlite3")
        try:
            journal.execute("PRAGMA query_only=ON")
            rows = dict(journal.execute("SELECT key,value FROM settings WHERE key IN ('profile_label','profiles')"))
        finally:
            journal.close()
        result["default"] = json.loads(rows["profile_label"]) if "profile_label" in rows else "Main workspace"
        for entry in json.loads(rows.get("profiles", "[]")):
            result[entry["id"]] = entry["label"]
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        pass
    return result


def stored_status(name, root):
    result = {"workspace": name}
    journal = sqlite3.connect(root / "journal.sqlite3")
    try:
        journal.execute("PRAGMA query_only=ON")
        head = journal.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
        row = journal.execute("SELECT value FROM settings WHERE key='fulltext'").fetchone()
    finally:
        journal.close()
    from .fulltext import MODES
    mode = (json.loads(row[0]) if row else {}).get("mode") or os.environ.get("TGWITNESS_FULLTEXT", "disk")
    result.update(mode=mode if mode in MODES else "disk", head_seq=head)
    path = root / "search" / "fulltext.sqlite3"
    if result["mode"] != "disk" or not path.is_file():
        result["state"] = result["mode"] if result["mode"] != "disk" else "not built"
        return result
    index = sqlite3.connect(path)
    try:
        index.execute("PRAGMA query_only=ON")
        state = {key: json.loads(value) for key, value in index.execute("SELECT key,value FROM fulltext_state")}
    finally:
        index.close()
    result.update(state="ready" if state.get("seq") == head else "building", indexed_seq=state.get("seq"),
                  indexed_hash=state.get("hash"), documents=state.get("documents"), analyzer=state.get("analyzer"))
    return result


def progress_line(name):
    def report(status):
        print("  " + name + ": " + str(status.get("indexed_seq")) + " / " + str(status.get("head_seq")),
              file=sys.stderr, flush=True)
    return report


def rebuild(name, root):
    from .fulltext import configured_mode
    from .security import InstanceLock
    from .store import Store
    lock = InstanceLock(root)
    try:
        store = Store(root)
        try:
            mode = configured_mode(store)
            if mode != "disk":
                return {"workspace": name, "mode": mode, "state": mode,
                        "note": "Nothing is stored on disk in this mode; the panel builds the index when it starts."
                        if mode == "memory" else "Full-text search is off for this workspace."}
            status = store.fulltext.rebuild(background=False, progress=progress_line(name))
            return {"workspace": name, **status}
        finally:
            store.close()
    finally:
        lock.close()


def index(args):
    root = (args.data_dir or default_root()).resolve()
    found = workspaces(root, args.workspace)
    if not found:
        print("No workspace journal found in " + str(root), file=sys.stderr)
        return EXIT_FAILURE
    results = []
    for name, path in found:
        if args.action == "rebuild" and not (os.access(path, os.W_OK) and os.access(path / "journal.sqlite3", os.W_OK)):
            print(name + ": this folder is read-only, so the search index cannot be rebuilt here. Copy the data "
                  "directory to a writable folder first.", file=sys.stderr)
            return EXIT_USAGE
        try:
            results.append(stored_status(name, path) if args.action == "status" else rebuild(name, path))
        except RuntimeError as exc:
            print(str(exc) + " Stop the panel, or use Journal → Search index → Rebuild.", file=sys.stderr)
            return EXIT_BUSY
        except (OSError, sqlite3.Error, ValueError) as exc:
            print(name + ": " + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
            return EXIT_FAILURE
    if args.json:
        print(json.dumps({"workspaces": results}, ensure_ascii=False, indent=1))
    else:
        for item in results:
            line = item["workspace"] + ": " + item.get("state", "unknown") + " (" + item.get("mode", "?") + ")"
            if item.get("indexed_seq") is not None:
                line += ", indexed " + str(item["indexed_seq"]) + " of " + str(item["head_seq"]) + " journal records"
            print(line)
    return 0


class Local:

    def __init__(self, root, workspace, budget):
        from .access import Principal
        from .archive import ArchiveReader
        from .security import InstanceLock
        from .store import Store
        paths = dict(workspaces(root))
        if workspace not in paths:
            raise Failure("No workspace " + repr(workspace) + " with a journal in " + str(root) + ".")
        self.copy = None
        folder = paths[workspace]
        self.source = "local:" + str(folder.resolve())
        if not (os.access(folder, os.W_OK) and os.access(folder / "journal.sqlite3", os.W_OK)):
            self.lock = None
            self.copy = Path(tempfile.mkdtemp(prefix="tgwitness-readonly-"))
            try:
                for name in ("journal.sqlite3", "journal.sqlite3-wal"):
                    if (folder / name).is_file():
                        shutil.copyfile(folder / name, self.copy / name)
                self.store = Store(self.copy)
            except BaseException:
                shutil.rmtree(self.copy, ignore_errors=True)
                raise
            print("This folder is read-only: reading a private temporary copy of its journal.", file=sys.stderr)
        else:
            try:
                self.lock = InstanceLock(folder)
            except RuntimeError:
                raise Failure("The panel has this workspace open. Stop it, or read through the panel with --url and an "
                              "archive connection token (Integrations → MCP).", EXIT_BUSY) from None
            try:
                self.store = Store(folder)
            except BaseException:
                self.lock.close()
                raise
        names = labels(root)
        state = SimpleNamespace(store=self.store, collector=SimpleNamespace(running=False))
        entries = {name: {"label": names.get(name, name),
                          "app": SimpleNamespace(state=state) if name == workspace else None} for name in paths}
        self.reader = ArchiveReader(SimpleNamespace(entries=entries), Principal(True, "Local command line"), budget)

    def guarded(self, action):
        from pydantic import ValidationError
        from .access import Refused
        try:
            return action()
        except Refused as exc:
            raise Failure(str(exc), EXIT_REFUSED) from None
        except ValidationError as exc:
            raise Failure(validation_text(exc.errors()), EXIT_USAGE) from None
        except ValueError as exc:
            raise Failure(str(exc), EXIT_USAGE) from None
        except TimeoutError as exc:
            raise Failure(str(exc), EXIT_BUSY) from None

    def query(self, body):
        from .archive import ArchiveQuery
        if body.get("ranked"):
            self.catch_up()
        return self.guarded(lambda: self.reader.read(ArchiveQuery(**body)))

    def catch_up(self):
        fulltext = self.store.fulltext
        if fulltext.lag() > 0:
            print("Updating the search index from the journal...", file=sys.stderr, flush=True)
            fulltext.catch_up(progress_line(self.store.root.name))

    def export(self, body):
        from .archive import ArchiveQuery
        lines = self.guarded(lambda: self.reader.export(ArchiveQuery(**body)))

        def raw():
            while (line := self.guarded(lambda: next(lines, None))) is not None:
                yield line
        return lines.bound, raw()

    def close(self):
        self.store.close()
        if self.lock:
            self.lock.close()
        if self.copy:
            shutil.rmtree(self.copy, ignore_errors=True)


def validation_text(errors):
    if isinstance(errors, list):
        return "; ".join(str(error.get("msg", error)) if isinstance(error, dict) else str(error) for error in errors)
    return str(errors)


class Remote:

    def __init__(self, url, token):
        import requests
        from . import __version__
        from .mcp_server import endpoint
        url = url.rstrip("/")
        try:
            self.url = endpoint(url[:-4] if url.endswith("/mcp") else url)
        except ValueError as exc:
            raise Failure(str(exc), EXIT_USAGE) from None
        self.source = self.url
        self.requests = requests
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({"Authorization": "Bearer " + token, "User-Agent": "TgWitness-CLI/" + __version__})

    def post(self, path, body, stream=False):
        try:
            response = self.session.post(self.url + path, json=body, timeout=(5, 60), allow_redirects=False, stream=stream)
        except self.requests.RequestException as exc:
            raise Failure("Could not reach the panel at " + self.url + " (" + type(exc).__name__ + ").") from None
        if response.status_code != 200:
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = None
            text = validation_text(detail) if detail else response.reason or "no detail"
            raise Failure("The panel refused the request (HTTP " + str(response.status_code) + "): " + text,
                          HTTP_EXITS.get(response.status_code, EXIT_FAILURE))
        return response

    def query(self, body):
        from .archive import MAX_RESPONSE
        response = self.post("/api/archive/query", body)
        if len(response.content) > MAX_RESPONSE * 2:
            raise Failure("The panel response exceeded the size limit.")
        return response.json()

    def export(self, body):
        response = self.post("/api/archive/export", body, stream=True)

        def raw():
            try:
                for line in response.iter_lines(chunk_size=1 << 16, delimiter=b"\n"):
                    if line:
                        yield line + b"\n"
            except self.requests.RequestException as exc:
                raise Failure("The export stream was interrupted (" + type(exc).__name__ + ").") from None
            finally:
                response.close()
        return response.headers.get("X-TgWitness-Export-Bound"), raw()

    def close(self):
        self.session.close()


def token_from(args):
    token = os.environ.get("TGWITNESS_MCP_TOKEN", "").strip()
    if not token and args.token_file:
        try:
            token = Path(args.token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise Failure("Cannot read the token file: " + type(exc).__name__, EXIT_USAGE) from None
    if token and (not token.startswith("tgw_mcp_") or len(token) > 128 or any(c.isspace() for c in token)):
        raise Failure("Use an archive connection token issued in Integrations → MCP.", EXIT_USAGE)
    return token


def open_archive(args):
    url = args.url or os.environ.get("TGWITNESS_URL", "")
    if args.data_dir is not None and args.url:
        raise Failure("Choose either --data-dir (local) or --url (through the panel).", EXIT_USAGE)
    token = "" if args.data_dir is not None else token_from(args)
    if args.data_dir is None and (url or token):
        if not token:
            raise Failure("Set TGWITNESS_MCP_TOKEN or --token-file to an archive connection token.", EXIT_REFUSED)
        return Remote(url or "http://127.0.0.1:" + os.environ.get("TGWITNESS_PORT", "8787"), token)
    return Local((args.data_dir or default_root()).resolve(), args.workspace, args.timeout)


def moment(value, label):
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise Failure(label + " must be a date (2026-10-01) or an ISO time with a timezone.", EXIT_USAGE) from None
    if len(value) == 10:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        raise Failure(label + " needs a timezone, for example 2026-10-01T09:00+00:00.", EXIT_USAGE)
    return parsed.isoformat()


def period(args):
    return {"since": moment(args.since, "--since"), "until": moment(args.until, "--until")}


def compact(text, size=300):
    from .verify import safe_text
    text = safe_text(" ".join((text or "").split()))
    return text if len(text) <= size else text[:size] + "…"


def when(value):
    return value[:19].replace("T", " ") + " UTC" if isinstance(value, str) else "time unknown"


def sender_labels(items):
    labels = {}
    for item in items:
        sender = item.get("sender") or {}
        label = "@" + sender["username"] if sender.get("username") else sender.get("name")
        if sender.get("id") and label:
            labels.setdefault(sender["id"], label)
    return labels


def item_line(item, labels=None):
    source, sender = item["source"], item.get("sender") or {}
    who = ("@" + sender["username"] if sender.get("username") else sender.get("name")
           or ("sender " + str(sender["id"]) + (" (" + labels[sender["id"]] + ")" if labels and sender["id"] in labels else "")
               if sender.get("id") else "sender unknown"))
    marks = [mark for flag, mark in ((item.get("deletion_notice"), "deletion notice"),
                                     (item.get("missing_on_recheck"), "missing on recheck"),
                                     (item["kind"] == "message.edited", "edited version"),
                                     (item.get("text_truncated"), "text truncated")) if flag]
    if item.get("media_sha256"):
        marks.append("media " + item["media_sha256"][:16])
    reported = {"message.new": "sent", "message.edited": "edited"}.get(item["kind"], "Telegram time")
    stamp = "observed " + when(item.get("observed_at")) + (" · " + reported + " " + when(item["source_at"]) if item.get("source_at") else "")
    line = ("#" + str(source["event_seq"]) + "  " + stamp + "  chat " + str(source["chat_id"])
            + " · message " + str(source["message_id"]) + " · " + compact(who))
    if marks:
        line += " [" + ", ".join(marks) + "]"
    return line + "\n    " + (compact(item.get("text")) or "(no text)")


def print_items(result, empty="No saved observations match."):
    items = result.get("items", [])
    labels = sender_labels(items)
    for item in items:
        print(item_line(item, labels))
    if not items:
        print(empty)
    if result.get("next_offset") is not None and result.get("ranked"):
        print("More results: add --offset " + str(result["next_offset"]))
    elif result.get("truncated"):
        print("Only the first 1,000 results are shown; more observations match. Narrow the query, chat or period.")
    elif result.get("next_before") is not None:
        print("Older records: add --before " + str(result["next_before"]))


def count_text(count, noun):
    return str(count) + " " + noun + ("" if count == 1 else "s")


def print_stats(result):
    scope = "chat " + str(result["chat_id"]) if result.get("chat_id") is not None else "all chats in scope"
    if result.get("sender_id") is not None:
        scope += ", sender " + str(result["sender_id"])
    print(scope + ": " + count_text(result["messages"], "message") + " from " + count_text(result["senders"], "sender")
          + ("" if result["complete"] else " (partial: time limit reached)"))
    if result.get("first_message_at"):
        print("Message times: " + when(result["first_message_at"]) + " to " + when(result["last_message_at"]))

    def percent(part):
        return str(part["messages"]) + (" (" + format(part["share"] * 100, ".1f") + "%)" if part["share"] is not None else "")
    print("Edited " + percent(result["edited"]) + " · deleted " + percent(result["deleted"])
          + " · missing on recheck " + percent(result["missing_on_recheck"]))
    hours = [format(hour, "02") + ":" + str(count) for hour, count in enumerate(result["by_hour_utc"]) if count]
    print("By hour (UTC): " + (" ".join(hours) + (" · other hours 0" if len(hours) < 24 else "") if hours else "no messages"))
    days = [day + " " + str(count) for day, count in zip(WEEKDAYS, result["by_weekday_utc"]) if count]
    print("By weekday (UTC): " + (" ".join(days) + (" · other days 0" if len(days) < 7 else "") if days else "no messages"))
    if result["peaks"]["days"]:
        print("Busiest days: " + ", ".join(p["date"] + " (" + str(p["messages"]) + ")" for p in result["peaks"]["days"]))
    if result["participants"]:
        print("Senders:")
        for person in result["participants"]:
            name = " ".join(filter(None, (person.get("name"), "@" + person["username"] if person.get("username") else None)))
            span = (", from " + when(person["first_message_at"]) + " to " + when(person["last_message_at"])
                    if person.get("first_message_at") and person.get("last_message_at") else "")
            print("  " + str(person["sender_id"] if person["sender_id"] is not None else "unknown") + "  "
                  + (compact(name) or "(no name observed)") + " — " + count_text(person["messages"], "message") + ", "
                  + str(person["edited"]) + " edited, " + str(person["deleted"]) + " deleted" + span)
    for key, label in (("domains", "Domains"), ("handles", "@handles")):
        if result[key]:
            print(label + ": " + ", ".join(compact(entry[key[:-1]]) + " (" + str(entry["messages"]) + ")"
                                           for entry in result[key]))
    coverage = result["coverage"]
    print("Gap records: " + str(coverage["gap_records"]["count"]))
    liveness = coverage.get("collector_liveness")
    if liveness:
        print("Time without confirmed collection: " + str(round(liveness["unconfirmed_seconds"] / 3600, 1)) + " h in "
              + count_text(liveness["intervals"], "interval"))
    elif coverage.get("note"):
        print(coverage["note"])


def search(archive, args):
    if args.offset and args.exact or args.before and not args.exact:
        raise Failure("Use --offset with ranked search and --before with --exact.", EXIT_USAGE)
    body = {"tool": "search_messages", "workspace": args.workspace, "query": args.query, "chat_id": args.chat,
            "limit": args.limit, **period(args)}
    if args.exact:
        body.update(before=args.before)
    else:
        body.update(ranked=True, offset=args.offset, match="any" if args.any else "all")
    try:
        return archive.query(body), print_items
    except Failure as exc:
        if not args.exact and str(exc).startswith("Enter words, a phrase"):
            raise Failure(str(exc) + " To find emoji or symbols, add --exact.", exc.code) from None
        raise


def context(archive, args):
    return archive.query({"tool": "get_message_context", "workspace": args.workspace, "chat_id": args.chat_id,
                          "message_id": args.message_id, "limit": args.limit, "before": args.before}), print_items


def messages(archive, args):
    if args.workspaces:
        result = archive.query({"tool": "list_workspaces", "offset": args.offset, "limit": args.limit})
        return result, lambda r: [print(w["workspace"] + "\t" + compact(w["name"])) for w in r["items"]]
    if args.chat_id is None:
        result = archive.query({"tool": "list_chats", "workspace": args.workspace, "offset": args.offset,
                                "limit": args.limit})
        return result, lambda r: [print(str(c["chat_id"]) + "\t" + (compact(c["title"]) or "(no title saved)") + "\t"
                                        + (c["kind"] or "") + ("" if c["enabled"] else "\tnot collected")) for c in r["items"]]
    if args.message is not None:
        return archive.query({"tool": "get_message_versions", "workspace": args.workspace, "chat_id": args.chat_id,
                              "message_id": args.message, "limit": args.limit, "before": args.before}), print_items
    return archive.query({"tool": "search_messages", "workspace": args.workspace, "chat_id": args.chat_id, "query": "",
                          "limit": args.limit, "before": args.before, **period(args)}), print_items


def stats(archive, args):
    return archive.query({"tool": "get_activity_stats", "workspace": args.workspace, "chat_id": args.chat,
                          "sender_id": args.sender, "limit": args.top, **period(args)}), print_stats


EXPORT_DONE = b'{"export_complete":'


def export_state(path, state):
    staged = path.with_name(path.name + ".tmp")
    with open(staged, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(staged, path)


def export(archive, args):
    body = {"tool": "export_messages", "workspace": args.workspace, "chat_id": args.chat, **period(args)}
    target = Path(args.output) if args.output else None
    if target is None:
        if args.resume:
            raise Failure("--resume continues an export written with --output.", EXIT_USAGE)
        _, lines = archive.export(body)
        write = sys.stdout.buffer.write if hasattr(sys.stdout, "buffer") else lambda data: sys.stdout.write(data.decode())
        digest, count, summary = hashlib.sha256(), 0, None
        for line in lines:
            if line.startswith(EXPORT_DONE):
                summary = json.loads(line)["export_complete"]
                break
            write(line)
            digest.update(line)
            count += 1
        sys.stdout.flush()
        if summary is None or summary["records"] != count or summary.get("sha256") not in (None, digest.hexdigest()):
            raise Failure("The export ended before its completion record; the output is incomplete.")
        print("Exported " + str(count) + " records (SHA-256 " + digest.hexdigest() + ").", file=sys.stderr)
        return None, None
    if target.exists():
        raise Failure("The output file exists. Choose a new name.", EXIT_USAGE)
    partial, record = target.with_name(target.name + ".partial"), target.with_name(target.name + ".partial.json")
    scope = {"query": body, "source": archive.source}
    if args.resume:
        try:
            state = json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise Failure("No interrupted export to continue at " + str(partial) + ".", EXIT_USAGE) from None
        if {"query": state.get("query"), "source": state.get("source")} != scope:
            raise Failure("The interrupted export in " + str(partial) + " has a different workspace, chat, period or "
                          "source. Run it with its own options, or remove it and start again.", EXIT_USAGE)
        if not state.get("bound"):
            raise Failure("The interrupted export in " + str(partial) + " has no journal bound and cannot be continued. "
                          "Remove it and start again.", EXIT_USAGE)
        try:
            stream = open(os.open(partial, os.O_RDWR), "r+b")
        except OSError:
            raise Failure("The interrupted export file " + str(partial) + " is missing.", EXIT_USAGE) from None
        digest, size = hashlib.sha256(), 0
        while size < state["bytes"] and (block := stream.read(min(1 << 20, state["bytes"] - size))):
            digest.update(block)
            size += len(block)
        if size != state["bytes"] or digest.hexdigest() != state["sha256"]:
            stream.close()
            raise Failure("The interrupted export file " + str(partial) + " no longer matches its record. Remove it and "
                          "start again.", EXIT_USAGE)
        stream.truncate(size)
        stream.seek(size)
        body = {**body, "after": state["after"], "bound": state["bound"]}
    else:
        if partial.exists() or record.exists():
            raise Failure("An interrupted export left " + str(partial) + ". Continue it with --resume, or remove it or "
                          "choose another name.", EXIT_USAGE)
        stream = open(os.open(partial, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600), "r+b")
        state, digest = {**scope, "bound": None, "after": None, "records": 0, "bytes": 0,
                         "sha256": hashlib.sha256().hexdigest()}, hashlib.sha256()
    kept, summary, segment, count, last, started = dict(state), None, hashlib.sha256(), 0, None, False
    written, base = state["bytes"], digest.copy()

    def checkpoint():
        nonlocal base
        stream.flush()
        saved = dict(kept)
        if last is not None:
            saved.update(after=json.loads(last)["source"]["event_seq"], records=state["records"] + count,
                         bytes=written, sha256=digest.hexdigest())
        export_state(record, saved)
        kept.update(saved)
        base = digest.copy()

    def salvage():
        with open(partial, "rb") as reader:
            reader.seek(kept["bytes"])
            tail = reader.read(max(0, min(os.fstat(reader.fileno()).st_size, written) - kept["bytes"]))
        cut = tail.rfind(b"\n") + 1
        if cut:
            done = base.copy()
            done.update(tail[:cut])
            saved = {**kept, "after": json.loads(tail[:cut - 1].rsplit(b"\n", 1)[-1])["source"]["event_seq"],
                     "records": kept["records"] + tail[:cut].count(b"\n"), "bytes": kept["bytes"] + cut,
                     "sha256": done.hexdigest()}
            export_state(record, saved)
            kept.update(saved)

    try:
        bound, lines = archive.export(body)
        if args.resume and bound != state["bound"]:
            raise Failure("The panel answered with a different journal bound. Remove " + str(partial) + " and start again.")
        kept["bound"], started = bound, True
        checkpoint()
        for line in lines:
            if line.startswith(EXPORT_DONE):
                summary = json.loads(line)["export_complete"]
                break
            stream.write(line)
            count, last, written = count + 1, line, written + len(line)
            digest.update(line)
            segment.update(line)
            if count % 5000 == 0:
                checkpoint()
        if summary is None:
            raise Failure("The export ended before its completion record; the output is incomplete.")
        if summary["records"] != count or summary.get("sha256") not in (None, segment.hexdigest()):
            last, written, digest = None, state["bytes"], hashlib.sha256()
            stream.truncate(state["bytes"])
            kept.update({key: state[key] for key in ("after", "records", "bytes", "sha256")})
            raise Failure("The received records do not match the panel's completion record; the records of this run "
                          "were discarded.")
        checkpoint()
    except BaseException as exc:
        try:
            checkpoint()
        except (OSError, ValueError):
            try:
                salvage()
            except (OSError, ValueError):
                pass
        try:
            stream.close()
        except OSError:
            pass
        if not kept["records"] or not kept["bound"]:
            partial.unlink(missing_ok=True)
            record.unlink(missing_ok=True)
        elif started:
            print("The export stopped before it finished: " + str(kept["records"]) + " records are kept in " + str(partial)
                  + ". Run the same command with --resume to continue.", file=sys.stderr)
        if isinstance(exc, OSError):
            raise Failure("Could not write the export (" + (os.strerror(exc.errno) if exc.errno else type(exc).__name__)
                          + ").") from None
        raise
    stream.close()
    try:
        os.link(partial, target)
    except FileExistsError:
        raise Failure("The output file exists. Choose a new name.", EXIT_USAGE) from None
    except OSError:
        try:
            open(target, "x").close()
        except FileExistsError:
            raise Failure("The output file exists. Choose a new name.", EXIT_USAGE) from None
        partial.replace(target)
    else:
        partial.unlink()
    record.unlink(missing_ok=True)
    summary = {**summary, "records": kept["records"], "sha256": kept["sha256"], "bytes": kept["bytes"],
               "output": str(target), "format": "jsonl", "resumed": bool(args.resume)}
    print("Exported " + str(summary["records"]) + " records to " + str(target) + " (SHA-256 " + summary["sha256"] + ").",
          file=sys.stderr)
    if args.json:
        return summary, None
    return None, None


def is_sqlite(path):
    try:
        with open(path, "rb") as handle:
            return handle.read(16) == SQLITE_HEADER
    except OSError:
        return False


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_sources(root):
    for folder, directories, names in os.walk(root):
        directories[:] = [d for d in directories if d not in BACKUP_SKIP_DIRS]
        for name in names:
            path = Path(folder) / name
            if name in BACKUP_SKIP_NAMES or name.endswith(BACKUP_SKIP_SUFFIXES) or not path.is_file():
                continue
            yield path


def backup_kind(root, path):
    parts = path.relative_to(root).parts
    if is_sqlite(path):
        return "database"
    if "checkpoints" in parts:
        return "checkpoint"
    if len(parts) >= 3 and parts[-3] == "partial-exports" and parts[-1] in EXPORT_STATEMENTS:
        return "statement"
    return "file"


def copy_backup(root, target):
    files, databases, vanished, copies, damaged = [], [], [], {}, []
    kinds = {path: backup_kind(root, path) for path in backup_sources(root)}

    def place(path, kind):
        relative = path.relative_to(root)
        copy = target / relative
        copy.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        digest = identity = None
        if kind == "database":
            source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            destination = sqlite3.connect(copy)
            try:
                source.backup(destination)
                destination.execute("PRAGMA journal_mode=DELETE").fetchone()
                checked = destination.execute("PRAGMA quick_check").fetchone()[0]
                if checked != "ok":
                    damaged.append(relative.as_posix() + ": the copied database is damaged (" + str(checked)[:120] + ")")
            finally:
                destination.close()
                source.close()
            for suffix in ("-wal", "-journal"):
                side = copy.with_name(copy.name + suffix)
                if side.is_file() and side.stat().st_size:
                    damaged.append(relative.as_posix() + ": the copy kept unwritten changes in " + side.name)
            databases.append(path)
        else:
            try:
                info = path.stat()
                identity = (info.st_dev, info.st_ino) if info.st_nlink > 1 else None
                earlier = copies.get(identity)
                if earlier:
                    try:
                        os.link(earlier[0], copy)
                        digest = earlier[1]
                    except OSError:
                        earlier = None
                if not earlier:
                    shutil.copy2(path, copy)
            except FileNotFoundError:
                vanished.append(relative.as_posix())
                return
        os.chmod(copy, 0o600)
        digest = digest or file_sha256(copy)
        if kind != "database" and identity:
            copies.setdefault(identity, (copy, digest))
        files.append({"path": relative.as_posix(), "bytes": copy.stat().st_size, "sha256": digest})

    for wanted in ("checkpoint", "database", "statement"):
        for path, kind in kinds.items():
            if kind == wanted:
                place(path, kind)
    later = set()
    for path in backup_sources(root):
        kind = kinds.get(path) or backup_kind(root, path)
        later.add(path)
        if kind == "file" or kind in ("database", "statement") and path not in kinds:
            place(path, kind)
    vanished += [path.relative_to(root).as_posix() for path, kind in kinds.items()
                 if kind in ("file", "statement") and path not in later]
    findings = restore_findings(target, False, {item["path"]: item["sha256"] for item in files})
    again = sorted({root / relative for relative in findings["recopy"] if (root / relative).is_file()},
                   key=lambda path: (path.name not in EXPORT_STATEMENTS, str(path)))
    if again:
        redo = {path.relative_to(root).as_posix() for path in again}
        files[:] = [item for item in files if item["path"] not in redo]
        vanished = [item for item in vanished if item not in redo]
        for path in again:
            place(path, backup_kind(root, path))
        findings = restore_findings(target, False, {item["path"]: item["sha256"] for item in files})
    findings["problems"] = damaged + findings["problems"]
    heads = journal_heads(target)
    return files, databases, heads, sorted(vanished), findings


def prefix_sha256(path, size):
    digest, left = hashlib.sha256(), size
    with open(path, "rb") as handle:
        while left:
            chunk = handle.read(min(left, 1024 * 1024))
            if not chunk:
                return None
            digest.update(chunk)
            left -= len(chunk)
    return digest.hexdigest()


def partial_exports(root, name, workspace):
    problems, recopy, folder = [], [], workspace / "partial-exports"
    if not folder.is_dir() or folder.is_symlink():
        return problems, recopy
    for directory in sorted(folder.iterdir()):
        if not directory.is_dir() or directory.is_symlink() or not re.fullmatch(r"-?[0-9]+", directory.name):
            continue
        for statement_name, label in (("partial.json", "saved messages"), ("file-results.json", "file results")):
            statement_path = directory / statement_name
            if not statement_path.is_file():
                if statement_name == "partial.json" and any(directory.glob("history-*.jsonl")):
                    problems.append(name + ": the chat export of chat " + directory.name
                                    + " has saved messages without a signed statement and cannot resume from this copy")
                continue
            try:
                statement = json.loads(statement_path.read_bytes())["statement"]
                data_name = statement["file"] if statement_name == "partial.json" else "file-results.jsonl"
                size, digest = statement["bytes"], statement["sha256"]
                if (not isinstance(data_name, str) or not re.fullmatch(r"history-[A-Za-z0-9_-]{1,64}\.jsonl|file-results\.jsonl",
                                                                         data_name) or type(size) is not int or size < 0
                        or not isinstance(digest, str)):
                    raise ValueError
            except (OSError, ValueError, KeyError, TypeError):
                problems.append(name + ": the chat export of chat " + directory.name + " has an unreadable "
                                + statement_name + " and cannot resume from this copy")
                continue
            data = directory / data_name
            try:
                same = data.is_file() and data.stat().st_size >= size and prefix_sha256(data, size) == digest
            except OSError:
                same = False
            if not same:
                problems.append(name + ": the chat export of chat " + directory.name + " was being written when it was "
                                "copied: its " + label + " are shorter than or differ from their signed statement, "
                                "so it cannot resume from this copy")
                recopy += [statement_path.relative_to(root).as_posix(), data.relative_to(root).as_posix()]
    return problems, recopy


def uncommitted_pages(root):
    problems = []
    for name, workspace in workspaces(root, "all"):
        problems += partial_exports(root, name, workspace)[0]
        connection = sqlite3.connect((workspace / "journal.sqlite3").as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            rows = connection.execute(
                "SELECT json_extract(payload,'$.job_id'), json_extract(payload,'$.seq'), json_extract(payload,'$.page_sha256') "
                "FROM events WHERE seq IN (SELECT MAX(seq) FROM events WHERE kind='account_export.history_page' "
                "GROUP BY json_extract(payload,'$.job_id'))").fetchall()
        finally:
            connection.close()
        for job, last, digest in rows:
            if not isinstance(job, str) or not re.fullmatch(r"[a-f0-9]{32}", job) or type(last) is not int:
                problems.append(name + ": unreadable account export page record")
                continue
            folder = workspace / "account-exports" / job
            if not folder.is_dir():
                continue
            missing = next((number for number in range(1, last + 1)
                            if not (folder / "history-pages" / f"{number:08d}.json").is_file()
                            or not (folder / "attachment-queue" / f"{number:08d}.enc").is_file()), None)
            if missing is None and file_sha256(folder / "history-pages" / f"{last:08d}.json") != digest:
                missing = last
            if missing is not None:
                problems.append(name + ": account export " + job + " lacks history page " + str(missing)
                                + " that its journal records as saved")
    return problems


def vault_findings(name, workspace, journal_key):
    from cryptography.fernet import Fernet, InvalidToken
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    sealed = sorted(path for path in workspace.glob("*.enc") if path.is_file() and path.name != "witness-key.enc")
    if (workspace / "vault.keyring.json").is_file():
        return [], [name + ": the vault key is kept in the operating system keyring, not in this backup; "
                    "keep it with the backup, it cannot be checked here"], "keyring"
    if (workspace / "vault.external.json").is_file():
        external = os.environ.get("TGWITNESS_VAULT_KEY_FILE")
        if not external:
            return [], [name + ": the vault key is kept outside the data directory; set TGWITNESS_VAULT_KEY_FILE "
                        "to check that it opens this copy"], "external"
        try:
            from .security import external_fernet
            config = json.loads((workspace / "vault.external.json").read_bytes())
            fernet = external_fernet(Path(external).read_bytes().strip(), base64.b64decode(config["salt"], validate=True))
        except Exception:
            return [name + ": the key in TGWITNESS_VAULT_KEY_FILE cannot open this vault"], [], "external"
        mode = "external"
    else:
        mode, key = "local", workspace / "vault.key"
        if not key.is_file():
            return ([name + ": vault.key is missing, so the encrypted files and the signing key cannot be opened"]
                    if sealed else []), [], mode
        try:
            fernet = Fernet(key.read_bytes().strip())
        except (OSError, ValueError):
            return [name + ": vault.key is not a valid vault key"], [], mode
    problems, opened = [], {}
    for path in sealed:
        try:
            opened[path.name] = fernet.decrypt(path.read_bytes())
        except (InvalidToken, OSError):
            pass
    unopened = [path.name for path in sealed if path.name not in opened]
    if unopened:
        problems.append(name + ": the vault key in this copy does not open " + ", ".join(unopened[:5])
                        + (" and " + str(len(unopened) - 5) + " more" if len(unopened) > 5 else ""))
    if "signing.enc" in opened and journal_key:
        try:
            private = Ed25519PrivateKey.from_private_bytes(base64.b64decode(json.loads(opened["signing.enc"])["private_key"]))
            public = base64.b64encode(private.public_key().public_bytes(serialization.Encoding.Raw,
                                                                        serialization.PublicFormat.Raw)).decode()
        except (ValueError, KeyError, TypeError):
            public = None
        if public != journal_key:
            problems.append(name + ": signing.enc holds a different signing key than the one that signed the journal")
    elif journal_key and not (workspace / "signing.enc").is_file():
        problems.append(name + ": signing.enc is missing, so the journal cannot be continued after a restore")
    return problems, [], mode


def restore_findings(root, full=True, digests=None):
    from .verify import fingerprint, verify_checkpoint, verify_events
    problems, unchecked, recopy, facts = [], [], [], {}
    for pattern, text in (("-wal", " has a write-ahead log that was not checkpointed into it; the copied database "
                                   "alone lacks those changes"),
                          ("-journal", " has an interrupted transaction left in its rollback journal")):
        for side in sorted(root.rglob("*" + pattern)):
            base = side.with_name(side.name[:-len(pattern)])
            if side.is_file() and side.stat().st_size > (32 if pattern == "-wal" else 0) and is_sqlite(base):
                problems.append(base.relative_to(root).as_posix() + text)
    for name, workspace in workspaces(root, "all"):
        prefix = workspace.relative_to(root).as_posix()
        prefix = "" if prefix == "." else prefix + "/"
        connection = sqlite3.connect((workspace / "journal.sqlite3").as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            checked = connection.execute("PRAGMA quick_check").fetchone()[0]
            if checked != "ok":
                problems.append(name + ": the journal database is damaged (" + str(checked)[:120] + ")")
                continue
            row = connection.execute("SELECT value FROM settings WHERE key='public_key'").fetchone()
            key = json.loads(row[0]) if row else None
            head = connection.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            count = head[0] if head else 0
            fact = {"journal_records": count, "key_fingerprint": None}
            facts[name] = fact
            try:
                fact["key_fingerprint"] = fingerprint(key) if isinstance(key, str) else None
            except ValueError:
                fact["key_fingerprint"] = None
            if fact["key_fingerprint"] is None:
                if count:
                    unchecked.append(name + ": the journal does not name a valid signing key; its signatures cannot be "
                                     "checked")
                key = None
            if full and key:
                rows = connection.execute("SELECT * FROM events ORDER BY seq")
                columns = [column[0] for column in rows.description]

                def events():
                    for values in rows:
                        event = dict(zip(columns, values))
                        event["payload"] = json.loads(event["payload"])
                        yield event
                try:
                    verify_events(events(), key)
                except Exception as exc:
                    problems.append(name + ": the journal records do not verify: " + (str(exc) or type(exc).__name__)[:200])
            latest = workspace / "checkpoints" / "latest.json"
            if latest.is_file():
                try:
                    retained = json.loads(latest.read_bytes())
                    covered = retained["statement"]["event_count"]
                    if type(covered) is not int:
                        raise TypeError
                except (OSError, ValueError, KeyError, TypeError):
                    problems.append(name + ": checkpoints/latest.json cannot be read")
                else:
                    fact["checkpoint_records"] = covered
                    if covered > count:
                        problems.append(name + ": the retained checkpoint covers " + str(covered) + " records but the "
                                        "journal in this copy ends at record " + str(count) + "; after a restore the "
                                        "journal would be reported as rolled back")
                    elif key:
                        def hash_at(seq):
                            if seq == 0:
                                return "0" * 64
                            found = connection.execute("SELECT hash FROM events WHERE seq=?", (seq,)).fetchone()
                            return found[0] if found else None
                        try:
                            verify_checkpoint(retained, key, count, hash_at)
                        except Exception as exc:
                            problems.append(name + ": the retained checkpoint does not match the journal: "
                                            + (str(exc) or type(exc).__name__)[:200])
            media, where = workspace / "media", {}
            rows = connection.execute(
                "SELECT seq, kind, json_extract(payload,'$.media_sha256'), json_extract(payload,'$.sha256') FROM events "
                "WHERE kind IN ('media.saved','actor.avatar_saved','secret_chat.file','webapp.file','storage.offloaded',"
                "'storage.restored','media.missing_after_restart') ORDER BY seq")
            for seq, kind, digest, stored in rows:
                value = stored if kind.startswith("storage.") else digest
                if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value):
                    where[value] = ({"storage.offloaded": "remote", "media.missing_after_restart": "lost"}.get(kind, "local"), seq)
        except sqlite3.Error as exc:
            problems.append(name + ": the journal database cannot be read (" + (str(exc) or type(exc).__name__)[:120] + ")")
            continue
        finally:
            connection.close()
        absent, changed = [], []
        for digest, (state, seq) in sorted(where.items(), key=lambda item: item[1][1]):
            if state != "local":
                continue
            path = media / digest
            if not path.is_file():
                absent.append((digest, seq))
                recopy.append(prefix + "media/" + digest)
            elif digests is not None and digests.get(prefix + "media/" + digest, digest) != digest:
                changed.append((digest, seq))
        fact["attachments"] = sum(state == "local" for state, _ in where.values())
        for found, text in ((absent, " attachment(s) the journal records as saved are missing from this copy"),
                            (changed, " attachment(s) in this copy do not match the SHA-256 the journal records")):
            if found:
                problems.append(name + ": " + str(len(found)) + text + ", for example media/" + found[0][0]
                                + " (record #" + str(found[0][1]) + ")")
        remote = sum(state == "remote" for state, _ in where.values())
        lost = sum(state == "lost" for state, _ in where.values())
        if remote:
            unchecked.append(name + ": " + str(remote) + " attachment(s) are offloaded to remote storage and are not "
                             "part of this copy")
        if lost:
            unchecked.append(name + ": " + str(lost) + " attachment(s) were already recorded by the journal as missing "
                             "before this copy was made")
        found, again, fact["key_storage"] = vault_findings(name, workspace, key)
        problems += found
        unchecked += again
        recopy += partial_exports(root, name, workspace)[1]
        distributed = workspace / "distributed-exports"
        if distributed.is_dir() and any(item.is_dir() for item in distributed.iterdir()):
            unchecked.append(name + ": distributed exports are not checked here; they verify their saved chunks when "
                             "resumed")
    return {"restorable": not problems, "problems": problems, "not_checked": unchecked, "workspaces": facts,
            "recopy": recopy}


def publish_into(staging, target):
    lock = target / ".tgwitness-publish"
    try:
        lock.mkdir()
    except FileExistsError:
        return False
    moved = []
    try:
        if any(item != lock and not item.name.startswith(".tgwitness-backup-") for item in target.iterdir()):
            return False
        names = sorted(item.name for item in staging.iterdir())
        for name in [n for n in names if n != "backup-manifest.json"] + [n for n in names if n == "backup-manifest.json"]:
            os.rename(staging / name, target / name)
            moved.append(target / name)
        return True
    except BaseException:
        for item in moved:
            shutil.rmtree(item, ignore_errors=True) if item.is_dir() else item.unlink(missing_ok=True)
        raise
    finally:
        lock.rmdir()


def backup(args):
    root = (args.data_dir or default_root()).resolve()
    target = args.destination.resolve()
    if not (root / "journal.sqlite3").is_file():
        print("No journal found in " + str(root), file=sys.stderr)
        return EXIT_FAILURE
    if target == root or target.is_relative_to(root) or root.is_relative_to(target):
        print("Choose a backup folder outside the data directory.", file=sys.stderr)
        return EXIT_USAGE
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        found = sorted(item.name for item in target.iterdir()) if target.is_dir() else []
        if found and all(name.startswith(".tgwitness-backup-") or name == ".tgwitness-publish" for name in found):
            print("An interrupted backup left " + ", ".join(found) + " in " + str(target)
                  + ". Remove it or choose another folder.", file=sys.stderr)
        else:
            print("The backup folder must be new or empty: " + str(target), file=sys.stderr)
        return EXIT_USAGE
    inside = target.is_dir()
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".tgwitness-backup-", dir=target if inside else target.parent))
    try:
        files, databases, heads, vanished, findings = copy_backup(root, staging)
        incomplete = uncommitted_pages(staging)
        checks = {"restorable": not findings["problems"] and not incomplete, "problems": findings["problems"],
                  "not_checked": findings["not_checked"], "workspaces": findings["workspaces"]}
        from . import __version__
        manifest = {"format": "tgwitness-backup-v1", "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "source": str(root), "version": __version__, "journal_heads": heads, "files": files,
                    "complete": not incomplete, "incomplete": incomplete, "vanished": vanished,
                    "restore_check": checks,
                    "restore": "Stop TgWitness, replace the whole data directory with this folder (without this manifest), "
                               "then start. The journal records that it was restored from an older copy."}
        unsigned = sign_manifest(root, manifest)
        (staging / "backup-manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        os.chmod(staging / "backup-manifest.json", 0o600)
        try:
            if inside:
                if not publish_into(staging, target):
                    print("The backup folder must be new or empty: " + str(target), file=sys.stderr)
                    return EXIT_USAGE
            else:
                os.rename(staging, target)
        except OSError as exc:
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                print("The backup folder must be new or empty: " + str(target), file=sys.stderr)
                return EXIT_USAGE
            raise
    except KeyboardInterrupt:
        print("Backup interrupted. Nothing was written to " + str(target) + ".", file=sys.stderr)
        return 130
    except OSError as exc:
        print("Backup failed, nothing was written to " + str(target) + ": " + (exc.strerror or type(exc).__name__),
              file=sys.stderr)
        return EXIT_FAILURE
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    summary = {"backup": str(target), "files": len(files), "databases": len(databases),
               "bytes": sum(item["bytes"] for item in files), "journal_heads": heads,
               "complete": not incomplete, "incomplete": incomplete, "vanished": vanished,
               "restorable": checks["restorable"], "restore_problems": checks["problems"],
               "not_checked": checks["not_checked"],
               "signed": not unsigned, "fingerprint": (manifest.get("signature") or {}).get("fingerprint")}
    print(json.dumps(summary, ensure_ascii=False) if args.json else
          "Backed up " + str(len(files)) + " files (" + str(len(databases)) + " databases) to " + str(target)
          + "\nJournal heads: " + ", ".join(k + " #" + str((v or {}).get("seq")) for k, v in heads.items())
          + ("\n" + str(len(vanished)) + " file(s) were removed by TgWitness while the backup ran and are not in it."
             if vanished else "")
          + ("\nManifest signed with key fingerprint " + summary["fingerprint"] if not unsigned else "")
          + "\nKeep this folder as private as the data directory: it holds the Telegram session and signing keys.")
    if unsigned:
        print("The manifest is not signed (" + unsigned + "). verify-backup can only check that the files match it.",
              file=sys.stderr)
    if checks["not_checked"]:
        print("Not checked:\n" + "\n".join("  " + item for item in checks["not_checked"]), file=sys.stderr)
    if checks["problems"]:
        print("The copy is written, but it is not fit for a restore:\n"
              + "\n".join("  " + item for item in checks["problems"]), file=sys.stderr)
    if incomplete:
        print("The backup is incomplete and cannot resume these exports:\n" + "\n".join("  " + item for item in incomplete)
              + "\nStop TgWitness and run the backup again for a consistent copy.", file=sys.stderr)
    if incomplete or checks["problems"]:
        return EXIT_FAILURE
    return 0


def sign_manifest(root, manifest):
    if not (root / "signing.enc").is_file():
        return "the data directory has no signing key"
    try:
        from .security import Vault
        from .verify import canonical, fingerprint
        vault = Vault(root)
        manifest["signature"] = {"algorithm": "Ed25519", "public_key": vault.public_key,
                                 "fingerprint": fingerprint(vault.public_key), "value": vault.sign(canonical(manifest))}
    except Exception as exc:
        manifest.pop("signature", None)
        return "the signing key cannot be opened: " + (str(exc) or type(exc).__name__)
    return None


def manifest_signer(manifest):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from .verify import canonical, fingerprint
    signature = manifest["signature"]
    try:
        key = fingerprint(signature["public_key"])
        if signature.get("algorithm") != "Ed25519" or signature.get("fingerprint") != key:
            return None
        Ed25519PublicKey.from_public_bytes(base64.b64decode(signature["public_key"], validate=True)).verify(
            base64.b64decode(signature["value"], validate=True),
            canonical({name: value for name, value in manifest.items() if name != "signature"}))
        return key
    except (InvalidSignature, AttributeError, KeyError, TypeError, ValueError):
        return None


def fingerprint_option(value):
    from .verify import fingerprint_argument
    return fingerprint_argument(value)


def journal_heads(root):
    heads = {}
    for name, workspace in workspaces(root, "all"):
        connection = sqlite3.connect((workspace / "journal.sqlite3").as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            row = connection.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        finally:
            connection.close()
        heads[name] = {"seq": row[0], "hash": row[1]} if row else None
    return heads


def verify_backup(args):
    folder = args.folder.resolve()
    problems = []
    listed = {}
    manifest = {}
    try:
        manifest = json.loads((folder / "backup-manifest.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
            raise ValueError
        if manifest.get("format") != "tgwitness-backup-v1":
            problems.append("Unsupported backup manifest format: " + str(manifest.get("format"))[:80])
            manifest = {}
    except (OSError, ValueError):
        problems.append("backup-manifest.json is missing or unreadable")
        manifest = {}
    signed = "signature" in manifest
    signer = manifest_signer(manifest) if signed else None
    if signed and not signer:
        problems.append("The manifest signature is invalid: the manifest was changed after the backup was made")
    if manifest and args.fingerprint:
        if not signed:
            problems.append("The manifest is not signed, so --fingerprint cannot be checked; "
                            "without --fingerprint only self-consistency is checked")
        elif signer and signer != args.fingerprint:
            problems.append("The manifest is signed by key " + signer + ", not by the --fingerprint key")
    for number, item in enumerate(manifest.get("files", []), 1):
        try:
            relative, size, digest = item["path"], item["bytes"], item["sha256"]
            if (not isinstance(relative, str) or type(size) is not int or size < 0 or not isinstance(digest, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                raise TypeError
            path = (folder / relative).resolve()
            if not path.is_relative_to(folder) or path == folder:
                problems.append("Path outside the backup: " + str(relative))
                continue
            if path in listed:
                problems.append("Listed twice in the manifest: " + relative)
                continue
            listed[path] = relative
            if not path.is_file():
                problems.append("Missing: " + relative)
            elif path.stat().st_size != size or file_sha256(path) != digest:
                problems.append("Changed: " + relative)
        except (KeyError, TypeError, OSError):
            problems.append("Unreadable manifest entry #" + str(number))
    unfit, unchecked = [], []
    if manifest:
        for path in folder.rglob("*"):
            if path.is_file() and path != folder / "backup-manifest.json" and path.resolve() not in listed:
                problems.append("Not in the manifest: " + path.relative_to(folder).as_posix())
        try:
            if journal_heads(folder) != manifest.get("journal_heads"):
                problems.append("Journal heads differ from the manifest")
        except sqlite3.Error:
            problems.append("A journal in the backup cannot be read")
        if not isinstance(manifest.get("restore_check"), dict):
            unchecked.append("This backup was made before restore checks were recorded in its manifest; "
                             "they were run on its files now")
    if not workspaces(folder, "all"):
        unfit.append("The backup holds no journal to restore")
    else:
        digests = {item["path"]: item["sha256"] for item in manifest.get("files", [])
                   if isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("sha256"), str)}
        try:
            findings = restore_findings(folder, True, digests)
            unfit += findings["problems"] + uncommitted_pages(folder)
            unchecked += findings["not_checked"]
            if signer and findings["workspaces"].get("default", {}).get("key_fingerprint") not in (None, signer):
                unfit.append("The manifest is signed by a different key than the one that signed the journal")
        except (sqlite3.Error, OSError) as exc:
            unfit.append("A journal in the backup cannot be read (" + (str(exc) or type(exc).__name__)[:120] + ")")
    result = {"folder": str(folder), "verified": not problems and not unfit, "files": len(listed),
              "problems": problems + unfit, "intact": not problems, "integrity_problems": problems,
              "restorable": not unfit, "restore_problems": unfit, "not_checked": unchecked,
              "level": "signed" if signer else "self-consistency", "fingerprint": signer,
              "key_pinned": bool(signer and signer == args.fingerprint)}
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif problems or unfit:
        print(("Copy integrity failed:\n" + "\n".join("  " + item for item in problems) if problems
               else "Copy integrity: " + str(len(listed)) + " files match the manifest.")
              + ("\nNot fit for a restore:\n" + "\n".join("  " + item for item in unfit) if unfit
                 else "\nRestore checks found no problem.")
              + ("\nNot checked:\n" + "\n".join("  " + item for item in unchecked) if unchecked else ""), file=sys.stderr)
    elif signer:
        print("Backup verified: " + str(len(listed)) + " files match the manifest.\nManifest signature valid, key fingerprint "
              + signer + (" (matches --fingerprint)." if result["key_pinned"]
                          else ". Not compared with a fingerprint kept elsewhere: add --fingerprint.") + RESTORE_OK
              + ("\nNot checked:\n" + "\n".join("  " + item for item in unchecked) if unchecked else ""))
    else:
        print("Self-consistency only: " + str(len(listed)) + " files match the local manifest.\nThe manifest is not signed, "
              "so this does not show that the manifest itself is unchanged; --fingerprint needs a signed backup." + RESTORE_OK
              + ("\nNot checked:\n" + "\n".join("  " + item for item in unchecked) if unchecked else ""))
    return 0 if not problems and not unfit else EXIT_FAILURE


def archive_command(args):
    try:
        archive = open_archive(args)
    except Failure as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    try:
        result, show = {"search": search, "context": context, "messages": messages, "stats": stats,
                        "export": export}[args.command](archive, args)
        if result is not None:
            if args.json or show is None:
                print(json.dumps(result, ensure_ascii=False, indent=1))
            else:
                show(result)
        return 0
    except Failure as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except (OSError, sqlite3.Error) as exc:
        print(type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return EXIT_FAILURE
    finally:
        archive.close()


def utf8_output():
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure") and (stream.encoding or "").lower() not in ("utf-8", "utf8"):
            stream.reconfigure(encoding="utf-8")


def renew(args):
    """Adds validation data and a new archive time stamp to a signed PDF or ASiC-E container; the time-stamp, OCSP and CRL
    requests leave from this computer."""
    from .network import NetworkConfig
    from .pades import network_fetch, renew_pdf
    from .asic import renew_container
    fetch = network_fetch(NetworkConfig(kind="direct"))
    if args.out.exists():
        raise SystemExit("The output file exists already: " + str(args.out))
    try:
        with args.file.open("rb") as source:
            header = source.read(5)
        if header == b"%PDF-":
            data, outcome = renew_pdf(args.file.read_bytes(), tsa_urls=args.tsa, fetch=fetch)
            with open(args.out, "xb") as stream:
                stream.write(data)
        else:
            outcome = renew_container(args.file, args.out, tsa_urls=args.tsa, fetch=fetch, max_gib=args.max_gib)
    except (OSError, ValueError) as exc:
        print(json.dumps({"renewed": False, "error": str(exc)}) if args.json else "RENEWAL FAILED: " + str(exc))
        return EXIT_USAGE
    outcome = {"renewed": True, "file": str(args.out), **outcome}
    if args.json:
        print(json.dumps(outcome, ensure_ascii=False, indent=1))
    else:
        print("Renewed " + outcome["format"] + ": " + str(args.out))
        print("  New time stamp: " + str(outcome["timestamp"]["time"]) + " from " + str(outcome["timestamp"]["authority"]))
        for line in outcome["limitations"]:
            print("  " + line)
    return 0


def main(argv=None):
    utf8_output()
    parser = argparse.ArgumentParser(prog="tgwitness", description="TgWitness command-line tools. Read-only except "
                                     "`index rebuild`, which rewrites only the derived search index.")
    commands = parser.add_subparsers(dest="command", required=True)
    search_index = commands.add_parser("index", help="Full-text search index: status or full rebuild")
    search_index.add_argument("action", choices=("status", "rebuild"))
    search_index.add_argument("--data-dir", type=Path, default=None,
                              help="Data directory (default TGWITNESS_DATA, data/live or this installation's data)")
    search_index.add_argument("--workspace", default="all", help="Workspace ID, default or all (default all)")
    search_index.add_argument("--json", action="store_true", help="Print one JSON document on stdout; progress stays on stderr")

    common = argparse.ArgumentParser(add_help=False)
    source = common.add_argument_group("archive")
    source.add_argument("--workspace", default="default", help="Workspace ID (default: default)")
    source.add_argument("--data-dir", type=Path, default=None,
                        help="Read a stopped workspace directly (default TGWITNESS_DATA, data/live or this installation's data)")
    source.add_argument("--url", help="Read through a running panel, e.g. https://panel.example (env TGWITNESS_URL; "
                                      "default http://127.0.0.1:8787 when a token is set)")
    source.add_argument("--token-file", help="File holding an archive connection token (or env TGWITNESS_MCP_TOKEN)")
    source.add_argument("--json", action="store_true", help="Print one JSON document on stdout")
    source.add_argument("--timeout", type=float, default=30, help="Seconds for local statistics (default 30)")
    dates = argparse.ArgumentParser(add_help=False)
    dates.add_argument("--since", help="Start date or ISO time with timezone")
    dates.add_argument("--until", help="End date or ISO time with timezone")

    def bounded(low, high):
        def parse(value):
            try:
                number = int(value)
            except ValueError:
                raise argparse.ArgumentTypeError("enter a whole number from " + str(low) + " to " + str(high))
            if not low <= number <= high:
                raise argparse.ArgumentTypeError("choose " + str(low) + " to " + str(high))
            return number
        return parse

    def identifier(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("enter a whole number")
        if not -(2**63) <= number < 2**63:
            raise argparse.ArgumentTypeError("must fit in a signed 64-bit integer")
        return number

    found = commands.add_parser("search", parents=[common, dates], help="Search saved messages; best matches first")
    found.add_argument("query", help='Words, "exact phrase", domain, @username, chat:ID, from:ID')
    found.add_argument("--chat", type=identifier, help="Chat ID")
    found.add_argument("--any", action="store_true", help="Match any word instead of all")
    found.add_argument("--exact", action="store_true", help="Exact text, newest first, without the index")
    found.add_argument("--limit", type=bounded(1, 50), default=20)
    found.add_argument("--offset", type=bounded(0, 1000), default=0, help="Next page of ranked results")
    found.add_argument("--before", type=identifier, help="Next page of --exact results (journal sequence)")
    nearby = commands.add_parser("context", parents=[common], help="Saved messages within ten IDs of one message")
    nearby.add_argument("chat_id", type=identifier)
    nearby.add_argument("message_id", type=identifier)
    nearby.add_argument("--limit", type=bounded(1, 50), default=20)
    nearby.add_argument("--before", type=identifier, help="Next page (journal sequence)")
    listed = commands.add_parser("messages", parents=[common, dates],
                                 help="Saved messages of a chat, newest first; without a chat, the chats you can read")
    listed.add_argument("chat_id", type=identifier, nargs="?")
    listed.add_argument("--message", type=identifier, help="Every saved version and deletion record of one message")
    listed.add_argument("--workspaces", action="store_true", help="List the workspaces you can read")
    listed.add_argument("--limit", type=bounded(1, 50), default=20)
    listed.add_argument("--offset", type=bounded(0, 100000), default=0, help="Next page of chats or workspaces")
    listed.add_argument("--before", type=identifier, help="Next page of messages (journal sequence)")
    counted = commands.add_parser("stats", parents=[common, dates], help="Activity by hour and weekday, edits, "
                                  "deletions, senders, domains and @handles")
    counted.add_argument("--chat", type=identifier, help="Chat ID (default: every chat in scope)")
    counted.add_argument("--sender", type=identifier, help="Sender ID")
    counted.add_argument("--top", type=bounded(1, 50), default=10, help="Senders, domains and @handles to list")
    dumped = commands.add_parser("export", parents=[common, dates], help="Saved observations as JSON Lines in journal order")
    dumped.add_argument("--chat", type=identifier, help="Chat ID (default: every chat in scope)")
    dumped.add_argument("--output", help="Write to this new file instead of stdout")
    dumped.add_argument("--resume", action="store_true",
                        help="Continue an interrupted export into --output from where it stopped")
    saved = commands.add_parser("backup", help="Copy the whole data directory while the panel keeps running")
    saved.add_argument("destination", type=Path, help="New or empty folder outside the data directory")
    saved.add_argument("--data-dir", type=Path, default=None,
                       help="Data directory (default TGWITNESS_DATA, data/live or this installation's data)")
    saved.add_argument("--json", action="store_true", help="Print one JSON document on stdout")
    checked = commands.add_parser("verify-backup", help="Check a backup folder against its manifest without changing it")
    checked.add_argument("folder", type=Path, help="Backup folder made by tgwitness backup")
    checked.add_argument("--fingerprint", type=fingerprint_option,
                         help="Collector key fingerprint retained independently; fail unless the manifest is signed by it")
    checked.add_argument("--json", action="store_true", help="Print one JSON document on stdout")
    renewed = commands.add_parser("renew", help="Prolong a signed PDF or ASiC-E container with a new archive time stamp")
    renewed.add_argument("file", type=Path, help="Signed PDF or ASiC-E container (.asice)")
    renewed.add_argument("--out", type=Path, required=True, help="New file to write; the original is not changed")
    renewed.add_argument("--tsa", action="append", required=True, help="RFC 3161 time-stamp authority URL (repeatable)")
    renewed.add_argument("--max-gib", type=float, help="Maximum uncompressed ASiC-E size in GiB (default 4)")
    renewed.add_argument("--json", action="store_true", help="Print one JSON document on stdout")
    args = parser.parse_args(argv)
    if args.command == "renew":
        return renew(args)
    if args.command == "verify-backup":
        return verify_backup(args)
    if args.command == "index":
        return index(args)
    if args.command == "backup":
        return backup(args)
    return archive_command(args)
