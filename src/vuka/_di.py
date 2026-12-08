"""Dependency injection: ``@vuka.provide``, ``vuka.Context``, ``vuka.override``.

One typed container. A provider is a function annotated with the type it
gives (``def billing(db: Database) -> Billing``); its parameters are its
dependencies, by annotation. A handler parameter (``mount``, ``update``,
``info``, an event) whose annotation is a provided type or
:class:`Context` is injected; every other parameter is a wire argument,
mapped in order as before.

The pieces:

- :data:`registry` — every ``@vuka.provide`` in the process, by type. A
  provider re-registering from the same module and qualname replaces its
  old self (the dev loop's re-imports); two different functions providing
  one type is a startup error. The dev loop forgets the providers of the
  modules it re-imports and restores the registry when a rebuild fails.
- :class:`Graph` — the registry checked at startup (``load_app``, the
  compile step): every dependency provided, no cycles, no shorter-lived
  value held by a longer-lived one, every handler's injected parameters
  provided. It caches each handler's call plan.
- :class:`Container` — a graph's built values: singletons (one per
  process), worker values (one per thread, keyed by
  ``threading.get_ident()``) and the teardown list in construction order.
  A value being built is claimed with a future its other askers wait on —
  a worker thread blocking on it, a coroutine awaiting it — so no thread
  holds a lock while a constructor runs. A rebuilt app's container adopts
  the values whose providers didn't change and tears the others down.
- :class:`override` — test replacements, looked up before the container.

**Async providers** (``async def``, or an async generator for one with
teardown) are built on the event loop (``vuka._aio``). An ``async def``
handler resolves its services there, awaiting each (:meth:`Container.acall`);
a plain handler resolves them on its worker thread, which waits for an
async singleton or worker value the one time it is built. A plain handler
depending — through any chain — on an async ``scope="call"`` provider
would block its worker on every call, so it is a startup error. Async
teardowns run on the loop, in the one reverse construction order with the
sync ones.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import enum
import functools
import inspect
import os
import sys
import threading
import types
import typing
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    AsyncIterator,
    Callable,
    Collection,
    Generator,
    Iterable,
    Iterator,
    Mapping,
)
from dataclasses import dataclass, field
from typing import Annotated, Any

from . import _aio, _flash, _live
from ._errors import VukaError, did_you_mean
from ._visitor import Visitor, visitor_of

#: A provider's lifetimes, shortest first.
SCOPES = ("call", "worker", "singleton")
_RANK = {s: i for i, s in enumerate(SCOPES)}

_NONE = object()

#: Annotations a page converts JSON into: never dependencies.
_WIRE_BASES: tuple[type, ...] = (str, int, float, bool, bytes, list, tuple, dict, set, frozenset, enum.Enum)


@dataclass(frozen=True)
class Context:
    """The call being served: inject it by annotating a parameter ``vuka.Context``.

    ``session`` is the page's live session id, ``url`` its URL and
    ``params`` its path parameters (as the engine sent them for this call;
    absent ones are ``None`` / empty). ``call`` is ``"mount"``, ``"event"``,
    ``"info"``, ``"update"``, ``"change"`` (``on_change``), ``"load"`` (a deferred group's loader) or, in a
    context processor, ``"context"`` (no ``session``: a processor runs for a render, not an instance); ``event``
    the event's name on an event call,
    else ``None``. ``dev`` is whether the app runs in development.

    ``visitor`` is the browser the call is for (:class:`vuka.Visitor`):
    its session's id and values, which ``mount``, events and ``update``
    write by changing it (``ctx.visitor["cart"] = 3``). ``user`` is the
    signed-in user, ``ctx.visitor.user``, as the app's ``@vuka.users``
    loader returned it; ``None`` for an anonymous visitor.

    A handler and a ``scope="call"`` provider may take it; a singleton or
    worker provider taking it (directly, or through a call-scoped
    dependency) is a startup error.
    """

    session: str | None = None
    url: str | None = None
    params: Mapping[str, Any] = field(default_factory=dict)
    call: str = "mount"
    event: str | None = None
    dev: bool = False
    visitor: Visitor = field(default_factory=Visitor, compare=False)
    _files: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def uploads(self, name: str) -> list[Any]:
        """The completed files of the upload field ``name`` on an event call
        (``vuka.UploadedFile``, each ``.read()``, ``.open()``, ``.chunks()``);
        ``[]`` when it holds none. A file read in an event that succeeds is
        consumed: the next event no longer has it."""
        return list(self._files.get(name, ()))

    def flash(self, text: str, level: str = "info") -> None:
        """Add a message for the visitor: :func:`vuka.flash`."""
        _flash.flash(text, level)

    @property
    def user(self) -> Any:
        """The signed-in user, as the ``@vuka.users`` loader returned it; None for anonymous."""
        return self.visitor.user


def context_of(
    call: str, params: Mapping[str, Any], event: str | None = None, *, dev: bool = False, read: Any = None
) -> Context:
    """The Context of one engine call, from what its params carry; ``read``
    is the engine's read_upload, which an event's files read with."""
    from ._uploads import files_of

    session, url, path = params.get("session"), params.get("url"), params.get("params")
    return Context(
        session=session if isinstance(session, str) else None,
        url=url if isinstance(url, str) else None,
        params=dict(path) if isinstance(path, dict) else {},
        call=call,
        event=event,
        dev=dev,
        visitor=visitor_of(params, call),
        _files=files_of(params, read) if call == "event" else {},
    )


def _strip(tp: Any) -> Any:
    if typing.get_origin(tp) is Annotated:
        return typing.get_args(tp)[0]
    return tp


def maybe_injected(tp: Any) -> bool:
    """Whether a parameter annotation may name a dependency: ``vuka.Context``
    or a class that isn't a scalar, a container or an enum. (A dataclass
    may be either: it is injected when provided, else a wire argument.)"""
    tp = _strip(tp)
    if tp is Context:
        return True
    return isinstance(tp, type) and tp not in (object, Any) and not issubclass(tp, _WIRE_BASES)


def _dependency_only(tp: Any) -> bool:
    """A class nothing converts JSON into: unprovided, it's a missing dependency."""
    return maybe_injected(tp) and not dataclasses.is_dataclass(_strip(tp))


