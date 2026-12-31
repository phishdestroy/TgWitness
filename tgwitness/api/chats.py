from .. import alerts
from .. import dossier
from .. import extensions
from .. import i18n
from .. import interactions
from .. import message_details
from .. import people
from .. import recording
from .. import rhythm
from .. import seen
from .. import tuning
from ..access import Refused
from ..access import check as access_check
from ..app import ClearMediaQueue
from ..app import DossierSwitch
from ..app import ExportPassword
from ..app import IgnoreSources
from ..app import ParametersUpdate
from ..app import PublicTarget
from ..app import Snapshot
from ..app import Target
from ..app import TargetBatch
from ..app import TargetPriority
from ..downloads import TemporaryDownload
from ..downloads import build_file
from ..evidence import encrypt_export
from ..evidence import producer
from ..history_options import HistoryOptions
from ..image_attestation import ImageAttestation
from ..image_attestation import QrText
from ..image_attestation import attest
from ..image_attestation import qr_rows
from ..image_attestation import sign_statement
from ..image_render import ServerImage
from ..monitoring import Capture
from ..monitoring import Monitoring
from ..monitoring import capture_settings
from ..monitoring import monitoring_settings
from ..monitoring import normalize_capture
from ..scope import EXCLUDE_LIMIT
from ..scope import kind_of
from ..scope import Recheck
from ..scope import ScopeUpdate
from ..scope import WIDE_WARNING
from ..scope import recheck_settings
from ..scope import hold_operator_pause
from ..scope import scope_settings
from ..scope import unexclude
from ..collector import STORAGE_START_REFUSED, storage_failed
from ..store import canonical
from ..workers import complete_in_thread
from .access import bearer
from .dependencies import current_context
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path as ApiPath
from fastapi import Query
from fastapi import Request
from fastapi.responses import FileResponse
from fastapi.responses import Response
from pydantic import BaseModel
from pydantic import Field
from telethon import utils
from telethon.errors import RPCError
from typing import Annotated
from typing import Literal
from datetime import datetime
from pathlib import Path
import asyncio
import base64
import json
import re
import secrets


ChatId = Annotated[int, ApiPath(ge=-(2**63), le=2**63 - 1)]
MessageCursor = Annotated[int | None, Query(ge=-(2**63), le=2**63 - 1)]

class SeenChats(BaseModel):
    chat_ids: list[int] | None = Field(None, max_length=5000)
    through: int | None = Field(None, ge=0, le=2**63 - 1)


class Reveal(BaseModel):
    chat_id: int
    message_id: int | None = None
    reason: Literal["message", "display_preference"] = "message"


UNKNOWN_CHAT = ("TgWitness has not loaded this chat, and Telegram did not return it for this account. Press "
                "Refresh chat list on Sources, or check that this account is still in the chat.")


async def known_chat(collector, chat_id):
    entry = collector.dialog_cache.get(chat_id)
    if entry:
        return entry
    try:
        entity = await collector.resolve_target(chat_id)
    except (ValueError, RPCError, OSError, asyncio.TimeoutError):
        return None
    if entity is None:
        return None
    return collector.dialog_cache.get(chat_id) or {"title": utils.get_display_name(entity) or str(chat_id),
                                                   "kind": kind_of(entity) or "private"}


async def dialogs(*, ctx=Depends(current_context)):
    return await ctx.operation(ctx.app.state.collector.dialogs)


async def target(request: Request, body: Target, *, ctx=Depends(current_context)):
    ctx.require_live()
    ctx.require_chat(request, body.chat_id)
    collector, store = (ctx.app.state.collector, ctx.app.state.store)
    async with ctx.op_lock:
        existing = next(
            (t for t in store.targets() if t["chat_id"] == body.chat_id), None
        )
        entry = collector.dialog_cache.get(body.chat_id) or existing or await known_chat(collector, body.chat_id)
        if not entry:
            raise HTTPException(400, UNKNOWN_CHAT)
        with store.transaction():
            store.set_target(
                body.chat_id,
                entry["title"],
                entry["kind"],
                body.enabled,
                origin="manual",
                priority=body.priority,
            )
            included = body.enabled and unexclude(store, body.chat_id)
            store.append(
                "target.changed",
                {
                    "title": entry["title"],
                    "enabled": body.enabled,
                    **({"removed_from_scope_exclusions": True} if included else {}),
                    "coverage": "No observations promised while target is disabled.",
                },
                body.chat_id,
            )
            if body.enabled and (not (existing and existing["enabled"])):
                collector.request_baseline([body.chat_id])
            hold_operator_pause(store, resumed=[body.chat_id])
    return {"targets": ctx.visible_targets(request)}


async def public_target(request: Request, body: PublicTarget, *, ctx=Depends(current_context)):
    """Follows a public channel through this account by its @name. The account reads it like any visitor and does not
    join, so the channel's subscriber list does not change."""
    ctx.require_live()
    ctx.require_chat(request, body.chat_id)
    collector = ctx.app.state.collector
    await ctx.operation(collector.restore)
    failures = []
    entity = await ctx.operation(collector.lookup_entity, body.name, failures)
    if set(failures) & {"TimeoutError", "ConnectionError"}:
        raise HTTPException(504, "Telegram did not answer in time. Try again.")
    if entity is None or utils.get_peer_id(entity) != body.chat_id or kind_of(entity) != "channel":
        raise HTTPException(409, "Telegram did not show this channel to the account under this @name.")
    collector.follow_public(entity)
    result = await target(request, Target(chat_id=body.chat_id, enabled=True), ctx=ctx)
    if not collector.running:
        await control("start", ctx=ctx)
    return result


