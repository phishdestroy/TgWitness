import asyncio
import contextvars
import functools
import sys
from concurrent.futures import ThreadPoolExecutor

# Journal commits of incoming Telegram updates have threads of their own. Panel searches, journal checks and exports
# share the default pool; when they fill it, a commit queued behind them holds up every later update of the collector.
CAPTURE = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tgwitness-capture")

# A journal commit and the event loop make many short calls that hand the interpreter lock back and forth. While an
# export renders a report or hashes files in another thread, each hand-back waited up to Python's default switch
# interval of 5 ms, so one commit took hundreds of milliseconds and later updates queued behind it. With 0.5 ms the
# commits stay within tens of milliseconds and the export takes as long as before.
SWITCH_INTERVAL = 0.0005


def responsive_threads():
    sys.setswitchinterval(SWITCH_INTERVAL)


async def limited_in_thread(slots, function, *args):
    await slots.acquire()
    try:
        task = asyncio.create_task(asyncio.to_thread(function, *args))
    except BaseException:
        slots.release()
        raise

    def finished(worker):
        slots.release()
        if not worker.cancelled():
            worker.exception()

    task.add_done_callback(finished)
    return await asyncio.shield(task)


async def complete_in_thread(function, *args):
    return await _complete(asyncio.create_task(asyncio.to_thread(function, *args)))


async def capture_in_thread(function, *args):
    loop = asyncio.get_running_loop()
    call = functools.partial(contextvars.copy_context().run, function, *args)
    return await _complete(asyncio.ensure_future(loop.run_in_executor(CAPTURE, call)))


async def _complete(task):
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:


        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise
