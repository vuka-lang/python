"""GraphQL for a vuka app: one schema from decorated resolvers, mounted
as an endpoint (``vuka.graphql``; needs the ``strawberry-graphql``
package: ``pip install 'vuka[graphql]'``).

Types are `Strawberry <https://strawberry.rocks>`_ types — ``@vuka.graphql.type``
and the rest re-export Strawberry's decorators — and resolvers are module
functions building one app schema, registered as crons and jobs are::

    import vuka
    import vuka.graphql as gql


    @gql.type
    class Pet:
        id: int
        name: str


    @gql.query
    def pets(store: Store, kind: str = "dog") -> list[Pet]:
        return store.pets(kind)


    @gql.mutation
    async def add_pet(ctx: vuka.Context, store: Store, name: str) -> Pet:
        return store.add(name, owner=ctx.user)


    gql.mount("/graphql", auth=vuka.require_user, limit=vuka.Limit(60, per="1m"))

A resolver's parameters follow the endpoints' rule: a provided type or
:class:`vuka.Context` is injected (``store`` above), ``strawberry.Info``
is the field's info (its ``context`` a :class:`GraphQLContext`), and
every other parameter is a GraphQL argument. Sync and ``async def``
resolvers both work; an ``async def`` runs on the SDK's event loop, so
async database layers (``vuka.AsyncDb``, Tortoise models) are used
directly.

:func:`mount` registers plain endpoints — ``POST path`` executes
queries and mutations, ``GET path`` serves GraphiQL in development — so
everything an endpoint gets, the mount gets: a ``vuka.api`` prefix's
token-only auth and CORS, ``auth=`` gates the engine checks before the
app runs, ``limit=`` rate limits answered 429 by the engine, and the
app's sessions (``ctx.user``). A schema built elsewhere mounts directly:
``mount("/graphql", schema=strawberry.Schema(...))``.

Errors follow the SDK's convention: a resolver's exception becomes a
GraphQL-spec error on the wire — a :class:`vuka.UserError`'s message as
it is, anything else ``"internal error"`` outside development — and the
console gets one located line for a user error, the traceback for the
rest. Subscriptions are not in this version (streams stay on
:func:`vuka.sse`).
"""

from __future__ import annotations

import inspect
import os
import re
import sys
import threading
import traceback
import typing
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _di, _endpoints
from ._di import Context
from ._endpoints import Request, Response
from ._errors import UserError, VukaError

try:
    import strawberry as _strawberry
    from graphql import GraphQLError as _GraphQLError
    from strawberry.types import Info
except ImportError:
    raise VukaError(
        "vuka.graphql needs the strawberry-graphql package: pip install 'vuka[graphql]'"
    ) from None

_class = type  # the builtin, before the re-export below shadows it

# -- the Strawberry surface, re-exported: schema types are Strawberry's ----
type = _strawberry.type
input = _strawberry.input
interface = _strawberry.interface
enum = _strawberry.enum
field = _strawberry.field
ID = _strawberry.ID

__all__ = [
    "ID",
    "GraphQLContext",
    "Info",
    "enum",
    "field",
    "input",
    "interface",
    "mount",
    "mutation",
    "query",
    "type",
]

#: A GraphQL field name (the spec's).
_NAME = re.compile(r"^[_A-Za-z][_0-9A-Za-z]*$")


class GraphQLContext:
    """What a resolver's ``info.context`` is: the vuka call.

    ``ctx`` is the call's :class:`vuka.Context` (``ctx.user`` the
    signed-in user, ``ctx.visitor`` the browser's session), ``user``
    reads it directly, and ``request`` is the underlying
    :class:`vuka.Request`.
    """

    def __init__(self, ctx: Context, request: Request, services: Mapping[Any, Any]):
        self.ctx = ctx
        self.request = request
        self._services = dict(services)

    @property
    def user(self) -> Any:
        """The signed-in user, as the app's ``@vuka.users`` loader returned it; None for anonymous."""
        return self.ctx.user

    def _service(self, tp: Any, owner: str) -> Any:
        if tp is Context:
            return self.ctx
        got = self._services.get(tp, _MISSING)
        if got is _MISSING:
            raise UserError(
                f"{owner} takes {getattr(tp, '__name__', tp)}, which this mount's schema predates; "
                "register resolvers in modules the app imports before it serves"
            )
        return got


