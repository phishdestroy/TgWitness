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

from .chain import canonical, fingerprint
AGREEMENT_FORMAT = "tgwitness-witness-agreement-v1"
AGREEMENT_LIST = "tgwitness-witness-list-v1"
AGREEMENT_FILES = {"facts.jsonl", "facts.csv", "report.html", "verify.py"}
AGREEMENT_MEANING = ("The signatures show that the key of each witness signed the list of its records and that nothing in the "
                     "report changed since. The witnesses run in one program and share its clock: agreement between them is "
                     "not a confirmation by independent parties.")


def agreement_text(text):
    """The text of a post as witnesses are compared by it: spaces and line breaks do not count."""
    return None if text is None else hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def agreement_digest(records):
    """The digest of a list of records, given as their hashes by number."""
    return hashlib.sha256("".join("%d:%s\n" % item for item in sorted(records.items())).encode("ascii")).hexdigest()


def is_agreement_package(path):
    try:
        if not str(path).lower().endswith(".zip") or not Path(path).is_file():
            return False
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
    except (OSError, ValueError, zipfile.BadZipFile):
        return False
    return "agreement.json" in names and "manifest.json" not in names


def agreement_signed(value, expected, what):
    statement = value.get("statement") if isinstance(value, dict) else None
    if (not isinstance(statement, dict) or statement.get("format") != expected
            or not isinstance(statement.get("public_key"), str) or not isinstance(value.get("signature"), str)):
        raise ValueError(what + " is not signed in a known format")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(statement["public_key"], validate=True)).verify(
        base64.b64decode(value["signature"], validate=True), canonical(statement))
    return statement


def agreement_time(value):
    found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if found.tzinfo is None:
        raise ValueError("A time in the report has no timezone")
    return found.astimezone(timezone.utc)


def agreement_fact(fact, numbers, since, until, lists):
    """One line of the report: what it says about itself has to follow from the records it names."""
    records, absent = fact["records"], fact["absent"]
    who = [one["witness"] for one in records]
    if not records or len(set(who)) != len(who) or not set(who) <= numbers or not set(absent) <= numbers - set(who):
        raise ValueError("A fact names a wrong witness")
    if fact["status"] != ("missed" if absent else "together" if len(records) > 1 else "alone"):
        raise ValueError("The status of a fact does not follow from its records")
    live = [agreement_time(one["at"]) for one in records if one["kind"] != "message.snapshot"]
    first = min(live or [agreement_time(one["at"]) for one in records])
    if agreement_time(fact["at"]) != first or fact["history"] != (not live) or first > until or not live and len(records) < 2 \
            or not any(since <= agreement_time(one["at"]) <= until for one in records):
        raise ValueError("The time of a fact does not follow from its records")
    if fact["text_sha256"] != agreement_text(fact["text"]):
        raise ValueError("The text of a fact differs from its digest")
    for one in records:
        later = None if one["kind"] == "message.snapshot" else round((agreement_time(one["at"]) - first).total_seconds(), 3)
        if one["later"] != later:
            raise ValueError("The delay of a witness does not follow from its records")
        if one["text_sha256"] not in (None, fact["text_sha256"]):
            raise ValueError("Witnesses with different texts are given as agreeing")
        if lists[one["witness"]].setdefault(one["seq"], one["hash"]) != one["hash"]:
            raise ValueError("One record number is given with two hashes")


def agreement_archive(path, statement, facts):
    """Checks the archive of one witness and finds in it the records the report names."""
    from .bundles import verify_bundle
    from .handover import verify_handover
    with open_archive(path) as archive:
        extract = "records.jsonl" in archive.namelist()
    signer = (verify_handover if extract else verify_bundle)(path)["fingerprint"]
    witness = next((one for one in statement["witnesses"] if one["fingerprint"] == signer), None)
    if witness is None:
        raise ValueError("An archive is signed by a key that is not a witness of this report")
    wanted = {one["seq"]: (fact, one) for fact in facts for one in fact["records"] if one["witness"] == witness["number"]}
    found = 0
    with open_archive(path) as archive, archive.open("records.jsonl" if extract else "events.jsonl") as stream:
        for line in bounded_lines(stream):
            event = strict_json(line)
            if event["seq"] not in wanted:
                continue
            fact, one = wanted[event["seq"]]
            if event["hash"] != one["hash"]:
                raise ValueError("Record " + str(event["seq"]) + " of a witness differs from the one the report names")
            if (event["message_id"] != fact["post"] or event["chat_id"] != statement["chat"]["id"] or event["kind"] != one["kind"]
                    or agreement_time(event["observed_at"]) != agreement_time(one["at"])):
                raise ValueError("Record " + str(event["seq"]) + " of a witness says something else than the report")
            if one["text_sha256"] is not None and "minimised" not in event \
                    and agreement_text((event["payload"] or {}).get("text") or "") != one["text_sha256"]:
                raise ValueError("Record " + str(event["seq"]) + " of a witness holds another text than the report")
            found += 1
    return {"number": witness["number"], "label": witness["label"], "found": found, "named": len(wanted)}


