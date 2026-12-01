import asyncio
import threading
from datetime import datetime, timezone
from typing import Literal

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from .fulltext import SOURCES, Query, SnapshotGone
from .store import JOURNAL_KIND_GROUPS
from .workers import limited_in_thread

MATCH_FIELDS = ("source", "score", "focus", "job_id", "machine_recognition", "excerpt", "excerpt_truncated",
                "engine", "model_version", "language", "completed_at", "similar_spelling")


class IndexSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["disk", "memory", "off"]


def moment(value):
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value) if len(value) <= 64 else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise HTTPException(422, "Dates must be ISO timestamps with a timezone.")
    return parsed.astimezone(timezone.utc)


def register(app, authenticate, workspace_id):
    reads = asyncio.Semaphore(2)

    def administrator(request):
        if not request.state.principal.admin:
            raise HTTPException(403, "Only the main administrator can change the search index.")

    async def run(function, *args):
        try:
            return await limited_in_thread(reads, function, *args)
        except SnapshotGone as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except TimeoutError as exc:
            raise HTTPException(503, str(exc)) from None

    async def watched(request, cancel, function):
        async def listen():
            while (await request.receive())["type"] != "http.disconnect":
                pass
            cancel.set()

        listener = asyncio.ensure_future(listen())
        try:
            return await run(function)
        except asyncio.CancelledError:
            cancel.set()
            raise
        finally:
            listener.cancel()

    @app.get("/api/search", dependencies=[Depends(authenticate)])
    async def search(request: Request, q: str = "", chat_id: int | None = None, source: str = "messages",
                     since: str | None = None, until: str | None = None, order: str = "relevance",
                     match: str = "all", limit: int = 100, offset: int = 0, kind: str = "", similar: bool = False,
                     snapshot: str | None = None):
        if snapshot is not None and not 0 < len(snapshot) <= 64:
            raise HTTPException(422, "Search again to see the current results.")
        allowed = request.state.principal.chats(workspace_id)
        if chat_id is not None and allowed is not None and chat_id not in allowed:
            raise HTTPException(403, "This chat is not open to this access.")
        if source not in ("all", *SOURCES):
            raise HTTPException(422, "Choose messages, ocr, transcription or all sources.")
        start, end = moment(since), moment(until)
        if start and end and start > end:
            raise HTTPException(422, "The start must precede the end of the selected period.")
        chats = {chat_id} if chat_id is not None else allowed
        kinds = list(dict.fromkeys(match for value in kind.split(",") if value.strip()
                                   for match in JOURNAL_KIND_GROUPS.get(value.strip(), (value.strip(),))))
        cancel = threading.Event()

        def find():
            result = app.state.store.fulltext.search(
                Query(q, match, similar), chat_ids=chats, since=start, until=end,
                sources=SOURCES if source == "all" else (source,), order=order, limit=limit, offset=offset,
                public=allowed is not None, kinds=kinds, snapshot=snapshot, cancel=cancel)
            events = []
            for hit in result["hits"]:
                events.append({**hit["event"], "match": {key: hit[key] for key in MATCH_FIELDS if key in hit}})
            return {"events": events, "next_offset": result["next_offset"], "matched": result["matched"],
                    "query": result["query"], "index": result["index"], "order": result["order"],
                    "snapshot": result["snapshot"], "newer_available": result["newer_available"],
                    "derived_note": "Recognized text is machine output linked to its media.saved record, "
                                    "not text sent in Telegram." if source != "messages" else None}
        return await watched(request, cancel, find)

    @app.get("/api/search/status", dependencies=[Depends(authenticate)])
    async def status(request: Request):
        allowed = request.state.principal.chats(workspace_id)
        return await run(app.state.store.fulltext.status, allowed is not None)

    @app.post("/api/search/settings", dependencies=[Depends(authenticate)])
    async def settings(request: Request, body: IndexSettings):
        administrator(request)
        return await run(app.state.store.fulltext.configure, body.mode)

    @app.post("/api/search/rebuild", dependencies=[Depends(authenticate)])
    async def rebuild(request: Request):
        administrator(request)
        return await run(app.state.store.fulltext.rebuild)
