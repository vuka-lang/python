"""Field role markers: ``vuka.Url[T]``, ``vuka.State[T]``, ``vuka.Bind[T]``, ``vuka.Stream[T]``,
``vuka.Presence(…)``, ``vuka.Upload``, ``vuka.Deferred[T]`` / ``vuka.defer(group)``, and the reserved
``Prop``.

A plain annotated field is server state. A marker changes a field's role;
underneath it is ``typing.Annotated[T, marker]``, so ``T`` stays the type
an editor and a type checker see.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

from ._errors import UserError, VukaError


@dataclass(frozen=True)
class UrlBinding:
    """The ``Annotated`` metadata of a URL-bound field.

    ``name`` is the URL parameter's name; ``None`` means the field's own.
    """

    name: str | None = None


class Url:
    """Server state bound from the page's URL (a path or query parameter).

    ``room: vuka.Url[str] = "lobby"`` binds the parameter ``room``;
    ``room: vuka.Url("r")[str]`` binds ``r`` instead. The engine fills the
    field before ``mount``; a parameter absent from the URL leaves the
    default.
    """

    def __init__(self, name: str):
        if not isinstance(name, str) or not name:
            raise VukaError(f"vuka.Url(name): the parameter name must be a non-empty string, not {name!r}")
        self._name = name

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[tp, UrlBinding()]

    def __getitem__(self, tp: Any) -> Any:
        return Annotated[tp, UrlBinding(self._name)]

    def __repr__(self) -> str:
        return f"vuka.Url({self._name!r})"


#: A deferred group's name: an identifier (Go's rule, ASCII).
GROUP_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


@dataclass(frozen=True)
class DeferBinding:
    """The ``Annotated`` metadata of a deferred field.

    ``group`` is the deferred group the field loads with; ``None`` means
    the field's own name.
    """

    group: str | None = None


def defer(group: str) -> DeferBinding:
    """The marker of a field deferred into the group ``group``.

    ``total: Annotated[int, vuka.defer("orders")] = 0`` loads ``total``
    with the group ``orders``, whose loader is the method marked
    ``@vuka.loads("orders")``. Fields of one group load together.
    """
    if not isinstance(group, str) or not GROUP_NAME.match(group):
        raise VukaError(f"vuka.defer(group): the group's name must be an identifier, not {group!r}")
    return DeferBinding(group)


class Deferred:
    """Server state loaded after the page renders: ``orders: vuka.Deferred[list] = []``.

    The field is deferred into the group of its own name; the class's
    method marked ``@vuka.loads("orders")`` fills it. Until the load
    completes the field holds its default, and the markup shows the
    fallback of the ``<ui.Await>`` or ``<ui.Suspense>`` around it. Name
    another group with ``Annotated[T, vuka.defer("group")]``.
    """

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[tp, DeferBinding()]


@dataclass(frozen=True)
class SignalBinding:
    """The ``Annotated`` metadata of a browser signal."""


@dataclass(frozen=True)
class StreamBinding:
    """The ``Annotated`` metadata of a stream field: its rows' key path, limit and trim."""

    key: tuple[str, ...] = ("id",)
    limit: int = 0
    trim: str | None = None


@dataclass(frozen=True)
class PresenceBinding:
    """The ``Annotated`` metadata of a presence list: its topic, a constant or a field's value."""

    topic: str | None = None
    field: str | None = None


