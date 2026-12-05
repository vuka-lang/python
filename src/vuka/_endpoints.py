"""Endpoints: plain request/response routes beside the live pages.

A module function decorated with ``@vuka.get(path)`` (``post``, ``put``,
``patch``, ``delete``) answers that route itself — a JSON API, a CSV
export, a webhook::

    @vuka.get("/api/items/{id}")
    def item(id: int, full: bool = False):
        return {"id": id, "full": full}

    @vuka.post("/api/items")
    def create(body: NewItem):
        return vuka.Response(201, {"id": 9}, {"Location": "/api/items/9"})

The engine routes each hit and makes one ``request`` call (the
``endpoints`` capability of the host protocol). Arguments come from the
request by parameter: a path parameter by its name (its annotation gives
the manifest its kind), a parameter annotated :class:`Request` the request
itself, one annotated :class:`vuka.Visitor` the browser sending it (its
session, ``vuka._visitor``), a parameter named ``body`` or annotated with a dataclass the
request's body, a parameter annotated with a provided type or
``vuka.Context`` injected (the page handlers' rule, ``vuka._di``;
:func:`plan` checks every endpoint at startup), and any other parameter a
query parameter (a ``list[...]`` annotation takes every value). A value
that doesn't convert answers 422. The return value is the response: a :class:`Response`, else
``None`` (204), ``bytes`` (application/octet-stream), ``str``
(text/plain) or any JSON value (application/json), or :func:`vuka.stream`
(:func:`vuka.sse`) for a body sent as it is produced (``vuka._stream``).
An endpoint may be an ``async def``: it runs on the event loop (``vuka._aio``).

Bodies are capped at :data:`MAX_BODY` bytes each way (1 MiB), but for a
streamed response's. Headers are an allowlisted subset both ways
(:data:`RESPONSE_HEADERS` for a response; a stream may add Content-Length).
"""

from __future__ import annotations

import base64
import concurrent.futures
import dataclasses
import inspect
import json
import re
import sys
import typing
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any

from . import _aio, _di, _routes, _stream
from . import cache as _cache
from ._errors import HandlerError, UserError, VukaError, site
from ._live import KINDS, coerce, to_json
from ._visitor import Visitor, visitor_of, with_writes

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")

#: The cap on a request's and a response's body, in bytes (the engine's).
MAX_BODY = 1 << 20

#: The headers a response may set (lower-case), the engine's allowlist.
RESPONSE_HEADERS = frozenset(
    {
        "cache-control",
        "content-disposition",
        "content-language",
        "content-type",
        "etag",
        "expires",
        "last-modified",
        "location",
        "retry-after",
        "vary",
    }
)

_PARAM = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}$")


class Request:
    """The request an endpoint answers.

    ``method`` and ``endpoint`` are the endpoint's (its declared method and
    path), ``url`` the path and query as sent, ``params`` the path
    parameters, ``query`` the query's values by name, ``headers`` the
    allowlisted request headers by lower-case name, and ``body`` the body:
    a JSON value (``kind`` "json"), a ``str`` ("text"), ``bytes``
    ("base64"), or ``None`` when the request has none. ``visitor`` is the
    browser sending it (:class:`vuka.Visitor`): its session, which the
    endpoint writes and may cycle (a sign-in).
    """

    def __init__(
        self,
        method: str,
        endpoint: str,
        url: str,
        params: dict[str, Any],
        query: dict[str, list[str]],
        headers: dict[str, str],
        body: Any = None,
        kind: str | None = None,
        visitor: Visitor | None = None,
    ):
        self.method = method
        self.endpoint = endpoint
        self.url = url
        self.params = params
        self.query = query
        self.headers = headers
        self.body = body
        self.kind = kind
        self.visitor = visitor if visitor is not None else Visitor(call="request")

    def __repr__(self) -> str:
        return f"<vuka.Request {self.method} {self.url}>"


