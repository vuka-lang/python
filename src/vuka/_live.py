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
import datetime
import inspect
import string
import sys
import types
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, ClassVar, Union

from . import _calls, _di, _forms
from . import _reads, _routes, _writes
from . import cache as _cache
from ._errors import HandlerError, UserError, VukaError, did_you_mean
from ._fields import (
    GROUP_NAME,
    Bind,
    BindBinding,
    DeferBinding,
    PresenceBinding,
    SignalBinding,
    SignalField,
    SlotField,
    StreamBinding,
    StreamOps,
    Upload,
    UrlBinding,
    slot_of,
)
from ._html import Html

#: Method names with a lifecycle meaning: never events.
LIFECYCLE = frozenset(
    {
        "mount",
        "update",
        "key",
        "subscribe",
        "info",
        "unmount",
        "track",
        "untrack",
        "presence_diff",
        "on_change",
        "title",
    }
)

#: The methods ``vuka.Live`` gives a page: never events.
PUSHES = frozenset({"navigate", "patch", "push_event", "reread"})

#: When a deferred group loads: once the page's live socket joins, or once
#: its fallback scrolls near the viewport.
WHEN = ("mount", "visible")

#: Python types with a manifest kind of their own; anything else is "any".
KINDS: dict[Any, str] = {str: "string", int: "int", float: "float", bool: "bool", Html: "html"}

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
    _vuka_pushes: dict[str, Any]
    _vuka_track: list[dict[str, Any]]
    _vuka_untrack: list[str]

    def track(self, topic: str, key: str, **meta: Any) -> None:
        """Make this page a member of ``topic`` under ``key``, with ``meta``.

        One membership per page and topic: tracking again replaces it. It
        ends when the page closes (or with :meth:`untrack`). A
        ``vuka.Presence`` field lists a topic's members, and a page
        subscribed to the topic gets each change as ``presence_diff(self,
        topic, joins, leaves)``.
        """
        if not isinstance(topic, str) or not topic or not isinstance(key, str) or not key:
            raise TypeError(f"track: a topic and a key are non-empty strings, not {topic!r}, {key!r}")
        self._vuka_track = [t for t in self._vuka_track if t["topic"] != topic]
        self._vuka_untrack = [t for t in self._vuka_untrack if t != topic]
        entry: dict[str, Any] = {"topic": topic, "key": key}
        if meta:
            entry["meta"] = to_json(meta, f"track({topic!r}) meta")
        self._vuka_track.append(entry)

    def untrack(self, topic: str) -> None:
        """End this page's membership of ``topic``."""
        if not isinstance(topic, str) or not topic:
            raise TypeError(f"untrack: a topic is a non-empty string, not {topic!r}")
        self._vuka_track = [t for t in self._vuka_track if t["topic"] != topic]
        if topic not in self._vuka_untrack:
            self._vuka_untrack.append(topic)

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

    # -- pushes: what the page does in the browser once the reply is applied

    def reread(self, *names: str) -> None:
        """Have the engine run the page's queries (:func:`vuka.query`) again
        before this call's reply renders: those named, every one when none is.

        Called from an event, ``info``, ``update`` or ``on_change`` that wrote
        what they read; in ``mount`` it is a no-op (the queries ran just before).
        """
        spec = type(self).__vuka__
        if not spec.reads:
            raise VukaError(f"{spec.name}.reread: {spec.name} has no queries (vuka.query) for the engine to run again")
        have = [r["name"] for r in spec.reads]
        for n in names:
            if n not in have:
                raise VukaError(
                    f"{spec.name}.reread({n!r}): {spec.name} has no query {n!r}{did_you_mean(str(n), have)}"
                )
        for n in names or have:
            if n not in self._vuka_reread:
                self._vuka_reread.append(n)

    def navigate(self, url: str, /, *args: Any, replace: bool = False, **params: Any) -> None:
        """Move the browser to another page, ``url``, once this call's reply is applied.

        Go's ``PushNavigate``: the page at ``url`` mounts, over the live
        socket when it is one of the app's. ``url`` may be a route's name,
        its parameters after it as :func:`vuka.url` takes them
        (``self.navigate("orders.order", order=7)``). ``replace`` takes the
        current history entry's place. A URL a script mustn't load
        (``javascript:``, ``data:``…) fails the call. In an event, ``info``
        or ``update``; once per call, ``navigate`` or :meth:`patch`.
        """
        url = _routes.move_url("navigate", url, args, params)
        self._move("navigate", url, {"url": url, **({"replace": True} if replace else {})})

    def patch(self, url: str, /, *args: Any, **params: Any) -> None:
        """Move the page to another URL of its own route, keeping it: Go's ``PushPatch``.

        The page's ``Url`` fields are bound from ``url`` and its ``update``
        hook runs, as on a patch link. ``url`` may be a route's name, its
        parameters after it (:func:`vuka.url`).
        """
        url = _routes.move_url("patch", url, args, params)
        self._move("patch", url, {"url": url})

    def push_event(self, name: str, detail: Any = None) -> None:
        """Fire the event ``name`` in the browser once the reply is applied: Go's ``PushEvent``.

        It is a ``CustomEvent`` of that name, bubbling from the page's
        root, its ``detail`` the value given (JSON), so a script's
        ``window.addEventListener(name, …)`` hears it.
        """
        if not isinstance(name, str) or not name:
            raise TypeError(f"push_event: the name is a non-empty string, not {name!r}")
        pushes = self._pushes("push_event")
        pushes.setdefault("events", []).append({"name": name, "detail": to_json(detail, f"push_event({name!r})")})

    def _move(self, kind: str, url: str, move: dict[str, Any]) -> None:
        if not isinstance(url, str) or not url:
            raise TypeError(f"{kind}: the URL is a non-empty string, not {url!r}")
        pushes = self._pushes(kind)
        for other in ("navigate", "patch"):
            if other in pushes:
                raise VukaError(f"{kind}({url!r}): this call already moves the page ({other}); a call moves it once")
        pushes[kind] = move

    def _pushes(self, what: str) -> dict[str, Any]:
        phase = getattr(self, "_vuka_phase", "event")
        if phase == "mount":
            raise VukaError(
                f"{type(self).__name__}.{what} in mount: a page moves or fires events from an event, info or update; "
                "a page that mustn't be seen is a guard's to redirect (@vuka.guard)"
            )
        if not hasattr(self, "_vuka_pushes"):
            self._vuka_pushes = {}
        return self._vuka_pushes


