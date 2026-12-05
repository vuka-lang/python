"""``@vuka.on_error``: the app's exceptions handed to an error tracker.

A function marked ``@vuka.on_error`` gets every exception the app's code
raised while answering the engine — a page's ``mount``, an event handler,
an endpoint, a cron — with what the call was about::

    import sentry_sdk

    @vuka.on_error
    def report(exc: BaseException, ctx: vuka.ErrorContext) -> None:
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("vuka.kind", ctx.kind)
            scope.set_tag("vuka.page", ctx.component or ctx.route)
            scope.set_user({"id": ctx.visitor_id})
            sentry_sdk.capture_exception(exc)

What it gets is the real exception, its traceback intact — raised in the
app, never by the SDK: a :class:`vuka.UserError` (the app's mistake the SDK
caught, printed as one line), a ``vuka.Invalid``, a guard's ``Redirect`` or
``Refuse`` and the SDK's own errors are not reported.

The hook runs out of the call's path: the exception is queued when the
call is answered — the visitor already got the error the call answers
with, the page's error or the endpoint's 500, as without a hook — and a
thread of the process hands it to each hook in turn. A hook never delays
or changes a response. A hook that raises is logged, with its traceback,
and the report dropped: its own exception is never reported, to it or to
another hook. When reports come faster than the hooks take them, past
:data:`QUEUE_SIZE` waiting, the newest are dropped and the drop logged.
An ``async def`` hook runs on the SDK's event loop. Each process of an app
serving from several (``[server] processes``) reports its own calls.
"""

from __future__ import annotations

import inspect
import os
import queue
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._errors import HandlerError, Invalid, VukaError, site

#: How many reports may wait for the hooks before new ones are dropped.
QUEUE_SIZE = 1000

#: The kind of call each protocol method is: what a hook reads as ``ctx.kind``.
KINDS = {"request": "endpoint", "change": "event"}


@dataclass(frozen=True)
class ErrorContext:
    """What the call that raised was about.

    ``kind`` is ``"mount"``, ``"event"`` (a bound field's change too),
    ``"endpoint"``, ``"cron"``, or the call's other kinds (``"info"``,
    ``"update"``, ``"load"``, ``"guard"``, ``"context"``…); ``method`` the
    protocol's call. ``component`` is the page's component, ``route`` the
    route or endpoint pattern when the call names one, ``url`` the URL
    the visitor was on; ``event`` the event handler's name, ``cron`` the
    cron's, ``job`` the job's. ``visitor_id`` is the visitor's id — the engine's digest of
    their session, never its cookie — and ``call_id`` the call's id on
    this process's connection to the engine (``pid``).
    """

    kind: str
    method: str
    component: str | None = None
    route: str | None = None
    url: str | None = None
    event: str | None = None
    cron: str | None = None
    job: str | None = None
    visitor_id: str | None = None
    call_id: int | None = None
    pid: int = 0


_lock = threading.Lock()
_hooks: list[tuple[Callable[..., Any], str]] = []


def on_error(fn: Callable[[BaseException, ErrorContext], Any]) -> Callable[[BaseException, ErrorContext], Any]:
    """Marks ``fn(exc, ctx)`` as a hook the app's exceptions are reported to
    (the module's docstring). Returns ``fn`` itself."""
    if not callable(fn):
        raise VukaError(f"@vuka.on_error: {fn!r} isn't a function: mark a function taking (exc, ctx)")
    where = site(fn)
    try:
        inspect.signature(fn).bind(None, None)
    except TypeError:
        raise VukaError(f"{where}: @vuka.on_error: {getattr(fn, '__qualname__', fn)} takes (exc, ctx)") from None
    except ValueError:
        pass  # a builtin without a signature: called as given
    with _lock:
        source = f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', '')}"
        # a module reloaded by the dev loop marks its hook again: replaced, not doubled
        _hooks[:] = [
            (h, w) for h, w in _hooks if f"{getattr(h, '__module__', '')}.{getattr(h, '__qualname__', '')}" != source
        ]
        _hooks.append((fn, where))
    return fn


def hooks() -> list[tuple[Callable[..., Any], str]]:
    with _lock:
        return list(_hooks)