class StreamOps:
    """A stream field as a handler sees it: operations it queues for this call's reply.

    The rows aren't here — the engine sends them to the browser and forgets
    them — so a handler can't read or count them; it queues what changes:

    - ``insert(*rows)`` at the end (a row whose key the page shows is
      updated in place), ``prepend(*rows)`` at the start,
      ``insert_at(i, *rows)`` before the page's row ``i``;
    - ``delete(*keys)`` — a key, or a row (its key is read);
    - ``reset(*rows)`` — the rows replace everything the page shows;
    - ``limit(n, trim=None)`` — the most rows the page keeps
      (``trim="start"`` / ``"end"`` fixes the end it trims).

    A row is a dict or a dataclass with the stream's key (``id`` by default).
    """

    def __init__(self, name: str, binding: StreamBinding):
        self._name = name
        self._binding = binding
        self._ops: list[dict[str, Any]] = []

    def _rows(self, rows: tuple[Any, ...], op: str) -> list[Any]:
        from ._live import to_json

        out = []
        for i, r in enumerate(rows):
            j = to_json(r, f"{self._name}.{op}(row {i})")
            if self._key(j) is None:
                raise UserError(f"{self._name}.{op}: row {i} has no key at {'.'.join(self._binding.key)}: {j!r}")
            out.append(j)
        return out

    def _key(self, row: Any) -> Any:
        v = row
        for seg in self._binding.key:
            if not isinstance(v, dict):
                return None
            v = v.get(seg)
        return v

    def insert(self, *rows: Any) -> None:
        """Queue rows at the end; a row whose key the page shows is updated where it is."""
        self._ops.append({"op": "insert", "rows": self._rows(rows, "insert")})

    def prepend(self, *rows: Any) -> None:
        """Queue rows at the start, in the order given."""
        self._ops.append({"op": "prepend", "rows": self._rows(rows, "prepend")})

    def insert_at(self, at: int, *rows: Any) -> None:
        """Queue rows before the page's row ``at`` (from 0), in the order given."""
        if not isinstance(at, int) or isinstance(at, bool):
            raise UserError(f"{self._name}.insert_at: a position is an int, not {at!r}")
        self._ops.append({"op": "insert_at", "at": at, "rows": self._rows(rows, "insert_at")})

    def delete(self, *keys: Any) -> None:
        """Queue removing the rows with these keys (a row stands for its key)."""
        from ._live import to_json

        out = []
        for k in keys:
            if isinstance(k, (str, int, float)) and not isinstance(k, bool):
                out.append(k)
                continue
            key = self._key(to_json(k, f"{self._name}.delete"))
            if key is None:
                raise UserError(f"{self._name}.delete: {k!r} is no key and no row with one")
            out.append(key)
        self._ops.append({"op": "delete", "keys": out})

    def reset(self, *rows: Any) -> None:
        """Queue replacing every row the page shows with ``rows``."""
        self._ops.append({"op": "reset", "rows": self._rows(rows, "reset")})

    def limit(self, n: int, trim: str | None = None) -> None:
        """Keep at most ``n`` rows (0: no limit); ``trim`` fixes the end trimmed."""
        _check_limit(self._name, n, trim)
        op: dict[str, Any] = {"op": "limit", "limit": n}
        if trim:
            op["trim"] = trim
        self._ops.append(op)

    def __iter__(self):
        raise UserError(
            f"{self._name} is a stream: its rows are the page's, not the server's, so a handler can't read them "
            "(keep a count in a field beside it)"
        )

    def __repr__(self) -> str:
        return f"<vuka.Stream {self._name}: {len(self._ops)} operation(s) queued>"


def _check_limit(where: str, n: Any, trim: Any) -> None:
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise VukaError(f"{where}: a limit is an int, 0 (none) or more, not {n!r}")
    if trim not in (None, "start", "end"):
        raise VukaError(f"{where}: trim is 'start', 'end' or None, not {trim!r}")
    if trim and not n:
        raise VukaError(f"{where}: trim is a limit's: set the limit")


class Stream:
    """A stream: a list the page keeps, which handlers change by operations.

    ``messages: vuka.Stream[Message]`` keys rows by ``id``;
    ``vuka.Stream(key="uid", limit=200, trim="end")[Message]`` sets the
    key (a dotted path), the most rows the page keeps and the end the
    limit trims. In a handler the field is a :class:`StreamOps`. The
    markup's container is a loop over ``messages.Rows()``, all its
    element holds: ``<ul>for _, m := range messages.Rows() {<li key={m.id}>…</li>}</ul>``.
    """

    def __init__(self, key: str = "id", *, limit: int = 0, trim: str | None = None):
        if not isinstance(key, str) or not key or "" in key.split("."):
            raise VukaError(f"vuka.Stream(key=…): a key is a field name or a dotted path, not {key!r}")
        _check_limit("vuka.Stream", limit, trim)
        self._binding = StreamBinding(tuple(key.split(".")), limit, trim)

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[StreamOps, StreamBinding()]

    def __getitem__(self, tp: Any) -> Any:
        return Annotated[StreamOps, self._binding]