@dataclass
class FieldSpec:
    name: str
    kind: str
    url: str | None
    default: Any
    optional: bool
    #: the deferred group the field loads with; None: not deferred
    group: str | None = None
    #: a bound field's debounce in milliseconds (vuka.Bind); None: not bound
    bind: int | None = None
    #: an upload field's configuration (kind "upload"); None for state
    upload: Upload | None = None
    #: a stream's key, limit and trim; a presence list's topic
    stream: StreamBinding | None = None
    presence: PresenceBinding | None = None
    #: a form field's form (vuka.Form[T], _forms.py); None for state
    form: Any = None
    #: the query the engine fills it with (vuka.query); None: the app's
    query: Any = None
    #: a live component's prop: set by the parent that places it (a public field)
    prop: bool = False

    def manifest(self) -> dict[str, Any]:
        if self.upload is not None:
            return self.upload.manifest()
        if self.form is not None:
            return {"kind": "form", "form": self.form.manifest()}
        out: dict[str, Any] = {"kind": self.kind}
        if self.prop:
            out["prop"] = True
        if self.url is not None:
            out["url"] = self.url
        if self.bind is not None:
            out["bind"] = {"debounce": self.bind}
        if self.stream is not None:
            out["key"] = list(self.stream.key)
            if self.stream.limit:
                out["limit"] = self.stream.limit
            if self.stream.trim:
                out["trim"] = self.stream.trim
        if self.presence is not None:
            p = self.presence
            out["topic"] = {"const": p.topic} if p.topic is not None else {"path": [p.field]}
        return out

    @property
    def engines(self) -> bool:
        """Whether the engine holds the field (a stream, a presence list), never the state."""
        return self.kind in ("stream", "presence")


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
    has_presence_diff: bool = False
    page: Path | None = None
    route: str | None = None
    #: the route's name name= declares (vuka._routes); None: its path's
    route_name: str | None = None
    ir: Any = None
    source_line: int | None = None
    #: the layout chain layout= names, outermost first; None: the default
    layouts: tuple[str, ...] | None = None
    #: the guards guards= names, in order
    guards: tuple[str, ...] = ()
    #: the gate among guards= (vuka.require_user, vuka.requires(…)): the engine checks it
    auth: Any = None
    #: the deferred groups, in the order of their first field
    loaders: dict[str, LoaderSpec] = dataclasses.field(default_factory=dict)
    #: an on_change(self, changed) hook: the engine calls it after a bound field's write
    has_on_change: bool = False
    #: the page's title, a template over its Url fields ("Room {room}"): its
    #: document's and the template variable page.title; None: the app's name
    title: str | None = None
    #: the page's breadcrumbs, (label, href or None) templates
    crumbs: tuple[tuple[str, str | None], ...] = ()
    #: title and crumbs compiled (vuka ir -text), for the manifest
    title_ir: Any = None
    crumbs_ir: Any = None
    #: the vuka.State signals, by name: their initial values (JSON)
    signals: dict[str, Any] = field(default_factory=dict)
    #: cache=: how long the engine keeps the page's mount (vuka.cache); None: never
    cache: Any = None
    #: limit=: the page's rate limit (vuka._limit), as the manifest carries it; None: the app's, if any
    limit: dict[str, Any] | None = None
    #: the queries the engine runs for the page (vuka.query), as the manifest's reads
    reads: list[dict[str, Any]] = field(default_factory=list)
    #: the manifest's mount when the engine mounts the page alone; None: the app mounts it
    engine_mount: dict[str, Any] | None = None
    #: the writes the engine runs in their events' place (vuka.exec), as the manifest's writes
    writes: list[dict[str, Any]] = field(default_factory=list)
    #: the @vuka.computed methods markup calls, by name
    computed: dict[str, EventSpec] = field(default_factory=dict)
    #: the modules markup may call (imports=): their markup names to dotted paths
    imports: dict[str, str] = field(default_factory=dict)
    #: a live component: placed by a tag, one instance per placement, never routed
    embedded: bool = False
    #: a live component's slots (vuka.Slot), by name: how many values each passes (None: plain markup)
    slots: dict[str, int | None] = field(default_factory=dict)
    #: how each signal is kept (vuka.State(sync=True, …)), by name; absent: the browser's alone
    signal_bindings: dict[str, SignalBinding] = field(default_factory=dict)
    #: the forms of a stream's rows (vuka.RowForm[T]), by the name markup places them by
    row_forms: dict[str, Any] = field(default_factory=dict)

    def signal_binding(self, name: str) -> SignalBinding:
        return self.signal_bindings.get(name) or SignalBinding()

    @property
    def synced(self) -> frozenset[str]:
        """The signals the handlers share (sync): a call carries their values, a reply the handler's writes."""
        return frozenset(n for n, b in self.signal_bindings.items() if b.sync)

    @property
    def write_names(self) -> frozenset[str]:
        """The events the page's writes take (vuka.exec): the engine's, never the app's."""
        return frozenset(w["name"] for w in getattr(self, "writes", ()))

    # -- instances ----------------------------------------------------

    def new(
        self, state: dict[str, Any] | None, phase: str, *, resubscribe: bool = False, signals: Any = None
    ) -> Live:
        """An instance with its fields from ``state``, defaults for the rest; its synced
        signals from ``signals`` (the call's, the engine's replica), their initial values for the rest."""
        inst = self.cls.__new__(self.cls)
        if isinstance(signals, dict) and self.synced:
            inst.__dict__["_vuka_signals"] = {
                k: load_value(_signal_kind(self.signals.get(k)), v) for k, v in signals.items() if k in self.synced
            }
        inst._vuka_topics = []
        inst._vuka_pushes = {}
        inst._vuka_phase = phase
        inst._vuka_resubscribe = resubscribe
        inst._vuka_track = []
        inst._vuka_untrack = []
        inst._vuka_reread = []
        state = state or {}
        for f in self.fields.values():
            if f.upload is not None:
                continue  # the engine's: read in an event with ctx.uploads(name)
            if f.stream is not None:
                object.__setattr__(inst, f.name, StreamOps(f.name, f.stream))
                continue
            if f.presence is not None:
                object.__setattr__(inst, f.name, [])
                continue
            if f.form is not None:
                object.__setattr__(inst, f.name, _forms.FormState(f.form, f"{self.name}.{f.name}", state.get(f.name)))
                continue
            if f.name in state:
                value = load_value(f.kind, state[f.name])
            else:
                value = copy.deepcopy(f.default)
            object.__setattr__(inst, f.name, value)
        return inst

    def dump(self, inst: Live) -> dict[str, Any]:
        """The instance's fields as the state object, checked against kinds."""
        return {
            f.name: dump_value(self.name, f, getattr(inst, f.name, None))
            for f in self.fields.values()
            if not f.engines and f.upload is None
        }

    def extras(self, inst: Live) -> dict[str, Any]:
        """A reply's stream operations, tracks and untracks: what the call queued."""
        out: dict[str, Any] = {}
        streams = {}
        for f in self.fields.values():
            ops = getattr(inst, f.name, None)
            if f.stream is not None and isinstance(ops, StreamOps) and ops._ops:
                streams[f.name] = ops._ops
        if streams:
            out["streams"] = streams
        if inst._vuka_untrack:
            out["untrack"] = list(inst._vuka_untrack)
        if inst._vuka_track:
            out["track"] = list(inst._vuka_track)
        writes = inst.__dict__.get("_vuka_signal_writes")
        if writes:
            out["signals"] = {k: to_json(v, f"{self.name}.{k}") for k, v in writes.items()}
        return out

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
            "state": {
                **{f.name: f.manifest() for f in self.fields.values()},
                **{name: self.signal_binding(name).manifest(v) for name, v in self.signals.items()},
            },
            "events": sorted(self.events),
        }
        if self.embedded:
            out["embedded"] = True
            if _has_children(self.ir):
                out["children"] = True
            if self.slots:
                out["slots"] = list(self.slots)
        if self.key is not None:
            out["key"] = {"const": self.key}
        if self.loaders:
            out["deferred"] = {g: ld.manifest() for g, ld in self.loaders.items()}
        if self.title_ir is not None:
            out["title"] = self.title_ir
        if self.crumbs_ir:
            out["crumbs"] = self.crumbs_ir
        if self.has_on_change:
            out["on_change"] = True
        if self.reads:
            out["reads"] = self.reads
        if self.engine_mount is not None:
            out["mount"] = self.engine_mount
        if self.writes:
            out["writes"] = self.writes
        if self.row_forms:
            out["row_forms"] = {n: fs.manifest() for n, fs in self.row_forms.items()}
        html = [n for n, c in self.computed.items() if returns_html(c.func)]
        if html:
            out["html_methods"] = html  # markup it may pass to a component's vuka.Html prop
        return out

    def texts(self) -> list[str]:
        """The title and crumbs templates, in the order the manifest takes them (set_texts)."""
        out = [self.title] if self.title is not None else []
        for label, href in self.crumbs:
            out.append(label)
            if href is not None:
                out.append(href)
        return out

    def set_texts(self, compiled: list[Any]) -> None:
        """Take what ``vuka ir -text`` compiled :meth:`texts` to."""
        it = iter(compiled)
        self.title_ir = next(it) if self.title is not None else None
        crumbs = []
        for _label, href in self.crumbs:
            c = {"label": next(it)}
            if href is not None:
                c["href"] = next(it)
            crumbs.append(c)
        self.crumbs_ir = crumbs

    def cache_manifest(self) -> dict[str, Any] | None:
        """The route's ``cache``: personal when not given and ``mount`` reads the visitor."""
        if self.cache is None:
            return None
        return self.cache.manifest(personal=_cache.reads_visitor(self.method("mount")))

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
    title: str | None = None,
    crumbs: Any = (),
    cache: Any = None,
    load: Any = None,
    name: str | None = None,
    limit: Any = None,
    imports: Any = None,
):
    """Declare a live page: ``@vuka.live(path=None, *, key=None, subscribe=None, layout=…, guards=(), title=None, cache=None, name=None)``.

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
    names), asked in order before the page mounts, and at most one gate —
    ``vuka.require_user``, ``vuka.requires(…)``, ``vuka.requires_any(…)`` —
    which the engine checks before them, asking the app nothing.
    ``title`` titles the document, a template over the page's ``Url``
    fields (``"Room {room}"``) — read from the URL before the page mounts,
    as a Go page's ``Title()`` is, and again on each navigation; a
    ``title(self)`` method returning such a string, an f-string of
    ``self.<field>``, or a field, is the same, lowered at startup.
    It is also the template variable ``page.title``. Without either, the
    page is titled with the app's name. ``crumbs`` are
    its breadcrumbs, each ``(label, href)`` (or a label alone: the page
    itself), templates as ``title``'s; a layout reads both as
    ``ui.PageTitle(ctx)`` and ``ui.PageCrumbs(ctx)``.
    ``cache`` (a :class:`vuka.Cache`) lets the engine keep the page's mount
    and serve its loads without calling the app (:mod:`vuka.cache`).
    ``load`` is a :func:`vuka.query` (or a tuple of them) the engine runs
    before the page renders, its one row's columns filling the fields they
    name; no row is the page's 404 (:mod:`vuka._reads`).
    ``name`` is the route's name, which links name it by (:func:`vuka.url`,
    ``route(…)`` in markup); without it, its path's (``/orders/{order}`` is
    ``orders.order`` beside ``/orders``, else ``orders``).
    ``imports`` lists the modules the page's markup may call (modules, or
    their dotted names; a dict of name: module renames them): every public
    function, class, constant and variable of one is callable in any
    expression, ``{money.format(fee, "TZS")}`` (:mod:`vuka._calls`).
    ``limit`` (a :class:`vuka.Limit`) rate-limits the page: the engine
    admits its ``rate`` (+ ``burst``) renders of one client per window and
    refuses the rest with 429; ``vuka.Limit(…, events=True)`` counts the
    page's live events against the same budget. Without one the app's
    limit applies, if it has one.
    """
    if isinstance(path, type):  # bare @vuka.live
        return live()(path)

    def decorate(cls: type) -> type:
        spec = build_spec(cls, path, key, subscribe)
        from ._identity import split_gates

        spec.auth, guards_ = split_gates(guards, f"@vuka.live on {spec.name}")
        spec.layouts, spec.guards = _layouts_arg(spec.name, layout), _guards_arg(spec.name, guards_)
        spec.title, spec.crumbs = _title_arg(cls, spec, title), _crumbs_arg(spec, crumbs)
        spec.cache = _cache.check(cache, f"@vuka.live on {spec.name}")
        spec.imports = _calls.imports_of(imports, f"@vuka.live on {spec.name}")
        from ._limit import check as check_limit

        spec.limit = check_limit(limit, f"@vuka.live on {spec.name}", page=True)
        queries = {f.name: f.query for f in spec.fields.values() if f.query is not None}
        spec.reads = _reads.build(spec, queries, _reads.loads_arg(spec.name, load))
        spec.writes = _writes.build(spec, _writes.of(cls, spec))
        spec.engine_mount = _reads.engine_mount(spec)
        spec.route_name = _routes.check_name(name, f"@vuka.live on {spec.name}")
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


