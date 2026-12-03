"""Streamed responses: a body sent as it is produced.

An endpoint (or a raw handler, ``vuka._raw``) returns :func:`stream` with
an iterable of ``bytes`` or ``str`` — a generator, an async generator —
and the engine writes the status and headers at once, then each piece as
the SDK sends it::

    @vuka.get("/exports/orders.csv")
    def export(orders: Orders):
        def rows():
            yield "id,total\\n"
            for o in orders.all():
                yield f"{o.id},{o.total}\\n"

        return vuka.stream(rows(), content_type="text/csv")

    @vuka.get("/events")
    async def events():
        async def feed():
            async for item in bus.subscribe("items"):
                yield vuka.Event(item, event="item")

        return vuka.sse(feed())

The protocol (the ``stream`` capability): the call's result begins the
stream (``{"status", "headers", "stream": true}``), and the body follows
as ``body_chunk`` requests on the connection that answered the call, each
at most 1 MiB, numbered from 0. The engine answers a chunk once it wrote
it to the client, and the SDK keeps at most :data:`WINDOW` chunks of a
stream unanswered: the source is advanced only while there is room, so a
client reading slowly suspends it, and the engine never holds more than
4 MiB of a stream.

The source runs outside the call's worker: a thread of its own for an
iterable, a task on the event loop (``vuka._aio``) for an async iterable,
so the worker pool keeps answering calls while a download or an event
stream is open. It runs in a copy of the call's context.

When the client goes away the engine sends ``stream_cancel``; a chunk
answered with an error (``gone``), or the connection closing, does the
same. A generator is then closed: a sync one gets ``GeneratorExit`` at
the ``yield`` it waits at (when the cancel comes while it computes the
next piece, as soon as it yields it); an async one gets
``CancelledError`` at the ``await`` it waits at. A source raising ends
the stream with an error: the engine cuts the response short, since its
status went out already, and logs it.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import json
import re
import sys
import threading
import traceback
from collections.abc import AsyncIterable, Iterable, Mapping
from typing import Any

from . import _aio
from ._errors import UserError, locate
from ._live import to_json
from ._protocol import AfterReply

#: The most a stream keeps unanswered: the engine's window.
WINDOW = 4

#: The most one chunk carries, in bytes (the engine's cap).
CHUNK = 1 << 20

#: Header names no response sets: the connection's own.
HOP_BY_HOP = frozenset(
    {"connection", "keep-alive", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade"}
)

_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")


def check_headers(headers: Mapping[str, Any] | None, what: str) -> dict[str, str | list[str]]:
    """``headers`` as a response carries them: names HTTP tokens, values a
    string or a list of strings, none with a control character."""
    out: dict[str, str | list[str]] = {}
    for name, value in (headers or {}).items():
        if not isinstance(name, str) or not _TOKEN.match(name):
            raise TypeError(f"{what}: {name!r} isn't a header name")
        values = [value] if isinstance(value, str) else value
        if not isinstance(values, (list, tuple)) or not all(isinstance(v, str) for v in values):
            raise TypeError(f"{what}: header {name}: {value!r} isn't a string or a list of strings")
        for v in values:
            if _CONTROL.search(v):
                raise TypeError(f"{what}: header {name}: {v!r} holds a control character")
        out[name] = value if isinstance(value, str) else list(values)
    return out


def merge_headers(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    """``base`` with ``over``'s headers in place of those of the same name, case ignored."""
    names = {k.lower() for k in over}
    return {**{k: v for k, v in base.items() if k.lower() not in names}, **over}


