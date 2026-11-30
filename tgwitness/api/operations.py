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
