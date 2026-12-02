"""``vuka.Live``, ``@vuka.live`` and the component spec derived from a class.

The decorator validates the class when it runs and attaches a
:class:`ComponentSpec`: the fields (server state, their kinds, their URL
bindings, their deferred groups), the events (public methods), the
deferred groups' loaders, the broadcast key and the topics.
The worker uses the spec to build an instance from the engine's state, run
a handler and serialize the instance back.
"""

from __future__ import annotations

import contextvars
import copy
import dataclasses
import inspect
import string
import sys
import types
import typing
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, ClassVar, Union

from . import _di
from ._errors import HandlerError, VukaError, did_you_mean
from ._fields import GROUP_NAME, DeferBinding, UrlBinding

#: Method names with a lifecycle meaning: never events.
LIFECYCLE = frozenset({"mount", "update", "key", "subscribe", "info", "unmount"})

#: When a deferred group loads: once the page's live socket joins, or once
#: its fallback scrolls near the viewport.
WHEN = ("mount", "visible")

#: Python types with a manifest kind of their own; anything else is "any".
KINDS: dict[Any, str] = {str: "string", int: "int", float: "float", bool: "bool"}

_MISSING = object()

#: The page file being loaded, so a decorator knows where its class lives.
current_page: contextvars.ContextVar[Path | None] = contextvars.ContextVar("vuka_current_page", default=None)

#: Every decorated class, in decoration order.
registry: list[ComponentSpec] = []


class Live:
    """The base of a live page's class.

    Annotated fields are server state; public methods are events. An
    instance lives for one call: the SDK builds it from the engine's state,
    runs ``mount``, an event handler or ``info``, and serializes its fields
    back. Nothing is kept between calls.
    """

    _vuka_topics: list[str]
    _vuka_phase: str
    _vuka_resubscribe: bool

    def subscribe(self, *topics: str) -> None:
        """Subscribe this page to ``topics``, computed ones beside ``subscribe=``.

        In ``mount`` they join the decorator's topics. In ``update``, an
        event handler or ``info`` they make the call's reply resubscribe the
        page: its topics become the decorator's, expanded from the new
        state, and those given here — so a page with computed topics names
        them again whenever it resubscribes. An engine that doesn't take
        resubscribing (it didn't list the cap in ready's reply) has nowhere
        to carry them: a call outside ``mount`` is then ignored with a
        warning.
        """
        for t in topics:
            if not isinstance(t, str) or not t:
                raise TypeError(f"subscribe: a topic is a non-empty string, not {t!r}")
        if getattr(self, "_vuka_phase", "mount") != "mount" and not getattr(self, "_vuka_resubscribe", False):
            print(
                f"vuka: {type(self).__name__}.subscribe{topics!r} outside mount is ignored "
                "(the engine doesn't take resubscribing: subscriptions are made at mount)",
                file=sys.stderr,
            )
            return
        self._vuka_topics.extend(topics)


@dataclass
class FieldSpec:
    name: str
    kind: str
    url: str | None
    default: Any
    optional: bool
    #: the deferred group the field loads with; None: not deferred
    group: str | None = None

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.url is not None:
            out["url"] = self.url
        return out


@dataclass
class ParamSpec:
    name: str
    annotation: Any
    required: bool
    variadic: bool


@dataclass
class EventSpec:
    name: str
    func: Any
    params: list[ParamSpec]


@dataclass
class LoaderSpec:
    """A deferred group: its fields (in declaration order), its loader and when it loads."""

    group: str
    fields: list[str]
    func: Any
    when: str

    def manifest(self) -> dict[str, Any]:
        return {"fields": list(self.fields), "when": self.when}


@dataclass(frozen=True)
class LoadMark:
    """What ``@vuka.loads`` leaves on a method."""

    group: str
    when: str


