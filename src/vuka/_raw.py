"""Raw prefixes: path prefixes whose requests the app answers whole.

``@vuka.raw("/hooks/")`` on a module function hands it every request
under ``/hooks`` that no page and no endpoint takes — any method, every
header but the cookie and the connection's own, the body read as it
arrives — as a Go handler gets its ``*http.Request``::

    @vuka.raw("/hooks/")
    def hooks(req: vuka.RawRequest):
        if req.headers.get("x-signature") != sign(req.body()):
            return vuka.RawResponse(401, "bad signature")
        queue.put(req.json())
        return vuka.RawResponse(202, "queued", {"Content-Type": "text/plain"})

    @vuka.raw("/files/")
    def files(req: vuka.RawRequest):
        if req.method == "PUT":
            with open(local(req.path), "wb") as f:
                for chunk in req.chunks():
                    f.write(chunk)
            return None
        return vuka.stream(read(req.path), content_type="application/octet-stream")

The engine routes them (the ``raw`` capability of the host protocol):
its own routes win, and what it does before routing — CORS, a token-only
prefix, the cross-origin check, the security headers — applies first. It
makes one ``request_raw`` call per request; the body isn't in it: the
handler reads it with ``read_body`` calls, at most 1 MiB each
(:meth:`RawRequest.chunks`), while the call runs or the stream it
returned is open. A raw handler writes no session and flashes nothing;
it reads the visitor (``req.visitor``) as a guard does.

The return value is the response: a :class:`RawResponse` (any status,
any header but the connection's own, a list for a header sent several
times), a :class:`vuka.Response`, ``None`` (204), ``bytes``, ``str``, a
JSON value (each capped at 1 MiB, as an endpoint's), or :func:`vuka.stream`
for a body of any size. A raw handler may be an ``async def``.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import inspect
import json
import sys
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from . import _aio, _stream
from ._endpoints import Response, body_of
from ._errors import HandlerError, RemoteError, UserError, VukaError, site
from ._visitor import Visitor, visitor_of

#: The most one read_body call returns: the engine's cap.
CHUNK = 1 << 20

#: How long one read_body call may wait for the client's bytes, in seconds.
READ_TIMEOUT = 120.0


class BodyError(HandlerError):
    """Reading a raw request's body failed: ``code`` is the engine's —
    ``too_large`` (past the app's ``server.max_body``; uncaught, the
    request is answered 413), ``gone`` (the request is over) — or
    ``no_engine``."""


class RawResponse:
    """A raw handler's response.

    ``status`` is 200–599; ``body`` as an endpoint's — ``None``, ``bytes``,
    ``str``, a JSON value, at most 1 MiB — or a :func:`vuka.stream`;
    ``headers`` any but the connection's own (Connection, Transfer-Encoding…)
    and, without a stream, Content-Length; a value is a string, or a list
    of strings for a header sent several times (Set-Cookie).
    """

    def __init__(self, status: int = 200, body: Any = None, headers: Mapping[str, str | list[str]] | None = None):
        if not isinstance(status, int) or isinstance(status, bool) or not 200 <= status <= 599:
            raise TypeError(f"vuka.RawResponse: status {status!r}, not 200–599")
        self.headers = _stream.check_headers(headers, "vuka.RawResponse")
        for name in self.headers:
            low = name.lower()
            if low in _stream.HOP_BY_HOP:
                raise TypeError(f"vuka.RawResponse: header {name!r} is the connection's, not a response's")
            if low == "content-length" and not isinstance(body, _stream.StreamedResponse):
                raise TypeError("vuka.RawResponse: Content-Length is the engine's, unless the body is a stream")
        self.status = status
        self.body = body

    def __repr__(self) -> str:
        return f"<vuka.RawResponse {self.status}>"


class RawRequest:
    """A request under a raw prefix, as it came.

    ``method`` is the request's (any: GET, PROPFIND…); ``url`` the path and
    query as sent; ``path`` the decoded path; ``query`` the query's values
    by name; ``headers`` every request header by lower-case name — several
    values joined by ``", "``, Authorization included — but Cookie and the
    connection's own; ``remote`` the client's address (the app's trusted
    proxies honored); ``prefix`` the raw prefix that took it; ``length``
    the body's Content-Length, -1 when it is sent chunked, None when there
    is no body; ``visitor`` the browser sending it (read-only).

    The body is read once, as it arrives: :meth:`chunks` (or
    :meth:`achunks`) hands it over a piece at a time and keeps nothing;
    :meth:`body`, :meth:`text` and :meth:`json` read it whole and keep it.
    """

    def __init__(self, params: Mapping[str, Any], conn: Any = None):
        def obj(name: str) -> dict[str, Any]:
            v = params.get(name)
            if v is None:
                return {}
            if not isinstance(v, dict):
                raise HandlerError("bad_params", f"request_raw: {name} must be an object")
            return v

        method = params.get("method")
        if not isinstance(method, str) or not method:
            raise HandlerError("bad_params", "request_raw: method must be a string")
        self.method: str = method
        self.url: str = str(params.get("url") or "")
        self.path: str = str(params.get("path") or "")
        self.prefix: str = str(params.get("prefix") or "")
        self.query: dict[str, list[str]] = obj("query")
        self.headers: dict[str, str] = obj("headers")
        self.remote: str = str(params.get("remote") or "")
        body = params.get("body")
        n = body.get("length") if isinstance(body, dict) else None
        self.length: int | None = n if isinstance(n, int) and not isinstance(n, bool) else None
        self.visitor: Visitor = visitor_of(params, "request_raw")
        self._req = params.get("req")
        self._conn = conn
        self._eof = self.length is None or self.length == 0
        self._kept: bytes | None = None

    def __repr__(self) -> str:
        return f"<vuka.RawRequest {self.method} {self.url}>"

    def _params(self, size: int) -> dict[str, Any]:
        if self._conn is None or not isinstance(self._req, str):
            raise BodyError("no_engine", "no engine connection to read the body over")
        return {"req": self._req, "max": max(1, min(size, CHUNK))}

    def _took(self, res: Any) -> bytes:
        data = base64.b64decode(res.get("data") or "") if isinstance(res, dict) else b""
        self._eof = bool(res.get("eof")) if isinstance(res, dict) else True
        if not data and not self._eof:
            self._eof = True  # a read is at least one byte unless at the end
        return data

    def _read(self, size: int) -> bytes:
        try:
            res = self._conn_call(self._params(size))
        except RemoteError as e:
            raise BodyError(e.code, e.message) from None
        return self._took(res)

    def _conn_call(self, params: dict[str, Any]) -> Any:
        return self._conn.call("read_body", params, timeout=READ_TIMEOUT)

    def chunks(self, size: int = CHUNK) -> Iterator[bytes]:
        """The body as it arrives, at most ``size`` bytes at a time (1 MiB)."""
        if self._kept is not None:
            if self._kept:
                yield self._kept
            return
        while not self._eof:
            data = self._read(size)
            if data:
                yield data

    async def achunks(self, size: int = CHUNK) -> AsyncIterator[bytes]:
        """:meth:`chunks` for an ``async def``: each read awaited, no thread held."""
        if self._kept is not None:
            if self._kept:
                yield self._kept
            return
        while not self._eof:
            params = self._params(size)
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[Any] = loop.create_future()

            def done(
                result: Any,
                error: BaseException | None,
                fut: asyncio.Future[Any] = fut,
                loop: asyncio.AbstractEventLoop = loop,
            ) -> None:
                def settle() -> None:
                    if fut.done():
                        return
                    if error is not None:
                        fut.set_exception(error)
                    else:
                        fut.set_result(result)

                loop.call_soon_threadsafe(settle)

            self._conn.send_request("read_body", params, callback=done)
            try:
                res = await asyncio.wait_for(fut, READ_TIMEOUT)
            except RemoteError as e:
                raise BodyError(e.code, e.message) from None
            data = self._took(res)
            if data:
                yield data

    def body(self) -> bytes:
        """The whole body (b"" for none)."""
        if self._kept is None:
            self._kept = b"".join(self.chunks())
        return self._kept

    async def abody(self) -> bytes:
        """:meth:`body` for an ``async def``."""
        if self._kept is None:
            self._kept = b"".join([c async for c in self.achunks()])
        return self._kept

    def text(self, encoding: str | None = None) -> str:
        """The body as text: in ``encoding``, else the Content-Type's charset, else UTF-8."""
        return self.body().decode(encoding or self._charset())

    def json(self) -> Any:
        """The body's JSON value."""
        return json.loads(self.body())

    def _charset(self) -> str:
        for part in self.headers.get("content-type", "").split(";")[1:]:
            k, _, v = part.strip().partition("=")
            if k.lower() == "charset" and v:
                return v.strip('"')
        return "utf-8"


