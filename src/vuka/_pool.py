"""The worker pool: the engine's calls on N threads, in order per session.

The host holds nothing between calls (each builds a fresh instance from the
state the engine sends), so calls can run side by side — except two calls
of one session, whose second must see the state the first produced. So
the guarantee is **per-session FIFO**: calls carrying the same ``session`` never
overlap and run in the order they arrived; calls of different sessions
overlap freely, up to the pool's size. A new page's ``mount`` is simply its
session's first call.

The structure is a keyed executor over one queue:

- the reader thread submits each call as it reads it. A call whose session
  no worker holds claims the session and goes on the shared run queue; a
  call whose session is held (running, or already queued) is parked on
  that session's backlog, in arrival order;
- a free worker takes the next call off the run queue and runs it; when
  the call returns, the worker runs the session's backlog, oldest first,
  and releases the session only when the backlog is empty.

Claiming and parking happen under one lock at submit time, so a session has
at most one call queued or running and the rest wait behind it in the order
they arrived. A call without a session (none of the engine's lack one; a
hand-driven test's may) claims nothing and runs whenever a worker is free.
A session whose calls keep coming is drained by the worker holding it, so
it never takes more than one worker; the other sessions run on the rest.

With one worker there is nothing to key: every call goes on the run queue
in arrival order and runs one at a time — the v0 model, unchanged.

**A call may finish later than its job** (an ``async def`` handler,
``vuka._aio``): the job then returns a :class:`Deferred` and the worker is
free at once, while the session stays held — through the await, until the
deferred is finished (from the event loop, after the reply is sent). Its
completion releases the session the way a returning job does: the
session's next parked call goes on the run queue, still the session's
owner, or the session is let go when nothing is parked. No thread waits for
the loop, and a session's calls stay one at a time in arrival order
whichever mix of sync and async they are. With one worker, calls go on the
run queue unclaimed (so the v0 order holds for sync calls), and a session
is held only while one of its calls is deferred: a call of it the worker
takes off the run queue meanwhile is parked instead of run. The one
worker takes calls in arrival order, so the parked calls are in arrival
order, and each arrived before any call of the session still on the run
queue; the released call goes on the run queue's end holding the session,
so the session's calls ahead of it there are parked behind the backlog
when taken — the order stays the arrival order.

**Workers wake when calls stall, not per call.** One worker (the primary)
always takes from the run queue; the others are helpers that sleep until a
monitor thread wakes them. The monitor looks while calls are queued: when a
whole tick (:data:`STALL`, 0.5ms) passes with calls waiting and none
finishing, the running workers are blocked — on a query, a request, a lock
— and a helper is woken. A woken helper runs calls until the run queue is
empty, then sleeps again. So handlers that wait on I/O get up to ``size``
workers, while handlers that only compute (the common page call: tens of
microseconds) keep running on the primary: under the GIL more threads
cannot run Python faster, and waking one per call costs more than the call
(on bench/, a pool waking a worker per call served the HTTP row 10–30%
slower than one thread did). The monitor is idle while nothing is queued.
"""

from __future__ import annotations

import os
import queue
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Hashable
from typing import Any

from ._errors import VukaError

#: The environment variable sizing the pool, when ``vuka.run(workers=)`` doesn't.
WORKERS_ENV = "VUKA_WORKERS"

#: The default size: the most calls blocked on I/O at once before others
#: queue behind them. Workers past the first only run while calls stall,
#: so a larger pool costs an idle thread, not throughput.
DEFAULT_WORKERS = min(8, os.cpu_count() or 1)

#: How long queued calls may wait with no call finishing before another
#: worker is woken: the workers running are blocked (a query, a request),
#: not computing.
STALL = 0.0005

Job = Callable[[], Any]


class Deferred:
    """A job's result when its work finishes later: the pool holds the
    job's key, with the worker free, until :meth:`finish` is called."""

    __slots__ = ("_lock", "_done", "_then")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._done = False
        self._then: Callable[[], None] | None = None

    def finish(self) -> None:
        with self._lock:
            self._done = True
            then, self._then = self._then, None
        if then is not None:
            then()

    def defer(self, then: Callable[[], None]) -> bool:
        """Call ``then`` on :meth:`finish`; False (and no call) when it finished already."""
        with self._lock:
            if self._done:
                return False
            self._then = then
            return True


