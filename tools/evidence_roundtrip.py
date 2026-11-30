import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import warnings
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tgwitness import report  # noqa: E402
from tgwitness.evidence import export_file, retain_checkpoint  # noqa: E402
from tgwitness.security import Vault  # noqa: E402
from tgwitness.store import Store  # noqa: E402
from tgwitness.verifier.bundles import verify_bundle as module_bundle  # noqa: E402
from tgwitness.verify import canonical, fingerprint  # noqa: E402

CHAT = -1001234567890
failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (" :: " + detail if detail else ""))
    if not ok:
        failures.append(name)


def verify(archive, key, *extra):
    run = subprocess.run([sys.executable, "-I", str(ROOT / "tgwitness" / "verify.py"), str(archive), "--fingerprint", key,
                          "--json", *extra], capture_output=True, text=True)
    try:
        return run.returncode, json.loads(run.stdout)
    except ValueError:
        return run.returncode, {"output": (run.stdout + run.stderr)[-300:]}


def standalone(archive, *args):
    run = subprocess.run([sys.executable, "-I", str(ROOT / "tgwitness" / "verify.py"), str(archive), "--json", *args],
                         capture_output=True, text=True)
    try:
        result = json.loads(run.stdout)
    except ValueError:
        result = {"output": (run.stdout + run.stderr)[-300:]}
    return run.returncode, result, "Traceback" in run.stderr


def module(archive, pin=None, checkpoint=None):
    try:
        module_bundle(archive, pin, checkpoint)
        return True, ""
    except Exception as exc:
        return False, type(exc).__name__ + ": " + str(exc)


def same_verdict(name, archive, pin=None, checkpoint_path=None, expect=False, reason=""):
    args = (["--fingerprint", pin] if pin else []) + (["--checkpoint", str(checkpoint_path)] if checkpoint_path else [])
    code, result, traceback = standalone(archive, *args)
    accepted = code == 0 and result.get("verified") is True
    checkpoint = json.loads(Path(checkpoint_path).read_text(encoding="utf-8")) if checkpoint_path else None
    module_accepted, module_reason = module(archive, pin, checkpoint)
    error = str(result.get("error", ""))
    agree = accepted == module_accepted and error.split(":", 1)[0] == module_reason.split(":", 1)[0]
    check(name, accepted is expect and agree and not traceback and (expect or code == 1) and reason in error,
          "exit %d; %s; module: %s" % (code, error[:90] or "verified", module_reason[:90] or "verified"))
    return code, result


