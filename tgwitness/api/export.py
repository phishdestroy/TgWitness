from .. import app as application
from .. import asic
from .. import external_signature
from .. import handover
from .. import pdf_report
from .. import report
from .. import report_profiles
from ..access import POLICY
from ..access import Principal
from ..access import Refused
from ..access import check as access_check
from ..account_export import AccountExportOptions
from ..account_report import delivered_file
from ..app import ChatExport
from ..app import ExportPassword
from ..app import HandoverRequest
from ..app import panel_language
from ..app import report_options
from ..disclosure import DisclosurePolicy
from ..downloads import RetainedDownload
from ..downloads import TemporaryDownload
from ..downloads import build_file
from ..downloads import confirm_delivery
from ..downloads import delivery
from ..evidence import encrypt_export
from ..evidence import EmptyReport
from ..store import utcnow
from ..workers import complete_in_thread
from .dependencies import current_context
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi.responses import FileResponse
from fastapi.responses import Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel
from pydantic import Field
from pydantic import model_validator
from typing import Literal
import asyncio
import base64
import binascii
import hashlib
import json
import logging
import re
import secrets

LOG = logging.getLogger("tgwitness.export")
SEALED_FORMATS = ("zip", "asice", "html", "json", "pdf")
SEAL_SECONDS = 60
BUILD_ID = re.compile(r"[0-9a-f]{32}")
BUILDS_KEPT = 20


class DisclosureConfirmation(BaseModel):
    model_config = {"extra": "forbid"}
    preview_id: str = Field(min_length=16, max_length=100)


class ExternalSignatureUpload(BaseModel):
    model_config = {"extra": "forbid"}
    signature: str = Field(min_length=4, max_length=22_400_000)
    roots: str = Field(default="", max_length=1_400_000)
    certificates: str = Field(default="", max_length=1_400_000)


class ExternalSignatureCertificates(BaseModel):
    model_config = {"extra": "forbid"}
    roots: str | None = Field(default=None, max_length=1_400_000)
    certificates: str | None = Field(default=None, max_length=1_400_000)


MEDIA_TYPES = {"zip": "application/zip", "asice": "application/vnd.etsi.asic-e+zip",
               "jsonl": "application/x-ndjson", "csv": "text/csv", "html": "text/html",
               "json": "application/json", "pdf": "application/pdf"}
ASIC_PASSWORD = ("Password-protected exports cannot be ASiC-E containers: signature validators must read the "
                 "container. Choose ZIP, or turn off the password.")


class ReportExportRequest(ExportPassword):
    model_config = {"extra": "forbid"}
    password: str | None = Field(default=None, min_length=12, max_length=256)
    options: report.ReportOptions | None = None

    @model_validator(mode="after")
    def encrypted_password(self):
        if "encryption" in self.model_fields_set and self.password is None:
            raise ValueError("Enter a password of at least 12 characters, or untick encryption.")
        return self


async def account_export_jobs(*, ctx=Depends(current_context)):
    jobs = ctx.app.state.account_export.list_jobs()
    for job in jobs:
        job["disclosures"] = ctx.app.state.disclosures.list(job["id"])
    return {
        "jobs": jobs,
        "defaults": AccountExportOptions().model_dump(),
        "capabilities": {
            "takeout": True,
            "regular": True,
            "resumable": True,
            "signed_capture_pages": True,
            "minimized_disclosure": True,
        },
    }


async def account_export_start(
    body: AccountExportOptions, *, ctx=Depends(current_context)
):
    from ..report_studio import presentation

    if "report_presentation" not in body.model_fields_set:
        body.report_presentation = presentation(report.saved(ctx.app.state.store))
    return await ctx.operation(ctx.app.state.account_export.start, body.model_dump())


async def account_export_preflight(
    body: AccountExportOptions, sample: bool = True, *, ctx=Depends(current_context)
):
    from ..export_preflight import preview

    async def inspect_settings():
        return await preview(
            ctx.app.state.account_export, body.model_dump(), sample=sample
        )

    return await ctx.operation(inspect_settings)


async def account_export_status(export_id: str, *, ctx=Depends(current_context)):
    try:
        state = ctx.app.state.account_export.public(export_id)
        if state["phase"] == "unknown":
            raise HTTPException(404, "Unknown account export.")
        return {**state, "disclosures": ctx.app.state.disclosures.list(export_id)}
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None


async def account_export_pause(export_id: str, *, ctx=Depends(current_context)):
    return await ctx.operation(ctx.app.state.account_export.pause, export_id)


async def account_export_resume(export_id: str, *, ctx=Depends(current_context)):
    return await ctx.operation(ctx.app.state.account_export.resume, export_id)


async def account_export_finish(export_id: str, *, ctx=Depends(current_context)):
    return await ctx.operation(ctx.app.state.account_export.finish, export_id)


async def account_export_remove(export_id: str, *, ctx=Depends(current_context)):

    async def remove():
        if ctx.account_downloads.get(export_id):
            raise HTTPException(
                409,
                "Wait for the active download to finish before removing this export.",
            )
        if ctx.app.state.disclosures.busy(export_id):
            raise HTTPException(
                409,
                "Wait for the disclosure package to finish before removing its source.",
            )
        return await ctx.app.state.account_export.remove(export_id)

    return await ctx.operation(remove)


async def account_export_ticket(
    export_id: str, request: Request, *, ctx=Depends(current_context)
):
    return await ctx.account_job_ticket(request, export_id)


async def account_export_download(
    export_id: str, request: Request, *, ctx=Depends(current_context)
):
    return await ctx.account_job_download(request, export_id)


async def disclosure_preview(
    request: Request,
    export_id: str,
    body: DisclosurePolicy,
    *,
    ctx=Depends(current_context),
):
    from ..report_studio import presentation

    if "report_presentation" not in body.model_fields_set:
        body.report_presentation = presentation(
            report.saved(ctx.app.state.store), include_guidance=False
        )
    ctx.require_live()
    principal = request.state.principal
    async with ctx.op_lock:
        try:
            ctx.require_live()
            return await complete_in_thread(
                ctx.app.state.disclosures.preview,
                export_id,
                body.model_dump(),
                principal.session_id or principal.owner,
            )
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(409, str(exc)) from None