class Event:
    """One server-sent event, for :func:`sse`.

    ``data`` is a string, sent as it is (a line each of its lines), or a
    JSON value, sent as its JSON; ``event`` the event's type (what an
    ``EventSource`` listens for; "message" when absent); ``id`` the id the
    browser sends back as ``Last-Event-ID`` when it reconnects; ``retry``
    the milliseconds the browser waits before reconnecting.
    """

    __slots__ = ("data", "event", "id", "retry")

    def __init__(self, data: Any = None, event: str | None = None, id: str | None = None, retry: int | None = None):
        for name, v in (("event", event), ("id", id)):
            if v is not None and (not isinstance(v, str) or any(c in v for c in "\r\n\0")):
                raise TypeError(f"vuka.Event: {name} {v!r}: a string on one line")
        if retry is not None and (not isinstance(retry, int) or isinstance(retry, bool) or retry < 0):
            raise TypeError(f"vuka.Event: retry {retry!r}: milliseconds, an int")
        self.data = data
        self.event = event
        self.id = id
        self.retry = retry

    def __repr__(self) -> str:
        return f"<vuka.Event {self.event or 'message'} {self.data!r}>"

    def encode(self) -> bytes:
        """The event as the stream carries it, its blank line included."""
        lines = []
        if self.event is not None:
            lines.append(f"event: {self.event}")
        if self.id is not None:
            lines.append(f"id: {self.id}")
        if self.retry is not None:
            lines.append(f"retry: {self.retry}")
        if self.data is not None:
            text = self.data if isinstance(self.data, str) else _json(self.data)
            lines += [f"data: {line}" for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        return ("\n".join(lines) + "\n\n").encode()


def _json(v: Any) -> str:
    return json.dumps(to_json(v, "an event's data"), separators=(",", ":"), ensure_ascii=False)


class StreamedResponse:
    """What :func:`stream` and :func:`sse` return: a response whose body is
    sent as its source produces it."""

    def __init__(
        self,
        source: Any,
        content_type: str,
        headers: Mapping[str, Any] | None,
        status: int,
        heartbeat: float | None = None,
        events: bool = False,
    ):
        what = "vuka.sse" if events else "vuka.stream"
        if not isinstance(source, (Iterable, AsyncIterable)) or isinstance(source, (bytes, str, dict)):
            raise TypeError(
                f"{what}: the source is an iterable or an async iterable (a generator), not {type(source).__name__}"
            )
        if not isinstance(status, int) or isinstance(status, bool) or not 200 <= status <= 599:
            raise TypeError(f"{what}: status {status!r}, not 200–599")
        if status in (204, 304):
            raise TypeError(f"{what}: status {status} has no body")
        if not isinstance(content_type, str) or not content_type or _CONTROL.search(content_type):
            raise TypeError(f"{what}: content_type {content_type!r}")
        self.source = source
        self.status = status
        self.headers = check_headers(headers, what)
        if not any(k.lower() == "content-type" for k in self.headers):
            self.headers = {"Content-Type": content_type, **self.headers}
        self.heartbeat = heartbeat
        self.events = events

    def __repr__(self) -> str:
        return f"<vuka.stream {self.status} {'events' if self.events else 'bytes'}>"

    @property
    def is_async(self) -> bool:
        return isinstance(self.source, AsyncIterable)

    def pieces(self, item: Any) -> list[bytes]:
        """One yield as the chunks it is sent in: at most :data:`CHUNK` bytes each, none empty."""
        if self.events:
            data = (item if isinstance(item, Event) else Event(item)).encode()
        elif isinstance(item, (bytes, bytearray, memoryview)):
            data = bytes(item)
        elif isinstance(item, str):
            data = item.encode()
        else:
            raise UserError(f"vuka.stream: the source yielded {type(item).__name__} {item!r:.60}; yield bytes or str")
        return [data[i : i + CHUNK] for i in range(0, len(data), CHUNK)]


def stream(
    source: Iterable[bytes | str] | AsyncIterable[bytes | str],
    *,
    content_type: str = "application/octet-stream",
    headers: Mapping[str, str | list[str]] | None = None,
    status: int = 200,
) -> StreamedResponse:
    """A response whose body is ``source``'s pieces, sent as they are produced.

    ``source`` is an iterable or an async iterable of ``bytes`` or ``str``
    (sent as UTF-8): a generator, an async generator, a file's chunks. It
    is advanced only while the engine has room for more (4 chunks), and a
    piece over 1 MiB goes in several. When the client goes away it is
    closed: a generator gets ``GeneratorExit`` at its ``yield``, an async
    one ``CancelledError`` at its ``await``. Return it from an endpoint or
    a raw handler. An endpoint's ``headers`` are an endpoint's, plus
    Content-Length (a download's progress; the body must match it).
    """
    return StreamedResponse(source, content_type, headers, status)


def sse(
    source: Iterable[Any] | AsyncIterable[Any],
    *,
    heartbeat: float | None = 15.0,
    headers: Mapping[str, str | list[str]] | None = None,
) -> StreamedResponse:
    """A stream of server-sent events (``text/event-stream``), what a
    browser's ``EventSource`` reads.

    Each item ``source`` yields is one event: a :class:`Event`, a ``str``
    (its data) or a JSON value (its data, as JSON). Each goes in a chunk of
    its own, so the engine's ``heartbeat`` — a comment line it writes
    whenever that many seconds pass without an event, keeping proxies from
    closing a quiet stream — falls between events; ``None`` for none.
    """
    if heartbeat is not None and (
        not isinstance(heartbeat, (int, float)) or isinstance(heartbeat, bool) or not 1 <= heartbeat <= 3600
    ):
        raise TypeError(f"vuka.sse: heartbeat {heartbeat!r}: seconds, 1–3600, or None")
    return StreamedResponse(source, "text/event-stream", headers, 200, heartbeat, events=True)


# -- the pump --------------------------------------------------------------


def _streams(conn: Any) -> dict[str, _Pump]:
    """The streams open on ``conn``, by ``req``."""
    s = conn.__dict__.get("_vuka_streams")
    if s is None:
        s = conn.__dict__.setdefault("_vuka_streams", {})
    return s  # type: ignore[no-any-return]


def cancel(conn: Any, params: Any) -> dict[str, Any]:
    """The engine's ``stream_cancel``: the stream's source is stopped. Answered
    at once, on the reader thread."""
    req = params.get("req") if isinstance(params, dict) else None
    if conn is not None and isinstance(req, str):
        pump = _streams(conn).get(req)
        if pump is not None:
            pump.cancel()
    return {}


def begin(conn: Any, req: Any, body: StreamedResponse, head: dict[str, Any]) -> AfterReply:
    """The call's result beginning ``body``'s stream: ``head`` (status and
    headers) with ``stream: true``; its source starts once the result is
    written, so the first chunk follows it on the wire."""
    if conn is None or not isinstance(req, str) or not req:
        raise UserError("vuka.stream: the engine sent no req for this call, so it can't take a streamed body")
    out = AfterReply(head)
    out["stream"] = True
    if body.heartbeat is not None:
        hb = body.heartbeat
        out["heartbeat"] = int(hb) if float(hb).is_integer() else hb  # 15, not 15.0: whole seconds stay an int
    pump = _Pump(conn, req, body, contextvars.copy_context())
    streams = _streams(conn)
    old = streams.get(req)
    if old is not None:
        old.cancel()
    # registered before the begin goes out: a cancel may follow it at once
    streams[req] = pump
    out.then = pump.start
    return out


class _Pump:
    """One stream's producer: the source advanced while the window has room,
    each piece sent as a ``body_chunk``."""

    def __init__(self, conn: Any, req: str, body: StreamedResponse, ctx: contextvars.Context):
        self.conn = conn
        self.req = req
        self.body = body
        self.ctx = ctx
        self.cond = threading.Condition()
        self.unanswered = 0
        self.seq = 0
        self.cancelled = False
        self.loop: asyncio.AbstractEventLoop | None = None
        self.task: asyncio.Task[None] | None = None
        self.wake: asyncio.Event | None = None

    # -- either side

    def start(self, sent: bool) -> None:
        if not sent:
            self.cancel()
        if self.body.is_async:
            self.loop = _aio.loop()
            self.loop.call_soon_threadsafe(self._start_task)
        else:
            threading.Thread(
                target=self.ctx.run, args=(self._run,), name=f"vuka-stream {self.req}", daemon=True
            ).start()

    def cancel(self) -> None:
        with self.cond:
            self.cancelled = True
            self.cond.notify_all()
        loop = self.loop
        if loop is not None:
            loop.call_soon_threadsafe(self._cancel_task)

    def _credit(self, _result: Any, error: BaseException | None) -> None:
        if error is not None:
            self.cancel()  # gone, refused, or the connection closed: stop producing
            return
        with self.cond:
            self.unanswered -= 1
            self.cond.notify_all()
        loop = self.loop
        if loop is not None:
            loop.call_soon_threadsafe(self._set_wake)

    def _send(self, data: bytes = b"", end: bool = False, error: dict[str, str] | None = None) -> bool:
        params: dict[str, Any] = {"req": self.req}
        with self.cond:
            if self.cancelled:
                return False
            params["seq"] = self.seq
            self.seq += 1
            self.unanswered += 1
        if data:
            params["data"] = base64.b64encode(data).decode("ascii")
        if end:
            params["end"] = True
        if error is not None:
            params["error"] = error
        self.conn.send_request("body_chunk", params, callback=self._credit)
        return True

    def _done(self) -> None:
        streams = _streams(self.conn)
        if streams.get(self.req) is self:
            del streams[self.req]

    @staticmethod
    def _error(e: BaseException) -> dict[str, str]:
        if isinstance(e, UserError):
            print(f"vuka: {locate(e)}", file=sys.stderr, flush=True)
        else:
            traceback.print_exception(e, file=sys.stderr)
        return {"code": "internal", "message": f"{type(e).__name__}: {e}"}

    # -- a sync source: a thread

    def _room(self) -> bool:
        with self.cond:
            while not self.cancelled and self.unanswered >= WINDOW:
                self.cond.wait()
            return not self.cancelled

    def _run(self) -> None:
        it: Any = None
        closed = False
        try:
            it = iter(self.body.source)
            while self._room():
                try:
                    item = next(it)
                except StopIteration:
                    closed = True
                    if self._room():
                        self._send(end=True)
                    return
                except Exception as e:  # noqa: BLE001 — the source failing ends the stream with an error
                    closed = True
                    if self._room():
                        self._send(end=True, error=self._error(e))
                    return
                if not self._emit(item):
                    return
        finally:
            self._done()
            if not closed and it is not None:
                close = getattr(it, "close", None)
                if close is not None:
                    try:
                        close()  # GeneratorExit at its yield
                    except Exception:  # noqa: BLE001
                        traceback.print_exc(file=sys.stderr)

    def _emit(self, item: Any) -> bool:
        try:
            pieces = self.body.pieces(item)
        except Exception as e:  # noqa: BLE001 — a yield the stream can't carry
            if self._room():
                self._send(end=True, error=self._error(e))
            return False
        for i, piece in enumerate(pieces):
            if (i and not self._room()) or not self._send(piece):
                return False
        return True

    # -- an async source: a task on the event loop

    def _start_task(self) -> None:
        self.wake = asyncio.Event()
        self.task = asyncio.get_running_loop().create_task(self._arun(), context=self.ctx)
        # a task cancelled before its first step never runs its finally
        self.task.add_done_callback(lambda _t: self._done())

    def _set_wake(self) -> None:
        if self.wake is not None:
            self.wake.set()

    def _cancel_task(self) -> None:
        self._set_wake()
        if self.task is not None and not self.task.done():
            self.task.cancel()

    async def _aroom(self) -> bool:
        assert self.wake is not None
        while True:
            with self.cond:
                if self.cancelled:
                    return False
                if self.unanswered < WINDOW:
                    return True
                self.wake.clear()
            await self.wake.wait()

    async def _asend(self, data: bytes = b"", end: bool = False, error: dict[str, str] | None = None) -> bool:
        # the write may take a moment (a 1 MiB chunk): off the loop
        return await asyncio.to_thread(self._send, data, end, error)

    async def _arun(self) -> None:
        ait: Any = None
        closed = False
        try:
            ait = aiter(self.body.source)
            while await self._aroom():
                try:
                    item = await anext(ait)
                except StopAsyncIteration:
                    closed = True
                    if await self._aroom():
                        await self._asend(end=True)
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    closed = True
                    if await self._aroom():
                        await self._asend(end=True, error=self._error(e))
                    return
                try:
                    pieces = self.body.pieces(item)
                except Exception as e:  # noqa: BLE001
                    if await self._aroom():
                        await self._asend(end=True, error=self._error(e))
                    return
                for i, piece in enumerate(pieces):
                    if (i and not await self._aroom()) or not await self._asend(piece):
                        return
        except asyncio.CancelledError:
            pass  # the client went away: the source got CancelledError where it awaited
        finally:
            self._done()
            if not closed and ait is not None:
                aclose = getattr(ait, "aclose", None)
                if aclose is not None:
                    try:
                        await aclose()
                    except (Exception, asyncio.CancelledError):  # noqa: BLE001
                        pass