def rewrite(source, target, change):
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as changed:
        for info in original.infolist():
            data = change(info.filename, original.read(info.filename))
            if data is not None:
                changed.writestr(info, data)
        extra = change(None, None)
        if extra:
            changed.writestr(*extra)


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    root = Path(folder) / "workspace"
    root.mkdir()
    vault = Vault(root)
    store = Store(root)
    store.bind(vault)
    for number in range(1, 41):
        store.append("message.new", {"text": "synthetic message " + str(number), "sent_at": "2026-11-28T00:00:00+00:00"},
                     CHAT, number)
    store.append("message.edited", {"text": "synthetic message 7 edited"}, CHAT, 7)
    store.append("message.deleted", {"message_ids": [9]}, CHAT, 9)
    store.append("coverage.gap", {"reason": "transport_disconnected", "meaning": "synthetic gap"})
    retain_checkpoint(store, vault)
    key = fingerprint(vault.public_key)
    check("journal verifies", store.verify(vault.public_key)["events"] == 43)

    archive = export_file(store, vault, "zip", report.resolved(store, "en"), include_board=False, require_records=False)
    code, result = verify(archive, key)
    check("exported archive verifies with the retained fingerprint", code == 0 and result.get("verified") is True,
          "exit %d" % code)
    with zipfile.ZipFile(archive) as bundle:
        rows = [json.loads(line) for line in bundle.read("events.jsonl").decode().splitlines()]
        coverage = json.loads(bundle.read("coverage.json"))
    kinds = {row["kind"] for row in rows}
    check("archive holds new, edited and deleted records",
          {"message.new", "message.edited", "message.deleted"} <= kinds, ", ".join(sorted(kinds)))
    check("archive keeps the coverage gap record", "coverage.gap" in kinds and isinstance(coverage, dict))

    code, _ = verify(archive, "0" * 64)
    check("another fingerprint is refused", code != 0, "exit %d" % code)

    def flip(name, data):
        if name == "events.jsonl":
            position = data.index(b"synthetic message 5")
            return data[:position] + b"Synthetic" + data[position + 9:]
        return data
    changed = Path(folder) / "changed-byte.zip"
    rewrite(archive, changed, flip)
    code, result = verify(changed, key)
    check("a changed record is refused", code != 0, str(result.get("error", ""))[:80])

    def add(name, data):
        return ("unexpected.txt", b"added after signing") if name is None else data
    added = Path(folder) / "added-member.zip"
    rewrite(archive, added, add)
    code, result = verify(added, key)
    check("an added file is refused", code != 0, str(result.get("error", ""))[:80])

    def drop(name, data):
        return None if name == "coverage.json" else data
    dropped = Path(folder) / "dropped-member.zip"
    rewrite(archive, dropped, drop)
    code, result = verify(dropped, key)
    check("a removed file is refused", code != 0, str(result.get("error", ""))[:80])

    # The cases below re-sign the manifest with a valid key, so only the journal checks themselves can refuse them.
    # Each case also runs through the verifier modules, which must reach the same verdict as the assembled verify.py.
    compact = export_file(store, vault, "zip", report.resolved(store, "en"), include_board=False, require_records=False,
                          compact=True)
    retained = root / "checkpoints" / "latest.json"
    (Path(folder) / "other").mkdir()
    other = Vault(Path(folder) / "other")

    def rechain(lines, start, signer, change=None):
        rows = [json.loads(line) for line in lines]
        previous = rows[start - 1]["hash"] if start else "0" * 64
        for index in range(start, len(rows)):
            row = rows[index]
            if change and index == start:
                change(row)
            row["previous_hash"] = previous
            row["hash"] = hashlib.sha256(canonical({k: v for k, v in row.items() if k not in ("hash", "signature")})).hexdigest()
            row["signature"] = signer.sign(bytes.fromhex(row["hash"]))
            previous = row["hash"]
        return [canonical(row).decode("utf-8") for row in rows]

    def resign(name, edit=None, signer=vault, fmt=None):
        with zipfile.ZipFile(compact) as original:
            members = {info.filename: original.read(info.filename) for info in original.infolist()}
        manifest = json.loads(members.pop("manifest.json"))
        members.pop("manifest.sig")
        lines = members["events.jsonl"].decode("utf-8").splitlines()
        lines = edit(lines) if edit else lines
        members["events.jsonl"] = "".join(line + "\n" for line in lines).encode("utf-8")
        files = manifest["files"]
        files["events.jsonl"] = hashlib.sha256(members["events.jsonl"]).hexdigest()
        files.pop("SHA256SUMS", None)
        members["SHA256SUMS"] = report.sha256sums(files)
        files["SHA256SUMS"] = hashlib.sha256(members["SHA256SUMS"]).hexdigest()
        head = json.loads(lines[-1]).get("hash") if lines[-1].endswith("}") else manifest["head_hash"]
        manifest.update(event_count=len(lines), head_hash=head, public_key=signer.public_key,
                        fingerprint=fingerprint(signer.public_key), format=fmt or manifest["format"])
        if isinstance(manifest.get("boundary"), dict):
            manifest["boundary"]["event_count"] = len(lines)
        data = canonical(manifest)
        target = Path(folder) / (name + ".zip")
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as changed:
            for member, content in members.items():
                changed.writestr(member, content)
            changed.writestr("manifest.json", data)
            changed.writestr("manifest.sig", signer.sign(data))
        return target

    same_verdict("an archive re-signed without changes verifies (control for the cases below)",
                 resign("unchanged"), key, retained, expect=True)
    same_verdict("two records swapped and the manifest re-signed are refused",
                 resign("swapped", lambda lines: lines[:4] + [lines[5], lines[4]] + lines[6:]), key,
                 reason="Broken sequence or hash chain at event 5")
    same_verdict("a record removed from the middle and the manifest re-signed is refused",
                 resign("removed", lambda lines: lines[:9] + lines[10:]), key, reason="Broken sequence or hash chain at event 10")
    same_verdict("a malformed record line is refused without a traceback",
                 resign("malformed", lambda lines: lines[:3] + [lines[3][:-7]] + lines[4:]), key)
    newer = resign("newer-format", fmt="tgwitness-evidence-v9")
    same_verdict("an unknown evidence format version is refused", newer, key, reason="VerifierTooOld")
    code, _, _ = standalone(newer, "--fingerprint", key, "--strict")
    check("--strict marks an unknown format with exit 3", code == 3, "exit %d" % code)
    duplicated = Path(folder) / "duplicate-member.zip"
    with zipfile.ZipFile(compact) as original, zipfile.ZipFile(duplicated, "w") as changed, warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for info in original.infolist():
            changed.writestr(info, original.read(info.filename))
        changed.writestr("events.jsonl", original.read("events.jsonl"))
    same_verdict("a duplicate ZIP member is refused", duplicated, key, reason="Duplicate ZIP members")

    stranger = resign("other-key", lambda lines: rechain(lines, 0, other), signer=other)
    same_verdict("a journal signed throughout by another key is refused against the retained fingerprint", stranger, key,
                 reason="differs from the independently trusted fingerprint")
    code, result, _ = standalone(stranger)
    check("without a retained fingerprint its signatures verify but the signer is reported as not pinned",
          code == 0 and result.get("verified") is True and result.get("signer_pinned") is False, "exit %d" % code)
    code, _, _ = standalone(stranger, "--strict")
    check("--strict refuses an unpinned signer with exit 2", code == 2, "exit %d" % code)

    cut = resign("cut-and-resigned", lambda lines: lines[:30])
    same_verdict("a journal cut back and re-signed by its own key verifies on its own", cut, key, expect=True)
    same_verdict("the same cut journal is refused against the retained checkpoint", cut, key, retained,
                 reason="shorter than the retained checkpoint")
    rewritten = resign("rewritten-and-resigned",
                       lambda lines: rechain(lines, 6, vault, lambda row: row["payload"].update(text="rewritten")))
    same_verdict("a record rewritten and the journal re-signed by its own key verifies on its own", rewritten, key,
                 expect=True)
    same_verdict("the same rewritten journal is refused against the retained checkpoint", rewritten, key, retained,
                 reason="disagrees with the retained checkpoint")
    damaged = json.loads(retained.read_text(encoding="utf-8"))
    damaged["statement"]["event_count"] -= 1
    (Path(folder) / "damaged-checkpoint.json").write_text(json.dumps(damaged), encoding="utf-8")
    same_verdict("a retained checkpoint changed after signing is refused", compact, key,
                 Path(folder) / "damaged-checkpoint.json", reason="InvalidSignature")

    database = sqlite3.connect(root / "journal.sqlite3")
    with database:
        database.execute("DROP TRIGGER IF EXISTS immutable_update")
        database.execute("UPDATE events SET payload=replace(payload, 'message 3', 'message 8') WHERE seq=3")
    database.close()
    store.close()
    changed = None
    try:
        changed = Store(root)
        changed.verify(vault.public_key)
        refused = False
    except Exception:
        refused = True
    finally:
        if changed is not None:
            changed.close()
    check("a record changed in the journal file is refused", refused)