async def targets_batch(
    request: Request, body: TargetBatch, *, ctx=Depends(current_context)
):
    ctx.require_live()
    collector, store = (ctx.app.state.collector, ctx.app.state.store)
    ids = list(dict.fromkeys(body.chat_ids))
    for chat_id in ids:
        ctx.require_chat(request, chat_id)
    async with ctx.op_lock:
        if body.remove:
            result = ctx.remove_targets(ids)
            return {"targets": ctx.visible_targets(request), **result}
        existing = {t["chat_id"]: t for t in store.targets()}
        entries = {
            chat_id: existing.get(chat_id) or await known_chat(collector, chat_id)
            for chat_id in ids
        }
        if any((entry is None for entry in entries.values())):
            raise HTTPException(400, UNKNOWN_CHAT)
        added = []
        with store.transaction():
            for chat_id, entry in entries.items():
                enabled = (
                    body.enabled
                    if body.enabled is not None
                    else bool(entry.get("enabled", True))
                )
                store.set_target(
                    chat_id,
                    entry["title"],
                    entry["kind"],
                    enabled,
                    origin=entry.get("origin", "manual"),
                    priority=body.priority,
                )
                included = enabled and unexclude(store, chat_id)
                store.append(
                    "target.changed",
                    {
                        "title": entry["title"],
                        "enabled": enabled,
                        "priority": body.priority,
                        "batch": True,
                        **({"removed_from_scope_exclusions": True} if included else {}),
                    },
                    chat_id,
                )
                if enabled and (not existing.get(chat_id, {}).get("enabled")):
                    added.append(chat_id)
            if body.enabled is not None:
                automatic = [chat_id for chat_id, entry in entries.items() if entry.get("origin") == "scope"]
                hold_operator_pause(store, paused=[] if body.enabled else automatic, resumed=ids if body.enabled else [])
            collector.request_baseline(added)
    return {"targets": ctx.visible_targets(request), "updated": len(ids)}


async def target_priority(
    request: Request, body: TargetPriority, *, ctx=Depends(current_context)
):
    ctx.require_live()
    ctx.require_chat(request, body.chat_id)
    store = ctx.app.state.store
    existing = next((t for t in store.targets() if t["chat_id"] == body.chat_id), None)
    if not existing:
        raise HTTPException(404, "This chat is not among the sources.")
    with store.transaction():
        store.set_target(
            body.chat_id,
            existing["title"],
            existing["kind"],
            bool(existing["enabled"]),
            priority=body.priority,
        )
        store.append(
            "target.priority",
            {
                "title": existing["title"],
                "priority": body.priority,
                "recheck": recheck_settings(store),
            },
            body.chat_id,
        )
    return {"targets": ctx.visible_targets(request)}


async def ignore_sources(
    request: Request, body: IgnoreSources, *, ctx=Depends(current_context)
):
    ctx.require_live()
    collector, store = (ctx.app.state.collector, ctx.app.state.store)
    ids = list(dict.fromkeys(body.chat_ids))
    for chat_id in ids:
        ctx.require_chat(request, chat_id)
    async with ctx.op_lock:
        targets = {t["chat_id"]: t for t in store.targets()}
        if any((chat_id not in targets for chat_id in ids)):
            raise HTTPException(404, "A selected chat is no longer among the sources.")
        if body.ignored and any(
            (
                collector.source_status.get(str(chat_id), {}).get("state")
                != "access_unconfirmed"
                for chat_id in ids
            )
        ):
            raise HTTPException(
                409, "Only sources not found in the last dialog check can be ignored."
            )
        with store.transaction():
            ignored = set(store.get_setting("ignored_source_warnings", []))
            for chat_id in ids:
                if (chat_id in ignored) == body.ignored:
                    continue
                if body.ignored:
                    ignored.add(chat_id)
                else:
                    ignored.discard(chat_id)
                target = targets[chat_id]
                store.append(
                    "target.changed",
                    {
                        "title": target["title"],
                        "enabled": bool(target["enabled"]),
                        "ignore_unconfirmed": body.ignored,
                        "reason": "source warning preference changed",
                    },
                    chat_id,
                )
            store.set_setting("ignored_source_warnings", sorted(ignored))
        current, parts, _ = ctx.scoped_status(ctx.app, ctx.visible_chats(request))
    return {"source_status": current["source_status"], "health": parts["sources"]}


async def target_remove(
    request: Request, chat_id: ChatId, *, ctx=Depends(current_context)
):
    ctx.require_live()
    ctx.require_chat(request, chat_id)
    async with ctx.op_lock:
        result = ctx.remove_targets([chat_id])
    return {"targets": ctx.visible_targets(request), **result}


async def capture(body: Capture, *, ctx=Depends(current_context)):
    ctx.require_live()
    async with ctx.op_lock:
        with ctx.app.state.store.transaction():
            saved = body.model_dump()
            if "record_disabled_media" not in body.model_fields_set:
                saved["record_disabled_media"] = capture_settings(ctx.app.state.store)[
                    "record_disabled_media"
                ]
            ctx.save_capture(ctx.app.state.store, saved)
        ctx.app.state.collector.media_wakeup.set()
    return capture_settings(ctx.app.state.store)


async def clear_media_queue(body: ClearMediaQueue, *, ctx=Depends(current_context)):
    ctx.require_live()
    store = ctx.app.state.store
    async with ctx.op_lock:
        head = store.stats()["head"]
        if body.through_seq > (head["seq"] if head else 0):
            raise HTTPException(
                409,
                "The queue snapshot is newer than this workspace. Refresh and try again.",
            )
        cancelled = await complete_in_thread(store.clear_media_queue, body.through_seq)
        return {
            "cancelled": cancelled,
            "through_seq": body.through_seq,
            "media_jobs": store.media_stats(),
        }


