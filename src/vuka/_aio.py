"""The asyncio loop that ``async def`` handlers, endpoints, guards and providers run on.

An ``async def`` is accepted wherever a plain function is — a page's
``mount``/``update``/``info``/events, an endpoint, a guard, a
``@vuka.provide`` constructor (an async generator for one with teardown).
The SDK tells them apart by :func:`is_async`; there is no decorator and no
mode to switch.

There is **one** event loop, on a thread of its own (``vuka-async``),
started the first time something async runs: an app without ``async def``
never starts it. A worker thread that takes an async call does the call's
synchronous part (find the page, build its instance from the state), hands
the coroutine to the loop with :func:`submit` and goes back to the pool —
it never waits on the loop. The call's reply is sent from the loop when the
coroutine finishes, and only then is the call's session released to its
next call (``_pool.Deferred``): the per-session order holds across sync and
async calls alike, and a session awaiting holds no thread.

:func:`run` is the one blocking bridge: a worker (or the main thread)
needing an async provider's value — a sync handler depending on an async
singleton, built once — waits for the loop to build it. It refuses to run
on the loop's own thread, where waiting would deadlock; code there awaits.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import inspect
import threading
from collections.abc import Coroutine
from typing import Any, TypeVar

from ._errors import VukaError

T = TypeVar("T")

#: The loop's thread name.
THREAD_NAME = "vuka-async"


def is_async(func: Any) -> bool:
    """Whether ``func`` is an ``async def`` (coroutine or async generator function)."""
    return inspect.iscoroutinefunction(func) or inspect.isasyncgenfunction(func)


class _Loop:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ident: int | None = None

    def get(self) -> asyncio.AbstractEventLoop:
        loop = self._loop
        if loop is not None:
            return loop
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                up = threading.Event()

                def main() -> None:
                    asyncio.set_event_loop(loop)
                    self._ident = threading.get_ident()
                    up.set()
                    loop.run_forever()

                threading.Thread(target=main, name=THREAD_NAME, daemon=True).start()
                up.wait()
                self._loop = loop
            return self._loop

    def on_thread(self) -> bool:
        return self._ident is not None and threading.get_ident() == self._ident


_loop = _Loop()


def loop() -> asyncio.AbstractEventLoop:
    """The loop, started on first use."""
    return _loop.get()


def on_loop_thread() -> bool:
    """Whether the caller runs on the loop's thread: inside a coroutine of the app's."""
    return _loop.on_thread()


async def _guarded(coro: Coroutine[Any, Any, T]) -> T:
    # KeyboardInterrupt and SystemExit escaping a task stop the loop itself
    # (asyncio re-raises them out of run_forever): the call fails instead
    try:
        return await coro
    except (KeyboardInterrupt, SystemExit) as e:
        raise RuntimeError(f"{type(e).__name__} raised inside a coroutine") from e


def submit(coro: Coroutine[Any, Any, T]) -> concurrent.futures.Future[T]:
    """Schedule ``coro`` on the loop; its result arrives on the returned future.

    The coroutine runs in a copy of the caller's context, as a plain call
    would: what the call being served set (``vuka.flash``'s messages) is
    what it sees."""
    loop = _loop.get()
    ctx = contextvars.copy_context()
    out: concurrent.futures.Future[T] = concurrent.futures.Future()

    def start() -> None:
        if not out.set_running_or_notify_cancel():
            coro.close()
            return
        task = loop.create_task(_guarded(coro), context=ctx)

        def done(t: asyncio.Task[T]) -> None:
            if t.cancelled():
                out.set_exception(concurrent.futures.CancelledError())
            elif (e := t.exception()) is not None:
                out.set_exception(e)
            else:
                out.set_result(t.result())

        task.add_done_callback(done)

    loop.call_soon_threadsafe(start)
    return out


def run(coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` on the loop and wait for its result (never from the loop's own thread)."""
    if _loop.on_thread():
        coro.close()
        raise VukaError("waiting on the event loop from its own thread would deadlock; await instead")
    return submit(coro).result()