class Pool:
    """Up to ``size`` worker threads running jobs, ordered per key."""

    def __init__(self, size: int, *, name: str = "vuka-worker", stall: float = STALL):
        if size < 1:
            raise ValueError(f"a worker pool needs at least one thread, not {size}")
        self.size = size
        self._stall = stall
        #: (key, job, owner): an owner holds its key already (claimed at submit, or released to it)
        self._ready: queue.SimpleQueue[tuple[Hashable | None, Job, bool] | None] = queue.SimpleQueue()
        self._lock = threading.Lock()
        #: the keys held (a job queued or running), each with the jobs parked behind it
        self._held: dict[Hashable, deque[Job]] = {}
        #: jobs finished, by any worker: the monitor's measure of progress
        self._finished = 0
        #: a token per helper to wake; None stops one
        self._wake: queue.SimpleQueue[bool | None] = queue.SimpleQueue()
        self._dormant = size - 1
        self._waiting = threading.Event()
        self._closed = False
        self._threads = [threading.Thread(target=self._primary, name=name, daemon=True)]
        self._threads += [
            threading.Thread(target=self._helper, name=f"{name}-{i}", daemon=True) for i in range(1, size)
        ]
        self._monitor = threading.Thread(target=self._watch, name=f"{name}-monitor", daemon=True) if size > 1 else None
        self._idents: frozenset[int] = frozenset()

    def start(self) -> Pool:
        for t in self._threads:
            t.start()
        if self._monitor is not None:
            self._monitor.start()
        self._idents = frozenset(t.ident for t in self._threads if t.ident is not None)
        return self

    def on_worker_thread(self) -> bool:
        return threading.get_ident() in self._idents

    def submit(self, key: Hashable | None, job: Job) -> None:
        """Run ``job`` after every earlier job of ``key`` (None: no ordering)."""
        if key is None or self.size == 1:
            # one worker: unclaimed, the run queue's order is the order (a
            # session is held only through a deferred call; see _chain)
            self._ready.put((key, job, False))
        else:
            with self._lock:
                backlog = self._held.get(key)
                if backlog is not None:
                    backlog.append(job)
                    return
                self._held[key] = deque()
                self._ready.put((key, job, True))
        if self._monitor is not None and not self._waiting.is_set():
            self._waiting.set()

    def close(self) -> None:
        """Let the workers exit once the queued jobs have run."""
        self._closed = True
        self._ready.put(None)
        for _ in range(self.size - 1):
            self._wake.put(None)
        self._waiting.set()

    # -- the threads ------------------------------------------------------

    def _primary(self) -> None:
        while True:
            item = self._ready.get()
            if item is None:
                return
            self._chain(*item)

    def _helper(self) -> None:
        while self._wake.get() is not None:
            while True:
                try:
                    item = self._ready.get_nowait()
                except queue.Empty:
                    break
                if item is None:  # the primary's stop: leave it for the primary
                    self._ready.put(None)
                    break
                self._chain(*item)
            with self._lock:
                self._dormant += 1

    def _chain(self, key: Hashable | None, job: Job, owner: bool) -> None:
        """``job``, then the jobs parked behind its key, oldest first; a
        deferred job hands its key's release to its completion."""
        if key is not None and not owner and key in self._held:
            with self._lock:  # one worker: its session is held by a deferred call
                backlog = self._held.get(key)
                if backlog is not None:
                    backlog.append(job)
                    return
        while True:
            result = _run(job)
            self._finished += 1
            if key is None:
                return
            if isinstance(result, Deferred):
                if not owner:
                    with self._lock:
                        self._held[key] = deque()
                    owner = True
                if result.defer(lambda: self._release(key)):
                    return
            if not owner:
                return
            with self._lock:
                backlog = self._held[key]
                if not backlog:
                    del self._held[key]
                    return
                job = backlog.popleft()

    def _release(self, key: Hashable) -> None:
        """A deferred job of ``key`` finished: its next parked job goes on the
        run queue holding the key, or the key is let go."""
        with self._lock:
            backlog = self._held[key]
            if not backlog:
                del self._held[key]
                return
            job = backlog.popleft()
        self._ready.put((key, job, True))
        if self._monitor is not None and not self._waiting.is_set():
            self._waiting.set()

    def _watch(self) -> None:
        """Wake a helper whenever jobs wait through a whole stall with none finishing."""
        while True:
            self._waiting.wait()
            if self._closed:
                return
            before = self._finished
            time.sleep(self._stall)
            if self._ready.empty():
                self._waiting.clear()
                if not self._ready.empty():  # a submit between the look and the clear
                    self._waiting.set()
                continue
            if self._finished != before:
                continue
            with self._lock:
                wake = self._dormant > 0
                if wake:
                    self._dormant -= 1
            if wake:
                self._wake.put(True)


def _run(job: Job) -> Any:
    try:
        return job()
    except BaseException:  # noqa: BLE001 — a job answers its own errors; this keeps the worker alive
        traceback.print_exc()
        return None


#: The engine's calls that aren't ordered behind their session's: a template's
#: ``call`` (a function of markup, run as the page renders), a deferred
#: group's ``load`` runs beside the session's events and its other loads
#: (the engine applies the results in order under its session lock).
UNORDERED = frozenset({"load", "call"})


def session_key(params: Any, method: str | None = None) -> str | None:
    """The call's ordering key: its ``session``, when it names one (None for
    an :data:`UNORDERED` method)."""
    if method in UNORDERED:
        return None
    if isinstance(params, dict):
        s = params.get("session")
        if isinstance(s, str) and s:
            return s
    return None


def resolve_workers(given: int | None) -> int:
    """The pool's size: ``given``, else ``$VUKA_WORKERS``, else :data:`DEFAULT_WORKERS`."""
    if given is None:
        raw = os.environ.get(WORKERS_ENV, "").strip()
        if not raw:
            return DEFAULT_WORKERS
        try:
            given = int(raw)
        except ValueError:
            raise VukaError(f"{WORKERS_ENV}={raw}: not a whole number of worker threads") from None
        where = f"{WORKERS_ENV}={raw}"
    else:
        if isinstance(given, bool) or not isinstance(given, int):
            raise VukaError(f"vuka.run(workers={given!r}): a whole number of worker threads")
        where = f"vuka.run(workers={given})"
    if given < 1:
        raise VukaError(f"{where}: at least one worker thread")
    return given