def Presence(topic: str | None = None, *, field: str | None = None) -> Any:
    """A presence list: the members of a topic, which the engine fills when the page renders.

    ``online: vuka.Presence("lobby")`` lists the topic ``lobby``;
    ``vuka.Presence(field="room")`` the topic a field holds. The list is
    ``[{"key": …, "metas": […]}, …]``, by key, a meta per page tracking it
    (``self.track(topic, key, **meta)``). It is the engine's: a handler
    sees an empty list and never sets it.
    """
    if (topic is None) == (field is None):
        raise VukaError(
            'vuka.Presence: name the topic, vuka.Presence("lobby"), or a field holding it, vuka.Presence(field="room")'
        )
    for v in (topic, field):
        if v is not None and (not isinstance(v, str) or not v):
            raise VukaError(f"vuka.Presence: a topic or field is a non-empty string, not {v!r}")
    return Annotated[list, PresenceBinding(topic, field)]


class State:
    """A browser signal (Go's ``ui.State[T]``): state the browser keeps.

    ``open: vuka.State[bool] = False`` renders with ``False``, and from then
    on the browser owns it: markup reads it (``hidden={!open}``, ``{open}``)
    and writes it in an on… attribute (``onClick={open = !open}``) with no
    round trip. It is never in the state the handlers see: reading or
    writing ``self.open`` in a handler raises.
    """

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[tp, SignalBinding()]


class SignalField:
    """A signal's class attribute: the browser keeps its value, so an
    instance has none to read or write."""

    def __init__(self, owner: str, name: str):
        self.owner, self.name = owner, name

    def _refuse(self, what: str) -> VukaError:
        return VukaError(
            f"{self.owner}.{self.name} is a vuka.State signal: the browser keeps it, so a handler can't {what} it. "
            "Keep what the handler needs in a plain field, or pass it as the event's argument."
        )

    def __get__(self, inst: Any, owner: Any = None) -> Any:
        if inst is None:
            return self
        raise self._refuse("read")

    def __set__(self, inst: Any, value: Any) -> None:
        raise self._refuse("write")

    def __delete__(self, inst: Any) -> None:
        raise self._refuse("delete")


class Prop:
    """Reserved for embedded live components (a later milestone)."""

    def __class_getitem__(cls, tp: Any) -> Any:
        raise VukaError(
            "vuka.Prop[...] isn't supported yet: props belong to embedded live components, "
            "a later milestone of the host engine. A v0 page is one routed component."
        )


@dataclass(frozen=True)
class BindBinding:
    """The ``Annotated`` metadata of a bound field.

    ``debounce`` is the browser's wait, in milliseconds, after the last
    keystroke before it sends a write; ``None`` takes the default's (or 0).
    """

    debounce: int | None = None


_NO_DEFAULT: Any = object()


def _ms(debounce: Any) -> int | None:
    if debounce is None:
        return None
    if isinstance(debounce, timedelta):
        debounce = debounce.total_seconds() * 1000
        if debounce != int(debounce):
            raise VukaError(f"vuka.Bind(debounce=…): {debounce}ms isn't a whole number of milliseconds")
        debounce = int(debounce)
    if isinstance(debounce, bool) or not isinstance(debounce, int) or debounce < 0:
        raise VukaError(
            f"vuka.Bind(debounce=…) is a number of milliseconds (an int, 0 or more) or a timedelta, not {debounce!r}"
        )
    return debounce


