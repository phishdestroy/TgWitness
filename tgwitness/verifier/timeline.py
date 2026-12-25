from .common import (
    Ed25519PublicKey,
    InvalidSignature,
    MAX_MANIFEST_BYTES,
    Path,
    argparse,
    base64,
    bounded_lines,
    datetime,
    failure_detail,
    fingerprint_argument,
    hashlib,
    json,
    member_digest,
    open_archive,
    os,
    read_member,
    strict_json,
    sys,
    timezone,
    zipfile,
)

from .chain import canonical, fingerprint, is_format
from .refs import parse_ref
from .timestamps import TSA_CHECKED, timestamp_reply_summary, tsa_paths, tsa_roots, tsa_signature_check
TIMELINE_FORMATS = ("tgwitness-timeline-v1", "tgwitness-timeline-v2")
TIMELINE_FIELDS = ("datetime", "timestamp_desc", "message", "time_type", "event_type", "data_type", "source_reference",
                   "evidence_reference", "provenance", "limitations", "tgwitness_seq", "chat_id", "message_id",
                   "record_hash")
TIMELINE_ADDED = ("time_basis", "scope")
TIMELINE_BASES = ("registered", "verified")
TIMELINE_SCOPES = ("case_board", "linked_chat", "chosen_chat", "journal")
TIMELINE_MEANING = ("The signature shows that the workspace key signed this timeline and that no row, file or manifest "
                    "field changed since. A registered time shows what was recorded, not that the clock was right; "
                    "only a row marked independently verified rests on an authority token, checked here against its "
                    "signed checkpoint.")
TIMELINE_EARLIER = ("This package was written before registered and independently verified times were told apart: its "
                    "independent time stamps are times as recorded in the journal, and the package holds no token.")


def timeline_time(value):
    found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if found.tzinfo is None:
        raise ValueError("A timeline time has no timezone")
    return found.astimezone(timezone.utc)


def is_timeline_package(path):
    try:
        if not str(path).lower().endswith(".zip") or not Path(path).is_file():
            return False
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
    except (OSError, ValueError, zipfile.BadZipFile):
        return False
    return "timeline-manifest.json" in names and "manifest.json" not in names


def timeline_stamp(entry, members, public_key, roots):
    data, reply = members.get(entry.get("checkpoint")), members.get(entry.get("token"))
    query = members.get(entry["query"]) if entry.get("query") else None
    if data is None or reply is None or (entry.get("query") and query is None):
        raise ValueError("A time stamp token or its checkpoint is missing from the timeline package")
    checkpoint = strict_json(data)
    statement = checkpoint.get("statement") if isinstance(checkpoint, dict) else None
    if (not isinstance(statement, dict) or not is_format(statement.get("format"), "checkpoint-v1")
            or statement.get("public_key") != public_key or not isinstance(checkpoint.get("signature"), str)):
        raise ValueError("The checkpoint of a time stamp is not signed by the timeline key")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
        base64.b64decode(checkpoint["signature"], validate=True), canonical(statement))
    if statement.get("event_count") != entry.get("event_count") or statement.get("head_hash") != entry.get("head_hash"):
        raise ValueError("A time stamp names another checkpoint than the one in the package")
    summary = timestamp_reply_summary(reply, hashlib.sha256(data).digest(), query, data)
    if timeline_time(summary["time"]) != timeline_time(entry.get("time")):
        raise ValueError("A time stamp token states another time than its row")
    authority, _ = tsa_signature_check(reply, roots) if roots else ("not checked (use --tsa-ca)", None)
    return {"service": entry.get("service"), "time": summary["time"], "event_count": statement["event_count"],
            "head_hash": statement["head_hash"], "record_seq": entry.get("record_seq"),
            "imprint": "covers the signed checkpoint", "authority_signature": authority}


