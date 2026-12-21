from .common import (
    re,
)
from .evidence_records import ers_reply
from .timestamps import (
    der,
    hashed,
    stamp_time,
    timestamp_token,
    tsa_signature_check,
    tst_info,
)
PDF_WHITESPACE, PDF_DELIMITERS = b"\x00\t\n\x0c\r ", b"()<>[]{}/%"
PDF_REFERENCE = re.compile(rb"(\d+)\s+(\d+)\s+R(?![^\s()<>\[\]{}/%])")
PDF_WORD = re.compile(rb"[^\s()<>\[\]{}/%]+")
PDF_SUBSECTION = re.compile(rb"\s*(\d+)\s+(\d+)[ \t]*\r?\n")
PDF_OBJECT = re.compile(rb"(\d+)\s+(\d+)\s+obj(?![^\s()<>\[\]{}/%])")
PDF_REVISION_END = re.compile(rb"startxref\s+(\d+)\s+%%EOF[ \t]*(?:\r\n|\r|\n)?")
PDF_LAST_REVISION = re.compile(rb"startxref\s+(\d+)\s+%%EOF\s*$")
PDF_XREF_ENTRY = re.compile(rb"\d{10} \d{5} [nf](?: \r| \n|\r\n)")
# Tokens a reader looks for when it rebuilds a damaged file; an appended revision may hold them only where they count.
PDF_OBJECT_TOKEN = re.compile(rb"\d[\s\x00]*obj")
PDF_STRUCTURE_TOKEN = re.compile(rb"startxref|xref|trailer|%%EOF")
PDF_BYTE_RANGE = re.compile(rb"/ByteRange\s*\[\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*\]")
PDF_ADDED_STREAM_KEYS = {"Length", "Filter", "DecodeParms"}
PDF_WIDGET_KEYS = {"Type", "Subtype", "FT", "F", "Rect", "P", "T", "V", "Lock", "SV"}
PDF_CATALOG_CHANGES = {"DSS", "AcroForm", "Extensions", "Version"}
PDF_FORM_CHANGES = {"Fields", "SigFlags"}
PDF_TRAILER_KEYS = {"Size", "Root", "Info", "ID", "Prev"}


class PdfName(str):
    """A PDF name, without its slash."""


class PdfRef(tuple):
    """An indirect reference: object number and generation."""


class PdfRaw(bytes):
    """Any other PDF token, as written."""


def pdf_skip(data, pos):
    while pos < len(data):
        if data[pos] in PDF_WHITESPACE:
            pos += 1
        elif data[pos] == 0x25:
            while pos < len(data) and data[pos] not in b"\r\n":
                pos += 1
        else:
            break
    return pos


def pdf_blank(data, pos):
    """Skips white space only: a comment between the parts of a later revision can redirect a reader."""
    while pos < len(data) and data[pos] in PDF_WHITESPACE:
        pos += 1
    return pos


def pdf_parse(data, pos):
    pos = pdf_skip(data, pos)
    if data.startswith(b"<<", pos):
        found, pos = {}, pos + 2
        while not data.startswith(b">>", pdf_skip(data, pos)):
            key, pos = pdf_parse(data, pos)
            if not isinstance(key, PdfName):
                raise ValueError("Malformed PDF dictionary")
            if key in found:
                raise ValueError("A PDF dictionary names " + key + " twice")
            found[key], pos = pdf_parse(data, pos)
        return found, pdf_skip(data, pos) + 2
    if data.startswith(b"[", pos):
        items, pos = [], pos + 1
        while not data.startswith(b"]", pdf_skip(data, pos)):
            item, pos = pdf_parse(data, pos)
            items.append(item)
        return items, pdf_skip(data, pos) + 1
    if data.startswith(b"/", pos):
        end = pos + 1
        while end < len(data) and data[end] not in PDF_WHITESPACE + PDF_DELIMITERS:
            end += 1
        return PdfName(data[pos + 1:end].decode("latin-1")), end
    if data.startswith(b"(", pos):
        depth, end = 0, pos
        while True:
            if data[end] == 0x5C:
                end += 2
                continue
            depth += (data[end] == 0x28) - (data[end] == 0x29)
            end += 1
            if depth == 0:
                return PdfRaw(data[pos:end]), end
    if data.startswith(b"<", pos):
        end = data.index(b">", pos) + 1
        return PdfRaw(data[pos:end]), end
    found = PDF_REFERENCE.match(data, pos) or PDF_WORD.match(data, pos)
    if not found:
        raise ValueError("Malformed PDF object")
    return (PdfRef((int(found[1]), int(found[2]))) if found.re is PDF_REFERENCE else PdfRaw(found[0])), found.end()