async def set_recording(
    request: Request, body: recording.RecordingUpdate, *, ctx=Depends(current_context)
):
    ctx.require_live()
    try:
        for permission in body.permissions():
            access_check(
                request.state.principal, ctx.profile_id, (permission, None), {}
            )
    except Refused as exc:
        raise HTTPException(403, str(exc)) from None
    async with ctx.op_lock:
        try:
            changed, saved = recording.save(ctx.app.state.store, body)
        except recording.Invalid as exc:
            raise HTTPException(exc.status, str(exc)) from None
        collector = ctx.app.state.collector
        application = {"state": "applied"}
        if body.scope is not None:
            if not collector.running:
                application = {"state": "pending", "reason": "next_start"}
            else:
                try:
                    application["scope"] = await ctx.perform_operation(
                        collector.apply_scope
                    )
                except HTTPException as exc:
                    application = {
                        "state": "failed",
                        "status": exc.status_code,
                        "detail": exc.detail,
                    }
        return {
            "saved": True,
            **saved,
            "changed": changed,
            "application": application,
            "collector": {"running": collector.running, "phase": collector.phase},
        }


async def get_scope(*, ctx=Depends(current_context)):
    return ctx.scope_state()


async def set_scope(body: ScopeUpdate, *, ctx=Depends(current_context)):
    ctx.require_live()
    store, collector = (ctx.app.state.store, ctx.app.state.collector)
    async with ctx.op_lock:
        try:
            recording.save(store, recording.RecordingUpdate(scope=body))
        except recording.Invalid as exc:
            raise HTTPException(exc.status, str(exc)) from None
        if collector.running:
            await ctx.perform_operation(collector.apply_scope)
    return ctx.scope_state()


async def set_recheck(body: Recheck, *, ctx=Depends(current_context)):
    ctx.require_live()
    store = ctx.app.state.store
    async with ctx.op_lock:
        with store.transaction():
            for key, value in body.model_dump().items():
                store.set_setting(key, value)
            store.append(
                "recheck.changed",
                {
                    **body.model_dump(),
                    "meaning": "minutes between rechecks of priority sources and of every other source; 0 turns a tier off",
                },
            )
    return ctx.scope_state()


async def monitoring(body: Monitoring, *, ctx=Depends(current_context)):
    ctx.require_live()
    async with ctx.op_lock:
        store = ctx.app.state.store
        with store.transaction():
            previous = monitoring_settings(store)
            current = body.model_dump()
            if previous != current:
                store.set_setting("monitoring", current)
                store.append(
                    "monitoring.changed",
                    {
                        "before": previous,
                        "after": current,
                        "applies_to": "subsequent live updates for selected sources in this account profile",
                        "coverage": "disabled categories are intentionally not recorded; no backfill",
                        "history_snapshots": "explicit snapshots remain separate; embedded metadata is not redacted",
                    },
                )
    return current


async def control(action: Literal["start", "stop"], *, ctx=Depends(current_context)):
    collector = ctx.app.state.collector
    try:
        await ctx.operation(collector.start if action == "start" else collector.pause)
    except Exception as exc:
        if action == "start" and storage_failed(exc):
            raise HTTPException(503, STORAGE_START_REFUSED) from None
        raise
    return collector.status()


async def snapshot(request: Request, body: Snapshot, *, ctx=Depends(current_context)):
    ctx.require_chat(request, body.chat_id)
    if body.limit > tuning.value(ctx.app.state.store, "snapshot_max"):
        raise HTTPException(
            422,
            "The snapshot is larger than this workspace allows. Raise the limit in Parameters.",
        )
    collector = ctx.app.state.collector
    if body.fill:
        return await ctx.operation(collector.fill, body.chat_id, body.limit, body.before_id)
    return await ctx.operation(
        collector.snapshot_paused if body.pause_observation else collector.snapshot, body.chat_id, body.limit
    )


async def history_status(*, ctx=Depends(current_context)):
    return ctx.app.state.collector.history.status()


async def history_action(
    action: str, options: HistoryOptions | None = None, *, ctx=Depends(current_context)
):
    if action not in ("start", "pause", "resume", "cancel"):
        raise HTTPException(404, "Unknown history action.")
    if action == "start":
        return await ctx.operation(ctx.app.state.collector.history.start, options)
    if options and options.model_fields_set:
        raise HTTPException(
            400, "History options are frozen at start; resume uses the saved choices."
        )
    return await ctx.operation(getattr(ctx.app.state.collector.history, action))


async def history_report(*, ctx=Depends(current_context)):
    try:
        report = ctx.app.state.collector.history.report()
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None
    return Response(
        canonical(report),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="tgwitness-history-report.json"'
        },
    )


async def get_parameters(*, ctx=Depends(current_context)):
    return tuning.described(ctx.app.state.store)


async def set_parameters(body: ParametersUpdate, *, ctx=Depends(current_context)):
    ctx.require_live()
    store = ctx.app.state.store
    try:
        saved, before, after = tuning.changes(store, body.values)
    except tuning.Invalid as exc:
        raise HTTPException(422, {"message": str(exc), "parameter": exc.key}) from None
    if after:
        with store.transaction():
            ctx.save_parameters(store, saved, before, after)
        ctx.app.state.alert_wakeup.set()
    return tuning.described(store)


