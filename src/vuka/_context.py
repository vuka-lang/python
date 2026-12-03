"""``@vuka.context_processor``: template variables every page, layout and component reads.

A context processor is a function computing values every template of the
app reads by name, with no field and no prop passing them down — the
site's title in a layout's header, the visitor's cart count::

    @dataclasses.dataclass
    class Site:
        title: str
        year: int

    @vuka.context_processor
    def site() -> Site:
        return Site(title="Shop", year=2026)

    @vuka.context_processor("cart")
    def cart_count(ctx: vuka.Context, carts: Carts) -> dict:
        return {"count": carts.count(ctx.visitor)}

and any template reads ``{site.title}`` and ``{cart.count}``. The variable
is named after the function, or the decorator's name. The function takes
what a handler takes — provided services and :class:`vuka.Context` — and
may be an ``async def``. It returns a dataclass or a ``TypedDict`` (whose
fields the startup checks every read against, with the template's
file:line and the nearest field) or a ``dict`` (whose members aren't
checked).

The engine runs a processor only when a render reads its variable, at
most once per request or live event; the value is never the page's state
and never reaches ``mount`` or an event. On a live page it holds while
the page stays on its URL: an event changing what a processor computes —
an item added to the cart — calls :func:`refresh`, and the render after
the event shows the new value, in that event's reply.

A processor reading who the visitor is (``ctx.visitor``, ``ctx.user``) is
*personal*: a page reading its variable never shares a broadcast render
with another visitor's. The SDK marks it so when it takes
:class:`vuka.Context` and reads one of those attributes; ``personal=True``
(or ``False``) says it outright.

The engine's built-ins need no processor: ``request`` (``path``,
``query`` — each parameter's first value —, ``params``), ``csrfToken``,
``page`` (``title``, ``component``, ``route``) and ``ctx``, the signed-in
visitor — ``{ctx.user.name}``, ``if ctx.user``, ``if ctx.can("perm")``,
filled by the engine with no call to the app (vuka-lang/web#217). A
processor can't take one of their names.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import dataclasses
import inspect
import keyword
import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _aio
from ._errors import HandlerError, UserError, VukaError, did_you_mean

#: The engine's built-in variables and their fields (``()``: a value with no
#: members; ``None``: members unchecked). The table grows with the engine.
BUILTINS: dict[str, tuple[str, ...] | None] = {
    "csrfToken": (),
    "messages": None,  # the visitor's flash messages (vuka.flash): a list of {level, text}
    "ctx": ("user",),  # the signed-in visitor: ctx.user (the user's record, or None) and ctx.can("perm")
    "page": ("component", "route", "title"),
    "request": ("params", "path", "query"),
}

#: The built-in of the signed-in visitor: a reserved name in templates — no
#: processor, page field or loop's item takes it (E0394).
CTX = "ctx"

#: The attributes of :class:`vuka.Context` that say who the visitor is: a
#: processor reading one is personal.
PERSONAL_ATTRS: tuple[str, ...] = ("visitor", "user")


@dataclass
class ProcessorSpec:
    name: str
    func: Any
    #: the fields a read may name; None: any (a dict); (): none
    fields: tuple[str, ...] | None
    personal: bool
    source: str  # module.qualname: the same function re-registering replaces itself
    where: str  # file:line
    #: each parameter's injected type (vuka.Context or a provided type), once planned
    slots: list[tuple[inspect.Parameter, Any]] = field(default_factory=list)

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name}
        if self.fields is not None:
            out["fields"] = list(self.fields)
        if self.personal:
            out["personal"] = True
        return out


#: Every processor, by its variable's name.
registry: dict[str, ProcessorSpec] = {}


def context_processor(func: Any = None, name: str | None = None, *, personal: bool | None = None) -> Any:
    """Declare a context processor: ``@vuka.context_processor``, ``@vuka.context_processor("name")``
    or ``@vuka.context_processor(name="…", personal=True)``.

    The variable is the function's name, else ``name``; names are app-wide.
    """
    if isinstance(func, str):  # @vuka.context_processor("name")
        return lambda f: context_processor(f, func, personal=personal)
    if func is None:
        return lambda f: context_processor(f, name, personal=personal)
    if not isinstance(func, types.FunctionType):
        raise VukaError(f"@vuka.context_processor on {func!r}: a processor is a plain function: def site(): …")
    code = func.__code__
    where = f"{Path(code.co_filename).name}:{code.co_firstlineno}"
    vname = name or func.__name__
    what = f"{where}: @vuka.context_processor on {func.__qualname__}"
    if not vname.isidentifier() or keyword.iskeyword(vname) or not vname.isascii():
        raise VukaError(f"{what}: {vname!r} isn't a template variable's name (letters, digits and _)")
    if vname == CTX:
        raise VukaError(
            f'{what}: ctx is the engine\'s template built-in, the signed-in visitor (ctx.user, ctx.can("perm")), '
            "so no processor takes its name (E0394); name the processor otherwise — templates read the "
            "signed-in user as ctx.user with no processor"
        )
    if vname in BUILTINS:
        raise VukaError(
            f"{what}: {vname} is a built-in variable ({', '.join(sorted(BUILTINS))}), which the engine gives; "
            'name the processor otherwise (@vuka.context_processor("name"))'
        )
    if inspect.isasyncgenfunction(func) or inspect.isgeneratorfunction(func):
        raise VukaError(f"{what}: it is a generator; a processor is a def or an async def returning its values")
    fields = _fields_of(func, what)
    takes_context = _takes_context(func)
    if personal is None:
        personal = takes_context and any(a in code.co_names for a in PERSONAL_ATTRS)
    source = f"{getattr(func, '__module__', '?')}.{func.__qualname__}"
    old = registry.get(vname)
    if old is not None and old.source != source:
        raise VukaError(f"{what}: the template variable {vname} is given by {old.source} ({old.where}) too")
    spec = ProcessorSpec(name=vname, func=func, fields=fields, personal=bool(personal), source=source, where=where)
    registry[vname] = spec
    func.__vuka_context__ = spec  # type: ignore[attr-defined]
    return func


def _fields_of(func: Any, what: str) -> tuple[str, ...] | None:
    """The fields of the processor's return annotation: a dataclass's, a
    TypedDict's; None for a dict, a Mapping or no annotation."""
    try:
        hints = typing.get_type_hints(func, include_extras=True)
    except Exception:  # noqa: BLE001 — an annotation that doesn't resolve is checked as written
        hints = getattr(func, "__annotations__", {})
    ret = hints.get("return", inspect.Signature.empty)
    if typing.get_origin(ret) is typing.Annotated:
        ret = typing.get_args(ret)[0]
    if ret is inspect.Signature.empty or ret is Any:
        return None
    if isinstance(ret, type) and dataclasses.is_dataclass(ret):
        return tuple(f.name for f in dataclasses.fields(ret))
    if typing.is_typeddict(ret):
        return tuple(typing.get_type_hints(ret))
    origin = typing.get_origin(ret) or ret
    if isinstance(origin, type) and issubclass(origin, Mapping):
        return None
    raise VukaError(
        f"{what}: it returns {getattr(ret, '__name__', ret)!s}; a processor returns a dataclass, "
        "a TypedDict (fields checked in templates) or a dict"
    )


