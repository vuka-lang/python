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
signed-in user, as the app's ``@vuka.users`` loader returned it, or
``None`` (``vuka._identity``): :meth:`Visitor.sign_in` and
:meth:`Visitor.sign_out` change it.

Who may write: ``mount``, events, ``update`` and endpoints. ``info`` runs
for every page a topic reaches and guards decide without changing
anything, so theirs is read-only. :meth:`Visitor.cycle` sets a new cookie,
which needs an HTTP response: an endpoint, or ``mount`` in the page's
first render — not an event over the page's socket.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, MutableMapping
from contextvars import ContextVar
from typing import Any

from ._errors import VukaError
from ._live import to_json

#: The calls that may write the session, and those of them that may cycle it.
WRITERS = frozenset({"mount", "event", "update", "request"})
CYCLERS = frozenset({"mount", "request"})


#: The visitor of the call being served on this thread (or coroutine): what
#: vuka.sign_in and its kin write to. Set by visitor_of, cleared after each call.
_current: ContextVar[Visitor | None] = ContextVar("vuka_visitor", default=None)


def current() -> Visitor | None:
    """The visitor of the call being served; None outside a handler."""
    return _current.get()


class Visitor(MutableMapping[str, Any]):
    """The browser a call is for: its session's ``id`` and values, and its ``user``."""

    __slots__ = (
        "_call",
        "_cycle",
        "_deleted",
        "_login",
        "_set",
        "_sign_in",
        "_sign_out",
        "_user",
        "_values",
        "call_ref",
        "id",
    )

    def __init__(
        self,
        id: str = "",
        values: Mapping[str, Any] | None = None,
        user: Any = None,
        *,
        call: str = "",
        call_ref: str = "",
    ):
        #: the session's id ("" when the engine keeps none for this browser)
        self.id = id
        #: the engine's signed-in identity ({"id", "perms", "roles", "record"}), None for anonymous
        self._user = user if isinstance(user, Mapping) else None
        #: the engine's name for this call, which login_wait gives back
        self.call_ref = call_ref
        self._values = dict(values or {})
        self._call = call
        self._set: dict[str, Any] = {}
        self._deleted: set[str] = set()
        self._cycle = False
        self._sign_in: str | None = None
        self._sign_out = False
        self._login: dict[str, Any] | None = None

    # -- identity (vuka._identity)

    @property
    def user(self) -> Any:
        """The signed-in user, as the app's ``@vuka.users`` loader returned it; None for anonymous."""
        from ._identity import record_of

        return record_of(self._user)

    @property
    def user_id(self) -> str | None:
        """The signed-in user's id; None for anonymous."""
        return self._user.get("id") if self._user else None

    @property
    def perms(self) -> list[str]:
        """The signed-in user's perms, its roles' included; [] for anonymous."""
        return list(self._user.get("perms") or []) if self._user else []

    @property
    def roles(self) -> list[str]:
        """The signed-in user's roles; [] for anonymous."""
        return list(self._user.get("roles") or []) if self._user else []

    def can(self, perm: str) -> bool:
        """Whether the signed-in user has ``perm``, directly or by a wildcard (``orders.*``, ``*``)."""
        from ._identity import perm_match

        return any(perm_match(p, perm) for p in self.perms)

    def _rotates(self, what: str) -> None:
        if self._call not in CYCLERS:
            raise VukaError(
                f"vuka.Visitor: {what} in {self._call}: it sets a cookie, which needs an HTTP "
                "response — an endpoint, or mount in the page's first render — not a live page's socket"
            )

    def sign_in(self, user_id: Any, *, login: str | None = None) -> None:
        """Sign the visitor in as ``user_id`` once the call returns: the engine loads the user
        (``@vuka.users``), gives the session a new id and cookie, its values kept, and reloads
        the visitor's other live pages. ``login`` counts it as a successful password check."""
        from . import _identity

        if _identity.loader is None:
            raise VukaError("vuka.sign_in: the app has no @vuka.users loader, which the engine loads the user with")
        if user_id is None or user_id == "" or isinstance(user_id, bool):
            raise TypeError(f"vuka.sign_in: a user's id, not {user_id!r}")
        self._writable("sign_in()")
        self._rotates("sign_in()")
        self._sign_in, self._sign_out = str(user_id), False
        if login is not None:
            self._login = {"login": str(login), "user": str(user_id), "ok": True}

    def sign_out(self) -> None:
        """End the visitor's session once the call returns — its sign-in and values — and begin
        another; the user's cached copy is dropped. Nothing when nobody is signed in."""
        self._writable("sign_out()")
        if self._user is None:
            return
        self._rotates("sign_out()")
        self._sign_out, self._sign_in = True, None

    def login_failed(self, login: str, user_id: Any = None) -> None:
        """Count a failed password check of ``login`` (and of the account ``user_id`` it found)."""
        if self._call not in WRITERS:
            raise VukaError(f"vuka.login_failed in {self._call or 'this call'}: an endpoint, mount, an event or update")
        self._login = {"login": str(login), "ok": False}
        if user_id is not None:
            self._login["user"] = str(user_id)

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
        if self._sign_in is not None:
            out["sign_in"] = {"user": self._sign_in}
        if self._sign_out:
            out["sign_out"] = True
        if self._login is not None:
            out["login"] = dict(self._login)
        return out or None


def visitor_of(params: Mapping[str, Any], call: str) -> Visitor:
    """The visitor a call's params carry: an empty one when the engine sent none
    (one predating the ``session`` capability)."""
    v = params.get("visitor")
    if not isinstance(v, dict):
        out = Visitor(call=call)
    else:
        vid, values, ref = v.get("id"), v.get("values"), v.get("call")
        out = Visitor(
            vid if isinstance(vid, str) else "",
            values if isinstance(values, dict) else {},
            v.get("user"),
            call=call,
            call_ref=ref if isinstance(ref, str) else "",
        )
    _current.set(out)
    return out


def with_writes(out: dict[str, Any], visitor: Visitor | None) -> dict[str, Any]:
    """``out`` with the visitor's writes as its ``"session"``."""
    if visitor is not None:
        w = visitor.writes()
        if w is not None:
            out["session"] = w
    return out
