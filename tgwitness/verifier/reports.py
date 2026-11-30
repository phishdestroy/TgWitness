from .common import (
    fingerprint_argument,
    Ed25519PublicKey,
    MAX_JSON_BYTES,
    MAX_MANIFEST_BYTES,
    Path,
    SEAL_CLOSE,
    SEAL_OPEN,
    SEAL_WINDOW,
    VerifierTooOld,
    authenticate_statement,
    base64,
    bounded_lines,
    ec,
    hashes,
    hashlib,
    json,
    member_digest,
    open_archive,
    read_json_file,
    read_manifest,
    read_member,
    strict_json,
    x509,
)
def read_sealed(stream):
    digest, window, start = hashlib.sha256(), b"", None
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        start = chunk[:16] if start is None else start
        window += chunk
        if len(window) > 2 * SEAL_WINDOW:
            digest.update(window[:-SEAL_WINDOW])
            window = window[-SEAL_WINDOW:]
    at = window.rfind(SEAL_OPEN)
    if at < 0:
        return None
    if not start.lower().startswith(b"<!doctype html"):
        raise ValueError("This seal belongs to an HTML report, but the file is not one")
    digest.update(window[:at])
    block = window[at + len(SEAL_OPEN):]
    if not block.endswith(SEAL_CLOSE):
        raise ValueError("The report seal is not at the end of the file")
    raw = block[:-len(SEAL_CLOSE)]
    if b"<" in raw:
        raise ValueError("The report seal contains markup")
    return digest.hexdigest(), strict_json(raw)


def check_seal(sealed, public_key=None, expected_fingerprint=None):
    from .chain import canonical, fingerprint, is_format
    content, seal = sealed
    statement = authenticate_statement(seal)
    if not is_format(statement.get("format"), "report-seal-v1"):
        raise VerifierTooOld("Unsupported report seal")
    key = statement["public_key"]
    if public_key is not None and key != public_key:
        raise ValueError("The report was sealed with a different key than the archive")
    fp = fingerprint(key)
    if expected_fingerprint and fp != expected_fingerprint:
        raise ValueError("Public key differs from the independently trusted fingerprint")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True)).verify(
        base64.b64decode(seal["signature"], validate=True), canonical(statement))
    if statement.get("content_sha256") != content:
        raise ValueError("The report was changed after it was sealed")
    return {"report_id": statement.get("report_id"), "created_at": statement.get("created_at"),
            "language": statement.get("language"), "case": statement.get("case") or {},
            "subject": statement.get("subject") or {}, "producer": statement.get("producer"), "fingerprint": fp}


def archive_seal(archive, name, public_key):
    with archive.open(name) as stream:
        sealed = read_sealed(stream)
    return check_seal(sealed, public_key) if sealed else None


REPORT_JSON = "report-json-v1"
PDF_SEAL = "2.25.240684792623320047764573196045913242332"
SIGNING_TIME = "1.2.840.113549.1.9.5"
PDF_SIGNATURE_TIMESTAMP = "1.2.840.113549.1.9.16.2.14"
PDF_DATA, PDF_SHA256, PDF_ECDSA_SHA256 = "1.2.840.113549.1.7.1", "2.16.840.1.101.3.4.2.1", "1.2.840.10045.4.3.2"