def tlv(tag, body):
    size = len(body)
    if size < 0x80:
        return bytes([tag, size]) + body
    count = (size.bit_length() + 7) // 8
    return bytes([tag, 0x80 | count]) + size.to_bytes(count, "big") + body


def stored_requests():
    """A timestamp reply for one hash, checked against stored requests for that hash, another hash and a damaged one.
    The reply is unsigned: only the comparison of request and reply is under test here."""
    from tgwitness import verify as standalone_module
    from tgwitness.verifier import timestamps as verifier_module
    digest, other, nonce = hashlib.sha256(b"checkpoint").digest(), hashlib.sha256(b"another").digest(), bytes([7, 33])
    algorithm = tlv(0x06, bytes.fromhex("608648016503040201")) + tlv(0x05, b"")

    def imprint(value):
        return tlv(0x30, tlv(0x30, algorithm) + tlv(0x04, value))

    def request(value, damaged=False):
        body = imprint(value)
        if damaged:
            body = body.replace(tlv(0x04, value), tlv(0x05, value), 1)
        return tlv(0x30, tlv(0x02, bytes([1])) + body + tlv(0x02, nonce) + tlv(0x01, bytes([255])))
    info = tlv(0x30, tlv(0x02, bytes([1])) + tlv(0x06, bytes.fromhex("2a030405")) + imprint(digest)
               + tlv(0x02, bytes([7])) + tlv(0x18, b"20261130000000Z") + tlv(0x02, nonce))
    content = tlv(0x30, tlv(0x06, bytes.fromhex("2a864886f70d0109100104")) + tlv(0xA0, tlv(0x04, info)))
    signed = tlv(0x30, tlv(0x02, bytes([3])) + tlv(0x31, b"") + content + tlv(0x31, tlv(0x30, b"")))
    reply = tlv(0x30, tlv(0x30, tlv(0x02, bytes([0])))
                + tlv(0x30, tlv(0x06, bytes.fromhex("2a864886f70d010702")) + tlv(0xA0, signed)))
    for label, module in (("verify.py", standalone_module), ("verifier modules", verifier_module)):
        outcomes = []
        for query in (request(digest), request(other), request(digest, damaged=True)):
            try:
                module.timestamp_reply_summary(reply, digest, query)
                outcomes.append("accepted")
            except ValueError as exc:
                outcomes.append(str(exc))
        check("a stored timestamp request must ask for the hash the timestamp covers (" + label + ")",
              outcomes[0] == "accepted" and "another hash" in outcomes[1] and "malformed" in outcomes[2], str(outcomes))


stored_requests()

if failures:
    print("FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("All evidence round-trip checks passed.")