def build_spec(cls: type, path: Any, key: Any, subscribe: Any, embedded: bool = False) -> ComponentSpec:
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

    slots = _slots_of(cls, embedded)
    row_forms = _row_forms_of(cls)
    fields = _fields_of(cls, embedded)
    if embedded:
        _check_component_fields(name, fields)
    signals, signal_bindings = _signals_of(cls)
    events = _events_of(cls, {**fields, **dict.fromkeys(signals), **dict.fromkeys(slots), **dict.fromkeys(row_forms)})
    for sname, b in signal_bindings.items():
        if b.notify is not None and b.notify not in events:
            raise VukaError(
                f"{name}.{sname}: notify={b.notify!r} names the event the browser calls with each value, and "
                f"{name} has no such method{did_you_mean(b.notify, events)}"
            )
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
    on_change = _find_attr(cls, "on_change")
    has_on_change = on_change is not _MISSING
    if has_on_change:
        _check_arity(name, "on_change", on_change, 1, "on_change(self, changed)")
        if not any(f.bind is not None for f in fields.values()):
            raise VukaError(
                f"{name}.on_change runs after a write of a bound field, and {name} binds none: "
                'mark the fields the page\'s inputs write vuka.Bind[T] (q: vuka.Bind[str] = "")'
            )
    diff = _find_attr(cls, "presence_diff")
    has_presence_diff = diff is not _MISSING and callable(diff)
    if has_presence_diff:
        _check_arity(name, "presence_diff", diff, 3, "presence_diff(self, topic, joins, leaves)")

    for sname in signals:
        setattr(cls, sname, SignalField(name, sname, sync=sname in signal_bindings and signal_bindings[sname].sync, initial=signals[sname]))
    for sname in slots:
        setattr(cls, sname, SlotField(name, sname))
    for fname in row_forms:
        setattr(cls, fname, _forms.RowFormField(name, fname))
    computed = _computed_of(
        cls, {**fields, **dict.fromkeys(signals), **dict.fromkeys(slots), **dict.fromkeys(row_forms)}, events
    )
    return ComponentSpec(
        computed=computed,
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
        has_on_change=has_on_change,
        signals=signals,
        has_presence_diff=has_presence_diff,
        embedded=embedded,
        slots=slots,
        signal_bindings=signal_bindings,
        row_forms=row_forms,
    )