def read_pdf_seal(data):
    from .evidence_records import ers_reply
    from .timestamps import MESSAGE_DIGEST, SIGNED_DATA, children, der, hashed, oid, stamp_time
    from .timestamps import timestamp_token, tsa_signature_check, tst_info
    from .pdf import PDF_BYTE_RANGE, pdf_later_revisions
    first = PDF_BYTE_RANGE.search(data)
    if not first:
        raise ValueError("Not a PDF signed by TgWitness: no signature found")
    a, b, c, d = map(int, first.groups())
    if a != 0 or not 0 < b < c or c + d > len(data) or data[b:b + 1] != b"<" or data[c - 1:c] != b">":
        raise ValueError("The PDF signature does not cover the whole file")
    if len(PDF_BYTE_RANGE.findall(data, 0, c + d)) != 1:
        raise ValueError("Not a PDF signed by TgWitness: exactly one signature is expected")
    later = pdf_later_revisions(data, c + d) if c + d < len(data) else None
    raw = bytes.fromhex(data[b + 1:c - 1].decode("ascii"))
    content = hashlib.sha256(data[:b] + data[c:c + d]).digest()
    tag, start, end = der(raw, 0)
    if tag != 0x30 or any(raw[end:]):
        raise ValueError("The PDF signature carries data after its CMS structure")
    info = children(raw, start, end)
    if len(info) != 2 or info[0][0] != 0x06 or oid(raw, info[0][2], info[0][3]) != SIGNED_DATA or info[1][0] != 0xA0:
        raise ValueError("The PDF signature is not CMS signed data")
    tag, start, end = der(raw, info[1][2])
    signed = children(raw, start, end) if tag == 0x30 and end == info[1][3] else []
    if [item[0] for item in signed] != [0x02, 0x31, 0x30, 0xA0, 0x31] or raw[signed[0][2]:signed[0][3]] != b"\x01":
        raise ValueError("The PDF signature carries CMS fields TgWitness does not write")
    certificates, signers = children(raw, signed[3][2], signed[3][3]), children(raw, signed[4][2], signed[4][3])
    if len(certificates) != 1 or len(signers) != 1:
        raise ValueError("The PDF signature must carry exactly one certificate and one signer")
    encapsulated = children(raw, signed[2][2], signed[2][3])
    if len(encapsulated) != 1 or encapsulated[0][0] != 0x06 or oid(raw, *encapsulated[0][2:]) != PDF_DATA:
        raise ValueError("The PDF signature is not detached")
    der_certificate = raw[certificates[0][1]:certificates[0][3]]
    certificate = x509.load_der_x509_certificate(der_certificate)
    parts = children(raw, signers[0][2], signers[0][3])
    if [item[0] for item in parts] not in ([0x02, 0x30, 0x30, 0xA0, 0x30, 0x04], [0x02, 0x30, 0x30, 0xA0, 0x30, 0x04, 0xA1]) \
            or raw[parts[0][2]:parts[0][3]] != b"\x01":
        raise ValueError("The PDF signer carries fields TgWitness does not write")
    attributes, signature = parts[3], parts[5]
    unsigned = parts[6] if len(parts) == 7 else None

    def algorithm(item, expected):
        found = children(raw, item[2], item[3]) if item[0] == 0x30 else []
        if not found or found[0][0] != 0x06 or oid(raw, *found[0][2:]) != expected or len(found) > 2 \
                or len(found) == 2 and raw[found[1][1]:found[1][3]] != b"\x05\x00":
            raise ValueError("The PDF signature names an algorithm TgWitness does not use")
    digests = children(raw, signed[1][2], signed[1][3])
    if len(digests) != 1:
        raise ValueError("The PDF signature names an algorithm TgWitness does not use")
    algorithm(digests[0], PDF_SHA256)
    algorithm(parts[2], PDF_SHA256)
    algorithm(parts[4], PDF_ECDSA_SHA256)
    sid = children(raw, parts[1][2], parts[1][3])
    if len(sid) != 2 or raw[sid[0][1]:sid[0][3]] != certificate.issuer.public_bytes() or sid[1][0] != 0x02 \
            or int.from_bytes(raw[sid[1][2]:sid[1][3]], "big", signed=True) != certificate.serial_number:
        raise ValueError("The PDF signer does not name the certificate in the signature")

    def values(item):
        found = {}
        for kind_tag, _, s, e in children(raw, item[2], item[3]):
            kind = children(raw, s, e) if kind_tag == 0x30 else []
            if len(kind) != 2 or kind[0][0] != 0x06 or kind[1][0] != 0x31:
                raise ValueError("Malformed PDF signature attribute")
            name, value = oid(raw, kind[0][2], kind[0][3]), children(raw, kind[1][2], kind[1][3])
            if name in found or len(value) != 1:
                raise ValueError("A PDF signature attribute is repeated or holds more than one value")
            found[name] = value[0]
        return found
    signed_attributes = values(attributes)
    digest = signed_attributes.get(MESSAGE_DIGEST)
    if digest is None or raw[digest[2]:digest[3]] != content:
        raise ValueError("The PDF was changed after it was signed")
    certificate.public_key().verify(raw[signature[2]:signature[3]], b"\x31" + raw[attributes[1] + 1:attributes[3]],
                                    ec.ECDSA(hashes.SHA256()))
    extra = values(unsigned) if unsigned else {}
    seal = extra.get(PDF_SEAL)
    if seal is None or seal[0] != 0x0C:
        raise ValueError("The PDF signature carries no TgWitness seal")
    if set(extra) - {PDF_SEAL, PDF_SIGNATURE_TIMESTAMP}:
        raise ValueError("The PDF signature carries unsigned attributes TgWitness does not write")
    stamped = None
    if PDF_SIGNATURE_TIMESTAMP in extra:
        token = extra[PDF_SIGNATURE_TIMESTAMP]
        reply = ers_reply(raw[token[1]:token[3]])
        try:
            found = tst_info(timestamp_token(reply)["tst"])
            if found["hash"] != hashed(found["algorithm"], raw[signature[2]:signature[3]]):
                raise ValueError("it covers other data than this signature")
            tsa_signature_check(reply, ())
        except (ValueError, TypeError, IndexError, KeyError) as exc:
            raise ValueError("The time stamp on the PDF signature is invalid: " + str(exc)) from None
        stamped = stamp_time(found["time"])
    seal = strict_json(raw[seal[2]:seal[3]].decode("utf-8"))
    certificate_sha256 = hashlib.sha256(der_certificate).hexdigest()
    if seal["statement"].get("document_certificate_sha256") != certificate_sha256 \
            or seal["statement"].get("content") != "pdf-byte-range":
        raise ValueError("The seal does not vouch for the certificate that signed this PDF")
    when = signed_attributes.get(SIGNING_TIME)
    names = certificate.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    return content.hex(), seal, {"certificate": names[0].value if names else certificate.subject.rfc4514_string(),
                                 "certificate_subject": certificate.subject.rfc4514_string(),
                                 "certificate_sha256": certificate_sha256,
                                 "signing_time": raw[when[2]:when[3]].decode("ascii") if when else None,
                                 **({"signature_timestamp": stamped} if stamped else {}),
                                 **({"later_revisions": later} if later else {})}


