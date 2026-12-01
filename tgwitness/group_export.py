import asyncio
import hashlib
import html
import json
import re
import tempfile
import threading
import zipfile
from pathlib import Path

from fastapi import Depends, HTTPException, Request

from . import export_history
from .downloads import TemporaryDownload, delivery, heavy_slots
from .store import canonical, utcnow
from .verify import fingerprint, verify_bundle

FORMAT = "tgwitness-group-export-v2"
VERIFIER = Path(__file__).with_name("verify.py")
CHUNK = 1024 * 1024


class Stopped(Exception):
    pass


def safe(label):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-.")[:40] or "account"


def check_member(path, public_key):
    checked = verify_bundle(path, fingerprint(public_key))
    coverage = checked.get("coverage") or {}
    return {"records": checked["events"], "head_hash": checked["head_hash"],
            "period": {"from": coverage.get("first_record"), "to": coverage.get("last_record")}}


def store_member(archive, part, inner, stop):
    digest, info = hashlib.sha256(), zipfile.ZipInfo.from_file(part, inner)
    with part.open("rb") as source, archive.open(info, "w") as target:
        for chunk in iter(lambda: source.read(CHUNK), b""):
            if stop.is_set():
                raise Stopped()
            digest.update(chunk)
            target.write(chunk)
    return digest.hexdigest(), info.file_size


def index_page(statement, organizer):
    e, group = html.escape, statement["group"]
    rows = "".join(
        "<tr><td>" + e(a["label"]) + "<br><code>" + e(a["workspace_id"]) + "</code></td><td>" + e(str(a["period"]["from"]))
        + " – " + e(str(a["period"]["to"])) + "</td><td>" + str(a["records"]) + "</td><td><code>" + e(a["file"]) + "</code><br>"
        + str(a["bytes"]) + " bytes</td><td><code>" + a["sha256"] + "</code></td><td><code>" + a["signing_key_fingerprint"]
        + "</code></td><td>" + e(a["checked"]["status"]) + "<br>" + e(a["checked"]["at"]) + "</td></tr>"
        for a in statement["accounts"])
    scope = ("all " + str(len(group["members"])) + " workspaces of the group" if group["scope"] == "group"
             else str(len(group["members"])) + " selected workspaces")
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,"
            "initial-scale=1\"><title>TgWitness group archive · " + e(group["label"]) + "</title><style>body{font:14px/1.5 "
            "system-ui,sans-serif;margin:24px;color:#1b1f24}table{border-collapse:collapse;width:100%}td,th{border:1px solid "
            "#ccd;padding:6px;vertical-align:top;text-align:left}code{font-size:12px;word-break:break-all}</style></head><body>"
            "<h1>TgWitness group archive</h1><p>" + e(group["label"]) + " · " + scope + " · created "
            + e(statement["created_at"]) + "</p><p>Group key fingerprint: <code>" + organizer + "</code>. It signs manifest.json: "
            "which workspace archives belong to this set, with their sizes and SHA-256. It does not sign their records.</p>"
            "<p>Each workspace archive keeps its own journal and signing key; no record chain links the workspaces. Check the "
            "whole set with <code>python verify.py THIS-FILE.zip --fingerprint " + organizer + "</code> and add "
            "<code>--member-fingerprint</code> for each workspace key you retained on your own.</p><table><tr><th>Workspace"
            "</th><th>Period</th><th>Records</th><th>Archive</th><th>SHA-256</th><th>Signing key fingerprint</th><th>Checked "
            "when packed</th></tr>" + rows + "</table><p>This page and verify.py are listed with their SHA-256 in the signed "
            "manifest. The checks above were made by the panel while it packed the set; verify.py repeats them.</p>"
            "</body></html>")


