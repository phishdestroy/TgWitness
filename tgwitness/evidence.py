import csv
import functools
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import uuid
import zipfile
from array import array
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from . import asic
from . import evidence_graph
from . import evidence_refs
from . import indicators
from . import pdf_report
from . import report
from . import report_history
from . import sealed_index
from . import tuning
from . import verification_kit
from . import viewer
from .store import ZERO, canonical, utcnow
from .verify import Coverage, fingerprint, verify_events, verify_checkpoint
from .verifier.journal import EventChain
from .verifier.parallel import JournalChecks, PARALLEL_EVENTS_AFTER
from .verifier.reports import ABSENCES_FORMAT, AttachmentAbsence
from .security import private_write

CHECKPOINT_LOCKS, CHECKPOINT_GUARD = {}, threading.Lock()
LIMITS = [
    "Each record is an observation by this workspace's Telegram client, signed with the collector key in the manifest.",
    "observed_at is the collector clock and source_at is the date Telegram supplied; retained checkpoints, witness "
    "records and RFC 3161 or OpenTimestamps receipts bind the journal to outside time.",
    "Content is kept from its first observation; each later edit is a new version and a deletion is a separate notice "
    "next to the saved content.",
    "Deletion notices list the deleted messages; the chat's admin log names the acting administrator where the account "
    "can read it. Deletions Telegram sends without a chat are kept as deletion.unscoped.",
    "Reactions and membership changes are recorded as Telegram shows them to this account.",
    "History snapshots record each chat as Telegram returned it at that moment, next to the live records.",
    "Verify with the collector fingerprint you retained and with checkpoints, witness records or timestamps that cover "
    "the last exported record.",
]
SET_ASIDE = re.compile(r"-?[0-9]+\.set-aside-([0-9]{8}T[0-9]{12})")
SET_ASIDE_DAYS = 7
INTEGRITY_BATCH = 2000
COMPACT_OMITTED = ("events.csv", "report.html", "report.json", "report.pdf", "media-repeats.json", "forward-sources.json",
                   "observed-sources.gexf", "viewer/")
ABSENCE_NAMES = {"excluded": "excluded on purpose", "dependency_unavailable": "a dependency was unavailable",
                 "generation_error": "generation failed"}


def verify_export_events(events, public_key, count):
    workers = min(os.cpu_count() or 1, 4)
    if count <= PARALLEL_EVENTS_AFTER or workers == 1:
        return verify_events(events, public_key)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        checks = JournalChecks(public_key, pool, workers)
        return EventChain(public_key).run(events, checks)


def producer():
    return {"software": "TgWitness", "version": __version__, "project": "PhishDestroy",
            "homepage": "https://phishdestroy.io", "source": "https://github.com/phishdestroy/TgWitness", **build()}


@functools.lru_cache(maxsize=1)
def build():
    from .provenance import SOURCE_POLICY, process_source_files, source_tree_sha256
    found = {"source_policy": SOURCE_POLICY, "source_tree_sha256": source_tree_sha256(process_source_files())}
    commit = os.environ.get("TGWITNESS_COMMIT") or checkout_commit(Path(__file__).resolve().parents[1])
    if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit.strip()):
        found["commit"] = commit.strip()
    return found


def checkout_commit(root):
    try:
        git = root / ".git"
        if git.is_file():
            git = (root / git.read_text(encoding="utf-8").split(":", 1)[1].strip()).resolve()
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head
        ref, common = head[5:], git
        if (git / "commondir").is_file():
            common = (git / (git / "commondir").read_text(encoding="utf-8").strip()).resolve()
        for base in (git, common):
            if (base / ref).is_file():
                return (base / ref).read_text(encoding="utf-8").strip()
        for line in (common / "packed-refs").read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split()[0]
    except (OSError, IndexError):
        return None
    return None


def checkpoint(store, vault):
    from . import board
    with store.snapshot() as snapshot:
        head = snapshot.head
        statement = {"format": "tgwitness-checkpoint-v1", "created_at": utcnow(),
                     "public_key": vault.public_key, "event_count": head["seq"] if head else 0,
                     "head_hash": head["hash"] if head else ZERO}
        annotations = board.head(snapshot.connection)
        if annotations["seq"]:
            statement["annotations_head"] = annotations
    drand = store.get_setting("drand_latest", None)
    if drand:
        statement["drand_anchor"] = drand
    return {"statement": statement, "signature": vault.sign(canonical(statement)),
            "fingerprint": fingerprint(vault.public_key)}


def checkpoint_lock(directory):
    with CHECKPOINT_GUARD:
        return CHECKPOINT_LOCKS.setdefault(str(Path(directory).resolve()), threading.Lock())