_MISSING = object()


# -- the resolver registry -------------------------------------------------


@dataclass
class ResolverSpec:
    kind: str  # "query" | "mutation"
    name: str
    func: Callable[..., Any]
    module: str
    source: str  # module.qualname: the same function re-registering replaces itself
    where: str  # file:line
    description: str | None = None


class _Registry:
    """Every ``@vuka.graphql.query`` / ``mutation`` in the process, by
    (kind, field name); a module imported again replaces its own (the dev
    loop), and the loop restores the registry when a rebuild fails."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.by_key: dict[tuple[str, str], ResolverSpec] = {}

    def add(self, spec: ResolverSpec) -> None:
        with self._lock:
            old = self.by_key.get((spec.kind, spec.name))
            if old is not None and old.source != spec.source:
                raise VukaError(
                    f"{spec.where}: @vuka.graphql.{spec.kind} on {spec.source}: the field name {spec.name} "
                    f'is taken by {old.source} ({old.where}); name one otherwise: @vuka.graphql.{spec.kind}(name="…")'
                )
            for k, s in list(self.by_key.items()):
                if s.source == spec.source and k != (spec.kind, spec.name):
                    del self.by_key[k]
            self.by_key[(spec.kind, spec.name)] = spec
        _mark_dirty()

    def forget(self, modules: Collection[str]) -> None:
        mods = set(modules)
        with self._lock:
            for k, s in list(self.by_key.items()):
                if s.module in mods:
                    del self.by_key[k]

    def of(self, kind: str) -> list[ResolverSpec]:
        with self._lock:
            return [s for s in self.by_key.values() if s.kind == kind]


registry = _Registry()


def query(func: Any = None, *, name: str | None = None, description: str | None = None) -> Any:
    """``@vuka.graphql.query``: the module function is a field of the app
    schema's Query type, named after itself (``list_pets`` → ``list_pets``),
    else ``name``. Its parameters follow the endpoints' rule — a provided
    type or ``vuka.Context`` is injected, ``strawberry.Info`` is the
    field's info, the rest are GraphQL arguments — and its return
    annotation is the field's type."""
    return _resolver("query", func, name, description)


def mutation(func: Any = None, *, name: str | None = None, description: str | None = None) -> Any:
    """``@vuka.graphql.mutation``: a field of the app schema's Mutation type (see :func:`query`)."""
    return _resolver("mutation", func, name, description)


def _resolver(kind: str, func: Any, name: str | None, description: str | None) -> Any:
    if func is None:
        return lambda f: _resolver(kind, f, name, description)
    label = f"@vuka.graphql.{kind}"
    qual = getattr(func, "__qualname__", repr(func))
    code = getattr(func, "__code__", None)
    where = f"{Path(code.co_filename).name}:{code.co_firstlineno}" if code is not None else qual
    what = f"{where}: {label} on {qual}"
    if not callable(func) or isinstance(func, _class):
        raise VukaError(f"{what}: decorate a module function, not {func!r}")
    parts = qual.split(".")
    if len(parts) > 1 and parts[-2] != "<locals>":
        raise VukaError(f"{what}: a resolver is a module function, not a method: nothing would pass self")
    if inspect.isasyncgenfunction(func) or inspect.isgeneratorfunction(func):
        raise VukaError(f"{what}: it is a generator; a resolver is a def or an async def")
    fname = name if name is not None else func.__name__
    if not isinstance(fname, str) or not _NAME.match(fname):
        raise VukaError(f"{what}: {fname!r} isn't a GraphQL field name (a letter or _, then letters, digits and _)")
    module = getattr(func, "__module__", "?")
    registry.add(
        ResolverSpec(
            kind=kind,
            name=fname,
            func=func,
            module=module,
            source=f"{module}.{qual}",
            where=where,
            description=description,
        )
    )
    return func


