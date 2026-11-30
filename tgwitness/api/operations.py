from fastapi import Depends, Request

from .. import operations
from ..store import utcnow
from ..workers import complete_in_thread
from .dependencies import current_context


def visible(ctx, request, principal, workspace, item):
    """The operations an access may see: everything for the administrator; otherwise only what the subsystem's own
    route would show it."""
    if principal.admin:
        return True
    if item["type"] in ("account_export", "history_forward", "verification", "analysis"):
        return False
    if item["type"] == "chat_export":
        return principal.may("export") and workspace == ctx.profile_id and ctx.export_visible(request, item["native_id"])
    return principal.chats(workspace) is None


async def list_operations(request: Request, *, ctx=Depends(current_context)):
    """Long-running work of this workspace and, on the main panel, of every workspace this access opens fully."""
    principal = request.state.principal

    def read():
        found = []
        profiles = getattr(ctx.app.state, "profiles", None)
        apps = [(ctx.profile_id, ctx.app)]
        if ctx.profile_id == "default" and profiles is not None:
            apps += [(key, entry.get("app")) for key, entry in list(profiles.entries.items())
                     if key != "default" and entry.get("app") is not None and principal.opens(key)]
        for workspace, app in apps:
            found += [item for item in operations.workspace_operations(app, workspace)
                      if visible(ctx, request, principal, workspace, item)]
        if ctx.profile_id == "default" and (principal.admin or principal.may("export")):
            found += operations.multi_exports(ctx.app, lambda job_id: ctx.multi_visible(request, job_id))
        return operations.ordered(found)
    items = await complete_in_thread(read)
    return {"operations": items, "active": sum(item["active"] for item in items), "checked_at": utcnow()}


async def compare_observations(request: Request, chat_id: int, message_id: int, signed: bool = False, *,
                               ctx=Depends(current_context)):
    """How each account workspace this access opens observed one message; signed=1 returns the comparison signed
    with this workspace's key, to keep with a case."""
    from fastapi import HTTPException
    from fastapi.responses import Response

    from .. import observation_compare
    from ..store import canonical
    principal = request.state.principal
    if not 1 <= message_id <= 2**53:
        raise HTTPException(422, "Choose a message.")

    def read():
        profiles = getattr(ctx.app.state, "profiles", None)
        entries = [(ctx.profile_id, ctx.app)]
        if profiles is not None:
            entries = [(key, entry.get("app")) for key, entry in list(profiles.entries.items())]
        sources = observation_compare.gather(entries, principal, chat_id, message_id)
        if not sources:
            raise HTTPException(403, "This chat is not open to this access.")
        return observation_compare.compare(sources, chat_id, message_id)
    result = await complete_in_thread(read)
    if not signed:
        return result
    document = await complete_in_thread(observation_compare.signed, ctx.app.state.vault, result)
    return Response(canonical(document), media_type="application/json", headers={
        "Content-Disposition": 'attachment; filename="tgwitness-observation-comparison.json"'})


async def resolve_reference(request: Request, ref: str, *, ctx=Depends(current_context)):
    """Resolves a portable evidence reference in the workspaces this access opens, under the panel's access rules."""
    from fastapi import HTTPException

    from .. import evidence_refs
    if len(ref) > 4096:
        raise HTTPException(422, "The reference is too long.")

    def find():
        profiles = getattr(ctx.app.state, "profiles", None)
        entries = [(ctx.profile_id, ctx.app)]
        if profiles is not None:
            entries = [(key, entry.get("app")) for key, entry in list(profiles.entries.items())]
        return evidence_refs.resolve(entries, request.state.principal, ref)
    try:
        return await complete_in_thread(find)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


async def export_catalog_list(request: Request, limit: int = 50, before: int | None = None, format: str | None = None,
                              sha256: str | None = None, since: str | None = None, until: str | None = None, *,
                              ctx=Depends(current_context)):
    from fastapi import HTTPException

    from .. import export_catalog
    principal = request.state.principal
    if before is not None and before < 1:
        raise HTTPException(422, "This page of the catalog is unavailable.")
    try:
        found = await complete_in_thread(export_catalog.listing, ctx.app.state.store, principal, ctx.profile_id, limit,
                                         before, format, sha256, since, until)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {**found, "note": export_catalog.NOT_IDENTICAL}


async def export_catalog_compare(request: Request, first: str, second: str, *, ctx=Depends(current_context)):
    from fastapi import HTTPException

    from .. import export_catalog
    try:
        return await complete_in_thread(export_catalog.compare, ctx.app.state.store, first, second,
                                        request.state.principal, ctx.profile_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


async def export_catalog_verify(request: Request, export_id: str, *, ctx=Depends(current_context)):
    from fastapi import HTTPException

    from .. import export_catalog, operations as running_work
    try:
        with running_work.running(ctx.app.state, "verification", ctx.profile_id, "Export verification"):
            return await complete_in_thread(export_catalog.verify, ctx.app.state.store, export_id,
                                            request.state.principal, ctx.profile_id, ctx.app.state.vault.public_key)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


async def export_catalog_repeat(request: Request, export_id: str, *, ctx=Depends(current_context)):
    """Makes a new package of the same logical scope; the catalog names the earlier one as its predecessor."""
    from fastapi import HTTPException

    from .. import export_catalog
    from ..report import ReportOptions
    try:
        asked = await complete_in_thread(export_catalog.request_of, ctx.app.state.store, export_id,
                                         request.state.principal, ctx.profile_id)
        draft = ReportOptions.model_validate(asked["options"]) if asked.get("options") else None
        path, headers = await ctx.build_export(asked["format"], request, None, asked.get("language"), "zip", draft,
                                               previous=export_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    path.unlink(missing_ok=True)
    return {"id": headers.get("X-TgWitness-Export-ID"), "previous": export_id, "note": export_catalog.NOT_IDENTICAL}


async def record_reference(request: Request, seq: int, *, ctx=Depends(current_context)):
    """The portable evidence reference of one record this access may read."""
    from fastapi import HTTPException

    from .. import evidence_refs
    from ..board import admin_record
    principal = request.state.principal

    def find():
        with ctx.app.state.store.reading() as db:
            row = db.execute("SELECT seq, hash, kind, chat_id, message_id FROM events WHERE seq=?", (seq,)).fetchone()
        event = dict(row) if row else None
        allowed = principal.chats(ctx.profile_id)
        if event is None or allowed is not None and event["chat_id"] not in allowed \
                or admin_record(event) and not principal.admin:
            raise HTTPException(404, "Record is unavailable to this access.")
        return evidence_refs.reference(ctx.app.state.store, ctx.app.state.vault, event)
    return await complete_in_thread(find)


async def timeline_export(request: Request, *, ctx=Depends(current_context)):
    """The investigation timeline of chosen chats or a case as JSONL and CSV for Timesketch, with a signed manifest."""
    from fastapi import HTTPException
    from pydantic import ValidationError

    from ..downloads import TemporaryDownload, build_file
    from ..timeline_export import TimelineRequest, package
    principal = request.state.principal
    if not principal.may("export"):
        raise HTTPException(403, "The timeline needs the export permission.")
    try:
        body = TimelineRequest.model_validate(await request.json())
    except ValidationError as exc:
        raise HTTPException(422, str(exc.errors()[0].get("msg"))) from None
    async with ctx.export_lock:
        try:
            path = await build_file(lambda: package(ctx.app.state.store, ctx.app.state.vault, principal,
                                                    ctx.profile_id, body))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    return TemporaryDownload(path, filename="tgwitness-timeline.zip", media_type="application/zip")