async def disclosure_create(
    request: Request,
    export_id: str,
    body: DisclosureConfirmation,
    *,
    ctx=Depends(current_context),
):
    ctx.require_live()
    principal = request.state.principal
    async with ctx.op_lock:
        try:
            ctx.require_live()
            return await ctx.app.state.disclosures.create(
                export_id, body.preview_id, principal.session_id or principal.owner
            )
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(409, str(exc)) from None


async def disclosure_ticket(
    export_id: str,
    disclosure_id: str,
    request: Request,
    *,
    ctx=Depends(current_context),
):
    return await ctx.account_job_ticket(request, export_id, disclosure_id)


async def disclosure_download(
    export_id: str,
    disclosure_id: str,
    request: Request,
    *,
    ctx=Depends(current_context),
):
    return await ctx.account_job_download(request, export_id, disclosure_id)


async def chat_export_start(
    request: Request, body: ChatExport, *, ctx=Depends(current_context)
):
    return await begin_chat_export(ctx, request, body, False)


async def chat_export_start_over(
    request: Request, body: ChatExport, *, ctx=Depends(current_context)
):
    return await begin_chat_export(ctx, request, body, True)


async def keep_finished_chat_export(ctx):
    from .. import export_history

    collector = ctx.app.state.collector
    state = collector.export_public() or {}
    old = state.get("id")
    path = collector.export_result_path(old) if old else None
    if not path or old in ctx.kept_chat_exports or path.stat().st_size > export_history.MAX_CACHE_BYTES:
        return
    entry = ctx.prepared_chat_exports.get(old) or await asyncio.to_thread(
        export_history.prepared,
        ctx.app.state.store,
        path,
        "zip",
        False,
        owner=ctx.chat_export_owners.get(old),
        workspace=ctx.profile_id,
        required_permissions=["view", "export"],
        chat_ids=[state.get("chat_id")],
    )
    if entry.get("cache_warning"):
        return
    ctx.kept_chat_exports[old] = {
        "state": {key: value for key, value in state.items() if key != "live"},
        "entry": entry,
    }
    while len(ctx.kept_chat_exports) > export_history.LIMIT:
        ctx.kept_chat_exports.pop(next(iter(ctx.kept_chat_exports)))


def kept_chat_export(ctx, request, export_id):
    from .. import export_history

    kept = ctx.kept_chat_exports.get(export_id)
    if kept and export_history.permitted(
        kept["entry"], request.state.principal, ctx.profile_id
    ):
        return kept
    return None


async def begin_chat_export(ctx, request, body, fresh):
    ctx.require_chat(request, body.chat_id)
    await keep_finished_chat_export(ctx)
    record = await ctx.operation(
        ctx.app.state.collector.start_export,
        body.chat_id,
        report_options(ctx.app.state.store, request, body.language),
        body.files,
        fresh,
    )
    ctx.chat_export_owners.clear()
    ctx.chat_export_owners[record["id"]] = request.state.principal.owner
    return record


async def report_guidance_catalog(*, ctx=Depends(current_context)):
    from ..jurisdiction_guidance import catalog

    return catalog()


async def get_report_options(*, ctx=Depends(current_context)):
    return report.saved(ctx.app.state.store, for_editing=True).model_dump()


async def set_report_options(
    body: report.ReportOptions, *, ctx=Depends(current_context)
):
    return report.save(ctx.app.state.store, body).model_dump()


async def get_report_profiles(*, ctx=Depends(current_context)):
    return {
        "profiles": report_profiles.catalog(ctx.app.state.store),
        "fields": sorted(report_profiles.LAYOUT_FIELDS),
    }