def pdf_xref_section(data, at):
    """One cross-reference table at offset at: its entries (None for a free object) and its trailer."""
    if not data.startswith(b"xref", at):
        raise ValueError("PDF files with cross-reference streams are not supported")
    entries, listed, pos = {}, set(), at + 4
    try:
        while (section := PDF_SUBSECTION.match(data, pos)):
            first, count, pos = int(section[1]), int(section[2]), section.end()
            for index in range(count):
                entry = data[pos + 20 * index:pos + 20 * index + 20]
                if not PDF_XREF_ENTRY.fullmatch(entry):
                    raise ValueError("Unreadable PDF cross-reference table")
                if first + index in listed:
                    raise ValueError("A PDF cross-reference table lists object " + str(first + index) + " twice")
                listed.add(first + index)
                entries[(first + index, int(entry[11:16]))] = int(entry[:10]) if entry[17:18] == b"n" else None
            pos += 20 * count
        head = re.compile(rb"\s*trailer").match(data, pos)
        if not head:
            raise ValueError("The PDF cross-reference table has no trailer")
        trailer, end = pdf_parse(data, head.end())
    except (IndexError, KeyError, TypeError) as exc:
        raise ValueError("Unreadable PDF cross-reference table") from exc
    if not isinstance(trailer, dict):
        raise ValueError("Unreadable PDF cross-reference table")
    return entries, trailer, end


def pdf_xref(data, at):
    """Every object offset of the revision whose cross-reference table starts at at, newest entry first, and the
    revision's own trailer."""
    offsets, trailer, seen = {}, None, set()
    while at is not None and at not in seen:
        seen.add(at)
        entries, found, _ = pdf_xref_section(data, at)
        for (number, _), offset in entries.items():
            offsets.setdefault(number, offset)
        trailer = trailer or found
        prev = found.get("Prev")
        at = int(prev) if isinstance(prev, PdfRaw) and prev.isdigit() else None
    return offsets, trailer


def pdf_object(data, offsets, number):
    at = offsets.get(number)
    head = PDF_OBJECT.match(data, at) if at is not None else None
    if not head or int(head[1]) != number:
        raise ValueError("PDF object " + str(number) + " is missing")
    try:
        value, end = pdf_parse(data, head.end())
    except (IndexError, ValueError) as exc:
        raise ValueError("PDF object " + str(number) + " is unreadable") from exc
    return value, data.startswith(b"stream", pdf_skip(data, end))


def pdf_increments(data, start):
    """The revisions appended after offset start, read object by object up to the end of the file: their objects,
    cross-reference entries, trailer and end. Anything else between them is refused."""
    revisions, objects, pos, begin = [], {}, start, start
    while True:
        pos = pdf_blank(data, pos)
        if pos >= len(data):
            break
        head = PDF_OBJECT.match(data, pos)
        if head:
            value, end = pdf_parse(data, head.end())
            end, stream = pdf_skip(data, end), False
            if data.startswith(b"stream", end):
                length = value.get("Length") if isinstance(value, dict) else None
                if not isinstance(length, PdfRaw) or not length.isdigit():
                    raise ValueError("A later PDF revision has a stream without a direct length")
                body = end + 6 + (2 if data.startswith(b"\r\n", end + 6) else 1)
                end, stream = pdf_skip(data, body + int(length)), True
                if not data.startswith(b"endstream", end):
                    raise ValueError("A later PDF revision has a stream of another length than it states")
                end = pdf_skip(data, end + 9)
            if not data.startswith(b"endobj", end):
                raise ValueError("A later PDF revision has an unterminated object")
            reference = (int(head[1]), int(head[2]))
            if reference in objects:
                raise ValueError("A later PDF revision writes object " + str(reference[0]) + " twice")
            objects[reference] = {"at": pos, "end": end + 6, "value": value, "stream": stream}
            pos = end + 6
            continue
        if data.startswith(b"xref", pos):
            entries, trailer, end = pdf_xref_section(data, pos)
            closing = PDF_REVISION_END.match(data, pdf_blank(data, end))
            if not closing or int(closing[1]) != pos:
                raise ValueError("A later PDF revision does not end with its cross-reference offset")
            if entries != {reference: item["at"] for reference, item in objects.items()}:
                raise ValueError("The cross-reference table of a later PDF revision does not list exactly its objects")
            added = data[begin:closing.end()]
            if (len(PDF_OBJECT_TOKEN.findall(added)) != len(objects)
                    or PDF_STRUCTURE_TOKEN.findall(added) != [b"xref", b"trailer", b"startxref", b"%%EOF"]):
                raise ValueError("A later PDF revision hides objects or a cross-reference table inside its data")
            revisions.append({"objects": objects, "trailer": trailer, "xref": pos, "end": closing.end()})
            objects, pos, begin = {}, closing.end(), closing.end()
            continue
        raise ValueError("A later PDF revision holds data that is neither an object nor a cross-reference table")
    if objects:
        raise ValueError("Objects follow the last PDF revision without a cross-reference table")
    return revisions