def clear() -> None:
    """Drops every hook (tests)."""
    with _lock:
        _hooks.clear()


#: Exceptions that are a call's answer, not a failure: never reported.
_ANSWERS: tuple[type[BaseException], ...] = (HandlerError, VukaError, Invalid)


def _answers() -> tuple[type[BaseException], ...]:
    from ._guard import Redirect, Refuse

    return (*_ANSWERS, Redirect, Refuse)


def report(exc: BaseException, method: str | None, params: Any, call_id: int | None) -> None:
    """Queues ``exc``, raised answering the engine's ``method``, for the hooks.
    Returns at once; a no-op without hooks."""
    if method is None or not _hooks or isinstance(exc, _answers()):
        return
    try:
        ctx = context(method, params, call_id)
    except Exception:  # noqa: BLE001 — a report never fails the call
        return
    _reporter().put(exc, ctx)


def context(method: str, params: Any, call_id: int | None) -> ErrorContext:
    p = params if isinstance(params, dict) else {}
    visitor = p.get("visitor")

    def text(v: Any) -> str | None:
        return v if isinstance(v, str) and v else None

    route = text(p.get("endpoint")) or text(p.get("route"))
    return ErrorContext(
        kind=KINDS.get(method, method),
        method=method,
        component=text(p.get("component")),
        route=route,
        url=text(p.get("url")),
        event=text(p.get("event")) if method == "event" else None,
        cron=text(p.get("name")) if method == "cron" else None,
        job=text(p.get("name")) if method == "job" else None,
        visitor_id=text(visitor.get("id")) if isinstance(visitor, dict) else None,
        call_id=call_id,
        pid=os.getpid(),
    )


class _Reporter:
    """A process's queue of reports and the thread handing them to the hooks."""

    def __init__(self) -> None:
        self.pid = os.getpid()
        self.q: queue.Queue[tuple[BaseException, ErrorContext]] = queue.Queue(QUEUE_SIZE)
        self.dropped = 0
        self.thread = threading.Thread(target=self._run, name="vuka-on-error", daemon=True)
        self.thread.start()

    def put(self, exc: BaseException, ctx: ErrorContext) -> None:
        try:
            self.q.put_nowait((exc, ctx))
        except queue.Full:
            self.dropped += 1
            if self.dropped == 1 or self.dropped % QUEUE_SIZE == 0:
                _log(f"vuka: on_error: {self.dropped} report(s) dropped, the hooks are behind")

    def _run(self) -> None:
        while True:
            exc, ctx = self.q.get()
            for fn, where in hooks():
                _call(fn, where, exc, ctx)
            self.q.task_done()

    def join(self) -> None:
        self.q.join()


def _call(fn: Callable[..., Any], where: str, exc: BaseException, ctx: ErrorContext) -> None:
    """One hook, its failure logged and dropped — never reported."""
    try:
        out = fn(exc, ctx)
        if inspect.isawaitable(out):
            from . import _aio

            def done(f: Any) -> None:
                if not f.cancelled() and f.exception() is not None:
                    _failed(where, f.exception())

            _aio.submit(_await(out)).add_done_callback(done)
    except Exception as e:  # noqa: BLE001
        _failed(where, e)


async def _await(aw: Any) -> Any:
    return await aw


def _failed(where: str, e: BaseException | None) -> None:
    if e is None:
        return
    _log(
        f"vuka: the on_error hook at {where} raised; its report is dropped:\n"
        + "".join(traceback.format_exception(e)).rstrip()
    )


def _log(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


_rlock = threading.Lock()
_current: _Reporter | None = None


def _reporter() -> _Reporter:
    """This process's reporter: a forked process (``[server] processes``)
    starts its own, the parent's thread not having survived the fork."""
    global _current
    r = _current
    if r is not None and r.pid == os.getpid():
        return r
    with _rlock:
        if _current is None or _current.pid != os.getpid():
            _current = _Reporter()
        return _current


def flush() -> None:
    """Returns once the reports queued so far were handed to the hooks (tests)."""
    r = _current
    if r is not None and r.pid == os.getpid():
        r.join()