def loads(group: str, *, when: str = "mount") -> Any:
    """Mark the method loading the deferred group ``group``: ``@vuka.loads("orders")``.

    The page renders without the group's fields (they hold their defaults,
    the markup shows the fallback of the ``<ui.Await>``/``<ui.Suspense>``
    around them); then the engine asks for the group and the method runs on
    a fresh instance built from the page's state. What it sets on the
    group's fields is patched into the page; anything else it changes is
    dropped. ``when`` is ``"mount"`` (the default: once the page's live
    socket joins) or ``"visible"`` (once the fallback scrolls near the
    viewport). A loader may take provided services and ``vuka.Context``,
    no arguments from the page; it is never an event. Loads of one page
    run side by side, and beside its events.
    """
    if not isinstance(group, str) or not GROUP_NAME.match(group):
        raise VukaError(f"@vuka.loads(group): the group's name must be an identifier, not {group!r}")
    if when not in WHEN:
        raise VukaError(
            f'@vuka.loads("{group}", when={when!r}): when is "mount" or "visible"{did_you_mean(str(when), WHEN)}'
        )

    def mark(func: Any) -> Any:
        if not isinstance(func, types.FunctionType):
            raise VukaError(
                f'@vuka.loads("{group}") marks a method (def or async def), not {type(func).__name__} {func!r}'
            )
        if inspect.isasyncgenfunction(func):
            raise VukaError(f"{func.__qualname__} is an async generator; a loader is a def or an async def")
        func.__vuka_loads__ = LoadMark(group, when)  # type: ignore[attr-defined]
        return func

    return mark


@dataclass
class ComponentSpec:
    cls: type
    name: str
    path: str | None
    key: str | None
    subscribe: tuple[str, ...]
    fields: dict[str, FieldSpec]
    events: dict[str, EventSpec]
    has_mount: bool
    has_info: bool
    has_update: bool = False
    page: Path | None = None
    route: str | None = None
    ir: Any = None
    source_line: int | None = None
    #: the layout chain layout= names, outermost first; None: the default
    layouts: tuple[str, ...] | None = None
    #: the guards guards= names, in order
    guards: tuple[str, ...] = ()
    #: the deferred groups, in the order of their first field
    loaders: dict[str, LoaderSpec] = dataclasses.field(default_factory=dict)

    # -- instances ----------------------------------------------------

    def new(self, state: dict[str, Any] | None, phase: str, *, resubscribe: bool = False) -> Live:
        """An instance with its fields from ``state``, defaults for the rest."""
        inst = self.cls.__new__(self.cls)
        inst._vuka_topics = []
        inst._vuka_phase = phase
        inst._vuka_resubscribe = resubscribe
        state = state or {}
        for f in self.fields.values():
            if f.name in state:
                value = load_value(f.kind, state[f.name])
            else:
                value = copy.deepcopy(f.default)
            object.__setattr__(inst, f.name, value)
        return inst

    def dump(self, inst: Live) -> dict[str, Any]:
        """The instance's fields as the state object, checked against kinds."""
        return {f.name: dump_value(self.name, f, getattr(inst, f.name, None)) for f in self.fields.values()}

    def topics(self, inst: Live) -> list[str]:
        """The decorator's topics expanded from the instance, then ``self.subscribe``'s."""
        out = self.template_topics(inst) + inst._vuka_topics
        seen: set[str] = set()
        return [t for t in out if not (t in seen or seen.add(t))]

    def template_topics(self, inst: Live) -> list[str]:
        """The decorator's topics expanded from the instance's fields."""
        out: list[str] = []
        values = {name: getattr(inst, name, None) for name in self.fields}
        for tmpl in self.subscribe:
            try:
                topic = tmpl.format_map(values)
            except Exception as e:  # noqa: BLE001 — a template's runtime failure names the template
                raise ValueError(f"{self.name}: subscribe template {tmpl!r}: {e}") from e
            out.append(topic)
        return out

    def event(self, event: str) -> Any:
        """The event's method; an unknown event raises ``unknown_event``."""
        ev = self.events.get(event)
        if ev is None:
            raise HandlerError("unknown_event", f"{self.name} has no event {event!r}{did_you_mean(event, self.events)}")
        return ev.func

    def loader(self, group: str) -> LoaderSpec:
        """The group's loader; an unknown group raises ``unknown_group``."""
        ld = self.loaders.get(group)
        if ld is None:
            raise HandlerError(
                "unknown_group", f"{self.name} defers no group {group!r}{did_you_mean(group, self.loaders)}"
            )
        return ld

    def deferred_fields(self) -> dict[str, FieldSpec]:
        return {n: f for n, f in self.fields.items() if f.group is not None}

    def method(self, name: str) -> Any:
        """A lifecycle hook's function (``mount``, ``update``, ``info``)."""
        return _find_attr(self.cls, name)

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "ir": self.ir,
            "state": {f.name: f.manifest() for f in self.fields.values()},
            "events": sorted(self.events),
        }
        if self.key is not None:
            out["key"] = {"const": self.key}
        if self.loaders:
            out["deferred"] = {g: ld.manifest() for g, ld in self.loaders.items()}
        return out

    def where(self) -> str:
        if self.page is None:
            return self.name
        line = f":{self.source_line}" if self.source_line else ""
        return f"{self.page}{line}: {self.name}"