def verify_timeline_package(path, expected_fingerprint=None, tsa_ca=None):
    roots = tsa_roots(tsa_ca) if tsa_paths(tsa_ca) else None
    with open_archive(path) as archive:
        names = set(archive.namelist())
        if "timeline-manifest.json" not in names:
            raise ValueError("Not a TgWitness timeline package")
        manifest = strict_json(read_member(archive, "timeline-manifest.json", MAX_MANIFEST_BYTES))
        statement = manifest.get("statement") if isinstance(manifest, dict) else None
        if (not isinstance(statement, dict) or statement.get("format") not in TIMELINE_FORMATS
                or not isinstance(statement.get("public_key"), str) or not isinstance(manifest.get("signature"), str)):
            raise ValueError("timeline-manifest.json is not a signed TgWitness timeline manifest")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(statement["public_key"], validate=True)).verify(
            base64.b64decode(manifest["signature"], validate=True), canonical(statement))
        signer = fingerprint(statement["public_key"])
        if statement.get("fingerprint") != signer:
            raise ValueError("The timeline manifest names another key fingerprint than its key")
        if expected_fingerprint and signer != expected_fingerprint:
            raise ValueError("Timeline signer fingerprint mismatch")
        files = statement.get("files")
        if not isinstance(files, dict) or not {"timeline.jsonl", "timeline.csv"} <= set(files):
            raise ValueError("The timeline manifest lists no timeline files")
        if names != set(files) | {"timeline-manifest.json"}:
            raise ValueError("The timeline package holds other files than its manifest lists")
        for name in sorted(files):
            if member_digest(archive, name) != files[name]:
                raise ValueError("File hash mismatch: " + name)
        with archive.open("timeline.jsonl") as stream:
            rows = [strict_json(line) for line in bounded_lines(stream) if line.strip()]
        members = {name: read_member(archive, name) for name in files if name.startswith("anchors/")}
    added = statement["format"] == "tgwitness-timeline-v2"
    fields = TIMELINE_FIELDS + (TIMELINE_ADDED if added else ())
    if len(rows) != statement.get("rows"):
        raise ValueError("The timeline holds another number of rows than its manifest states")
    scope = statement.get("scope") if isinstance(statement.get("scope"), dict) else {}
    since = timeline_time(scope["since"]) if scope.get("since") else None
    until = timeline_time(scope["until"]) if scope.get("until") else None
    types = statement.get("time_types") if isinstance(statement.get("time_types"), dict) else {}
    entries = (statement.get("independent") or []) if added else []
    tokens = {(entry.get("record_hash"), entry.get("time")): entry for entry in entries if isinstance(entry, dict)}
    counts, stamps, previous = {"time_types": {}, "time_bases": {}, "scopes": {}}, [], None
    for row in rows:
        if not isinstance(row, dict) or tuple(row) != fields:
            raise ValueError("A timeline row has other fields than its format names")
        if row["time_type"] not in types or row["timestamp_desc"] != types[row["time_type"]].get("label"):
            raise ValueError("A timeline row has a kind of time its manifest does not name")
        when = timeline_time(row["datetime"])
        order = (row["datetime"] or "", row["tgwitness_seq"] or 0, row["time_type"])
        if previous is not None and order < previous:
            raise ValueError("The timeline rows are out of order")
        previous = order
        if isinstance(row["evidence_reference"], str) and row["evidence_reference"].startswith("tgwitness-ref:"):
            ref = parse_ref(row["evidence_reference"])
            if ref["seq"] != row["tgwitness_seq"] or ref["hash"] != row["record_hash"] or ref["signer"] != signer:
                raise ValueError("A timeline row's evidence reference names another record or signer")
        counts["time_types"][row["time_type"]] = counts["time_types"].get(row["time_type"], 0) + 1
        if not added:
            continue
        if row["time_basis"] not in TIMELINE_BASES or row["scope"] not in TIMELINE_SCOPES:
            raise ValueError("A timeline row has an unknown time basis or scope")
        if since and when < since or until and when > until:
            raise ValueError("A timeline row lies outside the time window its manifest states")
        if row["time_basis"] == "verified":
            if row["time_type"] != "independent":
                raise ValueError("Only an independent time stamp can be independently verified")
            entry = tokens.get((row["record_hash"], row["datetime"]))
            if entry is None:
                raise ValueError("An independently verified row has no time stamp token in the package")
            stamps.append(timeline_stamp(entry, members, statement["public_key"], roots))
        counts["time_bases"][row["time_basis"]] = counts["time_bases"].get(row["time_basis"], 0) + 1
        counts["scopes"][row["scope"]] = counts["scopes"].get(row["scope"], 0) + 1
    if len(stamps) != len(entries):
        raise ValueError("The timeline manifest lists a time stamp no row uses")
    return {"format": statement["format"], "fingerprint": signer, "signer_pinned": bool(expected_fingerprint),
            "created_at": statement.get("created_at"), "workspace": statement.get("workspace"), "rows": len(rows),
            "files": len(files), "window": {"since": scope.get("since"), "until": scope.get("until")},
            "case_scope": scope.get("case_scope"), "counts": counts, "independent": stamps,
            "meaning": TIMELINE_MEANING if added else TIMELINE_EARLIER}