def read_json_seal(data):
    from .chain import canonical, is_format
    if not isinstance(data, dict) or set(data) != {"format", "report", "seal"} \
            or not is_format(data.get("format"), REPORT_JSON):
        raise ValueError("Not a TgWitness JSON report")
    return hashlib.sha256(canonical(data["report"])).hexdigest(), data["seal"]


def report_companions(archive, manifest, public, describes):
    files, report = manifest["files"], manifest.get("report") or {}
    checked = {"json": None, "parts": 0, "pdf": None}
    if "report.json" in files:
        seal = check_seal(read_json_seal(strict_json(read_member(archive, "report.json", MAX_JSON_BYTES))), public)
        if not describes(seal["subject"]):
            raise ValueError("report.json describes a different export")
        checked["json"] = seal
    for name in ("report.pdf", "chat.pdf"):
        if name in files:
            content, seal, signature = read_pdf_seal(read_member(archive, name, MAX_JSON_BYTES))
            seal = check_seal((content, seal), public)
            if not describes(seal["subject"]):
                raise ValueError(name + " describes a different export")
            checked["pdf"] = {**seal, "file": name, "pdf_signature": signature}
    parts = report.get("parts") or []
    for number, part in enumerate(parts, 1):
        name = part.get("file") if isinstance(part, dict) else None
        if name not in files:
            raise ValueError("A report part named in the manifest is missing: " + str(name))
        seal = archive_seal(archive, name, public)
        subject = (seal or {}).get("subject") or {}
        if not seal or not describes(subject) or subject.get("part") != number or subject.get("parts") != len(parts):
            raise ValueError("Report part " + name + " does not belong to this export")
        checked["parts"] += 1
    return checked


