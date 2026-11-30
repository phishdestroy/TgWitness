import csv
import copy
import io
import json
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import ValidationError

from . import board, board_projection, tuning
from .access import Principal, Refused
from .board_models import MODELS, SliceQuery
from .store import canonical, utcnow
from .verify import board_scope, board_slice_summary, board_where
from .workers import complete_in_thread

SELECTION_TEXT = {"collection": 64, "author": 64, "label": 200, "state": 16, "q": 200, "kind": 16}
SELECTION_PICKS = 5000
SELECTION_CHUNK = 200
SELECTION_SECONDS = 3600
SELECTION_KEPT = 32
SELECTION_EXPIRED = "This report selection expired. Select the cards again."


def feed_bounds(values):
    bounds = {}
    for key in ("from", "to"):
        if raw := values.get(key):
            try:
                if not isinstance(raw, str):
                    raise ValueError()
                value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if value.tzinfo is None:
                    raise ValueError()
                bounds[key] = value.astimezone(timezone.utc)
            except ValueError:
                raise HTTPException(422, "Feed times must include a UTC offset.") from None
    if "from" in bounds and "to" in bounds and bounds["from"] > bounds["to"]:
        raise HTTPException(422, "Feed start must precede its end.")
    return bounds


def selection_filters(raw):
    if not isinstance(raw, dict) or set(raw) - {*SELECTION_TEXT, "chat", "comments", "from", "to"}:
        raise HTTPException(422, "Invalid report selection.")
    filters = {}
    for key, size in SELECTION_TEXT.items():
        value = raw.get(key) or None
        if value is not None and (not isinstance(value, str) or len(value) > size):
            raise HTTPException(422, "Invalid report selection.")
        filters[key] = value
    filters["q"] = filters["q"] or ""
    chat = raw.get("chat")
    if chat in (None, ""):
        filters["chat"] = None
    elif type(chat) is int or isinstance(chat, str) and re.fullmatch(r"-?[1-9]\d{0,18}", chat):
        filters["chat"] = int(chat)
    else:
        raise HTTPException(422, "Invalid report selection.")
    if raw.get("comments") not in (None, "", False, True, "true"):
        raise HTTPException(422, "Invalid report selection.")
    filters["comments"] = raw.get("comments") in (True, "true")
    filters["bounds"] = feed_bounds(raw)
    return filters


def selection_picks(raw):
    if not isinstance(raw, list) or len(raw) > SELECTION_CHUNK:
        raise HTTPException(422, "Invalid report selection.")
    picks = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"id", "annotation_hash"} \
                or not isinstance(item["id"], str) or not re.fullmatch(r"[a-f0-9]{32}", item["id"]) \
                or not isinstance(item["annotation_hash"], str) or not re.fullmatch(r"[a-f0-9]{64}", item["annotation_hash"]):
            raise HTTPException(422, "Invalid report selection.")
        picks.append({"id": item["id"], "annotation_hash": item["annotation_hash"]})
    return picks