def verify_agreement(path, expected_fingerprint=None, archives=()):
    with open_archive(path) as archive:
        names = set(archive.namelist())
        if "agreement.json" not in names:
            raise ValueError("Not a TgWitness report on the agreement of witnesses")
        statement = agreement_signed(strict_json(read_member(archive, "agreement.json", MAX_MANIFEST_BYTES)), AGREEMENT_FORMAT,
                                     "agreement.json")
        signer = fingerprint(statement["public_key"])
        if statement.get("fingerprint") != signer:
            raise ValueError("The report names another key fingerprint than its key")
        if expected_fingerprint and signer != expected_fingerprint:
            raise ValueError("Report signer fingerprint mismatch")
        files = statement.get("files")
        if not isinstance(files, dict) or set(files) != AGREEMENT_FILES or names != AGREEMENT_FILES | {"agreement.json"}:
            raise ValueError("The report holds other files than it lists")
        for name in sorted(files):
            if member_digest(archive, name) != files[name]:
                raise ValueError("File hash mismatch: " + name)
        with archive.open("facts.jsonl") as stream:
            facts = [strict_json(line) for line in bounded_lines(stream) if line.strip()]
    witnesses, since, until = statement["witnesses"], agreement_time(statement["since"]), agreement_time(statement["until"])
    if [one["number"] for one in witnesses] != list(range(1, len(witnesses) + 1)) or len(witnesses) < 2 \
            or len({one["fingerprint"] for one in witnesses}) != len(witnesses):
        raise ValueError("The witnesses of the report are listed wrongly")
    lists, counts, previous = {one["number"]: {} for one in witnesses}, {"together": 0, "missed": 0, "alone": 0}, None
    for fact in facts:
        agreement_fact(fact, set(lists), since, until, lists)
        order = agreement_time(fact["at"]), fact["post"]
        if previous is not None and order < previous:
            raise ValueError("The facts are out of order")
        previous = order
        counts[fact["status"]] += 1
    if len(facts) != statement["facts"] or counts != statement["counts"]:
        raise ValueError("The report counts other facts than it holds")
    for one in witnesses:
        signed = agreement_signed(one["list"], AGREEMENT_LIST, "The list of a witness")
        if (fingerprint(signed["public_key"]) != one["fingerprint"] or signed["chat_id"] != statement["chat"]["id"]
                or signed["since"] != statement["since"] or signed["until"] != statement["until"]
                or signed["records"] != len(lists[one["number"]]) or signed["records_sha256"] != agreement_digest(lists[one["number"]])):
            raise ValueError("The list a witness signed differs from the report")
    checked = [agreement_archive(item, statement, facts) for item in archives]
    if len({one["number"] for one in checked}) != len(checked):
        raise ValueError("Two archives come from the same witness")
    return {"format": statement["format"], "fingerprint": signer, "signer_pinned": bool(expected_fingerprint),
            "created_at": statement["created_at"], "chat": statement["chat"], "since": statement["since"], "until": statement["until"],
            "facts": len(facts), "files": len(files), "counts": counts, "archives": checked,
            "witnesses": [{"number": one["number"], "label": one["label"], "fingerprint": one["fingerprint"],
                           "records": len(lists[one["number"]])} for one in witnesses], "meaning": AGREEMENT_MEANING}


def agreement_command(argv):
    from .console import Console, console_language
    parser = argparse.ArgumentParser(prog="verify.py witnesses REPORT.zip",
                                     description="Check a signed report on the agreement of witnesses offline.")
    parser.add_argument("package", type=Path)
    parser.add_argument("--fingerprint", type=fingerprint_argument, help="Public key fingerprint retained independently")
    parser.add_argument("--archive", type=Path, action="append", default=[],
                        help="Archive a witness exported; its records are compared with the report; repeatable")
    parser.add_argument("--json", action="store_true", help="Only a JSON answer, for scripts")
    parser.add_argument("--lang", default="auto", help="Language of the readable answer")
    args = parser.parse_args(argv)
    console = Console(sys.stdout, console_language(args.lang), sys.stdout.isatty() and not os.environ.get("NO_COLOR"))
    try:
        result = verify_agreement(args.package, args.fingerprint, args.archive)
    except Exception as exc:
        detail = "signature mismatch" if isinstance(exc, InvalidSignature) else \
            "malformed report: " + type(exc).__name__ if isinstance(exc, (KeyError, TypeError)) else failure_detail(exc)
        if args.json:
            print(json.dumps({"verified": False, "error": type(exc).__name__ + ": " + detail}, indent=2))
        else:
            console.check("bad", "Witness report", detail)
        raise SystemExit(1)
    if args.json:
        print(json.dumps({"verified": True, "result": result}, indent=2, ensure_ascii=False))
        return 0
    console.banner()
    console.signer(result["fingerprint"])
    console.check("ok" if args.fingerprint else "warn", "Signer fingerprint",
                  "matches the given fingerprint" if args.fingerprint
                  else "not pinned: compare it with the fingerprint retained independently")
    console.check("ok", "Witness report", console.t("signed; {rows} rows and {files} files match it",
                                                    rows=result["facts"], files=result["files"]))
    checked = {one["number"]: one for one in result["archives"]}
    for one in result["witnesses"]:
        console.check("ok", "Witness key", console.t("{name}: signed the list of its {n} records · {fingerprint}", name=one["label"],
                                                     n=one["records"], fingerprint=one["fingerprint"]))
        found = checked.get(one["number"])
        if found:
            console.check("ok" if found["found"] == found["named"] else "warn", "Witness archive", console.t(
                "{name}: {n} of {total} records found, unchanged", name=one["label"], n=found["found"], total=found["named"]))
        else:
            console.check("none", "Witness archive", console.t("{name}: not given; add it with --archive", name=one["label"]))
    console.check("none", "Recorded by several witnesses", console.t("{n} of {total}", n=result["counts"]["together"],
                                                                     total=result["facts"]))
    console.check("none", "Not seen by everyone", console.t("{n} of {total}", n=result["counts"]["missed"], total=result["facts"]))
    console.check("none", "What this does not show", result["meaning"])
    return 0