def note_rollback(store, vault):
    from . import rollback
    rolled_back = rollback.check(store, vault.public_key)
    known = store.get_setting("journal_rollback", None) or {}
    if rolled_back and known.get("remembered") != rolled_back["remembered"]:
        with store.transaction():
            event = store.append("journal.rolled_back", rolled_back)
            store.set_setting("journal_rollback", {**rolled_back, "detected_at": event["observed_at"]})
    return rolled_back


INTEGRITY_MEANING = ("A record in the signed journal no longer matches its hash, signature or the signed checkpoint. "
                     "The data folder was changed outside TgWitness. Keep it as it is and check it before exporting.")


def check_journal(store, vault):
    try:
        verify_journal(store, vault)
    except Exception:
        return store.get_setting("journal_integrity", None)
    return None


def verify_journal(store, vault, progress=None):
    with checkpoint_lock(store.root / "integrity"):
        try:
            result = store.verify(vault.public_key, progress)
        except Exception as exc:
            note_integrity_failure(store, type(exc).__name__)
            raise
        note_integrity_ok(store, result.get("events"), result.get("head_hash"))
        return result


def check_new_records(store, vault, limit=INTEGRITY_BATCH):
    with checkpoint_lock(store.root / "integrity"):
        known = store.get_setting("journal_integrity", None) or {}
        if known.get("state") != "ok" or type(known.get("events")) is not int or not known.get("head_hash"):
            return False
        with store.snapshot() as snapshot:
            rows = snapshot.connection.execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT ?",
                                               (known["events"], limit)).fetchall()
            if not rows:
                return False
            chain = EventChain(vault.public_key)
            chain.count, chain.previous = known["events"], known["head_hash"]
            try:
                result = chain.run(store.decode(row) for row in rows)
            except Exception as exc:
                note_integrity_failure(store, type(exc).__name__)
                return False
        store.set_setting("journal_integrity", {**known, "checked_at": utcnow(), "events": result["events"],
                                                "head_hash": result["head_hash"]})
        return len(rows) == limit


def note_integrity_ok(store, events, head_hash=None):
    known = store.get_setting("journal_integrity", None) or {}
    previous = known.get("previous_failure") if known.get("state") == "ok" else known.get("detected_at")
    at = utcnow()
    store.set_setting("journal_integrity", {"state": "ok", "checked_at": at, "full_checked_at": at, "events": events,
                                            **({"head_hash": head_hash} if head_hash else {}),
                                            **({"previous_failure": previous} if previous else {})})


def note_integrity_failure(store, error_type):
    known = store.get_setting("journal_integrity", None) or {}
    if known.get("state") == "failed":
        return known
    event = store.append("journal.verification_failed", {"error_type": error_type, "meaning": INTEGRITY_MEANING})
    record = {"state": "failed", "detected_at": event["observed_at"], "seq": event["seq"], "error_type": error_type}
    store.set_setting("journal_integrity", record)
    return record


def retain_checkpoint(store, vault):
    note_rollback(store, vault)
    directory = store.root / "checkpoints"
    directory.mkdir(exist_ok=True, mode=0o700)
    with checkpoint_lock(directory):
        value = checkpoint(store, vault)
        data = canonical(value)
        numbered = directory / ("checkpoint-" + str(value["statement"]["event_count"]).zfill(12) + ".json")
        if not numbered.exists():
            private_write(numbered, data)
        latest = directory / "latest.json"
        try:
            published = json.loads(latest.read_bytes())["statement"]["event_count"]
        except (OSError, ValueError, KeyError, TypeError):
            published = None
        if type(published) is not int or value["statement"]["event_count"] >= published:
            private_write(latest, data)
    from . import rollback
    rollback.remember(store, vault.public_key)
    return value


def safe_cell(value):
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def csv_bytes(events):
    return b"".join(csv_chunks(events))


def csv_chunks(events):
    def row(values):
        out = io.StringIO(newline="")
        csv.writer(out).writerow(values)
        return out.getvalue().encode("utf-8")
    yield b"\xef\xbb\xbf"
    yield row(["sequence", "observed_at_UTC", "source_at", "event", "chat_id",
               "message_id", "actor_id_if_visible", "content", "payload_json", "sha256"])
    for e in events:
        yield row([safe_cell(v) for v in (
            e["seq"], e["observed_at"], e["source_at"], e["kind"], e["chat_id"],
            e["message_id"], e["actor_id"], e["payload"].get("text", ""),
            canonical(e["payload"]).decode(), e["hash"])])