def _tname(tp: Any) -> str:
    return getattr(tp, "__name__", None) or repr(tp)


def _where(file: str, line: int | None) -> str:
    try:
        shown = os.path.relpath(file)
    except ValueError:
        shown = file
    return f"{shown}:{line}" if line else shown


def _hints(func: Any, where: str, what: str) -> dict[str, Any]:
    try:
        return typing.get_type_hints(func, include_extras=True)
    except Exception as e:  # noqa: BLE001 — an annotation that doesn't evaluate
        raise VukaError(f"{where}: {what}: its annotations don't evaluate: {e}") from e


def _shape(func: Any) -> inspect.Signature:
    """The signature's parameters, annotations left unevaluated where the Python allows."""
    try:
        import annotationlib  # type: ignore[import-not-found]  # Python 3.14+
    except ImportError:
        return inspect.signature(func)
    return inspect.signature(func, annotation_format=annotationlib.Format.FORWARDREF)


def _return_annotation(func: Any) -> Any:
    """The return annotation alone, evaluated: the parameters' may name
    classes defined further down the module (they are read at startup)."""
    try:
        import annotationlib  # type: ignore[import-not-found]  # Python 3.14+
    except ImportError:
        ann = func.__annotations__.get("return", _NONE)
    else:
        fmt = annotationlib.Format.FORWARDREF
        ann = annotationlib.get_annotations(func, format=fmt).get("return", _NONE)
        if isinstance(ann, annotationlib.ForwardRef):
            ann = ann.__forward_arg__
    if isinstance(ann, str):
        ann = eval(ann, func.__globals__)  # noqa: S307 — what typing.get_type_hints does
    return ann


# -- providers ---------------------------------------------------------------


@dataclass(eq=False)
class Provider:
    func: Callable[..., Any]
    type: type
    scope: str
    eager: bool
    #: a generator (sync or async) yielding its value, with teardown after
    generator: bool
    module: str
    qualname: str
    file: str
    line: int
    #: an ``async def`` (or async generator): built on the event loop
    asynchronous: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return (self.module, self.qualname)

    def where(self) -> str:
        return _where(self.file, self.line)

    def label(self) -> str:
        return f"{self.qualname} ({self.where()})"