async def chats(request: Request, *, ctx=Depends(current_context)):
    store = ctx.app.state.store
    head = await complete_in_thread(seen.newest_record, store)
    listed = await complete_in_thread(chat_listing, store, ctx.visible_chats(request))
    news = await complete_in_thread(seen.news, store, request.state.principal.owner)
    collector = ctx.app.state.collector
    pending = set(store.get_setting("new_chat_intake_pending", [])) | set(store.get_setting("baseline_pending", []))
    retries = {}
    for row in collector.intake_progress.retries():
        if row["chat_id"] not in retries or row["retry_at"] < retries[row["chat_id"]]["retry_at"]:
            retries[row["chat_id"]] = row
    backoff, lost = store.get_setting("rpc_backoff_until", 0), collector.lost_sources()
    for chat in listed:
        chat_id = chat["chat_id"]
        chat.update(news.get(chat_id, {"new": 0, "new_deleted": 0, "seen_message": None}))
        chat["intake_state"] = "running" if chat_id in collector.intake_active else "queued" if chat_id in pending else None
        if chat["intake_state"] == "queued" and chat_id in retries:
            retry = retries[chat_id]
            if collector.waits_for_access(chat_id, retry["error_type"], lost):
                chat["intake_state"] = None
            else:
                chat.update(intake_state="retry", intake_retry_at=max(backoff, retry["retry_at"]),
                            intake_error_type=retry["error_type"], intake_error_seq=retry["error_seq"])
        known = collector.dialog_cache.get(chat_id, {})
        entity = known.get("entity")
        if chat["title"] is None:
            chat.update(title=known.get("title") or None, kind=known.get("kind"))
        chat["forum"] = bool(getattr(entity, "forum", False))
        chat["telegram_restrictions"] = [
            {"platform": item.platform, "reason": item.reason, "text": item.text}
            for item in getattr(entity, "restriction_reason", None) or []
        ]
    return {"chats": listed, "head": head}


async def chats_seen(request: Request, body: SeenChats, *, ctx=Depends(current_context)):
    allowed, chosen = ctx.visible_chats(request), body.chat_ids
    if allowed is not None:
        chosen = [chat_id for chat_id in allowed if chosen is None or chat_id in chosen]
    await complete_in_thread(seen.mark, ctx.app.state.store, request.state.principal.owner,
                             None if chosen is None else set(chosen), body.through)
    return {"seen": True}


async def chat_changes(request: Request, *, ctx=Depends(current_context)):
    store, allowed = ctx.app.state.store, ctx.visible_chats(request)
    found = await complete_in_thread(seen.changes, store, request.state.principal.owner, allowed)
    titles = {target["chat_id"]: target["title"] for target in store.targets()}
    news = await complete_in_thread(seen.news, store, request.state.principal.owner)
    fresh = [{"chat_id": chat_id, "new": item["new"], "new_deleted": item["new_deleted"]} for chat_id, item in news.items()
             if (item["new"] or item["new_deleted"]) and (allowed is None or chat_id in allowed)]
    found["chats"] = sorted(fresh, key=lambda item: (item["new_deleted"], item["new"]), reverse=True)[:6]
    for item in (*found["deleted"], *found["edited"], *found["chats"]):
        known = ctx.app.state.collector.dialog_cache.get(item["chat_id"], {})
        item["title"] = titles.get(item["chat_id"]) or known.get("title") or None
    return found


def chat_listing(store, allowed):
    overview = store.chat_overview()
    with store.lock:
        for chat_id, sent in store.read_index.latest_message_times().items():
            if chat_id in overview:
                overview[chat_id]["last_message_at"] = sent
    listed = [
        {**t, "enabled": bool(t["enabled"]), **overview.pop(t["chat_id"], {})}
        for t in store.targets()
    ]
    listed += [
        {"chat_id": chat_id, "title": None, "kind": None, "enabled": False, **extra}
        for chat_id, extra in overview.items()
    ]
    listed = [c for c in listed if allowed is None or c["chat_id"] in allowed]
    with store.reading() as db:
        counts = {}
        for row in db.execute("SELECT chat_id,state,count(*) FROM media_jobs WHERE state IN "
                              "('queued','retry','running','failed') GROUP BY chat_id,state"):
            counts.setdefault(row[0], {})[row[1]] = row[2]
    for chat in listed:
        media = counts.get(chat["chat_id"], {})
        chat["media_queue"] = {"pending": sum(media.get(key, 0) for key in ("queued", "retry")),
                               "running": media.get("running", 0), "failed": media.get("failed", 0)}
    return listed


async def interaction_preview(
    body: interactions.Preview, *, ctx=Depends(current_context)
):
    return await ctx.operation(interactions.preview, ctx.app.state.collector, body)


async def telegram_search(request: Request, q: str = "", *, ctx=Depends(current_context)):
    if ctx.visible_chats(request) is not None:
        raise HTTPException(403, "This access opens only chosen chats; this part of the workspace is closed to it.")
    return await ctx.operation(interactions.search_telegram, ctx.app.state.collector, q[:64])


async def interaction_action(
    request: Request, body: interactions.Action, *, ctx=Depends(current_context)
):
    if ctx.visible_chats(request) is not None:
        if body.action == "open":
            raise HTTPException(
                403,
                "This access opens only chosen chats; this part of the workspace is closed to it.",
            )
        ctx.require_chat(request, body.chat_id)
        if body.action == "forward":
            ctx.require_chat(request, body.destination)
    principal = request.state.principal
    operator = {
        "label": getattr(principal, "label", None) or ("Main administrator" if principal.admin else None),
        "owner": principal.owner,
        "admin": bool(principal.admin),
    }
    authorized = ctx.action_authority(request, await bearer(request), body)
    return await ctx.operation(
        interactions.execute,
        ctx.app.state.collector,
        body,
        lambda run_at, queued: ctx.queue_action(run_at, queued, authorized),
        operator,
    )


async def interaction_read_only(
    body: interactions.ReadOnly, *, ctx=Depends(current_context)
):
    ctx.require_live()
    return interactions.set_read_only(ctx.app.state.store, body.enabled)


async def interaction_state(
    request: Request, request_id: str, *, ctx=Depends(current_context)
):
    pending = interactions.requested(ctx.app.state.store, request_id)
    if not pending:
        raise HTTPException(404, "Unknown action request.")
    if ctx.visible_chats(request) is not None:
        ctx.require_chat(request, pending["request"].get("chat_id"))
    return interactions.progress(pending)