def pdf_widget(value):
    return (isinstance(value, dict) and value.get("Subtype") == "Widget" and value.get("FT") == "Sig"
            and set(value) <= PDF_WIDGET_KEYS)


def pdf_extended(old, new, widgets):
    return (isinstance(old, list) and isinstance(new, list) and new[:len(old)] == old
            and all(isinstance(item, PdfRef) and item in widgets for item in new[len(old):]))


def pdf_changed(old, new):
    return {key for key in set(old) | set(new) if old.get(key) != new.get(key)}


def pdf_document_timestamp(data, item, revision):
    """A document time stamp of a later revision: its byte range must end where its revision ends and its RFC 3161
    imprint must match the bytes it covers. Only its own contents may lie outside the range."""
    value = item["value"]
    found = value.get("ByteRange")
    if not isinstance(found, list) or len(found) != 4 or not all(isinstance(item, PdfRaw) and item.isdigit()
                                                                 for item in found) \
            or value.get("SubFilter") != "ETSI.RFC3161":
        raise ValueError("A later PDF revision has a document time stamp TgWitness cannot read")
    a, b, c, d = map(int, found)
    if a != 0 or not item["at"] < b < c < item["end"] or c + d != revision["end"] or data[b:b + 1] != b"<"             or data[c - 1:c] != b">" or data[item["at"]:item["end"]].count(b"/ByteRange") != 1:
        raise ValueError("A document time stamp does not cover its whole PDF revision")
    contents = bytes.fromhex(data[b + 1:c - 1].decode("ascii"))
    _, _, end = der(contents, 0)
    reply = ers_reply(contents[:end])
    info = tst_info(timestamp_token(reply)["tst"])
    if info["hash"] != hashed(info["algorithm"], data[:b] + data[c:c + d]):
        raise ValueError("A document time stamp covers other bytes than its PDF revision")
    status, _ = tsa_signature_check(reply, ())
    return {"time": stamp_time(info["time"]), "covers_bytes": c + d, "signature": status}


def pdf_size(trailer):
    size = trailer.get("Size")
    if not isinstance(size, PdfRaw) or not size.isdigit():
        raise ValueError("A PDF trailer does not state the number of its objects")
    return int(size)