class Registry:
    """Every ``@vuka.provide`` in the process, by the type it provides."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.by_type: dict[type, Provider] = {}

    def add(self, p: Provider) -> None:
        with self._lock:
            old = self.by_type.get(p.type)
            if old is not None and old.key != p.key:
                raise VukaError(
                    f"{p.where()}: {p.qualname} provides {_tname(p.type)}, which {old.label()} provides already; "
                    "a type has one provider (override it in tests with vuka.override)"
                )
            # the same function re-registered (a re-import), maybe with a new return type
            for t, q in list(self.by_type.items()):
                if q.key == p.key and t is not p.type:
                    del self.by_type[t]
            self.by_type[p.type] = p

    def forget(self, modules: Collection[str]) -> None:
        """Drop the providers of ``modules``: they are about to be imported again."""
        mods = set(modules)
        with self._lock:
            for t, p in list(self.by_type.items()):
                if p.module in mods:
                    del self.by_type[t]

    def snapshot(self) -> dict[type, Provider]:
        with self._lock:
            return dict(self.by_type)

    def restore(self, snap: Mapping[type, Provider]) -> None:
        with self._lock:
            self.by_type = dict(snap)


registry = Registry()


def provide(func: Any = None, *, scope: str = "singleton", eager: bool = False) -> Any:
    """Declare a provider: ``@vuka.provide`` or ``@vuka.provide(scope=…, eager=…)``.

    The function's return annotation names the type it provides; its
    parameters are its dependencies, each annotated with a provided type or
    :class:`vuka.Context`::

        @vuka.provide
        def database() -> Database: ...

        @vuka.provide
        def billing(db: Database) -> Billing: ...

    ``scope`` is ``"singleton"`` (default: one per process, built on first
    use, shared by every worker thread — so it must be thread-safe),
    ``"worker"`` (one per worker thread) or ``"call"`` (one per mount,
    event, info or update call; may take ``vuka.Context``). ``eager=True``
    builds a singleton at startup even if nothing asks for it.

    A generator provider (``yield value``) gets its teardown: the code after
    ``yield`` runs when its call ends (call scope; a failing call raises its
    exception at the ``yield``) or at shutdown (worker and singleton
    values, in reverse construction order). Annotate it with the value's
    type or ``Iterator[T]``.

    A provider may be an ``async def`` (an async generator, ``AsyncIterator[T]``,
    for teardown): it is built and torn down on the event loop. A plain
    handler may depend on an async singleton or worker value (built once),
    not on an async ``scope="call"`` one — that is a startup error.
    """
    if func is None:
        return lambda f: provide(f, scope=scope, eager=eager)
    name = getattr(func, "__qualname__", repr(func))
    code = getattr(func, "__code__", None)
    where = _where(code.co_filename, code.co_firstlineno) if code is not None else name
    shape = f"def {getattr(func, '__name__', 'name')}(deps…) -> Type"
    if not isinstance(func, types.FunctionType):
        raise VukaError(f"{where}: @vuka.provide on {name}: a provider is a plain function: {shape}")
    if scope not in SCOPES:
        raise VukaError(
            f"{where}: @vuka.provide on {name}: scope is "
            f'"singleton", "worker" or "call", not {scope!r}{did_you_mean(str(scope), SCOPES)}'
        )
    if eager and scope != "singleton":
        raise VukaError(
            f'{where}: @vuka.provide on {name}: eager=True builds a singleton at startup; not scope="{scope}"'
        )
    for p in _shape(func).parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            raise VukaError(
                f"{where}: @vuka.provide on {name}: *{p.name} has no type to inject; "
                f"a provider's parameters are its dependencies: {shape}"
            )
    asynchronous = _aio.is_async(func)
    generator = inspect.isgeneratorfunction(func) or inspect.isasyncgenfunction(func)
    try:
        ret = _return_annotation(func)
    except Exception as e:  # noqa: BLE001 — an annotation that doesn't evaluate
        raise VukaError(f"{where}: @vuka.provide on {name}: its return annotation doesn't evaluate: {e}") from e
    if ret is _NONE:
        raise VukaError(f"{where}: @vuka.provide on {name}: no return annotation; it names the type provided: {shape}")
    ret = _strip(ret)
    iterables = (AsyncIterator, AsyncGenerator, AsyncIterable) if asynchronous else (Iterator, Generator, Iterable)
    if generator and typing.get_origin(ret) in iterables and typing.get_args(ret):
        ret = typing.get_args(ret)[0]
    if (
        not isinstance(ret, type)
        or ret is Context
        or ret is object
        or ret is type(None)
        or issubclass(ret, _WIRE_BASES)
    ):
        raise VukaError(
            f"{where}: @vuka.provide on {name}: it provides {_tname(ret)}; a provided type is a class of the app's "
            "(str, int, list, … are page arguments, never injected)"
        )
    registry.add(
        Provider(
            func=func,
            type=ret,
            scope=scope,
            eager=eager,
            generator=generator,
            module=func.__module__,
            qualname=func.__qualname__,
            file=code.co_filename,
            line=code.co_firstlineno,
            asynchronous=asynchronous,
        )
    )
    return func


# -- the checked graph -------------------------------------------------------


@dataclass
class Plan:
    """How to call one handler: each parameter injected (``inject`` is its
    type) or a wire argument (None); ``event`` the wire parameters for
    coercion, on an event."""

    func: Any
    slots: list[tuple[inspect.Parameter, Any]]
    event: _live.EventSpec | None


class Graph:
    """The providers of one build, checked; and the handlers' call plans."""

    def __init__(self, providers: Mapping[type, Provider]):
        self.providers: dict[type, Provider] = dict(providers)
        #: a provider's dependencies: (parameter, type or Context), in signature order
        self.deps: dict[Provider, list[tuple[inspect.Parameter, Any]]] = {}
        #: every type a provider's value is built from, its own included
        self.closure: dict[Provider, frozenset[Any]] = {}
        self.plans: dict[tuple[type, Any], Plan] = {}
        self._plock = threading.Lock()
        for p in self.providers.values():
            self.deps[p] = self._deps_of(p)
        self._check_cycles()
        for p in self.providers.values():
            self._closure_of(p)

    @classmethod
    def build(cls, components: Mapping[str, _live.ComponentSpec] | Iterable[_live.ComponentSpec] = ()) -> Graph:
        """The registry's providers checked, and every component's handlers planned."""
        g = cls(registry.snapshot())
        specs = components.values() if isinstance(components, Mapping) else components
        for spec in specs:
            for name in ("mount", "update", "info", "presence_diff", "on_change"):
                if getattr(spec, f"has_{name}"):
                    g.plan(spec, spec.method(name))
            for ev in spec.events.values():
                g.plan(spec, ev.func)
            for ld in spec.loaders.values():
                g.plan(spec, ld.func)
            for c in spec.computed.values():
                g.plan(spec, c.func)
        return g

    def _missing(self, tp: Any) -> str:
        names = {_tname(t): t for t in self.providers}
        return (
            f"{_tname(tp)} isn't a provided type{did_you_mean(_tname(tp), names)}; "
            f"declare one: @vuka.provide def …() -> {_tname(tp)}"
        )

    def _deps_of(self, p: Provider) -> list[tuple[inspect.Parameter, Any]]:
        hints = _hints(p.func, p.where(), f"the provider {p.qualname}")
        out = []
        for prm in inspect.signature(p.func).parameters.values():
            if prm.name not in hints:
                raise VukaError(
                    f"{p.where()}: the provider {p.qualname}'s parameter {prm.name} has no annotation; "
                    "a provider's parameters are its dependencies, each a provided type or vuka.Context"
                )
            tp = _strip(hints[prm.name])
            if tp is Context:
                if p.scope != "call":
                    raise VukaError(
                        f"{p.where()}: the provider {p.qualname} is {_scope_name(p.scope)} but takes vuka.Context, "
                        'which exists for one call: make it scope="call"'
                    )
            elif tp not in self.providers:
                raise VukaError(f"{p.where()}: the provider {p.qualname}'s parameter {prm.name}: {self._missing(tp)}")
            else:
                d = self.providers[tp]
                if _RANK[d.scope] < _RANK[p.scope]:
                    why = (
                        " (it may take vuka.Context, which exists for one call)"
                        if d.scope == "call"
                        else " (one per worker thread)"
                    )
                    raise VukaError(
                        f"{p.where()}: the provider {p.qualname} is {_scope_name(p.scope)} but depends on "
                        f"{_tname(tp)}, which {d.label()} provides {_scope_name(d.scope)}{why}; "
                        "a value can't hold one that lives shorter"
                    )
            out.append((prm, tp))
        return out

    def _check_cycles(self) -> None:
        state: dict[Provider, int] = {}  # 1: on the path, 2: done

        def visit(p: Provider, path: list[Provider]) -> None:
            if state.get(p) == 2:
                return
            if state.get(p) == 1:
                ring = path[path.index(p) :] + [p]
                chain = " → ".join(_tname(q.type) for q in ring)
                raise VukaError(
                    f"{p.where()}: a dependency cycle: {chain} "
                    f"({', '.join(q.label() for q in ring[:-1])}); a provider can't need itself"
                )
            state[p] = 1
            for _, tp in self.deps[p]:
                if tp is not Context:
                    visit(self.providers[tp], [*path, p])
            state[p] = 2

        for p in self.providers.values():
            visit(p, [])

    def _closure_of(self, p: Provider) -> frozenset[Any]:
        got = self.closure.get(p)
        if got is None:
            out = {p.type}
            for _, tp in self.deps[p]:
                if tp is not Context:
                    out |= self._closure_of(self.providers[tp])
            got = self.closure[p] = frozenset(out)
        return got

    # -- handlers ----------------------------------------------------------

    def plan(self, spec: _live.ComponentSpec, func: Any) -> Plan:
        """The call plan of one of ``spec``'s handlers, checked once and cached."""
        key = (spec.cls, func)
        got = self.plans.get(key)
        if got is not None:
            return got
        with self._plock:
            got = self.plans.get(key)
            if got is None:
                got = self.plans[key] = self._plan(spec, func)
            return got

    def _plan(self, spec: _live.ComponentSpec, func: Any) -> Plan:
        name = func.__name__
        where = _where(func.__code__.co_filename, func.__code__.co_firstlineno)
        owner = f"{spec.name}.{name}"
        hints = _hints(func, where, owner)
        slots: list[tuple[inspect.Parameter, Any]] = []
        wire: list[inspect.Parameter] = []
        for prm in list(inspect.signature(func).parameters.values())[1:]:
            tp = _strip(hints.get(prm.name, Any))
            if tp is Context or (isinstance(tp, type) and tp in self.providers):
                slots.append((prm, tp))
                continue
            if _dependency_only(tp):
                raise VukaError(f"{where}: {owner}'s parameter {prm.name}: {self._missing(tp)}")
            slots.append((prm, None))
            wire.append(prm)
        if not _aio.is_async(func):
            self._check_sync_handler(where, owner, slots)
        hook = {
            "mount": "mount(self)",
            "update": "update(self)",
            "info": "info(self, topic, data)",
            "presence_diff": "presence_diff(self, topic, joins, leaves)",
            "on_change": "on_change(self, changed)",
        }.get(name)
        if hasattr(func, "__vuka_loads__"):
            hook, name = f"{name}(self) (a loader takes no arguments from the page)", "load"
        if hook is not None:
            n = {"info": 2, "presence_diff": 3, "on_change": 1}.get(name, 0)
            positional = [p for p in wire if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
            required = [p for p in positional if p.default is p.empty]
            variadic = any(p.kind == p.VAR_POSITIONAL for p in wire)
            kwonly = [p for p in wire if p.kind == p.KEYWORD_ONLY and p.default is p.empty]
            if len(required) > n or kwonly or (len(positional) < n and not variadic):
                raise VukaError(
                    f"{where}: {owner} has the wrong parameters: it is called as {hook}, "
                    "plus any provided services and vuka.Context"
                )
            return Plan(func, slots, None)
        ev = spec.events.get(name) or spec.computed.get(name)
        params = [p for p in ev.params if p.name in {w.name for w in wire}] if ev is not None else []
        return Plan(func, slots, _live.EventSpec(name, func, params))

    def _check_sync_handler(self, where: str, owner: str, slots: list[tuple[inspect.Parameter, Any]]) -> None:
        """A plain handler can't depend on an async call-scoped value: it would
        block its worker thread on the event loop on every call."""
        for prm, tp in slots:
            if tp is None or tp is Context:
                continue
            root = self.providers[tp]
            for t in sorted(self.closure[root], key=_tname):
                q = self.providers[t]
                if q.scope == "call" and q.asynchronous:
                    via = "" if q is root else f" (through {_tname(tp)})"
                    raise VukaError(
                        f"{where}: {owner} is a plain def but its parameter {prm.name} needs {_tname(t)}{via}, "
                        f'which {q.label()} builds with async def for every call (scope="call"); a plain handler '
                        "would block its worker on the event loop each call: make the handler async def, "
                        "or the provider a plain def"
                    )


def _scope_name(scope: str) -> str:
    return {"singleton": "a singleton", "worker": 'scope="worker"', "call": 'scope="call"'}[scope]


# -- overrides -----------------------------------------------------------------


class _Overrides:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stacks: dict[Any, list[tuple[object, Callable[[], Any]]]] = {}
        #: the overridden types, for the cheap "any override here?" check
        self.types: frozenset[Any] = frozenset()

    def push(self, tp: Any, get: Callable[[], Any]) -> object:
        token = object()
        with self._lock:
            self._stacks.setdefault(tp, []).append((token, get))
            self.types = frozenset(self._stacks)
        return token

    def pop(self, tp: Any, token: object) -> None:
        with self._lock:
            stack = self._stacks.get(tp, [])
            stack[:] = [e for e in stack if e[0] is not token]
            if not stack:
                self._stacks.pop(tp, None)
            self.types = frozenset(self._stacks)

    def lookup(self, tp: Any) -> Callable[[], Any] | None:
        stack = self._stacks.get(tp)
        return stack[-1][1] if stack else None


overrides = _Overrides()


class override:
    """Replace a provided type for a block or a test: ``vuka.override(Type, value_or_factory)``.

    ::

        with vuka.override(Billing, FakeBilling()):
            ...

        @vuka.override(Billing, FakeBilling)
        def test_pay(): ...

    An override is looked up before the container, so it wins over a
    singleton already built (which comes back when the override ends) and
    reaches every resolution in the process, the worker thread's included.
    Overrides nest, the innermost winning. ``value_or_factory`` is the value
    itself, or a zero-argument callable called on each resolution (a
    callable that is an instance of ``Type`` is the value). A singleton or
    worker value built from an overridden type is built afresh per call
    while the override lasts, so the fake never sticks in the container.
    Overriding a type no provider gives is an error.
    """

    def __init__(self, tp: Any, value_or_factory: Any):
        self.type = tp
        self.value = value_or_factory
        self._tokens: list[object] = []

    def _getter(self) -> Callable[[], Any]:
        v = self.value
        try:
            is_value = isinstance(v, self.type)
        except TypeError:
            is_value = False
        if callable(v) and not is_value:
            return v
        return lambda: v

    def __enter__(self) -> Any:
        known = registry.snapshot()
        if self.type not in known:
            names = [_tname(t) for t in known]
            raise VukaError(
                f"vuka.override({_tname(self.type)}): {_tname(self.type)} isn't a provided type"
                f"{did_you_mean(_tname(self.type), names)}"
            )
        self._tokens.append(overrides.push(self.type, self._getter()))
        return self.value

    def __exit__(self, *exc: object) -> None:
        overrides.pop(self.type, self._tokens.pop())

    def __call__(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with override(self.type, self.value):
                return fn(*args, **kwargs)

        return wrapper


# -- the container -----------------------------------------------------------

#: a built value's key: (provider, None for a singleton, else the thread's ident)
_Key = tuple[Provider, "int | None"]


#: a generator provider's live generator: sync, or async (torn down on the loop)
_Gen = Generator[Any, Any, Any] | AsyncGenerator[Any, Any]


class CallScope:
    """One call's values: call-scoped ones and their teardowns."""

    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.values: dict[Provider, Any] = {}
        self.gens: list[tuple[Provider, _Gen]] = []

    def close(self, exc: BaseException | None) -> None:
        """Tear the call's values down, last built first. With the call's
        exception, each generator gets it at its ``yield``; without, the
        first teardown error raises once all have run. (An async generator's
        teardown runs on the event loop, waited for.)"""
        first: BaseException | None = None
        for p, gen in reversed(self.gens):
            try:
                if isinstance(gen, Generator):
                    _finish(p, gen, exc)
                else:
                    _aio.run(_afinish(p, gen, exc))
            except Exception as e:  # noqa: BLE001
                first = self._failed(p, e, exc, first)
        self.gens.clear()
        if first is not None:
            raise first

    async def aclose(self, exc: BaseException | None) -> None:
        """:meth:`close` on the event loop: async teardowns awaited."""
        first: BaseException | None = None
        for p, gen in reversed(self.gens):
            try:
                if isinstance(gen, Generator):
                    _finish(p, gen, exc)
                else:
                    await _afinish(p, gen, exc)
            except Exception as e:  # noqa: BLE001
                first = self._failed(p, e, exc, first)
        self.gens.clear()
        if first is not None:
            raise first

    @staticmethod
    def _failed(
        p: Provider, e: Exception, exc: BaseException | None, first: BaseException | None
    ) -> BaseException | None:
        if exc is None and first is None:
            return e
        print(f"vuka: tearing down {p.label()}: {type(e).__name__}: {e}", file=sys.stderr)
        return first


def _finish(p: Provider, gen: Generator[Any, Any, Any], exc: BaseException | None) -> None:
    try:
        if exc is None:
            next(gen)
        else:
            gen.throw(exc)
    except StopIteration:
        return
    except BaseException as e:
        if e is exc:
            return
        raise
    gen.close()
    raise VukaError(f"{p.where()}: the provider {p.qualname} yielded twice; a provider yields its value once")


async def _afinish(p: Provider, gen: AsyncGenerator[Any, Any], exc: BaseException | None) -> None:
    try:
        if exc is None:
            await gen.__anext__()
        else:
            await gen.athrow(exc)
    except StopAsyncIteration:
        return
    except BaseException as e:
        if e is exc:
            return
        raise
    await gen.aclose()
    raise VukaError(f"{p.where()}: the provider {p.qualname} yielded twice; a provider yields its value once")


class Container:
    """A graph's built values; see the module docstring."""

    def __init__(self, graph: Graph, *, previous: Container | None = None):
        self.graph = graph
        self._lock = threading.Lock()
        self._values: dict[_Key, Any] = {}
        #: the values being built, each with the future its other askers wait on
        self._building: dict[_Key, concurrent.futures.Future[Any]] = {}
        #: built values in construction order, for teardown: (provider, key, generator or None)
        self._built: list[tuple[Provider, _Key, _Gen | None]] = []
        if previous is not None:
            self._adopt(previous)

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Build the eager singletons not built yet."""
        for p in self.graph.providers.values():
            if p.eager and not (self.graph.closure[p] & overrides.types):
                self._resolve(p.type, None)

    def close(self) -> None:
        """Tear every worker and singleton value down, last built first."""
        with self._lock:
            built, self._built = self._built, []
            self._values.clear()
        _teardown(built)

    def _adopt(self, old: Container) -> None:
        """Take over ``old``'s values whose providers (and theirs) are unchanged;
        tear the rest down, last built first."""
        with old._lock:
            built, old._built = old._built, []
            values, old._values = old._values, {}
        leftover = []
        for p, key, gen in built:
            ok = self.graph.providers.get(p.type) is p
            if ok:
                for _, tp in self.graph.deps[p]:
                    d = self.graph.providers[tp]
                    if (d, None if d.scope == "singleton" else key[1]) not in self._values:
                        ok = False
                        break
            if ok:
                self._values[key] = values[key]
                self._built.append((p, key, gen))
            else:
                leftover.append((p, key, gen))
        _teardown(leftover)

    # -- calls ---------------------------------------------------------------

    def call(self, spec: _live.ComponentSpec, inst: Any, func: Any, ctx: Context, args: Iterable[Any] = ()) -> Any:
        """Run one of ``spec``'s handlers on ``inst``: the wire ``args`` coerced
        (on an event) and mapped in order, the rest injected."""
        plan = self.graph.plan(spec, func)
        scope = CallScope(ctx)
        try:
            wire = _wire(spec, plan, args)
            injected = {i: self._resolve(tp, scope) for i, tp in _injected(plan)}
            pos, kw = _bind(plan, inst, wire, injected)
            result = func(*pos, **kw)
        except BaseException as e:
            scope.close(e)
            raise
        scope.close(None)
        return result

    async def acall(
        self, spec: _live.ComponentSpec, inst: Any, func: Any, ctx: Context, args: Iterable[Any] = ()
    ) -> Any:
        """:meth:`call` on the event loop: services awaited, the handler awaited."""
        plan = self.graph.plan(spec, func)
        scope = CallScope(ctx)
        try:
            wire = _wire(spec, plan, args)
            injected = {i: await self._aresolve(tp, scope) for i, tp in _injected(plan)}
            pos, kw = _bind(plan, inst, wire, injected)
            result = func(*pos, **kw)
            if inspect.isawaitable(result):
                result = await result
        except BaseException as e:
            await scope.aclose(e)
            raise
        await scope.aclose(None)
        return result

    def _provider(self, tp: Any) -> Provider:
        p = self.graph.providers.get(tp)
        if p is None:
            raise VukaError(self.graph._missing(tp))
        return p

    def _per_call(self, p: Provider, scope: CallScope | None) -> bool:
        """Whether ``p``'s value lives in the call: call-scoped, or built from an overridden type."""
        return scope is not None and (p.scope == "call" or bool(self.graph.closure[p] & overrides.types))

    @staticmethod
    def _key(p: Provider) -> _Key:
        return (p, None if p.scope == "singleton" else threading.get_ident())

    def _resolve(self, tp: Any, scope: CallScope | None) -> Any:
        """``tp``'s value for code on a thread that may wait (not the event loop's)."""
        if tp is Context:
            if scope is None:
                raise VukaError("vuka.Context exists only during a call")
            return scope.ctx
        get = overrides.lookup(tp)
        if get is not None:
            return get()
        p = self._provider(tp)
        if self._per_call(p, scope):
            assert scope is not None
            v = scope.values.get(p, _NONE)
            if v is _NONE:
                v, gen = self._make(p, scope)
                scope.values[p] = v
                if gen is not None:
                    scope.gens.append((p, gen))
            return v
        key = self._key(p)
        v = self._values.get(key, _NONE)
        if v is not _NONE:
            return v
        v, fut, owner = self._claim(key)
        if v is not _NONE:
            return v
        if not owner:
            return fut.result()  # another thread, or the loop, is building it
        try:
            v, gen = self._make(p, scope)
        except BaseException as e:
            self._failed(key, fut, e)
            raise
        self._store(p, key, v, gen, fut)
        return v

    async def _aresolve(self, tp: Any, scope: CallScope | None) -> Any:
        """``tp``'s value on the event loop: what is built elsewhere is awaited, never waited on."""
        if tp is Context:
            if scope is None:
                raise VukaError("vuka.Context exists only during a call")
            return scope.ctx
        get = overrides.lookup(tp)
        if get is not None:
            return get()
        p = self._provider(tp)
        if self._per_call(p, scope):
            assert scope is not None
            v = scope.values.get(p, _NONE)
            if v is _NONE:
                v, gen = await self._amake(p, scope)
                if p in scope.values:  # another task of the call built it meanwhile: keep the first
                    if gen is not None:
                        scope.gens.append((p, gen))
                    return scope.values[p]
                scope.values[p] = v
                if gen is not None:
                    scope.gens.append((p, gen))
            return v
        key = self._key(p)
        v = self._values.get(key, _NONE)
        if v is not _NONE:
            return v
        v, fut, owner = self._claim(key)
        if v is not _NONE:
            return v
        if not owner:
            # shielded: a cancelled asker must not cancel the build the others wait for
            return await asyncio.shield(asyncio.wrap_future(fut))
        try:
            v, gen = await self._amake(p, scope)
        except BaseException as e:
            self._failed(key, fut, e)
            raise
        self._store(p, key, v, gen, fut)
        return v

    def _claim(self, key: _Key) -> tuple[Any, concurrent.futures.Future[Any] | None, bool]:
        """(value, None, False) when built; else the build's future, and
        whether the caller owns the build (it claimed it now)."""
        with self._lock:
            v = self._values.get(key, _NONE)
            if v is not _NONE:
                return v, None, False
            fut = self._building.get(key)
            if fut is not None:
                return _NONE, fut, False
            fut = self._building[key] = concurrent.futures.Future()
            return _NONE, fut, True

    def _store(
        self, p: Provider, key: _Key, v: Any, gen: _Gen | None, fut: concurrent.futures.Future[Any] | None
    ) -> None:
        with self._lock:
            self._values[key] = v
            self._built.append((p, key, gen))
            self._building.pop(key, None)
        if fut is not None:
            fut.set_result(v)

    def _failed(self, key: _Key, fut: concurrent.futures.Future[Any], e: BaseException) -> None:
        with self._lock:
            self._building.pop(key, None)
        fut.set_exception(e)

    def _make(self, p: Provider, scope: CallScope | None) -> tuple[Any, _Gen | None]:
        """``p``'s value from a thread that may wait: an async provider's built on the loop."""
        if p.asynchronous:
            return _aio.run(self._amake(p, scope))
        pos: list[Any] = []
        kw: dict[str, Any] = {}
        for prm, tp in self.graph.deps[p]:
            v = self._resolve(tp, scope)
            if prm.kind == prm.KEYWORD_ONLY:
                kw[prm.name] = v
            else:
                pos.append(v)
        return _construct(p, pos, kw)

    async def _amake(self, p: Provider, scope: CallScope | None) -> tuple[Any, _Gen | None]:
        pos: list[Any] = []
        kw: dict[str, Any] = {}
        for prm, tp in self.graph.deps[p]:
            v = await self._aresolve(tp, scope)
            if prm.kind == prm.KEYWORD_ONLY:
                kw[prm.name] = v
            else:
                pos.append(v)
        if not p.asynchronous:
            return _construct(p, pos, kw)
        if not p.generator:
            return await p.func(*pos, **kw), None
        gen = p.func(*pos, **kw)
        try:
            return await gen.__anext__(), gen
        except StopAsyncIteration:
            raise VukaError(f"{p.where()}: the provider {p.qualname} returned without yielding its value") from None


def _construct(p: Provider, pos: list[Any], kw: dict[str, Any]) -> tuple[Any, _Gen | None]:
    """A plain provider called: its value, and its generator when it yields."""
    if not p.generator:
        return p.func(*pos, **kw), None
    gen = p.func(*pos, **kw)
    try:
        return next(gen), gen
    except StopIteration:
        raise VukaError(f"{p.where()}: the provider {p.qualname} returned without yielding its value") from None


def _wire(spec: _live.ComponentSpec, plan: Plan, args: Iterable[Any]) -> list[Any]:
    wire = list(args)
    if plan.event is not None:
        wire = _live.bind_args(spec.name, plan.event, wire)
    return wire


def _injected(plan: Plan) -> list[tuple[int, Any]]:
    """The injected slots, in signature order: (index, type)."""
    return [
        (i, tp)
        for i, (prm, tp) in enumerate(plan.slots)
        if tp is not None and prm.kind not in (prm.VAR_POSITIONAL, prm.VAR_KEYWORD)
    ]


def _bind(plan: Plan, inst: Any, wire: list[Any], injected: dict[int, Any]) -> tuple[list[Any], dict[str, Any]]:
    """The handler's arguments: ``inst``, then each slot injected or the next wire argument."""
    pos: list[Any] = [inst]
    kw: dict[str, Any] = {}
    gap = False
    i = 0
    for n, (prm, tp) in enumerate(plan.slots):
        if prm.kind == prm.VAR_POSITIONAL:
            pos.extend(wire[i:])
            i = len(wire)
            continue
        if prm.kind == prm.VAR_KEYWORD:
            continue
        if tp is not None:
            v = injected[n]
        elif i < len(wire):
            v, i = wire[i], i + 1
        else:
            gap = True  # its default; later ones go by name
            continue
        if gap or prm.kind == prm.KEYWORD_ONLY:
            kw[prm.name] = v
        else:
            pos.append(v)
    return pos, kw


def _teardown(built: list[tuple[Provider, _Key, _Gen | None]]) -> None:
    for p, _, gen in reversed(built):
        if gen is None:
            continue
        try:
            if isinstance(gen, Generator):
                _finish(p, gen, None)
            else:
                _aio.run(_afinish(p, gen, None))
        except Exception as e:  # noqa: BLE001 — one failing teardown doesn't skip the others
            print(f"vuka: tearing down {p.label()}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