async def save_report_profile(
    body: report_profiles.Profile, *, ctx=Depends(current_context)
):
    try:
        return report_profiles.save(ctx.app.state.store, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


async def delete_report_profile(profile_id: str, *, ctx=Depends(current_context)):
    try:
        report_profiles.remove(ctx.app.state.store, profile_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"removed": True}


async def report_preview_css(*, ctx=Depends(current_context)):
    return Response(report.CSS, media_type="text/css")


async def report_preview(
    request: Request, body: report.ReportOptions, *, ctx=Depends(current_context)
):
    from ..report_studio import preview

    options = body.model_dump()
    if options["language"] == "auto":
        options["language"] = panel_language(request)
    async with ctx.export_lock:
        return await complete_in_thread(preview, ctx.app.state.store, options, request.state.principal.may("board.read"))


async def preview_report(body: report.ReportOptions, *, ctx=Depends(current_context)):

    def preview():
        with ctx.app.state.store.snapshot() as snapshot:
            result = report.report_selection.analyze(
                snapshot,
                body.selection,
                scratch_root=ctx.app.state.store.root / "temporary-exports",
            )
            keys = result.pop("changed_keys")
            total = result.pop("changed_total")
            messages = (
                report.report_history.preview(
                    snapshot.events(),
                    keys,
                    predicate=report.report_selection.compile_selection(
                        body.selection
                    ),
                )
                if keys
                else []
            )
            result["changes"] = {
                "messages": messages,
                "total": total,
                "listed": len(messages),
                "truncated": total > len(messages),
            }
        result["analytics"] = report.report_analytics.selected(
            result["analytics"], body.model_dump()
        )
        result["unsigned"] = True
        return result

    async with ctx.export_lock:
        return await complete_in_thread(preview)


async def chat_export_poll(
    request: Request, export_id: str, *, ctx=Depends(current_context)
):
    if ctx.export_visible(request, export_id):
        found = ctx.app.state.collector.poll_export(export_id)
        if found.get("phase") != "unknown":
            return found
    kept = kept_chat_export(ctx, request, export_id)
    return {**kept["state"], "kept": True} if kept else {"phase": "unknown"}


async def chat_export_cancel(
    request: Request, export_id: str, *, ctx=Depends(current_context)
):
    if not ctx.export_visible(request, export_id):
        raise HTTPException(
            403, "Only the access that started this chat export can cancel it."
        )
    return await ctx.operation(ctx.app.state.collector.cancel_export, export_id)


async def chat_export_live(
    request: Request, export_id: str, *, ctx=Depends(current_context)
):
    from .. import chat_export
    from .. import export_history
    from ..export.live_export import NOT_READY

    collector, store = ctx.app.state.collector, ctx.app.state.store
    if not ctx.export_visible(request, export_id):
        raise HTTPException(404, NOT_READY)
    checked = (collector.export_state or {}).get("chat_id")
    try:
        path = await build_file(lambda: collector.live_snapshot(export_id))
    except (ValueError, OSError):
        raise HTTPException(404, NOT_READY) from None
    try:
        state = collector.export_state or {}
        filename = chat_export.archive_name(
            store, state.get("chat_id"), state.get("title")
        ).removesuffix(".zip") + "_live.zip"
        entry = await asyncio.to_thread(
            export_history.prepared,
            store,
            path,
            "zip",
            False,
            owner=request.state.principal.owner,
            workspace=ctx.profile_id,
            required_permissions=["view", "export"],
            chat_ids=[state.get("chat_id")],
        )
        await ctx.recheck_chat_download(request, export_id, checked, state.get("chat_id"))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return TemporaryDownload(
        path,
        filename=filename,
        media_type="application/zip",
        headers=export_history.headers(entry),
    )


async def chat_export_download(
    request: Request, export_id: str, *, ctx=Depends(current_context)
):
    from .. import export_history

    collector = ctx.app.state.collector
    path = (
        collector.export_result_path(export_id)
        if ctx.export_visible(request, export_id)
        else None
    )
    if not path:
        kept = kept_chat_export(ctx, request, export_id)
        if not kept:
            raise HTTPException(404, "No finished chat export is available to download.")
        await ctx.recheck_export_scope(request, kept["entry"].get("chat_ids"))
        try:
            copy = await build_file(
                lambda: export_history.download_copy(ctx.app.state.store, kept["entry"]["id"])[0]
            )
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None
        return TemporaryDownload(
            copy,
            filename=kept["state"].get("filename"),
            media_type="application/zip",
            headers=export_history.headers(kept["entry"]),
        )
    filename = collector.export_state["filename"]
    checked = collector.export_state.get("chat_id")
    entry = ctx.prepared_chat_exports.get(export_id)
    if entry is None:
        entry = await asyncio.to_thread(
            export_history.prepared,
            ctx.app.state.store,
            path,
            "zip",
            False,
            owner=request.state.principal.owner,
            workspace=ctx.profile_id,
            required_permissions=["view", "export"],
            chat_ids=[(collector.export_state or {}).get("chat_id")],
        )
        ctx.prepared_chat_exports[export_id] = entry
    if not entry.get("cache_warning"):
        try:
            copy = await build_file(
                lambda: export_history.download_copy(ctx.app.state.store, entry["id"])[0]
            )
        except ValueError:
            ctx.prepared_chat_exports.pop(export_id, None)
        else:
            try:
                await ctx.recheck_chat_download(request, export_id, checked)
            except BaseException:
                copy.unlink(missing_ok=True)
                raise
            return TemporaryDownload(
                copy,
                filename=filename,
                media_type="application/zip",
                headers=export_history.headers(entry),
            )
    await ctx.recheck_chat_download(request, export_id, checked)
    return FileResponse(
        path,
        filename=filename,
        media_type="application/zip",
        headers=export_history.headers(entry),
    )


def export_failure(store, fmt, exc):
    from ..failures import UNEXPECTED, describe, unexpected

    reason = describe(exc)
    if reason == UNEXPECTED:
        detail = unexpected(exc, "export " + fmt)
    else:
        detail = {"message": reason}
    store.append("export.failed", {"format": fmt, "error_type": type(exc).__name__,
                                   **({"error_id": detail["error_id"]} if "error_id" in detail else {})})
    return HTTPException(409, detail)


async def export(
    request: Request,
    fmt: Literal["zip", "asice", "jsonl", "csv", "html", "json", "pdf"],
    language: str | None = None,
    *,
    ctx=Depends(current_context),
):
    unknown = sorted(set(request.query_params) - {"language"})
    if unknown:
        raise HTTPException(400, "Unknown export parameter: " + ", ".join(unknown)
                            + ". Choose records with options.selection in the request body or with tgwitness export --chat.")
    path, headers = await ctx.build_export(fmt, request, language=language)
    name = (
        "tgwitness-report." + fmt
        if fmt in ("json", "pdf")
        else "tgwitness-evidence." + fmt
    )
    mark, held = ctx.export_delivered(headers, request)
    return TemporaryDownload(
        path, filename=name, media_type=MEDIA_TYPES[fmt], headers={**headers, **held},
        delivered=mark,
    )


async def export_encrypted(
    request: Request,
    fmt: Literal["zip", "asice", "jsonl", "csv", "html", "json", "pdf"],
    body: ReportExportRequest,
    language: str | None = None,
    *,
    ctx=Depends(current_context),
):
    if fmt == "asice" and body.password is not None:
        raise HTTPException(422, ASIC_PASSWORD)
    path, headers = await ctx.build_export(
        fmt, request, body.password, language, body.encryption, body.options
    )
    encrypted = body.password is not None
    media_types = MEDIA_TYPES
    name = "tgwitness-report." + fmt if fmt in ("json", "pdf") else "tgwitness-evidence." + fmt
    mark, held = ctx.export_delivered(headers, request)
    return TemporaryDownload(
        path,
        filename="tgwitness-evidence-" + fmt + "-encrypted." + body.encryption if encrypted else name,
        media_type=("application/zip" if body.encryption == "zip" else "application/octet-stream")
        if encrypted else media_types[fmt],
        headers={**headers, **held},
        delivered=mark,
    )


async def export_handover(
    request: Request, body: HandoverRequest, *, ctx=Depends(current_context)
):
    for chat in body.chats:
        ctx.require_chat(request, chat)
    if body.case_board != "off" and (not request.state.principal.may("board.read")):
        raise HTTPException(403, "Reading Case Board requires board.read.")
    from .. import export_history

    options = report_options(ctx.app.state.store, request, body.language)
    if body.english_copy is not None:
        options["english_copy"] = body.english_copy
    selection = handover.Options.model_validate(
        body.model_dump(exclude={"password", "language", "encryption", "english_copy"})
    )
    async def recheck(receipt):
        await ctx.recheck_export_scope(request, set(body.chats))
        ctx.require_prepared_access(request, receipt)

    path, receipt = await prepare_handover(ctx, body, selection, options, request.state.principal, recheck)
    return TemporaryDownload(
        path,
        filename="tgwitness-handover"
        + ("-encrypted" if body.password else "")
        + ("." + body.encryption if body.password else ".zip"),
        media_type="application/octet-stream" if body.password and body.encryption == "tgwpw" else "application/zip",
        headers=export_history.headers(receipt),
    )


async def prepare_handover(ctx, body, selection, options, principal, recheck=None):
    from .. import export_history

    receipt, summary = ({}, {})
    permissions = ["view", "export"] + (
        ["board.read"] if body.case_board != "off" else []
    )

    def build():
        with ctx.app.state.access.lock:
            people = dict(ctx.app.state.access.names)
        path, recorded = handover.export(
            ctx.app.state.store, ctx.app.state.vault, selection, options, people=people
        )
        try:
            summary.update(recorded)
            if body.password is not None:
                path = encrypt_export(
                    path, "zip", body.password, "tgwitness-handover.zip", mode=body.encryption
                )
            receipt.update(
                export_history.prepared(
                    ctx.app.state.store,
                    path,
                    "handover",
                    body.password is not None,
                    owner=principal.owner,
                    workspace=ctx.profile_id,
                    required_permissions=permissions,
                    chat_ids=body.chats,
                    encryption=body.encryption,
                    described=export_history.about(
                        "handover", options,
                        {"enabled": True, "chats": body.chats,
                         "date_from": body.since.date().isoformat() if body.since else "",
                         "date_to": body.until.date().isoformat() if body.until else ""},
                        recorded["counts"].get("unchanged", 0) + recorded["counts"].get("minimised", 0),
                    ),
                )
            )
            return path
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    async with ctx.export_lock, ctx.app.state.storage.lock:
        try:
            path = await build_file(build)
        except (handover.RemoteAttachment, handover.MissingAttachment) as exc:
            raise HTTPException(409, str(exc)) from None
        except (handover.EmptySelection, handover.HiddenPeer) as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception as exc:
            raise export_failure(ctx.app.state.store, "handover", exc) from None
    try:
        if recheck:
            await recheck(receipt)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    ctx.app.state.store.append(
        "handover.exported",
        {
            **summary,
            "file_sha256": receipt.get("sha256"),
            "encrypted": body.password is not None,
            "by": {"access_id": principal.owner, "label": principal.label},
            "meaning": "a minimised extract was prepared; its contents are not repeated here",
        },
    )
    return path, receipt


async def prepared_exports(request: Request, *, ctx=Depends(current_context)):
    from ..export_history import listing

    return listing(
        ctx.app.state.store,
        principal=request.state.principal,
        profile_id=ctx.profile_id,
    )


async def export_build(request: Request, build_id: str, *, ctx=Depends(current_context)):
    record = getattr(ctx, "export_builds", {}).get(build_id)
    if record is None or record["owner"] != request.state.principal.owner:
        raise HTTPException(404, "This panel has no record of that export. Prepared exports lists every finished file.")
    return {"id": build_id, **{key: value for key, value in record.items() if key != "owner"}}


UNSAVED_MEDIA = ("media.failed", "media.skipped", "media.missing_after_restart")


def absent_summary(absences):
    attachments = {}
    for entry in absences.get("attachments") or []:
        attachments[entry["status"]] = attachments.get(entry["status"], 0) + entry["count"]
    return {"files": [{key: entry[key] for key in ("file", "status", "reason")} for entry in absences.get("files") or []],
            "attachments": attachments}


async def handover_checklist(request: Request, chats: str = "", since: str = "", until: str = "", *,
                             ctx=Depends(current_context)):
    from datetime import datetime, timezone

    from ..verify import fingerprint
    from .system import GAP_KINDS

    try:
        chosen = sorted({int(item) for item in chats.split(",") if item.strip()})[:500]
        start, end = (datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc) if value else None
                      for value in (since, until))
    except ValueError:
        raise HTTPException(422, "Use chat IDs separated by commas and ISO dates.") from None
    allowed = ctx.visible_chats(request)
    if allowed is not None:
        chosen = [chat for chat in chosen if chat in allowed] if chosen else sorted(allowed)
        if not chosen:
            raise HTTPException(403, "This chat is not open to this access.")
    store = ctx.app.state.store

    def read():
        where, values = [], []
        if start:
            where.append("e.observed_at>=?"), values.append(start.isoformat(timespec="milliseconds"))
        if end:
            where.append("e.observed_at<?"), values.append(end.isoformat(timespec="milliseconds"))
        inside = "e.chat_id IN (" + ",".join("?" * len(chosen)) + ")" if chosen else "1"
        period = " AND ".join(where) or "1"
        with store.reading() as db:
            gaps = db.execute("SELECT coalesce(json_extract(e.payload,'$.reason'),e.kind),count(*) FROM events e WHERE e.kind IN ("
                              + ",".join("?" * len(GAP_KINDS)) + ") AND (e.chat_id IS NULL OR " + inside + ") AND "
                              + period + " GROUP BY 1 ORDER BY 2 DESC", (*GAP_KINDS, *chosen, *values)).fetchall()
            unsaved = db.execute("SELECT count(DISTINCT e.chat_id||':'||e.message_id) FROM events e WHERE e.kind IN ("
                                 + ",".join("?" * len(UNSAVED_MEDIA)) + ") AND " + inside + " AND " + period
                                 + " AND NOT EXISTS (SELECT 1 FROM events s WHERE s.kind='media.saved' AND "
                                 "s.chat_id=e.chat_id AND s.message_id=e.message_id AND s.seq>e.seq)",
                                 (*UNSAVED_MEDIA, *chosen, *values)).fetchone()[0]
            waiting = db.execute("SELECT count(*) FROM media_jobs j JOIN events e ON e.seq=j.message_event WHERE "
                                 "j.state IN ('queued','retry','running') AND " + inside + " AND " + period,
                                 (*chosen, *values)).fetchone()[0]
        return [{"reason": reason, "count": count} for reason, count in gaps], unsaved, waiting

    gaps, unsaved, waiting = await complete_in_thread(read)
    return {"chats": len(chosen) if chosen else None, "gaps": sum(item["count"] for item in gaps), "gap_reasons": gaps[:6],
            "attachments_not_saved": unsaved, "attachments_waiting": waiting,
            "fingerprint": fingerprint(ctx.app.state.vault.public_key)}


