import base64
import hashlib
import re
import zipfile
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import quote, unquote
from xml.sax.saxutils import escape, quoteattr

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from .pdf_report import (CONTENT_TYPE, DATA, MESSAGE_DIGEST, SHA256, SIGNED_DATA, SIGNING_CERTIFICATE_V2,
                         SIGNING_TIME, _int, _oid, _seq, _set, _tlv)

MIMETYPE_NAME, MIMETYPE = "mimetype", b"application/vnd.etsi.asic-e+zip"
MANIFEST, SIGNATURE = "META-INF/ASiCManifest.xml", "META-INF/signature.p7s"
NAMESPACE = "http://uri.etsi.org/02918/v1.2.1#"
SIGNATURE_TIME_STAMP = "1.2.840.113549.1.9.16.2.14"
ECDSA_SHA256, RSA_SHA256 = "1.2.840.10045.4.3.2", "1.2.840.113549.1.1.11"
MEDIA_TYPES = {".json": "application/json", ".jsonl": "application/x-ndjson", ".html": "text/html",
               ".csv": "text/csv", ".txt": "text/plain", ".pdf": "application/pdf", ".py": "text/x-python",
               ".zip": "application/zip", ".xml": "application/xml", ".cmd": "text/plain", ".sh": "text/plain",
               ".js": "text/javascript", ".css": "text/css"}


class LocalSigner:
    def __init__(self, key, certificate):
        self.key, self.chain = key, [certificate.public_bytes(serialization.Encoding.DER)]
        if isinstance(key, ec.EllipticCurvePrivateKey):
            self.algorithm = ECDSA_SHA256
        elif isinstance(key, rsa.RSAPrivateKey):
            self.algorithm = RSA_SHA256
        else:
            raise ValueError("Unsupported signing key")

    def certificates(self):
        return list(self.chain)

    def sign(self, signed_attributes):
        if self.algorithm == ECDSA_SHA256:
            value = self.key.sign(signed_attributes, ec.ECDSA(hashes.SHA256()))
        else:
            value = self.key.sign(signed_attributes, padding.PKCS1v15(), hashes.SHA256())
        return value, list(self.chain)


def workspace_signer(vault):
    from .pdf_report import identity
    return LocalSigner(*identity(vault))


def data_object(name):
    return name != MIMETYPE_NAME and not name.startswith("META-INF/")


def write_mimetype(archive):
    if archive.infolist():
        raise ValueError("The mimetype entry must be the first entry of an ASiC-E container")
    info = zipfile.ZipInfo(MIMETYPE_NAME, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_STORED
    archive.writestr(info, MIMETYPE)


def is_container(archive):
    infos = archive.infolist()
    if not infos:
        return False
    first = min(infos, key=lambda info: info.header_offset)
    if first.filename != MIMETYPE_NAME or first.header_offset or first.compress_type != zipfile.ZIP_STORED \
            or first.extra or first.file_size != len(MIMETYPE):
        return False
    return archive.read(first) == MIMETYPE


def manifest_xml(objects, signature_name):
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
             '<asic:ASiCManifest xmlns:asic=' + quoteattr(NAMESPACE)
             + ' xmlns:ds="http://www.w3.org/2000/09/xmldsig#">',
             '<asic:SigReference URI=' + quoteattr(signature_name) + ' MimeType="application/x-pkcs7-signature"/>']
    for name, digest in objects:
        suffix = "." + name.rsplit(".", 1)[-1].lower() if "." in name.rsplit("/", 1)[-1] else ""
        lines += ['<asic:DataObjectReference URI=' + quoteattr(quote(name, safe="/-._~"))
                  + ' MimeType=' + quoteattr(MEDIA_TYPES.get(suffix, "application/octet-stream")) + '>',
                  '<ds:DigestMethod Algorithm="http://www.w3.org/2001/04/xmlenc#sha256"/>',
                  '<ds:DigestValue>' + escape(base64.b64encode(bytes.fromhex(digest)).decode())
                  + '</ds:DigestValue>',
                  '</asic:DataObjectReference>']
    lines.append('</asic:ASiCManifest>')
    return ("\n".join(lines) + "\n").encode("utf-8")


