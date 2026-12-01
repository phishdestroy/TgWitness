from .common import (
    MAX_MANIFEST_BYTES,
    MAX_UNCOMPRESSED_GIB,
    Ed25519PublicKey,
    Path,
    VerifierTooOld,
    base64,
    failure_detail,
    hashlib,
    member_digest,
    open_archive,
    re,
    read_member,
    strict_json,
    tempfile,
    zipfile,
)
GROUP_FORMATS = ("tgwitness-group-export-v1", "tgwitness-group-export-v2")
GROUP_SIGNATURE = "manifest.signature.json"
GROUP_FILES = ("index.html", "verify.py")
GROUP_MEMBER = re.compile(r"accounts/[A-Za-z0-9._-]{1,64}\.zip")
GROUP_HEX = re.compile(r"[0-9a-f]{64}")


def group_format(path, max_gib=None):
    try:
        with open_archive(path, max_gib) as archive:
            value = strict_json(read_member(archive, "manifest.json", MAX_MANIFEST_BYTES))
    except (OSError, KeyError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile):
        return None
    value = value.get("format") if isinstance(value, dict) else None
    return value if isinstance(value, str) and value.startswith("tgwitness-group-export-") else None


def group_accounts(statement):
    accounts, version = statement.get("accounts"), statement["format"]
    if not isinstance(accounts, list) or not accounts:
        raise ValueError("The group manifest lists no workspace archives")
    texts = ("workspace_id", "label", "file", "sha256", "signing_key_fingerprint")
    for item in accounts:
        if (not isinstance(item, dict) or any(not isinstance(item.get(name), str) for name in texts)
                or type(item.get("bytes")) is not int or item["bytes"] < 0 or not GROUP_MEMBER.fullmatch(item["file"])
                or not GROUP_HEX.fullmatch(item["sha256"]) or not GROUP_HEX.fullmatch(item["signing_key_fingerprint"])):
            raise ValueError("Malformed workspace entry in the group manifest")
        if version != GROUP_FORMATS[0] and (type(item.get("records")) is not int or not isinstance(item.get("head_hash"), str)):
            raise ValueError("Malformed workspace entry in the group manifest")
    for name in ("workspace_id", "file"):
        if len({item[name] for item in accounts}) != len(accounts):
            raise ValueError("The group manifest lists a workspace archive twice")
    return accounts


def group_scope(statement, accounts):
    group = statement.get("group")
    if not isinstance(group, dict) or not isinstance(group.get("id"), str) or not isinstance(group.get("label"), str):
        raise ValueError("The group manifest does not name its group")
    if statement["format"] == GROUP_FORMATS[0]:
        return {"id": group["id"], "label": group["label"], "scope": "not stated", "members": None}, None, []
    members = group.get("members")
    if (group.get("scope") not in ("group", "selection") or not isinstance(members, list)
            or any(not isinstance(item, str) for item in members) or len(set(members)) != len(members)):
        raise ValueError("The group manifest does not state its membership")
    listed = {item["workspace_id"] for item in accounts}
    if listed - set(members):
        raise ValueError("The group manifest includes a workspace outside its stated membership")
    missing = [item for item in members if item not in listed]
    return ({"id": group["id"], "label": group["label"], "scope": group["scope"], "members": len(members)},
            not missing, missing)


def group_member(archive, account, scratch, room, pins):
    from .bundles import verify_bundle
    from .chain import is_format
    name = account["file"]
    if account["bytes"] != archive.getinfo(name).file_size:
        raise ValueError("size differs from the group manifest")
    copy, digest = scratch / "member.zip", hashlib.sha256()
    with archive.open(name) as source, copy.open("wb") as target:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
            target.write(chunk)
    try:
        if digest.hexdigest() != account["sha256"]:
            raise ValueError("SHA-256 differs from the group manifest: the archive was replaced or changed")
        if room <= 0:
            raise ValueError("the group exceeds the verifier's size limit; raise it with --max-gib")
        with open_archive(copy, room / 1024**3) as inner:
            size = sum(info.file_size for info in inner.infolist())
            kind = strict_json(read_member(inner, "manifest.json", MAX_MANIFEST_BYTES)).get("format")
        if isinstance(kind, str) and kind.startswith("tgwitness-group-export-"):
            raise ValueError("a group archive inside a group archive is not accepted")
        if not is_format(kind, "evidence-v1"):
            raise ValueError("not a TgWitness evidence archive")
        checked = verify_bundle(copy, None, max_gib=room / 1024**3)
        if checked["fingerprint"] != account["signing_key_fingerprint"]:
            raise ValueError("signed by another key than the group manifest names")
        if "records" in account and (checked["events"] != account["records"] or checked["head_hash"] != account["head_hash"]):
            raise ValueError("its journal differs from the group manifest")
    finally:
        copy.unlink(missing_ok=True)
    coverage = checked.get("coverage") or {}
    return size, {"workspace_id": account["workspace_id"], "label": account["label"], "file": name,
                  "sha256": account["sha256"], "bytes": account["bytes"], "fingerprint": checked["fingerprint"],
                  "key": "pinned" if checked["fingerprint"] in pins else "named_by_group_key",
                  "events": checked["events"], "head_hash": checked["head_hash"],
                  "first_record": coverage.get("first_record"), "last_record": coverage.get("last_record"),
                  "assurance": (checked.get("assurance") or {}).get("tier"), "packing_check": account.get("checked")}