# -- classifying a resolver's parameters -----------------------------------


@dataclass
class _Classified:
    wire: list[inspect.Parameter]  # GraphQL arguments, annotations resolved
    injected: list[tuple[str, Any]]  # parameter name -> provided type or Context
    info: str | None  # the parameter taking strawberry.Info, when declared
    returns: Any


def _is_info(tp: Any) -> bool:
    return tp is Info or typing.get_origin(tp) is Info


def _is_strawberry(tp: Any) -> bool:
    return isinstance(tp, _class) and hasattr(tp, "__strawberry_definition__")


def _classify(spec: ResolverSpec) -> _Classified:
    label = f"{spec.where}: @vuka.graphql.{spec.kind} {spec.name}"
    try:
        hints = typing.get_type_hints(spec.func, include_extras=True)
    except Exception as e:  # noqa: BLE001 — an annotation that doesn't resolve
        raise VukaError(f"{label}: {spec.func.__qualname__}'s annotations: {e}") from None
    if "return" not in hints or hints["return"] is _class(None):
        raise VukaError(f"{label}: {spec.func.__qualname__} has no return annotation; it names the field's type")
    out = _Classified(wire=[], injected=[], info=None, returns=hints["return"])
    for p in inspect.signature(spec.func).parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            raise VukaError(f"{label}: {spec.func.__qualname__}(*{p.name}): every parameter is a named one")
        if p.name not in hints:
            raise VukaError(
                f"{label}: {spec.func.__qualname__}'s parameter {p.name} has no annotation; a resolver's "
                "parameters are GraphQL arguments, provided services, vuka.Context or strawberry.Info, by annotation"
            )
        tp = _di._strip(hints[p.name])
        if _is_info(tp):
            if out.info is not None:
                raise VukaError(f"{label}: {spec.func.__qualname__} takes strawberry.Info twice")
            out.info = p.name
        elif tp is Context:
            out.injected.append((p.name, Context))
        elif _is_strawberry(tp) or not _di.maybe_injected(tp):
            out.wire.append(p.replace(kind=inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=hints[p.name]))
        else:
            # a class nothing converts a GraphQL argument into: a provided
            # type (or a missing provider, a startup error at the mount)
            out.injected.append((p.name, tp))
    return out


def _wrap(spec: ResolverSpec, used: dict[Any, None]) -> Callable[..., Any]:
    """The Strawberry resolver for ``spec``: the GraphQL arguments as the
    function declares them, the injected parameters filled from the call's
    :class:`GraphQLContext`, the info passed through when declared."""
    c = _classify(spec)
    for _, tp in c.injected:
        if tp is not Context:
            used[tp] = None
    fn = spec.func
    owner = f"the resolver {spec.name} ({spec.where})"
    injected, info_name = list(c.injected), c.info

    def fill(kwargs: dict[str, Any]) -> dict[str, Any]:
        info = kwargs.pop("_vuka_info")
        gctx = info.context
        if not isinstance(gctx, GraphQLContext):
            raise UserError(f"{owner} runs outside a vuka mount: info.context isn't the vuka call's")
        for pname, tp in injected:
            kwargs[pname] = gctx._service(tp, owner)
        if info_name is not None:
            kwargs[info_name] = info
        return kwargs

    if inspect.iscoroutinefunction(fn):

        async def resolver(**kwargs: Any) -> Any:
            return await fn(**fill(kwargs))
    else:

        def resolver(**kwargs: Any) -> Any:  # type: ignore[misc]
            return fn(**fill(kwargs))

    params = [inspect.Parameter("_vuka_info", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Info), *c.wire]
    resolver.__signature__ = inspect.Signature(params, return_annotation=c.returns)  # type: ignore[attr-defined]
    resolver.__annotations__ = {"_vuka_info": Info, "return": c.returns} | {p.name: p.annotation for p in c.wire}
    resolver.__name__ = spec.name
    resolver.__qualname__ = spec.func.__qualname__
    resolver.__module__ = spec.module
    resolver.__doc__ = spec.func.__doc__
    return resolver


