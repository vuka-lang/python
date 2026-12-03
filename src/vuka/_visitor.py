"""``vuka.Visitor``: the browser a call is for, and its session.

The engine owns the visitor's session — the cookie, the store, its id —
as a Go app's auth module owns its sign-in session; a page never sees or
sets a cookie. Every call carries the visitor (the protocol's
``"visitor"``, with the ``session`` capability), and a call writes the
session by changing the visitor, which the SDK sends back as the result's
``"session"``::

    @vuka.live("/")
    class Shop(vuka.Live):
        cart: int = 0

        def mount(self, ctx: vuka.Context):
            self.cart = ctx.visitor.get("cart", 0)

        def add(self, ctx: vuka.Context):
            self.cart += 1
            ctx.visitor["cart"] = self.cart       # kept for the next request

    @vuka.post("/login")
    def login(req: vuka.Request):
        ...                                       # the password checked
        req.visitor["user_id"] = user.id
        req.visitor.cycle()                       # a new session id: a sign-in
        return vuka.Response(303, headers={"Location": "/"})

A visitor is a mapping of the session's values (JSON values). ``id`` names
the session — stable across the visitor's pages, tabs and requests until
it is cycled, and not the page's ``ctx.session`` — and ``user`` is the
signed-in identity once the engine signs users in for host apps (``None``
until then).

Who may write: ``mount``, events, ``update`` and endpoints. ``info`` runs
for every page a topic reaches and guards decide without changing
anything, so theirs is read-only. :meth:`Visitor.cycle` sets a new cookie,
which needs an HTTP response: an endpoint, or ``mount`` in the page's
first render — not an event over the page's socket.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, MutableMapping
from typing import Any

from ._errors import VukaError
from ._live import to_json

#: The calls that may write the session, and those of them that may cycle it.
WRITERS = frozenset({"mount", "event", "update", "request"})
CYCLERS = frozenset({"mount", "request"})


class Visitor(MutableMapping[str, Any]):
    """The browser a call is for: its session's ``id`` and values, and its ``user``."""

    __slots__ = ("_call", "_cycle", "_deleted", "_set", "_values", "id", "user")

    def __init__(self, id: str = "", values: Mapping[str, Any] | None = None, user: Any = None, *, call: str = ""):
        #: the session's id ("" when the engine keeps none for this browser)
        self.id = id
        #: the signed-in identity; None until the engine signs users in for host apps
        self.user = user
        self._values = dict(values or {})
        self._call = call
        self._set: dict[str, Any] = {}
        self._deleted: set[str] = set()
        self._cycle = False

    def __repr__(self) -> str:
        return f"<vuka.Visitor {self.id[:12] or '(none)'} {sorted(self._values)}>"

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def _writable(self, what: str) -> None:
        if self._call not in WRITERS:
            raise VukaError(
                f"vuka.Visitor: {what} in {self._call or 'this call'}: the session is written from mount, "
                "an event, update or an endpoint (info and guards read it)"
            )
        if not self.id:
            raise VukaError(f"vuka.Visitor: {what}: the engine keeps no session for this browser")

    def __setitem__(self, key: str, value: Any) -> None:
        if not isinstance(key, str) or not key:
            raise TypeError(f"vuka.Visitor: a session value's name is a non-empty string, not {key!r}")
        self._writable(f"visitor[{key!r}] = …")
        value = to_json(value, f"the session value {key!r}")
        self._values[key] = value
        self._set[key] = value
        self._deleted.discard(key)

    def __delitem__(self, key: str) -> None:
        self._writable(f"del visitor[{key!r}]")
        del self._values[key]
        self._set.pop(key, None)
        self._deleted.add(key)

    def cycle(self) -> None:
        """Give the session a new id and cookie, its values kept: what a sign-in does,
        so a session id planted before it is worthless after it."""
        self._writable("cycle()")
        if self._call not in CYCLERS:
            raise VukaError(
                f"vuka.Visitor: cycle() in {self._call}: a cycle sets a cookie, which needs an HTTP "
                "response — an endpoint, or mount in the page's first render — not a live page's socket"
            )
        self._cycle = True

    def writes(self) -> dict[str, Any] | None:
        """The call's writes as the result's ``"session"``; None for none."""
        out: dict[str, Any] = {}
        if self._set:
            out["set"] = dict(self._set)
        if self._deleted:
            out["delete"] = sorted(self._deleted)
        if self._cycle:
            out["cycle"] = True
        return out or None


def visitor_of(params: Mapping[str, Any], call: str) -> Visitor:
    """The visitor a call's params carry: an empty one when the engine sent none
    (one predating the ``session`` capability)."""
    v = params.get("visitor")
    if not isinstance(v, dict):
        return Visitor(call=call)
    vid, values = v.get("id"), v.get("values")
    return Visitor(
        vid if isinstance(vid, str) else "",
        values if isinstance(values, dict) else {},
        v.get("user"),
        call=call,
    )


def with_writes(out: dict[str, Any], visitor: Visitor | None) -> dict[str, Any]:
    """``out`` with the visitor's writes as its ``"session"``."""
    if visitor is not None:
        w = visitor.writes()
        if w is not None:
            out["session"] = w
    return out
