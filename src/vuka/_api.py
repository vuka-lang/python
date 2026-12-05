"""APIs other clients call: ``vuka.api(prefix, cors=…)`` (vuka-lang/web#188).

A mobile app, a partner's server or a script on another origin calls the
app's endpoints under a prefix the app declares, as a Go app declares
``web.TokenOnly`` and ``web.CORS``::

    vuka.api("/api/", cors=vuka.CORS(origins=["https://shop.example"]))

The engine does the rest before the app hears of a request. Under a
token-only prefix (the default) the request's cookies are taken off and
its answer sets none, so a browser's session never signs it in and a
cross-site script can't ride it; the request signs in with its
``Authorization: Bearer`` header alone — a token the app issued
(:func:`vuka.tokens.issue`) or a JWT another service signed (the
``[jwt]`` table, ``@vuka.users(jwt=True)``) — and its endpoint sees that
header in ``req.headers["authorization"]``. ``cors`` lets the listed
origins' scripts read the answers: the engine answers their preflights.
Pages need the visitor's cookie, so no page may live under a token-only
prefix.
"""

from __future__ import annotations

import datetime
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._errors import VukaError


@dataclass(frozen=True)
class CORS:
    """What other origins may do under an API prefix (Go's ``web.CORSConfig``).

    ``origins`` are the origins allowed, exactly as a browser sends them
    (``"https://shop.example"``), or ``["*"]`` for any; ``methods`` default
    to GET, HEAD and POST; ``headers`` a request may carry besides the
    safelisted ones default to Content-Type (and Authorization under a
    token-only prefix), ``"*"`` for any; ``expose_headers`` are the
    response headers a script may read; ``credentials`` lets the origins
    send cookies (never with ``"*"``, never under a token-only prefix);
    ``max_age`` is how long a browser keeps a preflight's answer (5
    minutes; seconds, a timedelta or ``"10m"``, negative for never).
    """

    origins: tuple[str, ...]
    methods: tuple[str, ...] = ()
    headers: tuple[str, ...] = ()
    expose_headers: tuple[str, ...] = ()
    credentials: bool = False
    max_age: Any = None

    def __init__(
        self,
        origins: Any,
        *,
        methods: Any = (),
        headers: Any = (),
        expose_headers: Any = (),
        credentials: bool = False,
        max_age: Any = None,
    ) -> None:
        set_ = object.__setattr__
        set_(self, "origins", _strings("origins", origins))
        set_(self, "methods", _strings("methods", methods))
        set_(self, "headers", _strings("headers", headers))
        set_(self, "expose_headers", _strings("expose_headers", expose_headers))
        set_(self, "credentials", bool(credentials))
        set_(self, "max_age", max_age)
        if not self.origins:
            raise VukaError('vuka.CORS: no origins: list the origins allowed ("https://shop.example"), or ["*"]')

    def manifest(self) -> dict[str, Any]:
        m: dict[str, Any] = {"origins": list(self.origins)}
        for k in ("methods", "headers", "expose_headers"):
            if v := getattr(self, k):
                m[k] = list(v)
        if self.credentials:
            m["credentials"] = True
        if self.max_age is not None:
            m["max_age"] = _duration(self.max_age)
        return m


def _strings(name: str, v: Any) -> tuple[str, ...]:
    if isinstance(v, str):
        v = (v,)
    out = tuple(v or ())
    for s in out:
        if not isinstance(s, str) or not s:
            raise TypeError(f"vuka.CORS: {name} holds {s!r}: each is a non-empty string")
    return out


def _duration(v: Any) -> str:
    if isinstance(v, datetime.timedelta):
        v = v.total_seconds()
    if isinstance(v, bool):
        raise TypeError(f'vuka.CORS: max_age={v!r}: seconds, a timedelta or a string ("10m")')
    if isinstance(v, (int, float)):
        return f"{round(v * 1000)}ms"
    if isinstance(v, str) and v:
        return v
    raise TypeError(f'vuka.CORS: max_age={v!r}: seconds, a timedelta or a string ("10m")')


