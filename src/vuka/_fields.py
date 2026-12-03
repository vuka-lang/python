"""Field role markers: ``vuka.Url[T]``, ``vuka.Stream[T]``, ``vuka.Presence(…)``,
and the reserved ``State`` / ``Prop``.

A plain annotated field is server state. A marker changes a field's role;
underneath it is ``typing.Annotated[T, marker]``, so ``T`` stays the type
an editor and a type checker see.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any

from ._errors import VukaError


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
                raise ValueError(f"{self._name}.{op}: row {i} has no key at {'.'.join(self._binding.key)}: {j!r}")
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
            raise TypeError(f"{self._name}.insert_at: a position is an int, not {at!r}")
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
                raise ValueError(f"{self._name}.delete: {k!r} is no key and no row with one")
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
        raise TypeError(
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
    """Reserved: a browser signal (Go's ``ui.State[T]``).

    Host components get signals in milestone 2, when the engine's manifest
    has the "signal" state kind; until then using it is a startup error.
    """

    def __class_getitem__(cls, tp: Any) -> Any:
        raise VukaError(
            "vuka.State[...] isn't supported yet: browser signals for host components "
            'need milestone 2 engine support (the manifest\'s "signal" kind), which is pending. '
            "Use a plain field (server state) for now."
        )


class Prop:
    """Reserved for embedded live components (a later milestone)."""

    def __class_getitem__(cls, tp: Any) -> Any:
        raise VukaError(
            "vuka.Prop[...] isn't supported yet: props belong to embedded live components, "
            "a later milestone of the host engine. A v0 page is one routed component."
        )