def check_sums(archive, manifest):
    if "SHA256SUMS" not in manifest["files"]:
        return None
    listed = {}
    for line in read_member(archive, "SHA256SUMS", MAX_MANIFEST_BYTES).decode("utf-8").splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    if listed != {name: digest for name, digest in manifest["files"].items() if name != "SHA256SUMS"}:
        raise ValueError("SHA256SUMS disagrees with the signed manifest")
    return len(listed)


ABSENCES_FORMAT = "tgwitness-absences-v1"
ABSENCE_STATUSES = ("excluded", "dependency_unavailable", "generation_error")
ABSENCE_REQUIRED = ("events.csv", "report.html", "report.json", "report.pdf")
ATTACHMENT_OUTCOMES = ("media.saved", "media.hashed", "media.skipped", "media.failed", "media.retry",
                       "media.missing_after_restart")
ATTACHMENT_UNAVAILABLE = ("ephemeral_attachment_unavailable_at_observation",
                          "metadata-only media type; no downloadable file")


class AttachmentAbsence:
    def __init__(self):
        self.absent = {}

    def add(self, event):
        if event["kind"] not in ATTACHMENT_OUTCOMES or not isinstance(event.get("payload"), dict):
            return
        message = event["payload"].get("message_event")
        if type(message) is not int:
            return
        if event["kind"] == "media.saved":
            self.absent.pop(message, None)
            return
        reason = event["payload"].get("reason") if event["kind"] in ("media.skipped", "media.hashed") else None
        self.absent[message] = (event["kind"], reason if isinstance(reason, str) else None)

    def result(self):
        counts = {}
        for kind, reason in self.absent.values():
            status = ("excluded" if kind == "media.hashed" or kind == "media.skipped" and reason not in ATTACHMENT_UNAVAILABLE
                      else "dependency_unavailable")
            counts[(status, kind, reason)] = counts.get((status, kind, reason), 0) + 1
        return [{"status": status, "record_kind": kind, **({"reason": reason} if reason is not None else {}), "count": count}
                for (status, kind, reason), count in sorted(counts.items(), key=lambda item: (item[0][0], item[0][1],
                                                                                              item[0][2] or ""))]


def check_absences(manifest, attachments):
    from .chain import canonical, is_format
    files, recorded = manifest["files"], manifest.get("absences")
    if recorded is None:
        compact = (manifest.get("packaging") or {}).get("mode") == "compact"
        return {"recorded": False, "files": [], "attachments": [],
                "unexplained": [] if compact else [name for name in ABSENCE_REQUIRED if name not in files]}
    if not isinstance(recorded, dict) or not is_format(recorded.get("format"), "absences-v1"):
        raise VerifierTooOld("Unsupported list of absent files in the manifest")
    entries, named = recorded.get("files"), set()
    if not isinstance(entries, list) or not isinstance(recorded.get("attachments"), list):
        raise ValueError("The list of absent files in the signed manifest is malformed")
    for entry in entries:
        name = entry.get("file") if isinstance(entry, dict) else None
        if (not isinstance(name, str) or not name or name in named or entry.get("status") not in ABSENCE_STATUSES
                or not isinstance(entry.get("reason"), str) or not entry["reason"]):
            raise ValueError("The signed manifest lists an absent file without a known status and reason")
        if name in files or name.endswith("/") and any(member.startswith(name) for member in files):
            raise ValueError("The signed manifest lists " + name + " as absent, but the package contains it")
        named.add(name)
    unexplained = [name for name in ABSENCE_REQUIRED if name not in files and name not in named]
    if unexplained:
        raise ValueError("The signed manifest neither contains nor explains the absence of " + ", ".join(unexplained))
    if canonical(recorded["attachments"]) != canonical(attachments):
        raise ValueError("The attachments the signed manifest lists as absent differ from the signed journal")
    return {"recorded": True, "files": entries, "attachments": attachments, "unexplained": []}