def archive_objects(archive, digests=None):
    found = []
    for info in sorted(archive.infolist(), key=lambda item: item.header_offset):
        if not data_object(info.filename) or info.is_dir():
            continue
        if digests is not None:
            if info.filename not in digests:
                raise ValueError("Missing digest for " + info.filename)
            found.append((info.filename, digests[info.filename]))
            continue
        digest = hashlib.sha256()
        with archive.open(info) as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        found.append((info.filename, digest.hexdigest()))
    return found


def attribute(kind, value):
    return _seq(_oid(kind), _set(value))


def cades(content, signer, timestamp=None, when=None):
    chain = signer.certificates()
    certificate = x509.load_der_x509_certificate(chain[0])
    issuer, serial = certificate.issuer.public_bytes(), certificate.serial_number
    when = when or datetime.now(timezone.utc)
    reference = _seq(_tlv(0x04, hashlib.sha256(chain[0]).digest()), _seq(_seq(_tlv(0xA4, issuer)), _int(serial)))
    signed = _set(attribute(CONTENT_TYPE, _oid(DATA)),
                  attribute(SIGNING_TIME, _tlv(0x17, when.strftime("%y%m%d%H%M%SZ").encode())),
                  attribute(MESSAGE_DIGEST, _tlv(0x04, hashlib.sha256(content).digest())),
                  attribute(SIGNING_CERTIFICATE_V2, _seq(_seq(reference))))
    value, returned = signer.sign(signed)
    if not returned or returned[0] != chain[0]:
        raise ValueError("The signer returned a different certificate")
    details = {"format": "CAdES", "level": "B-B", "signing_time": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "certificate_sha256": hashlib.sha256(chain[0]).hexdigest(), "signer": certificate.subject.rfc4514_string()}
    unsigned = []
    if timestamp is not None:
        try:
            token, stamped = timestamp(value)
            unsigned.append(b"\xa1" + _set(attribute(SIGNATURE_TIME_STAMP, token))[1:])
            details.update(level="B-T", timestamp=stamped)
        except Exception as exc:
            details["timestamp_error"] = str(exc)[:500] or type(exc).__name__
    info = _seq(_int(1), _seq(issuer, _int(serial)), _seq(_oid(SHA256)), b"\xa0" + signed[1:],
                _seq(_oid(signer.algorithm)), _tlv(0x04, value), *unsigned)
    body = _seq(_int(1), _set(_seq(_oid(SHA256))), _seq(_oid(DATA)), _tlv(0xA0, b"".join(sorted(returned))),
                _set(info))
    return _seq(_oid(SIGNED_DATA), _tlv(0xA0, body)), details


def seal(archive, digests, signer, timestamp=None):
    manifest = manifest_xml(archive_objects(archive, digests), SIGNATURE)
    signature, details = cades(manifest, signer, timestamp)
    archive.writestr(MANIFEST, manifest)
    archive.writestr(SIGNATURE, signature)
    return {"container": "ASiC-E", "manifest": MANIFEST, "signature": SIGNATURE,
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(), **details}


def reply_token(reply):
    from .verifier.timestamps import children, der
    tag, start, end = der(reply, 0)
    parts = children(reply, start, end) if tag == 0x30 else []
    if len(parts) != 2 or parts[1][0] != 0x30:
        raise ValueError("The timestamp reply carries no token")
    return reply[parts[1][1]:parts[1][3]]


def tsa_timestamp(urls, post):
    from .anchor import timestamp_request
    from .tsa_roots import trusted_roots
    from .verifier.timestamps import timestamp_reply_summary, timestamp_signature

    def stamp(value):
        problems = []
        for url in urls:
            try:
                query = timestamp_request(value)
                reply = post(url, query)
                summary = timestamp_reply_summary(reply, hashlib.sha256(value).digest(), query)
                signed = timestamp_signature(reply, trusted_roots())
                return reply_token(reply), {"service": url, "time": summary["time"], "authority": signed["signer"]}
            except Exception as exc:
                problems.append(url + ": " + (str(exc)[:200] or type(exc).__name__))
        raise ValueError("; ".join(problems) or "No timestamp authority is configured")
    return stamp


