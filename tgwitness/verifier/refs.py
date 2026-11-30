from .common import (
    json,
    open_archive,
    re,
)
EVIDENCE_REF = "tgwitness-evidence-ref-v1"
REF_PREFIX = "tgwitness-ref:1"
REF_HEX = re.compile(r"[a-f0-9]{64}")
REF_FIELDS = ("journal", "seq", "hash", "signer")


def evidence_ref(journal, signer, event):
    """A portable reference to one journal record: the journal (hash of its first record), the record's sequence and
    hash, the fingerprint of the key that signed it and, for a message record, the chat and message it is a version
    of. It holds no message text, access token or session data."""
    found = {"format": EVIDENCE_REF, "journal": journal, "seq": event["seq"], "hash": event["hash"], "signer": signer}
    if event.get("chat_id") is not None and event.get("message_id") is not None \
            and str(event.get("kind", "")).startswith("message."):
        found["message"] = {"chat_id": event["chat_id"], "message_id": event["message_id"], "revision": event["hash"]}
    return found


def ref_text(ref):
    text = REF_PREFIX + "".join(";" + key + "=" + str(ref[key]) for key in REF_FIELDS)
    if ref.get("message"):
        text += ";message=" + str(ref["message"]["chat_id"]) + "/" + str(ref["message"]["message_id"])
    return text


def parse_ref(value):
    """A reference from its text or JSON form; anything else is refused."""
    if isinstance(value, str) and value.strip().startswith("{"):
        value = json.loads(value)
    if isinstance(value, dict):
        if value.get("format") != EVIDENCE_REF:
            raise ValueError("Not a TgWitness evidence reference")
        found = {key: value.get(key) for key in REF_FIELDS}
        message = value.get("message")
    else:
        parts = str(value or "").strip().split(";")
        if parts[0] != REF_PREFIX:
            raise ValueError("Not a TgWitness evidence reference")
        pairs = dict(part.split("=", 1) for part in parts[1:] if "=" in part)
        found = {key: pairs.get(key) for key in REF_FIELDS}
        message = None
        if pairs.get("message"):
            chat, _, number = pairs["message"].partition("/")
            message = {"chat_id": int(chat), "message_id": int(number), "revision": found["hash"]}
    try:
        found["seq"] = int(found["seq"])
    except (TypeError, ValueError):
        raise ValueError("The reference names no record number") from None
    if found["seq"] < 1 or not all(isinstance(found[key], str) and REF_HEX.fullmatch(found[key])
                                   for key in ("journal", "hash", "signer")):
        raise ValueError("The reference is incomplete or malformed")
    result = {"format": EVIDENCE_REF, **found}
    if message:
        result["message"] = {"chat_id": int(message["chat_id"]), "message_id": int(message["message_id"]),
                             "revision": found["hash"]}
    return result


def resolve_ref_in_archive(path, value, expected_fingerprint=None):
    """Finds a referenced record in a verified evidence archive: the archive is checked in full first, then the record
    must have the referenced number and hash and the archive the referenced signer; the journal is confirmed when the
    archive holds its first record."""
    from .bundles import verify_bundle
    ref = parse_ref(value)
    checked = verify_bundle(path, expected_fingerprint)
    if checked["fingerprint"] != ref["signer"]:
        return {"resolved": False, "reason": "signed_by_another_key", "ref": ref, "archive_fingerprint": checked["fingerprint"]}
    journal, record = None, None
    with open_archive(path) as archive:
        with archive.open("events.jsonl") as stream:
            for line in stream:
                if not line.strip():
                    continue
                event = json.loads(line)
                if event["seq"] == 1:
                    journal = event["hash"]
                if event["seq"] == ref["seq"]:
                    record = event
                    break
    if record is None:
        return {"resolved": False, "reason": "record_not_in_archive", "ref": ref}
    if record["hash"] != ref["hash"]:
        return {"resolved": False, "reason": "hash_differs", "ref": ref, "found_hash": record["hash"]}
    if journal is not None and journal != ref["journal"]:
        return {"resolved": False, "reason": "other_journal", "ref": ref}
    message = ref.get("message")
    if message and (record.get("chat_id"), record.get("message_id")) != (message["chat_id"], message["message_id"]):
        return {"resolved": False, "reason": "message_differs", "ref": ref}
    return {"resolved": True, "ref": ref, "journal_confirmed": journal is not None,
            "record": {key: record.get(key) for key in ("seq", "hash", "kind", "observed_at", "source_at", "chat_id",
                                                        "message_id", "actor_id")},
            "signature": "verified with the archive", "archive_events": checked["events"]}


def ref_command(argv):
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(prog="verify.py resolve REFERENCE ARCHIVE",
                                     description="Find a TgWitness evidence reference in a verified evidence archive.")
    parser.add_argument("reference")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--fingerprint")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = resolve_ref_in_archive(args.archive, args.reference, args.fingerprint)
    except Exception as exc:
        result = {"resolved": False, "reason": "error", "error": str(exc) or type(exc).__name__}
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif result["resolved"]:
        record = result["record"]
        print("REFERENCE RESOLVED: record #" + str(record["seq"]) + " · " + str(record["kind"]) + " · observed "
              + str(record["observed_at"]) + "; hash and signature verified with the archive"
              + ("" if result["journal_confirmed"] else "; the archive does not hold record 1, so the journal is not confirmed"))
    else:
        print("REFERENCE NOT RESOLVED: " + str(result.get("reason")) + (" · " + result["error"] if result.get("error") else ""))
    if not result["resolved"]:
        raise SystemExit(1)
    return 0