def verify_report(path, expected_fingerprint=None, evidence=None):
    from .bundles import verify_bundle
    from .capture import bundle_format, bundle_hashes
    from .chain import is_format
    from .chat import verify_chat_export
    from .handover import verify_handover
    signature = None
    if Path(path).suffix.lower() == ".json":
        sealed = read_json_seal(read_json_file(path))
    elif Path(path).suffix.lower() == ".pdf":
        if Path(path).stat().st_size > MAX_JSON_BYTES:
            raise ValueError(Path(path).name + " exceeds the verifier's size limit")
        content, seal, signature = read_pdf_seal(Path(path).read_bytes())
        sealed = content, seal
    else:
        with open(path, "rb") as stream:
            sealed = read_sealed(stream)
    if not sealed:
        raise ValueError("This report has no seal: it was made before seals or not by TgWitness")
    seal = check_seal(sealed, None, expected_fingerprint)
    subject = seal["subject"]
    result = {"format": "tgwitness-report-seal-v1", "fingerprint": seal["fingerprint"], "report_seal": seal,
              "producer": seal["producer"], "key_pinned": bool(expected_fingerprint), "evidence_checked": False,
              **({"pdf_signature": signature} if signature else {})}
    if evidence:
        if is_format(bundle_format(evidence), "chat-export-v1"):
            checked = verify_chat_export(evidence, expected_fingerprint)
            matches = checked["chat_json_sha256"] == subject.get("chat_json_sha256")
        elif is_format(bundle_format(evidence), "handover-v1"):
            checked = verify_handover(evidence, expected_fingerprint)
            with open_archive(evidence) as archive:
                matches = read_manifest(archive)["files"].get("records.jsonl") == subject.get("records_sha256") \
                    and checked["head_hash"] == subject.get("head_hash")
        else:
            checked = verify_bundle(evidence, expected_fingerprint)
            count = subject.get("event_count")
            matches = type(count) is int and 0 <= count <= checked["events"] \
                and ("0" * 64 if count == 0 else bundle_hashes(evidence, [count]).get(count)) == subject.get("head_hash")
        if checked["fingerprint"] != seal["fingerprint"] or not matches:
            raise ValueError("The report describes a different archive")
        result["evidence_checked"] = True
    return result