README = (
    "\n\nMinimum evidence conditions\n"
    "python verify.py evidence.zip --fingerprint TRUSTED_COLLECTOR_SHA256 --tsa-ca TSA-ROOT.pem --require evidence\n"
    "Required: integrity, the confirmed signer key and external time from a third party covering the last\n"
    "record: a validated RFC 3161 timestamp, a Bitcoin proof, a witness post read from t.me or an attested\n"
    "collection run. A retained checkpoint and a witness with its own key are supporting checks: the\n"
    "collector can create both alone, so neither meets the minimum by itself.\n"
    "--require evidence exits with code 2 unless the signer is pinned and external time covers the last record.\n"
    "\nAdditional verification options\n"
    "Read witness posts from Telegram: add --witness witness.zip --witness-fingerprint TRUSTED_WITNESS_SHA256\n"
    "  --channel https://t.me/s/WITNESS_CHANNEL\n"
    "Telegram dates each public post; the verifier reads those dates itself and ignores edited posts.\n"
    "Require a witnessed export boundary: add --require-witness. The witness must have retained the exact\n"
    "exported head under a key other than the collector key.\n"
    "Archives above 4 GiB uncompressed also need --max-gib with their size in GiB.\n"
    "Requires Python 3.11+ and cryptography. CSV cells are formula-escaped.\n"
    "events.jsonl is authoritative. Export is a stable journal prefix.\n"
    "coverage.json lists continuous observation periods, gaps and message IDs that were\n"
    "not observed; deletions are separate notice records. verify.py recomputes it from events.jsonl.\n"
    "Evidence records (RFC 4998), when present: anchors/*.ers for checkpoints, META-INF/evidencerecord.ers in ASiC-E.\n"
    "Produced by TgWitness (PhishDestroy, https://phishdestroy.io); the producer is part of\n"
    "the signed manifest.\n")


def html_chunks(events, coverage=None, context=None):
    return report.evidence_chunks(events, coverage, {"limits": LIMITS, "producer": producer(), **(context or {})})


COVERAGE_RANGES = 100_000


class BundleSizeLimit(ValueError):
    pass


class EmptyReport(ValueError):
    pass