# -- the decorator ------------------------------------------------------


#: layout= not given: the page renders in the default layout, if any.
DEFAULT_LAYOUT: Any = object()


def live(
    path: Any = None,
    *,
    key: str | None = None,
    subscribe: str | tuple[str, ...] | list[str] | None = None,
    layout: Any = DEFAULT_LAYOUT,
    guards: Any = (),
):
    """Declare a live page: ``@vuka.live(path=None, *, key=None, subscribe=None, layout=…, guards=())``.

    ``path`` is the page's route; without it the route is the page file's
    folder route (``pages/rooms/view.vuka.html`` → ``/rooms/view``).
    ``key`` is a constant broadcast key: pages with the same key (and URL)
    share one render of a broadcast; absent, a page never shares.
    ``subscribe`` is a topic or a tuple of topics, each possibly a template
    over the page's fields (``"room:{room}"``), expanded at mount and again
    after every call that changes the state: when the expansion changes,
    the page resubscribes (with an engine taking it; else only at mount).
    ``layout`` names the page's layout chain under ``layouts/``, outermost
    first: a name or a tuple of names; without it the page renders in
    ``layouts/default.vuka.html`` when there is one, ``None`` in none.
    ``guards`` are functions decorated with ``@vuka.guard`` (or their
    names), asked in order before the page mounts.
    """
    if isinstance(path, type):  # bare @vuka.live
        return live()(path)

    def decorate(cls: type) -> type:
        spec = build_spec(cls, path, key, subscribe)
        spec.layouts, spec.guards = _layouts_arg(spec.name, layout), _guards_arg(spec.name, guards)
        spec.page = current_page.get()
        # the decorating frame's line: a page's header is compiled with the
        # .vuka.html's own lines, so this is the page file's line
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_filename != str(spec.page):
            frame = frame.f_back
        spec.source_line = frame.f_lineno if frame is not None else None
        cls.__vuka__ = spec  # type: ignore[attr-defined]
        registry.append(spec)
        return cls

    return decorate


def build_spec(cls: type, path: Any, key: Any, subscribe: Any) -> ComponentSpec:
    name = getattr(cls, "__name__", repr(cls))
    if not isinstance(cls, type) or not issubclass(cls, Live):
        raise VukaError(f"@vuka.live on {name}: the class must inherit vuka.Live (class {name}(vuka.Live): …)")
    if path is not None and (not isinstance(path, str) or not path.startswith("/")):
        raise VukaError(f"@vuka.live on {name}: the path must be a string starting with '/', not {path!r}")

    own_key = _find_attr(cls, "key")
    if own_key is not _MISSING:
        both = (
            " and the decorator's key= as well (one key, one place: the same rule as Go's E0316)"
            if key is not None
            else ""
        )
        raise VukaError(
            f"@vuka.live on {name}: a computed broadcast key (a key(self) method){both} isn't supported in v0. "
            "The v0 manifest carries a constant key or a state path, so the decorator's constant covers it: "
            f'@vuka.live(key="…"). Computed keys need a protocol change (a later milestone).'
        )
    if key is not None and not isinstance(key, str):
        raise VukaError(f"@vuka.live on {name}: key must be a string constant, not {type(key).__name__} {key!r}")

    fields = _fields_of(cls)
    events = _events_of(cls, fields)
    loaders = _loaders_of(cls, fields)

    if subscribe is None:
        topics: tuple[str, ...] = ()
    elif isinstance(subscribe, str):
        topics = (subscribe,)
    elif isinstance(subscribe, (tuple, list)) and all(isinstance(t, str) for t in subscribe):
        topics = tuple(subscribe)
    else:
        raise VukaError(f"@vuka.live on {name}: subscribe is a topic string or a tuple of them, not {subscribe!r}")
    for t in topics:
        _check_template(name, t, fields)

    mount = _find_attr(cls, "mount")
    has_mount = mount is not _MISSING
    if has_mount:
        _check_arity(name, "mount", mount, 0, "mount(self)")
    update = _find_attr(cls, "update")
    has_update = update is not _MISSING
    if has_update:
        _check_arity(name, "update", update, 0, "update(self)")
    info = _find_attr(cls, "info")
    has_info = info is not _MISSING and callable(info)
    if has_info:
        _check_arity(name, "info", info, 2, "info(self, topic, data)")

    return ComponentSpec(
        cls=cls,
        name=name,
        path=path,
        key=key,
        subscribe=topics,
        fields=fields,
        events=events,
        has_mount=has_mount,
        has_info=has_info,
        has_update=has_update,
        loaders=loaders,
    )