def verify_selection(path, expected_fingerprint=None, evidence=None):
    from .account import chat_messages
    from .board import verify_board_selection
    from .bundles import verify_bundle
    from .capture import bundle_format
    from .chain import canonical, is_format
    from .chat import verify_chat_export
    from .handover import verify_handover
    data = read_json_file(path)
    if isinstance(data.get("statement"), dict) and "signature" in data:
        return verify_board_selection(data, expected_fingerprint, evidence)
    if not isinstance(data, dict) or data.get("format") != "tgwitness-selection-v1":
        raise ValueError("Unsupported selection format")
    if not evidence:
        raise ValueError("A viewer selection requires --evidence with its signed source archive")
    source, items = data.get("source"), data.get("items")
    if not isinstance(source, dict) or not isinstance(items, list) or not items:
        raise ValueError("A selection must contain a source and at least one item")
    kind = source.get("kind")
    if kind == "journal":
        archive_format = bundle_format(evidence)
        kind = "handover" if is_format(archive_format, "handover-v1") else "evidence" if is_format(archive_format, "evidence-v1") else None
    verifier = {"chat": verify_chat_export, "evidence": verify_bundle, "handover": verify_handover}.get(kind)
    if verifier is None:
        raise ValueError("Unsupported selection source kind")
    checked = verifier(evidence, expected_fingerprint)
    seal = checked.get("report_seal") or {}
    if source.get("fingerprint") != checked["fingerprint"] or source.get("report_id") != seal.get("report_id"):
        raise ValueError("Selection describes a different report or signing key")
    subject = seal.get("subject") or {}
    boundary = ("chat_id", "chat_json_sha256") if kind == "chat" else ("head_hash",) if kind == "handover" else ("head_hash", "event_count")
    if canonical({k: source.get(k) for k in boundary}) != canonical({k: subject.get(k) for k in boundary}):
        raise ValueError("Selection describes a different archive boundary")
    if kind == "handover" and (type(source.get("event_count")) is not int or source["event_count"] != checked["journal_events"]):
        raise ValueError("Selection describes a different archive boundary")
    identity = "id" if kind == "chat" else "seq"
    wanted = {}
    for item in items:
        if not isinstance(item, dict) or type(item.get(identity)) is not int or item[identity] < 1:
            raise ValueError("Selection item has an invalid identifier")
        if item[identity] in wanted:
            raise ValueError("Selection contains duplicate identifiers")
        wanted[item[identity]] = item
    member = "chat.json" if kind == "chat" else "records.jsonl" if kind == "handover" else "events.jsonl"
    digest_key = "chat_json_sha256" if kind == "chat" else "records_sha256" if kind == "handover" else "events_sha256"
    matched = set()
    with open_archive(evidence) as archive:
        if member_digest(archive, member) != subject.get(digest_key):
            raise ValueError("Source data changed after archive verification")

        def records():
            with archive.open(member) as stream:
                for line in bounded_lines(stream):
                    yield strict_json(line)

        for record in chat_messages(archive) if kind == "chat" else records():
            number = record.get(identity)
            if number not in wanted:
                continue
            if number in matched:
                raise ValueError("Source has duplicate identifiers for a selected item")
            expected = record
            if kind != "chat":
                payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
                sender = payload.get("sender_observation") if isinstance(payload.get("sender_observation"), dict) else {}
                text = payload.get("text")
                expected = {"seq": number, "hash": record.get("hash"), "kind": record.get("kind"),
                            "observed_at": record.get("observed_at"), "chat_id": record.get("chat_id"),
                            "message_id": record.get("message_id"),
                            "sender_id": payload.get("sender_id", sender.get("id")),
                            "text": text if isinstance(text, str) and text else None}
            if canonical(wanted[number]) != canonical(expected):
                raise ValueError("Selection item differs from signed source: " + str(number))
            matched.add(number)
    if matched != set(wanted):
        raise ValueError("Selection contains items absent from its source archive")
    return {"format": "tgwitness-selection-v1", "fingerprint": checked["fingerprint"],
            "key_pinned": bool(expected_fingerprint), "source_kind": kind, "report_id": source["report_id"],
            "items_checked": len(matched), "evidence_checked": True, "selection_signed": False,
            "producer": checked.get("producer"), "case": checked.get("case") or {}}


IMAGE_FORMAT = "tgwitness-image-attestation-v1"
IMAGE_FORMATS = (IMAGE_FORMAT, "tgwitness-image-attestation-v2", "tgwitness-image-attestation-v3")
IMAGE_LEVELS = ("client_rendered", "server_rendered")
IMAGE_V1_NOTE = ("This version-1 statement says that TgWitness rendered the pages. The panel drew them in the "
                 "operator's browser and the server signed their SHA-256: the signature confirms the image bytes and the "
                 "listed records, not what the pages show.")
IMAGE_CLIENT_NOTE = ("The pages were drawn in the operator's browser. The signature confirms the image bytes and the "
                     "listed records, not what the pages show.")