def _has_children(tree: Any) -> bool:
    """Whether a component's tree renders the tag's content (a ``children`` node), outside the slots it is given."""
    if isinstance(tree, list):
        return any(_has_children(e) for e in tree)
    if isinstance(tree, dict):
        if tree.get("t") == "children":
            return True
        return any(_has_children(v) for k, v in tree.items() if k != "slot")
    return False


def _row_forms_of(cls: type) -> dict[str, Any]:
    """The class's vuka.RowForm fields, by name: each a form the engine builds in a stream's rows."""
    out: dict[str, Any] = {}
    for fname, tp in _hints(cls).items():
        b = _forms.row_form_of(tp)
        if b is None:
            continue
        if fname.startswith("_"):
            raise VukaError(f"{cls.__name__}.{fname}: markup names a row form, <ui.RowForm form=\"…\">: make it public")
        if vars(cls).get(fname, None) is not None and not isinstance(vars(cls)[fname], _forms.RowFormField):
            raise VukaError(f"{cls.__name__}.{fname}: a row form is the engine's, built from each row: it takes no default")
        out[fname] = _forms.form_spec(cls.__name__, fname, b.tp)
    types_ = {}
    for fname, fs in out.items():
        if fs.tp.__name__ in types_:
            raise VukaError(
                f"{cls.__name__}.{fname}: vuka.RowForm[{fs.tp.__name__}], as {types_[fs.tp.__name__]}'s: "
                "a page's forms have a type each (their ids start with it)"
            )
        types_[fs.tp.__name__] = fname
    return out