def _layouts_arg(name: str, layout: Any) -> tuple[str, ...] | None:
    if layout is DEFAULT_LAYOUT:
        return None
    if layout is None:
        return ()
    if isinstance(layout, str):
        layout = (layout,)
    if isinstance(layout, (tuple, list)) and all(isinstance(n, str) and n for n in layout):
        return tuple(layout)
    raise VukaError(
        f"@vuka.live on {name}: layout is a layout's name, a tuple of them (outermost first) or None, not {layout!r}"
    )


def _guards_arg(name: str, guards: Any) -> tuple[str, ...]:
    from ._guard import name_of

    if guards is None:
        return ()
    if not isinstance(guards, (tuple, list)):
        guards = (guards,)
    out = tuple(name_of(g, f"@vuka.live on {name}") for g in guards)
    if len(set(out)) != len(out):
        raise VukaError(f"@vuka.live on {name}: a guard is named twice in guards={list(out)}")
    return out


def _find_attr(cls: type, attr: str) -> Any:
    for base in cls.__mro__:
        if base in (Live, object):
            continue
        if attr in vars(base):
            return vars(base)[attr]
    return _MISSING


def _check_arity(cls_name: str, meth: str, func: Any, n: int, shape: str) -> None:
    if not isinstance(func, types.FunctionType):
        raise VukaError(f"{cls_name}.{meth} must be a plain method: {shape}")
    if inspect.isasyncgenfunction(func):
        raise VukaError(f"{cls_name}.{meth} is an async generator; a handler is a def or an async def: {shape}")
    # parameters that may be injected are checked once the providers are
    # known (vuka._di.Graph); here only the wire arguments count
    try:
        hints = typing.get_type_hints(func, include_extras=True)
    except Exception:  # noqa: BLE001 — checked again, with its error, at startup
        hints = {}
    params = [
        p for p in list(inspect.signature(func).parameters.values())[1:] if not _di.maybe_injected(hints.get(p.name))
    ]
    required = [p for p in params if p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    if len(required) > n or (len(params) < n and not any(p.kind == p.VAR_POSITIONAL for p in params)):
        raise VukaError(
            f"{cls_name}.{meth} has the wrong parameters: it is called as {shape}, "
            "plus any provided services and vuka.Context"
        )


def _unwrap(tp: Any) -> tuple[Any, UrlBinding | None, bool, DeferBinding | None]:
    """(base type, URL binding, optional, deferred group) of a field annotation."""
    url = None
    deferred = None
    # Annotated flattens nested Annotated, so every marker is in one list
    if typing.get_origin(tp) is Annotated:
        args = typing.get_args(tp)
        tp = args[0]
        for meta in args[1:]:
            if isinstance(meta, UrlBinding):
                url = meta
            elif isinstance(meta, DeferBinding):
                deferred = meta
    optional = False
    origin = typing.get_origin(tp)
    if origin is Union or origin is types.UnionType:
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if len(args) < len(typing.get_args(tp)):
            optional = True
        if len(args) == 1:
            tp = args[0]
    return tp, url, optional, deferred


def kind_of(tp: Any) -> str:
    return KINDS.get(tp, "any")


def _fields_of(cls: type) -> dict[str, FieldSpec]:
    try:
        hints = typing.get_type_hints(cls, include_extras=True)
    except VukaError:
        raise
    except Exception as e:  # noqa: BLE001 — an annotation that doesn't evaluate
        raise VukaError(f"{cls.__name__}: its field annotations don't evaluate: {e}") from e
    out: dict[str, FieldSpec] = {}
    for fname, tp in hints.items():
        if fname.startswith("_") or typing.get_origin(tp) is ClassVar or tp is ClassVar:
            continue
        base, url, optional, deferred = _unwrap(tp)
        kind = kind_of(base)
        if url is not None and deferred is not None:
            raise VukaError(
                f"{cls.__name__}.{fname} is both bound from the URL (vuka.Url) and deferred: a URL-bound field "
                "is set before the page renders, so it can't load later (Go's E0323); drop one of the two"
            )
        if url is not None and kind == "any":
            raise VukaError(
                f"{cls.__name__}.{fname}: a vuka.Url field binds from the URL, so its type must be "
                f"str, int, float or bool, not {getattr(base, '__name__', base)!r}"
            )
        default = getattr(cls, fname, None)
        out[fname] = FieldSpec(
            name=fname,
            kind=kind,
            url=(url.name or fname) if url is not None else None,
            default=default,
            optional=optional,
            group=(deferred.group or fname) if deferred is not None else None,
        )
    return out


def _loaders_of(cls: type, fields: dict[str, FieldSpec]) -> dict[str, LoaderSpec]:
    """The deferred groups, in the order of their first field, each with its loader."""
    name = cls.__name__
    marked: dict[str, tuple[Any, LoadMark]] = {}  # by method name, subclasses last
    for base in reversed(cls.__mro__):
        if base in (Live, object):
            continue
        for mname, obj in vars(base).items():
            if isinstance(obj, (staticmethod, classmethod)) and hasattr(obj.__func__, "__vuka_loads__"):
                raise VukaError(f"{name}.{mname}: @vuka.loads marks a plain method, not a {type(obj).__name__}")
            mark = getattr(obj, "__vuka_loads__", None) if isinstance(obj, types.FunctionType) else None
            if mark is None:
                marked.pop(mname, None)
                continue
            if mname in LIFECYCLE:
                raise VukaError(f"{name}.{mname} is a lifecycle method, so it can't be a loader (@vuka.loads)")
            marked[mname] = (obj, mark)

    groups: dict[str, list[str]] = {}
    for f in fields.values():
        if f.group is not None:
            groups.setdefault(f.group, []).append(f.name)

    by_group: dict[str, tuple[str, Any, LoadMark]] = {}
    for mname, (func, mark) in marked.items():
        if mark.group not in groups:
            raise VukaError(
                f'{name}.{mname} is marked @vuka.loads("{mark.group}"), but {name} defers no group '
                f'"{mark.group}"{did_you_mean(mark.group, groups)} (Go\'s E0325); defer a field into it: '
                f"{mark.group}: vuka.Deferred[…] or Annotated[…, vuka.defer(\"{mark.group}\")]"
            )
        if mark.group in by_group:
            raise VukaError(
                f'{name}: the group "{mark.group}" has two loaders, {by_group[mark.group][0]} and {mname}; '
                "a group loads with one method"
            )
        _check_arity(name, mname, func, 0, f"{mname}(self) (a loader takes no arguments from the page)")
        by_group[mark.group] = (mname, func, mark)

    out: dict[str, LoaderSpec] = {}
    for group, members in groups.items():
        got = by_group.get(group)
        if got is None:
            raise VukaError(
                f"{name}.{members[0]} is deferred, and the group {group} has no loader (Go's E0324); "
                f'mark its loader @vuka.loads("{group}")'
            )
        _, func, mark = got
        out[group] = LoaderSpec(group=group, fields=members, func=func, when=mark.when)
    return out


def _events_of(cls: type, fields: dict[str, FieldSpec]) -> dict[str, EventSpec]:
    out: dict[str, EventSpec] = {}
    for base in reversed(cls.__mro__):
        if base in (Live, object):
            continue
        for mname, obj in vars(base).items():
            if mname.startswith("_") or mname in LIFECYCLE:
                continue
            if (
                isinstance(obj, (staticmethod, classmethod, property))
                or not isinstance(obj, types.FunctionType)
                or hasattr(obj, "__vuka_loads__")  # a loader is never an event
            ):
                out.pop(mname, None)
                continue
            if mname in fields:
                raise VukaError(f"{cls.__name__}.{mname} is both a field and a method")
            if inspect.isasyncgenfunction(obj):
                raise VukaError(
                    f"{cls.__name__}.{mname} is an async generator; an event handler is a def or an async def"
                )
            out[mname] = EventSpec(mname, obj, _params_of(cls, obj))
    return out


def _params_of(cls: type, func: Any) -> list[ParamSpec]:
    try:
        hints = typing.get_type_hints(func, include_extras=True)
    except Exception as e:  # noqa: BLE001
        raise VukaError(f"{cls.__name__}.{func.__name__}: its annotations don't evaluate: {e}") from e
    params = list(inspect.signature(func).parameters.values())[1:]
    out = []
    for p in params:
        if p.kind in (p.KEYWORD_ONLY, p.VAR_KEYWORD):
            if p.kind == p.KEYWORD_ONLY and p.default is p.empty and not _di.maybe_injected(hints.get(p.name)):
                raise VukaError(
                    f"{cls.__name__}.{func.__name__}: keyword-only parameter {p.name!r} has no default; "
                    "a page sends positional arguments"
                )
            continue
        out.append(
            ParamSpec(
                name=p.name,
                annotation=hints.get(p.name, Any),
                required=p.default is p.empty and p.kind != p.VAR_POSITIONAL,
                variadic=p.kind == p.VAR_POSITIONAL,
            )
        )
    return out


def _check_template(cls_name: str, tmpl: str, fields: dict[str, FieldSpec]) -> None:
    if not tmpl:
        raise VukaError(f"@vuka.live on {cls_name}: an empty subscribe topic")
    try:
        parts = list(string.Formatter().parse(tmpl))
    except ValueError as e:
        raise VukaError(f"@vuka.live on {cls_name}: subscribe template {tmpl!r}: {e}") from e
    for _, fname, _, _ in parts:
        if fname is None:
            continue
        root = fname.split(".", 1)[0].split("[", 1)[0]
        if root not in fields:
            raise VukaError(
                f"@vuka.live on {cls_name}: subscribe template {tmpl!r} reads {{{root}}}, "
                f"which isn't a field of {cls_name}{did_you_mean(root, fields)}"
            )


# -- values ---------------------------------------------------------------


def load_value(kind: str, v: Any) -> Any:
    """A state value from the engine as the field's Python type."""
    if v is None:
        return None
    if kind == "float" and isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    if kind == "int" and isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def dump_value(comp: str, f: FieldSpec, v: Any) -> Any:
    """A field's value for the state object; a value its kind can't hold raises."""
    where = f"{comp}.{f.name}"
    if v is None:
        return None
    if f.kind == "string":
        if isinstance(v, str):
            return v
    elif f.kind == "int":
        if isinstance(v, int) and not isinstance(v, bool):
            return v
        if isinstance(v, float) and v.is_integer():
            return int(v)
    elif f.kind == "float":
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    elif f.kind == "bool":
        if isinstance(v, bool):
            return v
    else:
        return to_json(v, where)
    raise TypeError(f"{where} is a {f.kind} field, but holds {type(v).__name__} {v!r}")


def to_json(v: Any, where: str) -> Any:
    """``v`` as plain JSON values: dataclasses become objects, tuples lists."""
    if v is None or isinstance(v, (str, bool, int)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise TypeError(f"{where}: {v!r} has no JSON form")
        return v
    if isinstance(v, (list, tuple)):
        return [to_json(x, f"{where}[{i}]") for i, x in enumerate(v)]
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if not isinstance(k, str):
                raise TypeError(f"{where}: a state object's keys are strings, not {k!r}")
            out[k] = to_json(x, f"{where}.{k}")
        return out
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return to_json({f.name: getattr(v, f.name) for f in dataclasses.fields(v)}, where)
    raise TypeError(f"{where} holds {type(v).__name__} {v!r}, which has no JSON form")


# -- event arguments ------------------------------------------------------


def bind_args(comp: str, ev: EventSpec, args: list[Any]) -> list[Any]:
    """The page's arguments coerced to the handler's annotations."""
    args = list(args or [])
    out: list[Any] = []
    names = ", ".join(p.name for p in ev.params) or "none"
    i = 0
    for p in ev.params:
        if p.variadic:
            out.extend(coerce(a, p.annotation, f"{comp}.{ev.name}({p.name})") for a in args[i:])
            i = len(args)
            break
        if i >= len(args):
            if p.required:
                raise HandlerError(
                    "bad_args",
                    f"{comp}.{ev.name} takes {_count(ev)} ({names}); the page sent {len(args)}",
                )
            break
        out.append(coerce(args[i], p.annotation, f"{comp}.{ev.name}({p.name})"))
        i += 1
    if i < len(args):
        raise HandlerError("bad_args", f"{comp}.{ev.name} takes {_count(ev)} ({names}); the page sent {len(args)}")
    return out


def _count(ev: EventSpec) -> str:
    n = len([p for p in ev.params if not p.variadic])
    return f"{n} argument" + ("" if n == 1 else "s")


_TRUE = {"true", "on", "1", "yes"}
_FALSE = {"false", "off", "0", "", "no"}


def coerce(value: Any, tp: Any, where: str) -> Any:
    """``value`` (a JSON value) as ``tp``; a value that won't convert raises ``bad_args``."""

    def bad(why: str = "") -> HandlerError:
        tn = getattr(tp, "__name__", str(tp))
        return HandlerError("bad_args", f"{where}: {value!r} isn't a {tn}{why}")

    if tp is Any or tp is inspect.Parameter.empty:
        return value
    if typing.get_origin(tp) is Annotated:
        tp = typing.get_args(tp)[0]
    origin = typing.get_origin(tp)
    if origin is Union or origin is types.UnionType:
        members = typing.get_args(tp)
        if value is None and type(None) in members:
            return None
        non_none = [m for m in members if m is not type(None)]
        for m in non_none:
            try:
                return coerce(value, m, where)
            except HandlerError:
                continue
        raise bad()
    if value is None:
        raise bad()
    if tp is str:
        if isinstance(value, str):
            return value
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        raise bad()
    if tp is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in _TRUE | _FALSE:
            return value.strip().lower() in _TRUE
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        raise bad()
    if tp is int:
        if isinstance(value, bool):
            raise bad()
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                raise bad() from None
        raise bad()
    if tp is float:
        if isinstance(value, bool):
            raise bad()
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                raise bad() from None
        raise bad()
    if tp in (list, tuple) or origin in (list, tuple):
        if not isinstance(value, list):
            raise bad()
        item = typing.get_args(tp)[0] if typing.get_args(tp) else Any
        seq = [coerce(x, item, f"{where}[{i}]") for i, x in enumerate(value)]
        return tuple(seq) if (tp is tuple or origin is tuple) else seq
    if tp is dict or origin is dict:
        if not isinstance(value, dict):
            raise bad()
        targs = typing.get_args(tp)
        item = targs[1] if len(targs) == 2 else Any
        return {k: coerce(x, item, f"{where}.{k}") for k, x in value.items()}
    if dataclasses.is_dataclass(tp) and isinstance(tp, type):
        if not isinstance(value, dict):
            raise bad()
        hints = typing.get_type_hints(tp)
        kwargs = {}
        for f in dataclasses.fields(tp):
            if f.name in value:
                kwargs[f.name] = coerce(value[f.name], hints.get(f.name, Any), f"{where}.{f.name}")
            elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                raise HandlerError("bad_args", f"{where}: the field {f.name!r} is missing")
        return tp(**kwargs)
    return value