IMAGE_SERVER_NOTE = ("The signer drew the pages on its server from the listed records with the named renderer. Compare "
                     "them with the records in the evidence archive (--evidence).")


def manifest_digest(manifest, name):
    files = manifest.get("files")
    if isinstance(files, dict):
        value = files.get(name)
        return value.get("sha256") if isinstance(value, dict) else value
    if isinstance(files, list):
        return next((item.get("sha256") for item in files if isinstance(item, dict) and item.get("name") == name), None)
    return None


def verify_image(images, signature_file, trusted=None, evidence=None):
    from .chain import canonical, fingerprint
    attested = read_json_file(signature_file)
    statement = attested.get("statement") if isinstance(attested, dict) else None
    if not isinstance(statement, dict) or statement.get("format") not in IMAGE_FORMATS:
        raise ValueError(signature_file.name + " is not a TgWitness image signature")
    level = statement.get("attestation_level") if statement["format"] != IMAGE_FORMAT else "client_rendered"
    if level not in IMAGE_LEVELS:
        raise ValueError(signature_file.name + " names an unknown attestation level")
    renderer = statement.get("renderer")
    if level == "server_rendered" and not (isinstance(renderer, dict) and renderer.get("name")
                                           and renderer.get("version") is not None):
        raise ValueError(signature_file.name + " does not name the renderer of its server rendering")
    public = attested.get("public_key")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
        base64.b64decode(attested.get("signature") or "", validate=True), canonical(statement))
    signer = fingerprint(public)
    if trusted and signer != trusted.strip().lower():
        raise ValueError("The image signer key differs from the trusted fingerprint")
    pages = {page["png_sha256"]: page for page in statement.get("pages") or []}
    checked = []
    for path in images:
        digest = hashlib.sha256()
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        page = pages.get(digest.hexdigest())
        if page is None:
            raise ValueError(path.name + " is not a signed page of this statement: the image was changed or belongs to another signature")
        checked.append({"file": path.name, "page": page["page"], "records": len(page["records"]),
                        **({"messages": page["messages"]} if isinstance(page.get("messages"), list) else {})})
    matched, source = None, None
    if evidence:
        from .bundles import verify_bundle
        verified = verify_bundle(evidence, trusted.strip().lower() if trusted else None)
        if verified["fingerprint"] != signer:
            raise ValueError("The evidence archive was signed by another key")
        source = {"files": verified["files_checked"], "events": verified["events"], "head_hash": verified["head_hash"]}
        archive = open_archive(evidence)
        try:
            manifest = read_manifest(archive)
            if manifest.get("fingerprint") != signer and fingerprint(manifest["public_key"]) != signer:
                raise ValueError("The evidence archive was signed by another key")
            expected = manifest_digest(manifest, "events.jsonl")
            if expected and member_digest(archive, "events.jsonl") != expected:
                raise ValueError("events.jsonl differs from the signed archive manifest")
            wanted = {record["seq"]: record["hash"] for page in pages.values() for record in page["records"]}
            found = {}
            with archive.open("events.jsonl") as stream:
                for line in bounded_lines(stream):
                    if line.strip():
                        record = strict_json(line)
                        if record.get("seq") in wanted:
                            found[record["seq"]] = record.get("hash")
        finally:
            archive.close()
        missing = sum(1 for seq, value in wanted.items() if found.get(seq) != value)
        if missing:
            raise ValueError(str(missing) + " signed records of the image are not in the evidence archive")
        matched = len(wanted)
    placeholders = sum(page["missing_glyphs"] for page in pages.values() if isinstance(page.get("missing_glyphs"), int))
    notes = [IMAGE_SERVER_NOTE if level == "server_rendered" else
             IMAGE_V1_NOTE if statement["format"] == IMAGE_FORMAT else IMAGE_CLIENT_NOTE]
    if placeholders:
        notes.append(str(placeholders) + " characters had no glyph in the renderer's fonts and are drawn as placeholders.")
    result = {"verified": True, "format": statement["format"], "fingerprint": signer, "key_pinned": bool(trusted),
            "chat": statement.get("chat"), "created_at": statement.get("created_at"), "style": statement.get("style"),
            "pages_total": len(pages), "checked": checked, "evidence_records_matched": matched,
            "pages_checked": len({item["page"] for item in checked}), "evidence_archive": source,
            "recorded_as": attested.get("recorded_as"), "meaning": statement.get("meaning"),
            "attestation_level": level, "image_integrity": True,
            "content_rendered_by_signer": level == "server_rendered",
            "renderer": renderer if level == "server_rendered" else None,
            "language": statement.get("language"), "time_basis": statement.get("time_basis"), "limitations": notes}
    from .verdict import image_verdict
    result["verdict"] = image_verdict(result)
    result["overall"] = result["verdict"]["overall"]
    return result