def _takes_context(func: Any) -> bool:
    from ._di import Context, _strip

    try:
        hints = typing.get_type_hints(func)
    except Exception:  # noqa: BLE001
        return False
    return any(_strip(t) is Context for n, t in hints.items() if n != "return")


def variables(processors: Mapping[str, ProcessorSpec]) -> dict[str, tuple[str, ...] | None]:
    """Every variable a template may read: the built-ins and the processors', with their fields."""
    out: dict[str, tuple[str, ...] | None] = dict(BUILTINS)
    for n, p in processors.items():
        out[n] = p.fields
    return out


def manifest(processors: Mapping[str, ProcessorSpec]) -> list[dict[str, Any]]:
    """The manifest's ``context``: each processor's variable, sorted by name."""
    return [processors[n].manifest() for n in sorted(processors)]


# -- dependency injection ------------------------------------------------


def plan(graph: Any, processors: Mapping[str, ProcessorSpec]) -> None:
    """Each processor's parameters checked against the providers: each a
    provided type or vuka.Context, by annotation."""
    from ._di import Context, _hints, _strip

    for p in processors.values():
        owner = f"the context processor {p.name}"
        hints = _hints(p.func, p.where, owner)
        slots = []
        for prm in inspect.signature(p.func).parameters.values():
            tp = _strip(hints.get(prm.name, inspect.Parameter.empty))
            if prm.kind in (prm.VAR_POSITIONAL, prm.VAR_KEYWORD):
                raise VukaError(f"{p.where}: {owner} takes *{prm.name}: its parameters are services and vuka.Context")
            if tp is Context or (isinstance(tp, type) and tp in graph.providers):
                slots.append((prm, tp))
                continue
            if prm.default is not prm.empty:
                continue
            if tp is inspect.Parameter.empty:
                raise VukaError(
                    f"{p.where}: {owner}'s parameter {prm.name} has no annotation; a processor's parameters are "
                    "provided services and vuka.Context, by annotation"
                )
            raise VukaError(f"{p.where}: {owner}'s parameter {prm.name}: {graph._missing(tp)}")
        if not _aio.is_async(p.func):
            graph._check_sync_handler(p.where, owner, slots)
        p.slots = slots