def verify_group(path, expected_fingerprint=None, member_fingerprints=(), max_gib=None):
    from .chain import canonical, fingerprint
    pins = set(member_fingerprints or ())
    room = (MAX_UNCOMPRESSED_GIB if max_gib is None else max_gib) * 1024**3
    with open_archive(path, max_gib) as archive:
        names = archive.namelist()
        statement = strict_json(read_member(archive, "manifest.json", MAX_MANIFEST_BYTES))
        if not isinstance(statement, dict) or statement.get("format") not in GROUP_FORMATS:
            raise VerifierTooOld("Unsupported group archive format")
        seal = strict_json(read_member(archive, GROUP_SIGNATURE))
        if not isinstance(seal, dict) or not isinstance(seal.get("public_key"), str) or not isinstance(seal.get("signature"), str):
            raise ValueError(GROUP_SIGNATURE + " is not a group archive signature")
        organizer = fingerprint(seal["public_key"])
        if seal.get("signing_key_fingerprint") != organizer:
            raise ValueError("The group signature names another key than the one it carries")
        if expected_fingerprint and organizer != expected_fingerprint:
            raise ValueError("Public key differs from the independently trusted fingerprint")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(seal["public_key"], validate=True)).verify(
            base64.b64decode(seal["signature"], validate=True), canonical(statement))
        accounts = group_accounts(statement)
        files = statement.get("files", {}) if statement["format"] != GROUP_FORMATS[0] else {}
        if (not isinstance(files, dict) or set(files) - set(GROUP_FILES)
                or any(not isinstance(value, str) or not GROUP_HEX.fullmatch(value) for value in files.values())):
            raise ValueError("Malformed file list in the group manifest")
        group, complete, missing = group_scope(statement, accounts)
        expected = {"manifest.json", GROUP_SIGNATURE, *files, *(item["file"] for item in accounts)}
        extra = sorted(set(names) - expected)
        if extra:
            raise ValueError("Unexpected ZIP member(s) in the group archive: " + ", ".join(extra[:20]))
        absent = [name for name in files if name not in names]
        if absent:
            raise ValueError("Missing group archive file(s): " + ", ".join(absent))
        for name, value in files.items():
            if member_digest(archive, name) != value:
                raise ValueError("File hash mismatch: " + name)
        rows, problems = [], []
        with tempfile.TemporaryDirectory(prefix="tgwitness-group-") as scratch:
            for account in accounts:
                where = account["label"] + " (" + account["workspace_id"] + ")"
                if account["file"] not in names:
                    problems.append(where + ": archive missing from the group")
                    continue
                try:
                    size, row = group_member(archive, account, Path(scratch), room, pins)
                except Exception as exc:
                    problems.append(where + ": " + (failure_detail(exc) or type(exc).__name__))
                    continue
                room -= size
                rows.append(row)
    if problems:
        raise ValueError("Group archive verified in part: " + str(len(rows)) + " of " + str(len(accounts))
                         + " workspace archives passed; " + "; ".join(problems[:20]))
    unused = pins - {row["fingerprint"] for row in rows}
    if unused:
        raise ValueError("--member-fingerprint matches no workspace archive in this group: " + ", ".join(sorted(unused)))
    return {"format": statement["format"], "group": group, "created_at": statement.get("created_at"),
            "fingerprint": organizer, "key_pinned": bool(expected_fingerprint), "accounts": rows,
            "complete": complete, "not_included": missing, "events": sum(row["events"] for row in rows),
            "files_checked": len(rows) + len(files), "index": "index.html" if "index.html" in files else None}


def group_lines(result):
    group, rows = result["group"], result["accounts"]
    lines = ["The group key " + result["fingerprint"][:16] + "… signs which workspace archives belong to this set, with "
             "their sizes and SHA-256; it does not sign their records. "
             + ("It matches the fingerprint you supplied." if result["key_pinned"]
                else "Compare it with a fingerprint you retained (--fingerprint).")]
    for row in rows:
        lines.append(row["label"] + " (" + row["workspace_id"] + "): " + str(row["events"]) + " records, "
                     + str(row["first_record"]) + " – " + str(row["last_record"]) + ", key " + row["fingerprint"][:16] + "… "
                     + ("matches a fingerprint you supplied" if row["key"] == "pinned"
                        else "is trusted only because the group key names it; pin it with --member-fingerprint")
                     + "; archive verified with its own key.")
    if result["complete"] is None:
        lines.append("This " + result["format"] + " archive does not state the full membership of its group.")
    elif result["complete"]:
        lines.append(("All " + str(group["members"]) + " workspaces of the group are included."
                      if group["scope"] == "group" else str(len(rows)) + " selected workspaces are included."))
    else:
        lines.append("Partial set: " + str(len(rows)) + " of " + str(group["members"]) + " workspaces; not included: "
                     + ", ".join(result["not_included"]) + ".")
    lines.append("Each workspace keeps its own journal and key; no record chain links the workspaces of this set.")
    return lines