def image_command(argv):
    import argparse

    parser = argparse.ArgumentParser(prog="verify.py IMAGE.png [IMAGE.png ...] IMAGES.sig.json",
                                     description="Check TgWitness chat images against their signature file.")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--fingerprint", type=fingerprint_argument, help="Collector key fingerprint retained independently")
    parser.add_argument("--evidence", type=Path, help="Evidence ZIP that must contain every signed record of the images")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    signatures = [path for path in args.files if path.name.lower().endswith(".json")]
    images = [path for path in args.files if not path.name.lower().endswith(".json")]
    if len(signatures) != 1 or not images:
        parser.error("give the PNG pages and one .sig.json file")
    try:
        result = verify_image(images, signatures[0], args.fingerprint, args.evidence)
    except Exception as exc:
        reason = ("the signature does not match the statement" if type(exc).__name__ == "InvalidSignature"
                  else str(exc) or type(exc).__name__)
        print(json.dumps({"verified": False, "error": reason}) if args.json
              else "IMAGE: fail\nVERIFICATION FAILED: " + reason)
        raise SystemExit(1)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    chat = result["chat"] or {}
    records = sum(item["records"] for item in result["checked"])
    server = result["content_rendered_by_signer"]
    print("IMAGE: " + ("drawn by the signer from saved records" if server else
                       "image bytes signed · content not checked by the signer") + " · " + str(len(result["checked"]))
          + " of " + str(result["pages_total"]) + " pages · " + str(records) + " records")
    print("  Chat: " + str(chat.get("title") or "") + " (" + str(chat.get("id")) + ")")
    for item in result["checked"]:
        parts = ["message " + str(part.get("message_id")) + " part " + str(part.get("part")) + " of " + str(part.get("parts"))
                 for part in item.get("messages") or [] if isinstance(part, dict) and part.get("parts") != 1]
        print("  " + item["file"] + ": page " + str(item["page"]) + ", " + str(item["records"]) + " records"
              + ("".join(", " + text for text in parts)))
    print("  Signer key: " + result["fingerprint"] + (" (matches the trusted fingerprint)" if result["key_pinned"]
          else " (not compared with a retained fingerprint · --fingerprint)"))
    print("  Evidence archive: " + (str(result["evidence_records_matched"]) + " records found in the verified archive of "
          + str(result["evidence_archive"]["events"]) + " records" if result["evidence_records_matched"] is not None
          else "not checked · --evidence archive.zip"))
    if server:
        renderer = result["renderer"]
        print("  Rendering: " + str(renderer.get("name")) + " " + str(renderer.get("version")) + ", template "
              + str(renderer.get("template")) + ", " + str(renderer.get("layout")) + " text layout, language "
              + str(result.get("language")) + ", style " + str(result.get("style")))
    for note in result["limitations"]:
        print("  " + note)
    from .verdict import verdict_lines
    print("Verdict:")
    for line in verdict_lines(result["verdict"]):
        print("  " + line)
    return 0