# -- mounts -----------------------------------------------------------------


@dataclass
class _Mount:
    path: str
    where: str
    module: str
    qualname: str  # the synthesized endpoints': the same mount re-registering replaces itself
    auth: Any
    limit: dict[str, Any] | None
    graphiql: bool | None
    given: Any  # a schema handed to mount(); None builds one from the registry
    schema: Any = None
    #: the provided types the schema's resolvers inject, in first-use order
    context_types: tuple[Any, ...] = ()
    dirty: bool = True


#: The app's GraphQL mounts, by path (a trailing slash ignored).
_mounts: dict[str, _Mount] = {}


def _base(path: str) -> str:
    return path.rstrip("/") or "/"


def _mark_dirty() -> None:
    for m in _mounts.values():
        if m.given is None:
            m.dirty = True


def mount(
    path: str = "/graphql",
    *,
    schema: Any = None,
    auth: Any = None,
    limit: Any = None,
    graphiql: bool | None = None,
) -> None:
    """Serve the app schema at ``path``: ``POST path`` executes queries and
    mutations, ``GET path`` serves GraphiQL in development (``graphiql=True``
    keeps it on in production, ``False`` turns it off everywhere).

    The two are plain endpoints, so a covering :func:`vuka.api` prefix's
    token-only auth and CORS apply, ``auth`` (``vuka.require_user``,
    ``vuka.requires(…)``) gates execution before the app's code runs, and
    ``limit`` (a :class:`vuka.Limit`) rate-limits it; without one it
    answers to a covering API prefix's limit, else the app's. ``schema``
    mounts a Strawberry schema built by hand instead of the registry's
    (its resolvers then read ``info.context.ctx`` themselves). Call it at
    module level, after the modules declaring the resolvers are imported.
    """
    frame = sys._getframe(1)
    where = f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}"
    module = frame.f_globals.get("__name__", "")
    label = f"{where}: vuka.graphql.mount({path!r})"
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or path.startswith("//")
        or any(c in path for c in "?#{}")
    ):
        raise VukaError(f'{label}: a path of the app ("/graphql")')
    if schema is not None and not hasattr(schema, "execute"):
        raise VukaError(f"{label}: schema={schema!r}: a strawberry.Schema")
    if graphiql is not None and not isinstance(graphiql, bool):
        raise VukaError(f"{label}: graphiql={graphiql!r}: True (always), False (never) or None (development)")
    from ._identity import check_gate
    from ._limit import check as check_limit

    gate = check_gate(auth, label)
    lim = check_limit(limit, label)
    old = _mounts.get(_base(path))
    if old is not None and old.module != module:
        raise VukaError(f"{label}: the path is mounted at {old.where} already")
    m = _Mount(
        path=path,
        where=where,
        module=module,
        qualname=f"vuka.graphql.mount({path!r})",
        auth=gate,
        limit=lim,
        graphiql=graphiql,
        given=schema,
    )
    _mounts[_base(path)] = m
    _rebuild(m)


def finalize() -> None:
    """Build every mount whose schema is stale — resolvers registered after
    its :func:`mount` call. ``load_app`` runs it once the app's modules are
    imported, so registration order never matters."""
    for m in list(_mounts.values()):
        if m.dirty:
            _rebuild(m)


def forget(modules: Collection[str]) -> None:
    """Drop the resolvers and mounts ``modules`` declared: they are about to
    load again (the dev loop)."""
    registry.forget(modules)
    gone = set(modules)
    for k, m in list(_mounts.items()):
        if m.module in gone:
            del _mounts[k]
    _mark_dirty()


def snapshot() -> tuple[dict[tuple[str, str], ResolverSpec], dict[str, _Mount]]:
    with registry._lock:
        return dict(registry.by_key), dict(_mounts)