def register(app, authenticate, workspace):
    selections, selection_lock = {}, threading.Lock()

    def service():
        return board.Board(app.state.store, workspace)

    def holder(who):
        return who.owner, who.session_id

    def kept_selection(identifier, who, kind):
        now = time.monotonic()
        with selection_lock:
            for key in [key for key, item in selections.items() if now - item["kept_at"] > SELECTION_SECONDS]:
                selections.pop(key)
            entry = selections.get(identifier) if isinstance(identifier, str) else None
        if entry is None or entry["holder"] != holder(who) or kind not in entry:
            raise HTTPException(404, SELECTION_EXPIRED)
        return entry

    def keep_selection(entry):
        identifier = secrets.token_hex(16)
        with selection_lock:
            selections[identifier] = {**entry, "kept_at": time.monotonic()}
            while len(selections) > SELECTION_KEPT:
                selections.pop(next(iter(selections)))
        return identifier

    def current(request):
        token = request.headers.get("authorization", "").partition(" ")[2]
        if request.state.principal.admin and secrets.compare_digest(token, getattr(app.state, "local_demo_token", "") or "\0"):
            return request.state.principal
        who = app.state.access.resolve(token, request.client.host if request.client else "unknown")
        if who is None:
            raise Refused("This access is no longer available.")
        board.require_scope(who, workspace, set())
        return who

    async def run(request, function, *, write=False):
        def execute():
            try:
                if not app.state.store.signer:
                    raise ValueError("Unlock the workspace first.")
                if write:
                    return function(app.state.store.db, current(request))
                board_projection.ensure(app.state.store)
                for attempt in (1, 2):
                    try:
                        with app.state.store.snapshot() as snapshot:
                            who = current(request)
                            authorization = copy.deepcopy((who.public(), who.chats(workspace)))
                            result = function(snapshot.connection, who)
                            latest = current(request)
                            if authorization != (latest.public(), latest.chats(workspace)):
                                raise Refused("Access changed during this read. Reload the board.")
                            return result
                    except (json.JSONDecodeError, sqlite3.DatabaseError):
                        if attempt == 2:
                            raise
                        board_projection.ensure(app.state.store, force=True)
            except Refused as exc:
                raise HTTPException(403, str(exc)) from None
            except KeyError:
                raise HTTPException(404, "Card not found.") from None
            except (ValueError, ValidationError) as exc:
                raise HTTPException(422, str(exc)) from None
        return await complete_in_thread(execute)

    @app.get("/api/board", dependencies=[Depends(authenticate)])
    async def feed(request: Request, collection: str | None = None, chat: int | None = None,
                   author: str | None = None, label: str | None = None, state: str | None = None,
                   q: str = "", kind: str | None = None, comments: bool = False,
                   offset: int = 0, limit: int = 50, order: str = "newest", after: int | None = None):
        if not 0 <= offset <= 1000000 or not 1 <= limit <= 200 or len(q) > 200 or order not in {"newest", "oldest"} \
                or after is not None and not 0 <= after <= 2**53:
            raise HTTPException(422, "Invalid feed window.")
        bounds = feed_bounds(request.query_params)
        def read(db, who):
            result = service().feed(db, who, collection=collection, chat=chat, author=author, label=label, state=state,
                                    q=q, kind=kind, comments=comments, bounds=bounds, after=after, offset=offset,
                                    limit=limit, order=order)
            thumbnails = tuning.value(app.state.store, "board_thumbnails")
            for item in result["cards"]:
                if item.get("target"):
                    target = board.visible_target(board.event_by_hash(db, item["target"]["event_hash"]), who)
                    item["preview"] = target
                    item["dangling"] = target is None
                    if target and target["chat_id"] is not None and target["message_id"] is not None and thumbnails:
                        media = []
                        for row in db.execute("SELECT payload FROM events WHERE chat_id=? AND message_id=? AND kind='media.saved' ORDER BY seq DESC LIMIT 4", (target["chat_id"], target["message_id"])):
                            payload = json.loads(row[0])
                            if payload.get("media_sha256"):
                                media.append({"sha256": payload["media_sha256"], "mime_type": payload.get("mime_type"), "size": payload.get("size"), "name": payload.get("name")})
                        item["preview_media"] = media
            result["thumbnails"] = thumbnails
            result["limits"] = board.soft_limits(app.state.store, result.pop("counts"))
            return result
        return await run(request, read)

    @app.get("/api/board/card/{identifier}", dependencies=[Depends(authenticate)])
    async def detail(request: Request, identifier: str):
        return await run(request, lambda db, who: service().detail(db, who, identifier))

    def participants(db, who, identifier):
        card = service().card(db, who, identifier)
        scope = board_scope(card, board_projection.Lookup(db))
        result = [{"id": "admin", "label": "Main administrator"}]
        with app.state.access.lock:
            grants = copy.deepcopy(app.state.access.grants)
        for grant in grants:
            if grant.get("revoked_at") or grant.get("expires_at") and grant["expires_at"] <= time.time():
                continue
            try:
                board.require_scope(Principal(False, grant["label"], grant, group_of=app.state.access.group_of), workspace, scope)
            except Refused:
                continue
            result.append({"id": grant["id"], "label": grant["label"]})
        return result

    @app.get("/api/board/card/{identifier}/participants", dependencies=[Depends(authenticate)])
    async def card_participants(request: Request, identifier: str):
        return await run(request, lambda db, who: participants(db, who, identifier))

    @app.post("/api/board/slice-preview", dependencies=[Depends(authenticate)])
    async def preview(request: Request, body: SliceQuery):
        def read(db, who):
            board.require_scope(who, workspace, None if body.include_unscoped else set(body.chats()))
            return board_slice_summary(db, body.model_dump(by_alias=True))
        return await run(request, read)

    @app.get("/api/board/slice/{identifier}/records", dependencies=[Depends(authenticate)])
    async def slice_records(request: Request, identifier: str, offset: int = 0, limit: int | None = None, recompute: int = 1):
        limit = limit or tuning.value(app.state.store, "board_preview_records")
        if offset < 0 or not 1 <= limit <= 5000:
            raise HTTPException(422, "Invalid slice page.")
        return await run(request, lambda db, who: service().slice(db, who, identifier, offset, limit))

    @app.get("/api/board/slice/{identifier}/export", dependencies=[Depends(authenticate)])
    async def slice_export(request: Request, identifier: str, format: str = "json"):
        if format not in {"json", "csv"}:
            raise HTTPException(422, "Choose JSON or CSV.")
        def read(db, who):
            if not who.may("export"):
                raise Refused("Export permission is required.")
            card = service().detail(db, who, identifier)["card"]
            if card["kind"] != "board.slice" or card["removed"]:
                raise KeyError(identifier)
            where, args = board_where(card["query"])
            items = []
            size = 0
            for row in db.execute("SELECT * FROM events WHERE " + where + " ORDER BY seq", args):
                event = dict(row)
                event["payload"] = json.loads(event["payload"])
                size += len(canonical(event))
                if size > 64 * 1024**2:
                    raise ValueError("Selection exceeds 64 MiB. Narrow the slice or use the signed ZIP.")
                items.append(event)
            if format == "csv":
                from .evidence import safe_cell
                output = io.StringIO()
                writer = csv.writer(output)
                writer.writerow(["seq", "observed_at", "source_at", "kind", "chat_id", "message_id", "actor_id", "event_hash"])
                for event in items:
                    writer.writerow([safe_cell(event.get(key)) for key in ("seq", "observed_at", "source_at", "kind", "chat_id", "message_id", "actor_id", "hash")])
                return output.getvalue().encode()
            statement = {"format": "tgwitness-board-selection-v1", "public_key": app.state.vault.public_key,
                         "created_at": utcnow(), "journal_head": board.journal_head(db), "card_id": identifier,
                         "query": card["query"], "items": items}
            return canonical({"statement": statement, "signature": app.state.vault.sign(canonical(statement))})
        data = await run(request, read)
        return Response(data, media_type="application/json" if format == "json" else "text/csv",
                        headers={"Content-Disposition": 'attachment; filename="board-slice.' + format + '"'})

    @app.get("/api/board/export", dependencies=[Depends(authenticate)])
    async def export(request: Request):
        def read(db, who):
            if not who.may("export"):
                raise Refused("Export permission is required.")
            state = service().read(db, who)
            if who.chats(workspace) is None:
                return board.export_state(db, app.state.vault)
            statement = {"format": "tgwitness-case-board-disclosure-v1", "created_at": utcnow(),
                         "public_key": app.state.vault.public_key, "state": state,
                         "meaning": "Only annotations visible to the exporting access; not the complete annotations chain"}
            return {"statement": statement, "signature": app.state.vault.sign(canonical(statement))}
        value = await run(request, read)
        return Response(canonical(value), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="case-board.json"'})

    @app.get("/api/board/graph", dependencies=[Depends(authenticate)])
    async def investigation_graph(request: Request, case: str | None = None, relation: str = "", origin: str = ""):
        relations = [item for item in relation.split(",") if item][:30]
        origins = [item for item in origin.split(",") if item in ("observed", "extracted", "hypothesis")]
        if case is not None and not re.fullmatch(r"[a-f0-9]{32}", case):
            raise HTTPException(422, "Unknown case.")
        return await run(request, lambda db, who: board.graph(db, who, workspace, case, relations, origins))

    @app.post("/api/board/projection/rebuild", dependencies=[Depends(authenticate)])
    async def rebuild_projection(request: Request):
        def rebuild(db, who):
            if not who.may("board.manage"):
                raise Refused("Rebuilding the Case Board index requires board.manage.")
            board_projection.ensure(app.state.store, force=True)
            with app.state.store.reading() as connection:
                return {"rebuilt": True, **board_projection.state(connection)}
        return await run(request, rebuild, write=True)

    @app.post("/api/board/selection", dependencies=[Depends(authenticate)])
    async def report_selection(request: Request, body: dict):
        if set(body) - {"filters", "cards", "draft", "complete"} or ("filters" in body) == ("cards" in body) \
                or "filters" in body and ("draft" in body or "complete" in body) \
                or body.get("complete", True) not in (True, False):
            raise HTTPException(422, "Invalid report selection.")
        filters = selection_filters(body["filters"]) if "filters" in body else None
        picks = selection_picks(body["cards"]) if "cards" in body else None
        draft, complete = body.get("draft"), body.get("complete", True)

        def compute(db, who):
            if filters is not None:
                return holder(who), service().selection(db, who, filters=filters)
            board.require_scope(who, workspace, set())
            earlier = kept_selection(draft, who, "picks")["picks"] if draft is not None else []
            chosen = list({item["id"]: item for item in [*earlier, *picks]}.values())
            if len(chosen) > SELECTION_PICKS:
                raise ValueError("A report selection holds at most 5,000 chosen cards.")
            if not complete:
                return holder(who), {"picks": chosen}
            return holder(who), service().selection(db, who, picked=chosen)
        owner, value = await run(request, compute)
        if draft is not None:
            with selection_lock:
                selections.pop(draft, None)
        if "picks" in value:
            return {"draft": keep_selection({"holder": owner, "picks": value["picks"]}), "received": len(value["picks"])}
        shown = None if filters is None else {
            **{key: item for key, item in filters.items() if key != "bounds"},
            **{key: filters["bounds"][key].isoformat(timespec="seconds").replace("+00:00", "Z")
               if key in filters["bounds"] else None for key in ("from", "to")}}
        identifier = keep_selection({"holder": owner, "selection": value})
        return {"id": identifier, "mode": "cards" if filters is None else "filters", "filters": shown,
                **{key: value[key] for key in ("created_at", "workspace", "journal_head", "annotations_head", "counts",
                                               "excluded_reasons")},
                "excluded": value["excluded"][:100]}

    @app.get("/api/board/selection/{identifier}", dependencies=[Depends(authenticate)])
    async def report_selection_page(request: Request, identifier: str, offset: int = 0, limit: int = 500):
        if not 0 <= offset <= board.SELECTION_CARDS or not 1 <= limit <= 1000:
            raise HTTPException(422, "Invalid report selection.")

        def read(db, who):
            board.require_scope(who, workspace, set())
            value = kept_selection(identifier, who, "selection")["selection"]
            for pin in value["cards"]:
                try:
                    board.require_scope(who, workspace, None if pin["scope"] is None else set(pin["scope"]))
                except Refused:
                    raise Refused("Access changed after this selection. Select the cards again.") from None
            cards = value["cards"][offset:offset + limit]
            following = offset + len(cards)
            return {"id": identifier, "offset": offset, "total": len(value["cards"]), "cards": cards,
                    "next_offset": following if following < len(value["cards"]) else None}
        return await run(request, read)

    @app.post("/api/board/{action}", dependencies=[Depends(authenticate)])
    async def create(request: Request, action: str, body: dict):
        if action not in MODELS:
            raise HTTPException(404, "Board action not found.")
        def append(db, who):
            validated = MODELS[action].model_validate(body).model_dump(by_alias=True, exclude_none=True)
            with app.state.access.lock:
                with app.state.store.transaction():
                    who = current(request)
                    if action == "comment" and validated.get("mentions"):
                        allowed = {item["id"] for item in participants(db, who, validated["parent_id"])}
                        if not set(validated["mentions"]) <= allowed:
                            raise ValueError("A mentioned participant does not have access to this card.")
                    return service().append(action, validated, who, authorize=lambda: current(request))
        return await run(request, append, write=True)