# -- calls -----------------------------------------------------------------


def call(spec: ProcessorSpec, container: Any, ctx: Any) -> dict[str, Any] | concurrent.futures.Future[dict[str, Any]]:
    """The context call's result: the processor run with its services and
    the call's Context (on the event loop for an ``async def``: a future)."""
    from ._di import CallScope

    if _aio.is_async(spec.func):

        async def run() -> dict[str, Any]:
            scope = CallScope(ctx)
            try:
                kw = {prm.name: await container._aresolve(tp, scope) for prm, tp in spec.slots}
                out = await spec.func(**kw)
            except BaseException as e:
                await scope.aclose(e)
                raise
            await scope.aclose(None)
            return {"values": values_of(spec, out)}

        return _aio.submit(run())
    scope = CallScope(ctx)
    try:
        kw = {prm.name: container._resolve(tp, scope) for prm, tp in spec.slots}
        out = spec.func(**kw)
    except BaseException as e:
        scope.close(e)
        raise
    scope.close(None)
    return {"values": values_of(spec, out)}


def values_of(spec: ProcessorSpec, out: Any) -> dict[str, Any]:
    """What a processor returned as the variable's values: an object of its fields."""
    from ._live import to_json

    what = f"the context processor {spec.name} ({spec.where})"
    if dataclasses.is_dataclass(out) and not isinstance(out, type):
        out = {f.name: getattr(out, f.name) for f in dataclasses.fields(out)}
    if not isinstance(out, Mapping):
        raise UserError(f"{what} returned {type(out).__name__} {out!r}: return a dataclass or a dict", where=spec.where)
    if spec.fields is not None:
        for k in out:
            if k not in spec.fields:
                raise UserError(
                    f"{what} returned the field {k!r}, which its type doesn't declare ({', '.join(spec.fields)})",
                    where=spec.where,
                )
    try:
        return to_json(dict(out), what)
    except UserError as e:
        raise UserError(e.message, where=spec.where) from None


# -- refresh -----------------------------------------------------------------

#: The names refresh() collected in the call being served; None outside a handler.
_sink: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("vuka_refresh", default=None)


def refresh(*names: str) -> None:
    """Run the processors of the variables ``names`` again for the render after this call.

    Called in a page's event, ``info`` or ``update`` handler — after an
    event changed what a processor computes (an item added to the cart):
    the page's spots showing the variables change in the event's reply.
    In ``mount`` it is a no-op (the page's first render runs every
    processor it reads). A name no processor gives is an error.
    """
    sink = _sink.get()
    if sink is None:
        raise VukaError("vuka.refresh is called in a page's handler (an event, info or update)")
    for n in names:
        if not isinstance(n, str):
            raise TypeError(f"vuka.refresh: a variable's name is a string, not {n!r}")
        if n not in registry:
            if n in BUILTINS:
                raise VukaError(f"vuka.refresh({n!r}): {n} is a built-in variable, which the engine keeps current")
            raise VukaError(f"vuka.refresh({n!r}): no context processor gives {n}{did_you_mean(n, registry)}")
        if n not in sink:
            sink.append(n)


def begin() -> contextvars.Token[list[str] | None]:
    """Start collecting refresh() calls for the call about to run."""
    return _sink.set([])


def end(token: contextvars.Token[list[str] | None]) -> list[str]:
    """The names refresh() collected since begin()."""
    names = _sink.get() or []
    _sink.reset(token)
    return names


def unknown(name: Any, processors: Mapping[str, ProcessorSpec]) -> HandlerError:
    return HandlerError("unknown_context", f"no context processor {name!r}{did_you_mean(str(name), processors)}")