def _slots_of(cls: type, embedded: bool) -> dict[str, int | None]:
    """The class's vuka.Slot fields, by name: a live component's alone (a page has no caller)."""
    out: dict[str, int | None] = {}
    for fname, tp in _hints(cls).items():
        b = slot_of(tp)
        if b is None:
            continue
        if not embedded:
            raise VukaError(
                f"{cls.__name__}.{fname}: a vuka.Slot is markup a caller writes in a live component's tag; "
                "a page has no caller (declare it on a @vuka.component)"
            )
        if fname.startswith("_"):
            raise VukaError(f"{cls.__name__}.{fname}: a slot is filled by the tag, so it is public: name it {fname.lstrip('_')}")
        if fname == "children":
            raise VukaError(
                f"{cls.__name__}.children: the tag's content is {{children}} in the markup, declared by nothing"
            )
        if vars(cls).get(fname, None) is not None and not isinstance(vars(cls)[fname], SlotField):
            raise VukaError(f"{cls.__name__}.{fname}: a slot takes no default: a tag that leaves it out renders none")
        out[fname] = b.args
    return out


def _check_component_fields(name: str, fields: dict[str, FieldSpec]) -> None:
    """A live component holds props and server state: the URL, bound inputs, deferral, uploads,
    streams, presence lists and forms belong to pages."""
    for f in fields.values():
        what = (
            "a vuka.Url field (the URL is the page's: pass its value as a prop)"
            if f.url is not None
            else "a vuka.Bind field"
            if f.bind is not None
            else "a deferred field"
            if f.group is not None
            else f"a {f.kind} field"
            if f.kind in ("upload", "stream", "presence", "form")
            else None
        )
        if what is not None:
            raise VukaError(f"@vuka.component {name}.{f.name} is {what}: a component holds props and server state; that belongs to pages")


def component(cls: Any = None, *, subscribe: str | tuple[str, ...] | list[str] | None = None):
    """Declare a live component, a class in ``components/<name>.vuka.html``'s header:
    ``@vuka.component``, placed by a tag, ``<components.Counter start={3} key={id}/>``.

    Each placement is an instance with state of its own: the class's public
    annotated fields are its **props**, set by the tag; its underscore fields
    are its **server state**, kept per instance between its events. Public
    methods are its events (``<button onClick={inc}>``), ``mount`` runs when an
    instance appears, ``update`` when its props change, ``info`` on a broadcast
    to a topic it subscribed to (``subscribe=`` or ``self.subscribe``), and each
    placement is a part of its page patched alone. A tag's ``key`` tells
    placements apart in a loop; without one an instance is its position.
    """
    if cls is None:
        return lambda c: component(c, subscribe=subscribe)
    spec = build_spec(cls, None, None, subscribe, embedded=True)
    spec.page = current_page.get()
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename != str(spec.page):
        frame = frame.f_back
    spec.source_line = frame.f_lineno if frame is not None else None
    cls.__vuka__ = spec
    registry.append(spec)
    return cls


def _title_arg(cls: type, spec: ComponentSpec, title: Any) -> str | None:
    """The page's title template: title=, or a title(self) method lowered."""
    method = _find_attr(cls, "title")
    if "title" in spec.fields:
        method = _MISSING  # a field named title is state, as any field
    if method is not _MISSING and title is not None:
        raise VukaError(
            f"@vuka.live on {spec.name}: a title= and a title(self) method; one title, one place (the decorator's or the method)"
        )
    if method is not _MISSING:
        title = _lower_title(spec, method)
    if title is None:
        return None
    if not isinstance(title, str):
        raise VukaError(f'@vuka.live on {spec.name}: title is a string template ("Room {{room}}"), not {title!r}')
    _check_text(spec, "title", title)
    return title


def _crumbs_arg(spec: ComponentSpec, crumbs: Any) -> tuple[tuple[str, str | None], ...]:
    if crumbs is None:
        return ()
    if not isinstance(crumbs, (tuple, list)):
        raise VukaError(f"@vuka.live on {spec.name}: crumbs is a list of (label, href) pairs, not {crumbs!r}")
    out = []
    for c in crumbs:
        label: Any = None
        href: Any = None
        if isinstance(c, str):
            label = c
        elif isinstance(c, (tuple, list)) and len(c) == 2:
            label, href = c
        if not isinstance(label, str) or not (href is None or isinstance(href, str)):
            raise VukaError(
                f"@vuka.live on {spec.name}: a crumb is a label, or a (label, href) pair of strings, not {c!r}"
            )
        _check_text(spec, "a crumb", label)
        if href is not None:
            _check_text(spec, "a crumb", href)
        out.append((label, href))
    return tuple(out)


def _check_text(spec: ComponentSpec, what: str, tmpl: str) -> None:
    """A title's or a crumb's template reads Url fields alone, by name."""
    try:
        parts = list(string.Formatter().parse(tmpl))
    except ValueError as e:
        raise VukaError(f"@vuka.live on {spec.name}: {what} {tmpl!r}: {e}") from e
    for _, fname, spec_, conv in parts:
        if fname is None:
            continue
        if spec_ or conv:
            raise VukaError(f"@vuka.live on {spec.name}: {what} {tmpl!r}: {{{fname}}} takes no format or conversion")
        root = fname.split(".", 1)[0]
        f = spec.fields.get(root)
        if f is None:
            raise VukaError(
                f"@vuka.live on {spec.name}: {what} {tmpl!r} reads {{{root}}}, which isn't a field of "
                f"{spec.name}{did_you_mean(root, spec.fields)}"
            )
        if f.url is None:
            raise VukaError(
                f"@vuka.live on {spec.name}: {what} {tmpl!r} reads {{{root}}}, which isn't a vuka.Url field: "
                "a page's title and crumbs are read from its URL before it mounts, as a Go page's Title() is"
            )