def timeline_command(argv):
    from .console import Console, console_language
    parser = argparse.ArgumentParser(prog="verify.py timeline PACKAGE.zip",
                                     description="Check a signed TgWitness investigation timeline offline.")
    parser.add_argument("package", type=Path)
    parser.add_argument("--fingerprint", type=fingerprint_argument, help="Public key fingerprint retained independently")
    parser.add_argument("--tsa-ca", type=Path, action="append",
                        help="Trusted RFC 3161 root certificate (PEM or DER) to check time stamp signatures; repeatable")
    parser.add_argument("--json", action="store_true", help="Only a JSON answer, for scripts")
    parser.add_argument("--lang", default="auto", help="Language of the readable answer")
    args = parser.parse_args(argv)
    console = Console(sys.stdout, console_language(args.lang), sys.stdout.isatty() and not os.environ.get("NO_COLOR"))
    try:
        result = verify_timeline_package(args.package, args.fingerprint, args.tsa_ca)
    except Exception as exc:
        detail = "signature mismatch" if isinstance(exc, InvalidSignature) else failure_detail(exc)
        if args.json:
            print(json.dumps({"verified": False, "error": type(exc).__name__ + ": " + detail}, indent=2))
        else:
            console.check("bad", "Timeline package", detail)
        raise SystemExit(1)
    if args.json:
        print(json.dumps({"verified": True, "result": result}, indent=2, ensure_ascii=False))
        return 0
    console.banner()
    console.signer(result["fingerprint"])
    console.check("ok" if args.fingerprint else "warn", "Signer fingerprint",
                  "matches the given fingerprint" if args.fingerprint
                  else "not pinned: compare it with the fingerprint retained independently")
    console.check("ok", "Timeline manifest", console.t("signed; {rows} rows and {files} files match it",
                                                       rows=result["rows"], files=result["files"]))
    bases = result["counts"]["time_bases"]
    if result["format"] == "tgwitness-timeline-v2":
        console.check("none", "Registered times", console.t("{n} rows", n=bases.get("registered", 0)))
        console.check("none", "Independently verified times", console.t("{n} rows", n=bases.get("verified", 0)))
    for stamp in result["independent"]:
        console.check("ok" if stamp["authority_signature"] == TSA_CHECKED else "warn", "Independent time stamp",
                      console.t("{time} by {service}: the token covers the signed checkpoint of {count} records; "
                                "authority signature {authority}", time=stamp["time"], service=stamp["service"],
                                count=stamp["event_count"], authority=stamp["authority_signature"]))
    console.check("none", "What this does not show", result["meaning"])
    return 0


def offline_command(argv):
    from .agreement import is_agreement_package
    if argv[0] == "analysis":
        from .analysis import analysis_command
        return analysis_command(argv[1:])
    if argv[0] == "timeline":
        return timeline_command(argv[1:])
    if argv[0] == "witnesses":
        from .agreement import agreement_command
        return agreement_command(argv[1:])
    if is_agreement_package(argv[0]):
        from .agreement import agreement_command
        return agreement_command(argv)
    if is_timeline_package(argv[0]):
        return timeline_command(argv)
    return None