async def export_ticket(
    export_id: str, request: Request, *, ctx=Depends(current_context)
):
    from ..export_history import locate

    try:
        async with ctx.export_lock:
            ctx.prepared_access(request, export_id)
            await complete_in_thread(locate, ctx.app.state.store, export_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None
    await ctx.identify_download(
        request, request.headers.get("authorization", "").partition(" ")[2]
    )
    ctx.prepared_access(request, export_id)
    return ctx.issue_download_ticket(
        request, export_id, "exports/" + export_id + "/download"
    )


class DeliveryReceipt(BaseModel):
    model_config = {"extra": "forbid"}
    bytes: int = Field(strict=True, ge=0)
    delivery: str = Field(pattern=r"^[0-9a-f]{32}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


async def export_received(
    export_id: str, body: DeliveryReceipt, request: Request, *, ctx=Depends(current_context)
):
    entry = ctx.prepared_access(request, export_id)
    if body.bytes != entry.get("bytes") or body.sha256 != entry.get("sha256"):
        raise HTTPException(409, "The received file is not the complete prepared export. Download it again.")
    if not confirm_delivery(ctx.app, export_id, body.delivery):
        raise HTTPException(409, "This download is no longer awaiting confirmation. Download the export again to count it.")
    return {"counted": True}


async def export_again(
    export_id: str, request: Request, *, ctx=Depends(current_context)
):
    from ..export_history import delivered, download_copy, headers

    credential = await ctx.authorize_download(request, export_id)
    receipt = {}

    def prepare_download():
        path, metadata = download_copy(ctx.app.state.store, export_id)
        receipt.update(metadata)
        return path

    try:
        async with ctx.export_lock:
            ctx.prepared_access(request, export_id)
            path = await build_file(prepare_download)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None
    try:
        try:
            who = await ctx.identify_download(request, credential)
            if who is None:
                raise Refused("This access has expired.")
            access_check(
                who, ctx.profile_id, POLICY["GET /api/exports/{export_id}/download"], {}
            )
            ctx.require_prepared_access(request, receipt)
        except Refused as exc:
            raise HTTPException(403, str(exc)) from None
        extension = (
            "tgwpw" if receipt.get("encrypted") and receipt.get("encryption") == "tgwpw" else "zip"
            if receipt["encrypted"] or receipt["format"] in ("handover", "group")
            else receipt["format"]
        )
        mark, held = delivery(ctx.app, request, export_id, (lambda: delivered(ctx.app.state.store, receipt))
                              if receipt.get("covers") else None)
        return TemporaryDownload(
            path,
            filename="tgwitness-"
            + ctx.profile_id[:8]
            + "-"
            + export_id[:8]
            + "."
            + extension,
            media_type="application/octet-stream",
            headers={**headers(receipt), "Cache-Control": "no-store", **held},
            delivered=mark,
        )
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def decoded(text, what):
    try:
        return base64.b64decode(text or "", validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, what + " must be Base64.") from None


def signature_export(ctx, export_id, unavailable_ok=False):
    from ..export_history import locate

    try:
        path, entry = locate(ctx.app.state.store, export_id, False)
        return path, entry, None
    except ValueError as exc:
        if not unavailable_ok:
            raise HTTPException(409, str(exc)) from None
        from ..export_history import metadata

        return None, metadata(ctx.app.state.store, export_id) or {}, str(exc)


async def external_signatures(export_id: str, request: Request, *, ctx=Depends(current_context)):
    ctx.prepared_access(request, export_id)

    def inspect():
        path, entry, problem = signature_export(ctx, export_id, True)
        return external_signature.status(ctx.app.state.store, export_id, path, entry, problem)

    try:
        async with ctx.export_lock:
            return await complete_in_thread(inspect)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


async def external_signature_request(export_id: str, request: Request, *, ctx=Depends(current_context)):
    ctx.prepared_access(request, export_id)

    def prepare():
        path, entry, _ = signature_export(ctx, export_id)
        return external_signature.request(ctx.app.state.store, export_id, path, entry)

    try:
        async with ctx.export_lock:
            return await complete_in_thread(prepare)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from None


async def external_signature_attach(
    export_id: str, number: str, body: ExternalSignatureUpload, request: Request, *, ctx=Depends(current_context)
):
    ctx.prepared_access(request, export_id)
    signature = decoded(body.signature, "The signature")
    roots, certificates = decoded(body.roots, "The root certificates"), decoded(body.certificates, "The certificates")

    def attach():
        external_signature.attach(ctx.app.state.store, export_id, number, signature, roots, certificates)
        path, entry, problem = signature_export(ctx, export_id, True)
        found = external_signature.status(ctx.app.state.store, export_id, path, entry, problem)
        return next(item for item in found["signatures"] if str(item["number"]) == str(int(number)))

    try:
        async with ctx.export_lock:
            return await complete_in_thread(attach)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from None


async def external_signature_check(
    export_id: str, number: str, body: ExternalSignatureCertificates, request: Request, *, ctx=Depends(current_context)
):
    ctx.prepared_access(request, export_id)
    roots = None if body.roots is None else decoded(body.roots, "The root certificates")
    certificates = None if body.certificates is None else decoded(body.certificates, "The certificates")

    def check():
        external_signature.supply(ctx.app.state.store, export_id, number, roots, certificates)
        path, entry, problem = signature_export(ctx, export_id, True)
        found = external_signature.status(ctx.app.state.store, export_id, path, entry, problem)
        return next(item for item in found["signatures"] if str(item["number"]) == str(int(number)))

    try:
        async with ctx.export_lock:
            return await complete_in_thread(check)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from None


async def external_signature_ticket(export_id: str, request: Request, *, ctx=Depends(current_context)):
    ctx.prepared_access(request, export_id)
    async with ctx.export_lock:
        await complete_in_thread(signature_export, ctx, export_id)
    await ctx.identify_download(request, request.headers.get("authorization", "").partition(" ")[2])
    ctx.prepared_access(request, export_id)
    target = "exports/" + export_id + "/external-signatures/download"
    return ctx.issue_download_ticket(request, target, target)


async def external_signature_download(export_id: str, request: Request, *, ctx=Depends(current_context)):
    credential = await ctx.authorize_download(request, "exports/" + export_id + "/external-signatures/download")
    found = {}

    def prepare():
        path, entry, _ = signature_export(ctx, export_id)
        output, kind, numbers = external_signature.signed_copy(ctx.app.state.store, export_id, path, entry)
        found.update(kind=kind, numbers=numbers, entry=entry)
        return output

    try:
        async with ctx.export_lock:
            ctx.prepared_access(request, export_id)
            path = await build_file(prepare)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    try:
        try:
            who = await ctx.identify_download(request, credential)
            if who is None:
                raise Refused("This access has expired.")
            access_check(who, ctx.profile_id, POLICY["GET /api/exports/{export_id}/external-signatures/download"], {})
            ctx.require_prepared_access(request, found["entry"])
        except Refused as exc:
            raise HTTPException(403, str(exc)) from None
        return TemporaryDownload(
            path,
            filename="tgwitness-" + ctx.profile_id[:8] + "-" + export_id[:8] + "-signed."
            + ("asice" if found["kind"] == "asice" else "zip"),
            media_type=MEDIA_TYPES["asice" if found["kind"] == "asice" else "zip"],
            headers={"Cache-Control": "no-store",
                     "X-TgWitness-External-Signatures": ",".join(str(n) for n in found["numbers"])},
        )
    except BaseException:
        path.unlink(missing_ok=True)
        raise


class ExportOperations:
    async def prepare_chat_extract(self, chat_id, language):
        """One chat as the panel exports it, asked for through the operator bot. It waits among the prepared exports."""
        body = HandoverRequest(purpose="One chat, requested through the operator bot", chats=[chat_id], others="show",
                               attachments="all", language=language)
        selection = handover.Options.model_validate(body.model_dump(include=set(handover.Options.model_fields)))
        path, receipt = await prepare_handover(
            self, body, selection, {**report.resolved(self.app.state.store), "language": language}, Principal(True, "Operator bot"))
        path.unlink(missing_ok=True)
        if not receipt.get("available", True) or receipt.get("cache_warning"):
            raise ValueError("The extract is too large to wait in the panel. Prepare it there: Exports.")
        return receipt["bytes"], receipt["sha256"]

    def account_download_path(self, export_id, disclosure_id=None):
        try:
            path = (
                self.app.state.disclosures.result_path(export_id, disclosure_id)
                if disclosure_id
                else self.app.state.account_export.result_path(export_id)
            )
        except ValueError:
            path = None
        if not path:
            raise HTTPException(
                404,
                "No finished disclosure is available."
                if disclosure_id
                else "No finished account export is available.",
            )
        return path

    async def account_job_ticket(self, request, export_id, disclosure_id=None):
        async with self.op_lock:
            if self.app.state.closing:
                raise HTTPException(
                    503, "This workspace is closing. Wait for it to finish."
                )
            await self.identify_download(
                request, request.headers.get("authorization", "").partition(" ")[2]
            )
            self.account_download_path(export_id, disclosure_id)
            target = f"account-export/{export_id}" + (
                f"/disclosures/{disclosure_id}" if disclosure_id else ""
            )
            return self.issue_download_ticket(request, target, target + "/download")

    async def account_job_download(self, request, export_id, disclosure_id=None):
        target = f"account-export/{export_id}" + (
            f"/disclosures/{disclosure_id}" if disclosure_id else ""
        )
        credential = await self.authorize_download(request, target)
        async with self.op_lock:
            if self.app.state.closing:
                raise HTTPException(
                    503, "This workspace is closing. Wait for it to finish."
                )
            await self.identify_download(request, credential)
            path = self.account_download_path(export_id, disclosure_id)
            headers = {
                "Cache-Control": "private, no-store",
                "X-TgWitness-Download-Ticket": target + "/ticket",
            }
            # The same names the panel saves these files under and their verify commands point at.
            if disclosure_id:
                filename = delivered_file(disclosure_id, sharing=True)
            else:
                state = self.app.state.account_export.public(export_id)
                filename = state["filename"]
                if state.get("archive_sha256"):
                    headers["ETag"] = '"' + state["archive_sha256"] + '"'
            self.account_downloads[export_id] = (
                self.account_downloads.get(export_id, 0) + 1
            )
            released = False

            def release():
                nonlocal released
                if not released:
                    released = True
                    remaining = self.account_downloads.get(export_id, 1) - 1
                    if remaining:
                        self.account_downloads[export_id] = remaining
                    else:
                        self.account_downloads.pop(export_id, None)

            try:
                return RetainedDownload(
                    path,
                    release=release,
                    filename=filename,
                    media_type="application/zip",
                    headers=headers,
                )
            except BaseException:
                release()
                raise

    def export_visible(self, request, export_id):
        state, allowed, principal = (
            self.app.state.collector.export_state,
            self.visible_chats(request),
            request.state.principal,
        )
        if state and allowed is not None and (state["chat_id"] not in allowed):
            return False
        return (
            principal.admin or self.chat_export_owners.get(export_id) == principal.owner
        )

    def build_stages(self, request, fmt):
        build = request.headers.get("X-TgWitness-Build", "")
        builds = self.__dict__.setdefault("export_builds", {})
        owner = request.state.principal.owner
        if not BUILD_ID.fullmatch(build) or build in builds:
            return lambda name, **facts: None
        for old in sorted(builds, key=lambda key: builds[key]["updated_at"])[:max(0, len(builds) + 1 - BUILDS_KEPT)]:
            builds.pop(old)
        now = utcnow()
        record = builds[build] = {"owner": owner, "format": fmt, "stage": "started", "started_at": now, "updated_at": now,
                                  "stages": [], "seal": None, "export": None, "absent": None, "error": None}

        def stage(name, **facts):
            moment = utcnow()
            record.update(facts, stage=name, updated_at=moment)
            record["stages"].append({"stage": name, "at": moment})
        return stage

    async def build_export(self, fmt, request, password=None, language=None, encryption="zip", draft=None, previous=None):
        from .. import export_history

        if fmt == "asice" and password is not None:
            raise HTTPException(422, ASIC_PASSWORD)
        receipt, absences = {}, {}
        container = {"timestamp": self.export_timestamp(asyncio.get_running_loop())} if fmt == "asice" else None
        if draft is not None:
            options = draft.model_dump()
            if language or options["language"] == "auto":
                options["language"] = language or panel_language(request)
        else:
            options = report_options(self.app.state.store, request, language)
        principal = request.state.principal
        include_board = principal.may("board.read")
        permissions = ["view", "export"] + (["board.read"] if include_board else [])

        def build():
            if container is not None:
                container["signer"] = asic.workspace_signer(self.app.state.vault)
            path = application.export_file(
                self.app.state.store,
                self.app.state.vault,
                "zip" if fmt == "asice" else fmt,
                options,
                include_board=include_board,
                require_records=fmt in ("html", "json", "pdf"),
                container=container,
                through=sealed.get("through"),
                chosen_at=sealed.get("chosen_at"),
                absences=absences if fmt in ("zip", "asice") else None,
            )
            try:
                if password is not None:
                    path = encrypt_export(path, fmt, password, mode=encryption)
                described = export_history.about(
                    "archive" if fmt in ("zip", "asice") else "journal" if fmt in ("jsonl", "csv") else "report",
                    options,
                    options.get("selection") if fmt in ("zip", "asice", "html", "json", "pdf") else None,
                    covers["seq"] if covers else None,
                )
                if absences:
                    described["absent"] = absent_summary(absences)
                receipt.update(
                    export_history.prepared(
                        self.app.state.store,
                        path,
                        fmt,
                        password is not None,
                        owner=principal.owner,
                        workspace=self.profile_id,
                        required_permissions=permissions,
                        encryption=encryption,
                        covers=covers,
                        described=described,
                        request={"format": fmt, "options": options if password is None else None, "language": language,
                                 "previous": previous, "profile": options.get("profile_name") or None},
                    )
                )
                return path
            except BaseException:
                path.unlink(missing_ok=True)
                raise

        stage = self.build_stages(request, fmt)
        try:
            if fmt in SEALED_FORMATS:
                stage("sealing")
            sealed = await self.seal_export() if fmt in SEALED_FORMATS else {}
            seal = {"through": sealed.get("through"), "proofs": sealed.get("proofs") or [], "skipped": sealed.get("skipped")}
            head = self.app.state.store.stats()["head"]["seq"]
            covers = None
            if fmt in ("zip", "asice"):
                with self.app.state.store.reading() as db:
                    annotations = 0 if not include_board else (
                        sealed["annotations"] if sealed.get("through") else export_history.annotations_head(db))
                covers = {"seq": sealed.get("through") or head, "annotations": annotations, "board": include_board}
            if self.export_lock.locked() or self.app.state.storage.lock.locked():
                stage("queued", seal=seal)
            async with self.export_lock, self.app.state.storage.lock:
                if fmt in ("zip", "asice"):
                    stage("media", seal=seal)
                    try:
                        await complete_in_thread(self.app.state.storage.require_local_media)
                    except ValueError as exc:
                        raise HTTPException(409, str(exc)) from None
                stage("building", seal=seal)
                try:
                    path = await build_file(build)
                except (pdf_report.MissingFont, EmptyReport) as exc:
                    raise HTTPException(409, str(exc)) from None
                except Exception as exc:
                    raise export_failure(self.app.state.store, fmt, exc) from None
            stage("access")
            try:
                from ..webhooks import export_completed

                await export_completed(
                    self.app.state.store, self.app.state.vault, self.profile_id, receipt.get("id")
                )
                self.app.state.alert_wakeup.set()
                await self.recheck_export_scope(request, None)
                self.require_prepared_access(request, receipt)
            except BaseException:
                path.unlink(missing_ok=True)
                raise
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            stage("failed", error=detail.get("message"), error_id=detail.get("error_id"), status=exc.status_code)
            raise
        except BaseException as exc:
            stage("failed", error=None, error_id=None, status=None, kind=type(exc).__name__)
            raise
        stage("ready", export={"id": receipt.get("id"), "sha256": receipt.get("sha256"), "bytes": receipt.get("bytes"),
                               "kept": not receipt.get("cache_warning")},
              absent=absent_summary(absences) if absences else None)
        headers = export_history.headers(receipt)
        headers["X-TgWitness-Sealed-Through"] = str(sealed["through"]) if sealed.get("through") else "none"
        headers["X-TgWitness-Seal"] = ",".join(sealed["proofs"]) if sealed.get("through") else sealed.get("skipped", "none")
        if absences:
            headers["X-TgWitness-Absent-Files"] = ",".join(
                entry["file"] + "=" + entry["status"] for entry in absences["files"]) or "none"
        if container is not None:
            headers["X-TgWitness-CAdES-Level"] = container["result"]["level"]
            if container.get("evidence_record"):
                headers["X-TgWitness-Evidence-Record"] = ("error" if "error" in container["evidence_record"]
                                                          else container["evidence_record"]["time"])
        return (path, headers)

    async def seal_export(self):
        from ..anchoring import anchor_latest, evidence_settings
        from ..evidence import retain_checkpoint

        store, vault = self.app.state.store, self.app.state.vault
        settings = evidence_settings(store)
        if not settings["enabled"] or not (settings["tsa_urls"] or settings["ots_calendars"]):
            return {"skipped": "timestamps turned off"}
        network = self.app.state.collector.outside_route()
        if getattr(network, "kind", None) == "none":
            return {"skipped": "no route for requests outside Telegram"}
        checkpoint = await asyncio.to_thread(retain_checkpoint, store, vault)
        through = checkpoint["statement"]["event_count"]
        name = "checkpoint-" + str(through).zfill(12)
        try:
            async with asyncio.timeout(SEAL_SECONDS):
                await anchor_latest(store, network, settings)
        except Exception as exc:
            LOG.warning("Export seal for record %d failed: %s", through, type(exc).__name__)
        from ..verify import ots_summary

        folder = store.root / "checkpoints" / "anchors"
        proofs = [proof for proof in folder.iterdir() if proof.name.startswith(name + ".")] if folder.is_dir() else []
        found = {"rfc3161"} if any(proof.suffix == ".tsr" for proof in proofs) else set()
        data = (store.root / "checkpoints" / (name + ".json")).read_bytes()
        digest = hashlib.sha256(data).digest()
        for proof in proofs:
            if proof.suffix == ".ots":
                try:
                    status = ots_summary(proof.read_bytes(), digest)["status"]
                except (OSError, ValueError):
                    continue
                if status in ("pending", "bitcoin-unverified"):
                    found.add("opentimestamps-" + status)
        noted = (json.loads(data)["statement"].get("annotations_head") or {"seq": 0})["seq"]
        if through and found:
            return {"through": through, "proofs": sorted(found), "annotations": noted,
                    "chosen_at": checkpoint["statement"]["created_at"]}
        return {"skipped": "no timestamp authority or calendar answered"}

    def export_timestamp(self, loop):
        from ..anchoring import evidence_settings, post

        settings = evidence_settings(self.app.state.store)
        if not settings["enabled"] or not settings["tsa_urls"]:
            return None

        def send(url, query):
            return asyncio.run_coroutine_threadsafe(post(
                url, query, {"Content-Type": "application/timestamp-query", "Accept": "application/timestamp-reply"},
                self.app.state.collector.outside_route()), loop).result(90)
        return asic.tsa_timestamp(settings["tsa_urls"], send)

    async def identify_download(self, request, credential):
        try:
            principal = await self.identify(
                request,
                HTTPAuthorizationCredentials(scheme="Bearer", credentials=credential),
            )
            await self.authenticate(request, principal)
            return principal
        except HTTPException as exc:
            if exc.status_code == 401:
                raise HTTPException(403, "This access has expired.") from None
            raise

    async def recheck_export_scope(self, request, original_chats):
        await self.identify_download(
            request, request.headers.get("authorization", "").partition(" ")[2]
        )
        current = self.visible_chats(request)
        if current is not None and (
            original_chats is None or not set(original_chats) <= current
        ):
            raise HTTPException(403, "This chat is not open to this access.")

    async def recheck_chat_download(self, request, export_id, *chats):
        await self.recheck_export_scope(request, [chat for chat in chats if chat is not None])
        if not self.export_visible(request, export_id):
            raise HTTPException(403, "This chat is not open to this access.")

    def export_delivered(self, headers, request=None):
        """The mark that counts this export for workspace deletion and the headers announcing a held mark."""
        from ..export_history import delivered, metadata

        store, ident = self.app.state.store, headers.get("X-TgWitness-Export-ID")
        entry = metadata(store, ident) if ident else None
        if not (entry or {}).get("covers"):
            return None, {}
        return delivery(self.app, request, ident, lambda: delivered(store, entry))

    def require_prepared_access(self, request, entry):
        from ..export_history import permitted

        if not permitted(entry, request.state.principal, self.profile_id):
            raise HTTPException(403, "This export is not open to this access.")

    def prepared_access(self, request, export_id):
        from ..export_history import metadata

        entry = metadata(self.app.state.store, export_id)
        if entry is None:
            raise HTTPException(404, "This prepared export is unavailable.")
        self.require_prepared_access(request, entry)
        return entry

    def issue_download_ticket(self, request, target, api_path):
        now = application.time.monotonic()
        for key, value in list(self.prepared_tickets.items()):
            if value[0] < now:
                self.prepared_tickets.pop(key, None)
        owner = request.state.principal.owner
        if len(self.prepared_tickets) >= 1000:
            raise HTTPException(429, "Too many pending downloads. Retry in a minute.")
        if sum(value[3] == owner for value in self.prepared_tickets.values()) >= 10:
            raise HTTPException(
                429, "Too many pending downloads for this access. Retry in a minute."
            )
        ticket = secrets.token_urlsafe(32)
        self.prepared_tickets[ticket] = (
            now + 120,
            target,
            request.headers.get("authorization", "").partition(" ")[2],
            owner,
        )
        path = (
            ("" if self.profile_id == "default" else "/profiles/" + self.profile_id)
            + "/api/"
            + api_path
        )
        response = Response(
            json.dumps({"url": path}),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )
        response.set_cookie(
            "tgwitness-download",
            ticket,
            max_age=120,
            path=path,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https"
            or request.url.hostname not in ("127.0.0.1", "localhost", "::1"),
        )
        return response

    async def authorize_download(self, request, target):
        if request.headers.get("authorization"):
            scheme, _, credential = request.headers["authorization"].partition(" ")
            if scheme.lower() != "bearer":
                raise HTTPException(401, "Use a Bearer access token.")
            who = await self.identify(
                request,
                HTTPAuthorizationCredentials(scheme="Bearer", credentials=credential),
            )
            await self.authenticate(request, who)
        else:
            entry = self.prepared_tickets.pop(
                request.cookies.get("tgwitness-download", ""), None
            )
            if (
                not entry
                or entry[0] < application.time.monotonic()
                or entry[1] != target
            ):
                raise HTTPException(
                    403,
                    "This download link expired. Choose Download again in the panel.",
                )
            credential = entry[2]
            await self.identify_download(request, credential)
        return credential