def pdf_later_revisions(data, signed_end):
    """Revisions added after the revision a TgWitness signature covers. Only validation data (a document security
    store and its streams), invisible signature fields, document time stamps and the dictionary entries that hold
    them may change; any other change, such as page content, annotations or fonts, is refused."""
    base = PDF_LAST_REVISION.search(data[:signed_end])
    if not base:
        raise ValueError("The signed PDF revision does not end with a cross-reference offset")
    offsets, trailer = pdf_xref(data, int(base[1]))
    root, before, size = trailer.get("Root"), int(base[1]), pdf_size(trailer)
    revisions = pdf_increments(data, signed_end)
    if not revisions:
        raise ValueError("Bytes follow the signed PDF revision without forming a revision")
    stamps, others, validation, widgets, earlier = [], 0, False, set(), []

    def previous(reference):
        for revision in reversed(earlier):
            if reference in revision["objects"]:
                item = revision["objects"][reference]
                return item["value"], item["stream"]
        if offsets.get(reference[0]) is not None:
            return pdf_object(data, offsets, reference[0])
        return None, False

    def form_extended(old, new):
        return (isinstance(new, dict) and isinstance(old, (dict, type(None)))
                and pdf_changed(old or {}, new) <= PDF_FORM_CHANGES
                and pdf_extended((old or {}).get("Fields", []), new.get("Fields"), widgets))
    for number, revision in enumerate(revisions, 2):
        if revision["trailer"].get("Root") != root or "Encrypt" in revision["trailer"]:
            raise ValueError("PDF revision " + str(number) + " changes the document root or its encryption")
        if (not set(revision["trailer"]) <= PDF_TRAILER_KEYS or revision["trailer"].get("Prev") != b"%d" % before
                or revision["trailer"].get("Info", trailer.get("Info")) != trailer.get("Info")):
            raise ValueError("PDF revision " + str(number) + " does not continue the revision before it")
        grown = pdf_size(revision["trailer"])
        if grown < size or any(reference[0] >= grown for reference in revision["objects"]):
            raise ValueError("PDF revision " + str(number) + " states a wrong number of objects")
        before, size = revision["xref"], grown
        widgets.update(reference for reference, item in revision["objects"].items() if pdf_widget(item["value"]))
        for reference, item in sorted(revision["objects"].items()):
            value, (old, old_stream) = item["value"], previous(reference)
            where = "PDF revision " + str(number) + " "
            if old is None:
                if item["stream"]:
                    if not isinstance(value, dict) or not set(value) <= PDF_ADDED_STREAM_KEYS:
                        raise ValueError(where + "adds a stream that is not validation data")
                    validation = True
                elif isinstance(value, dict) and value.get("Type") == "DSS":
                    validation = True
                elif isinstance(value, dict) and value.get("Type") == "DocTimeStamp":
                    stamps.append(pdf_document_timestamp(data, item, revision))
                elif isinstance(value, dict) and value.get("Type") == "Sig" and "ByteRange" in value:
                    others += 1
                elif not pdf_widget(value):
                    raise ValueError(where + "adds object " + str(reference[0]) + ", which is neither validation data "
                                     "nor an invisible signature field")
                continue
            if item["stream"] or old_stream:
                raise ValueError(where + "replaces stream " + str(reference[0]))
            if isinstance(old, list):
                if not pdf_extended(old, value, widgets):
                    raise ValueError(where + "changes array " + str(reference[0]))
                continue
            if not isinstance(old, dict) or not isinstance(value, dict):
                raise ValueError(where + "changes object " + str(reference[0]))
            changed = pdf_changed(old, value)
            if old.get("Type") == "DSS" and value.get("Type") == "DSS":
                validation = True
            elif old.get("Type") == "Catalog":
                if not changed <= PDF_CATALOG_CHANGES or value.get("Type") != "Catalog" or (
                        "AcroForm" in changed and not form_extended(old.get("AcroForm"), value.get("AcroForm"))):
                    raise ValueError(where + "changes the document catalog beyond its form and validation entries")
            elif old.get("Type") == "Page":
                annots = old.get("Annots", [])
                if not changed <= {"Annots"} or value.get("Type") != "Page" or (
                        "Annots" in changed and not pdf_extended(annots, value.get("Annots"), widgets)):
                    raise ValueError(where + "changes page " + str(reference[0]) + " beyond adding a signature field")
            elif "Fields" in old:
                if not form_extended(old, value):
                    raise ValueError(where + "changes the form beyond adding a signature field")
            else:
                raise ValueError(where + "changes object " + str(reference[0]))
        earlier.append(revision)
    if len(PDF_BYTE_RANGE.findall(data, signed_end)) != len(stamps) + others:
        raise ValueError("A later PDF revision holds a byte range outside a signature or time stamp")
    return {"revisions": len(revisions), "document_timestamps": stamps, "validation_data": validation,
            "other_signatures": others, "covered_to_end": bool(stamps) and stamps[-1]["covers_bytes"] == len(data)}