@dataclass(frozen=True)
class API:
    prefix: str
    token_only: bool
    cors: CORS | None
    where: str
    module: str
    limit: dict[str, Any] | None = None

    def manifest(self) -> dict[str, Any]:
        m: dict[str, Any] = {"prefix": self.prefix}
        if self.token_only:
            m["token_only"] = True
        if self.cors is not None:
            m["cors"] = self.cors.manifest()
        if self.limit is not None:
            m["limit"] = self.limit
        return m


#: The app's API prefixes, by prefix.
_registry: dict[str, API] = {}


def _base(prefix: str) -> str:
    return prefix.rstrip("/") or "/"


def api(
    prefix: str,
    *,
    cors: CORS | dict[str, Any] | None = None,
    token_only: bool = True,
    limit: Any = None,
) -> API:
    """Declare the endpoints under ``prefix`` (``"/api/"`` covers /api and every
    path under it) an API other clients call.

    ``token_only`` (the default) keeps the visitor's cookies off: requests
    sign in with ``Authorization: Bearer`` alone (:mod:`vuka.tokens`, or a
    JWT the ``[jwt]`` table verifies) and their endpoints see the header.
    ``cors`` (a :class:`CORS`, or its keywords as a dict) lets other
    origins' scripts read the answers. ``limit`` (a :class:`vuka.Limit`)
    rate-limits the prefix: one budget shared by the endpoints and raw
    requests under it, unless one declares its own. Declare it once, at
    module level.
    """
    frame = sys._getframe(1)
    where = f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}"
    module = frame.f_globals.get("__name__", "")
    if (
        not isinstance(prefix, str)
        or not prefix.startswith("/")
        or prefix.startswith("//")
        or any(c in prefix for c in "?#{}")
    ):
        raise VukaError(f'{where}: vuka.api({prefix!r}): a path prefix of the app ("/api/")')
    if isinstance(cors, dict):
        cors = CORS(**cors)
    if cors is not None and not isinstance(cors, CORS):
        raise VukaError(f"{where}: vuka.api({prefix!r}, cors={cors!r}): a vuka.CORS(origins=[…]) or its keywords")
    from ._limit import check as _check_limit

    lim = _check_limit(limit, f"{where}: vuka.api({prefix!r})")
    if not token_only and cors is None and lim is None:
        raise VukaError(f"{where}: vuka.api({prefix!r}, token_only=False): give cors= or limit=, or leave token_only on")
    if cors is not None and cors.credentials and token_only:
        raise VukaError(
            f"{where}: vuka.api({prefix!r}): cors credentials under a token-only prefix, which takes cookies off; "
            "drop credentials (a token API sends Authorization), or pass token_only=False"
        )
    spec = API(prefix, bool(token_only), cors, where, module, lim)
    old = _registry.get(_base(prefix))
    if old is not None and old.module != module:
        raise VukaError(f"{where}: vuka.api({prefix!r}): the prefix is declared at {old.where} already")
    _registry[_base(prefix)] = spec
    return spec


def manifest() -> list[dict[str, Any]]:
    """The manifest's ``api``."""
    return [a.manifest() for a in _registry.values()]


def apis() -> list[API]:
    return list(_registry.values())


def forget(modules: Any) -> None:
    """Drop the prefixes declared by ``modules``: they are about to load again (the dev loop)."""
    gone = set(modules)
    for k, a in list(_registry.items()):
        if a.module in gone:
            del _registry[k]


def reset() -> None:
    """No API prefixes (tests)."""
    _registry.clear()


def check_routes(routes: Any) -> None:
    """A page under a token-only prefix is a startup error: its requests would carry no cookie."""
    for a in _registry.values():
        if not a.token_only:
            continue
        base = _base(a.prefix)
        for r in routes:
            lit = r.split("{", 1)[0]
            p = lit.rstrip("/") or "/"
            if base == "/" or p == base or p.startswith(base + "/") or lit.startswith(base + "/"):
                raise VukaError(
                    f"{a.where}: vuka.api({a.prefix!r}) is token-only, and the page {r} lies under it: "
                    "a page needs the visitor's cookie; keep pages off the prefix"
                )