def _lower_title(spec: ComponentSpec, method: Any) -> str:
    """A title(self) method as the template it returns: a string, an
    f-string of ``self.<field>`` holes, or ``self.<field>`` — or a startup
    error saying why it isn't one."""
    import ast
    import textwrap

    where = f"{spec.name}.title"
    shape = 'return "Rooms", return f"Room {self.room}" or return self.room'

    def fail(why: str) -> VukaError:
        return VukaError(
            f"{where}: {why}; the engine reads a page's title from its URL before it mounts, so title(self) is one "
            f'{shape} over its vuka.Url fields — or say it with @vuka.live(title="Room {{room}}")'
        )

    if not isinstance(method, types.FunctionType):
        raise fail("it isn't a plain method")
    try:
        src = textwrap.dedent(inspect.getsource(method))
        fn = ast.parse(src).body[0]
    except (OSError, TypeError, SyntaxError, IndexError) as e:
        raise fail(f"its source can't be read ({e})") from None
    body = [
        s
        for s in getattr(fn, "body", [])
        if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str))
    ]
    if len(body) != 1 or not isinstance(body[0], ast.Return) or body[0].value is None:
        raise fail("it does more than return a value")

    def field(node: ast.AST) -> str | None:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
            return node.attr
        return None

    def esc(s: str) -> str:
        return s.replace("{", "{{").replace("}", "}}")

    v = body[0].value
    if isinstance(v, ast.Constant) and isinstance(v.value, str):
        return esc(v.value)
    if (name := field(v)) is not None:
        return "{" + name + "}"
    if isinstance(v, ast.JoinedStr):
        out = []
        for part in v.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                out.append(esc(part.value))
            elif (
                isinstance(part, ast.FormattedValue)
                and part.conversion == -1
                and part.format_spec is None
                and (name := field(part.value))
            ):
                out.append("{" + name + "}")
            else:
                raise fail(
                    f"its f-string has {{{ast.unparse(part.value) if isinstance(part, ast.FormattedValue) else ast.unparse(part)}}}, which isn't a field read"
                )
        return "".join(out)
    raise fail(f"it returns {ast.unparse(v)}")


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


def _signal(tp: Any) -> bool:
    """Whether a field annotation is a vuka.State signal's."""
    return typing.get_origin(tp) is Annotated and any(isinstance(m, SignalBinding) for m in typing.get_args(tp)[1:])


def _hints(cls: type) -> dict[str, Any]:
    try:
        return typing.get_type_hints(cls, include_extras=True)
    except VukaError:
        raise
    except Exception as e:  # noqa: BLE001 — an annotation that doesn't evaluate
        raise VukaError(f"{cls.__name__}: its field annotations don't evaluate: {e}") from e


def _signal_kind(initial: Any) -> str:
    """The kind a synced signal's value loads as: its initial value's."""
    if isinstance(initial, bool):
        return "bool"
    if isinstance(initial, int):
        return "int"
    if isinstance(initial, float):
        return "float"
    return "any"


def _signals_of(cls: type) -> tuple[dict[str, Any], dict[str, SignalBinding]]:
    """The class's vuka.State fields, by name: their defaults, as JSON; and how each is kept."""
    out: dict[str, Any] = {}
    bindings: dict[str, SignalBinding] = {}
    for fname, tp in _hints(cls).items():
        if fname.startswith("_") or not _signal(tp):
            continue
        if any(isinstance(m, UrlBinding) for m in typing.get_args(tp)[1:]):  # Annotated flattens State[Url[T]]
            raise VukaError(
                f"{cls.__name__}.{fname}: a vuka.State signal is the browser's, so it binds from no URL; "
                "a URL-bound field is server state: vuka.Url[T]"
            )
        default = vars(cls).get(fname, getattr(cls, fname, None))
        if isinstance(default, SignalField):  # the class was decorated before
            default = default.initial
        if isinstance(default, types.FunctionType):
            raise VukaError(f"{cls.__name__}.{fname} is both a field and a method")
        try:
            out[fname] = to_json(default, f"{cls.__name__}.{fname}")
        except UserError as e:
            raise VukaError(
                f"{cls.__name__}.{fname}: a vuka.State signal's default is its initial value in the browser, "
                f"so it is JSON: {e}"
            ) from e
        b = next(m for m in typing.get_args(tp)[1:] if isinstance(m, SignalBinding))
        if b != SignalBinding():
            bindings[fname] = b
    keeps: dict[str, str] = {}
    for fname, b in bindings.items():
        if b.keep is not None and b.keep in keeps:
            raise VukaError(f"{cls.__name__}.{fname}: keep={b.keep!r} is {keeps[b.keep]}'s key already: each names one field")
        if b.keep is not None:
            keeps[b.keep] = fname
    return out, bindings


def _unwrap(tp: Any) -> tuple[Any, Any, bool]:
    """(base type, binding — a URL's, a stream's or a presence list's — optional) of a field annotation."""
    tp, binding, _, optional, _ = _unwrap_all(tp)
    return tp, binding, optional