ARCHIVE_MANIFEST = "META-INF/ASiCArchiveManifest.xml"
TIMESTAMP_MIME = "application/vnd.etsi.timestamp-token"
DIGEST_VALUE = re.compile(r'<asic:(?:DataObjectReference|SigReference) URI="([^"]+)"[^>]*>(?:\s*<ds:DigestMethod '
                          r'Algorithm="http://www.w3.org/2001/04/xmlenc#sha256"/>\s*<ds:DigestValue>([^<]+)</ds:DigestValue>)?')
SIG_REFERENCE = re.compile(r'<asic:SigReference URI="([^"]+)"')


def references(manifest):
    """The files a manifest names with their SHA-256 (hex), and the signature or time stamp it names."""
    text = manifest.decode("utf-8")
    listed = {}
    for uri, value in DIGEST_VALUE.findall(text):
        if value:
            listed[unquote(uri)] = base64.b64decode(value).hex()
    signer = SIG_REFERENCE.search(text)
    return listed, unquote(signer[1]) if signer else None


def archive_manifest_xml(objects, timestamp_name):
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
             '<asic:ASiCManifest xmlns:asic=' + quoteattr(NAMESPACE)
             + ' xmlns:ds="http://www.w3.org/2000/09/xmldsig#">',
             '<asic:SigReference URI=' + quoteattr(timestamp_name) + ' MimeType=' + quoteattr(TIMESTAMP_MIME) + '/>']
    for name, digest in objects:
        lines += ['<asic:DataObjectReference URI=' + quoteattr(quote(name, safe="/-._~")) + '>',
                  '<ds:DigestMethod Algorithm="http://www.w3.org/2001/04/xmlenc#sha256"/>',
                  '<ds:DigestValue>' + escape(base64.b64encode(bytes.fromhex(digest)).decode()) + '</ds:DigestValue>',
                  '</asic:DataObjectReference>']
    lines.append('</asic:ASiCManifest>')
    return ("\n".join(lines) + "\n").encode("utf-8")


def container_state(archive, roots=()):
    from .external_signature import UNTRUSTED, VERIFIED, parse, verify
    from .verifier.bundles import ASIC_ADDED_MANIFEST, verify_container
    from .verifier.common import MAX_MANIFEST_BYTES, member_digest, read_member
    from .verifier.timestamps import TSA_CHECKED, tst_info

    if not is_container(archive):
        raise ValueError("This file is not an ASiC-E container")
    names = [entry.filename for entry in sorted(archive.infolist(), key=lambda entry: entry.header_offset)
             if not entry.is_dir()]
    digests = {name: member_digest(archive, name) for name in names}
    container = [name for name in names if not data_object(name)]
    result = verify_container(archive, names, container, digests, roots)
    signatures = [(MANIFEST, SIGNATURE)]
    for name in container:
        added = ASIC_ADDED_MANIFEST.fullmatch(name)
        if added:
            signatures.append((name, "META-INF/signature" + added[1] + ".p7s"))
    for manifest_name, signature_name in signatures:
        signature = read_member(archive, signature_name, MAX_MANIFEST_BYTES)
        checked = verify(signature, read_member(archive, manifest_name, MAX_MANIFEST_BYTES), roots=roots)
        if checked["state"] not in (UNTRUSTED, VERIFIED):
            raise ValueError("The signature of " + manifest_name + " could not be verified")
        if any(s.get("timestamp") and not s["timestamp"]["verified"] for s in checked["signers"]):
            raise ValueError("The signature time stamp of " + manifest_name + " could not be verified")
    stamps = result.get("archive_timestamps", [])
    if roots and any(stamp["signature"] != TSA_CHECKED for stamp in stamps):
        raise ValueError("An archive time stamp does not chain to a trusted authority")
    if stamps:
        name = stamps[-1]["timestamp"]
        cms = parse(read_member(archive, name, MAX_MANIFEST_BYTES))
        latest = {"name": name, "cms": cms, "kind": "archive_timestamp", "time": tst_info(cms["content"])["time"]}
    else:
        latest = {"name": SIGNATURE, "cms": parse(read_member(archive, SIGNATURE, MAX_MANIFEST_BYTES)),
                  "kind": "signature", "time": None}
    return names, digests, [stamp["manifest"] for stamp in stamps], latest


