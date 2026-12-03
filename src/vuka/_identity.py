"""Signing visitors in: ``@vuka.users``, ``vuka.sign_in``, ``ctx.user`` and the gates.

The engine keeps who a visitor is signed in as, in the visitor's session,
and loads the user from the app — as a Go app's auth module loads it
through the app's ``Users`` (vuka-lang/web#180). The app gives one loader,
the user's id in, the user (or ``None``) out; services are injected::

    @dataclass
    class User:
        id: str
        name: str
        perms: list[str]

    @vuka.users
    def load(id: str, db: Database) -> User | None:
        return db.user(id)

A handler signs the visitor in once it checked the password, and out::

    @vuka.post("/login")
    def login(body: dict, db: Database):
        email = body["email"]
        user = db.by_email(email)
        if vuka.login_wait(email, user and user.id) is not None:
            return vuka.Response(303, headers={"Location": "/login?error=throttled"})
        if user is None or not check_password(body["password"], user.hash):
            vuka.login_failed(email, user and user.id)
            return vuka.Response(303, headers={"Location": "/login?error=invalid"})
        vuka.sign_in(user.id, login=email)
        return vuka.Response(303, headers={"Location": "/"})

    @vuka.post("/logout")
    def logout():
        vuka.sign_out()
        return vuka.Response(303, headers={"Location": "/"})

``ctx.user`` (``req.visitor.user`` in an endpoint, ``ctx.user`` in a
guard) is the signed-in user as the loader returned it — a dataclass the
loader is annotated to return is built again from its fields — or
``None``; ``ctx.visitor.can("orders.read")`` checks a perm. A user's
perms and roles are its ``perms`` and ``roles`` (attributes or keys);
``@vuka.users(roles={"clerk": ["orders.*"]})`` gives a role's perms.

Pages and endpoints that need a sign-in say so, and the engine checks it
before the app hears of the request (Go's ``@auth.Required`` /
``@auth.Requires``)::

    @vuka.live("/account", guards=[vuka.require_user])
    @vuka.live("/orders", guards=[vuka.requires("orders.read"), owner])
    @vuka.get("/api/me", auth=vuka.require_user)

An anonymous visitor's page visit goes to the loader's ``login`` page
(``"/login"``) with ``?next=``; a visitor without the perms gets 403.

The rules are the Go auth module's: a sign-in or sign-out sets a cookie,
so it happens in an endpoint or a page's first-render ``mount`` — not an
event over a live page's socket; a sign-in rotates the session (its
values kept) and reloads the visitor's other live pages; a sign-out ends
the session. The engine caches a loaded user for ``cache`` (none by
default: once per request); after changing a user's perms or record,
``vuka.refresh_user(id)`` drops it, and the user's live pages load it
again. Failed logins (``vuka.login_failed``) are throttled per login, per
account and per client address — 5 per login and 50 per address in 15
minutes, ``throttle=`` to change — and a sign-in of a locked login is
answered 429 by the engine; ``vuka.login_wait`` asks first.
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import datetime
import inspect
import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _aio
from ._errors import HandlerError, UserError, VukaError

# -- gates -------------------------------------------------------------------


@dataclass(frozen=True)
class Gate:
    """What a page or an endpoint needs of the visitor, checked by the engine:
    :data:`require_user`, :func:`requires`, :func:`requires_any`."""

    require: str | None = None
    perms: tuple[str, ...] = ()
    any: bool = False

    def manifest(self) -> dict[str, Any]:
        if self.require:
            return {"require": self.require}
        return {"requires_any" if self.any else "requires": list(self.perms)}

    def __repr__(self) -> str:
        if self.require:
            return "vuka.require_user"
        return f"vuka.{'requires_any' if self.any else 'requires'}({', '.join(map(repr, self.perms))})"


#: A gate needing a signed-in visitor.
require_user = Gate(require="user")


def _perms(fn: str, perms: tuple[str, ...]) -> tuple[str, ...]:
    if not perms:
        raise VukaError(f"vuka.{fn}(): name a perm (a sign-in alone is vuka.require_user)")
    for p in perms:
        if not isinstance(p, str) or not p:
            raise TypeError(f"vuka.{fn}: a perm is a non-empty string, not {p!r}")
    return perms


def requires(*perms: str) -> Gate:
    """A gate needing a signed-in visitor with every one of ``perms``
    (``"orders.*"`` in the user's perms grants everything under orders, ``"*"`` everything)."""
    return Gate(perms=_perms("requires", perms))


def requires_any(*perms: str) -> Gate:
    """A gate needing a signed-in visitor with at least one of ``perms``."""
    return Gate(perms=_perms("requires_any", perms), any=True)


def split_gates(guards: Any, where: str) -> tuple[Gate | None, Any]:
    """A page's ``guards=`` as its gate (at most one) and its guards."""
    if guards is None:
        return None, ()
    if not isinstance(guards, (tuple, list)):
        guards = (guards,)
    gates = [g for g in guards if isinstance(g, Gate)]
    if len(gates) > 1:
        raise VukaError(f"{where}: guards= holds {len(gates)} gates ({', '.join(map(repr, gates))}); give one")
    return (gates[0] if gates else None), tuple(g for g in guards if not isinstance(g, Gate))


def check_gate(auth: Any, where: str) -> Gate | None:
    """An endpoint's ``auth=``: a gate or None."""
    if auth is None or isinstance(auth, Gate):
        return auth
    raise VukaError(f"{where}: auth={auth!r}: a gate is vuka.require_user, vuka.requires(…) or vuka.requires_any(…)")


def perm_match(p: str, perm: str) -> bool:
    """Whether the granted perm ``p`` covers ``perm``: equal, ``*``, or ``x.*`` for perm under x."""
    if p == perm or p == "*":
        return True
    return p.endswith(".*") and perm.startswith(p[:-1])


# -- the loader ----------------------------------------------------------------


@dataclass
class UsersSpec:
    func: Any
    where: str
    source: str
    returns: Any  # the dataclass the loader returns, else None
    config: dict[str, Any]
    #: each parameter after the id: its injected type, once planned
    slots: list[tuple[inspect.Parameter, Any]] = field(default_factory=list)

    def manifest(self) -> dict[str, Any]:
        return dict(self.config)


#: The app's loader (one per app); None until ``@vuka.users`` runs.
loader: UsersSpec | None = None


def _duration(name: str, v: Any) -> str:
    if isinstance(v, datetime.timedelta):
        v = v.total_seconds()
    if isinstance(v, bool):
        raise TypeError(f'@vuka.users: {name}={v!r}: a duration is seconds, a timedelta or a string ("5m")')
    if isinstance(v, (int, float)):
        return f"{round(v * 1000)}ms"
    if isinstance(v, str) and v:
        return v
    raise TypeError(f'@vuka.users: {name}={v!r}: a duration is seconds, a timedelta or a string ("5m")')


def users(
    func: Any = None,
    *,
    cache: Any = None,
    login: str | None = None,
    roles: Mapping[str, list[str]] | None = None,
    throttle: Mapping[str, Any] | None = None,
    live_recheck: Any = None,
    failed_login_time: Any = None,
    token_ttl: Any = None,
    jwt: bool = False,
) -> Any:
    """Declare the app's user loader: ``@vuka.users`` or ``@vuka.users(cache="5m", …)``.

    The loader takes the user's id (a ``str``) first, then services by
    annotation, and returns the user — a dataclass or a dict — or
    ``None`` when there is none (a session signed in as it is signed out).
    It may be an ``async def``.

    ``cache`` keeps a loaded user that long in the engine (seconds, a
    timedelta or ``"5m"``; none by default: once per request);
    ``login`` is where a gated page sends an anonymous visitor
    (``"/login"``); ``roles`` maps a role to its perms; ``throttle`` is
    ``{"per_login": 5, "per_ip": 50, "window": "15m"}``;
    ``live_recheck`` how often a live page loads its user again (60s);
    ``failed_login_time`` the least time a failed login's answer takes
    (300ms). They are the Go auth module's settings, with its defaults.

    ``token_ttl`` is how long a bearer token :func:`vuka.tokens.issue`
    makes lasts (30 days); ``jwt=True`` declares the ``[jwt]`` table of
    ``vuka.toml`` (``key``, ``public_key``, ``issuer``, ``audience``,
    ``leeway``; ``JWT_KEY`` and the like from the environment) whose
    settings verify bearer JWTs another service signed (:mod:`vuka.tokens`).
    """
    if func is None:
        return lambda f: users(
            f, cache=cache, login=login, roles=roles, throttle=throttle,
            live_recheck=live_recheck, failed_login_time=failed_login_time, token_ttl=token_ttl, jwt=jwt,
        )  # fmt: skip
    global loader
    if not isinstance(func, types.FunctionType):
        raise VukaError(f"@vuka.users on {func!r}: the loader is a plain function: def load(id: str) -> User | None")
    code = func.__code__
    where = f"{Path(code.co_filename).name}:{code.co_firstlineno}"
    what = f"{where}: @vuka.users on {func.__qualname__}"
    if inspect.isasyncgenfunction(func) or inspect.isgeneratorfunction(func):
        raise VukaError(f"{what}: it is a generator; the loader is a def or an async def returning the user")
    ps = list(inspect.signature(func).parameters.values())
    if not ps or ps[0].kind not in (ps[0].POSITIONAL_ONLY, ps[0].POSITIONAL_OR_KEYWORD):
        raise VukaError(f"{what}: the loader takes the user's id first: def {func.__name__}(id: str, …)")
    config: dict[str, Any] = {}
    if cache is not None:
        config["user_cache"] = _duration("cache", cache)
    if live_recheck is not None:
        config["live_recheck"] = _duration("live_recheck", live_recheck)
    if failed_login_time is not None:
        config["failed_login_time"] = _duration("failed_login_time", failed_login_time)
    if token_ttl is not None:
        config["token_ttl"] = _duration("token_ttl", token_ttl)
    if jwt:
        _declare_jwt()
    if login is not None:
        if not isinstance(login, str) or not login.startswith("/"):
            raise VukaError(f'{what}: login={login!r}: a path of the app ("/login")')
        config["login"] = login
    if roles is not None:
        config["roles"] = {str(r): list(ps_) for r, ps_ in roles.items()}
    if throttle is not None:
        t = dict(throttle)
        unknown = set(t) - {"per_login", "per_ip", "window"}
        if unknown:
            raise VukaError(f"{what}: throttle: unknown keys {sorted(unknown)} (per_login, per_ip, window)")
        config["throttle"] = {
            "per_login": int(t.get("per_login", 5)),
            "per_ip": int(t.get("per_ip", 50)),
            "window": _duration("throttle window", t.get("window", "15m")),
        }
    source = f"{getattr(func, '__module__', '?')}.{func.__qualname__}"
    if loader is not None and loader.source != source:
        raise VukaError(
            f"{what}: the app's users are loaded by {loader.source} ({loader.where}) already; give one loader"
        )
    loader = UsersSpec(func=func, where=where, source=source, returns=_returns(func), config=config)
    func.__vuka_users__ = loader  # type: ignore[attr-defined]
    return func


@dataclass
class JwtConfig:
    """``[jwt]``: how the engine verifies bearer JWTs another service signed
    (Go's ``auth.JWT``): ``key`` (HS256's secret, at least 32 bytes) or
    ``public_key`` (RS256's, a PEM block or a PEM file's path), one of them;
    ``issuer`` and ``audience`` a token must carry when set; ``leeway`` the
    clock skew allowed (a minute when zero)."""

    key: str = ""
    public_key: str = ""
    issuer: str = ""
    audience: str = ""
    leeway: datetime.timedelta = datetime.timedelta(0)


def _declare_jwt() -> None:
    from . import config as _config

    _config.section("jwt", JwtConfig)


def _returns(func: Any) -> Any:
    """The dataclass the loader is annotated to return (``User | None``), else None."""
    try:
        ret = typing.get_type_hints(func).get("return")
    except Exception:  # noqa: BLE001 — an annotation that doesn't resolve: records stay dicts
        return None
    cands = typing.get_args(ret) if typing.get_origin(ret) in (typing.Union, types.UnionType) else (ret,)
    for c in cands:
        if isinstance(c, type) and dataclasses.is_dataclass(c):
            return c
    return None


def forget(modules: Any) -> None:
    """Drop the loader when its module is reloaded (the dev loop)."""
    global loader
    if loader is not None and loader.source.rsplit(".", 1)[0] in set(modules):
        loader = None


def reset() -> None:
    """No loader (tests)."""
    global loader
    loader = None


def plan(graph: Any) -> None:
    """The loader's parameters after the id checked against the providers."""
    from ._di import _hints, _strip

    if loader is None:
        return
    hints = _hints(loader.func, loader.where, "the user loader")
    slots = []
    for prm in list(inspect.signature(loader.func).parameters.values())[1:]:
        tp = _strip(hints.get(prm.name, inspect.Parameter.empty))
        if isinstance(tp, type) and tp in graph.providers:
            slots.append((prm, tp))
            continue
        if prm.default is not prm.empty:
            continue
        if tp is inspect.Parameter.empty:
            raise VukaError(
                f"{loader.where}: the user loader's parameter {prm.name} has no annotation; its parameters after "
                "the id are provided services, by annotation"
            )
        raise VukaError(f"{loader.where}: the user loader's parameter {prm.name}: {graph._missing(tp)}")
    if not _aio.is_async(loader.func):
        graph._check_sync_handler(loader.where, "the user loader", slots)
    loader.slots = slots


def load_user(params: Mapping[str, Any], container: Any) -> dict[str, Any] | concurrent.futures.Future[Any]:
    """The engine's load_user: ``{"user", "perms", "roles"}``, ``{"user": null}`` for none."""
    from ._di import CallScope, Context

    spec = loader
    if spec is None:
        raise HandlerError("unknown_method", "load_user: the app has no @vuka.users loader")
    uid = params.get("id")
    if not isinstance(uid, str) or not uid:
        raise HandlerError("bad_params", "load_user: id is a non-empty string")
    ctx = Context(call="load_user")
    if _aio.is_async(spec.func):

        async def run() -> dict[str, Any]:
            scope = CallScope(ctx)
            try:
                kw = {prm.name: await container._aresolve(tp, scope) for prm, tp in spec.slots}
                out = await spec.func(uid, **kw)
            except BaseException as e:
                await scope.aclose(e)
                raise
            await scope.aclose(None)
            return result_of(out, spec.where)

        return _aio.submit(run())
    scope = CallScope(ctx)
    try:
        kw = {prm.name: container._resolve(tp, scope) for prm, tp in spec.slots}
        out = spec.func(uid, **kw)
    except BaseException as e:
        scope.close(e)
        raise
    scope.close(None)
    return result_of(out, spec.where)


def result_of(user: Any, where: str | None = None) -> dict[str, Any]:
    """What the loader returned as load_user's result."""
    from ._live import to_json

    if user is None:
        return {"user": None}
    what = f"the user loader ({where})" if where else "the user loader"
    try:
        rec = to_json(user, f"the user returned by {what}")
    except UserError as e:
        raise UserError(e.message, where=where) from None
    if not isinstance(rec, dict):
        raise UserError(
            f"{what} returned {type(user).__name__} {user!r}: return a dataclass or a dict (or None: no such user)",
            where=where,
        )
    out: dict[str, Any] = {"user": rec}
    for k in ("perms", "roles"):
        v = rec.get(k)
        if v is None:
            continue
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise UserError(f"{what} returned a user whose {k} is {v!r}: a list of non-empty strings", where=where)
        out[k] = v
    return out


def record_of(raw: Any) -> Any:
    """A visitor's ``user`` as the app sees it: the loader's dataclass built
    again from the record the engine kept, else the record (a dict); None."""
    if not isinstance(raw, Mapping):
        return None
    rec = raw.get("record")
    spec = loader
    cls = spec.returns if spec is not None else None
    if cls is not None and isinstance(rec, Mapping):
        names = {f.name for f in dataclasses.fields(cls) if f.init}
        try:
            return cls(**{k: v for k, v in rec.items() if k in names})
        except TypeError:
            return rec
    return rec


# -- the calls a handler makes -------------------------------------------------


def _current() -> Any:
    from ._visitor import current

    v = current()
    if v is None:
        raise VukaError(
            "vuka.sign_in, sign_out and login_failed run in a handler: an endpoint, mount, an event or update"
        )
    return v


def sign_in(user_id: Any, *, login: str | None = None) -> None:
    """Sign the visitor in as ``user_id`` once this call returns (:meth:`vuka.Visitor.sign_in`).

    ``login``, what the visitor typed, counts the sign-in as a successful
    password check for the login throttle."""
    _current().sign_in(user_id, login=login)


def sign_out() -> None:
    """End the visitor's session once this call returns (:meth:`vuka.Visitor.sign_out`)."""
    _current().sign_out()


def login_failed(login: str, user_id: Any = None) -> None:
    """Count a failed password check of ``login`` (and the account it found) in the login throttle."""
    _current().login_failed(login, user_id)


@dataclass(frozen=True)
class Throttled:
    """:func:`login_wait`'s answer while the throttle holds a login: wait
    ``retry_after`` seconds; ``message`` says so."""

    retry_after: int
    message: str


def login_wait(login: str, user_id: Any = None, *, timeout: float = 10.0) -> Throttled | None:
    """Whether the login throttle holds ``login`` (and the account ``user_id``) for
    this visitor's address: a :class:`Throttled` to show, or None to go ahead and check the password.
    Asked in the handler of an endpoint, mount, or an event."""
    v = _current()
    if not v.call_ref:
        raise VukaError("vuka.login_wait: the engine gave this call no reference (an engine predating identity?)")
    from ._run import _live_conn

    if _live_conn is None:
        raise VukaError("vuka.login_wait: no engine connection")
    params: dict[str, Any] = {"call": v.call_ref, "login": str(login)}
    if user_id is not None:
        params["user"] = str(user_id)
    res = _live_conn.call("login_wait", params, timeout=timeout)
    n = int(res.get("retry_after") or 0) if isinstance(res, dict) else 0
    if n <= 0:
        return None
    return Throttled(n, str(res.get("message") or ""))


def refresh_user(user_id: Any, *, timeout: float = 10.0) -> None:
    """Drop the engine's cached copy of the user ``user_id`` after changing its perms or record:
    the next request loads it, and its live pages load it again at their next call."""
    from ._run import _live_conn

    if _live_conn is None:
        raise VukaError("vuka.refresh_user: no engine connection (call it while the app runs)")
    _live_conn.call("refresh_user", {"id": str(user_id)}, timeout=timeout)


# -- startup checks --------------------------------------------------------------

#: The calls that need the app's loader.
_NEEDS_LOADER = ("sign_in", "sign_out", "login_failed", "login_wait", "refresh_user")


def check_app(pages: Any) -> None:
    """Without a ``@vuka.users`` loader, a gate or a sign-in in the app's
    code is a startup error: the engine would have no user to load."""
    if loader is not None:
        return
    from . import _endpoints

    for p in pages:
        if p.spec.auth is not None:
            where = f"{p.display}:{p.spec.source_line}" if p.spec.source_line else p.display
            raise VukaError(
                f"{where}: {p.spec.name}'s guards hold {p.spec.auth!r}, and the app has no @vuka.users loader"
            )
    for e in _endpoints.endpoints():
        if e.auth is not None:
            raise VukaError(
                f"{e.where}: {e.method} {e.path} has auth={e.auth!r}, and the app has no @vuka.users loader"
            )
    import sys

    mods = {id(p.module): p.module for p in pages if getattr(p, "module", None) is not None}
    for e in _endpoints.endpoints():
        m = sys.modules.get(getattr(e.fn, "__module__", ""))
        if m is not None:
            mods[id(m)] = m
    for m in mods.values():
        hit = _uses(m)
        if hit is not None:
            name, where = hit
            raise VukaError(
                f"{where}: {name} signs visitors in or out, and the app has no @vuka.users loader: "
                "declare one (@vuka.users def load(id: str) -> User | None)"
            )


def _uses(module: Any) -> tuple[str, str] | None:
    """The first call needing the loader in a module's functions and classes: (name, file:line)."""
    seen: set[int] = set()

    def walk(code: types.CodeType) -> tuple[str, str] | None:
        if id(code) in seen:
            return None
        seen.add(id(code))
        for n in _NEEDS_LOADER:
            if n in code.co_names:
                return n, f"{Path(code.co_filename).name}:{code.co_firstlineno}"
        for c in code.co_consts:
            if isinstance(c, types.CodeType) and (hit := walk(c)) is not None:
                return hit
        return None

    def codes(v: Any, depth: int = 0) -> Any:
        if isinstance(v, types.FunctionType) and getattr(v, "__module__", None) == module.__name__:
            yield v.__code__
        elif isinstance(v, type) and getattr(v, "__module__", None) == module.__name__ and depth == 0:
            for x in vars(v).values():
                yield from codes(getattr(x, "__func__", x), 1)

    for v in list(vars(module).values()):
        for code in codes(v):
            if (hit := walk(code)) is not None:
                return hit
    return None