class Bind:
    """Server state the page's inputs write: ``bind:value={q}`` in the markup.

    ``q: vuka.Bind[str] = ""`` binds ``q``; ``q: vuka.Bind[str] =
    vuka.Bind(debounce=300)`` waits 300ms after the last keystroke before
    the write is sent, the field starting at its type's zero value (or
    ``vuka.Bind("all", debounce=300)``'s first argument). The engine applies
    a write to the page's state itself — no Python runs — unless the page
    defines ``on_change(self, changed)``, which then runs once per write,
    ``changed`` naming the fields it changed. A bound field may be URL
    state too: ``q: vuka.Bind[vuka.Url[str]]``.
    """

    def __init__(self, default: Any = _NO_DEFAULT, *, debounce: int | timedelta | None = None):
        self.default = default
        self.debounce = _ms(debounce)

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[tp, BindBinding()]

    def __getitem__(self, tp: Any) -> Any:
        return Annotated[tp, BindBinding(self.debounce)]

    def __repr__(self) -> str:
        parts = [] if self.default is _NO_DEFAULT else [repr(self.default)]
        if self.debounce is not None:
            parts.append(f"debounce={self.debounce}")
        return f"vuka.Bind({', '.join(parts)})"


_SIZES = (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10), ("B", 1))


def parse_size(size: int | str) -> int:
    """A size in bytes: an int, or text like ``"5MB"``, ``"500KB"``, ``"1.5GB"``."""
    if isinstance(size, bool):
        raise VukaError(f"a size is bytes (an int) or text like '5MB', not {size!r}")
    if isinstance(size, int):
        n = size
    elif isinstance(size, str):
        t = size.replace(" ", "").upper()
        unit = 1
        for suffix, mult in _SIZES:
            if t.endswith(suffix):
                t, unit = t[: -len(suffix)], mult
                break
        try:
            n = int(float(t) * unit)
        except ValueError:
            raise VukaError(f"a size is bytes (an int) or text like '5MB', not {size!r}") from None
    else:
        raise VukaError(f"a size is bytes (an int) or text like '5MB', not {size!r}")
    if n <= 0:
        raise VukaError(f"a size is more than 0 bytes, not {size!r}")
    return n


class Upload:
    """An upload field: files a visitor sends, which the engine keeps.

    ``avatar: vuka.Upload`` takes any file of up to 10 MB, one at a time;
    configure it with a default::

        avatar: vuka.Upload = vuka.Upload(accept="image/*", max_size="2MB")
        docs: vuka.Upload = vuka.Upload(max_entries=3)

    ``accept`` lists what the field takes, as the HTML attribute does
    (``"image/*"``, ``".pdf"``, ``"application/pdf"``); ``max_size`` is the
    largest file (bytes, or text like ``"5MB"``); ``max_entries`` how many
    files the field holds at once (one by default: a new file replaces the
    one held). The markup renders its control with
    ``<input type="file" upload={avatar}/>`` and reads its files as
    ``avatar.entries`` (each ``name``, ``size``, ``type``, ``progress``,
    ``done``), ``avatar.error`` (why the last file was refused: ``max``,
    ``accept``, ``entries``, ``failed``) and ``avatar.busy``. The engine
    keeps the files and enforces the limits before your code hears of a
    file; an event reads them with ``ctx.uploads("avatar")``. The field
    is never part of the page's state.
    """

    def __init__(self, accept: str = "", max_size: int | str | None = None, max_entries: int = 1):
        if not isinstance(accept, str):
            raise VukaError(f"vuka.Upload(accept=…): a string like 'image/*', not {accept!r}")
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise VukaError(
                f"vuka.Upload(max_entries=…): how many files the field holds, 1 or more, not {max_entries!r}"
            )
        self.accept = accept.strip()
        self.max_size = parse_size(max_size) if max_size is not None else None
        self.max_entries = max_entries

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": "upload"}
        if self.accept:
            out["accept"] = self.accept
        if self.max_size is not None:
            out["max_size"] = self.max_size
        if self.max_entries != 1:
            out["max_entries"] = self.max_entries
        return out

    def __repr__(self) -> str:
        return f"vuka.Upload(accept={self.accept!r}, max_size={self.max_size!r}, max_entries={self.max_entries!r})"
