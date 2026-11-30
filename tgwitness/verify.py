# TgWitness verifier sources SHA-256: b1c4d6aa9a467013011dd1d08c9882227398d0a8cb0fe4abb7352f7167cdb648
"""Standalone verifier"""
import argparse
import base64 as _base64
import binascii
import bisect
import hashlib
import heapq
import io
import json
import math
import os
import re
import sqlite3
import struct
import sys
import tempfile
import unicodedata
import zipfile
import zlib
from array import array
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.x509 import ocsp

class StrictBase64:
    def b64decode(self, value, altchars=None, validate=False):
        data = _base64.b64decode(value, altchars, validate)
        if validate:
            raw = value.encode("ascii") if isinstance(value, str) else bytes(value)
            if _base64.b64encode(data, altchars) != raw:
                raise ValueError("Non-canonical base64 encoding")
        return data

    def __getattr__(self, name):
        return getattr(_base64, name)


base64 = StrictBase64()

FIELDS = ("seq", "observed_at", "source_at", "kind", "chat_id", "message_id",
          "actor_id", "payload", "previous_hash")


OTS_MAGIC = b"\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94"
MAX_UNCOMPRESSED_GIB = 4


MAX_MEMBERS = 500_000
MAX_DIRECTORY_BYTES = 256 * 1024**2
MAX_MANIFEST_BYTES = 64 * 1024**2
MAX_SMALL_MEMBER_BYTES = 16 * 1024**2
MAX_RECORD_BYTES = 64 * 1024**2
MAX_JSON_BYTES = 256 * 1024**2
OTS_PENDING, OTS_BITCOIN = bytes.fromhex("83dfe30d2ef90c8e"), bytes.fromhex("0588960d73d71901")
SEAL_OPEN = b'<script type="application/tgwitness-seal+json" id="tgwitness-seal">'
SEAL_CLOSE = b"</script></body></html>\n"
SEAL_WINDOW = 1024 * 1024
DRAND_CHAIN = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
DRAND_GENESIS, DRAND_PERIOD = 1692803367, 3
DRAND_RELAYS = ("https://drand.cloudflare.com", "https://api.drand.sh", "https://api2.drand.sh", "https://api3.drand.sh")
DRAND_CHECK_LIMIT = 100
GATEWAY_FIELDS = ("at", "name", "type", "rcode", "decision", "colo")


class VerifierTooOld(ValueError):
    def __init__(self, detail=""):
        super().__init__("The archive signature is valid, but this verifier is older than the archive format" +
                         (": " + detail if detail else ""))


class CheckUnavailable(Exception):
    pass


def utc_time(item, name):
    if hasattr(item, name + "_utc"):
        return getattr(item, name + "_utc")
    value = getattr(item, name)
    return value.replace(tzinfo=timezone.utc) if value is not None else None


def safe_text(value):
    text = str(value)
    text = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))", "", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)
    return re.sub("[\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]",
                  lambda match: "\\u%04x" % ord(match.group()), text)


def failure_detail(exc):
    text = safe_text(exc)
    if not text and isinstance(exc, InvalidSignature):
        return "the signature does not match the signed content: the file was changed, or it was signed by another key"
    return text


def plain_failure(exc):
    detail = failure_detail(exc)
    if isinstance(exc, zipfile.BadZipFile):
        return "this file is not a ZIP archive, or it is damaged [" + type(exc).__name__ + "]"
    if isinstance(exc, (FileNotFoundError, NotADirectoryError, IsADirectoryError)):
        name = getattr(exc, "filename", None)
        return "cannot read " + (safe_text(name) if name else "the file") + ": it does not exist or is not a file [" + type(exc).__name__ + "]"
    if isinstance(exc, KeyError) and "manifest.json" in detail:
        return "the archive has no manifest.json, so it is not a signed TgWitness archive [" + type(exc).__name__ + "]"
    if isinstance(exc, KeyError) and "manifest.sig" in detail:
        return "the archive has no manifest.sig, so its signature cannot be checked [" + type(exc).__name__ + "]"
    if isinstance(exc, json.JSONDecodeError):
        return ("a record or manifest is not valid JSON (character " + str(exc.pos) + "): the file is damaged or was not produced by TgWitness ["
                + type(exc).__name__ + "]")
    if isinstance(exc, InvalidSignature):
        return detail
    if isinstance(exc, UnicodeError):
        return "a file in the archive is not valid text: the file is damaged or was not produced by TgWitness [" + type(exc).__name__ + "]"
    if isinstance(exc, binascii.Error):
        return "a signature or key field is not valid base64: the file is damaged or was altered [" + type(exc).__name__ + "]"
    if type(exc) is ValueError and detail:
        return detail
    return type(exc).__name__ + ": " + detail


def authenticate_statement(value, key_field="public_key"):
    statement = value["statement"]
    Ed25519PublicKey.from_public_bytes(base64.b64decode(statement[key_field], validate=True)).verify(
        base64.b64decode(value["signature"], validate=True), canonical(statement))
    return statement


def validate_server_hashes(value):
    if (not isinstance(value, dict) or value.get("format") != "telegram-file-hashes-v1"
            or value.get("algorithm") != "sha256"
            or value.get("status") not in ("complete", "partial", "unavailable")
            or type(value.get("downloaded_bytes")) is not int or value["downloaded_bytes"] != 0):
        raise ValueError("Invalid Telegram file-hash manifest")
    ranges, size, covered = value.get("ranges"), value.get("expected_bytes"), value.get("covered_bytes")
    if (not isinstance(ranges, list) or len(ranges) > 65536 or type(covered) is not int or covered < 0
            or size is not None and (type(size) is not int or size <= 0)):
        raise ValueError("Invalid file-hash coverage")
    info = value.get("representation")
    if info is not None and (not isinstance(info, dict) or info.get("kind") not in ("photo", "document")
            or type(info.get("id")) is not int or not isinstance(info.get("variant"), str)
            or info.get("bytes") != size or any(key in info for key in ("access_hash", "file_reference"))):
        raise ValueError("Invalid file-hash representation")
    offset = 0
    for part in ranges:
        if (not isinstance(part, dict) or type(part.get("offset")) is not int
                or type(part.get("length")) is not int or part["offset"] != offset
                or not 0 < part["length"] < 2**31 or not isinstance(part.get("sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", part["sha256"])
                or size is None or offset >= size):
            raise ValueError("Invalid, overlapping or discontinuous file-hash range")
        offset = min(size, offset + part["length"])
    if covered != offset:
        raise ValueError("File-hash coverage differs from recorded ranges")
    if value["status"] == "complete" and (not info or size is None or offset != size or not ranges):
        raise ValueError("Incomplete file hashes claim complete coverage")
    if value["status"] == "partial" and (not info or size is None or not 0 < offset < size):
        raise ValueError("Invalid partial file-hash coverage")
    if value["status"] == "unavailable" and (offset or ranges):
        raise ValueError("Unavailable file hashes claim covered bytes")
    return value


def ends_at_directory(archive):
    handle, position = archive.fp, archive.fp.tell()
    try:
        handle.seek(0, 2)
        end = handle.tell()
        if end < 22:
            return False
        handle.seek(end - 22)
        return handle.read(4) == b"PK\x05\x06"
    finally:
        handle.seek(position)


def contiguous(archive, infos):
    handle, start = archive.fp, archive.fp.tell()
    try:
        position = 0
        for info in sorted(infos, key=lambda item: item.header_offset):
            if info.header_offset != position:
                raise ValueError("Archive has bytes between its members")
            handle.seek(position)
            header = handle.read(30)
            if len(header) != 30 or header[:4] != b"PK\x03\x04":
                raise ValueError("Archive member header is damaged")
            name_length, extra_length = struct.unpack("<HH", header[26:30])
            extra = handle.read(name_length + extra_length)[name_length:]
            wide, at = False, 0
            while at + 4 <= len(extra):
                field, length = struct.unpack("<HH", extra[at:at + 4])
                wide, at = wide or field == 1, at + 4 + length
            position += 30 + name_length + extra_length + info.compress_size
            if info.flag_bits & 8:
                handle.seek(position)
                signed = handle.read(4) == b"PK\x07\x08"
                position += (4 if signed else 0) + (20 if wide else 12)
        if position != archive.start_dir:
            raise ValueError("Archive has bytes between its members")
    finally:
        handle.seek(start)


def directory_preflight(path):
    with open(path, "rb") as handle:
        size = handle.seek(0, 2)
        if size < 22:
            raise zipfile.BadZipFile("File is not a zip file")
        handle.seek(size - 22)
        end = handle.read(22)
        if end[:4] != b"PK\x05\x06":
            tail_start = handle.seek(max(0, size - 22 - 65535))
            tail = handle.read()
            at = tail.rfind(b"PK\x05\x06")
            if at < 0 or len(tail) - at < 22:
                raise zipfile.BadZipFile("File is not a zip file")
            if tail_start + at + 22 + struct.unpack("<H", tail[at + 20:at + 22])[0] == size:
                raise ValueError("Archive carries bytes in its trailing comment")
            raise ValueError("Archive has data after its central directory")
        disk, first_disk, on_disk, entries, directory_size, directory_offset, _ = struct.unpack("<HHHHIIH", end[4:])
        directory_end = size - 22
        if size >= 42:
            handle.seek(size - 42)
            locator = handle.read(20)
            if locator[:4] == b"PK\x06\x07":
                _, record_disk, _, disks = struct.unpack("<4sIQI", locator)
                directory_end = size - 42 - 56
                if record_disk or disks > 1 or directory_end < 0:
                    raise ValueError("Damaged or multi-disk ZIP64 end record")
                handle.seek(directory_end)
                record = handle.read(56)
                if record[:4] != b"PK\x06\x06":
                    raise ValueError("Damaged ZIP64 end record")
                (_, _, _, _, disk, first_disk, on_disk, entries, directory_size,
                 directory_offset) = struct.unpack("<4sQHHIIQQQQ", record)
        if disk or first_disk or on_disk != entries:
            raise ValueError("Multi-disk ZIP archives are not supported")
        if entries > MAX_MEMBERS:
            raise ValueError("Archive has more members than the verifier accepts")
        if directory_size > MAX_DIRECTORY_BYTES:
            raise ValueError("Archive directory exceeds the verifier's size limit")
        if directory_offset + directory_size != directory_end:
            raise ValueError("Archive has data before its first member")
        handle.seek(directory_offset)
        remaining, counted = directory_size, 0
        while remaining:
            header = handle.read(46)
            if remaining < 46 or len(header) != 46 or header[:4] != b"PK\x01\x02":
                raise zipfile.BadZipFile("Bad magic number for central directory")
            counted += 1
            if counted > MAX_MEMBERS:
                raise ValueError("Archive has more members than the verifier accepts")
            step = 46 + sum(struct.unpack("<HHH", header[28:34]))
            if step > remaining:
                raise zipfile.BadZipFile("Truncated central directory")
            handle.seek(step - 46, 1)
            remaining -= step
        if counted != entries:
            raise ValueError("Archive member count differs from its end record")


def open_archive(path, max_gib=None):
    limit = MAX_UNCOMPRESSED_GIB if max_gib is None else max_gib
    if type(limit) not in (int, float) or not math.isfinite(limit) or limit <= 0:
        raise ValueError("Archive size limit must be a positive finite number of GiB")
    directory_preflight(path)
    archive = zipfile.ZipFile(path)
    try:
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            raise ValueError("Archive has more members than the verifier accepts")
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate ZIP members")
        if infos and min(info.header_offset for info in infos) != 0:
            raise ValueError("Archive has data before its first member")
        contiguous(archive, infos)
        if archive.comment:
            raise ValueError("Archive carries bytes in its trailing comment")
        if not ends_at_directory(archive):
            raise ValueError("Archive has data after its central directory")
        if sum(info.file_size for info in infos) > limit * 1024**3:
            raise ValueError("Bundle exceeds the verifier's size limit; raise it with --max-gib")
    except BaseException:
        archive.close()
        raise
    return archive


def read_member(archive, name, limit=MAX_SMALL_MEMBER_BYTES):
    if archive.getinfo(name).file_size > limit:
        raise ValueError(name + " exceeds the verifier's size limit for this member")
    with archive.open(name) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(name + " exceeds the verifier's size limit for this member")
    return data


def unique_keys(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Signed JSON contains a duplicate key")
    return value


def strict_json(data):
    return json.loads(data, object_pairs_hook=unique_keys)


def read_manifest(archive):
    manifest = strict_json(read_member(archive, "manifest.json", MAX_MANIFEST_BYTES))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("public_key"), str):
        raise ValueError("manifest.json is not a signed bundle manifest")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(manifest["public_key"], validate=True)).verify(
        base64.b64decode(read_member(archive, "manifest.sig"), validate=True), canonical(manifest))
    return manifest


def member_digest(archive, name):
    digest = hashlib.sha256()
    with archive.open(name) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bounded_lines(stream):
    for line in iter(lambda: stream.readline(MAX_RECORD_BYTES + 1), stream.read(0)):
        if len(line) > MAX_RECORD_BYTES:
            raise ValueError("A record exceeds the verifier's size limit")
        yield line


def read_json_file(path):
    path = Path(path)
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError(path.name + " exceeds the verifier's size limit")
    return strict_json(path.read_text(encoding="utf-8"))



def fingerprint_argument(value):
    text = re.sub(r"[\s:]", "", value).lower()
    if not re.fullmatch(r"[a-f0-9]{64}", text):
        raise argparse.ArgumentTypeError("expected a SHA-256 fingerprint of 64 hexadecimal digits; upper case, spaces and colons are accepted")
    return text


import getpass


from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


PW_MAGIC = b"TGWPW1\n"
PW_CHUNK = 1024 * 1024
PW_CONTEXT = b"tgwitness-password-v1|"
PW_NAME_LIMIT = 1024


def _pw_key(password, salt):
    return Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password.encode("utf-8"))


def _pw_read(stream, size):
    value = stream.read(size)
    if len(value) != size:
        raise ValueError("Truncated password-encrypted file")
    return value


def _pw_record(stream, limit):
    size = int.from_bytes(_pw_read(stream, 4), "big")
    if not 16 <= size <= limit + 16:
        raise ValueError("Invalid password-encrypted record length")
    return _pw_read(stream, size)


def _pw_nonce(prefix, counter):
    if counter >= 2**32:
        raise ValueError("Password-encrypted file exceeds the chunk limit")
    return prefix + counter.to_bytes(4, "big")


def _pw_name(value):
    name = value.encode("utf-8")
    if (not name or len(name) > PW_NAME_LIMIT or value in (".", "..")
            or any(ord(char) < 32 or ord(char) == 127 or char in "/\\" for char in value)):
        raise ValueError("Use a plain filename for the password-encrypted content")
    return name


def _pw_output(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def encrypt_password_file(source, destination, password, inner_name=None):
    source, destination = Path(source), Path(destination)
    if not 12 <= len(password) <= 256:
        raise ValueError("Use a password of 12 to 256 characters")
    name = _pw_name(inner_name or source.name)
    salt, prefix = os.urandom(16), os.urandom(8)
    cipher = AESGCM(_pw_key(password, salt))
    created = False
    try:
        with source.open("rb") as plain, _pw_output(destination) as output:
            created = True
            output.write(PW_MAGIC + salt + prefix)
            metadata = cipher.encrypt(_pw_nonce(prefix, 0), name, PW_CONTEXT + b"name")
            output.write(len(metadata).to_bytes(4, "big") + metadata)
            counter = 1
            while True:
                data = plain.read(PW_CHUNK)
                last = len(data) < PW_CHUNK
                aad = PW_CONTEXT + name + (b"|last" if last else b"|more")
                record = cipher.encrypt(_pw_nonce(prefix, counter), data, aad)
                output.write(len(record).to_bytes(4, "big") + record)
                if last:
                    break
                counter += 1
        return destination
    except BaseException:
        if created:
            destination.unlink(missing_ok=True)
        raise


def decrypt_password_file(source, destination, password):
    source, destination = Path(source), Path(destination)
    # Claim the name first, so an existing file is refused before any work. Plaintext goes to a private
    # file beside it and replaces the claim only after every record has authenticated: one copy on disk.
    _pw_output(destination).close()
    temporary = None
    try:
        with source.open("rb") as encrypted:
            if _pw_read(encrypted, len(PW_MAGIC)) != PW_MAGIC:
                raise ValueError("Not a TgWitness password-encrypted file")
            salt, prefix = _pw_read(encrypted, 16), _pw_read(encrypted, 8)
            cipher = AESGCM(_pw_key(password, salt))
            name = cipher.decrypt(_pw_nonce(prefix, 0), _pw_record(encrypted, PW_NAME_LIMIT), PW_CONTEXT + b"name")
            try:
                _pw_name(name.decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise ValueError("Invalid encrypted filename") from exc
            handle, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".tgwitness-", suffix=".part")
            with os.fdopen(handle, "wb") as plain:
                counter = 1
                while True:
                    record = _pw_record(encrypted, PW_CHUNK)
                    last = len(record) < PW_CHUNK + 16
                    aad = PW_CONTEXT + name + (b"|last" if last else b"|more")
                    plain.write(cipher.decrypt(_pw_nonce(prefix, counter), record, aad))
                    if last:
                        if encrypted.read(1):
                            raise ValueError("Trailing data after password-encrypted content")
                        break
                    counter += 1
        os.replace(temporary, destination)
        temporary = None
    except BaseException:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
        destination.unlink(missing_ok=True)
        raise
    return destination


def password_command(argv):
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="verify.py unseal-password", description="Open a .tgwpw export; verify the decrypted evidence separately.")
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="New output file; existing files are never overwritten.")
    parser.add_argument("--password-stdin", action="store_true", help="Read one UTF-8 password line from standard input instead of prompting.")
    args = parser.parse_args(argv)
    password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass.getpass("Export password: ")
    try:
        decrypt_password_file(args.source, args.out, password)
    except Exception as exc:
        reason = ("the password is wrong or the file was changed" if type(exc).__name__ == "InvalidTag"
                  else str(exc) if isinstance(exc, (ValueError, OSError)) and str(exc) else type(exc).__name__)
        parser.exit(1, "Could not decrypt the export: " + reason + "\n")
    print("Export decrypted. Run verification on the resulting evidence separately.")
STREEBOG_PI = bytes.fromhex(
    "fceedd11cf6e3116fbc4fada23c5044de977f0db932e99ba1736f1bb14cd5fc1f918655ae25cef21811c3c428b018e4f058402aee36a8fa0"
    "060bed987fd4d31feb342c51eac848abf22a68a2fd3aceccb5700e56080c7612bf7213479cb75d8715a19629107b9ac7f391786f9d9eb2b1"
    "3275193dff358a7e6d54c680c3bd0d57dff524a93ea843c9d779d6f67c22b903e00fecde7a94b0bcdce828504e330a4aa79760731e006244"
    "1ab83882649f2641ad454692275e552f8ca3a57d69d5953b0758b34086ac1df730376be488d9e789e11b83494c3ff8fe8d53aa90cad88561"
    "207167a42d2b095bcb9b25d0bee56c5259a674d2e6f4b4c0d166afc2394b63b6")
STREEBOG_A = bytes.fromhex(
    "8e20faa72ba0b47047107ddd9b505a38ad08b0e0c3282d1cd8045870ef14980e6c022c38f90a4c073601161cf205268d1b8e0b0e798c13c8"
    "83478b07b2468764a011d380818e8f405086e740ce47c9202843fd2067adea1014aff010bdd875080ad97808d06cb40405e23c0468365a02"
    "8c711e02341b2d0146b60f011a83988e90dab52a387ae76f486dd4151c3dfdb924b86a840e90f0d2125c354207487869092e94218d243cba"
    "8a174a9ec8121e5d4585254f64090fa0accc9ca9328a89509d4df05d5f661451c0a878a0a1330aa660543c50de970553302a1e286fc58ca7"
    "18150f14b9ec46dd0c84890ad27623e00642ca05693b9f700321658cba93c13886275df09ce8aaa8439da0784e745554afc0503c273aa42a"
    "d960281e9d1d5215e230140fc080298471180a8960409a42b60c05ca30204d215b068c651810a89e456c34887a3805b9ac361a443d1c8cd2"
    "561b0d22900e46692b838811480723ba9bcf4486248d9f5dc3e9224312c8c1a0effa11af0964ee50f97d86d98a327728e4fa2054a80b329c"
    "727d102a548b194e39b008152acb82279258048415eb419d492c024284fbaec0aa16012142f35760550b8e9e21f7a530a48b474f9ef5dc18"
    "70a6a56e2440598e3853dc371220a2471ca76e95091051ad0edd37c48a08a6d807e095624504536c8d70c431ac02a736c83862965601dd1b"
    "641c314b2b8ee083")
STREEBOG_C = bytes.fromhex(
    "b1085bda1ecadae9ebcb2f81c0657c1f2f6a76432e45d016714eb88d7585c4fc4b7ce09192676901a2422a08a460d31505767436cc744d23"
    "dd806559f2a645076fa3b58aa99d2f1a4fe39d460f70b5d7f3feea720a232b9861d55e0f16b501319ab5176b12d699585cb561c2db0aa7ca"
    "55dda21bd7cbcd56e679047021b19bb7f574dcac2bce2fc70a39fc286a3d843506f15e5f529c1f8bf2ea7514b1297b7bd3e20fe490359eb1"
    "c1c93a376062db09c2b6f443867adb31991e96f50aba0ab2ef1fdfb3e81566d2f948e1a05d71e4dd488e857e335c3c7d9d721cad685e353f"
    "a9d72c82ed03d675d8b71333935203be3453eaa193e837f1220cbebc84e3d12e4bea6bacad4747999a3f410c6ca923637f151c1f1686104a"
    "359e35d7800fffbdbfcd1747253af5a3dfff00b723271a167a56a27ea9ea63f5601758fd7c6cfe57ae4faeae1d3ad3d96fa4c33b7a3039c0"
    "2d66c4f95142a46c187f9ab49af08ec6cffaa6b71c9ab7b40af21f66c2bec6b6bf71c57236904f35fa68407a46647d6ef4c70e16eeaac5ec"
    "51ac86febf240954399ec6c7e6bf87c9d3473e33197a93c90992abc52d822c3706476983284a05043517454ca23c4af38886564d3a14d493"
    "9b1f5b424d93c9a703e7aa020c6e41414eb7f8719c36de1e89b4443b4ddbc49af4892bcb929b069069d18d2bd1a5c42f36acc2355951a8d9"
    "a47f0dd4bf02e71e378f5a541631229b944c9ad8ec165fde3a7d3a1b258942243cd955b7e00d0984800a440bdbb2ceb17b2b8a9aa6079c54"
    "0e38dc92cb1f2a607261445183235adbabbedea680056f52382ae548b2e4f3f38941e71cff8a78db1fffe18a1b3361039fe76702af69334b"
    "7a1e6c303b7652f43698fad1153bb6c374b4c7fb98459ced7bcd9ed0efc889fb3002c6cd635afe94d8fa6bbbebab07612001802114846679"
    "8a1d71efea48b9caefbacd1d7d476e98dea2594ac06fd85d6bcaa4cd81f32d1b378ee767f11631bad21380b00449b17acda43c32bcdf1d77"
    "f82012d430219f9b5d80ef9d1891cc86e71da4aa88e12852faf417d5d9b21b9948bc924af11bd720")
KUPYNA_S0 = bytes.fromhex(
    "a8435f066b756c5971df879517f0d8096df31dcbc94d2caf79e097fd6f4b45393edda34fb4b69a0e1fbf15e149d293c692729e61d163faee"
    "f419d5ad58a4bba1dcf2833742e47a329cccab4a8f6e04272ee7e25a9616232bc265660fbca947413448fcb76a88a55386f95bdb387bc31e"
    "2233242836c7b23b8e77baf5149f08559b4cfe605cda1846cd7d21b03f1b89ffeb84693a9dd7d3706740b5de5d3091b1781101e5006898a0"
    "c502a6742d0ba276b3becebdaee98a311cecf19994aaf6262fefe88c3503d47ffb05c15e90203d82f7ea0a0d7ef8501ac40757b83c62e3c8"
    "ac526410d0d9130c122951b9cfd6738d8154c0ed4e44a72a8525e6ca7c8b5680")
KUPYNA_S1 = bytes.fromhex(
    "cebbeb92eacb13c1e93ad6b2d29017f8421556b4651c8843c55c36baf557678d31f664589ef422aa750f02b1df6d734d7c262ef7085d443e"
    "9f14c8ae5410d8bc1a6b69f3bd33abfad19b684e169591ee4c638e5bcc3c19a181497bd96f3760cae72b48fd9645fc41120d79e5898ce320"
    "30dcb76c4ab53f97d4622d06a4a5835f2adac9007ea255bf11d59ccf0e0a3d517d931bfec44709860b8f9d6a07b9b0981832714bef3b70a0"
    "e440ffc3a9e678f98b46801e38e1b8a8e00c23761d252405f16e94289a84e8a34f77d385e252f282507a2f7453b361af3935decd1f99acad"
    "722cddd087be5ea6ec04c60334fbdb59b6c201f05aeda766217f8a27c7c029d7")
KUPYNA_S2 = bytes.fromhex(
    "93d99ab5982245fcba6adf029fdc51594a172bc294f4bba362e471d4cd7016e1493cc0d85c9bad8553a17ac82de0d172a62cc4e37678b7b4"
    "093b0e414cdeb29025a5d7031100c32e92ef4e129d7dcb3510d54f9e4da955c6d07b1897d336e64856818f77cc9cb9e2acb82f15a47cda38"
    "1e0b05d6146e6c7e66fdb1e560af5e3387c9f05d6d3f888dc7f71de9eced802927cf99a8500f3724283095d23e5b4083b369571f071c8abc"
    "20ebce8eabee31a273f9ca3a1afb0dc1fefaf26fbd96dd4352b608f3aebe19893226b0ea4b6484826bf579bf015f75631b233d682a65e891"
    "f6ff1358f1470a7fc5a7e7615a0646444204a0db398654aa8c34218bf80c7467")
KUPYNA_S3 = bytes.fromhex(
    "688dca4d734b4e2ad45226b3541e191f2203463d2d4a5383138ab7d52579f5bd582f0d02ed519e11f23e555ed1163c66705df34540cce894"
    "5608ce1a3ad2e1dfb5386e0ee5f4f986e94fd68523cf32993114aeeec848d330a19241b118c42c71724415fd37be5faa9b88d8ab899cfa60"
    "eabc620c24a6a8ec6720db7c28ddac5b347e10f17b8f63a0059a437721bf2709c39fb6d729c2ebc0a48b8c1dfbffc1b2972ef865f6750704"
    "4933e4d9b9d042c76c90008e6f5001c5da473fcd69a2e27aa7c6930f0a06e62b96a31caf6a128439e7b082f7fe9d875c8135deb4a5fc80ef"
    "cbbb6b76ba5a7d780b95e3ad74983b36646ddcf059a94c177f91b8c9571be061")
DSTU_DKE = bytes.fromhex("a9d6eb45f13c708280c4967b231f5eadf658eba4c037291d38d96bf025ca4e17"
                         "f8e9720dc615b43a28975f0bc1dea36438b564ea2c179fd0123e6db8fac57904")
GOST34311 = "1.2.804.2.1.1.1.1.2.1"
KUPYNA = {"1.2.804.2.1.1.1.1.2.2.1": 256, "1.2.804.2.1.1.1.1.2.2.2": 384, "1.2.804.2.1.1.1.1.2.2.3": 512}
STREEBOG = {"1.2.643.7.1.1.2.2": 256, "1.2.643.7.1.1.2.3": 512}
SM3 = "1.2.156.10197.1.401"
DIGEST_NAMES = {GOST34311: "gost34311", SM3: "sm3", **{k: "kupyna-" + str(v) for k, v in KUPYNA.items()},
                **{k: "streebog-" + str(v) for k, v in STREEBOG.items()}}
DSTU_KEYS = {"1.2.804.2.1.1.1.1.3.1.1": "little", "1.2.804.2.1.1.1.1.3.1.1.1.1": "big"}
DSTU_SIGNATURES = {"1.2.804.2.1.1.1.1.3.1.1": ("little", GOST34311), "1.2.804.2.1.1.1.1.3.1.1.1.1": ("big", GOST34311),
                   **{"1.2.804.2.1.1.1.1.3.6.%d.1" % i: ("little", h) for i, h in enumerate(KUPYNA, 1)},
                   **{"1.2.804.2.1.1.1.1.3.6.%d.1.1.1" % i: ("big", h) for i, h in enumerate(KUPYNA, 1)}}
GOST_KEYS = {"1.2.643.7.1.1.1.1": 32, "1.2.643.7.1.1.1.2": 64}
GOST_SIGNATURES = {"1.2.643.7.1.1.3.2": (32, "1.2.643.7.1.1.2.2"), "1.2.643.7.1.1.3.3": (64, "1.2.643.7.1.1.2.3"),
                   "1.2.643.7.1.1.1.1": (32, "1.2.643.7.1.1.2.2"), "1.2.643.7.1.1.1.2": (64, "1.2.643.7.1.1.2.3")}
SM2_SIGNATURE, SM2_CURVE, EC_PUBLIC_KEY = "1.2.156.10197.1.501", "1.2.156.10197.1.301", "1.2.840.10045.2.1"
SM2_DEFAULT_ID = b"1234567812345678"
NATIONAL_SIGNATURES = {*DSTU_SIGNATURES, *GOST_SIGNATURES, SM2_SIGNATURE}
NATIONAL_TABLES = {}


class Unsupported(ValueError):
    pass


def gost_curve(*values):
    return tuple(int(value, 16) for value in values)


GOST_CURVE_CPA = gost_curve(
    "fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffd97",
    "fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffd94", "a6",
    "ffffffffffffffffffffffffffffffff6c611070995ad10045841b09b761b893", "1",
    "8d91e471e0989cda27df505a453f2b7635294f2ddf23e3b122acc99c9e9f1e14")
GOST_CURVE_CPB = gost_curve(
    "8000000000000000000000000000000000000000000000000000000000000c99",
    "8000000000000000000000000000000000000000000000000000000000000c96",
    "3e1af419a269a5f866a7d3c25c3df80ae979259373ff2b182f49d4ce7e1bbc8b",
    "800000000000000000000000000000015f700cfff1a624e5e497161bcc8a198f", "1",
    "3fa8124359f96680b83d1c3eb2c070e5c545c9858d03ecfb744bf8d717717efc")
GOST_CURVE_CPC = gost_curve(
    "9b9f605f5a858107ab1ec85e6b41c8aacf846e86789051d37998f7b9022d759b",
    "9b9f605f5a858107ab1ec85e6b41c8aacf846e86789051d37998f7b9022d7598", "805a",
    "9b9f605f5a858107ab1ec85e6b41c8aa582ca3511eddfb74f02f3a6598980bb9", "0",
    "41ece55743711a8c3cbf3783cd08c0ee4d4dc440d4641a8f366e550dfdb3bb67")
GOST_CURVES = {
    "1.2.643.7.1.2.1.1.1": gost_curve(
        "fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffd97",
        "c2173f1513981673af4892c23035a27ce25e2013bf95aa33b22c656f277e7335",
        "295f9bae7428ed9ccc20e7c359a9d41a22fccd9108e17bf7ba9337a6f8ae9513",
        "400000000000000000000000000000000fd8cddfc87b6635c115af556c360c67",
        "91e38443a5e82c0d880923425712b2bb658b9196932e02c78b2582fe742daa28",
        "32879423ab1a0375895786c4bb46e9565fde0b5344766740af268adb32322e5c"),
    "1.2.643.7.1.2.1.1.2": GOST_CURVE_CPA, "1.2.643.7.1.2.1.1.3": GOST_CURVE_CPB, "1.2.643.7.1.2.1.1.4": GOST_CURVE_CPC,
    "1.2.643.2.2.35.1": GOST_CURVE_CPA, "1.2.643.2.2.35.2": GOST_CURVE_CPB, "1.2.643.2.2.35.3": GOST_CURVE_CPC,
    "1.2.643.2.2.36.0": GOST_CURVE_CPA, "1.2.643.2.2.36.1": GOST_CURVE_CPC,
    "1.2.643.7.1.2.1.2.1": gost_curve(
        "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
        "fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdc7",
        "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
        "fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdc4",
        "e8c2505dedfc86ddc1bd0b2b6667f1da34b82574761cb0e879bd081cfd0b6265"
        "ee3cb090f30d27614cb4574010da90dd862ef9d4ebee4761503190785a71c760",
        "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
        "27e69532f48d89116ff22b8d4e0560609b4b38abfad2b85dcacdb1411f10b275", "3",
        "7503cfe87a836ae3a61b8816e25450e6ce5e1c93acf1abc1778064fdcbefa921"
        "df1626be4fd036e93d75e6a50e3a41e98028fe5fc235f5b889a589cb5215f2a4"),
    "1.2.643.7.1.2.1.2.2": gost_curve(
        "8000000000000000000000000000000000000000000000000000000000000000"
        "000000000000000000000000000000000000000000000000000000000000006f",
        "8000000000000000000000000000000000000000000000000000000000000000"
        "000000000000000000000000000000000000000000000000000000000000006c",
        "687d1b459dc841457e3e06cf6f5e2517b97c7d614af138bcbf85dc806c4b289f"
        "3e965d2db1416d217f8b276fad1ab69c50f78bee1fa3106efb8ccbc7c5140116",
        "8000000000000000000000000000000000000000000000000000000000000001"
        "49a1ec142565a545acfdb77bd9d40cfa8b996712101bea0ec6346c54374f25bd", "2",
        "1a8f7eda389b094c2c071e3647a8940f3c123b697578c213be6dd9e6c8ec7335"
        "dcb228fd1edf4a39152cbcaaf8c0398828041055f94ceeec7e21340780fe41bd"),
    "1.2.643.7.1.2.1.2.3": gost_curve(
        "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
        "fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdc7",
        "dc9203e514a721875485a529d2c722fb187bc8980eb866644de41c68e1430645"
        "46e861c0e2c9edd92ade71f46fcf50ff2ad97f951fda9f2a2eb6546f39689bd3",
        "b4c4ee28cebc6c2c8ac12952cf37f16ac7efb6a9f69f4b57ffda2e4f0de5ade0"
        "38cbc2fff719d2c18de0284b8bfef3b52b8cc7a5f5bf0a3c8d2319a5312557e1",
        "3fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
        "c98cdba46506ab004c33a9ff5147502cc8eda9e7a769a12694623cef47f023ed",
        "e2e31edfc23de7bdebe241ce593ef5de2295b7a9cbaef021d385f7074cea043a"
        "a27272a7ae602bf2a7b9033db9ed3610c6fb85487eae97aac5bc7928c1950148",
        "f5ce40d95b5eb899abbccff5911cb8577939804d6527378b8c108c3d2090ff9b"
        "e18e2d33e3021ed2ef32d85822423b6304f726aa854bae07d0396e9a9addc40f"),
}
SM2_CURVE_PARAMS = gost_curve(
    "fffffffeffffffffffffffffffffffffffffffff00000000ffffffffffffffff",
    "fffffffeffffffffffffffffffffffffffffffff00000000fffffffffffffffc",
    "28e9fa9e9d9f5e344d5a9e4bcf6509a7f39789f515ab8f92ddbcbd414d940e93",
    "fffffffeffffffffffffffffffffffff7203df6b21c6052b53bbf40939d54123",
    "32c4ae2c1f1981195f9904466a39c9948fe30bbff2660be1715a4589334c74c7",
    "bc3736a2f4f6779c59bdcee36b692153d0a9877cc62a474002df32e52139f0a0")
DSTU_CURVES = [
    (163, (7, 6, 3, 0), 1, "5ff6108462a2dc8210ab403925e638a19c1455d21", "400000000000000000002bec12be2262d39bcf14d", 2,
     "2e2f85f5dd74ce983a5c4237229daf8a3f35823be", "3826f008a8c51d7b95284d9d03ff0e00ce2cd723a"),
    (167, (6, 0), 1, "6ee3ceeb230811759f20518a0930f1a4315a827dac", "3fffffffffffffffffffffb12ebcc7d7f29ff7701f", 2,
     "7a1f6653786a68192803910a3d30b2a2018b21cd54", "5f49eb26781c0ec6b8909156d98ed435e45fd59918"),
    (173, (10, 2, 1, 0), 0, "108576c80499db2fc16eddf6853bbb278f6b6fb437d9", "800000000000000000000189b4e67606e3825bb2831",
     4, "4d41a619bcc6eadf0448fa22fad567a9181d37389ca", "10b51cc12849b234c75e6dd2028bf7ff5c1ce0d991a1"),
    (179, (4, 2, 1, 0), 1, "4a6e0856526436f2f88dd07a341e32d04184572beb710", "3ffffffffffffffffffffffb981960435fe5ab64236ef",
     2, "6ba06fe51464b2bd26dc57f48819ba9954667022c7d03", "25fbc363582dcec065080ca8287aaff09788a66dc3a9e"),
    (191, (9, 0), 1, "7bc86e2102902ec4d5890e8b6b4981ff27e0482750fefc03", "40000000000000000000000069a779cac1dabc6788f7474f",
     2, "714114b762f2ff4a7912a6d2ac58b9b5c2fcfe76daeb7129", "29c41e568b77c617efe5902f11db96fa9613cd8d03db08da"),
    (233, (9, 4, 1, 0), 1, "06973b15095675534c7cf7e64a21bd54ef5dd3b8a0326aa936ece454d2c",
     "1000000000000000000000000000013e974e72f8a6922031d2603cfe0d7", 2,
     "3fcda526b6cdf83ba1118df35b3c31761d3545f32728d003eeb25efe96",
     "9ca8b57a934c54deeda9e54a7bbad95e3b2e91c54d32be0b9df96d8d35"),
    (257, (12, 0), 0, "1cef494720115657e18f938d7a7942394ff9425c1458c57861f9eea6adbe3be10",
     "800000000000000000000000000000006759213af182e987d3e17714907d470d", 4,
     "02a29ef207d0e9b6c55cd260b306c7e007ac491ca1b10c62334a9e8dcd8d20fb7",
     "10686d41ff744d4449fccf6d8eea03102e6812c93a9d60b978b702cf156d814ef"),
    (307, (8, 4, 2, 0), 1, "393c7f7d53666b5054b5e6c6d3de94f4296c0c599e2e2e241050df18b6090bdc90186904968bb",
     "3ffffffffffffffffffffffffffffffffffffffc079c2f3825da70d390fbba588d4604022b7b7", 2,
     "216ee8b189d291a0224984c1e92f1d16bf75ccd825a087a239b276d3167743c52c02d6e7232aa",
     "5d9306bacd22b7faeb09d2e049c6e2866c5d1677762a8f2f2dc9a11c7f7be8340ab2237c7f2a0"),
    (367, (21, 0), 1, "43fc8ad242b0b7a6f3d1627ad5654447556b47bf6aa4a64b0c2afe42cadab8f93d92394c79a79755437b56995136",
     "40000000000000000000000000000000000000000000009c300b75a3fa824f22428fd28ce8812245ef44049b2d49", 2,
     "324a6eddd512f08c49a99ae0d3f961197a76413e7be81a400ca681e09639b5fe12e59a109f78bf4a373541b3b9a1",
     "1ab597a5b4477f59e39539007c7f977d1a567b92b043a49c6b61984c3fe3481aaf454cd41ba1f051626442b3c10"),
    (431, (5, 3, 1, 0), 1,
     "03ce10490f6a708fc26dfe8c3d27c4f94e690134d5bff988d8d28aaeaede975936c66bac536b18ae2dc312ca493117daa469c640caf3",
     "3fffffffffffffffffffffffffffffffffffffffffffffffffffffba3175458009a8c0a724f02f81aa8a1fcbaf80d90c7a95110504cf", 2,
     "1a62ba79d98133a16bbae7ed9a8e03c32e0824d57aef72f88986874e5aae49c27bed49a2a95058068426c2171e99fd3b43c5947c857d",
     "70b5e1e14031c1f70bbefe96bdde66f451754b4ca5f48da241f331aa396b8d1839a855c1769b1ea14ba53308b5e2723724e090e02db9"),
]
DSTU_NAMED = {"1.2.804.2.1.1.1.1.3.1.1.2." + str(index): index for index in range(len(DSTU_CURVES))}
EVEN_HEX = str.maketrans("0123456789abcdef", "0101010101010101")


def streebog_tables():
    if "streebog" not in NATIONAL_TABLES:
        rows = [int.from_bytes(STREEBOG_A[8 * i:8 * i + 8], "big") for i in range(64)]

        def linear(value):
            out = 0
            for bit in range(64):
                if value >> bit & 1:
                    out ^= rows[63 - bit]
            return out
        NATIONAL_TABLES["streebog"] = (
            [[linear(STREEBOG_PI[byte] << 8 * k) for byte in range(256)] for k in range(8)],
            [int.from_bytes(STREEBOG_C[64 * i:64 * i + 64], "big") for i in range(12)])
    return NATIONAL_TABLES["streebog"]


def streebog_lps(value, tables):
    data = value.to_bytes(64, "little")
    out = 0
    for j in range(8):
        word = 0
        for k in range(8):
            word ^= tables[k][data[8 * k + j]]
        out |= word << 64 * j
    return out


def streebog_g(tables, constants, counter, state, block):
    key = streebog_lps(state ^ counter, tables)
    value = block
    for constant in constants:
        value = streebog_lps(value ^ key, tables)
        key = streebog_lps(key ^ constant, tables)
    return value ^ key ^ state ^ block


def streebog(data, bits):
    tables, constants = streebog_tables()
    mask = (1 << 512) - 1
    state, counter, total = (0 if bits == 512 else int.from_bytes(b"\x01" * 64, "big")), 0, 0
    data = bytes(data)
    full = len(data) // 64 * 64
    for offset in range(0, full, 64):
        block = int.from_bytes(data[offset:offset + 64], "little")
        state = streebog_g(tables, constants, counter, state, block)
        counter, total = (counter + 512) & mask, (total + block) & mask
    rest = data[full:]
    block = int.from_bytes(rest + b"\x01", "little")
    state = streebog_g(tables, constants, counter, state, block)
    counter, total = (counter + 8 * len(rest)) & mask, (total + block) & mask
    state = streebog_g(tables, constants, 0, state, counter)
    state = streebog_g(tables, constants, 0, state, total)
    return state.to_bytes(64, "little") if bits == 512 else (state >> 256).to_bytes(32, "little")


def gost28147_tables(sbox):
    rows = [[sbox[8 * row + j // 2] >> 4 if j % 2 == 0 else sbox[8 * row + j // 2] & 15 for j in range(16)]
            for row in range(8)]
    tables = []
    for k in range(4):
        table = []
        for byte in range(256):
            value = (rows[2 * k][byte & 15] | rows[2 * k + 1][byte >> 4] << 4) << 8 * k
            table.append((value << 11 | value >> 21) & 0xFFFFFFFF)
        tables.append(table)
    return tables


def gost28147_encrypt(tables, key, block):
    keys = [key >> 32 * i & 0xFFFFFFFF for i in range(8)]
    t0, t1, t2, t3 = tables
    low, high = block & 0xFFFFFFFF, block >> 32
    for subkey in keys * 3 + keys[::-1]:
        value = (low + subkey) & 0xFFFFFFFF
        low, high = high ^ t0[value & 255] ^ t1[value >> 8 & 255] ^ t2[value >> 16 & 255] ^ t3[value >> 24], low
    return high | low << 32


def gost94_permute(value):
    data = value.to_bytes(32, "little")
    return int.from_bytes(bytes(data[8 * (o % 4) + o // 4] for o in range(32)), "little")


def gost94_step(tables, state, block):
    mask64 = (1 << 64) - 1
    shift = lambda x: x >> 64 | ((x ^ x >> 64) & mask64) << 192
    u, v = state, block
    keys = [gost94_permute(u ^ v)]
    for constant in (0, 0xFF00FFFF000000FFFF0000FF00FFFF0000FF00FF00FF00FFFF00FF00FF00FF00, 0):
        u, v = shift(u) ^ constant, shift(shift(v))
        keys.append(gost94_permute(u ^ v))
    mixed = 0
    for i, key in enumerate(keys):
        mixed |= gost28147_encrypt(tables, key, state >> 64 * i & mask64) << 64 * i

    def psi(x, times):
        for _ in range(times):
            feedback = x ^ x >> 16 ^ x >> 32 ^ x >> 48 ^ x >> 192 ^ x >> 240
            x = x >> 16 | (feedback & 0xFFFF) << 240
        return x
    return psi(state ^ psi(block ^ psi(mixed, 12), 1), 61)


def gost34311(data, sbox=DSTU_DKE):
    key = "gost28147:" + bytes(sbox).hex()
    if key not in NATIONAL_TABLES:
        NATIONAL_TABLES[key] = gost28147_tables(bytes(sbox))
    tables, mask = NATIONAL_TABLES[key], (1 << 256) - 1
    data = bytes(data)
    state, total, offset = 0, 0, 0
    while len(data) - offset > 32:
        block = int.from_bytes(data[offset:offset + 32], "little")
        state, total, offset = gost94_step(tables, state, block), (total + block) & mask, offset + 32
    block = int.from_bytes(data[offset:], "little")
    total = (total + block) & mask
    state = gost94_step(tables, state, block)
    state = gost94_step(tables, state, 8 * len(data) & mask)
    return gost94_step(tables, state, total).to_bytes(32, "little")


def gf256_mul(a, b):
    out = 0
    while b:
        if b & 1:
            out ^= a
        a, b = (a << 1) ^ (0x11D if a & 0x80 else 0), b >> 1
    return out


def kupyna_tables():
    if "kupyna" not in NATIONAL_TABLES:
        boxes, row = (KUPYNA_S0, KUPYNA_S1, KUPYNA_S2, KUPYNA_S3), (1, 1, 5, 1, 8, 6, 7, 4)
        NATIONAL_TABLES["kupyna"] = [[sum(gf256_mul(row[(i - r) % 8], boxes[i % 4][byte]) << 8 * r for r in range(8))
                                      for byte in range(256)] for i in range(8)]
    return NATIONAL_TABLES["kupyna"]


def kupyna_mix(columns, tables, shifts):
    count = len(columns)
    return [tables[0][columns[j] & 255] ^ tables[1][columns[(j - shifts[1]) % count] >> 8 & 255]
            ^ tables[2][columns[(j - shifts[2]) % count] >> 16 & 255] ^ tables[3][columns[(j - shifts[3]) % count] >> 24 & 255]
            ^ tables[4][columns[(j - shifts[4]) % count] >> 32 & 255] ^ tables[5][columns[(j - shifts[5]) % count] >> 40 & 255]
            ^ tables[6][columns[(j - shifts[6]) % count] >> 48 & 255] ^ tables[7][columns[(j - shifts[7]) % count] >> 56]
            for j in range(count)]


def kupyna_xor(columns, rounds, tables, shifts):
    for step in range(rounds):
        columns = kupyna_mix([value ^ (j << 4 ^ step) for j, value in enumerate(columns)], tables, shifts)
    return columns


def kupyna_add(columns, rounds, tables, shifts):
    count = len(columns)
    for step in range(rounds):
        columns = kupyna_mix([(value + (0x00F0F0F0F0F0F0F3 ^ ((count - 1 - j) << 4 ^ step) << 56)) & 0xFFFFFFFFFFFFFFFF
                              for j, value in enumerate(columns)], tables, shifts)
    return columns


def kupyna(data, bits):
    tables = kupyna_tables()
    count, rounds = (8, 10) if bits <= 256 else (16, 14)
    shifts, size = (0, 1, 2, 3, 4, 5, 6, 7 if count == 8 else 11), 8 * count
    data = bytes(data)
    data += b"\x80" + bytes((-len(data) - 13) % size) + (8 * (len(data))).to_bytes(12, "little")
    state = [size] + [0] * (count - 1)
    for offset in range(0, len(data), size):
        block = [int.from_bytes(data[offset + 8 * j:offset + 8 * j + 8], "little") for j in range(count)]
        mixed = kupyna_xor([a ^ b for a, b in zip(state, block)], rounds, tables, shifts)
        state = [a ^ b ^ c for a, b, c in zip(mixed, kupyna_add(block, rounds, tables, shifts), state)]
    state = [a ^ b for a, b in zip(kupyna_xor(state, rounds, tables, shifts), state)]
    return b"".join(value.to_bytes(8, "little") for value in state)[-bits // 8:]


def sm3(data):
    rotate = lambda x, n: (x << n | x >> 32 - n) & 0xFFFFFFFF if n % 32 else x
    data = bytes(data)
    length = 8 * len(data)
    data += b"\x80" + bytes((55 - len(data)) % 64) + length.to_bytes(8, "big")
    state = [0x7380166F, 0x4914B2B9, 0x172442D7, 0xDA8A0600, 0xA96F30BC, 0x163138AA, 0xE38DEE4D, 0xB0FB0E4E]
    for offset in range(0, len(data), 64):
        words = [int.from_bytes(data[offset + 4 * i:offset + 4 * i + 4], "big") for i in range(16)]
        for j in range(16, 68):
            x = words[j - 16] ^ words[j - 9] ^ rotate(words[j - 3], 15)
            words.append(x ^ rotate(x, 15) ^ rotate(x, 23) ^ rotate(words[j - 13], 7) ^ words[j - 6])
        a, b, c, d, e, f, g, h = state
        for j in range(64):
            ss1 = rotate((rotate(a, 12) + e + rotate(0x79CC4519 if j < 16 else 0x7A879D8A, j % 32)) & 0xFFFFFFFF, 7)
            ss2 = ss1 ^ rotate(a, 12)
            ff = a ^ b ^ c if j < 16 else (a & b) | (a & c) | (b & c)
            gg = e ^ f ^ g if j < 16 else (e & f) | (~e & g)
            tt1 = (ff + d + ss2 + (words[j] ^ words[j + 4])) & 0xFFFFFFFF
            tt2 = (gg + h + ss1 + words[j]) & 0xFFFFFFFF
            a, b, c, d = tt1, a, rotate(b, 9), c
            e, f, g, h = tt2 ^ rotate(tt2, 9) ^ rotate(tt2, 17), e, rotate(f, 19), g
        state = [x ^ y for x, y in zip(state, (a, b, c, d, e, f, g, h))]
    return b"".join(value.to_bytes(4, "big") for value in state)


def digest(oid, data):
    if oid == GOST34311:
        return gost34311(data)
    if oid in KUPYNA:
        return kupyna(data, KUPYNA[oid])
    if oid in STREEBOG:
        return streebog(data, STREEBOG[oid])
    if oid == SM3:
        return sm3(data)
    raise Unsupported("Unsupported digest algorithm " + str(oid))


def prime_on_curve(curve, point):
    p, a, b = curve[:3]
    x, y = point
    return 0 <= x < p and 0 <= y < p and (y * y - x * x * x - a * x - b) % p == 0


def prime_affine_add(curve, first, second):
    p, a = curve[:2]
    if first is None or second is None:
        return first or second
    (x1, y1), (x2, y2) = first, second
    if x1 == x2 and (y1 + y2) % p == 0:
        return None
    slope = ((3 * x1 * x1 + a) * pow(2 * y1, -1, p) if first == second else (y2 - y1) * pow(x2 - x1, -1, p)) % p
    x3 = (slope * slope - x1 - x2) % p
    return x3, (slope * (x1 - x3) - y1) % p


def prime_double(curve, point):
    p, a = curve[:2]
    x, y, z = point
    if not y:
        return None
    yy, zz = y * y % p, z * z % p
    s, m = 4 * x * yy % p, (3 * x * x + a * zz * zz) % p
    x3 = (m * m - 2 * s) % p
    return x3, (m * (s - x3) - 8 * yy * yy) % p, 2 * y * z % p


def prime_add(curve, point, other):
    p = curve[0]
    if point is None:
        return other[0], other[1], 1
    x1, y1, z1 = point
    zz = z1 * z1 % p
    h, r = (other[0] * zz - x1) % p, (other[1] * zz * z1 - y1) % p
    if not h:
        return prime_double(curve, (other[0], other[1], 1)) if not r else None
    hh = h * h % p
    hhh, v = h * hh % p, x1 * hh % p
    x3 = (r * r - hhh - 2 * v) % p
    return x3, (r * (v - x3) - y1 * hhh) % p, z1 * h % p


def prime_combination(curve, k1, first, k2, second):
    p = curve[0]
    both = prime_affine_add(curve, first, second)
    point = None
    for bit in range(max(k1.bit_length(), k2.bit_length()) - 1, -1, -1):
        if point is not None:
            point = prime_double(curve, point)
        pick = (k1 >> bit & 1, k2 >> bit & 1)
        other = {(1, 0): first, (0, 1): second, (1, 1): both}.get(pick)
        if other is not None:
            point = prime_add(curve, point, other)
    if point is None or not point[2]:
        return None
    inverse = pow(point[2], -1, p)
    return point[0] * inverse * inverse % p, point[1] * inverse * inverse * inverse % p


def gost_verify(curve, key, digest_value, signature):
    p, a, b, q, gx, gy = curve
    half = len(signature) // 2
    s, r = int.from_bytes(signature[:half], "big"), int.from_bytes(signature[half:], "big")
    if len(signature) % 2 or not (0 < r < q and 0 < s < q) or not prime_on_curve(curve, key):
        return False
    e = int.from_bytes(digest_value, "little") % q or 1
    v = pow(e, -1, q)
    point = prime_combination(curve, s * v % q, (gx, gy), -r * v % q, key)
    return point is not None and point[0] % q == r


def sm2_verify(curve, key, message, signature, identity=SM2_DEFAULT_ID):
    p, a, b, n, gx, gy = curve
    r, s = signature
    if not (0 < r < n and 0 < s < n) or not prime_on_curve(curve, key) or len(identity) >= 8192:
        return False
    size = (p.bit_length() + 7) // 8
    z = sm3((8 * len(identity)).to_bytes(2, "big") + identity
            + b"".join(value.to_bytes(size, "big") for value in (a, b, gx, gy, key[0], key[1])))
    e = int.from_bytes(sm3(z + bytes(message)), "big")
    t = (r + s) % n
    if not t:
        return False
    point = prime_combination(curve, s, (gx, gy), t, key)
    return point is not None and (e + point[0]) % n == r


def bin_mul(a, b, field):
    if not a or not b:
        return 0
    spread = lambda x: int("00000000000".join(format(x, "b")), 2)
    lanes = a.bit_length() + b.bit_length() - 1
    product = format(spread(a) * spread(b), "x").zfill(3 * lanes)
    return bin_reduce(int(product[2::3].translate(EVEN_HEX), 2), field)


def bin_square(a, field):
    return bin_reduce(int("0".join(format(a, "b")), 2), field) if a else 0


def bin_reduce(value, field):
    m, low = field
    while value >> m:
        top = value >> m
        value &= (1 << m) - 1
        for exponent in low:
            value ^= top << exponent
    return value


def bin_inverse(a, field):
    m, low = field
    u, v, g1, g2 = a, (1 << m) | sum(1 << e for e in low), 1, 0
    while u != 1:
        shift = u.bit_length() - v.bit_length()
        if shift < 0:
            u, v, g1, g2, shift = v, u, g2, g1, -shift
        u, g1 = u ^ v << shift, g1 ^ g2 << shift
    return bin_reduce(g1, field)


def bin_trace(a, field):
    total, value = 0, a
    for _ in range(field[0]):
        total ^= value
        value = bin_square(value, field)
    return total & 1


def bin_half_trace(a, field):
    total, value = 0, a
    for _ in range((field[0] - 1) // 2 + 1):
        total ^= value
        value = bin_square(bin_square(value, field), field)
    return total


def bin_affine_add(curve, first, second):
    field, a = curve[:2]
    if first is None or second is None:
        return first or second
    (x1, y1), (x2, y2) = first, second
    if x1 == x2:
        if y1 != y2 or not x1:
            return None
        slope = x1 ^ bin_mul(y1, bin_inverse(x1, field), field)
        x3 = bin_square(slope, field) ^ slope ^ a
        return x3, bin_square(x1, field) ^ bin_mul(slope ^ 1, x3, field)
    slope = bin_mul(y1 ^ y2, bin_inverse(x1 ^ x2, field), field)
    x3 = bin_square(slope, field) ^ slope ^ x1 ^ x2 ^ a
    return x3, bin_mul(slope, x1 ^ x3, field) ^ x3 ^ y1


def bin_double(curve, point):
    field, a, b = curve[:3]
    x, y, z = point
    if not x or not z:
        return None
    xx, zz = bin_square(x, field), bin_square(z, field)
    z3 = bin_mul(xx, zz, field)
    bz4 = bin_mul(b, bin_square(zz, field), field)
    x3 = bin_square(xx, field) ^ bz4
    return x3, bin_mul(bz4, z3, field) ^ bin_mul(x3, bin_mul(a, z3, field) ^ bin_square(y, field) ^ bz4, field), z3


def bin_add(curve, point, other):
    field, a = curve[:2]
    x2, y2 = other
    if point is None:
        return x2, y2, 1
    x1, y1, z1 = point
    zz = bin_square(z1, field)
    p = bin_mul(y2, zz, field) ^ y1
    q = bin_mul(x2, z1, field) ^ x1
    if not q:
        return bin_double(curve, (x2, y2, 1)) if not p else None
    c = bin_mul(z1, q, field)
    d = bin_mul(bin_square(q, field), c ^ bin_mul(a, zz, field), field)
    z3 = bin_square(c, field)
    e = bin_mul(p, c, field)
    x3 = bin_square(p, field) ^ d ^ e
    f = x3 ^ bin_mul(x2, z3, field)
    return x3, bin_mul(e ^ z3, f, field) ^ bin_mul(x2 ^ y2, bin_square(z3, field), field), z3


def bin_combination(curve, k1, first, k2, second):
    field = curve[0]
    both = bin_affine_add(curve, first, second)
    point = None
    for bit in range(max(k1.bit_length(), k2.bit_length()) - 1, -1, -1):
        if point is not None:
            point = bin_double(curve, point)
        other = {(1, 0): first, (0, 1): second, (1, 1): both}.get((k1 >> bit & 1, k2 >> bit & 1))
        if other is not None:
            point = bin_add(curve, point, other)
    if point is None or not point[2]:
        return None
    inverse = bin_inverse(point[2], field)
    return bin_mul(point[0], inverse, field), bin_mul(point[1], bin_square(inverse, field), field)


def bin_on_curve(curve, point):
    field, a, b = curve[:3]
    x, y = point
    xx = bin_square(x, field)
    return (x >> field[0] == 0 and y >> field[0] == 0
            and bin_square(y, field) ^ bin_mul(x, y, field) == bin_mul(xx, x ^ a, field) ^ b)


def bin_decompress(curve, value):
    field, a, b = curve[:3]
    if not value or value >> field[0]:
        return None
    x = value & ~1
    if bin_trace(x, field) != bin_trace(a, field):
        x ^= 1
    if not x:
        return None
    w = bin_mul(x, bin_square(x, field), field) ^ bin_mul(a, bin_square(x, field), field) ^ b
    v = bin_mul(w, bin_inverse(bin_square(x, field), field), field)
    z = bin_half_trace(v, field)
    if bin_square(z, field) ^ z != v:
        return None
    if bin_trace(z, field) != value & 1:
        z ^= 1
    return x, bin_mul(z, x, field)


def dstu_curve(index):
    m, low, a, b, n, cofactor, x, y = DSTU_CURVES[index]
    return (m, low), a, int(b, 16), int(n, 16), (int(x, 16), int(y, 16)), cofactor


def dstu_verify(curve, key, digest_value, signature, order="little"):
    field, a, b, n, base = curve[:5]
    size = n.bit_length()
    if len(signature) % 2 or 16 * len(signature) < 4 * size or key is None or not bin_on_curve(curve, key):
        return False
    whole, half = int.from_bytes(signature, order), 4 * len(signature)
    r, s = whole & ((1 << half) - 1), whole >> half
    if not (0 < r < n and 0 < s < n):
        return False
    if bin_combination(curve, n, key, 0, key) is not None:
        return False
    h = int.from_bytes(digest_value, "little") & ((1 << field[0]) - 1) or 1
    point = bin_combination(curve, s, base, r, key)
    return point is not None and bin_mul(h, point[0], field) & ((1 << size - 1) - 1) == r


def dstu_parameters(data, start, end, order):
    items = children(data, start, end)
    if not 1 <= len(items) <= 2 or len(items) == 2 and (items[1][0] != 0x04 or items[1][3] - items[1][2] != 64):
        raise ValueError("Malformed DSTU 4145 parameters")
    sbox = data[items[1][2]:items[1][3]] if len(items) == 2 else DSTU_DKE
    if items[0][0] == 0x06:
        name = oid(data, *items[0][2:])
        if name not in DSTU_NAMED:
            raise Unsupported("Unsupported DSTU 4145 curve " + name)
        return dstu_curve(DSTU_NAMED[name]), sbox
    if items[0][0] != 0x30:
        raise ValueError("Malformed DSTU 4145 parameters")
    fields = children(data, items[0][2], items[0][3])
    if fields and fields[0][0] == 0xA0:
        if data[fields[0][2]:fields[0][3]] != b"\x02\x01\x00":
            raise Unsupported("Unsupported DSTU 4145 parameter version")
        fields = fields[1:]
    if [tag for tag, *_ in fields] != [0x30, 0x02, 0x04, 0x02, 0x04]:
        raise ValueError("Malformed DSTU 4145 parameters")
    number = lambda item: int.from_bytes(data[item[2]:item[3]], "big", signed=True)
    basis = children(data, fields[0][2], fields[0][3])
    if len(basis) != 2 or basis[0][0] != 0x02 or basis[1][0] not in (0x02, 0x30):
        raise ValueError("Malformed DSTU 4145 parameters")
    exponents = [basis[1]] if basis[1][0] == 0x02 else children(data, basis[1][2], basis[1][3])
    field = number(basis[0]), tuple(sorted((number(item) for item in exponents), reverse=True)) + (0,)
    a, b, n = number(fields[1]), int.from_bytes(data[fields[2][2]:fields[2][3]], order), number(fields[3])
    for index, known in enumerate(DSTU_CURVES):
        curve = dstu_curve(index)
        if curve[:4] == (field, a, b, n):
            base = bin_decompress(curve, int.from_bytes(data[fields[4][2]:fields[4][3]], order))
            if base is None or base != curve[4] and bin_combination(curve, n, base, 0, base) is not None:
                raise ValueError("The DSTU 4145 base point is not a point of the curve's prime order")
            return (field, a, b, n, base, curve[5]), sbox
    raise Unsupported("Unsupported DSTU 4145 curve parameters")


def public_key(spki):
    tag, start, end = der(spki, 0)
    parts = children(spki, start, end) if tag == 0x30 and end == len(spki) else []
    if len(parts) != 2 or parts[0][0] != 0x30 or parts[1][0] != 0x03 or spki[parts[1][2]] != 0:
        raise ValueError("Malformed public key")
    algorithm = children(spki, parts[0][2], parts[0][3])
    if not algorithm or algorithm[0][0] != 0x06:
        raise ValueError("Malformed public key")
    name, bits = oid(spki, *algorithm[0][2:]), spki[parts[1][2] + 1:parts[1][3]]
    params = algorithm[1] if len(algorithm) == 2 else None
    if name in DSTU_KEYS or name in GOST_KEYS:
        if params is None or params[0] != 0x30:
            raise ValueError("Malformed public key parameters")
        inner = der(bits, 0)
        if inner[0] != 0x04 or inner[2] != len(bits):
            raise ValueError("Malformed public key")
        value = bits[inner[1]:]
    if name in DSTU_KEYS:
        order = DSTU_KEYS[name]
        curve, sbox = dstu_parameters(spki, params[2], params[3], order)
        point = bin_decompress(curve, int.from_bytes(value, order))
        if point is None:
            raise ValueError("The DSTU 4145 public key is not a point of the curve")
        return "dstu", curve, point, sbox
    if name in GOST_KEYS:
        size, sets = GOST_KEYS[name], children(spki, params[2], params[3])
        if not sets or sets[0][0] != 0x06:
            raise ValueError("Malformed public key parameters")
        curve = GOST_CURVES.get(oid(spki, *sets[0][2:]))
        if curve is None:
            raise Unsupported("Unsupported GOST R 34.10-2012 parameter set " + oid(spki, *sets[0][2:]))
        if len(value) != 2 * size or (curve[0].bit_length() + 7) // 8 != size:
            raise ValueError("The GOST R 34.10-2012 key length does not match its parameters")
        return "gost", curve, (int.from_bytes(value[:size], "little"), int.from_bytes(value[size:], "little")), size
    if name == EC_PUBLIC_KEY and params is not None and params[0] == 0x06 and oid(spki, *params[2:]) == SM2_CURVE:
        if len(bits) != 65 or bits[0] != 4:
            raise Unsupported("Only uncompressed SM2 public keys are supported")
        return "sm2", SM2_CURVE_PARAMS, (int.from_bytes(bits[1:33], "big"), int.from_bytes(bits[33:], "big"))
    raise Unsupported("Unsupported public key algorithm " + name)


def sm2_signature(signature):
    tag, start, end = der(signature, 0)
    values = children(signature, start, end) if tag == 0x30 and end == len(signature) else []
    if len(values) != 2 or any(item[0] != 0x02 or signature[item[2]] & 0x80 for item in values):
        raise ValueError("Malformed SM2 signature")
    return tuple(int.from_bytes(signature[item[2]:item[3]], "big") for item in values)


def verify(spki_der, signature_algorithm_oid, signature, message):
    if signature_algorithm_oid not in NATIONAL_SIGNATURES:
        raise Unsupported("Unsupported signature algorithm " + str(signature_algorithm_oid))
    try:
        key, signature, message = public_key(bytes(spki_der)), bytes(signature), bytes(message)
        if signature_algorithm_oid in DSTU_SIGNATURES:
            order, hashing = DSTU_SIGNATURES[signature_algorithm_oid]
            if key[0] != "dstu":
                return False
            value = gost34311(message, key[3]) if hashing == GOST34311 else digest(hashing, message)
            return dstu_verify(key[1], key[2], value, signature, order)
        if signature_algorithm_oid in GOST_SIGNATURES:
            size, hashing = GOST_SIGNATURES[signature_algorithm_oid]
            if key[0] != "gost" or key[3] != size or len(signature) != 2 * size:
                return False
            return gost_verify(key[1], key[2], digest(hashing, message), signature)
        return key[0] == "sm2" and sm2_verify(key[1], key[2], message, sm2_signature(signature))
    except Unsupported:
        raise
    except (ValueError, IndexError, TypeError, ZeroDivisionError):
        return False


def certificate_fields(data):
    tag, start, end = der(data, 0)
    parts = children(data, start, end) if tag == 0x30 and end == len(data) else []
    if len(parts) != 3 or parts[0][0] != 0x30 or parts[1][0] != 0x30 or parts[2][0] != 0x03:
        raise ValueError("Malformed signed structure")
    algorithm = children(data, parts[1][2], parts[1][3])
    if not algorithm or algorithm[0][0] != 0x06 or data[parts[2][2]] != 0:
        raise ValueError("Malformed signed structure")
    return data[parts[0][1]:parts[0][3]], oid(data, *algorithm[0][2:]), data[parts[2][2] + 1:parts[2][3]]


def tbs_key(tbs):
    _, start, end = der(tbs, 0)
    items = children(tbs, start, end)
    index = 6 if items and items[0][0] == 0xA0 else 5
    if len(items) <= index or items[index][0] != 0x30:
        raise ValueError("Malformed certificate")
    return tbs[items[index][1]:items[index][3]]


def signed_value(spki, algorithm, value, tbs):
    if algorithm not in NATIONAL_SIGNATURES:
        raise Unsupported("Unsupported signature algorithm " + str(algorithm))
    if algorithm in DSTU_SIGNATURES:
        try:
            tag, start, end = der(value, 0)
        except (ValueError, IndexError):
            return False
        if tag != 0x04 or end != len(value):
            return False
        value = value[start:end]
    return verify(spki, algorithm, value, tbs)


def signed_by(data, issuer):
    try:
        tbs, algorithm, value = certificate_fields(bytes(data))
        key = tbs_key(certificate_fields(bytes(issuer))[0])
    except Unsupported:
        raise
    except (ValueError, IndexError):
        return False
    return signed_value(key, algorithm, value, tbs)
QUALIFIED_TSU = {
    "8751fca3d49938f02aaea3d69983adf3d9f324447b4c00b817c3900198c0fbfd": "EC1 TSU 2021",
    "3917e4995093954bc162568c7188c00a222023166824480e8f84a4e1f3441dc1": "EC2 TSU 2021",
    "61726c187889a606dda86821a1faf3c5ff5f4a116254a2325893655c7e45f64f": "TSU 202301",
    "e69a32ea707c71c1633f7c9cbfc60f902c50081d97473163ebf7098d5df36f30": "TSU 202302",
}
QUALIFIED_PROVIDER = "FPS Policy and Support - BOSA, Kingdom of Belgium"
QUALIFIED_LIST = "https://tsl.belgium.be/tsl-be.xml"
QC_STATEMENTS, QC_COMPLIANCE = "1.3.6.1.5.5.7.1.3", bytes.fromhex("0604008e460101")


def der(data, offset):
    if offset < 0 or offset + 2 > len(data):
        raise ValueError("Truncated DER")
    tag, length, start = data[offset], data[offset + 1], offset + 2
    if length & 0x80:
        count = length & 0x7F
        if not 1 <= count <= 4:
            raise ValueError("Unsupported DER length")
        if start + count > len(data):
            raise ValueError("Truncated DER")
        length, start = int.from_bytes(data[start:start + count], "big"), start + count
    if start + length > len(data):
        raise ValueError("Truncated DER")
    return tag, start, start + length


def children(data, start, end):
    found, offset = [], start
    while offset < end:
        tag, value_start, value_end = der(data, offset)
        if value_end > end:
            raise ValueError("Truncated DER")
        found.append((tag, offset, value_start, value_end))
        offset = value_end
    return found


def oid(data, start, end):
    parts, value = [], 0
    for byte in data[start:end]:
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            parts.append(value)
            value = 0
    if not parts:
        raise ValueError("Empty object identifier")
    first = min(parts[0] // 40, 2)
    return ".".join(map(str, [first, parts[0] - 40 * first] + parts[1:]))


SIGNED_DATA, TST_INFO = "1.2.840.113549.1.7.2", "1.2.840.113549.1.9.16.1.4"
CONTENT_TYPE, MESSAGE_DIGEST = "1.2.840.113549.1.9.3", "1.2.840.113549.1.9.4"
SIGNING_CERTIFICATE, SIGNING_CERTIFICATE_V2 = "1.2.840.113549.1.9.16.2.12", "1.2.840.113549.1.9.16.2.47"
DIGESTS = {"2.16.840.1.101.3.4.2.1": hashes.SHA256, "2.16.840.1.101.3.4.2.2": hashes.SHA384,
           "2.16.840.1.101.3.4.2.3": hashes.SHA512}
RSA_SIGNATURES = {"1.2.840.113549.1.1.1": None, "1.2.840.113549.1.1.11": hashes.SHA256,
                  "1.2.840.113549.1.1.12": hashes.SHA384, "1.2.840.113549.1.1.13": hashes.SHA512}
ECDSA_SIGNATURES = {"1.2.840.10045.4.3.2": hashes.SHA256, "1.2.840.10045.4.3.3": hashes.SHA384,
                    "1.2.840.10045.4.3.4": hashes.SHA512}


def timestamp_token(reply):
    tag, start, end = der(reply, 0)
    if tag != 0x30 or end != len(reply):
        raise ValueError("Not an RFC 3161 timestamp reply")
    parts = children(reply, start, end)
    status_info = children(reply, parts[0][2], parts[0][3]) if parts and parts[0][0] == 0x30 else []
    if not status_info or status_info[0][0] != 0x02:
        raise ValueError("Not an RFC 3161 timestamp reply")
    status = int.from_bytes(reply[status_info[0][2]:status_info[0][3]], "big")
    if status not in (0, 1):
        raise ValueError("The timestamp authority refused the request (status " + str(status) + ")")
    if len(parts) != 2 or parts[1][0] != 0x30:
        raise ValueError("The timestamp reply carries no token")
    content = children(reply, parts[1][2], parts[1][3])
    if len(content) != 2 or content[0][0] != 0x06 or oid(reply, *content[0][2:]) != SIGNED_DATA or content[1][0] != 0xA0:
        raise ValueError("The timestamp token is not signed data")
    signed_tag, signed_start, signed_end = der(reply, content[1][2])
    signed = children(reply, signed_start, signed_end) if signed_tag == 0x30 else []
    if len(signed) < 4 or signed[2][0] != 0x30 or signed[-1][0] != 0x31:
        raise ValueError("The timestamp token is not signed data")
    encapsulated = children(reply, signed[2][2], signed[2][3])
    if len(encapsulated) != 2 or oid(reply, *encapsulated[0][2:]) != TST_INFO or encapsulated[1][0] != 0xA0:
        raise ValueError("The timestamp token does not hold a TSTInfo")
    info_tag, info_start, info_end = der(reply, encapsulated[1][2])
    if info_tag != 0x04:
        raise ValueError("The timestamp token does not hold a TSTInfo")
    certificates = []
    for tag, _, value_start, value_end in signed[3:-1]:
        if tag == 0xA0:
            certificates += [reply[offset:stop] for _, offset, _, stop in children(reply, value_start, value_end)]
    signers = children(reply, signed[-1][2], signed[-1][3])
    if len(signers) != 1:
        raise ValueError("The timestamp token must have exactly one signer")
    return {"status": status, "tst": reply[info_start:info_end], "certificates": certificates,
            "signer": signers[0], "reply": reply}


def generalized_time(raw):
    found = re.fullmatch(rb"(\d{14})(?:\.\d{1,6})?Z", raw)
    if not found:
        raise ValueError("The timestamp time is not a UTC GeneralizedTime")
    return datetime.strptime(found[1].decode(), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def tst_info(tst):
    tag, start, end = der(tst, 0)
    items = children(tst, start, end) if tag == 0x30 and end == len(tst) else []
    if len(items) < 5 or [t for t, *_ in items[:5]] != [0x02, 0x06, 0x30, 0x02, 0x18]:
        raise ValueError("Malformed TSTInfo")
    imprint = children(tst, items[2][2], items[2][3])
    algorithm = children(tst, imprint[0][2], imprint[0][3])
    if len(imprint) != 2 or imprint[1][0] != 0x04 or not algorithm or algorithm[0][0] != 0x06:
        raise ValueError("Malformed TSTInfo")
    nonce = next((int.from_bytes(tst[s:e], "big", signed=True) for t, _, s, e in items[5:] if t == 0x02), None)
    return {"algorithm": oid(tst, *algorithm[0][2:]), "hash": tst[imprint[1][2]:imprint[1][3]],
            "time": generalized_time(tst[items[4][2]:items[4][3]]), "nonce": nonce}


def timestamp_query(query):
    """Hash algorithm, hash and nonce of a stored RFC 3161 request; every field is checked, not only the nonce."""
    tag, start, end = der(query, 0)
    items = children(query, start, end) if tag == 0x30 and end == len(query) else []
    if len(items) < 2 or items[0][0] != 0x02 or query[items[0][2]:items[0][3]] != b"\x01" or items[1][0] != 0x30:
        raise ValueError("The stored timestamp request is malformed")
    imprint = children(query, items[1][2], items[1][3])
    algorithm = children(query, imprint[0][2], imprint[0][3]) if imprint and imprint[0][0] == 0x30 else []
    if (len(imprint) != 2 or imprint[1][0] != 0x04 or not 1 <= len(algorithm) <= 2 or algorithm[0][0] != 0x06
            or algorithm[1:] and (algorithm[1][0] != 0x05 or algorithm[1][2] != algorithm[1][3])):
        raise ValueError("The stored timestamp request is malformed")
    nonce, order, position = None, (0x06, 0x02, 0x01, 0xA0), 0
    for tag, _, value_start, value_end in items[2:]:
        if tag not in order[position:]:
            raise ValueError("The stored timestamp request is malformed")
        position = order.index(tag) + 1
        if tag == 0x02:
            nonce = int.from_bytes(query[value_start:value_end], "big", signed=True)
    return {"algorithm": oid(query, *algorithm[0][2:]), "hash": query[imprint[1][2]:imprint[1][3]], "nonce": nonce}


def query_nonce(query):
    return timestamp_query(query)["nonce"]


def timestamp_reply_summary(reply, digest, query=None, data=None):
    token = timestamp_token(reply)
    info = tst_info(token["tst"])
    expected = digest if info["algorithm"] == "2.16.840.1.101.3.4.2.1" else (
        hashed(info["algorithm"], data) if data is not None and info["algorithm"] in DIGEST_NAMES else None)
    if expected is None or info["hash"] != expected:
        raise ValueError("The timestamp does not cover this checkpoint")
    if query is not None:
        asked = timestamp_query(query)
        if (asked["algorithm"], asked["hash"]) != (info["algorithm"], info["hash"]):
            raise ValueError("The stored timestamp request asks for another hash than the timestamp covers")
        if info["nonce"] != asked["nonce"]:
            raise ValueError("The timestamp nonce differs from the request")
    return {"status": token["status"], "time": info["time"].strftime("%Y-%m-%dT%H:%M:%SZ")}


def signed_attributes(reply, start, end):
    found = {}
    for _, _, s, e in children(reply, start, end):
        parts = children(reply, s, e)
        if len(parts) != 2 or parts[0][0] != 0x06 or parts[1][0] != 0x31:
            raise ValueError("Malformed signed attribute")
        kind, values = parts
        name = oid(reply, *kind[2:])
        if name in found:
            raise ValueError("Repeated signed attribute")
        found[name] = children(reply, values[2], values[3])
    return found


def hashed(algorithm, data):
    if isinstance(algorithm, str):
        if algorithm in DIGEST_NAMES:
            return digest(algorithm, data)
        algorithm = DIGESTS[algorithm]
    hasher = hashes.Hash(algorithm())
    hasher.update(data)
    return hasher.finalize()


def certificate_fingerprint(algorithm, data):
    if isinstance(algorithm, str):
        return digest(algorithm, data)
    return x509.load_der_x509_certificate(data).fingerprint(algorithm())


def issued_by(certificate, issuer):
    method = certificate.signature_algorithm_oid.dotted_string
    if method not in NATIONAL_SIGNATURES:
        return certificate.verify_directly_issued_by(issuer)
    if certificate.issuer != issuer.subject:
        raise ValueError("The certificate names a different issuer")
    if not signed_value(tbs_key(issuer.tbs_certificate_bytes), method, certificate.signature,
                        certificate.tbs_certificate_bytes):
        raise InvalidSignature()


def signing_certificate_hash(reply, attributes):
    if SIGNING_CERTIFICATE_V2 in attributes:
        name, default = SIGNING_CERTIFICATE_V2, hashes.SHA256
    elif SIGNING_CERTIFICATE in attributes:
        name, default = SIGNING_CERTIFICATE, hashes.SHA1
    else:
        raise ValueError("The timestamp does not name its signing certificate")
    value = attributes[name][0]
    certificates = children(reply, value[2], value[3])
    first = children(reply, certificates[0][2], certificates[0][3])[0]
    identifiers = children(reply, first[2], first[3])
    algorithm = default
    if identifiers[0][0] == 0x30:
        algorithm = oid(reply, *children(reply, identifiers[0][2], identifiers[0][3])[0][2:])
        algorithm = DIGESTS.get(algorithm) or (algorithm if algorithm in DIGEST_NAMES else None)
        identifiers = identifiers[1:]
    if algorithm is None or identifiers[0][0] != 0x04:
        raise ValueError("Unsupported signing certificate reference")
    reference = DIGEST_NAMES[algorithm] if isinstance(algorithm, str) else algorithm().name
    return algorithm, reply[identifiers[0][2]:identifiers[0][3]], reference


def certificate_reference_details(algorithm):
    warning = ("The timestamp names its signing certificate by SHA-1 (RFC 2634 SigningCertificate); "
               "prefer authorities that return SigningCertificateV2")
    return {"certificate_reference": algorithm, "warnings": [warning] if algorithm == "sha1" else []}


def timestamp_certificate_reference(reply):
    token = timestamp_token(reply)
    _, _, start, end = token["signer"]
    items = children(reply, start, end)
    attributes = signed_attributes(reply, items[3][2], items[3][3])
    _, _, algorithm = signing_certificate_hash(reply, attributes)
    return certificate_reference_details(algorithm)


def pss_algorithm(data, item):
    parts = children(data, *item[2:])
    if item[0] != 0x30 or len(parts) not in (1, 2) or parts[0][0] != 0x06:
        raise ValueError("Malformed timestamp AlgorithmIdentifier")
    encoded = data[parts[0][2]:parts[0][3]]
    if not encoded or encoded[-1] & 128 or any(b == 128 and (i == 0 or not encoded[i-1] & 128)
                                               for i, b in enumerate(encoded)):
        raise ValueError("Malformed timestamp algorithm OID")
    return oid(data, *parts[0][2:]), parts[1] if len(parts) == 2 else None


def timestamp_pss_parameters(data, params):
    if params is None or params[0] != 0x30:
        raise ValueError("Missing timestamp RSASSA-PSS parameters")
    sha1 = "1.3.14.3.2.26"
    digest_oid = mask_oid = sha1
    salt, previous = 20, 0x9F
    for tag, _, start, end in children(data, *params[2:]):
        inner = children(data, start, end)
        if not previous < tag <= 0xA3 or len(inner) != 1:
            raise ValueError("Malformed timestamp RSASSA-PSS parameters")
        previous = tag
        if tag in (0xA0, 0xA1):
            alg, param = pss_algorithm(data, inner[0])
            if tag == 0xA1:
                if alg != "1.2.840.113549.1.1.8" or param is None:
                    raise ValueError("Unsupported timestamp RSASSA-PSS mask generation algorithm")
                alg, param = pss_algorithm(data, param)
            if param is not None and data[param[1]:param[3]] != b"\x05\x00":
                raise ValueError("Malformed timestamp RSASSA-PSS hash parameters")
            if tag == 0xA0:
                digest_oid = alg
            else:
                mask_oid = alg
        else:
            value = data[inner[0][2]:inner[0][3]]
            if (inner[0][0] != 0x02 or not value or value[0] & 128
                    or len(value) > 1 and value[0] == 0 and value[1] < 128):
                raise ValueError("Malformed timestamp RSASSA-PSS integer")
            number = int.from_bytes(value, "big")
            if tag == 0xA2:
                salt = number
            elif number != 1:
                raise ValueError("Unsupported timestamp RSASSA-PSS trailer")
    return digest_oid, mask_oid, salt


def verify_timestamp_pss(reply, algorithm, signer, key, signature, signed, content_digest):
    _, params = pss_algorithm(reply, algorithm)
    digest_oid, mask_oid, salt = timestamp_pss_parameters(reply, params)
    if digest_oid != content_digest or digest_oid not in DIGESTS or mask_oid not in DIGESTS:
        raise ValueError("Unsupported or mismatched timestamp RSASSA-PSS hash")
    spki = tbs_key(signer.tbs_certificate_bytes)
    _, start, end = der(spki, 0)
    key_oid, key_params = pss_algorithm(spki, children(spki, start, end)[0])
    if key_oid == "1.2.840.113549.1.1.10" and key_params is not None:
        required_hash, required_mask, minimum_salt = timestamp_pss_parameters(spki, key_params)
        if (digest_oid, mask_oid) != (required_hash, required_mask) or salt < minimum_salt:
            raise ValueError("Timestamp signature violates RSASSA-PSS public key restrictions")
    algorithm_hash = DIGESTS[digest_oid]()
    if salt > padding.calculate_max_pss_salt_length(key, algorithm_hash):
        raise ValueError("Invalid timestamp RSASSA-PSS salt length")
    key.verify(signature, signed, padding.PSS(padding.MGF1(DIGESTS[mask_oid]()), salt), algorithm_hash)


def timestamp_dns_name(value):
    labels = value.lower().split(".")
    if len(value) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                   for label in labels):
        raise ValueError("Invalid DNS name in timestamp certificate path")
    return ".".join(labels)


def timestamp_rdn(rdn):
    import stringprep
    import unicodedata
    case_ignore = {
        x509.NameOID.COMMON_NAME, x509.NameOID.COUNTRY_NAME, x509.NameOID.LOCALITY_NAME,
        x509.NameOID.STATE_OR_PROVINCE_NAME, x509.NameOID.STREET_ADDRESS, x509.NameOID.ORGANIZATION_NAME,
        x509.NameOID.ORGANIZATIONAL_UNIT_NAME, x509.NameOID.SERIAL_NUMBER, x509.NameOID.SURNAME,
        x509.NameOID.GIVEN_NAME, x509.NameOID.TITLE, x509.NameOID.PSEUDONYM, x509.NameOID.DOMAIN_COMPONENT,
        x509.NameOID.EMAIL_ADDRESS, x509.NameOID.USER_ID, x509.NameOID.GENERATION_QUALIFIER,
        x509.NameOID.DN_QUALIFIER, x509.NameOID.INITIALS,
    }
    def prepare(attr):
        value = attr.value
        if not isinstance(value, str) or attr.oid not in case_ignore:
            raise ValueError("Unsupported directory attribute in timestamp name constraints")
        mapped = "".join(" " if stringprep.in_table_c12(c) else c for c in value if not stringprep.in_table_b1(c))
        folded = unicodedata.normalize("NFKC", mapped).casefold()
        return attr.oid.dotted_string, " ".join(unicodedata.normalize("NFKC", folded).split())
    return sorted(prepare(attr) for attr in rdn)


def timestamp_subtree(name, constraint):
    from ipaddress import ip_address, IPv4Address, IPv6Address, IPv4Network, IPv6Network
    from urllib.parse import urlsplit
    value, base = name.value, constraint.value
    if isinstance(name, x509.DirectoryName):
        return (len(value.rdns) >= len(base.rdns)
                and all(a == b or timestamp_rdn(a) == timestamp_rdn(b) for a, b in zip(value.rdns, base.rdns)))
    if isinstance(name, x509.IPAddress):
        if not isinstance(value, (IPv4Address, IPv6Address)) or not isinstance(base, (IPv4Network, IPv6Network)):
            raise ValueError("Invalid IP address in timestamp name constraints")
        return value in base
    if isinstance(name, x509.RFC822Name):
        local, sep, value = value.rpartition("@")
        if not sep or not local:
            raise ValueError("Invalid mailbox in timestamp certificate")
        if "@" in base:
            expected, _, domain = base.rpartition("@")
            return timestamp_dns_name(value) == timestamp_dns_name(domain) and local == expected
    elif isinstance(name, x509.UniformResourceIdentifier):
        uri = urlsplit(value)
        if not uri.scheme or not uri.hostname:
            raise ValueError("Timestamp URI name constraint requires a DNS host")
        value = uri.hostname
        try:
            ip_address(value)
        except ValueError:
            pass
        else:
            raise ValueError("Timestamp URI name constraint requires a DNS host")
    host = timestamp_dns_name(value)
    if base.startswith("."):
        return host.endswith("." + timestamp_dns_name(base[1:]))
    domain = timestamp_dns_name(base)
    return host == domain or isinstance(name, x509.DNSName) and host.endswith("." + domain)


def timestamp_name_constraints(constraints, below):
    from ipaddress import IPv4Network, IPv6Network
    supported = (x509.DirectoryName, x509.DNSName, x509.IPAddress, x509.RFC822Name, x509.UniformResourceIdentifier)
    permitted, excluded = constraints.permitted_subtrees or [], constraints.excluded_subtrees or []
    if (not below or not (permitted or excluded) or constraints.permitted_subtrees == []
            or constraints.excluded_subtrees == []):
        raise ValueError("Invalid timestamp CA name constraints")
    for base in [*permitted, *excluded]:
        if not isinstance(base, supported):
            raise ValueError("Unsupported general name in timestamp CA name constraints")
        if isinstance(base, x509.IPAddress):
            if not isinstance(base.value, (IPv4Network, IPv6Network)):
                raise ValueError("Invalid timestamp CA IP subnet")
        elif not isinstance(base, x509.DirectoryName):
            domain = base.value
            if isinstance(base, x509.RFC822Name) and "@" in domain:
                local, _, domain = domain.rpartition("@")
                if not local or domain.startswith("."):
                    raise ValueError("Invalid mailbox in timestamp CA name constraints")
            timestamp_dns_name(domain.removeprefix("."))
    for index, cert in enumerate(below):
        if index and cert.subject == cert.issuer:
            continue
        names = [x509.DirectoryName(cert.subject)] if cert.subject.rdns else []
        try:
            names.extend(cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value)
        except x509.ExtensionNotFound:
            names.extend(x509.RFC822Name(a.value) for a in cert.subject.get_attributes_for_oid(x509.NameOID.EMAIL_ADDRESS))
        for name in names:
            allowed = [base for base in permitted if type(base) is type(name)]
            if (any(timestamp_subtree(name, base) for base in excluded if type(base) is type(name))
                    or allowed and not any(timestamp_subtree(name, base) for base in allowed)):
                raise ValueError("A timestamp certificate is outside its CA name constraints")


def check_timestamp_extension_encoding(certificate, extension):
    tbs = certificate.tbs_certificate_bytes
    _, start, end = der(tbs, 0)
    for tag, _, start, end in children(tbs, start, end):
        if tag != 0xA3:
            continue
        sequence, = children(tbs, start, end)
        for entry in children(tbs, *sequence[2:]):
            fields = children(tbs, *entry[2:])
            if oid(tbs, *fields[0][2:]) == extension.oid.dotted_string:
                original = tbs[fields[-1][2]:fields[-1][3]]
                if original != extension.value.public_bytes():
                    raise ValueError("Unsupported parameters in timestamp certificate extension " + extension.oid.dotted_string)
                return
    raise ValueError("Missing timestamp certificate extension")


def timestamp_signature(reply, roots, *, include_reference=False, intermediates=()):
    try:
        return checked_timestamp_signature(reply, roots, include_reference=include_reference, intermediates=intermediates)
    except x509.UnsupportedGeneralNameType as exc:
        raise ValueError("Unsupported general name in timestamp certificate") from exc


def checked_timestamp_signature(reply, roots, *, include_reference, intermediates):
    token = timestamp_token(reply)
    when = tst_info(token["tst"])["time"]
    _, _, start, end = token["signer"]
    items = children(reply, start, end)
    if len(items) < 6 or items[3][0] != 0xA0 or items[4][0] != 0x30 or items[5][0] != 0x04:
        raise ValueError("The timestamp signer has no signed attributes")
    content_digest = oid(reply, *children(reply, items[2][2], items[2][3])[0][2:])
    if content_digest not in DIGESTS and content_digest not in DIGEST_NAMES:
        raise ValueError("Unsupported timestamp digest algorithm")
    attributes = signed_attributes(reply, items[3][2], items[3][3])
    content_type, message_digest = attributes.get(CONTENT_TYPE), attributes.get(MESSAGE_DIGEST)
    if not content_type or oid(reply, *content_type[0][2:]) != TST_INFO:
        raise ValueError("The signed attributes do not describe a TSTInfo")
    if not message_digest or reply[message_digest[0][2]:message_digest[0][3]] != hashed(content_digest, token["tst"]):
        raise ValueError("The signature does not cover this TSTInfo")
    algorithm, named, reference = signing_certificate_hash(reply, attributes)
    raw = {}
    for data in token["certificates"]:
        raw[data] = x509.load_der_x509_certificate(data)
    signer_data = None
    for data in raw:
        if certificate_fingerprint(algorithm, data) == named:
            signer_data = data
    if signer_data is None:
        raise ValueError("The reply does not carry the certificate the signature names")
    signer = raw[signer_data]
    try:
        usage = signer.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
    except x509.ExtensionNotFound:
        usage = None
    if not usage or not usage.critical or list(usage.value) != [x509.oid.ExtendedKeyUsageOID.TIME_STAMPING]:
        raise ValueError("The signing certificate is not for time stamping only")
    signed = b"\x31" + reply[items[3][1] + 1:items[3][3]]
    signature = reply[items[5][2]:items[5][3]]
    method = oid(reply, *children(reply, items[4][2], items[4][3])[0][2:])
    if method in NATIONAL_SIGNATURES:
        if not verify(tbs_key(signer.tbs_certificate_bytes), method, signature, signed):
            raise ValueError("The timestamp signature is invalid")
    else:
        try:
            key = signer.public_key()
        except UnsupportedAlgorithm:
            raise ValueError("Unsupported timestamp signature algorithm " + method) from None
        try:
            if isinstance(key, rsa.RSAPublicKey) and method in RSA_SIGNATURES and (
                    RSA_SIGNATURES[method] or content_digest in DIGESTS):
                key.verify(signature, signed, padding.PKCS1v15(), (RSA_SIGNATURES[method] or DIGESTS[content_digest])())
            elif isinstance(key, rsa.RSAPublicKey) and method == "1.2.840.113549.1.1.10":
                verify_timestamp_pss(reply, items[4], signer, key, signature, signed, content_digest)
            elif isinstance(key, ec.EllipticCurvePublicKey) and method in ECDSA_SIGNATURES:
                key.verify(signature, signed, ec.ECDSA(ECDSA_SIGNATURES[method]()))
            else:
                raise ValueError("Unsupported timestamp signature algorithm " + method)
        except InvalidSignature:
            raise ValueError("The timestamp signature is invalid") from None
    trusted = {root.fingerprint(hashes.SHA256()): root for root in roots}
    chain, current = [signer], signer
    while not (len(chain) > 1 and chain[-1].fingerprint(hashes.SHA256()) in trusted):
        if len(chain) > 8:
            raise ValueError("The timestamp certificate chain is too long")
        candidates = list(trusted.values()) + [c for c in [*raw.values(), *intermediates] if c not in chain]
        issuer, unsupported = None, None
        for candidate in candidates:
            if candidate.subject != current.issuer:
                continue
            try:
                issued_by(current, candidate)
            except (Unsupported, UnsupportedAlgorithm):
                unsupported = current.signature_algorithm_oid.dotted_string
                continue
            except (ValueError, TypeError, InvalidSignature):
                continue
            issuer = candidate
            break
        if issuer is None and unsupported:
            raise ValueError("Unsupported signature algorithm or parameters in the timestamp certificate chain: "
                             + unsupported)
        if issuer is None:
            raise ValueError(TSA_UNTRUSTED)
        try:
            constraints = issuer.extensions.get_extension_for_class(x509.BasicConstraints).value
        except x509.ExtensionNotFound:
            constraints = None
        if not constraints or not constraints.ca:
            raise ValueError("A certificate in the timestamp chain is not a certificate authority")
        chain.append(issuer)
        current = issuer
    for index, certificate in enumerate(chain):
        if not utc_time(certificate, "not_valid_before") <= when <= utc_time(certificate, "not_valid_after"):
            raise ValueError("A certificate in the timestamp chain was not valid at the stamped time")
        for extension in certificate.extensions:
            if isinstance(extension.value, x509.NameConstraints):
                check_timestamp_extension_encoding(certificate, extension)
                timestamp_name_constraints(extension.value, chain[:index])
            elif extension.critical and isinstance(extension.value, x509.CertificatePolicies):
                check_timestamp_extension_encoding(certificate, extension)
                identifiers = [policy.policy_identifier for policy in extension.value]
                if not identifiers or len(set(identifiers)) != len(identifiers):
                    raise ValueError("Empty or duplicate timestamp certificate policies")
                if any(policy.policy_qualifiers == [] for policy in extension.value):
                    raise ValueError("Empty timestamp certificate policy qualifiers")
            elif extension.critical and not isinstance(extension.value, (
                    x509.BasicConstraints, x509.KeyUsage, x509.ExtendedKeyUsage)):
                raise ValueError("Unsupported critical timestamp certificate extension: " + extension.oid.dotted_string)
    for index, certificate in enumerate(chain[1:], 1):
        try:
            usage = certificate.extensions.get_extension_for_class(x509.KeyUsage).value
        except x509.ExtensionNotFound:
            usage = None
        if usage is not None and not usage.key_cert_sign:
            raise ValueError("A timestamp CA certificate does not permit signing certificates")
        constraints = certificate.extensions.get_extension_for_class(x509.BasicConstraints).value
        below = sum(child.subject != child.issuer for child in chain[1:index])
        if constraints.path_length is not None and below > constraints.path_length:
            raise ValueError("The timestamp certificate chain exceeds a CA path length constraint")
    root = chain[-1]
    return {"signer": signer.subject.rfc4514_string(), "root": root.subject.rfc4514_string(),
            "root_sha256": root.fingerprint(hashes.SHA256()).hex(),
            "signer_sha256": signer.fingerprint(hashes.SHA256()).hex(),
            **(certificate_reference_details(reference) if include_reference else {})}


OTS_HASHES = {0x02: "sha1", 0x03: "ripemd160", 0x08: "sha256", 0x67: "KECCAK-256"}
RIPEMD_WORDS = ((0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 7, 4, 13, 1, 10, 6, 15, 3, 12, 0, 9, 5, 2, 14, 11, 8,
                 3, 10, 14, 4, 9, 15, 8, 1, 2, 7, 0, 6, 13, 11, 5, 12, 1, 9, 11, 10, 0, 8, 12, 4, 13, 3, 7, 15, 14, 5, 6, 2,
                 4, 0, 5, 9, 7, 12, 2, 10, 14, 1, 3, 8, 11, 6, 15, 13),
                (5, 14, 7, 0, 9, 2, 11, 4, 13, 6, 15, 8, 1, 10, 3, 12, 6, 11, 3, 7, 0, 13, 5, 10, 14, 15, 8, 12, 4, 9, 1, 2,
                 15, 5, 1, 3, 7, 14, 6, 9, 11, 8, 12, 2, 10, 0, 4, 13, 8, 6, 4, 1, 3, 11, 15, 0, 5, 12, 2, 13, 9, 7, 10, 14,
                 12, 15, 10, 4, 1, 5, 8, 7, 6, 2, 13, 14, 0, 3, 9, 11))
RIPEMD_SHIFTS = ((11, 14, 15, 12, 5, 8, 7, 9, 11, 13, 14, 15, 6, 7, 9, 8, 7, 6, 8, 13, 11, 9, 7, 15, 7, 12, 15, 9, 11, 7, 13, 12,
                  11, 13, 6, 7, 14, 9, 13, 15, 14, 8, 13, 6, 5, 12, 7, 5, 11, 12, 14, 15, 14, 15, 9, 8, 9, 14, 5, 6, 8, 6, 5, 12,
                  9, 15, 5, 11, 6, 8, 13, 12, 5, 12, 13, 14, 11, 8, 5, 6),
                 (8, 9, 9, 11, 13, 15, 15, 5, 7, 7, 8, 11, 14, 14, 12, 6, 9, 13, 15, 7, 12, 8, 9, 11, 7, 7, 12, 7, 6, 15, 13, 11,
                  9, 7, 15, 11, 8, 6, 6, 14, 12, 13, 5, 14, 13, 13, 7, 5, 15, 5, 8, 11, 14, 14, 6, 14, 6, 9, 12, 9, 12, 5, 15, 8,
                  8, 5, 12, 9, 12, 5, 14, 6, 8, 13, 6, 5, 15, 13, 11, 11))
RIPEMD_CONSTANTS = ((0, 0x5a827999, 0x6ed9eba1, 0x8f1bbcdc, 0xa953fd4e), (0x50a28be6, 0x5c4dd124, 0x6d703ef3, 0x7a6d76e9, 0))
RIPEMD_FUNCTIONS = (lambda x, y, z: x ^ y ^ z, lambda x, y, z: (x & y) | (~x & z), lambda x, y, z: (x | ~y) ^ z,
                    lambda x, y, z: (x & z) | (y & ~z), lambda x, y, z: x ^ (y | ~z))


def ripemd160(data):
    mask = 0xffffffff

    def rotate(value, count):
        return ((value << count) | (value >> (32 - count))) & mask

    state = (0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0)
    padded = bytes(data) + b"\x80" + b"\0" * ((55 - len(data)) % 64) + (8 * len(data)).to_bytes(8, "little")
    for offset in range(0, len(padded), 64):
        words = struct.unpack("<16I", padded[offset:offset + 64])
        lines = []
        for side in (0, 1):
            a, b, c, d, e = state
            for step in range(80):
                group = step >> 4
                mixed = RIPEMD_FUNCTIONS[4 - group if side else group](b, c, d)
                total = (a + mixed + words[RIPEMD_WORDS[side][step]] + RIPEMD_CONSTANTS[side][group]) & mask
                a, b, c, d, e = e, (rotate(total, RIPEMD_SHIFTS[side][step]) + e) & mask, b, rotate(c, 10), d
            lines.append((a, b, c, d, e))
        (a, b, c, d, e), (ar, br, cr, dr, er) = lines
        state = ((state[1] + c + dr) & mask, (state[2] + d + er) & mask, (state[3] + e + ar) & mask,
                 (state[4] + a + br) & mask, (state[0] + b + cr) & mask)
    return struct.pack("<5I", *state)


KECCAK_ROUNDS = (0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000, 0x000000000000808B,
                 0x0000000080000001, 0x8000000080008081, 0x8000000000008009, 0x000000000000008A, 0x0000000000000088,
                 0x0000000080008009, 0x000000008000000A, 0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
                 0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
                 0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008)
KECCAK_ROTATIONS = (0, 1, 62, 28, 27, 36, 44, 6, 55, 20, 3, 10, 43, 25, 39, 41, 45, 15, 21, 8, 18, 2, 61, 56, 14)


def keccak256(data):
    mask, rate = (1 << 64) - 1, 136

    def rotate(value, count):
        return ((value << count) | (value >> (64 - count))) & mask if count else value

    padded = bytearray(data) + b"\x01" + b"\0" * ((rate - len(data) - 1) % rate)
    padded[-1] |= 0x80
    lanes = [0] * 25
    for offset in range(0, len(padded), rate):
        for index in range(rate // 8):
            lanes[index] ^= int.from_bytes(padded[offset + 8 * index:offset + 8 * index + 8], "little")
        for constant in KECCAK_ROUNDS:
            columns = [lanes[x] ^ lanes[x + 5] ^ lanes[x + 10] ^ lanes[x + 15] ^ lanes[x + 20] for x in range(5)]
            mixed = [columns[(x - 1) % 5] ^ rotate(columns[(x + 1) % 5], 1) for x in range(5)]
            lanes = [lanes[i] ^ mixed[i % 5] for i in range(25)]
            moved = [0] * 25
            for x in range(5):
                for y in range(5):
                    moved[y + 5 * ((2 * x + 3 * y) % 5)] = rotate(lanes[x + 5 * y], KECCAK_ROTATIONS[x + 5 * y])
            lanes = [moved[i] ^ (~moved[(i + 1) % 5 + i - i % 5] & moved[(i + 2) % 5 + i - i % 5]) for i in range(25)]
            lanes[0] ^= constant
    return b"".join(lane.to_bytes(8, "little") for lane in lanes[:4])


def ots_hash(tag, message):
    try:
        return hashlib.new(OTS_HASHES[tag], message).digest()
    except ValueError:
        return ripemd160(message) if tag == 0x03 else keccak256(message) if tag == 0x67 else None


def ots_summary(proof, digest, *, commitments=False):
    head = OTS_MAGIC + b"\x01\x08"
    if len(digest) != 32 or proof[:len(head)] != head or proof[len(head):len(head) + 32] != digest:
        raise ValueError("The OpenTimestamps proof is not for this checkpoint")
    if len(proof) > 1024 * 1024:
        raise ValueError("The OpenTimestamps proof exceeds the size limit")

    class Reader:
        def __init__(self, data):
            self.data, self.pos = data, 0

        def take(self, size):
            end = self.pos + size
            if end > len(self.data):
                raise ValueError("Truncated OpenTimestamps proof")
            value, self.pos = self.data[self.pos:end], end
            return value

        def integer(self):
            value = 0
            for shift in range(0, 35, 7):
                byte = self.take(1)[0]
                value |= (byte & 127) << shift
                if not byte & 128:
                    if value > 0xffffffff:
                        break
                    return value
            raise ValueError("OpenTimestamps integer exceeds the limit")

        def blob(self, maximum):
            size = self.integer()
            if size > maximum:
                raise ValueError("OpenTimestamps field exceeds the limit")
            return self.take(size)

        def finish(self):
            if self.pos != len(self.data):
                raise ValueError("Trailing bytes in OpenTimestamps proof")

    reader = Reader(proof[len(head) + 32:])
    kinds, remaining = set(), 10000
    bitcoin, unchecked = [], set()

    def node(message_size, depth=0, message=None, skipped=None):
        nonlocal remaining
        if depth >= 256:
            raise ValueError("OpenTimestamps tree exceeds the depth limit")
        operations = set()
        while True:
            remaining -= 1
            if remaining < 0:
                raise ValueError("OpenTimestamps tree exceeds the operation limit")
            tag = reader.take(1)[0]
            more = tag == 255
            if more:
                tag = reader.take(1)[0]
            if tag == 0:
                kind = reader.take(8)
                payload = Reader(reader.blob(8192))
                if kind == OTS_BITCOIN:
                    height = payload.integer()
                    payload.finish()
                    if message_size != 32:
                        raise ValueError("OpenTimestamps Bitcoin commitment must be 32 bytes")
                    kinds.add("bitcoin-unverified")
                    if message is not None:
                        bitcoin.append({"height": height, "merkle_root": message.hex()})
                    elif skipped:
                        unchecked.add("OpenTimestamps operation " + skipped + " is unavailable in this Python, "
                                      "so a Bitcoin attestation after it was not checked")
                elif kind == OTS_PENDING:
                    uri = payload.blob(1000)
                    payload.finish()
                    if not re.fullmatch(rb"[A-Za-z0-9._/:-]*", uri):
                        raise ValueError("Invalid OpenTimestamps calendar URI")
                    kinds.add("pending")
                else:
                    kinds.add("unknown")
            else:
                argument = b""
                size = message_size
                if tag in (0xf0, 0xf1):
                    argument = reader.blob(4096)
                    if not argument:
                        raise ValueError("Empty OpenTimestamps operation argument")
                    size += len(argument)
                elif tag == 0xf3:
                    size *= 2
                elif tag in (0x02, 0x03, 0x08, 0x67):
                    size = 20 if tag in (0x02, 0x03) else 32
                elif tag != 0xf2:
                    raise ValueError("Unknown OpenTimestamps operation")
                if size > 4096:
                    raise ValueError("OpenTimestamps operation result exceeds the limit")
                operation = (tag, argument)
                if operation in operations:
                    raise ValueError("Repeated OpenTimestamps operation")
                operations.add(operation)
                calculated, blocked = None, skipped
                if message is not None:
                    if tag == 0xf0:
                        calculated = message + argument
                    elif tag == 0xf1:
                        calculated = argument + message
                    elif tag == 0xf2:
                        calculated = message[::-1]
                    elif tag == 0xf3:
                        calculated = message.hex().encode("ascii")
                    else:
                        calculated = ots_hash(tag, message)
                        if calculated is None:
                            blocked = OTS_HASHES[tag].lower().replace("-", "")
                node(size, depth + 1, calculated, blocked)
            if not more:
                return

    node(32, message=digest if commitments else None)
    reader.finish()
    status = next(kind for kind in ("bitcoin-unverified", "pending", "unknown") if kind in kinds)
    return {"status": status, "verification": "structure only; run ots verify",
            **({"commitments": bitcoin} if commitments else {}), **({"unchecked": sorted(unchecked)} if unchecked else {})}


PUBLIC_BITCOIN_SOURCES = ("https://blockstream.info/api", "https://mempool.space/api")
BITCOIN_SOURCES = PUBLIC_BITCOIN_SOURCES


def use_bitcoin_sources(urls):
    from urllib.parse import urlsplit
    global BITCOIN_SOURCES
    clean = []
    for url in urls:
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password \
                or parts.query or parts.fragment:
            raise ValueError("--bitcoin-source needs an http(s) Esplora API address without credentials: " + url)
        clean.append(url.strip().rstrip("/"))
    BITCOIN_SOURCES = tuple(dict.fromkeys(clean)) or PUBLIC_BITCOIN_SOURCES


def bitcoin_fetcher():
    import urllib.request
    cache = {}

    def get(url):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "TgWitness verify"}), timeout=15) as reply:
            body = reply.read(1025)
        if len(body) > 1024:
            raise ValueError("Excessive Bitcoin header response")
        return body.decode("ascii").strip()

    def fetch(height):
        if height in cache:
            return cache[height]
        found = []
        for source in BITCOIN_SOURCES:
            try:
                tip = int(get(source + "/blocks/tip/height"))
                if tip - height + 1 < 6:
                    return None
                block_hash = get(source + "/block-height/" + str(height))
                hash_bytes(block_hash)
                header = bytes.fromhex(get(source + "/block/" + block_hash + "/header"))
                if len(header) != 80 or hashlib.sha256(hashlib.sha256(header).digest()).digest()[::-1].hex() != block_hash:
                    raise ValueError("Bitcoin header hash mismatch")
                bits = int.from_bytes(header[72:76], "little")
                exponent, mantissa = bits >> 24, bits & 0x7fffff
                if bits & 0x800000 or not 3 <= exponent <= 29 or not mantissa:
                    raise ValueError("Invalid Bitcoin proof-of-work target")
                target = mantissa << (8 * (exponent - 3))
                if target > 0xffff << 208 or int(block_hash, 16) > target:
                    raise ValueError("Invalid Bitcoin header proof of work")
                found.append(header)
            except (OSError, UnicodeError):
                raise CheckUnavailable("Bitcoin header sources are unreachable") from None
        if len(set(found)) != 1:
            raise ValueError("Bitcoin header sources disagree")
        cache[height] = found[0]
        return found[0]
    return fetch


def confirm_ots(proof, digest, fetch=None):
    summary = ots_summary(proof, digest, commitments=True)
    fetch = fetch or bitcoin_fetcher()
    confirmed, unreachable = [], False
    for item in summary.pop("commitments"):
        try:
            header = fetch(item["height"])
        except CheckUnavailable:
            unreachable = True
            continue
        if header is None:
            continue
        if len(header) != 80 or header[36:68].hex() != item["merkle_root"]:
            raise ValueError("OpenTimestamps commitment differs from the Bitcoin block Merkle root")
        confirmed.append({"height": item["height"],
                          "time": datetime.fromtimestamp(int.from_bytes(header[68:72], "little"), timezone.utc).isoformat()})
    if confirmed:
        agreed = ("two HTTPS explorers" if BITCOIN_SOURCES == PUBLIC_BITCOIN_SOURCES
                  else "the supplied source" if len(BITCOIN_SOURCES) == 1 else str(len(BITCOIN_SOURCES)) + " supplied sources")
        summary.update(status="confirmed", time=min(c["time"] for c in confirmed), blocks=confirmed,
                       verification="proof evaluated; headers with 6 confirmations agreed by " + agreed,
                       sources=list(BITCOIN_SOURCES))
    elif unreachable:
        summary["check"] = "unavailable"
    return summary


def tsa_paths(tsa_ca):
    return [tsa_ca] if isinstance(tsa_ca, (str, Path)) else list(tsa_ca or ())


def tsa_roots(tsa_ca):
    roots = []
    for path in tsa_paths(tsa_ca):
        data = Path(path).read_bytes()
        try:
            found = x509.load_pem_x509_certificates(data)
        except ValueError:
            found = [x509.load_der_x509_certificate(data)]
        if not found:
            raise ValueError("The --tsa-ca file " + str(path) + " holds no certificate")
        roots += found
    if not roots:
        raise ValueError("The --tsa-ca file holds no certificate")
    return roots


TSA_CHECKED = "checked against the given root"
TSA_NO_MATCHING_ROOT = "no matching root in --tsa-ca"
TSA_UNTRUSTED = "The timestamp certificate does not chain to a trusted root"


def tsa_signature_check(reply, roots):
    try:
        checked = timestamp_signature(reply, roots)
    except ValueError as exc:
        if str(exc) == TSA_UNTRUSTED:
            return TSA_NO_MATCHING_ROOT, None
        raise
    return TSA_CHECKED, checked["signer_sha256"]


def qualified_timestamp(reply, signer_sha256):
    service = QUALIFIED_TSU.get(signer_sha256 or "")
    if not service:
        return {}
    for data in timestamp_token(reply)["certificates"]:
        certificate = x509.load_der_x509_certificate(data)
        if certificate.fingerprint(hashes.SHA256()).hex() != signer_sha256:
            continue
        try:
            statements = certificate.extensions.get_extension_for_oid(x509.ObjectIdentifier(QC_STATEMENTS)).value.value
        except x509.ExtensionNotFound:
            return {}
        if QC_COMPLIANCE in statements:
            return {"qualified": {"service": service, "provider": QUALIFIED_PROVIDER, "trusted_list": QUALIFIED_LIST,
                                  "signer_sha256": signer_sha256}}
        return {}
    return {}


def stamp_time(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def revocation_subject(reply, extra=()):
    token = timestamp_token(reply)
    _, _, start, end = token["signer"]
    items = children(reply, start, end)
    if len(items) < 6 or items[3][0] != 0xA0:
        raise ValueError("The timestamp signer has no signed attributes")
    algorithm, named, _ = signing_certificate_hash(reply, signed_attributes(reply, items[3][2], items[3][3]))
    loaded, signer = {}, None
    for data in token["certificates"]:
        loaded[data] = x509.load_der_x509_certificate(data)
    for data in loaded:
        if certificate_fingerprint(algorithm, data) == named:
            signer = loaded[data]
    certificates = list(loaded.values())
    if signer is None:
        raise ValueError("The reply does not carry the certificate the signature names")
    for candidate in certificates + list(extra):
        if candidate.subject != signer.issuer:
            continue
        try:
            issued_by(signer, candidate)
        except (ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm):
            continue
        return {"signer": signer, "issuer": candidate, "time": tst_info(token["tst"])["time"]}
    raise ValueError("The issuer of the signing certificate is neither in the reply nor in the given root file")


def ocsp_responder(response, issuer):
    for candidate in [issuer] + list(response.certificates):
        if response.responder_name is not None:
            named = candidate.subject == response.responder_name
        else:
            named = x509.SubjectKeyIdentifier.from_public_key(candidate.public_key()).digest == response.responder_key_hash
        if not named:
            continue
        if candidate.fingerprint(hashes.SHA256()) != issuer.fingerprint(hashes.SHA256()):
            try:
                candidate.verify_directly_issued_by(issuer)
                usage = candidate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
            except (ValueError, TypeError, InvalidSignature, x509.ExtensionNotFound):
                continue
            if (x509.oid.ExtendedKeyUsageOID.OCSP_SIGNING not in usage
                    or not utc_time(candidate, "not_valid_before") <= utc_time(response, "produced_at") <= utc_time(candidate, "not_valid_after")):
                continue
        key = candidate.public_key()
        try:
            if isinstance(key, rsa.RSAPublicKey):
                key.verify(response.signature, response.tbs_response_bytes, padding.PKCS1v15(),
                           response.signature_hash_algorithm)
            elif isinstance(key, ec.EllipticCurvePublicKey):
                key.verify(response.signature, response.tbs_response_bytes, ec.ECDSA(response.signature_hash_algorithm))
            else:
                continue
        except InvalidSignature:
            continue
        return candidate
    raise ValueError("The OCSP response is not signed by the issuer or by a responder it authorised for OCSP signing")


def revocation_status(kind, data, subject):
    signer, issuer, when, source = subject["signer"], subject["issuer"], subject["time"], kind.upper()
    if kind == "ocsp":
        response = ocsp.load_der_ocsp_response(data)
        if response.response_status != ocsp.OCSPResponseStatus.SUCCESSFUL:
            raise ValueError("The OCSP responder answered " + response.response_status.name)
        found = None
        for single in response.responses:
            query = ocsp.OCSPRequestBuilder().add_certificate(signer, issuer, single.hash_algorithm).build()
            if (single.serial_number, single.issuer_name_hash, single.issuer_key_hash) == (
                    query.serial_number, query.issuer_name_hash, query.issuer_key_hash):
                found = single
        if found is None:
            raise ValueError("The OCSP response does not name this signing certificate")
        ocsp_responder(response, issuer)
        if found.certificate_status == ocsp.OCSPCertStatus.UNKNOWN:
            raise ValueError("The OCSP responder does not know this signing certificate")
        revoked = utc_time(found, "revocation_time") if found.certificate_status == ocsp.OCSPCertStatus.REVOKED else None
        reason, issued, until = found.revocation_reason, utc_time(found, "this_update"), utc_time(found, "next_update")
    elif kind == "crl":
        try:
            crl = x509.load_der_x509_crl(data)
        except ValueError:
            crl = x509.load_pem_x509_crl(data)
        if crl.issuer != issuer.subject or not crl.is_signature_valid(issuer.public_key()):
            raise ValueError("The CRL is not signed by the issuer of the signing certificate")
        entry = crl.get_revoked_certificate_by_serial_number(signer.serial_number)
        revoked = utc_time(entry, "revocation_date") if entry else None
        reason = next((e.value.reason for e in entry.extensions if isinstance(e.value, x509.CRLReason)), None) if entry else None
        issued, until = utc_time(crl, "last_update"), utc_time(crl, "next_update")
    else:
        raise ValueError("Unknown revocation evidence: " + kind)
    if revoked is not None:
        compromised = reason in (x509.ReasonFlags.key_compromise, x509.ReasonFlags.ca_compromise)
        state = "revoked" if revoked <= when or compromised else "revoked_after"
        return {"status": state, "source": source, "revoked_at": stamp_time(revoked),
                "reason": reason.value if reason else None,
                "detail": "signing certificate revoked at " + stamp_time(revoked)
                          + (", before" if revoked <= when else ", after") + " the time stamp"
                          + (", for key compromise" if compromised else "") + " (" + source + ")"}
    if issued < when and (until is None or until < when):
        raise ValueError("The " + source + " answer of " + stamp_time(issued) + " expired before the stamped time")
    if issued > utc_time(signer, "not_valid_after"):
        raise ValueError("The " + source + " answer was issued after the signing certificate expired")
    return {"status": "good", "source": source, "as_of": stamp_time(issued),
            "detail": "signing certificate not revoked as of " + stamp_time(issued) + " (" + source + ")"}


def timestamp_revocation(archive, names, base, reply, tsa_ca=None):
    found = [kind for kind in ("ocsp", "crl") if base + "." + kind in names]
    if not found:
        return {"status": "not checked", "detail": "revocation not checked (no OCSP/CRL in the archive)"}
    extra = []
    for path in tsa_paths(tsa_ca):
        try:
            extra += x509.load_pem_x509_certificates(Path(path).read_bytes())
        except (OSError, ValueError):
            pass
    try:
        subject = revocation_subject(reply, extra)
    except (ValueError, TypeError, IndexError, InvalidSignature, UnsupportedAlgorithm) as exc:
        return {"status": "failed", "error": str(exc), "detail": "revocation check failed: " + str(exc)}
    states, problems = [], []
    for kind in found:
        try:
            states.append(revocation_status(kind, read_member(archive, base + "." + kind), subject))
        except (ValueError, TypeError, IndexError, InvalidSignature, UnsupportedAlgorithm) as exc:
            problems.append(kind.upper() + ": " + str(exc))
    revoked = [state for state in states if state["status"] == "revoked"]
    if revoked:
        return revoked[0]
    if problems:
        return {"status": "invalid", "error": "; ".join(problems),
                "detail": "revocation data present but not valid for this time stamp: " + "; ".join(problems)}
    return next((state for state in states if state["status"] == "revoked_after"), None) \
        or max(states, key=lambda state: state["as_of"])


def verify_anchors(archive, names, public_key, event_count, hash_at, tsa_ca=None, check_bitcoin=False):
    results = []
    roots = tsa_roots(tsa_ca) if tsa_paths(tsa_ca) else None
    for name in sorted(n for n in names if n.startswith("anchors/") and n.endswith(".json")):
        data = read_member(archive, name)
        retained_checkpoint = strict_json(data)
        verify_checkpoint(retained_checkpoint, public_key, event_count, hash_at)
        digest, stem = hashlib.sha256(data).digest(), name[:-len(".json")] + "."
        for proof_name in sorted(n for n in names if n.startswith(stem) and n != name):
            service = proof_name[len(stem):].rsplit(".", 1)[0]
            entry = {"checkpoint": name[len("anchors/"):], "service": service,
                     "event_count": retained_checkpoint["statement"]["event_count"]}
            if proof_name.endswith(".tsr"):
                reply = read_member(archive, proof_name)
                query_name = proof_name[:-4] + ".tsq"
                query = read_member(archive, query_name) if query_name in names else None
                entry.update(kind="rfc3161", **timestamp_reply_summary(reply, digest, query, data))
                entry["signature"], signer = tsa_signature_check(reply, roots) if roots else ("not checked (use --tsa-ca)", None)
                if entry["signature"] == TSA_CHECKED:
                    entry.update(qualified_timestamp(reply, signer))
                try:
                    entry.update(timestamp_certificate_reference(reply))
                except (ValueError, IndexError, TypeError):
                    entry["certificate_reference"] = "unavailable"
                entry["revocation"] = timestamp_revocation(archive, names, proof_name[:-4], reply, tsa_ca)
                if entry["revocation"]["status"] == "revoked":
                    raise ValueError("The " + service + " timestamp is invalid: its " + entry["revocation"]["detail"]
                                     + ("; reason " + entry["revocation"]["reason"] if entry["revocation"]["reason"] else ""))
                if entry["revocation"]["status"] == "invalid":
                    raise ValueError("The revocation data stored with the " + service + " timestamp is not valid for it: "
                                     + entry["revocation"]["error"])
            elif proof_name.endswith(".ots"):
                proof = read_member(archive, proof_name)
                entry.update(kind="opentimestamps", **(confirm_ots(proof, digest) if check_bitcoin else ots_summary(proof, digest)))
            else:
                continue
            results.append(entry)
    return results


INTEL_SGX_ROOT = base64.b64decode(
    "MIICjzCCAjSgAwIBAgIUImUM1lqdNInzg7SVUr9QGzknBqwwCgYIKoZIzj0EAwIwaDEaMBgGA1UEAwwRSW50ZWwgU0dYIFJvb3Qg"
    "Q0ExGjAYBgNVBAoMEUludGVsIENvcnBvcmF0aW9uMRQwEgYDVQQHDAtTYW50YSBDbGFyYTELMAkGA1UECAwCQ0ExCzAJBgNVBAYT"
    "AlVTMB4XDTE4MDUyMTEwNDUxMFoXDTQ5MTIzMTIzNTk1OVowaDEaMBgGA1UEAwwRSW50ZWwgU0dYIFJvb3QgQ0ExGjAYBgNVBAoM"
    "EUludGVsIENvcnBvcmF0aW9uMRQwEgYDVQQHDAtTYW50YSBDbGFyYTELMAkGA1UECAwCQ0ExCzAJBgNVBAYTAlVTMFkwEwYHKoZI"
    "zj0CAQYIKoZIzj0DAQcDQgAEC6nEwMDIYZOj/iPWsCzaEKi71OiOSLRFhWGjbnBVJfVnkY4u3IjkDYYL0MxO4mqsyYjlBalTVYxF"
    "P2sJBK5zlKOBuzCBuDAfBgNVHSMEGDAWgBQiZQzWWp00ifODtJVSv1AbOScGrDBSBgNVHR8ESzBJMEegRaBDhkFodHRwczovL2Nl"
    "cnRpZmljYXRlcy50cnVzdGVkc2VydmljZXMuaW50ZWwuY29tL0ludGVsU0dYUm9vdENBLmRlcjAdBgNVHQ4EFgQUImUM1lqdNInz"
    "g7SVUr9QGzknBqwwDgYDVR0PAQH/BAQDAgEGMBIGA1UdEwEB/wQIMAYBAf8CAQEwCgYIKoZIzj0EAwIDSQAwRgIhAOW/5QkR+S9C"
    "iSDcNoowLuPRLsWGf/Yi7GSX94BgwTwgAiEA4J0lrHoMs+Xo5o/sX6O9QWxHRAvZUGOdRQ7cvqRXaqI=")
INTEL_SGX_ROOT_SHA256 = "44a0196b2b99f889b8e149e95b807a350e7424964399e885a7cbb8ccfab674d3"
INTEL_QE_VENDOR = bytes.fromhex("939a7233f79c4ca9940a0db3957f0607")
INTEL_TD_QE_SIGNER = bytes.fromhex("dc9e2a7c6f948f17474e34a7fc43ed030f7c1563f1babddf6340c82e0e54a8c5")
INTEL_PCK_CAS = ("Intel SGX PCK Platform CA", "Intel SGX PCK Processor CA")
SGX_PCK_EXTENSION = "1.2.840.113741.1.13.1"
TDX_BODIES = {2: 584, 3: 648, 4: 885}
TDX_REPORT_FIELDS = (("tee_tcb_svn", 16), ("mr_seam", 48), ("mr_signer_seam", 48), ("seam_attributes", 8),
                     ("td_attributes", 8), ("xfam", 8), ("mrtd", 48), ("mr_config_id", 48), ("mr_owner", 48),
                     ("mr_owner_config", 48), ("rtmr0", 48), ("rtmr1", 48), ("rtmr2", 48), ("rtmr3", 48),
                     ("report_data", 64))
TDX_MEASUREMENTS = ("mrtd", "rtmr0", "rtmr1", "rtmr2", "rtmr3", "report_data")
TDX_STATUSES = ("UpToDate", "SWHardeningNeeded", "ConfigurationNeeded", "ConfigurationAndSWHardeningNeeded",
                "OutOfDate", "OutOfDateConfigurationNeeded", "Revoked")
TDX_QE_STATUSES = ("UpToDate", "OutOfDate", "Revoked")
TDX_RESERVED_ATTRIBUTES = sum(1 << bit for bit in (*range(1, 4), *range(7, 16), *range(23, 27), *range(32, 62)))
TDX_NOT_CHECKED = ("the code the VM ran: the compose RTMR3 measures and the OS image behind MRTD and RTMR0-2; "
                   "python -m tgwitness.cloud verify compares them")
ATTESTATION_RECORDS = ("tgwitness-attestation-record-v1", "tgwitness-deployment-v1")


class QuoteInvalid(ValueError):
    pass


def tdx_root():
    root = x509.load_der_x509_certificate(INTEL_SGX_ROOT)
    if root.fingerprint(hashes.SHA256()).hex() != INTEL_SGX_ROOT_SHA256:
        raise QuoteInvalid("The pinned Intel SGX Root CA is damaged")
    return root


def tdx_quote(raw):
    if len(raw) < 48:
        raise QuoteInvalid("The quote is truncated")
    version, key_type, tee = struct.unpack_from("<HHI", raw, 0)
    if tee != 0x81:
        raise QuoteInvalid("Not an Intel TDX quote")
    if key_type != 2:
        raise QuoteInvalid("Unsupported attestation key type " + str(key_type))
    if raw[12:28] != INTEL_QE_VENDOR:
        raise QuoteInvalid("The quote was not produced by Intel's quoting enclave")
    if version == 4:
        kind, offset = 2, 48
    elif version == 5:
        if len(raw) < 54:
            raise QuoteInvalid("The quote is truncated")
        kind, size = struct.unpack_from("<HI", raw, 48)
        if TDX_BODIES.get(kind) != size:
            raise QuoteInvalid("Unsupported TD report body " + str(kind) + " of " + str(size) + " bytes")
        offset = 54
    else:
        raise QuoteInvalid("Unsupported quote version " + str(version))
    signed = offset + TDX_BODIES[kind]
    if len(raw) < signed + 4:
        raise QuoteInvalid("The quote is truncated")
    length = struct.unpack_from("<I", raw, signed)[0]
    auth = raw[signed + 4:signed + 4 + length]
    if len(auth) != length or len(auth) < 134 or raw[signed + 4 + length:].strip(b"\0"):
        raise QuoteInvalid("The quote's signature data has the wrong length")
    cert_type, cert_size = struct.unpack_from("<HI", auth, 128)
    cert = auth[134:134 + cert_size]
    if cert_type != 6 or len(cert) != cert_size or len(cert) < 456:
        raise QuoteInvalid("The quote carries no quoting enclave report")
    inner = 450 + struct.unpack_from("<H", cert, 448)[0]
    if len(cert) < inner + 6:
        raise QuoteInvalid("The quote's certification data is truncated")
    chain_type, chain_size = struct.unpack_from("<HI", cert, inner)
    chain = cert[inner + 6:inner + 6 + chain_size]
    if chain_type != 5 or len(chain) != chain_size:
        raise QuoteInvalid("The quote carries no PCK certificate chain")
    fields = TDX_REPORT_FIELDS + ((("tee_tcb_svn2", 16), ("mr_service_td", 48)) if kind in (3, 4) else ())
    report, at = {}, offset
    for name, size in fields:
        report[name], at = raw[at:at + size], at + size
    return {"version": version, "signed": raw[:signed], "report": report, "signature": auth[0:64],
            "attestation_key": auth[64:128], "qe_report": cert[0:384], "qe_signature": cert[384:448],
            "qe_auth": cert[450:inner], "pck_chain": chain.rstrip(b"\0")}


def tdx_signature(key, signature, data, what):
    if len(signature) != 64:
        raise QuoteInvalid(what + ": expected a 64-byte ECDSA P-256 signature")
    try:
        key.verify(encode_dss_signature(int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")),
                   data, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError, TypeError):
        raise QuoteInvalid(what + ": the signature is invalid") from None


def tdx_certificates(text):
    data = text.encode() if isinstance(text, str) else bytes(text)
    try:
        return x509.load_pem_x509_certificates(data.rstrip(b"\0"))
    except ValueError:
        raise QuoteInvalid("Unreadable certificate chain") from None


def tdx_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise QuoteInvalid("Unreadable time " + str(value)[:40]) from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def tdx_crl(data, issuer, at, what):
    try:
        crl = x509.load_der_x509_crl(data)
    except ValueError:
        raise QuoteInvalid(what + " is unreadable") from None
    if crl.issuer != issuer.subject or not crl.is_signature_valid(issuer.public_key()):
        raise QuoteInvalid(what + " is not signed by " + issuer.subject.rfc4514_string())
    if utc_time(crl, "last_update") > at or utc_time(crl, "next_update") is not None and at > utc_time(crl, "next_update"):
        raise QuoteInvalid(what + " is not current at " + at.isoformat())
    return crl


def tdx_chain(chain, root, at, what, crls=None):
    chain = list(chain)
    if chain and chain[-1].fingerprint(hashes.SHA256()) == root.fingerprint(hashes.SHA256()):
        chain = chain[:-1]
    if not chain:
        raise QuoteInvalid(what + ": no certificates")
    for index, certificate in enumerate(chain):
        issuer = chain[index + 1] if index + 1 < len(chain) else root
        try:
            certificate.verify_directly_issued_by(issuer)
        except (ValueError, TypeError, InvalidSignature):
            raise QuoteInvalid(what + ": " + certificate.subject.rfc4514_string() + " is not issued by "
                               + issuer.subject.rfc4514_string()) from None
        try:
            constraints = issuer.extensions.get_extension_for_class(x509.BasicConstraints).value
        except x509.ExtensionNotFound:
            constraints = None
        if not constraints or not constraints.ca:
            raise QuoteInvalid(what + ": " + issuer.subject.rfc4514_string() + " is not a certificate authority")
        for checked in (certificate, issuer):
            if not utc_time(checked, "not_valid_before") <= at <= utc_time(checked, "not_valid_after"):
                raise QuoteInvalid(what + ": " + checked.subject.rfc4514_string() + " is not valid at " + at.isoformat())
        if crls is not None:
            crl = crls.get(issuer.subject.public_bytes())
            if crl is None:
                raise QuoteInvalid(what + ": no revocation list from " + issuer.subject.rfc4514_string())
            if crl.get_revoked_certificate_by_serial_number(certificate.serial_number) is not None:
                raise QuoteInvalid(what + ": " + certificate.subject.rfc4514_string() + " is revoked")
    return chain


def tdx_pck(certificate):
    try:
        data = certificate.extensions.get_extension_for_oid(x509.ObjectIdentifier(SGX_PCK_EXTENSION)).value.value
    except x509.ExtensionNotFound:
        raise QuoteInvalid("The PCK certificate has no Intel SGX extension") from None
    found = {}
    try:
        _, start, end = der(data, 0)
        for _, _, item_start, item_end in children(data, start, end):
            parts = children(data, item_start, item_end)
            if len(parts) != 2 or parts[0][0] != 0x06:
                continue
            name, (_, _, value_start, value_end) = oid(data, *parts[0][2:]), parts[1]
            if name == SGX_PCK_EXTENSION + ".2":
                for _, _, c_start, c_end in children(data, value_start, value_end):
                    sub = children(data, c_start, c_end)
                    component, (s_tag, _, s_start, s_end) = oid(data, *sub[0][2:]), sub[1]
                    value = data[s_start:s_end]
                    found["tcb." + component.rsplit(".", 1)[1]] = value if s_tag == 0x04 else int.from_bytes(value, "big")
            else:
                found[name] = data[value_start:value_end]
        return {"cpu_svn": bytes(found["tcb." + str(i)] for i in range(1, 17)), "pce_svn": found["tcb.17"],
                "fmspc": found[SGX_PCK_EXTENSION + ".4"]}
    except (KeyError, TypeError, ValueError, IndexError):
        raise QuoteInvalid("The PCK certificate's Intel SGX extension is incomplete") from None


def tdx_current(document, at, what):
    if not tdx_time(document["issueDate"]) <= at <= tdx_time(document["nextUpdate"]):
        raise QuoteInvalid(what + " is not current at " + at.isoformat() + " (issued " + str(document["issueDate"])
                           + ", next update " + str(document["nextUpdate"]) + ")")


def tdx_document(collateral, name, root, crls, at, what):
    chain = tdx_chain(tdx_certificates(collateral[name + "_issuer_chain"]), root, at, what, crls)
    if len(chain) != 1:
        raise QuoteInvalid(what + " must be signed by a certificate the root issued directly")
    text = collateral[name]
    tdx_signature(chain[0].public_key(), bytes.fromhex(collateral[name + "_signature"]), text.encode(), what)
    return json.loads(text)


def tdx_converge(platform, component):
    if platform not in TDX_STATUSES or component not in TDX_QE_STATUSES:
        raise QuoteInvalid("Unsupported TCB status convergence: " + str(platform) + ", " + str(component))
    if component == "Revoked":
        return "Revoked"
    if component == "OutOfDate" and platform in ("UpToDate", "SWHardeningNeeded"):
        return "OutOfDate"
    if component == "OutOfDate" and platform in ("ConfigurationNeeded", "ConfigurationAndSWHardeningNeeded"):
        return "OutOfDateConfigurationNeeded"
    return platform


def tdx_relaunch(launch, current):
    configuration = ("ConfigurationNeeded", "OutOfDateConfigurationNeeded", "ConfigurationAndSWHardeningNeeded",
                     "TDRelaunchAdvisedConfigurationNeeded")
    if launch in ("OutOfDate", "OutOfDateConfigurationNeeded") and current in (
            "UpToDate", "SWHardeningNeeded", "ConfigurationNeeded", "ConfigurationAndSWHardeningNeeded"):
        return "TDRelaunchAdvisedConfigurationNeeded" if launch in configuration or current in configuration \
            else "TDRelaunchAdvised"
    return launch


def tdx_components(level, key):
    return [c["svn"] for c in level["tcb"].get(key) or []]


def tdx_module_identity(tcb_info, svn):
    if svn[1] == 0:
        return None
    wanted = "TDX_%02X" % svn[1]
    for identity in tcb_info.get("tdxModuleIdentities") or []:
        if identity["id"].upper() == wanted:
            return identity
    raise QuoteInvalid("TCB Info has no TDX module identity " + wanted)


def tdx_platform_level(tcb_info, cpu_svn, pce_svn, svn):
    skip = 2 if svn[1] > 0 else 0
    levels = sorted(tcb_info["tcbLevels"], reverse=True, key=lambda level: (
        tdx_components(level, "sgxtcbcomponents"), level["tcb"]["pcesvn"], tdx_components(level, "tdxtcbcomponents")))
    for level in levels:
        sgx, td = tdx_components(level, "sgxtcbcomponents"), tdx_components(level, "tdxtcbcomponents")
        if len(sgx) != 16 or len(td) != 16:
            raise QuoteInvalid("TCB Info has a level without 16 SGX and 16 TDX components")
        if all(have >= need for have, need in zip(cpu_svn, sgx)) and pce_svn >= level["tcb"]["pcesvn"] and \
                all(have >= need for have, need in list(zip(svn, td))[skip:]):
            if level["tcbStatus"] not in TDX_STATUSES:
                raise QuoteInvalid("Unrecognized TCB status " + str(level["tcbStatus"]))
            status, advisories, date = level["tcbStatus"], list(level.get("advisoryIDs") or []), level["tcbDate"]
            identity = tdx_module_identity(tcb_info, svn)
            if identity:
                module = next((m for m in identity["tcbLevels"] if svn[0] >= m["tcb"]["isvsvn"]), None)
                if module is None:
                    raise QuoteInvalid("The TDX module ISVSVN " + str(svn[0]) + " is below every module TCB level")
                if module["tcbStatus"] not in TDX_QE_STATUSES:
                    raise QuoteInvalid("Unrecognized TDX module TCB status " + str(module["tcbStatus"]))
                status = tdx_converge(status, module["tcbStatus"])
                advisories += [a for a in module.get("advisoryIDs") or [] if a not in advisories]
                date = min(date, module["tcbDate"], key=tdx_time)
            return status, advisories, date
    raise QuoteInvalid("No TCB level of this platform is listed in Intel's TCB Info")


def tdx_check_module(tcb_info, report):
    base = tcb_info.get("tdxModule")
    if not base:
        raise QuoteInvalid("TDX TCB Info has no tdxModule")
    expected = tdx_module_identity(tcb_info, report["tee_tcb_svn"]) or base
    if bytes.fromhex(expected["mrsigner"]) != report["mr_signer_seam"]:
        raise QuoteInvalid("The TDX module is not signed by the signer Intel lists")
    attributes, mask = bytes.fromhex(expected["attributes"]), bytes.fromhex(expected["attributesMask"])
    for want, bits, have in zip(attributes, mask, report["seam_attributes"]):
        if want & bits != have & bits or have & ~bits & 0xFF:
            raise QuoteInvalid("The TDX module attributes differ from Intel's")


def tdx_check_qe(qe_report, identity):
    if qe_report[128:160] != bytes.fromhex(identity["mrsigner"]):
        raise QuoteInvalid("The quoting enclave is not signed by Intel")
    if qe_report[48] & 0x02:
        raise QuoteInvalid("The quoting enclave runs in debug mode")
    if struct.unpack_from("<H", qe_report, 256)[0] != identity["isvprodid"]:
        raise QuoteInvalid("The quoting enclave has the wrong product ID")
    mask = int.from_bytes(bytes.fromhex(identity["miscselectMask"]), "little")
    if struct.unpack_from("<I", qe_report, 16)[0] & mask != int.from_bytes(bytes.fromhex(identity["miscselect"]),
                                                                           "little") & mask:
        raise QuoteInvalid("The quoting enclave's MISCSELECT differs from Intel's")
    for want, bits, have in zip(bytes.fromhex(identity["attributes"]), bytes.fromhex(identity["attributesMask"]),
                                qe_report[48:64]):
        if want & bits != have & bits:
            raise QuoteInvalid("The quoting enclave's attributes differ from Intel's")
    svn = struct.unpack_from("<H", qe_report, 258)[0]
    for level in identity["tcbLevels"]:
        if svn >= level["tcb"]["isvsvn"]:
            if level["tcbStatus"] not in TDX_QE_STATUSES:
                raise QuoteInvalid("Unrecognized QE TCB status " + str(level["tcbStatus"]))
            return level["tcbStatus"], list(level.get("advisoryIDs") or [])
    raise QuoteInvalid("The quoting enclave's SVN is below every level Intel lists")


def tdx_problems(report):
    attributes, problems = int.from_bytes(report["td_attributes"], "little"), []
    if attributes & 0x01:
        problems.append("the TD runs in debug mode: the host can read its memory and registers")
    if attributes & 0x70:
        problems.append("TD profiling is enabled")
    if attributes & TDX_RESERVED_ATTRIBUTES:
        problems.append("reserved TD attribute bits are set")
    if attributes & (1 << 29):
        problems.append("the TD can be migrated to another machine")
    if attributes & (1 << 17):
        problems.append("service TD extensions are enabled")
    if not attributes & (1 << 28):
        problems.append("SEPT_VE_DISABLE is off")
    if report.get("mr_service_td", bytes(48)) != bytes(48):
        problems.append("a service TD is bound to this TD")
    return problems


def tdx_tcb(quote, chain, collateral, root, at):
    crl_data = [bytes.fromhex(collateral[name]) for name in ("root_ca_crl", "pck_crl")]
    moments = [tdx_time(json.loads(collateral[name])["issueDate"]) for name in ("tcb_info", "qe_identity")]
    at = max([at] + moments + [utc_time(x509.load_der_x509_crl(data), "last_update") for data in crl_data])
    crls = {root.subject.public_bytes(): tdx_crl(crl_data[0], root, at, "Intel's root revocation list")}
    pck_ca = tdx_chain(tdx_certificates(collateral["pck_crl_issuer_chain"]), root, at,
                       "The PCK revocation list issuer", crls)[0]
    crls[pck_ca.subject.public_bytes()] = tdx_crl(crl_data[1], pck_ca, at, "The PCK revocation list")
    tcb_info = tdx_document(collateral, "tcb_info", root, crls, at, "Intel's TCB Info")
    identity = tdx_document(collateral, "qe_identity", root, crls, at, "Intel's QE Identity")
    tdx_current(tcb_info, at, "Intel's TCB Info")
    tdx_current(identity, at, "Intel's QE Identity")
    if tcb_info.get("id") != "TDX" or tcb_info.get("version", 0) < 3:
        raise QuoteInvalid("The collateral's TCB Info is not for TDX")
    if identity.get("id") != "TD_QE" or identity.get("version") not in (2, 3):
        raise QuoteInvalid("The collateral's QE Identity is not for the TDX quoting enclave")
    chain = tdx_chain(chain, root, at, "The PCK certificate chain", crls)
    if chain[-1].subject != pck_ca.subject:
        raise QuoteInvalid("The PCK certificate and the revocation list come from different Intel CAs")
    qe_status, qe_advisories = tdx_check_qe(quote["qe_report"], identity)
    platform, report = tdx_pck(chain[0]), quote["report"]
    if bytes.fromhex(tcb_info["fmspc"]) != platform["fmspc"]:
        raise QuoteInvalid("Intel's TCB Info is for another platform (FMSPC)")
    status, advisories, date = tdx_platform_level(tcb_info, platform["cpu_svn"], platform["pce_svn"],
                                                  report["tee_tcb_svn"])
    tdx_check_module(tcb_info, report)
    current = None
    if "tee_tcb_svn2" in report:
        current = tdx_converge(tdx_platform_level(tcb_info, platform["cpu_svn"], platform["pce_svn"],
                                                  report["tee_tcb_svn2"])[0], qe_status)
    status = tdx_converge(status, qe_status)
    advisories += [a for a in qe_advisories if a not in advisories]
    if status == "Revoked" or current == "Revoked":
        raise QuoteInvalid("Intel has revoked this platform's TCB")
    if current:
        status = tdx_relaunch(status, current)
    return {"status": status, "advisory_ids": advisories, "tcb_date": date, "qe_status": qe_status,
            "collateral_issued": tcb_info["issueDate"], "evaluated_at": at.isoformat(),
            "revocation": "PCK chain checked against Intel's revocation lists",
            "detail": "Intel TCB status " + status + (" with " + ", ".join(advisories[:12]) if advisories else "")
                      + "; TCB level of " + str(date) + ", quoting enclave " + qe_status + "; Intel collateral issued "
                      + str(tcb_info["issueDate"]) + ", evaluated at " + at.isoformat()}


def tdx_verify(raw, binding, at, collateral=None):
    root, quote, at = tdx_root(), tdx_quote(raw), tdx_time(at)
    chain = tdx_chain(tdx_certificates(quote["pck_chain"]), root, at, "The PCK certificate chain")
    names = [", ".join(a.value for a in c.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)) for c in chain]
    if len(chain) != 2 or names[0] != "Intel SGX PCK Certificate" or names[1] not in INTEL_PCK_CAS:
        raise QuoteInvalid("The quote's certificates are not a PCK certificate under an Intel SGX PCK CA")
    pck, qe = chain[0], quote["qe_report"]
    tdx_signature(pck.public_key(), quote["qe_signature"], qe, "The quoting enclave report")
    if len(quote["qe_auth"]) != 32 or \
            qe[320:384] != hashlib.sha256(quote["attestation_key"] + quote["qe_auth"]).digest() + bytes(32):
        raise QuoteInvalid("The quoting enclave report does not name the key that signed the quote")
    if qe[128:160] != INTEL_TD_QE_SIGNER or struct.unpack_from("<H", qe, 256)[0] != 2 or qe[48] & 0x02:
        raise QuoteInvalid("The quoting enclave report is not from Intel's TDX quoting enclave in production mode")
    try:
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + quote["attestation_key"])
    except ValueError:
        raise QuoteInvalid("The quote's attestation key is not a P-256 point") from None
    tdx_signature(key, quote["signature"], quote["signed"], "The TD report")
    report = quote["report"]
    problems = tdx_problems(report)
    if problems:
        raise QuoteInvalid("; ".join(problems))
    if report["report_data"] != hashlib.sha512(canonical(binding)).digest():
        raise QuoteInvalid("The quote's report data is not SHA-512 of this record: it vouches for something else")
    platform, tcb = tdx_pck(pck), None
    if collateral:
        try:
            tcb = tdx_tcb(quote, chain, collateral, root, at)
        except QuoteInvalid:
            raise
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
            raise QuoteInvalid("Intel's collateral is incomplete or unreadable: " + type(exc).__name__) from None
    return {"quote_version": quote["version"], "pck_ca": names[1], "fmspc": platform["fmspc"].hex(),
            "pck_sha256": pck.fingerprint(hashes.SHA256()).hex(), "qe_svn": struct.unpack_from("<H", qe, 258)[0],
            **{name: report[name].hex() for name in TDX_MEASUREMENTS}, "td_attributes": report["td_attributes"].hex(),
            "tcb": tcb}


def tdx_check(evidence, binding, at, source, binds):
    if evidence.get("error") or not evidence.get("quote"):
        return {"status": "missing", "detail": "no Intel TDX quote",
                **({"error": str(evidence["error"])[:200]} if evidence.get("error") else {})}
    try:
        found = tdx_verify(bytes.fromhex(evidence["quote"]), binding, at, evidence.get("collateral"))
    except (ValueError, KeyError, TypeError, IndexError, struct.error) as exc:
        return {"status": "fail", "detail": str(exc) or type(exc).__name__}
    status = "pass"
    if found["tcb"] is None:
        status, found["tcb"] = "partial", {
            "status": "not checked", "detail": "TCB status not checked (no collateral in the " + source + ")",
            "revocation": "not checked",
            **({"collector_error": str(evidence["collateral_error"])[:200]} if evidence.get("collateral_error") else {})}
    return {"status": status, **found, "binds": binds}


def tdx_summary(quotes):
    states = {q["status"] for q in quotes}
    return {"status": "pass" if states == {"pass"} else "partial" if states <= {"pass", "partial"} else "fail",
            "checked": "offline",
            "root": "Intel SGX Root CA pinned in this verifier", "root_sha256": INTEL_SGX_ROOT_SHA256,
            "quotes": quotes, "not_checked": TDX_NOT_CHECKED}


def tdx_start_binding(run):
    value = {"format": "tgwitness-tdx-start-v1", "public_key": run.get("public_key"), "run_id": run.get("run_id"),
             "source_tree_sha256": run.get("source_tree_sha256"), "host": run.get("host")}
    if "source_policy" in run:
        value["source_policy"] = run["source_policy"]
    return value


def verify_tdx_starts(starts, public_key):
    runs = [(event, event["payload"]["run"] if isinstance(event["payload"].get("run"), dict) else {}) for event in starts]
    if not any(run.get("tdx_start") for _, run in runs):
        return None
    quotes = []
    for event, run in runs:
        evidence = run["tdx_start"] if isinstance(run.get("tdx_start"), dict) else {}
        if evidence.get("quote") and run.get("public_key") != public_key:
            entry = {"status": "fail", "detail": "the quoted start names another key than this journal's"}
        else:
            entry = tdx_check(evidence, tdx_start_binding(run), event["observed_at"], "archive",
                              "the start record: journal key, run, source tree and host")
        quotes.append({"record": event["seq"], "at": event["observed_at"], **entry})
    return tdx_summary(quotes)


def verify_collector_attestation(data, expected_fingerprint=None):
    record = data.get("format") in ATTESTATION_RECORDS
    answer = (data.get("collector") or {}).get("statement") if record else data
    if not isinstance(answer, dict) or "statement" not in answer or "signature" not in answer:
        raise ValueError("The record carries no signed collector statement")
    statement = authenticate_statement(answer)
    if statement.get("format") != "tgwitness-assurance-v1":
        raise VerifierTooOld("Unsupported collector statement format")
    fp = fingerprint(statement["public_key"])
    if statement.get("fingerprint") != fp:
        raise ValueError("The statement's fingerprint does not belong to its key")
    if record and data["collector"].get("fingerprint") not in (None, fp):
        raise ValueError("The record names another collector key than its signed statement")
    if expected_fingerprint and fp != expected_fingerprint:
        raise ValueError("Public key differs from the independently trusted fingerprint")
    result = {"format": statement["format"], "fingerprint": fp, "key_pinned": bool(expected_fingerprint),
              **{name: statement.get(name) for name in ("created_at", "run_id", "run_event_seq", "version",
                                                        "source_tree_sha256", "challenge")}}
    if isinstance(answer.get("tdx"), dict):
        entry = tdx_check(answer["tdx"], statement, statement.get("created_at"), "file",
                          "the signed collector statement: key, challenge, run and host")
        result["tdx"] = tdx_summary([{"at": statement.get("created_at"), **entry}])
    return result


def tdx_lines(tdx):
    if not tdx:
        return []
    lines = []
    for quote in tdx["quotes"]:
        where = "Intel TDX quote" + (" at record " + str(quote["record"]) if "record" in quote else "")
        if quote["status"] not in ("pass", "partial"):
            lines.append(where + ": " + quote["status"] + " · " + quote["detail"]
                         + (" (" + quote["error"] + ")" if quote.get("error") else ""))
            continue
        lines.append(where + ": verified offline; signature, quoting enclave and PCK chain to the pinned Intel SGX "
                     "Root CA are valid (quote v" + str(quote["quote_version"]) + ", " + quote["pck_ca"] + ", FMSPC "
                     + quote["fmspc"] + ")")
        lines += [{"report_data": "REPORTDATA"}.get(name, name.upper()) + ": " + quote[name] for name in TDX_MEASUREMENTS]
        lines.append("REPORTDATA is SHA-512 of " + quote["binds"])
        lines.append(quote["tcb"]["detail"])
    lines.append("Not checked offline: " + tdx["not_checked"])
    return lines


ERS_RECORD = re.compile(r"anchors/(checkpoint-\d{12,})(?:\.renewal-(\d{1,6}))?\.ers")
ERS_CONTAINER = "META-INF/evidencerecord.ers"
ERS_SHA2 = {"2.16.840.1.101.3.4.2.1": "SHA-256", "2.16.840.1.101.3.4.2.2": "SHA-384",
            "2.16.840.1.101.3.4.2.3": "SHA-512"}


def ers_algorithm_name(algorithm):
    return ERS_SHA2.get(algorithm) or DIGEST_NAMES.get(algorithm) or algorithm


def ers_tlv(tag, body):
    size = len(body)
    if size < 0x80:
        return bytes([tag, size]) + body
    length = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(length)]) + length + body


def ers_reply(token):
    return ers_tlv(0x30, ers_tlv(0x30, b"\x02\x01\x00") + token)


def ers_algorithm(data, start, end):
    items = children(data, start, end)
    if not items or items[0][0] != 0x06:
        raise ValueError("Malformed hash algorithm in the evidence record")
    found = oid(data, *items[0][2:])
    if found not in DIGESTS and found not in DIGEST_NAMES:
        raise ValueError("Unsupported hash algorithm in the evidence record: " + found)
    return found


def ers_signer(reply, token):
    try:
        items = children(reply, token["signer"][2], token["signer"][3])
        if len(items) < 4 or items[3][0] != 0xA0:
            return None
        algorithm, named, _ = signing_certificate_hash(reply, signed_attributes(reply, items[3][2], items[3][3]))
        for data in token["certificates"]:
            if certificate_fingerprint(algorithm, data) == named:
                return x509.load_der_x509_certificate(data)
    except (ValueError, TypeError, IndexError, KeyError):
        return None
    return None


def ers_stamp(data, start, value_start, end):
    fields = children(data, value_start, end)
    tags = [tag for tag, *_ in fields[:-1]]
    if not fields or fields[-1][0] != 0x30 or tags != sorted(set(tags)) or not set(tags) <= {0xA0, 0xA1, 0xA2}:
        raise ValueError("Malformed ArchiveTimeStamp")
    token = data[fields[-1][1]:fields[-1][3]]
    reply = ers_reply(token)
    found = timestamp_token(reply)
    info = tst_info(found["tst"])
    algorithm, partials = None, []
    for tag, _, field_start, field_end in fields[:-1]:
        if tag == 0xA0:
            algorithm = ers_algorithm(data, field_start, field_end)
        elif tag == 0xA2:
            for kind, _, list_start, list_end in children(data, field_start, field_end):
                values = children(data, list_start, list_end)
                if kind != 0x30 or not values or any(value[0] != 0x04 for value in values):
                    raise ValueError("Malformed reduced hash tree")
                partials.append([data[s:e] for _, _, s, e in values])
    if algorithm is None:
        if info["algorithm"] not in DIGESTS and info["algorithm"] not in DIGEST_NAMES:
            raise ValueError("Unsupported hash algorithm in the evidence record: " + info["algorithm"])
        algorithm = info["algorithm"]
    if info["algorithm"] != algorithm:
        raise ValueError("A time stamp in the evidence record uses a different hash algorithm than its hash tree")
    return {"raw": data[start:end], "token": token, "reply": reply, "partials": partials, "algorithm": algorithm,
            "hash": info["hash"], "time": info["time"], "signer": ers_signer(reply, found)}


def ers_parse(data):
    tag, start, end = der(data, 0)
    if tag != 0x30 or end != len(data):
        raise ValueError("Not an RFC 4998 evidence record")
    items = children(data, start, end)
    if (len(items) < 3 or items[0][0] != 0x02 or data[items[0][2]:items[0][3]] != b"\x01" or items[1][0] != 0x30
            or items[-1][0] != 0x30 or [tag for tag, *_ in items[2:-1]] not in ([], [0xA0])):
        raise ValueError("Not an RFC 4998 evidence record version 1, or an encrypted one")
    declared = [ers_algorithm(data, s, e) for _, _, s, e in children(data, items[1][2], items[1][3])]
    chains = []
    for kind, chain_start, value_start, value_end in children(data, items[-1][2], items[-1][3]):
        if kind != 0x30:
            raise ValueError("Malformed ArchiveTimeStampChain")
        stamps = []
        for stamp_kind, stamp_start, stamp_value, stamp_end in children(data, value_start, value_end):
            if stamp_kind != 0x30:
                raise ValueError("Malformed ArchiveTimeStamp")
            stamps.append(ers_stamp(data, stamp_start, stamp_value, stamp_end))
        if not stamps:
            raise ValueError("Empty ArchiveTimeStampChain")
        chains.append({"raw": data[chain_start:value_end], "algorithm": stamps[0]["algorithm"], "stamps": stamps})
    if not chains:
        raise ValueError("Empty ArchiveTimeStampSequence")
    return {"algorithms": declared, "chains": chains}


def ers_node(algorithm, values):
    return values[0] if len(values) == 1 else hashed(algorithm, b"".join(sorted(values)))


def ers_root(algorithm, values, partials):
    if not partials:
        if len(values) != 1:
            raise ValueError("A data group needs a reduced hash tree")
        return values[0]
    if any(value not in partials[0] for value in values):
        raise ValueError("A data object is not in the first hash list of the reduced hash tree")
    current = ers_node(algorithm, partials[0])
    for siblings in partials[1:]:
        current = ers_node(algorithm, [current, *siblings])
    return current


def ers_check(data, measure, roots=None, now=None):
    record = ers_parse(data)
    previous, stamps, other, signatures = [], [], 0, []
    for index, chain in enumerate(record["chains"]):
        algorithm, where = chain["algorithm"], " of chain " + str(index + 1)
        if algorithm not in record["algorithms"]:
            raise ValueError("Chain " + str(index + 1) + " uses a hash algorithm the evidence record does not declare")
        sequence = hashed(algorithm, ers_tlv(0x30, b"".join(previous)))
        for position, stamp in enumerate(chain["stamps"]):
            if stamp["algorithm"] != algorithm:
                raise ValueError("Chain " + str(index + 1) + " mixes hash algorithms")
            if position:
                values = [hashed(algorithm, chain["stamps"][position - 1]["token"])]
            elif index:
                values = [hashed(algorithm, value + sequence) for value in measure(algorithm)]
            else:
                values = measure(algorithm)
            if ers_root(algorithm, values, stamp["partials"]) != stamp["hash"]:
                raise ValueError("ArchiveTimeStamp " + str(position + 1) + where + " does not cover its data")
            if not index and not position and stamp["partials"]:
                other = len([value for value in stamp["partials"][0] if value not in values])
            if roots is not None:
                status, last_signer = tsa_signature_check(stamp["reply"], roots)
                signatures.append(status)
            if stamps and stamp["time"] < stamps[-1]["time"]:
                raise ValueError("ArchiveTimeStamp " + str(position + 1) + where + " is older than the one it renews")
            stamps.append(stamp)
        previous.append(chain["raw"])
    late, proven = [], 0
    for position in range(1, len(stamps)):
        signer = stamps[position - 1]["signer"]
        if signer is not None and stamps[position]["time"] > utc_time(signer, "not_valid_after"):
            late.append({"time": stamp_time(stamps[position]["time"]),
                         "previous_expired": stamp_time(utc_time(signer, "not_valid_after"))})
            proven = position
    newest, now = stamps[-1], now or datetime.now(timezone.utc)
    expires = utc_time(newest["signer"], "not_valid_after") if newest["signer"] is not None else None
    protection = {"time": stamp_time(newest["time"]), "algorithm": ers_algorithm_name(newest["algorithm"]),
                  "signer": newest["signer"].subject.rfc4514_string() if newest["signer"] is not None else None,
                  "expires": stamp_time(expires) if expires else None,
                  "state": "unknown" if expires is None else "in force" if now <= expires else "expired"}
    if signatures and signatures[-1] == TSA_CHECKED:
        protection.update(qualified_timestamp(newest["reply"], last_signer))
    chains = record["chains"]
    signature = ("not checked (use --tsa-ca)" if roots is None else TSA_CHECKED if set(signatures) == {TSA_CHECKED}
                 else TSA_NO_MATCHING_ROOT)
    return {"record": record, "signature": signature, "chains": len(chains), "stamps": len(stamps),
            "timestamp_renewals": len(stamps) - len(chains), "hash_tree_renewals": len(chains) - 1,
            "algorithms": [ers_algorithm_name(chain["algorithm"]) for chain in chains],
            "earliest": stamp_time(stamps[0]["time"]), "proven_from": stamp_time(stamps[proven]["time"]),
            "late_renewals": late, "newest": protection, "other_hashes": other}


def ers_extends(before, after):
    old, new = before["chains"], after["chains"]
    if len(new) < len(old) or any(
            [s["raw"] for s in new[i]["stamps"][:len(chain["stamps"])]] != [s["raw"] for s in chain["stamps"]]
            or (i < len(old) - 1 and new[i]["raw"] != chain["raw"]) for i, chain in enumerate(old)):
        raise ValueError("A renewal changes the earlier evidence")


def ers_stream(archive, name, algorithm):
    if algorithm not in DIGESTS:
        return hashed(algorithm, read_member(archive, name, MAX_JSON_BYTES))
    hasher = hashes.Hash(DIGESTS[algorithm]())
    with archive.open(name) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.finalize()


def ers_entry(summary, roots):
    return {**{key: value for key, value in summary.items() if key != "record"},
            "signature": summary.get("signature") or ("not checked (use --tsa-ca)" if roots is None else TSA_CHECKED)}


def verify_evidence_records(archive, names, container=(), tsa_ca=None, now=None):
    roots = tsa_roots(tsa_ca) if tsa_ca else None
    found = {}
    for name in names:
        match = ERS_RECORD.fullmatch(name)
        if match:
            found.setdefault(match[1], []).append((int(match[2] or 0), name))
    entries = []
    for stem, files in sorted(found.items()):
        checkpoint = "anchors/" + stem + ".json"
        if checkpoint not in names:
            raise ValueError("Evidence record without its checkpoint: " + files[0][1])
        data = read_member(archive, checkpoint)
        measure = lambda algorithm, data=data: [hashed(algorithm, data)]
        summary = before = None
        for _, name in sorted(files):
            try:
                summary = ers_check(read_member(archive, name), measure, roots, now)
                if before is not None:
                    ers_extends(before, summary["record"])
            except (ValueError, TypeError, IndexError, KeyError) as exc:
                raise ValueError("Evidence record " + name + " is invalid: " + str(exc)) from None
            before = summary["record"]
        statement = strict_json(data).get("statement") or {}
        entries.append({"subject": "checkpoint", "checkpoint": stem + ".json", "event_count": statement.get("event_count"),
                        "files": [name for _, name in sorted(files)], **ers_entry(summary, roots)})
    if ERS_CONTAINER in container:
        objects = sorted(name for name in names if name != "mimetype" and not name.startswith("META-INF/"))
        measured = {}

        def measure(algorithm):
            if algorithm not in measured:
                measured[algorithm] = [ers_stream(archive, name, algorithm) for name in objects]
            return measured[algorithm]
        try:
            summary = ers_check(read_member(archive, ERS_CONTAINER), measure, roots, now)
        except (ValueError, TypeError, IndexError, KeyError) as exc:
            raise ValueError("Evidence record " + ERS_CONTAINER + " is invalid: " + str(exc)) from None
        entries.append({"subject": "export", "file": ERS_CONTAINER, "files_covered": len(objects),
                        **ers_entry(summary, roots)})
    if not entries:
        return None
    earliest = min(entries, key=lambda entry: entry["proven_from"])
    weakest = min(entries, key=lambda entry: (entry["newest"]["state"] == "in force",
                                              entry["newest"]["expires"] or "", entry["newest"]["time"]))
    return {"records": entries,
            "earliest": {"time": earliest["proven_from"], "subject": earliest["subject"],
                         "event_count": earliest.get("event_count")},
            "newest": weakest["newest"],
            "signature": "not checked (use --tsa-ca)" if roots is None else TSA_CHECKED if all(
                entry["signature"] == TSA_CHECKED for entry in entries) else TSA_NO_MATCHING_ROOT}


def ers_lines(records, t):
    rows, checked = [], records["signature"].startswith("checked")
    shown = lambda value: str(value).replace("T", " ").replace("Z", " UTC")
    points = [entry for entry in records["records"] if entry["subject"] == "checkpoint"]
    if points:
        numbers = sorted(int(item["checkpoint"][11:-5]) for item in points)
        rows.append((points, t("checkpoints: {n} (#{first}–#{last})", n=len(points), first=numbers[0],
                                 last=numbers[-1]) if len(points) > 1 else t("checkpoint #{n}", n=numbers[0])))
    rows += [([entry], t("{n} export files", n=entry["files_covered"]))
             for entry in records["records"] if entry["subject"] == "export"]
    lines = []
    for group, subject in rows:
        late = [item for entry in group for item in entry["late_renewals"]]
        states = {entry["newest"]["state"] for entry in group}
        state = "ok" if checked and not late and states == {"in force"} else "warn"
        detail = subject + " · " + t("{chains} chain(s), {stamps} time stamp(s) · renewals: {timestamp} time stamp, "
                                     "{tree} hash tree", chains=sum(e["chains"] for e in group),
                                     stamps=sum(e["stamps"] for e in group),
                                     timestamp=sum(e["timestamp_renewals"] for e in group),
                                     tree=sum(e["hash_tree_renewals"] for e in group))
        notes = [t("hash trees, renewals and order checked; data objects covered")]
        notes.append(t("signature chained to your root" if checked else "signature not checked: add --tsa-ca"))
        notes.append(t("revocation not checked (no OCSP/CRL in the archive)"))
        first = min(group, key=lambda entry: entry["proven_from"])
        when = shown(first["proven_from"]) + (" (" + t("records 1–{n}", n=first["event_count"]) + ")"
                                              if first.get("event_count") else "")
        notes.append(t("earliest proven time: {time}", time=when) if checked
                     else t("earliest time stated by the time stamps: {time}", time=when))
        newest = min((entry["newest"] for entry in group),
                     key=lambda item: (item["state"] == "in force", item["expires"] or "", item["time"]))
        text = t("newest protection: {algorithm} · time stamp of {time}", algorithm=newest["algorithm"],
                 time=shown(newest["time"]))
        if newest["state"] == "in force":
            text += " · " + t("signing certificate valid until {time}", time=shown(newest["expires"]))
        elif newest["state"] == "expired":
            text += " · " + t("signing certificate expired {time}: renew with a new time stamp",
                              time=shown(newest["expires"]))
        else:
            text += " · " + t("the token does not carry its signing certificate")
        notes.append(text)
        lines.append((state, "Evidence records (RFC 4998)", detail, notes))
        lines += [("warn", "Timestamp warning",
                   t("renewed at {time}, after the previous signing certificate expired ({expired}): earlier times "
                     "are not proven", time=shown(item["time"]), expired=shown(item["previous_expired"])), [])
                  for item in late]
    return lines
def is_format(value, name):
    return value in ("tgwitness-" + name, "tgwatch-" + name)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def fingerprint(public_key):
    return hashlib.sha256(base64.b64decode(public_key, validate=True)).hexdigest()


MERKLE_EMPTY = hashlib.sha256(b"").digest()


def merkle_leaf(event_hash):
    return hashlib.sha256(b"\x00" + bytes.fromhex(event_hash)).digest()


def merkle_node(left, right):
    return hashlib.sha256(b"\x01" + left + right).digest()


def hash_bytes(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Malformed SHA-256 commitment")
    return bytes.fromhex(value)


class MerkleFrontier:
    def __init__(self):
        self.nodes = []
        self.count = 0

    def append(self, event_hash):
        node, level, count = merkle_leaf(event_hash), 0, self.count
        while count & 1:
            node = merkle_node(self.nodes[level], node)
            self.nodes[level] = None
            count >>= 1
            level += 1
        if level == len(self.nodes):
            self.nodes.append(node)
        else:
            self.nodes[level] = node
        self.count += 1

    def root(self):
        result = None
        for node in self.nodes:
            if node is not None:
                result = node if result is None else merkle_node(node, result)
        return result if result is not None else MERKLE_EMPTY


def merkle_path(value):
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError("Malformed or excessive Merkle proof")
    return [hash_bytes(node) for node in value]


def verify_inclusion(event_hash, index, size, root, path):
    if not 0 <= index < size:
        raise ValueError("Merkle leaf outside tree")
    fn, sn, calculated = index, size - 1, merkle_leaf(event_hash)
    for node in merkle_path(path):
        if sn == 0:
            raise ValueError("Excess Merkle inclusion nodes")
        if fn & 1 or fn == sn:
            calculated = merkle_node(node, calculated)
            while fn and not fn & 1:
                fn >>= 1
                sn >>= 1
        else:
            calculated = merkle_node(calculated, node)
        fn >>= 1
        sn >>= 1
    if sn != 0 or calculated != root:
        raise ValueError("Event is not included in committed tree")


def verify_consistency(first, second, first_root, second_root, path):
    nodes = merkle_path(path)
    if not 0 <= first <= second:
        raise ValueError("Invalid Merkle tree sizes")
    if first == 0:
        if nodes or first_root != MERKLE_EMPTY or (second == 0 and second_root != MERKLE_EMPTY):
            raise ValueError("Invalid empty-tree consistency proof")
        return
    if first == second:
        if nodes or first_root != second_root:
            raise ValueError("Equal-size Merkle trees differ")
        return
    if not nodes:
        raise ValueError("Missing Merkle consistency proof")
    if first & (first - 1) == 0:
        nodes.insert(0, first_root)
    fn, sn = first - 1, second - 1
    while fn & 1:
        fn >>= 1
        sn >>= 1
    fr = sr = nodes[0]
    for node in nodes[1:]:
        if sn == 0:
            raise ValueError("Excess Merkle consistency nodes")
        if fn & 1 or fn == sn:
            fr, sr = merkle_node(node, fr), merkle_node(node, sr)
            while fn and not fn & 1:
                fn >>= 1
                sn >>= 1
        else:
            sr = merkle_node(sr, node)
        fn >>= 1
        sn >>= 1
    if sn != 0 or fr != first_root or sr != second_root:
        raise ValueError("Journal does not extend the previously committed tree")


def verify_continuity(value, checkpoint, previous=None, challenge=None):
    statement, proof = value["statement"], value["proof"]
    if (set(value) != {"statement", "signature", "proof"}
            or set(statement) != {"format", "public_key", "event_count", "head_hash", "root", "challenge"}
            or set(proof) != {"from_count", "consistency", "head_path", "previous_head_path"}
            or statement["format"] != "tgwitness-continuity-v1"):
        raise ValueError("Unexpected continuity proof fields")
    count, start = statement["event_count"], proof["from_count"]
    if any(type(n) is not int or not 0 <= n < 2**63 for n in (count, start)) or start > count:
        raise ValueError("Invalid continuity boundary")
    root = hash_bytes(statement["root"])
    hash_bytes(statement["head_hash"])
    if not isinstance(statement["challenge"], str) or not re.fullmatch(r"[0-9a-f]{32}", statement["challenge"]):
        raise ValueError("Missing continuity challenge")
    if statement["challenge"] != challenge:
        raise ValueError("Continuity challenge differs from this check")
    for field in ("public_key", "event_count", "head_hash"):
        if statement[field] != checkpoint[field]:
            raise ValueError("Continuity proof differs from checkpoint: " + field)
    Ed25519PublicKey.from_public_bytes(base64.b64decode(statement["public_key"], validate=True)).verify(
        base64.b64decode(value["signature"], validate=True), canonical(statement))
    if count:
        verify_inclusion(statement["head_hash"], count - 1, count, root, proof["head_path"])
    elif root != MERKLE_EMPTY or statement["head_hash"] != "0" * 64 or proof["head_path"]:
        raise ValueError("Invalid empty journal commitment")
    expected = previous["event_count"] if previous else 0
    if start != expected:
        raise ValueError("Continuity proof starts at a different retained boundary")
    if start:
        verify_inclusion(previous["head_hash"], start - 1, count, root, proof["previous_head_path"])
    elif proof["previous_head_path"]:
        raise ValueError("Unexpected previous-head proof for empty journal")
    if previous and previous.get("root"):
        verify_consistency(start, count, hash_bytes(previous["root"]), root, proof["consistency"])
    elif start == 0:
        verify_consistency(0, count, MERKLE_EMPTY, root, proof["consistency"])
    else:


        merkle_path(proof["consistency"])
    return statement


PARALLEL = {"jobs": 1, "executor": None}
PARALLEL_JOBS_LIMIT = 16
PARALLEL_EVENTS_AFTER = 5000
PARALLEL_EVENT_BATCH = 2000
PARALLEL_HASH_BYTES = 64 * 1024**2


def parallel_jobs(value=None):
    if value is not None:
        jobs = (os.cpu_count() or 1) if value == "auto" else int(value)
        if jobs < 1:
            raise ValueError("--jobs needs a positive number or auto")
        PARALLEL["jobs"] = min(jobs, PARALLEL_JOBS_LIMIT)
    return PARALLEL["jobs"]


def parallel_pool():
    if PARALLEL["jobs"] < 2:
        return None
    if PARALLEL["executor"] is None:
        import concurrent.futures
        import multiprocessing
        PARALLEL["executor"] = concurrent.futures.ProcessPoolExecutor(
            PARALLEL["jobs"], mp_context=multiprocessing.get_context("spawn"))
    return PARALLEL["executor"]


def parallel_shutdown():
    executor, PARALLEL["executor"] = PARALLEL["executor"], None
    if executor is not None:
        executor.shutdown(wait=True, cancel_futures=True)


def journal_batch(public_key, first, lines):
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
    for seq, line in enumerate(lines, first):
        try:
            event = line if isinstance(line, dict) else strict_json(line)
            calculated = hashlib.sha256(canonical({k: event[k] for k in FIELDS})).hexdigest()
        except (ValueError, KeyError, TypeError):
            return seq, "content"
        if event["hash"] != calculated:
            return seq, "content"
        try:
            key.verify(base64.b64decode(event["signature"], validate=True), bytes.fromhex(calculated))
        except (InvalidSignature, ValueError, TypeError):
            return seq, "signature"
    return None


def journal_failure(found):
    seq, reason = found
    if reason == "signature":
        raise InvalidSignature("Invalid signature at event " + str(seq))
    raise ValueError("Changed content at event " + str(seq))


class JournalChecks:
    def __init__(self, public_key, pool=None, jobs=None):
        self.public_key, self.pending, self.first, self.lines = public_key, [], None, []
        self.pool = parallel_pool() if pool is None else pool
        self.jobs = parallel_jobs() if jobs is None else jobs

    def add(self, seq, line):
        if not self.lines:
            self.first = seq
        self.lines.append(line)
        if len(self.lines) >= PARALLEL_EVENT_BATCH:
            self.submit()

    def submit(self):
        if self.lines:
            self.pending.append(self.pool.submit(journal_batch, self.public_key, self.first, self.lines))
            self.lines = []
        while len(self.pending) > 3 * self.jobs:
            found = self.pending.pop(0).result()
            if found:
                self.abandon()
                journal_failure(found)

    def settle(self):
        self.submit()
        pending, self.pending = self.pending, []
        for index, future in enumerate(pending):
            found = future.result()
            if found:
                for rest in pending[index + 1:]:
                    rest.cancel()
                journal_failure(found)

    def abandon(self):
        for future in self.pending:
            future.cancel()
        self.pending, self.lines = [], []


def member_hashes(path, names):
    found = {}
    with zipfile.ZipFile(path) as archive:
        for name in names:
            digest = hashlib.sha256()
            with archive.open(name) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            found[name] = digest.hexdigest()
    return found


class MemberHashes:
    def __init__(self, archive, path, names):
        self.archive, self.names, self.futures = archive, list(names), []
        sizes = {info.filename: info.compress_size for info in archive.infolist()}
        pool = parallel_pool() if isinstance(path, (str, os.PathLike)) else None
        if pool is None or len(self.names) < 2 or sum(sizes.get(n, 0) for n in self.names) < PARALLEL_HASH_BYTES:
            return
        buckets = [[0, []] for _ in range(2 * PARALLEL["jobs"])]
        for name in sorted(self.names, key=lambda n: -sizes.get(n, 0)):
            bucket = min(buckets, key=lambda b: b[0])
            bucket[0] += sizes.get(name, 0) + 4096
            bucket[1].append(name)
        self.futures = [pool.submit(member_hashes, os.fspath(path), names) for _, names in buckets if names]

    def result(self):
        if not self.futures:
            return {name: member_digest(self.archive, name) for name in self.names}
        found = {}
        for future in self.futures:
            found.update(future.result())
        self.futures = []
        return found

    def cancel(self):
        for future in self.futures:
            future.cancel()
        self.futures = []
LIVENESS_GAP_SECONDS = 180
CHANNEL_IDS_BELOW = -1000000000000
MESSAGE_KINDS = ("message.new", "message.snapshot", "message.edited", "message.recovered",
                 "message.deleted", "message.missing_on_recheck")
INTERRUPTIONS = {"transport_disconnected": "connection to Telegram lost",
                 "authorization_required": "Telegram signed the account out",
                 "resume_failed": "observation could not resume after a restart"}
SESSION_NOTES = {"updates_diverted": "Telegram's update counter grew while no update reached this session",
                 "session_revoked_externally": "this session left Telegram's session list while its connection kept working",
                 "concurrent_sessions_at_start": "other sessions were signed in when observation started",
                 "probe_ack_missed_live": "the witness answered a probe, but the answer reached this session only "
                                          "from history, not live"}
SESSION_WINDOWS = ("updates_diverted", "session_revoked_externally", "probe_ack_missed_live")
PROBE_KINDS = {"probe.sent": "sent", "probe.acked": "answered live", "probe.unanswered": "unanswered",
               "probe.inconclusive": "inconclusive"}
WITNESS_PROBE_KINDS = {"probe.seen": "seen", "probe.ack_sent": "answered", "probe.ack_failed": "answer failed"}
SOURCE_KINDS = ("message.new", "message.snapshot", "message.recovered", "message.edited")
SOURCE_GROUPS = (("live observation", ("live_update", "update_recovery")),
                 ("history reads", ("history_snapshot", "baseline_snapshot", "new_chat_snapshot", "history_acquisition",
                                    "recheck")),
                 ("panel actions", ("panel_action", "panel_button_check")))
KEY_ORIGINS = {"created": "created by signing in from this workspace", "imported": "imported from an existing session"}
LOGIN_METHODS = {"qr": "QR code", "phone_code": "phone code", "session_import": "session import"}
ACCOUNT_LOSS = {"account_banned": "account banned", "account_deleted": "account deleted",
                "account_frozen": "account frozen", "session_duplicated": "session used in two places",
                "session_revoked": "session revoked", "session_expired": "session expired",
                "session_ended": "session no longer recognised", "not_authorized": "no reason given"}


def missing_ranges(ordered):
    return [(a + 1, b - 1) for a, b in zip(ordered, ordered[1:]) if b - a > 1]


def numbered_per_chat(chat_id):
    return isinstance(chat_id, int) and chat_id < CHANNEL_IDS_BELOW


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class Coverage:
    def __init__(self, gap_settings=None, *, chats_selected=False, senders_selected=False):
        self.sequences = Sequences(gap_settings, chats_selected=chats_selected, senders_selected=senders_selected)
        self.periods, self.gaps, self.notes = [], [], []
        self.start = self.alive = self.closed_at = self.close_reason = None
        self.observing = self.active = False
        self.run_id = None
        self.ids, self.titles = {}, {}
        self.first = self.last = None
        self.allowed = LIVENESS_GAP_SECONDS
        self.session = {}
        self.held, self.windows, self.sources, self.sealed_run = {}, [], {}, False

    def open(self, at):
        if self.held:
            self.alive = at
            return
        if self.closed_at is not None:
            self.gaps.append({"from": self.closed_at, "to": at, "reason": self.close_reason})
            self.closed_at = None
        self.start, self.alive, self.observing = at, at, True

    def close(self, at, reason):
        if self.observing:
            self.periods.append({"from": self.start, "to": at})
            self.observing, self.closed_at, self.close_reason = False, at, reason

    def hold(self, reason, at):
        self.close(at, SESSION_NOTES[reason])
        self.held.setdefault(reason, at)

    def release(self, reason, at, resume=False):
        since = self.held.pop(reason, None)
        if since is not None:
            self.windows.append({"from": since, "to": at, "reason": reason})
            if resume and self.active:
                self.open(at)

    def add(self, event):
        at, kind, payload, chat_id = event["observed_at"], event["kind"], event["payload"], event["chat_id"]
        self.first, self.last = self.first or at, at
        if self.observing and kind not in ("observation.started", "process.started"):
            silent = (parse_time(at) - parse_time(self.alive)).total_seconds()
            if silent > self.allowed:
                self.close(self.alive, "no capture heartbeat for " + str(round(silent / 60)) + " min while observing: "
                           "the process stopped, froze or the computer slept")
        heartbeat = (kind == "collector.heartbeat" and self.active
                     and (self.run_id is None or payload.get("run_id") == self.run_id))
        interval = payload.get("interval_seconds") if heartbeat else \
            (payload.get("parameters") or {}).get("heartbeat_seconds") if kind == "observation.started" else None
        if type(interval) is int and interval > 0:
            self.allowed = max(LIVENESS_GAP_SECONDS, 3 * interval)
        changed = (payload.get("after") or {}).get("heartbeat_seconds") if kind == "parameters.changed" else None
        if type(changed) is int and changed > 0:

            self.allowed = max(self.allowed, 3 * changed)
        if kind == "observation.started":
            self.close(self.alive, "observation restarted")
            self.release("updates_diverted", at)
            self.release("probe_ack_missed_live", at)
            self.open(at)
            self.active, self.run_id = True, payload.get("run_id")
        elif kind == "observation.stopped":
            self.close(at, "observation paused by the operator" if payload.get("reason") == "operator"
                       else "observation stopped: " + str(payload.get("reason") or "unknown"))
            self.release("updates_diverted", at)
            self.release("probe_ack_missed_live", at)
            self.active = False
        elif kind == "process.stopped":
            self.close(at, "collector process stopped")
            self.release("updates_diverted", at)
            self.release("probe_ack_missed_live", at)
            self.active = False
        elif kind == "process.started":
            self.close(self.alive, "collector process ended without an orderly stop")
            self.release("updates_diverted", at)
            self.release("probe_ack_missed_live", at)
            self.active = False
        elif kind == "collector.error":
            self.close(self.alive, "collector error: capture may be incomplete")
            self.notes.append({"at": at, "chat_id": chat_id, "reason": "collector_error",
                               "operation": payload.get("operation"), "error_type": payload.get("error_type")})
            if payload.get("observation_stopped") is True:
                self.active = False
        elif kind == "connection.closed" and payload.get("role") in (None, "current"):
            self.close(at, "connection to Telegram closed")
        elif kind == "connection.stalled":
            end = at
            try:
                if self.observing and parse_time(self.start) <= parse_time(payload.get("last_response_at")) <= parse_time(at):
                    end = payload["last_response_at"]
            except (AttributeError, TypeError, ValueError):
                pass
            self.close(end, "Telegram stopped answering on the current route")
        elif kind == "connection.restored" and payload.get("reason") == "updates_resumed":
            self.release("updates_diverted", at, resume=True)
        elif kind == "connection.restored" and payload.get("reason") == "probe_ack_live":
            self.release("probe_ack_missed_live", at, resume=True)
        elif kind == "account.authorized":
            self.release("session_revoked_externally", at, resume=True)
        elif kind == "coverage.gap":
            reason = payload.get("reason")
            if chat_id is None and reason in INTERRUPTIONS:
                cause = ACCOUNT_LOSS.get(payload.get("cause")) if reason == "authorization_required" else None
                self.close(at, INTERRUPTIONS[reason] + (": " + cause if cause else ""))
                if reason != "transport_disconnected":
                    self.active = False
            elif chat_id is None and reason in SESSION_WINDOWS:
                self.hold(reason, at)
            else:
                self.notes.append({"at": at, "chat_id": chat_id, "reason": reason})
        elif heartbeat:
            if payload.get("connected") is True:
                if not self.observing:
                    self.open(at)
                self.alive = at
            elif payload.get("connected") is False:
                self.close(at, "collector heartbeat reports Telegram disconnected")
        if chat_id is not None and isinstance(payload.get("title"), str) and kind in (
                "target.changed", "source.discovered", "target.removed"):
            self.titles[chat_id] = payload["title"]
        if kind == "scope.applied":
            for added in payload.get("added") or []:
                self.titles[added.get("chat_id")] = added.get("title")
        if kind in MESSAGE_KINDS and numbered_per_chat(chat_id) and isinstance(event["message_id"], int):
            self.ids.setdefault(chat_id, set()).add(event["message_id"])
        self.session_event(at, kind, payload)
        if kind in SOURCE_KINDS or kind == "capture.opened":
            source = "recorder_capture" if kind == "capture.opened" else payload.get("source")
            source = source if isinstance(source, str) else "unlabelled"
            self.sources[source] = self.sources.get(source, 0) + 1
            if self.sealed_run and kind in SOURCE_KINDS:
                self.sources["inside_sealed_run"] = self.sources.get("inside_sealed_run", 0) + 1
        elif kind in ("sealed.started", "sealed.finished"):
            self.sealed_run = kind == "sealed.started"
        self.sequences.add(event, MESSAGE_KINDS)

    def session_event(self, at, kind, payload):
        s = self.session
        if kind == "account.authorized":
            s["key_origin"], s["login_method"], s["authorized_at"] = (payload.get("key_origin"),
                                                                       payload.get("login_method"), at)
        elif kind == "session.import_warning":
            s.setdefault("import_warning_at", at)
        elif kind == "session.takeover_risk" and isinstance(payload.get("risks"), list):
            names = [r["kind"] for r in payload["risks"] if isinstance(r, dict) and isinstance(r.get("kind"), str)]
            if names:
                s.setdefault("takeover_risks", []).append({"at": at, "risks": names})
        elif kind == "account.security_event":
            counts = s.setdefault("security_events", {})
            name = str(payload.get("event_kind") or "security_notice")
            counts[name] = counts.get(name, 0) + 1
        elif kind == "account.all_other_sessions_terminated":
            s.setdefault("other_sessions_ended", []).append({
                "at": at, "ended": payload.get("sessions_before"), "count": payload.get("sessions_ended"),
                "kept_approver": payload.get("kept_approving_session") is True,
                "interrupted": payload.get("interrupted_by") if isinstance(payload.get("interrupted_by"), str) else None})
        elif kind == "account.password_changed":
            s.setdefault("password_changes", []).append({"at": at, "operation": payload.get("operation")})
        elif kind == "account.phone_call":
            s["phone_calls"] = s.get("phone_calls", 0) + 1
        elif kind in PROBE_KINDS or kind == "coverage.gap" and payload.get("reason") == "probe_ack_missed_live":
            probes = s.setdefault("probes", {})
            name = PROBE_KINDS.get(kind, "answer missed live")
            probes[name] = probes.get(name, 0) + 1
            delay = payload.get("delay_seconds")
            if kind == "probe.acked" and isinstance(delay, (int, float)):
                s["probe_delay_max"] = max(s.get("probe_delay_max", 0), delay)
        elif kind in WITNESS_PROBE_KINDS:
            answers = s.setdefault("probe_answers", {})
            for name in (WITNESS_PROBE_KINDS[kind], "seen live" if kind == "probe.seen" and payload.get("via") == "push"
                         else None):
                if name:
                    answers[name] = answers.get(name, 0) + 1
        elif kind == "session.exclusive_from":
            s.setdefault("only_session", []).append({"from": at, "ended": payload.get("other_sessions_ended"),
                                                    "two_step": payload.get("two_step")})
        elif kind == "session.exclusive_automatic":
            s["only_session_automatic"] = {"at": at, "enabled": payload.get("enabled") is True}
        elif kind == "session.exclusive_postponed":
            s["only_session_postponed"] = s.get("only_session_postponed", 0) + 1
        elif kind == "session.exclusive_ended" and s.get("only_session"):
            s["only_session"][-1]["until"] = at
        elif kind == "session.security_baseline" and payload.get("trigger") == "observation_start" \
                and payload.get("other_sessions") == 0 and type(payload.get("other_sessions")) is int:
            s.setdefault("sessions_at_start", []).append({"at": at, "others": 0})
        elif (kind == "session.concurrent_at_start"
              or kind == "coverage.gap" and payload.get("reason") == "concurrent_sessions_at_start"):
            count = payload.get("concurrent_sessions")
            if type(count) is not int:
                count = len(payload["sessions"]) if isinstance(payload.get("sessions"), list) else None
            s.setdefault("sessions_at_start", []).append({"at": at, "others": count})
        elif kind == "account.sessions" and self.active and isinstance(payload.get("added"), list) and payload["added"]:
            s.setdefault("sessions_added", []).append({"at": at, "added": len(payload["added"])})

    def result(self, ranges_per_chat=50):
        periods = [dict(p) for p in self.periods]
        if self.observing:
            periods.append({"from": self.start, "to": self.alive, "still_observing": True})
        for period in periods:
            period["seconds"] = round((parse_time(period["to"]) - parse_time(period["from"])).total_seconds())
        gaps = [dict(g) for g in self.gaps]
        if not self.observing and self.closed_at is not None:
            gaps.append({"from": self.closed_at, "to": self.last, "reason": self.close_reason,
                         "not_resumed_by_last_record": True})
        windows = [dict(w) for w in self.windows] + [
            {"from": since, "to": self.last, "reason": reason, "not_resumed_by_last_record": True}
            for reason, since in self.held.items()]
        unobserved = []
        for chat_id, ids in sorted(self.ids.items()):
            ordered = sorted(ids)
            holes = missing_ranges(ordered)
            unobserved.append({"chat_id": chat_id, "title": self.titles.get(chat_id),
                               "observed_from": ordered[0], "observed_to": ordered[-1], "observed": len(ordered),
                               "not_observed": sum(high - low + 1 for low, high in holes),
                               "ranges": [{"low": low, "high": high} for low, high in holes[:ranges_per_chat]],
                               "ranges_total": len(holes)})
        return {"continuous": periods, "gaps": gaps, "session_windows": sorted(windows, key=lambda w: w["from"]),
                "record_sources": dict(sorted(self.sources.items())),
                "notes": self.notes[:200], "notes_total": len(self.notes),
                "unobserved_ids": unobserved, "gap_summary": self.sequences.result(self.titles), "first_record": self.first, "last_record": self.last,
                "meaning": "Observation intervals follow connected capture heartbeats from the same run, within three "
                           "heartbeat intervals (at least three minutes). Each interval ends at its last capture "
                           "confirmation or recorded stop. Session windows, while Telegram's update counter grew "
                           "without updates reaching this session or while Telegram no longer listed it, are gaps. "
                           "Message-number gaps describe the observed numbering range.",
                **({"session": self.session} if self.session else {})}


GAP_DEFAULTS = {"gap_analysis": True, "gap_account_sequence": True, "gap_cluster_min": 1, "gap_clusters_listed": 20,
            "gap_service_estimate": False}
WIDE_TYPES = ("private", "groups", "bots")
GAP_MEANING = ("A gap is a message number between two observed messages that this collector never saw. Telegram assigns "
           "these numbers; a gap may be a message Telegram never showed to this account.")
ESTIMATE_MEANING = ("Estimate from the share of service messages among observed numbers. It describes the range "
                    "as a whole; the missing count stays as observed.")


def account_numbered(chat_id):
    return isinstance(chat_id, int) and chat_id > CHANNEL_IDS_BELOW


def gap_parameters(values=None):
    if values is not None and not isinstance(values, dict):
        raise ValueError("Gap parameters must be an object")
    values = {**GAP_DEFAULTS, **(values or {})}
    for key in ("gap_analysis", "gap_account_sequence", "gap_service_estimate"):
        if type(values[key]) is not bool:
            raise ValueError("Invalid gap parameter: " + key)
    for key, maximum in (("gap_cluster_min", 100000), ("gap_clusters_listed", 200)):
        if type(values[key]) is not int or not 1 <= values[key] <= maximum:
            raise ValueError("Invalid gap parameter: " + key)
    return {key: values[key] for key in GAP_DEFAULTS}


def not_applicable(reason):
    return {"status": "not_applicable", "reason": reason}


NOTICE_KINDS = ("message.deleted", "message.missing_on_recheck")


def summarize_gaps(times, settings, service=0, notices=()):
    ordered = sorted(times)
    if len(ordered) < 2:
        return not_applicable("Fewer than two observed messages; there is no range to measure.")
    holes = [(low + 1, high - 1) for low, high in zip(ordered, ordered[1:]) if high - low > 1]
    span = ordered[-1] - ordered[0] + 1
    missing = sum(high - low + 1 for low, high in holes)
    listed = [hole for hole in holes if hole[1] - hole[0] + 1 >= settings["gap_cluster_min"]]
    largest = sorted(listed, key=lambda hole: (hole[0] - hole[1], hole[0]))[:settings["gap_clusters_listed"]]
    result = {"status": "applicable", "observed_from": ordered[0], "observed_to": ordered[-1], "span": span,
              "observed": len(ordered), "observed_without_content": len(notices),
              "missing": missing, "density": round(missing / span, 6),
              "gap_ranges": len(holes), "largest_gap": max((high - low + 1 for low, high in holes), default=0),
              "clusters_total": len(listed),
              "clusters": [{"low": low, "high": high, "missing": high - low + 1,
                            "after": {"message_id": low - 1, "observed_at": times[low - 1]},
                            "before": {"message_id": high + 1, "observed_at": times[high + 1]}}
                           for low, high in sorted(largest)]}
    if settings["gap_service_estimate"]:
        share = service / len(ordered)
        result["service_estimate"] = {"service_share": round(share, 4),
                                      "expected_service_in_missing": round(missing * share),
                                      "meaning": ESTIMATE_MEANING}
    return result


def wide(scope):
    if not isinstance(scope, dict) or scope.get("mode") != "account":
        return False
    types = scope.get("types") if isinstance(scope.get("types"), dict) else {}
    excluded = [chat for chat in scope.get("exclude") or scope.get("excluded") or [] if account_numbered(chat)]
    return all(types.get(kind) is True for kind in WIDE_TYPES) and scope.get("own_actions") is True and not excluded


SCOPE_REASONS = ("Private chats, bots and ordinary groups share one account-wide numbering. It can be measured only "
                 "while whole-account collection is on; this journal has no such period.",
                 "Private chats, bots, ordinary groups and the account's own messages take numbers from the same "
                 "sequence, so the measurement needs a scope recorded as including all of them without excluded chats.")


def scope_reason(scope):
    return SCOPE_REASONS[0] if not isinstance(scope, dict) or scope.get("mode") != "account" else SCOPE_REASONS[1]


class Sequences:

    def __init__(self, settings=None, *, chats_selected=False, senders_selected=False):
        self.settings = gap_parameters(settings)
        self.chats_selected, self.senders_selected = chats_selected, senders_selected
        self.channels, self.services, self.content = {}, {}, {}
        self.account, self.account_service, self.account_content, self.window = {}, set(), set(), None
        self.scope, self.wide_since, self.wide_periods = None, None, 0
        self.paused, self.disabled, self.monitoring = False, set(), {}

    def add(self, event, message_kinds):
        if not self.settings["gap_analysis"]:
            return
        kind, chat_id, message_id = event["kind"], event["chat_id"], event["message_id"]
        payload = event["payload"] if isinstance(event["payload"], dict) else {}
        if kind == "scope.changed" and isinstance(payload.get("after"), dict):
            self.set_scope(payload["after"], event["observed_at"])
        elif kind == "scope.applied":
            self.set_scope({**(self.scope or {}), "mode": payload.get("mode"), "types": payload.get("types"),
                            "own_actions": payload.get("own_actions", (self.scope or {}).get("own_actions")),
                            "exclude": payload.get("excluded") or []}, event["observed_at"])
        elif kind in ("observation.stopped", "process.stopped", "process.started"):
            self.paused = True
        elif kind == "observation.started":
            if self.paused and self.wide_since is not None:
                self.wide_periods += 1
            self.paused = False
            if isinstance(payload.get("scope"), dict):
                self.set_scope(payload["scope"], event["observed_at"])
        elif kind == "target.changed" and account_numbered(chat_id):
            if payload.get("enabled") is False:
                self.disabled.add(chat_id)
            else:
                self.disabled.discard(chat_id)
            self.set_scope(self.scope, event["observed_at"])
        elif kind == "monitoring.changed" and isinstance(payload.get("after"), dict):
            self.monitoring = payload["after"]
            self.set_scope(self.scope, event["observed_at"])
        elif kind == "deletion.unscoped":
            for number in payload.get("message_ids") or []:
                if type(number) is int and number > 0:
                    self.account.setdefault(number, event["observed_at"])
        if type(message_id) is not int or message_id <= 0:
            return
        service = kind in ("chat.service", "membership.service")
        if numbered_per_chat(chat_id):
            if kind in message_kinds or service:
                self.channels.setdefault(chat_id, {}).setdefault(message_id, event["observed_at"])
                if kind not in NOTICE_KINDS:
                    self.content.setdefault(chat_id, set()).add(message_id)
            if service:
                self.services.setdefault(chat_id, set()).add(message_id)
        elif account_numbered(chat_id):
            if kind in message_kinds or service:
                self.account.setdefault(message_id, event["observed_at"])
                if kind not in NOTICE_KINDS:
                    self.account_content.add(message_id)
                if kind == "message.new" and self.wide_since is not None and not self.paused:
                    low, high = self.window or (message_id, message_id)
                    self.window = (min(low, message_id), max(high, message_id))
            if service:
                self.account_service.add(message_id)

    def set_scope(self, scope, at):
        self.scope = scope
        recorded = all(self.monitoring.get(kind, True) is not False for kind in ("messages", "membership"))
        if wide(scope) and not self.disabled and recorded:
            if self.wide_since is None:
                self.wide_since, self.wide_periods = at, self.wide_periods + 1
        else:
            self.wide_since = None

    def result(self, titles=None, chat_limit=None):
        titles = titles or {}
        settings = self.settings
        summary = {"parameters": settings, "meaning": GAP_MEANING, "chats": [], "account": None}
        if not settings["gap_analysis"]:
            summary["status"] = "off"
            return summary
        summary["status"] = "on"
        for chat_id in sorted(self.channels)[:chat_limit]:
            entry = {"chat_id": chat_id, "title": titles.get(chat_id), "numbering": "per chat"}
            if self.senders_selected:
                entry.update(not_applicable("Records were selected by sender, so other senders' numbers are absent."))
            else:
                times = self.channels[chat_id]
                entry.update(summarize_gaps(times, settings, len(self.services.get(chat_id, ())),
                                       [n for n in times if n not in self.content.get(chat_id, ())]))
            summary["chats"].append(entry)
        if chat_limit is not None and len(self.channels) > chat_limit:
            summary["chats_truncated"] = len(self.channels) - chat_limit
        summary["account"] = {"numbering": "account-wide: private chats, bots and ordinary groups",
                              **self.account_result()}
        return summary

    def account_result(self):
        if not self.settings["gap_account_sequence"]:
            return not_applicable("Turned off in Parameters → Gap analysis.")
        if self.chats_selected or self.senders_selected:
            return not_applicable("Records were selected by chat or sender; other chats take numbers from the "
                                  "same account-wide sequence.")
        if not self.wide_periods or self.window is None:
            return not_applicable(scope_reason(self.scope))
        low, high = self.window
        inside = {number: at for number, at in self.account.items() if low <= number <= high}
        result = summarize_gaps(inside, self.settings, len(self.account_service.intersection(inside)),
                           [n for n in inside if n not in self.account_content])
        result["window"] = "from the first to the last message that arrived while whole-account collection was on"
        if self.wide_periods > 1:
            result["note"] = ("Whole-account collection was switched off and on again; numbers used while it was off "
                              "appear as gaps.")
        return result


def session_lines(coverage):
    s, lines = coverage.get("session") or {}, []
    if s.get("key_origin"):
        lines.append("Telegram session key: " + KEY_ORIGINS.get(s["key_origin"], str(s["key_origin"]))
                     + (" by " + LOGIN_METHODS.get(s["login_method"], str(s["login_method"])) if s.get("login_method") else "")
                     + " at " + str(s.get("authorized_at")))
    windows = coverage.get("session_windows")
    for reason, label in SESSION_NOTES.items():
        if (windows is not None and reason in SESSION_WINDOWS
                or reason == "concurrent_sessions_at_start" and s.get("sessions_at_start")):
            continue
        found = [n["at"] for n in coverage.get("notes") or [] if n.get("reason") == reason and n.get("chat_id") is None]
        if found:
            lines.append("Session: " + label + " (" + str(len(found)) + "x, first " + found[0] + ")")
    for window in windows or []:
        lines.append("Session window from " + window["from"] + " to " + window["to"] + ": "
                     + SESSION_NOTES.get(window["reason"], str(window["reason"]))
                     + (", not resumed by the last record" if window.get("not_resumed_by_last_record") else ""))
    for item in s.get("sessions_at_start") or []:
        lines.append("Other sessions signed in at observation start: "
                     + ("count not recorded" if item.get("others") is None else str(item["others"])) + " (" + item["at"] + ")")
    added = s.get("sessions_added") or []
    if added:
        lines.append("Sessions added to Telegram's session list during observation: "
                     + str(sum(item["added"] for item in added)) + " in " + str(len(added)) + " record(s), first "
                     + added[0]["at"])
    if s.get("security_events"):
        lines.append("Telegram security notices (777000): " + ", ".join(
            name + " " + str(count) for name, count in sorted(s["security_events"].items())))
    for item in s.get("other_sessions_ended") or []:
        if item.get("kept_approver") or item.get("interrupted"):
            lines.append("Other sessions ended from this workspace at " + item["at"]
                         + (": " + str(item["count"]) + " of " + str(item["ended"])
                            if isinstance(item.get("count"), int) and isinstance(item.get("ended"), int) else "")
                         + ("; the session that approved this workspace's sign-in was kept" if item.get("kept_approver") else "")
                         + ("; stopped by " + item["interrupted"] if item.get("interrupted") else ""))
            continue
        lines.append("All other sessions ended from this workspace at " + item["at"]
                     + (" (" + str(item["ended"]) + " signed in before)" if isinstance(item.get("ended"), int) else ""))
    for item in s.get("password_changes") or []:
        lines.append("Two-step password " + str(item.get("operation") or "set or changed") + " from this workspace at " + item["at"])
    for item in s.get("only_session") or []:
        lines.append("Only session of the account from " + item["from"]
                     + (" until another session appeared at " + item["until"] if item.get("until") else "")
                     + ": other sessions ended" + (" (" + str(item["ended"]) + ")" if isinstance(item.get("ended"), int) else "")
                     + ", two-step password " + ("set from this workspace" if item.get("two_step") == "set_now"
                                                  else "already on"))
    if s.get("only_session_automatic"):
        item = s["only_session_automatic"]
        lines.append("Automatic only-session " + ("on" if item["enabled"] else "off") + " from " + item["at"]
                     + (", postponed by Telegram " + str(s["only_session_postponed"]) + " time(s)"
                        if s.get("only_session_postponed") else ""))
    if s.get("probes"):
        lines.append("Witness probes: " + ", ".join(name + " " + str(count) for name, count in s["probes"].items())
                     + ("; slowest live answer " + str(round(s["probe_delay_max"], 1)) + " s"
                        if s.get("probe_delay_max") is not None else ""))
    if s.get("probe_answers"):
        lines.append("Probes of another workspace answered as its witness: "
                     + ", ".join(name + " " + str(count) for name, count in s["probe_answers"].items()))
    if s.get("phone_calls"):
        lines.append("Phone call updates delivered to this session: " + str(s["phone_calls"]))
    return lines


def source_counts(coverage):
    sources = dict(coverage.get("record_sources") or {})
    groups = [(label, [(name, sources.pop(name)) for name in names if name in sources]) for label, names in SOURCE_GROUPS]
    captures, unlabelled = sources.pop("recorder_capture", 0), sources.pop("unlabelled", 0)
    sealed = sources.pop("inside_sealed_run", 0)
    return [(label, found) for label, found in groups if found], sorted(sources.items()), unlabelled, captures, sealed


def source_lines(coverage):
    groups, other, unlabelled, captures, sealed = source_counts(coverage)
    parts = [label + " " + str(sum(count for _, count in found)) + " ("
             + ", ".join(name + " " + str(count) for name, count in found) + ")" for label, found in groups]
    parts += ["source " + name + " " + str(count) for name, count in other]
    if unlabelled:
        parts.append("no source label " + str(unlabelled))
    lines = ["Message records by source: " + "; ".join(parts)] if parts else []
    if sealed:
        lines.append("Message records between sealed.started and sealed.finished (sealed run): " + str(sealed))
    if captures:
        lines.append("Recorder captures linked into this journal: " + str(captures))
    return lines


def coverage_lines(coverage):
    def span(seconds):
        hours, rest = divmod(int(seconds), 3600)
        return (str(hours) + " h " if hours else "") + str(rest // 60) + " min"
    lines = ["Continuously observed from " + p["from"] + " to " + p["to"] + " (" + span(p["seconds"]) + ")"
             + (", observing at the last capture confirmation" if p.get("still_observing") else "")
             for p in coverage["continuous"]] or ["No observation period recorded."]
    lines += ["Gap from " + g["from"] + " to " + g["to"] + ": " + str(g["reason"]) for g in coverage["gaps"]]
    lines += session_lines(coverage)
    lines += source_lines(coverage)
    for chat in coverage["unobserved_ids"]:
        if chat["not_observed"]:
            lines.append("Chat " + (chat["title"] or str(chat["chat_id"])) + ": IDs " + str(chat["observed_from"])
                         + "-" + str(chat["observed_to"]) + ", " + str(chat["not_observed"])
                         + " ID(s) not observed in " + str(chat["ranges_total"]) + " range(s)")
    gaps, extra = coverage.get("gap_summary") or {}, []
    account = gaps.get("account") if gaps.get("status") == "on" else None
    if account and account.get("status") == "applicable":
        extra.append("Account-wide sequence (private chats, bots, ordinary groups): IDs " + str(account["observed_from"])
                     + "-" + str(account["observed_to"]) + ", " + str(account["missing"]) + " ID(s) not observed in "
                     + str(account["gap_ranges"]) + " range(s)")
    elif account:
        extra.append("Account-wide sequence not measured: " + str(account.get("reason")))
    return lines + extra


COMPLETENESS_FORMAT = "tgwitness-sequence-continuity-v1"
COMPLETENESS_KINDS = ("coverage.sequence", "coverage.gap", "coverage.gap_closed")
COMPLETENESS_METHODS = ("push", "getDifference", "getChannelDifference")
COMPLETENESS_CHANNEL_BASE = -1000000000000
COMPLETENESS_LISTED = 20
COMPLETENESS_PROVES = ("Telegram numbers message-related updates with pts: one sequence for the account (private chats "
                       "and basic groups together) and one per channel or supergroup. An unbroken stretch proves that "
                       "every update Telegram numbered in that sequence between its first and last pts reached this "
                       "collector's Telegram client, pushed live or returned by getDifference or getChannelDifference.")
COMPLETENESS_LIMITS = ("It says nothing about content Telegram never sent to this account, about intervals before the "
                       "first recorded pts, or about stretches the collector did not write down. Any pts advance not "
                       "covered by a recorded segment or difference is shown as a break. Times are when the collector "
                       "accepted the updates; pts bounds are those of whole recorded segments.")
COMPLETENESS_CHANNELS = ("Channels and supergroups: a getChannelDifference that is not final covers the pts it returned "
                         "and the next request continues from there; updateChannelTooLong starts such a recovery and is "
                         "not a break by itself; a too-long channel difference is a break; leaving a channel or losing "
                         "access to it ends its chain, and a later rejoin starts a new one.")
COMPLETENESS_REASONS = {
    "difference_too_long": "Telegram answered that the difference was too long to deliver",
    "state_dropped:banned": "the account lost access to the channel",
    "state_dropped:no_access_hash": "the channel's access hash was missing, so its position was dropped",
    "unclaimed:observation_paused": "updates arrived while observation was paused and were not recorded",
    "unclaimed:startup_buffer_full": "updates arrived while the startup buffer was full",
    "collector_restarted": "the collector restarted between the two stretches",
    "unaccounted": "pts advanced without a recorded segment or difference",
}


def completeness_int(value):
    return value if type(value) is int else None


def completeness_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def completeness_key(scope, chat_id):
    if scope == "account":
        return "account"
    if scope == "channel" and completeness_int(chat_id) is not None and chat_id < COMPLETENESS_CHANNEL_BASE:
        return chat_id
    return None


def completeness_segment(item, record, run):
    if not isinstance(item, dict):
        return None
    start, end, count = (completeness_int(item.get(name)) for name in ("from", "to", "updates"))
    first, last = completeness_time(item.get("first_at")), completeness_time(item.get("last_at"))
    if (start is None or end is None or count is None or end < start or count < 0 or first is None or last is None
            or last < first or item.get("method") not in COMPLETENESS_METHODS):
        return None
    return {"from": start, "to": end, "updates": count, "first_at": first, "last_at": last, "method": item["method"],
            "record": record, "run": run, "differences": completeness_int(item.get("differences_total")) or 0,
            "empty": completeness_int(item.get("empty_differences")) or 0}


def completeness_collect(events):
    found = {}

    def entry(key):
        return found.setdefault(key, {"segments": [], "gaps": [], "drops": [], "unclaimed": [], "events": {},
                                      "invalid": 0})
    closures = {}
    for event in events:
        kind, payload, record = event.get("kind"), event.get("payload"), event.get("seq")
        if kind not in COMPLETENESS_KINDS or not isinstance(payload, dict):
            continue
        if kind == "coverage.sequence":
            for item in payload.get("sequences") if isinstance(payload.get("sequences"), list) else []:
                key = completeness_key(item.get("scope"), item.get("chat_id")) if isinstance(item, dict) else None
                if key is None:
                    continue
                target = entry(key)
                for segment in item.get("segments") if isinstance(item.get("segments"), list) else []:
                    parsed = completeness_segment(segment, record, payload.get("run_id"))
                    if parsed is None:
                        target["invalid"] += 1
                    else:
                        target["segments"].append(parsed)
                for note in item.get("events") if isinstance(item.get("events"), list) else []:
                    name = note.get("event") if isinstance(note, dict) else None
                    if not isinstance(name, str):
                        continue
                    target["events"][name] = target["events"].get(name, 0) + 1
                    if name == "state_dropped":
                        target["drops"].append({"reason": str(note.get("reason")), "pts": completeness_int(note.get("pts")),
                                                "at": completeness_time(note.get("at")), "record": record})
                for lost in item.get("unclaimed") if isinstance(item.get("unclaimed"), list) else []:
                    low, high = (completeness_int(lost.get(n)) if isinstance(lost, dict) else None for n in ("from", "to"))
                    if low is not None and high is not None and high >= low:
                        target["unclaimed"].append({"from": low, "to": high, "reason": str(lost.get("reason")),
                                                    "record": record})
        elif kind == "coverage.gap":
            key = completeness_key(payload.get("scope"), event.get("chat_id"))
            low, high = completeness_int(payload.get("pts_before")), completeness_int(payload.get("pts_after"))
            if key is not None and low is not None and high is not None and high > low:
                entry(key)["gaps"].append({"from": low, "to": high, "record": record,
                                           "at": completeness_time(event.get("observed_at"))})
        elif completeness_int(payload.get("gap_record")) is not None:
            key = completeness_key(payload.get("scope"), event.get("chat_id"))
            closures[(payload["gap_record"], key)] = {"record": record, "at": payload.get("at"),
                                                      "whole_from_pts": completeness_int(payload.get("whole_from_pts"))}
    return found, closures


def completeness_stretches(segments):
    stretches = []
    for segment in sorted(segments, key=lambda s: (s["from"], -s["to"], s["record"] or 0)):
        last = stretches[-1] if stretches else None
        if last is None or segment["from"] > last["pts_to"]:
            last = {"pts_from": segment["from"], "pts_to": segment["from"], "updates": 0, "pushed": 0, "recovered": 0,
                    "from_at": segment["first_at"], "to_at": segment["last_at"], "differences": {},
                    "empty_differences": 0, "overlapping": 0, "partly_overlapping": 0, "segments": []}
            stretches.append(last)
        segment["counted"] = segment["to"] > last["pts_to"] or segment["from"] == segment["to"] == last["pts_to"]
        if segment["to"] > segment["from"] and segment["from"] < last["pts_to"]:
            last["overlapping"] += 1
            if segment["to"] > last["pts_to"]:
                last["partly_overlapping"] += 1
        if segment["counted"]:
            last["updates"] += segment["updates"]
            last["pushed" if segment["method"] == "push" else "recovered"] += segment["updates"]
            last["pts_to"] = max(last["pts_to"], segment["to"])
        if segment["method"] != "push" and segment["differences"]:
            last["differences"][segment["method"]] = last["differences"].get(segment["method"], 0) + segment["differences"]
        last["empty_differences"] += segment["empty"]
        last["from_at"], last["to_at"] = min(last["from_at"], segment["first_at"]), max(last["to_at"], segment["last_at"])
        last["segments"].append(segment)
    return stretches


def completeness_reasons(found, low, high, after, before, previous, following, closures):
    reasons, records, closed = [], [], None
    for gap in found["gaps"]:
        if gap["from"] < high and gap["to"] > low:
            reasons.append("difference_too_long")
            records.append(gap["record"])
            closed = closed or closures.get(gap["record"])
    for drop in found["drops"]:
        inside = drop["pts"] is not None and low <= drop["pts"] <= high
        timed = drop["at"] is not None and after is not None and before is not None and after <= drop["at"] <= before
        if inside or timed:
            reasons.append("state_dropped:" + drop["reason"])
            records.append(drop["record"])
            closed = closed or closures.get(drop["record"])
    for lost in found["unclaimed"]:
        if lost["from"] < high and lost["to"] > low:
            reasons.append("unclaimed:" + lost["reason"])
            records.append(lost["record"])
    if previous is not None and following is not None and previous["run"] != following["run"]:
        reasons.append("collector_restarted")
    return list(dict.fromkeys(reasons)) or ["unaccounted"], sorted({r for r in records if r is not None}), closed


def completeness_breaks(found, stretches, closures):
    breaks, used = [], set()
    for previous, following in zip(stretches, stretches[1:]):
        low, high = previous["pts_to"], following["pts_from"]
        last = max(previous["segments"], key=lambda s: s["to"])
        first = min(following["segments"], key=lambda s: s["from"])
        reasons, records, closed = completeness_reasons(found, low, high, previous["to_at"], following["from_at"],
                                                        last, first, closures)
        used.update(g["record"] for g in found["gaps"] if g["from"] < high and g["to"] > low)
        breaks.append({"pts_from": low, "pts_to": high, "after_at": previous["to_at"], "before_at": following["from_at"],
                       "reasons": reasons, "records": records, "closed_by": closed})
    for gap in found["gaps"]:
        if gap["record"] in used:
            continue
        inside = any(s["pts_from"] <= gap["from"] and gap["to"] <= s["pts_to"] for s in stretches)
        if inside:
            continue
        breaks.append({"pts_from": gap["from"], "pts_to": gap["to"], "after_at": gap["at"], "before_at": gap["at"],
                       "reasons": ["difference_too_long"], "records": [gap["record"]],
                       "closed_by": closures.get(gap["record"])})
    return sorted(breaks, key=lambda b: (b["pts_from"], b["pts_to"]))


def completeness_within(start, end, since, until):
    return (since is None or end is None or end >= since) and (until is None or start is None or start <= until)


def completeness_stamp(value):
    return value.isoformat(timespec="milliseconds") if value is not None else None


def completeness_view(key, found, closures, since, until):
    found = found or {"segments": [], "gaps": [], "drops": [], "unclaimed": [], "events": {}, "invalid": 0}
    stretches = completeness_stretches(found["segments"])
    breaks = completeness_breaks(found, stretches, {record: item for (record, owner), item in closures.items()
                                                    if owner == key})
    result = {"scope": "account" if key == "account" else "channel", "chat_id": None if key == "account" else key,
              "channel_id": None if key == "account" else COMPLETENESS_CHANNEL_BASE - key,
              "events": found["events"], "invalid_segments": found["invalid"]}
    first = min(found["segments"], key=lambda s: (s["first_at"], s["from"])) if found["segments"] else None
    result["not_recorded_before"] = completeness_stamp(first["first_at"]) if first else None
    result["first_recorded_pts"] = first["from"] if first else None
    shown = [s for s in stretches if completeness_within(s["from_at"], s["to_at"], since, until)]
    gaps = [b for b in breaks if completeness_within(b["after_at"], b["before_at"], since, until)]
    listed, records, differences = [], set(), {}
    for stretch in shown:
        inside = [s for s in stretch["segments"] if completeness_within(s["first_at"], s["last_at"], since, until)]
        if inside:
            low, high = min(s["from"] for s in inside), max(s["to"] for s in inside)
            counted = [s for s in inside if s["counted"]]
        else:
            low = high = max([s["to"] for s in stretch["segments"] if since is not None and s["last_at"] < since]
                            or [stretch["pts_from"]])
            counted = []
        for segment in inside:
            records.add(segment["record"])
            if segment["method"] != "push" and segment["differences"]:
                differences.setdefault(segment["method"], {"count": 0, "records": set()})
                differences[segment["method"]]["count"] += segment["differences"]
                differences[segment["method"]]["records"].add(segment["record"])
        listed.append({"pts_from": low, "pts_to": high, "pts_advance": high - low,
                       "updates": sum(s["updates"] for s in counted),
                       "pushed": sum(s["updates"] for s in counted if s["method"] == "push"),
                       "recovered": sum(s["updates"] for s in counted if s["method"] != "push"),
                       "from_at": completeness_stamp(stretch["from_at"]), "to_at": completeness_stamp(stretch["to_at"]),
                       "whole_stretch": {"pts_from": stretch["pts_from"], "pts_to": stretch["pts_to"]},
                       "empty_differences": sum(s["empty"] for s in inside),
                       "overlapping_segments": stretch["overlapping"],
                       "partly_overlapping_segments": stretch["partly_overlapping"]})
    records.discard(None)
    if not listed and not gaps:
        status = "not_recorded"
    elif gaps:
        status = "breaks"
    elif len(listed) == 1 and (since is None or shown[0]["from_at"] <= since) and (until is None or shown[0]["to_at"] >= until):
        status = "unbroken"
    else:
        status = "partial"
    ordered = sorted(records)
    result.update({
        "status": status, "stretches": listed,
        "pts_from": listed[0]["pts_from"] if listed else None, "pts_to": listed[-1]["pts_to"] if listed else None,
        "from_at": listed[0]["from_at"] if listed else None, "to_at": listed[-1]["to_at"] if listed else None,
        "updates": sum(s["updates"] for s in listed),
        "breaks": [{**b, "after_at": completeness_stamp(b["after_at"]), "before_at": completeness_stamp(b["before_at"])}
                   for b in gaps],
        "differences": {method: {"count": item["count"], "records": sorted(item["records"])[:COMPLETENESS_LISTED],
                                 "records_total": len(item["records"])} for method, item in differences.items()},
        "records": {"first": ordered[0], "last": ordered[-1], "count": len(ordered)} if ordered else None})
    return result


def completeness_certificate(events, since=None, until=None, chats=None, account=True):
    found, closures = completeness_collect(events)
    start, end = completeness_time(since), completeness_time(until)
    if chats is None:
        keys = [key for key in found if key != "account"]
    else:
        keys = [chat for chat in chats if completeness_key("channel", chat) is not None]
        account = account and any(completeness_key("channel", chat) is None for chat in chats)
    keys = (["account"] if account else []) + sorted(dict.fromkeys(keys), reverse=True)
    return {"format": COMPLETENESS_FORMAT, "since": since, "until": until, "proves": COMPLETENESS_PROVES,
            "does_not_prove": COMPLETENESS_LIMITS, "channels": COMPLETENESS_CHANNELS,
            "sequences": [completeness_view(key, found.get(key), closures, start, end) for key in keys]}


def completeness_when(value):
    return value[:16].replace("T", " ") + " UTC" if isinstance(value, str) else "?"


def completeness_lines(certificate, t, titles=None):
    lines = []
    for item in certificate["sequences"]:
        if item["scope"] == "account":
            name = t("Account sequence (private chats and basic groups)")
        else:
            name = t("Channel {name}", name=(titles or {}).get(item["chat_id"]) or str(item["chat_id"]))
        if item["status"] == "not_recorded":
            lines.append(t("{name}: no update sequence records in this interval; continuity is not claimed.", name=name)
                         + (" " + t("Not recorded before {at}.", at=completeness_when(item["not_recorded_before"]))
                            if item["not_recorded_before"] else ""))
            continue
        text = t("{name}, {start} – {end}: pts {first} → {last}, breaks {breaks}", name=name,
                 start=completeness_when(certificate.get("since") or item["from_at"]),
                 end=completeness_when(certificate.get("until") or item["to_at"]),
                 first=item["pts_from"] if item["pts_from"] is not None else "?",
                 last=item["pts_to"] if item["pts_to"] is not None else "?", breaks=len(item["breaks"]))
        for method, recovered in item["differences"].items():
            text += ", " + t("recovered through {method}: {count} (records {records})", method=method,
                             count=recovered["count"], records=", ".join("#" + str(r) for r in recovered["records"]))
        text += ". " + {"unbroken": t("Unbroken."), "partial": t("Recorded for part of the interval only."),
                        "breaks": t("Not unbroken.")}[item["status"]]
        if item["not_recorded_before"]:
            text += " " + t("Not recorded before {at}.", at=completeness_when(item["not_recorded_before"]))
        lines.append(text)
        for gap in item["breaks"]:
            closed = gap.get("closed_by")
            lines.append("  " + t("Break: pts {low} → {high}, {after} – {before}: {reason}", low=gap["pts_from"],
                                  high=gap["pts_to"], after=completeness_when(gap["after_at"]),
                                  before=completeness_when(gap["before_at"]),
                                  reason="; ".join(t(COMPLETENESS_REASONS.get(r, r)) for r in gap["reasons"]))
                         + (" (" + ", ".join("#" + str(r) for r in gap["records"]) + ")" if gap["records"] else "")
                         + ". " + (t("Whole again from pts {pts} (record #{record}).", pts=closed["whole_from_pts"],
                                     record=closed["record"]) if closed else t("No closing record.")))
    return lines
def drand_time(number):
    return datetime.fromtimestamp(DRAND_GENESIS + (number - 1) * DRAND_PERIOD, timezone.utc).isoformat(
        timespec="milliseconds")


def drand_beacon(value):
    if not isinstance(value, dict) or type(value.get("round")) is not int or value["round"] < 1:
        raise ValueError("drand value without a round number")
    signature, randomness = value.get("signature"), value.get("randomness")
    if not (isinstance(signature, str) and re.fullmatch(r"[0-9a-f]{96}", signature) and isinstance(randomness, str)
            and hashlib.sha256(bytes.fromhex(signature)).hexdigest() == randomness):
        raise ValueError("drand randomness is not the hash of its signature")
    return {"round": value["round"], "randomness": randomness, "signature": signature}


class OutsideRecords:
    def __init__(self):
        self.rounds, self.checks, self.changes = [], [], []
        self.devices, self.largest_gap, self.clock_behind = {}, 0, 0
        self.windows, self.names, self.gaps, self.queries, self.truncated = [], {}, [], 0, 0

    def add(self, event):
        at, kind, payload = event["observed_at"], event["kind"], event["payload"]
        if kind == "beacon.drand":
            beacon = drand_beacon(payload)
            if payload.get("chain") != DRAND_CHAIN or payload.get("round_time") != drand_time(beacon["round"]):
                raise ValueError("drand value from another chain or with a wrong round time at record "
                                 + str(event["seq"]))
            self.clock_behind = max(self.clock_behind,
                                    (parse_time(payload["round_time"]) - parse_time(at)).total_seconds())
            if self.rounds:
                self.largest_gap = max(self.largest_gap,
                                       (parse_time(at) - parse_time(self.rounds[-1]["at"])).total_seconds())
            self.rounds.append({"seq": event["seq"], "at": at, **beacon, "round_time": payload["round_time"]})
        elif kind == "cloudflare.gateway_dns":
            queries, fields = payload.get("queries"), payload.get("fields")
            try:
                window = parse_time(payload["from"]) < parse_time(payload["until"])
            except (KeyError, AttributeError, TypeError, ValueError):
                window = False
            if not (window and isinstance(queries, list) and fields == list(GATEWAY_FIELDS)
                    and payload.get("count") == len(queries)
                    and all(isinstance(q, list) and len(q) == len(GATEWAY_FIELDS) for q in queries)):
                raise ValueError("Cloudflare Gateway log record " + str(event["seq"]) + " is malformed")
            previous = self.windows[-1] if self.windows else None
            if previous and previous["location_id"] == payload.get("location_id") \
                    and previous["address"] == payload.get("address") and payload["from"] != previous["until"]:
                self.gaps.append({"from": previous["until"], "until": payload["from"], "at": at})
            self.windows.append({"seq": event["seq"], "at": at, "from": payload["from"], "until": payload["until"],
                                 "count": len(queries), "location_id": payload.get("location_id"),
                                 "address": payload.get("address")})
            self.queries += len(queries)
            self.truncated += payload.get("truncated") is True
            for query in queries:
                self.names[str(query[1])] = self.names.get(str(query[1]), 0) + 1
        elif kind == "account.devices" and type(payload.get("count")) is int:
            self.checks.append(at)
            listed = payload.get("devices")
            if isinstance(listed, list):
                current = {str(d.get("hash")): d for d in listed if isinstance(d, dict)}
                self.changes.append({"at": at, "count": payload["count"], "devices": list(current.values()),
                                     "added": [current.get(h, {"hash": h}) for h in payload.get("added") or []],
                                     "removed": [self.devices.get(h, {"hash": h}) for h in payload.get("removed") or []]})
                self.devices = current

    def result(self):
        return {"drand": {"rounds": len(self.rounds), "chain": DRAND_CHAIN,
                          "first": self.rounds[0] if self.rounds else None,
                          "last": self.rounds[-1] if self.rounds else None,
                          "largest_gap_seconds": round(self.largest_gap),
                          "clock_behind_seconds": round(self.clock_behind, 1) if self.clock_behind > 0 else 0,
                          "meaning": "Offline checks confirm the recorded beacon's self-consistency. --check-drand "
                                     "compares selected rounds with HTTPS relays; authenticated rounds give a lower "
                                     "time bound for subsequent records."},
                "devices": {"checks": len(self.checks), "first_check": self.checks[0] if self.checks else None,
                            "last_check": self.checks[-1] if self.checks else None, "changes": self.changes[:200],
                            "changes_total": len(self.changes),
                            "meaning": "Telegram's list of sessions of this account (Settings, Devices) as the "
                                       "collector received it; IP addresses are not recorded."},
                "gateway": {"windows": len(self.windows), "queries": self.queries,
                            "first": self.windows[0]["from"] if self.windows else None,
                            "last": self.windows[-1]["until"] if self.windows else None,
                            "locations": sorted({w["location_id"] for w in self.windows if w["location_id"]}),
                            "addresses": sorted({w["address"] for w in self.windows if w["address"]}),
                            "names": sorted(self.names.items(), key=lambda item: (-item[1], item[0]))[:100],
                            "names_total": len(self.names), "gaps": self.gaps[:50], "gaps_total": len(self.gaps),
                            "truncated_windows": self.truncated,
                            "meaning": "DNS queries as Cloudflare Gateway logged them and its API returned them to "
                                       "the collector, window after window; a gap is time no copy covers. Cloudflare "
                                       "keeps its own copy 24 hours on the free plan."}}


def device_name(device, active=False):
    if set(device) == {"hash"}:
        return "session " + str(device["hash"])
    parts = [" ".join(str(device.get(k) or "") for k in ("device_model", "platform", "system_version")).strip(),
             " ".join(str(device.get(k) or "") for k in ("app_name", "app_version")).strip(),
             str(device.get("country") or "")]
    if device.get("current"):
        parts.append("this collector")
    elif active and device.get("active_at"):
        parts.append("active " + str(device["active_at"]))
    return ", ".join(p for p in parts if p)


def outside_lines(outside):
    lines, drand, devices = [], outside["drand"], outside["devices"]
    if drand["rounds"]:
        lines.append(str(drand["rounds"]) + " drand round(s) recorded from " + drand["first"]["at"] + " to "
                     + drand["last"]["at"] + "; the longest stretch without a new round is "
                     + str(round(drand["largest_gap_seconds"] / 60)) + " min")
        checked = drand.get("checked")
        if not checked:
            lines.append("drand beacons checked offline: each randomness is the SHA-256 of its signature. Run with "
                         "--check-drand to compare rounds with HTTPS relays and get a lower time bound.")
        elif checked["relays"]:
            lines.append("Confirmed by drand relays: " + str(checked["confirmed"]) + " of " + str(checked["asked"])
                         + " round(s) asked (" + ", ".join(checked["relays"]) + ")"
                         + ("" if len(checked["relays"]) > 1 else "; only one operator answered"))
        else:
            lines.append("Rounds could not be compared: no drand relay answered")
        if drand["clock_behind_seconds"] > 1:
            lines.append("Recorded observation times trail recorded drand round times by up to "
                         + str(drand["clock_behind_seconds"])
                         + " s.")
    gateway = outside.get("gateway") or {}
    if gateway.get("windows"):
        lines.append("Cloudflare Gateway DNS log copied in " + str(gateway["windows"]) + " window(s) from "
                     + gateway["first"] + " to " + gateway["last"] + ": " + str(gateway["queries"]) + " quer(ies), "
                     + str(gateway["names_total"]) + " name(s)"
                     + (" from " + ", ".join(gateway["addresses"]) if gateway["addresses"] else ""))
        if gateway["names"]:
            lines.append("Names looked up most: " + ", ".join(name + " (" + str(count) + ")"
                                                               for name, count in gateway["names"][:15]))
        lines += ["Gateway log not copied from " + gap["from"] + " to " + gap["until"] for gap in gateway["gaps"][:10]]
        if gateway.get("truncated_windows"):
            lines.append(str(gateway["truncated_windows"]) + " window(s) held more queries in one second than one "
                         "page of Cloudflare's log: the rest of that second is not in the copy")
    if devices["checks"]:
        lines.append("Telegram device list recorded " + str(devices["checks"]) + " time(s) from "
                     + devices["first_check"] + " to " + devices["last_check"] + "; it changed "
                     + str(max(0, devices["changes_total"] - 1)) + " time(s) after the first list")
        for change in devices["changes"][:20]:
            lines += [change["at"] + ": new session: " + device_name(d) for d in change["added"]]
            lines += [change["at"] + ": session ended: " + device_name(d) for d in change["removed"]]
            if not (change["added"] or change["removed"]):
                lines.append(change["at"] + ": " + str(change["count"]) + " session(s): "
                             + "; ".join(device_name(d, True) for d in change["devices"]))
    return lines


def confirm_drand(rounds, relays=DRAND_RELAYS, limit=DRAND_CHECK_LIMIT, fetch=None):
    import random
    chosen = rounds if len(rounds) <= limit else \
        [rounds[0], rounds[-1]] + random.SystemRandom().sample(rounds[1:-1], limit - 2)
    fetch = fetch or drand_fetcher()
    used = []
    for group in (relays[:1], relays[1:]):
        for relay in group:
            try:
                answers = [(item, drand_beacon(fetch(relay, item["round"]))) for item in chosen]
            except (OSError, ValueError):
                continue
            for item, answer in answers:
                if answer["round"] != item["round"] or answer["randomness"] != item["randomness"]:
                    raise ValueError("drand round " + str(item["round"]) + " at record " + str(item["seq"])
                                     + " differs from " + relay + ": the recorded value is not drand's")
            used.append(relay)
            break
    return {"asked": len(chosen), "confirmed": len(chosen) if used else 0, "relays": used,
            "unavailable": bool(chosen) and not used}


def drand_fetcher():
    import http.client
    from urllib.parse import urlsplit
    connections = {}

    def fetch(relay, number):
        host = urlsplit(relay).hostname
        for attempt in (0, 1):
            connection = connections.get(host) or http.client.HTTPSConnection(host, timeout=20)
            connections[host] = connection
            try:
                connection.request("GET", "/" + DRAND_CHAIN + "/public/" + str(number),
                                   headers={"Accept": "application/json", "User-Agent": "TgWitness verify"})
                reply = connection.getresponse()
                body = reply.read(4096)
                if reply.status != 200:
                    raise OSError(relay + " answered HTTP " + str(reply.status))
                return json.loads(body)
            except (http.client.HTTPException, ConnectionError):
                connection.close()
                connections.pop(host, None)
                if attempt:
                    raise OSError(relay + " closed the connection")
    return fetch


SECRET_MODULE_KINDS = ("secret_chat.module_installed", "secret_chat.module_provenance", "secret_chat.module_refused")
SECRET_MODULE_FIELDS = ("name", "version", "commit", "sha256", "source", "state", "loaded_from", "verification",
                        "module_digest", "digest_scope", "pinned_sha256", "policy", "runtime", "observation_run",
                        "changed_during_run", "route")
SECRET_MODULE_MEANING = ("Signed records of the pseudo-secret protocol module used by the collector, as the collector "
                         "recorded them; the module itself is not needed to read them. verification "
                         "pinned_sha256_matched means its code matched the digest fixed in that TgWitness release; "
                         "unverified means it was loaded from the Python environment without that check.")


class EventChain:
    def __init__(self, public_key, remember=None):
        self.public_key, self.remember, self.checks = public_key, remember, None
        self.key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
        self.previous, self.count = "0" * 64, 0
        self.previous_time = self.previous_at = None
        self.chronology = {"regressions": 0, "unparseable": 0, "samples": []}
        self.secret_modules = []

    def structure(self, event):
        count = self.count + 1
        if set(event) != set(FIELDS) | {"hash", "signature"}:
            raise ValueError("Unexpected or missing fields at event " + str(count))
        if type(event["seq"]) is not int or event["seq"] != count or event["previous_hash"] != self.previous:
            raise ValueError("Broken sequence or hash chain at event " + str(count))

    def content(self, event):
        calculated = hashlib.sha256(canonical({k: event[k] for k in FIELDS})).hexdigest()
        if event["hash"] != calculated:
            raise ValueError("Changed content at event " + str(self.count + 1))
        self.key.verify(base64.b64decode(event["signature"], validate=True), bytes.fromhex(calculated))
        return calculated

    def settle(self, event, digest):
        count, chronology, anomaly = self.count + 1, self.chronology, None
        try:
            observed = parse_time(event["observed_at"])
            if observed.utcoffset() is None:
                raise ValueError("Observation time has no UTC offset")
        except (AttributeError, TypeError, ValueError, OverflowError):
            observed = None
            chronology["unparseable"] += 1
            anomaly = {"seq": count, "observed_at": event["observed_at"], "reason": "unparseable"}
        if observed is not None and self.previous_time is not None and observed < self.previous_time:
            chronology["regressions"] += 1
            anomaly = {"seq": count, "observed_at": event["observed_at"], "previous_at": self.previous_at,
                       "backwards_seconds": (self.previous_time - observed).total_seconds(), "reason": "regression"}
        if anomaly is not None and len(chronology["samples"]) < 100:
            chronology["samples"].append(anomaly)
        if observed is not None:
            self.previous_time, self.previous_at = observed, event["observed_at"]
        if event["kind"] in SECRET_MODULE_KINDS and isinstance(event["payload"], dict) and len(self.secret_modules) < 100:
            payload = event["payload"]
            self.secret_modules.append({"seq": count, "kind": event["kind"], "observed_at": event["observed_at"],
                                        **{key: payload.get(key) for key in SECRET_MODULE_FIELDS if key in payload}})
        if event["kind"] == "media.hashed":
            payload = event["payload"]
            validate_server_hashes(payload.get("server_hashes"))
            if (payload["server_hashes"]["status"] != "complete" or payload.get("downloaded_bytes") != 0
                    or payload.get("media_sha256") is not None):
                raise ValueError("A hash-only record incorrectly claims downloaded file content")
        self.previous, self.count = digest, count
        if self.remember is not None and count in self.remember:
            self.remember[count] = digest

    def run(self, events, checks=None):
        try:
            for event in events:
                self.structure(event)
                if checks is None:
                    digest = self.content(event)
                else:
                    checks.add(self.count + 1, event)
                    digest = event["hash"]
                self.settle(event, digest)
            if checks is not None:
                checks.settle()
        finally:
            if checks is not None:
                checks.abandon()
        return self.result()

    def run_lines(self, lines, take=None):
        for line in lines:
            event = strict_json(line)
            try:
                if take is not None:
                    take(event)
                if self.checks is None and self.count >= PARALLEL_EVENTS_AFTER and parallel_pool() is not None:
                    self.checks = JournalChecks(self.public_key)
                self.structure(event)
                if self.checks is None:
                    digest = self.content(event)
                else:
                    self.checks.add(self.count + 1, line)
                    digest = event["hash"]
                self.settle(event, digest)
            except Exception:
                if self.checks is not None:
                    self.checks.settle()
                raise
        if self.checks is not None:
            self.checks.settle()
        return self.result()

    def result(self):
        result = {"events": self.count, "head_hash": self.previous, "fingerprint": fingerprint(self.public_key)}
        if self.chronology["regressions"] or self.chronology["unparseable"]:
            self.chronology["meaning"] = ("Observation times come from the collector's clock; the hash chain fixes the "
                                          "order of the records, and timestamps, drand rounds and witness records fix "
                                          "them in time. These entries do not affect the signatures.")
            result["chronology"] = self.chronology
        if self.secret_modules:
            result["secret_chat_modules"] = {"records": self.secret_modules, "meaning": SECRET_MODULE_MEANING}
        return result


def verify_events(events, public_key, remember=None):
    return EventChain(public_key, remember).run(events)


def verify_event_lines(lines, public_key, take=None, remember=None):
    return EventChain(public_key, remember).run_lines(lines, take)


def media_reference(event):
    if event["kind"] not in ("media.saved", "actor.avatar_saved", "secret_chat.file", "webapp.file"):
        return None
    payload = event["payload"]
    digest, size = payload.get("media_sha256"), payload.get("size")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid media reference in the signed journal")
    if size is not None and (type(size) is not int or size < 0):
        raise ValueError("Invalid media size in the signed journal")
    return digest, size


def verify_checkpoint(checkpoint, public_key, event_count, hash_at, check_drand=False):
    statement = checkpoint.get("statement") if isinstance(checkpoint, dict) else None
    if (not isinstance(statement, dict) or not isinstance(checkpoint.get("signature"), str)
            or any(key not in statement for key in ("format", "public_key", "event_count", "head_hash"))):
        raise ValueError("The --checkpoint file is not a signed TgWitness checkpoint: it needs a statement "
                         "(format, public_key, event_count, head_hash) and a signature")
    if not is_format(statement["format"], "checkpoint-v1") or statement["public_key"] != public_key:
        raise ValueError("Checkpoint format or signing key mismatch")
    if type(statement["event_count"]) is not int or statement["event_count"] < 0:
        raise ValueError("Invalid checkpoint event count")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
        base64.b64decode(checkpoint["signature"], validate=True), canonical(statement))
    if statement["event_count"] > event_count:
        raise ValueError("Journal is shorter than the retained checkpoint")
    if hash_at(statement["event_count"]) != statement["head_hash"]:
        raise ValueError("Journal disagrees with the retained checkpoint")
    anchor = statement.get("drand_anchor")
    if check_drand and anchor and isinstance(anchor.get("round"), int) and isinstance(anchor.get("randomness"), str):
        try:
            confirmed = confirm_drand([{"round": anchor["round"], "randomness": anchor["randomness"],
                                        "seq": statement["event_count"]}])
        except ValueError as exc:
            raise ValueError("Checkpoint drand anchor: " + str(exc)) from exc
        if confirmed["confirmed"] == 0:
            raise ValueError("Checkpoint drand anchor round " + str(anchor["round"])
                             + " could not be confirmed against any drand relay")
    return anchor if anchor else None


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
    ranges = re.findall(rb"/ByteRange\s*\[\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*\]", data)
    if len(ranges) != 1:
        raise ValueError("Not a PDF signed by TgWitness: exactly one signature is expected")
    a, b, c, d = map(int, ranges[0])
    if a != 0 or not 0 < b < c or c + d != len(data) or data[b:b + 1] != b"<" or data[c - 1:c] != b">":
        raise ValueError("The PDF signature does not cover the whole file")
    raw = bytes.fromhex(data[b + 1:c - 1].decode("ascii"))
    content = hashlib.sha256(data[:b] + data[c:]).digest()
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
                                 **({"signature_timestamp": stamped} if stamped else {})}


def read_json_seal(data):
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


def verify_report(path, expected_fingerprint=None, evidence=None):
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
IMAGE_FORMATS = (IMAGE_FORMAT, "tgwitness-image-attestation-v2")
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
        checked.append({"file": path.name, "page": page["page"], "records": len(page["records"])})
    matched = None
    if evidence:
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
            "recorded_as": attested.get("recorded_as"), "meaning": statement.get("meaning"),
            "attestation_level": level, "image_integrity": True,
            "content_rendered_by_signer": level == "server_rendered",
            "renderer": renderer if level == "server_rendered" else None,
            "language": statement.get("language"), "limitations": notes}
    result["verdict"] = image_verdict(result)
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
        print("  " + item["file"] + ": page " + str(item["page"]) + ", " + str(item["records"]) + " records")
    print("  Signer key: " + result["fingerprint"] + (" (matches the trusted fingerprint)" if result["key_pinned"]
          else " (not compared with a retained fingerprint · --fingerprint)"))
    print("  Evidence archive: " + (str(result["evidence_records_matched"]) + " records found in the signed archive"
          if result["evidence_records_matched"] is not None else "not checked · --evidence archive.zip"))
    if server:
        renderer = result["renderer"]
        print("  Rendering: " + str(renderer.get("name")) + " " + str(renderer.get("version")) + ", template "
              + str(renderer.get("template")) + ", " + str(renderer.get("layout")) + " text layout, language "
              + str(result.get("language")) + ", style " + str(result.get("style")))
    for note in result["limitations"]:
        print("  " + note)
    return 0
ANNOTATION_FIELDS = ("seq", "at", "access_id", "access_label", "kind", "payload", "previous_hash")
ANNOTATION_FORMAT = "tgwitness-annotations-v1"
BOARD_KINDS = {"board." + kind for kind in ("bookmark", "highlight", "slice", "collection", "comment", "status", "move", "remove")}


def verify_board_selection(data, expected_fingerprint=None, evidence=None):
    statement = authenticate_statement(data)
    if statement.get("format") != "tgwitness-board-selection-v1":
        raise VerifierTooOld("Unsupported board selection")
    public = statement["public_key"]
    fp = fingerprint(public)
    if expected_fingerprint and fp != expected_fingerprint:
        raise ValueError("Selection key differs from trusted fingerprint")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
        base64.b64decode(data["signature"], validate=True), canonical(statement))
    if not evidence:
        raise ValueError("A board selection requires --evidence with its signed source archive")
    checked = verify_bundle(evidence, expected_fingerprint)
    if checked["fingerprint"] != fp:
        raise ValueError("Selection belongs to a different workspace key")
    items = statement["items"]
    wanted = {item["seq"]: item for item in items}
    if len(wanted) != len(items):
        raise ValueError("Duplicate selection records")
    boundary, matched, at_boundary = statement["journal_head"], set(), "0" * 64
    with open_archive(evidence) as archive, archive.open("events.jsonl") as incoming:
        for line in bounded_lines(incoming):
            event = strict_json(line)
            if event["seq"] == boundary["seq"]:
                at_boundary = event["hash"]
            if event["seq"] in wanted:
                if event["seq"] > boundary["seq"] or event != wanted[event["seq"]]:
                    raise ValueError("Selection item differs from signed source")
                matched.add(event["seq"])
    if matched != set(wanted) or boundary["hash"] != at_boundary or boundary["seq"] > checked["events"]:
        raise ValueError("Selection source boundary or records missing")
    with tempfile.TemporaryDirectory(prefix="tgwitness-selection-") as temporary:
        db = sqlite3.connect(str(Path(temporary) / "query.sqlite3"))
        try:
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY,hash TEXT,observed_at TEXT,chat_id INTEGER,message_id INTEGER,kind TEXT,actor_id INTEGER,payload TEXT)")
            with open_archive(evidence) as archive, archive.open("events.jsonl") as incoming:
                for line in bounded_lines(incoming):
                    event = strict_json(line)
                    if event["seq"] > boundary["seq"]:
                        break
                    db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?)", tuple(event[key] for key in
                        ("seq", "hash", "observed_at", "chat_id", "message_id", "kind", "actor_id")) + (canonical(event["payload"]).decode(),))
            board_prepare(db)
            where, args = board_where(statement["query"], boundary["seq"])
            selected = {row[0] for row in db.execute("SELECT seq FROM events WHERE " + where, args)}
            if selected != set(wanted):
                raise ValueError("Selection does not contain the complete signed slice query")
        finally:
            db.close()
    return {"format": statement["format"], "fingerprint": fp, "key_pinned": bool(expected_fingerprint),
            "items_checked": len(matched), "evidence_checked": True, "selection_signed": True,
            "source_kind": "evidence", "report_id": None, "producer": checked.get("producer"), "case": checked.get("case") or {}}


def annotation_hash(record):
    return hashlib.sha256(canonical({"format": ANNOTATION_FORMAT,
        **{key: record[key] for key in ANNOTATION_FIELDS}})).hexdigest()


def board_replay(records, public_key=None):
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)) if public_key else None
    items, history, previous, count, action_ids = {}, [], "0" * 64, 0, set()
    for count, record in enumerate(records, 1):
        if set(record) != set(ANNOTATION_FIELDS) | {"hash", "signature"}:
            raise ValueError("Unexpected annotation fields")
        if type(record["seq"]) is not int or record["seq"] != count or record["previous_hash"] != previous or record["hash"] != annotation_hash(record):
            raise ValueError("Broken annotations chain at " + str(count))
        if (not re.fullmatch(r"admin|[a-f0-9]{16}", record["access_id"]) or
            not isinstance(record["access_label"], str) or not 1 <= len(record["access_label"]) <= 240 or
            datetime.fromisoformat(record["at"]).tzinfo is None):
            raise ValueError("Invalid annotation author or timestamp")
        if key:
            key.verify(base64.b64decode(record["signature"], validate=True), bytes.fromhex(record["hash"]))
        kind, payload = record["kind"], record["payload"]
        if kind not in BOARD_KINDS or not isinstance(payload, dict) or not re.fullmatch(r"[a-f0-9]{32}", payload.get("id", "")):
            raise ValueError("Invalid board annotation")
        previous = record["hash"]
        identifier = payload["id"]
        metadata = {"annotation_seq": count, "annotation_hash": previous, "at": record["at"],
                    "access_id": record["access_id"], "access_label": record["access_label"], "kind": kind}
        if kind in {"board.status", "board.move", "board.remove"}:
            if identifier in action_ids or identifier in items:
                raise ValueError("Duplicate board action identifier")
            action_ids.add(identifier)
            card = items.get(payload.get("card_id"))
            if not card or card.get("removed"):
                raise ValueError("Board action refers to a missing card")
            if kind == "board.status":
                if payload.get("state") not in {"open", "review", "confirmed", "dismissed"}:
                    raise ValueError("Invalid board status")
                card["state"] = payload["state"]
                history.append({**payload, **metadata})
            elif kind == "board.move":
                collection = items.get(payload.get("collection_id"))
                if payload.get("collection_id") and (not collection or collection["kind"] != "board.collection" or collection.get("removed")):
                    raise ValueError("Board move refers to a missing collection")
                card["collection_id"] = payload.get("collection_id")
            else:
                card["removed"] = True
                if card["kind"] == "board.collection":
                    for member in items.values():
                        if member.get("collection_id") == card["id"]:
                            member["collection_id"] = None
            continue
        if identifier in action_ids:
            raise ValueError("Duplicate board action identifier")
        old = items.get(identifier)
        if old:
            if old.get("removed") or payload.get("supersedes") != old["annotation_hash"] or old["kind"] != kind:
                raise ValueError("Invalid board revision")
        elif payload.get("supersedes"):
            raise ValueError("Board revision has no predecessor")
        if kind == "board.comment" and payload.get("parent_id") not in items:
            raise ValueError("Board comment has no parent")
        item = {**payload, **metadata, "state": old.get("state", "open") if old else "open",
                "collection_id": old.get("collection_id") if old else None, "removed": False,
                "created_access_id": old["created_access_id"] if old else record["access_id"],
                "created_access_label": old["created_access_label"] if old else record["access_label"],
                "created_at": old["created_at"] if old else record["at"]}
        items[identifier] = item
        if kind == "board.collection":
            for card_id in payload.get("card_ids", []):
                card = items.get(card_id)
                if not card or card["kind"] not in {"board.bookmark", "board.highlight", "board.slice"} or card.get("removed"):
                    raise ValueError("Collection refers to a missing card")
                card["collection_id"] = identifier
    return {"annotations_head": {"seq": count, "hash": previous}, "items": list(items.values()), "status_history": history}


def board_scope(item, lookup, trail=None):
    trail = set() if trail is None else trail
    while True:
        identifier = item.get("id")
        if identifier in trail:
            raise ValueError("Cyclic board reference")
        trail.add(identifier)
        kind = item["kind"]
        if kind in {"board.bookmark", "board.highlight"}:
            chat = item["target"].get("chat_id")
            return {chat} if chat is not None else None
        if kind == "board.slice":
            query = item["query"]
            if query.get("include_unscoped"):
                return None
            return set(query.get("chat_ids") or [query["chat_id"]])
        if kind == "board.collection":
            return set(item.get("chat_ids", [])) or None
        item = lookup.get(item.get("parent_id") or item.get("card_id"))
        if not item:
            return None


def board_where(query, boundary=None):
    chats = query.get("chat_ids") or [query.get("chat_id")]
    if not chats or any(type(chat) is not int for chat in chats) or len(chats) > 1000:
        raise ValueError("Invalid slice chat scope")
    parts, args = [], list(chats)
    chat_clause = "chat_id IN (" + ",".join("?" * len(chats)) + ")"
    if query.get("include_unscoped"):
        chat_clause = "(" + chat_clause + " OR (chat_id IS NULL AND kind='deletion.unscoped'))"
    parts.append(chat_clause)
    for field, op, name in (("observed_at", ">=", "from"), ("observed_at", "<=", "to")):
        if query.get(name):
            value = query[name]
            if datetime.fromisoformat(value).tzinfo is None:
                raise ValueError("Slice timestamps need a timezone")
            parts.append("julianday(" + field + ") " + op + " julianday(?)")
            args.append(value)
    for name, op in (("from_message_id", ">="), ("to_message_id", "<=")):
        if query.get(name) is not None:
            parts.append("message_id " + op + " ?")
            args.append(query[name])
    kinds = query.get("kinds", "all")
    if kinds != "all":
        if not isinstance(kinds, list) or not 1 <= len(kinds) <= 40:
            raise ValueError("Invalid slice kinds")
        clauses = []
        for kind in kinds:
            if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_*]+)+", kind):
                raise ValueError("Invalid slice kind")
            clauses.append("kind GLOB ?")
            args.append(kind)
        parts.append("(" + " OR ".join(clauses) + ")")
    if actors := query.get("actors"):
        parts.append("actor_id IN (" + ",".join("?" * len(actors)) + ")")
        args.extend(actors)
    if query.get("search"):
        parts.append("instr(board_search(payload),?)>0")
        args.append(board_search(query["search"]))
    if query.get("hide_system"):
        parts.append("kind NOT IN ('collector.heartbeat','host.state') AND NOT (kind='media.skipped' AND COALESCE(json_extract(payload,'$.reason'),'')='media download disabled')")
    if boundary is not None:
        parts.append("seq <= ?")
        args.append(boundary)
    return " AND ".join(parts), args


def board_search(value):
    return unicodedata.normalize("NFC", str(value or "").casefold())


def board_prepare(connection):
    connection.create_function("board_search", 1, board_search, deterministic=True)


def board_slice_summary(connection, query, boundary=None):
    board_prepare(connection)
    where, args = board_where(query, boundary)
    digest, count, first, last = hashlib.sha256(b"["), 0, None, None
    for seq, value in connection.execute("SELECT seq,hash FROM events WHERE " + where + " ORDER BY hash", args):
        digest.update((b"," if count else b"") + canonical(value))
        count += 1
        first, last = min(first or seq, seq), max(last or seq, seq)
    digest.update(b"]")
    counts = dict(connection.execute("SELECT kind,count(*) FROM events WHERE " + where + " GROUP BY kind", args))
    start, end, placed = connection.execute("SELECT min(julianday(observed_at)),max(julianday(observed_at)),count(julianday(observed_at)) FROM events WHERE " + where, args).fetchone()
    bins = [0] * 24
    if start is not None:
        span = max(end-start, 1 / 86400)
        for bucket, total in connection.execute("SELECT min(23,cast((julianday(observed_at)-?)/?*24 AS INTEGER)),count(*) FROM events WHERE " + where + " AND julianday(observed_at) IS NOT NULL GROUP BY 1", (start, span, *args)):
            bins[bucket] = total
    def iso(day):
        return datetime.fromtimestamp((day-2440587.5)*86400, timezone.utc).isoformat(timespec="seconds") if day is not None else None
    return {"record_count": count, "result_hash": digest.hexdigest(), "first_seq": first, "last_seq": last, "counts": counts,
            "timeline": {"from": iso(start), "to": iso(end), "bins": bins, "unplaced": count-placed, "basis": "observed_at UTC"}}


def verify_board(archive, manifest, checkpoint=None):
    files = manifest["files"]
    if not {"annotations.jsonl", "case-board.json"} & set(files):
        if manifest.get("annotations_head") or (checkpoint or {}).get("statement", {}).get("annotations_head"):
            raise ValueError("Missing retained annotations")
        return None
    if not {"annotations.jsonl", "case-board.json"} <= set(files):
        raise ValueError("Incomplete Case Board export")
    public = manifest["public_key"]
    if archive.getinfo("annotations.jsonl").file_size > MAX_JSON_BYTES:
        raise ValueError("Annotations exceed the verifier's 256 MiB replay limit")
    with archive.open("annotations.jsonl") as incoming:
        records = [strict_json(line) for line in bounded_lines(incoming)]
    replay = board_replay(records, public)
    signed = strict_json(read_member(archive, "case-board.json", MAX_JSON_BYTES))
    statement = signed["statement"]
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
        base64.b64decode(signed["signature"], validate=True), canonical(statement))
    if statement.get("format") != "tgwitness-case-board-v1" or statement.get("public_key") != public:
        raise ValueError("Case Board format or key mismatch")
    if statement.get("state") != replay or manifest.get("annotations_head") != replay["annotations_head"]:
        raise ValueError("Case Board state differs from annotations")
    if statement.get("journal_head") != {"seq": manifest["event_count"], "hash": manifest["head_hash"]}:
        raise ValueError("Case Board journal boundary mismatch")
    retained_heads = [(checkpoint or {}).get("statement", {}).get("annotations_head")]
    for name in files:
        if name.startswith("anchors/") and name.endswith(".json"):
            retained_heads.append(strict_json(read_member(archive, name)).get("statement", {}).get("annotations_head"))
    for retained in (head for head in retained_heads if head):
        seq = retained.get("seq")
        if type(seq) is not int or seq < 0 or seq > len(records) or retained.get("hash") != (records[seq-1]["hash"] if seq else "0" * 64):
            raise ValueError("Annotations disagree with retained checkpoint")
    dangling, changed, slices = [], [], {}
    with tempfile.TemporaryDirectory(prefix="tgwitness-board-verify-") as temporary:
        db = sqlite3.connect(str(Path(temporary) / "journal.sqlite3"))
        try:
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY,hash TEXT UNIQUE,observed_at TEXT,chat_id INTEGER,message_id INTEGER,kind TEXT,actor_id INTEGER,payload TEXT)")
            with archive.open("events.jsonl") as incoming:
                for line in bounded_lines(incoming):
                    event = strict_json(line)
                    db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?)", tuple(event[key] for key in
                        ("seq", "hash", "observed_at", "chat_id", "message_id", "kind", "actor_id")) + (canonical(event["payload"]).decode(),))
            for record in records:
                payload = record["payload"]
                if target := payload.get("target"):
                    row = db.execute("SELECT seq,chat_id,message_id,kind,payload FROM events WHERE hash=?", (target["event_hash"],)).fetchone()
                    if row is None:
                        dangling.append({"id": payload["id"], "event_hash": target["event_hash"]})
                    else:
                        if any(target.get(k) != row[i] for i, k in enumerate(("seq", "chat_id", "message_id", "kind"))):
                            raise ValueError("Board target metadata differs from journal")
                        if record["kind"] == "board.highlight":
                            selection, text = payload["range"], json.loads(row[4]).get(payload["range"]["field"])
                            if (not isinstance(text, str) or selection.get("version") != target["event_hash"] or
                                type(selection.get("start")) is not int or type(selection.get("length")) is not int or
                                selection["start"] < 0 or selection["length"] < 1 or
                                text[selection["start"]:selection["start"]+selection["length"]] != selection["quote"]):
                                raise ValueError("Highlight differs from the exact saved version")
                if record["kind"] == "board.slice":
                    snapshot = payload["snapshot"]
                    boundary = snapshot["journal_head"]
                    row = db.execute("SELECT hash FROM events WHERE seq=?", (boundary["seq"],)).fetchone()
                    if boundary["hash"] != (row[0] if row else "0" * 64 if boundary["seq"] == 0 else None):
                        raise ValueError("Slice creation boundary differs from journal")
                    original = board_slice_summary(db, payload["query"], boundary["seq"])
                    if any(snapshot.get(k) != original[k] for k in ("record_count", "result_hash", "first_seq", "last_seq")):
                        raise ValueError("Slice bookmark snapshot differs from its original journal prefix")
            for item in replay["items"]:
                if item["kind"] != "board.slice" or item["removed"]:
                    continue
                query, snapshot = item["query"], item["snapshot"]
                where, args = board_where(query)
                hashes = [row[0] for row in db.execute("SELECT hash FROM events WHERE " + where + " ORDER BY hash", args)]
                added = [row[0] for row in db.execute("SELECT seq FROM events WHERE " + where + " AND seq>? ORDER BY seq", (*args, snapshot["journal_head"]["seq"]))]
                current = board_slice_summary(db, query)
                expected = {"id": item["id"], "query": query, "snapshot": snapshot, "current": current,
                            "event_hashes": hashes, "added_seq": added, "removed_seq": []}
                name = "board/slices/" + item["id"] + ".json"
                if name not in files or strict_json(read_member(archive, name, MAX_JSON_BYTES)) != expected:
                    raise ValueError("Exported slice differs from journal: " + item["id"])
                slices[item["id"]] = name
                if added:
                    changed.append({"id": item["id"], "added": len(added), "removed": 0,
                                    "message": "slice changed since bookmark: +" + str(len(added)) + "/−0 records"})
        finally:
            db.close()
    if {name for name in files if name.startswith("board/slices/")} != set(slices.values()):
        raise ValueError("Unexpected board slice files")
    return {"annotations_head": replay["annotations_head"], "dangling": dangling, "slice_changes": changed,
            "collections": [{"id": item["id"], "title": item["title"]} for item in replay["items"]
                            if item["kind"] == "board.collection" and not item["removed"]]}


def verify_board_disclosure(archive, manifest):
    if "case-board.json" not in manifest["files"]:
        return None
    signed = strict_json(read_member(archive, "case-board.json", MAX_JSON_BYTES))
    statement, public = authenticate_statement(signed), manifest["public_key"]
    if statement.get("format") != "tgwitness-case-board-handover-v1" or statement.get("public_key") != public:
        raise ValueError("Invalid handover board format or signing key")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
        base64.b64decode(signed["signature"], validate=True), canonical(statement))
    cards = statement["material"]["cards"]
    wanted = {card["target"]["event_hash"]: card for card in cards if card.get("target")}
    matched = set()
    with archive.open("records.jsonl") as incoming:
        for line in bounded_lines(incoming):
            record = strict_json(line)
            if record["hash"] in wanted:
                for card in cards:
                    if card.get("target", {}).get("event_hash") == record["hash"] and card.get("observation") != record:
                        raise ValueError("Board exposes content outside the handover record")
                matched.add(record["hash"])
    if matched != set(wanted):
        raise ValueError("Board refers to a record not disclosed in the handover")
    if "report.json" in manifest["files"]:
        report = strict_json(read_member(archive, "report.json", MAX_JSON_BYTES))
        if report["report"].get("case_board") != statement["material"]:
            raise ValueError("Readable report and board disclosure differ")
    return {"cards": len(cards), "meaning": "Minimised copy of the team notes, signed by the collector"}


def verify_board_document(path, expected_fingerprint=None, evidence=None):
    signed = read_json_file(path)
    statement = authenticate_statement(signed)
    if statement.get("format") not in ("tgwitness-case-board-v1", "tgwitness-case-board-disclosure-v1", "tgwitness-case-board-handover-v1"):
        raise VerifierTooOld("Unsupported Case Board document")
    public = statement["public_key"]
    fp = fingerprint(public)
    if expected_fingerprint and fp != expected_fingerprint:
        raise ValueError("Case Board key differs from trusted fingerprint")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
        base64.b64decode(signed["signature"], validate=True), canonical(statement))
    if statement["format"] == "tgwitness-case-board-v1" and evidence:
        checked = verify_bundle(evidence, expected_fingerprint)
        if checked["fingerprint"] != fp:
            raise ValueError("Case Board belongs to another workspace key")
        count = statement["state"]["annotations_head"]["seq"]
        with open_archive(evidence) as archive, archive.open("annotations.jsonl") as incoming:
            prefix = []
            for line in bounded_lines(incoming):
                row = strict_json(line)
                if row["seq"] > count:
                    break
                prefix.append(row)
        if board_replay(prefix, public) != statement["state"]:
            raise ValueError("Case Board state differs from its signed annotations prefix")
        boundary = statement["journal_head"]
        source_head = {"seq": 0, "hash": "0" * 64}
        with open_archive(evidence) as archive, archive.open("events.jsonl") as incoming:
            for line in bounded_lines(incoming):
                row = strict_json(line)
                if row["seq"] > boundary["seq"]:
                    break
                source_head = {"seq": row["seq"], "hash": row["hash"]}
        if source_head != boundary:
            raise ValueError("Case Board journal boundary differs from its evidence source")
    elif evidence:
        raise ValueError("Verify a minimized board with its containing handover ZIP")
    return {"format": statement["format"], "fingerprint": fp, "key_pinned": bool(expected_fingerprint),
            "annotations_checked": bool(evidence), "meaning": "Team opinions; the signature authenticates the document as the team signed it"}


ASIC_MIMETYPE = b"application/vnd.etsi.asic-e+zip"
ASIC_NAMESPACE = "http://uri.etsi.org/02918/v1.2.1#"
ASIC_DIGEST_NAMESPACE = "http://www.w3.org/2000/09/xmldsig#"
ASIC_SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
ASIC_MANIFEST, ASIC_SIGNATURE = "META-INF/ASiCManifest.xml", "META-INF/signature.p7s"
ASIC_RECORD_MANIFEST, ASIC_RECORD = "META-INF/ASiCEvidenceRecordManifest.xml", "META-INF/evidencerecord.ers"
ASIC_ADDED_MANIFEST = re.compile(r"META-INF/ASiCManifest([0-9]{3})\.xml")
CHAT_EXPORT_MEMBER = re.compile(r"chat-export-[0-9]{3}\.zip")


def container_members(archive, names, listed):
    if "mimetype" in listed or "mimetype" not in names \
            or archive.getinfo("mimetype").file_size != len(ASIC_MIMETYPE) \
            or read_member(archive, "mimetype") != ASIC_MIMETYPE:
        return []
    return sorted(name for name in names if name not in listed
                  and (name == "mimetype" or name.startswith("META-INF/")))


def asic_references(archive, name, signature):
    """Data objects and their SHA-256 listed by one ASiC manifest whose only SigReference names signature; None when
    the manifest cannot be read that way. A DTD or entity declaration is refused."""
    from urllib.parse import unquote
    from xml.parsers import expat
    references, signatures, digest = [], [], None
    parser = expat.ParserCreate(namespace_separator=" ")

    def refuse(*_):
        raise ValueError("declaration")

    def start(tag, attributes):
        nonlocal digest
        if tag == ASIC_NAMESPACE + " SigReference":
            signatures.append(attributes.get("URI"))
        elif tag == ASIC_NAMESPACE + " DataObjectReference":
            references.append({"uri": attributes.get("URI") or "", "method": None, "value": None})
        elif references and tag == ASIC_DIGEST_NAMESPACE + " DigestMethod" and references[-1]["method"] is None:
            references[-1]["method"] = attributes.get("Algorithm")
        elif references and tag == ASIC_DIGEST_NAMESPACE + " DigestValue" and references[-1]["value"] is None:
            digest = []

    def text(data):
        if digest is not None:
            digest.append(data)

    def end(tag):
        nonlocal digest
        if digest is not None and tag == ASIC_DIGEST_NAMESPACE + " DigestValue":
            references[-1]["value"], digest = "".join(digest).strip(), None
    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = refuse
    parser.StartElementHandler, parser.CharacterDataHandler, parser.EndElementHandler = start, text, end
    try:
        parser.Parse(read_member(archive, name, MAX_MANIFEST_BYTES), True)
    except (expat.ExpatError, ValueError):
        return None
    if not references or signatures != [signature]:
        return None
    listed = {}
    for item in references:
        try:
            uri = unquote(item["uri"], errors="strict")
        except UnicodeDecodeError:
            return None
        if not uri or uri == "mimetype" or uri.startswith("META-INF/") or uri in listed \
                or item["method"] != ASIC_SHA256 or not item["value"]:
            return None
        try:
            listed[uri] = base64.b64decode(item["value"], validate=True).hex()
        except ValueError:
            listed[uri] = ""
    return listed


def verify_container(archive, names, container, digests):
    """The ASiC-E layer as the report's Check tab reads it: META-INF/ASiCManifest.xml must list every data object with
    its SHA-256, an added ASiCManifestNNN.xml or ASiCEvidenceRecordManifest.xml must match the files it lists, and no
    other entry may sit under META-INF/. The CAdES signatures themselves are not checked here."""
    objects = [name for name in names if name != "mimetype" and not name.startswith("META-INF/")]
    present = set(objects)

    def actual(name):
        if name in digests:
            return digests[name]
        if name in present:
            return hashlib.sha256(read_member(archive, name, MAX_MANIFEST_BYTES)).hexdigest()
        return None
    if ASIC_MANIFEST not in container or ASIC_SIGNATURE not in container:
        raise ValueError("ASiC-E container damaged: " + ASIC_MANIFEST + " or " + ASIC_SIGNATURE + " is missing")
    main = asic_references(archive, ASIC_MANIFEST, ASIC_SIGNATURE)
    if main is None:
        raise ValueError("ASiC-E container damaged: " + ASIC_MANIFEST + " cannot be read")
    problems, covered, checked = [], {"mimetype", ASIC_MANIFEST, ASIC_SIGNATURE}, [ASIC_MANIFEST]
    changed = [name for name, value in main.items() if actual(name) != value]
    unlisted = [name for name in objects if name not in main]
    if changed:
        problems.append("SHA-256 differs from " + ASIC_MANIFEST + ": " + ", ".join(changed[:30]))
    if unlisted:
        problems.append("not listed in " + ASIC_MANIFEST + ": " + ", ".join(unlisted[:30]))
    for name in container:
        added = ASIC_ADDED_MANIFEST.fullmatch(name)
        if not added and name != ASIC_RECORD_MANIFEST:
            continue
        target = ASIC_RECORD if not added else "META-INF/signature" + added[1] + ".p7s"
        other = asic_references(archive, name, target) if target in container else None
        if other is None or any(item not in present or actual(item) != value for item, value in other.items()):
            problems.append(name + " does not match the files it lists")
            continue
        covered.update((name, target))
        checked.append(name)
    outside = [name for name in container if name not in covered]
    if outside:
        problems.append("not covered by any container manifest: " + ", ".join(outside[:30]))
    if problems:
        raise ValueError("ASiC-E container damaged: " + " · ".join(problems))
    return {"manifest_files": len(main), "manifests_checked": checked}


def verify_bundle(path, expected_fingerprint=None, checkpoint=None, tsa_ca=None, check_drand=False, max_gib=None,
                  check_bitcoin=False):
    with open_archive(path, max_gib=max_gib) as archive:
        names = archive.namelist()
        manifest = read_manifest(archive)
        if not is_format(manifest["format"], "evidence-v1"):
            raise VerifierTooOld("Unsupported evidence format")
        public = manifest["public_key"]
        fp = fingerprint(public)
        if expected_fingerprint and fp != expected_fingerprint:
            raise ValueError("Public key differs from the independently trusted fingerprint")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
            base64.b64decode(read_member(archive, "manifest.sig"), validate=True), canonical(manifest))
        container = container_members(archive, names, manifest["files"])
        if set(names) - set(container) != set(manifest["files"]) | {"manifest.json", "manifest.sig"}:
            raise ValueError("Unexpected or missing bundle members")
        hashing = MemberHashes(archive, path, manifest["files"])

        def hashes_match():
            found = hashing.result()
            for name, digest in manifest["files"].items():
                if found[name] != digest:
                    raise ValueError("File hash mismatch: " + name)
        if not hashing.futures:
            hashes_match()
        try:
            sums = check_sums(archive, manifest)

            def describes(subject):
                return (subject.get("event_count") == manifest["event_count"]
                        and subject.get("head_hash") == manifest["head_hash"]
                        and subject.get("events_sha256") == manifest["files"].get("events.jsonl"))
            seal = archive_seal(archive, "report.html", public) if "report.html" in manifest["files"] else None
            if seal and not describes(seal["subject"]):
                raise ValueError("The report seal describes a different journal")
            companions = report_companions(archive, manifest, public, describes)
            gap_settings = None
            if "coverage.json" in manifest["files"]:
                saved_coverage = strict_json(read_member(archive, "coverage.json", MAX_JSON_BYTES))
                saved_gaps = saved_coverage.get("gap_summary") if isinstance(saved_coverage, dict) else None
                if isinstance(saved_gaps, dict):
                    gap_settings = saved_gaps.get("parameters")
            observed, outside = Coverage(gap_settings), OutsideRecords()
            sequence_events = []
            hash_files, account_exports, starts, chat_exports = set(), [], [], []

            def take(event):
                if event["kind"] == "process.started":
                    starts.append(event)
                if event["kind"] == "sealed.chat_export" and event["payload"].get("file") is not None:
                    item = event["payload"]
                    name = item["file"]
                    if (not isinstance(name, str) or not CHAT_EXPORT_MEMBER.fullmatch(name)
                            or any(bound["file"] == name for bound in chat_exports)
                            or type(item.get("chat_id")) is not int or type(item.get("complete")) is not bool
                            or manifest["files"].get(name) != item.get("sha256")
                            or archive.getinfo(name).file_size != item.get("bytes")):
                        raise ValueError("Sealed chat export differs from its journal binding")
                    chat_exports.append(item)
                if event["kind"] == "sealed.account_export":
                    item = event["payload"]
                    if (account_exports or item.get("file") != "account-export.zip"
                            or manifest["files"].get(item["file"]) != item.get("sha256")
                            or archive.getinfo(item["file"]).file_size != item.get("bytes")):
                        raise ValueError("Sealed account export differs from its journal binding")
                    account_exports.append(item)
                if event["kind"] == "media.hashed":
                    digest = hashlib.sha256(canonical(event["payload"].get("server_hashes"))).hexdigest()
                    name = "hashes/" + digest + ".json"
                    if manifest["files"].get(name) != digest:
                        raise ValueError("File-hash manifest differs from the signed journal")
                    hash_files.add(name)
                media = media_reference(event)
                if media:
                    digest, size = media
                    name = "media/" + digest
                    if manifest["files"].get(name) != digest:
                        raise ValueError("Preserved media is missing or differs from the signed journal: " + digest)
                    if size is not None and archive.getinfo(name).file_size != size:
                        raise ValueError("Preserved media size differs from the signed journal: " + digest)
                observed.add(event)
                outside.add(event)
                if event["kind"] in COMPLETENESS_KINDS:
                    sequence_events.append(event)
            known = anchored_counts(archive, checkpoint)
            with archive.open("events.jsonl") as stream:
                result = verify_event_lines(bounded_lines(io.BufferedReader(stream, 1024 * 1024)), public, take, known)
            if {name for name in manifest["files"] if name.startswith("hashes/")} != hash_files:
                raise ValueError("Unreferenced journal file-hash manifest")
            if ("account-export.zip" in manifest["files"]) != bool(account_exports):
                raise ValueError("Unbound sealed account export")
            if account_exports:
                with archive.open("account-export.zip") as incoming:
                    account = verify_account_export(incoming, fp, max_gib=max_gib)
                binding = account_exports[0]
                if account["job_id"] != binding["job_id"] or account["complete_within_scope"] != binding["complete_within_scope"]:
                    raise ValueError("Account export coverage differs from its journal binding")
                result["account_export"] = account
            if {name for name in manifest["files"] if CHAT_EXPORT_MEMBER.fullmatch(name)} != {c["file"] for c in chat_exports}:
                raise ValueError("Unbound sealed chat export")
            checked_chats = []
            for binding in chat_exports:
                with archive.open(binding["file"]) as incoming:
                    partial = incoming.read(30 + len(LIVE_START))
                    incoming.seek(0)
                    if partial[:4] == b"PK\x03\x04" and partial[30:] == LIVE_START.encode("ascii"):
                        if binding["complete"]:
                            raise ValueError("A partial chat snapshot is bound as a complete chat export")
                        chat = verify_live_export(incoming, fp, max_gib=max_gib)
                        chat_id = (chat.get("chat") or {}).get("id")
                    else:
                        chat = verify_chat_export(incoming, fp, max_gib=max_gib)
                        chat_id = (chat.get("chat") or {}).get("id")
                if chat_id != binding["chat_id"]:
                    raise ValueError("A sealed chat export contains a different chat than its journal binding")
                checked_chats.append({"chat_id": binding["chat_id"], "file": binding["file"], "complete": binding["complete"],
                                      "format": chat.get("format"), "message_count": chat.get("message_count")})
            result["chat_exports"] = checked_chats
            if result["events"] != manifest["event_count"] or result["head_hash"] != manifest["head_hash"]:
                raise ValueError("Manifest does not match journal")
        except Exception:
            if hashing.futures:
                hashes_match()
            raise
        except BaseException:
            hashing.cancel()
            raise
        if hashing.futures:
            hashes_match()
        result["coverage"] = observed.result()
        result["outside"] = outside.result()
        result["sequence_continuity"] = completeness_certificate(sequence_events)
        if check_drand and outside.rounds:
            result["outside"]["drand"]["checked"] = confirm_drand(outside.rounds)
        result["producer"] = manifest.get("producer")
        if container:
            result["container"] = {"format": "ASiC-E", "unchecked_members": container,
                                   **verify_container(archive, names, container, manifest["files"])}
        result.update(format=manifest["format"], files_checked=len(manifest["files"]), sha256sums=sums,
                      report_seal=seal, report_json=companions["json"], report_parts=companions["parts"],
                      report_pdf=companions["pdf"], case=manifest.get("case") or {})

        def hash_at(seq):
            if seq == 0:
                return "0" * 64
            if known.get(seq):
                return known[seq]
            with archive.open("events.jsonl") as stream:
                for line in bounded_lines(stream):
                    event = strict_json(line)
                    if event["seq"] == seq:
                        return event["hash"]
            return None
        if checkpoint:
            checkpoint_anchor = verify_checkpoint(checkpoint, public, result["events"], hash_at,
                                                  check_drand=check_drand)
            result["checkpoint_event_count"] = checkpoint["statement"]["event_count"]
            if checkpoint_anchor:
                result["checkpoint_drand_anchor"] = {**checkpoint_anchor, "confirmed_by_relays": bool(check_drand)}
        result["anchors"] = verify_anchors(archive, names, public, result["events"], hash_at, tsa_ca, check_bitcoin)
        records = verify_evidence_records(archive, names, container, tsa_ca)
        if records:
            result["evidence_records"] = records
        result["board"] = verify_board(archive, manifest, checkpoint)
        tdx = verify_tdx_starts(starts, public)
        if tdx:
            result["tdx"] = tdx
        result["key_pinned"] = bool(expected_fingerprint)
        result["checkpoint_checked"] = checkpoint is not None
        result["assurance"] = assurance(result)
        return result


def anchored_counts(archive, checkpoint):
    statements, wanted = [checkpoint] if isinstance(checkpoint, dict) else [], {}
    for name in archive.namelist():
        if name.startswith("anchors/") and name.endswith(".json"):
            try:
                statements.append(strict_json(read_member(archive, name)))
            except ValueError:
                continue
    for value in statements:
        statement = value.get("statement") if isinstance(value, dict) else None
        count = statement.get("event_count") if isinstance(statement, dict) else None
        if type(count) is int and count > 0:
            wanted[count] = None
    return wanted
DISTRIBUTED_PAGE_FORMATS = ("tgwitness-distributed-pages-v1", "tgwitness-distributed-pages-v2")


def verify_distributed_pages(stream, envelopes, job, task):
    format_name = job.get("checkpoint_format")
    if format_name not in DISTRIBUTED_PAGE_FORMATS:
        raise ValueError("Unsupported distributed checkpoint format.")
    handovers = format_name == DISTRIBUTED_PAGE_FORMATS[1]
    low, high = task["low"], task["high"]
    if type(low) is not int or type(high) is not int or not 0 < low <= high:
        raise ValueError("Invalid checkpoint range.")
    workers = {w["profile_id"]: w for w in job["workers"]}
    eligible = {p for s in job["segments"] if s["low"] <= low <= high <= s["high"] for p in s["profiles"]}
    state = {"pages": 0, "count": 0, "cursor": high + 1, "byte_end": 0, "head_sha256": "0" * 64,
             "terminal": False, "profile_id": None, "transport_generation": None}
    plan_hash = hashlib.sha256(canonical(job)).hexdigest()
    for envelope in envelopes:
        value = envelope["statement"]
        profile = value["profile_id"]
        worker = workers.get(profile)
        changed = state["profile_id"] not in (None, profile)
        handover = value.get("handover_from") if handovers else None
        if (not worker or profile not in eligible or envelope["public_key"] != worker["public_key"]
                or (handover != state["profile_id"] if changed else handover is not None)
                or not handovers and "handover_from" in value):
            raise ValueError("Checkpoint observer differs from the signed plan or preceding pages.")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(worker["public_key"], validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(value))
        if (value.get("format") != format_name or value.get("plan_sha256") != plan_hash
                or value.get("job_id") != job["id"] or value.get("chat_id") != job["chat_id"]
                or value.get("account_id") != worker["account_id"] or value.get("low") != low or value.get("high") != high):
            raise ValueError("Checkpoint scope differs from its signed plan.")
        fields = ("seq", "cursor_before", "cursor_after", "byte_start", "byte_end", "count")
        if any(type(value.get(k)) is not int for k in fields) or type(value.get("terminal")) is not bool:
            raise ValueError("Invalid checkpoint cursor, size or sequence.")
        if (state["terminal"] or value["seq"] != state["pages"] + 1
                or value.get("previous_receipt_sha256") != state["head_sha256"]
                or value["byte_start"] != state["byte_end"] or value["byte_end"] < value["byte_start"]
                or value["cursor_before"] != state["cursor"] or not 0 <= value["count"] <= 100
                or not value["count"] and not value["terminal"]):
            raise ValueError("Broken checkpoint receipt chain.")
        generation = value.get("transport_generation")
        if (value.get("transport") != job.get("transport", "regular")
                or value["transport"] == "takeout" and (type(generation) is not int or generation < 1
                    or not changed and state["transport_generation"] is not None
                    and generation < state["transport_generation"])
                or value["transport"] == "regular" and generation is not None):
            raise ValueError("Checkpoint transport differs from the plan or preceding pages.")
        for name in ("captured_from", "captured_until"):
            try:
                if datetime.fromisoformat(value[name]).tzinfo is None:
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                raise ValueError("Invalid checkpoint observation time.") from None
        digest, cursor, count, end = hashlib.sha256(), state["cursor"], 0, state["byte_end"]
        while end < value["byte_end"]:
            line = stream.readline(MAX_RECORD_BYTES + 1)
            end += len(line)
            if not line or len(line) > MAX_RECORD_BYTES or not line.endswith(b"\n") or end > value["byte_end"]:
                raise ValueError("Checkpoint data differs: truncated or oversized.")
            record = strict_json(line)
            mid = record["id"]
            if type(mid) is not int or not low <= mid < cursor:
                raise ValueError("Checkpoint messages are outside their range or repeated.")
            digest.update(line)
            count, cursor = count + 1, mid
        if digest.hexdigest() != value.get("sha256") or count != value["count"] or cursor != value["cursor_after"]:
            raise ValueError("Checkpoint data differs from its signed receipt.")
        state.update(pages=value["seq"], count=state["count"] + count, cursor=cursor,
                     byte_end=end, head_sha256=hashlib.sha256(canonical(envelope)).hexdigest(),
                     terminal=value["terminal"], profile_id=profile, transport_generation=generation)
    return state


def verify_distributed_work(directory, expected_fingerprint=None, max_gib=None):
    directory = Path(directory)
    def checked(path):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Distributed acquisition paths must not be links.")
        return path

    def signed(path, public=None):
        envelope = read_json_file(checked(path))
        if public is not None and envelope["public_key"] != public:
            raise ValueError("Distributed acquisition signing identity changed.")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(envelope["public_key"], validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(envelope["statement"]))
        return envelope

    checked(directory)
    for name in ("chunks", "pages", "receipts"):
        checked(directory / name)
    plan = signed(directory / "job.json")
    job, public = plan["statement"], plan["public_key"]
    fp = fingerprint(public)
    if expected_fingerprint and fp != expected_fingerprint:
        raise ValueError("Public key differs from the independently trusted fingerprint")
    if (job.get("format") != "tgwitness-distributed-job-v1"
            or job.get("checkpoint_format") not in DISTRIBUTED_PAGE_FORMATS
            or type(job.get("chunk_size")) is not int or job["chunk_size"] < 1):
        raise ValueError("This directory does not use the supported distributed checkpoint format.")
    workers = {w["profile_id"]: w for w in job["workers"]}
    if workers[job["lead"]]["public_key"] != public:
        raise ValueError("Acquisition plan was not signed by its lead observer.")
    tasks, previous_high = {}, 0
    for segment in job["segments"]:
        low, high = segment["low"], segment["high"]
        if type(low) is not int or type(high) is not int or not previous_high < low <= high:
            raise ValueError("Invalid or overlapping planned acquisition ranges.")
        previous_high = high
        if (high - low) // job["chunk_size"] + 1 + len(tasks) > MAX_MEMBERS:
            raise ValueError("Too many acquisition ranges to verify.")
        for start in range(low, high + 1, job["chunk_size"]):
            tasks[str(start)] = {"low": start, "high": min(high, start + job["chunk_size"] - 1)}
    states, total_bytes, tails = {}, 0, 0
    for folder in checked(directory / "pages").iterdir():
        if folder.name not in tasks or not checked(folder).is_dir():
            raise ValueError("Checkpoint directory is outside the signed plan.")
        paths = sorted(folder.glob("*.json"), key=lambda p: int(p.stem) if p.stem.isdigit() else -1)
        if len(paths) > MAX_MEMBERS or any(p.name != str(i) + ".json" for i, p in enumerate(paths, 1)):
            raise ValueError("Checkpoint receipt sequence is incomplete.")
        data_path = checked(directory / "chunks" / (folder.name + ".jsonl"))
        size = data_path.stat().st_size if data_path.exists() else 0
        total_bytes += size
        if total_bytes > (max_gib or MAX_UNCOMPRESSED_GIB) * 1024**3:
            raise ValueError("Distributed acquisition exceeds the verification size limit.")
        with data_path.open("rb") if data_path.exists() else io.BytesIO() as stream:
            state = verify_distributed_pages(stream, (read_json_file(checked(p)) for p in paths), job, tasks[folder.name])
        states[folder.name] = state
        tails += size - state["byte_end"]
    completed = 0
    for path in (directory / "receipts").glob("*.json"):
        state = states.get(path.stem)
        if not state or not state["terminal"]:
            raise ValueError("A completed chunk has no terminal checkpoint.")
        value = signed(path, workers[state["profile_id"]]["public_key"])["statement"]
        task = tasks[path.stem]
        summary = {"format": job["checkpoint_format"], **{k: state[k] for k in ("pages", "head_sha256", "count", "byte_end")}}
        if (value.get("checkpoint") != summary or value.get("job_id") != job["id"]
                or value.get("profile_id") != state["profile_id"] or value.get("count") != state["count"]
                or value.get("low") != task["low"] or value.get("high") != task["high"]
                or value.get("transport", "regular") != job.get("transport", "regular")
                or value.get("transport_generation") != state["transport_generation"]):
            raise ValueError("Chunk receipt differs from its signed checkpoints.")
        data_path = checked(directory / "chunks" / (path.stem + ".jsonl"))
        with data_path.open("rb") as stream:
            if data_path.stat().st_size != state["byte_end"] or hashlib.file_digest(stream, "sha256").hexdigest() != value["sha256"]:
                raise ValueError("Completed chunk differs from its signed receipt.")
        completed += 1
    captured = sum(s["count"] for s in states.values())
    status = signed(directory / "status.json", public)["statement"]
    if status["id"] != job["id"] or status["captured"] > captured or status["ranges_done"] > completed:
        raise ValueError("Saved acquisition progress is missing.")
    return {"format": job["checkpoint_format"], "fingerprint": fp, "job_id": job["id"],
            "chat_id": job["chat_id"], "captured": captured, "pages": sum(s["pages"] for s in states.values()),
            "ranges_done": completed, "ranges_total": len(tasks), "unsigned_tail_bytes": tails,
            "complete_within_plan": completed == len(tasks),
            "meaning": "Verified local acquisition prefix of the pages Telegram returned, signed per range. "
                       "Unsigned tails are excluded. Keep receipt heads independently to detect removal of a suffix."}


LIVE_FORMAT = "tgwitness-live-chat-export-v1"
LIVE_START_FORMAT = "tgwitness-live-export-start-v1"
LIVE_PAGE_FORMAT = "tgwitness-live-page-v1"
LIVE_START = "live/export.json"
LIVE_TAIL = ("manifest.json", "manifest.sig")
LIVE_STATES = ("reading", "complete", "stopped")
LIVE_PAGE_LIMIT = 64 * 1024**2
LIVE_MEANING = ("Messages a chat export had read while it was still running, sealed page by page with the workspace "
                "key. It is not the finished export: attachments, reports and messages read later are not included.")


def live_archive(path):
    try:
        with open(path, "rb") as handle:
            header = handle.read(30)
            if len(header) != 30 or header[:4] != b"PK\x03\x04":
                return False
            return handle.read(struct.unpack("<H", header[26:28])[0]) == LIVE_START.encode("ascii")
    except OSError:
        return False


def live_zip64(extra):
    at = 0
    while at + 4 <= len(extra):
        field, length = struct.unpack("<HH", extra[at:at + 4])
        body = extra[at + 4:at + 4 + length]
        if field == 1:
            return list(struct.unpack("<" + "Q" * (len(body) // 8), body[:len(body) // 8 * 8]))
        at += 4 + length
    return []


class LiveSalvage:
    def __init__(self, path):
        self.path, self.members, self.ends, position = Path(path), {}, {}, 0
        with open(self.path, "rb") as handle:
            self.size = handle.seek(0, 2)
            while position + 30 <= self.size and len(self.members) < MAX_MEMBERS:
                handle.seek(position)
                (signature, _, flags, method, _, _, crc, packed, plain, name_length,
                 extra_length) = struct.unpack("<4sHHHHHIIIHH", handle.read(30))
                name, extra = handle.read(name_length), handle.read(extra_length)
                if signature != b"PK\x03\x04" or flags & 9 or len(name) != name_length or len(extra) != extra_length:
                    break
                if 0xFFFFFFFF in (packed, plain):
                    wide = live_zip64(extra)
                    if plain == 0xFFFFFFFF:
                        plain, wide = (wide[0], wide[1:]) if wide else (None, [])
                    if packed == 0xFFFFFFFF:
                        packed = wide[0] if wide else None
                    if plain is None or packed is None:
                        break
                start = position + 30 + name_length + extra_length
                try:
                    text = name.decode("utf-8")
                except UnicodeDecodeError:
                    break
                if start + packed > self.size or text in self.members:
                    break
                self.members[text] = (start, packed, plain, method, crc)
                position = self.ends[text] = start + packed

    def read(self, name, limit=MAX_SMALL_MEMBER_BYTES):
        start, packed, plain, method, crc = self.members[name]
        if plain > limit:
            raise ValueError(name + " exceeds the verifier's size limit for this member")
        if method not in (0, 8):
            raise ValueError("Unsupported compression in archive member: " + name)
        if method == 0 and packed != plain:
            raise ValueError("Damaged archive member: " + name)
        inflater = zlib.decompressobj(-15) if method == 8 else None
        parts, produced, left = [], 0, packed
        with open(self.path, "rb") as handle:
            handle.seek(start)
            while left and produced <= plain:
                chunk = handle.read(min(left, 1024 * 1024))
                if not chunk:
                    break
                left -= len(chunk)
                if inflater is not None:
                    chunk = inflater.decompress(chunk, plain + 1 - produced)
                parts.append(chunk)
                produced += len(chunk)
                if inflater is not None and (inflater.eof or inflater.unconsumed_tail):
                    break
        data = b"".join(parts)
        if inflater is not None and not inflater.eof:
            raise ValueError("Damaged archive member: " + name)
        if len(data) != plain or zlib.crc32(data) != crc:
            raise ValueError("Damaged archive member: " + name)
        return data


def live_signed(data, public=None):
    envelope = strict_json(data)
    if (not isinstance(envelope, dict) or set(envelope) != {"statement", "public_key", "signature"}
            or not isinstance(envelope["statement"], dict) or not isinstance(envelope["public_key"], str)):
        raise ValueError("Invalid signed record in the live archive")
    if public is not None and envelope["public_key"] != public:
        raise ValueError("A live archive record is signed by another key")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(envelope["public_key"], validate=True)).verify(
        base64.b64decode(envelope["signature"], validate=True), canonical(envelope["statement"]))
    return envelope["statement"], envelope["public_key"]


def live_name(number, suffix):
    return ("live/seals/" if suffix == ".seal" else "live/pages/") + str(number).zfill(6) + (
        ".json" if suffix == ".seal" else suffix)


def live_page(data, statement, seen):
    ids = []
    lines = data.split(b"\n")
    if lines[-1]:
        raise ValueError("A live page ends inside a record")
    for line in lines[:-1]:
        if len(line) > MAX_RECORD_BYTES:
            raise ValueError("A record exceeds the verifier's size limit")
        record = strict_json(line)
        if not isinstance(record, dict):
            raise ValueError("A live page holds a value that is not a message record")
        number = record.get("id")
        if type(number) is int:
            if number in seen:
                raise ValueError("Duplicate message ID in the live archive: " + str(number))
            seen.add(number)
            ids.append(number)
    found = {"messages": len(lines) - 1, "first_id": ids[0] if ids else None, "last_id": ids[-1] if ids else None,
             "low": min(ids) if ids else None, "high": max(ids) if ids else None}
    if any(statement.get(key) != value for key, value in found.items()):
        raise ValueError("A live page differs from its seal")
    return found


def verify_live_export(path, expected_fingerprint=None, max_gib=None):
    limit = MAX_UNCOMPRESSED_GIB if max_gib is None else max_gib
    archive = salvage = reason = None
    try:
        archive = open_archive(path, max_gib)
    except (zipfile.BadZipFile, ValueError, OSError, EOFError, struct.error) as exc:
        if "size limit" in str(exc) or "more members" in str(exc):
            raise
        salvage, reason = LiveSalvage(path), type(exc).__name__ + ": " + str(exc)
    try:
        if archive is not None:
            names = set(archive.namelist())

            def read(name, most=MAX_SMALL_MEMBER_BYTES):
                try:
                    return read_member(archive, name, most)
                except (zipfile.BadZipFile, zlib.error, EOFError):
                    raise ValueError("Damaged archive member: " + name) from None
        else:
            names = set(salvage.members)
            if sum(member[2] for member in salvage.members.values()) > limit * 1024**3:
                raise ValueError("Bundle exceeds the verifier's size limit; raise it with --max-gib")
            read = salvage.read
        if LIVE_START not in names:
            raise ValueError("This is not a live chat export: live/export.json is missing")
        opening = read(LIVE_START)
        start, public = live_signed(opening)
        if (start.get("format") != LIVE_START_FORMAT or start.get("archive_format") != LIVE_FORMAT
                or start.get("page_format") != LIVE_PAGE_FORMAT):
            raise VerifierTooOld("Unsupported live chat export format")
        fp = fingerprint(public)
        if expected_fingerprint and fp != expected_fingerprint:
            raise ValueError("Public key differs from the independently trusted fingerprint")
        files, chat = start.get("files"), start.get("chat")
        if (not isinstance(files, dict) or not isinstance(chat, dict) or type(chat.get("id")) is not int
                or not isinstance(start.get("export_id"), str) or LIVE_START in files or set(LIVE_TAIL) & set(files)):
            raise ValueError("Invalid live export start record")
        for name, digest in files.items():
            if name not in names or hashlib.sha256(read(name)).hexdigest() != digest:
                raise ValueError("File hash mismatch: " + name)
        head, covered, seen = hashlib.sha256(opening).hexdigest(), {LIVE_START, *files}, set()
        pages = messages = 0
        low = high = last = stopped = None
        while live_name(pages + 1, ".seal") in names:
            number, seal = pages + 1, live_name(pages + 1, ".seal")
            try:
                data = read(seal)
                statement, _ = live_signed(data, public)
                listed = statement.get("files")
                if (statement.get("format") != LIVE_PAGE_FORMAT or statement.get("page") != number
                        or statement.get("previous_sha256") != head or statement.get("export_id") != start["export_id"]
                        or statement.get("chat_id") != chat["id"] or not isinstance(listed, dict)
                        or set(listed) != {live_name(number, ".jsonl"), live_name(number, ".html")}):
                    raise ValueError("Live page seal " + str(number) + " does not follow the page before it")
                for name, digest in listed.items():
                    content = read(name, LIVE_PAGE_LIMIT) if name in names else None
                    if content is None or hashlib.sha256(content).hexdigest() != digest:
                        raise ValueError("File hash mismatch: " + name)
                    if name.endswith(".jsonl"):
                        found = live_page(content, statement, seen)
                if statement.get("total_messages") != messages + found["messages"]:
                    raise ValueError("Live page seal " + str(number) + " counts a different total")
            except (ValueError, InvalidSignature, KeyError, zlib.error) as exc:
                if archive is not None:
                    raise
                stopped = type(exc).__name__ + ": " + str(exc)
                break
            covered.update((seal, *listed))
            head, pages, messages, last = hashlib.sha256(data).hexdigest(), number, statement["total_messages"], statement
            low = found["low"] if low is None or found["low"] is not None and found["low"] < low else low
            high = found["high"] if high is None or found["high"] is not None and found["high"] > high else high
        if archive is not None:
            manifest = read_manifest(archive)
            if (manifest.get("format") != LIVE_FORMAT or manifest.get("public_key") != public
                    or manifest.get("head_sha256") != head or manifest.get("pages") != pages
                    or manifest.get("messages") != messages or manifest.get("export_id") != start["export_id"]
                    or manifest.get("chat") != chat or manifest.get("files") != files
                    or manifest.get("state") not in LIVE_STATES):
                raise ValueError("manifest.json differs from the sealed pages")
            if names != covered | set(LIVE_TAIL):
                raise ValueError("Unexpected or missing bundle members")
            state, stop, sealed_at, salvaged = manifest["state"], manifest.get("stop"), manifest.get("sealed_at"), None
        else:
            end = max(salvage.ends[name] for name in covered)
            state, stop, sealed_at = "interrupted", None, (last or start).get("sealed_at", start.get("started_at"))
            salvaged = {"reason": reason, "unsealed_members": len(names - covered - set(LIVE_TAIL)),
                        "unsealed_bytes": salvage.size - end, "stopped_at": stopped}
        return {"format": LIVE_FORMAT, "fingerprint": fp, "key_pinned": bool(expected_fingerprint),
                "export_id": start["export_id"], "chat": chat, "started_at": start.get("started_at"),
                "sealed_at": sealed_at, "state": state, "stop": stop, "pages": pages, "message_count": messages,
                "low": low, "high": high, "files_checked": len(covered) + (len(LIVE_TAIL) if archive else 0),
                "salvaged": salvaged, "producer": start.get("producer"), "meaning": LIVE_MEANING}
    finally:
        if archive is not None:
            archive.close()
JOURNAL_KINDS = ("message.new", "message.snapshot", "message.recovered", "message.edited", "message.deleted",
                 "message.missing_on_recheck", "message.deletion_attributed")


def check_journal_changes(archive, manifest, public):
    summary = manifest.get("journal") if isinstance(manifest.get("journal"), dict) else {}
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True))
    chat_id = (manifest.get("chat") or {}).get("id")
    count, first, previous, messages = 0, None, 0, set()
    with archive.open("journal-changes.jsonl") as stream:
        for line in bounded_lines(stream):
            event = strict_json(line)
            if not isinstance(event, dict) or set(event) != set(FIELDS) | {"hash", "signature"}:
                raise ValueError("Unexpected record in journal-changes.jsonl")
            if type(event["seq"]) is not int or event["seq"] <= previous:
                raise ValueError("journal-changes.jsonl is not in journal order")
            if event["chat_id"] != chat_id or event["kind"] not in JOURNAL_KINDS or type(event["message_id"]) is not int:
                raise ValueError("journal-changes.jsonl holds a record outside this chat's messages")
            calculated = hashlib.sha256(canonical({k: event[k] for k in FIELDS})).hexdigest()
            if event["hash"] != calculated:
                raise ValueError("Changed journal record " + str(event["seq"]) + " in journal-changes.jsonl")
            if not isinstance(event["signature"], str):
                raise ValueError("Unsigned journal record " + str(event["seq"]) + " in journal-changes.jsonl")
            key.verify(base64.b64decode(event["signature"], validate=True), bytes.fromhex(calculated))
            first = event["seq"] if first is None else first
            previous, count = event["seq"], count + 1
            messages.add(event["message_id"])
    if summary.get("records") != count or summary.get("messages") != len(messages):
        raise ValueError("The signed journal summary disagrees with journal-changes.jsonl")
    return {"records": count, "messages": len(messages), "first_seq": first, "last_seq": previous or None}


def verify_chat_export(path, expected_fingerprint=None, max_gib=None):
    with open_archive(path, max_gib=max_gib) as archive:
        names = archive.namelist()
        manifest = read_manifest(archive)
        if not is_format(manifest["format"], "chat-export-v1"):
            raise VerifierTooOld("Unsupported chat export format")
        public = manifest["public_key"]
        fp = fingerprint(public)
        if expected_fingerprint and fp != expected_fingerprint:
            raise ValueError("Public key differs from the independently trusted fingerprint")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
            base64.b64decode(read_member(archive, "manifest.sig"), validate=True), canonical(manifest))
        if set(names) != set(manifest["files"]) | {"manifest.json", "manifest.sig"}:
            raise ValueError("Unexpected or missing bundle members")
        hashing = MemberHashes(archive, path, manifest["files"])

        def hashes_match():
            found = hashing.result()
            for name, digest in manifest["files"].items():
                if found[name] != digest:
                    raise ValueError("File hash mismatch: " + name)
        if not hashing.futures:
            hashes_match()
        try:
            parts = verify_parts(archive, manifest) if manifest.get("parts") else None
            numbers = set()
            attachments = check_attachments(archive, manifest, numbers)
            sums = check_sums(archive, manifest)

            def describes(subject):
                return (subject.get("chat_id") == (manifest.get("chat") or {}).get("id")
                        and subject.get("message_count") == manifest.get("message_count")
                        and subject.get("chat_json_sha256") == manifest["files"].get("chat.json"))
            seal = archive_seal(archive, "chat.html", public) if "chat.html" in manifest["files"] else None
            if seal and not describes(seal["subject"]):
                raise ValueError("The report seal describes a different chat export")
            companions = report_companions(archive, manifest, public, describes)
            ids = check_message_ids(archive, manifest, numbers) if "message-ids.json" in manifest["files"] else None
            journal = (check_journal_changes(archive, manifest, public) if "journal-changes.jsonl" in manifest["files"]
                       else None)
        except Exception:
            if hashing.futures:
                hashes_match()
            raise
        except BaseException:
            hashing.cancel()
            raise
        if hashing.futures:
            hashes_match()
        return {"format": manifest["format"], "fingerprint": fp,
                "message_count": manifest.get("message_count"), "producer": manifest.get("producer"),
                "chat": manifest.get("chat"), "key_pinned": bool(expected_fingerprint), "parts": parts,
                "files_checked": len(manifest["files"]), "chat_json_sha256": manifest["files"].get("chat.json"),
                "attachments": attachments, "sha256sums": sums, "report_seal": seal,
                "report_parts": companions["parts"], "report_pdf": companions["pdf"], "message_ids": ids,
                "journal_changes": journal,
                "case": manifest.get("case") or {}}


COMPARE_MEANING = {
    "number": "Both archives record the same chat, and its message numbers are the same for both sides (one account, "
              "or a channel or supergroup, which numbers messages once for every member), so messages are matched by "
              "their number. Unchanged means equality of the complete saved message record. A difference shows that "
              "the saved records differ, in content or in observation metadata.",
    "content": "The archives come from different chats, from different accounts in a private chat or basic group "
               "(for example both sides of one conversation), or their scope identity is missing. Possible matches use "
               "time, sender, full text and file hash. Unchanged counts identical saved records among these pairs; "
               "differences describe the paired records.",
}


CLOCK_SLACK = 5


def unix_time(row):
    if row.get("date_unixtime") is not None:
        return int(row["date_unixtime"])
    try:
        return int(datetime.fromisoformat(str(row.get("date")).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def chat_rows(path, max_gib=None):
    with open_archive(path, max_gib=max_gib) as archive:
        manifest = read_manifest(archive)
        return manifest, list(chat_messages(archive))


def row_text(row):
    text = row.get("text")
    if isinstance(text, list):
        text = "".join(part if isinstance(part, str) else str(part.get("text", "")) for part in text)
    return text or ""


def row_brief(row):
    return {"id": row.get("id"), "date": row.get("date"), "from": row.get("from"), "from_id": row.get("from_id"),
            "text": row_text(row)[:300], "file_sha256": row.get("file_sha256"), "edited": row.get("edited"),
            "reply_to_message_id": row.get("reply_to_message_id")}


def row_content(row):
    return canonical(row)


def own_numbers(a, b, peer):
    left, right = dict(a), dict(b)
    left.pop("id", None)
    right.pop("id", None)
    reply = left.get("reply_to_message_id")
    if reply is not None and peer.get(reply) == right.get("reply_to_message_id"):
        left["reply_to_message_id"] = right["reply_to_message_id"]
    return left, right


def compare_chat_exports(first, second, first_fingerprint=None, second_fingerprint=None, max_gib=None):
    checked = [verify_chat_export(first, first_fingerprint, max_gib),
               verify_chat_export(second, second_fingerprint, max_gib)]
    (first_manifest, first_rows), (second_manifest, second_rows) = (chat_rows(first, max_gib), chat_rows(second, max_gib))
    def same_identity(name):
        value = (first_manifest.get(name) or {}).get("id")
        other = (second_manifest.get(name) or {}).get("id")
        return type(value) is int and type(other) is int and value != 0 and value == other
    same_chat, same_account = same_identity("chat"), same_identity("account")
    chat_id = (first_manifest.get("chat") or {}).get("id")
    shared = same_chat and (same_account or type(chat_id) is int and chat_id <= -1000000000000)
    method = "number" if shared else "content"
    order = lambda rows: sorted(rows, key=lambda row: (str(row.get("date")), str(row.get("id"))))
    if method == "number":
        def by_number(rows):
            found = {}
            for row in rows:
                number = row.get("id")
                if type(number) is not int or number <= 0:
                    raise ValueError("Invalid message ID in chat comparison")
                if number in found:
                    raise ValueError("Duplicate message ID in chat comparison")
                found[number] = row
            return found
        left, right = by_number(first_rows), by_number(second_rows)
        pairs = [(left[k], right[k]) for k in left.keys() & right.keys()]
        only_first = [left[k] for k in left.keys() - right.keys()]
        only_second = [right[k] for k in right.keys() - left.keys()]
    else:
        def content_key(row):
            return row.get("from_id"), row_text(row), row.get("file_sha256"), row.get("media_type")

        waiting, pairs, only_first = {}, [], []
        only_second = []
        for row in order(second_rows):
            if row.get("type") == "unparsed":
                only_second.append(row)
            else:
                waiting.setdefault(content_key(row), []).append(row)
        for row in order(first_rows):
            if row.get("type") == "unparsed":
                only_first.append(row)
                continue
            candidates = waiting.get(content_key(row), [])
            match = next((c for c in candidates if abs(unix_time(c) - unix_time(row)) <= CLOCK_SLACK), None)
            if match is None:
                only_first.append(row)
            else:
                candidates.remove(match)
                pairs.append((row, match))
        only_second.extend(row for rows in waiting.values() for row in rows)
    peer = {} if shared else {a.get("id"): b.get("id") for a, b in pairs}
    changed = []
    for a, b in pairs:
        left, right = (a, b) if shared else own_numbers(a, b, peer)
        if row_content(left) != row_content(right):
            fields = sorted(k for k in left.keys() | right.keys()
                            if (k in left) != (k in right) or canonical(left.get(k)) != canonical(right.get(k)))
            changed.append({"first": row_brief(a), "second": row_brief(b), "changed_fields": fields})
    return {"format": "tgwitness-chat-comparison-v1", "method": method, "meaning": COMPARE_MEANING[method],
            "numbers_compared": shared,
            "first": {"file": str(first), "fingerprint": checked[0]["fingerprint"], "exported_at": first_manifest.get("exported_at"),
                      "chat_id": (first_manifest.get("chat") or {}).get("id"), "messages": len(first_rows),
                      "key_pinned": checked[0]["key_pinned"]},
            "second": {"file": str(second), "fingerprint": checked[1]["fingerprint"], "exported_at": second_manifest.get("exported_at"),
                       "chat_id": (second_manifest.get("chat") or {}).get("id"), "messages": len(second_rows),
                       "key_pinned": checked[1]["key_pinned"]},
            "only_first": [row_brief(row) for row in order(only_first)],
            "only_second": [row_brief(row) for row in order(only_second)],
            "changed": sorted(changed, key=lambda item: (str(item["first"]["date"]), str(item["first"]["id"]))),
            "matched": len(pairs), "unchanged": len(pairs) - len(changed)}


def print_comparison(result, limit=50):
    import builtins

    def print(*values, **kwargs):
        builtins.print(*(safe_text(v) if isinstance(v, str) else v for v in values), **kwargs)

    first, second = result["first"], result["second"]
    print("Both archives verified. First " + str(first["exported_at"]) + " (" + str(first["messages"]) + " messages, key "
          + first["fingerprint"][:16] + "), second " + str(second["exported_at"]) + " (" + str(second["messages"])
          + " messages, key " + second["fingerprint"][:16] + ").")
    print(result["meaning"])
    for title, name in (("Only in the first archive", "only_first"), ("Only in the second archive", "only_second")):
        rows = result[name]
        print(title + ": " + str(len(rows)))
        for row in rows[:limit]:
            shown = row["text"] or ("file " + str(row["file_sha256"])[:16] if row["file_sha256"] else "")
            print("  #" + str(row["id"]) + " " + str(row["date"]) + " " + str(row["from"] or row["from_id"]) + ": "
                  + " ".join(shown.split())[:120])
    print("Changed: " + str(len(result["changed"])))
    for item in result["changed"][:limit]:
        print("  #" + str(item["first"]["id"]) + ": " + " ".join(item["first"]["text"].split())[:80] + "  ->  "
              + " ".join(item["second"]["text"].split())[:80])
        print("    Fields: " + ", ".join(item["changed_fields"]))
    if result["method"] == "number":
        print("Unchanged: " + str(result["unchanged"]))
    else:
        print("Matched: " + str(result["matched"]) + " (possible correspondence between the two exports)")
    if not (first["key_pinned"] and second["key_pinned"]):
        print("Signer identity is unpinned for at least one archive: compare the fingerprints with copies kept elsewhere.")


def message_id_summary(chat_id, ids):
    holes = missing_ranges(ids)
    return {"chat_id": chat_id, "numbered_per_chat": numbered_per_chat(chat_id),
            "first_id": ids[0] if ids else None, "last_id": ids[-1] if ids else None, "present": len(ids),
            "missing": sum(high - low + 1 for low, high in holes) if numbered_per_chat(chat_id) else None,
            "missing_ranges": [[low, high] for low, high in holes] if numbered_per_chat(chat_id) else []}


def check_message_ids(archive, manifest, numbers=None):
    claimed = strict_json(read_member(archive, "message-ids.json", MAX_JSON_BYTES))
    ids = sorted(numbers if numbers is not None else {m["id"] for m in chat_messages(archive) if type(m.get("id")) is int})
    counted = message_id_summary((manifest.get("chat") or {}).get("id"), ids)
    if {k: claimed.get(k) for k in counted} != counted:
        raise ValueError("message-ids.json disagrees with the messages in chat.json")
    return {k: counted[k] for k in ("first_id", "last_id", "present", "missing")} | {
        "missing_ranges": len(counted["missing_ranges"]), "numbered_per_chat": counted["numbered_per_chat"]}


def handover_proofs(archive, journal, hashes, count, head):
    root, proven, head_proven = hash_bytes(journal.get("merkle_root")), set(), False
    with archive.open("proofs.jsonl") as stream:
        for line in bounded_lines(stream):
            proof = strict_json(line)
            seq = proof.get("seq") if isinstance(proof, dict) else None
            if type(seq) is not int or not 1 <= seq <= count or seq in proven and not proof.get("head"):
                raise ValueError("Malformed Merkle proof in proofs.jsonl")
            if proof.get("head") is True:
                if seq != count:
                    raise ValueError("The journal head proof names another record")
                verify_inclusion(head, count - 1, count, root, proof.get("path"))
                head_proven = True
                continue
            if seq not in hashes:
                raise ValueError("A Merkle proof names a record that is not in this extract: " + str(seq))
            verify_inclusion(hashes[seq], seq - 1, count, root, proof.get("path"))
            proven.add(seq)
    if proven != set(hashes) or not head_proven:
        raise ValueError("Every record and the journal head need a Merkle proof")
    return len(proven)


def handover_range(records, chosen):
    if not chosen:
        return None
    chat, low, high = chosen
    numbers = sorted({r["message_id"] for r in records if r["chat_id"] == chat and type(r["message_id"]) is int
                      and low <= r["message_id"] <= high})
    if not numbers:
        raise ValueError("No record of chat " + str(chat) + " with message numbers " + str(low) + "-" + str(high)
                         + " is in this extract")
    return {"chat_id": chat, "from": low, "to": high, "messages": len(numbers), "absent": high - low + 1 - len(numbers),
            "message_ids": numbers[:1000],
            "records": sum(1 for r in records if r["chat_id"] == chat and type(r["message_id"]) is int
                           and low <= r["message_id"] <= high)}


def verify_handover(path, expected_fingerprint=None, chosen=None):
    with open_archive(path) as archive:
        names = archive.namelist()
        manifest = read_manifest(archive)
        if not is_format(manifest["format"], "handover-v1"):
            raise VerifierTooOld("Unsupported handover format")
        public = manifest["public_key"]
        fp = fingerprint(public)
        if expected_fingerprint and fp != expected_fingerprint:
            raise ValueError("Public key differs from the independently trusted fingerprint")
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True))
        key.verify(base64.b64decode(read_member(archive, "manifest.sig"), validate=True), canonical(manifest))
        files = manifest["files"]
        if set(names) != set(files) | {"manifest.json", "manifest.sig"}:
            raise ValueError("Unexpected or missing bundle members")
        for name, digest in files.items():
            if member_digest(archive, name) != digest:
                raise ValueError("File hash mismatch: " + name)
            if name.startswith("media/") and name[len("media/"):] != digest:
                raise ValueError("Attachment name differs from its SHA-256: " + name)
        sums = check_sums(archive, manifest)
        journal = manifest["journal"]
        count, head = journal["event_count"], journal["head_hash"]
        if type(count) is not int or count < 1 or not re.fullmatch(r"[0-9a-f]{64}", str(head)):
            raise ValueError("Malformed journal boundary")
        key.verify(base64.b64decode(journal["head_signature"], validate=True), bytes.fromhex(head))
        counts, previous, referenced, hashes, located = {"unchanged": 0, "minimised": 0}, None, set(), {}, []
        with archive.open("records.jsonl") as stream:
            for line in bounded_lines(stream):
                record = strict_json(line)
                minimised = record.get("minimised")
                if set(record) != set(FIELDS) | {"hash", "signature"} | ({"minimised"} if "minimised" in record else set()):
                    raise ValueError("Unexpected or missing fields at record " + str(record.get("seq")))
                seq = record["seq"]
                if type(seq) is not int or not 1 <= seq <= count or (previous and seq <= previous["seq"]):
                    raise ValueError("Records out of journal order at record " + str(seq))
                if not re.fullmatch(r"[0-9a-f]{64}", str(record["hash"])):
                    raise ValueError("Malformed hash at record " + str(seq))
                if minimised is None:
                    if hashlib.sha256(canonical({k: record[k] for k in FIELDS})).hexdigest() != record["hash"]:
                        raise ValueError("Changed content at record " + str(seq))
                    if previous and previous["seq"] == seq - 1 and record["previous_hash"] != previous["hash"]:
                        raise ValueError("Broken hash chain at record " + str(seq))
                    counts["unchanged"] += 1
                else:
                    if not isinstance(minimised, list) or not minimised or not all(isinstance(x, str) for x in minimised):
                        raise ValueError("A minimised record must name what was withheld: record " + str(seq))
                    counts["minimised"] += 1
                key.verify(base64.b64decode(record["signature"], validate=True), bytes.fromhex(record["hash"]))
                if seq == count and record["hash"] != head:
                    raise ValueError("The last record differs from the journal head")
                if record["kind"] in ("media.saved", "actor.avatar_saved", "secret_chat.file", "webapp.file"):
                    digest = (record["payload"] or {}).get("media_sha256")
                    if "media/" + str(digest) in files:
                        referenced.add("media/" + digest)
                hashes[seq] = record["hash"]
                located.append({"chat_id": record["chat_id"], "message_id": record["message_id"]})
                previous = record
        if counts != {k: manifest["counts"].get(k) for k in counts}:
            raise ValueError("Record counts differ from the signed manifest")
        if {name for name in files if name.startswith("media/")} - referenced:
            raise ValueError("The extract carries an attachment no record refers to")
        if "proofs.jsonl" in files:
            proven = handover_proofs(archive, journal, hashes, count, head)
        elif "merkle_root" in journal:
            raise ValueError("The extract names a Merkle root but carries no proofs")
        else:
            proven = None
        selected = handover_range(located, chosen)
        def describes(subject):
            return subject.get("records_sha256") == files.get("records.jsonl") and subject.get("head_hash") == head
        seal = archive_seal(archive, "report.html", public) if "report.html" in files else None
        if seal and not describes(seal["subject"]):
            raise ValueError("The report seal describes a different extract")
        companions = report_companions(archive, manifest, public, describes)
        board_disclosure = verify_board_disclosure(archive, manifest)
    return {"format": manifest["format"], "fingerprint": fp, "key_pinned": bool(expected_fingerprint),
            "board_disclosure": board_disclosure,
            "purpose": manifest.get("purpose"), "records_unchanged": counts["unchanged"],
            "records_minimised": counts["minimised"], "records_left_out": manifest["counts"].get("left_out"),
            "journal_events": count, "head_hash": head, "attachments": len(referenced),
            "records_proven": proven, "merkle_root": journal.get("merkle_root") if proven is not None else None,
            "range": selected,
            "files_checked": len(files), "sha256sums": sums, "report_seal": seal,
            "report_json": companions["json"], "report_parts": companions["parts"], "report_pdf": companions["pdf"],
            "case": manifest.get("case") or {}, "producer": manifest.get("producer")}


GAP_FORMAT = "tgwitness-message-gaps-v1"
SHARED_KINDS = ("private", "bot", "group")
NUMBERED_KINDS = ("supergroup", "channel")
GAP_BANDWIDTH = 900
GAP_NEIGHBORS = 120
GAP_HORIZON = 6 * 3600
GAP_UNKNOWN_SHARE = 0.05
GAP_OUT_OF_SCOPE_SHARE = 1.0
GAP_UNKNOWN_FLOOR = 0.05
GAP_PROVEN_WEIGHT = 1.0
GAP_HIGH, GAP_MEDIUM = 0.85, 0.65
GAP_EXAMPLES = 100
GAP_TOLERANCE = 0.011
CHANNEL_BASE = -1000000000000
GAP_MEANING = ("Private chats, bots and basic groups share one message number sequence for the account; a number absent "
               "between two exported messages belonged to a message this export does not hold. Its chat is proven when an "
               "exported reply or pin names it, otherwise estimated from which chats were active in the time between its "
               "neighbours. Channels and supergroups number their messages per chat.")


def gap_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return None if parsed.tzinfo is None else int(parsed.timestamp())


def gap_peer(value):
    if not isinstance(value, dict):
        return None
    for name, field, sign, base in (("PeerUser", "user_id", 1, 0), ("PeerChat", "chat_id", -1, 0),
                                    ("PeerChannel", "channel_id", -1, CHANNEL_BASE)):
        if value.get("_") == name and type(value.get(field)) is int and value[field] > 0:
            return base + sign * value[field]
    return None


def gap_shared(chat_id):
    return type(chat_id) is int and chat_id != 0 and chat_id > CHANNEL_BASE


def gap_scope(options, inventory, done=None):
    reasons = set()
    kinds = options.get("chat_kinds")
    if isinstance(kinds, list) and not set(SHARED_KINDS) <= set(kinds):
        reasons.add("chat_kinds")
    categories = options.get("chat_categories")
    if isinstance(categories, list) and not {"personal", "bots", "private_groups"} <= set(categories):
        reasons.add("chat_kinds")
    if options.get("own_only_categories"):
        reasons.add("own_messages_only")
    for key, reason in (("chat_ids", "chat_ids"), ("sender_ids", "sender_filter"), ("text_contains", "text_filter"),
                        ("own_messages_only", "own_messages_only")):
        if options.get(key):
            reasons.add(reason)
    if options.get("include_archived") is False:
        reasons.add("archived_excluded")
    chats = inventory.get("chats") if isinstance(inventory.get("chats"), list) else []
    if any(isinstance(chat, dict) and chat.get("kind") in SHARED_KINDS and chat.get("selected") is not True for chat in chats):
        reasons.add("unselected_chats")
    if inventory.get("discovery_complete") is not True:
        reasons.add("inventory_incomplete")
    if done is not None:
        tasks = [task for task in inventory.get("tasks", ()) if isinstance(task, dict) and task.get("category") == "messages"]
        for chat in chats:
            if isinstance(chat, dict) and chat.get("kind") in SHARED_KINDS and chat.get("selected") is True:
                pages = [task for task in tasks if task.get("chat_id") == chat.get("id")]
                if not pages or any(task.get("id") not in done for task in pages):
                    reasons.add("shared_history_incomplete")
        if any(task.get("own_only") is True and not (isinstance(task.get("chat_id"), int) and task["chat_id"] <= CHANNEL_BASE)
               for task in tasks):
            reasons.add("own_messages_only")
    return {"complete": not reasons, "reasons": sorted(reasons), "from_utc": options.get("from_utc"),
            "to_utc": options.get("to_utc")}


def gap_kernel(at, start, end):
    width = GAP_BANDWIDTH
    if end - start < 1:
        return math.exp(-abs(at - start) / width)
    if at <= start:
        total = width * (math.exp(-(start - at) / width) - math.exp(-(end - at) / width))
    elif at >= end:
        total = width * (math.exp(-(at - end) / width) - math.exp(-(at - start) / width))
    else:
        total = width * (2 - math.exp(-(at - start) / width) - math.exp(-(end - at) / width))
    return total / (end - start)


class MessageGaps:
    def __init__(self, scope):
        self.scope = scope
        self.kinds, self.ids, self.times = {}, {}, {}
        self.references = array("q")
        self.undated = 0
        self.borderline = set()

    def add(self, chat_id, kind, record):
        number = record.get("id")
        if (type(chat_id) is not int or type(number) is not int or number < 1
                or kind not in SHARED_KINDS and kind not in NUMBERED_KINDS):
            return
        at = gap_time(record.get("date"))
        if at is None:
            self.undated += 1
        self.kinds.setdefault(chat_id, kind)
        self.ids.setdefault(chat_id, array("q")).append(number)
        self.times.setdefault(chat_id, array("q")).append(-1 if at is None else at)
        reply = record.get("reply_to")
        if kind not in SHARED_KINDS or not isinstance(reply, dict):
            return
        target = reply.get("reply_to_msg_id")
        if type(target) is not int or target < 1:
            return
        owner = chat_id if reply.get("reply_to_peer_id") is None else gap_peer(reply.get("reply_to_peer_id"))
        if gap_shared(owner):
            self.references.extend((target, owner, chat_id, number, 1 if record.get("_") == "MessageService" else 0))

    def ordered(self, chat_id):
        ids, times = self.ids[chat_id], self.times[chat_id]
        if all(ids[i] > ids[i + 1] for i in range(len(ids) - 1)):
            for i in range(len(ids) - 1, -1, -1):
                yield ids[i], times[i]
        else:
            yield from sorted(zip(ids, times))

    def tagged(self, chat_id):
        for number, at in self.ordered(chat_id):
            yield number, at, chat_id

    def result(self, legacy=False):
        self.borderline = set()
        shared = sorted(chat for chat, kind in self.kinds.items() if kind in SHARED_KINDS)
        ids, times, owners = array("q"), array("q"), array("q")
        conflicts, inversions = {"count": 0, "examples": []}, {"count": 0, "examples": []}
        dated = -1
        for number, at, chat in heapq.merge(*(self.tagged(chat) for chat in shared)):
            if ids and number == ids[-1]:
                conflicts["count"] += 1
                if len(conflicts["examples"]) < GAP_EXAMPLES:
                    conflicts["examples"].append([number, owners[-1], chat])
                continue
            if at >= 0:
                if dated >= 0 and at < dated - 60:
                    inversions["count"] += 1
                    if len(inversions["examples"]) < GAP_EXAMPLES:
                        inversions["examples"].append([number, at, dated])
                dated = max(dated, at)
            ids.append(number)
            times.append(at)
            owners.append(chat)
        proven, claims = self.proven(ids, legacy)
        conflicts["count"] += claims["count"]
        conflicts["examples"] = (conflicts["examples"] + claims["examples"])[:GAP_EXAMPLES]
        gaps, by_chat, outside = self.attribute(ids, times, owners, proven, legacy)
        for chat in shared:
            by_chat.setdefault(chat, {"messages": 0, "proven": 0, "expected": 0.0, "high": 0})["messages"] = len(self.ids[chat])
        first = ids[0] if ids else None
        below = [list(item) for target, item in sorted(proven.items()) if first is not None and target < first]
        dated_times = [at for at in times if at >= 0]
        return {
            "format": GAP_FORMAT,
            "method": {"bandwidth_seconds": GAP_BANDWIDTH, "neighbors": GAP_NEIGHBORS, "horizon_seconds": GAP_HORIZON,
                       "unknown_share": GAP_UNKNOWN_SHARE, "out_of_scope_share": GAP_OUT_OF_SCOPE_SHARE,
                       "unknown_floor": GAP_UNKNOWN_FLOOR, "unknown_floor_run_factor": "1+log2(count)",
                       "proven_weight": GAP_PROVEN_WEIGHT,
                       "high": GAP_HIGH, "medium": GAP_MEDIUM},
            "meaning": GAP_MEANING,
            "scope": self.scope,
            "shared": {
                "chats": len(shared), "messages": len(ids), "undated": self.undated,
                "first_id": first, "last_id": ids[-1] if ids else None,
                "first_at": min(dated_times) if dated_times else None, "last_at": max(dated_times) if dated_times else None,
                "absent": sum(gap["count"] for gap in gaps), "runs": len(gaps), "below_first": first - 1 if first else 0,
                "proven": sum(len(gap["proven"]) for gap in gaps), "below_first_proven": below,
                "conflicts": conflicts, "time_inversions": inversions,
                "by_chat": [[chat, item["messages"], item["proven"], round(item["expected"], 2), item["high"]]
                            for chat, item in sorted(by_chat.items())],
                "not_in_export": {"expected": round(outside, 2)},
                "gaps": gaps,
            },
            "chats": self.numbered(),
        }

    def proven(self, ids, legacy=False):
        refs, found, claims = self.references, {}, {"count": 0, "examples": []}
        disputed = set()
        entries = sorted(tuple(refs[i:i + 5]) for i in range(0, len(refs), 5))
        for target, owner, source_chat, source_id, relation in entries:
            position = bisect.bisect_left(ids, target)
            if position < len(ids) and ids[position] == target or ids and target > ids[-1]:
                continue
            if target in found:
                if found[target][1] != owner:
                    disputed.add(target)
                    claims["count"] += 1
                    if len(claims["examples"]) < GAP_EXAMPLES:
                        claims["examples"].append([target, found[target][1], owner])
                continue
            found[target] = (target, owner, source_chat, source_id, relation)
        if not legacy:
            for target in disputed:
                del found[target]
        return found, claims

    def attribute(self, ids, times, owners, proven, legacy=False):
        gaps, by_chat, outside = [], {}, 0.0
        share = GAP_UNKNOWN_SHARE if self.scope.get("complete") else GAP_OUT_OF_SCOPE_SHARE
        targets = sorted(proven)
        for right in range(1, len(ids)):
            left = right - 1
            if ids[right] - ids[left] < 2:
                continue
            low, high = ids[left] + 1, ids[right] - 1
            start, end = self.edge(times, left, -1), self.edge(times, right, 1)
            if start is None:
                start = end
            if end is None:
                end = start
            if start is None:
                start = end = 0
            if end < start:
                start, end = end, start
            scores = {}
            for index in range(left, max(-1, left - GAP_NEIGHBORS), -1):
                at = times[index]
                if at < 0:
                    continue
                if at < start - GAP_HORIZON:
                    break
                scores[owners[index]] = scores.get(owners[index], 0.0) + gap_kernel(at, start, end)
            for index in range(right, min(len(ids), right + GAP_NEIGHBORS)):
                at = times[index]
                if at < 0:
                    continue
                if at > end + GAP_HORIZON:
                    break
                scores[owners[index]] = scores.get(owners[index], 0.0) + gap_kernel(at, start, end)
            inside = [list(proven[target]) for target in
                      targets[bisect.bisect_left(targets, low):bisect.bisect_right(targets, high)]]
            for item in inside:
                scores[item[1]] = scores.get(item[1], 0.0) + GAP_PROVEN_WEIGHT
                by_chat.setdefault(item[1], {"messages": 0, "proven": 0, "expected": 0.0, "high": 0})["proven"] += 1
            count = high - low + 1
            unproven = count - len(inside)
            known = sum(scores.values())
            other = share * known + GAP_UNKNOWN_FLOOR * (1 + math.log2(count))
            whole = known + other
            ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
            best_chat, best = (ranked[0][0], ranked[0][1] / whole) if ranked else (None, 0.0)
            top, level = (best_chat, best) if best >= other / whole else (None, other / whole)
            if not legacy and unproven == 0 and len({item[1] for item in inside}) > 1:
                top = None
            confidence = ("proven" if unproven == 0 else "high" if level >= GAP_HIGH else
                          "medium" if level >= GAP_MEDIUM else "low")
            second = ranked[1][1] / whole if len(ranked) > 1 else 0.0
            if (unproven and (min(abs(level - GAP_HIGH), abs(level - GAP_MEDIUM)) <= GAP_TOLERANCE
                              or abs(best - other / whole) <= GAP_TOLERANCE or best - second <= GAP_TOLERANCE)):
                self.borderline.add(len(gaps))
            for chat, score in ranked:
                item = by_chat.setdefault(chat, {"messages": 0, "proven": 0, "expected": 0.0, "high": 0})
                item["expected"] += unproven * score / whole
            outside += unproven * other / whole
            if top is not None and confidence in ("high", "proven"):
                by_chat[top]["high"] += 1
            gaps.append({"from": low, "to": high, "count": count,
                         "after": [ids[left], owners[left], times[left]], "before": [ids[right], owners[right], times[right]],
                         "proven": inside, "likely": [[chat, round(score / whole, 3)] for chat, score in ranked[:3]
                                                      if score / whole >= 0.0005],
                         "other": round(other / whole, 3), "top": top, "confidence": confidence})
        return gaps, by_chat, outside

    @staticmethod
    def edge(times, index, step):
        while 0 <= index < len(times):
            if times[index] >= 0:
                return times[index]
            index += step
        return None

    def numbered(self):
        result = []
        for chat in sorted(chat for chat, kind in self.kinds.items() if kind in NUMBERED_KINDS):
            pairs, ranges, absent, repeated = [], [], 0, 0
            for number, at in self.ordered(chat):
                if pairs and number == pairs[-1][0]:
                    repeated += 1
                    continue
                if pairs and number - pairs[-1][0] > 1:
                    ranges.append([pairs[-1][0] + 1, number - 1, pairs[-1][1], at])
                    absent += number - pairs[-1][0] - 1
                pairs.append((number, at))
            result.append({"chat": chat, "kind": self.kinds[chat], "first": pairs[0][0], "last": pairs[-1][0],
                           "present": len(pairs), "absent": absent, "below_first": pairs[0][0] - 1,
                           "repeated": repeated, "ranges": ranges})
        return result


def gap_values_match(declared, computed):
    if isinstance(computed, dict):
        return isinstance(declared, dict) and declared.keys() == computed.keys() and all(
            gap_values_match(declared[key], computed[key]) for key in computed)
    if isinstance(computed, list):
        return isinstance(declared, list) and len(declared) == len(computed) and all(
            gap_values_match(a, b) for a, b in zip(declared, computed))
    if type(computed) is float or type(declared) is float:
        return (type(declared) in (int, float) and type(computed) in (int, float)
                and abs(declared - computed) <= max(GAP_TOLERANCE, abs(computed) * 0.001))
    return type(declared) is type(computed) and declared == computed


def gap_entry_matches(declared, computed, borderline):
    if not isinstance(declared, dict) or declared.keys() != computed.keys():
        return False
    borderline = borderline and computed.get("confidence") != "proven"
    for key in computed:
        if key == "likely":
            if not isinstance(declared[key], list) or any(not isinstance(item, list) or len(item) != 2 for item in declared[key]):
                return False
            ours, theirs = dict((chat, value) for chat, value in computed[key]), dict(
                (chat, value) for chat, value in declared[key])
            for chat in set(ours) | set(theirs):
                if chat not in ours or chat not in theirs:
                    if not borderline or max(ours.get(chat, 0.0), theirs.get(chat, 0.0)) > 2 * GAP_TOLERANCE:
                        return False
                elif not gap_values_match(theirs[chat], ours[chat]):
                    return False
        elif key in ("top", "confidence"):
            if declared[key] != computed[key] and not borderline:
                return False
        elif not gap_values_match(declared[key], computed[key]):
            return False
    return True


def gaps_match(declared, computed, borderline):
    if not isinstance(declared, dict) or declared.keys() != computed.keys():
        return False
    for key in computed:
        if key == "shared":
            ours, theirs = computed[key], declared[key]
            if not isinstance(theirs, dict) or theirs.keys() != ours.keys():
                return False
            for field in ours:
                if field == "gaps":
                    if (not isinstance(theirs[field], list) or len(theirs[field]) != len(ours[field])
                            or not all(gap_entry_matches(a, b, index in borderline)
                                       for index, (a, b) in enumerate(zip(theirs[field], ours[field])))):
                        return False
                elif field == "by_chat":
                    if (not isinstance(theirs[field], list) or len(theirs[field]) != len(ours[field])
                            or not all(isinstance(a, list) and len(a) == 5 and a[:3] == b[:3]
                                       and gap_values_match(a[3], b[3]) and (a[4] == b[4] or borderline)
                                       for a, b in zip(theirs[field], ours[field]))):
                        return False
                elif not gap_values_match(theirs[field], ours[field]):
                    return False
        elif not gap_values_match(declared[key], computed[key]):
            return False
    return True


def gap_lines(result):
    shared = result["shared"]
    lines = []
    if shared["messages"]:
        counts = {}
        for gap in shared["gaps"]:
            counts[gap["confidence"]] = counts.get(gap["confidence"], 0) + 1
        lines.append("Private chats, bots and basic groups: " + str(shared["absent"]) + " message number(s) absent in "
                     + str(shared["runs"]) + " run(s) between " + str(shared["first_id"]) + " and " + str(shared["last_id"])
                     + "; chat proven by a reply or pin for " + str(shared["proven"]) + ", estimated for the rest ("
                     + ", ".join(key + " " + str(counts[key]) for key in ("proven", "high", "medium", "low") if key in counts)
                     + ").")
        if shared["conflicts"]["count"] or shared["time_inversions"]["count"]:
            lines.append("Number sequence anomalies: " + str(shared["conflicts"]["count"]) + " conflicting claim(s), "
                         + str(shared["time_inversions"]["count"]) + " time inversion(s).")
    numbered = [chat for chat in result["chats"] if chat["absent"]]
    if result["chats"]:
        lines.append("Channels and supergroups: " + str(sum(chat["absent"] for chat in result["chats"]))
                     + " message number(s) absent in " + str(len(numbered)) + " of " + str(len(result["chats"])) + " chat(s).")
    if not result["scope"]["complete"]:
        lines.append("The export scope is limited (" + ", ".join(result["scope"]["reasons"])
                     + "); absent numbers include messages outside it.")
    return lines
def check_attachments(archive, manifest, numbers=None):
    files = manifest["files"]
    for name, digest in files.items():
        if name.startswith("media/") and name[len("media/"):] != digest:
            raise ValueError("Attachment name differs from its SHA-256: " + name)
    referenced, hash_files, count, numbers = 0, set(), 0, set() if numbers is None else numbers
    for message in chat_messages(archive):
        count += 1
        number = message.get("id")
        if type(number) is int:
            if number in numbers:
                raise ValueError("Duplicate message ID in chat.json: " + str(number))
            numbers.add(number)
        if message.get("server_hashes") is not None:
            hashes = message["server_hashes"]
            validate_server_hashes(hashes)
            digest = hashlib.sha256(canonical(hashes)).hexdigest()
            name = "hashes/" + digest + ".json"
            if (message.get("file_hash_sha256") != digest or files.get(name) != digest or message.get("file")
                    or message.get("file_status") == "hashes_only" and hashes["status"] != "complete"):
                raise ValueError("Chat file-hash reference or completeness mismatch")
            hash_files.add(name)
        name = message.get("file")
        if name is None:
            continue
        if not isinstance(name, str) or files.get(name) is None or files[name] != message.get("file_sha256"):
            raise ValueError("Message #" + str(message.get("id")) + " names an attachment missing from the archive")
        referenced += 1
    if {name for name in files if name.startswith("hashes/")} != hash_files:
        raise ValueError("Unreferenced chat file-hash manifest")
    if type(manifest.get("message_count")) is not int or manifest["message_count"] != count:
        raise ValueError("Chat message count differs from the signed manifest")
    return referenced


def chat_messages(archive):
    with archive.open("chat.json") as stream:
        inside, header, header_bytes, separator = False, [], 0, None
        lines = iter(bounded_lines(io.TextIOWrapper(stream, encoding="utf-8")))
        for raw in lines:
            line = raw.strip()
            if not inside:
                if line == '"messages": [':
                    json.loads("".join(header) + '"messages": []}')
                    inside = True
                else:
                    header_bytes += len(raw.encode("utf-8"))
                    if header_bytes > MAX_JSON_BYTES:
                        raise ValueError("Chat header exceeds the verification limit")
                    header.append(raw)
                continue
            if line.startswith("]"):
                if separator:
                    raise ValueError("Trailing comma after chat message")
                tail = "".join(line.split())
                for rest in lines:
                    tail += "".join(rest.split())
                    if len(tail) > 2:
                        raise ValueError("Unexpected data after chat messages")
                if tail != "]}":
                    raise ValueError("Invalid chat messages terminator")
                return
            if not line:
                continue
            if separator is False:
                raise ValueError("Missing comma between chat messages")
            separator = line.endswith(",")
            message = strict_json(line.removesuffix(","))
            if not isinstance(message, dict):
                raise ValueError("Chat message must be an object")
            yield message
        raise ValueError("Missing or unsupported chat messages array")


def verify_parts(archive, manifest):
    ranges = []
    for part in manifest["parts"]:
        statement = part["statement"]
        if not is_format(statement.get("format"), "chat-part-v1") or statement["chat_id"] != manifest["chat"]["id"]:
            raise ValueError("Part statement does not belong to this chat export")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(statement["fetched_by_public_key"], validate=True)).verify(
            base64.b64decode(part["signature"], validate=True), canonical(statement))
        for item in statement["ranges"]:
            ranges.append((item["low"], item["high"], item, statement))
    ranges.sort(key=lambda r: r[0])
    for before, after in zip(ranges, ranges[1:]):
        if after[0] <= before[1]:
            raise ValueError("Signed ranges overlap")
    lows = [r[0] for r in ranges]
    hashes, counts = [hashlib.sha256() for _ in ranges], [0] * len(ranges)
    for message in chat_messages(archive):
        i = bisect.bisect_right(lows, message["id"]) - 1
        if i < 0 or message["id"] > ranges[i][1]:
            raise ValueError("Message #" + str(message["id"]) + " is outside every signed range")
        hashes[i].update(canonical(message) + b"\n")
        counts[i] += 1
    accounts = {}
    for (low, high, item, statement), digest, count in zip(ranges, hashes, counts):
        if count != item["count"] or digest.hexdigest() != item["sha256"]:
            raise ValueError("Messages " + str(low) + "-" + str(high) + " differ from what the account signed")
        key = statement["fetched_by_public_key"]
        summary = accounts.setdefault(key, {"account_id": statement["account_id"], "fingerprint": fingerprint(key),
                                            "ranges": 0, "messages": 0})
        summary["ranges"] += 1
        summary["messages"] += count
    return list(accounts.values())


def export_category(kind, username):
    if kind == "private":
        return "personal"
    if kind == "bot":
        return "bots"
    if kind in ("group", "supergroup"):
        return "public_groups" if username else "private_groups"
    return "public_channels" if username else "private_channels"


def account_export_integer(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError("Invalid account export " + name)
    return value

def account_export_digest(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Invalid account export " + name)
    return value

def account_export_timestamp(value, name):
    if not isinstance(value, str):
        raise ValueError("Invalid account export " + name)
    parsed = parse_time(value)
    if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
        raise ValueError("Account export times must have an explicit UTC offset: " + name)
    return parsed

class AccountExportCheck:
    def __init__(self, archive, expected_fingerprint):
        self.archive = archive
        self.expected_fingerprint = expected_fingerprint

    def verify_manifest(self):
        names = self.archive.namelist()
        self.manifest = read_manifest(self.archive)
        if self.manifest.get("format") != "tgwitness-account-export-v1":
            raise VerifierTooOld("Unsupported account export format")
        self.public = self.manifest["public_key"]
        self.fp = fingerprint(self.public)
        if self.manifest.get("fingerprint") != self.fp:
            raise ValueError("Account export fingerprint does not match the signing key")
        if self.expected_fingerprint and self.fp != self.expected_fingerprint:
            raise ValueError("Public key differs from the independently trusted fingerprint")
        self.key = Ed25519PublicKey.from_public_bytes(base64.b64decode(self.public, validate=True))
        self.key.verify(base64.b64decode(read_member(self.archive, "manifest.sig"), validate=True), canonical(self.manifest))
        self.files = self.manifest["files"]
        if not isinstance(self.files, dict) or set(names) != set(self.files) | {"manifest.json", "manifest.sig"}:
            raise ValueError("Unexpected or missing account export members")
        for name, checksum in self.files.items():
            if (not name or "\\" in name or ":" in name or name.startswith("/")
                    or any(part in ("", ".", "..") for part in name.split("/"))):
                raise ValueError("Unsafe account export member name")
            if member_digest(self.archive, name) != account_export_digest(checksum, "file hash"):
                raise ValueError("File hash mismatch: " + name)
        for required in ("job.json", "inventory.json", "SHA256SUMS", "verify.py", "README.txt"):
            if required not in self.files:
                raise ValueError("Missing account export member: " + required)
        self.sums = check_sums(self.archive, self.manifest)
        self.account_id = account_export_integer(self.manifest["account_id"], "account ID", 1)
        self.job_id = self.manifest["job_id"]
        if not isinstance(self.job_id, str) or not self.job_id:
            raise ValueError("Invalid account export job ID")
        self.options = self.manifest["options"]
        if not isinstance(self.options, dict):
            raise ValueError("Invalid account export options")
        self.options_hash = hashlib.sha256(canonical(self.options)).hexdigest()
        if account_export_digest(self.manifest["options_sha256"], "options hash") != self.options_hash:
            raise ValueError("Account export options hash mismatch")


    def signed(self, name, kind):
        envelope = strict_json(read_member(self.archive, name))
        statement = envelope["statement"]
        if (statement.get("format") != "tgwitness-account-export-" + kind + "-v1"
                or statement.get("public_key") != self.public or statement.get("job_id") != self.job_id
                or type(statement.get("account_id")) is not int or statement["account_id"] != self.account_id
                or statement.get("options_sha256") != self.options_hash):
            raise ValueError("Account export signed identity/options mismatch: " + name)
        self.key.verify(base64.b64decode(envelope["signature"], validate=True), canonical(statement))
        return statement, hashlib.sha256(canonical(envelope)).hexdigest()


    def verify_inventory(self):
        job, _ = self.signed("job.json", "job")
        if job.get("options") != self.options or job.get("created_at") != self.manifest.get("created_at"):
            raise ValueError("Account export job does not match the manifest")
        account_export_timestamp(job["created_at"], "created_at")
        account_export_timestamp(self.manifest["completed_at"], "completed_at")
        self.inventory, self.inventory_hash = self.signed("inventory.json", "inventory")
        if self.inventory_hash != account_export_digest(self.manifest["inventory_sha256"], "inventory hash"):
            raise ValueError("Account export inventory hash mismatch")
        account_export_timestamp(self.inventory["observed_at"], "inventory observed_at")
        if (type(self.inventory.get("discovery_complete")) is not bool or not isinstance(self.inventory.get("gaps"), list)
                or any(not isinstance(gap, str) for gap in self.inventory["gaps"])):
            raise ValueError("Invalid account export discovery coverage")
        if not isinstance(self.inventory.get("chats"), list) or not isinstance(self.inventory.get("tasks"), list):
            raise ValueError("Invalid account export task inventory")
        self.tasks = {}
        self.chats = {}
        for chat in self.inventory["chats"]:
            cid = chat.get("id")
            if type(cid) is not int or not cid or cid in self.chats or type(chat.get("selected")) is not bool:
                raise ValueError("Invalid or duplicate account export inventory chat")
            if chat["selected"]:
                if self.options.get("chat_ids") and cid not in self.options["chat_ids"]:
                    raise ValueError("Account export selected a chat outside its frozen options")
                if self.options.get("chat_kinds") is not None and chat.get("kind") not in self.options["chat_kinds"]:
                    raise ValueError("Account export selected a chat kind outside its frozen options")
                categories = self.options.get("chat_categories")
                if categories is not None and export_category(chat.get("kind"), chat.get("username")) not in categories:
                    raise ValueError("Account export selected a chat category outside its frozen options")
                if self.options.get("include_archived") is False and chat.get("archived"):
                    raise ValueError("Account export selected an excluded archived chat")
            self.chats[cid] = chat
        metadata_categories = {"profile", "contacts", "sessions", "profile_photos", "stories", "other_data", "avatars"}
        for task in self.inventory["tasks"]:
            task_id, category = task["id"], task["category"]
            if not isinstance(task_id, str) or not task_id or task_id in self.tasks:
                raise ValueError("Duplicate or invalid account export task ID")
            account_export_integer(task["cursor_start"], "initial cursor")
            if category == "messages":
                if type(task.get("chat_id")) is not int or task["chat_id"] == 0:
                    raise ValueError("Invalid message task chat ID")
                if task["chat_id"] not in self.chats or not self.chats[task["chat_id"]]["selected"]:
                    raise ValueError("Account export message task is outside the selected inventory")
                newest = account_export_integer(task["newest_message_id"], "newest message ID")
                if task["cursor_start"] != newest + 1 or type(task.get("own_only")) is not bool:
                    raise ValueError("Invalid message task boundary")
                chat = self.chats[task["chat_id"]]
                if (export_category(chat.get("kind"), chat.get("username")) in (self.options.get("own_only_categories") or ())
                        and task["own_only"] is not True):
                    raise ValueError("Account export read all messages in a category limited to own messages")
            elif category not in metadata_categories or task.get("chat_id") is not None:
                raise ValueError("Invalid account export task category")
            self.tasks[task_id] = {"statement": task, "cursor": task["cursor_start"], "terminal": False, "ok": True}

        self.inventory_omissions = ["Selected chat has no history task: " + str(cid) for cid, chat in self.chats.items()
                               if chat["selected"] and not any(t["statement"].get("chat_id") == cid for t in self.tasks.values())]
        category_options = {"profile": "include_profile", "contacts": "include_contacts",
                            "sessions": "include_session_metadata", "profile_photos": "include_profile_photos",
                            "stories": "include_stories", "other_data": "include_other_data", "avatars": "include_avatars"}
        for category, option in category_options.items():
            present = any(t["statement"]["category"] == category for t in self.tasks.values())
            if self.options.get(option) is True and not present:
                self.inventory_omissions.append("Selected category has no acquisition task: " + category)
            if self.options.get(option) is False and present:
                raise ValueError("Account export task is excluded by its frozen options")


    def verify_pages(self, temporary):
        self.receipts = []
        for name in self.files:
            if name.startswith("receipts/"):
                found = re.fullmatch(r"receipts/(\d+)\.json", name)
                if not found:
                    raise ValueError("Unexpected account export receipt name")
                self.receipts.append((int(found[1]), name))
        self.receipts.sort()
        self.counts = dict.fromkeys(("records", "messages", "media_saved", "media_skipped", "bytes_saved"), 0)
        self.media_hashed = 0
        self.hash_manifests, self.hash_index = set(), hashlib.sha256()
        seen = sqlite3.connect(Path(temporary) / "seen.sqlite3")
        seen.execute("CREATE TABLE messages (chat INTEGER, id INTEGER, PRIMARY KEY (chat, id)) WITHOUT ROWID")
        self.data_files, self.media_files, self.failed_attachments, self.failed_pages, self.messages_seen = set(), set(), 0, 0, 0
        self.previous = "0" * 64
        self.gaps = MessageGaps(gap_scope(self.options, self.inventory))
        self.since = account_export_timestamp(self.options["from_utc"], "from_utc") if self.options.get("from_utc") else None
        self.until = account_export_timestamp(self.options["to_utc"], "to_utc") if self.options.get("to_utc") else None
        try:
            for seq, (number, name) in enumerate(self.receipts, 1):
                self.verify_page(seq, number, name, seen)
        finally:
            seen.close()

    def verify_page(self, seq, number, name, seen):
        receipt, receipt_hash = self.signed(name, "page")
        if (number != seq or type(receipt.get("seq")) is not int or receipt["seq"] != seq
                or receipt.get("previous_receipt_sha256") != self.previous
                or receipt.get("inventory_sha256") != self.inventory_hash):
            raise ValueError("Broken account export receipt chain at " + str(seq))
        self.previous = receipt_hash
        state = self.tasks.get(receipt.get("task_id"))
        if state is None or state["terminal"]:
            raise ValueError("Unknown or already terminal account export task")
        task = state["statement"]
        if (receipt.get("category") != task["category"] or receipt.get("chat_id") != task.get("chat_id")
                or type(receipt.get("chat_id")) is not type(task.get("chat_id"))):
            raise ValueError("Account export receipt task scope mismatch")
        before = account_export_integer(receipt["cursor_before"], "page cursor before")
        after = account_export_integer(receipt["cursor_after"], "page cursor after")
        if before != state["cursor"] or type(receipt.get("terminal")) is not bool:
            raise ValueError("Broken account export task cursor continuity")
        if receipt.get("outcome") not in ("ok", "failed"):
            raise ValueError("Invalid account export receipt outcome")
        account_export_timestamp(receipt["captured_from"], "captured_from")
        account_export_timestamp(receipt["captured_until"], "captured_until")
        count = account_export_integer(receipt["count"], "page record count")
        page_seen = account_export_integer(receipt["seen_count"], "page seen count")
        if page_seen < count:
            raise ValueError("Account export seen count is shorter than the saved page")
        if task["category"] == "messages":
            self.messages_seen += page_seen
        if task["category"] == "messages" and (after > before or (after == before and not receipt["terminal"])):
            raise ValueError("Invalid account export message pagination boundary")
        data_name = receipt["data_file"]
        matched = re.fullmatch(r"data/(\d+)\.jsonl", data_name) if isinstance(data_name, str) else None
        if not matched or int(matched[1]) != seq or data_name in self.data_files or data_name not in self.files:
            raise ValueError("Missing, reused or mismatched account export page data")
        self.data_files.add(data_name)
        if self.files[data_name] != account_export_digest(receipt["data_sha256"], "page data hash"):
            raise ValueError("Account export receipt data hash mismatch")
        actual, last_id = 0, before
        with self.archive.open(data_name) as stream:
            for line in bounded_lines(stream):
                last_id = self.verify_record(line, task, after, last_id, seen)
                actual += 1
        if actual != count:
            raise ValueError("Account export page record count mismatch")
        self.counts["records"] += actual
        state.update(cursor=after, terminal=receipt["terminal"], ok=state["ok"] and receipt["outcome"] == "ok")
        self.failed_pages += receipt["outcome"] == "failed"

    def verify_record(self, line, task, after, last_id, seen):
        record = strict_json(line)
        if not isinstance(record, dict) or line != canonical(record) + b"\n":
            raise ValueError("Account export records must be canonical JSONL")
        if record.get("category") != task["category"]:
            raise ValueError("Account export record category mismatch")
        if task["category"] == "messages":
            message_id = account_export_integer(record["id"], "message ID", 1)
            if (type(record.get("chat_id")) is not int or record["chat_id"] != task["chat_id"]
                    or message_id > task["newest_message_id"]
                    or not after <= message_id < last_id):
                raise ValueError("Account export message outside the signed pagination boundary")
            last_id = message_id
            if (task["own_only"] or self.options.get("own_messages_only")) and record.get("outgoing") is not True:
                raise ValueError("Account export own-message scope mismatch")
            at = account_export_timestamp(record["date"], "message date")
            if (self.since and at < self.since) or (self.until and at >= self.until):
                raise ValueError("Account export message outside the selected date range")
            if self.options.get("sender_ids") and record.get("from_id") not in self.options["sender_ids"]:
                raise ValueError("Account export sender selection mismatch")
            if self.options.get("text_contains") and not any(term.casefold() in (record.get("text") or "").casefold()
                                                         for term in self.options["text_contains"]):
                raise ValueError("Account export text selection mismatch")
            try:
                seen.execute("INSERT INTO messages VALUES (?, ?)", (task["chat_id"], message_id))
            except sqlite3.IntegrityError:
                raise ValueError("Duplicate account export message") from None
            self.counts["messages"] += 1
            self.gaps.add(task["chat_id"], self.chats[task["chat_id"]].get("kind"), record)
        self.verify_attachments(record)
        return last_id

    def verify_attachments(self, record):
        attachments = record.get("attachments", [])
        if not isinstance(attachments, list):
            raise ValueError("Invalid account export attachments")
        for attachment_index, attachment in enumerate(attachments):
            outcome = attachment.get("outcome")
            server_hashes = attachment.get("server_hashes")
            if server_hashes is not None:
                validate_server_hashes(server_hashes)
                manifest_digest = hashlib.sha256(canonical(server_hashes)).hexdigest()
                hash_file = "hashes/" + manifest_digest + ".json"
                if self.files.get(hash_file) != manifest_digest:
                    raise ValueError("File-hash manifest differs from its signed message record")
                self.hash_manifests.add(hash_file)
                self.hash_index.update(canonical({"category": record["category"], "chat_id": record.get("chat_id"),
                    "message_id": record.get("id"), "attachment_index": attachment_index, "manifest": hash_file}) + b"\n")
            if outcome == "saved":
                checksum = account_export_digest(attachment["sha256"], "attachment hash")
                media_name = "media/" + checksum
                size = account_export_integer(attachment["bytes"], "attachment byte count")
                if (attachment.get("file") != media_name or self.files.get(media_name) != checksum
                        or self.archive.getinfo(media_name).file_size != size):
                    raise ValueError("Account export attachment bytes/hash mismatch")
                expected = attachment.get("expected_bytes")
                if expected is not None and account_export_integer(expected, "expected attachment bytes") != size:
                    raise ValueError("Account export attachment size differs from observation")
                representation = attachment.get("representation")
                if representation is not None and (not isinstance(representation, dict)
                        or account_export_integer(representation.get("bytes"), "attachment representation bytes") != size):
                    raise ValueError("Account export attachment size differs from its representation")
                self.media_files.add(media_name)
                self.counts["media_saved"] += 1
                self.counts["bytes_saved"] += size
            elif outcome == "hashed":
                if (attachment.get("file") or attachment.get("sha256") or not server_hashes
                        or server_hashes["status"] != "complete"):
                    raise ValueError("Hash-only attachment claims saved bytes or incomplete coverage")
                self.media_hashed += 1
            elif outcome in ("excluded", "failed"):
                if attachment.get("file") or attachment.get("sha256"):
                    raise ValueError("Unsaved account export attachment claims saved bytes")
                self.counts["media_skipped"] += 1
                self.failed_attachments += outcome == "failed"
            else:
                raise ValueError("Invalid account export attachment outcome")

    def finish(self):
        if {name for name in self.files if name.startswith("data/")} != self.data_files:
            raise ValueError("Unreceipted account export page data")
        if {name for name in self.files if name.startswith("media/")} != self.media_files:
            raise ValueError("Unreferenced account export media")
        if self.hash_manifests:
            if self.files.get("hashes/index.jsonl") != self.hash_index.hexdigest():
                raise ValueError("File-hash index differs from signed message references")
            self.hash_manifests.add("hashes/index.jsonl")
        if {name for name in self.files if name.startswith("hashes/")} != self.hash_manifests:
            raise ValueError("Unreferenced account export file-hash manifest")
        if (account_export_integer(self.manifest["receipt_count"], "receipt count") != len(self.receipts)
                or account_export_digest(self.manifest["receipt_head_sha256"], "receipt head") != self.previous):
            raise ValueError("Account export manifest receipt boundary mismatch")
        declared_counts = self.manifest["counts"]
        if "unique_media_bytes" in declared_counts:
            self.counts["unique_media_bytes"] = sum(self.archive.getinfo(name).file_size for name in self.media_files)
        if declared_counts.get("media_hashed", 0) != self.media_hashed:
            raise ValueError("Account export hash-only attachment count mismatch")
        if any(type(declared_counts.get(name)) is not int or declared_counts[name] != count for name, count in self.counts.items()):
            raise ValueError("Account export manifest counts mismatch")
        if "messages_exported" in declared_counts and declared_counts["messages_exported"] != self.counts["messages"]:
            raise ValueError("Account export message summary mismatch")
        if "messages_seen" in declared_counts and declared_counts["messages_seen"] != self.messages_seen:
            raise ValueError("Account export seen-message summary mismatch")
        if "media_hashed" in declared_counts:
            self.counts["media_hashed"] = self.media_hashed
        gaps = None
        if "message-gaps.json" in self.files:
            declared = strict_json(read_member(self.archive, "message-gaps.json", MAX_JSON_BYTES))
            self.gaps.scope = gap_scope(self.options, self.inventory,
                                        {name for name, state in self.tasks.items() if state["terminal"] and state["ok"]})
            computed = self.gaps.result()
            if not gaps_match(declared, computed, self.gaps.borderline):
                self.gaps.scope = gap_scope(self.options, self.inventory)
                computed = self.gaps.result(legacy=True)
                if not gaps_match(declared, computed, self.gaps.borderline):
                    raise ValueError("message-gaps.json differs from the message numbers in the signed pages")
            shared = computed["shared"]
            gaps = {"scope": computed["scope"], "lines": gap_lines(computed),
                    "shared": {key: shared[key] for key in ("messages", "absent", "runs", "proven", "below_first")},
                    "anomalies": shared["conflicts"]["count"] + shared["time_inversions"]["count"],
                    "channels_absent": sum(chat["absent"] for chat in computed["chats"])}
        done = sum(state["terminal"] and state["ok"] for state in self.tasks.values())
        failed_tasks = [name for name, state in self.tasks.items() if not state["ok"]]
        coverage = self.manifest["coverage"]
        if (type(coverage.get("inventory_complete")) is not bool
                or coverage["inventory_complete"] != self.inventory["discovery_complete"]
                or type(coverage.get("tasks_total")) is not int or coverage["tasks_total"] != len(self.tasks)
                or type(coverage.get("tasks_done")) is not int or coverage["tasks_done"] != done
                or type(coverage.get("failures")) is not int
                or coverage["failures"] != len(failed_tasks) + self.failed_attachments + len(self.inventory["gaps"])):
            raise ValueError("Account export coverage summary mismatch")
        complete = (self.inventory["discovery_complete"] and done == len(self.tasks)
                    and not self.inventory["gaps"] and not self.inventory_omissions and not self.failed_attachments and not self.failed_pages)
        if type(self.manifest.get("complete_within_scope")) is not bool or self.manifest["complete_within_scope"] != complete:
            raise ValueError("Account export completeness claim disagrees with acquisition receipts")
        if not isinstance(self.manifest.get("status"), str) or (self.manifest["status"] in ("done", "complete") and not complete):
            raise ValueError("Account export status contradicts its partial acquisition coverage")
        return {"format": self.manifest["format"], "fingerprint": self.fp, "key_pinned": bool(self.expected_fingerprint),
                "job_id": self.job_id, "account_id": self.account_id, "status": self.manifest["status"], "counts": self.counts,
                "options": self.options, "options_sha256": self.manifest["options_sha256"],
                "receipt_count": len(self.receipts), "receipt_head_sha256": self.previous, "files_checked": len(self.files),
                "sha256sums": self.sums, "producer": self.manifest.get("producer"), "coverage": {
                    "inventory_complete": self.inventory["discovery_complete"], "tasks_total": len(self.tasks), "tasks_done": done,
                    "unfinished_tasks": [name for name, state in self.tasks.items() if not state["terminal"]],
                    "failed_tasks": failed_tasks,
                    "failed_pages": self.failed_pages, "failed_attachments": self.failed_attachments,
                    "gaps": self.inventory["gaps"] + self.inventory_omissions},
                "complete_within_scope": complete, "source_completeness_established": False,
                "html_index_signed_by_manifest": "index.html" in self.files, "message_gaps": gaps,
                "meaning": "Integrity is checked relative to the signing key. Completion covers the frozen selected "
                           "tasks and their observed outcomes."}




LOSS_PREFIXES = ("connection.", "network.", "account.", "session.", "coverage.gap", "process.", "telegram.", "clock.",
                 "collector.")
LOSS_FIELDS = ("seq", "observed_at", "source_at", "kind", "chat_id", "message_id", "actor_id", "payload",
               "previous_hash")


def verify_account_loss(data, expected_fingerprint=None):
    statement = data["statement"]
    public = statement["public_key"]
    fp = fingerprint(public)
    if expected_fingerprint and fp != expected_fingerprint:
        raise ValueError("Public key differs from the independently trusted fingerprint")
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True))
    if not isinstance(data.get("signature"), str):
        raise ValueError("Unsigned account loss report")
    key.verify(base64.b64decode(data["signature"], validate=True), canonical(statement))
    records = statement.get("records")
    if not isinstance(records, list) or not isinstance(statement.get("loss"), dict):
        raise ValueError("Malformed account loss report")
    previous = 0
    for event in records:
        if not isinstance(event, dict) or set(event) != set(LOSS_FIELDS) | {"hash", "signature"}:
            raise ValueError("Unexpected record in the account loss report")
        if type(event["seq"]) is not int or event["seq"] <= previous:
            raise ValueError("Account loss report records are not in journal order")
        if not isinstance(event["kind"], str) or not event["kind"].startswith(LOSS_PREFIXES):
            raise ValueError("Account loss report holds a record of another kind")
        calculated = hashlib.sha256(canonical({k: event[k] for k in LOSS_FIELDS})).hexdigest()
        if event["hash"] != calculated:
            raise ValueError("Changed journal record " + str(event["seq"]) + " in the account loss report")
        if not isinstance(event["signature"], str):
            raise ValueError("Unsigned journal record " + str(event["seq"]) + " in the account loss report")
        key.verify(base64.b64decode(event["signature"], validate=True), bytes.fromhex(calculated))
        previous = event["seq"]
    loss = statement["loss"]
    return {"format": statement["format"], "fingerprint": fp, "key_pinned": bool(expected_fingerprint),
            "records": len(records), "truncated": bool(statement.get("truncated")), "window": statement.get("window"),
            "generated_at": statement.get("generated_at"), "account": statement.get("account"),
            "producer": statement.get("producer"), "loss": {key: loss.get(key) for key in ("cause", "at", "telegram_error", "dc_id")},
            "route": (loss.get("route") or {}).get("kind") if isinstance(loss.get("route"), dict) else None,
            "journal_head": statement.get("journal_head"), "meaning": statement.get("meaning")}


def verify_account_export(path, expected_fingerprint=None, max_gib=None):
    with open_archive(path, max_gib=max_gib) as archive, tempfile.TemporaryDirectory() as temporary:
        checked = AccountExportCheck(archive, expected_fingerprint)
        checked.verify_manifest()
        checked.verify_inventory()
        checked.verify_pages(temporary)
        return checked.finish()


def account_export_lines(result):
    coverage = result["coverage"]
    lines = ["Account " + str(result["account_id"]) + ": " + str(result["counts"]["messages"])
             + " message(s), " + str(result["receipt_count"]) + " signed capture receipt(s).",
             "Selected acquisition tasks finished: " + str(coverage["tasks_done"]) + " of " + str(coverage["tasks_total"]) + ".",
             "Complete within selected scope." if result["complete_within_scope"] else "Partial acquisition: selected scope is not complete.",
             result["meaning"]]
    if coverage["failed_pages"] or coverage["failed_attachments"]:
        lines.append("Failed pages: " + str(coverage["failed_pages"]) + "; failed attachments: "
                     + str(coverage["failed_attachments"]) + ".")
    lines += ["Inventory gap: " + str(gap) for gap in coverage["gaps"]]
    if result.get("message_gaps"):
        lines += ["Message numbers: " + line for line in result["message_gaps"]["lines"]]
    if result["html_index_signed_by_manifest"]:
        lines.append("The HTML index is protected by the signed archive manifest; a separate browser printout is not signed.")
    return lines


DISCLOSURE_FORMATS = ("tgwitness-account-disclosure-v1", "tgwitness-account-disclosure-v2")
WITHHELD_RULES = ("sender", "text", "period")
WITHHELD_FIELDS = {"id", "state", "rules", "count", "text", "attachments", "redacted_fields"}
REPLY_STATES = ("disclosed", "withheld", "not_in_source")


class AccountDisclosureCheck:
    def __init__(self, archive, expected_fingerprint, source, max_gib):
        self.archive = archive
        self.expected_fingerprint = expected_fingerprint
        self.source = source
        self.max_gib = max_gib

    def verify_manifest(self):
        self.manifest = read_manifest(self.archive)
        if self.manifest.get("format") not in DISCLOSURE_FORMATS:
            raise VerifierTooOld("Unsupported account disclosure format")
        self.marked = self.manifest["format"] == "tgwitness-account-disclosure-v2"
        self.public = self.manifest["public_key"]
        self.fp = fingerprint(self.public)
        if self.manifest.get("fingerprint") != self.fp:
            raise ValueError("Disclosure fingerprint does not match its signing key")
        if self.expected_fingerprint and self.fp != self.expected_fingerprint:
            raise ValueError("Public key differs from the independently trusted fingerprint")
        self.key = Ed25519PublicKey.from_public_bytes(base64.b64decode(self.public, validate=True))
        self.key.verify(base64.b64decode(read_member(self.archive, "manifest.sig"), validate=True), canonical(self.manifest))
        self.files = self.manifest["files"]
        if not isinstance(self.files, dict) or set(self.archive.namelist()) != set(self.files) | {"manifest.json", "manifest.sig"}:
            raise ValueError("Unexpected or missing disclosure archive members")
        allowed = {"messages.jsonl", "index.html", "analytics.json", "README.txt", "verify.py", "SHA256SUMS",
                   "VERIFY.cmd", "VERIFY.sh", "START_HERE.txt"}
        for name, checksum in self.files.items():
            if name not in allowed and not re.fullmatch(r"media/[0-9a-f]{64}", name):
                raise ValueError("Unexpected disclosure content: " + name)
            if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
                raise ValueError("Invalid disclosure file hash")
            if member_digest(self.archive, name) != checksum:
                raise ValueError("File hash mismatch: " + name)
        if "messages.jsonl" not in self.files or "index.html" not in self.files:
            raise ValueError("Missing authoritative disclosure messages or readable index")
        self.sums = check_sums(self.archive, self.manifest)
        for field in ("source_archive_sha256", "source_collector_fingerprint"):
            if not isinstance(self.manifest.get(field), str) or not re.fullmatch(r"[0-9a-f]{64}", self.manifest[field]):
                raise ValueError("Invalid disclosure source reference")
        if not isinstance(self.manifest.get("policy"), dict):
            raise ValueError("Disclosure must record its applied policy")

    def verify_messages(self, temporary):
        seen = sqlite3.connect(Path(temporary) / "disclosure.sqlite3")
        seen.execute("CREATE TABLE messages (chat TEXT, id TEXT, state TEXT, PRIMARY KEY(chat,id)) WITHOUT ROWID")
        seen.execute("CREATE TABLE replies (chat TEXT, id TEXT, state TEXT)")
        self.media, self.messages, self.withheld = set(), 0, 0
        try:
            with self.archive.open("messages.jsonl") as stream:
                for line in bounded_lines(stream):
                    row = strict_json(line)
                    if not isinstance(row, dict) or set(row) != {"chat", "message"}:
                        raise ValueError("Invalid disclosure message envelope")
                    chat, message = row["chat"], row["message"]
                    if not isinstance(chat, dict) or not isinstance(message, dict):
                        raise ValueError("Invalid disclosure chat/message")
                    for value in (chat.get("id"), message.get("id")):
                        if type(value) not in (str, int) or not value:
                            raise ValueError("Invalid disclosure chat/message ID")
                    state = message.get("state", "disclosed") if self.marked else "disclosed"
                    if self.marked and state not in ("disclosed", "withheld"):
                        raise ValueError("Invalid disclosure record state")
                    try:
                        seen.execute("INSERT INTO messages VALUES (?,?,?)",
                                     (canonical(chat["id"]).decode(), canonical(message["id"]).decode(), state))
                    except sqlite3.IntegrityError:
                        raise ValueError("Duplicate disclosure message") from None
                    if state == "withheld":
                        rules, count = message.get("rules"), message.get("count")
                        if (set(message) != WITHHELD_FIELDS or message.get("attachments") != []
                                or message.get("redacted_fields") != []
                                or not isinstance(rules, list) or not rules
                                or any(not isinstance(rule, str) or rule not in WITHHELD_RULES for rule in rules)
                                or rules != [rule for rule in WITHHELD_RULES if rule in rules]
                                or message.get("text") != "[withheld by selection \u2014 rule: " + ", ".join(rules) + "]"
                                or type(count) is not int or count < 1):
                            raise ValueError("Invalid withheld-by-selection marker")
                        self.withheld += count
                        continue
                    reply = message.get("reply_to") if self.marked else None
                    if reply is not None:
                        if (not isinstance(reply, dict) or set(reply) != {"id", "state"}
                                or type(reply.get("id")) not in (str, int) or not reply["id"]
                                or reply.get("state") not in REPLY_STATES):
                            raise ValueError("Invalid disclosure reply reference")
                        seen.execute("INSERT INTO replies VALUES (?,?,?)",
                                     (canonical(chat["id"]).decode(), canonical(reply["id"]).decode(), reply["state"]))
                    attachments = message.get("attachments", [])
                    if not isinstance(attachments, list):
                        raise ValueError("Invalid disclosure attachments")
                    for item in attachments:
                        if not isinstance(item, dict):
                            raise ValueError("Invalid disclosure attachment")
                        if item.get("outcome") != "saved":
                            if item.get("file") or item.get("sha256"):
                                raise ValueError("Unsaved disclosure attachment claims saved bytes")
                            continue
                        checksum = item.get("sha256")
                        if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
                            raise ValueError("Invalid disclosure media hash")
                        name = "media/" + checksum
                        size = item.get("bytes")
                        if (type(size) is not int or size < 0 or item.get("file") != name
                                or self.files.get(name) != checksum or self.archive.getinfo(name).file_size != size):
                            raise ValueError("Disclosure attachment bytes/hash mismatch")
                        self.media.add(name)
                    self.messages += 1
            self.chats = seen.execute("SELECT COUNT(DISTINCT chat) FROM messages WHERE state='disclosed'").fetchone()[0]
            dangling = seen.execute("SELECT count(*) FROM replies r LEFT JOIN messages m ON m.chat=r.chat AND m.id=r.id "
                                    "WHERE (r.state!='not_in_source' AND (m.id IS NULL OR m.state!=r.state)) "
                                    "OR (r.state='not_in_source' AND m.id IS NOT NULL)").fetchone()[0]
            if dangling:
                raise ValueError("A disclosed reply points at a record that is not in this disclosure")
        finally:
            seen.close()

    def finish(self):
        if {name for name in self.files if name.startswith("media/")} != self.media:
            raise ValueError("Unreferenced disclosure media")
        counts = {"messages": self.messages, "chats": self.chats, "media": len(self.media)}
        if self.marked:
            counts["withheld"] = self.withheld
        if (not isinstance(self.manifest.get("counts"), dict) or set(self.manifest["counts"]) != set(counts)
                or any(type(self.manifest["counts"][name]) is not int or self.manifest["counts"][name] != count
                       for name, count in counts.items())):
            raise ValueError("Disclosure manifest counts mismatch")
        source_checked = False
        if self.source is not None:
            with open(self.source, "rb") as stream:
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            if checksum != self.manifest["source_archive_sha256"]:
                raise ValueError("Disclosure source archive hash mismatch")
            if self.fp != self.manifest["source_collector_fingerprint"]:
                raise ValueError("The disclosure is signed by a different key than its source archive")
            verify_account_export(self.source, self.manifest["source_collector_fingerprint"], max_gib=self.max_gib)
            source_checked = True
        return {"format": self.manifest["format"], "fingerprint": self.fp, "key_pinned": bool(self.expected_fingerprint),
                "disclosure_id": self.manifest.get("disclosure_id"), "created_at": self.manifest.get("created_at"),
                "counts": counts, "policy": self.manifest["policy"], "files_checked": len(self.files), "sha256sums": self.sums,
                "source_archive_sha256": self.manifest["source_archive_sha256"],
                "source_collector_fingerprint": self.manifest["source_collector_fingerprint"],
                "source_reference_checked": source_checked, "derivation_correctness_established": False,
                "html_index_signed_by_manifest": True, "producer": self.manifest.get("producer"),
                "meaning": "The signature protects this disclosure's bytes and policy statement. "
                           "Source linkage names the original archive and collector key; review filtering and redaction "
                           "against that archive."}





def verify_account_disclosure(path, expected_fingerprint=None, source=None, max_gib=None):
    with open_archive(path, max_gib=max_gib) as archive, tempfile.TemporaryDirectory() as temporary:
        checked = AccountDisclosureCheck(archive, expected_fingerprint, source, max_gib)
        checked.verify_manifest()
        checked.verify_messages(temporary)
        return checked.finish()
def bundle_format(path):
    with open_archive(path) as archive:
        return read_manifest(archive).get("format")


def bundle_hashes(path, seqs):
    wanted, found = set(seqs), {}
    if not wanted:
        return found
    with open_archive(path) as archive, archive.open("events.jsonl") as stream:
        for line in bounded_lines(stream):
            event = strict_json(line)
            if event["seq"] in wanted:
                found[event["seq"]] = event["hash"]
    return found


CAPTURE_KINDS = ("message.new", "message.edited", "message.deleted", "message.recovered",
                 "message.snapshot", "media.saved", "coverage.gap")


def verify_capture(value, checkpoint):
    statement = authenticate_statement(value)
    if not is_format(statement.get("format"), "capture-v1"):
        raise VerifierTooOld("Unsupported capture proof")
    fields = {"format", "created_at", "public_key", "event_count", "head_hash", "challenge", "counts", "last_message_at", "health"}
    if set(value) != {"statement", "signature"} or set(statement) not in (fields, fields | {"keys"}):
        raise ValueError("Unexpected capture proof fields")
    if set(checkpoint) != {"format", "created_at", "public_key", "event_count", "head_hash"}:
        raise ValueError("Unexpected checkpoint fields")
    if not is_format(statement.get("format"), "capture-v1"):
        raise ValueError("Unsupported capture proof")
    if (type(statement["event_count"]) is not int or statement["event_count"] < 0
            or not isinstance(statement["head_hash"], str) or not re.fullmatch(r"[0-9a-f]{64}", statement["head_hash"])):
        raise ValueError("Malformed capture boundary")
    for field in ("public_key", "event_count", "head_hash", "created_at"):
        if statement.get(field) != checkpoint.get(field):
            raise ValueError("Capture proof differs from checkpoint: " + field)
    Ed25519PublicKey.from_public_bytes(base64.b64decode(statement["public_key"], validate=True)).verify(
        base64.b64decode(value["signature"], validate=True), canonical(statement))
    counts = statement.get("counts")
    if not isinstance(counts, dict) or set(counts) != set(CAPTURE_KINDS):
        raise ValueError("Unexpected capture counters")
    if any(type(n) is not int or n < 0 for n in counts.values()) or sum(counts.values()) > statement["event_count"]:
        raise ValueError("Invalid capture counters")
    if statement.get("last_message_at") is not None:
        parse_time(statement["last_message_at"])
    parse_time(statement["created_at"])
    challenge = statement["challenge"]
    if challenge is not None and (not isinstance(challenge, str) or not re.fullmatch(r"[0-9a-f]{32}", challenge)):
        raise ValueError("Malformed capture challenge")
    health = statement["health"]
    if not isinstance(health, dict) or set(health) != {"running", "connected", "last_heartbeat", "media_pending", "media_failed", "backoff_until"}:
        raise ValueError("Unexpected capture health fields")
    if any(type(health[k]) is not bool for k in ("running", "connected")):
        raise ValueError("Invalid capture health flags")
    if any(type(health[k]) is not int or health[k] < 0 for k in ("media_pending", "media_failed")):
        raise ValueError("Invalid capture queue counts")
    if type(health["backoff_until"]) not in (int, float) or not 0 <= health["backoff_until"] < 1e12:
        raise ValueError("Invalid capture backoff")
    if health["last_heartbeat"] is not None:
        parse_time(health["last_heartbeat"])
    if "keys" in statement:
        keys = statement["keys"]
        if (not isinstance(keys, dict) or set(keys) != {"count", "origin", "authorized_seq"}
                or type(keys["count"]) is not int or not 0 <= keys["count"] <= statement["event_count"]
                or keys["origin"] not in ("created", "imported", "unknown")
                or (keys["count"] == 0 and (keys["authorized_seq"] is not None or keys["origin"] != "unknown"))
                or (keys["count"] > 0 and (type(keys["authorized_seq"]) is not int
                                          or not keys["count"] <= keys["authorized_seq"] <= statement["event_count"]))):
            raise ValueError("Malformed collector key history")
    return statement


def bundle_capture_prefixes(bundle_path, boundaries):
    wanted, result = set(boundaries), {}
    tree = MerkleFrontier()
    counts, last = dict.fromkeys(CAPTURE_KINDS, 0), None
    keys = {"count": 0, "origin": "unknown", "authorized_seq": None}
    if 0 in wanted:
        result[0] = {"head_hash": "0" * 64, "counts": dict(counts), "last_message_at": None,
                     "root": tree.root().hex(), "keys": dict(keys)}
    if not wanted:
        return result
    limit = max(wanted)
    with open_archive(bundle_path) as archive, archive.open("events.jsonl") as stream:
        for line in bounded_lines(stream):
            event = strict_json(line)
            if event["seq"] > limit:
                break
            tree.append(event["hash"])
            if event["kind"] == "account.authorized":
                origin = event["payload"].get("key_origin")
                keys = {"count": keys["count"] + 1, "authorized_seq": event["seq"],
                        "origin": origin if origin in ("created", "imported") else "unknown"}
            if event["kind"] in counts:
                counts[event["kind"]] += 1
                if event["kind"].startswith("message."):
                    last = max(last or event["observed_at"], event["observed_at"])
            if event["seq"] in wanted:
                result[event["seq"]] = {"head_hash": event["hash"], "counts": dict(counts), "last_message_at": last,
                                        "root": tree.root().hex(), "keys": dict(keys)}
    return result


def check_capture_prefix(value, bundle_path):
    statement = value["statement"]
    prefix = bundle_capture_prefixes(bundle_path, [statement["event_count"]]).get(statement["event_count"])
    if prefix is None or prefix["head_hash"] != statement["head_hash"]:
        raise ValueError("Capture proof head is absent from the evidence")
    if prefix["counts"] != statement["counts"] or prefix["last_message_at"] != statement.get("last_message_at"):
        raise ValueError("Capture counters differ from the evidence records")
    if "keys" in statement and prefix["keys"] != statement["keys"]:
        raise ValueError("Capture key history differs from the evidence records")
    return prefix["counts"]


WITNESS_TOKEN = re.compile(r"TGW1\.([A-Za-z0-9_-]{20,})\.([A-Za-z0-9_-]{40,})")
CHANNEL_POST = re.compile(r'[^"/]+/(\d+)"')
CHANNEL_TEXT = re.compile(r'class="tgme_widget_message_text js-message_text"[^>]*>(.*?)</div>', re.S)
CHANNEL_META = re.compile(r'class="tgme_widget_message_meta"[^>]*>(.*?)</time>', re.S)
CHANNEL_TIME = re.compile(r'<time datetime="([^"]+)"')
TELEGRAM_PAGES = ("t.me", "telegram.me")


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class DailyJournal:
    def __init__(self):
        self.tree, self.dates = MerkleFrontier(), {}
        self.previous, self.last_date, self.latest = None, None, None

    def payload(self, date):
        if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise ValueError("Invalid daily seal date")
        datetime.strptime(date, "%Y-%m-%d")
        if self.last_date is not None and date <= self.last_date:
            raise ValueError("Repeated or reversed daily seal")
        before = max((v for k, v in self.dates.items() if k <= date), key=lambda v: v["to_seq"], default=None)
        boundary = before or {"to_seq": 0, "head_hash": "0" * 64, "root": MERKLE_EMPTY.hex()}
        day = self.dates.get(date, {})
        return {"date": date, "from_seq": day.get("from_seq", boundary["to_seq"] + 1),
                **{k: boundary[k] for k in ("to_seq", "head_hash", "root")},
                "checks": dict(day.get("checks", {"no_response": 0})),
                "previous_daily_sha256": self.previous, "drand_round": day.get("drand_round")}

    def add(self, event):
        moment = parse_time(event["observed_at"])
        if moment.tzinfo is None:
            raise ValueError("Witness date has no time zone")
        self.latest = moment if self.latest is None else max(moment, self.latest)
        date = moment.astimezone(timezone.utc).date().isoformat()
        if self.last_date is not None and date <= self.last_date:
            date = self.latest.astimezone(timezone.utc).date().isoformat()
        self.tree.append(event["hash"])
        day = self.dates.setdefault(date, {"from_seq": event["seq"], "checks": {"no_response": 0}})
        day.update(to_seq=event["seq"], head_hash=event["hash"], root=self.tree.root().hex())
        kind, payload = event["kind"], event["payload"]
        if kind in ("witness.anchor", "witness.no_response"):
            status = payload.get("status", "invalid") if kind == "witness.anchor" else "no_response"
            if status not in ("ok", "invalid", "key_changed", "rollback", "fork", "no_response"):
                raise ValueError("Unknown witness check status")
            day["checks"][status] = day["checks"].get(status, 0) + 1
            if payload.get("freshness"):
                day["drand_round"] = payload["freshness"]["drand_round"]
        elif kind == "witness.daily":
            if payload["date"] >= date:
                raise ValueError("Witness sealed an unfinished UTC day")
            self.previous = hashlib.sha256(canonical(event)).hexdigest()
            self.last_date = payload["date"]


def daily_payload(events, date):
    journal = DailyJournal()
    for event in events:
        journal.add(event)
    return journal.payload(date)


def witness_challenge(freshness):
    if not isinstance(freshness, dict):
        raise ValueError("Invalid witness freshness")
    beacon = drand_beacon({"round": freshness.get("drand_round"),
                          "randomness": freshness.get("drand_randomness"),
                          "signature": freshness.get("drand_signature")})
    nonce = freshness.get("nonce")
    if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ValueError("Invalid witness freshness nonce")
    return hashlib.sha256(bytes.fromhex(beacon["signature"]) + bytes.fromhex(nonce)).hexdigest()[:32]


def post_statement(event, witness_fingerprint):
    payload = event["payload"]
    statement = {"format": "tgwitness-witness-post-v1", "witness": witness_fingerprint, "seq": event["seq"],
            "at": event["observed_at"], "record_hash": event["hash"],
            "status": payload.get("status") or ("no_response" if event["kind"] == "witness.no_response" else None),
            "collector": payload.get("collector_fingerprint"), "events": payload.get("event_count"),
            "head": payload.get("head_hash")}
    if payload.get("capture"):
        statement.update(capture_sha256=hashlib.sha256(canonical(payload["capture"])).hexdigest(),
                         counts=payload["capture"]["statement"]["counts"], delta=payload.get("capture_delta"))
    if payload.get("freshness") is not None:
        statement["drand_round"] = payload["freshness"]["drand_round"]
    if event["kind"] == "witness.daily":
        statement.update(kind="witness.daily", date=payload["date"], root=payload["root"],
                         drand_round=payload.get("drand_round"), previous_daily_sha256=payload["previous_daily_sha256"])
    return statement


def post_token(statement, signature_b64):
    return "TGW1." + b64url(canonical(statement)) + "." + b64url(base64.b64decode(signature_b64))


def verify_witness(path, expected_fingerprint=None, check_drand=False, check_bitcoin=False):
    with open_archive(path) as archive:
        names = archive.namelist()
        manifest = read_manifest(archive)
        if not is_format(manifest["format"], "witness-v1"):
            raise VerifierTooOld("Unsupported witness format")
        public = manifest["public_key"]
        fp = fingerprint(public)
        if expected_fingerprint and fp != expected_fingerprint:
            raise ValueError("Witness key differs from the independently trusted witness fingerprint")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
            base64.b64decode(read_member(archive, "manifest.sig"), validate=True), canonical(manifest))
        if set(names) != set(manifest["files"]) | {"manifest.json", "manifest.sig"}:
            raise ValueError("Unexpected or missing witness bundle members")
        for name, digest in manifest["files"].items():
            if member_digest(archive, name) != digest:
                raise ValueError("File hash mismatch: " + name)
        anchors, silent, posted, failures, statements, interval = [], [], {}, [], {}, None
        retained, collector_keys = {}, {}
        journal, days, seals = DailyJournal(), [], {}

        def observed(stream):
            nonlocal interval
            for line in bounded_lines(stream):
                if not line.strip():
                    continue
                event = strict_json(line)
                yield event
                payload, kind = event["payload"], event["kind"]
                if kind == "witness.daily":
                    expected = journal.payload(payload.get("date"))
                    if canonical(payload) != canonical(expected):
                        raise ValueError("Witness daily root, counts, range or previous seal differs from the journal")
                    checks = payload["checks"]
                    status = "fail" if any(v for k, v in checks.items() if k not in ("ok", "no_response")) else \
                        "ok" if checks.get("ok") else "no_response_only"
                    day = {**payload, "seq": event["seq"], "status": status, "bitcoin": "none", "proofs": []}
                    seals[event["seq"]] = event
                    days.append(day)
                    statements[event["seq"]] = post_statement(event, fp)
                elif kind == "witness.anchored":
                    if payload.get("record") not in seals or not isinstance(payload.get("results"), list):
                        raise ValueError("Witness timestamp record has no preceding daily seal")
                journal.add(event)
                if kind == "witness.started":
                    interval = payload.get("interval_minutes")
                elif kind == "witness.anchor":
                    anchors.append({"seq": event["seq"], "at": event["observed_at"], "status": payload.get("status"),
                                    "collector_fingerprint": payload.get("collector_fingerprint"),
                                    "event_count": payload.get("event_count"), "head_hash": payload.get("head_hash")})
                    if payload.get("capture"):
                        captured = verify_capture(payload["capture"], payload["checkpoint"]["statement"])
                        if (fingerprint(captured["public_key"]) != payload["collector_fingerprint"]
                                or captured["event_count"] != payload["event_count"]
                                or captured["head_hash"] != payload["head_hash"]):
                            raise ValueError("Witness capture proof differs from its anchor")
                        anchors[-1]["capture"] = payload["capture"]
                        if captured.get("keys") is not None:
                            if payload.get("keys") != captured["keys"]:
                                raise ValueError("Witness key history differs from its signed capture")
                            anchors[-1]["keys"] = captured["keys"]
                            collector_keys[payload["collector_fingerprint"]] = key_history_summary(captured["keys"])
                    if "keys" in payload and not payload.get("capture"):
                        raise ValueError("Witness key history has no signed capture")
                    if payload.get("freshness") is not None:
                        fresh = payload["freshness"]
                        challenge = witness_challenge(fresh)
                        if not payload.get("capture") or captured.get("challenge") != challenge:
                            raise ValueError("Witness freshness challenge differs from the signed capture")
                        anchors[-1]["freshness"] = {**fresh, "verified": False, "not_before": None}
                    collector_key = payload.get("collector_fingerprint")
                    changed = payload.get("status") == "key_changed" and "previous_keys" in payload
                    if payload.get("status") == "ok" or changed:
                        prior = retained.get(collector_key)
                        if changed and (not prior or prior.get("keys") is None or prior["keys"] != payload["previous_keys"]
                                        or anchors[-1].get("keys") in (None, prior["keys"])
                                        or payload.get("pinned_fingerprint") != collector_key):
                            raise ValueError("Witness recorded a collector key change that differs from its key history")
                        if not changed and prior and prior.get("keys") is not None and prior["keys"] != anchors[-1].get("keys"):
                            raise ValueError("Witness accepted a changed or removed collector key history")
                        if changed:
                            anchors[-1]["previous_keys"] = payload["previous_keys"]
                        if payload.get("continuity") is not None:
                            if not payload.get("capture"):
                                raise ValueError("Continuity proof has no matching capture proof")
                            committed = verify_continuity(payload["continuity"], payload["checkpoint"]["statement"],
                                                          prior, captured["challenge"])
                            anchors[-1]["continuity"] = payload["continuity"]
                            anchors[-1]["root"] = committed["root"]
                        elif prior and prior.get("root"):
                            raise ValueError("Witness accepted a continuity downgrade")
                        retained[collector_key] = {k: anchors[-1][k] for k in ("event_count", "head_hash", "root", "keys")
                                                  if k in anchors[-1]}
                    statements[event["seq"]] = post_statement(event, fp)
                elif kind == "witness.no_response":
                    silent.append({"seq": event["seq"], "at": event["observed_at"], "error": payload.get("error")})
                    statements[event["seq"]] = post_statement(event, fp)
                elif kind == "witness.posted":
                    posted[payload.get("record")] = payload.get("message_id")
                elif kind == "witness.post_failed":
                    failures.append({"record": payload.get("record"), "error": payload.get("error")})
        with archive.open("events.jsonl") as stream:
            result = verify_events(observed(stream), public)
        proof_files = set()
        for day in days:
            event = seals[day["seq"]]
            digest = hashlib.sha256(canonical(event)).digest()
            stem = "anchors/daily-" + day["date"]
            if stem + ".json" in names:
                proof_files.add(stem + ".json")
                if read_member(archive, stem + ".json") != canonical(event):
                    raise ValueError("Retained witness daily seal differs from its journal record")
            for name in sorted(n for n in names if n.startswith(stem + ".") and n.endswith(".ots")):
                proof_files.add(name)
                proof = read_member(archive, name)
                summary = ots_summary(proof, digest)
                if check_bitcoin:
                    summary = confirm_ots(proof, digest)
                day["proofs"].append({"file": name, **summary})
            if any(p["status"] == "confirmed" for p in day["proofs"]):
                day["bitcoin"] = "confirmed"
                day["bitcoin_block_time"] = min(p["time"] for p in day["proofs"] if p["status"] == "confirmed")
            elif day["proofs"]:
                day["bitcoin"] = "pending"
        if any(n.startswith("anchors/") and n not in proof_files for n in names):
            raise ValueError("Witness timestamp file has no matching daily seal")
        missing_days = []
        if days:
            first, last = (datetime.strptime(d["date"], "%Y-%m-%d").date() for d in (days[0], days[-1]))
            if (last - first).days > 36600:
                raise ValueError("Witness daily range exceeds 100 years")
            dates = {d["date"] for d in days}
            missing_days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)
                            if (first + timedelta(days=i)).isoformat() not in dates]
    if result["events"] != manifest["event_count"] or result["head_hash"] != manifest["head_hash"]:
        raise ValueError("Witness manifest does not match its journal")
    bound = [a for a in anchors if a.get("freshness")]
    confirmation = {"asked": 0, "confirmed": 0, "relays": []}
    if check_drand and bound:
        rounds = [{"round": a["freshness"]["drand_round"], "randomness": a["freshness"]["drand_randomness"],
                   "seq": a["seq"]} for a in bound]
        confirmation = confirm_drand(rounds, limit=len(rounds))
        if confirmation["confirmed"] == len(rounds):
            for anchor in bound:
                anchor["freshness"].update(verified=True, not_before=drand_time(anchor["freshness"]["drand_round"]))
    freshness = {"anchors": len(anchors), "drand_bound": len(bound), "confirmed": confirmation["confirmed"],
                 "earliest_not_before": min((a["freshness"]["not_before"] for a in bound
                                              if a["freshness"]["verified"]), default=None),
                 "verification": "relay-confirmed" if confirmation["confirmed"] else "not-performed",
                 "relays": confirmation["relays"], "unavailable": bool(confirmation.get("unavailable"))}
    return {"format": manifest["format"], "fingerprint": fp, "public_key": public, "events": result["events"],
            "head_hash": result["head_hash"], "interval_minutes": interval, "channel": manifest.get("channel"),
            "producer": manifest.get("producer"), "anchors": anchors, "no_response": silent, "posted": posted,
            "post_failures": failures, "statements": statements, "key_pinned": bool(expected_fingerprint),
            "freshness": freshness, "days": days, "missing_days": missing_days, "collector_keys": collector_keys,
            **({"chronology": result["chronology"]} if "chronology" in result else {})}


def key_history_summary(keys):
    return {**keys, "meaning": "Telegram authorizations of the account as the collector recorded them",
            "note": "Imported session: the acquisition starts from an authorization created outside this collector"
            if keys["origin"] == "imported" else None}


def witnessed_periods(witness, key=None):
    limit = (witness.get("interval_minutes") or 10) * 60 * 2.5
    timeline = sorted([(a["at"], a["status"] == "ok" and key in (None, a["collector_fingerprint"]))
                       for a in witness["anchors"]]
                      + [(s["at"], False) for s in witness["no_response"]])
    periods, gaps, start, previous = [], [], None, None
    for at, ok in timeline:
        if ok and start is not None and (parse_time(at) - parse_time(previous)).total_seconds() > limit:
            periods.append({"from": start, "to": previous})
            gaps.append({"from": previous, "to": at, "reason": "no witness record (witness offline)"})
            start = None
        if ok:
            start, previous = start or at, at
        else:
            if start is not None:
                periods.append({"from": start, "to": previous})
                start = None
            gaps.append({"from": at, "to": at, "reason": "the collector did not answer or answered inconsistently"})
    if start is not None:
        periods.append({"from": start, "to": previous})
    return periods, gaps


def witness_moment(value):
    parsed = parse_time(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def cross_check_witness(witness, bundle_path, bundle_result):
    count, key = bundle_result["events"], bundle_result["fingerprint"]
    mine = [a for a in witness["anchors"] if a["collector_fingerprint"] == key]
    explained = {a["seq"] for a in witness["anchors"] if a["status"] == "key_changed" and a.get("previous_keys")}
    comparable = {a["seq"] for a in mine if a["status"] == "ok" or a["seq"] in explained}
    hashes = bundle_hashes(bundle_path, {a["event_count"] for a in mine
                                         if a["seq"] in comparable and 0 < (a["event_count"] or 0) <= count})
    prefixes = bundle_capture_prefixes(bundle_path, {a["event_count"] for a in mine
                                                    if a.get("capture") and a["seq"] in comparable
                                                    and a["event_count"] <= count})
    held = []
    with open_archive(bundle_path) as archive:
        manifest = read_manifest(archive)
        for name in archive.namelist():
            if name.startswith("anchors/") and name.endswith(".json"):
                try:
                    statement = json.loads(read_member(archive, name, MAX_JSON_BYTES)).get("statement")
                except (ValueError, AttributeError):
                    continue
                if (isinstance(statement, dict) and statement.get("event_count") == count
                        and isinstance(statement.get("created_at"), str)):
                    held.append(statement["created_at"])
    boundary = manifest.get("boundary") if isinstance(manifest.get("boundary"), dict) else {}
    if boundary.get("event_count") == count and isinstance(boundary.get("chosen_at"), str):
        created = boundary["chosen_at"]
    elif held:
        created = min(held, key=witness_moment)
    else:
        created = manifest.get("snapshot_at") if isinstance(manifest.get("snapshot_at"), str) else manifest.get("created_at")
    created_at = witness_moment(created) if isinstance(created, str) else None
    consistent, conflicts, later, anomalies, matched, beyond = 0, [], 0, [], [], []
    for anchor in mine:
        if (anchor["event_count"] or 0) > count:
            beyond.append(anchor)
            if created_at and witness_moment(anchor["at"]) < created_at:
                conflicts.append(anchor)
            else:
                later += 1
        elif anchor["status"] != "ok" and anchor["seq"] not in explained:
            anomalies.append(anchor)
        elif ("0" * 64 if anchor["event_count"] == 0 else hashes.get(anchor["event_count"])) == anchor["head_hash"]:
            capture = anchor.get("capture", {}).get("statement")
            prefix = prefixes.get(anchor["event_count"])
            if (capture and (not prefix or any(prefix[k] != capture[k] for k in ("counts", "last_message_at"))
                             or "keys" in capture and prefix["keys"] != capture["keys"])
                    or anchor.get("root") and (not prefix or prefix["root"] != anchor["root"])):
                conflicts.append(anchor)
            else:
                consistent += 1
                matched.append(anchor)
        else:
            conflicts.append(anchor)


    matching_sequences = {a["seq"] for a in matched}
    timeline = []
    for anchor in witness["anchors"]:
        if anchor["collector_fingerprint"] == key and anchor["status"] == "ok":
            if anchor["event_count"] > count:
                continue
            if anchor["seq"] not in matching_sequences:
                anchor = {**anchor, "status": "conflict"}
        timeline.append(anchor)
    periods, gaps = witnessed_periods({**witness, "anchors": timeline}, key)
    verified_through = max((a["event_count"] for a in matched), default=0)
    continuity_through = max((a["event_count"] for a in matched if a.get("root")), default=0)
    invalid = sum(1 for a in witness["anchors"] if a["status"] == "invalid")
    exact = [a for a in matched if a["event_count"] == count]
    fresh = [a for a in exact if a.get("freshness", {}).get("verified")]
    sealed_days = [d for d in witness.get("days", []) if d["bitcoin"] == "confirmed"
                   and any(a["seq"] <= d["to_seq"] for a in exact)]
    late = {a["seq"] for a in beyond if a["status"] != "ok"}
    problems = sorted(a["seq"] for a in witness["anchors"]
                      if a["status"] != "ok" and a["seq"] not in late and a["seq"] not in explained)
    days = []
    for day in witness.get("days", []):
        index = bisect.bisect_left(problems, day["from_seq"])
        if (late or explained) and day["status"] == "fail" and (index == len(problems) or problems[index] > day["to_seq"]):
            day = {**day, "status": "ok" if day["checks"].get("ok") else "no_response_only"}
        days.append(day)
    highest = max((a["event_count"] for a in beyond), default=None)
    return {"witness_fingerprint": witness["fingerprint"], "anchors_for_this_key": len(mine),
            "other_keys": len(witness["anchors"]) - len(mine) - invalid, "invalid_answers": invalid,
            "consistent": consistent, "conflicts": conflicts, "export_created_at": created,
            "after_export": later, "anomalies": anomalies, "no_response": len(witness["no_response"]),
            "seen_after_export": {"event_count": highest, "at": next(a["at"] for a in beyond if a["event_count"] == highest)}
            if beyond else None,
            "witnessed": periods, "witness_gaps": gaps,
            "verified_through_event": verified_through, "unwitnessed_events": count - verified_through,
            "continuity_verified_through_event": continuity_through,
            "export_head_witnessed": any(a["event_count"] == count for a in matched),
            "export_head_witness_records": [a["seq"] for a in matched if a["event_count"] == count],
            "witness_key_pinned": bool(witness.get("key_pinned")),
            "collector_keys": witness.get("collector_keys", {}).get(key),
            "days": days, "missing_days": witness.get("missing_days", []),
            "head_not_before": min((a["freshness"]["not_before"] for a in fresh), default=None),
            "head_bitcoin_block_time": min((d["bitcoin_block_time"] for d in sealed_days), default=None),
            "head_witnessed_at": min((a["at"] for a in exact), default=None),
            "head_witness_record": min((a["seq"] for a in exact), default=None)}


ASSURANCE_TIERS = ("self_attested", "timestamped", "witnessed", "fresh", "witness_anchored", "sealed")
EVIDENCE_PROFILES = ("integrity", "evidence", "attested")
CONDITION_LABELS = {"integrity": "Integrity", "signer": "Signer key", "external_time": "External time",
                    "head_binding": "Witness with its own key", "checkpoint": "Retained checkpoint",
                    "environment": "Attested collection run"}
CONDITION_ROLE = {"integrity": "required", "signer": "required", "external_time": "required",
                  "head_binding": "supporting", "checkpoint": "supporting", "environment": "supporting"}
ROLE_LABELS = {"required": "Required conditions", "supporting": "Supporting records, not part of the minimum"}
CONDITION_SCOPE = {"integrity": "The archive is unchanged since the collector signed it.",
                   "signer": "The signing key is the collector key the recipient retained.",
                   "external_time": "A third party confirms that the covered records existed by the stated time.",
                   "head_binding": "A second key retained the journal head. Who holds that key is shown by the custodian's key-control record, kept with its fingerprint.",
                   "checkpoint": "Records up to the checkpoint match a journal state signed with the collector key. "
                                 "They are bound only if the recipient obtained it before this archive, through another channel.",
                   "environment": "The signing key was created inside the attested collection run."}
MINIMUM_NAMES = {"signer": "confirmed signer key", "external_time": "external time from a third party covering the last record"}


def assurance(result):
    witness = result.get("witness") or {}
    anchors = result.get("anchors") or []
    stamps = [a for a in anchors if a.get("event_count") == result.get("events") and (
        a.get("kind") == "rfc3161" and a.get("signature", "").startswith("checked against") or
        a.get("kind") == "opentimestamps" and a.get("status") == "confirmed")]
    times = [a["time"] for a in stamps]
    times += [e["proven_from"] for e in (result.get("evidence_records") or {}).get("records", [])
              if str(e.get("signature", "")).startswith("checked against")
              and (e.get("subject") == "export" or e.get("event_count") == result.get("events"))]
    times += [witness[name] for name in ("head_bitcoin_block_time", "head_telegram_post_time") if witness.get(name)]
    runtime = result.get("runtime_attestation") or {}
    if runtime.get("verified") is True and runtime.get("key_origin") == "created" and runtime.get("attested_at"):
        times.append(runtime["attested_at"])
    independent = bool(witness.get("witness_key_pinned") and witness.get("export_head_witnessed")
                       and witness.get("witness_fingerprint") != result.get("fingerprint"))
    days = witness.get("days", result.get("days", []))
    missing = witness.get("missing_days", result.get("missing_days", []))
    bad_witness = bool(witness.get("conflicts") or witness.get("anomalies") or any(d["status"] == "fail" for d in days))
    complete_days = bool(days and not missing and all(d["bitcoin"] == "confirmed" for d in days)
                         and witness.get("head_bitcoin_block_time"))
    tdx = tdx_condition(result["tdx"]) if result.get("tdx") else None
    ladder = [
        {"tier": "self_attested", "status": "pass", "detail": "signature, hashes and applicable chain/manifest checks"},
        {"tier": "timestamped", "status": "pass" if times else "absent",
         "detail": ("external timestamp covering the export head: " + min(times)
                    + "; Bitcoin dates are block-header times; TSA dates depend on the trusted authority")
                   if times else "no authenticated external time covering the export head"},
        {"tier": "witnessed", "status": "fail" if bad_witness else "pass" if independent else "absent",
         "detail": ("witness " + str(witness.get("witness_fingerprint")) + "; records 1.." + str(result.get("events"))
                    + "; witness clock " + str(witness.get("head_witnessed_at"))) if independent else "no pinned witness with its own key at the export head"},
        {"tier": "fresh", "status": "pass" if independent and witness.get("head_not_before") else "absent",
         "detail": "relay-confirmed drand challenge; not before " + str(witness.get("head_not_before"))
                   if witness.get("head_not_before") else "no independently checked drand binding for the export head"},
        {"tier": "witness_anchored", "status": "fail" if bad_witness else "pass" if independent and complete_days else "absent",
         "detail": "Bitcoin-confirmed daily seals: " + str(sum(d["bitcoin"] == "confirmed" for d in days))
                   + "; missing days: " + str(len(missing))},
        {"tier": "sealed", "status": "pass" if runtime.get("verified") is True and runtime.get("key_origin") == "created" else "absent",
         "detail": runtime.get("limitation") or (english(tdx[1], **tdx[2]) if tdx else
                                                 "no independently checked runtime attestation bound to this export and a created key")},
    ]
    tier = "self_attested"
    for row in ladder:
        if row["status"] != "pass":
            break
        tier = row["tier"]
    return {"tier": tier, "ladder": ladder, "scope": "complete exported head; coverage reports observation continuity"}


def assurance_line(result):
    value = result["assurance"]
    if value["tier"] == "self_attested":
        return "ASSURANCE: self_attested · signatures, hashes and record chain"
    witness = result.get("witness") or {}
    detail = (" since #" + str(witness["head_witness_record"]) + " (" + str(witness["head_witnessed_at"]) + ")"
              if witness.get("head_witness_record") else "")
    absent = {row["tier"] for row in value["ladder"] if row["status"] != "pass"}
    limits = [text for tier, text in (("fresh", "not fresh"), ("witness_anchored", "witness not anchored"),
                                    ("sealed", "not sealed")) if tier in absent]
    return "ASSURANCE: " + value["tier"] + detail + (" · " + " · ".join(limits) if limits else "")


def forgery_lines(result):
    lines, anchors = [], result.get("anchors") or []
    tsa = [a for a in anchors if a.get("kind") == "rfc3161" and a.get("time")
           and str(a.get("signature", "")).startswith("checked against")]
    if tsa:
        top = max(a["event_count"] for a in tsa)
        names = sorted({(a.get("qualified") or {}).get("service") or str(a.get("service")) for a in tsa if a["event_count"] == top})
        lines.append("Records 1-" + str(top) + " existed by " + min(a["time"] for a in tsa if a["event_count"] == top)
                     + ": changing them needs a new time stamp signed by " + ", ".join(names) + ".")
    ots = [a for a in anchors if a.get("kind") == "opentimestamps" and a.get("status") == "confirmed" and a.get("blocks")]
    if ots:
        top = max(a["event_count"] for a in ots)
        block = min((b for a in ots if a["event_count"] == top for b in a["blocks"]), key=lambda b: b["height"])
        lines.append("Records 1-" + str(top) + " are committed in Bitcoin block " + str(block["height"]) + " ("
                     + str(block["time"]) + "): changing them means rewriting Bitcoin from that block.")
    ladder = {row["tier"]: row for row in (result.get("assurance") or {}).get("ladder", [])}
    if ladder.get("witnessed", {}).get("status") == "pass":
        lines.append("A separate witness key retained the head (" + ladder["witnessed"]["detail"]
                     + "): changing those records also needs that key.")
    if ladder.get("sealed", {}).get("status") == "pass":
        lines.append("GitHub's signed build provenance (Sigstore, issued to the run's GitHub OIDC identity) binds this archive "
                     "to a run of the approved workflow " + str((result.get("runtime_attestation") or {}).get("workflow"))
                     + " on a GitHub-hosted runner, where the approved code creates the collector key and a new Telegram "
                     "session: changing the archive needs a new attestation from a run of that workflow, or a break of "
                     "GitHub Actions or Sigstore. The runner's hardware isolation is not attested.")
    if not lines:
        lines.append("No external time was checked in this run: use --tsa-ca or --check-bitcoin for the archive's "
                     "timestamps, or add a witness.")
    cp = result.get("checkpoint_drand_anchor") or {}
    if isinstance(cp.get("round"), int):
        lines.append("The checkpoint at record " + str(result.get("checkpoint_event_count")) + " was signed no earlier than "
                     + drand_time(cp["round"]) + " (drand round " + str(cp["round"]) + ", "
                     + ("confirmed by relays" if cp.get("confirmed_by_relays") else "run with --check-drand to confirm") + ").")
    return ["Any change to a record breaks the hash chain and the Ed25519 signatures."] + lines


def english(text, **values):
    for name, value in values.items():
        text = text.replace("{" + name + "}", str(value))
    return text


def tdx_condition(tdx):
    failed = next((q for q in tdx["quotes"] if q["status"] not in ("pass", "partial")), None)
    if failed:
        return "missing", "Intel TDX check failed: {detail}", {"detail": (
            "record " + str(failed["record"]) + ": " if "record" in failed else "") + failed["detail"]
            + (" (" + failed["error"] + ")" if failed.get("error") else "")}
    unchecked = sum(q["status"] == "partial" for q in tdx["quotes"])
    if unchecked:
        return ("partial", "{count} Intel TDX quote(s) verified offline and bound to the collector key; {missing} without "
                           "Intel's collateral, so their TCB status, Intel's revocation lists, QE Identity and TDX module "
                           "are not checked; the code the VM ran is not checked here",
                {"count": len(tdx["quotes"]), "missing": unchecked})
    return ("partial", "{count} Intel TDX quote(s) verified offline and bound to the collector key; the code the VM ran "
                       "is not checked here", {"count": len(tdx["quotes"])})


def condition(cid, status, how, text, **values):
    return {"id": cid, "role": CONDITION_ROLE[cid], "status": status, "scope": CONDITION_SCOPE[cid], "how": how,
            "detail": english(text, **values), "text": text, "values": values}


def evidence_conditions(result, kind="evidence"):
    events, fp = result.get("events"), result.get("fingerprint") or ""
    witness, anchors = result.get("witness") or {}, result.get("anchors") or []
    journal = kind == "evidence"
    integrity = (("{records} records, {files} files", {"records": events, "files": result.get("files_checked")})
                 if events is not None and result.get("files_checked") is not None else ("signature and content hashes", {}))
    rows = [condition("integrity", "met", "record signatures, hash chain, manifest and file hashes", integrity[0], **integrity[1]),
            condition("signer", "met" if result.get("key_pinned") else "missing",
                      "--fingerprint with the collector fingerprint the recipient retained",
                      "collector {fingerprint}… matches the fingerprint you supplied" if result.get("key_pinned")
                      else "collector {fingerprint}… not compared with a retained fingerprint", fingerprint=fp[:16])]
    checked = [a for a in anchors if a.get("kind") == "rfc3161" and str(a.get("signature", "")).startswith("checked against")
               or a.get("kind") == "opentimestamps" and a.get("status") == "confirmed"]
    times = [a["time"] for a in checked if a.get("event_count") == events and a.get("time")]
    records = (result.get("evidence_records") or {}).get("records", [])
    proven = [e for e in records if str(e.get("signature", "")).startswith("checked against")]
    covered = [(events if e.get("subject") == "export" else e.get("event_count") or 0, e["proven_from"]) for e in proven]
    times += [at for count, at in covered if count == events]
    if witness.get("export_head_witnessed") and not witness.get("conflicts"):
        times += [witness[name] for name in ("head_bitcoin_block_time", "head_telegram_post_time") if witness.get(name)]
    runtime = result.get("runtime_attestation") or {}
    attested = runtime.get("verified") is True and runtime.get("key_origin") == "created"
    if attested and runtime.get("attested_at"):
        times.append(runtime["attested_at"])
    unchecked = [a for a in anchors if a not in checked] + [e for e in records if e not in proven]
    stamped = max([a.get("event_count") or 0 for a in checked] + [count for count, _ in covered], default=0)
    qualified = next((a for a in checked if a.get("event_count") == events and a.get("qualified") and a.get("time")), None)
    if qualified:
        status, text, values = ("met", "last exported record existed by {time}; qualified eIDAS time stamp from {service}",
                                {"time": qualified["time"], "service": qualified["qualified"]["service"]})
    elif times:
        status, text, values = "met", "last exported record existed by {time}", {"time": min(times)}
    elif checked or covered:
        status, text, values = "partial", "records 1–{through} existed by {time}", {
            "through": stamped, "time": min([a.get("time") or "?" for a in checked if (a.get("event_count") or 0) == stamped]
                                            + [at for count, at in covered if count == stamped])}
    elif unchecked:
        status, text, values = ("unchecked", "{count} timestamp proof(s) present; check them with --tsa-ca or --check-bitcoin",
                                {"count": len(unchecked)})
    else:
        status, text, values = "missing", "no external timestamp in this archive", {}
    rows.append(condition("external_time", status,
                          "RFC 3161 with --tsa-ca, OpenTimestamps with --check-bitcoin, a witness post read from t.me with --channel, "
                          "witness Bitcoin seals or a checked GitHub attestation"
                          if journal else "in the evidence journal ZIP: --tsa-ca or --check-bitcoin", text, **values))
    drand = ((result.get("outside") or {}).get("drand") or {}).get("checked") or {}
    if drand.get("confirmed"):
        rows[-1]["drand"] = ", ".join(drand.get("relays") or [])
        rows[-1]["detail"] += " · drand rounds confirmed by " + rows[-1]["drand"]
    own_key = bool(witness.get("witness_key_pinned") and witness.get("witness_fingerprint") not in (None, fp)
                   and not witness.get("conflicts"))
    through = (witness.get("verified_through_event") or 0) if own_key else 0
    if journal and through:
        text, values = "records 1–{through} of {total} retained by a witness with its own key", {"through": through, "total": events}
    elif journal:
        text, values = "no witness with its own key", {}
    else:
        text, values = "this archive type carries no journal checkpoints; verify the evidence journal", {}
    rows.append(condition("head_binding", "met" if journal and own_key and witness.get("export_head_witnessed")
                          else "partial" if journal and through else "missing",
                          "--witness with --witness-fingerprint of a key other than the collector key" if journal
                          else "in the evidence journal ZIP: --witness with --witness-fingerprint", text, **values))
    if journal:
        retained = result.get("checkpoint_event_count")
        rows.append(condition("checkpoint", "met" if retained and retained == events else "partial" if retained else "missing",
                              "--checkpoint received before this archive, through another channel",
                              "records 1–{through} of {total} match the checkpoint you supplied" if retained
                              else "no checkpoint supplied", **({"through": retained, "total": events} if retained else {})))
    if result.get("tdx") and not attested:
        status, text, values = tdx_condition(result["tdx"])
        rows.append(condition("environment", status, "compose and OS image: python -m tgwitness.cloud verify", text, **values))
    else:
        rows.append(condition("environment", "met" if attested else "missing",
                              "--sealed-attestation with --sealed-policy for a GitHub Actions run; Intel TDX: python -m tgwitness.cloud verify"
                              if journal else "in the evidence journal ZIP: --sealed-attestation with --sealed-policy",
                              "collection ran in the attested workflow {workflow}" if attested
                              else "no attested collection run checked here",
                              **({"workflow": runtime.get("workflow")} if attested else {})))
    met = {row["id"] for row in rows if row["status"] == "met"}
    missing = [item for item in ("signer", "external_time") if item not in met]
    minimum = not missing
    bound = events if minimum else stamped
    options = [] if "signer" in met else ["--fingerprint FINGERPRINT"]
    if journal and "external_time" in missing:
        options += sorted({"--tsa-ca TSA-ROOT.pem" if a.get("kind") == "rfc3161" else "--check-bitcoin" for a in unchecked
                           if a.get("event_count") == events and (a.get("kind") == "rfc3161" or a.get("status") == "bitcoin-unverified")}) \
            or ["--witness WITNESS.zip", "--channel https://t.me/s/WITNESS_CHANNEL"]
    return {"profile": "attested" if minimum and "environment" in met else "evidence" if minimum else "integrity",
            "minimum_met": minimum, "missing": missing, "records": events,
            "bound_through": bound if "signer" in met else 0, "conditions": rows,
            "next_options": options, "journal_needed": not journal and "external_time" in missing,
            "minimum": "integrity, confirmed signer key, and external time from a third party covering the last exported "
                       "record: RFC 3161, Bitcoin, a witness post read from t.me or an attested collection run"}


def next_lines(evidence, t=None):
    t = t or english
    lines = [t("Next step: run verify.py again with {options}", options=" ".join(evidence["next_options"]))] \
        if evidence.get("next_options") else []
    if evidence.get("journal_needed"):
        lines.append(t("This archive type carries no checkpoints or timestamps: the last record is bound in the evidence "
                       "journal of the same workspace. Verify that ZIP with --fingerprint and --tsa-ca, --check-bitcoin "
                       "or --witness with --channel."))
    return lines


def evidence_line(evidence, t=None):
    t = t or english
    if evidence["minimum_met"]:
        return t("EVIDENCE: minimum met · profile {profile}", profile=evidence["profile"])
    if evidence.get("bound_through"):
        return t("EVIDENCE: minimum met up to record {through} of {total} · later records need a binding",
                 through=evidence["bound_through"], total=evidence.get("records"))
    return t("EVIDENCE: minimum not met · missing: {items}",
             items="; ".join(t(MINIMUM_NAMES.get(item, item)) for item in evidence["missing"]))


def requested_checks_unavailable(args, result):
    missing = []
    witness = result.get("witness") or {}
    if getattr(args, "check_drand", False):
        drand = ((result.get("outside") or {}).get("drand") or {}).get("checked") or {}
        if drand.get("unavailable") or (result.get("freshness") or {}).get("unavailable") \
                or (witness.get("freshness") or {}).get("unavailable"):
            missing.append("--check-drand: no drand relay answered")
    if getattr(args, "check_bitcoin", False):
        proofs = [a for a in result.get("anchors") or [] if a.get("kind") == "opentimestamps"]
        proofs += [p for d in (witness.get("days") or result.get("days") or []) for p in d.get("proofs", [])]
        if any(p.get("check") == "unavailable" for p in proofs):
            missing.append("--check-bitcoin: Bitcoin header sources unreachable")
    return missing


def channel_texts(source):
    source = str(source)
    if source.startswith(("http://", "https://")):
        import urllib.parse
        import urllib.request
        posts, before = [], None
        for _ in range(200):
            url = source + (("&" if "?" in source else "?") + "before=" + str(before) if before else "")
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "TgWitness-verify",
                                                                             "Accept-Language": "en"}),
                                        timeout=30) as response:
                live = all(telegram_page(address) for address in (url, response.geturl()))
                page = response.read(MAX_SMALL_MEMBER_BYTES).decode("utf-8", "replace")
            ids = [int(n) for n in re.findall(r'data-post="[^"/]+/(\d+)"', page)]
            for block in re.split(r'data-post="', page)[1:]:
                number, text, meta = CHANNEL_POST.match(block), CHANNEL_TEXT.search(block), CHANNEL_META.search(block)
                stamp = CHANNEL_TIME.search(meta.group(1)) if live and meta else None
                posts.append((int(number.group(1)) if number else None, stamp.group(1) if stamp else None,
                              (text.group(1) if text else "") if live else block,
                              ("edited" if post_edited(meta.group(1)) else "telegram") if stamp else None))
            if not ids or (before is not None and min(ids) >= before):
                break
            before = min(ids)
        return posts
    if Path(source).stat().st_size > MAX_JSON_BYTES:
        raise ValueError(Path(source).name + " exceeds the verifier's size limit")
    text = Path(source).read_text(encoding="utf-8", errors="replace")
    if source.lower().endswith(".json"):
        data = json.loads(text)
        found = []
        for message in data.get("messages", []):
            body = message.get("text", "")
            if isinstance(body, list):
                body = "".join(part if isinstance(part, str) else part.get("text", "") for part in body)
            found.append((message.get("id"), message.get("date"), body, "supplied"))
        return found
    return [(None, None, text, None)]


def check_channel(witness, source):
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(witness["public_key"], validate=True))
    matching, invalid, differing, foreign, dates, live, edited = set(), [], [], 0, {}, {}, set()
    for message_id, date, text, origin in channel_texts(source):
        for body, signature in WITNESS_TOKEN.findall(text):
            try:
                raw = unb64url(body)
                key.verify(unb64url(signature), raw)
                statement = strict_json(raw)
            except Exception:
                invalid.append(message_id)
                continue
            if statement.get("witness") != witness["fingerprint"]:
                foreign += 1
                continue
            expected = witness["statements"].get(statement.get("seq"))
            if expected != statement:
                differing.append(statement.get("seq"))
            else:
                matching.add(statement["seq"])
                if origin == "edited":
                    edited.add(statement["seq"])
                elif date:
                    dates[statement["seq"]] = date
                    moment = telegram_time(date) if origin == "telegram" else None
                    if moment:
                        live[statement["seq"]] = min(live.get(statement["seq"]) or "~", moment)
    posted = set(witness["posted"])
    return {"matching": len(matching), "matching_records": sorted(matching),
            "invalid_signatures": invalid, "differ_from_journal": differing,
            "other_witnesses": foreign,
            "posted_but_not_found": sorted(posted - matching),
            "never_posted": sorted(set(witness["statements"]) - posted),
            "telegram_post_dates": dates, "telegram_live_dates": live, "edited_posts": sorted(edited),
            "post_date_verification": "read-from-telegram" if live else "supplied" if dates else "not-performed"}


def post_edited(meta):
    head = re.sub(r'<span class="tgme_widget_message_from_author".*?</span>', "",
                  meta.split('<a class="tgme_widget_message_date"')[0], flags=re.S)
    return bool(re.sub(r"<[^>]+>|&nbsp;|[\s,]", "", head))


def telegram_page(address):
    import urllib.parse
    parts = urllib.parse.urlsplit(address)
    return parts.scheme == "https" and parts.hostname in TELEGRAM_PAGES and parts.path.startswith("/s/")


def telegram_time(value):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment.astimezone(timezone.utc).isoformat() if moment.tzinfo else None


def channel_head_time(witnessed, check):
    live = (check or {}).get("telegram_live_dates") or {}
    floor = witnessed.get("head_not_before")
    return min((live[seq] for seq in witnessed.get("export_head_witness_records") or []
                if seq in live and not (floor and witness_moment(live[seq]) < witness_moment(floor))), default=None)


def verify_dossier(path, expected_fingerprint=None, bundle=None):
    value = read_json_file(path)
    statement = authenticate_statement(value)
    if not is_format(statement.get("format"), "dossier-v1"):
        raise VerifierTooOld("Unsupported profile format")
    fp = fingerprint(statement["public_key"])
    if expected_fingerprint and fp != expected_fingerprint:
        raise ValueError("Public key differs from the independently trusted fingerprint")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(statement["public_key"], validate=True)).verify(
        base64.b64decode(value["signature"], validate=True), canonical(statement))
    result = {"format": statement["format"], "fingerprint": fp, "chat": statement.get("chat"),
              "people": len(statement.get("people", [])), "built_at": statement.get("built_at"),
              "producer": statement.get("producer"), "key_pinned": bool(expected_fingerprint), "records_checked": 0}
    if bundle:
        with open_archive(bundle) as archive:
            if read_manifest(archive)["public_key"] != statement["public_key"]:
                raise ValueError("The evidence export was signed by another workspace key")
        verify_bundle(bundle, fp)
        wanted = {int(seq): digest for seq, digest in statement.get("record_hashes", {}).items()}
        found = bundle_hashes(bundle, wanted)
        for seq, digest in wanted.items():
            if found.get(seq) != digest:
                raise ValueError("Profile fact refers to record " + str(seq) + ", which the export does not contain")
        result["records_checked"] = len(wanted)
    return result


def verify_public_proof(path, collector_fingerprint=None, witness_fingerprint=None, bundle=None):
    value = read_json_file(path)
    statement = authenticate_statement(value, "witness_public_key")
    if not is_format(statement.get("format"), "public-proof-v1"):
        raise VerifierTooOld("Unsupported public proof")
    public = statement["witness_public_key"]
    fp = fingerprint(public)
    if witness_fingerprint and fp != witness_fingerprint:
        raise ValueError("Public proof witness differs from the trusted fingerprint")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
        base64.b64decode(value["signature"], validate=True), canonical(statement))
    pin = statement["collector_fingerprint"]
    if collector_fingerprint and pin != collector_fingerprint:
        raise ValueError("Public proof collector differs from the trusted fingerprint")
    capture, checkpoint = statement.get("capture"), statement.get("checkpoint")
    result = {"format": statement["format"], "alias": statement["alias"], "observed_at": statement["observed_at"],
              "status": statement["status"], "collector_fingerprint": pin, "witness_fingerprint": fp,
              "keys_pinned": bool(collector_fingerprint and witness_fingerprint),
              "capture_signature_verified": False, "evidence_counters_checked": False}
    if capture is not None:
        captured = verify_capture(capture, checkpoint["statement"])
        Ed25519PublicKey.from_public_bytes(base64.b64decode(captured["public_key"], validate=True)).verify(
            base64.b64decode(checkpoint["signature"], validate=True), canonical(checkpoint["statement"]))
        if statement["status"] == "ok" and fingerprint(captured["public_key"]) != pin:
            raise ValueError("Capture proof was signed by another collector")
        result.update(capture_signature_verified=True, counts=captured["counts"], event_count=captured["event_count"],
                      head_hash=captured["head_hash"], last_message_at=captured.get("last_message_at"))
        if bundle:
            verify_bundle(bundle, pin)
            check_capture_prefix(capture, bundle)
            result["evidence_counters_checked"] = True
    elif statement["status"] == "ok" or bundle:
        raise ValueError("Proof contains no signed capture counters")
    return result


def verify_history_report(path, expected_fingerprint=None, bundle=None):
    value = read_json_file(path)
    statement = authenticate_statement(value)
    if not is_format(statement.get("format"), "history-report-v1"):
        raise VerifierTooOld("Unsupported history progress report")
    public = statement["public_key"]
    fp = fingerprint(public)
    if expected_fingerprint and fp != expected_fingerprint:
        raise ValueError("Public key differs from the independently trusted fingerprint")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
        base64.b64decode(value["signature"], validate=True), canonical(statement))
    sources = statement["sources"]
    ids = [s["chat_id"] for s in sources]
    if (any(type(cid) is not int for cid in ids) or len(set(ids)) != len(ids)
            or type(statement["sources_total"]) is not int or len(ids) != statement["sources_total"]):
        raise ValueError("History report source list is inconsistent")
    for key in ("captured", "unavailable"):
        if (type(statement[key]) is not int or any(type(s[key]) is not int or s[key] < 0 for s in sources)
                or sum(s[key] for s in sources) != statement[key]):
            raise ValueError("History report counts are inconsistent")
    checkpoint = statement["checkpoint"]
    boundary = checkpoint["statement"]["event_count"]
    if type(boundary) is not int or boundary < 0:
        raise ValueError("Invalid history report checkpoint")
    verify_checkpoint(checkpoint, public, boundary, lambda seq: checkpoint["statement"]["head_hash"])
    checked = False
    if bundle:
        verify_bundle(bundle, fp, checkpoint)
        counts = {cid: {"captured": 0, "unavailable": 0} for cid in ids}
        observed_sources = None
        cursors, cursor_format = {}, None
        with open_archive(bundle) as archive, archive.open("events.jsonl") as stream:
            for line in bounded_lines(stream):
                event = strict_json(line)
                if event["seq"] > boundary:
                    break
                payload = event["payload"]
                if payload.get("history_run_id") != statement["id"]:
                    continue
                if event["kind"] == "history.started":
                    observed_sources = payload["sources"]
                    cursor_format = payload.get("cursor_format")
                    if payload["account_id"] != statement["account_id"]:
                        raise ValueError("History report account differs from the journal")
                    if cursor_format and payload["options"] != statement.get("options"):
                        raise ValueError("History report options differ from the journal")
                elif event["kind"] == "history.cursor":
                    cursors[event["chat_id"]] = event
                elif event["kind"] in ("message.snapshot", "history.message.unavailable"):
                    if event["chat_id"] not in counts:
                        raise ValueError("History report omits an acquired source")
                    key = "captured" if event["kind"] == "message.snapshot" else "unavailable"
                    counts[event["chat_id"]][key] += 1
        if observed_sources is None or set(observed_sources) != set(ids):
            raise ValueError("History report source plan differs from the journal")
        if any(counts[s["chat_id"]] != {key: s[key] for key in ("captured", "unavailable")} for s in sources):
            raise ValueError("History report counts differ from the journal")
        if cursor_format:
            for source in sources:
                cursor = cursors.get(source["chat_id"])
                state = {key: source[key] for key in ("run_id", "chat_id", "title", "position", "phase",
                    "upper_id", "offset_id", "captured", "unavailable", "error", "metadata")}
                state["metadata"] = json.loads(state["metadata"])
                if (cursor is None or source.get("cursor_seq") != cursor["seq"]
                        or source.get("cursor_hash") != cursor["hash"]
                        or canonical(state) != canonical(cursor["payload"]["state"])):
                    raise ValueError("History report cursor differs from the journal")
        checked = True
    return {"format": statement["format"], "fingerprint": fp, "key_pinned": bool(expected_fingerprint),
            "history_run_id": statement["id"], "phase": statement["phase"], "captured": statement["captured"],
            "unavailable": statement["unavailable"], "sources_total": statement["sources_total"],
            "evidence_counts_checked": checked, "checkpoint_event_count": boundary,
            "limitation": "Journal comparison checks the source plan, account, message counters and available signed cursors. "
                          "Other progress fields are retained as signed collector statements. Review source attribution "
                          "and coverage with the acquisition record."}



VERDICT_FORMAT = "tgwitness-evidence-verdict-v1"
VERDICT_STATUSES = ("met", "partial", "missing", "unchecked", "failed", "not_applicable")
# Stable check identifiers, in the order every view lists them, with what each establishes and how it is checked.
VERDICT_CHECKS = {
    "archive_integrity": ("Archive integrity", "The files are the ones the collector signed in the manifest.",
                          "manifest signature and the SHA-256 of every file"),
    "journal_integrity": ("Journal integrity", "No record was changed, removed or inserted after it was signed.",
                          "record signatures and the hash chain"),
    "signer_binding": ("Signer identity binding", "The signing key is the collector key the recipient retained.",
                       "--fingerprint with the fingerprint obtained from the sender through another channel"),
    "source_provenance": ("Source provenance", "How the collector obtained the records.",
                          "the source recorded with each record and the collection software records"),
    "collection_completeness": ("Collection completeness", "Which periods and message numbers were observed.",
                                "coverage periods, recorded gaps and message numbers not observed"),
    "independent_timestamp": ("Independent timestamp", "A third party confirms that the records existed by a time.",
                              "RFC 3161 with --tsa-ca, OpenTimestamps with --check-bitcoin"),
    "independent_witness": ("Independent witness", "A key other than the collector key retained the journal head.",
                            "--witness with --witness-fingerprint, or a checkpoint retained before this archive"),
    "environment_attestation": ("Environment attestation", "The records were collected in an attested environment.",
                                "--sealed-attestation; Intel TDX: python -m tgwitness.cloud verify"),
    "certificate_trust": ("Certificate trust", "The timestamp authority's certificate chains to a root the "
                          "recipient trusts.", "--tsa-ca with the authority's root certificate"),
    "certificate_revocation": ("Certificate revocation", "The authority's certificate was not revoked when it "
                               "stamped.", "OCSP or CRL responses stored with the timestamp"),
    "rendering_attestation": ("Rendering attestation", "What a signed image shows was drawn from the records.",
                              "the attestation level of the image signature file"),
}
VERDICT_LABELS = {"met": "met", "partial": "partly met", "missing": "not met", "unchecked": "not checked",
                  "failed": "failed", "not_applicable": "does not apply"}
SIGNATURE_LIMIT = ("A valid signature shows that the collector recorded these bytes. It does not show who wrote a "
                   "message or what Telegram displayed to others.")
COMPLETENESS_LIMIT = "Completeness covers what this collector could observe, not messages Telegram never delivered to it."
QUALIFIED_LIMIT = "A valid certificate chain is a technical result; it does not by itself establish a qualified legal status."


def verdict_check(cid, status, reason, text, evidence=(), limitations=(), **values):
    if status not in VERDICT_STATUSES:
        raise ValueError("Unknown verdict status: " + str(status))
    title, scope, method = VERDICT_CHECKS[cid]
    return {"id": cid, "status": status, "reason": reason, "title": title, "scope": scope, "method": method,
            "evidence": list(evidence), "limitations": list(limitations), "text": text, "values": values,
            "detail": english(text, **values)}


def verdict(checks, **summary):
    ordered = sorted(checks, key=lambda item: list(VERDICT_CHECKS).index(item["id"]))
    return {"format": VERDICT_FORMAT, "checks": ordered, **summary}


def from_condition(cid, row, reasons, evidence=(), limitations=()):
    """A check taken over from the evidence conditions, so that both say the same."""
    status = {"met": "met", "partial": "partial", "missing": "missing", "unchecked": "unchecked"}.get(row["status"],
                                                                                                   "unchecked")
    return verdict_check(cid, status, reasons[status], row["text"], evidence, limitations, **row["values"])


def evidence_verdict(result, kind="evidence", evidence=None):
    """The verdict of a checked archive, from the verification result itself; views only present it."""
    evidence = evidence or evidence_conditions(result, kind)
    rows = {row["id"]: row for row in evidence["conditions"]}
    events, files = result.get("events"), result.get("files_checked")
    checks = [verdict_check("archive_integrity", "met", "manifest_and_files_match",
                            "{files} files match the signed manifest" if files is not None else "the signed manifest matches",
                            ("manifest.json", "manifest.sig"), files=files)]
    if events is None:
        checks.append(verdict_check("journal_integrity", "not_applicable", "no_journal_records",
                                    "this archive carries no journal records"))
    else:
        checks.append(verdict_check("journal_integrity", "met", "signatures_and_chain_verified",
                                    "{records} record signatures and hash links verified", ("events.jsonl",),
                                    records=events))
    checks.append(from_condition("signer_binding", rows["signer"], {
        "met": "fingerprint_matches", "partial": "fingerprint_not_supplied", "missing": "fingerprint_not_supplied",
        "unchecked": "fingerprint_not_supplied"}))
    coverage = result.get("coverage") or {}
    sources = coverage.get("record_sources") or {}
    if sources:
        checks.append(verdict_check("source_provenance", "partial", "sources_recorded_authorship_not_established",
                                    "{records} records name how the collector received them: {sources}",
                                    ("events.jsonl", "coverage.json"), (SIGNATURE_LIMIT,),
                                    records=sum(value for value in sources.values() if isinstance(value, int)),
                                    sources=", ".join(sorted(map(str, sources)))))
    else:
        checks.append(verdict_check("source_provenance", "unchecked", "sources_not_listed",
                                    "this archive does not list how its records were received", (), (SIGNATURE_LIMIT,)))
    if coverage:
        gaps = len(coverage.get("gaps") or [])
        unobserved = sum(item.get("not_observed", 0) for item in coverage.get("unobserved_ids") or []
                         if isinstance(item, dict))
        checks.append(verdict_check(
            "collection_completeness", "partial" if gaps or unobserved else "met",
            "gaps_or_numbers_not_observed" if gaps or unobserved else "no_gap_recorded",
            "{gaps} recorded gaps, {unobserved} message numbers not observed", ("coverage.json",), (COMPLETENESS_LIMIT,),
            gaps=gaps, unobserved=unobserved))
    else:
        checks.append(verdict_check("collection_completeness", "unchecked", "coverage_not_included",
                                    "this archive carries no coverage summary", (), (COMPLETENESS_LIMIT,)))
    checks.append(from_condition("independent_timestamp", rows["external_time"], {
        "met": "timestamp_covers_last_record", "partial": "timestamp_covers_part", "missing": "no_timestamp",
        "unchecked": "timestamp_not_validated"}, ("anchors/",)))
    witness = rows.get("head_binding")
    if rows.get("checkpoint") and rows["checkpoint"]["status"] == "met" and (witness or {}).get("status") != "met":
        witness = rows["checkpoint"]
    checks.append(from_condition("independent_witness", witness, {
        "met": "head_retained_by_other_key", "partial": "part_retained_by_other_key", "missing": "no_independent_key",
        "unchecked": "no_independent_key"}))
    checks.append(from_condition("environment_attestation", rows["environment"], {
        "met": "attested_run_checked", "partial": "attestation_partly_checked", "missing": "no_attested_run",
        "unchecked": "attestation_not_checked"}))
    stamps = [a for a in result.get("anchors") or [] if a.get("kind") == "rfc3161"]
    trusted = [a for a in stamps if str(a.get("signature", "")).startswith("checked against")]
    if not stamps:
        checks.append(verdict_check("certificate_trust", "not_applicable", "no_certificate_timestamp",
                                    "no certificate-based timestamp in this archive"))
        checks.append(verdict_check("certificate_revocation", "not_applicable", "no_certificate_timestamp",
                                    "no certificate-based timestamp in this archive"))
    else:
        checks.append(verdict_check(
            "certificate_trust", "met" if len(trusted) == len(stamps) else "partial" if trusted else "unchecked",
            "chain_to_supplied_root" if len(trusted) == len(stamps) else "some_chains_checked" if trusted
            else "roots_not_supplied", "{checked} of {total} timestamp certificates chain to the roots supplied",
            ("anchors/",), (QUALIFIED_LIMIT,), checked=len(trusted), total=len(stamps)))
        states = [(a.get("revocation") or {}).get("status") for a in stamps]
        good = sum(state in ("good", "revoked_after") for state in states)
        checks.append(verdict_check(
            "certificate_revocation", "met" if good == len(states) else "partial" if good else "unchecked",
            "not_revoked_at_stamp_time" if good == len(states) else "revocation_partly_checked" if good
            else "no_revocation_data", "{checked} of {total} timestamp certificates checked against stored OCSP or CRL",
            ("anchors/",), checked=good, total=len(states)))
    checks.append(verdict_check("rendering_attestation", "not_applicable", "no_signed_images",
                                "signed images are checked with their own signature file"))
    return verdict(checks, minimum_met=evidence["minimum_met"], profile=evidence["profile"])


def image_verdict(result):
    checks = [verdict_check("archive_integrity", "met", "images_match_signed_digests",
                            "{pages} images match the SHA-256 in the signature file", ("pages.sig.json",),
                            pages=len(result.get("checked") or ())),
              verdict_check("signer_binding", "met" if result.get("key_pinned") else "missing",
                            "fingerprint_matches" if result.get("key_pinned") else "fingerprint_not_supplied",
                            "signer {fingerprint}… matches the fingerprint you supplied" if result.get("key_pinned")
                            else "signer {fingerprint}… not compared with a retained fingerprint",
                            fingerprint=(result.get("fingerprint") or "")[:16])]
    if result.get("content_rendered_by_signer"):
        checks.append(verdict_check("rendering_attestation", "met", "drawn_by_signer_from_records",
                                    "the signer drew the pages from the listed records", ("pages.sig.json",),
                                    result.get("limitations") or ()))
    else:
        checks.append(verdict_check("rendering_attestation", "partial", "content_not_checked_by_signer",
                                    "the image bytes and records are signed; what the pages show was not checked",
                                    ("pages.sig.json",), result.get("limitations") or ()))
    checks.append(verdict_check(
        "source_provenance", "partial" if result.get("evidence_records_matched") is not None else "unchecked",
        "records_found_in_archive" if result.get("evidence_records_matched") is not None else "archive_not_supplied",
        "{records} shown records found in the signed archive" if result.get("evidence_records_matched") is not None
        else "the evidence archive was not supplied (--evidence)", ("events.jsonl",), (SIGNATURE_LIMIT,),
        records=result.get("evidence_records_matched")))
    return verdict(checks)


def verdict_lines(result_verdict, t=None):
    t = t or english
    lines = []
    for item in result_verdict["checks"]:
        lines.append(t(item["title"]) + ": " + t(VERDICT_LABELS[item["status"]]) + " · " + t(item["text"], **item["values"])
                     + ("" if item["status"] in ("met", "not_applicable") else " · " + t(item["method"])))
        lines += ["  " + t(limit) for limit in item["limitations"]]
    return lines
def producer_line(producer):
    if not producer:
        return "Producer: not named in this (older) archive."
    return ("Producer (signed): " + str(producer.get("software")) + " " + str(producer.get("version")) + " - "
            + str(producer.get("project")) + " - " + str(producer.get("homepage"))
            + (" - commit " + str(producer["commit"]) if producer.get("commit") else "")
            + (" - source files SHA-256 " + str(producer["source_tree_sha256"]) if producer.get("source_tree_sha256") else ""))


def fingerprint_colors(value):
    data = bytes.fromhex(value)
    return [(data[i] * 360 // 256, 68, 40 + data[i + 1] % 24) for i in range(0, 32, 2)]


# BEGIN GENERATED VERIFIER LANGUAGES
# Catalogue SHA-256: 960ff405349099e41703cd4940e5cdbf9ed719ed0a228af0d36f8a088cbe15e1
VERIFIER_LANGUAGE_DATA = (
    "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"
    "Abal9fw0n0A5BQ5mU2ZzfLjM0l8+efLy2cm5b8Zaty60Zy7A5vIa3w+RBuCf82dR2m7KTqXFYejV1iQK5/bJh60bp0mGoupDGYbIaUnfYaaOZXjV"
    "eEdMOCq2ZoVbJJJM/fRC65vD7UNjc5eOz967PXuLig4zHkw8so3p3NIt7QKOdwwlyEekJrTP3JKWY1rDdIrjprKHA2BFC6p3EkomZeOLuas45XtA"
    "wVbBANrEheKUwKpxCxpVo0TMjZ0GyiSBjVxMvvIcSWlUCEhNmITNU53OWL2wWsUalY2CaseXj+e+PUqfrfNU8NPNXzbaopXWkUfzE0dZT+sTCpsf"
    "vwaaL5OXuKlZqRW9cqtVcuwSlJ9g7uqh9vgtp9HUrB4jY+mh+kd4RmIhSWdUgnUod137/g9zxw/bFa4JKdemdfmb1u2p1q3v+Lj4+/ZMz119QlRn"
    "iGPu2l2gDGAQsFJ9ze3d5a0ToHen0SE93zzUPndPa3Qbou11bBaIL8+Mz578mj6izl95dXr+0hFZX7AOWQx89csn92cfXJ2bvkDw8+GwNHAU5jN9"
    "lS7BDlB8Rg2JAOeYfXSCUEPL+cYgMSH89QkscexNFGbgBwJbPn7WKsNrPKNPDL2bl62tZzRP+wiflv07GJh53HrsNl8NKc119psnLx9fbn92Zu7K"
    "uPm+d8shdZLHT3x+uH3+R9xb6QgPdgdcXFW4h7MYrtXPEWo+benRuMMSOe04fqdkE80fuTX37WXVXEfiH5aq7C9geklxg3GYGSMFmnJPy+fl+zWZ"
    "4pbV9GYRiedjVOha334OBrZRok0gQCy+J19YQ8PefjKnOzNmtjASYIzUdYmWySzUbuAWzCujbT77XWt8BjQT2uZypWK/dHymfeNL6UtbrTYqPA55"
    "BB6wEQFsoURChd+A388+OGuOy3Yv4z/yzK5F33tg64CdkPdO0IRpdTtL+0uh7AdftyYeGMs578ovbWXRvz2w/n740R0rX0r3ApN3h8e7fqN+aRJ7"
    "1K9AiWufnEwF35h0rFHDvdZhvL5tG/swP9j9gx0VXHPo5uVCNXGAgBkupKgeYEYrr5tUd/g79r8IduFCdsvrszf2M3uh9RIPMQ/w27aEldsF1hly"
    "mmY+eIDZr/4TvyQgwtjiTIwrrjA09TBVvHQ19wXCBICeboOOcZ+HZY7LfiPLK7kbF84IVwH4AyNiskjEBmGlHa6hGP4NyebkPfyJpaV5xmtqbIsR"
    "uSORgSQIud5iYLe+cug14Q3Dv7M/C58JrJGIjQlM845a2AwcwoG2dAaikTIZv3FNmCFodRqBR9oe5qwvBr0tzuCZnTkMqs7Lx/tnr18P5CTZX+Is"
    "oJnrzFdRITL+K/XYpEwB9gWrWlYLpxY72kIWwx5uKN2vlw9PwD6whW+/WzU3+S13irSbxr/o+g1WJOLYRFhlkoLwK/i/l0++Btu+NXWldflUwH69"
    "CaElJFugx65EXzAu2nHqkzxql2iv17+PjYuWPHWI3QbyqBuPBA41QTMKofVHdBqetUOmBG2n6wuninXEDnTuNXasAfm0Jr5HW8+7i2igPXwGmph9"
    "H/7Erk2+TdYFhsXV0TA1sIsMGKMq/sks2UTdjJaLJgEo91On2FcGRhX/QFr+Izxg0O9460i881UEYwtuqeOtTh7rZUWf4OU0O5G1Lrcgnmb22R1R"
    "WGZQoKcXhwYNcbrZO89BuWQep9Uj42ClokmiEa8jkDtMd4r8XYZUcAYy4tChSMYSm/lx1EQmXJceGlQ+lGeEFn+r2ennvmz+wHnkaGxJMNenPWzd"
    "uoZOmlvX4BNh0vnxm3MnnrHFLhkHw3HNcHleCbqzDFcncTJoNRceWesvVs3U4/BR6nFIZQlAzyqhB7NS19oLecuPzl37nrkF6Y9xnZr3kzd/DPjK"
    "yydfzX75lI0CgQGnvshGylr1EBnQl+fhbEVTMP32mDu3x75xLei4UsM6uu0x9GrMS9KoToFKY/W4fuVgB47asCp1LUZxn93YkBovgP1uD52++I4+"
    "Kdm0J1+DegXX0v6V7wgaZuee87YzC+2XG4eEIkCy6d5UfkcfU9Tt7Hn+6NbRu7N7HsPaYN9gJ9oHx17+eH725DRupnE18JPZU1O/wmoUciMm22C8"
    "A9h1cnYwUcH4tzcFyeHZNBwWe3bmxz+dvXoY2deTx7PfHYa/8hpSVcxdqhNhl2tkgHdou6cUCSv1Xb7Ar+FntteBfacVpw4NCN126z9nbzv1gFKP"
    "wSnPX7o1e9ntfGLbgU7aRw7M3jvcoQNVJqw03YvQoGn2cDEY7vty+1XBoSRH4SOBq4AE+t3h9rEbcL2zcaqB2SRXBpzVruBvT88uBbclWUXeFXjt"
    "MbwKdS3UzFNWZ/Uc28yxWZBZsmCCQFlEF06f/QJItMvonWDPND0K2uCTB9zp06EnhGB9IbxF0ztAqZqrZRszQRUp8HVZqJy8FBi8PDLROvYd6wtW"
    "oUJx+N1hvprMYm2kLhv3MoVvZ69c4kGlYgJFsX9XodC4qmOK9KGGb73D7EnHjgF+j8FsuHce2nb3RppQLhjrSYbP5OCoG649eSqVR8PHwhvC5ege"
    "SHKnKnTY7oTXXcsV6w3KV0noY31DLbB+LtrMalQMR6gxwuz94/afAXu/0DbgdzGuB8xTEy4xXsS/Kfl8GdE0txfLzWCX+YkO69odpNNjkxmM+cHX"
    "L5/NtH8YB5asXkLjhFkDPIMS9E/r1vZuWtPbbSDgsZUVKrUS1A12yQ84nXsYbfYnP87dvwsmxMtnn85dGW9/v4cMqqs3WjfPwt6pF21laJQ3Rd8s"
    "0K2rkJXlhHDfotE/wDYq120nflDHqyMCAxLUhrBeu4xIR2xhrmqiWOP2CnB7qcfVIOzpAGg+UYiBTUEXbw7hFzYRKGGVvKsFIBAFaq1EHbZZJMXp"
    "g1rD9j4lGfnNOBhi7KtB2XTtAvAO+A2IJ7Cu5iavzz6/PPvDPlDrgWZbx8jkwn9eZRuXvXEgLIHy+OfW3om5vc/gSP997Ih9TEcU/n3saOvQBXgG"
    "vSMnLyBpsmryw/dgIlAo5LoxJ67M7rsEIwPz4L9qR3rGJneldtgEZGWP/oHhkq0ToB4WXDcL19EXm4iYPtsGP8ocAHWQLEURFttzXMG1zAixC/dg"
    "scGZCkXT3m3YwlNFn+BfKRE25K6HnfYfftb7zwYlXBrYT9hkDNI8/o6MBXQtMEfh02k9nmpNnkaypOMAMdU6dxHZ8MPr8wem5mfGgOI570NUlD2P"
    "mSW/fHho7sfbcGToWiPpBGYxaoSffj4/fVnCGcanh+OTP4PPIn0XpbUcXiwBp+oOdqFxV/OvI06QeR1nnz5uXf4eQ5TyVtdverJVPW0B4ZYQrWnt"
    "jtzuVNBJEllUe3ztxwmc0KjyG9dtWrdx28bgvc1bA7NCRI2xer9eo+UjC7yI39HT39/b19+7NlizecOG3jUUNdu6bZN4D2mE9OCebW6/SWS7+SYz"
    "K060bUvQvznY2rtm89a1gZN+m98zJreeT8+EOhbRQfvkQ/UiUIV9E2ycTf29729d1/9RsHnTho9wcZlfvGlzv2wXMAEJNBuLiP2H386Pn2hN3nZW"
    "lFoJBh5AyAVwwhWOCts0eMGCISm8q1yh49tNflnQ2cfaN77GuPD+o+3rlyQE7N4EHgKKDjB29aLvLpa2zNZdzDwm8RB2trFPIGlOfbVk6F2bbmW9"
    "V7Ljnmry8slRq50Am+5g1iRh5eBig51tY218S0Fyg2SSWLKiGZCnwB06is5GBUOzxl2XBTFOzknMaLDtliLkeqq9+iJyVlMbkIImuBv7MWtg4nvt"
    "I/rb04N4EZ4fmX0s7zH/4pjv4oDxC+prM1e1pkmFTayqgp4B9LSQerb4zEs0o5a0joyxkjaRjOYS32gy7DGF4k5UlokHrT3THPyX0DmauUfkFRDL"
    "HSs1nM2gIzWNChK+A7eqcZNIjSIl5IU35+mJ1qFr1nRCt83318mp66jDxiQXazZugHkymo4L4mxd2jWRiL1+/eXDg+1Tj1hjQ3/ywTGJgoIY46S8"
    "mavwS5B/rCnDF6JL7tYVvpIs5HpAJ0DxsUg/7uDDoXIAilleFixuE+5CJyscbNTq5Xwcljj1YRXaidWy8dN2we8qdXeGypDD72lNXUGud+iQnOKJ"
    "q7CPcESo+RMNzV+8ATIcFj337e32kXGwAlDbpodRHZi6NT82NT/+KZ7qzUuga9hcivan37RAWaNDaj0/PXvha/YRyd0b+wpUjNbEfbYcYQ0vn/3A"
    "8/IGGXhpZiT0nc6HzjGJ0O4VHZJxXWV4OjAjJOgfgs1DHZlRQEn1jbcnPB8W3yCuZ3Uf7+oEzZCzCWCWrNFBdeNLy6HRcX12PxrNpGAlnKms9+Ot"
    "oF3n1CcOH8B+zI9Nv3x8TvZy7wQSmHHA8PbDRr58cgpOYH78ONLkqaecZuJsuEeHWwePoqVBeYnoq9MTwbwgZe+CMneYSPpoe2bv3Jff6XwYz2Zk"
    "/TZMXK2/sBM4DWr+8vl+0DLt3UHdlK6MjrzYeEHCe7mAK2OJTSkXcGNweiEnkFg3ho3avAEsQFcQ2kBXpUx7ERqcj9xw5N4h6umyz5ocL0r5Vo3x"
    "gSLFs+W3qbZLtFxcJE1rai/IRdjpxGLtc76PwD7eev4Fr3Du5hgQCpIvRdjm7jxtnzqg3mb8RvseP9X64rD9BMzaO4pMAoQeaBFW/zQfYhOgs70y"
    "SlVweAAjalszxBJHAq2E0eJfEqkoJolhwXfol5Sv6akNR9q3pjAOeHY/Ojwm7rduT4JwsdY4aFMLzM9ukvZxZJP6RbuLsLoloiLg94eLQjl4aAj2"
    "cDKGQ15tmG3r9tH2gYOWUYNWO3/+i3RwZxGtZPFPWJJCspTF05Z5+BDSgXM5HJpXA58JNkOCLeLmgIHEnJQE4vzFJ8BJ+eFAz70UcnXte9WaEzyJ"
    "STBFf0ZUZCivSVZlxYxLwNbzZaXIaY2rfyHnrI7/l6t+cqjP3FEbGdBdcFPkItob+UHQ/1arhINRLviTcfWCVoNUIWSkbwD6WxzTTXIsUsQTRKiF"
    "MRzxV8cx8//bE+wvpuge+YvNNgBjSmaupgQSikySgnBW4hQhl2Lr6BjeakXcQNGoJimfrP6Y1tQh+zHALpNfw4ZB6jIYNgsCVBza1+6oS8SS2WDp"
    "kpzJU6dL6QJrRI5N2YHN1v236GRXB1E+Rh0X31cAuejj4sgb3waWAKyigF3LvlZeFXrDQW64zCAjO/729BywfvQePb2F20VDwEHMXQUK/xq1Ftq0"
    "JZu/q1U79Gjd2p4+nQtPn7oL7ex4cKmWsimDOMcqins9IDlxpXVsUiZqX51uPz4l+cvK/72tYrYcw2hly3ZqcJBSnnLuXvvU7daeu/MgXikvhZkM"
    "JvcQLc2f/bR98wcqBaJ3bPa/0bmK7CZ2z86P3xA1iTLlsUUbiPlATBpf+UKulyJrdhJgusMPx9rnMQVys151DYeqeUmD8AYqZ6RoZi+7hiUXsOp8"
    "g9RAldyc8Ifgbnz5hfXO23GMzg/HXXOpe+c5e4+dtjqnAXECErNwDRfPhTC2tnYq5MxRKp1i6qQ0bbw2oe0+OX/+y/b5H9vHj8KimKFK1kIxHCAB"
    "MrvvEi8GiGH2+8tWGKCU4ZIlF67FUKjJKJQQcxhI+Z04GmeuSq0XeVRaE984/DHU/DxFz8pnqzYtBFL/L/QbG3PmlCOTm0XpRgxjbyOMXTQIHhsw"
    "72L4Fw45blmz3u8AjM0eYP08EeHaILsw6X08po1TJ0cUvzPw0XOP0YnGo9jCHlTYcML5qcnW+QM2P1DqpxBp2NZPsQsTxOTW3i2bt/av7env4UIQ"
    "TPL7X+/83godpGC5Cd3kWap5NjZoUF3kCaN+4mXKg2+dvNA6fNJaI4EMCcKB5YCYxZJcIGeHZt3DJ+1rFzLWwFapyrBAYxU9/156jz3e8TtwvGpi"
    "d9Jr3hXwB3fU8Cu24FCi27+nam5wcvS1EaRjx6obNRxqIImKG57RjcQbvqxJMQ62wIxWMVxwxuRvQQOpNTBXlv+7uwtUkLDYIK+NzSm0O6bew42f"
    "fkriQF4lB8XJl0/FceNybTFeXq7xndjcxw2Tl5SRYF4ks3+m/fWN2btPgJG1z1xs7Z1aYkaBBIET1x2jyzYnsbx9exHb++D6WBszPhNtLKyWX0my"
    "y582cojVPznxBavQc3JmCiac+3L2wVmT8HjFakgJKwIDcORUBpHPJz43fa59/DpGpkz0FR3JT6c4V+ptfusuCRXttgEzGvUfaooGTDwurqrb1WUf"
    "VFVsWCQDf/mX3mCdwQHFBeASh8v5BkLM+/WH/ymb7b4ZUwZmvp2f3pdxiySIB6Jc3T9gZfwkajhc3UepRfB7+Oi5x99R6dIhWln76iWM2yKT/hbU"
    "Oz5ZzEewhzuNHtD0EaMqcuPyy8dX9IueKEtUHHIl0W5PtiWrDs0zJLDTQtFjJu4PXpIz4QQHK34riMpg2P2WAZVX6kxdnKzTY6piJmiGVemI5Gdt"
    "XOFS7b7Mck9XC62rOG1FtI+PhynctU5Y3qg+oex4J1iB3qHf/+Gf/jmQORWG3MrVmJwCs1qguDgSJ3M1Ao2glPHOn36f+CaU6BP3vQV/Rtmzex4v"
    "ZQnIHg4cbO37tjUxOT/+EL2iM3tb574AVTlzdqLNTyfb1w8BjbWpDKOnL16zqpdyo0Ip4JFftW4+4iIe+bcqYZbf2Fo3U3hj4bBXVHQ+ALOasBYP"
    "SibASlcRToklILt06L31+ZHWhcftGQm3s9h6FwG5BfibMlAItXsoBsO/K9hFtb0C7s1Ojd1evS1cvvmzJ4AAgQyTr2PyWMb7fkGusRE5+9/adObf"
    "iGlZJ+sfGKVNh0xCLK0YBgpEX0EXhmZ7Vq3b9N5Kvjr/9kDY6JqefG+fh9Tis0UOWsRegYouJ4etNJMA5zGzwBYiqV1G88vkPJ+VeTGlw5RsoZiZ"
    "2SsMAtgbr8YmoG8qU2MJF2WSIlZuJsEqH1ujm8p1l4khXqZdIVccUGYW/Byw80jyXDmqMf6pe79RGqiCFUfZo+xj4wA2Vs0+fayjHJh4B2JLB7sM"
    "ADuFKXIcBefWFGA+oveeb+HNH7Cs9eEYVzDxmH2Gih10O75PCcvzY1/NPj7CScXb1PqwzQbVJfEQH2IukATKyaomsoX/Ae4nJsVvJY1x90paHVj/"
    "7hkxGMe/bD2/xt/MOSDYbYD1akoncWPYKosorBZjJDWGpSaW1+2Fvtunr2FIGo771hVrjCM1GF3NDmE8AyqY55wFNT2q4WgYygPD7rIUhcBU6eEp"
    "ZbdejSLCXi5FTfTTSz4WORtF+qO9AsbpTtBIaibG6KXXH59sPTzSvkrBEHIQsN2JpR4T9+cv7m89nkKRSpbO7MFrL5/cB4GLgXCKnKC0i5qyU3WO"
    "6cMnhcUdyMqHhvlKOt+I7Vkgu3jq9ssfz8/deIDCevI+fqD/quby7O/hLA7ZBc8HyvUsZBbptMmSeVDQ/MQtuwtu91A5j/xN1J4VZjSbGbuS0ujR"
    "HWsfD5iccKWmMmcyM5OWWxjg5nTonlDBqoVyI1t2Rp9UKLVnxS75aTdwOCYp8YNajsYkip+uPEp0khhFAP3q4FGx7VgywsmPfwobiQs3g8NysRHF"
    "071I1oaa0am771L77snW89OS4EIG/0Lr5fm7mSRNWi/+6GggqVpgvaFduFnaWeu/hO9IOLv442wIt8OKGAAR8UqKjuT0xHS50LhHZ9D0MdczI+CI"
    "qaDS1JE3ObAr9E6PdFJ5UmrJV61HX1l/b0JFYdAgrEzZzc4NMC9ABDNb2K02DM0OuArmlgvHoD/px+Bd5Ae7A8sakHqnJolUeR4qO/MczXY6mIAp"
    "HTmAekbyGGGvhKTOqtlRhzf8w38EF2JLAfmrqnVRDKIS3jpi06zAshJBGmxXMIAKCvyJ/+sqBVG9SI7CikjGMLgwUlVmr19xQ5n1dGNsoUH+Uqdr"
    "mctvEpCN5Fut5Je1m4oh7AGJbbO4s5iOyP0mjo7h/058g5eHXa6UvmgYwzn0O4/fmb36fWviAVCglYUselCdYP+zzdRnzzG7JTDJ6MAUqx2q6DlW"
    "FTtS/aLqdvrF6cFMg6roSlGtQ8UN+0iMskV+dwr7y7BH77bP3LLFLWhJkcKEEU2bO6CCAsOp1k42f9VUwoJMQMTVEQMmqRs/sa+ufWvK1iMYlxTV"
    "0FKu9h/Fi+btAYkBvQebbBoYFd1w6RHKzuEyhvBgA+CGROT1Zx4d1+lJ3hZRuKTUjuqcW8+PSNrNjOhsbInOffndyx9vtk+gRG1Ngu17GeM7U5+3"
    "Jr7uUIBjd8TV4SSqbbAAzVTbuDqs2LgAXK6azdtmS9kmlXUowvECvSblxOUMEyb1AoHMZFEOJiZSyCidDQKa2ez00/mxcVzb9ElOC7GpDq4bF0uz"
    "ULfjaj++xVXzH6QwEO2aE1DXrK7MfX6MqRRjRFf2vHwm0zI9c5KULYtSxYFW46Z9isJBW29sDkolMNbK2+vNsBrpxhBErirSv1+ykelzuNEE7daJ"
    "2RPfy1V6cmH+O6neVH087CyDCuAYv4++TJP3h0OxzYFngkoCG1IszrRjydlQiDRjMXo8te+i0m7SjUEUwraZTjQCTyizdPm4ipmTJlvASLoNZ7yP"
    "e8kQlIAq951ukV6fXhM5ajJaBiH5p9oALSHzLiPjLnSJdie+T+TaeUlQwP4uHLN1MZkpdm+QvbN4Yg2SEW1ZsJz8msQONm1rPd4/nSPSs2juxwJp"
    "gyg7gP35/kEwnylj7womp/hpf3N3Ls7duT57/wZaBCbtj3dxKYkeXSpRyWRomIyddIbGcnJWgIOLNgpS/sZDlETfnuC6SjS9ddmnym3oLf0lrpZL"
    "VF3hR9FmP7/d+nKvLYXqV1RI11Q2mMVxWHKZ05Eb0klmCaVSIFznSfMsaFDTCVhWl5V+u9wax6wxll+mqNxqgUHMYe345Y+XXj55kvI4GifhCPrP"
    "k+Dm1IYr5Hign05JY5Nk8AwJ5cPDozN9/VpTt+Z+fAZih53bqrYX16SbAJr9lDtp5apeJi3HNxLMC0hZRHjoSeF2eYklmYkSe+UiAnbDbAS+PzG/"
    "3ibT19QE9pvYli6uswEhUsEsZfbk/db3YxgcPnQRmDZ3kuAKVkzhYuPt9lndUpC3Q+GYIr58pQx6Vc2AnNot0mx7fnpf6+F9fTS2wJ3RTzEtBYdr"
    "nfuifeAgOaxQNaGSJD88/fBO+8Jxa6p+iDw+DDS0OiUt12gn8tWwWXLqjtIfRM+bOdXaOwUHz8XGlHbA/qMjqAPD2Rw/y3dPalkOjs0++nbuq2ee"
    "UqFz3Iug6NpUJFlOEksdZp09aHpbGpVX7jT83z1U54YjvCn4v9zkrTgS8K/YATc/foIb8UjFksQ6TWlPKdXU7OJDLpXdnmqGZA1fxPAY4Z6d3A+M"
    "hANb2e4beHNVUrtCq2ZVAX5dE5RXKgW0EzCW61A5aKInCU7N6BLwNsG+2rSefFyrFMMR7tJJoomvNlnzttMHFu1dugrnllAGbac0Zp62GR+K0mf7"
    "2ePBBy5KBwxoNFc49rlv0a/y8vEV/aRbW+vYZ6z2srzAzGifeCRXSulz7JarGWxb3UUQs5+KeaNBdUkFmhT62TlLaD4F+QgTUaq8K9w3wSqIqGWf"
    "RQmB8stWyB8cm9v7TGtZlrxBkbduC/Vtz7/AYmdKIJr94Urr5l6rmZlqAqaHFGdGwzlULfwYnBE7o7jzHyC3SlQEaxCuy0Axxg4hKs8KFiEp9g3/"
    "uF0/1jO3MLfo6k1u9wdXoP3FDHa6BHY1cx0sIv4s+GjQ0lB0H5tsX3yKI6CP63Br5jYQg1jhulheZVKm+9CmCuY7NabNimQM2757+hU+Bvui5l5s"
    "wZsghmGmcZWSf1OsRJpFjH9qjfL2zF5rm3FmsL0vtnuMVUt2UVfv3WZmtwvG/hZfQWpe82Lr6Q/MzdyemNyKhBnvf+zr59hb+3e5Ofad5l1Gm4IF"
    "5l5KmwLnReayGqMQbtdpralOQe4t5jPOSWHzZg4+NzaU2JVefmyy5fmivZN1N8G/PZ10T7HPuxO4vTEMlJmsdGnLbbjaT3vxM7pZJH0n5DcpxqWC"
    "jeflva3xyk4z3SpjX83+cCyrbwbFuIOhlOfB5n5jLXR3IK2L2V9pxxAj8djR2avfY1IPdR53vrOUS8K4CM+64RIbarklJoLQstAV7dkOZmW6UwWy"
    "7cnTmH567uH86RmbVdb+9GtsZX7qUesp1lDuQjt+t2/WdwW7GiVjwu9ezMCXEVzTLbLq0XerB0l0gk0Y950oyPofao3h4bA6kvxAcbJT0x/TiRJf"
    "c8Jo1UBYkyK6JXWbsINewLZuLmzg+xd2CTv2ku/dHGr+mp/FiJZBTXMvN1Ki1QZPncjHh2fgyqE6A5zNsjVjMbB1ClJRCHtZi2TxYvpmiequ9Hqp"
    "vCbWpdeTXrPpvqe/DL8D3ialkysKstV9LTRBv6lGfAkZa8Kq7UX22ji+Yvkw6CtC9eba46FSMuzLx/v5yjGWhczEGrmATpRcLSbKXOa8q42WZpbB"
    "WmtYS2BRsNizumXr8yPmSuy3HduomRvOnrYwJC/JqOV/iqr5mBut/nBs7rtTCIGHucSYtrDrN8UQW2mh6QYqDWl8c998xUUHmKOPjSyOHGxNXHv5"
    "8LACN2SvBralptZnnM1/+FT73F24lKDavXx4CJYGL2OeAYEV/o6gDV3LEvh2B38orm2Mt1HvLy5qDhhbMvin3Dvv/E/qbDRYHanUy6BOVoZGZAlT"
    "t9onZoAB2fQJGIszKFo3D859dR6dLw8Pz2HuBcoGrUYjbrni+GyOSi0AXGTTr50fRlquNmyWNTbnOfX93M2xoK+/Z2v/nz/o3dqLYOFY50gjMD48"
    "Z/rCemapmb0Mjn1iDsvuurZ2tiU17SZS3YNbreefIb1P3YKtFl5Fu4y+hRuXOfDqerIgBzpykIHBA/shOBxv1tzTh1iwYPL2k/OcZUBfG7Zmf554"
    "4I3LXepiSQfBdFc7H+gn7SPj9vrYBtEmM1aWOhDm/yx1bt8d5gUFf/hn6hF6dLw1cQP0GiT8G6eB9kn7Hp+7+v3stcega2NWwf7PubuKjMQ4wHgY"
    "4w/bxw/MTj0HxR4vgt1IlJxjR+bPfyFdMC4/R/6gDocHM/j1Ium5BNq0yuOVN6Q5I3vO0ByiPosctdLvWQqUbFFznxhNpnUQXryO94rYHZdsYIeX"
    "axd0U3kkTrMoCaQzmzNT4PZdPjD31TNMTr1yavbb0+IK/wENF3G6YyikWLTNfKdOte9PWhJFCUXBKH643KhXGsImYASZbs9jfcVPjyObZQ/cKrbD"
    "Vv0PpHu5jfQO3vn/7dBWV+lindrvkClMTGJegVkr7BQrt7wOxJRueM3G00RFnosG9elWFE8ZUKbQNzafcv6CbWPIGM1/lj/qHofBP2LHDGvxsh92"
    "7CznQv2eivyq3DElQMuXq/NN00PrHpE6UT4ubtqmH6ZRYbx3MPSs4AFkydKTWl6nk+Gn+LRbh39ELqA4Ex47nI/RT4WbOOB69iWYzNaz3H017Wy2"
    "ha8o9aYOeWJ45mjrMD4MLOjlj5e06xJXNLUXmKAg1cOvXJMRPNJEUy/s0HNJGpw5cGc/o+BcawquAqbJKTx62HD49pMCqjG9p33wqMgHga+H90y5"
    "rrSGvTjJ38pGktxwDT8/d/hrSallGcON9VDk03caJB8cgzlfppxB+Tdx3+LLOw5z4jneAYUyDxdHBwJAQsJ2tB58j7fJPWaKyFJY8pZVunA5evWw"
    "3zErvjgy0bF4DsUbbvNgmMvoj7M8iz9l/uzV+el9lj219k5gqeWpRy+f/8gj8MAGAZ5lUQoBHhmxFKDiTJ7oMHc4JUOw9QWcJvqHFG3zW4YjWMh3"
    "/CISNJoriVvg6NzNQ3wq3FiWZT1KDarQ4vQqZlEgiy1btseGqZCXT8khGDR3bOPFXIpwoUD1w+TvJ8+sc9XycymjZI7ArhjSH7FUDhRWhu0BnkdR"
    "dZMAKgE4tubmvpppTUxwn6fEk3KuKfj1AI597pJrxKANDMwWWeCyCygHxf/cfQThmAwGElwVOu6B+7BpDTq36m+gGyw4YHVMSZ0ZYyVMemVRmBoZ"
    "0czV2bGpuSvPKNv1Brc9Wza6OnsaWfCLmuMqSrG/hyFvK4nbJx+CboGU+N1FzFhUiSG8Dy8fH4bDo7Snc6hi+SBDmBJNHNX0LjzSOnhgHtu1SHDP"
    "zqhdYbwvCjFdb4xRcVtH71IXEuodzAm2cE2oZMKw7yNgTbYPX9cLSjdGwLPUUbSAudprQKMHrDWn+R6ySqXRAFGonUft9MRzrI4Dvqj5n1zRQ6Ay"
    "Ci46aYSkNEjh4H1nDwRzE3fhUmEeNdoO8J1kPdgMWw8GHfP9Dn/NNUmtcxfFs86C4NTh2emnNqEFFMH24c9nfzjJFIf9+DLY+lERBtSwb/aHPbPf"
    "3QLdDH5vbRfsFvzwMPCvl0+AFXw9+80T7AdH+zV/9gQcGyxpYQxzSXf59Gvs45RiRFYnx69dBmC5eEkpTQIZFTEh3nq5LMZ7a9usMgdKtBvG3grq"
    "buhGyQsUh/N+sH5m2+vweSXgEdTYrfMHEi5v3GVjd1snr10vu1zxeh6W3l7CiKefzp64wI2a+WKiBXj707kD9+y7aIZRJ5o0dh73y3BpGYzTh8XC"
    "+8np7TYApvbUHFvRbjLvx22mJmdBYwz06FjrEmZfseBGHvRMOLoPPv4ryc/sHlashWNAZvwLDMhwNsWpR1pa4A3FfTxgEyq47BVbYlD+fmvyCZIE"
    "qFPkzmFRaQ7pCLA1jqJxVyFqrt2xsRDu1XO6FhQU5luF2W/nfmxPnTNfonEIsfsj2XDW9cFbrlEceeE4/PkDmDDFFM1kTqFpuCgW+oMrmdtXp1kb"
    "hc8SqEOOqSRoTD2MiY2wT6jNm34GDl8I2Mjclf0WYgjbfRrFIDOLSkqMVeBR4m2+XxRNSNOzAU05uDFTzxMOUdRQJ0/DXsMatN+UuNw5TjC0rxDe"
    "h+mASX8CC2j2giQeZiN7d9QXMA2CxKR2GluyyUx3yugEzBlHsBvsi5BroRyVtqeEVWEkAGkGyspgci/5S5e6EZvQJJgc6gKoeJfQsdUnxVuClSxY"
    "Qw2yji+GwCyY3rg8puxz6p5YPsI9Z+yTdsuQJ9GuAZHMj03PXr3ZevYlyC+dM6bgs5DVGhQXuAAorE7eR9v74CRq+Z9NAskgIXTuBgKvc0czpFaT"
    "4s+vO+1VNSyQWHCKfLJQTcVvCZwgBYZFrWzQ/GZtiI8LVUclu/CZA0cxm//q5OzN05IUyazXvG51MMSUuH0JFi56LynGGuTDiRhzxiKkr04DFSND"
    "IkQuFejG0LDxuEpglJo4O7AJcSgw71QBOzwHIoj2DTDaHnP6tp7CdknDTEZqMzL78Bn1qNoTWELzCjMnD4haz8kkpANYTdIwwXNOwJg/2fRwWR95"
    "jYWFpQFsGa6KG+AKlsjUIZaW7MqwTdiw95rB8+DGeMaJfoVFGek2oNwM1xTe9LshaAlhsBGbbDcWAZzuLdREGAwPhIg+G+XxPwNRdWcINnQSd3pj"
    "hJXDMaghxXCY/rwY9LQ8GeRjch3A/yCQWjAclXbEhUY9aFQbdRooiUiNX7EjhjeHGjsb2EsuLFUwI4UW8Drg1PRCiKlWoJ1XwpoZK8D/LQzFWNWT"
    "DwuY2xINh4WlI1Ob13Y0SmEhLHXDk4V4wI5Wb9QbFY1PvQWzq81WaIzqPpyXfrUgPPVWeAi3FH0cNdwaODLMCEatOBOl+o/SGzEs1OJMlOot9COc"
    "G4yYRql+t1Gox0HYDIczMKo3hBV8jXZtR1TMgqk2j9SinaC6D2VjVG+Ji/EQfcdwWAmrCqMa/7sKuzV3gqnud7vp0kK0COqTD88Cq+6hsxpBosfe"
    "R7gDfAQasHpjVFJ/yUCt3go0WsBPpJhs9rXvpwEqIeYV1OJ6EroaqKJRjIZohiw+vzUqlPNmodgBFT+fF5TQw7eGWAJN88ArnYCst2D+Xj7EPQd6"
    "apQWBLPeElXLtDi6LDvioZQaaQ7ZXdDXQLSmCxAoRiHAKEjg1eRXLYhrzZdvKMzDtV4RCZMrRgPxUID8aOWi4NbAoIBJAN3T7yyBKB62CNK1YybV"
    "Ot7qZQNeq7nM9HGBOr9Wwrzk2OIjS8a91gOa1WEhQaEWAocLQQAMvR3861q8E7hJ1nQD8IsiXZQIN6We8fpbRMFOr0OtgDbRjGVEwmBYgQMH4ekt"
    "aCk42DXm3ci/aIoQu3vvCIvqodcFw1ZDJo4tWFGP8TPsy3mUtix/Vi4TDRsIHmTJjkZ3QJIfv8V7oxANN7C38JsAYQPPAU2BeI55ka7oan/Ot4CG"
    "XYctgrOw05mNKwDdDTXi1QFvnD1vM4ZcNHiJWevbAMfu96caiAZCeJ1+hg0dHgAazYfVmAhyJxwfLrsxXGkUcx1xsbf0bnq/t6/ng55Nwfs97/ds"
    "eH1sbE94klIGV4zUJLMV8TDKLOE6hUZpMHYrhM2Jc0uByMZf1EDXYgKtFcoVlCQVFPodUbJxFtqekFWDGmwc64RLwszmbQe9oVLGsqzhqAqab0xM"
    "gEQIHHDOImeDisS6Twfk7E3l4YFylfdEXUIc0agLGkK7D1Q8VC2dVrYgiva7jXpcJeFaKMF4sBG1sNgBSDv5rAemzd8MnKjYAPFmQLX7ccEWVvuj"
    "MIWq3e+zlTS2dn9CmPkQ22xwOIjttULNBmF7W6neKPgY2/10LBpjuw9Od0BBbL8bF42CrEC218ZG/GuI7bXuwvoI23bd5s8OZnsLLLDE+pzQaB9Q"
    "pQLXRlhiD1p7q8ysXAPwY7TTB9buEWVKcLVlFEHV/mNUimtJP9Aa4Qy+w2tDXBHLSLC010c1haIN/w09DG2hiwR8dr9naWRhaCu9kgkbyL8xQGq6"
    "QtLuBzGyg6i3SpJSYWr3hzvpdB2k9rq1AS9WgWlvwQsoxJUA0+Z/1kI2TjxA7bVw8WsxyWvUP7PBtVmFH0ArJYWtnbBvs7C1zSNGC84A194S0TVH"
    "vjcC5zNkj8VCbG8hxZ6/2kBsb2wUQx9ge0NEJoBD2N4ox25RKtfiHcTtpykMwvZW4Jr1TIBt/vY0vvZa4dsaXvt91Ec8dG1DqwZcG9T8gYbY/QZc"
    "m/+bwNaGs48LgT1TZRbhPTJGUDbGtrMlPIaejbW9xXJtGHKYN9QCbvdHSDn1Bp2rQ9x+F96JmOv6gNv97g8JyG34C9w27AQCAqchtyWFvb02xhUg"
    "IWRhb/exiOsEvm10n8D+9XWQt9kWt89nmCWvicJdoxvvx5g+QNtrOzOw1wTfRuIzfaGE46olLQa8Tbwe/4LaRzFcKub2MHLlN8PbJmaATw5rZ00c"
    "7AQCqMsEQPxRIXwNuG2gtCH87wA76l4TbLtOd7Di7iDcJ5S6+N8hYtdsKuNbVr/EV38N8G1yscCOoKZWN/OSazDDyuI/W7ebMc/hKoHdxWOuzC0B"
    "advI9SCvPj4fiS5r/BBpxO30zi2IvE3D46+KwKteC2+bH/UMUe3RcB7H1wTdxg5PavACljzafUZd0jAKp+AtFYKbn8NxHA3Js6zL7+Qn3xbutvED"
    "srtXfdXqAE46T7yZh83TasholDNnv+sA6qha63lrENwg72R1VtxnceDVlsAroTWjMte6HDhuYsb8hUg8SUPM0dCbQHHDeGEFblVJfMqg7pRq4rxl"
    "/0YdBXIeNFZeinV4JuC410ekTFaE5dNq05jcJB2cvpkJyJ0YKXG0aWzufvxHAf7hG7AJaO71ZQRcKjbI09wZmLtvBMw4bOAHBozVMDU2t/k5TmJz"
    "rzfn4603ic+N+l9QpIyWN4LnZjUQGainw5PLvaCoxJNmpZEw9+Zg3Pyhmv2AygdTJwnUdyegBoh/BAodzlzF8nG50wupR7iQfAw6bV24VQV+BQyw"
    "hEy/AItAqeX5fHJvhM+tZycm0OW4PAsBeZnu15DSr34FjG7DatDztBOY99IO4z8FrztzRll+ck6+jPog/fmXN/cygbrlUO0DfHiLwHOzH9qeuJVj"
    "bw2e2x1sahTneSdXsJJAliySfPJto3WT00PkhWNRwxEsGFhQrLvFsDKxOhC9jv9pGe/SQbtZAPvPNRs7G3mtkP4qgN1mRFqzc/qKm9v47dl0cBQu"
    "IwLraGSgQi4Vpzvh02a5omMCuP1LBere0sD2uPg+Pe0xSeYY9uHXBOs2/DcfW++/rLVIHs4CJiEkJlYDvDZWt3k4H8NWhbF7YSkQ3YW0XNf+xf9G"
    "GN3W2UO/GwACpfWKdoncBKePOWRRLZRLO+CsasDm8OvJHU5mVhUuCYxPBjOsGkkdbjWMhCSSjxuFBoiISohufCeAUm9iJAQuzPYCKvo7TTfBNK8Q"
    "d34tyoMuXohZXv+/gdndJyk43ml0JY8iT1uH7gfetxjOA7sExlVOquF4Ep+PM9k4y4bvEnxT2AWcPy8KQaHBBwkHUuQkBozOyLUzkRI8LsxfaAzH"
    "cBHAGGjQKbOVZpKH5J1CNIgtQ0SZen0Qb/O8i7eUGkN0XYcoNuDeWgjE+4+Gt2Sqex1BvEXzd3Yz7c3CcN7mT9s29W9bH7y7bX3/umDtui29m7Z9"
    "sO618byzBpWX/tizoWdTsH7zht71fTzT1p7129a9Boi3ft6sOOjr/WDdpvff74F312/Wr67t2bruTXC8zQswRc8HPX/s0a/oz+xft7Znvd7B5SJ5"
    "b6CUG2QXID0bNaBYFd12b9dAFhdjcu8Ykbw4rHd/KrCYDe7NkcXEc0uG+E64yoQcjcdMqTQVuMdFp9gsHeublYYicIpOd8QT0DEao/HfCe3bcgAx"
    "5IQDJP2bdpqUi4qaNhfI1pfsBcXnKhLuDktvhvmt/WCi9/lvdVDr3hrYd+cFLNmqWhjkm7278iZrQHCCInY61kb0p9ysSUtjeWDfHKmslVEVwdSw"
    "AZZWNojkjt+887Yxv7fEQyCJClE93hGStI3khuASmoYe5SuLMZl5sb6lpJfL34EbUSw9918IBLwvApXQ+G6ASTTkMwucM1XHUK8QWi7oi0Gv46/B"
    "W7UDf+A3USnBxNcSPG7NBbmIsE9F7b/cCby7K+GQQCUMtBRrooqn6r8hErjQrGFYBUxW6xS2MfcLTjp0xm9WiM+7iS5dKNjIZiVr4Oj9xWSenfC/"
    "1rtDqjQHYPEZuDxRsaGswy6M4YTFBmr6RVIMsWgu94ao3745Kpe0oi+TUJHVMX2591bAvxdwkiROwPeM4MYjRUqiz38nKPCEfyG1SPv3xDILMdJK"
    "iTPGDQUOhIOhOz1asHpflmxy6vlNlx0YNnQ2nqw6FZR6e/jfWQ6glHaQ4QWtRZQEL+vX94yvi5F4C6N/s05VW0Rq/krg3/ZQsoYbQB2X11KL8Gon"
    "mchbgvvurJIsZZlvC+bbG8Tl+CMfXCLne1so30uixyQbSqw9wYg6onyLG9D9DWOD6F+RINP/23Dfi3mb0/KXuJPxmnYnsxMk6z6DoKsN0niclxJ1"
    "FlCLqIgBP82SuBeU8Rhy8uPEVEhdEvuBfweQ736gy8IQ/t1ehST3tzNgWLgWKt6+mt4znBWbkamMWZArpMj9GhDffGzGMrbHl/L6I5qMOMh5UMoX"
    "aBRjtDDtjbQDLwXWez1uAgjNEiX8IoNFp2EtNhxkQTDvvohc4LYuAdcQSGC6M5R3HZ23qNdRKUhSWeqM4N1nlmVOTnLqlgLcTe9adXSY48ty/Nq5"
    "kQXezXqwrfqzaQMZyN06VduUuGUgeCNBekVlSQxvoLw8l2TgHzJRvI3vA/7llpQF5F23tVuY0V2gSrhsKG/mE+JOMddAKuM6IXr30D9qvhRO45cS"
    "lLcLbiZBvW3S1a+E6a1j2zR+elQvqwmHF7MHdqwqw9otAamJhxPmKVuA0w99hO+1CJxXlLqyFQ7ge+Xbgfc2Q/C+VTi9FMs3bRkEq0bM87vMmVIY"
    "t1xbJry3ebYQkdkv3icvGJ+oLcuA+u5jeG38Hf31DaC+1VAdaorU67yURG3Ra+F9v/a0GGhf+QaY32tSw8ac/kNBRftyHnh4Ees2vCjxG4N+I83A"
    "WDvh7aWlJPynIn3/q89ntB+YBFMAksrcBONkyCoOWh0ob5gr8EIzC9aRPH/nWf7/HPu74/bXItDUw9QR+GWhqTNwO8DBuuQFk1Bgzd1MTk7AdF1T"
    "xFQKyegA67EIurO8JlsQ43ZQVBJ3gFacONrXpYMlYIFLxbzaLVN0uQgWODObf01J1KVCgaesiAWezkYE7xkmd9igK/5ZDA7cFplTOpGXgmDTB/9r"
    "IIObiibKN+QTStXiUv4hU8GSVtKoy0jsN8SUhIb1ppOTeniAo87Zq8pECF9PqVphwH/KhAiXlgPqkdfACO9rgBZrKu3hhVTqhZ91Ad9VW/nGUOFb"
    "gF8MvebbGTjhfWIL/lcACieLq6FlksmrzHKXd1xEIm+eVyK5WV4zEJsiySU8zJ8yQcS5AtPolCXs/ZFbBEbcFCnaXAvjm+IH0hji/EJdapZyy0IP"
    "X+um4TABp1NmRdHQQYh3C6gx1xFNfD2H1uE91clFLTWx0GXjifeZVBMvSG9jCPpt3HL98qIg4sSiUBQ2TZyFzep63B28AYp4elgX7GNCcs6mt4Um"
    "XimjTskpxtQvYChE9xSxFT4YDgmZOLoIZhyowGO6gOWbIIpXIhmFthLWkHpR1cFX6+xpWgBMnE9V3G5vA0wcPr5RjIc4pYn9vZmvki3tXvx7I4nT"
    "GfEpxtlFVOnmFsI2OC9rGN1GnKLizesi0NwNhYjUJgkj7bOb+M0hxjPVFCFBXp/6ru5Afa/UG7lgHNML/G05SOMZG0QeK/FJWKJ7DYhxftyuzLiY"
    "cRIO+WdrO38XvHHjf0Fq5rm6NL9RaOMen8jYbG9an61UyoVygabtDn4NqPE3GuTXAxnvlrYhTKCSVFlw3l/pbsFyM8ZKsEIE+oGpKbb3DP63STI1"
    "A2p8QPoekLlj/NndQWewcVuCZGvK3hBsHKuyVtHsFK4cAKNZvHRZypXVjKQOjbZAhsu9Hvx4PaOhF0ky80ItgnOomOqLLPRxtym2PvHN4ce1bidb"
    "gVVWXVLeN8zRGwwo1+IKK3LMq+MwsWu5pYOQD7PDuXP1KD69ICL5FpvnZv6aLkz7O6CTdyg7kWwUpdPBc0P4cdVOEdksoPIerHIFK0s58pcOVv4u"
    "KqRAaaFXKmcSZVx8hS5D7u1ClfNyU/nWJgVKSN2U4LLFWIu1A1mS6U1blE6I5euBGE0UQ/I8Xw+1XDJfcTGSZ84J6e5ApS1O7u1AlosaU+SGKF14"
    "o1W2Od+O7MVkdurphFy+xmvQ9Kao5UtKFVzlU5YOVtYaWGlhbK+3hGD+evlAHbHKOS3Ubdeb4ZR7uYfZySmdkxF/fXzyhfJVupjz1xdOeE3nnCyI"
    "UK6apVWQQAogQVyd8GuBlW/NIrp8XNCiW8+VLo39tYDLl1u0mQVbvh5ItDoYjoTG3fj2sctta00xbnxXpNWefZc8RT8dc8QVxukC6NeGMBfC5BXR"
    "XP6yFgIuBxobDAdIjdU79gbg5X1ZG4P5wBktIGmvnG4kJLZ88PJ+ivRjdALWR6/TdaSGiFkpxeJv74RgvoVb0IqI5Sv4BkjmPRWb8p3IiKaQoF9q"
    "IYp2qi8g3dnca+KZ16nwt64zMFm910X7w9TIjKHK0TUTDTeS0ObOSYg+BlOO4YGc+7VaKaTzeqrRnMU73yHdqVJw53Xr7QQKif/LYZ73J9u0opeB"
    "mmnKUYvAd0KMXSCisvETcX0V9VzEdopYQ2k9CnaUmk62LzWKcc2UASKph47GKki7+IZduLAhTmw16dx/H/hzrXOq7G633BBbpGgFLWlPUmYmV3qk"
    "FLsKZlHhZRFzgV5NfLaUDvxdcdETUsJShVxuamln+zeuRg5oKjjtuYNWwhYkh2UbJWzLvor/wwMic8X6a8M2l46X7ux7806yd5I868ySRG7KwkDq"
    "9ldZ7gKZ6o1A1del+aaJ08gXpNibBHVc8vVrI6vT5ObtxMaZd13OSqJfzRtiq3vv+TXoyy1jeAto64us5jU6T7wpAPswS+6C6b7icr6HG7HXCCFZ"
    "BPxagOyhazwZLNbue+mg7OnUZeVXBglMbFzHRd4CPLsSRkk/UyUk9ZBGSO7a28VqH0ZltM5pgQOZHhnWlqmM9y3hs2ds9ginvfiroO1hradu2uS8"
    "Naz2hENDTiIx1BK9G8uAbu+cI1+l+4pB3aLtQrtsHPd6su11FdMaXC5Iui/JrwHjniqyqPrC2a4vw1gbEFfDrwHevsAKEwvzq6ToFpTwfiYsnXQX"
    "n+XjtvtMnJwtJkfS4rh4FolL5zV35q3juL8LY7CllLdsPdlvL0v9pUWaVSeRXRyc+/qIchNg4dmI7r2FWr1KnjxQABvVBhpPH6/bkgvWYyocFshS"
    "WoKCaaQTgVsbcX0LtV+UjoyojFIbVA3n3uVaEmg495wH5r7Rla17gO5GoipMd7/aLhhu5FH1LMZDuYADGLBDq3DHcLNqpBpw2GIY26SBzGiQPpkA"
    "dpcmy+S/0g6hBKT7u1gm4qO5Y1kqMFXUzkwyNyGHK4Y7nLHBHqb7BszpLbn9XMHaDCn8NALuNulbWHoB3GRlt4foTtjW3dzEkEYhQ6sHv5sSiQoU"
    "XLBzoJHUbYHc1xh1hb2RyToySsok7sb9klbIZAOxEKJ3qfwdpGU6NPeNZi1/+OcAu5tVUfxVMYcOXsOzWi1FR5R6S95GNNUx0kN97vAWyrk4YHfq"
    "qOm2jpZPjmZjV21n8BSiAn1COQXpvtUkNBkHguE03T6oe+q5VB/PXNAHxFhyzsVIbph3R4FoMvERCqCaNig4x0E0jfDOc8swYljyImVO5PF82VUd"
    "a8TekYqFMlBw72uttwqubRJMQiANchr1fb2bQDl9URBk4b1Triv6hEN1PnwZSTZ2xn8H9mNngt2AG94oNiinnSVWLhMCfssClKjA4PsjpAqGg+fs"
    "sGGXyCaw717/TB8R3v0p+Mduzxse26BsEZZbywW/hyvp9dkZxgbKztVu0OITHYCEwaXc7Py2TwCGt+aCd7o1XZK7KacQ41Pna0mIz5nG+CNvXYgZ"
    "JBVdZCiJVY4vKgR5k6TMNVOYmcFXV7VUZVrpMiXDvjtXeY3hh8JQnB+mYK7REHLBBuq6zBDyOdXYxjJX41+wSkWnkNBqgwcv2YGu9ZFNFORFg1Rt"
    "EC4Fve6A5lfrTTb13/m4GBYaKofdsctcElW+nxgGC7kuPoSCcsUqeZbBe13uIkdV3dbBJiHkkOJ3BnEee/oW+FvtbUyKc4F207+3r8ne5rJR5y1L"
    "F/2dhkM+Jc2/VbYlqVA5hTz/vsxqv93FyEPXz0t/Y4K1WmPUVQDLMVI/HDyjnAKkR8dQCo5+rTmBQV8MJnVFP1LvFmWkjF27vTU5H5X+XZGXJMYt"
    "O/T62WLPEWKqFenDzGHfeihVuCYZWE7YFzA5jUjv2GfMaIQG3w2/gLbQLTMwaC7Cq9jg185Zya6QFFIvx5KWSGRKufBYNKmf5k5muWxYem6k60EC"
    "rQ7SFe2GebBu7FgIwcy5m06Ulwj42lK3naZOzrWp4X4dOQ+Pvl9AGIdFcWRNspuOeNnY86ol7wiyOXOuTkFbF3K/JtpIDxZOZQD52TCUHlGPm6Gq"
    "88UH+NAoqJxoAWUyunM+wrzh2rrcphaRBIJb34Vcm1RHy1PT0XRdmNJlASxl75jDdQdO67YJ7prHUTnw8pHnuwKjVuEqipb1mbtlWsQrhrZCMOVX"
    "MqVYo8QByq8gq6UrILNlZS6JId/NrWZqaFUOBxHKSNpsLlTO4N8FvHQhJxYCfXOKsi97SZ52Ba5Wr2Dg3/XGSW44Ch3mAv1wONgtvztYGEKeIrWN"
    "uoRjxQLQ3MO1kC6EuaXAyOtwkIHXQFiESsNgCXLzZ9duAj1rRFGKprs6tvjpY3+36rOU0WQgl4Ly6FP3JeEmrjWAtRnPdcqe9xP6stvdW6+kxa4x"
    "3a5K4Spyn9G8rDegSjIQDtBHeK3dc2kkyz4v+ckPJJieohQ/piSg1Z7mY9iGn+2QRmHALld5ZAakAtDHGmaSS2HL/7rCMLuNWl9YXyi1BPGICg6g"
    "jSPvxOdUgreKKAmUijB8Vj1CFDb1Rs5CtGTEL6sdOlnp2L6XBYnQPLGXBQkzdMQNZTEMjKBpQX7t/aHLyRvN+2W4l+2kzWeX6pllhDr8uTOVFtUK"
    "hESHsXKq4FBEvNy/NEZXwmss+WqpdDizwgxfbyLqmQs2ZXh7cbFeGxLvnho7M+0VXk2gunmBYdZVRvQC6E9xzT2SS8HUL0mNyCaXZCs8ZqeJhnjk"
    "FeOuKZ3MEpbxmAOTzKOxNsBAWOuix5aU05ZLAwTTKbJ62fG2eRyIeinpezRUrmnLJtjCOSeK1Ybp5pqd9i47N5DPfyAiJZ4ajlh9jQbP+fh0wkAF"
    "rwhukE3zwoB/LDk4qzv3tXF7wi8oZwOr3pp0Mkje1CxLH4/cUsCNrQvXx7JQddBGC+s2wlN6y+D3NIpMLT7sq2jjucCHUQYKYX7uJxamoXQo/KXw"
    "dPJy66WqSzmgsRlyAzat4EHW8BrdkYsLX/ZdkiQ8lcDxHH/NBeWSd1+eC/z0VfYhCFl7nZuNj9W02s9uSe8gk2lluWxIa/KZULNn+qp8HIpIJe8K"
    "o+FatDfFevJpQHiTnyXY6ZbfIrp9pajQ7beUi7VCvERY+8FRFJ5NrO9pJLHst8TR4OhP04MxVtNUy4uB2ffhM0GlnCd8nBFMmi5THnVsijOSCPab"
    "4mg0rPAs9XIT9aBC+cW+wb/ebRbC10Gw34RLrVTDZn60XCoHDGi/sw7j4VrKmCtSiuGiV8yXLR3DHt5rvHg6Ug+7+Zkm9umG6UZx1Bd7ysFoOFwo"
    "xfAhkQdlT9vR2PnTBLWQdUj2vMqoRNCBC6LZbwp3VEdgc2Ay2CBYQ7McxEGjOvrThB0gDWm/djSOQCkrBC/ONUEwFmAPFkC2jwL6uAJYd7F51Me4"
    "X1tu/vUuyCT67WhpJAPp/mPvLEdAS6Q/ZADeb6W/BNyxKI6zAe8/HBn4690qLGA02lGEb0XCV6j3vUVqHTPSCfSed96m3zQ8efbiLG5KVOiAeb+Z"
    "SDiyJ51Au8c/Z8Pcv3hUhV0CcujADuBbBoeaI3U5z0q53gRzFo7xxb4U3H15cKhMBxx1kAkfUxdf4C2juN9AiohMNZI2El6Mh3CpGoPMn6t5Pt9M"
    "zPttO0OgAJwTWRDe4QI2A2A8yDp8f4Oqf3y4yvLoCDAc/qJqeRQopjaKrsqkJiv85KcDQhkNcyGQ5pNYQqrap+p/zodRdWQ7SI9BkL7MbeCDwDgs"
    "wNbTVY+DF3vki0Pvk7mAlFBLghVswzJDxFyVAfQFrMCiutroiGHvK8mEV7h6qVyx0R3lfKn84hx81ahjfsMuRWxYJu6UIzMgPgjc7BXlCn6Vnxjj"
    "EqxoBzh7cARoj/Q9Km0mSq+UX+wBNgNbP+I2oAzMYjTob5bjYTjKKpHTsDeo4qDd2NzMIdzbkRWfc+x1pDvIl/PhzgDX/NO0ey27AlVnRYc1VxLt"
    "A9LjG3S4ddnLBk7egP9vhi+elmL8NmCCeWBuL/ZljJA9t503qzJZ1WkvthR/HWYokCy1Ed7N0QgFaq3cBBnjrUq1yEm0anHdKGpWJERqJmTwAfOK"
    "ZlxG1gJE+NO014lCjZ7sNGWB79Mdrrw5Il+Y2VOOghVEoHacpmWK+F1Y8kLwFAbJvlHZUQXGij1HowS2fXlwNCqQJIy6sTQUiHMYvgoYPs3vvQ2f"
    "DHL+p+mK+Yuta3Adc12Kt0UiMquwc24eiAZLuHcsBQd5d2WM1XYV3gwNBgv3ZsDeGKsxS8j2VzLr0Gn2MPZoCSUfPO7PCRYEbeNok5kXMewdcDVL"
    "IQhTdAoi3TTMqFyMGWfVYWGjUaqIHyybLtNeJhkWJBTLgwWq2sMpcVEgp+GckcOYCZFP0pTd9J8RWC6Jm58mgF2AwEWbhGrgYEjKDyYn57o1PQS8"
    "8V7Pug29CGT9Ye/Wj95bt75nzR97gk3reret7dnUo3EKa1RlGVAAWlQ5ykjSGdTchj1nRfZI0Ix/mnjxFJcSiiBGLW4EVlYoNmA/Ee9gR9lfn6nl"
    "o5TMuCSaBIITCXh5gR+AwZpBcwROA7n0aFjAIEAkifxpLGYUWC/ODcZwpWGL8C16GE6nnAK9sIluOVFFR8NqtJM80HDc8AbO1eAXmyC+yBZ9P0TK"
    "2dAghXdTdhbcBtC4Bkb0DR0JUOqQnhWR4oDKIqUr0ePwjFUQSbPYbMBRXR533gKjb66O0B9ha2qjsL07/noXZ5BHR2mG/oz3+jo9vI1vkGj4JV7j"
    "pjL/G378iLSofko02pRU4B3rkb+qrLV3naxErVmCidjT9qfp0REc7j24EFoPw2hdf5n0V9ynRtWoV2uA6oN6FbUWLnVBZko0iHouebEYApw2P1Qt"
    "ZEjT1QfLAJkuicAodWX60zYvwwA+sOL+TpqdTQv/WFQJMkv6hGw/JgoVdzXpkMW4ELsmoqJ3k96n/BofAucpD5vBRNerSUOnUIaT0XCLRmgy+E/S"
    "udUnom3ESDbfwWeXh+CxNG9ULLA6VET3Ip8hLWlbk9GB12YRkGYalhPw7gnEp9N7kaiGUWiVtdK7Idpex05L9DZqxmiH0NfUi/xt9caLPQaWfh1y"
    "L2rQxjIe6/2R8EYIgzQclvZXvTtG8Wf8O90itMRHDQmZf4LKRhhb5XxjkNgcmQjVcJDVcjRgRnHYRPY05YyJJZkHPU2U1DWd7XSltaceMHr6B6A1"
    "EyZy9EkdlkDlDHBWVD6J3WrKcDp7GrSoQjgq1O+Qf+leookX8n4YlHc2SICj1MloMsUxlPwF1wwPXChH7pY0yGIY24/luPA8eiWd5F3UVvOqZYPD"
    "cDexFmV+9UkK08csEXCg90xhFN2pprOVZI+E2MuypzVeWJ3uST4OzVXCBr8oUeFXRbqQa3RsYQtoA7y51XKRrV7TsVfbelsyhceabOGhMZCoiQcn"
    "Z4HlVGbr2YmIn6Zp8Ab7ID4EjjM6Msz8tK9erlRkT+TXZekJWK02KjwoGpxVIyTA0CuXSiQVeT5jL5TNKdvWNcn1uGYw78HNAuuM5yVvjQxgQ6y6"
    "DdmmEKTQNKrrQdOYbSM74VLYpx38tK1LsmUG//bARjjgR0cfW8TMivjeoGJgXg47vAR0535pUk/Ur5DWYzxMYnCJ0CBZlqAiFY1vBEaFQfu2bexj"
    "ajX/YJcVFxi5yQOD1EzeMx4E//yxMx3dMjXsOAK5Yc/yXbiU3QprnAxa/HMp3PFiD/wcFcxDPIKtQINn4OjqjPCIf2k6waD/yK8J9B921xFLl4uM"
    "TJY++kkZ7xUeJo5jTF4yGprlnZGoVCN6IttwBmfEFLTBOqNcsfzGPjWlHa63DX1YjIGbRo2sWfj3ThLw5kmvDaUtTeImG6blc8iZ6AO7zS0esdcY"
    "9BxULnH7kYRkSxv0zii9wlW+prK9FjYD10lam5ED0UiZvBRxTVgyaLMaBEAaZuWUzwmGhQuBtjTPS2OWtTkpjspheQBvDym84pRogG3Jw1KKgTVJ"
    "qFOEdlaw20XbHOg5HN0R5kdDsiLRZWFcoT9NeNsa/Jb7i1V8BhiUquLMxQomnJHIrUxSG38VB6AYoVyXx6STITdeS8AAU4WCU/7kUeXAZZ9OlxCZ"
    "duy4kd2YJPaomY/Rdq3nqPMUMnTZ6sBolaGQaSQuoyprEFvaOVv9ezlqH2ySpwLdsA12f/Olsl5OrKIEa8bgIfPh5X0E+mQxF0k7cTOB/ceifTU2"
    "tyJOErFbtGEsBbyhsInNEnrXPQ+Vlq48iVMD9BKjT/C+mm3IWqNbnPhsRwOqAh0c4Z128w7Hq+HCFWBZfPUqqFKy49BuH1xItTTjkKeID4NH64YZ"
    "7mg/9sicKce56mM2HZ3NyG6TOGoiu65LlTvVYeS5Q75/CuzqdR+qnTU4AFkCcRjENMAO+VcTzbQYDcxS3NAfFrx4LMpDEwhOsiiG45qRFKjiOulA"
    "SzdKu2nMJPqLdcwZldhTpTuPKT4to1oB/YQl9HBX6k7LCvm3hepIhXXc3k/iOjVrlizm5shO5O8hW0CCDUotNo0MR5oAPl4CPStfro+gBjkYaXV3"
    "XaonFVxCo0/2aWDh9XSAFT+g0qtBt4xZNxo1S6C3VDlM0a/COjFWChuLohajkpHd9IuKs616Xilbz1hJGx+I2FDm62YuFpw6cBDS+YPRAdCCQvJ4"
    "7SjnZCnGQSnQdOkeMNnY9TmzA9GwtwfDyG/rSeruCgp1uIigGYXoA0b6KOcH4nJ1MMxaB/X7qkYhN0ixvWo7AGTmMg/DEmJzZAdmi3IMCAQnKGUY"
    "C6yWB9H7UW+yFzpUDjLYyp28dnGKpGo0u1TLry5XUo0Xdrunq1XEhWTZSZeTGS5EoIaAzRqVP2gNr0O7L3dS+s/ZJ5Zs7xU0capROIjBuFaI8RzD"
    "4qBys5nDQubMBCRnRlbAkvEu6f6FBkKshyuP8NzeRhsa8xHJOfPF0HhT2WXdTCxguf1rUpWzXYFXwO8VxvJpj7hHKuIkSSgcImdT1BJbCiAxShrr"
    "Anh6yygBX2gUcuqLbMYojTr+BI0ky1aTqFSmRlppxSbXLxN6inqGkVc7EcwO0TOFWLmlAoXSrN4Ht8eoMuFqMDvQoTyi3dkgUswDmr1nY4N1AvKF"
    "M0w8Cc+VYnJ45pURatrQuvpSClOj3WJjARxnsZDii0DUSqAA7QIzuPmKpJN+taiPLx4HZO7AIQ6XB+FFDITFbp4iEH+6URiclgcU2ak4uAmn43Q0"
    "iR5YuZYRO8Dk7CppMFisUAus15F2uYo55FROrtyTEXIF2HJ+j1mOfdLeAOL6lP7nCwWELNteLDeDXeYnHP7jgdhE7YnVo47thIBm+SImK3C4TXRI"
    "hcBG1FCdAJTJWOechV3yQwYqOnmzmyPD4Q4SybVK9GIPy2z7vnrdVkJGeVMSzDqH8tWOiIxVMo9Vty26uT1h0tu+1GBRgAzmLvdBbQhre3EJYmav"
    "aqKg5cp34A3UdmeQ6s7gQ0OMyAvganMIv7aJncFXybtaJKP5UlrNBGR7xlH+SlBr2N6FOfF/wdePNMG8HKGlIu8bbY6ARh7BOhuYGIwKS9CsVf56"
    "t1iCn2B9wBIoxFseiHYO05fD7wdDfAcZRDkXbCy/eArqIr6J2lF1dAT4QX2kWIDDB1qBuXYAnTWNwylkpWU7sBmMd8MGDYecy2Ii4aM8PkV5SnVg"
    "OcivLIOhqCAvBphhCIxyhwmv5LJPpCt1HCa7QDb0Hxie0jpOYFTXlcA19MTuDaZVroFFMadFPlYE68aGORR2cq0PMLu3NFhscH5P0TSkGraoK9En"
    "+FdKbQ65lRoe1og5rYhPqytxWKS9aJcObHFYK0XinCmTYxBPjI8RPWV10LXwM3ZiUUATvmNn3IXimzwMwMrisCoXx4bfyCQ2wStDAvhb2P1mbXSk"
    "VocTALKFpYzQJSnTGaLPGvhnLvMqS0csvI6Cv9Id7EJruObf5hKldMntLdvLjePzKl/swzGQPwIxuDG6ftOTrb0mWaDSWiLR2B0dUpyFSixJexAL"
    "Rxk1wmIokLNu07qN2zYG723eGpj1I5wC1rjhn3o2bOoNPvxoY8/7PZvW9QRrN/d/tObjn/bBQ2s3f7h57V+Pfxj0bel9Mb5p3eZNvQuMh5/b09/f"
    "29ffuzZYs3nDht41FJTdum0TeiPNEB8FZtaPcNa/Hn/fTfmRmxIG27K5/8N1vVvXfowvbdn6ce+763rfDz6G/93KK+3Z9NGaD9SKcBHbtgT9m4Ot"
    "vWs2b12rAOY3v2ecH+az4Xn3WTAvvLMe3tmmXvrYvgP24Kb+3ve3ruv/KNi8acNHuLzMfdi0uV/2tv+jDes3B/wafOzmF2d/2o+vbVrXGyxzMzBY"
    "BcI5AKqpcEqDq5dgRAbSJHaVK0QGu8kKLkY7UTZUywWd1YDxT0rYs/5vN9SoGsGPBkgLWNRH2InqYsWJJ7EvCseNY/Qy6MeWhh2JCRnsZgQaFsei"
    "pO2xV9JoXkEZDNr8aM5pX3ANO1iGScSmkp+PWW/Uw53Bi6fo/CFmk9YG4P7taGQIhI7qAEOdG29rFvoseZox28e24ImQIav+z27kJKeh0JzzD9vh"
    "R/XoIClfPMa80tqo8WONCGNAzouJOz9NmFDbItjBC+moTTJrGoycapRxq6Z2L6Z5LjLzEq3LJa0jY6yUyaiyVjMAoq2zfFREGijDkvzRsQ7oY2M/"
    "BZV01K5RQQp3UDQ1btWnoWDkxClZoNBAaU45ho3RBlMFeXLCLhRJA3Cp8R+ByQ9BxQe/FTRZq3+SdrhYj2QD05HRK1lwG+vSRgh1gs218gB65Uaj"
    "QfKgiByDRb14im41XvaIcf+g1UZeN3HEwnPOoMKc6DxZm3UqBowj7gNYi1DSLdKOOPhwqByAQpqXTxFvFnclk7UPNmr1cj4OS5zhs2qQz0M+FWsW"
    "K3V39l51HhxBtbHDOG1HQ9AtKFCB/Khi4tCO+EB1Lm0vV4fpvMpoOeEOlFnLxO+sYW0Q+mA5cYj8qV1oQe3MowpJsZAm6ztxZAhHpg/pBoPFFiPm"
    "W4VSeMvNETbUxR2ykxRQ32jPKaRX5lIJBGyOW4V2Y+msjQcyw+WEWVJB/xDsNBoSDOpH9kG8PeGCsm3c4/qyEMFzNpsE2R7dooaLmtEn4l7AXiJj"
    "w64E8C/FA4wTNBpu2FQtl6UV9KGRXIocR4zSNoJxU8K1G6kV8Lx3cgpF3jOIu9jwfnEO7k4pHqw3YSYEZ8XTDUvwWoN7cShLm7X4MHEf/8Ku/zSA"
    "8GDCk+wy5AZxlfitw3EZAy3aKu9SGvKICeQxYS3sU1pig8MFRqiAEbKT4pl0ryPrhl4To1gV8mxYj9IbtEzHBE0THCWUbQetXc8NRwnQ8S77rEma"
    "pAoT1WkcDle8hX6jYbvEUc4ynui8TPVEYqlNjO9JFUSIuzA6UkchMcpr9V6U9VZc5Yt90awdhatKj02klvJndHR8KbXE9VUfUbuZIQo5wwlJ7h12"
    "gslgXUoLsa5D8rTjoZt1d2VLUPTKdJ6SvE32yzMHWEozefzccNGm914TeetezhpO2LHc81L84mlGVG8RNWfxVSc0nFHL35Czay3HDKUoKGs43Cuv"
    "n750elwOY6Y9UoOUJeNn5LVY41LI0/V71f00fGZkdN0M0qzRArBiSAbsYv4Eu9SRQaXljXRVdAtQkxONuoGy3u1fyGeuM0jKVT/B2hcGqNgM6Aar"
    "KdoyANfoHUIPZq0SDka54E/GAx9ypzuhOU3S6IVyPC3Bu9gMSFCsEtX9y/bhYyFhRgq4kVNi+u1kaLvREckygBNL6PkUtmZlCj96B6WsjYbVRlAt"
    "D2Ci/45yLjAR+cZO8t7hlcJt6KJasyZp09Zn7nEN5AGdN4Wtm4zLZ3fGYXOScMpT00lpbGrklM02g7PRrcOIEFYHERbH5+l9hbeJjkIOxa4l3xwW"
    "w2EhEtrgfLfQy61ytFnWoJAJK+ZRO3OTg8eDOjluZ4xzj9QldRRG4rxvDExgAiH+Lh80muGOn6ZzSzb2V6te3NG6tT19uuqFtmMXuhbiQfILbH4d"
    "v8DqoNCkKQr8tKEyKWzgWUfVPF2/2VYxJ4Mx1LLleTU4V5b/PXCnsb4N9gVRLMLtsUSCkJ+hA7NGHo8+fsHW+Ri1j7rjwx/RKMg3y3A6lANDCtsE"
    "cFBsTAdaRCCm2P/l7l2bozqytNG/soP+0DAjxNjd0xFHfKKxPGbaXAZk+/TERDg2qgIVlKqqa1dZFgpNIAEGDG67bS7mYjDYWFgyYAy2hY3tiJnp"
    "3zBfHSMkwaf+C2+uW+bK3Ll3lcDvmYgT4bBlaV9yZ65cuS7PepZv/zWhD1EHbc9Jh8hiFwGiMXqsGTwjY6DstgZkksxr+Wb4/Sjes8deXYFQb6WL"
    "tqeqJODxVrG0ihYb7VAvwCNOhVneTMCobLVPVCtGv++38JIUKZ3eqAbvsI9LbUkpdNi0ZZopxqBIfCd1mWYrhV2VWjZLArJhwPRQgn/sks5mwEzd"
    "eG517JdwKKl2Js0Rap6nB8cB8jbwhWCmH5IuXCU5ivEfRtqn9nhHeEKacCkxRXQnZEkTv6DYCyu55k9IM6YNzS34PzAf2pTId8X+l1w/bIcLtAci"
    "I9+od7bNQA/gQ2C9zZavp29QSnrX1j/4TL1ApWI+i16BhA6gfQSxymg1fHT+gQofhw+uNFmLQ1UyplIYekFPB53i4165XhOKzlHHQYYwZcjh7uFd"
    "O3ePvLBlZMsGQsBu/MfnnrcnH4g+750hjKxlXszAmHkDGCBEru0mlqnIIyS6hs8whxFV/1TZtLMHz4BdSPOd8Ig0MgzynRWcB1xqCImo91knFU4t"
    "XaMVW3vb7h4L3G0HePwrWBj277nKO9VGPl97px7VUCUvk1xtF7agD6ru1vRWyHA+3SvRBt5g50I/Osu6gBWn/xrbrvoGMEN1dI0lZLByz5xErebu"
    "a45Cc/GGajYKuIpmRptj5x6iSe4LrSI31hJA2h9Kskkovu32BzbhlH+w4QFPYNG1zX376kCIhd3L0RqUiI52ZjbzrxhB9ep2Sp37C8XR8UCZaK9S"
    "XlbTsZJD+ZiK7ci7OeGGm5jLaiLyajzNDk2C8TBRa8M5Ckcm/C+ad2ZL8/vSxi89BVOc0Zu22U186q8zJUOSPK211SYbsBeqklaoajN/+ZfhZJu0"
    "boQBwBDHm5UudMv2y5jXsgby2X8K1kKDpjHXaMyPSYyi5FeG8tW5tdHzAOdfuMMgLPJfF0YTaC+Y2c05gN87qSuA/3o0gaDxpNzWaf71obG6Ccdp"
    "pgXtZZgKY5TB2MVetOtbzUsHOV4kIRD7ZAmBRLGTEMjWeELi5ieoYqaiwGmP2EJPZ7SAWW5CgyF/1qJa+lPuwFV+G/KKJOt/xT1vjSv7K2p5u0GA"
    "6wrzX3KxKnlLjNHHVGY7odqmak4iZENw4NU87mZPtObcsULstCBgDM+5yvKuguH6jdigECIrarAMlh+cZs+ZU/nFrcnzv/vNbxMeg2pktmEzgKH2"
    "AXE1dyurVTla364ai6QRuefV51XJX8olf6CgDxmHLckm/vPegSRfGE/BzgPpweZahkUuDghqF5OkkrUwMzzRTkcxxBwd4cC6LXtqWzcOI54v5Uq9"
    "PyC2z3ws/c1dpLgaLE+Iu4bRNLb78fqWxo6Qpkuz2iijRvAgZdhEirKVrB/1cBpGMRA0w8wN5IOMYQUC9ntovcwdmgHeRP2Zx2oYLJlCNgJu5Uxh"
    "oWmPGmBXkwztoYSles3PcC4x1djAjKHDKv8PjRY7GBsx+toigMMeRuvHjYRCJGUAsu9bNm7b8eIG2ljQ8R61+dYtleE9XnsVXztTdqjmlYm9hs6L"
    "8TUPpZ55ZslbkvUQ59i+bftw7MXYoJWhnPT6vApkjQeBCHG2qahzRxNJflxm0FbOi2F6KB2fPKhh3DuaHYfs4TDeVEpVPpG67wlzLvz1EhIP0VX0"
    "hG5jbxvapMtdhOPmKvXJQVVxjIhenamUntyY/hlkjiB4FaVTKCkJIH8IDqLkdKV8l75gj8i76+kN9po5z/ZzNadDB2HlijdUW5mFJHEAS2N4BIYS"
    "UMbNv4yyZefoV4zUhXolVTDqYBKH/JvQiYJCI3fbwLpq2q7XKDAFXY1RVw45W7ORHnDzDAwuHnQPPn7IGZn2WRIGURlXFxnJyh6PbvlEhjW0cpzK"
    "yVCTuJp9oe0/j+19qWm9gAQxysuGC3hexn49YIypTFLD7lAFWELFvAlUsYOyQ0nHBIGu0RKoIWsPwFJwljeb59WqoDQEWifhqe7Eof11o3gRFwmn"
    "cHWC57dDkA7zAWl9P5wcY+O0w13UyBK40OSYIWRm8zZHx9rNRpq7McsdKYfgWwFtK1PkRaRR63Hiw4Ue5U90MXfS44D5lNFLY83KtLWIRfqyxOLE"
    "N2BQA/OKDQ+5G7k5BJebqSYiF5ilAiqZFlQUNbvxM7v6ZgthZOun+Kdpo8BIEDn6bDUlSTgOFpYWBNgPtmGV4MTk/hTkEfJUYEjgZm8gFDJiYfjv"
    "1bJcZQYQ0ZkBP0HZt9BohkikBQkPPzpBgQ2fZ9KBsWc2hgjYA/ssYyIan9zYXRRrMxMyAUQdsrWgXI7NrtjIqIkhdIWpKz+0yGJBeAAY2RhUpEil"
    "FUhUBqD1XMcsSB9MFlllEJDHy7OQMuGAF5jHMtn9RWbgFLXanaaokHG/zNFO2mhazSq4ZWZbiSphTYN/0peZe0HpTCdW/wC0RmJEkyDu9LaBiO6S"
    "t5r3KBWjdk2DsgCBPeyNxdNOoeoa4tHZ8mD61HaHrZhqA3Ykngxks5PBg0b7QLIXLCrzJ/qvqx6OP4TNpshzWlgiP+keJKMZgixRF2PUzj4UnSKA"
    "fTmJN6uT1Lqa9RR4BQbt0IYIxu9KHe0Zm6Qu0g3JhA6XAMHhXQfmISgBpl1ZI7SKkR97Wo9i0RQYQ5QJsBUydeQusTXnNpxvjgHhZBT2hVphHZ6u"
    "xhzhgBLpKqy1bVSzgho6ij+JDTdoCRc6pGfMN9asyd9EYBPj/hBZJfFvqi5PMZ4BT4LPrRK1esj6ZzHdUnhvDilovDoprSlbAScg46eNtHhl+MlB"
    "oxMqGDuuU+nuP3Mcs2SW7DFFNiWbPlhZR/WGcPKPNyHz24TuPNB6Ag4SPD1qHbySZo6okFxFYRchk2C4hmRstuZzIOlmXaQ8mcQcH6YPJqOldHaS"
    "XEUdRq7RYAUAiSuKilTOuaLMmgRjHI5yl0U6VlWQAti/BSuTK54oqLPz0oECZnIofOxLXZor76PujgBGVG1lPNxKOgFFjL1T50z7SId0Sh6+Imv0"
    "0hsv5Ro92q8JmmC/Bv5zDXyg7D/v7S3aDwKKgrZMTH0jPa8zYaNknwHnspqOWkYEWXcF2c2a+yDLVVXkOrYwOVE+TFXmEDfGJKfBzOTg/jGWB3RW"
    "G+dKbnOSRgo6nIC5NAzS4ak2y+jGk//DjIqABUPmzrGaLWQhCQ4bR2J6VzizsEKVFQsBqWtSAKGLJeKWMLGJcTNIfuWA38QyOoKAtKspCO4DkH2x"
    "aSzIVQ8o9q6kDhBunMf8CBWOE0te5C4ieomwwwmpLvG9BUnYPtCoERRqasGnSPBbjD5lcx2aESqMKSFMJdE9+Gy4s18GEhZM3oRlhdVTR4khJDva"
    "0hPCVAKUtbXSRo9MRjFLqkZb0bk4bGufYKsBhacTpJEgzPJIo/5BVwC3QPMJY9sMJRkPa5WNzS2V3ULPp8yG4cYbNSM7WCDlJ153+fA5o3kBXGL0"
    "dMrWhteXliedjIu04coQqu4FCsNq9/ehKmEnJtQLul79weT4YEGN9S9RNb3W4mcV70yk19W/pt19aT6CnIscS7B3EtItYTN3pF9MKa/sQ4bxNVR3"
    "5rylJjCcde3rbN2XeDjGDiUXx2wyAg3ZnAhU8NkHGZEgwW4QMhs083g3MR/k0RLYAgZrB+iPwUH7/pa9oehlHFp2n8AQiq0BO+yoyOMrPilqfqKL"
    "plcIwwWDMgH8p7UO+WF0IuUnVttyPrmswgY1ELqeOlAqTJXqlQttrFpNY09m0kjXTp8+F3YidBs8CuqLC/sa7taAdnvO2wU+ZhcY45Fgd2EFow/T"
    "xd83hdNa59Tx7DYfnCa6mz3WCWQ4Z5V2OtFwpp2yiEaaA2bDm+cdTA85uxRECxO8A5p63bys3SL29YQwIBlXHrqSZc4mGofAAvZ4MGEH+1bzUA2r"
    "uDx0AEFCJYKBYwChGK/C7oR/E4doHXrrdDzq0KaqP2Y2aLrEK26c5D85ShukbsUznG7cJ4x3+XQatubiKAX0cJrkq8bheDFiQTQ7KZ5mFCNxX02L"
    "oSpSVFNysnnMrzNuVoxVyvZV1JJ4rGnkBvJ0qTWKzN3YvdiC3Sq1rFVPJ4m9Gs9SXORdFn8ymVgea9+uKDCFdZCdDWJkiR1MIJiOkVmQGrPkB4wx"
    "nx6kipBGSv6ks7LAwTUek5E0B8ybxBBUpw4Xwrk9runxm+ODigERD1A0FzPp16zJbQEzWK+IXTjAZa9cY2xf2AAvNalUAarVpikiBhrfHHYlz7Q1"
    "IJkhZkQy/p/39oNLmBK4CykZkEgZAQAxk9K9vgaVFxUkt0FgNRwyiFo7NPnX2UElNLkDBWIdqWKVpe6twGvlhGQvhsyqdeOMZ8gLBUxOCpFoRsHV"
    "L92cTDgX1KliCGVQ6G6SI4KWfXZyfDMAUo36zCDqnTRYf5o50/BEPMPwfUg8MNHgtIjHMKIg0Hnad4pkyPWKTq6YBD6WTxu35K9Ou9k/4jfiYyc5"
    "2in6k8IvklATdV9rI4Q/p84cXSIqrclIZmwSBRziyFxALrEPHZnExh/TMgI3OxI14YBP7v1yI74de3HYShUOvYy6/mqHUoRdHhD8kRoAMzM8bemM"
    "F/p95uqZosGsgRumfEBro4dx6QoqwROzeZ/Gree45NxdECt1ak98uUNA9HIIaTMmCqjjPDx82D2lqOeB1jCQ1Eo9HlwKK6/3uyB4/DcR6hsXweg0"
    "44B4rDtGLA9ZB17ELqQbCgNmGCyr1xoHbd66oudvyGd2T3I0VEkN74bInBdMy9EcIfIjGcvFjWzZCLBGQHQewz0U9/ZWsZEempi0JpARlUPw+caQ"
    "rNSpao8iTANmRTHi5NDqNr5ks+Vw9Bob3529UL6RIpbGvj9YGqv1AcaE3wHpEs+Lk0/BqJfHckMyb97QtMOzATHhuBUNYS6wgGwEsEFgZtqP0wwk"
    "U92GxGSme0Vs+AlBbCZ4Rs8gjTqAMU5TJLg2xJR1x8fT9iRavHHJNUYOcWqCGcoMVYNcG+MO5I1704xLhfskFWIDMZKvarZICTdS5TkhhH2KTx2v"
    "WMi9U40n84HN4L5lWh+7J7k6Nv+Ql4HxuGCGMcigzYIW2H9clSnKezJnLohDSMSha/oEOmOFDJI9LOV+9fUluZqbxGdlncAZh/O3GThkaOtqh01b"
    "EsZmbFdJU1BXLutH1Sl+57QiWdHqyEmJkhpMZ+zuBR77xKQkFAAnwCqEX0i+ErfjariCdbBE6GDZLAawjIa8gzQLunRRMwdyoJKaZUyg3DObKo7Q"
    "1J1KhBTGwaay2YTk1GJnQZm/aryHGlKfv2Z+mjzYgb60UNUAYKOpdfUUOCCZ4hpoY5BraBJqkwaTP0DT8tqBpDLRPWh8GniJagGMwTCMf/7Xsf1w"
    "WSNlo9kSyPJzXkuw5e8mbAVsiUGyMdctGLMzkKkeJ+ZUJJLhpDT1Pk5+M/jcc38PwY32ZKsDMfbW2KQdAzgFEClwaCZwfUYdgBMENq2TJgMXp9Uk"
    "dpsq6Y7O6+ok2xLvaaYPtUGqvuiYT5HyD+xnBSVOB5I9I1t2j7z+0vDu4cHOmx3z/apLk9QQvDSy/eVEcYKkluTJTNlGDAE5XfXXi6OAAoCSXc3N"
    "i1cm643qfWh0olqM/zoGiCKoMUPg6oYhx+oFFB+Qpx1yzG3gOuE6vQyziX2MMLFoXmgOPM754Lu43ztGUMDqkipUV4IJW8vs4fX8DiYLnQiSXYgB"
    "dg2/jCrHIe5NK6/T4wEEdyj53W9BWcDBd6iaQRMcM/lVIM09NNGsNxsCa8OKqBpLaesgHgfwKOoU/xpAlduHKBBf5Vp0T0DFM+RWziBTtEq4SPC0"
    "LGDc5+4B0K1Bl6sNYcccUgAhO3H8jsGE9h0J5sFmi/003ysZTJDKlYvua0hchSUs460ugKhFhmWY4PR3K6nEQ5i7CjFw0vRgMNkDbzP7HR1HeWTz"
    "YIM6yEAur04Bli2NLm6cpi/InsrpCvs93t3sdlrYfOI1dErJJUTbhOJqHNzdSA7yxr+DXWJ0YPNgTLxhOSaSf3dtyzfqEsVs02Cyy8J92AumcSEB"
    "G/sJuGGNaL3e9TqQ6I6E8EEaJ4chrC428thhzntACB1IUKyNvOydpB6HsNGIXKHWYR7gQ9wJgCN+9dq4MfpeVxcIUXDyD0MJxOImOZNO2XNIxdle"
    "AhjZ4lzq+GDy/BA4id1G9SCm8v56qY5HVZ51sU08XUGzMomt4ZSivUNMdXsnQVKQf5AMiJoRFeg5xL4fDNIIzHNDSnJTO8pJPHJAzBq69wQGhqrc"
    "3yIUSBYXIMbzNgNeZ7b8RHrAz5vAR+YUcFp5A8S0giQ1lRS1g6RljFl+qIgCZ8AmtIDwD1MJkxrJLQZS0s2ggBCrhA8yizUYLLAU/2osiFFIE41V"
    "661BRWgFERer0gMgUaISdhKu34yZuj17XpakAaQU92LfLICvAuPSf12AXkIHHBULFGpmWT0BZlO9JELLgE9qVsCnq9OOzLB9KuhMAPQa5UuHasrn"
    "4KGCQ1TU+SGeJlgSm9IfTF4xFhLaJYjhYvVJKZ1NtJ8DcwECKwfoahdbcddQES81Qni91pBCPzoM0NnAp0D9BvVAgGQHlohgdJuTQzuYkBUq/CbN"
    "h2M3QvVRqWIvQcxW/ONeaDqGRlCVRsiNNMCDjRWGf0HPvZ4CgK9ZwSFghIEjYnxWvm6ktMaVD/rIDA5EWQcWx3HGWFTHB2gT+9uBtFm1xUcc4qyJ"
    "a/iAr0ItdYORWCTyP5BwFL1KDO3m2DAbpyal6gnCzmklkVwbm1iy9CONDOkzLrins6OJD64mHbOzYabMf+xAE8d4TtEMceRAO8PSmYtd/R1i1ylr"
    "9tejjOBFK+vg6IGqT5peSWlDEtkhKPBRtCLZhBQn9fUUy6mxi5suR7IHQxLWxgxIwMc1i6WRePaKDXEiutDsLeNnj7v9DWIaZOD5w4j2Qcg7D7FC"
    "0eQ6uLp7jSbOsB4AdquzXlEFmZU1n2IGA1UU0GEUMHDkDQJYHZwC85uxTqeVDW3a1DJ+71gFswOTg/trnbHu3sFa052nm0h5bYKwlusvOwomFfaG"
    "A/ZSRVlgzluCuDg1xxGeAYbE0KU4Z843PWSeCQ3YNmOo0yn9iDtYcxzzxNrF3MOQAgKyMXEMgvqFQcz7TDTqzRT3IBx3qacfw8I1TVAUcf1zIAr8"
    "JJu9HkAr1sgN5CL56PYWSnQU6Vq3VOhrckVCROceqooTKivIizbaHPcWUy1hu1qvGjkCbI7sV/MCoGDyukfGPAQg42hQRk+r6/Wv1RpmNrMNpLi5"
    "XE5uso6b8T7AtRtI0LfbQFjE0SYoCPzDkFkqY6fUuATVnErjZilrCTIKgBHkK2aZEdLLaE10aYujsVKvTbCJpGwBmGk0Uyb+81571EihMHIDDBC/"
    "86B5Vwo91Bsy+6RqCApKrEgoBEZCRpD/La13XTvOoeTNtNNpJxsrkMIaH4ScYnXwT118KIqRP8nNCvF5KCeqohWpOyyNRp0G47FVR+ThVGn3ZunQ"
    "ZDNfHm//AKPemX+NOdy9LTngZzf4IPIbMyR7tFcolHM5A9MjqAt7RP1BaQGVt0mkt4ARA8lwCOveRD5ThLO3Gc41CHZMoBpAtI2kQkA2zCwQG7ht"
    "FziY7/nM4/EIXUhjcVsGCy84QPS+Cu0H3UqVcScaj541QDfYtjlQegplBKOIrhHVh8cm9DQBOgMup/xlTYE4BWTQrs21uZvUVVjMHgIKB4xvUF8I"
    "+5xtcrUnUwyaKXfFJzkom+7fJelmDwlXYYYcaRHi9e+0pKEWuUtBGsjW/9exlgAR/Q7a3Ded+QwFEWLez/tkgFFYzQb6gVaEedIdQ5TH5G0WH2z/"
    "JqsUirsNQPg9ceR+tqMIWz6b4e8pH8lOYjGIMFqrOlmlBnTwG41fUS0kXwMYPGyx/zl85V9T8JX2/8/hj1wssumF1C2iE0UPwZOe8ErqQjHvqt2O"
    "4VTjc+WxoGaETeoBoJo2oRdvB1KlElczTARmqDGZ8W6WdQQFD7d5Y8IbiTpRGmQ03Q24W7yum7uU3VV1qeUyW8sXQYGduhRJGSrTaUDnrRX2Naip"
    "lsLIeOhcCV3Swh5llQ7kEJqZf7oH0Rx07LCaDFZC4xoOlLdm1aZtpNYnNN8L62W0jL91D3mVguNiAkNyNbqr9TRCigQ4mlJgXncqVcOGBv2+rKiX"
    "Uw990moeMO5BKiSkWB50gAtCQE+ZIWdAC5Vrr5Hn3LIZI7++C59QFYu+SAgTvckgRAIHudk0iIzYDqS2tcxLKey2VMc2Qs+S7jVJwj2UUCTGD2gM"
    "EfcBteriM4orQpvQPgz0NggPHzaOimAwkXcfalcrXQ4lkn/TPWDzCAD9cOev5yRKbW9NFhlQ2aNNF/puSQ9Zo+lqmA1xZSIStWCYEig+wo+D+wjf"
    "CW9wQqiEvePslK77CPcunKwD1QrSdhyiKahijEg2XC6+UnORHavVOaEhQ3ANWw7Y2DuYtRgLwSp1UM8ycOkyiGqaWJkoZdtCH/g1ovi3kDgQRN1C"
    "FazMmhcXS9HUgcxyDV1qKQnIacmaslEsFNEd+tPGbjyQgskIOXIzlJXzN1Yuf/F4/ooZ6QQJ5dS6lzHP6jXRfXL4q8fXTj9avLU0c3vpyMzSkU+W"
    "jhxZOnJiafbm0uydpdkHS0c+Wjry0PwGu63up9aJ8LFLRy7CH2YXzZ3LX84sv/MlF1pxgstWOmEdL3cCdDfNvv/k47eWZhZWf/hq+b13qAUg0VYB"
    "84W5nJ65NHN2afb00sxnSzNHl2bmzb9XLi8sf/kjv4tzbrbMFHnK4DmUTveTayuXDy//eNoO99H3N55ceMf8b0Ije29p9lP48pk7K5fnVz69/Pjm"
    "Q4YdQo/ZIc1T5DJ39WbGz55/9MNPq2duDiVLs9fxGxfweeeWZk4/OXdyaebDpdmT6lN+XJq5tDT7gS0aMs+gqXh8+Jh02oVppoE8+fjY6qXb0MoZ"
    "3k56RtryVbDDOS3J5/TOJ6e/Wj3z/dLMzaUjx/nDZh8oVnHX62hp9rOlWVnzI+/ggn8P6wOCYJb97aUjC7Dy1aZxcqS7DL3rM/zKb/Cy80tHbi0d"
    "OYuPesi3AAPgKHUfguU89sWTc6fMp6x8+GessieKsirLob/aV5eOfKEF7yVLvyaX372xcut+cNWrteoE8s5xAQ2O8oOlIzdwoNfNSj+ZWVx5G7bE"
    "NuiEAeIv8xr1tJaOXFk6cgq/aw5nxgjHbSuw7hB2/XpfqEKjwL0ekujx/Bfmm5fv/Pj47jXYZb54qJsye7ErpdJcKcvHv1s+trj87uzqsbm4AoIJ"
    "mf2WJsTssKXZW7iO52ln46uQw4MmZ/nLP5tHFpxgsFm+fHf59DlvTWbv4cNP5r0q/Vd4nZkx+PmeYhKp1DLYLzy3ZhpgDowU3aOJNeKx+ul31I25"
    "Y+ajizWAXtfo5RNvrZz9ZPnKqeV3zy3/eD7nBGiBwKn+1oojbijYMmHnPFX21/Y/iVZ66bCZu3dhh8DTbsD/zry9NGuef6/om82rPf3BjbeS9RQS"
    "J+ULYK/lWx8uX765NHOeVNvfHp5YfvdTUA857fu3hycxlqJa2OaAlzTeR99/uDTzTkx0bz5aPPz4+H18nVE/F3h0RUi0ldPHl29fxJGdDyFnDsiI"
    "k0W43EkjsohlwZVYkGVY8KeGpcluI/copa2HgAbS2tVuLWZOr17/7vH8O/6xwLr0bw8vWkvcSP/jn35Yfvtj/Fpz2btLMx/DXTNHC8rjdYVCmjkS"
    "h2Q9A7qQI4F/t3JhdtXM6swc62xUayuXzFl4Z/nTu8tvP5DX6tGdkAfRYmZRaiQeQIxDQVFMeGPKj2Fp9ifULh/D0pufYYudB5mdfZtOQPk2szpq"
    "vD/iv6/mRqoYxwJyK8fDQ4+R1YGnrpw97z/1oqLcUY8MefoA0bMJyi/y3IAy1julUnAidwIvuIcaEVqamTUToW6Ab4SSN+y0BFSMAMfqtva3jekI"
    "vNNV+o2tY7LXqutA4pZvXzXGlCz9KTjwD8+4O/OXeEIp6TpdkmFb9smo7BjwZCNL7R5+JmgdMydGDMwnKsUCO33p8Ky7uWQU5jrELBwEV8MbCBAb"
    "bQZsnmW8k+HqQppHi+8YGQSVASvwFiqet3ApjOqcgzGyYJ7/28NLpCJXFo2K+Amtz9wHRaUY9REVktdidZ5AUo2UIaNNaWzgwUWhOKneHD0IcPrV"
    "U1+sLpwi+Sx4251AWswUmc2/fOJ72Orv/vnJpbeMwQYK/8Ls45ug7Zavfrc0cwMl0srlBZpYDJNv27oFe1K9uGXby8MvWAsvumd0v+IMq8kTBHWw"
    "3YvwQV1SQd1EBpW+vPPop4+MMKhDnM3c5RPnwUKY+QDsYfyOpSNH6bSEs/idr8E2//o9c8rhgfIX/R1SmIwgbuxZwKWH2NkNzCq0s+gbVu8cXb70"
    "1fJbZpLmlm+ffvTdW1wNZDyi4Hh/cuSmOeFXL4Klb0/4HU3N0MtVxxbLCt/6+LN7K4tfrFy++uSc+Zo7j29+aOzfqG6g4f9T2kID5LZ4O/iaOPDV"
    "VzTzsKtnPjFftXL2y+XDn6JFBdY35i5xVzp7G07bz8BQ2yk9110tCPH7ZWgXHwHpefvw42sfmC9//Pm91fvgSY1ErrVXmZHYC1+h3Wp3H04ZDEU2"
    "yh/JXgdJPsr8WtonmqdP5L8oECp4Qe++9+jHS+B2cBoeZvvmYXIrXzRby1qlRrvDoOnFizAv3bbYmSsnzUTMmA1i1gdNNjgEYG7fe2v1zF2MeHYx"
    "RK0NQsXxhS+FNSVdQR21LWiHhm//9IqH6NGft90WlJAdBJvLyuvnxnUjSeX8BZnTZtmv4X5ZcOTSgbHrB7GWjlxDU/F7cnOd9ZvlbV5+U/5FI5Mt"
    "MpFZWYYh0Kiq8iPH5G7YL4L29Xh+zq2cO758yzgE3xvrnn6mlcfRr9y7aWYapVpkzsrZHuUYKaddOoY7z2H505Mrl+6DRkejNpirl6v7OsCjB0+5"
    "PLN69gZ+XKeuP/gEm+xm0Mm2F/APd3E+H5j/g8bm6ThTGxrduXL1e3KZd0LhaO2QSN3q10dXH5zBlpfNSncUlSas/Q+XV068Z+4giR0O6jNQ1h6u"
    "nPo476Zt9QInXrAEXI1IvEQcH3dTzumJ3veScUhgKYGtvZ0iWnf5oTmfjZQbD/K8KDijNS6vfnVKZur3zRTZ2e1kLR25bKd9DxOwGydree6UKtKD"
    "Z4tWHiGwBJ1vzIu4H/cRrekqBhGGGcUFQz/yuXmDosrhRB5/qmeD3Za/mcEwMJHOJrt1X5QaTjoI3QRGtw4sRxYsBO7FSi2VjXgcAhKz18X9k1SY"
    "OCRHYOrNvJO1gbfvEdZ4UmsY9Or7qNJdCJFoiXQXHk924ncBirBCWghmeubyyq3rjxZv4SI1Wy2aAfxtYAoA1KDd7rY6fPutlXO3yF02Kq+BJzCs"
    "3p9vrH5zEWzAE8fNBXJ0KYuCRuY4wGhojt3rxVqjZvziiicagi3Q3JT2l2zCiAEhQa2Kq6O0dVD/8a3NXJsfnbxo51Xuop1YcIsRRPdLwYapX61c"
    "Pml8hVw2WqtatDqda08Hunm+efyeV7bvIWJ0+R8KOFL5oxsGVdhRdFM/Wl1iTxu4X0oDzJ+BAyOZgoERQ9f0o++/wRE5fQmXLR35EIX7sPmVXE7P"
    "ssWy5iqzeB3q9qwe5B1F+iq6n9v7AmEaBxOoUlJqgdqw+zPvkaH+Oh28hA4cG9YNBJiovpCWFBoIdqj/JFkWQDrW2O+4yuBvRvqWj92En8jokGs8"
    "pmNbbUmMR9J0IKUSlr3TJfsdbKLDM+aaYNrNzTjsORUwCW15IDwQkpAsnUhcswPtvO+tTjYxuFTL+BQwJrrun8OkioN07jz6zvgOd5RzTqqeAtSz"
    "74sx6ibVjAVMeNjgd8iWzx8ocFBI5JueBw4+vdf4viosMGe/znp5yOajo04UaPN9tzn2kQ7P2IibH21yk+etXfIrYrMsWh/6+8A6qPmEgaDQN9EC"
    "gV/ZOBz+wUgoyzXsLbNNBgL2Myq5cqYvXxoE91TQLxLQs2cV3+zegOc1sr6JtW+jicELyeL3YofG97uDojV7SjbObXELT5MOzm0lp0tUqRaHTHR8"
    "3wvloxt2O6prQCjoKeZv5nChsMgrXL/goupQwA5Mk0gqLWXargosWkwrHzWP4+cwPMXejbzxD8YPfevY8u0HEOTTkczQkLi5emxu+b0TwcFGcsvH"
    "jrOH9Lirb4LOkVmLDTwcMQt4zqCy3/C3h5fy4yO1ZRZV7YAwei6JJCyeRen0SJOc0OTtKE9gbSh6lqLRGPqD62/Bv3NiCyys1Qk4xTrMVoLlahVq"
    "W+MvIiUg3JQszf7A05D7YkiL8KIsoD45JcmgBRzPPEZzvrSjffL9+8vXzoPaOf6Z8QLhdvHSABk1XsvkWMVAxG3j2dpTFI/zUWuZ+uf5aXE+ckaP"
    "3ajq4Xav6eejcQodlRqQlWl1rJ2qYign0PC9h3NxBz/vPJmPw2/WOtheAR2QWdi3atG32jbpSFstNpHzOcx6fXSNFNk2Rae4cva+mduVw3OOYpDq"
    "omzGkEI2OADV1hNN6XPGVLUW/YjKYZojqWvdt6wGxlmcrBLpNuR0CZb+Dip9X/Zk/5Lqf/T9jZWPQLP6SxOJy4yw6gC55Ka5eToxn5pJ6ANcyAsF"
    "Bka1/O75Rz9dw7k5bRZw5fSMO4qMfMb3y5x3vuvBIFtlu5oSw5ZlgS/o9h0ZD8VmRaPYt0tg1Gg/DMpiKn5h9cxV46VGVVyuCH9A0VUOOBQo7Ox9"
    "gemrj5zb8fSWPvXgT7k0kpf/KrSli/kr3XLqP8eXNeSrND772pYVBkWKyGzWLyRVPc/m3+z7lOMqoDeLNvnGnZtKT9YtVO8JS75WMjT/CSh6tyUu"
    "b2bzTmxERtUGw7HfYE4i+34zTf109gn5FQYSj+RF0yfkzQUwnOnq5cOnZJ5dCCswvdhYsKIoCkKfXvcwV3APvMicLJX09l0Dq0jJU0SUlHJyh1hM"
    "dmZurtw58/jhEbVHUZPBOvKZ0ynrsSnkHMqTEWhxtJFmoQqWICFJTWDvMaon7vycXn5vAQYeU8cSBPOfZoSNrdJ45ijeOjXXcxHzqPzX1bPz5Gvl"
    "bOLTdLFNtaqclh2tWMNMTe+YChB2Ap6tzaBR5hIoQnx2TeokGnJp8hPF7Y3EWynfGs21yaPxF1dxL3vPX5pFi8HpfvPxH8EyAEJIe3mRKTai47Xu"
    "LuKzKDivFzBDDTZBQb6rUCignKaN5iJUtWWJDbPjurar9XQSKVfwImsHPlpcXJqdETPvtFzHf4dUymd+isUtqj5RoUlVwz9woZnsvnpzIpmSn9CV"
    "jJysudP3yB2clDuwvwG39FA9I8E0FanhyOk7/Oq2F4Z3bB0eSgCXON4dB7o68OoYGpVM8Q8wGHexccAf/fDnx5/NgECZXfTdYRQMzzUmZ9QiqSSQ"
    "5B5oi/arFeG4iJqBOZSEm9NduoXPQLK32bG9NozP2p7kXj5JNgbcFQBR5SDRxgmweIgdxqhOpLobNauy1xjU1RQwPRXsuJJMjMEsTEDnk418r7aN"
    "oDCisZmE1ZLBIpguybqWxxgNTpgKwrNd4ECGDrmDbXLZ/vzk8MXlxUUU+C8FenJerFMvZmU8s0c/gJpePnbX3AV20Nn55Xe/Nb9cvfc95MaP3V25"
    "fDIf83FxlsJnciJ15fOrj4/8YFaBQpC46eZJ1ulcwTylcXh/Wln8whzdy+/ewevR+Jw5jRYWXmAkAZwm1OtGQcDXGfk1+2hekp1lKjy+3AO5tRb0"
    "E6/Wr6nbuQ0udtKDjhbI8YwDFZNQ/0vDOhEFJLNtVKtAgUI5Ycc9lEJjgNF6l+CLdeGbHLf98Kpvwl+xeiUl1tVfQBJyS/b4+Pzj7xbyUVJQj++d"
    "RrQmRrLA9Uc/D+EcJCow7Se/Au8VFv0zxnUacwFABDOgbG6eMCvLC2eGdOFTo3KV+6gzRxQSWWDpMo8CGXiAj30fFnfWaIqbfkr7qkRZTy//dMzo"
    "FO225PUTU2qCduGee0PJFIRwsjWrKBAsDK1/8fHj935wjxlYtyXuBoWRwmK3B9OryFKA1iK7yeDA8ifOW894+7Yd27a/sj15cefuRIYPna88N7oP"
    "fVvyKPjILSMjw3tGhl9Itu58+eXhrYjZ2P3KjrW+Beer7zmQAcEYXtmVjOxMdg9v3bn7Bdc/Ptn5okT70IxSETt7jflfDKiBWdXnTGzbMTL8T7u3"
    "jfwx2bnj5T/CoKNzs2PnCE81BblWDs+RJqMgPc2LtdFu9ylTkIE2Rk1iJKhFACxXY0fds9Bim2q2UCrgw1e+ACztyslTTz5+y7g79nrzFnuZ9Y3o"
    "jctvvbP83WclAKydOZhJFqBLgouAFM1eAcPBfdF363EFSV+Ihe0juFujUOheCBkX28PAGxjfkWGTTzxpyGtZQ5ACLtZuRSymU2gsdVsAXJL8h5Vr"
    "FcXGtBCgHi3xXxVODtVOwz25cAcUeBVG035K4Kw+rDG0ym2dQO5BdwRNdY9TzRzl9PQyUkNFXTqotR7q4YfE/bCZ2+ZWbSUuv3VMoV+L/I7eQ+kz"
    "CFIyMCwgjw0t8miXwAmf70oV8PXAkwhGCZu7p74wxzfburDHzUx/6jD48fJX38G/WgYB6LZg47quhxlxE+sugyzPtIONinty4T3IrpFEkZPlDDNE"
    "wZi99cnlx9/cY/QWHuh9dJ2QXm6R7hPcXLzDxIYYcvzii0eLJ9ERIP8LcnJSeXATcZmnxJY4bX54/PCknRHxsxdgVXCD5BTMVVQVN4v8C7JAthiz"
    "EE7wHs0fktfGmonxEir8sRzwJYpW/rrRbtZpVmppg3CNG0epjJEnY8D8rtVxAuIVoQ+te94IBaWVOASbE9XlYyeefHyLkBxGjsJoopdj/ciK2+P5"
    "L+OhR4AGonNQGjWCf2ZnITn000ert6+FEScwUTHMKtgVUrvm1eZi40PL6in3+dPv1DqwGchQNda1OJcu60oJ89SuBwqRRPsjcVqAlCYjY2aBwCmk"
    "7tbo69X2BXFb28Gn1ol11hgo6ks0WJqkZz0unx5LOUj4XuKKssv9NV99+5uVY6fyhRDOuwP7O0weRCMp5lBYPolA9xM3VOncOxQlQ8fyQ1xViuu8"
    "TxghvZeWP77PCTM0oFbvv8dAWy4Tc4vpxXvIBUsDtfEGZfNsCRztENAIl+4//ukvbvasUwFz+LWUrvwFf3gLJI5g62Zz+ImjktBpnxzTJU/gNZ05"
    "Q3hT0TUf8w+l+6kIZfAMrXSgrlagHVDCnAA/Jru+g+NVdw/K7oC9VhDxWCGpWs6Y/cDB/qA3BA/xbw9PqLoVLzRIKXBAaRye8UeON3nDLrsXxs13"
    "UKvjwmtx/R/P3zIi+fjHh3KEXc3XCa68fXb15k8oR+Gf6Gm/l2CnQEJgidkwCbD/ND1FRQOFgWVlMrqGPpNq9SLGg6BsIhrcmZK4Jd9amrlmxvzc"
    "33644tuVDkWz/N5Rq5CXL32HcaPbooyM4fjho8U/BxqeYBXAa7tGA8cO3FbC9tn9CKYp7dmnyet6FAaotSNVoHxBIX56Tn3+7YLRqIcB3oXUYG/L"
    "tPd3llvLYobaT1S2Z+xhMLdewyjmGF/LsVacs0HIFZ4fcNiUHiHmKDKngjk/qPBAj6qfjeF6EaivCVRzv4J/mrU0L1+gpYuO7+C0dS6qGpAaTEm+"
    "Sl4c9zZHytJtGjDYbPvVQv6hCVboXt0aICeR7ANgCBTyBkA5Wx1MXpXknbFmwQliSdWyD6FWdxSF+hsdwEDOtYEUE6XlH64vP3xXvNGCmZs9WlTc"
    "VBI+tpjBIP4AAksRUptGAY19kbFBoB2jm3AhZ+F44XVvouzmtB7t4Zkwh6ZOEztrZXrLvI4eghOaS8HdXP3aDOYnMMlm34VJmPks8LEdJs84ARAD"
    "+SSaoNvKJyxaDhVkSmdqfzEiLCjaCIomr0Wp3JxUKzXw6eB+1/caQ/PVyqACvN9jXQF1AHAUr5y/QcvDh+sF8DLkXfpcB13ijEx2cVa/vQk1YNYb"
    "pNMd3CaN9y3E7vQX8dqsWttUt72wZY+uacW5mYLoWm30/1pw7G8PL9lXWFsXh2L8WZCUgtKaV1qylA1kkBRNnxmp4yqnS/dXzmHwh9Q5ZBSOKAFb"
    "WL5LfjXC0eg2W+8rJj42p8rdepoztjheXL23V75xcwAUy8Y2TDhk4DsAAfTXZtOhMgoBahDT1J+SwXMyr1wERen2o+/P5b/LfUsGJdvmUypddEVU"
    "zZ4NkRK2SeqyrY8WPlCcVyM2mZRjWPAhza6Nn0BbqOBdlgWDXmouGrP0ESlVKBF7BNTL2v3wNlYlwsZNLYc7Okawx1Y+eOfRD5fp1GJcZD3dSwe8"
    "RUUCJPACbkguvOOclzEHiKkhwGAdZoBSjqSB4WVpwoQolEgJGDIoEGusGtczFjwOz8HIo6FWzGKeeM+ycFjEkNmXTawFCn9j8WaC1FbFCQTOxusc"
    "HG0AbwQJMGdmPX2DAEC7tv7Bb3kB5Hfm0+h12L4QNJ2UcdAzNUYteKhGoRnDW1kFV/mZioCA4wc4CB/VfUcytByoZTYJs9XTkE0CCjvNMv9krP7d"
    "w7t27h55YcvIFjLmoc7jH5973toFsHd4Aw5hzDrzwl/G2B7AUDw2z2lmbp8FAL2EH2zs1uA0Bb/AHMMUi4eI0yWOGs2+n6/ZjYyQQj0K6QkRIMja"
    "5pDPngAtf/IlQl7syJwIbf09dw1zMmR+pXy5n4iBxl2Yq/uH4UDUH3uJh5X/kacRUQ9FIuNF/zQQ9dyi4v81jQrAGH0OybMe1jCe3IW1LOtCyRb9"
    "d3rAGKVpvYuxX1ttYmde3bd64TsjIvY+iEJ/fvbRj9foGHAlXwCga2a0V3fuoYYmfaEY5UZjQMGN+K3XKJXeJwqRoVuB4gHoli1CYX5eHB2Z5hLU"
    "1B7sZv4VI3Nf3U6wIX9JOe0lbyWXJ3x5gtw58wgP+lzIFeYc9C3nAkfK5WM2rhkS1nPYDORVz7BWqTi/0ocdnF9yqqYYCzBtcRf41F9nSnoE1lFr"
    "q/09YC9UFB5Q/W7+8i/DyTYgY6h1JnEAMMTxZqVbrzo7ltbhadYqv0hFK4QnQWGQuIcj4mYmvl3n2d9FpIfD7RkpiimEwzN8HEFEFclLjsxbILWa"
    "L32g4TcuHbmOSv+G1FP1zrj2kjCX+pSAq8r99pHOdQsQsMAQQ8G0Zz7Ymg5LbAEEMHIlWlI9rY/EmlLKfR/Caq/1v5raV2tnED/+4FdTYPIiFU6R"
    "C1xyk6qth3YaTMlb4DAvPDl3neJWj299tvyXt7kgI0/j41i7cuw8ty2Dl9+dGsoeM4wExpiBjDEMh+5zyXoIGz//u9/8NuE3q4bNGzYD3tW82/Zi"
    "rlU5v9auGuusEbnn1eeLP/cOi7gYYu4rZt/vZzhwLCz/5QdVCQo7LDYGImw6Yy5gCMLnV2GqZ99fPjq/fOxEERp2y57a1o3DiC9PmRKAf6Ug5W+7"
    "CxVbllyXq3BQhfsCcEvWtzSSjrRrmtVGGUO3IVrbT16DYFRO9ICxWXP26ncrl7/Q6DWyCX5vvBcg+Devn0Kg6v+89X4yNVbbP2bMgSlkiaIuh1MU"
    "opz26ZlOf7d84rixNGAXBrcDlD9yv0/YJGENqs7NhyHkD9DRvoNRN3Oo2DKZsLnr+nEj9hCjGwA40ZaN23a8uIH26H98y0fO1i2V4T1er0n/CKEk"
    "cc0rSC9nQDNrIK81nyzvNbOrYtc3efWOzMPnc4Woyw3exlFZch0L1QwK4It1qkI8NZE90sEMBm3NmOQUEBuIcr6j2XEQSg5BT6VUNwz/tenIfvhv"
    "4GHdxt5282AVC5WeHD6DsuHRbOo8MhRSGMNBAyCgR5FxueuYCB4kNgMMUdwWaCokNQuGwnnNPbK7YPvWGl0qdssBL28/OfzJ6jcXqfztFTVu+Zme"
    "9hpAjhkuhqEk3CnmX0bvsw/7K65nmd6A8wZ/M483/+HIylvvwP5DMC/uV+eNEfBTbsecGmZm03a9hoy37eYbVQrgDXnorqXZ2ZXzn5sPZ9WJbhVl"
    "VUHAxP62D5J4mMJ4uBBZpp5ddEBFcAGzp/RA8i/H8rFOu4r9IqqN6gSkLxkVjskMNtnALQb2bGNGZgJMQUWgy8eOYnL2IYQhKSCm68WUtWR04vJ3"
    "75ZASazHjXbeOeSMncNj/URgyqx+89Xqj8eKpMx8D69Qh2BwZhLT+n44HMfGSd+4GKRl/aPVw4De7Uc/ffT41reE6oZ58+/mKpXzN1Dt3C4KIHqJ"
    "GoqlBBFyHVrB3AsT5QkESJJMU0aFjTUroN/ZMl4vD7f1WkhVyNclXjbpx8+x/tybbfgo4QM44crCjHMk/H8wiQWshC2oKW5241ZL9c0WQnrXT/FP"
    "00bNk7BzEsaqddpClmLRrLFEVNmcNwpu+dKViC0C8VEwrWHw8hpMZcO3CbHBLOZeL1pIH6rL20Ll5smTVPZYzq8iykj5OhrxEG0eqUGDH51kRQ1B"
    "ij6BwgT42GkXvGZtDAuDM3Aec8fRDT/nBY1m35dJAxu1YNjUrx7aa9adtPcanQ2tUzTNIc5RRYEadv2NIe82WWTJFuquI9/jwUuFOfcsel7bn6tn"
    "bnpUm6XFD1MYcDRyjP81XrIxk0iNTquFAe/Z7GLRe6xh8U/6MnMvaMjpxCpL5W1AMBH3EL0QXc/IF8IlMgBAhfdYWa6gogUVfU0DyxXtitY1q+Yu"
    "h/Fa1hX6+HaHbbxqAxQIHpHkEpE9iD7RQLIXbE3zJ/qvI2UBSzF8CmwqzdmRfx6cBWceYBxKHiijGoLcbBdzK87YFm0mRW1ia2xWhoKNFdRTYFcf"
    "tEPEPf6BtUOQ8EI0Sc6ycJCyHMmjNTqAQ3Hx++WHX4eVniRkjWlOe9mi2Ui2Ksginv2SjEtFnFVT5f55ygcLtmenkViI0jYZ181GNSso3aeIpZjd"
    "kkWWM9gfF+HeLKPl6bwBTSSOqrj/KkIZb2t1MJ4j0rYFRkKZZA7Z6hvQZGSfsN8V0mw7r+i9o8Es8tPyBE7/zHF2f0pz4E81pTssHB2r/IkSAWyh"
    "8SZAPsx8mm1dxcwmnXu1Dl5Js6zpNiU58+NpLANi6WLmAzjC3n5y4VMPCHX6p+VjN0qM9Vy5v51OV/WvBnCzsJjf+Nc8Hj4amEmiJhE7h67X9YSP"
    "v1swBoMNmRXX9XuII8GBunoxoGltlwBlykEwTw7PCB6Tc6CCprzaT4E/fbMPMfABAI5xneyQtOGnHUFijn+3cvIw0PM1J4LtZr/XsYhj5ZreThaA"
    "uTTzuSrlM7N7Y+WkcNCar7OHaiYM8OyC4UxXob03y4QIgqrwyJr7oJNaVdMxOoyaAx97jhnAju1n3rRaAH95FqfxM9yZ191XEHQL6Xpc/hH5oZlW"
    "kJnx+Un+dnttrGYrPUmchXFMygwRMCEsrKS1PvdcS9hBn+er92x9nu9UuHkdZYZMefuAm14o5okOJmCE5Tw6DcVtci7+Wb193AiJdnqKGGSjQ8co"
    "a4TUuB+u4j6qCSJVBGlh8QDhW8QAs8ABWz+wlvIAgaU/PSgX8YllIFnbnymPFSq4wX9rMPUTtruDnngCYeJM9wJUltQ+RFLzcQzl6aKiBcx3Bu4j"
    "0QSeREq3smKGPmGjAwrBLBhIwdjmMZCl8NGZm4VY0BCv9eiHr42RT/oFd+1MHH6PLK4U8sqxMxWh4N6nDi06FI3hyjdq7WYDa5Z9+MTq+18uXz/C"
    "iDbES4yoPYQ6ilecTK204aruqu6podWl6xgCHDS98dHiKahPZ9VpYTKhpRUrqVorCc2zP8Nof+VaStNl7Ueag/vJxw+d8eoyHpKkmIS0o3oK+VEI"
    "syJsiF9lgi+hyvCYHuTUgSwbd0QICaFgTCxmghRR16OT60FF5jBCMI8pwE/yUSarm6w9pD8OP8L3geUGs5O9jAecabnxiOhSOGZr0DBi1KKsdJIJ"
    "QyJC+VUw0dLGSGBoE9DqoNYhl5dPXp8dZOXth7mKsTmY3B8+ePz5V9GpL2qIYalyaAahQwOoHGjSYMzcVtOY3MbENtpUVyXpEzG6+hz8n5kL1AI8"
    "3lrd5h0wRT9dXr11BqPcYJwiIYGnAHhhjhxb/vgufNS1m9Sg5jU4T1PrZI1jW6yx5kSGE1pppxMNZ/kqc9CnNXRICTDI8NlBrYDwId5RdgaYvytv"
    "/2CM0RLV4IhSOD9v/C2LW+bxWveMvbDVM98vH3mX/Qjf1eK2EgCHukD0TuNV2OXwb+Lyr08m9CtKA0hFrQMoMgsBhFWxjj9WdsuRtkYhQf0+nyA6"
    "QJTb8BM05MVSj8+/QoYGziFv4cCX+3JaM1VrKce3NQrNr7MqdVtAyhP7DrgVWE6SCYgrG2EQq9HcPQEPtCDfSi1r1dNJapGDBgPKgiDP5nUyyXO/"
    "PUddmpM5L+68M7hm30fZ0dVsBMw/jyXdX+Z5ejFQuChWGx2zs3jkmt/ccaDh0wz61M2+zIn7w1nEQN+U1+IzODJ4R43FubFblV9AuYOM5slvYAE4"
    "53pFzO0BJq9gJhI7pQ0IHySVKoA/2zSxRFKoSAlu6vRcnqFQavbnUFkIowb6i3gq2B3FxLZqSkjV5R658OTYO+ZYkWZOcSvfD1p6MyTimTsIIdSV"
    "qt4RRjl26x2gYXXiuBfDrdX6vgT2/N56DVhFFdjaDJ4LPbu+9DlFHQAjVasJY2mtXLns0fxiFP3x8Xmi0jHXP5n5fAUO1PmVe2fNXcuXv3z0wztE"
    "ZoXGMx60blYjATcIpmn6OVW5km91VUg9F5LH9miD5ZUMxhLV47ZpRK/Hni56rD4mKGgnGWw51WptLP7Kq2T1SlLPLiTupn/BXLB894pHH6xnxCwC"
    "GL2Q3PAAUjK+KWzYOC0DdNMu8TqOIuaGxzeuXEEWJR7faceh7JMAqJBd8RIwrdXT1pgW3S7TNotb86oqJTr/1AWmRe9aAx+hjbNF+QiV9dIXH2GO"
    "FjnkI3SZPaqyF09mn652ynE327tsRqaEnZnC7Y8/O4XWMutAxzjgGTk/euZKNWjEYW3TovZ00TYd5UViWAErzyBb2uNojNAzujhaCaFe4Iq7CEkx"
    "lV5IvhkGeDG4W681Dlp8S0WvRRI4jjYKFRJretFgomG+E+P+RPRZMpaLbNq6R+DoGkq4LxylhHKC4ZsvXpRTZfPf96K3ICSnfZwICAbmyuRdwTLZ"
    "Uw9gpzhmSDV6frkMu8e6ObM6HK+rumSMKI1U54lvC4FGeJjB/EI0cdoPLg4kU92GBBKne4UZ6QlmGgLuLwozMmnF4Rn9SHPxWoONReJv46RZd3w8"
    "bU+Wz+PKZ7PQ4In9pDKxbzS1fbNxb5oxe8lT0Fgq0+WCDdI/BavlFB/HXtmsG5Mab+bXsIBXn3l1tPIk4NinB5WzhxJ6AeJAntK6WhSSeHL4kyd/"
    "PhftR7G2ryD7Q+je2clWHnie9DzvP1PPgvM5s+Jqrw++bceKCJNY2wF7Ehkzv10lpUR9pa1fXacQtlPQKmtFNCwCtJZxaRdaN6IWd9rS9oqPzN2l"
    "G45+B6w3OiE3i/siAyOPMM2CptNiFykfzqpCyNaFlFK20WmEPYCWm8qwXfft8tiBj5QqbpsJ7Qmr7UoNu02tfv3e44Vz66Yh/Zhi9+6pdfUU2OLN"
    "H6GYnggvjSq/e/bJuVNRdC42O/zj4Oh4BXJeUO12Dq1R4ssnTKSL8lJTDKi4hQTZR8jJ/zaeGyexsO4IEmtFXjOeju7cs+nlWqP7JnkWZiESfrf5"
    "yW926bZLG+AvyJC/iyKcvxl87rm/xzKW0fZkq9M0zl5rbFKnajmdDwINX5KDfIZsjNLE8gHDWuDjj8JEMET4lq38wOGFiV8jRq+ro7+If9/fe5EE"
    "MuzwdtfWNO4Z2bJ75PWXhncPD3beRDYGYyxQHWQwsy+NbH85aKgsL4N51mKgfv9O8Hqnyt0Sw2b4i5kYyGJwDcJC4LL4626fa+yCk9S4jZNbwAUH"
    "8BC85gMrQoqm2oZEeBkp0ayHgaSvN5bfvpQXMHoX0WPQjatfn3787R2Mz3u8DNSoosRCNx8rI3WayoxU4lvoGv+I/yzYgdvP3ZtWXqdh/O63K9eM"
    "kN1+7ndPDn+1cvbLktFDWffn361e+AGDRCRyZmSzkgdx00prBS85VGtJV43P8RjCMtXZo3lpIDd+Hl5o9i8nAzEvrPay6gQage9n3AiOlstmyOXo"
    "8ZoHY2Na0r05wIWLH3pPkp1IWorZDGAezmDE5o4vJWF3VxU6oltuyPZ/qPu9Ms+aRpyanStflvumcIvIWz5juQEQ32coZxh0gUI0O+D4JI4CVqFe"
    "524xtxiUD6beQtAqSr73jmopFNEYzW6n1eVjAAM/d9TWvUnkD8sf34c898xtzgNtpKjUxr8DraK1ZvLvm2ybuI2a7SDblKjknduoFptp365ymW6S"
    "zWZ4vev1+tTnv44at6DhntUTcNxj4mfm5pNzJxFdopm2ap1o55Z6bdz4GK/H/578A+A0pUeLj/pfgF9+/NA8/nmkn2kTyW0+RToXmIAcJjf+rBdL"
    "VwB9PDfB7r47G09+uqOPhE65A4dnn4MxRzoPczamyk0eLeOFiIwvvyqFU8B0877vqTJeYOXkXaTZoA+Zywt1WnkDxBq3EPIFUKdPM2jizRMm94Jc"
    "Lzh2SJdUAMUU7rMPyGuQdCB+XDQjCAQlY9V6Cw0KrN+KbkcLcCh2Re4ocluzvI7/E7AVx+chvYOfquUdkAp79kDz8jsJUD1kWT3pAIfR3MrJU8un"
    "zsodjlDJ8soFRomQcrmzHA7EJ4fPKBuEN4NxHBqVtN5sOCvJFkDKS8DQDiaPONxQY5ChXWo1mdnE1ysUVDinZA5yJnpTkjua3k+cqQnz/uTiJ9iA"
    "8DY+B3Mb8jrL+u3dUgAMkM6Er9cawktALZ1xbmeRShO6EloKeWcpKjx2ydkMvgbny3MCqLfxdbQYT1i6kvwcqvGHLzHqeuX63RzNpDsEH/340/Lt"
    "y8baFvK94Mowt4jRwqDx1hArZLNra7ro0XYkKAtc3ikCeWgTI5ggZ4UVyw2Oqdpii8YdYT7oVbpSnS9SRmTBsDs1exSQJzduYTzlOoeQ5j5ZPq6w"
    "Zlo+kUfRP+Yiw6TTxRr59uArnhhtxria1GCxKEIqB4mF03+unNGQuDhWsmYThBxTfLT4zuNv7nnUp9GnQUEnMb3A2FbOPVi5dzZHOxuGMdgpk5jW"
    "62lH9pPPY8JGGn9pn+S+UbLCoKmR/UwLJ5Nd7cPFhBjrWzGHHeFuDrQlHVfcuG+W16CDLd5uTmRY1IjZ1pg3CSRVxmBYQAT+Oawt/QxytDNzyVin"
    "08qGNm1qjdWysYoZcrs5Obi/1hnr7h2sNZ1FtonOok1YIwSO/DtW5nJEzuXWvLTHcNPg+ovZlgZBrk6XhnFZ7D0ui3WpyNP5pBU619FT/SjHDjBr"
    "LRkC21GHwg0LpYWbkZ4KleZEo95MK+4YBKu8cDkKbY6QwtOSA4y88P9aYlZpHjkf0hv4lh0e12/Rx5j1twvOazzaHPfWXq14u1qvpgCt6fN8jkUs"
    "ziu1d97i3UPlOvu+O2WN9/tarWFmMsPKrGh0x0WDbPwGSnYhwGN+hyEeAjcWcfhLBcJoE5Qp3mjmxsg10KBgVkIkwRrERx2E4r23Vs/cRQH+Vlgc"
    "PkaVWB72uf3462+NCQaW7imzhp/5Vtgdlga4+KroA+grvPwdYmtzk/vk4pknl6Dw3cwv1ArEPvLNtNNpJxsrAJcYHwS4S3XwT920nUJ1DPImMW+a"
    "v0rByWSDH16ThJKpnQYHqVXHgoOpddtzhR6u/7ZXIB3JlcumF3Cxl6by6JMLNIcRy2ISaDgnzYnkPOYilsEI+lTZUXZw9NxejbmCNuNFI89nUCPz"
    "sxBws0dqXYoy06iKj4Imgjvz8IgFMXhOw9FsfDDYcwD6V0/DmA5ooLfznOK24gQrcjzyPcrrEe+gF585POP6c8CGCg7cj7xmlC516U4BKjwCtfHD"
    "O2DYh62weYTQOxaIxfJVLP+LNmhBOwKfP3z5hw8efXeKsPcri9d6WzKqNNLBMGH0cby4nTchS1PxFl53H7QPb//SEdyEHOyn6dVGzXBJkxhJ6Ha9"
    "s/KuOQtP+KaNUrbmXXHSeqyj4xbj0gNLhxy9klDJcFh50VeimfmTHCo5LlKbuuLOUGrFicuJai9Znamu5qdXzv0QtV2DgRbtMvWoO6tHr7n2YP5e"
    "28r5VwzpkTb7AqVg0WWuGcEm8SKujbkZbcirQYNeBrnUHo/Mm6v5wPWMl9+Y4Z32h6dDT++4DkFBis4WyDnxz6Hn8AJzQKxevWGfU04zoUo8HOd6"
    "v1b9nZIGGv72Wyish3HwTG9obih3LM1tnpXWFZ981jtK5Z9gmrAs/MxeLSmLnhTTcK/ZUpmId8UWUKiW/BOwsGJDqgIv2ZNR2maEs0naywJiYiO5"
    "iXYnaTunRtxyRm65ne+KQnpJeJfn1rrq0OSLAa1yiIYyvvruj/jI22zFwORxkDiS6nUKaG10zBy8k2h7+K7Zo5JDv85d3MmhmZkLauv8HXm6fC9u"
    "h745tczL24uqpE54N/1PDAl+xT1a8MPKknL1DKTTy2+98/jmidXb561+sdn1gkw4StLi7eUv3y0YgCCdMJoU8HX6b6czRmEyXcsBGczlmdWztvb3"
    "qtXIZjObWYwvsnfy3SkyoC3gU3mTwfpbuOD5WAtWeFeubWGOBvydD/GkzBFEz56i2LNdl6Rn8SLumJjy8MdtM87C+RJuL/XB+Sp8h7uIfXxcuW0l"
    "7l5ClLUoSgc7VtrzGNuS50kq1RnddluSKnfyNkZhKa6TUN84mp4GXAq4XYDTM2P4+cHRnxfP/7x43QxxgjbS1LqXEcUFsBSiJIDrFmd+Xvzq58VP"
    "fl6c//nBiZ8Xj/+8eAv/mfn5gfnT2z8vnsUHfY1/Nb+59/PijZ8X7+KVZ+B/Hxz+efHCz4v38d/mxus/Lz4wF0N7UUSIQbcTfNNZfI152WW89Bt8"
    "3AL8/OCk+T2zJTBaxhIUIMkQ0jdMJ/pyHMZxfJL5+Ro+nn64gYM8g4O8iJxQTJQM3II4EvrUObz5vDzuuvrO6/yFMIvX8DeX8AvP6MHzgBkFZAlv"
    "kF8b3khQQx/u454IP5zBd9O8mNGcQIYz/MtF+PWD0/jBdrqjEzj/8+IiDsx9CBfJdDNgX1REuQ5+VG9mRcN5cARW/cHJIRrIVXi/GQisshGJ4zi0"
    "c/ieORxOfqrOgQDA0HjOLJcAzv1lFI+TwfIhg5yZpMyXSTc1+KG3aEFRjumAwKKsRiWpVCGzENx9EYeGa0yTBRJ9Ef6Br/kEFhuGf0M2yzX80Bkc"
    "2pf4tkX8iBm8+APzV9V4zvVdj7xo8Qo+2QwDoOC7qs1WvSotoHGQD2bxyZ94c2znRtYA7u3urddGqV85vssKhHnLe/QKnBvzw4fy4R+Y8SOBGvGD"
    "V+1m/0Qk/bjcaUU+LuAvWWr0kmfgh8CMzeHAzKLdB7hYrTqBtPFc+++tDSyA+YxvRdXY6ZiR6b6Gg4EKxW3QRdZ/NT8GLIZYmAmfjVfCe06h2Jpx"
    "zuLbjuNLrrHSgguu4gSe9dbXPMW1DHyhmo22a3s93Hvx7phF8b6F73iAQ7GTfAsX6T5exjtVnk1fGLlgj/A8OM5Q/AIUBKuyee+T+jb3H4+fTbFN"
    "cUR2xDyugHnECRwXUlrKwtlPuEaqOmapxTaCvc9qhes0E/mIEUrBKfxr+BzFuVmpZaC+ZKG1QIkIw8+XUU7yS0FPfgdPtq/hM42Am+nvInnL6J+6"
    "tawWFdbi1bVKhQX3S9RWvHh+zEKpcLtnztM5ld9XohJBxTn0/wDHEC27RzuYxFLlGd0YA+ZcPYrT/hV+zG0zOYnTg6WrQsxs1Qzqrtc368DhQrbF"
    "Bu90gcn6Ollfam0cxrHewgk/jeuDL+PJh9FtwOi9q/TJ133JRx/HN8G8ulItJYu+5UBfCqs6x19UVFOiPogWz8zIon8RFf5QHRSuCdUfTppNjIDw"
    "Yu0ko4Nfvg2qkRXGNVyB6/qj8PUP8BbRaWYF4bT6wBuAsj2GoP2GBZMUjyJ3nDs75RN5eZmEgdlwGM+/+7Tw7p1xtjldX27ME8uwmKznAo9pmvkj"
    "8t12Am7JlNBgAnOw2C6x44N7z+FzLhjp+CDy4viQ7XBjfIeKLfIZv6BsvPjLa1ZKZOi+vWgfnFM2vNlAAvzPVaTtAYm34wrupWK02syNm3faNfwr"
    "DXZOPd0bQdhrAWoMNkH9f77/Q6ngrnmURlMFqsu+GpfxQj+mMUwnsMUY6aGm5VAN0m3tb6cVbAlXpd9Yrg2SiCH/Mq2c9OUD66SbpK7jZ0282b5O"
    "Pfwaqpe4DEprys3+K7qNgw0oBNSvAHbkzVACZFsKyEA09YITOZicj1HwrNDkdoCb6/NyDF7cnARLoGU2L9F2FEqPrk1xEc9bLcauBE3gkIt0tCkN"
    "Vr0qOGDNqDdHDw7mz7zyUSt7gKy2ebqAlai9z34S+XtncHdfwz+RqTHjf9td/Ozj6ljXT7Nm8GE8NT5RZ83xclsHrHpIvW/bumVk284dyYtbtr08"
    "/EJfVkdu07NXyDWNQC6XICia/WmsodKl/9TjebD45Los6lK7z/bIz5u9R2GUMKwZJR6LYBvCNJ9QRyvOKLu7cyK5c+JDfE2OmjCbYU0vdnll5p9s"
    "tNkio90zsfHn+ziAC7hF6IuOKE+F9PSsF4LxHSem16il9ULj1Ul/1Bgmn8EFRGgbqI5ZTIVmaxVjQl7icoMfS48+7kuhsgRZcaPkwbfOOD8WXbJ/"
    "SkmnvO3EFJaORB8cnR3xGkm3cjxrs752KDkmrpBGeAHDClhL5jug2kCLxwl2tmv7a9iV2TIzUHeLwJW9IVrylsQjMJZDCwO/P4+7lCJsR1GuSWRO"
    "ymzDQEd+yZdgzAxVv7/WTjujlOQFwfz6jxzfoAjGCaaTVwGwZ7Yw+ZGqrjJqlkOciBG6+FraYZ+T9/qi0eH4W1afMIP4PXB+f0NC9UK37dxfeu51"
    "mUaWYnTwwHCR7b2AI15EZXQD87TdRkdedA8nmDeZMOcX+OSsnPARroQBR/CtstMvBM7LK17FwxrnOnw2RleE3oI+SYzLKxCm8PRr4HdhVzFRfDl1"
    "xnCYLAijuN5+0VnxU2NKn+FkSRiR4wT6Ec7bf5GYKYKXjkzyOEOjJcwOe2yAKgcfU9g9RHhrmtkABkXsvibB5o9bkAP+uhYsVEn97W99vhYdmiQx"
    "xGfbZxynSPNz/OWGiqCTcNIvYUO9XN3Xga4fss8eiL6/i+rolj3SRmodWialZnnKkm0vyJcv4I3zuPxnaPqG30zHa7lAc3wBdrb3p43aIbfFxY0G"
    "sZ6h4OKudrPSHUWbRG2B+6iEZ/GtEOMZDqgpSoODkfAtdU9ZW1LmvIqI9XVfbiu8lDYqIMHQW7SdjnYiiRFeyqOyQjfkWXmj077vrL9cv2+m2GZU"
    "/Y+RS+4eKmF4jhQoGqhyc4m3pVzklPFWEmX5Qw95HOYaJqVJLksQ/IrslzOKhJthdlAly9Q3ypjuNxoM35++UaD4QUUJiZnaapfF2Lnglj2q30CO"
    "slAS+PkXOHBbrdRSXmy9uTT6DOebskrxzbNH+q7mItFhnHjXL26e7lS2KZLN81z2a1AGUhecoLugGrAiKvi6TANGI3kQR0Xxog/TabZa+Rv8hwKM"
    "u93utmSoVvnNytY6ITGbBXzFlxSZNod5A50IP1WXCxCqXbeHZsQ1bgg+13Z1ebHWqGVjbrMUbzWBhutOSnHnkSJS8HNEbBL7IEkIVhxlm6X3+Y9v"
    "E0bVwY9ux0U1p7vfF7yvo6ddwbMH1qlfSiVX7lchgNdGygNbwjzVPHTPK9v3kJqQ/6FcMTGXuZcTcZVkt9WT9DVR4wpuENYJcy3wBidTMLppmysP"
    "lQt2o8FLEjk95/hJlkOPGtaY49c9JmJm6cvoASkpJeiWwVF54i0TFps2KOYsGBrrLWWUBoF5coaVBxkbjHLUr+AvZ8QK+8r2kYABG9Vmjjn4SSr3"
    "oP9EY79rX1F+lddl0NKgEV+9NEFOiV5l73RPJZpfVK3m84sHj7ZfCi8g5lahVM7SicR1YtaR6b3VySamimoZWwq/znQPcOkSRJEVl7dms5ODKzlZ"
    "IoEtCEKfgoucAcKIED84nTcxI0gGtbYlpg0HYZL1/CkQebXhSaRs10kjTsWt0ev0ArEKJBDmm0pSfJ4EJb+aavSWErpqYB1QvsGH4F5tokEPv7Lj"
    "oF0VpseDTAz+71m0cK7xtgXNYRTCQNCNg2iMnNPOl/YKqeeTiFE1HEkt+sclv86NCe1UbGUiQRWb9QyHGI8NXowKcTSY8iwBZK2UFc0SpyscYiSu"
    "n61dbW8UDTiP24ykJGIyvsK8Fw5rAeyf1XHshwORbJJ/R+gUJfIrsP7XFELw9PfmRLBh34rWXvAC0HmB7Wfu2bK38J2LEsCS/7Vb8WkQGmWpYTZa"
    "nC+jJ7z6JpwbsvqxGddTXYCDgcHZDPgZHRzoZ4ibk1IERv7A6TlRLpvlqHqIexDVhNfPIAC5rUFPPIUXpTRwELW3GCp9ey5w7y8stKirToB11mGe"
    "b+T0qqTUtMTbNoTG0WtZml7kJbS4Iztmu2HK5fGi2vTH4ytWEBKGaqfxWiYWpnIn84KgT1k3mWL0jiq3Wr9XJ6h7+No2FOUNKaqsi8cprnPSMeYk"
    "oKZanYJoVdz79bMoIhwq1jr8Zq2DXcdzMSYXnNpqrCl0YzNseiqOi/hEx5VDRN8yiw+4hw+zyiweBtqmWlL5Ji6dABdxwl2OgVs0EfFT4U7IIS2H"
    "3zRijqmJfBTFpaIYzjsjPQKkE1mWdG3MMKuBzxbvLdYZXCNKjs24GHRjbbFGLwf6YEbc4z41Q+CMiIg631b53kp2RvhMBfUB6rCWRXq++I0qhPZ3"
    "MLZ6RaiQo+q0iK52PklplYm+xuJAIvsg/BZse9auptTIxHZttt1MVIepdrexps+xoRCKP1gU4yy6ENHk6IxK88zJb2wwKfj2YtVaZseEEIVYo7UB"
    "1WFtwMHM4OjY54cKCm1ST2sNoFfukqXaNoZTcqDIwg8NLG1gx4MUBS3anKzqP8dlFluU6MvQ0/hEzfYNpUcomjSnNpE9cX5JuY21q5EWRvyXVrNe"
    "G51E1Z0m/1TrvNTdm2wh9kOQ3V+iQU44FbmXxw6EQPTYZwlGuNbWOzka54HE49D3KKNjEilXB/ITeIvsZfQQ+IhQRoQXkRQihs9Cnl7ylJgvE9gy"
    "fXgXPQS8h6nhMSsDqCrGLq4CTpt5VROPDF0XIeQQV09x9HqJdPqa8iCW3cah7IDzJ6D+wrvzhlvcLvKaY3PMbVp3qXPR7nykyr9JbAkXllLQT+RJ"
    "pp7ZjhoZSy8gsGnRdYSMBMZzv1EdkCPn29LJG2OFGxqHKW/Oa/nNScH8nRGpu+7GIGoFpDA3GmTYrmrzr4hYOwRAumvzFmIvTKQDSVXa6FkBRViW"
    "WKgCrmC7Wk8nkTieLurvoM7hIVwMRR5oFQqaJ2nDokfFeplotg/uqzcnkin5aTqXouppVeRL4ewR3dNqOY+nQa4kZy0Gih67MfBf3fbC8I6tw0PG"
    "22rUxrvj0FsJwmNcgpRM8Q/woe5i9V0zckBdwE+bFXv6ghjT90qHZ7b9u1LGcleCjmdd8iA/DsvYW60Is/ea3JqnExfM8UOZC9VFmvNxLyBgQf6w"
    "uCxtTyb7jbi2gL8byL2bjarkOjZOgB1M9PzmgMH+T6NGvPYaH7eaQoGKeUijbqznMfjUibFmvbqR79UWs9l2ED/C/WfbQGKhXpJ1bSPUwZKsrh+5"
    "Y8xbIsGk84kfeLgB08n7+rxLa8K0XbKVZ0pY9fydUFAAV2OZQ6sg1A5+OCPn5pwKNuSNn/MKsuqlhoJcwrysNY3mnFScnVHli4cxDHIFr/kyyFD0"
    "W9JTPCCvzkjnNshKcPkb3i7xkFz+uKUjoggreUaFf27IS+biwjuQk1ypFGLZ+3WG3YRsyq+THnRdJlxDZuj3IS3XB5KMWhqwYGMzzEa1Coz3hG91"
    "rSxSaMg+Wu9SaWZd2srRUdnsAlwF/oqENym1aXxque4lzlryyzOH+UWmiJ3dDjEJdzgYfzsUSH6iFvKCUqj24+cUGuAbQdOczA2lGBwcETWLk9Ve"
    "lZXtBa6ztGBogTUVI3z9FYJRnfGK+2wpl+AH8ocRN/uDg2C8lmVYIDEFCYssOI+82p1vFKbjg58X/4IhyMjBRGmgWdo47sED67bEwxUxOEp5TOEp"
    "Iwi7idsZHSYOIZZGDe2qnhDb4pKF7W3ftmPb9le2Jy/u3J3IhCXbh0dKHxg7xfuOTRa9EaZ7y8jI8J6R4ReSrTtffnl4K9YG7H5lhyAjn/KlsdTF"
    "WbdzY5YKrf0vv3Ty8fC9r+xKRnYmu4e37tz9QuIci50vStrOwc9cQPtSz6EXzJQIfnFiJ9HOTZBBhJjyjpHhf9q9beSPyc4dL/8RJii6kjt2joj8"
    "FCVtSqPRRQegzRuHSLZ+tnL/0rnDODWJ2dwtKrVyFNqYuyE3barZwk03HZFLLk47q+K6l4aSErPevUFAtzMCiLLa1YsCubf7EDbuNK8KHNZQKxE8"
    "C3pClVRKKFek8HGIDCGciMUE9+lpq/2ax2gEUxPFeoSeeWC9WR/dWMYFoWdbLjhWbVdLC1XKk3a/jOJQE0IW34lC36zbgoonQeTYDa1ABIhIgiJT"
    "25GtCtYWVk4RoeHTOnI6zur2Lw26UP1ElI4aaUw4zilT/VL+UPOMnXC1pLYLfn+XQLnsxYehMKAlHuoVkcnFK5DMuCSaFVU7Q30HXXqMtc+g9S87"
    "8t5x6yC+5I/FEaHgUKHDHngV5LPLn3KozMCVj5j3hYyYvSKRPeKte7ot0GnglNhYOJIXpO2OdL7mDVmg3Ob5WIM/0c+LZNQrD9UFlo+IEtbfuMDU"
    "Kqwc7aLlHdDIPsUewJ2xmlEQMOhJiZ95Haqp4bGoCKW30afrYAYP1Ci5XR/Jfr/u6W5XQR/E1uxRUgJY8FxUpUC0x5NT9IsnGKOsbbxoCayq8NLL"
    "u8X4qmBWY7rSZgQU6goRsoPJa2PNZKxZr/CkcaKW+p3yLI12s06zUksbVHG6EdIb7aZAzgbM71odJ/QqtxDNe+ppzRfYBsJBVabFe1k+OFFRME2w"
    "Ek0M64k/IfkXqSJmi6AEQXFUjkIimLhWXCZrh3QGfwBBCHZHZGvmdE6f6ZVZdVLc1SV1GZ+luJQObkl43dSKA+4FwSpEMqBQa5yMjBn5gLDfXmyB"
    "i9G82r4gI9rcy9JW6yR7q/ua7aoXSx+wIOG0ge3dEU7TqNYH/dKTKPSnqGQ5OJzLNeOJAqDqvOC7LnCApPAIKYCeqfPh6WBYSQzYdVgVlHylUCH0"
    "GTbSYPEah+UhX+UGdFcOy35Cg/kkc97Ui8b9I6E5CRbNOB88HnrUTGoCY/btMG3Kn1ccTzTuC9iVSuVzKIKXBgfFGwRrs/R0pMty0B+JZ4VFPbmE"
    "jxOWsiMk8YvIPlGu5A1RJnlhs7PIPkJ5RrjPzt9l2eDI1ugvtSucO6hFF5jigKqCpc+Tlx8cSHyaXfmrZy4OmMUTVH+riWuVVjguOzhedfegEhmw"
    "1woBBvItJghvEGeIQQTK1FNMx3mrLyia50Ol+Cv6f0DwoRhtvGLJ17zqA82Z5jklGN7AmVjLe3mySgm43NsVm4iz6wvJU3h6nwU4Hk9wK+/PmjTG"
    "SHHyETG9+0iA51Dmbq6D8o/wsC7zEMITwNe25LWXjTv01K06zpuhT+NUbNzovdz+r4dhMhOeok1IB7UxERt5swBRPxPWwylzmWLvKALbaqUeo6mw"
    "DsXTHLS9fdDesxN1P5/W+3zq+cOlVHadbUC/FtMLl1A9pMfW9eLoPQlRex/j3undc+tLpZlnzgbH21Pt+vyx15+HbY89n20Dere7AcbpOWjD9igu"
    "HimDRukaPLMfPY4m37oBx47s9iLRZ7cfU50An8ha6Wh1MHlVgFbGQQT55i2hNzGkVN15GBxsFHQKNpRn9PcP1YoI1pqm0z/AyriohpK+a/KsDa4p"
    "l+aEuNbGOe5KpPdbGUtv3eAXc34rfqsVPR8qU5ho7Qk981VYsRmvz7ejkpGgHPPxQCZsrrlEMoI4YX9aUJQW8RuYn8gurKTAk4Uc085EtAXRRnZ1"
    "N13cKJuTaqUGESC4n5rVE6Cy2+gICn0uPGQDG82ryaWFsuIQsdRUgfYHAalZZFk2503CfgrCMFzBG2NWbY8LylLjU7C/9Mbm5E/dtE71o9VtL2zZ"
    "o1kdcZ6nIOlSG/1fzYRsVuasBhLSiJ82ZSHBfPuBA+teaYmsARy8aU/TzMhujs/hFj7xkuzNsxLvv65yTafws4Xh1T8P99BDLcmmeLf1SXFXg7tL"
    "aTIdRCNS1gKtchMOnQZusTfcGN6nDHMRp2Tfqecsg/dmmgelcE7CQEVAXyHVX27qMqB6NTNX6aLTr7jcCt6lQ+eqXJjPhwUvhViaPJQInNlImWUI"
    "iZbdutrFMvKQOlgAwfhLeD4cE/M8xQ3GLHt5WslCMXW6Ks5f3kpB1VIJYHBzMdjTC6FcFmJeL4BKphLXEdbTvdV6zEa65LRBr1li6JWxbonvuxcL"
    "fjkBZKzAmGt+0oQbKQhqJl+YE4BoerDLb7V+lR+bKFVQhWyMXECH5RFGgTeRRij8jS3kkfL7GLOBuQqvdtU+A3g7bCdjQdbTN6jyYdfWP3CtPAec"
    "obucmR96KdA94yErpCLltPQ0wPyLFIZtXm7n2iAcQC4aHHJD83BycJpvJGM151VAqDysIzA3B0BaEK8OecuT9buHd+3cPfLClpEtG4gRZeM/Pve8"
    "tbZB6bGmHcLsdeblaYyHPYCpfJjgsSYSL8ojSj1NHV+N6MehRKWRj7LRyLiT+COTvEQH3AW3deOA8DsptaDqIiHjAMjJ+AehdfmAjq4b/j4Pou6z"
    "a9gJW3+P7+1mwvjkIv74x0BIwPuyt+T4l+FbAIJgVinCwNwv8XJ+EDm2ZfWinBSX1hpsWOsHAPj8f3X0G+xa6cFlWRc4nOi/0wPGdU3rXUzeWmYX"
    "DmoXvcjj1dccLfzMxPdCr9FB5tfCQKVVMyNVt3NPUhtP91f7qoqTG/1mKvclXXNN8r0WYB6tF+DN11+lGxfPBOoeynYsE0xz37469L+Fz6HAgKQJ"
    "dXhvM/+Ka1xf3U41I74wCbwoytkSjCFRdgktylUUACy7sg1niFimuAZIz6VVYzZwE9Vnhephc9KvuIOSOyo5XcEbmimJHfEO4vRLLsYUI4SnLX4c"
    "n/rrTO0XgafX2krhDdgLFaM8EPmav/zLcLINKL5rnUkcAAxxvFnp1qvOKaaVXos0FHx28lRUQ73kJS4HTxMb1nMcqzDuX7nF4e05jTlQSlXkeW/e"
    "C/x1809i7hYEkAOY+DKOmUiCWeMjvnkWbmIOYMS3TFDmpb37p3yd4wdyKQ9XbOfkMGjlQBTRvVs5KEku6tsgj0KfJm99h9KTt8ZVPHcI6a3W/2pq"
    "X62dQW72g19NgVuO7TP6u07x9SYTaZs7PYtxRfRX36oOGjOKQmJOsauUBUqZdyPfFET1Z/L8zLAz01o7gTAhg6vABLK6DPNnse4kxvkG8/I5Y4e/"
    "uDV5/ne/+W3C493qrtqwGcpZzYiTtGvUarvWqVUZE9WuGoenEbnn1eeLiR+D8hiNKPjSb0mg2TPW2hFFhUX7+kSXmA95lqiP4AkJ7eZrL/nG6DQk"
    "Pm71lhyFtv6H4CnYtWpPbevGYSyRTy0z8VElgeflhwuW+Smhm9zdusFRce8ydRsXGUr5VrK+pevE6MxNs9ooV4htEN9Ul/T5dXjr11SjVVxwqIP6"
    "HPKHXfv7djU9aAw9M7gpqGFN/uet95Opsdr+MWP8TmFzHfO7w8Y2pTTftNeQ5lnudkF14oB0ZJA6yA247UYHc1DGBLEEKEEDqmT9uNmjkLEagFqK"
    "LRu37XhxA2mr//iWDZStWyrDexSLSGhwEAqx5pOtlhCleTHJC4okOi4kRV5l+dDjPH70KWs8av0M1prPOylPc8Zt1Etzh+COJna7dLjfaP+KfDTB"
    "9a7c0ey46kbOMk+lQpiZp8cj/Xi9R8sRySnDk/gl3cbedvNgtRGMME79JP0DkMlEg5hrwDX8BmQ3G3Vul1I8ELa6vhYl2A9YuaBIpaD+B8PSrIZA"
    "C9Ya3Ri/1VkV3L7gHy32xfm+rtH5mpWSWa7qAag61F5zKRCmb1BVmH8ZM4LDgb9iIpTpDRbGe0MBJR/IUijEJGc47otDi+l19eRIREm/ZWBdNW3X"
    "a6A3Wu3mG1XK0Q0FzM15APQV6RT0gCN/4BNojCPROM/5eLxFKoYU196+WhJbCibucl1Zz9GUvk/VvEXh23ozF4Cy1EvV6JF4qdOuAgmTsbmqEwB5"
    "46J9RHmw7wZRy6S594DxJzMBx/fBTyh8eixTJzWhqVJPrv0Lab1F7aMHp2nZbSGF463/Pvvff/nvC/99AZpbz85h1/sTMaRsifIsgFsGrQ6rEyx9"
    "HSqhMlOc1veDNTg2TmeWS3vaxny+fXtJFe3YCv8Qwpl7bq+2WGEW2i29B5cpCOGTW2QjynIp3UwVEgIMmjKH3lizAhYBe+/r5Q2WGWmDfDHh0Y4K"
    "Hs3BeyJP0bxK4blIjfZg9gt6CLaAkLLZjdv31TdbWEW8fop/mjYHNe1nxsNYm4L0Sm+247xIBhMfNBa0SVVtLq/JktfAaN3TWwrS9a7yPrQPNaSr"
    "3pVz752oAY1EmU4taAIpy0ATNER6SDip4Ee3d56m+6NbsMiUROEAQ0nBUuaNG4VqKd+I5AbhtBVMA+a2jOnSqdX1WbFWebCYzxtBOstufDyZ4LhP"
    "Ks0qx9/SdnuyyA+WhsLn2SLjWuzyz83RX635QyJ1KVOYIjSaAP+7PttgnBI6XqeVkEB01GhGOc74tMM/6cvMvXDwTSf2DMTgCLwAtA+9aSA4w+Vt"
    "6vkEJPbl1HunOlnZsrRvHOIxWHp9+qB2h72sagNUIVpCFKIhhwxjNAPJXvDWzJ/ov87heqaHyEiGACPYRbyKc39FowvLlZjIm5VFamO69dRMAXoJ"
    "8sQ+vIWi0z4Phsm1NPAkkv2WfPPLMsarvuxoZicn6JNl/wv6kvn0viF0aYhT49IOp7YWtto+OJ49sukRTs7RYYbc741qVkA1S7k8ccOjvLPRkiLh"
    "UvU+O8c6uTa+WL95ha7UtWEc6GIddq23LD3S9cNsuqqxVSZxFvroaR95kbZHmXM7yXcugg9eFK/QcTz+M1tPT7nKMRjJDlvhjoSyxCEMema8CQhu"
    "s6BGeVURmUe2UK2DV9IyRx33vFF8RAfeFTrMAwlSRONikoPHBt0SpLCMMWwxG6hvOvwc53jAJ2slwNHKFsCnytk1Q95YxxNdk9yJ4wwoqbH3YywX"
    "YoWeYZi6gFfWK7GQaknHNAXtdtulUH2/fkJjcvvk4MyvkTVh7cdYdbe26jtqhcWmdirxfw+jVVLpDY3YmhOBWrNzxIWmcHhZdO59aL3o9QPoT0+V"
    "+Y8xiFh/hY5smDGazYbJcOmr6ajtjCOyreg6sua+zkTarurGg6VQt7V183W83zck5BCgeyLcYPki3FOcgWX08wwn1MOzKz/d5T097SxI22DsixVq"
    "2KMC4Dsnon2hlDUgxoEQAwe9NlazxIKkd6RPk/DAIaxcWukOlpHTuFmMUqTFaNcCHV2mQSOnyCj33ZTxDzixA/6b6OfkGgMXGWCFEjaQ9M2qUyZp"
    "vrkVJ6UraVEcmY5tsY7luXhdv53H+yCZiJBLpL8Ep0TMTS2src4z+Baso8d/82yVuU9RNPusNbN5Khm93IyFCht3RVa0V01jCWVGjNTi/2KlYrLe"
    "G9iGxI9t6/uocOjzXBKyN5FGsl5/4oY+y0MHVFW1FB9KVW6++PCZy0SVZfoM1DdPXb+IKc83au1mA9k+1wDQnhdg+BU5L8+I4XvLwRlEjeBJw2tO"
    "vlzacPReVTeEIr6MIi2h60JK3DfbYatszE9NHBjjWfolegystROAwi8knXaX29nrMzloKnpOFb1fKAqD5ZApAiaZBHyeeiXFpbB2iGDxPoUKjohM"
    "3MKA26yCmkShGz7TmXcaaFHwO6eCt3Rd/GdVpcRn40zxeMqbU0SmEqWB+cKsa6QnDCfGj2AqgrHiwvvCIco39Jq7QD4cXjLXqiyH0CsXjCJxmEjJ"
    "JJMar4mxagOcfRQi8fSfWhCKFEK+rVBZ6ViZUUFIPs12HjeuoOpr655dcG5s3f2y+dys1WxkxtWHsiTNO+QZbh4E4pbiG0MoJD7QqyOFR/c6BEqk"
    "pwfWbTe650jmXHAEaD4pDuGXqcTXwJBMbewOQOVIwJWhWFTa6UTDBQc871c0dFkrPDuQEp/ujFTKXPNYb2LWtWsUwADi6htVWzjOY7chPBupozk8"
    "00e1ZSwoGg/08cdD8LAK2hv+DUVq7U59MqFfyaM/kYRvvIE20y9He8Lxn1Uvv7U1gIxX9O+L9DSfF0gmd52G7hCS2ElbrbpPCiLs12jNUs7JzTtJ"
    "j2LBEwPSOobm1xkgI81CIk+/fRPcCtT8yQQkwY1Yiudo7p6AB9oC5kota9XTySoC1dGWZqmMrlYu/uhReWs5tf5P1DxeS9AG/nRRAhUlyCticrHx"
    "ETfHsWHBxB91Tdf48/RYZwU/FPdnfV3l6sGdWa/p6KL9Qm9hXPOoNNNY8OI8biyWIN25J+Y1b2G8xQVZCAeS0eqiwe7kZbTZrVckUDDAPOVMk29H"
    "3oCwfFKpQnFqm8SBe931jt3ozEOUDmte4s/HfY1e3Gq936Z6+aR3vn5We1oxLueYk1cWwgiWO8DH2YDrOaWPOWcqmzxnREKeLk061dGxhvktsDJm"
    "3XoH+t26Tb0Xk8LV+r4E9Pbeeg36laqSfjMmZgDsstFpY+Y9rb3ofg62xg1JE1yBWC3nlL6SK8/j91Pl8NHNif1q1XUgr2lnFGR6wWkJLqoNmPzO"
    "q1rtP3txuad1Y7yuYYqRJgDAQtI00jEsTzWjUlT9td6NoW2Z+i3I9q3t0dEmo9o0ofyjgHPFYKu1kboqcvT3slFCGsMefZ36MAxCxIGVI1i3FnzC"
    "tHyKWzhJA3LqNPchcqNUE19SX5bnDcolF/NFmrGxy1Q/Pa1fUS7q/xOSv6Kxr6FJXf/jL+yK+6yN6BxQjVhwJS6zT1Mn5ZqFK3ibZzaUMKFccQVL"
    "fcWh+tYLltdJOKPEvRRBSdZv3CgXbShtShvt0ZZzF93JBZLgPz3o7Bdp6qfTXc9C+xRHPfZsFh/2hAwz0Jh9rtcaB20JQqVHm8geCWn4930WWE6h"
    "UdPvp6RLDCQg1+MSy6OSsVxW1TLFQTciAEVhzpIASKVf9wxJ1z4oZPVIAuGxBg2UreIXAdbNC5zKRz2DNClEtvepeXsgb13G5AuScNN+Tm4gmeo2"
    "JP823Ss7x08ozLf1kQYOXriG3GRZ9i3CeFO02W2SMuuOj6ftyV9it5+XnM6iQMoizVPh3c5m3rg3zZjxvc9Gj32nDXUB0n0fEVNgRK9B97scxBSb"
    "Xh4lovse9a2ZT8UC0dRM2wruSa6u2JIhFo5ZZ7qF3C7fo9k7ZAsizB5Biw+f9okU1/bJZJhibQvgySiwqKKOv8SXP72qjvfOfaogpvYCjP/drpKC"
    "R0PVBQzrlJRWh2xRw0j3LUdVV0NdHnqyPDzYsymBixFi5AmPV9He4FWQVbVZQhHyLRSTSj2OAdmoEt9xVr9OW8WRLk8HUdusQ0TRsIxdrMAADCD9"
    "v0D88NVqu1Ib7bhSbk6Xn+GAiXElpgFRl1agXnJqXT3tNkbHBFB0NgA3csuUSB+8xO/hdxGffUMiNJAeSF4d3r3txT8Ojo5XghQtd2rih0sJ0aIN"
    "1F2UFNOcHGMXcz6SDrXkWl8Zn2h0555NL9ca3TeDymbbrXrGRsGMFMlYszGAGwJEf1xIS/xGO8kuSiD+ZvC55/4+1718tD3Z6jT3t9PW2GQAmBSW"
    "TQJXwu+v9WK0uIJXXsE29dyOoqRF032HQ3QrZaf8jJwYVK8xK/b7GS+Ohmgjimu/rizaUsHsQRnaz8EF6rjdVexxjnEu2TOyZffI6y8N7x4e7LzZ"
    "SXq1pcoxbL00sv3lfjlciqXdDFKZAczU/aE7IgolGUobbyj4q5XfazITX0W7X9mBbhhy/X6hcRXg8YeSsuE7UmUtALb47ELh8F0sGN4pHOnlHnNB"
    "C5e83nogHS8ZafiVTC9qgvX2u44KLkJH6Yr6GM8pAFWQrwzRUziPe9PK6/JdekJuiSM7K+eT5didF66lBRjn736bqO6qrgOojacX4d4s5LgXJQRM"
    "IbkWdFod1cVVMP5DNQtZU8T9xao0pIDXWLB8jBo+6ar0FjljeRZ8WYpuMojypG8UUGznkp09nFU7ali1boNO/4InlyuEnI/C0xCr0s9p2SJaM8to"
    "GRzt4fHpEVb5ZmKM7MTZT0fFd6RU+5wQstxSgNq8GDmNCgq852rklGJABp239WzR2Vc500/vajeOUUB51+vuFJkRwb0vlQZ2enosZJQ9YN7mRIuK"
    "/5vdTqtr44c3JKicN/xcYoKhQBspX7Lx7/jgsZ1zytR9rgvGheTfN43s5y5vGzXPdLZJaxB9Sl4WS0qTHxeUgSob2mi2140xJ73h4wd3BFZaWKPQ"
    "SruZ5eg5k6COTgQBYgXP0T9U36x1JKlPyMJ5WxGFFLXjtU72etlVyT8M9RSEnnU1unGqErDnuSK2vIGwDvHo6onChiltalUcDTv3asHrq9X+FJmz"
    "NwUTUVatW0y/azf9c72nPEJoBcvdbjfbOaRCMIAiKi5rkPfYwko50dHFa2tbuNns+1pCRl7hyhoiqGnlDdBolZ58YLEKKTLSrw0lzwJSTbzmO8qw"
    "6IlsK4q7nFOVfWdU13Qbp71fht/SbOpELGf2xFi13kp029/yFrKlD3U4cpv09SHBFvYX6QCPWPI9e15OenU065VbpLqu6AiAGj3L6kknS3xwdSlf"
    "nGubdF7YbAvNYzCtOmmjktabDdLHC8qlUJxx7Jyq/Js1v5/J/ywfXnEztH5FLnGeUIEBysDdTaoYM/pJDsanjuuiQISVEu+C0ud7LAkueVxPG/u7"
    "6f7q67WGY7DWHkY0qB7Y1PYwJMv/cz+kFjJjQNBM0MnW/yjHvxT2PHzWxSswiV2F1zUXFH6AMvXguMObL57wWxfeFVDyWRWuuZZjYrIDCgwCghPO"
    "0b7B1GyQUWDv9nWjzGujFoXYT364ZzvPwD/tWR7Z/xxH4ETaW7ih6ES/FnOw2hJvMagByUf4okE4e0xrk/sSvsxSQdKC0i+PJ73IxhWvYEkQ1qNu"
    "0z1s7ObOdVks9Ft1XdWMODS2wYhtngCWqXISAkySlc5bGDa5L3DR6ypTEeyBniX8hfizIsrXqN0a7QvkpykfWDkpKF6mGsNnSC3rqj2VFg17ZJSU"
    "T9tVsoxkC6ItIRIMuo4ispKofD3tJI6UgOf8C2Wr5PZm6eRvfiabbCAq9yVmWmj36nKI42Kos/OgDCCdBMoVyb2t8P12gqNbK8/bGmn4srfdnMiI"
    "UtE5qcrDcT5INPascKhePHVe1OqFoUQ3jEnGOp1WNrRpU2uslo1VzGe1m5OD+2udse7ewVrTudCbyKzcZIFTh1Xcd0522SkVKtGht1zEzO05gYR5"
    "PYBzflAsaBQhhSimN2MX6izfwzsCPJ3Nvai+vPLh/K73obwJF9B6gMuIhdw/PWSlOdGoN9N+fJ9SUm7PjTseRf8mynQQBVs6N/miUdthTBEzr12Q"
    "2aIeSkozKKUzGLWnLQeiiD1L+mhz3NsBSu7b1Xo1zYDGLx5qtCEUX/S+imb0euXXtEW8/rVaw6x9tiFPARJJpsWeko0l6zEjN5BgSm4D0rqMNuHE"
    "xd8PJcqZiDU7YIX5oTopTsieFg0iLLBJQQotwpd5IudG5QMYJfGyK/ib9/n4Ubaadb9yEU+3cWZkA+vm23lmnRKxc0Z1MlJtj9cAMRfLSeSa8b2Z"
    "djrtZGMFUPzjg1BBUh38Uzdtp8DwVE1U3CoofppXTQa/8otyetlfvcLjkJWuvtmqI5XL1LrtOdafogKS4crz//iPz/0/STGRYw+6H22kH5VgkkXe"
    "hZDh4vfEz4F+Gr/3U9mtA/N5kQwe/OwtGs0OfbFWJ4Idpr+KfF4JwNlOoWNRKoOAlHBA9QVO35z4xnKZl+KLIBFskEl31keeU2RGl9HoM0+zeFoH"
    "weJeyXO5YVvaEQmx4yrqxbmiclF94lGCiNa5IhtwsxeZK7F2Ik2eogaQ20pnJZRl602Px0D3tNQMCDNz84fqJLYDE56l/z9647sF1e44EYRUrtDr"
    "MGrAXrwhiXTKdLKpqUR0P0Q654soRJ31e0IY6FVduGOH6EEKkSjPXJ/P9GEeUqf/1E64ycCE6IyObUgKagKjG0j3eosMqKzQmTG72uKZESp/zeV6"
    "QblPjvTMtYMDQgKfmN5WX1utQSnpQmpnd8TpaMYnKoM8i+zjJ/02ngX7o++IRIJ+lGU1LzpeY4C3suCOPgaKJiQXZxEBW5uep8DGW+IrRt4YVfTF"
    "HNt9KPqtDGfmLnKSDkj+zf7l39YFMtyTYamk/NBOdE8EeH9Fs8VA8aeChhcEdEqhokHZVyyapbP1/7ZOg+Jhcr0sTPnwgt3eBzjg39ZVjCeGFe7m"
    "vbXRavZv63QznSzPyNBnCKdfvdYPwhgrsVi1HFXZQK37+uCG8nR37IRSX9ZXtlySdU5u8/nJkvbVBQdzGFLwWJ0CAyX3CblIWl8fEpJNvaYIpvRO"
    "s7EXFQ5cz8wzGxJ/Mz6VLVBEqlx4ZnvH9UUxxW7HGomXYvZKDeJ8yXl8LvqT5tDh6X+v9MuLpk4ILOF0IQRnIxVynPT8xjKCw+1cNe9TNmm6ocBT"
    "iCq0S2ojvatCo3PKFbdNrC/hD9ZG49Ftjkaxo6FGK2S6R1FA+WKTNjpgXjSiInCTjd3isUAx5KA3mecPXez70Lwo47ExLALEnccpB+TY9lqjNl7L"
    "ggqJEnUc5YQoQGz35aOuJR3TR1SV4LWFAY7oqVfU/e+cag9sWRo/0CT4uTBkUItdVtadlNqN+sw+gx9wQYwMGxS0OrW8Djw/HSV2STRHqs8xa6bE"
    "qCm8D/bSkJuTgqqRp1qatehRpaejrziLE3YtohajYcZwLuPKt8/FPZtL1gZ24QWVUdGNmfyNwPFI+utcz24qQanevPT9tcus1XpRIDD6eWFJweYi"
    "WNQV6cxxLVykUsp5Xyz/D3Xv2hvVla0L/5Ul+kPDOeXKSfZFeu1PNJgOZ3Pb2EmrpSNFy64FrpNylVOrKo635aOQ7ISO0t1gsCEEYy5xbOMmiZs0"
    "iUmCkfoXmE98jfqXvHPc5hxzrrmqyoR9Xr1qdShXrTWvY445rs9wmwcqCRW7pwzYmU5Q9N7aqDdUGVJbd1ChorvbJhIPGEK77hdhOdzdIj1qdqIl"
    "ngCvK7ZYPVWeAwsLlQNTGVidIR3aLM7ze88Xn28+v/F8yyzeLLH++QMnMG8V8s+oMgA8eMP8b/358vPLifnn2+eXn3+WmFe3ni89XzG/QD7WGcxs"
    "zdIGrPrz6+bZreer8N/EPHQPP141j97iogOc1mbB+rFKExZYWEj044lpasv8sUp/rDxfe34DWrxrft7Egl8EhJhAzVHo+a55+At48LK8Kl1ywp2t"
    "qANlI3DElDbtZ9bhOLDi0vPPqOvLprlN6lxmh3Oj75ef33m+xN3eMS9efb7xfJmRs7o5lFhVtdFdJl+jlWN39OLi8/umL5j7/WFqevP5TfPN8vPb"
    "tum7z6/gxAm/HV6V8dzCwoVmArgDi7h+G/CL+R73lK53hG1r1pJaBlFBObWwYZr/DCZw3bxk/oEFv4mj2eRNY7lfIAuIKOCx27TBsrlnstZMA7HP"
    "paCE2TJYH7NxSCxmKe8/X4H1vIMd4EvdiUZ9El5qnaMBLZvur8NI1s0ji+ZPIdMx2u52JqR51fx4Xe/163XIeJ0rPrJkmrhrpkmNQSD3m/XM7L0h"
    "AobepoW7jtPGzV3HgcOjxzvZtJ0NEwUITzH/DQ7mhhDIqpnoDfOa6drTn9SiHc3yyXZ9woPTwCYuw2ADUlDP595zDnleF541L6/hCJA8V5EkNuPM"
    "0jR1Dw8eHtsNsxQrOPejGdYK5QW6YyjwGixQiexofrqPlIGtrOKHa6bhTabFwENgHt7E/+NiqXdV1dJaPYejYlf3Pi7oVoIfF2VRzL6bRelirYjJ"
    "d7r1vC5Dvow7j4xhFZ+/hkvgWy79Y400IycKzozDxKiwt8gi2LeDGcnZ20osJZiWKwmP/D6dguVeM6dSXVkOUKgHWw2ohkDc+JDlFhvInW4lBzV3"
    "htZvJ0goW883yQHtYHOK2Ex4ai4Ta1WESlxOTlQv4BQay108Jxsh7onDEMK1IWS0OUOjmIqvT8oSnZQNXpUtGM99PKn3kV/gHeOaU8x6OElrNWtx"
    "EYZoW/U48hKy1WUz3C/cG/EiVhqLNM1dqbvkIGNzYA04e2K2kki3QGmfwRmCEdxkNj5UbCc+Att7rBycqsI32IDUWBaHpD13qXm0fw3ZujdABwAb"
    "Vg53NXc13S/h5Qm8doUmD3u45BXZVU3qYrcHmy3EAngF0v8Za4i54iHaXdWy3l1zEOCc33Zvm+8V34RpAEy6WefhpN01MkcnT7oz59tpLatAN/SN"
    "xVg2bwNJbsHNjnSzZpYWL64t+msDF3rJbwfGRcua4B16WzdaOSDh8BpAlM/5iB2UG8JlPNB4B9CsoU+Yo5z+ETWwpSGvq27z7SagN+muoJrvCICR"
    "SNazjc/XcLN4nK8kuvcVYi7AFe+NJLzQmmqIZsx/LiMX24Lv8J73xk0Vf+qx+gT5MFcqnGwZ0rbgDTZAAPCCG63Jt6uyLqr/ZTWCe4YVruID5tth"
    "Iec7xHPvmIls4AV/C8a6ZIZ4j84ljnUJR2+4A5RixaCe40cOjx8/fSo5dvj4idGjRH+XhaNbymZ5jCGToJROglmJLHMi/IhGlTRzeTvDSrzqkPKl"
    "SwwQ/7gsJ2mLBgzDXWXxhTm2uQVBtMHR3wT5KuEB8nUHs1+qYmo14V0i+pjZb5J5zBDzydYMywlwRm+RYL/8/HN4eQnPM7ZzByWjTQaYrRuxObhk"
    "6aDdJylyBQl0i/abfBZM7Fihw2IBVe0VcgdvQORVW7gMeMFvmd0EyXEL5vDbdIYksHs4jlNxrCDTxl2W0kjWpNahnWUUZkDuRVAQEVaUqOYLvafb"
    "9fMYbuTAJWvg325YSZCVg8/Mi3f4PhYZi/4El8ngL6NGg8fWrgsfOlxJ/tJ8/j3Jfjf5SGnVxWOK/KvCvPEubFANOKWDRDESdo+Z00creRn3cLxF"
    "hw4I/Wi3bUXBVfMGAUIDUyfOAeL6EvoHu+j6x82AJV1SJapFyEe9Ax92yZx4Bu+zdqezPGnklsOg9C1wj6a1LfODiE9jjqiRgDnMB58EuXadF/ts"
    "VGr1rdU40KvIJ5RMmoskuoi6H/12jJAScf8Xn0Mlp/E5Ggdy1NB9FuFfvmMVTxS8injsKSapInnRapqdlRE68fpohMY0f/KkLlpjqrpWKsLzEQL+"
    "AJchHKIT2bkOlL2X5YGD+xn+Ml7vNHjoKILimGDoyfGjNPprwFcS3LAbSIGj76XTdVZmYTWv4zKcbp83Yup/pE6G3zSKB4n6Z9qtWncS+auMAKRP"
    "ugbhwMB6jQYYgNKI1ag35ZZAMb/U3vFrMHcoZST6lFZEXjd6AeyhebLTTidZzF5FomM2c9eeCFya37TSNlM4a6q0ybx1UAJTaPw6HkJBL6ZDu0Js"
    "hjIHHB3RttIjaJ+AReFcVvPVFdQbl1T1Rg5hMz9LMJu7FrX6OcYZ96jBr+JJPSZw3upK5AXTB4XHRaeHVlYU6axWT4lArrJ2fkRHEJl2N0SwXWTL"
    "BhEX6bxyMki5PbOvK+q0up+w3qgwKHv7kDBN2vAZyBbniwYofwm/Heu0ZmZkBUAG2cTKPEZeb3dnOvIDKFcbpKsaztbEG5haQhaCv43RCFzpXN73"
    "GyhNDdnqt8eM7m3U0Jo7g0wHEkptI4XpOCrhgA62fVDMSTUHzmwBNP/+fSJhOeajoxB3epyJjhT+IdtI/F1DhO5LySJUX+H1T7KiH5rpq89ImZqX"
    "m/ZN82NvnBwjApY/yPpHMMVuGAQnK5Y+2w4OQO4S0OOG3LDhScHqMo9BSFgyD6NbkGY024SGLA+U56gRCyBunjHbaRimbUHdNfpXei+lAwVlgVmT"
    "J9xhAU9sw4HPpSnvcqJNMiNjJgn6E3DaGyTluU5JUWOjKRS7hWGYI2j4GHySBFCouts87yr14nRJfqRPRpCQZ4zwaU+yAxym0o5sOplPCdluYkEf"
    "9WWRf0mtRMlwWW75BCzAJKXKsi9hO0gZ0BIVHJF6S3k6a3uDtXRa9UQ210JLTj1n5m7kc7QOy/NUwb0qV+1VujuWWEJX3aPVOKJe6zGGNuNFfY+Y"
    "y9Eo3tTfIZB5raKGNey0LYetViwNJUhqbMu5LBxL7MKqQNWv5psL5fwU5Ku7v+aqvoAyDN0izbZQdICvQByFV/kp+BWOgyHwSlC8ltAXfas6kIe1"
    "kIPSSi/61oqCbewGL5/zIJh2XGd43WJFYJHYrU2urO+loEtSofFvmp01SG2iOKFPvwJhZAuFM4sXGAFqw6BPySu43st8S7/BoD/OCA3A9dk01qEG"
    "BZn23ME5RrGXrdV6yXN9mImN0KG5SXZ6Nl4nfGEAD6A3tFykTX98LzgpRY8zew+4gixKbKCREaJpD6UcK+N4Tp6RwupdRdvBhrCnJaTqy8TMVgLR"
    "RDwsCFmMJOjVtFNaEhFeTMIh9wdr1vALaDC3fb9O21yQ2SzcKh2uhINAjrWUSnh6m0U2eW8plJ0MRME70u0SStnXaSNXycYV7I0TciCcfLqey0UG"
    "9/GQvbtw5XAOco9OOnlwSTSURImGVkPo2ahWHVAOTIyM2wR3xIwVdFdo4GysQAm/DvjnNascXU2Q5YkAatS/GgppgDHetsIHtXcHBQ20d2iJ/bgq"
    "Qo03j9X9CA2U8M/0Rjp2OPqe2TXU67XMTN6vdVyQG1KuSgqb50nXKkp5HSSjeN3xTlWMRGrXSLhDMxqezvu85zdInb1GZG0JDdb4FnIkaKDKQxEb"
    "MdBxPY8UbPQLqAm8fLWwCsrivkwadZHW76PFZ9WM4TZt5GZsGFizu52lVKUvN7uWuOpIWU2X9m13mz1GAouxTlbOVXQqf54ga1gnM5gyZ91BTnFH"
    "DGKrYi0gC1EBv7yiSmdXXKoNnNZzoXCpzHCKA1USfRcpEbSS+B6TZfejL5iWlMB2m6d/jm9ioeS12Ri0HC3idcWO6HXz5z3F0Ur3sqQKoRS65F9m"
    "Wo365ByeyDT5bb3zenciOUzolbCdL6NmIc0j7BElUDRqk7vC73u/dQ4LaPCVxKtd4oG9+zsvz3nbGYg4fE2XENIyboRWWfg2RpOsEMAvqRfhvRtu"
    "PoprbL3xLnxFOYpuWJ9HnuzBmIPfIFa4QAn2km6VePUXVLiAdSooxniNhGjkhuQvuUEOI6UAeNKpFZ1G0NdJAsCqNZarkAR9V4iI8uo/3r86z6rH"
    "gq5W7HRtLXv4j6MtcVk8L7y/Sh9nqV3BcmM8A2hr1sNDvjOoNuAXGwZg7mJpYa8rad4GR7BW53tgRhInWl/G326TGwzMT6Th2T7hgUiEt9neTN+P"
    "ZSjx5U4gdY3SnoV7Dln2bZSYALYmT6yVF/einTXSOSzCwOZkEFVuJPSG2R7h+Mva4OdeswcLr520aZ2IcivNttpvn2u0ZpN5+bQgdza5htmgeI/c"
    "VzbKiQJdFtnrpy8f3ZKRLt48fnT01JHRYSNINevT3WkorQe6BwfFJPP8Abp1D6M+S3oOCm83cP1g82+RDqGpATQZFVejmrQoullNgNFDUYgFocRN"
    "AG2qEONBkV+GRU6ALxEWHEOG0vZcct5s1gxAkQNOeauZiTliaBbufSrcYFgRFtObNMs+YQTJLIWgDdNIs2GkhSmY/OxUq5EN8btaQjDEBUoFUplN"
    "u8NAqSTv2tr0Vd9ymFgjN93I5Obm+IoN/HNdrvQrGIFkjw3Z/3AV7iF9kvILbiKQREBHR13lJnFUa8KsJkTYFJRF6slVIGs2BmyA3ecykkUP0eV+"
    "0CoZi1aAqNdQwV4ZUdxOccrbzj+2BC9dIwkxsn2Vwt5JwAqv/q9zLFllzVGd9G1XgcN6YHOonZJn73SBoRsNn2op8NZiIehmlgF8PbkSXZkPs3dG"
    "UG50KeSsITUyifW1umBJh18xVzSlWr+D7Gwl6bGxy74xy1tg8gwvk+K5KMFonrdwlZnmMjS7/vwL9uffFNXrKjKbpQQ3Ha6KrcT5SOnqQLGU9lKC"
    "BeivW1b815MkffY6OTeqUe7BxTnhzBvNLMf4hXmwEeQBA8HGIXjyKt0Cip0sBQwF+Md1M/NN11TlwOG43C5BZCCP+eK48vajMw0RQlEmYnUu0ODu"
    "4KAk6u/k8VPHT75xMjl2+mwis0hOjo5Tf6XDXxGz84q2QQcMskfzMPfD4+OjY+OjR5Mjp0+cGD2CLv6zb5yiYMFyLqx7NLIB2Ytsr7ioKjjAO/zO"
    "Pi/jgqG8cSYZP52cHT1y+uzRxIkap4+Jschfi6XiSgRT30rEPmltkk6ACQxRoESfGh/97dnj479PTp868XuYQHTVTp0el42xmnaCR8iQGU57H6QX"
    "6PGnjLCRGKqboaAcl7OPNhQSk+ZbM0hOCy5OYZEsw5d1ZA50uEhnzjWDGoZrwPf20J3CZEpMddkLOwiehzJENgSBaHrRexjNxmREth7VuKDZyyR8"
    "H1dnnWzMS7i1W/BR7fKilTvN/ViicNuYqqmM/L5+MBzdU7dhwb6Iq9v++Y7LNd0ZiG8RS7klNmUiRbcBBK7ZalwZ3A4YJ0NQCIqH9SN2feKWmNhX"
    "LLnd6kHuSKeeJVkmeF328obYaYS947cbEgaFJRyi+g2gDQ33k+YXndVtaQjgiUgIiOksw32l9D4DGVC5f4FhDajEq5Bx7BjKlIGwwbLoPbpG79Em"
    "sFy6Ss6nUhSJUp+Fr7mOdWfg/IHUYTV+jKdN2x2p080ULPHTbPEnI/TnFdIyWCu9g77TFbJNeYxsSS40rE5rBFdzAqCTOVFovArUVBpYzoDiCShk"
    "ddCIBmea5CAYzn0k+vtiJkSJ8qbvTrIc9iru4aZ8EdFU8cM9cWysU0BeFYeeZ3Blo0nPWhmUVwNdndXkd1OtxAjvNZ4V2yGpRCRPY7Kbd1q1etqk"
    "CLchsI60W+KNqZjvZjqOHpTlwrcNwn7eYFuVdbJdBnV/SeiyiiKxm/918+cNkL0XXTPXxIq+hluMvjbHKZDwN+V9fMV6QIkjr6HIucnXwt0K7TiP"
    "6oZ5/Go/OxyJdBxlxKwS18n548gfmtq1RkoQc3LEWAiBg8n4lFl80MMmsCQnqlf1c4HxsDXBW1nvGGXsXKudeSp8xTph0yYWL0cPQTNrVP3radkK"
    "FSv6AJb7ZVeQvBYVC4H9ZKP2YsTcXIXPt8nsY4MfUZG6LMeMrZcbaA9YUbaNFcpuKNqVKtZBTLFRX7I7tooA/sq+QZpOGpzfd8mtYxOFiILjvoIE"
    "J+wfWAomvGudxOXXfW9L4IBVb5W9t9CEjvEvo9S7aMfeIDlesA48E1UBepB/9S6millHcbjPtHDZ0hqrktXpzL2DhFaxz0oUMiaQJWhwFtmFjb/q"
    "vjHTtUPkq6dkiPxrMEQ6zWCyvyc2xvtIe5voDRnCkdpXeaR+rJ56ccUOHm9qFTTNI8fGJRgzbolUwpLlv4ajurWMXaE9LJUFj7O7IH2jGUykUnIN"
    "o43aCJe9xsAGiXuWEwaNLKOnwWvB/un5M8wKpHijECcyF0yzyPfQiSCN8QbFGiMOrm4TZWEOeU9/Uar/6F9Aiuo/C1w5dU/YWrX7YeW4YqoRNDds"
    "kfnjBXjnIATsCoqrfovcaj/U690ulynuPn4P+YwMCp+6MZTFQCfloYXjvXwgOqjJ0KeXyODfGiAmTeja2QVSY6kUTW1gSs5n0smsmrwpHhUjbgFN"
    "MQlqWgeTnuN/Aa8jRSQgYH3LvxSfDLK9YijzcO+wpw3O71ryzJxL2qZz3930OJJN8/5i4mzw1cRz/oQH0Hd7sERH8sUN9oR4XGN5qHwhWQsLjq1d"
    "Soq2NR/p1qthIVauxiwXoA2LNJup6yMh5YwkWa0OGgC8T6VAyQfYbXbYh7+F23RDNACwWd51muyiO6p8leGauWBM88Q1WWNrpBpJwnbuc1L4csIm"
    "jpuOHG5ZZUj6tLH91YFtHyPJO920QTFt2fGjh8d0Lhsu1DzYW+qTL8dMMiS9RpOVQA5YJdM/pZbTiMy6uUFUDrwxIxsKDvqWZbK5IQWOLKYU6Js6"
    "NOEK6ZWBN5smQJnM+LbN8xOhtMEx7doF7pL3VjGQahmTC6AiS8L6ZSCkriHTvE4aT6nceVpPI4emchdrTr0zz70uYvmiRKGTqm1frYEdv9ZFoVnl"
    "+xSauo+xHuhl8aI9ljwzmmhMhmpyG97tKSSMBOCioRrAo4OeVfz2dQ4qn7LZ4WmN00E2OYF6K5YiPpPCqU5t0U6cy7LMhoZPmcLgp6JQr0Y6gVev"
    "2Pu30O/OtloZL7tJzFVNidg5vXCTE36cHrqKWTI3MAeBg2zShFEP2DpvM7bIiLek4v8wukpkKF+I1vl9Wh5ySOLvdFuYYxB+YwNtOJbUi4A1v+JT"
    "Lgqngq8BZZhLr5G+S5ETZ478m1+eG6BRzZyoM0gQRjYoEeJeUv0Q9lCRT7ppL3YU+iDpVJKJqXVc1mX0B12VgPM7NicIs8LNkU/J5rQlWh5nhScH"
    "z46eOX12/Ojh8cOHKPB86F9efc1e4nCE+CgOo5Ez94wpRpCtoHUWFmGqhWlo0gTtuSznVqLZwLDNDuT7TgmzfH9WEp9vLLOTehMJNBwnmRhUCBtY"
    "HsChVxgQACEsia3ExhUteVTGNHLkN9hONyfx4jM8THfxe2wLHwPRyj5YyP6FEYG92KxVJP83aDOaAaxacJ1G0oH3NQhwr//yEbCQcsiumO4oz7uQ"
    "+EH/LlSMnJg2umgYtOHqZgAlbS8hmaJAa2492wZ+f4+keRWtAtFFrZxO4ukxqkk+UBiXvGjlvTtEi9aH7pHsIPFZHNgSMBmIm7HB761z5xoA2Q6j"
    "JUlaDGlaPxzhrzgM8c2TFP7hby77Qkp6TazHg68nNGRx4uEG8vHbFFpwP5qIa48HJmZzqOt9tgax2LLE18EmUtFl59mw3FvZnomsyFPzkhdrnr3J"
    "C9Yhj63+Olc0Kf7+elsd7Yp9UOXwQ0Kt+eXfR5PjkNhd78zhAGCI061at5E5oZZ24v/iblnDYtleuaXgOzt6xnQ0APe1NCScDZJmKonNJ14uoCDo"
    "ZpzpesgsGEs1V+k506SZnxa5yV8n2f6OqIbMmjHZfNmLaNyqBdgNlI8cYDe4pz3gBnkWBZ2iiMB8rygpKDV5GDNJDv5q/ly9nYNt8uqv5kFuJeSK"
    "MgWzx1sqnzaZTdsMrA4R1bgsKDmDuHkFjJwrBQ2Ag8WLwBtl6DkKXEPHwY8zIAcNBPKhcjSUxVA9jEQLd+urRog4diR57V//6Z8THsMR99ShEQgZ"
    "NKNI0q45me16p56x16WdGYmqGXnnzdcKGDZWzblJjOcyubbjACG4z4ONTSIvBffJxr7cCP0xpDREB1s5cHisfmRoFCNoU8n/XcVwK/rFPaIBa3TM"
    "tXuOw8kkTCk5OKPjoYgVpnl9kiOhDpHUug5D9/PkDpaFIBUCyhbR1nSXJg20+BujU7xtrjzT3zyEAib/+PhKMj9VPz9lruF5xG5ZwLCReTLhLfjo"
    "KUuUHYqCnj4L+27LGSMoN4/8rWQc4G8qB0abHTRkGbZv4/YDeKDk4LQhajB7VSD64/DQ8VPHDtFp/Pv3fCkcOVwbHVPx9iGTJ8dg3c9FDfJ7rpPZ"
    "ogyAqPcw/HDrpSEakFiwhSvq7B2y3zsTOBmTNiQw9VQLYdmc91gDjihdeoW3/laVMRZs3BsbaOdTThlU8BZsqFnEVIcheoLe7jYn2q23s6Z7A+OF"
    "qgo0ASPxtRO7DunF74L5sNkQNBHGVGD/GZnKNjndmfRVWhH0a1ZRhecjA+ew3uxyRs0mxruvyYHGs4Lpat4wObQcjsk9MgL9DsI7OXYHrTl4HMx/"
    "DAtnpfFXHG4PCY4ad4TDd1aH1Ct6xSkz0b1bOZCl7UYdKHWm3Xo3I0vasBdjY01eq7gyV2kHbJzHfYmmtm+pRsUupdz0zlSV76sf5XH3iS8ASmTD"
    "qR0LJq902hkkspgrKZsF9xhH5aKVnyUpUFaT1sT/NtJdLqEGdOzXJcX38vP7nGVJBgaLQoZQilrQWB4huYoSUzeAARbCV0mcvcsqsxkY70KHoo/M"
    "FNLGebi4pqaJWzgbn4XSEjPXFRGLyYRmo8Z59QptRS15Yh393C2e56poFqL7rdFZfqc3KExD/CnzhvNMtWrAXlkEPSjN2qSRQwKxAHfeZmh3jrTg"
    "DUM1AwOApSzB/JqBpMNWNy5XZO/NYOzlwXn+tGB4JJEy+yYsa6bD4oAFrsJtrrKWLX7VfdxxjG0tkxpYHKXNWHt+xe9fQy/JwVgNQq2snOuCzVye"
    "TdksaazDdCYkQQY+OjoTcLuew4cR26kPW8GG1+SyBJzZAKHApRBLfbgKTKVk+GjLMqy+U2+oM1A2ODBLrUmQm6VqZEPAgpNaK2NlKW2358okTrq9"
    "7vIdeTsK9RZx9/SVFZdRGwX7neHT+K9RQo1sQtxxQe0EKKfm2Ar/YvaGP+nHzLvA6RYSy/Q0OuRl8pxKj5W4x8n2TmzC43SD7p03vkqhGTSI3UM3"
    "E3HVYR63RUygRWh3WEDLmnD48U4jDYZkOVRhKskECI3mJ/rXASpEG/HlwkhrVojEB6RNGdgwuC276MxwkrKwM0nwEaFiRAkEVitvpGZlUCKSFkPJ"
    "iGN3ULIOXCKLKCds2PW+htnpLB19RgE+Nyl5kiVubKfKyffkWbI5exK4b5PzxAWESArDbIkWaJt6NFu4CG0zzoY+4paIKNDM8pJcX7ILirhclcxq"
    "gRIBi0CC9p0lSfDl/CIvwXdJwqKs8FtF2M4QWNZmbwiCiblIM3NbzeGAe8HOgmvTR/S5SeApglL1P9k0Xb5KDrDglA32xexfSokG6WS6BdEJZnnM"
    "+czQBUhXV72DT9KisTD9RSBKX5ZE9C0MPiCMzk3SWZcT6zJaUpeTnSzJnYXMX7tcLgE4iPYMEjU9xAk82S6ZvC4mLRez7MKCvUhEl2RekvbrRb1I"
    "hJ5LtgFYxHbPcI7B04BtqAdJz0s43BUwfZVFdzB+MEkIadODVZJw7KsIRvd6azY4FXYyDhKXcnpu4qG8SghiN+DGVU6E8I6t8hWXC5Ix6z64flk6"
    "aSFjZHtVyHveOteZTduZRjJbcsO3Khgu2k3taVmqCH7KTbJnL/lh8FvIy7acMw2BUBmES/CcA7aCZx01orrNXiOqFLweSbXCQAFBMLTqJuaCeVkJ"
    "yy5ZyUcKEnhDAnok+DjpseLWELIXogMIERS9Xi0GHUbOqbwHBRtePrIC/uLxGPhnYLriC2IRTW43YBVWUHlaGiDQOhJgnbq46itoU7xVCN/k6Or7"
    "YdzrZcn96hlQvUoLxOr6i4dP/rLIxmBxZz2kcQWMiovYL9auRyC4F6qNnKPSJ8iu0ieWe8AowYqKDJWgOImWLAbFDRgtWLF3TN/cgh4Rc2hRe7fe"
    "bjUxIzLiaGequYutL1q7sZAr8gDeAZIt0qbL68lc21VR3Ow9dgeX+QuySHLrXu5OtQTv4WUgOOwXjUEZgY2M3yWb7mXOrFh2rFcSbnzbupjD58BJ"
    "pVoirQBjcyhywI+Ex45yL4rqc89AbkG0tG1GCQQeMD4ZeRaRRS8FQOUqVp2Cqj73cFxsVo8VB/SMcOS+6ubSgPDS8hQyjY/uYu22gkV2Ljpy81h/"
    "lLQllFi2tlKsQuKUZgEpu94hpc3GpqlxbUrmXwiCvigyilUlYU0ArhsONiB2G7ltpmXERyMuGj6kEyC8q2IL+fgi9oKv4xFGyO8lm9N1VwjqHvH7"
    "gu/nLMpamJzsH1cId7giqXBCiL+DCya1sv801juZas3muEC1djrbdGKcFn9YY6Z4kyuUMLjqfME2hsKiU5Ospq4hkYl0zlXDiP42bpRHYzUFUQg2"
    "XZESK6veV6J/Ua0nWWzVRohNZ3BA4b+E+9yYS+grlYh3y0fT5HRla8dWD/Kv5VjF5yIwotbMAQXcbdT5HQo6RZxRtqu4+dO+qNwrudisKGS+zjOC"
    "50bAAtsJvAoYBcksGDPNhousZN6ehQZtQGWtns800jkqaoBXKe13zIIDLOGGpLyh/vV5oBIuSZSXgv22tWeW0NS+XKU787LYayINW02EoCcXNbyj"
    "aFMW6Y5h4e6rINEl1F2vWD1LhJojStYlA3NOy+EDm0PAaqMmsmSFU9cZXsD20gS1NallELLXpvWzuFlKiCZT4A08ypxWtBQgZS1RtDKMGhbvujhp"
    "rwoQP7kptTyqJrvKoXy3LEbOPVz1zYSjMparirwK9w1YRVIFDW6YV7fRAfg+R04TaJfLGkZVNyd3olEHWDoVAWuGwjlfXaKeskvHkhJTwJaLfBX8"
    "cIjmJX89iXpLRXKhc39PInZWSXgFtM7PSA6mgNjP0eaiQZJUWH+kiIi2eljMJInav9GnukjM8zitgb1XsVZQxDEoiU1sbRW2TLYbcUDKDVJvY+JK"
    "kUkKuytC2Xouw8B8WMpBOXFmHitcLciI3PKJIYatR4XxyIv+uIopEEvOpLMYHY2syi9KKhOomF+cVFY2lH0gXfUczouBXDngL0pjFWn8nM7WKKBt"
    "KriwVeGXlwtVfKivVTylywUUpPAEZAFauRW7SgvvBM2pvIleJXk8WK8IopcynQySFRJzqEUw10K7HNrkGvXm2zYwoOavq+/VZ0MDG0Gs4c2wLMLw"
    "DF1HBcg3DMpJpgo2K5tUBbg04D5AqxOZ4fUmb5EKfZnTXejy2WADReDStdeTbi9YeHs/QNQcjgu8N54uKEPruxPreEmS7VzsbGL3Wy6g5yYU7QKL"
    "BOagBd86VEnmu02xBC30sxNxC9oqdN/W8VgO2hrcQlRGotaylXenp9P2XJ+VsRg8dzGLxV4YNyWxUV3oQxNpzun3+4c7o5Jid0lKsVpVCe7ZPN9L"
    "Xs6c61eNKfej40E5zDV3di3FMuaU6BAbsVdnxmqwsofMO8THt48B050r8LesxCkN75eNW+FGEzhuT+Xvhi9eGImznREDoOqTVltrkKXQsxpbjDQg"
    "zy8sf7+K+SS3CiqagAgsc1TvFvdMmhmXnmw6+AeQUOheGRE5WoZFGkiaBxUpXRmgUE2jOH9vMD6esgKAtuMPFK83s3atTqUq0IFIzwIK/wL4VlKs"
    "zjl/oJECCi5pOStgP7UIVyu6G8i/q5IjfZ0Qze7hYG6w1yvB2kq/r05O11gnuWLGv0nNrZCtNZrSpyC5q+C4n04nT4+9cqLe7L7nAqiXzRJKD/kU"
    "OofA5U5Iv4zYkZwhU9U/VV999b+TiWCyPTfTaRnNYGZqjkcVKZqAFh6YydUquFEWVXEsLOBAAcf2m03yaJitfEtddNHannyFVSnNp9Puupwjm88H"
    "izI2fvjs+Fuvj54drXbe61Q9yCmpdDn0+vjJE94toRMlCdEON8lBZkuuyw1QGnusO6Y4rJG5fAX3bdkadhWu9ApFHx8adoCEAPQDzuXhREUbY/PX"
    "OJdzmTQ6G8fMowGCx+dQJYUWOf08LuD5ud+eE2wRMyTMpiQHZSgrqHReFrVPO/EsYJs1n+B0JtLaWzwAN9p//WeX53WLVgICq9YtdpFAm3PdBYq9"
    "skZnVzuKKkaw2g1d/Ud9RvDTN8kJQUuMK+K2hQUjAsjjtLMb/JVo/kQeQBvQeJ5ad4/CvPeqm6GkPIzF5IhbBY+rh1cc8DyZ9kifXmbrD/Itgl1c"
    "F5iEMLy92rtam63Vtkoxu4nUNoPTZSfDjM0CNDIKecTTSAOkVVpWv1vFehW5nFze6FwDn2ijIQwZLZvVYNWUJsIBnK1uZ6ZrjWbUvF5gUTBpZyGU"
    "gczlQ2RRGPpvcNATXLmr0SMpGgbdpv/nFVvZZUgnGuevVJNwBC5+KxxQlY7ZW12/Bpd3OJhr3eeycN2cUcaI7eMJo0DZKy5LOHuv3imBgW/Up40Y"
    "/FbZE8n/UJzDGkVuODMv5y0vsj3oOhDha8OJIBCSdErsv4CJ2ybwwqRgs+TFvR8Q1pLkBMCG3Ut8EALBOTT9vzqcREsG4lJIMaaQZpcYScaV8rAN"
    "VG3EzQoTMxrICkUcrhG+26q+VtLau0C/taA+tIuvoIqJA3jCKpxVuawt/9YfsYqrsypJ2isJF9XzpDod8VpN+IIbGprKGjNVDd9nw7MXHYBnpO5j"
    "3G86gn7TsbETidt5DEFa0RsGihtHncLLkFad540EMK3VzlmYl1XOArin7hPkpx0j4aWNVjNzwdEkZlQSp4/JDVwuWOhrCusnc/yCLCvhJd3BjV+2"
    "kXrC67fYC/cKh+kJ3yiIXFTPDdgqnJkh/TtLmDxKXnZK8afyP2/VmzYvV93YNiTrslxUV6UWkBWYrd/Hev/8gThZpXTqfKu4sOpNitKwgB4rSNHX"
    "WSa7SVwYbTqqOh/LEW+ZU1GfzKQyoNsjz6rlV9pUTFDhLthBVmwO2lJopeF75O0sm5GL3cfl6SV5FcpH8KVpW7Ceg+vuvC276oABgLXKvPBEBXdP"
    "E6wDcmUJp+Wr8RptN3lTXalStTPXlEdJLUJVseMlH8BVlcS08S/K1uOFqCeoa7C9Y4UDxm5YRY2D7pYI41akKdYBxCbxllG7pAaGlS10Amc55InC"
    "U6okBaQ0nS60ouEKHJOCAxKGdKxq+LPLXtwdNFDEHUMJsd2azbO2l44BdxcVLWZUO2puqtOZyYdfeWVmqp5P1Uy37dZc9Xy9M9WdqNZbTmh4hbjv"
    "K3SpreH/UauxIuiiL4ReY2lP4qeWLNdWM/Erod/0aH2ZHvIi8C4zCd9jyTl2b0jJHAWIv6TBKgTG061oIcRLNYgcrtaabTZaqXdH4llZIcIvyTKt"
    "KHtT8XYqhu8sD9mwiUoS7twWXxtcrXyTApCt3R/CYNOJRmZzqiBnRjaX93OyNe3ts9rddtbI0hwySnzy0NrbcuGCCflSyKzU9XHwd/WmWcb8kL1o"
    "1nAXV2KNWT09OYjKfCVBbf4QxcBOtoDx4A/DFg0wwGvfBMGXThhjnvTZab5m6X1iS1ICOpDDtNLsoU26y4DjVe8qDWMJBd5N62hVtZZoO69SssQ9"
    "4nTXCadmPGtPQ+Wy4eS9tNNpJ0M18KZOV8HrnVXf6abtFMKxs0iFcWcCviwzZM25wNlJrtgAzr4AsvhMA+Ni5w+cLMQbFzA3pEZjgGyofE/Kx1ch"
    "hhGE3N8XWGi08SCEtuYElYKbLQoWqbdF7UYB78mVaPeiZqvFypI+Owrq6DlH25JDEw1CtpVDZ8Sr76R8czdRG12CUwBvXaFGbLFJl+rnopX9INWE"
    "YTQJ2YhEE0GM2cJg+qWhmOQcAlBWCkzZ5v8KKybGtkocz/LlKlcdA6QWGwX9f0tmegFM4FWJIl8p4HPSS7cSyedXnnFmH1hxNbiFF3V9ALOBVa9Y"
    "6KqUhbzfBz5VBChrKrgr8ttywvUAVgghyT/pVQdPI+UfEZPmfx2AZb6DqvhlV9/DHlhiPJ+RgazXCVPrfs+ZdO+QvMXsTKG62gJiKAeO8GH2qN+O"
    "7oZoBtrCVg3qXS+5aGMrESrLjIpKvi8OI0uyS74faouCc0PAS81Hyj1SKilN0INvuJRO9qGItR9/ufm/Dnh+rP91YIQkbKtkr7ohkQro9SmPIqn7"
    "VcJVCD/h9fUTI8uocMmmbfZAibYE7nRzVVFoS3VeVlZoeQgDGd3ZlmbXXBWOyxhOTjsXTiBs1wtyrjpgcRvZTFPc7CWwe3Ed9wNCXhSpU5R571Tf"
    "I6fFVS9OtNcix1Z1XbAOr5H8bPOF75HtQNeb54IzNmgrQLC+goB9W6Tf3GHZl6J/esAoSmRwUQlkTz41e9lFt1zVNcxilOodwkWXSsjWppMAsV7P"
    "exSWFxCuK54FOSiOyPguEnG/gkRD4JJLFEduc/1JoUXL8KrkcC5HA3ScJrlVLdQbhQ/XnM7M1OWpZcW6sW4sBdhLq8BLDgeJa3cshJyYi1effzbi"
    "eO7tgOCWA6pdIqWkwNDVATZDCqd33/VFPpa7XEfKFfSoRg1s7uBqu8JVlw5+1zNYhsN0qCF4J5BYYstQ2bnZQsj8Gl4QBJBHEREznVyVJSUwyi2V"
    "A8jl48k+cN8hVS5hxfulxMYnWA8MSVSclOww3X2rxYEFIy5PoKQMoSRmCD+vP/h5fffn9Q9+Xn9oPphxzhKRzx84gYEL4NWlnEV8+nN87mt8ZzOB"
    "vzf+9PP6N/j3bfP3pZ/Xl/GrnZ/Xt37e+PTn9W388zaWnD9PBZ9zbMr8/OHP69/jz3ewge0E33tq+uBsSfYl20xFBAyg8sSmTfNoUmwnkSFs24H+"
    "vHEBW97F4VzEbuAJmjs9/T2+YPpeo3rGBE0IaEE4Wh4XvmM+PP55431age9Mg/g2reJ3PHJ2ltu0d0S2hEYpLsb3ittW3ALg39s4PRwz/AHtyqAv"
    "0nrTyn9OX+HMYRawBo/xx59g9utPOWS5mwNgksKicx76RivnoTyQLX2A0zRruxY2N2y++Fi2dlnG85Xdkge45ua3jZ5DorREXt74fizLpr2PgDBm"
    "wXKmQ1iSZVyur3/eMAv/2DyAJEt8WqoZ1zKwi9JLD+1IE1nUZZnFXVz2D4iEH9An+u4reWsn6E0qg7jqkD+vf0I7g/OHV0wrKzKFP+HEd4m6z2Qt"
    "oxFLMb3cX3lagTVL30jMcJj+ImPBJroTjfok1WfE91ewA6LzDe51/QtFSd6p+AJhUwiAM7MHnMnP2zc6F+Fxft1ikNqXL9Kgcad3afa2U/rhAY5m"
    "3QwUwjXq2Swit3IuIraxLn18Z4aQEK3IVw+E2uHt41DwC1/5mBcdmv462KSoRQAfsHyLevgLbRhNr5RDeHKbrLX8jER6NIMy0hNeqCW2Q1P4gnhM"
    "/ACp14UiaNFwI2VPNi66HFeN8gXUt/FnWnai7r9YlicHcid+E2EHtPXriSYeHBGCUMn+UB9b+ATvY0xGwuY+UEv3VGhhDb9ktlI8hd7uBZaE4vOJ"
    "sIKLNBSB0KrVc2Bpst0fqe2m5f5EVuS2JlL6DXj4UUPdZh+6mAE++U63ntftEtCurPHxUrOhKV+X1h4XFF0kq/fpfMVPFfI4YF5h9WeVC94OVyVO"
    "qxVkuW7i33nMredK9rtZ6Nq/SaRIaCxYGzY52GpA5jdJDIeEJW7JEL+01L9Jd0FyEJfgAjZuNuTTXjLEIbSmuqDvYgx/74s96XvuLa+kg/0lCQtf"
    "49cP3WzLopkVJa1bEank/gtDml0IPe4rJZTMmVOOMZPC57bkDtmmLbxQOmi3mT6FlnA1170STYYBEdvqxD3Wd3BJRNUEg69hd69bxnaBDnEMdEbn"
    "7hmZxcIvJQc5PBkBjPg7kZpoq+mcl88+UbLhn0iGQdb5FB9iQYteWrO3Y7CXbhDx4duhxyCRFKyUN5tfNODbcqt8rajb0j6dg61QyuTBDZlD2GPO"
    "8BKcfX/aCkU1AOh08IBBm0IlX0ToxwpDNMkvPWhA1VcIeQzBtK9AHG0RdXkfvZce2rjga9bC9iuy30VYFEhjx1KnAJUNoc/dmfPttIa1TjL6xiYm"
    "e/cQf3gqvaNIhzrHsG4nkUGTbLsJPH9Nbm/YVN1F5YBEf+gcTFvWW4aoBkQ33W2cq936TV+s423iRUqiDH9ENRwOGePy3m5C4ooeFkAljkDAvEUE"
    "lsHrJFq42lnC3qT96jWyDbpmRkhF/NTeON7ua3ZZOv+BTpcjBUKcqcdAI6DQCgKbTbakipeX3QF5zI3W5NtVnyGsWb5G893/mIYTFrZ4ga4j/31I"
    "KxJKMloTo94+Q2ntJ9JRvmRhAm+ej7H7iz9/CZo0ekaPHzmMxWmPHT5+YvQoTqSw5HISw3PPeiKn3QByTYJRkqxhY16BTt6kmn3VnsJAZKrbvqi6"
    "5inadmqXiDsEq7PLCyTMdNkuknnwBj51nd7/BjtethcSy/O0VILEgglkWEaMYRSwIjVOKKoM8XC3hGHsOIsBbu8GrygbPhzv/8AqJZwXXU8bBWH3"
    "YzJr0O2S4HnbwD80cXxBBN4qFKW1iTm0IXLq1q8Gd/QDISDagS8C2iTiexgXW0t4NS3qb1NgE4noQrD6MNZ4KlDfMZVdC0gZXxNrIOK4Zo8eqlBg"
    "hMAMDewlNCxYpv2QL3F863S7fr6O9f1sci7BV+eiwn5Aa2JZnkdevEmKjz2wOt14tMX9t/MGMe4iI0Z6EJKFv37PGq1WSC4waqw2hA1u0DrV8qph"
    "7Uf2BlMRxwDim7QT39NIjxkWjN86pgYrRrMxHBVGfbTbTpXFYuMPQjaf0fRQ8QNhhaleqdNHQD/Fr6+j9sjrI/C4ZVpucSYihWGbLrZZmMR3+Orn"
    "yqQ56T31UdmDJ23WMpI0SUrc0ZjlRJbbbNB6HrNWLGejiirzeXSGodXGOZKE0W0LNe46NT/vq9wH7R6j7OTAkDY+x5Ni+SD0XQ4qTJN1xTmCcThf"
    "KRvMClpfcvkNFU+iZJ7qJvLH2/T1UXU0w4M35lmzSrU6s+kEbedZZj5S2/dArezTgWwyJ7JzHQDcVnsDNqN1fOuqlVdxETu83N/JvfWp6K9f81Ik"
    "x4/q1UjEmneXyGr0vXS6LkbiLZE/7ByXkU2eT5v1/3DnUW5n8AbAXp5pt2rdSZQYfD6xIwLUBf82Rmqnd0eDhGa/ATakRoWIL/C367T7hGYeeFJ8"
    "z8m2so/tWjYl9iz1Yh9bVryd19NmDQgT6nO108lOgRdvyl5ftSQbmGJuix1a9W6tVrCTv2ml7VqwmQ+U/eYu0C1X5kK2c4GUfgXMIfsXF1HG69Pq"
    "CSQ0hok/r6/vGFnDVnKeghWZ2XpC68z+EA6SEsknVPTs72YmqcgMcQESuI3gwESlWt7avnvKtJMXqabANGv1VLHtu1p9FNOiRBwpF8qW1m1sn2NS"
    "scyaldGF9wuFxNNKQkRk2MHkLo9YzkCKjr3ErJ65K9N43woq7HZAumvNzNi9EO8UVxVpt7szHffjU7nGN+1OHq0bGbzZRHFcPSZmUPhMTW4KjVt4"
    "Z22VuhRO5Vi9Wc+nHB0RQ+HzCxQv8a668oD7MqZGOXfZGJlHLVKMBWf4+/c2qMp81CTfx3p6mw2h3s4CM494l0p6MefQfSnZF+or3P4/0N744Y2e"
    "ZCHqjWffpupgppexN06OUfkv+YOcsgQC40ZDECKBP9n1op60ohC3JBnQ5glAE0zmYZgLQUsFMQ7n9xi/vSuvUHsWXsg8YsjF3JthY6EUpJ+kNlJi"
    "KABUzZZxAowR/IM28Mk8aHaNHTmyoIVuAsWylxXVuz8tXjMM1PAcc+nAJ8m9AbDn5nmHFE1r85FqcY2+crK5vOJV47GYNAQ1KxX9Ukr0n1joy+o0"
    "E4UXhvDW245tH7RaZlr2fAQARCeYjXk6m7g6g9oAPJHNtdCjU8/5fv917hXcZaj9atTV6Jtqi2PFWAHa12t2UyrMMpwpIyIu0OxdREJBHiRaOcjD"
    "O6SCFFDltgY7BGnV/hpxgpXa25x7iv1kuLCf4vWxPYBzRoFq/mq+2X/z6anKAQDfgdHiUWyhVA1fuQHpI4NywfpVPnXAAcxBrgQQ14R64TRbfjTg"
    "WJVex8ktxuCOuVAz5G7d2FAIRERwsS5Yb6IaKo7UGRhKKEBMvT2Zwr6HK6xVAXWwKd8FWrjt4EfcqY2EW1Dbb3Dyt4s3AJCzbBoR4sEkS6TqcD+i"
    "qEnld2QYGBQPXBhJwngFxXmfYlsksT3Q+knS92qOeyWi54VV+qd+YI/aBRYcnFCvlyx7Dzi5bFJszQZZrKeicUUVhX6rN9hMH6OkRVFMFyIz76Pn"
    "SogUgjPhkfaQhbXRKqYp9PK9L1u6tEqUsxzv98xAPZVsFmSbDuOAIkJLjar9+tRMQSN6g1zISK91FXEaFnSdZGda4y1fI3yIu/i5dcb8RYLZ/iQ2"
    "lO1InJVS+CSqhDQWyNKYrucipcmSPCA+/JEWylBWnFSqoBLjeps7Sg4AsUuv91Ie540EFcPEaNlNiOSZ6fTQEROnVTsdfMd3/21ZjWz0vXoHK03G"
    "rBhfKpsn7MFdMgvWUEfLseiWyP9RG4bd6u+09IezfUjqxHFVVgGnfA1fo5PDdjkuNEC4IoNE9THN4+yocHjSqXuRqfYUsWrp6f7jKpTRSFFda+7K"
    "66DoxAtedKqemcgpqHy/9/J99RV/xXLC16LnGOtrd/MJkaSpcb6F4GQD36nnEZhzHyhakAer+9sEOgsPE3bfxTxdj+OvfRO4XlGHxd3asBG324Eo"
    "Gp8dVuNoZymhh9uafhZCXNVJaHeb1d7HkvxwuKslDTix4SsX04XDXWOjPlJEGf8l5oYTKSAEVlTJjorDBAXmfC7QayPm/sEjupxsWEkGiWt0bNfj"
    "kKEiXVL3w5Gd/jlOfmGdj+EIieibO84gS+9KulvEvWpDHhzndLasGOS7IPTzLzOtRn1yDvlkmvy23nm9O5EcJuwqIJSXATJPs3xc6DPozd4GnkxL"
    "k/lmv0D1BQzJSuIh4noQkUVKdE8HLpNA2WEJWtH0AFpNH4E3pEhHer8EfrXMeV9stAdNDkp6cbl0jaMPREgqd1J6GJIQEBPDOlXGkBEJsfGwWHV8"
    "Omv9cYE1CINlTuhFykS0q6SPim0DTkaSqOsk3mRUBJYAQa8mIpt+FnStFGt6jTBX/yUhw3WhNpfbwvzdFa2T0ocONxJj78HgZoOoKPQNgFj9yimA"
    "HFmsk8ItWtFj0BCeyDJGo65ww1W0i4yGTmY4IDQYWZ8BB6yUbQNde4YOMy24leGO9qK8CJnFRb/9B13V2qgMAWZOnlj/N1JIO2ukc4iRiw8JL7B+"
    "l7si18iTQiNiIcUTG3Gh99PXtAQCpeKbvoQz22q/fa7Rmk3m5ROM0f6sXaxqKf+CH3CP3XtoG1TdBYF3tNSREY6+efzo6Kkjo8NG/WnWp7vTUAkB"
    "zEicrZLM8wcYmXvYXlKoQm+iNMWegQ84vAvtSvGEFtWoxVrMagJ6KhpFfL33o2ec0SW1K8lEq2Nr0dabaXuOa2sn+RSgm7aamdjVh2ZBGiUQYXNV"
    "YMGFSbOBE0ZLzFJINahhCeNkdgrWaBZKCA/xu3oXzLkAOwoeEFuRCNOwkrxra2xVyzKCbCyO5wqs0KG5HerVXiZQ4q49OMJbQSDcpaLvcUgNgRxT"
    "79sHLxL5fy1rv52EuWOiC7koN3qZmR15wjbwv19zYK7EMq6herlJvVilid1j3gn7xnr+6I9rNkCV3GwlM4voNup8oADypdDTxRFnL4+bF70AMI+T"
    "xaPYmEMRD41QZKVAjpL7wQT16xzrAFi3USd92wFcuzp8gBcuNTIrSU4YzEytWOKpmWWA40shhg5FO4UKmpONLqXRNaREC91prS7EI8CvCGORUk2i"
    "FyDWygA06hF0z0gfkbWIRaxYrhB3ajkadsmiob4eUjftGuylC7OO0acdipPbPQKhvsuchJq4d5i/A0FtJZwcJ2zNEv9a5AYNw0tcoA5LneFNf6kY"
    "FvuApveRCzXmQX4VhLG6k0IUXbxAuJwOXADT9TzHkPh5sL7n+75DwthLcRxuClPzZCDXTeXA4bgRQLSCNbVk1P7TeFrXwBfpWYLjRAWJLXFhoCW8"
    "8KlQyvuWkZVa4U4eP3X85Bsnk2OnzyaybMnJ0fGYj5AjTkJC7LfCPXqBxT48Pj46Nj56NDly+sSJ0SMY2H32jVMyAGuy3+QjgZwyLrOWSQZh7P7g"
    "+6DGDsN940wyfjo5O3rk9NmjiRP6Tx8Tv5FE3Q1Kcjb1JeZyVUpFzEks3ixS68Giemp89Ldnj4//Pjl96sTvYQmi637q9Ljd4V53ZsQkGyxraOsd"
    "gCwcIfY8hRDFaBSBxByvGUp2cRBO6IEgbWi+NYOnYEFFaylLKEoXdBdAlWx5eIg5smuSLSmoTjyw3NAnBuREpwsR6fkg8UaRWztoDIpGDNKSF3aO"
    "zn1y9duQzBK1VbvfCx76IDs7dGOxY5SDjtxcBlB2SaUrsZbaPKuprG2Vumty9gpX0D5Ps6XKbTuowYPB4ypLdwbyQySawh5P5VnGiBTIw7MlVjIQ"
    "f1SF5Be8m34Jozjoc4owi+OQnOrY6SlSg9zqEtgRCiXLQYjRRRUMyq66+H2FEP9RUxMAag73MX0MbAsybYEi6yWOfoT3e8yG0X9QA5qCX3CIxdYr"
    "BYMvcS+FIIH9Q+0ckOl9VXfFyypyjC+CPBCHluthxuwXAdqdAU4FKoA1HmOud9ruSM1GPm09rtGPKDRUpXwHyTKPlcC13N8t369yMtbXcQHvmr2i"
    "StRB35KUUg5OwBpFImlJbMuuW29zj+R3XSRb3EM2yMAz1zTP+1qtdUmC1gfSxUO2kLvY7rLDLVaznsydrsTDRiMEebRPfeTkd1OtZKrVqPHasu+R"
    "KozxYk52806rVk+blHQ3BH6AdktCiirmu5mOI24PvJITZ/7k0BTUmjOpxy3DEj8ZDboPrQ3Ok6mcgVqDok83bebiTbHRs5JETsuipUH36mf+DQmZ"
    "yAWlsjRphJFwKj8wbz/uLc0R4sc81M44D4dvR9xHFzZH4ZSppQU8L+I6j7gBIdcyGZ8yxAHmsgmsOIdWsPq5wC3YmmBSq3diha4rNoYzbVJJb/Dl"
    "N7NGtX8UX1lQZp/z0i8MJ1SR+wQzeZwkTrsaZqIv2IS1l3mD9ixjJP6uW6ylxySDEjGt+/hByivvbHA9rfI0uo9t9upHWnIotTZsugkIg9t1PA7n"
    "l4iRxK1tSKSeV4EsWmnA+d+lcCeLrkVcpyA9hySwHEym1KqxrIMByq+FIHS6Z7xKDx/mgNUs9+O/tHghHNUi4iK+44nTv8yh6YXgWmRNz/1VwA7n"
    "Xz3ZrZKkNmx6poU7mtbYmlmdztw7yBcq9lkBBkBsuQQ9+KKpsG/dL40tQ3QOdjWdshGXPBxMAMcZmBG3JFN+N2QSEbQwAryRcA072VjvlVgLv7Gu"
    "PIc0pKTlYAAlgdi8aj3AFEqdsEq3srKFkRbcxkZl3VCaLbXkFoTg+JVHQeO3w+jg0PUbMgfSfnuONDTu+zH51rJv17b3PD62psKhIa9b+6cXhmMW"
    "N0VBjC5II5c1i9cxRp/w25UBbrmb+Luj0HIuz9INLmV8gFaz6aOD9Z/rPtQvOGVBuzbSJtYyLLaSeGz11P0IJbjIqpFfcpO+0OWprnRJFut7IF35"
    "ZjXywv3SO2CiUoy49zSYSnjvfKPhqMpScG73vqNUTq7Dt+mD0qXn6M3Pw6DoI1b2vDRDG9R4r2gdnbJkzqkH/+ILMKBlTejKzYVDxLo3evfA2Z/P"
    "pJNZNXlTYn+MtgbVLfhw6fMJXkR3wYXhH2inCY6mJ4T3jB6y0RlbcXdUr3Xmu+kFEGx6SXpOxmVXXzR0YkdBYe2UgmX2cv16UjhJ7b0MBRfEuEl8"
    "K/EhE3DQQwFXFReoMoF5ykmlp00ssV87/hjpkrd60CigaHwLCe9HuCUU4mpYVJerQYs8Z5NSDa3q6n54MEaSrFYHKw28T1VmKcKv2+xIVHMvpunJ"
    "UPbbNZV/cK18UpaziNHcDrWXWBeJCx6JZjZYsB49RF/Dc7gg/cBtBvMnjCTvdNMGpeRlx48eHtOAc7gb8+DXqE++XNeDA5HraZQacb2HK8zwgHxR"
    "0tAHZBKQ7zUjlAcRyi17g+fmAKi89S3JZ7sd3svEDL6zzo3rXooItWKB/URfbdjMB35X29W3Rdf1yCgUsXcLsTNloWRQ4y9hu+c+VGDs9xouLoN+"
    "n9Yrk0OTeQSowUYauGVSeSv+krklygFE0qxQrYvqusKI6us/0+rm1yrIx0ONlEAJ17EYuMwJyAsoBjpY4JsANSCiDzTgMg/HvCOsYsemCPSahmlm"
    "yoIlp+yBjGIlC0dBPC7goOlkGDXgsbxExbjp2JttAliBkDJK+WqkE1kjWAZimA9sSy5skuOAjLRLUMFlmD2WRnWIGLPUbaoADTFzacJo6irYIgYy"
    "bedVSMjAZCbRcXxlvi8aWy8d1gbTGxbZQviR8Bub2SHpxLFMa/MUPu3SPyr4OtC7kdwa6bsUJ3/myL9xYjAbXqEEkVkX6hTrjcBlJ7AI1GZ5MkjY"
    "hQ6V2iKzjVpi6sTinpQYTWGIQcKxA2RgMGPDV1MBjQ4hjBPLTqHPg2dHz5w+O3708PjhQ4TOMPQvr75mBVjgMcyzhtHlmnt+CKPMVtDvDGs31cqL"
    "/Gi7PDmZ+xoutcWCNlvx3M1u9R771/NyRM7z0biDiZG5XKWegRUdAu4GSYotMfA5ECgyRpI/l3t2tHzkN9hbN3fEbL5CpvdAJwuCwmKfLaCowtDB"
    "L252oYijGm/wpaCo0ohV7x6a6r4GDLHEL2u0HvJIn0EWfq3neRfgYOhfo0Fn5oB30Q1p0SDsZnmthrjkTCKuJZukXwhd24wFgEgA+rQRrIkjnR5L"
    "6tPp+WygpCZ50Z2U0yCQ2Sz2lcFSkjiLIuC0kEVhkSNa5841oEogDJF0YfFUaUvXCH/FSYJvnqSAep84OFbFz7QI+ib6+IuqELG5X8UnDLzuhw8a"
    "NScHLGYEpmQtKJzXq+OcnhYH4cJbvcCcvhNJbNL1y9yfeQ72XLCBw9jqr3NF5xKXXG8r5lWxDyqoZ8DPNL/8+2hyHDB06505HAAMcbpV6zYypyrS"
    "5r8AgfxXk0ZPa+xQf4pwKxrhF54p149R9nF+iCcWtSfSrXYqiQoDul3UrnspLCGQKe6XQ/XzzH5PtY0GFwjWHdkVBR990iMZrMipo+fFdlFyakQS"
    "fdGDY81/jnAC+HOCWF3whMuB8M7lRRTki6KqZ2Irkq0T55XtcRghbg7+av5cvZ2Dn/Dqr+ZBc2S8+UGBkno0o7Azk9m0zRU2B7ft7SiP7LIHLFDE"
    "1Ne1T34BVH6vYinjjM9PEwKoqhx9QjGQf6Nvgjj2qhF7jx1JXvvXf/rnhMd9xD11aASSBc3Ik7RrWGK73qlnHGLTzozq0Iy88+Zr+0Eh9ZC9tgdN"
    "j+qzTCwEDzC/pCxRDseokL5ZfB6JTjiRzPVtEorXbbxAkGvjwh8/9Lzyys+vL+INy5hobdbZvU2hUWP1I0OjmM6cMuoof4WvaH540RbicO+pQiT2"
    "tT4J+QriU/J0koMzOiGI7tg0r09yKtCh/qC3StCQ1JaD+8jP8S4sM4E/Wn4eZufAcf9NO0vfNpKfGeo8ZB0m//j4SjI/VSdnEVa5WMAiyfPkYFso"
    "VoRwUI2EEVB0Eey7ZWeEJny5MqOx/Fw5MNrsoLPGSCkWdyKoMJMcnDasAFw7FYjIPzx0/NSxQ8QL//49yzBHDtdGxxQORCiTUOxc3UN0fGlla4qW"
    "RqEP2tNNxTXQcNVzQtbhU4oyWRAsaPYDIu/Hk4svJgpCHAvTuQjUCIq8Qs3EFJp4SpWXcHeq1XGpbuz1nU8JaA/+dbK589juF3ce+ug2J9qttzOG"
    "KfmoB2qoi47VIXoAXmAkaR1vWwe40nfBB9hscJGDXikh+vYmXvyVkj+3XXhuPCVkXzjkNPIx4WLAROvNruAFeVl2Nt1v10VNMVvm+/6NgZeOuv0d"
    "ZNtypgm6NJAdmf8YKYUNeL9ioIuFQ7jP+FuxcsUD3wVUgCEGRlpYFtc0B6+l7UYd+MVMu/VuRk6tYZ3dofOkrDz9ZRxINRI8POwwCWxX4tNRsc7O"
    "zZN7vQ8oR3hntTT3neaxLvZ3N9bSCUbngWA5nXYGwDlGqMtmIZSL87Ix7IIVOrA9Jq2J/22UzFxivQtg1t9pYK2nFRrrA886oq+4EAPVo9XB9bwR"
    "3/YpZLvi63reqvYJQgTJP5tlQupQIo5Zs7RxHuTGqWm6dpwzz1bFkgSCNcZqkGD8HSm1ZnnybqE9azfyHKZ2cQZ1v3nRKHzVxw2xRS6zscEvUTMU"
    "0C+ROPPmwppq1eCyZ5X9oPRloWywFhg/5wWqxINpaI18eLv+Djg1gF4YOlQbC/axpPzXDCD4tbpxnSJ7bwYzSA/O86cFcz/ToecoEitgELOxeNPs"
    "f41QfvmUKonP7h4UE4xehjJho3VsNMY6XulrtiPFb93EacBeEAd7MYYL4y56DnUmVC82u2mjdXvtB63xMPEqwRyCj+44Do6+1m+5So/kfhYyRsA9"
    "omYc99hHYE4YOFJGfL0q/aH3y8hOnXrDvzJf5kLG8wXY00WXON6gIIMktVbGJsO03Z4rU//3ZeW4jdu0LDrOxUSZg1/K+XLx9NqyC75Hw6Tw34P5"
    "IaNFkXiwoMgWDL3mGpBLmO9o/Ek/BoGA5rpeSOzNrSxIF6USsbMXcd+VZPBqKvp1Geffv38h2uwTUBnSqTfpGOqeky7c9RI2EswAV8uiotPStzus"
    "wGZNuNBQaCWTGum6aFOrJBOgYpuf6F8Hmh5tpMx4F205UL9dFzLOYQhe7GIojbNQyH0rOE+ilYwoqd+a2RupWUnU3KRFq1dquJiN0jziMEhnR0j9"
    "08I8d3pqfyP9VY9Eqkc9KEN+VDoeqMkUfZW4It7xmKlI6YKwTtgwRxJIKZK6h7faK644jsU6zj5QEhAQ8ruZ5SWYqOQyFTuHF+2pIwWd8CrwoHza"
    "3Q8VtsD3LijonNr9TRsDlxygXZkuVPy24DlS9sHIyZkRKudwfaRiyj4rgQfRFl6V89slm+6KYPxPDnHwNzkuH8e395RNbEfMVMK9Bd1pugXB7GZv"
    "DbvNMDCQRM16B5+kHe+LnFqEsvXOZOSQRaFtNysW93ZHY/w8kLAtq8a76vDf9Tt3BaxVu8EOcnVQEMpyONUe9g+Hkm6WVVyRDjJgkEtcld0lw4bY"
    "tv1gYjGXlyOyevkhkmLpEKCg3Gi7ZxaDaqCi0dkuiqLouMxLzln4ZYlntkYRKz5psxDop/vUYr6zM73emg04ol1DV2k9LwOMLuDLiX3tQdxo2KfI"
    "apyfKeB2a7TE3c/SSVvwRA6AAuzIW+c6s2k780q/eYyqV2UHzwftVrQ0xoHTsf6CzE9UNEcj232gKVyAH9aP5nJgED4SX3qvbjUHoTkjnd3e303V"
    "LaIecQkphiNYaRiXLiVAPfNyKXibdubLkxGEMQ89rKB87rPMaAFvepLLDMrkKo44AJomOtdCtdOwPGF8ypWyNNoP7RlmiJswAvGXllINV9XK2W5h"
    "0fEeKav8cqolD4A3EcGZSP+L4SX6sBXfLusjSAwAQDEYisQvSPNVGbg6oQUy9grvFzNZOMFQbzoHmvXd8ghmyuG+6ZQ9IDJ6pWMPll7pUceAqBdl"
    "kPpqcwZJsKyoRGlJhJR83WIipE4qLcmEjueDhrnHg+dIlib3eovWB8NmtPluvd1qItZlGDeuBFYRO3vFio+rw463BpMJqU9p06FmZa7TaknkvHdg"
    "+wBlhePUy3MdOQoVHVordcrFYIleBqL9ftHoVYRH0ml3845K/u5lzNJFUlzghB+aI9E0cxBcqPohuxMmAFGEvY9KgsNgAW9Q41150IkvPfWa0nf4"
    "Kgm+11wWXhSuw7H9CzZd0t4TD2z6iMariGbIEsn4xb2ZPpgLW61Cryaumm/odDji/dfCDbv/qjBzP+JFeUn8pxDLJuGYPmBft+DWjQfD1kQwm5L0"
    "I9las1NZExRiJB0n9/3ybe1LNpEEw2Aq/bTf00fGzgDvPnL2hJlPPtMyar5R6811pRF6tCCEbzAThrcK9gpdb8h6EjyBdXCTbTkuA8Y1gDqKoMLF"
    "JJ4QujTxS7rTsnOK1+9A/Eqt+QpC2BGaKsetrrXT2aZTgj0tzrs9+oTdfC7QVH9ycLseKpTdwbV4QmQkwOCCjceJ82oHBs9Bz9m7mU355olaw5a1"
    "X7kY/F4Gq4gVsvTGS1w5DpSyp7OOqi18GzPU2p3GXCI/eDWAA0W4J0Qixrd2Er+Dh3yRo2qowqeK9SN7BuWe61mC2Tp20pmZxlwIzUs4hw4eVdyC"
    "h9lF5baBKE9B0In8aHUy83UOAaJmXxE43vYMrwJWfDILHn5D0qK0mbdnoUGbflyr5zONdC7DWHuUWGMUzS6sXlQQSW0vqBilUq213DMlhREN5SYz"
    "C+EQ4sBHjpNNft64GFeuH6qoBBfDbWEEyssU69RVHfGhUOBYDo/zHn8+SuY+omwWFJiS0waiGO1IYrLVbdREDa8wMDajuNu9boJ5OqllkH3aph1X"
    "ZcsiYUl2YXpFgzkwvD6ld/aDjeWXky2lm4GsAWsaG2zbi0rotafLDInmvBLlMCID2BhCZdqF5cnJL8iX4OwyWn82OdU03wIAYt5tdKC+qDvpE+g5"
    "zhrnEuDtE406lJVUqflm6xlvr9vvYPeTQjwjtteKZm8XopHANtXlL4xhcEmHBDAiqXevWXxF5x7wM/cl+4PX/mu/ZuR6UDxuTZks7igQBOvJZueb"
    "LmOloG2CkF1wO0ZKWBUssS8l/LYcyE/suEE8MYO+vYQQ4BAAR0tG5AGU+GMREettBLaKCBP7kYqK6IReKF0E+mo/0kncldD3+gfymIGJL8gCOPoQ"
    "HyC7PAvT5xedkcOJVgMRTQ+/X0nOX0goXPLmlyAE9g0h6YcWyGLA4CCkAyE4KcFuQBynsrXYZ8W3F1mP/8+rv7mgQgLdFePTOQ0OVShQrUMRX6hm"
    "dJg2MKjxqkRMYs5nQawEIEtUcqHc5ODQkDx0qAz9LYL4y1e2IqUBEbv8DoNie5E6e9qN5kk7pcMZuH5eechKpIRj6PdGn3ej3nzbppTUAjIoQXl8"
    "If/4Q0X8y/1c5N6SWkEI0ngTUHsgkM6zqAoU36AF40J/66V+jkafYj1P9OPSXOowo7VEGo6fYXDGLfi+uUoy322KH26hn5eOWxjUBRc0/l/ihov4"
    "4MoOj3VT5t3p6bQ9t/9SgHEf5S6Xvobzp610fvk/GIAT1Ycm0pyh319SmcI+kviQQ7FxYvaLFTKcZ+nNw3N0M1GzzH2EGTDe5lo8sC1ZsC5sTCbQ"
    "Pzt3P7pHyI1VrWs0CvsRZYW7kp07A6Qd7W99SBDGbCGIEyPTqbKr/lcvU6nv9RsbFhUTPQI7rhMnJYZT5y/sE6RAKyjtpNbOKC4GhWFnSW2Qj1tf"
    "hQPFK/dnoX14dgiZ9qHWEINnb+uo6s1ovr/TyMiiioY5vE3lPgKNiWSrETHjyGqQyS71UCQCI2wxIdNPqu0bGFQut430X4C+ZuoB7ae0Sm9m7Vp9"
    "siPBrbtOxQprS2N6PN7sBSsoIexCCUGI5cZoJopj7pE4U6xuYY1dm6FdoJ/ZMiIs7BSDVD1Qemuv1CNegOjDtAZZu/MHGmm3OTklsqqUmyRIz2vS"
    "riNCNHy+OXr2+LHfVyena0PW3rWOzz4I8NRcyrUHG+o51Bn9hwvQFBL/r9rgTe9M0Lzu2iwNlwNvdMzJ02OvnKg3u+9h/pARLXnE5lO0wlYbMjWm"
    "4fI8Qw7gf6q++up/h86TyfbcTKd1vp3OTM2FI6cCoZtFU1GvXOOSunlfsgz2FKd2IXH5B8x/lW34rsuV51vnbg84HCly3HlLidZx6SAKqd7vbMH9"
    "0+5ajL+x8cNnx996ffTsaLXzXkchAkrF5eT18ZMR/x3Jdeu9imY91Mluik7Dp2Pz1/KRT3GXbBQeXNoBUpbCdvEgVTxa/FiyOS7adthQe2jYFQKG"
    "OlyQY2BzB+KD96pThxSnAm+ig1dOBWgBehfQ94+F5tfl2MUjXOFbl55mz8sDW3trUNNBctBOd5BQYl3SIhZBRqyQJ4brOpHW3uLZbRjqcaghj5WK"
    "sMOhS2RmdAVOOSjd0xi9tRsJowKvWsn5ocUULCsUHNTaIRKE8f5HfUYBRkQC1BRtJnIobnocuEKwIp8KYprDsEQiGeB0ef6APH035pEMAuw2qRhp"
    "L5NSITPPNN5tkvwhakkfl/UDBhMFethMBhoRHZLgpoJnPBq2aKkPOdCWXTB9cBzi3DSMfLhk37AxBAT7dFuxAhjyZxJD97RYpbcw5Md6k4B7u43q"
    "tRlflJGgcGw34E+8OnlFEdXzoiQSoPY05FHA4SBuveGc1H4kSETbiSx4CVRB9MppdTszXZLmwkH24O3fufqbQ+TcGvpvcEcNaUxg4bX/55Xx81za"
    "bkiDe+evcE5y33Pw5ZoLBbSc0xursLTifhu29paRy6SC/OBKSpx3Or//TNrNM9mlTR8FlFYBmbZl+1t6m7P36h3nv1WmJ3s3MF4ZYg5P1zv5W/aV"
    "S4ohPyVVQsAA/8dwSeFXMfy8r3P9bYx+GWm9BkU02lS1mPfKHv9t7HJDm50GLA6bBHdwvLH4eCOFlmMH89XhqOhos4380I9SM0LWbrfa0RCT0iM2"
    "IMOIiozLES1dL8mG8ns6rOZNXzirvQscpCZAKWuSz/lUq9eRxR1OXrA0ZCVe+eZqsh+QN5qOun11QOOONgsMFjwIiz00NJU1ZpTma0VBXTlY19W8"
    "WFpRIbEh6oPPqgTPaASD2sfGTnjhGQmAt+d5I+nkkcT5x7qwe6+r3MPrietHI6ooVDhET7INFGSPq+adtFlLG62m0vSsHm79RQ91CkFkO10ikXdb"
    "vpAy2GvopZlVTjfYEaQWZL8UvPxKiXjoKe3FezEQsEPFY628EJRruLdMrC6SRto8303PZ2/Vm4ITXrSvhQtMi/N9PIXGsWcHMeuJ82wtswHbpdtr"
    "ucbHJMOFw+hde0zt7QBLYdFsaDQOsGXFL0hQCHl20lgxKmbd6hL9DM7ohBUpijVeVhnfMiy5PpntKxGUY84G1g+LlZtLdyRSMyCsY7LLqlHP+j6B"
    "0O1JXNmM1c58JSxiDvioJFU4pqvqYjrbaik/1z5sa1H/OoK0u6KUHqwJV7AqqhhAWw2xwAJKEfZ61aBVhxYluiCr3smzdm16Zcbwi1F1zPHREhMp"
    "LWTEo/6dH/v2AOf9/uBeT+0UKy0hvl99MQ6dbGe+pYDcqUZEUNa1YOsNS4as2RvugYvPIium+E7fSjv0xMOkd+pvqJ+OvGS5KuJhlzVRMgpy8CB5"
    "TnykTylhIla/yg+xLa9dGo9lKSmIwCabdms2Z3hLZ5ylHY/YZ316HU6mOp2ZfPiVV2am6vlUzUyp3Zqrnq93proT1XrLaZivkGz3ir01tsXCu6Kj"
    "MDwrhzIhRhhUlN1sRu6ffkaZygDIEB6F2/Pu2LznTi0VMAeXUcPjFCniU0DGisqazI6+EqCApzKrAJyrxGKP0fezzUYrrYkDxVOrQtD1cPYD4whV"
    "iqdC1kDDcVP2qRVs+xIolp8TGmWynGxNe+SqiLSdNbIU8nSKrkxXO0WUoof917WHGwMJtGJN67pqUMGZJCtRchaUeHrwd/Wm2bD8kJOAP7Hepbuy"
    "y1s9vFXOj3QQvUyVBN1Mh+JuJfNICy5MfHTYK2hNHE3H3n5tkRe/kjDxLbtU5bfNN5GUgwfaVfJCWyOcRhnGhD2QAu6LsxcdTv9j2/dtxaq/ZsFP"
    "FRwk2e9BX2qwCEkhsvltfa52vNQvNl9yDCZ6QpL30k6nnQzVIHthugrJMln1nW7aTgHsieuBbFtq6EF3fcWrLbLOKFTuBbCdzTQQ0mX+wMkCuA+4"
    "hmqv/cu/vPr/9Apo6xfBrTQUZo9M5F7826AQJ2UoQNLLfgvPf2yr/vgSXVgmspfadNFLACEZybvwyotV0ok8Vm8QwE4WgRKJ32y/OKx+ADlU4rnL"
    "tqoktngkjOXyS/yUwRmF/tSvraWeuMINbbEJ8ZwVMlF88SKinsUrKymG12eJWaAe8SxgYTeVfuiD3sFQCH866DIssNRTYqFV+bdsDiug7Rc16f/X"
    "yvJZiVJ3yAviY44Vh45UNHisMjN3vUytfSMkeDzhazxXj5UgxjdYP0QKrYxthzqnNxZ3XCLBSd949OTWI47Vub8YdeGANMeb/i0nF38kDUnT81aZ"
    "ZUh517hCHkAllFXIsyw9QjZ+ZagI5rYX8Feav+fdYre9jI6oEugORnmElbNiOrlP7a13B79vfXQFgOzSBfGYcSnzdY17/NZVB5FkTAo7LkM56hEU"
    "XQBbj0M/lUaaucyZXUn23leC7L7jzuWglZanLrWb7Au3SvBqB1q9TXuoH8sxumiNMS8ST69JqOQMB+tc+pQ7P5TcvapdsfERv0AdBKdwarijgew0"
    "5axxR4o12PBAh+xUZIEOfZYWHXNk1weEeNK2pfIwK+0+85hOHGJhg6JTAuNcBM2k6AnS4Cc9hNyKLk4YrnLPeRQrpvfohotOKNwpmvOK1ahCK178"
    "dPaGfB7AZhgQfZjr+yGe9eVCRdO+puvY5R1XE8K5RqVuoirnHoSx3Ioo4d8MipsY77IQV7SN9L+1H2Czk5yM30NMjzDNNc1a7C+uC1rrHbnxWZ4v"
    "S58LhfcA9F5a2VHY1jtFRA9n5C+9Gvpi/RdGHV6C+6iD7bS+F2PMpUb17SgHPllv1qfreZCuEJcsdOCcZr8laLdFeoxCMnjUN7jTYziSRx2m4ami"
    "Fer4XC+IboPUKi3R+AYfsI3r+8Dfm61BszvEZ9gDjzSu3DtRtHQaGi6PPYthRU6k9Ycsg6htLxSH/ETMVsS7r/kmeKdJ7cdoVBpY1OvGeCC+P1KK"
    "17RgtR48Vaol9DD7BFF1luc58cSLt+yzvb0wSfqQ7JdemuqLwniGTCu8nPe1BwrLyZaj2rXxwYoeLg3EJhI/vi8sph6aAnuGvIPmk84gmgHm3Myw"
    "z5ku4Lsa38vbUs8ptOFjrDyOh9CFYCl93deeRHCJMZgFajouY18d2L6FhmLIzemCkRjSkMy89+48+/DZhWcX9n7Y29kDWLlZugXmD5zALFXI6iL4"
    "fnj4mnno4d7u3uPk2Z/2fjBvPd3bffb+sw+SZxf3tp99sAdZrmcwk9Xo9rCse7f3HvFvO4np54Nn7+9t7z3Z23n2MdcG4HQxC7GPpazozd29v5kO"
    "dkw38MpuAr0l3OUl89sPzz4M2pTyAG80CYcxgdqw0NitvUd735unntrhwBtPnn0KU/kI5gQN8ZA40c3WHoIyEDgjSsD2M9qgaTMoM4Zd08wj8+8j"
    "GuxfTRePzdLggC/s/YiPyUcz+ifmv48TNaIdGT100M2hLK6qKe+S6RqtnHp+Ak3u0C7s/fjsj3vfP/vQtPaBmcql4cS0+b6ZmtmwhJ78q5ntjwku"
    "ww/mp09xvgTQHllv/PUITJP2UU3QkIr5DemDpAbEqmvWkloGMT25o5TtZ5cSXnfT7LM/JkAFH/KeGTKCT/CY0xMESQDbMI++b8a+bYZtBvXQNPk3"
    "mJ9ZuB+fXQJSy1ozDYQ2l9ISNM5n/2ke/dH0ZZ77M7yDlH2mO9GoT8LTrXP06Idmk8xjZv3NjsES/c3884Pp73vcEOjmjzxErK9LNNXO5DhcL6Eo"
    "M4IPnl18tohr+Hodcmfn1Gur8qt5cO+vuIXmdUPVZtSwsm/WM0NohuIY6hveuWIa/is+Y8ZnXtn7nonOLMxP2N/7zz4xX/+Ai3m8k03jcnyFxPYT"
    "0KR55FOQ+GLOIb35sEs/8YH6TzO5C3yunSK3dzfYiz+an49m+WS7PuHBbOytqvPLS2OpUr2Tq2fNU4YgoGmHXa+LGO/dxWd+pHV4govB6wfbaFYg"
    "zuD3PodB0zY9+xhWGmiKlnQbx4IFZXm5idzNKiO7g8OKpPxQ70KJ+GxWZxcOmHnjk2eLPPFH6hjgHgfOjr11s5BPcQ44L/cw0a7Uv63Vczj/vGt3"
    "TB8X5DCb0SIF81o/+yiBgw7NGTp/wpt41BCjWfEuVryYfKdbz+syZWrsKTKwv+G2LjoWyStVMN46/g5kY8ke+0LmAazBYXFU2DdmofjbwTL4bGYb"
    "OablSmYpKsCtHz37A/FOs4Ufq3XbKa4blXzLckCxPdhqQJkHus0APQXHe8EwmQ/okBP3TA7CXPHcPEqI+mGBC3feIXTAO7ShIqaWeRbm8tSM6W9E"
    "0qY9f0pyMH4qnrndvZ94AmXoL8TWn/Klgzsf4rU45CZcYkLJmzOnCjEPoI2n/skPL7JtZIoJ8nJY9W/hjx/wCMAFBqcDvoIFh0XB8SMXYiJwA1DX"
    "5nCS1mrWLBYZxZPYnbo9TAwaLtaHhjEb3uPaiJdJ03C25vq0pR+Tg5ytjEUQY4P3t2mHh7SL+/I9cqgnxH2KDcaHYocRq26oylPuf2T+oKRxLXb8"
    "hJwaD8hDXEy8EMyf3qgdiDDtU0K4oF4lam9T8IBC798T06ZFMqcISPFHYCfP/uhVm1Y96GLPB5sthG14BXB3GbKJLxE5ptRFnDDMgX2o7hV44gke"
    "NmkTJgcw+GZLhpN218iYnTzpzpxvp7WsAr3RNxbF2zT+Hd5veGaHie2jjIUHFOjOa8GKCz/pdioHJKNAI9UyMxqx43C94rHHMwj7i1IHzPA75MZP"
    "kL1ziyNlQ7Jdd5tvNwEOS3cNFaxHAG9G0rRtyoPGQcZjTRcf8SG+AeB+eVo6tmeXRooH9glqCor6pD/aH6rPVI8VpsiHuWznZMscDIusYdESALm6"
    "0Zp8u6pl+4d0IPZ+osuPujVXcUj01Puw/RovdkNgl+BxUjLwSgPu/JO9+kS6qoKABlFax48cHj9++lRy7PDxE6NH6S68Y6SYK3vL5t/P9y4nZmTL"
    "CX97Y2/JfH9r7zLL3IxNBfWQEky8ZK0DEWk0FqqZ6tsZVrH2JHSUXh4aNYjP3rM/4+1iRvoRqUNa9GBV5NmneP/8AFKxmeEuzO5PuEbMwgsTlRoz"
    "iB5nNo5EUjPYfLI1kwnjBhrcJeJ99ucEDiPKSayWPcGOYGA4TkOqDItcNwqVL4PQsiO7u1iUPAyxUNwxnySs6WJRo6oijYAUDTT6KfJnkPBZB0Ay"
    "ZRbi5ARYqk9hrr9NZ5wE8lcQgKDPON4U0pxqXS82zhfHQWIlqESICUOyIfUKZFlUhAC4vF0/XwckNYeTWoNgCNKmPzPPfUQCKXYGq2m+eIIL9oi1"
    "+EekLD1ykwZXW6y5e4O+/QaxE5m5xx72qNAa/4bH+vck0S/hCpwaRF3m5xQEEz+ohRt87ASn9sAj3yD1g8B/zLAIXF+YaosPCyx/t21l+iXU9Vhj"
    "cSSLMi3cULL7sBo7sLvoI+9i6Ik5z7usKj5SGqGUoHfKoLVW4MsuvZYOb4FxUhl3nYcr8y57+qRFQ0VFwxMvgbfIwVyV88ZRafjGGjACM/1P7dhz"
    "f+g7vnMHuzCnwfAERwysi+Dvl7WGgc0eI4RQ6Qr2Y45GdA9ukNDru7dSIpv4AQpuOtFTjSof5h2bXTb7KwTlbAI7eCYvsox9CU+mPQe0N3TumS5w"
    "AGOlKjJtG9UT1LqfnA7SuEu1vxPZOcNPMMOc9vuh5cqyz+P1Di3kLbRHPKSRI/OEqSbHj9KPzGwS0tmQaEffS6frbNX5ilUWFCORv5w3Csp/2EOx"
    "aqb9LbcNYszHvDpn2q1adxKvJaGD79UpHA2QKpEWnL2p1I6CaqFnUvyqzI4oKm/ZoxHt9nWjVgLNmHc67RThmNBwQgv/AykzP8IloPgKnHZZ1N+0"
    "0naNqGjXvSHrOgZlZHlLkJR+5GNOl6QQiXcdMr3TSFjcoEUA0kGeLuRit36UE6zN5vzBrOdf2dggNU+lQObwAQnrVMIvjpOBHGDXRBywjR8TsH/z"
    "K+i5yrpQONC8W0jZG6jkowUpq9VTPrpmdXbMD/+p+MoRHbKHfPMJ33LEdsGQwuYamhcZeeR68w05Z6JyAg6mVE44rYQErPwrfDVgG3RZbzPJ7WJv"
    "XTatEssgToA0b5b2R7uGY53WzAw9uFryCKRNtNvdmY5rDyjuoT1BR+tGhmo2UZxio2CBB4zR6F2Fb6E8lFT5W2C5zXo+5W4hvDRQW2dWIhkWIvkj"
    "cV0hWUnp62b5Evus2IZrDnDfwtP+/XsbymY+Onos2OyZ+ZWbVdmUabuIt1w5oL6UhF71FZl4uUl9xW8XQrL3vkTzkRGfmWZh32Curx82PY29cXKM"
    "zpX8QR4Bwk93IyKYaZBYVStovtcP+fYfkNC5OYGCM89CjbRkHoaH++vZr2yDdkd3yORAj1Nbti6Cec5QhLk0FsT0pC5u1Zg8RK+ndPShnjkbsAj1"
    "XABX28CncOF8dmsmVglNWQ9hhEb1QgFyF2505A64AN8jH/g0KRmYLaUNIzSswzBv+CR53FCKu3ne1fTGRQEZ/fvEXbfSIPzIitEP8qJRZSxbckDn"
    "VO+VbZDzKeFiTuBG/BDyLZG3xdRY3Fy2lKmbHttEAodWqfqSFJ3L01nbM+yDMwtNZHMtNI/Wc778jA6IPih5HrdsoRo1xSfyhfh6xKgGvZi7me1V"
    "/3h/qZ9nSk9E64meFdSQ40EezyHQoqxtAWtravMoG4xD401hKZWd1JqW8R5VVfh+Nd+M71JwuyT/+M9rRF0AVw5DwiPTQokOvgIifQR2ekuESFtw"
    "wCpBbWxCjHWaDD9K9mj/LLCj62Pfph/MHC9LbsT1hOIL1iEXRdCayIOOCx063ZDsLnr/isbUgBUpRFi2wDlHHFKOx5mYqPkFkPi+c746lFHfYGAu"
    "58WCQh/ZNBQH7YCth2jDAcxGcdpRni7YyyO+mBEior+xugTSPjj0DK0q/xcsAGu31k3bwyDvhCoyxfN16ARFPbfsPWBZspqxyalZ3R5gRshNSCe3"
    "MuhIcChFVtr1ZsVmnnD44kdGKHQkaK+Cp6MvomhPqMRzwtJJwVAUp+y2kRayWbg5O1zMDIFjaylVL/a2nbx8aoFCKzM5dMHmj341ct/BCoht4AcU"
    "BumlbbH0oCXvAsq/D+V6ePZnXJwdz5AS2WxIu5mu53LPGzmWJk8m7jjD+ptv/aSGwXjtfMQ/cPMolEw6JYC15cRXHrUK6o3mdtFdUhyTaAKJ0YWa"
    "4Gid6TgPOVpGgWsWjIaoQNahckQtEwn+bwlbWJ1gyVq3ualQKoeKC20rIcJ7X+B9sosS2aWoDOjp2iAwn4eqhOIN/ZF/1IYaLidPoIxuT56GoQus"
    "BhvKQ1OaKGBo+f0DksIjZf6Vuoh8QMy127W6fV4HgdeH6pVgFSw2pdXeJ+xsMUO4ZMZ2Ae6iCwnyImFB26H7JjhN5skqj0e8SHA663mk6K5fpFMq"
    "e1RLl2YHb33kGh+UH+dKSLNoQv+BaAaPGFuLnW65A5RLQSgf8ku4wbGZQBjLZDtLqSRsbuglcdX8spouzt7uNntNBimejRIg9TxBT+77wBlAaPjA"
    "+lEfWjv0t1ZAA+MrsRYbBFBFrhVUjyCPNV3+FVeTCJjZOV+xCLxy3n1ZCYUB58WuFDy/yNg+iqspfjKrLWTp6EL/HKcPrEyqHwMSjXCpCGFE/Qs/"
    "RbYezlVJSV2ptsy/zLQa9ck5ZB5p8tt65/XuRHKYsH5h/19GAV6YYNif2IF8WjBn2B/Cfmv3FtC+K4lXgium4skrlSRQJulFz4dO1zYJUFHKY8nT"
    "Uk9RKPoWTQKOYH5J1SCfQopNycXkpH2zFWVEFL8ovZoZ4MGMVZ1Rup0k8SZePR0ny5IiAxc2OzQ9KeeJOI8vUHhWRAsE/ZbkrkfAF7Xcu+37QDlE"
    "Qcfh9bKLiuz46j/evzrPuumCkSupmsDEnLICaSHQfxzDWT5xPgrkfRgJ94OzF7G+pko/YEwc2ACse5oiAACL3i9eD8UfiqXqyydW7ocdFj02vmpk"
    "SHD9ckRf2DfWL8n0TV9WtqQkSIBEQ5YKHpfHSgAWSxtlWAA1Awct+2xwa9pZI51DsH4UUD80b4AHkt6Ie3NATL/IB+N714I9m3gDpk0bECEX5Gyr"
    "/fa5Rms2mZdPC+oo+pEBqGA/LL8Pf4q2ZkSnN48fHT11ZHTYSJ3N+nR3GgrPgtLJoZbJPH+Art3DZq12UBz4yazAT8Wh/N0GLbI8r9qxMOZZTQps"
    "kJjnKWz2EhdT6XaZ9HcGw/kogtmw4QkIj4DNwHDVtD2XnDcbOQOFKqCKRauZiSlsaBZkEio0ZPgZVqKdNPswYUTwLIXQO9NIs2EkmSlYidmpViMb"
    "4ne19GKIDxRDpEJhVFMYw5vk3ckp9l+jgHPTGrIfsQfk2aeVBDcUnPYY5APhu/ahvW8NIX9o5vwUf/ZDgMkWhTY2+CMBwUg80ujf+XPBd1JN9paf"
    "LZKk+h2FL7MigiZiiEpByoEefsAgCZKzrNuKGLknNpCIfUFixoIeIYRFrEo/BeaDBC3qP8hWP3VOfebRzz6oxne4UtheCTTkDfp1jvUcrdG0k77t"
    "ikrZOJMcSnTk2TtduDwqRj/Fb3n3p+HybWYZ1D+hOAhXucpsr9EXGl2KiG5ISWrioa0uOLPgVwQ2MIMeYPMrfbaervi/Mr9/ZG3uoZ0VhJ1gC9CC"
    "Co2RU9VGLXB0sbIkaePgrkRx+BocB5zxhj770EpYjo5cBIYZwXfEm2xUSAX5lNYyfgqiNCgKUbtIduSeIDqDD2ITRoFOUSbd26LPPKxGeRwX2AY2"
    "ZZTtHMPF5sFolfdmc0+I1Iu8DsUfCXvhYDJpsHLgcFzlIZ0ywq8pflpJrH4A81lCpEYBkXVyCqv+KxjD9Z4RgXyo9XNw6x0/dfzkGyeTY6fPJjLX"
    "5OToOHn6Ptu7Zf6/svfF3kqyt2SI9hv4ZxXinPaum//f21s2Xz7Yu2s+XYHYpyt7f9m7bR64CVFQe7d6dABLdXh8fHRsfPRocuT0iROjRzCw6uwb"
    "p15O37gX8Bg8CA9BkNZl89st89yNBNu4bVq/u/d5Yv6zaH6/g4FaMmIY5BtnkvHTydnRI6fPHk2cwHX6mJhBI2MNxwGjlu4+Mz19phoyX1y3TVUO"
    "HD81Pvrbs8fHf5+cPnXi9zCD6PKdOj0ue3QPO3pgVsX0sY5LsoqzvcX/PsB1CIaIIWrFvTplRKrEEOcMBUw6YBy025FION+aQSpbID8Esge8fT5B"
    "L4wRqbb3vh1WFIs2OhDuXHOGBslzCoq4atH34tJVmQ8W4RW8C5UB3YuPMJT7Ibz6MPI2innoaiHHiw3uiMvhntPk2SWx4RKH/o4FlkIOTImMvu3J"
    "6EZKKDGJ2LDZqYwCU7b3yywStJo8iodai+WqVArszkCQoriiLP0qBwI67iC02Za8yuBuxGBHgjEaXGSM+NTckdFOCPaIyH5YQtTXiJnbT3L9PBHD"
    "9Q6FUXIwAkvboeYI4H/D/ZQgwvP1VcIeOt/wAMpNn+EMaF55wcENZEpRqVvYNdQrBRGLbbRF/ySbAAoyy09eZGopCJQOamGpE0/YDwMEmnRn4FCD"
    "bGbNM5ggkrY7LKkJpVO8DonVZDUJ70/fvfZQbL+KmCloBxQAc1CgjzlRGsGYy9XysPaniyHTfAYl0Q4aSoEroLB4D3kYeEQvJTZrbJeJuaBloshR"
    "MXIPxouYMfFWR8PSetoO/HdFxPMU5CrONs9A/EBLrzUaKW8ixjtUk99NtRKjN9V4IdjCTRWceeaT3bzTqtXTJgVAD4HZq90Sd2jFfDfTcRSnLE9V"
    "2jtZmseepTuwWcN8vkVus4szDg06Ri/6nKLCrRENTEd/Cmzo7P3FFXL5awHXtx1LAmPCqTSObDkiCdwt6ihUtFyMRK2aQieD6fEn3rdHaM5lnSti"
    "Uqu6yE/m5LjYzrVOsRGp3TCkQHF5RAzOEJyejE+ZHQQ9egLLbqN6XD8XGKBbE0wP9Y5Rps+12plnoqnYgIzUHEpzuaF/rJk1qkGIKt8JxQO/S3kK"
    "XoTGLh8Im+LlAuXp+Fxir6C/8ZWIV1io3oufD4PmEyNGPRGH+04YoU8uIU+TfpiwDgw3F9nQ9x5VEozHxsMX8avoL5GOeb//huEZNlLDs20qWxPE"
    "upoD/a2cjm2adRUr8ChLGinEacDB3iV3rk2MpgOJV4yypGH/Qd4FmV2Fg6G5TfMwUnZFX7KL9om05ktbf4Y9Uwest1FbR6Jo38dcq6uDzvsZtOMk"
    "RQ7gOIeEHBJJ0lJH8dmHcA4FPcqzsBawmPlXTzSomG2RSKKZFu5CWmMDRnU6c+/gCarYZyUDB/PzE3S6iDjJng9122tQLoqT2EbGgyZS1tFLR13+"
    "QjCRQma3TbmuiLXwoiTucp62aRtn2asPnnisdc5z0Kn3LjWJE8djuUyPeqVm0fKV2vGVeGzvRXPTuV2MCU/+7Zy8SiENcQG4Upb9E64AnMjK4FKY"
    "UUR6DfEJRz+E2fnYuo0EJPY2QG9DQ15n9k/PYWnWMkWZga4JI0I0i5cSOgOlMRRbY005OzK7vR0cgNyg2tYcsvv+Enr/6VjhfMh3T+xHUu83T1xZ"
    "dcnbYsP7uYdxRV0jFX0LPXI65y+7hAY5QBK+6cktASff19npKSqEfP2x4up9ZJBHdH7UKPUI+wYvSjqt638bAyp6eER1lKs5B15CpX9hg8BN0loZ"
    "BbNGhMZwcA7lM+lkVk3eFP+qEdxBpWTK1qcKjO7uYghhA1F5Ds6FFvW+6ueh9b3ag/lpma1rieRJkCc6nMQMOh56ibYXbJPW5asMZPgu84W6Q/Ed"
    "TON9ND/REL8Vr8quQ7SRGHkjVN4uOEitEuJzDhvQCKAgn1BC5q5p+GO0yfnbhBaHsl2yJgnFW2xLj7Atu2mUz2I+kixSSyGTFbFynFhiQ/wN2eh6"
    "l0ijI0lWq4OiC+9TXXkKQ+g2OxzRtERCISwSw7agL4PmRb6DbeGW6AlAkJCdgEmhz0QnHMD95GUC+6GHOyOEalEWZ8hqdHFMO3J6SXjxVYDqwFbG"
    "keSdbtqgiOrs+NHDYxoqANd1Hkyd9ckyg2QQre2NfR+mSRmNmR9bBcCFi97EQoPeGaOvxKm+zZNAwnUjrxx4Y0aIBuKWWvbqyQ3lSaYaJefZLBtw"
    "JZnR/oEPtn+hoN8RjxDi9mAjFoJBlJwGW6j4yQK8A6W5PkE2DoUIE7bZBGrPLgr0hMGym1hbTI9wejBR6+nl0HIu2WVLPA/OxeXREem/b0PLOGjp"
    "kZtfDqgaZnq1LipoKlfamyaqWRZHgxeT6Tg8DHHzutgPDJXmNnfLU9ARqCuA5UGVpwGXVjCy7zjs9lHMIA/zm7IISik6AdCepRyAPnrSTAqMKLX1"
    "4oPkoEsCnsRZcT/iS+CUpyjkRjqBoo64ElU8SDAhvI3Z9WuEJIIckhAvp8ZSkPK39DZacD6wPjsOgEwThitj958XyxiBLYtGMmI0rgjAvhbn+RM5"
    "xzMmy7paP+90Wy6hMa7wuIcP4tOHXPgkZ2cE2Sfmd3zQRVdWsB8gViN4NNJ3KcDtzJF/42QLtk5B+QOzONQh4NbgBSF5YEH4G3ZRUVhEhT6KqRnQ"
    "o3M0/IAb9lQAkFzECYLemJWjgZQlnXFyNaIkGaaW8uXlDplCSUoOnh09c/rs+NHD44cPURba0L+8+poVvYAlMKcZRvdJ7hlTjZpTQZcQLNtUCyEG"
    "pAnfPu1RynCAHUHGSrGSFgxh2olEwYUClhcOl4yEKlAabIcQL6HHFbOrCTWbMXnsvZREj/wGG+9SkjpS9QcwRPwFnwFJ2T5VgJuBMYKLyixiBHAm"
    "bHB/sDOqbRzJof0OBQKi9jkOGzracxS0eLrDPO9Cfin9u1AxSkDa6KLLwSakmYGEbbGbjmQFwByy75vd+hi3z6KzWY8mxJS2cjrip8eS+nR6Phso"
    "pldelDAokI2/Bzvr3cFicjnaMWBuEO1ok9Va5841oEgTjI2UIjGMa5PCCH/FIetvnqT4PH9L2Sv778jpbJ+ViEWJ1A+IhfsRNw9z4QoqBj/2gz2g"
    "CHrpnwsdSgmq0N8qniMVThUmjz5mbwF4/Fcq/dzAjCT5kpdwnkNrFmxMFLb661zRpYRc1dvqpFfsgwpGCnBVzC//PpocBwShemcOBwBDnG7Vuo3M"
    "6RK0P/vZQ5n2O/5eRtE+gRWYVf4AnXGgfXEwHDxAodePotu722dr9YKxSBKexmLoFcXO+swD7YMChLCjcbsgK44b0usID/2Et/+H6HPAmRfJRHSa"
    "OOlpwxDcku/DgFBR/qODh9rmzOZdzIYYlCjdfgRoZQRwsxCDE1R7qNp+zFLNtnoZRcKIPETMNaAIP72YMq0P/mr+XL2dg9/g6q/mQWVARLe+pgp+"
    "GxJX7fvwB7eg4FOS2bTNZaEIXwC36imTnAI52HVS7KNiVPNYFKyuF+DmAKh0nPjj4rEhbTtH43EMHM9oEiAfvGrkoWNHktf+9Z/+OeFhHXFPHRqB"
    "8HQzsCTtGs7RrnfqGTuQ25kRJ5uRd958TWPMbIcuKTGuKTmITdaPB5mltmcONH4Lr4myp8RDCR2wC9Bs3l9RSbNeX6ucgUJKyKKcch6dceXA4bH6"
    "kaH/t7pr3W3sus6vcjD9M9NSZ+q0KVDNL9cYw27tJPAYCdo/A0qkLdYUyfIysiqomEtjJ7Ubw04KGAHixnkCjizOUBqJA/QJ4lfok3Sv215r7b0P"
    "RTlNgf6xE4s83OecfVmX73IXqSJtUYJhJQ4IWnEWP6zoU/pxI10ZHpnnJOlnGeks8Njq5sjicGn/b096u4zAvcVZxHoAKax2F09zUcdDVhch1nlR"
    "gMtegZCGVfM3IXn8IMQLYYRHAHKv/vujL6qjvd77eyFqOUIlRiDF/7I6opL4sZc9/C3W855ioIcH7ne6kNbJSMaAXguXreS/tW7cHUyxnhsOx8iP"
    "S9RFq5v7YWlB9bcF+L9Xt978weu3osQDHZ2vvdq5e89Q2dKjkJAWPa8KYtL4VkS2IlM2bPU/p/3kpEyZPsuZbGtHSdBdv6BozGuOGap7IqzrpCRg"
    "wn2kHwxRJ1uhPrUIL+d6r77Eu3IK2VBTqFmcLKK8uWly1GYNht9yKWGh4nI0KLglUx9b8VfocrPBznj4QXcgGoaUlEbWKzzQ2kiMIUXOIpV6oDDz"
    "AOr0g/5hXVAgS4AGhMdWiT2og+CiYlmaF8SAvCfrGjaP3mDGjFwk4iuA0q7bDdDhKAhgbvdzqq28tJhMwWX/BAgVjDPFCicutfCPcCpyfeFPmDQH"
    "khNY2hIMaUmOEKo95hLubYeDtTLXat3otsf9Hqyv0Xj4oEvF6W1NhEgTknrQom64KPaFY+3AEo23NRuKPyT1XAP60hLvZJPfjpdv5c2qBcsxNnQ9"
    "YNn81IwKua7TcRd4r+H87x4ASoBZM9gI5Bga6hrVcOcfQ1w/EQgbvtdYdE8VAZiTuMV9mwUq+H5G7IasrEvFtp9arf/V78/v0B7/bxAl0a5vxa6h"
    "0k5lQSzAhLHza5wSdDbcZbv/PkQNe/u0SWohPeoCU4SHAw9H0c9igRx2Pgins4usL3aTKABxDs70KbsG5yBj9CWdX/kUfY/QgtKhPQq7696wcxwT"
    "QFkiE+WV4gFMpewXWEb0whfaJypcLFH9MNeE0cAzbhA0HoH8w3BWjva6H46QqHDziP/XcTgUaEFwyzIeVbQMSZPXz5OVEbOxQjZUpJX7pCoSTsYo"
    "5uZqwRyQhXl7yuWMZjnr9LBy47ei4bI8l4QJXakAf0mLtpEf2KAkLY+Pbn6bFqowdeF/6szGbYPuPr/3zW5SHijyN+NvmtdBkP6kjZT1IC8ZYXmW"
    "LhkvEdxwy1jrDSfmtNc3K/XrDcSxC0VaxZXHFYm7LpxOVWfY5VpAezw+bEpYiG8Bc4oYlmvuqKFlzWnGNaYb1mGgLB5OMfz3zcmtEHHSOXFsXjqU"
    "ZcLWJPs3b+/4J/ux8F3Y6Y+ruOnDbHF6+rAT0C+2skPE6Ypv6zj+63l5T//uc8LdQMOJkZ0uuFfj/UVpMXpY4ymH590BbHUYGVCiTZE85tmtagfy"
    "hfAn+rcqjxUvgv3fSz6VSlejmmXknsSrytC2Absxwx6oJlaykwuVWQK+OyY0i5Wrfjs8Ioxy5YrENzcKzGm4x60IFxATd9SdRquNIrzCa/n92R2c"
    "/E1xY8PWN5caT80SVdQkVwGF81yK10knZAplojAnApq9K6VmUkXNd7kqTwcTynMNupMGWRgq4kumFiEtquURZgALseDGMAfFcsT8+oQ/AaMmOdeL"
    "isj13jRiUaMrRWrxEmmwIk0YIp5uCCUO8a4KGhKZAYzKSsRrYKj5DKfEN/YVwAP7W+5QbfKoXbhDuRvH+agVQ0I8EI/uDwGyFp502JG6CJuggKM3"
    "xU/S869dvSHPVFkDfCkE13mS/6lVEjNhjbjgvKXuBmyOwbiitJ9eFpOJr0E1ZdI+aWp4UjA5Ue0YVUTqSdVWOVasYRrJTRXLAl66c+Yj5NLFtMDZ"
    "x+TqjguWD2mQoXEgTUH7K6saVP7Ha9GFG8jSFGGHF4zUxM+z4JfyLDZCHbLVEAWc7UFRkFbyGlEPe+ZgEW8MD5IdIT4DtbqZ1FL0OS8ucAX1U6HD"
    "bcY1hyoTsUXi0gC+gG57N2pZyjwzzMHJ8L3pQXvctWrVCaChlTKuRVrXLvUzt16+/UWr0nzvG0ZiX0juiUL6rD9tONunghCOhEQ37/T61gvqNb0X"
    "sSUQPypVXX7sFJ3cdbG00IvCC7QYReZUJAAQtCZC//qqFC9uuKdLz5rPlU0NCK2hJETOA7uscy4ja+mbBfZqcaCpIUEyNnVbmMfWo/T/CS3lzvhl"
    "ORT4uYgkr7tLbMUUPDyK1hxphpx1I67iyxV4cm2lx5V/77pEuQ1ZcXitlXXMst0uk/YViHJ/APXj/4KVkbzTA7V+K5itUK8kd4R79UqM/hqKoNF9"
    "88j8aLC3DpefkCE+g2jpUkXbU5bfhsSDliHMCI5eqBw5jn5DAgIHEFcgybE16viLJlM6ZT2+qNC/lDp5DsHH9sKD3ng4QB2TjXBiUiLhQFiWIO6V"
    "/D4p7m0PlLTe1V/JCXyyLzIphN4ScvJ9KpwBTKkxJyuubtCY+99Qjbuu9JtpwYVkekZdtF/FIihupOfFTB+Bkb5bKg3OQ4BFmAtTNo4AWQLCeYYl"
    "/u6kbqyNrKLZw5zb9KeeYrcux2/FThBh7k9cXErQhbyKgTrhYbHFFhJJEp2nJnIXDRf49kkrkYURiL1BBDSKT0aCfQxR7ZPFJ+irOvELFPTEEWKM"
    "2XCDF/QgaPUWu+MfMTT1tcQPbtfYcIjFWdNTFJHShpkh7rCCcT4AV7PelEo9HMqU5oQV9t7kLryXbMEPzx98kdFgcqOlGHAw9w5eFFi1we4KDnAh"
    "URoNQ4YXMrpwTljWsYstvop0nU/Q6U220nCJbPtfUIodcwqZ1Fntiaw5IU9BBSe/O36Fd0vb1TONZhst0TDiDHFLO5YG9tEbeW94MMEX1hm3Dwaa"
    "INkM4XdAf5R45KUySqjyfSm5aTqcZSpozSE6bbgrZ3SGMGhX4Jf8wio+9LsPupELxDcQywpcPcDDlLoml2sM7OAwiUWCvM6c3w4+wv0ubKXwT7IN"
    "6x9W9J+8WxhtXx54tGIDTfp8UacpfsZYVF02WVS9F71TvDNLLBq3R6P+obvEUiYWrAsMiqiWrc+QpoMRhJAAKSYB4T9PuuQPh2p08efgqyBAVx1A"
    "myvMM8kSwrcP4IKR5tLpTUb99iH5f2JINqnFLalonMH62c4a9Cp9iSSdtbmkprPRi46p8nNTCEywOLDzR06FvVSagyxk7fNIlN2zcksWq2ankV4R"
    "lWs/xamndc3PSCfhNZNmUpdzQo/VO/QBTanfkWysxTJiLDAXhzKAelvV6QIDYkzvgQWkffaaMuAJlPTYbgcoSOLJEnOB0Mwzz156HeFZWvacU4bL"
    "Ko/6/BZ0MKMeXxV3/1Ozpy9JOEDmdRatQIW6bdzswu4+60/BDEDn8Q42Wrr99yrYdnb6PVCoN8ynMBpWopjJtF1FuaMFBfKwuSQayw0naUUocwUT"
    "lm30GLz5nOCPBKaEo+0O12x5CyOKzlOqdlwqazP6AtHBt7RA+3UUqpVSAeecb4ritgI6KWdx0sKGFZs7EavxW9QjXkN5bZa+SMrCGLmW0En7alK3"
    "IVKoKF9vj00qvQt0SUKC3hjJ6NmJ1OREFPHjQqcqAIyyRlVOXc9K3oVe3QgGfSyD17cj5XPuE+RD/7J0EFZyvYLvTBhxrMl7KkA6KBZW/a7yGO5E"
    "UH0OKHX9kaUymgZ+DbHq6wx+jctDnoSvk69WQXASN5Lc+T3LvM5sT/RbaNOTHmKLpEfXorNAYMzC5WtYx46zwuu3m9j5xXSi0Xp8E1FrnytInSxJ"
    "B1LHcif4XdD6NuVrIYrbwZT54Yl5TdpxSmXb05YNtmv6vcEHESvZsW9pu1or/k8qrRFEzZXDMIf+HTXay75AqZA8AqirvazFEJUcQGYW2vDYGqCG"
    "tZ9FfsKcuDMf8VM2xWhRyf+qHoUJOBb2x5PXGA96oGvgTQCuwtWR5D5IDUOFgVN+VcM4KZqLuzt9t5ECXmitwDOHYvuxr723qqPZQOrsx1dV4fkK"
    "8riLINDIGHcl+eR38Arry+45Ptx0Ltd1HNassdiImMz299vjw2stMka0nEotSP+qnqvwGxogbu20Jyxut0a0vWEurMpY3rV4PC7ZR9HRRQPyhqA2"
    "GGk44REdqbmLiSerQlFpYg9NvVIqOdIQnT7K63AXRMbh+6D/q7DsQjGuVZGHM/QupOKW6f9dbFjimtNRdq0nQmGauDxxIcdUef6ID6bAznopFfKX"
    "LnO54HuutFREmqEkFpqWlWywG1K5cZc2YwzMtIrTp8aUOaeaAw/FZeJWK8IfkBaIUkUESX+MG9ULC+J1xwyPjko0ZCZPllu0y0L0TIHGHUliZehU"
    "Rmg7Dhwx4MU2vlhrwoMtcZlLpPg/afJlc7daFqHFNwV9pB93x50em/nidU5xW3t84xggFu0OEBeObvTbYNrEcHxsOQOI/wncAJFniFP2D2/+qAYd"
    "5hNqaIuG8DN85/DJH999583X/77e3e+oFhi/gccRCLyoYqpH6Zr3Ezvjn/kiBNa7P7x3+63eYPahLz3RVUJYwb832UPECEAcyazqN1Ek/UfUfPiL"
    "+pVX/gwm6+74cDQdhvx8tHdYYWr5VGXyF4SsUaWiAkeiBtnnpcrOrE9YiTOqOMZzsky2f66phnbfBEeZLVayKmtSP5iOZyrU8J9O7I1e3L13X33n"
    "3ftv3H3nbj39cOqVcHBPf+Pdt9/acpz6BtqgnwNqiEe//IQKKN5EEZ4OSBzdtMYI2WwAwCvnXDCxsRxza1sNLUDvGKB77Llpxs9fNko+NeiAk6AJ"
    "beAy3V7KCBXAwqODX2Ixtq9Kvl2qb1aU64IQ4lTRfNVNM1azV0aqR2q1wRC/Mv8B9ld8FDvtzn0e5Bfuxv7qL0EofMGYsJBphXNszjBF7veSoyxs"
    "HSe4eNRm5ymOm6AYp4Sn5Y5ptJyLwuOw2dc8kn/ujcQa/Km8CNqVTKvfSJmXlrcW1HCreYlhD+8YyZyEn52IJ3dqv5cKDmUyfvD4Zuym2WiJSe/y"
    "5RXXDrPLbI5pSHqO56P2eIrlEdjVVB+GDCQ+18qJ7TpjDhyu8il8l+JY2Sji0/gNRfQEqVsxeNyq9PK88zdWg0w/DxeXA+0Veb2OjlA7KLgCw/N2"
    "AeXV76v9tnFhL2w0kdvlbBDxSsPZdDSb0tmTjIAtj02A8Yso2svN4y0qiW79KexwVeS7XBSNKlHEW8TMqn+5Hf26t6yo1uQ234ClNiyLj6hxgDXt"
    "K/fDsSrGPIXCGnmHNDGgsGUzm3TFf12PWdxlpKQNWYuj3SERD9/UilRpe9MrrSj7vf2QVd73n/3z7cIC+yjHoWrceCbsi7r63rZzyUCILomhwGz8"
    "mdEFNQjDrfA60YijVTU0nOL7y65FkbobL2wql/kiSWOJbz+tq1eye52Xae74SMfj4bhhBboHbFegDgpDCNwx/XGt0tgmXSwoX1CDpd15AGuwI1AJ"
    "FxxZrfXkFW4XtE43U4EvCcJWAuD1IzyT7Iiampab3WxqhjvTRR1mwV63P6q908UcO055XNJkOVZZnJcgE+4gpOvevbesj06R6fkQj3qx8EkWAe/O"
    "sMcSqhMEziaTfgUWetk0iuq4XlUkRodJEIEH3jRkH+3+cICL/z9YzZpj2XL27kIUiXs2jmrzUIbyp9NMx/ebgjoZqSxyxUWdSlR7Wo54ggLdTvZp"
    "mzXEiDzx5ZJUJHJ+cj3cM3MhEgkcvD8LOdr93iDKXfn4SatEDkp2WrG807n4ORn1D9wAIkbpy/Io09OfTV0eoTzWMvz5cePzPXOxBF0IOZskqM/n"
    "9mdVpp9EDfMXGGszvp7n8hNC2EdFTGjGQwnd9LY4Dr4fNpXebuwBucm0WhMfN8Ld8YVCVMr3S1Hq55QONMwlExzyM3LNPYPHo1O2O5KY9Gsf/Aij"
    "MQk+1ejK8RPCG8L4TG3ExSVbhEaXEsPonpNAZWK+bENbvkgeOTbcEZ3FxYCI3gIt5+hfcC4xmp869qrVtQylMzwBRDWmWLxIvV+KnGVaTXMiTwrB"
    "YxnZS9rMEKw0LixK4KWYe789JbYPoVU+KSj8NAh3l6RiyByPmSCtFKmciXDTDZyIfDpDuOKxwjtGghEuWxe4rgkC+Kzcf9kOZGc8PJiQrgQx/k2V"
    "YYVKGiShAnNoS/bN7UoUNWE+4Gzcm05Hk+3bt0d7vcleJ4xzPDys3+9N92Y7dW+oMfBtOm5v487ylJ04n9MLreh4TTI+n3p/batSqbH9MmOXtiIv"
    "ggAX/xpN3AvQSJInecy0uMYjnxqg9JBMANTYY0tGySGFhmHlAhBilg4G/WG7YxEoczrLoyDZVhoItKwFnyuupzeSIc/DJ6wa2tOm+UARwrZWmubx"
    "RBI+Hz7FE5WVKgYDsO/KvOGpsjvcd1PITJxxt99tT0D2wO5z6ZndVAzEHRmPK/qciQZu/qQ3CI96ciuJ+p/kQUasBFY3sWzYqrBueIsofbtD2E/x"
    "D9vqDoKbKPGzL6i38ThFUWmEZpKr6zxL1hcTdTFBIV0Kuf0ZQ3DzwhazXvn0eYznDzvMYxH3kj9CNnDLmBzibz/kChN8jIx6MNV/Hhksv8OfIssl"
    "ZORtVx+2p9NxtdUBTNZ+DWi8bv1Ps/a4DXzZLjOVuJB23nyknenBF7b0Y0hAR30k6x3deDsjVyZZcbj23c73vv/9V/56vVUMH1HMi51LKuBgMRhH"
    "WPoax47i741VutIehHlIUS7cuCGlOBfHv4NZ97p3uP91abNrQEkIR/FCoSnczWhQ/8wYp2GXBGzbU2KSpYHOwoFvLjFUeIKWg4sUTcRfUDEdZV7y"
    "HeVC2HnPRpcSqTDH5ioDo22uV0ryzNXR3efzKvdt59RqZdHFvrNHt/F33UMUxRWi5/+TOLfB0O3XV+fsD1VhSRLCUys57qW/Ddtr0apsFzx2iaW4"
    "ATl0ZrWB8AxeLQbNjmsqm1YNyNUSlYwkhi/p5Z84t0JRPVv6ag/2wXR6XJronWhN9MdaFYeByCJSVyR/bP3s46Ro2qRSswXwIktNXEwzj5rIyKV2"
    "S0X+Yh8sQifXL+m0jeMXtR09wXMJrUC3y6DZrF+qDJGrjEMNkZUbC0VCbErMR1c1KIdtjtaA3q24zyfe117DCUbKCQgz0GXQmifc8Zz0pdvK/EXC"
    "B09YxOHCfjwMNbkIxe8avtE6dYlE+OKVicS6lSE4548taG1TP0JeQ770psPx+++Z+OIZv016oJ4rumqglm/KA8piXsz7HqXkylotMxscMk0BoCy1"
    "t0FyWNzV0hIZ3AzLeYeTpby/qZGTq98WfaWusRk2v10L+eFfqNgrz4t3ZvkuPNm3GXlvj/dVAfbudu7oL16R1BFLQUlEjPMDrEBcCrzG52VTZ5f0"
    "VbN2qxz9+tsViZVuvHqL3V6KJh6iEYROgDxtfxs8UHsTD2KBtmPcsW2VwgNAipDqXJZvW/fpR9YhRSH5pDWSXdOEYTZ64rl7TuKoTcPLG115EJYB"
    "ADiUnbvs72PtCkTrD/j0HRFfLoJespuQGPyFbDXJgcnIJZV2psFI/0WT8cY7do0B6tE9KlrSVEVq92J9qaLUTInlPUCmSXlPZwCVihLLpOVVYPwX"
    "sfQf/bWfE38PIwHy3iAQ6YgKj19iAYEim7hULqhyjtBI1QuiG4GoZJm4ZCenaAnhlJuvagiFfqvHx8f/AxzDTng="
)
# END GENERATED VERIFIER LANGUAGES
VERIFIER_LANGUAGES = json.loads(zlib.decompress(base64.b64decode(VERIFIER_LANGUAGE_DATA)))
SAY = {code: entry["words"] for code, entry in VERIFIER_LANGUAGES.items()}


WINDOW_WORDS = {"updates_diverted": "Updates went to another session",
                "session_revoked_externally": "Session revoked externally"}
KINDS = {"evidence": "Evidence archive", "chat": "Chat export", "account": "Account export",
         "account_disclosure": "Account disclosure", "witness": "Witness journal",
         "dossier": "People profiles", "proof": "Public proof", "report": "Sealed report",
         "history": "History report", "handover": "Handover extract", "selection": "Viewer selection",
         "distributed": "Distributed acquisition", "board": "Case Board", "attestation": "Collector attestation",
         "live": "Live chat export"}
CONSOLE_LIST_LIMIT = 10


def utc_stamp(value):
    match = re.fullmatch(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)(?:\.\d+)?(?:Z|\+00:00)", str(value))
    return match[1] + " " + match[2] + " UTC" if match else str(value)


def duration_text(seconds):
    seconds = int(seconds)
    return "%d:%02d:%02d" % (seconds // 3600, seconds % 3600 // 60, seconds % 60)


def verifier_language(value):
    value = (value or "").strip().lower().replace("_", "-").split(".")[0]
    known = {code.lower(): code for code in VERIFIER_LANGUAGES}
    if value in known:
        return known[value]
    if value.startswith("zh-") and any(part in ("hant", "tw", "hk", "mo") for part in value.split("-")[1:]):
        return "zh-Hant"
    windows = {"english": "en", "russian": "ru", "ukrainian": "uk", "spanish": "es",
               "portuguese": "pt", "turkish": "tr", "arabic": "ar", "persian": "fa", "urdu": "ur",
               "hindi": "hi", "indonesian": "id", "vietnamese": "vi", "chinese": "zh", "french": "fr",
               "german": "de", "italian": "it", "uzbek": "uz", "korean": "ko", "chinese (traditional)": "zh-Hant",
               "malay": "ms", "polish": "pl", "japanese": "ja", "thai": "th", "hebrew": "he", "bengali": "bn"}
    base = value.split("-")[0]
    return known.get(base) or windows.get(base)


def console_language(choice=None):
    if choice and choice != "auto":
        selected = verifier_language(choice)
        if selected is None:
            raise ValueError("Unsupported verifier language: " + str(choice))
        return selected
    value = next((os.environ[name] for name in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(name)), "")
    if not value:
        import locale
        value = locale.getlocale()[0] or ""
    return verifier_language(value) or "en"


def choose_verifier_language(default):
    codes = tuple(VERIFIER_LANGUAGES)
    print("\n" + " / ".join(VERIFIER_LANGUAGES[c]["words"]["Language"] for c in ("en", "zh", "ar", "ru")))
    for index, code in enumerate(codes, 1):
        print(str(index).rjust(2) + ". " + VERIFIER_LANGUAGES[code]["name"] + " [" + code + "]")
    while True:
        entered = input("[" + VERIFIER_LANGUAGES[default]["name"] + "] > ").strip()
        if not entered:
            return default
        if entered.isascii() and entered.isdigit() and 1 <= int(entered) <= len(codes):
            return codes[int(entered) - 1]
        selected = verifier_language(entered)
        if selected:
            return selected
        print(reader_message("language_invalid", default))


def enable_ansi(stream):
    if os.name != "nt":
        return True
    try:
        import ctypes
        import msvcrt
        kernel = ctypes.windll.kernel32
        handle, mode = msvcrt.get_osfhandle(stream.fileno()), ctypes.c_uint32()
        return bool(kernel.GetConsoleMode(handle, ctypes.byref(mode))
                    and kernel.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def reader_message(key, lang):
    return VERIFIER_LANGUAGES[lang]["reader"][key]


class Console:
    WIDTH = 66
    STYLES = {"ok": "1;32", "bad": "1;31", "warn": "1;33", "dim": "2", "bold": "1", "accent": "1;38;5;75",
              "okbar": "1;97;42", "badbar": "1;97;41", "warnbar": "1;30;43"}

    def __init__(self, stream, lang="en", color=True, explain=False):
        self.stream, self.words, self.lang = stream, SAY[lang], lang
        self.explain_enabled = explain
        try:
            "✔✘⚠◷•─│╭╮╰╯█⠋".encode(stream.encoding or "ascii")
            self.glyph = dict(ok="✔", bad="✘", warn="!", wait="◷", dot="•", h="─", v="│", tl="╭", tr="╮",
                              bl="╰", br="╯", block="██", spin="⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
        except (LookupError, UnicodeEncodeError):
            self.glyph = dict(ok="+", bad="x", warn="!", wait="~", dot="*", h="-", v="|", tl="+", tr="+",
                              bl="+", br="+", block="##", spin="|/-\\")
        self.color = color and enable_ansi(stream)

    def t(self, text, **values):
        text = self.words.get(text, text)
        for name, value in values.items():
            text = text.replace("{" + name + "}", str(value))
        return text

    def paint(self, text, style):
        text = safe_text(text)
        if not self.color or not style:
            return text
        if not hasattr(self, "_paints"):
            self._paints = {}
        token = "TGWSTYLE" + os.urandom(16).hex()
        self._paints[token + "B"] = "\033[" + self.STYLES[style] + "m"
        self._paints[token + "E"] = "\033[0m"
        return token + "B" + text + token + "E"

    def say(self, text=""):
        text = safe_text(text)
        for token, sequence in getattr(self, "_paints", {}).items():
            text = text.replace(token, sequence)
        self.stream.write(text + "\n")

    def number(self, value):
        return format(value, ",").replace(",", " " if self.lang != "en" else ",") if type(value) is int else str(value)

    def banner(self, title=None, tagline=None):
        g, inner = self.glyph, self.WIDTH - 4
        title, brand = title or self.t("TgWitness verifier"), "PhishDestroy"
        tagline = tagline or self.t("Signed Telegram evidence · Ed25519 · SHA-256")
        self.say()
        self.say("  " + self.paint(g["tl"] + g["h"] * inner + g["tr"], "accent"))
        self.say("  " + self.paint(g["v"], "accent") + "  " + self.paint(title, "bold")
                 + " " * max(1, inner - 4 - len(title) - len(brand)) + self.paint(brand, "dim") + "  "
                 + self.paint(g["v"], "accent"))
        self.say("  " + self.paint(g["v"], "accent") + "  " + self.paint(tagline[:inner - 4], "dim")
                 + " " * max(0, inner - 2 - len(tagline[:inner - 4])) + self.paint(g["v"], "accent"))
        self.say("  " + self.paint(g["bl"] + g["h"] * inner + g["br"], "accent"))
        self.say()

    def field(self, label, value):
        self.say("  " + self.paint(self.t(label).ljust(10), "dim") + " " + value)

    def heading(self, label):
        text = self.t(label).upper()
        self.say()
        self.say("  " + self.paint(text, "accent") + " " + self.paint(self.glyph["h"] * (self.WIDTH - 3 - len(text)), "dim"))

    def check(self, state, label, detail=""):
        mark = {"ok": ("ok", "ok"), "bad": ("bad", "bad"), "warn": ("warn", "warn"), "wait": ("wait", "warn"),
                "none": ("dot", "dim")}[state]
        detail = self.t(detail)
        self.say("  " + self.paint(self.glyph[mark[0]], mark[1]) + " " + self.t(label))
        if detail:
            self.say("    " + (self.paint(detail, "dim") if state == "none" else detail))
        if state != "none":
            self.explain(label)

    def explain(self, label):
        meanings = VERIFIER_LANGUAGES[self.lang]["explain"]
        if self.explain_enabled and label in meanings:
            import textwrap
            lines = ([meanings[label]] if self.lang in ("zh", "zh-Hant", "ja", "th", "hi", "bn", "ar", "fa", "ur", "he")
                     else textwrap.wrap(meanings[label], self.WIDTH - 4))
            for line in lines:
                self.say("    " + self.paint(line, "dim"))

    def signer(self, value):
        if not value:
            return
        groups = [value[i:i + 4] for i in range(0, 64, 4)]
        self.field("Signer", self.paint(" ".join(groups[:8]), "bold"))
        self.say("  " + " " * 11 + self.paint(" ".join(groups[8:]), "bold"))
        if self.color:
            import colorsys
            blocks = ""
            for hue, saturation, lightness in fingerprint_colors(value):
                r, g, b = colorsys.hls_to_rgb(hue / 360, lightness / 100, saturation / 100)
                code = 16 + 36 * round(r * 5) + 6 * round(g * 5) + round(b * 5)
                blocks += "\033[38;5;" + str(code) + "m" + self.glyph["block"]
            self.say("  " + " " * 11 + blocks + "\033[0m")

    def verdict(self, ok, reason="", evidence=None):
        evidence = evidence or {}
        state = "bad" if not ok else "ok" if evidence.get("minimum_met") else "warn"
        if not ok:
            label = self.t("VERIFICATION FAILED")
        elif evidence.get("minimum_met"):
            label = self.t("MINIMUM FOR EVIDENCE MET · ATTESTED COLLECTION RUN" if evidence["profile"] == "attested"
                           else "MINIMUM FOR EVIDENCE MET")
        elif evidence.get("bound_through"):
            label = self.t("MINIMUM MET UP TO RECORD {through} OF {total}", through=self.number(evidence["bound_through"]),
                           total=self.number(evidence["records"]))
        else:
            label = self.t("INTEGRITY ONLY · MINIMUM FOR EVIDENCE NOT MET")
        text = " " + self.glyph[state] + "  " + label + " "
        width = sum(0 if unicodedata.category(c) in ("Mn", "Me", "Cf") else 2 if unicodedata.east_asian_width(c) in "WF" else 1
                    for c in text)
        inner = max(self.WIDTH - 4, width)
        self.say()
        if self.color:
            self.say("  " + self.paint(text + " " * (inner + 2 - width), state + "bar"))
        else:
            self.say("  " + self.glyph["tl"] + self.glyph["h"] * inner + self.glyph["tr"])
            self.say("  " + self.glyph["v"] + text + " " * (inner - width) + self.glyph["v"])
            self.say("  " + self.glyph["bl"] + self.glyph["h"] * inner + self.glyph["br"])
        if reason:
            self.say("  " + self.paint(reason, "bad"))

    def spinner(self):
        return Spinner(sys.stderr, self.t("Checking signatures, hashes and the record chain"), self.glyph["spin"])

    def failure(self, path, exc):
        self.field("File", safe_text(path))
        message = failure_detail(exc)
        label = ("Key mismatch" if "fingerprint" in message.lower() else
                 "File changed" if "File hash mismatch" in message or "ZIP changed during" in message else
                 "Signature mismatch" if isinstance(exc, InvalidSignature) else None)
        self.verdict(False, self.t(label) if label else reader_message("error", self.lang))
        self.field("Technical details", type(exc).__name__ + ": " + message)
        self.say()

    def case(self, case):
        shown = [(label, case.get(key)) for label, key in (("Title", "title"), ("Case ID", "id"),
                 ("Examiner", "examiner"), ("Organization", "organization")) if case.get(key)]
        if shown:
            self.heading("Case")
            for label, value in shown:
                self.say("  " + self.paint(self.t(label).ljust(14), "dim") + " " + str(value))

    def seal(self, result, name):
        seal = result.get("report_seal")
        if seal:
            self.check("ok", "Report seal", self.t("{name} · intact · language {lang}", name=name, lang=seal["language"]))
        else:
            self.check("none", "Report seal", self.t("not present (older export)"))
        if result.get("sha256sums"):
            self.check("ok", "SHA256SUMS", self.t("matches the signed manifest"))
        else:
            self.check("none", "SHA256SUMS", self.t("not present (older export)"))

    def timestamps(self, anchors, records=None):
        self.heading("Timestamps")
        self.explain("Timestamps")
        if records:
            for state, label, detail, notes in ers_lines(records, self.t):
                self.check(state, label, detail)
                for text in notes:
                    self.say("    " + self.paint(text, "dim"))
        if not anchors and records:
            return
        if not anchors:
            self.say("  " + self.paint(self.t("No independent timestamps: times come from the collector's clock."), "dim"))
            return
        # One entry for each service: a long journal carries a proof from every service at every checkpoint.
        groups = {}
        for anchor in anchors:
            groups.setdefault((anchor.get("kind") == "rfc3161", anchor["service"]), []).append(anchor)
        shown = lambda value: value.replace("T", " ").replace("Z", " UTC").replace("+00:00", " UTC")
        note = lambda text: self.say("    " + self.paint(text, "dim"))
        for (rfc, service), items in groups.items():
            numbers = sorted(int(item["checkpoint"][11:-5]) for item in items if item["checkpoint"][11:-5].isdigit())
            if len(numbers) != len(items):
                point = ", ".join(sorted({item["checkpoint"] for item in items})[:3])
            elif len(items) == 1:
                point = self.t("checkpoint #{n}", n=self.number(numbers[0]))
            else:
                point = self.t("checkpoints: {n} (#{first}–#{last})", n=self.number(len(items)),
                               first=self.number(numbers[0]), last=self.number(numbers[-1]))
            if rfc:
                checked = sum(item.get("signature", "").startswith("checked") for item in items)
                times = sorted(item["time"] for item in items if item.get("time"))
                span = "?" if not times else shown(times[0]) + (" – " + shown(times[-1]) if times[-1] != times[0] else "")
                self.check("ok" if checked == len(items) else "warn", "RFC 3161 · " + service, point + " · " + span)
                unmatched = sum(item.get("signature", "").startswith("no matching root") for item in items)
                if unmatched == len(items):
                    note(self.t("signature not checked: no matching root in --tsa-ca"))
                elif checked in (0, len(items)):
                    note(self.t("signature chained to your root" if checked else "signature not checked: add --tsa-ca"))
                else:
                    note(self.t("signature chained to your root") + ": " + self.number(checked) + " / " + self.number(len(items)))
                found = [item.get("revocation") or {} for item in items]
                good = [item for item in found if item.get("status") == "good"]
                if good:
                    latest = max(good, key=lambda item: item["as_of"])
                    note(self.t("signing certificate not revoked as of {time} ({source})", source=latest["source"],
                                time=shown(latest["as_of"])))
                if any(item.get("status") not in (None, "good", "revoked_after", "failed") for item in found):
                    note(self.t("revocation not checked (no OCSP/CRL in the archive)"))
                references = sorted({item["certificate_reference"] for item in items if item.get("certificate_reference")})
                if references:
                    note(self.t("Signing certificate reference") + ": " + ", ".join(references))
                warnings = [self.t("signing certificate revoked at {time}, after the time stamp ({source})",
                                   source=item["source"], time=shown(item["revoked_at"]))
                            for item in found if item.get("status") == "revoked_after"]
                warnings += [self.t("revocation check failed: {reason}", reason=item["error"])
                             for item in found if item.get("status") == "failed"]
                warnings += [self.t(warning) for item in items for warning in item.get("warnings") or []]
                for warning in dict.fromkeys(warnings):
                    self.check("warn", "Timestamp warning", warning)
            else:
                states = {}
                for item in items:
                    states.setdefault(item.get("status"), []).append(item)
                state = "ok" if set(states) == {"confirmed"} else "wait" if set(states) == {"pending"} else "warn"
                self.check(state, "OpenTimestamps · " + service, point)
                for status, members in states.items():
                    detail = self.t({"pending": "pending: run ots upgrade, then ots verify", "confirmed": "Confirmed",
                                     "bitcoin-unverified": "Bitcoin attestation present; run ots verify"}.get(
                                         status, "unknown attestation type; no verified Bitcoin timestamp"))
                    if status == "confirmed":
                        times = sorted(item["time"] for item in members if item.get("time"))
                        detail += " · Bitcoin" + (" · " + shown(times[0]) + (" – " + shown(times[-1]) if times[-1] != times[0] else "")
                                                  if times else "")
                    note(detail + (": " + self.number(len(members)) if len(items) > 1 else ""))

    def lines(self, label, lines, limit=8):
        if not lines:
            return
        self.heading(label)
        self.explain(label)
        for line in lines[:limit]:
            self.say("  " + self.paint(self.glyph["dot"], "dim") + " " + self.t(line))
        if len(lines) > limit:
            self.say("  " + self.paint(self.t("… and {n} more", n=len(lines) - limit), "dim"))

    def coverage(self, coverage):
        self.heading("Coverage")
        self.explain("Coverage")
        periods, gaps = coverage["continuous"], coverage["gaps"]
        self.check("none", "Observation periods", self.number(len(periods)) if periods else "No observation period recorded.")
        # The full lists are in coverage.json and in the JSON answer; a long journal would bury the verdict here.
        for period in periods[:CONSOLE_LIST_LIMIT]:
            self.say("    " + utc_stamp(period["from"]) + " → " + utc_stamp(period["to"]) + " · "
                     + self.t("Duration") + ": " + duration_text(period["seconds"]))
        if len(periods) > CONSOLE_LIST_LIMIT:
            self.say("    " + self.paint(self.t("… and {n} more", n=len(periods) - CONSOLE_LIST_LIMIT), "dim"))
        self.check("warn" if gaps else "none", "Observation gaps", self.number(len(gaps)))
        for gap in gaps[:CONSOLE_LIST_LIMIT]:
            self.say("    " + utc_stamp(gap["from"]) + " → " + utc_stamp(gap["to"]) + " · "
                     + self.t("Reason") + ": " + self.coverage_reason(str(gap["reason"])))
        if len(gaps) > CONSOLE_LIST_LIMIT:
            self.say("    " + self.paint(self.t("… and {n} more", n=len(gaps) - CONSOLE_LIST_LIMIT), "dim"))
        for window in coverage.get("session_windows") or []:
            self.check("warn", WINDOW_WORDS.get(window["reason"], str(window["reason"])),
                       utc_stamp(window["from"]) + " → " + utc_stamp(window["to"])
                       + (" · " + self.t("open at the last record") if window.get("not_resumed_by_last_record") else ""))
        session = coverage.get("session") or {}
        starts = {}
        for item in session.get("sessions_at_start") or []:
            starts.setdefault(item.get("others"), []).append(str(item["at"]))
        for others, times in starts.items():
            self.check("warn" if others else "none", "Other sessions at start",
                       ("?" if others is None else self.number(others)) + " · " + utc_stamp(times[0])
                       + (" → " + utc_stamp(times[-1]) + " · ×" + self.number(len(times)) if len(times) > 1 else ""))
        if session.get("sessions_added"):
            self.check("warn", "Sessions added during observation",
                       self.number(sum(item["added"] for item in session["sessions_added"]))
                       + " · " + utc_stamp(session["sessions_added"][0]["at"]))
        groups, other, unlabelled, captures, sealed = source_counts(coverage)
        parts = [self.t(label) + " " + self.number(sum(count for _, count in found)) for label, found in groups]
        parts += [name + " " + self.number(count) for name, count in other]
        parts += [self.t("no source label") + " " + self.number(unlabelled)] if unlabelled else []
        parts += [self.t("inside a sealed run") + " " + self.number(sealed)] if sealed else []
        parts += [self.t("recorder captures") + " " + self.number(captures)] if captures else []
        if parts:
            self.check("none", "Records by source", " · ".join(parts))
        for chat in coverage["unobserved_ids"]:
            if chat["not_observed"]:
                self.check("warn", "Numbers not observed", str(chat.get("title") or chat["chat_id"]) + ": "
                           + str(chat["not_observed"]) + " · ID " + str(chat["observed_from"]) + "–" + str(chat["observed_to"]))
        summary = coverage.get("gap_summary") or {}
        account = summary.get("account") if summary.get("status") == "on" else None
        if account:
            if account.get("status") == "applicable":
                self.check("warn" if account["missing"] else "none", "Account", self.t("Numbers not observed")
                           + ": " + str(account["missing"]) + " · ID " + str(account["observed_from"]) + "–" + str(account["observed_to"]))
            else:
                self.check("none", "Account", self.t("Not checked") + " · " + self.t(str(account.get("reason") or "")))

    def coverage_reason(self, text):
        mapping = {"observation restarted": "Observation started", "observation paused by the operator": "Paused",
                   "collector process stopped": "Stopped", "collector process ended without an orderly stop": "Interrupted",
                   "collector error: capture may be incomplete": "Error", "connection to Telegram closed": "Disconnected",
                   "connection to Telegram lost": "Disconnected", "observation could not resume after a restart": "Interrupted",
                   **{SESSION_NOTES[reason]: word for reason, word in WINDOW_WORDS.items()}}
        if text in mapping:
            return self.t(mapping[text])
        if text.startswith("no capture heartbeat for "):
            minutes = re.search(r"for (\d+) min", text)
            return self.t("Interrupted") + (" · " + minutes[1] + " min" if minutes else "")
        if text.startswith("observation stopped: "):
            cause = text.partition(": ")[2]
            return self.t("Stopped") + ("" if cause == "shutdown" else ": " + cause)
        return text

    def outside(self, outside):
        drand, gateway, devices = outside["drand"], outside.get("gateway") or {}, outside["devices"]
        if not (drand["rounds"] or gateway.get("windows") or devices["checks"]):
            return
        self.heading("Live recording and devices")
        if drand["rounds"]:
            self.check("none", "drand", self.t("Recorded") + ": " + str(drand["rounds"]) + " · "
                       + utc_stamp(drand["first"]["at"]) + " → " + utc_stamp(drand["last"]["at"]))
            self.field("Gap", duration_text(drand["largest_gap_seconds"]))
            checked = drand.get("checked")
            self.check("ok" if checked and checked.get("relays") else "warn", "drand",
                       (self.t("Matches") + ": " + str(checked["confirmed"]) + "/" + str(checked["asked"])
                        + " · " + ", ".join(checked["relays"])) if checked and checked.get("relays")
                       else self.t("Not checked") + " · --check-drand")
            if drand["clock_behind_seconds"] > 1:
                self.check("warn", "Time", "drand: +" + str(drand["clock_behind_seconds"]) + " s")
        if gateway.get("windows"):
            self.check("none", "Cloudflare Gateway DNS", self.t("Count") + ": " + str(gateway["queries"]) + " · "
                       + str(gateway["first"]) + " → " + str(gateway["last"]))
            self.field("Source", ", ".join(gateway["addresses"]))
            for gap in gateway["gaps"]:
                self.check("warn", "Gap", str(gap["from"]) + " → " + str(gap["until"]))
            if gateway.get("truncated_windows"):
                self.check("warn", "Partial acquisition", str(gateway["truncated_windows"]))
            for name, count in gateway["names"][:15]:
                self.say("    " + name + ": " + str(count))
        if devices["checks"]:
            self.check("none", "Device list", self.t("Count") + ": " + str(devices["checks"]) + " · "
                       + str(devices["first_check"]) + " → " + str(devices["last_check"]))
            self.field("Changed", str(max(0, devices["changes_total"] - 1)))
            for change in devices["changes"][:20]:
                self.say("    " + str(change["at"]) + " +" + str(len(change["added"])) + " −" + str(len(change["removed"])))

    def account_coverage(self, result):
        coverage = result["coverage"]
        self.heading("Coverage")
        self.explain("Coverage")
        self.field("Account", str(result["account_id"]))
        self.field("Messages", self.number(result["counts"]["messages"]))
        self.field("Scope", str(coverage["tasks_done"]) + "/" + str(coverage["tasks_total"]))
        for field in ("failed_pages", "failed_attachments"):
            if coverage[field]:
                self.check("warn", "Failed", field + ": " + str(coverage[field]))
        for gap in coverage["gaps"]:
            self.check("warn", "Gap", str(gap))

    def tdx(self, tdx):
        self.heading("Intel TDX")
        for quote in tdx["quotes"]:
            where = self.t("record {n}", n=self.number(quote["record"])) + " · " if "record" in quote else ""
            if quote["status"] not in ("pass", "partial"):
                self.check("bad", "Intel TDX quote", where + self.t(quote["detail"])
                           + (" · " + quote["error"] if quote.get("error") else ""))
                continue
            self.check("ok", "Intel TDX quote",
                       where + self.t("quote signature, quoting enclave and PCK chain to the pinned Intel root are valid"))
            self.say("    " + self.paint(quote["pck_ca"] + " · FMSPC " + quote["fmspc"] + " · v"
                                         + str(quote["quote_version"]), "dim"))
            for name in TDX_MEASUREMENTS:
                self.field({"report_data": "REPORTDATA"}.get(name, name.upper()), quote[name])
            self.check("ok", "Report data", self.t("SHA-512 of the start record: binds the journal key, run and host"
                                                   if "record" in quote else "SHA-512 of the signed collector statement"))
            tcb = quote["tcb"]
            if tcb["status"] == "not checked":
                self.check("warn", "Intel TCB status", self.t(tcb["detail"]))
            else:
                self.check("ok" if tcb["status"] == "UpToDate" else "warn", "Intel TCB status", tcb["status"] + " · "
                           + self.t("Intel collateral issued {issued}, evaluated at {time}",
                                    issued=tcb["collateral_issued"], time=tcb["evaluated_at"]))
        self.check("warn", "Not checked", self.t("compose and OS image: python -m tgwitness.cloud verify"))

    def show(self, shown, path, result, notes):
        self.say(evidence_line(result["evidence"], self.t) if result.get("evidence") else assurance_line(result))
        self.banner()
        self.field("File", str(path))
        self.field("Type", self.t(KINDS[shown]) + self.paint("  " + str(result.get("format") or ""), "dim"))
        self.signer(result.get("fingerprint"))
        self.heading("Checks")
        if shown == "evidence":
            self.check("ok", "Manifest signature", self.t("Ed25519 · valid"))
            self.check("ok", "File hashes", self.t("{n} files · SHA-256 match", n=self.number(result["files_checked"])))
            head = result["head_hash"]
            self.check("ok", "Record chain", self.t("{n} records · head {hash}", n=self.number(result["events"]),
                                                    hash=head[:8] + "…" + head[-8:]))
            self.seal(result, "report.html")
            if result.get("container"):
                if result["container"].get("manifest_files") is not None:
                    self.check("ok", "ASiC-E manifest", self.t("{n} files · SHA-256 match",
                                                               n=self.number(result["container"]["manifest_files"])))
                self.check("none", "ASiC-E container",
                           self.t("Entries outside the signed manifest (mimetype, META-INF): {n} · their CAdES "
                                  "signatures are not checked by this verifier",
                                  n=self.number(len(result["container"]["unchecked_members"]))))
            if result.get("witness"):
                witness = result["witness"]
                self.check("ok" if witness["consistent"] else "warn", "Witness",
                           self.t("checkpoints match through record {a} of {b}",
                                  a=self.number(witness["verified_through_event"]), b=self.number(result["events"])))
        elif shown == "account_disclosure":
            self.check("ok", "Manifest signature", self.t("Ed25519 · valid"))
            self.check("ok", "File hashes", self.t("{n} files · SHA-256 match", n=self.number(result["files_checked"])))
            self.check("ok" if result["source_reference_checked"] else "warn", "Source reference",
                       "archive hash and collector key checked" if result["source_reference_checked"] else "not supplied (--evidence)")
            self.check("none", "Derivation", "review filtering and redaction against the source archive")
        elif shown == "account":
            self.check("ok", "Manifest signature", self.t("Ed25519 · valid"))
            self.check("ok", "File hashes", self.t("{n} files · SHA-256 match", n=self.number(result["files_checked"])))
            self.check("ok", "Capture receipts", str(result["receipt_count"]) + " · " + result["receipt_head_sha256"][:16] + "…")
            self.check("ok" if result["complete_within_scope"] else "warn", "Coverage",
                       "complete within selected scope" if result["complete_within_scope"] else "partial acquisition")
        elif shown == "chat":
            self.check("ok", "Manifest signature", self.t("Ed25519 · valid"))
            self.check("ok", "File hashes", self.t("{n} files · SHA-256 match", n=self.number(result["files_checked"])))
            self.check("ok", "Messages", self.t("{n} messages · {title}", n=self.number(result.get("message_count")),
                                                title=(result.get("chat") or {}).get("title") or "?"))
            if result.get("parts"):
                self.check("ok", "Accounts", self.t("{n} account(s) signed their message ranges", n=len(result["parts"])))
            self.seal(result, "chat.html")
        elif shown == "live":
            salvaged = result.get("salvaged")
            self.check("warn" if salvaged else "ok", "Manifest signature",
                       self.t("not used: the archive was not closed") if salvaged else self.t("Ed25519 · valid"))
            self.check("ok", "File hashes", self.t("{n} files · SHA-256 match", n=self.number(result["files_checked"])))
            self.check("ok", "Messages", self.t("{n} messages · {title}", n=self.number(result.get("message_count")),
                                                title=(result.get("chat") or {}).get("title") or "?"))
            self.check("ok", "Page seals", self.t("{n} pages signed in order", n=self.number(result["pages"])))
            if salvaged:
                self.check("warn", "Unsealed tail", self.t("{n} bytes after the last seal were not checked",
                                                          n=self.number(salvaged["unsealed_bytes"])))
        elif shown == "handover":
            self.check("ok", "Manifest signature", self.t("Ed25519 · valid"))
            self.check("ok", "File hashes", self.t("{n} files · SHA-256 match", n=self.number(result["files_checked"])))
            self.check("ok", "Unchanged records", self.t("{n} · hash, signature and chain checked",
                                                         n=self.number(result["records_unchanged"])))
            self.check("warn" if result["records_minimised"] else "ok", "Minimised records",
                       self.t("{n} · signature over the original record checked",
                              n=self.number(result["records_minimised"])))
            self.check("none", "Left out", self.t("{n} records of {total} in the journal",
                                                  n=self.number(result["records_left_out"]),
                                                  total=self.number(result["journal_events"])))
            if result.get("records_proven") is not None:
                root = str(result.get("merkle_root") or "")
                self.check("ok", "Record chain", self.t("{n} records · head {hash}", n=self.number(result["records_proven"]),
                                                        hash=root[:8] + "…" + root[-8:]))
            self.seal(result, "report.html")
        elif shown == "selection":
            self.check("ok", "Described archive", self.t("verified and matches the seal"))
            self.check("ok", "Items", str(result["items_checked"]))
            self.check("ok" if result.get("selection_signed") else "none", "Signature",
                       "Signed Case Board selection; exact records matched against the archive" if result.get("selection_signed")
                       else self.t("Unsigned selection; item content matched against the signed archive"))
        elif shown == "report":
            seal = result["report_seal"]
            subject = seal["subject"]
            self.check("ok", "Report seal", self.t("{name} · intact · language {lang}", name=path.name, lang=seal["language"]))
            described = (self.t("{n} records · head {hash}", n=self.number(subject.get("event_count",
                                                                                     subject.get("record_count"))),
                                hash=str(subject.get("head_hash"))[:8] + "…")
                         if "event_count" in subject or "record_count" in subject else
                         self.t("{n} messages · {title}", n=self.number(subject.get("message_count")),
                                title=subject.get("chat_title") or subject.get("chat_id")))
            self.check("none", "Describes", described)
            if result["evidence_checked"]:
                self.check("ok", "Described archive", self.t("verified and matches the seal"))
            else:
                self.check("warn", "Described archive", self.t("not supplied (--evidence)"))
        else:
            self.check("ok", "Signature", self.t("Ed25519 · valid"))
        if shown == "evidence":
            self.timestamps(result.get("anchors") or [], result.get("evidence_records"))
            self.coverage(result["coverage"])
            self.outside(result["outside"])
            if result.get("sequence_continuity"):
                self.heading("Sequence continuity")
                for line in completeness_lines(result["sequence_continuity"], self.t):
                    self.say("    " + line)
            notes = [n for n in notes if n not in coverage_lines(result["coverage"])
                     and n not in outside_lines(result["outside"]) and not n.startswith("No retained checkpoint")]
        elif shown == "account":
            self.account_coverage(result)
            notes = [note for note in notes if note not in account_export_lines(result)]
        elif shown == "account_disclosure":
            self.heading("Details")
            for label, field in (("Messages", "messages"), ("Chats", "chats"), ("Media", "media")):
                self.field(label, self.number(result["counts"][field]))
            self.explain("Minimised records")
        elif shown not in ("chat", "report", "handover"):
            facts = [key + ": " + json.dumps(value, ensure_ascii=False) for key, value in result.items()
                     if isinstance(value, (str, int, bool)) and key != "fingerprint"]
            self.lines("Technical details", facts, limit=12)
        if result.get("tdx"):
            self.tdx(result["tdx"])
            notes = [note for note in notes if note not in tdx_lines(result["tdx"])]
        self.lines("Notes", [self.localized_note(note) for note in notes])
        self.case(result.get("case") or (result.get("report_seal") or {}).get("case") or {})
        self.conditions(result.get("evidence"))
        self.verdict_checks(result.get("verdict"))
        self.verdict(True, evidence=result.get("evidence"))
        producer = result.get("producer")
        if producer:
            self.say("  " + self.paint(self.t("Produced by") + ": " + str(producer.get("software")) + " "
                                       + str(producer.get("version")) + " · " + str(producer.get("project")) + " · "
                                       + str(producer.get("homepage")), "dim"))
        self.say()

    def conditions(self, evidence):
        if not evidence:
            return
        self.heading("Conditions for evidence")
        needed = {"required": True, "supporting": False}
        role = None
        for row in evidence["conditions"]:
            if row["role"] != role:
                role = row["role"]
                self.say("  " + self.paint(self.t(ROLE_LABELS[role]), "bold"))
            mark = "ok" if row["status"] == "met" else "warn" if row["status"] != "missing" or needed[role] else "dot"
            detail = self.t(row["text"], **row["values"])
            if row.get("drand"):
                detail += " · " + self.t("drand rounds confirmed by {relays}", relays=row["drand"])
            self.say("  " + self.paint(self.glyph[mark], "dim" if mark == "dot" else mark) + " "
                     + self.t(CONDITION_LABELS[row["id"]]) + self.paint(" · " + self.t(row["scope"]), "dim"))
            self.say("    " + detail)
            if row["status"] != "met":
                self.say("    " + self.paint("→ " + self.t(row["how"]), "dim"))
            self.explain({"signer": "Key pinning", "head_binding": "Witness", "checkpoint": "Retained checkpoint"}.get(row["id"], ""))
        self.say()
        self.say("  " + self.paint(evidence_line(evidence, self.t), "ok" if evidence["minimum_met"] else "warn"))
        for line in next_lines(evidence, self.t):
            self.say("  " + line)

    def verdict_checks(self, result_verdict):
        if not result_verdict:
            return
        self.heading("Verdict")
        marks = {"met": "ok", "partial": "warn", "unchecked": "warn", "missing": "warn", "failed": "fail",
                 "not_applicable": "dot"}
        for item in result_verdict["checks"]:
            mark = marks[item["status"]]
            self.say("  " + self.paint(self.glyph[mark], "dim" if mark == "dot" else mark) + " " + self.t(item["title"])
                     + self.paint(" · " + self.t(VERDICT_LABELS[item["status"]]), "dim"))
            self.say("    " + self.t(item["text"], **item["values"]))
            if item["status"] not in ("met", "not_applicable"):
                self.say("    " + self.paint("→ " + self.t(item["method"]), "dim"))
            for limit in item["limitations"]:
                self.say("    " + self.paint(self.t(limit), "dim"))
        self.say()

    def localized_note(self, note):
        if note in self.words:
            return self.t(note)
        if note.startswith("OpenTimestamps structure only:"):
            return "OpenTimestamps: " + self.t("Not checked") + " · ots verify"
        if note.startswith("The witness key is not pinned:") or note.startswith("A public proof is signed by its witness:"):
            return self.t("Witness") + ": " + reader_message("key_unconfirmed", self.lang) + " · --witness-fingerprint"
        if note.startswith("Witnessed from "):
            return self.t("Witness") + ": " + note.removeprefix("Witnessed from ").replace(" to ", " → ")
        if match := re.fullmatch(r"Witness checkpoints match through record (\d+) of (\d+)\.", note):
            return self.t("checkpoints match through record {a} of {b}", a=match[1], b=match[2])
        if match := re.fullmatch(r"The witness saw record (\d+) at (.+), beyond this export's last record (\d+)\.", note):
            return self.t("The witness saw record {n} at {time}, beyond this export's last record {count}.",
                          n=match[1], time=match[2], count=match[3])
        if match := re.fullmatch(r"(\d+) trailing record\(s\) have no matching witness checkpoint\.", note):
            return self.t("Witness") + ": " + self.t("Not supplied") + " · " + self.t("Records") + ": " + match[1]
        if note.startswith("The witness has no answer signed by this export's key:"):
            return self.t("Witness") + ": " + self.t("Not supplied")
        if note.startswith("Channel dates are supplied metadata;"):
            return self.t("Time") + ": " + self.t("Not checked") + " · Telegram"
        if note.startswith("Minimised records are authenticated"):
            return VERIFIER_LANGUAGES[self.lang]["explain"]["Minimised records"]
        if note.startswith(("Source reference not checked:", "History report signature only:")):
            return self.t("Described archive") + ": " + self.t("not supplied (--evidence)")
        return self.t("Technical details") + ": " + note if self.lang != "en" else note


class Spinner:
    def __init__(self, stream, text, frames):
        import threading
        self.stream, self.text, self.frames = stream, text, frames
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        index = 0
        while not self.done.wait(0.09):
            self.stream.write("\r  " + self.frames[index % len(self.frames)] + " " + self.text + "…")
            self.stream.flush()
            index += 1

    def __enter__(self):
        if getattr(self.stream, "isatty", lambda: False)():
            self.thread.start()
        return self

    def __exit__(self, *exc):
        self.done.set()
        if self.thread.is_alive():
            self.thread.join()
            self.stream.write("\r" + " " * (len(self.text) + 6) + "\r")
            self.stream.flush()



def matching_archives(directory):
    directory = Path(directory)
    try:
        manifest = directory / "manifest.json"
        if manifest.stat().st_size > MAX_MANIFEST_BYTES:
            return []
        wanted = manifest.read_bytes()
    except OSError:
        return []
    found, scanned = [], 0
    for parent in dict.fromkeys((directory, directory.parent)):
        try:
            for path in parent.iterdir():
                if path.suffix.lower() != ".zip" or not path.is_file():
                    continue
                scanned += 1
                if scanned > 100:
                    return found
                try:
                    with open_archive(path) as archive:
                        if read_member(archive, "manifest.json", MAX_MANIFEST_BYTES) == wanted:
                            found.append(path.resolve())
                except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile):
                    continue
        except OSError:
            continue
    return sorted(set(found))


def entered_fingerprint(value):
    value = re.sub(r"[\s:]", "", value).lower()
    if value and not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Expected a SHA-256 fingerprint")
    return value


def file_sha256(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


class Transcript:
    def __init__(self, stream):
        self.stream, self.text = stream, io.StringIO()

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def write(self, value):
        self.text.write(re.sub(r"\x1b\[[0-9;]*m", "", value))
        return self.stream.write(value)


def save_transcript(path, text):
    for directory in (path.parent, Path.home() / "TgWitness-verifications"):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            prefix = "verify-result-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", prefix=prefix,
                                             suffix=".txt", dir=directory, delete=False) as output:
                output.write(text)
                return Path(output.name)
        except OSError:
            continue
    return None


def interactive_verify(args):
    from contextlib import redirect_stdout
    lang = console_language(args.lang)
    if args.choose_language:
        lang = choose_verifier_language(lang)
    args.lang = lang
    say = lambda key: reader_message(key, lang)
    words = SAY[lang]
    print(say("trust"))
    path = Path(args.bundle).expanduser() if args.bundle else None
    if path is None:
        matches = matching_archives(Path(__file__).resolve().parent)
        if len(matches) == 1:
            print(say("found") + safe_text(matches[0]))
            chosen = input(say("confirm") + " ").strip().strip('"')
            path = Path(chosen).expanduser() if chosen else matches[0]
        else:
            chosen = input(say("archive") + " ").strip().strip('"')
            if not chosen:
                print(say("cancelled"))
                return 2
            path = Path(chosen).expanduser()
    path = path.resolve()
    if not path.is_file() or not zipfile.is_zipfile(path):
        print(say("bad_zip"))
        return 2
    fp = args.fingerprint
    while fp is None:
        try:
            fp = entered_fingerprint(input(say("key") + " "))
        except ValueError:
            print(say("bad_key"))
    command = [str(path), "--pretty", "--explain", "--lang", lang, "--max-gib", str(args.max_gib), "--jobs", str(args.jobs)]
    if fp:
        command += ["--fingerprint", fp]
    for name in ("checkpoint", "tsa_ca", "witness", "witness_fingerprint", "channel", "evidence",
                 "require", "require_tier", "sealed_attestation", "sealed_policy", "sealed_repo", "range"):
        value = getattr(args, name)
        for item in value if isinstance(value, list) else [value] if value else ():
            command.append("--" + name.replace("_", "-") + "=" + str(item))
    for name in ("require_witness", "check_drand", "check_bitcoin", "strict", "board", "no_color"):
        if getattr(args, name):
            command.append("--" + name.replace("_", "-"))
    for url in args.bitcoin_source or ():
        command += ["--bitcoin-source", url]
    transcript, code = Transcript(sys.stdout), 0
    with redirect_stdout(transcript):
        print(say("unsigned"))
        print(say("trust"))
        print(words["Started {time}"].replace("{time}", datetime.now(timezone.utc).isoformat()))
        print("ZIP: " + safe_text(path))
        print(words["TgWitness verifier"] + ": " + safe_text(Path(__file__).resolve()))
        print("TgWitness SHA-256: " + file_sha256(__file__))
        print("Python: " + sys.version.split()[0])
        try:
            digest = file_sha256(path)
            print("ZIP SHA-256: " + digest)
            try:
                main(command)
            except SystemExit as exc:
                code = int(exc.code or 0)
            if file_sha256(path) != digest:
                raise ValueError("ZIP changed during verification; disregard any earlier success result")
        except Exception as exc:
            Console(sys.stdout, lang, not args.no_color).failure(path, exc)
            code = 1
        print(words["Finished"] + " (UTC): " + datetime.now(timezone.utc).isoformat())
        print(say("exit") + ": " + str(code))
    saved = save_transcript(path, transcript.text.getvalue())
    if saved:
        print(say("saved") + " " + safe_text(saved))
    else:
        print(say("not_saved"))
        code = code or 2
    return code


class CheckResult:
    def __init__(self, kind, details, signer_pinned, notes=None):
        self.kind = kind
        self.details = details
        self.signer_pinned = signer_pinned
        self.notes = notes if notes is not None else []


def verification_print(*values, **kwargs):
    import builtins
    builtins.print(*(safe_text(value) if isinstance(value, str) else value for value in values), **kwargs)


def verification_parser():
    parser = argparse.ArgumentParser(description=__doc__, epilog=
        "For a .tgwpw export: verify.py unseal-password SOURCE --out DESTINATION")
    parser.add_argument("bundle", nargs="?",
                        help="Evidence/chat/account/disclosure/witness ZIP, report JSON/HTML, or a stopped distributed acquisition directory")
    parser.add_argument("--fingerprint", type=fingerprint_argument, help="Public key fingerprint retained independently")
    parser.add_argument("--checkpoint", type=Path, help="Previously retained signed checkpoint JSON")
    parser.add_argument("--tsa-ca", type=Path, action="append",
                        help="Root certificate(s) of a timestamp authority (PEM); repeat for several authorities. "
                             "Tokens from an authority without a root here are reported as not checked")
    parser.add_argument("--witness", type=Path, help="Witness journal export to cross-check an evidence ZIP against")
    parser.add_argument("--witness-fingerprint", type=fingerprint_argument, help="Witness key fingerprint retained independently")
    parser.add_argument("--require-witness", action="store_true",
                        help="Require a pinned witness checkpoint matching the full evidence ZIP's final record")
    parser.add_argument("--channel", help="Witness channel posts: Telegram Desktop result.json, saved page or t.me/s URL; post dates count as external time only from a live https://t.me/s/ page")
    parser.add_argument("--evidence", type=Path,
                        help="With a profile/proof/history JSON, sealed report or disclosure: verify the referenced original archive")
    parser.add_argument("--check-drand", action="store_true",
                        help="Compare the drand rounds in the journal with drand relays (needs internet)")
    parser.add_argument("--check-bitcoin", action="store_true",
                        help="Evaluate OTS proofs against block headers agreed by two HTTPS explorers (needs internet)")
    parser.add_argument("--bitcoin-source", action="append", metavar="URL",
                        help="Esplora API of your own Bitcoin node or explorer, used instead of the two public explorers; "
                             "repeat to require agreement. Implies --check-bitcoin")
    parser.add_argument("--require", choices=EVIDENCE_PROFILES[1:],
                        help="Exit 2 unless the minimum evidence conditions (evidence), or the minimum and an "
                             "attested collection run (attested), are met")
    parser.add_argument("--require-tier", choices=ASSURANCE_TIERS, help="Exit 2 if the complete export does not reach this tier")
    parser.add_argument("--strict", action="store_true", help="Exit 2 for an unpinned signer, 3 for an authenticated newer format")
    parser.add_argument("--sealed-attestation", type=Path, help="GitHub attestation bundle; checked with the existing gh verifier")
    parser.add_argument("--sealed-policy", type=Path, help="Independently trusted policy listing reviewed workflow and collector commits")
    parser.add_argument("--sealed-repo", default="phishdestroy/TgWitness", help="Repository identity expected in GitHub attestation")
    parser.add_argument("--board", action="store_true", help="Print Case Board collections, dangling references and slice changes")
    parser.add_argument("--compare", type=Path, metavar="SECOND_ZIP",
                        help="Compare two chat exports: messages present in only one of them and changed messages")
    parser.add_argument("--compare-fingerprint", type=fingerprint_argument, help="Trusted fingerprint of the second archive's signer")
    parser.add_argument("--max-gib", type=int, default=MAX_UNCOMPRESSED_GIB,
                        help="Largest uncompressed archive to read, in GiB (default 4)")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--pretty", action="store_true", help="Readable, coloured answer (default at a terminal)")
    output.add_argument("--plain", action="store_true", help="Plain text answer (default when piped)")
    output.add_argument("--json", action="store_true", help="Only a JSON answer, for scripts")
    parser.add_argument("--no-color", action="store_true", help="No colours (also with the NO_COLOR variable)")
    parser.add_argument("--lang", type=lambda value: verifier_language(value) or value,
                        choices=("auto", *VERIFIER_LANGUAGES), help="Language of the readable answer")
    parser.add_argument("--choose-language", action="store_true", help="Show all languages before interactive verification")
    parser.add_argument("--pause", action="store_true", help="Wait for Enter after an interactive check (for launchers)")
    parser.add_argument("--explain", action="store_true", help="Explain what each readable check establishes")
    parser.add_argument("--interactive", action="store_true", help="Ask for the original ZIP and trusted key; save a readable transcript")
    parser.add_argument("--range", metavar="CHAT:FROM-TO",
                        help="With a handover extract: confirm that messages FROM to TO of chat CHAT are in it, "
                             "each checked (write --range=-100123:10-20 for a negative chat ID)")
    parser.add_argument("--jobs", default="auto",
                        help="Processes that check a large archive together: a number, or auto for one per CPU "
                             "(at most 16). 1 checks everything in this process.")
    return parser


def verification_arguments(parser, argv):
    args = parser.parse_args(argv)
    if bool(args.sealed_attestation) != bool(args.sealed_policy):
        parser.error("--sealed-attestation and --sealed-policy must be supplied together")
    args.implied_checks = set()
    if args.bitcoin_source:
        try:
            use_bitcoin_sources(args.bitcoin_source)
        except ValueError as exc:
            parser.error(str(exc))
        args.check_bitcoin = True
    if args.require_tier and ASSURANCE_TIERS.index(args.require_tier) >= ASSURANCE_TIERS.index("fresh") and not args.check_drand:
        args.check_drand = True
        args.implied_checks.add("check_drand")
    if args.require_tier and ASSURANCE_TIERS.index(args.require_tier) >= ASSURANCE_TIERS.index("timestamped") and not args.check_bitcoin:
        args.check_bitcoin = True
        args.implied_checks.add("check_bitcoin")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    if args.choose_language and not args.interactive:
        parser.error("--choose-language requires --interactive")
    return args


def verification_interactive(args, parser):
    if args.compare or args.compare_fingerprint or args.json or args.plain:
        parser.error("--interactive produces a readable single-archive check; comparison/JSON/plain options do not apply")
    if args.require_witness and (not args.witness or not args.witness_fingerprint):
        parser.error("--require-witness requires --witness and --witness-fingerprint")
    try:
        code = interactive_verify(args)
    except (EOFError, KeyboardInterrupt):
        verification_print(reader_message("cancelled", console_language(args.lang)))
        code = 2
    if args.pause and not os.environ.get("TGWITNESS_VERIFY_NO_PAUSE"):
        try:
            input(reader_message("pause", console_language(args.lang)) + " ")
        except (EOFError, KeyboardInterrupt):
            pass
    raise SystemExit(code)


def archive_kind(path, max_gib=None):
    try:
        with open_archive(path, max_gib) as archive:
            manifest = json.loads(read_member(archive, "manifest.json", MAX_MANIFEST_BYTES))
    except (OSError, KeyError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile):
        return None
    value = str(manifest.get("format", "")) if isinstance(manifest, dict) else ""
    if is_format(value, "chat-export-v1"):
        return "chat"
    if value == "tgwitness-account-export-v1" or value in DISCLOSURE_FORMATS:
        return "account"
    for kind in ("evidence", "witness"):
        if is_format(value, kind + "-v1"):
            return kind
    return None


def verification_comparison(args, parser, mode):
    unsupported = ["--" + name.replace("_", "-") for name in
                   ("checkpoint", "tsa_ca", "witness", "witness_fingerprint", "require_witness", "channel",
                    "evidence", "check_drand", "check_bitcoin", "bitcoin_source", "require", "require_tier", "sealed_attestation",
                    "board", "range")
                   if getattr(args, name)]
    if unsupported:
        parser.error(", ".join(unsupported) + " cannot be used with --compare; verify the evidence archive separately")
    try:
        for path in (args.bundle, args.compare):
            kind = archive_kind(path, args.max_gib)
            if kind and kind != "chat":
                raise ValueError("--compare compares two chat exports; " + str(path) + " is not one (" + kind + " archive)"
                                 + ". Verify each archive on its own")
        compared = compare_chat_exports(args.bundle, args.compare, args.fingerprint, args.compare_fingerprint, args.max_gib)
    except Exception as exc:
        code = 3 if args.strict and isinstance(exc, VerifierTooOld) else 1
        if mode == "json":
            verification_print(json.dumps({"verified": False, "error": type(exc).__name__ + ": " + failure_detail(exc)}, indent=2))
            raise SystemExit(code)
        verification_print("ASSURANCE: fail")
        parser.exit(code, "VERIFICATION FAILED: " + plain_failure(exc) + "\n")
    pinned = bool(compared['first']['key_pinned'] and compared['second']['key_pinned'])
    compared['assurance'] = assurance(compared)
    compared['assurance']['scope'] = 'two authenticated chat exports; the comparison covers their contents'
    if mode == "json":
        verification_print(json.dumps({"verified": True, "kind": "comparison", "result": compared,
                          "signer_pinned": pinned, "requirements_met": not args.strict or pinned},
                         indent=2, ensure_ascii=True))
    else:
        verification_print(assurance_line(compared))
        print_comparison(compared)
    if args.strict and not pinned:
        raise SystemExit(2)
    return


def verification_json(args):
    notes = []
    data = read_json_file(args.bundle)
    kind = data.get("statement", {}).get("format")
    if data.get("format") in ATTESTATION_RECORDS or kind == "tgwitness-assurance-v1":
        result = verify_collector_attestation(data, args.fingerprint)
        return CheckResult("attestation", result, bool(args.fingerprint), tdx_lines(result.get("tdx")))
    if "statement" in data and "signature" in data:
        authenticate_statement(data, "public_key" if "public_key" in data["statement"] else "witness_public_key")
        known = {"tgwitness-board-selection-v1", "tgwitness-case-board-v1", "tgwitness-case-board-disclosure-v1",
                 "tgwitness-case-board-handover-v1", "tgwitness-account-loss-v1"}
        if kind not in known and not any(is_format(kind, name) for name in (
                "public-proof-v1", "history-report-v1", "dossier-v1")):
            raise VerifierTooOld("Unsupported signed JSON format")
    if kind == "tgwitness-account-loss-v1":
        shown, result = "account_loss", verify_account_loss(data, args.fingerprint)
        pinned = bool(args.fingerprint)
        notes.append("Account loss report: " + str(result["records"]) + " signed journal record(s) from "
                     + str((result["window"] or {}).get("from")) + "; Telegram ended the session at "
                     + str(result["loss"]["at"]) + " (" + str(result["loss"]["cause"]) + ")."
                     + (" The report reached its record limit." if result["truncated"] else ""))
    elif kind == "tgwitness-board-selection-v1":
        shown, result = "selection", verify_selection(args.bundle, args.fingerprint, args.evidence)
        pinned = bool(args.fingerprint)
        notes.append("Signed Case Board selection; exact records matched against the signed journal archive.")
    elif kind in {"tgwitness-case-board-v1", "tgwitness-case-board-disclosure-v1", "tgwitness-case-board-handover-v1"}:
        shown, result = "board", verify_board_document(args.bundle, args.fingerprint, args.evidence)
        pinned = bool(args.fingerprint)
        notes.append(result["meaning"])
    elif data.get("format") == "tgwitness-selection-v1":
        shown, result = "selection", verify_selection(args.bundle, args.fingerprint, args.evidence)
        pinned = bool(args.fingerprint)
        notes.append("The selection is unsigned. Its items match the verified archive; selection time and notes are not authenticated.")
    elif is_format(data.get("format"), REPORT_JSON):
        shown, result = "report", verify_report(args.bundle, args.fingerprint, args.evidence)
        pinned = bool(args.fingerprint)
    elif is_format(kind, "public-proof-v1"):
        shown = "proof"
        result = verify_public_proof(args.bundle, args.fingerprint, args.witness_fingerprint, args.evidence)
        pinned = bool(args.witness_fingerprint)
        if not pinned:
            notes.append("A public proof is signed by its witness: pass --witness-fingerprint to pin that key.")
    elif is_format(kind, "history-report-v1"):
        shown = "history"
        result = verify_history_report(args.bundle, args.fingerprint, args.evidence)
        pinned = bool(args.fingerprint)
        if not args.evidence:
            notes.append("History report signature only: pass --evidence to cross-check the journal and counts.")
    else:
        if "statement" not in data:
            if {"document", "signed"} <= set(data):
                raise ValueError("This is a case documentation file, not an evidence archive. Check it with: "
                                 "python -m tgwitness.documentation_verify FILE --fingerprint FINGERPRINT")
            raise ValueError("Unrecognised JSON file: it is not a TgWitness signed report, proof, dossier, "
                             "selection or board document.")
        shown = "dossier"
        result = verify_dossier(args.bundle, args.fingerprint, args.evidence)
        pinned = bool(args.fingerprint)
    return CheckResult(shown, result, pinned, notes)


def verification_archive(args):
    notes = []
    pinned = bool(args.fingerprint or args.witness_fingerprint)
    if (archive_format := bundle_format(args.bundle)) in DISCLOSURE_FORMATS:
        if args.checkpoint or args.witness or args.tsa_ca or args.channel:
            raise ValueError("Journal checkpoint/witness/timestamp options do not apply to disclosure archives")
        shown = "account_disclosure"
        result = verify_account_disclosure(args.bundle, args.fingerprint, args.evidence)
        pinned = bool(args.fingerprint)
        notes.append(result["meaning"])
        if not result["source_reference_checked"]:
            notes.append("Source reference not checked: supply the original account archive with --evidence.")
    elif archive_format == "tgwitness-account-export-v1":
        if args.checkpoint or args.witness or args.tsa_ca or args.channel or args.evidence:
            raise ValueError("Journal checkpoint/witness/timestamp options do not apply to account export receipts")
        shown = "account"
        result = verify_account_export(args.bundle, args.fingerprint)
        pinned = bool(args.fingerprint)
        notes += account_export_lines(result)
    elif is_format(archive_format, "chat-export-v1"):
        shown = "chat"
        result = verify_chat_export(args.bundle, args.fingerprint)
        pinned = bool(args.fingerprint)
    elif is_format(archive_format, "handover-v1"):
        shown = "handover"
        result = verify_handover(args.bundle, args.fingerprint, chosen_range(args.range))
        pinned = bool(args.fingerprint)
        notes.append("Minimised records are authenticated by the signature over the original record's hash; "
                     "confirm their content against the complete journal by that hash.")
        if result["records_proven"] is not None:
            notes.append("Merkle proofs: each of the " + str(result["records_proven"]) + " records belongs to the journal of "
                         + str(result["journal_events"]) + " records with root " + str(result["merkle_root"])[:16] + "…")
        if result["range"]:
            notes.append("Range " + str(result["range"]["chat_id"]) + ":" + str(result["range"]["from"]) + "-"
                         + str(result["range"]["to"]) + ": " + str(result["range"]["records"]) + " record(s) for "
                         + str(result["range"]["messages"]) + " message(s) in this extract, each checked."
                         + (" " + str(result["range"]["absent"]) + " of the " + str(result["range"]["to"] - result["range"]["from"] + 1)
                            + " numbers in the range have no record in this extract: left out by its rules, deleted or never used."
                            if result["range"]["absent"] else ""))
    elif is_format(archive_format, "witness-v1"):
        shown = "witness"
        result = verify_witness(args.bundle, args.witness_fingerprint or args.fingerprint, args.check_drand, args.check_bitcoin)
        if args.channel:
            result["channel_check"] = check_channel(result, args.channel)
        result.pop("statements")
        flagged = {}
        for anchor in result["anchors"]:
            if anchor["status"] != "ok":
                flagged.setdefault(anchor["status"], []).append(anchor)
        for status, items in sorted(flagged.items()):
            notes.append("The witness recorded " + str(len(items)) + " check(s) with status " + status.replace("_", " ")
                         + ", the first at " + str(items[0].get("at")) + " (record " + str(items[0].get("event_count")) + ").")
        if result.get("no_response"):
            notes.append("The witness recorded " + str(len(result["no_response"])) + " check(s) the collector did not answer.")
    else:
        return verification_evidence(args)
    return CheckResult(shown, result, pinned, notes)


def verification_evidence(args):
    notes = []
    result = verify_bundle(args.bundle, args.fingerprint,
                           read_json_file(args.checkpoint) if args.checkpoint else None, args.tsa_ca,
                           args.check_drand, check_bitcoin=args.check_bitcoin)
    notes += coverage_lines(result["coverage"]) + outside_lines(result["outside"]) + tdx_lines(result.get("tdx"))
    pinned = bool(args.fingerprint)
    if any(a.get("kind") == "opentimestamps" and a.get("status") != "confirmed" for a in result.get("anchors", [])):
        notes.append("OpenTimestamps structure only: run ots verify to authenticate the Bitcoin timestamp.")
    if args.witness and not args.witness_fingerprint:
        notes.append("The witness key is not pinned: the witness journal is checked only against itself.")
    if args.witness:
        witness = verify_witness(args.witness, args.witness_fingerprint, args.check_drand, args.check_bitcoin)
        result["witness"] = cross_check_witness(witness, args.bundle, result)
        if args.channel:
            result["witness"]["channel_check"] = check_channel(witness, args.channel)
            result["witness"]["head_telegram_post_time"] = channel_head_time(result["witness"], result["witness"]["channel_check"])
        conflict = (result["witness"]["conflicts"] or [None])[0]
        if conflict and conflict["event_count"] > result["events"]:
            raise ValueError("The witness saw record " + str(conflict["event_count"]) + " at " + conflict["at"]
                             + ", before this export was created at " + str(result["witness"]["export_created_at"])
                             + ", but the export ends at record " + str(result["events"]))
        if conflict:
            raise ValueError("The journal differs from what the witness saw at " + conflict["at"] + " (record "
                             + str(conflict["event_count"]) + ")")
        broken = [a for a in result["witness"]["anomalies"] if a["status"] in ("fork", "rollback", "key_changed")]
        if broken:
            raise ValueError("The witness saw this journal " + broken[0]["status"].replace("_", " ") + " at "
                             + str(broken[0].get("at")) + " (record " + str(broken[0].get("event_count")) + ")")
        if result["witness"]["seen_after_export"]:
            notes.append("The witness saw record " + str(result["witness"]["seen_after_export"]["event_count"]) + " at "
                         + result["witness"]["seen_after_export"]["at"] + ", beyond this export's last record "
                         + str(result["events"]) + ".")
        notes += ["Witnessed from " + p["from"] + " to " + p["to"] for p in result["witness"]["witnessed"]]
        if not result["witness"]["consistent"]:
            notes.append("The witness has no answer signed by this export's key: nothing here is witnessed.")
        notes.append("Witness checkpoints match through record "
                     + str(result["witness"]["verified_through_event"]) + " of " + str(result["events"]) + ".")
        if result["witness"]["unwitnessed_events"]:
            notes.append(str(result["witness"]["unwitnessed_events"])
                         + " trailing record(s) have no matching witness checkpoint.")

        pinned = pinned or bool(args.witness_fingerprint and result["witness"]["consistent"])
    return CheckResult("evidence", result, pinned, notes)


REQUESTED_CHECKS = (("checkpoint", "--checkpoint"), ("witness", "--witness"), ("tsa_ca", "--tsa-ca"),
                    ("require_witness", "--require-witness"), ("sealed_attestation", "--sealed-attestation"),
                    ("channel", "--channel"), ("check_drand", "--check-drand"), ("check_bitcoin", "--check-bitcoin"))
APPLICABLE_CHECKS = {"evidence": {name for name, _ in REQUESTED_CHECKS},
                     "witness": {"channel", "check_drand", "check_bitcoin"}}


def refuse_inapplicable(args, kind):
    implied = getattr(args, "implied_checks", set())
    refused = [flag for name, flag in REQUESTED_CHECKS
               if getattr(args, name, None) and name not in implied and name not in APPLICABLE_CHECKS.get(kind, ())]
    if getattr(args, "evidence", None) and kind in ("evidence", "chat", "handover", "witness", "account", "distributed",
                                                    "attestation", "live"):
        refused.append("--evidence")
    if getattr(args, "compare_fingerprint", None):
        refused.append("--compare-fingerprint without --compare")
    if getattr(args, "witness_fingerprint", None) and kind not in ("evidence", "witness", "proof"):
        refused.append("--witness-fingerprint")
    if kind == "evidence" and not getattr(args, "witness", None):
        refused += [flag + " without --witness" for name, flag in (("witness_fingerprint", "--witness-fingerprint"),
                                                                  ("channel", "--channel")) if getattr(args, name, None)]
    if refused:
        raise ValueError(", ".join(refused) + " cannot be checked against this " + kind
                         + " input; supply the archive and options that check it")


def chosen_range(value):
    if not value:
        return None
    match = re.fullmatch(r"(-?\d{1,20}):(\d{1,12})-(\d{1,12})", value.strip())
    if not match or int(match[2]) > int(match[3]):
        raise ValueError("--range needs CHAT:FROM-TO, for example --range=-1001234567890:100-200")
    return int(match[1]), int(match[2]), int(match[3])


def verification_requirements(args, checked):
    result, notes, shown = checked.details, checked.notes, checked.kind
    refuse_inapplicable(args, shown)
    if getattr(args, "range", None) and shown != "handover":
        raise ValueError("--range checks messages in a handover extract; give the extract instead")
    chronology = result.get("chronology")
    if chronology:
        notes.append("Observation time anomalies: " + str(chronology["regressions"]) + " backward step(s), "
                     + str(chronology["unparseable"]) + " unparseable timestamp(s). " + chronology["meaning"])
    for item in (result.get("secret_chat_modules") or {}).get("records", [])[-5:]:
        verification = item.get("verification") or ("pinned_sha256_matched" if item.get("state") == "checked" or (
            item["kind"] == "secret_chat.module_installed" and item.get("sha256")) else "not stated")
        notes.append("Pseudo-secret module, record " + str(item["seq"]) + " (" + item["kind"].rpartition(".")[2] + "): "
                     + str(item.get("name")) + " " + str(item.get("version")) + ", " + verification
                     + (", loaded from " + str(item["loaded_from"]) if item.get("loaded_from") else "")
                     + (", policy " + str(item["policy"]) if item.get("policy") else "")
                     + (", observation run " + str(item["observation_run"]) if item.get("observation_run") else ""))
    if args.board and result.get("board"):
        notes.append("Case Board annotations: " + str(result["board"]["annotations_head"]["seq"]))
        notes.extend("Collection: " + item["title"] for item in result["board"]["collections"])
        notes.extend(item["message"] for item in result["board"]["slice_changes"])
        notes.extend("Dangling board target: " + item["id"] + " / " + item["event_hash"] for item in result["board"]["dangling"])
    check = result.get("channel_check") or (result.get("witness") or {}).get("channel_check")
    if check and (check["invalid_signatures"] or check["differ_from_journal"]):
        raise ValueError("Channel posts do not match the witness journal")
    if check and check["telegram_live_dates"]:
        notes.append("Channel post dates were read from Telegram at verification time; edited posts are not counted.")
    elif check and check["telegram_post_dates"]:
        notes.append("Channel dates are supplied metadata; witness signatures cover the post content.")
    if args.require_witness:
        witnessed = result.get("witness")
        if not witnessed:
            raise ValueError("--require-witness requires a full evidence ZIP and its witness journal")
        if not witnessed["witness_key_pinned"] or not witnessed["export_head_witnessed"]:
            raise ValueError("No pinned witness checkpoint matches the exported journal head; "
                             "retain a witness checkpoint at the export boundary")
        if witnessed["witness_fingerprint"] == result["fingerprint"]:
            raise ValueError("The collector and the witness must use different trusted signing keys")
        if check and (check["posted_but_not_found"] or not
                      set(check["matching_records"]).intersection(witnessed["export_head_witness_records"])):
            raise ValueError("Requested channel evidence is missing signed witness posts at the export boundary")
        result["witness_required"] = True
    if args.sealed_attestation:
        if shown != "evidence":
            raise ValueError("Runtime attestation requires a full evidence ZIP")
        try:
            from tgwitness.sealed_verify import verify as verify_runtime
        except ImportError:
            raise ValueError("Runtime verification needs the installed TgWitness sealed verifier and gh") from None
        checked_runtime = verify_runtime(args.bundle, args.sealed_attestation, args.sealed_repo,
                                         policy=args.sealed_policy, max_gib=args.max_gib)
        if checked_runtime["journal"]["fingerprint"] != result["fingerprint"]:
            raise ValueError("Runtime attestation names another collector key")
        result["runtime_attestation"] = {k: checked_runtime.get(k) for k in ("verified", "sha256", "workflow", "limitation", "attested_at")}
        result["runtime_attestation"]["key_origin"] = "created"
    result["assurance"] = assurance(result)
    if any(row["status"] == "fail" for row in result["assurance"]["ladder"]):
        raise ValueError("Assurance checks found contradictory witness evidence")
    result["evidence"] = evidence_conditions(result, shown)
    result["verdict"] = evidence_verdict(result, shown, result["evidence"])
    result["requested_checks_unavailable"] = requested_checks_unavailable(args, result)
    return checked


def verify_input(path, policy):
    args = argparse.Namespace(**{**vars(policy), "bundle": Path(path)})
    if args.bundle.is_dir():
        if (args.bundle / "manifest.sig").is_file() and (args.bundle / "verify.py").is_file():
            raise ValueError("This folder is an unpacked archive, and an unpacked copy is not checked. "
                             "Give the verifier the original ZIP file.")
        if args.checkpoint or args.witness or args.tsa_ca or args.channel or args.evidence:
            raise ValueError("Journal/report options do not apply to a distributed acquisition directory")
        result = verify_distributed_work(args.bundle, args.fingerprint, args.max_gib)
        checked = CheckResult("distributed", result, bool(args.fingerprint), [result["meaning"]])
    elif args.bundle.suffix.lower() in (".html", ".htm", ".pdf"):
        result = verify_report(args.bundle, args.fingerprint, args.evidence)
        checked = CheckResult("report", result, bool(args.fingerprint))
    elif args.bundle.suffix.lower() == ".json":
        checked = verification_json(args)
    elif live_archive(args.bundle):
        if args.checkpoint or args.witness or args.tsa_ca or args.channel or args.evidence:
            raise ValueError("Journal/report options do not apply to a live chat export")
        result = verify_live_export(args.bundle, args.fingerprint, args.max_gib)
        notes = [result["meaning"]]
        if result["salvaged"]:
            notes.append("This archive was not closed: pages up to its last seal were checked; "
                         + str(result["salvaged"]["unsealed_bytes"]) + " bytes after that seal were not.")
        checked = CheckResult("live", result, bool(args.fingerprint), notes)
    else:
        checked = verification_archive(args)
    return verification_requirements(args, checked)


def verification_failure(args, parser, mode, console, exc):
    code = 3 if args.strict and isinstance(exc, VerifierTooOld) else 1
    if console:
        console.say("ASSURANCE: fail")
        console.failure(args.bundle, exc)
        raise SystemExit(code)
    if mode == "json":
        verification_print(json.dumps({"verified": False, "error": type(exc).__name__ + ": " + failure_detail(exc)}, indent=2))
        raise SystemExit(code)
    verification_print("ASSURANCE: fail")
    parser.exit(code, "VERIFICATION FAILED: " + plain_failure(exc) + "\n")


def verification_output(args, checked, console, mode):
    shown, result, pinned, notes = checked.kind, checked.details, checked.signer_pinned, checked.notes
    evidence = result.setdefault("evidence", evidence_conditions(result, shown))
    result.setdefault("verdict", evidence_verdict(result, shown, evidence))
    unmet = bool(args.require_tier and ASSURANCE_TIERS.index(result["assurance"]["tier"]) < ASSURANCE_TIERS.index(args.require_tier))
    unpinned = args.strict and not pinned
    required = getattr(args, "require", None)
    profile_unmet = bool(required and EVIDENCE_PROFILES.index(evidence["profile"]) < EVIDENCE_PROFILES.index(required))
    unavailable = result.get("requested_checks_unavailable") or []
    if unmet:
        notes.append("Required assurance tier was not reached: " + args.require_tier)
    if profile_unmet:
        notes.append("Required evidence profile was not reached: " + required)
    notes += ["Requested check not performed: " + item for item in unavailable]
    failed = unmet or unpinned or profile_unmet or bool(unavailable)
    if console:
        console.show(shown, args.bundle, result, notes)
        if failed:
            raise SystemExit(2)
        return
    if mode == "json":
        verification_print(json.dumps({"verified": True, "kind": shown, "signer_pinned": pinned, "notes": notes, "result": result,
                          "evidence_profile": evidence["profile"], "requirements_met": not failed},
                         indent=2, ensure_ascii=True))
        if failed:
            raise SystemExit(2)
        return
    verification_print(assurance_line(result))
    verification_print(evidence_line(evidence))
    for row in evidence["conditions"]:
        verification_print("  [" + row["status"] + "] " + CONDITION_LABELS[row["id"]] + " (" + row["role"].replace("_", " ")
                           + "): " + row["detail"] + ("" if row["status"] == "met" else " · " + row["how"]))
    for line in next_lines(evidence):
        verification_print(line)
    verification_print("Verdict:")
    for line in verdict_lines(result["verdict"]):
        verification_print("  " + line)
    if shown == "evidence":
        verification_print("What changing this archive would take:")
        for line in forgery_lines(result):
            verification_print("  - " + line)
    verification_print(json.dumps(result, indent=2))
    verification_print(producer_line(result.get("producer")))
    if result.get("container"):
        if result["container"].get("manifest_files") is not None:
            others = result["container"]["manifests_checked"][1:]
            verification_print("ASiC-E container: META-INF/ASiCManifest.xml lists "
                               + str(result["container"]["manifest_files"]) + " files and their SHA-256 match"
                               + ("; also matching the files they list: " + ", ".join(others) if others else "") + ".")
        verification_print("ASiC-E container: entries outside the signed manifest (mimetype, META-INF): "
                           + str(len(result["container"]["unchecked_members"]))
                           + "; their CAdES signatures are not checked by this verifier.")
    seal = result.get("report_seal")
    if seal:
        verification_print("Report seal verified: " + ("chat.html" if shown == "chat" else "report.html" if shown == "evidence"
                                          else args.bundle.name) + ", language " + str(seal["language"]) + ".")
    if result.get("report_json"):
        verification_print("JSON report seal verified: report.json.")
    pdf = result.get("report_pdf") or (result if result.get("pdf_signature") else None)
    if pdf:
        verification_print("PDF signature and Ed25519 seal verified: " + str(pdf.get("file") or args.bundle.name)
              + " (certificate " + pdf["pdf_signature"]["certificate"] + ").")
    if result.get("report_parts"):
        verification_print("Report parts verified: " + str(result["report_parts"]) + ", each sealed over this export.")
    ids = result.get("message_ids")
    if ids and ids["numbered_per_chat"]:
        verification_print("Message IDs " + str(ids["first_id"]) + "-" + str(ids["last_id"]) + ": " + str(ids["present"])
              + " present, " + str(ids["missing"]) + " absent in " + str(ids["missing_ranges"])
              + " range(s); message-ids.json matches chat.json.")
    changes = result.get("journal_changes")
    if changes:
        verification_print("Journal records of deletions and earlier versions: " + str(changes["records"]) + " for "
                           + str(changes["messages"]) + " message(s); each hash and signature checked.")
    if result.get("sha256sums"):
        verification_print("SHA256SUMS matches the signed manifest.")
    for line in notes:
        verification_print(line)
    verification_print("Integrity verified. " + evidence_line(evidence)[len("EVIDENCE: "):].capitalize() + ".")
    if failed:
        raise SystemExit(2)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "unseal-password":
        return password_command(argv[1:])
    if argv and argv[0].lower().endswith(".png"):
        return image_command(argv)
    parser = verification_parser()
    args = verification_arguments(parser, argv)
    try:
        parallel_jobs(args.jobs)
    except ValueError:
        parser.error("--jobs needs a positive number or auto")
    try:
        return verification_main(args, parser)
    finally:
        parallel_shutdown()


def verification_main(args, parser):
    if args.interactive:
        verification_interactive(args, parser)
    if not args.bundle:
        parser.error("bundle is required (or use --interactive)")
    args.bundle = Path(args.bundle)
    if args.require_witness and (not args.witness or not args.witness_fingerprint):
        parser.error("--require-witness requires --witness and --witness-fingerprint")
    globals()["MAX_UNCOMPRESSED_GIB"] = max(1, args.max_gib)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    mode = "json" if args.json else "pretty" if args.pretty or (not args.plain and sys.stdout.isatty()) else "plain"
    if args.compare:
        return verification_comparison(args, parser, mode)
    console = Console(sys.stdout, console_language(args.lang),
                      mode == "pretty" and not args.no_color and not os.environ.get("NO_COLOR"), args.explain) \
        if mode == "pretty" or args.explain and mode == "plain" else None
    spinner = console.spinner() if console else None
    if spinner:
        spinner.__enter__()
    try:
        checked = verify_input(args.bundle, args)
    except Exception as exc:
        if spinner:
            spinner.__exit__(None, None, None)
        verification_failure(args, parser, mode, console, exc)
    if spinner:
        spinner.__exit__(None, None, None)
    return verification_output(args, checked, console, mode)


if __name__ == "__main__":
    main()
