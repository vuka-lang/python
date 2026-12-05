"""Host protocol v0: frames and a connection.

A frame is a 4-byte big-endian length and one JSON object, at most 64 MiB.
A request is ``{"id", "method", "params"}``; a reply is ``{"id", "r"}`` or
``{"id", "err": {"code", "message"}}``. Each side numbers its own requests,
so a frame carrying ``method`` is the peer's request and one without is a
reply to one of ours.

Threads: a reader thread reads frames, completes our pending calls with
their replies, and hands the engine's requests to a worker pool
(``_pool``): ``workers`` threads, two calls of one session never running
at once or out of arrival order, calls of different sessions side by
side. A ``load`` (a deferred group) is ordered behind nothing: it runs
beside its session's other calls. With one worker every request runs in
arrival order, one at a time.
A handler returning a future (an ``async def`` handler, running on the
event loop: ``_aio``) is answered when the future completes, from the
thread completing it; its session stays held until then (``_pool.Deferred``),
while the worker goes back to the pool.
Writes are serialized by a lock; a reply may go out while a call of ours
waits.
"""

from __future__ import annotations

import concurrent.futures
import json
import socket
import struct
import sys
import threading
import traceback
from collections.abc import Callable
from typing import Any

from . import _onerror
from ._errors import HandlerError, ProtocolError, RemoteError, UserError, VukaError, locate, refusal
from ._pool import Deferred, Pool, session_key

MAX_FRAME = 64 << 20

_HEADER = struct.Struct(">I")


def encode_frame(obj: dict[str, Any]) -> bytes:
    body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(body) > MAX_FRAME:
        raise ProtocolError(f"a frame of {len(body)} bytes is over the {MAX_FRAME}-byte limit")
    return _HEADER.pack(len(body)) + body


def decode_frame(body: bytes) -> dict[str, Any]:
    """One frame's JSON, its shape checked (as the engine checks it)."""
    try:
        obj = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ProtocolError(f"a frame that isn't JSON: {e}") from e
    if not isinstance(obj, dict):
        raise ProtocolError("a frame that isn't a JSON object")
    fid = obj.get("id")
    if not isinstance(fid, int) or isinstance(fid, bool) or fid < 0:
        raise ProtocolError(f"a frame without a valid id: {fid!r}")
    if "method" in obj:
        if not isinstance(obj["method"], str) or not obj["method"]:
            raise ProtocolError("a request whose method isn't a string")
        if "r" in obj or "err" in obj:
            raise ProtocolError("a request carrying a reply's r or err")
    else:
        if ("r" in obj) == ("err" in obj):
            raise ProtocolError("a reply must carry exactly one of r and err")
        if "err" in obj:
            err = obj["err"]
            if not isinstance(err, dict) or not isinstance(err.get("code"), str):
                raise ProtocolError("an err that isn't {code, message}")
    return obj


def _read_exact(rfile: Any, n: int) -> bytes | None:
    buf = rfile.read(n)
    if not buf:
        return None
    while len(buf) < n:
        more = rfile.read(n - len(buf))
        if not more:
            raise ProtocolError("the socket closed in the middle of a frame")
        buf += more
    return buf


def read_frame(rfile: Any) -> dict[str, Any] | None:
    """The next frame, or None at a clean end of the stream."""
    head = _read_exact(rfile, 4)
    if head is None:
        return None
    (n,) = _HEADER.unpack(head)
    if n > MAX_FRAME:
        raise ProtocolError(f"a frame of {n} bytes is over the {MAX_FRAME}-byte limit")
    body = _read_exact(rfile, n) if n else b""
    if body is None:
        raise ProtocolError("the socket closed in the middle of a frame")
    return decode_frame(body)


class ConnectionClosed(Exception):
    """The connection closed before the reply arrived."""


class _Pending:
    __slots__ = ("done", "result", "error", "callback")

    def __init__(self, callback: Callable[[Any, BaseException | None], None] | None = None):
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None
        self.callback = callback

    def finish(self, result: Any, error: BaseException | None) -> None:
        self.result, self.error = result, error
        self.done.set()
        if self.callback is not None:
            try:
                self.callback(result, error)
            except Exception:  # noqa: BLE001
                traceback.print_exc()