def _unwrap_all(tp: Any) -> tuple[Any, Any, BindBinding | None, bool, DeferBinding | None]:
    """(base type, binding — a URL's, a stream's or a presence list's —, bind binding, optional, deferred
    group) of a field annotation."""
    url = bind = deferred = None
    # Annotated flattens nested Annotated, so every marker is in one list
    if typing.get_origin(tp) is Annotated:
        args = typing.get_args(tp)
        tp = args[0]
        for meta in args[1:]:
            if isinstance(meta, (UrlBinding, StreamBinding, PresenceBinding)):
                url = meta
            elif isinstance(meta, BindBinding):
                bind = meta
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
    return tp, url, bind, optional, deferred


def _form_binding(tp: Any) -> Any:
    """A vuka.Form[T] annotation's binding; None for any other."""
    if typing.get_origin(tp) is Annotated:
        for m in typing.get_args(tp)[1:]:
            if isinstance(m, _forms.FormBinding):
                return m
    return None


def kind_of(tp: Any) -> str:
    return KINDS.get(tp, "any")


def _private(fname: str) -> bool:
    """Whether a name is outside a page's state: a leading underscore."""
    return fname.startswith("_")


def _fields_of(cls: type, embedded: bool = False) -> dict[str, FieldSpec]:
    """The class's server state: its annotated fields but its signals. A live
    component's public fields are its props and its underscore fields its
    server state, both kept per instance."""
    out: dict[str, FieldSpec] = {}
    for fname, tp in _hints(cls).items():
        if _private(fname) and not (embedded and not fname.startswith(("_vuka", "__"))):
            continue
        if (
            typing.get_origin(tp) is ClassVar
            or tp is ClassVar
            or _signal(tp)
            or slot_of(tp) is not None
            or _forms.row_form_of(tp) is not None
        ):
            continue
        base, binding, bind, optional, deferred = _unwrap_all(tp)
        if isinstance(binding, (StreamBinding, PresenceBinding)):
            stream = binding if isinstance(binding, StreamBinding) else None
            presence = binding if isinstance(binding, PresenceBinding) else None
            if getattr(cls, fname, None) is not None:
                raise VukaError(
                    f"{cls.__name__}.{fname}: a {'stream' if stream else 'presence list'} is the engine's: "
                    "it takes no default"
                )
            out[fname] = FieldSpec(
                fname, "stream" if stream else "presence", None, None, False, stream=stream, presence=presence
            )
            continue
        form = _form_binding(tp)
        if form is not None:
            if getattr(cls, fname, None) is not None:
                raise VukaError(f"{cls.__name__}.{fname}: a form is the engine's: it takes no default (load it in mount)")
            if binding is not None or bind is not None or deferred is not None:
                raise VukaError(f"{cls.__name__}.{fname}: a form field has its form alone: no URL, binding or deferral")
            out[fname] = FieldSpec(
                fname, "form", None, None, False, form=_forms.form_spec(cls.__name__, fname, form.tp)
            )
            continue
        url = binding
        if base is Upload:
            out[fname] = _upload_field(cls, fname, url)
            continue
        kind = kind_of(base)
        if url is not None and deferred is not None:
            raise VukaError(
                f"{cls.__name__}.{fname} is both bound from the URL (vuka.Url) and deferred: a URL-bound field "
                "is set before the page renders, so it can't load later (Go's E0323); drop one of the two"
            )
        if url is not None and kind == "html":
            raise VukaError(f"{cls.__name__}.{fname}: a vuka.Html field is markup the app sets; it binds from no URL")
        if url is not None and kind == "any":
            raise VukaError(
                f"{cls.__name__}.{fname}: a vuka.Url field binds from the URL, so its type must be "
                f"str, int, float or bool, not {getattr(base, '__name__', base)!r}"
            )
        default = getattr(cls, fname, None)
        if isinstance(default, _writes.Exec):
            raise VukaError(
                f"{cls.__name__}.{fname}: a write (vuka.exec) is a plain class attribute, not a field's default: "
                f"drop the annotation ({fname} = vuka.exec(…))"
            )
        query = None
        if isinstance(default, _reads.Query):
            query = default
            default = _reads.field_query(cls, fname, kind, url, deferred, bind, query)
        default, debounce = _bind_default(cls.__name__, fname, kind, base, bind, default)
        out[fname] = FieldSpec(
            name=fname,
            kind=kind,
            url=(url.name or fname) if url is not None else None,
            default=default,
            optional=optional,
            group=(deferred.group or fname) if deferred is not None else None,
            bind=debounce,
            query=query,
            prop=embedded and not _private(fname),
        )
    for f in out.values():
        if f.presence is not None and f.presence.field is not None:
            src = out.get(f.presence.field)
            if src is None or src.engines:
                raise VukaError(
                    f"{cls.__name__}.{f.name}: vuka.Presence(field={f.presence.field!r}) reads the topic from a field "
                    f"of {cls.__name__}, and there is no such plain field{did_you_mean(f.presence.field, out)}"
                )
    return out