def renew_container(source, target, *, tsa_urls, fetch, roots=None, when=None, max_gib=None):
    from .verifier.common import open_archive

    try:
        with open_archive(source, max_gib=max_gib) as archive:
            return _renew_container(archive, target, tsa_urls, fetch, roots, when)
    except zipfile.BadZipFile as exc:
        raise ValueError("Cannot read the ASiC-E container: " + str(exc)) from exc


def _renew_container(archive, target, tsa_urls, fetch, roots, when):
    from .external_signature import find_signer
    from .pades import RENEWAL_LIMITS, chain, complete, revocation, stamp
    from .tsa_roots import trusted_roots
    from .verify import stamp_time
    roots = list(trusted_roots() if roots is None else roots)
    when = when or datetime.now(timezone.utc)
    order, digests, archives, latest = container_state(archive, roots)
    number = len(archives)
    renamed = {}
    if ARCHIVE_MANIFEST in order:
        renamed[ARCHIVE_MANIFEST] = "META-INF/ASiCArchiveManifest%03d.xml" % number
    certificates = [x509.load_der_x509_certificate(item) for item in latest["cms"]["certificates"]]
    leaf = find_signer(latest["cms"]["signers"][0]["sid"], latest["cms"]["certificates"])
    if leaf is None:
        raise ValueError("The latest proof of the container does not carry its signer certificate")
    path = complete(chain(x509.load_der_x509_certificate(leaf), [*certificates, *roots], roots), roots)
    validation = {}
    for index, (subject, issuer) in enumerate(zip(path, path[1:]), 1):
        kind, answer, extra = revocation(subject, issuer, fetch, when)
        validation["META-INF/validation/renewal%03d/%s-%d.der" % (number + 1, kind, index)] = answer
    for index, certificate in enumerate(path, 1):
        validation["META-INF/validation/renewal%03d/certificate-%d.der" % (number + 1, index)] = \
            certificate.public_bytes(serialization.Encoding.DER)
    copies = [(name, renamed.get(name, name)) for name in order if name != MIMETYPE_NAME]
    objects = [(dest, digests[src]) for src, dest in copies]
    objects.extend((name, hashlib.sha256(validation[name]).hexdigest()) for name in sorted(validation))
    timestamp_name = "META-INF/timestamp%03d.tst" % (number + 1)
    output_names = [name for name, _ in objects] + [ARCHIVE_MANIFEST, timestamp_name]
    if len(set(output_names)) != len(output_names):
        raise ValueError("The new archive entries overlap existing names")
    manifest = archive_manifest_xml(objects, timestamp_name)
    proof = stamp(manifest, tsa_urls, fetch, roots)
    target = Path(target)
    stream = target.open("xb")
    try:
        with stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as out:
            write_mimetype(out)
            for original, dest in copies:
                info = zipfile.ZipInfo(dest)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.file_size = archive.getinfo(original).file_size
                digest = hashlib.sha256()
                with archive.open(original) as src, out.open(info, "w") as dst:
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        digest.update(chunk)
                        dst.write(chunk)
                if digest.hexdigest() != digests[original]:
                    raise ValueError("The source changed during renewal: " + original)
            for name in sorted(validation):
                out.writestr(name, validation[name])
            out.writestr(ARCHIVE_MANIFEST, manifest)
            out.writestr(timestamp_name, proof["token"])
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return {"operation": "renewed", "format": "ASiC-E", "archive_manifest": ARCHIVE_MANIFEST,
            "timestamp_file": timestamp_name, "renamed": renamed,
            "previous": {"kind": latest["kind"], "file": latest["name"],
                         "time": latest["time"] and stamp_time(latest["time"])},
            "validation_data": {"files": len(validation)},
            "timestamp": {"time": proof["time"], "authority": proof["url"]}, "limitations": list(RENEWAL_LIMITS)}