def _print_user_error(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


#: handle(method, params) -> result; runs on a worker thread.
Handler = Callable[[str, Any], Any]


class AfterReply(dict):  # type: ignore[type-arg]
    """A result with work that starts once it is written: ``then(sent)``
    runs right after the reply frame went out (``sent`` True), or when it
    couldn't be (False). A streamed response's begin is one: its first
    ``body_chunk`` must follow the reply on the wire."""

    then: Callable[[bool], None] | None = None


class Connection:
    """One end of the host protocol over a connected socket."""

    def __init__(
        self,
        sock: socket.socket,
        handler: Handler | None,
        *,
        immediate: dict[str, Callable[[Any], Any]] | None = None,
        error_message: Callable[[BaseException], str] | None = None,
        user_error: Callable[[str], None] | None = None,
        workers: int = 1,
    ):
        self._sock = sock
        self._rfile = sock.makefile("rb")
        self._handler = handler
        # ping is the engine's readiness check (its health endpoint): answered
        # on the reader thread, so a process whose workers are all busy is
        # still a process answering
        self._immediate = {"ping": lambda _p: {}, **(immediate or {})}
        self._error_message = error_message or (lambda e: f"{type(e).__name__}: {e}")
        self._user_error = user_error or _print_user_error
        self._wlock = threading.Lock()
        self._plock = threading.Lock()
        self._next_id = 0
        self._pending: dict[int, _Pending] = {}
        self._pool = Pool(workers)
        self.closed = threading.Event()
        self.close_reason: BaseException | None = None
        #: the caps the engine's ready reply listed (an engine's end); None before it answered
        self.engine_caps: list[str] | None = None
        self._reader = threading.Thread(target=self._read_loop, name="vuka-reader", daemon=True)

    def start(self) -> Connection:
        self._pool.start()
        self._reader.start()
        return self

    def on_worker_thread(self) -> bool:
        """Whether the caller is one of this connection's workers: running an engine request."""
        return self._pool.on_worker_thread()

    def set_workers(self, n: int) -> None:
        """Run the engine's calls on ``n`` threads from now on. Only before any
        call arrived — from the callback of ``ready``'s reply, which runs on
        the reader thread before it reads the engine's first call."""
        if n == self._pool.size:
            return
        old, self._pool = self._pool, Pool(n).start()
        old.close()

    # -- our requests -----------------------------------------------------

    def send_request(
        self, method: str, params: Any, callback: Callable[[Any, BaseException | None], None] | None = None
    ) -> _Pending:
        p = _Pending(callback)
        with self._plock:
            if self.closed.is_set():
                p.finish(None, ConnectionClosed(f"{method}: the engine's connection is closed"))
                return p
            self._next_id += 1
            fid = self._next_id
            self._pending[fid] = p
        try:
            self._write({"id": fid, "method": method, "params": params})
        except BaseException as e:
            with self._plock:
                self._pending.pop(fid, None)
            p.finish(None, e)
        return p

    def call(self, method: str, params: Any = None, timeout: float | None = None) -> Any:
        """Send a request and wait for its reply; an err reply raises RemoteError."""
        p = self.send_request(method, {} if params is None else params)
        if not p.done.wait(timeout):
            raise TimeoutError(f"{method}: no reply from the engine in {timeout}s")
        if p.error is not None:
            raise p.error
        return p.result

    # -- the socket --------------------------------------------------------

    def _write(self, obj: dict[str, Any]) -> None:
        data = encode_frame(obj)
        with self._wlock:
            self._sock.sendall(data)

    def _read_loop(self) -> None:
        reason: BaseException | None = None
        try:
            while True:
                frame = read_frame(self._rfile)
                if frame is None:
                    break
                if "method" in frame:
                    self._request(frame)
                else:
                    self._reply(frame)
        except (ProtocolError, OSError, ValueError) as e:
            reason = e
        finally:
            self._shutdown(reason)

    def _request(self, frame: dict[str, Any]) -> None:
        method, fid, params = frame["method"], frame["id"], frame.get("params")
        fast = self._immediate.get(method)
        if fast is not None:
            self._answer(fid, lambda: fast(params))
            return
        self._pool.submit(session_key(params, method), lambda: self._work(fid, method, params))

    def _reply(self, frame: dict[str, Any]) -> None:
        with self._plock:
            p = self._pending.pop(frame["id"], None)
        if p is None:
            return  # a reply to a request we stopped waiting for
        if "err" in frame:
            err = frame["err"]
            p.finish(None, RemoteError(err.get("code", ""), str(err.get("message", ""))))
        else:
            p.finish(frame.get("r"), None)

    def _work(self, fid: int, method: str, params: Any) -> Deferred | None:
        handler = self._handler
        if handler is None:
            self._send_reply(fid, None, HandlerError("unknown_method", f"no method {method}"))
            return None
        return self._answer(fid, lambda: handler(method, params), method, params)

    def _answer(
        self, fid: int, run: Callable[[], Any], method: str | None = None, params: Any = None
    ) -> Deferred | None:
        """Reply with ``run()``'s result; a future result is replied to when it
        completes, the returned Deferred finishing after the reply. An
        exception of the app's is reported to ``@vuka.on_error`` hooks
        (``_onerror``) once its reply is sent."""
        try:
            result = run()
        except HandlerError as e:
            self._send_reply(fid, None, e)
            return None
        except VukaError as e:
            # the app's mistake, which the SDK caught (a UserError), or a
            # guided refusal of the SDK's own API (a vuka.State signal read
            # in a handler, naming vuka.spawn): one line naming the app's
            # file and line, no traceback of the SDK's frames
            u = refusal(e)
            self._user_error(f"vuka: {locate(u)}")
            self._send_reply(fid, None, HandlerError("internal", self._error_message(u)))
            return None
        except Exception as e:  # noqa: BLE001 — a handler's exception is an internal err frame
            traceback.print_exc(file=sys.stderr)
            self._send_reply(fid, None, HandlerError("internal", self._error_message(e)))
            _onerror.report(e, method, params, fid)
            return None
        if isinstance(result, concurrent.futures.Future):
            return self._later(fid, result, method, params)
        self._send_reply(fid, {} if result is None else result, None)
        return None

    def _later(
        self, fid: int, fut: concurrent.futures.Future[Any], method: str | None = None, params: Any = None
    ) -> Deferred:
        deferred = Deferred()

        def done(f: concurrent.futures.Future[Any]) -> None:
            try:
                self._answer(fid, f.result, method, params)
            finally:
                deferred.finish()

        fut.add_done_callback(done)
        return deferred

    def _send_reply(self, fid: int, result: Any, err: HandlerError | None) -> None:
        frame: dict[str, Any] = {"id": fid}
        if err is not None:
            frame["err"] = {"code": err.code, "message": err.message}
        else:
            frame["r"] = result
        then = result.then if err is None and isinstance(result, AfterReply) else None
        sent = False
        try:
            self._write(frame)
            sent = True
        except (ProtocolError, ValueError, TypeError) as e:
            # a result that won't encode: answer with an error instead
            traceback.print_exc(file=sys.stderr)
            try:
                self._write({"id": fid, "err": {"code": "internal", "message": self._error_message(e)}})
            except OSError:
                pass
        except OSError:
            pass  # the connection is gone; the reader notices
        if then is not None:
            try:
                then(sent)
            except Exception:  # noqa: BLE001
                traceback.print_exc(file=sys.stderr)

    def _shutdown(self, reason: BaseException | None) -> None:
        with self._plock:
            if self.closed.is_set():
                return
            self.close_reason = reason
            self.closed.set()
            pending, self._pending = self._pending, {}
        for p in pending.values():
            p.finish(None, ConnectionClosed("the engine's connection closed before the reply"))
        self._pool.close()
        try:
            self._sock.close()
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._shutdown(None)