@dataclass
class RawSpec:
    prefix: str
    fn: Callable[..., Any]
    where: str
    takes_request: bool
    limit: dict[str, Any] | None = None

    def manifest(self) -> dict[str, Any]:
        m: dict[str, Any] = {"prefix": self.prefix}
        if self.limit is not None:
            m["limit"] = self.limit
        return m


#: The raw prefixes by prefix (a trailing slash ignored).
_registry: dict[str, RawSpec] = {}


def _base(prefix: str) -> str:
    return prefix.rstrip("/") or "/"


def raw(prefix: str, *, limit: Any = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """``@vuka.raw("/hooks/")``: the function answers every request under
    ``prefix`` (``/hooks`` and every path under it; ``"/"`` everything) that
    no page and no endpoint takes. It takes a :class:`RawRequest` (or
    nothing) and returns the response. The longest prefix covering a path
    takes it. ``limit`` (a :class:`vuka.Limit`) rate-limits the prefix;
    without one it answers to a covering API prefix's limit, else the app's."""
    frame = sys._getframe(1)
    where = f"{frame.f_code.co_filename}:{frame.f_lineno}"
    from ._limit import check as check_limit

    lim = check_limit(limit, f"{where}: vuka.raw({prefix!r})")
    if (
        not isinstance(prefix, str)
        or not prefix.startswith("/")
        or prefix.startswith("//")
        or any(c in prefix for c in "?#{}")
    ):
        raise VukaError(f'{where}: vuka.raw({prefix!r}): a path prefix of the app ("/hooks/")')
    if _base(prefix) == "/_vuka" or prefix.startswith("/_vuka/"):
        raise VukaError(f"{where}: vuka.raw({prefix!r}): /_vuka/ is the engine's")

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        label = f"{where}: vuka.raw({prefix!r})"
        if not callable(fn) or isinstance(fn, type):
            raise VukaError(f"{label}: decorate a function, not {fn!r}")
        if inspect.isasyncgenfunction(fn) or inspect.isgeneratorfunction(fn):
            raise VukaError(
                f"{label}: {fn.__qualname__} is a generator; return vuka.stream(…) of it from a def or an async def"
            )
        params = list(inspect.signature(fn).parameters.values())
        required = [p for p in params if p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]
        if len(required) > 1 or (params and params[0].kind is params[0].KEYWORD_ONLY and required):
            raise VukaError(f"{label}: {fn.__qualname__} takes the request (a vuka.RawRequest) or nothing")
        spec = RawSpec(prefix, fn, where, bool(params) and params[0].kind is not params[0].KEYWORD_ONLY, lim)
        old = _registry.get(_base(prefix))
        if old is not None and (old.fn.__module__, old.fn.__qualname__) != (fn.__module__, fn.__qualname__):
            raise VukaError(f"{label}: the prefix is taken by {old.fn.__qualname__} ({old.where})")
        _registry[_base(prefix)] = spec
        return fn

    return decorate


def manifest() -> list[dict[str, Any]]:
    """The manifest's ``raw``."""
    return [s.manifest() for s in _registry.values()]


def forget(modules: Iterable[str]) -> None:
    """Drop the prefixes ``modules`` declared: they are about to load again (the dev loop)."""
    gone = set(modules)
    for k, s in list(_registry.items()):
        if getattr(s.fn, "__module__", None) in gone:
            del _registry[k]


#: start(body, head) -> the call's result beginning the stream (vuka._stream.begin)
Starter = Callable[[_stream.StreamedResponse, dict[str, Any]], dict[str, Any]]


def handle(params: dict[str, Any], conn: Any, start: Starter | None) -> Any:
    """The engine's ``request_raw`` call: run the handler of its prefix,
    answer its response (an ``async def`` handler's on the event loop)."""
    prefix = params.get("prefix")
    spec = _registry.get(_base(prefix)) if isinstance(prefix, str) else None
    if spec is None:
        raise HandlerError("not_found", f"no raw prefix {prefix!r}")
    req = RawRequest(params, conn)
    args = (req,) if spec.takes_request else ()
    if _aio.is_async(spec.fn):
        fn = spec.fn

        async def run() -> dict[str, Any]:
            return response(await fn(*args), spec, start)

        fut: concurrent.futures.Future[dict[str, Any]] = _aio.submit(run())
        return fut
    return response(spec.fn(*args), spec, start)


def response(v: Any, spec: RawSpec | None, start: Starter | None) -> dict[str, Any]:
    """A raw handler's return value as the call's result."""
    where = site(spec.fn) if spec is not None else None
    what = f"the raw handler of {spec.prefix} ({where})" if spec is not None else "the raw handler"
    if v is None:
        return {"status": 204}
    status, headers, body = 200, {}, v
    if isinstance(v, (RawResponse, Response)):
        status, headers, body = v.status, dict(v.headers), v.body
    if isinstance(body, _stream.StreamedResponse):
        if start is None:
            raise UserError(f"{what} returned a stream, which the engine can't take (no stream cap)", where=where)
        status = body.status if status == 200 else status
        if status in (204, 304):
            raise UserError(f"{what} streamed a body with status {status}, which has none", where=where)
        return start(body, {"status": status, "headers": _stream.merge_headers(body.headers, headers)})
    out: dict[str, Any] = {"status": status}
    if headers:
        out["headers"] = headers
    if body is not None:
        out["body"] = body_of(body, what, where)
    return out
