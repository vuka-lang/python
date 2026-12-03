"""Bearer tokens for the app's APIs: ``vuka.tokens.issue``, ``revoke``, ``revoke_user`` (vuka-lang/web#188).

A client that isn't a browser — a mobile app, a CLI, another service —
signs in once and sends ``Authorization: Bearer <token>`` after. The
engine issues and checks the tokens as a Go app's auth module does; the
app checks the password and asks for one::

    vuka.api("/api/", cors=vuka.CORS(origins=["https://shop.example"]))

    @vuka.post("/api/token")
    def token(body: dict, users: Users):
        email = body["email"]
        u = users.by_email(email)
        if (wait := vuka.login_wait(email, u and u.id)) is not None:
            return vuka.Response(429, {"error": wait.message}, {"Retry-After": str(wait.retry_after)})
        if u is None or not check_password(body["password"], u.hash):
            vuka.login_failed(email, u and u.id)
            return vuka.Response(401, {"error": "invalid login or password"})
        t = vuka.tokens.issue(u.id, name="mobile")
        return {"access_token": t.token, "token_type": "Bearer", "expires_in": t.expires_in}

    @vuka.get("/api/orders", auth=vuka.requires("orders.read"))
    def orders(req: vuka.Request):
        return [...]  # req.visitor.user is the token's user

A request whose token verifies is signed in as its user (``load_user``,
the ``@vuka.users`` loader) for the gates and ``req.visitor.user``; one
that doesn't — unknown, expired, revoked — is answered 401 by the engine
before the app hears of it. The engine keeps each token's SHA-256, never
the token, which :func:`issue` returns once; tokens live in the engine's
memory, as the Go auth module's default store keeps them: an engine
restart ends them all (clients sign in again), and engines don't share
them. JWTs another service signs survive restarts: ``@vuka.users(jwt=True)``
declares the ``[jwt]`` table (``key`` for HS256 or ``public_key`` for
RS256, ``issuer``, ``audience``, ``leeway``) that verifies them, their
``sub`` the user id. Signing in through a token-only prefix's endpoint
counts in the login throttle as any (``vuka.login_failed``).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Any

from ._errors import VukaError

__all__ = ["Token", "issue", "revoke", "revoke_user"]


@dataclass(frozen=True)
class Token:
    """An issued token: ``token`` is shown this once (the engine keeps its hash);
    it expires at ``expires`` (UTC), ``expires_in`` seconds from its issue."""

    token: str
    expires: datetime.datetime
    expires_in: int

    def __repr__(self) -> str:  # never the token itself: reprs end up in logs
        return f"Token(expires={self.expires.isoformat()}, expires_in={self.expires_in})"


def _conn(fn: str) -> Any:
    from ._run import _live_conn

    if _live_conn is None:
        raise VukaError(f"vuka.tokens.{fn}: no engine connection (call it while the app runs)")
    return _live_conn


def _ttl(v: Any) -> str:
    if isinstance(v, datetime.timedelta):
        v = v.total_seconds()
    if isinstance(v, bool):
        raise TypeError(f'vuka.tokens.issue: ttl={v!r}: seconds, a timedelta or a string ("720h")')
    if isinstance(v, (int, float)):
        if v <= 0:
            raise VukaError(f"vuka.tokens.issue: ttl={v!r}: a positive duration")
        return f"{round(v * 1000)}ms"
    if isinstance(v, str) and v:
        return v
    raise TypeError(f'vuka.tokens.issue: ttl={v!r}: seconds, a timedelta or a string ("720h")')


def issue(user_id: Any, *, name: str = "", ttl: Any = None, timeout: float = 10.0) -> Token:
    """A bearer token signing requests in as ``user_id``.

    ``name`` says what it is for (``"cli"``, ``"mobile"``); ``ttl`` how long
    it lasts (seconds, a timedelta or ``"720h"``; ``@vuka.users(token_ttl=…)``,
    30 days by default). Needs the app's ``@vuka.users`` loader.
    """
    params: dict[str, Any] = {"user": str(user_id)}
    if name:
        params["name"] = str(name)
    if ttl is not None:
        params["ttl"] = _ttl(ttl)
    res = _conn("issue")
    out = res.call("issue_token", params, timeout=timeout)
    exp = datetime.datetime.fromisoformat(str(out["expires"]))
    return Token(token=str(out["token"]), expires=exp, expires_in=int(out.get("expires_in") or 0))


def revoke(token: str, *, timeout: float = 10.0) -> None:
    """End a token: requests carrying it are refused (401) from now on, and the
    live pages signed in with it close. ``token`` is the token itself, as a
    request's ``Authorization: Bearer`` carries it (``"Bearer …"`` accepted)."""
    if isinstance(token, str) and token[:7].lower() == "bearer ":
        token = token[7:].strip()
    if not isinstance(token, str) or not token:
        raise VukaError("vuka.tokens.revoke: give the token")
    _conn("revoke").call("revoke_token", {"token": token}, timeout=timeout)


def revoke_user(user_id: Any, *, timeout: float = 10.0) -> None:
    """End every sign-in of ``user_id``: its tokens and sessions, and the JWTs
    issued for it before now (in this engine); its live pages close."""
    _conn("revoke_user").call("revoke_user", {"id": str(user_id)}, timeout=timeout)