async def image_attestation(
    request: Request, chat_id: ChatId, body: ImageAttestation, *, ctx=Depends(current_context)
):
    ctx.require_chat(request, chat_id)
    if not request.state.principal.may("export"):
        raise HTTPException(403, "Signing images needs the export permission.")
    store = ctx.app.state.store
    account = (store.get_setting("account", {}) or {}).get("id")
    try:
        return await complete_in_thread(
            attest, store, ctx.app.state.vault, chat_id,
            [page.model_dump() for page in body.pages], body.style, account,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


async def image_render(
    request: Request, chat_id: ChatId, body: ServerImage, *, ctx=Depends(current_context)
):
    """Chat images drawn and signed on the server from the journal's records, returned as one ZIP."""
    from ..app import panel_language
    from ..downloads import TemporaryDownload, build_file
    from ..image_render import package, render

    ctx.require_chat(request, chat_id)
    if not request.state.principal.may("export"):
        raise HTTPException(403, "Signing images needs the export permission.")
    store, vault = ctx.app.state.store, ctx.app.state.vault
    account = (store.get_setting("account", {}) or {}).get("id")
    language = body.language or panel_language(request)

    def build():
        pages, statement = render(store, vault, chat_id, body.message_ids, body.style, language, account)
        return package(store, pages, sign_statement(store, vault, statement, chat_id))

    async with ctx.export_lock:
        try:
            path = await build_file(build)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    return TemporaryDownload(path, filename="tgwitness-chat-" + str(chat_id) + "-images.zip",
                             media_type="application/zip")


async def image_qr(body: QrText, *, ctx=Depends(current_context)):
    return {"rows": qr_rows(body.text)}


async def chat_messages(
    request: Request,
    chat_id: ChatId,
    before_id: MessageCursor = None,
    limit: int = 60,
    after_id: MessageCursor = None,
    filter: Literal["all", "deleted", "edited", "media", "missing"] = "all",
    q: str = Query(default="", max_length=512),
    author_id: MessageCursor = None,
    *,
    ctx=Depends(current_context),
):
    if not 1 <= limit <= 200:
        raise HTTPException(422, "Limit must be 1–200.")
    if before_id is not None and after_id is not None:
        raise HTTPException(422, "Choose one message cursor.")
    return await asyncio.to_thread(
        message_page, ctx.app.state.store, chat_id, before_id, limit, after_id, filter, q, author_id,
        ctx.visible_chats(request)
    )


def forward_places(header):
    places = []
    if type(header.get("from_id")) is int and header["from_id"] < -1000000000000 and type(header.get("channel_post")) is int:
        places.append(("origin", header["from_id"], header["channel_post"]))
    if type(header.get("saved_from_id")) is int and type(header.get("saved_from_message_id")) is int:
        places.append(("saved_from", header["saved_from_id"], header["saved_from_message_id"]))
    return places


def forward_origin(db, header, allowed):
    if not isinstance(header, dict) or not header:
        return None
    places = forward_places(header)
    if not places:
        return {"status": "unknown", "reason": "imported" if header.get("imported") else
                "hidden" if header.get("from_id") is None else "no_message_id"}
    unknown = None
    for via, chat, message in places:
        place = {"via": via, "chat_id": chat, "message_id": message}
        if allowed is not None and chat not in allowed:
            unknown = unknown or {"status": "unknown", "reason": "not_allowed", **place}
            continue
        row = db.execute("SELECT m.text_seq, m.deleted, m.missing, e.payload, e.source_at FROM message_state_index m"
                         " LEFT JOIN events e ON e.seq=m.text_seq WHERE m.chat_id=? AND m.message_id=?",
                         (chat, message)).fetchone()
        if row is None:
            collected = db.execute("SELECT 1 FROM message_state_index WHERE chat_id=? LIMIT 1", (chat,)).fetchone() \
                or db.execute("SELECT 1 FROM targets WHERE chat_id=?", (chat,)).fetchone()
            unknown = unknown or {"status": "unknown", "reason": "not_observed" if collected else "not_collected", **place}
            continue
        payload = json.loads(row[3]) if row[3] is not None else {}
        seq = row[0] if row[0] is not None else db.execute(
            "SELECT min(seq) FROM events WHERE chat_id=? AND message_id=?", (chat, message)).fetchone()[0]
        title = db.execute("SELECT title FROM targets WHERE chat_id=?", (chat,)).fetchone()
        raw = payload.get("raw") if isinstance(payload.get("raw"), dict) else {}
        return {"status": "observed", **place, "title": title[0] if title and title[0] else None,
                "sent_at": payload.get("sent_at") or row[4], "seq": seq, "captured": row[0] is not None,
                "deleted": bool(row[1]), "missing": bool(row[2]),
                "forwarded": bool(message_details.forward(raw.get("fwd_from")))}
    return unknown


def page_origins(store, messages, allowed):
    forwarded = [m for m in messages if isinstance(m.get("details"), dict) and m["details"].get("forwarded_from")]
    if not forwarded:
        return
    with store.reading() as db:
        for message in forwarded:
            message["forward_origin"] = forward_origin(db, message["details"]["forwarded_from"], allowed)


def origin_lookup(store, chat_id, message_id, allowed):
    found = store.chat_messages(chat_id, message_id + 1, 1)["messages"]
    message = found[0] if found and found[0]["message_id"] == message_id else None
    if message is None:
        raise HTTPException(404, "This message is not saved in this workspace.")
    header = (message.get("details") or {}).get("forwarded_from")
    if not header:
        return {"chat_id": chat_id, "message_id": message_id, "forwarded_from": None, "origin": None}
    with store.reading() as db:
        origin = forward_origin(db, header, allowed)
    return {"chat_id": chat_id, "message_id": message_id, "forwarded_from": header, "origin": origin}


async def message_origin(request: Request, chat_id: ChatId, message_id: Annotated[int, ApiPath(ge=1, le=2**63 - 2)], *,
                         ctx=Depends(current_context)):
    return await asyncio.to_thread(origin_lookup, ctx.app.state.store, chat_id, message_id, ctx.visible_chats(request))


def message_page(store, chat_id, before_id, limit, after_id, mode="all", search="", author_id=None, allowed=None):
    from ..gap_analysis import offline_windows, page_gaps

    result = store.chat_messages(chat_id, before_id, limit, after_id=after_id,
                                 mode=mode, search=search, author_id=author_id)
    page_origins(store, result["messages"], allowed)
    if mode != "all" or search or author_id is not None:
        result["gaps"] = []
        return result
    result["gaps"] = page_gaps(
        store,
        chat_id,
        [message["message_id"] for message in result["messages"]],
        before_id=before_id,
        after_id=after_id,
    )
    times = sorted(m["sent_at"] for m in result["messages"] if isinstance(m.get("sent_at"), str))
    newest_page = before_id is None and after_id is None
    result["offline"] = offline_windows(store, since=times[0] if times else None,
                                        until=None if newest_page or not times else times[-1])
    return result


PINNED_LIMIT = 20


def pinned_page(store, chat_id):
    from ..archive_views import latest_state

    record, state = latest_state(store, chat_id)
    if record is None or state is None or "pinned" not in state:
        return {"snapshot": None, "items": []}
    ids = [i for i in state["pinned"] if type(i) is int][:PINNED_LIMIT]
    items = []
    for message_id in ids:
        found = store.chat_messages(chat_id, message_id + 1, 1)["messages"]
        message = found[0] if found and found[0]["message_id"] == message_id else None
        items.append({"message_id": message_id, "saved": message is not None,
                      "text": (message["text"] or "")[:240] if message else None,
                      "sender": message["sender"] if message else None,
                      "sent_at": message["sent_at"] if message else None,
                      "deleted": bool(message and message["deleted"])})
    payload = record["payload"]
    return {"snapshot": {"event_seq": record["seq"], "observed_at": record["observed_at"],
                         "pinned_total": state.get("pinned_total"), "listed": len(ids),
                         "complete": state.get("parts_complete", {}).get("pinned"),
                         "carried_forward": "pinned" in payload.get("carried_forward", [])},
            "items": items}


async def chat_pinned(chat_id: ChatId, *, ctx=Depends(current_context)):
    return await asyncio.to_thread(pinned_page, ctx.app.state.store, chat_id)


def media_page(store, chat_id, before_seq, limit):
    with store.reading() as db:
        rows = db.execute(
            "SELECT seq, message_id, observed_at, json_extract(payload,'$.media_sha256'), json_extract(payload,'$.mime_type'),"
            " json_extract(payload,'$.original_name'), json_extract(payload,'$.size') FROM events"
            " WHERE chat_id=? AND kind='media.saved' AND json_extract(payload,'$.media_sha256') IS NOT NULL"
            + (" AND seq<?" if before_seq is not None else "") + " ORDER BY seq DESC LIMIT ?",
            (chat_id, *(() if before_seq is None else (before_seq,)), limit + 1)).fetchall()
    more = len(rows) > limit
    items = [{"seq": r[0], "message_id": r[1], "observed_at": r[2], "sha256": r[3], "mime_type": r[4],
              "name": r[5], "size": r[6]} for r in rows[:limit]]
    return {"items": items, "next_before_seq": items[-1]["seq"] if more else None}


async def chat_media(
    chat_id: ChatId,
    before_seq: MessageCursor = None,
    limit: int = 24,
    *,
    ctx=Depends(current_context),
):
    if not 1 <= limit <= 100:
        raise HTTPException(422, "Limit must be 1–100.")
    return await asyncio.to_thread(media_page, ctx.app.state.store, chat_id, before_seq, limit)


COVERAGE_KINDS = ("coverage.gap", "connection.restored", "process.started", "process.stopped",
                  "observation.started", "observation.stopped")


async def chat_coverage(
    request: Request,
    chat_id: ChatId,
    since: str | None = None,
    until: str | None = None,
    *,
    ctx=Depends(current_context),
):
    dates = []
    for value in (since, until):
        try:
            date = datetime.fromisoformat(value) if value is not None and len(value) <= 64 else None
            if value is not None and (date is None or date.tzinfo is None):
                raise ValueError()
            dates.append(date)
        except (ValueError, OverflowError):
            raise HTTPException(422, "Dates must be ISO timestamps with a timezone.") from None
    try:
        return await asyncio.to_thread(
            ctx.app.state.store.coverage_records, chat_id, COVERAGE_KINDS, since=dates[0], until=dates[1],
            hide_admin=not request.state.principal.admin)
    except TimeoutError:
        raise HTTPException(503, "The journal is busy. Retry in a moment.") from None


async def chat_authors(chat_id: ChatId, *, ctx=Depends(current_context)):
    return await asyncio.to_thread(ctx.app.state.store.chat_authors, chat_id)


async def chat_profile(chat_id: ChatId, *, ctx=Depends(current_context)):
    saved = await asyncio.to_thread(
        ctx.app.state.store.events, chat_id, None, "source.profile", None, 1, None)
    return ctx.profile_view(saved[0] if saved else None)


async def chat_profile_save(chat_id: ChatId, *, ctx=Depends(current_context)):
    return ctx.profile_view(
        await ctx.operation(ctx.app.state.collector.save_profile, chat_id)
    )


async def people_list(
    request: Request,
    chat_id: int = ApiPath(ge=-(2**63), le=2**63 - 1),
    quiet_days: int = Query(7, ge=1, le=365),
    offset: int = Query(0, ge=0, le=1000000),
    limit: int = Query(100, ge=1, le=200),
    mode: Literal["all", "quiet", "deleted", "departed", "never_posted"] = "all",
    *,
    ctx=Depends(current_context),
):
    value = await asyncio.to_thread(
        people.listing,
        ctx.app.state.store,
        chat_id,
        quiet_days=quiet_days,
        offset=offset,
        limit=limit,
        mode=mode,
    )
    await ctx.recheck_export_scope(request, {chat_id})
    return value


async def person_timeline(
    request: Request,
    chat_id: int = ApiPath(ge=-(2**63), le=2**63 - 1),
    user_id: int = ApiPath(ge=1, le=2**63 - 1),
    before: int | None = Query(None, ge=1, le=2**63 - 1),
    limit: int = Query(100, ge=1, le=200),
    quiet_days: int = Query(7, ge=1, le=365),
    *,
    ctx=Depends(current_context),
):
    try:
        value = await asyncio.to_thread(
            people.timeline,
            ctx.app.state.store,
            chat_id,
            user_id,
            before=before,
            limit=limit,
            quiet_days=quiet_days,
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None
    await ctx.recheck_export_scope(request, {chat_id})
    return value


async def person_rhythm(
    request: Request,
    chat_id: int = ApiPath(ge=-(2**63), le=2**63 - 1),
    user_id: int = ApiPath(ge=1, le=2**63 - 1),
    *,
    ctx=Depends(current_context),
):
    ctx.require_chat(request, chat_id)
    value = await asyncio.to_thread(rhythm.person_rhythm, ctx.app.state.store, chat_id, user_id)
    await ctx.recheck_export_scope(request, {chat_id})
    return value


async def dossier_switch(
    request: Request, chat_id: ChatId, body: DossierSwitch, *, ctx=Depends(current_context)
):
    ctx.require_live()
    dossier.set_enabled(ctx.app.state.store, chat_id, body.enabled)
    allowed = ctx.visible_chats(request)
    return {
        "enabled": body.enabled,
        "dossiers": [
            chat
            for chat in dossier.enabled_chats(ctx.app.state.store)
            if allowed is None or chat in allowed
        ],
    }


async def dossier_view(request: Request, chat_id: ChatId, *, ctx=Depends(current_context)):
    title = ctx.dossier_title(chat_id)
    allowed = ctx.visible_chats(request)
    value = await asyncio.to_thread(
        dossier.signed,
        ctx.app.state.store,
        ctx.app.state.vault,
        chat_id,
        title,
        producer(),
        allowed_chats=allowed,
    )
    await ctx.recheck_export_scope(request, allowed)
    return value


async def dossier_export(
    request: Request, chat_id: ChatId, *, ctx=Depends(current_context)
):
    path = await ctx.dossier_file(request, chat_id)
    return TemporaryDownload(
        path,
        filename="tgwitness-dossier-" + str(chat_id) + ".json",
        media_type="application/json",
    )


async def dossier_export_encrypted(
    request: Request,
    chat_id: ChatId,
    body: ExportPassword,
    *,
    ctx=Depends(current_context),
):
    path = await ctx.dossier_file(request, chat_id, body.password, body.encryption)
    return TemporaryDownload(
        path,
        filename="tgwitness-dossier-" + str(chat_id) + "-encrypted." + body.encryption,
        media_type="application/zip" if body.encryption == "zip" else "application/octet-stream",
    )


async def notifications(request: Request, *, ctx=Depends(current_context)):
    lang = i18n.pick(
        request.cookies.get(i18n.COOKIE), request.headers.get("accept-language")
    )
    items = await asyncio.to_thread(
        alerts.panel_items,
        ctx.app.state.store,
        i18n.words(lang),
        tuning.value(ctx.app.state.store, "panel_notifications"),
        allowed_chats=ctx.visible_chats(request),
        workspace_id=ctx.profile_id,
        hide_admin=not request.state.principal.admin,
    )
    return {"items": items}


async def chat_scale(chat_id: ChatId, *, ctx=Depends(current_context)):
    return await ctx.operation(ctx.app.state.collector.chat_scale, chat_id)


async def avatars(request: Request, ids: str = "", *, ctx=Depends(current_context)):
    try:
        wanted = list(dict.fromkeys(int(value) for value in ids.split(",") if value.strip()))
    except ValueError:
        raise HTTPException(422, "Use comma-separated numeric IDs.") from None
    if not 1 <= len(wanted) <= 48 or any(not -(2**63) <= value < 2**63 for value in wanted):
        raise HTTPException(422, "Ask for 1–48 avatars at a time.")
    store = ctx.app.state.store
    if store.get_setting("demo", False):
        return {"avatars": {str(value): None for value in wanted}}
    allowed = ctx.visible_chats(request)

    async def one(peer_id):
        if allowed is not None and peer_id not in allowed and not await asyncio.to_thread(
                store.sender_in_chats, peer_id, allowed):
            return None
        try:
            path = await ctx.app.state.collector.avatar(peer_id)
        except Exception:
            return None
        if not path:
            return None
        data = await asyncio.to_thread(Path(path).read_bytes)
        return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")

    found = await asyncio.gather(*(one(peer_id) for peer_id in wanted))
    return {"avatars": {str(peer_id): value for peer_id, value in zip(wanted, found)}}


async def avatar(request: Request, peer_id: int, *, ctx=Depends(current_context)):
    if ctx.app.state.store.get_setting("demo", False):
        raise HTTPException(404)
    allowed = ctx.visible_chats(request)
    if (
        allowed is not None
        and peer_id not in allowed
        and not await asyncio.to_thread(
            ctx.app.state.store.sender_in_chats, peer_id, allowed
        )
    ):
        raise HTTPException(404)
    path = await ctx.app.state.collector.avatar(peer_id)
    if not path:
        return Response(status_code=204)
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )


async def reveal_secret(
    body: Reveal, request: Request, *, ctx=Depends(current_context)
):
    ctx.require_chat(request, body.chat_id)
    if body.reason == "message" and body.message_id is None:
        raise HTTPException(422, "Select the message to reveal.")
    ctx.app.state.store.append(
        "panel.secret_revealed",
        {
            "chat_id": body.chat_id,
            "message_id": body.message_id,
            "reason": body.reason,
            "operator": request.state.principal.owner,
        },
    )
    return {"recorded": True}


async def media(
    request: Request, digest: str, inline: bool = False, *, ctx=Depends(current_context)
):
    if re.fullmatch("[0-9a-f]{64}", digest) is None:
        raise HTTPException(404)
    allowed = ctx.visible_chats(request)
    if allowed is not None and not await asyncio.to_thread(
        ctx.app.state.store.media_in_chats, digest, allowed
    ):
        raise HTTPException(404)
    path = ctx.root / "media" / digest
    if path.is_symlink():
        raise HTTPException(404)
    if not path.is_file():
        from ..storage import AUTOMATIC_BYTES

        try:
            found = await ctx.app.state.storage.fetch(digest, AUTOMATIC_BYTES if inline else None)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        except (OSError, TimeoutError):
            raise HTTPException(502, "The storage with this file cannot be reached now. Try again later.") from None
        if found is None:
            raise HTTPException(404)
    if inline:
        from ..media_preview import content_type

        mime = await asyncio.to_thread(content_type, path)
        return FileResponse(
            path,
            media_type=mime,
            filename=digest,
            content_disposition_type="inline"
            if mime != "application/octet-stream"
            else "attachment",
            headers={
                "Content-Security-Policy": "default-src 'none'; media-src 'self'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
            },
        )
    return FileResponse(path, media_type="application/octet-stream", filename=digest)


async def extension_list(*, ctx=Depends(current_context)):
    return {
        **ctx.app.state.extensions,
        "goal": extensions.workspace_goal(ctx.app.state.store),
    }


class ChatsOperations:
    def remove_targets(self, ids):
        store = self.app.state.store
        existing = {t["chat_id"]: t for t in store.targets()}
        if any((chat_id not in existing for chat_id in ids)):
            raise HTTPException(404, "This chat is not among the sources.")
        scope = scope_settings(store)
        additions = (
            set(ids) - set(scope["exclude"]) if scope["mode"] != "selected" else set()
        )
        if len(scope["exclude"]) + len(additions) > EXCLUDE_LIMIT:
            raise HTTPException(
                409,
                "The scope already excludes 5,000 chats, the most it keeps. Pause these chats instead, or switch the scope to chosen chats to remove them.",
            )
        with store.transaction():
            if additions:
                store.set_setting(
                    "scope",
                    {**scope, "exclude": sorted(set(scope["exclude"]) | additions)},
                )
            for chat_id in ids:
                store.remove_target(chat_id)
                removed_dossier = dossier.remove(store, chat_id, clear_cache=False)
                store.append(
                    "target.removed",
                    {
                        "title": existing[chat_id]["title"],
                        "dossier_removed": removed_dossier,
                        "excluded_from_scope": scope["mode"] != "selected",
                        "journal": "records already saved for this chat stay in the append-only journal",
                    },
                    chat_id,
                )
        pending = []
        for chat_id in ids:
            try:
                dossier.cache_path(store, chat_id).unlink(missing_ok=True)
            except OSError:
                pending.append(chat_id)
        return {
            "removed": len(ids),
            "excluded": len(additions),
            "cache_cleanup_pending": pending,
            "media": {"pending": "cancelled", "running": "may_finish", "saved": "kept"},
        }

    def save_capture(self, store, saved):
        store.set_setting("capture", normalize_capture(saved))
        store.append("capture.changed", capture_settings(store))

    def scope_state(self):
        collector = self.app.state.collector
        return {
            "settings": scope_settings(self.app.state.store),
            "recheck": recheck_settings(self.app.state.store),
            "folders": [
                {"id": f["id"], "title": f["title"]} for f in collector.folders.values()
            ],
            "warning": WIDE_WARNING,
        }

    def save_parameters(self, store, saved, before, after):
        store.set_setting("parameters", saved)
        store.append(
            "parameters.changed",
            {
                "before": before,
                "after": after,
                "applies": "from the next use of each value; Telegram client timeouts and retries from the next connection",
            },
        )

    def profile_view(self, event):
        if not event:
            return {"profile": None}
        return {
            "profile": {k: v for k, v in event["payload"].items() if k != "raw"},
            "seq": event["seq"],
            "observed_at": event["observed_at"],
        }

    def dossier_title(self, chat_id):
        if not self.app.state.store.get_setting("dossiers", {}).get(str(chat_id)):
            raise HTTPException(409, "Turn on people profiles for this chat first.")
        return next(
            (
                t["title"]
                for t in self.app.state.store.targets()
                if t["chat_id"] == chat_id
            ),
            None,
        )

    async def dossier_file(self, request, chat_id, password=None, encryption="zip"):
        title = self.dossier_title(chat_id)
        allowed = self.visible_chats(request)

        def build():
            value = dossier.signed(
                self.app.state.store,
                self.app.state.vault,
                chat_id,
                title,
                producer(),
                allowed_chats=allowed,
            )
            directory = self.root / "temporary-exports"
            directory.mkdir(mode=448, exist_ok=True)
            if directory.resolve().parent != self.root:
                raise ValueError(
                    "Temporary export directory must belong to this profile"
                )
            path = directory / (
                "tgwitness-export-dossier-" + secrets.token_hex(8) + ".json"
            )
            try:
                with path.open("xb") as out:
                    out.write(
                        json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8")
                    )
                if password is not None:
                    path = encrypt_export(
                        path,
                        "json",
                        password,
                        "tgwitness-dossier-" + str(chat_id) + ".json",
                        mode=encryption,
                    )
                return path
            except BaseException:
                path.unlink(missing_ok=True)
                raise

        async with self.export_lock:
            path = await build_file(build)
        try:
            await self.recheck_export_scope(request, allowed)
            return path
        except BaseException:
            path.unlink(missing_ok=True)
            raise