class Response:
    """An endpoint's response, for control of its status and headers.

    ``body`` is as a returned value: ``None`` (no body), ``bytes``,
    ``str``, a JSON value or a :func:`vuka.stream` (whose status and
    headers this one's override). ``headers`` may name only
    :data:`RESPONSE_HEADERS`; Content-Type defaults by the body. A raw
    handler, answering with any header, returns :class:`vuka.RawResponse`.
    """

    def __init__(self, status: int = 200, body: Any = None, headers: dict[str, str] | None = None):
        if not isinstance(status, int) or isinstance(status, bool) or not 200 <= status <= 599:
            raise TypeError(f"vuka.Response: status {status!r}, not 200–599")
        headers = dict(headers or {})
        for name, value in headers.items():
            if not isinstance(name, str) or name.lower() not in RESPONSE_HEADERS:
                raise TypeError(
                    f"vuka.Response: header {name!r} isn't one an endpoint can set "
                    f"({', '.join(sorted(RESPONSE_HEADERS))})"
                )
            if not isinstance(value, str):
                raise TypeError(f"vuka.Response: header {name}: {value!r} isn't a string")
        self.status = status
        self.body = body
        self.headers = headers

    def __repr__(self) -> str:
        return f"<vuka.Response {self.status}>"


@dataclass
class _Arg:
    name: str
    source: str  # "path", "query", "body", "request", "visitor", "service"
    annotation: Any
    default: Any
    many: bool = False  # a query parameter taking every value


@dataclass
class EndpointSpec:
    method: str
    path: str
    fn: Callable[..., Any]
    args: list[_Arg]
    params: dict[str, str] = field(default_factory=dict)  # path parameter -> kind
    where: str = ""
    auth: Any = None  # a gate (vuka._identity): the engine checks it
    cache: Any = None  # a GET endpoint's vuka.Cache (vuka.cache)
    name: str | None = None  # the route name name= declares (vuka._routes)
    limit: dict[str, Any] | None = None  # the endpoint's rate limit (vuka._limit)

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {"method": self.method, "path": self.path}
        typed = {k: v for k, v in self.params.items() if v != "string"}
        if typed:
            out["params"] = typed
        if self.auth is not None:
            out["auth"] = self.auth.manifest()
        if self.cache is not None:
            personal = any(a.source == "visitor" for a in self.args) or _cache.reads_visitor(self.fn)
            out["cache"] = self.cache.manifest(personal=personal)
        if self.limit is not None:
            out["limit"] = self.limit
        if self.name is not None:
            out["name"] = self.name
        return out


#: Registered endpoints by (method, path); later registrations of the same
#: function (a module loaded again) replace earlier ones.
_registry: dict[tuple[str, str], EndpointSpec] = {}