def restore(snap: tuple[dict[tuple[str, str], ResolverSpec], dict[str, _Mount]]) -> None:
    resolvers, mounts = snap
    with registry._lock:
        registry.by_key = dict(resolvers)
    _mounts.clear()
    _mounts.update(mounts)


def reset() -> None:
    """No resolvers and no mounts (tests)."""
    with registry._lock:
        registry.by_key.clear()
    _mounts.clear()


def _rebuild(m: _Mount) -> None:
    """Build ``m``'s schema from the registry (unless one was given) and
    (re)register its endpoints with the injected types the resolvers need."""
    used: dict[Any, None] = {}
    if m.given is not None:
        m.schema = m.given
    else:
        queries = registry.of("query")
        if not queries:
            raise VukaError(
                f"{m.where}: vuka.graphql.mount({m.path!r}): no @vuka.graphql.query resolvers are registered "
                "(a GraphQL schema needs a Query type); declare one, or pass schema="
            )
        fields_q = {s.name: field(resolver=_wrap(s, used), description=s.description) for s in queries}
        query_type = type(_class("Query", (), fields_q))
        mutations = registry.of("mutation")
        mutation_type = None
        if mutations:
            fields_m = {s.name: field(resolver=_wrap(s, used), description=s.description) for s in mutations}
            mutation_type = type(_class("Mutation", (), fields_m))
        try:
            m.schema = _Schema(query=query_type, mutation=mutation_type)
        except Exception as e:  # noqa: BLE001 — strawberry's own schema errors, located at the mount
            raise VukaError(f"{m.where}: vuka.graphql.mount({m.path!r}): {e}") from None
    m.context_types = tuple(used)
    m.dirty = False
    _register(m, "POST", _execute_fn(m))
    _register(m, "GET", _graphiql_fn(m))


def _register(m: _Mount, method: str, fn: Callable[..., Any]) -> None:
    spec = _endpoints._spec(method, m.path, [], fn, m.where)
    if method == "POST":
        spec.auth = m.auth
        spec.limit = m.limit
    key = (method, _endpoints._shape(m.path))
    old = _endpoints._registry.get(key)
    if old is not None and not _endpoints._same_function(old.fn, fn):
        raise VukaError(f"{m.where}: {method} {m.path} is taken by {old.fn.__qualname__} ({old.where})")
    _endpoints._registry[key] = spec


def _signed(fn: Callable[..., Any], m: _Mount, method: str, params: list[inspect.Parameter]) -> Callable[..., Any]:
    fn.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
    fn.__annotations__ = {p.name: p.annotation for p in params}
    fn.__name__ = "graphql" if method == "POST" else "graphiql"
    fn.__qualname__ = f"{m.qualname}.{fn.__name__}"
    fn.__module__ = m.module  # the dev loop forgets the endpoints with the module that mounted them
    return fn


def _execute_fn(m: _Mount) -> Callable[..., Any]:
    """The POST endpoint: the request's GraphQL document executed against
    the mount's schema, the resolvers' services injected by the endpoint
    machinery (they arrive here as ``s0…sN``)."""
    names = {f"s{i}": tp for i, tp in enumerate(m.context_types)}

    async def execute(**kw: Any) -> Any:
        request: Request = kw["request"]
        ctx: Context = kw["ctx"]
        body = kw["body"]
        document = body.get("query")
        if not isinstance(document, str) or not document.strip():
            return _request_error('the body carries the document: {"query": "…"}')
        variables = body.get("variables")
        if variables is not None and not isinstance(variables, dict):
            return _request_error("variables must be an object")
        operation = body.get("operationName")
        if operation is not None and not isinstance(operation, str):
            return _request_error("operationName must be a string")
        gctx = GraphQLContext(ctx, request, {tp: kw[n] for n, tp in names.items()})
        result = await m.schema.execute(
            document, variable_values=variables, context_value=gctx, operation_name=operation
        )
        out: dict[str, Any] = {}
        if result.errors:
            out["errors"] = [_wire_error(e, dev=ctx.dev) for e in result.errors]
        if result.data is not None or not result.errors:
            out["data"] = result.data
        return out

    params = [
        inspect.Parameter("request", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Request),
        inspect.Parameter("ctx", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Context),
        inspect.Parameter("body", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=dict),
        *(inspect.Parameter(n, inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=tp) for n, tp in names.items()),
    ]
    return _signed(execute, m, "POST", params)