def _upload_field(cls: type, fname: str, url: UrlBinding | None) -> FieldSpec:
    if url is not None:
        raise VukaError(f"{cls.__name__}.{fname}: an upload field binds from no URL parameter")
    cfg = vars(cls).get(fname, None)
    if cfg is None:
        cfg = Upload()
    if not isinstance(cfg, Upload):
        raise VukaError(
            f"{cls.__name__}.{fname}: a vuka.Upload field's default configures it, vuka.Upload(accept=…, max_size=…), "
            f"not {cfg!r}"
        )
    return FieldSpec(name=fname, kind="upload", url=None, default=cfg, optional=False, upload=cfg)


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
                f'{mark.group}: vuka.Deferred[…] or Annotated[…, vuka.defer("{mark.group}")]'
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
            if mname in PUSHES:
                raise VukaError(
                    f"{cls.__name__}.{mname} is vuka.Live's own (self.{mname}(…) moves the page or fires an event): "
                    "name the event otherwise"
                )
            if (
                isinstance(obj, (staticmethod, classmethod, property))
                or not isinstance(obj, types.FunctionType)
                or hasattr(obj, "__vuka_loads__")  # a loader is never an event
                or hasattr(obj, "__vuka_computed__")  # a computed method is markup's, never an event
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


def computed(func: Any) -> Any:
    """Mark a method of a page a value markup calls: ``{crumbs()}``, ``if active("/users")``.

    It is no event: markup reads what it returns, as data, on an instance
    built from the page's state (its changes are dropped). It may take
    arguments, services and ``vuka.Context``, and be ``async def``.
    """
    if not isinstance(func, types.FunctionType):
        raise VukaError(f"@vuka.computed marks a method, not {type(func).__name__} {func!r}")
    func.__vuka_computed__ = True
    return func


def _computed_of(cls: type, fields: dict[str, Any], events: dict[str, EventSpec]) -> dict[str, EventSpec]:
    out: dict[str, EventSpec] = {}
    for base in reversed(cls.__mro__):
        for mname, obj in vars(base).items():
            if not isinstance(obj, types.FunctionType) or not hasattr(obj, "__vuka_computed__"):
                continue
            if mname.startswith("_") or mname in LIFECYCLE or mname in PUSHES:
                raise VukaError(f"{cls.__name__}.{mname}: a computed method has a public name that isn't vuka.Live's own")
            if mname in fields or mname in events:
                raise VukaError(f"{cls.__name__}.{mname} is both computed and a field or an event")
            out[mname] = EventSpec(mname, obj, _params_of(cls, obj))
    return out


def returns_html(func: Any) -> bool:
    """Whether a computed method declares its result markup the app trusts (``-> vuka.Html``)."""
    try:
        ret = typing.get_type_hints(func).get("return")
    except Exception:  # noqa: BLE001 — an annotation that doesn't evaluate is no promise of markup
        return False
    return ret is Html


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
    if kind == "html" and isinstance(v, str):
        return Html(v)
    return v


def dump_value(comp: str, f: FieldSpec, v: Any) -> Any:
    """A field's value for the state object; a value its kind can't hold raises."""
    where = f"{comp}.{f.name}"
    if f.form is not None:
        if not isinstance(v, _forms.FormState):
            raise TypeError(f"{where} is a form (vuka.Form[{f.form.tp.__name__}]): set its values, self.{f.name}.values")
        return v.dump()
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
    elif f.kind == "html":
        if isinstance(v, str):
            return str(v)
    else:
        return to_json(v, where)
    raise UserError(f"{where} is a {f.kind} field, but holds {type(v).__name__} {v!r}")


def to_json(v: Any, where: str) -> Any:
    """``v`` as plain JSON values: dataclasses become objects, tuples lists."""
    if v is None or isinstance(v, (str, bool, int)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise UserError(f"{where}: {v!r} has no JSON form")
        return v
    if isinstance(v, (list, tuple)):
        return [to_json(x, f"{where}[{i}]") for i, x in enumerate(v)]
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if not isinstance(k, str):
                raise UserError(f"{where}: a state object's keys are strings, not {k!r}")
            out[k] = to_json(x, f"{where}.{k}")
        return out
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return to_json({f.name: getattr(v, f.name) for f in dataclasses.fields(v)}, where)
    from ._uploads import FormFile

    if isinstance(v, FormFile):
        return v.json()
    raise UserError(f"{where} holds {type(v).__name__} {v!r}, which has no JSON form")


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
        from ._uploads import FormFile

        if tp is FormFile or tp in _DATES:
            return None  # a form's file or date field holding none yet: its rules ask for one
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
    from ._uploads import FormFile

    if tp is FormFile:
        if not isinstance(value, dict) or not isinstance(value.get("name"), str):
            raise bad()
        return FormFile(value)
    if tp in _DATES:
        return _parse_date(tp, value, bad)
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


_DATES = (datetime.date, datetime.datetime, datetime.time)


def _parse_date(tp: Any, value: Any, bad: Any) -> Any:
    """A form's date field as the engine holds it: "2026-12-08", "2026-12-08T14:30" or "15:04" text."""
    if isinstance(value, tp):
        return value
    if not isinstance(value, str):
        raise bad()
    text = value.strip()
    try:
        if tp is datetime.time:
            return datetime.time.fromisoformat(text)
        if tp is datetime.datetime:
            return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        raise bad(": a date reads YYYY-MM-DD (and THH:MM for a time of day)") from None


#: a bound field's default when vuka.Bind(...) gives none: its type's zero value
_ZERO: dict[str, Any] = {"string": "", "int": 0, "float": 0.0, "bool": False}


def _bind_default(
    cls: str, fname: str, kind: str, base: Any, bind: BindBinding | None, default: Any
) -> tuple[Any, int | None]:
    """A field's default and, for a bound field, its debounce: a ``vuka.Bind(...)``
    default gives both, the default its first argument or the type's zero."""
    if not isinstance(default, Bind):
        return default, (bind.debounce or 0) if bind is not None else None
    if bind is None:
        tn = getattr(base, "__name__", str(base))
        raise VukaError(
            f"{cls}.{fname} = {default!r}: vuka.Bind(...) is a bound field's default, so annotate it vuka.Bind[{tn}]"
        )
    if bind.debounce is not None and default.debounce is not None and bind.debounce != default.debounce:
        raise VukaError(
            f"{cls}.{fname}: two debounces, {bind.debounce}ms in the annotation and {default.debounce}ms in the default; give one"
        )
    debounce = default.debounce if default.debounce is not None else (bind.debounce or 0)
    value = _ZERO.get(kind) if default.default is _bind_missing() else default.default
    return value, debounce


def _bind_missing() -> Any:
    from ._fields import _NO_DEFAULT

    return _NO_DEFAULT