def export_file(store, vault, fmt, options=None, *, include_board=True, compact=False, output_stream=None,
                max_uncompressed_bytes=None, require_records=False, container=None, through=None, chosen_at=None,
                absences=None):
    if fmt not in ("jsonl", "csv", "html", "json", "pdf", "zip"):
        raise ValueError("Unsupported export format")
    if container is not None and (fmt != "zip" or output_stream is not None):
        raise ValueError("ASiC-E containers require a ZIP export written to a file")
    if compact and fmt != "zip":
        raise ValueError("Compact packaging requires ZIP")
    if output_stream is not None and fmt != "zip":
        raise ValueError("External export streams require ZIP")
    if fmt == "pdf" and not pdf_report.available():
        raise pdf_report.MissingFont("PDF reports need fpdf2 on the server: pip install fpdf2 uharfbuzz")
    options = options or report.resolved()
    directory = store.root / "temporary-exports"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.resolve().parent != store.root.resolve():
        raise ValueError("Temporary export directory must belong to this profile")
    path = None
    if output_stream is None:
        temp = tempfile.NamedTemporaryFile(prefix="tgwitness-export-", suffix="." + fmt, dir=directory, delete=False)
        path = Path(temp.name)
        temp.close()
    try:
        sealed = store.root / "checkpoints" / ("checkpoint-" + str(through).zfill(12) + ".json") if through else None
        if sealed and not sealed.is_file():
            raise ValueError("Sealed checkpoint " + sealed.name + " is missing")
        retained = json.loads(sealed.read_bytes()) if sealed else store.retained_checkpoint()
        if sealed and retained["statement"]["event_count"] != through:
            raise ValueError("Sealed checkpoint " + sealed.name + " names another record")
        from .export_source import fixed
        with fixed(store, through=through) as snapshot:
            snapshot_at = utcnow()
            from . import board
            noted = None
            if snapshot.through is not None and retained:
                noted = (retained["statement"].get("annotations_head") or {"seq": 0})["seq"]
            board_seq = board.head(snapshot.connection)["seq"] if noted is None else noted
            board_export = board.export_state(snapshot.connection, vault, snapshot.through, noted) \
                if include_board and board_seq else None
            from .gap_analysis import settings as gap_settings
            from . import metrics
            metric_options = metrics.from_store(store)
            observed, digest = Coverage(gap_settings(store)), report.Digest(*metric_options)
            journal_bytes = hashlib.sha256()

            def measured(events):
                for event in events:
                    observed.add(event)
                    if compact:
                        digest.observe_source(event)
                    else:
                        digest.add(event)
                    journal_bytes.update(canonical(event) + b"\n")
                    yield event
            count = snapshot.head["seq"] if snapshot.head else 0
            result = verify_export_events(measured(snapshot.events()), vault.public_key, count)
            if retained:
                verify_checkpoint(retained, vault.public_key, result["events"], snapshot.hash_at)
            coverage = observed.result(COVERAGE_RANGES)
            selection = report.report_selection.Selection.model_validate(options.get("selection") or {})
            readable = not compact and fmt in ("html", "json", "pdf", "zip")
            if readable and not selection.enabled:
                digest.hash_images(store.root / "media")
            summary = digest.result()
            summary["titles"] = {**{t["chat_id"]: t["title"] for t in store.targets() if t.get("title")},
                                 **summary["titles"]}
            context = {"kind": "evidence", "options": options, "report_id": str(uuid.uuid4()), "created_at": utcnow(),
                       "producer": producer(), "limits": LIMITS, "public_key": vault.public_key,
                       "fingerprint": result["fingerprint"], "event_count": result["events"],
                       "head_hash": result["head_hash"], "events_sha256": journal_bytes.hexdigest(),
                       "journal_identity": evidence_refs.journal_identity(store),
                       "digest": summary, "anchors": [], "files": {},
                       "account": store.get_setting("account", None), "archive": fmt == "zip", "sign": vault.sign,
                       "events_again": snapshot.events, "journal_verified": True,
                       # The verify commands inside name the file as it is delivered: the ASiC-E container or the ZIP.
                       "archive_name": "tgwitness-evidence.asice" if container is not None else "tgwitness-evidence.zip"}
            if board_export:
                from . import board_report
                context["case_board"] = board_report.material(snapshot.connection, board_export["statement"], options,
                                                              snapshot.through)
            report_events = snapshot.events
            selection_matches = None
            record_role = None
            if readable and selection.enabled:
                selection_matches = report.report_selection.resolve_selection(snapshot.events(), selection)
                selected_messages = report.report_selection.selected_messages(snapshot.events(), selection_matches)

                def selected_role(event):
                    return report.report_selection.report_role(event, selection_matches, selected_messages)

                selected_digest, selected = report.Digest(*metric_options), array("q")
                for event in snapshot.events():
                    role = selected_role(event)
                    if role is not None:
                        selected.append(event["seq"])
                    if role == "target":
                        selected_digest.add(event)

                def report_events():
                    return snapshot.chosen(selected)

                if selection_matches.has_context:
                    record_role = selected_role
                    context["record_role"] = record_role
                selected_digest.hash_images(store.root / "media")
                selected_summary = selected_digest.result()
                selected_summary["titles"] = {chat: summary["titles"].get(chat, "")
                                               for chat in selected_summary["chats"]}
                context["report_digest"] = selected_summary
                context["events_again"] = report_events
                versions = snapshot.of_messages(selected_summary["changed"], report_history.VERSION_KINDS | report_history.GONE_KINDS)
                context["source_events"] = lambda: snapshot.chosen(versions)
            if readable and (selection.enabled or selection.id_gaps):
                analysis = report.report_selection.analyze(snapshot, selection, preview_limit=0, scratch_root=directory)
                context["selection"] = {key: analysis[key] for key in ("selection", "source", "counts", "id_gaps", "messages_not_found", "names")}
            if readable and (not selection.enabled or selection.secret_chats):
                from . import report_secret
                context["encrypted_chats"] = report_secret.collect(
                    snapshot.connection, snapshot.through, selection.secret_chats if selection.enabled else None, summary["titles"],
                    allowed=selection_matches if selection.enabled else None)
                context["media_root"] = str(store.root / "media")
                context["encrypted_only"] = bool(selection.enabled and selection.secret_chats and not selection.chats
                                              and not selection.messages and context["encrypted_chats"])

            if require_records and fmt in ("html", "json", "pdf"):
                count = context["selection"]["counts"]["selected_records"] if "selection" in context else result["events"]
                if not count:
                    raise EmptyReport("No records match these choices. Change the filters and build the preview again.")

            if not compact and fmt in ("html", "pdf", "zip"):
                context["graph"] = evidence_graph.build(
                    context.get("report_digest") or summary, context["journal_identity"], context["fingerprint"],
                    board_export["statement"]["state"]["items"] if board_export else (),
                    lambda value: board.event_by_hash(snapshot.connection, value, snapshot.through))

            def chunks(format):
                events = snapshot.events()
                return {"jsonl": lambda: (canonical(e) + b"\n" for e in events),
                        "csv": lambda: csv_chunks(events),
                        "html": lambda: html_chunks(report_events(), coverage, context)}[format]()

            if fmt == "json":
                path.write_bytes(report.report_json(report_events, coverage, context))
                return path
            if fmt == "pdf":
                data = report.report_data(report_events, coverage, context)
                path.write_bytes(pdf_report.report_pdf(data, context, vault, report_events()))
                return path
            if fmt != "zip":
                with path.open("wb") as out:
                    for chunk in chunks(fmt):
                        out.write(chunk)
                return path

            hashes, total, limit = {}, 0, tuning.value(store, "export_max_gib") * 1024**3
            if max_uncompressed_bytes is not None:
                if type(max_uncompressed_bytes) is not int or not 8 * 1024**2 <= max_uncompressed_bytes <= 1024 * 1024**3:
                    raise ValueError("Invalid uncompressed archive limit")
                limit = max_uncompressed_bytes
            absent = ([{"file": name, "status": "excluded", "reason": "compact_packaging"} for name in COMPACT_OMITTED]
                      if compact else [] if options.get("timeline")
                      else [{"file": "viewer/", "status": "excluded", "reason": "not_requested"}])
            unsaved = AttachmentAbsence()
            with zipfile.ZipFile(output_stream if output_stream is not None else path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                if container is not None:
                    asic.write_mimetype(archive)
                def write_member(name, values):
                    nonlocal total
                    digest = hashlib.sha256()
                    entry = zipfile.ZipInfo(name)
                    entry.compress_type = zipfile.ZIP_STORED if name.startswith("media/") or name.endswith(".zip") else zipfile.ZIP_DEFLATED
                    with archive.open(entry, "w", force_zip64=True) as outgoing:
                        for chunk in values:
                            total += len(chunk)
                            if total > limit - 4 * 1024**2:
                                raise BundleSizeLimit("Bundle exceeds the uncompressed size limit set in Parameters")
                            outgoing.write(chunk)
                            digest.update(chunk)
                    hashes[name] = digest.hexdigest()
                    return digest.hexdigest()

                for format, name in (("jsonl", "events.jsonl"), ("csv", "events.csv")):
                    if compact and format == "csv":
                        continue
                    write_member(name, chunks(format))
                write_member("coverage.json", [json.dumps(coverage, ensure_ascii=False, indent=1).encode("utf-8")])
                if board_export:
                    write_member("annotations.jsonl", (canonical(row) + b"\n" for row in board.records(snapshot.connection, noted)))
                    write_member("case-board.json", [canonical(board_export)])
                    for identifier, item in board.export_slices(snapshot.connection, board_export["statement"]["state"],
                                                                snapshot.through):
                        write_member("board/slices/" + identifier + ".json", [canonical(item)])
                if not compact:
                    if analytics := report.report_material(context).get("analytics"):
                        write_member("analytics.json", [canonical(analytics)])
                write_member("verify.py", [Path(__file__).with_name("verify.py").read_bytes()])
                verification_kit.write(write_member, options.get("language", "en"))
                if not compact:
                    analysis = context.get("report_digest") or summary
                    write_indicators(write_member, analysis.get("indicators"), context)
                    source = {"journal_head": context["head_hash"], "selection": selection.model_dump()}
                    write_member("media-repeats.json", [canonical({**analysis["repeated_media"], "source": source})])
                    write_member("forward-sources.json", [canonical({**analysis["forward_sources"], "source": source})])
                    write_member("observed-sources.gexf", [evidence_graph.gexf(context["graph"])])
                sealed_facts = {}
                for event in snapshot.events():
                    sealed_index.collect(sealed_facts, event)
                    unsaved.add(event)
                    if event["kind"] == "sealed.chat_export" and event["payload"].get("file") is not None:
                        item = event["payload"]
                        if not re.fullmatch(r"chat-export-[0-9]{3}\.zip", item["file"]) or item["file"] in hashes:
                            raise ValueError("Invalid or duplicate sealed chat export")
                        folder = store.root / "chat-exports"
                        source = folder / item["file"]
                        if source.is_symlink() or source.resolve().parent != folder.resolve():
                            raise ValueError("Invalid sealed chat export path")
                        with source.open("rb") as incoming:
                            calculated = write_member(item["file"], iter(lambda: incoming.read(1024 * 1024), b""))
                        if calculated != item["sha256"] or source.stat().st_size != item["bytes"]:
                            raise ValueError("Sealed chat export changed before packaging")
                    if event["kind"] == "sealed.account_export":
                        item = event["payload"]
                        job = item.get("job_id", "")
                        if not re.fullmatch(r"[a-f0-9]{32}", job) or item.get("file") != "account-export.zip" or item["file"] in hashes:
                            raise ValueError("Invalid or duplicate sealed account export")
                        source = store.root / "account-exports" / job / "export.zip"
                        if source.is_symlink() or source.resolve().parent != (store.root / "account-exports" / job).resolve():
                            raise ValueError("Invalid sealed account export path")
                        with source.open("rb") as incoming:
                            calculated = write_member(item["file"], iter(lambda: incoming.read(1024 * 1024), b""))
                        if calculated != item["sha256"] or source.stat().st_size != item["bytes"]:
                            raise ValueError("Sealed account export changed before packaging")
                    if event["kind"] == "media.hashed":
                        data = canonical(event["payload"]["server_hashes"])
                        name = "hashes/" + hashlib.sha256(data).hexdigest() + ".json"
                        if name not in hashes:
                            write_member(name, [data])
                    digest = event["payload"].get("media_sha256") if event["kind"] in ("media.saved", "actor.avatar_saved", "secret_chat.file", "webapp.file") else None
                    if not digest:
                        continue
                    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                        raise ValueError("Invalid attachment hash")
                    name = "media/" + digest
                    if name in hashes:
                        continue
                    source = store.root / "media" / digest
                    with source.open("rb") as incoming:
                        calculated = write_member(name, iter(lambda: incoming.read(1024 * 1024), b""))
                    if calculated != digest:
                        raise ValueError("Attachment changed: " + digest)

                anchors = store.root / "checkpoints" / "anchors"
                for proof in sorted(anchors.iterdir()) if anchors.is_dir() else []:
                    stem = proof.name.split(".", 1)[0]
                    source = store.root / "checkpoints" / (stem + ".json")
                    if proof.name.endswith(".tmp") or not (stem.startswith("checkpoint-") and stem[11:].isdigit()
                                                           and source.is_file()):
                        continue
                    if int(stem[11:]) > result["events"]:
                        continue
                    try:
                        proof_bytes = proof.read_bytes()
                    except FileNotFoundError:
                        continue
                    if "anchors/" + source.name not in hashes:
                        write_member("anchors/" + source.name, [source.read_bytes()])
                    write_member("anchors/" + proof.name, [proof_bytes])
                    if proof.suffix in (".tsr", ".ots"):
                        query = proof.with_suffix(".tsq")
                        context["anchors"].append(report.describe_anchor(
                            source.name, source.read_bytes(), proof.name, proof_bytes,
                            query.read_bytes() if proof.suffix == ".tsr" and query.is_file() else None,
                            public_key=vault.public_key, event_count=result["events"], hash_at=snapshot.hash_at))
                context["events_sha256"] = hashes["events.jsonl"]
                write_member("custody.json", [json.dumps(report.custody(context), ensure_ascii=False,
                                                         indent=1).encode("utf-8")])
                if not compact and options.get("timeline"):
                    context["viewer"] = write_viewer(write_member, "journal",
                        (report.journal_viewer_item(event, options.get("raw_records", True), record_role)
                         for event in report_events()),
                        None, (context.get("report_digest") or summary).get("indicators"), options)
                context["files"] = dict(hashes)
                if compact:
                    data = {}
                    packaging = {"mode": "compact", "full_journal": True, "preserved_media_omitted": False,
                        "meaning": "Formatted reports, CSV and viewer duplicates are omitted to reduce packaging size. "
                                   "All signed journal events, file-hash manifests and preserved media remain included. "
                                   "Collection gaps and unavailable attachments remain recorded in the journal."}
                    write_member("PACKAGING.json", [canonical(packaging)])
                    write_member("index.html", [sealed_index.page(sealed_facts, result["events"], result.get("fingerprint"),
                                                                  result.get("head_hash"), options.get("language", "en"))
                                                if sealed_facts.get("sealed.started") else compact_index(result["events"])])
                else:
                    english_original(context, write_member, hashes, "report",
                                     lambda english: pdf_report.report_pdf(
                                         report.report_data(report_events, coverage, english), english, vault,
                                         report_events()),
                                     lambda english: html_chunks(report_events(), coverage, english), absent)
                    context["files"] = dict(hashes)
                    data = report.report_data(report_events, coverage, context)
                    write_member("report.json", [report.sealed_json(data, context)])
                    write_pdf(write_member, "report.pdf", lambda: pdf_report.report_pdf(
                        data, context, vault, report_events()), absent)
                    context["files"] = dict(hashes)
                    write_member("report.html", chunks("html"))
                absence_list = {"format": ABSENCES_FORMAT, "files": sorted(absent, key=lambda entry: entry["file"]),
                                "attachments": unsaved.result()}
                listed = {**hashes, **dict.fromkeys(("README.txt", "SHA256SUMS", "manifest.json", "manifest.sig"), "")}
                readme = (("TgWitness compact evidence archive\n\n" + packaging["meaning"] + "\n\n"
                           + "Open index.html. Verify " + context["archive_name"] + " using verify.py from an independently trusted checkout.\n"
                           + "\n".join(LIMITS) + README + absence_text(absence_list)).encode() if compact else
                          report.readme(context, listed, "\n".join(LIMITS) + README.replace(
                              "python verify.py evidence.zip", "python verify.py ../" + context["archive_name"])
                              + absence_text(absence_list)))
                write_member("README.txt", [verification_kit.quickstart(options.get("language", "en")), b"\n", readme]
                             if compact else [readme])
                write_member("SHA256SUMS", [report.sha256sums(hashes)])
                manifest = {"format": "tgwitness-evidence-v1", "created_at": context["created_at"],
                            "snapshot_at": snapshot_at,
                            "public_key": vault.public_key, "fingerprint": result["fingerprint"],
                            "event_count": result["events"], "head_hash": result["head_hash"],
                            "scope": "Complete stable journal prefix from sequence 1, including operational events",
                            "producer": producer(), "limitations": LIMITS, "case": report.case_of(options),
                            "report": {} if compact else report_entry(context, options), "files": hashes,
                            "case_assessment": data.get("case_assessment", {}), "absences": absence_list}
                if absences is not None:
                    absences.update(absence_list)
                if compact:
                    manifest["packaging"] = packaging
                if snapshot.through is None:
                    manifest["boundary"] = {"event_count": result["events"], "chosen_at": snapshot_at, "basis": "snapshot"}
                elif retained and retained["statement"]["event_count"] == result["events"]:
                    manifest["boundary"] = {"event_count": result["events"],
                                            "chosen_at": chosen_at or retained["statement"]["created_at"],
                                            "basis": "sealed checkpoint"}
                if board_export:
                    manifest["annotations_head"] = board_export["statement"]["state"]["annotations_head"]
                manifest_bytes = canonical(manifest)
                if total + len(manifest_bytes) + 88 > limit:
                    raise BundleSizeLimit("Manifest pushes bundle above the verification size limit")
                archive.writestr("manifest.json", manifest_bytes)
                manifest_signature = vault.sign(manifest_bytes).encode()
                archive.writestr("manifest.sig", manifest_signature)
                if container is not None:
                    container["result"] = asic.seal(archive, {
                        **hashes, "manifest.json": hashlib.sha256(manifest_bytes).hexdigest(),
                        "manifest.sig": hashlib.sha256(manifest_signature).hexdigest()},
                        container["signer"], container.get("timestamp"))
                    if container.get("timestamp"):
                        from .evidence_record import seal_container
                        try:
                            container["evidence_record"] = seal_container(archive, {
                                **hashes, "manifest.json": hashlib.sha256(manifest_bytes).hexdigest(),
                                "manifest.sig": hashlib.sha256(manifest_signature).hexdigest()}, container["timestamp"])
                        except Exception as exc:
                            container["evidence_record"] = {"error": str(exc)[:500] or type(exc).__name__}
        return path
    except BaseException:
        if path is not None:
            path.unlink(missing_ok=True)
        raise


def compact_index(events):
    return ("<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; base-uri 'none'; form-action 'none'\">"
            "<title>Compact evidence archive</title><body><main><h1>Compact evidence archive</h1>"
            "<p>Formatted reports and duplicate views were omitted to reduce archive size. "
            "All " + str(events) + " signed journal records, preserved files and server file hashes are included.</p>"
            "<p>Collection may still be partial. Review coverage and the final journal events.</p>"
            "<ul><li><a download href=\"events.jsonl\">Signed journal (JSONL)</a></li>"
            "<li><a download href=\"coverage.json\">Collection coverage</a></li>"
            "<li><a download href=\"PACKAGING.json\">Packaging details</a></li>"
            "<li><a href=\"README.txt\">Verification instructions</a></li></ul>"
            "<p>The manifest signs the archive members. Use verification tools from an independently trusted checkout.</p>"
            "</main></body></html>").encode()


def write_indicators(write_member, found, context):
    for name, data in indicators.files(found or {"items": []}, {**context, "case": report.case_of(context["options"])}):
        write_member(name, [data])


def write_viewer(write_member, kind, items, people, found, options=None):
    writer = viewer.Writer(write_member, kind, chunk_size=(options or {}).get("part_size", viewer.CHUNK))
    for item in items:
        writer.add(item)
    return writer.descriptor(people, found)


def absence_text(absent):
    lines = ["- " + entry["file"] + ": " + ABSENCE_NAMES[entry["status"]] + " (" + entry["reason"] + ")"
             + (", " + entry["detail"] if entry.get("detail") else "") for entry in absent["files"]]
    lines += ["- " + str(entry["count"]) + " attachment(s): " + ABSENCE_NAMES[entry["status"]] + " ("
              + (entry.get("reason") or entry["record_kind"]) + ")" for entry in absent["attachments"]]
    return ("\nFiles not in this package\nThe signed manifest (absences) states why each is absent.\n"
            + "\n".join(lines) + "\n") if lines else ""


def write_pdf(write_member, name, render, absent=None):
    if not pdf_report.available():
        if absent is not None:
            absent.append({"file": name, "status": "dependency_unavailable", "reason": "pdf_renderer_unavailable",
                           "detail": "fpdf2 is not installed on the server"})
        return False
    try:
        data = render()
    except pdf_report.MissingFont as exc:
        if absent is not None:
            absent.append({"file": name, "status": "dependency_unavailable", "reason": "font_unavailable",
                           "detail": str(exc)[:300]})
        return False
    except Exception as exc:
        if absent is None:
            raise
        absent.append({"file": name, "status": "generation_error", "reason": "render_failed",
                       "detail": type(exc).__name__})
        return False
    write_member(name, [data])
    return True


def english_original(context, write_member, hashes, prefix, render_pdf, render_html, absent=None):
    if report.Words(context["options"].get("language", "en")).language == "en" \
            or not context["options"].get("english_copy", True):
        return None
    english = {**context, "options": {**context["options"], "language": "en"}, "report_file": prefix + ".en.html",
               "files": dict(hashes)}
    original = {"language": "en"}
    if write_pdf(write_member, prefix + ".en.pdf", lambda: pdf_report.laid_out_twice(lambda: render_pdf(english)), absent):
        original["pdf"] = prefix + ".en.pdf"
    english["files"] = dict(hashes)
    write_member(prefix + ".en.html", render_html(english))
    original["html"] = prefix + ".en.html"
    context["original"] = original
    return original


def report_entry(context, options, file="report.html"):
    entry = {"id": context["report_id"], "file": file, "language": options["language"], "sealed": True,
             "design": report.report_design.normalized(options.get("design")),
             "custody": "custody.json", "presentation": {k: options.get(k, v) for k, v in report.report_analytics.Presentation().model_dump().items()}}
    if context.get("selection"):
        entry["selection"] = context["selection"]["selection"]
        entry["selected_records"] = context["selection"]["counts"]["selected_records"]
        if context["selection"]["counts"].get("context_records"):
            entry["context_records"] = context["selection"]["counts"]["context_records"]
    if "report.json" in context.get("files", {}):
        entry["json"] = "report.json"
    for pdf in ("report.pdf", "chat.pdf"):
        if pdf in context.get("files", {}):
            entry["pdf"] = pdf
    if context.get("original"):
        entry["original"] = dict(context["original"])
    if context.get("parts"):
        entry["parts"] = [{k: part[k] for k in ("file", "from", "to", "count")} for part in context["parts"]]
    return entry


def encrypt_export(path, fmt, password, inner_name=None, mode="zip"):
    inner_name = inner_name or ("tgwitness-report." if fmt in ("json", "pdf") else "tgwitness-evidence.") + fmt
    if mode == "tgwpw":
        from .verifier.password import encrypt_password_file

        try:
            return encrypt_password_file(path, path.with_name(path.name + ".tgwpw"), password, inner_name)
        finally:
            path.unlink(missing_ok=True)
    if mode != "zip":
        raise ValueError("Unknown password-encryption format")
    import pyzipper
    out = path.with_name(path.name + ".zip")
    created = False
    try:
        with out.open("xb") as target:
            created = True
            with pyzipper.AESZipFile(target, "w", compression=pyzipper.ZIP_STORED if fmt == "zip" else pyzipper.ZIP_DEFLATED,
                                     encryption=pyzipper.WZ_AES) as archive:
                archive.setpassword(password.encode("utf-8"))
                archive.setencryption(pyzipper.WZ_AES, nbits=256)
                archive.write(path, inner_name)
        return out
    except BaseException:
        if created:
            out.unlink(missing_ok=True)
        raise
    finally:
        path.unlink(missing_ok=True)


def set_aside_at(name):
    found = SET_ASIDE.fullmatch(name)
    try:
        return datetime.strptime(found.group(1), "%Y%m%dT%H%M%S%f").replace(tzinfo=timezone.utc) if found else None
    except ValueError:
        return None


def cleanup_set_aside(root):
    directory = root / "partial-exports"
    if directory.is_symlink() or not directory.is_dir() or directory.resolve().parent != root.resolve():
        return
    cutoff = datetime.now(timezone.utc) - timedelta(days=SET_ASIDE_DAYS)
    for item in directory.iterdir():
        moved = set_aside_at(item.name)
        if (moved is not None and moved < cutoff and not item.is_symlink() and item.is_dir()
                and not getattr(item.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            shutil.rmtree(item, ignore_errors=True)


def cleanup_exports(root):
    cleanup_set_aside(root)
    directory = root / "temporary-exports"
    if directory.is_symlink() or not directory.is_dir() or directory.resolve().parent != root.resolve():
        return
    for item in directory.iterdir():
        if not item.name.startswith(("tgwitness-export-", "tgwitness-handover-")):
            continue
        if item.is_file() and not item.is_symlink() and item.suffix in (".zip", ".jsonl", ".csv", ".html", ".json", ".pdf", ".tgwpw"):
            item.unlink()
        elif (re.fullmatch(r"tgwitness-export-chat-[A-Za-z0-9_-]{24}-media", item.name) and not item.is_symlink()
              and item.is_dir() and not getattr(item.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            shutil.rmtree(item, ignore_errors=True)