def bundle(directory, group, members, parts, vault, stop):
    handle, name = tempfile.mkstemp(prefix="tgwitness-group-", suffix=".zip", dir=directory)
    path = Path(name)
    try:
        with open(handle, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_STORED) as archive:
            accounts, sources = [], VERIFIER.read_bytes()
            for workspace_id, label, part, public_key in parts:
                if stop.is_set():
                    raise Stopped()
                try:
                    found = check_member(part, public_key)
                except Exception as exc:
                    raise HTTPException(409, "A workspace archive did not pass verification, so the group archive was not "
                                             "made: " + label + " (" + (str(exc) or type(exc).__name__)[:300] + ")") from None
                inner = "accounts/" + safe(label) + "-" + workspace_id[:8] + ".zip"
                digest, size = store_member(archive, part, inner, stop)
                accounts.append({"workspace_id": workspace_id, "label": label, "file": inner, "sha256": digest, "bytes": size,
                                 "signing_key_fingerprint": fingerprint(public_key), **found,
                                 "checked": {"status": "verified", "at": utcnow(),
                                             "verifier_sha256": hashlib.sha256(sources).hexdigest()}})
            if stop.is_set():
                raise Stopped()
            statement = {"format": FORMAT, "group": {"id": group["id"], "label": group["label"],
                                                     "scope": "selection" if group is SELECTION else "group",
                                                     "members": list(members)},
                         "created_at": utcnow(), "accounts": accounts}
            page = index_page(statement, fingerprint(vault.public_key)).encode("utf-8")
            archive.writestr("index.html", page)
            archive.writestr("verify.py", sources)
            statement["files"] = {"index.html": hashlib.sha256(page).hexdigest(),
                                  "verify.py": hashlib.sha256(sources).hexdigest()}
            archive.writestr("manifest.json", json.dumps(statement, ensure_ascii=False, indent=2))
            archive.writestr("manifest.signature.json", json.dumps(
                {"signature": vault.sign(canonical(statement)), "public_key": vault.public_key,
                 "signing_key_fingerprint": fingerprint(vault.public_key)}))
        return path, accounts
    except BaseException:
        path.unlink(missing_ok=True)
        raise


async def pack(*args):
    stop = threading.Event()
    async with heavy_slots():
        work = asyncio.create_task(asyncio.to_thread(bundle, *args, stop))
        try:
            return await asyncio.shield(work)
        except BaseException:
            stop.set()
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not work.cancelled() and work.exception() is None:
                work.result()[0].unlink(missing_ok=True)
            raise


SELECTION = {"id": "selection", "label": "Selected accounts"}


async def export(app, request, group_id, language=None):
    registry = app.state.profiles
    try:
        group = registry._group(group_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    members = registry.members(group_id)
    if not members:
        raise HTTPException(409, "This group has no accounts to export.")
    return await export_members(app, request, members, group, language)


async def export_members(app, request, members, group, language=None):
    registry, store = app.state.profiles, app.state.store
    if any(registry.entries[p].get("app") is None for p in members):
        raise HTTPException(409, "Every account of the group must be available to export it.")
    from .profiles import WorkspaceClosing, hold
    try:
        for workspace_id in members:
            hold(registry.entries[workspace_id]["app"].state, "group export")
    except WorkspaceClosing as exc:
        raise HTTPException(503, str(exc)) from None
    parts, marks = [], []
    try:
        for workspace_id in members:
            entry = registry.entries[workspace_id]
            member = entry["app"]
            path, headers = await member.state.build_export("zip", request, language=language)
            parts.append((workspace_id, entry["label"], path, member.state.vault.public_key))
            mark, _ = member.state.export_delivered(headers)
            if mark is not None:
                marks.append(mark)
        directory = store.root / "temporary-exports"
        directory.mkdir(mode=0o700, exist_ok=True)
        path, accounts = await pack(directory, group, members, parts, app.state.vault)
    finally:
        for part in parts:
            part[2].unlink(missing_ok=True)
    try:
        receipt = await asyncio.to_thread(export_history.prepared, store, path, "group", False)
        store.append("profile_group.exported", {
            "group_id": group["id"], "group": group["label"], "file_sha256": receipt["sha256"],
            "accounts": [{"workspace_id": a["workspace_id"], "sha256": a["sha256"]} for a in accounts]})
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    mark, held = delivery(app, request, receipt["id"], (lambda: [mark() for mark in marks]) if marks else None)
    return TemporaryDownload(path, filename="tgwitness-group-" + safe(group["label"]) + ".zip",
                             media_type="application/zip", headers={**export_history.headers(receipt), **held},
                             delivered=mark)


def register(app, authenticate):
    @app.get("/api/profile-groups/{group_id}/export", dependencies=[Depends(authenticate)])
    async def group_export(group_id: str, request: Request, language: str | None = None):
        return await export(app, request, group_id, language)
