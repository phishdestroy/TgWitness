import asyncio
import secrets
import time
import weakref
from pathlib import Path

from starlette.responses import FileResponse

from .export_history import DELIVERY
from .workers import complete_in_thread

DELIVERY_HEADER = "X-TgWitness-Delivery"
DELIVERY_ID_HEADER = "X-TgWitness-Delivery-ID"
HOLD_SECONDS = 6 * 3600
HOLD_LIMIT = 200
HEAVY_BUILDS = 2
HEAVY_SLOTS = weakref.WeakKeyDictionary()


def delivery(app, request, export_id, mark):
    """Return the mark to run after a complete response, or hold it for the panel's receipt.

    The operating system buffers several megabytes of a response, so a server cannot tell whether a client kept the
    whole file. The panel asks to confirm the download itself; the mark then waits for that receipt."""
    if mark is None or request is None or not export_id or request.headers.get(DELIVERY_HEADER) != "confirm":
        return mark, {}
    held, now = holding(app, "held_deliveries"), time.monotonic()
    while len(held) >= HOLD_LIMIT:
        held.pop(next(iter(held)))
    operation = secrets.token_hex(16)
    held[operation] = (now + HOLD_SECONDS, export_id, mark)
    return None, {DELIVERY_HEADER: "held", DELIVERY_ID_HEADER: operation}


def holding(app, name):
    items, now = getattr(app.state, name, None), time.monotonic()
    if items is None:
        items = {}
        setattr(app.state, name, items)
    for key, value in list(items.items()):
        if value[0] < now:
            items.pop(key, None)
    return items


def confirm_delivery(app, export_id, operation):
    held, done = holding(app, "held_deliveries"), holding(app, "confirmed_deliveries")
    if operation in done:
        return done[operation][1] == export_id
    if operation not in held or held[operation][1] != export_id:
        return False
    until, _, mark = held.pop(operation)
    if until < time.monotonic():
        return False
    token = DELIVERY.set({"how": "received", "operation": operation})
    try:
        mark()
    finally:
        DELIVERY.reset(token)
    while len(done) >= HOLD_LIMIT:
        done.pop(next(iter(done)))
    done[operation] = (until, export_id)
    return True


def heavy_slots():
    loop = asyncio.get_running_loop()
    slots = HEAVY_SLOTS.get(loop)
    if slots is None:
        slots = HEAVY_SLOTS[loop] = asyncio.Semaphore(HEAVY_BUILDS)
    return slots


async def build_file(function):
    path = None

    def build():
        nonlocal path
        path = function()
        return path

    async with heavy_slots():
        try:
            return await complete_in_thread(build)
        except BaseException:
            if path is not None:
                Path(path).unlink(missing_ok=True)
            raise


class TemporaryDownload(FileResponse):
    def __init__(self, path, *, delivered=None, **kwargs):
        super().__init__(path, **kwargs)
        self.delivered = delivered

    async def __call__(self, scope, receive, send):
        state = {"status": None, "sent": False, "gone": False}

        async def watched_send(message):
            if message["type"] == "http.response.start":
                state["status"] = message.get("status")
            await send(message)
            if message["type"] == "http.response.pathsend" or (
                    message["type"] == "http.response.body" and not message.get("more_body", False)):
                state["sent"] = True

        async def watched_receive():
            message = await receive()
            if message["type"] == "http.disconnect" and not state["sent"]:
                state["gone"] = True
            return message

        try:
            await super().__call__(scope, watched_receive, watched_send)
        finally:
            Path(self.path).unlink(missing_ok=True)
        if self.delivered is not None and state["sent"] and not state["gone"] and state["status"] == 200 \
                and scope.get("method") != "HEAD":
            self.delivered()


class RetainedDownload(FileResponse):
    def __init__(self, path, *, release, **kwargs):
        super().__init__(path, **kwargs)
        self.release = release

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()