def _request_error(message: str) -> Response:
    return Response(400, {"errors": [{"message": f"vuka.graphql: {message}"}]})


class _Schema(_strawberry.Schema):
    """The app schema: a resolver's exception reaches the console as the
    SDK's convention has it — a :class:`vuka.UserError` as one located line,
    anything else as its traceback — instead of Strawberry's logger. Errors
    the wire already carries whole (parse, validation, bad arguments) print
    nothing, as an endpoint's 422 doesn't."""

    def process_errors(self, errors: Any, execution_context: Any = None) -> None:
        for e in errors:
            orig = getattr(e, "original_error", None)
            if orig is None or isinstance(orig, _GraphQLError):
                continue
            if isinstance(orig, UserError):
                print(f"vuka: {_located(orig)}", file=sys.stderr, flush=True)
                continue
            traceback.print_exception(orig, file=sys.stderr)
            sys.stderr.flush()


#: Package sources whose frames a located error's walk skips: the SDK's and GraphQL's own.
_FOREIGN = tuple(
    str(Path(mod.__file__).resolve().parent) + os.sep  # type: ignore[arg-type]
    for mod in (sys.modules["vuka"], _strawberry, sys.modules["graphql"])
    if getattr(mod, "__file__", None)
)


def _located(e: UserError) -> str:
    """A user error's one console line: its message at the app's line that
    raised it — the innermost traceback frame outside the SDK, Strawberry
    and graphql-core (:func:`vuka._errors.locate`, for a resolver's frames)."""
    if e.where is not None:
        return e.message
    shown = None
    tb = e.__traceback__
    while tb is not None:
        f = tb.tb_frame.f_code.co_filename
        if not f.startswith("<") and not str(Path(f).resolve()).startswith(_FOREIGN):
            shown = f"{f}:{tb.tb_lineno}"
            name = tb.tb_frame.f_code.co_name
            if name and name != "<module>" and not name.startswith("<"):
                shown = f"{shown}, in {name}"
        tb = tb.tb_next
    return f"{shown}: {e.message}" if shown else e.message


def _wire_error(e: _GraphQLError, *, dev: bool) -> dict[str, Any]:
    """A GraphQL error as the response carries it: a resolver's exception
    shows its message only when it is the app's own (:class:`vuka.UserError`)
    or in development; a query's own errors travel as they are."""
    out = dict(e.formatted)
    orig = e.original_error
    if orig is None or isinstance(orig, _GraphQLError):
        return out
    if isinstance(orig, UserError):
        out["message"] = orig.message
    else:
        out["message"] = f"{_class(orig).__name__}: {orig}" if dev else "internal error"
    return out


def _graphiql_fn(m: _Mount) -> Callable[..., Any]:
    """The GET endpoint: GraphiQL in development (or with ``graphiql=True``), 404 otherwise."""

    def graphiql(**kw: Any) -> Any:
        ctx: Context = kw["ctx"]
        on = m.graphiql if m.graphiql is not None else ctx.dev
        if not on:
            return Response(404, {"error": "not found"})
        return Response(200, _graphiql_html(), {"Content-Type": "text/html; charset=utf-8"})

    params = [inspect.Parameter("ctx", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Context)]
    return _signed(graphiql, m, "GET", params)


def _graphiql_html() -> str:
    """Strawberry's GraphiQL page (it posts to its own URL)."""
    return (Path(_strawberry.__file__).parent / "static" / "graphiql.html").read_text(encoding="utf-8")