def route(
    method: str,
    path: str,
    *,
    auth: Any = None,
    cache: Any = None,
    name: str | None = None,
    limit: Any = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """``@vuka.route("GET", "/api/x")``: the function answers ``method path``.

    ``auth`` is a gate — ``vuka.require_user``, ``vuka.requires(…)``,
    ``vuka.requires_any(…)`` — which the engine checks before calling it.
    ``cache`` (a :class:`vuka.Cache`, GET only) lets the engine keep the
    response and answer later hits without calling the app (:mod:`vuka.cache`).
    ``limit`` (a :class:`vuka.Limit`) rate-limits the endpoint; without
    one it answers to its API prefix's limit, else the app's.
    ``name`` is its route's name, which links name it by (:func:`vuka.url`);
    without it, the page's at its path, else its path's."""
    if method not in METHODS:
        raise VukaError(f"vuka.route: method {method!r}, not one of {', '.join(METHODS)}")
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename == __file__:
        frame = frame.f_back
    where = f"{frame.f_code.co_filename}:{frame.f_lineno}" if frame is not None else ""
    names = _path_params(path, where, method)
    from ._identity import check_gate
    from ._limit import check as check_limit

    gate = check_gate(auth, where)
    cache = _cache.check(cache, f"{where}: {method} {path}")
    lim = check_limit(limit, f"{where}: {method} {path}")
    route_name = _routes.check_name(name, f"{where}: {method} {path}")
    if cache is not None and method != "GET":
        raise VukaError(f"{where}: {method} {path}: cache= is a GET endpoint's; a {method} changes something")

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        spec = _spec(method, path, names, fn, where)
        spec.auth = gate
        spec.cache = cache
        spec.limit = lim
        spec.name = route_name
        key = (method, _shape(path))
        old = _registry.get(key)
        if old is not None and not _same_function(old.fn, fn):
            raise VukaError(f"{where}: {method} {path} is taken by {old.fn.__qualname__} ({old.where})")
        _registry[key] = spec
        return fn

    return decorate


def get(
    path: str, *, auth: Any = None, cache: Any = None, name: str | None = None, limit: Any = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """``@vuka.get("/api/x")``: the function answers GET (and HEAD) on ``path``;
    ``cache=vuka.Cache(…)`` lets the engine keep its response (:mod:`vuka.cache`),
    ``limit=vuka.Limit(…)`` rate-limits it (:class:`vuka.Limit`)."""
    return route("GET", path, auth=auth, cache=cache, name=name, limit=limit)


def post(
    path: str, *, auth: Any = None, name: str | None = None, limit: Any = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """``@vuka.post("/api/x")``: the function answers POST on ``path``; ``limit=vuka.Limit(…)`` rate-limits it."""
    return route("POST", path, auth=auth, name=name, limit=limit)


def put(
    path: str, *, auth: Any = None, name: str | None = None, limit: Any = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """``@vuka.put("/api/x")``: the function answers PUT on ``path``; ``limit=vuka.Limit(…)`` rate-limits it."""
    return route("PUT", path, auth=auth, name=name, limit=limit)


def patch(
    path: str, *, auth: Any = None, name: str | None = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """``@vuka.patch("/api/x")``: the function answers PATCH on ``path``."""
    return route("PATCH", path, auth=auth, name=name)


def delete(
    path: str, *, auth: Any = None, name: str | None = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """``@vuka.delete("/api/x")``: the function answers DELETE on ``path``."""
    return route("DELETE", path, auth=auth, name=name)


def _same_function(a: Callable[..., Any], b: Callable[..., Any]) -> bool:
    return (getattr(a, "__module__", None), getattr(a, "__qualname__", None)) == (
        getattr(b, "__module__", None),
        getattr(b, "__qualname__", None),
    )


def _path_params(path: Any, where: str, method: str) -> list[str]:
    if not isinstance(path, str) or not path.startswith("/"):
        raise VukaError(f"{where}: vuka.{method.lower()}({path!r}): a path starts with /")
    names: list[str] = []
    for seg in path[1:].split("/"):
        m = _PARAM.match(seg)
        if m:
            if m.group(1) in names:
                raise VukaError(f"{where}: {method} {path}: parameter {{{m.group(1)}}} twice")
            names.append(m.group(1))
        elif "{" in seg or "}" in seg:
            raise VukaError(f"{where}: {method} {path}: a segment is a literal or a parameter, {{name}}, alone")
    return names


def _shape(path: str) -> str:
    return "/".join("{}" if _PARAM.match(s) else s for s in path.split("/"))


def _strip(tp: Any) -> Any:
    if typing.get_origin(tp) is Annotated:
        return typing.get_args(tp)[0]
    return tp


def _optional_of(tp: Any) -> Any:
    """``X`` for ``X | None``, else ``tp``."""
    args = typing.get_args(tp)
    if args and type(None) in args:
        rest = [a for a in args if a is not type(None)]
        if len(rest) == 1:
            return rest[0]
    return tp


def _spec(method: str, path: str, names: list[str], fn: Callable[..., Any], where: str) -> EndpointSpec:
    label = f"{where}: {method} {path}"
    if not callable(fn) or isinstance(fn, type):
        raise VukaError(f"{label}: decorate a function, not {fn!r}")
    if inspect.isasyncgenfunction(fn):
        raise VukaError(f"{label}: {fn.__qualname__} is an async generator; an endpoint is a def or an async def")
    try:
        hints = typing.get_type_hints(fn, include_extras=True)
    except Exception as e:  # noqa: BLE001 — an annotation that doesn't resolve
        raise VukaError(f"{label}: {fn.__qualname__}'s annotations: {e}") from None
    spec = EndpointSpec(method=method, path=path, fn=fn, args=[], where=where)
    seen: set[str] = set()
    for p in inspect.signature(fn).parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            raise VukaError(f"{label}: {fn.__qualname__}(*{p.name}): every parameter is a named one")
        if p.kind is p.POSITIONAL_ONLY:
            raise VukaError(f"{label}: {fn.__qualname__}({p.name}, /): parameters are passed by name")
        tp = hints.get(p.name, inspect.Parameter.empty)
        base = _strip(tp)
        if p.name in names:
            kind = "string" if base in (inspect.Parameter.empty, Any) else KINDS.get(base)
            if kind is None:
                raise VukaError(
                    f"{label}: path parameter {p.name}: {getattr(base, '__name__', base)} isn't str, int, float or bool"
                )
            spec.params[p.name] = kind
            spec.args.append(_Arg(p.name, "path", tp, p.default))
        elif base is Request:
            spec.args.append(_Arg(p.name, "request", tp, p.default))
        elif base is Visitor:
            spec.args.append(_Arg(p.name, "visitor", tp, p.default))
        elif base is _di.Context:
            spec.args.append(_Arg(p.name, "service", tp, p.default))
        elif p.name == "body" or (
            dataclasses.is_dataclass(_optional_of(base)) and isinstance(_optional_of(base), type)
        ):
            spec.args.append(_Arg(p.name, "body", tp, p.default))
        elif base is not inspect.Parameter.empty and _di.maybe_injected(base):
            # a class nothing converts a request value into: a provided type
            # (or a missing provider), checked against the graph by plan()
            spec.args.append(_Arg(p.name, "service", tp, p.default))
        else:
            inner = _optional_of(base)
            many = inner in (list, tuple) or typing.get_origin(inner) in (list, tuple)
            spec.args.append(_Arg(p.name, "query", tp, p.default, many))
        seen.add(p.name)
    missing = [n for n in names if n not in seen]
    if missing:
        raise VukaError(f"{label}: {fn.__qualname__} takes no parameter {missing[0]}, the path's {{{missing[0]}}}")
    for n in names:
        spec.params.setdefault(n, "string")
    return spec


# -- the app's side -------------------------------------------------------


def endpoints() -> list[EndpointSpec]:
    """The registered endpoints, in registration order."""
    return list(_registry.values())


def manifest() -> list[dict[str, Any]]:
    """The manifest's ``endpoints``."""
    return [e.manifest() for e in _registry.values()]


def specs() -> list[EndpointSpec]:
    """The endpoints, in the manifest's order."""
    return list(_registry.values())


def forget(module: str) -> None:
    """Drop the endpoints of ``module``: it is about to load again (the dev loop)."""
    for k, e in list(_registry.items()):
        if getattr(e.fn, "__module__", None) == module:
            del _registry[k]


def check_routes(routes: dict[str, Any]) -> None:
    """A GET endpoint taking a page route's paths is a startup error."""
    shapes = {_shape(r): r for r in routes}
    for e in _registry.values():
        if e.method == "GET" and _shape(e.path) in shapes:
            raise VukaError(f"{e.where}: GET {e.path} takes the requests of the page route {shapes[_shape(e.path)]}")


# -- dependency injection ------------------------------------------------


def plan(graph: Any) -> None:
    """Each endpoint's injected parameters checked against the providers —
    the page handlers' rule (``vuka._di``): a parameter whose annotation is
    a provided type or ``vuka.Context`` is injected, a class annotation
    nothing converts a request value into and no provider gives is a
    startup error, and a provided type that would also read as the body is
    an ambiguity reported here rather than guessed at."""
    for e in _registry.values():
        label = f"{e.where}: {e.method} {e.path}"
        owner = e.fn.__qualname__
        slots: list[tuple[inspect.Parameter, Any]] = []
        for a in e.args:
            tp = _strip(a.annotation)
            if a.source == "service":
                if tp is not _di.Context and tp not in graph.providers:
                    raise VukaError(f"{label}: {owner}'s parameter {a.name}: {graph._missing(tp)}")
                slots.append((inspect.Parameter(a.name, inspect.Parameter.POSITIONAL_OR_KEYWORD), tp))
            elif a.source == "body":
                base = _optional_of(tp)
                if isinstance(base, type) and base in graph.providers:
                    p = graph.providers[base]
                    raise VukaError(
                        f"{label}: {owner}'s parameter {a.name} reads as the request's body, but its type "
                        f"{base.__name__} is provided by {p.label()}; rename the parameter and annotate it "
                        f"{base.__name__} to inject the service, or take the body as a type nothing provides"
                    )
        if slots and not _aio.is_async(e.fn):
            graph._check_sync_handler(e.where, f"the endpoint {e.method} {e.path}", slots)


# -- the request call -----------------------------------------------------


def handle(
    params: dict[str, Any],
    start: Starter | None = None,
    container: _di.Container | None = None,
    *,
    dev: bool = False,
) -> dict[str, Any] | concurrent.futures.Future[dict[str, Any]]:
    """The engine's ``request`` call: run the endpoint — services injected
    from ``container``, the rest from the request — and answer its response
    (an ``async def`` endpoint's on the event loop: a future of it).
    ``start`` begins a streamed response; None when the engine takes none."""
    method, path = params.get("method"), params.get("endpoint")
    if not isinstance(method, str) or not isinstance(path, str):
        raise HandlerError("bad_params", "request: method and endpoint must be strings")
    spec = _registry.get((method, _shape(path)))
    if spec is None:
        raise HandlerError("not_found", f"no endpoint {method} {path}")
    req = _request(params)
    kwargs: dict[str, Any] = {}
    services: list[_Arg] = []
    for a in spec.args:
        if a.source == "service":
            services.append(a)
            continue
        v = _arg(spec, a, req)
        if v is not _OMIT:
            kwargs[a.name] = v
    if services and container is None:
        raise HandlerError(
            "bad_params", f"request: {spec.fn.__qualname__} takes injected services, but the call has no container"
        )
    ctx = _di.Context(call="request", url=req.url or None, params=dict(req.params), dev=dev, visitor=req.visitor)
    fn = spec.fn
    if _aio.is_async(fn):

        async def run() -> dict[str, Any]:
            scope = _di.CallScope(ctx)
            try:
                for a in services:
                    kwargs[a.name] = await container._aresolve(_strip(a.annotation), scope)
                out = _response(await fn(**kwargs), spec, start)
            except BaseException as e:
                await scope.aclose(e)
                raise
            await scope.aclose(None)
            return with_writes(out, req.visitor)

        return _aio.submit(run())
    scope = _di.CallScope(ctx)
    try:
        for a in services:
            kwargs[a.name] = container._resolve(_strip(a.annotation), scope)
        out = _response(fn(**kwargs), spec, start)
    except BaseException as e:
        scope.close(e)
        raise
    scope.close(None)
    return with_writes(out, req.visitor)


_OMIT = object()


def _request(params: dict[str, Any]) -> Request:
    def obj(name: str) -> dict[str, Any]:
        v = params.get(name)
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise HandlerError("bad_params", f"request: {name} must be an object")
        return v

    body, kind = None, None
    raw = params.get("body")
    if raw is not None:
        if not isinstance(raw, dict) or raw.get("kind") not in ("json", "text", "base64"):
            raise HandlerError("bad_params", "request: body must be {kind: json|text|base64, data}")
        kind, data = raw["kind"], raw.get("data")
        if kind == "json":
            body = data
        elif not isinstance(data, str):
            raise HandlerError("bad_params", f"request: a {kind} body's data must be a string")
        elif kind == "text":
            body = data
        else:
            try:
                body = base64.b64decode(data, validate=True)
            except ValueError:
                raise HandlerError("bad_params", "request: a base64 body's data doesn't decode") from None
    return Request(
        method=params["method"],
        endpoint=params["endpoint"],
        url=params.get("url") or "",
        params=obj("params"),
        query=obj("query"),
        headers=obj("headers"),
        body=body,
        kind=kind,
        visitor=visitor_of(params, "request"),
    )


def _invalid(name: str, why: str) -> HandlerError:
    return HandlerError("invalid", f"{name}: {why}")


def _arg(spec: EndpointSpec, a: _Arg, req: Request) -> Any:
    where = f"{spec.fn.__qualname__}({a.name})"
    if a.source == "request":
        return req
    if a.source == "visitor":
        return req.visitor
    if a.source == "path":
        if a.name not in req.params:
            raise HandlerError("bad_params", f"request: no path parameter {a.name}")
        return _coerce(req.params[a.name], a, where)
    if a.source == "body":
        if req.body is None:
            if a.default is not inspect.Parameter.empty:
                return _OMIT
            if _accepts_none(a.annotation):
                return None
            raise _invalid(a.name, "the request has no body")
        if _strip(_optional_of(_strip(a.annotation))) is bytes:
            b = req.body
            if req.kind == "json":
                return json.dumps(b).encode()
            return b.encode() if isinstance(b, str) else b
        if isinstance(req.body, bytes) and a.annotation not in (inspect.Parameter.empty, Any):
            raise _invalid(
                a.name, f"the body ({req.headers.get('content-type') or 'no content type'}) isn't text or JSON"
            )
        return _coerce(req.body, a, where)
    values = req.query.get(a.name)
    if not values:
        if a.default is not inspect.Parameter.empty:
            return _OMIT
        if _accepts_none(a.annotation):
            return None
        raise _invalid(a.name, "a required query parameter")
    return _coerce(list(values) if a.many else values[0], a, where)


def _accepts_none(tp: Any) -> bool:
    return type(None) in typing.get_args(_strip(tp))


def _coerce(value: Any, a: _Arg, where: str) -> Any:
    try:
        return coerce(value, a.annotation, where)
    except HandlerError as e:
        raise _invalid(a.name, e.message.split(": ", 1)[-1]) from None


#: start(body, head) -> the call's result beginning the stream (vuka._stream.begin)
Starter = Callable[[Any, dict[str, Any]], dict[str, Any]]


def _response(v: Any, spec: EndpointSpec | None = None, start: Starter | None = None) -> dict[str, Any]:
    """An endpoint's return value as the request call's result; one it can't
    be is the endpoint's mistake, located at its definition."""
    where = site(spec.fn) if spec is not None else None
    what = f"the endpoint {spec.method} {spec.path} ({where})" if spec is not None else "the endpoint"
    status, headers, body = 200, {}, v
    if isinstance(v, Response):
        status, headers, body = v.status, v.headers, v.body
    elif v is None:
        return {"status": 204}
    if isinstance(body, _stream.StreamedResponse):
        status = body.status if status == 200 else status
        merged = _stream.merge_headers(body.headers, headers)
        for name, value in merged.items():
            if name.lower() not in RESPONSE_HEADERS and name.lower() != "content-length":
                raise UserError(
                    f"{what} streams with the header {name!r}, which an endpoint can't set "
                    f"({', '.join(sorted(RESPONSE_HEADERS | {'content-length'}))})",
                    where=where,
                )
            if not isinstance(value, str):
                raise UserError(
                    f"{what} streams with the header {name}: {value!r}; an endpoint's is a string", where=where
                )
        if status in (204, 304):
            raise UserError(f"{what} streamed a body with status {status}, which has none", where=where)
        if start is None:
            raise UserError(
                f"{what} returned vuka.stream(…), which the engine can't take: it didn't list the stream cap "
                "(an engine predating streamed responses)",
                where=where,
            )
        return start(body, {"status": status, "headers": merged})
    out: dict[str, Any] = {"status": status}
    if headers:
        out["headers"] = dict(headers)
    if body is not None:
        out["body"] = body_of(body, what, where)
    return out


def body_of(body: Any, what: str, where: str | None) -> dict[str, Any]:
    """A response's body as the protocol carries it, ``{"kind", "data"}``:
    ``bytes`` base64, ``str`` text, anything else JSON — at most :data:`MAX_BODY` bytes."""
    if isinstance(body, (bytes, bytearray, memoryview)):
        data = bytes(body)
        size = len(data)
        out = {"kind": "base64", "data": base64.b64encode(data).decode("ascii")}
    elif isinstance(body, str):
        size = len(body.encode())
        out = {"kind": "text", "data": body}
    else:
        try:
            value = to_json(body, f"the response of {what}")
        except UserError as e:
            raise UserError(e.message, where=where) from None
        size = len(json.dumps(value, separators=(",", ":")).encode())
        out = {"kind": "json", "data": value}
    if size > MAX_BODY:
        raise UserError(
            f"{what} returned a body of {size} bytes, over the {MAX_BODY}-byte cap; vuka.stream(…) sends any size",
            where=where,
        )
    return out
