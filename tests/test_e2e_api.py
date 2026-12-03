"""End to end: token APIs and CORS, with the real engine (vuka-lang/web#188).

An app declaring ``vuka.api("/api/", cors=…)``: a token endpoint checking
passwords and issuing bearer tokens (``vuka.tokens.issue``), gated API
endpoints reading the token's user, a sign-out revoking the token it was
called with, JWTs verified with the ``[jwt]`` table of the app's
``vuka.toml``, preflights answered by the engine. Runs with the engine
and compiler binaries (VUKA_ENGINE_BIN, VUKA_BIN), skipped without.
"""

import base64
import hashlib
import hmac
import json
import secrets
import sys
import time
import urllib.error
import urllib.request

import pytest

import vuka.testing
from vuka import _api, _endpoints, _identity
from vuka import config as cfg

pytestmark = vuka.testing.requires_engine

ORIGIN = "https://shop.example"

ACCOUNTS = """
from dataclasses import dataclass, field

import vuka


@dataclass
class User:
    id: str
    name: str
    perms: list[str] = field(default_factory=list)


USERS = {"7": User("7", "Ann", ["orders.read"]), "8": User("8", "Bob")}
PASSWORDS = {"ann": ("7", "right"), "bob": ("8", "right")}

vuka.api("/api/", cors=vuka.CORS(origins=["https://shop.example"]))


@vuka.users(throttle={"per_login": 3, "per_ip": 50, "window": "15m"}, failed_login_time="-1s", jwt=True)
def load(id: str) -> User | None:
    return USERS.get(id)


@vuka.post("/api/token")
def token(body: dict):
    login = body["login"]
    uid, pw = PASSWORDS.get(login, (None, None))
    if (wait := vuka.login_wait(login, uid)) is not None:
        return vuka.Response(429, {"error": wait.message}, {"Retry-After": str(wait.retry_after)})
    if uid is None or body["password"] != pw:
        vuka.login_failed(login, uid)
        return vuka.Response(401, {"error": "invalid login or password"})
    t = vuka.tokens.issue(uid, name="test", ttl=body.get("ttl"))
    return {"access_token": t.token, "token_type": "Bearer", "expires_in": t.expires_in}


@vuka.get("/api/me", auth=vuka.require_user)
def me(req: vuka.Request):
    u = req.visitor.user
    return {"id": req.visitor.user_id, "name": u.name, "sent_authorization": "authorization" in req.headers}


@vuka.get("/api/orders", auth=vuka.requires("orders.read"))
def orders():
    return {"orders": []}


@vuka.post("/api/logout")
def logout(req: vuka.Request):
    vuka.tokens.revoke(req.headers["authorization"])


@vuka.post("/api/revoke_user")
def revoke_user(body: dict):
    vuka.tokens.revoke_user(body["id"])


@vuka.post("/signin")
def signin(body: dict):
    vuka.sign_in(body["id"])
    return vuka.Response(303, headers={"Location": "/"})
"""

INDEX = """<script lang="python">
import vuka
import accounts  # noqa: F401 — the loader and the endpoints


@vuka.live("/")
class Index(vuka.Live):
    pass
</script>

<p>home</p>
"""


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _jwt(key: bytes, claims: dict, alg: str = "HS256") -> str:
    head = _b64(json.dumps({"alg": alg, "typ": "JWT"}).encode()) + "." + _b64(json.dumps(claims).encode())
    if alg == "none":
        return head + "."
    return head + "." + _b64(hmac.new(key, head.encode(), hashlib.sha256).digest())


@pytest.fixture
def secret():
    return secrets.token_urlsafe(32)  # a test key, made here: never a real one


@pytest.fixture
def app(tmp_path, secret):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(INDEX)
    (tmp_path / "accounts.py").write_text(ACCOUNTS)
    (tmp_path / "vuka.toml").write_text(f'[jwt]\nkey = "{secret}"\naudience = "shop"\n')
    saved = dict(cfg._sections)
    try:
        with vuka.testing.start(tmp_path, name="api") as a:
            yield a
    finally:
        sys.modules.pop("accounts", None)
        _endpoints.forget("accounts")
        _identity.reset()
        _api.reset()
        cfg._sections.clear()
        cfg._sections.update(saved)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def _send(app, method, path, body=None, headers=None, cookies=False):
    handlers = [_NoRedirect]
    if cookies:
        handlers.insert(0, urllib.request.HTTPCookieProcessor(app.cookies))
    opener = urllib.request.build_opener(*handlers)
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(app.url(path), data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def _token(app, login="ann", **extra):
    status, headers, body = _send(
        app, "POST", "/api/token", {"login": login, "password": "right", **extra}, {"Origin": ORIGIN}
    )
    assert status == 200, body
    assert headers.get("Set-Cookie") is None  # a token-only answer sets no cookie
    tok = json.loads(body)["access_token"]
    assert tok.startswith("vka_")
    return tok


def _bearer(tok):
    return {"Authorization": "Bearer " + tok}


def test_preflight_and_cors(app):
    status, h, _ = _send(
        app,
        "OPTIONS",
        "/api/me",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert status == 204
    assert h["Access-Control-Allow-Origin"] == ORIGIN
    assert h["Access-Control-Allow-Headers"] == "Content-Type, Authorization"
    assert h["Access-Control-Allow-Methods"] == "GET, HEAD, POST"
    status, h, _ = _send(
        app,
        "OPTIONS",
        "/api/me",
        headers={"Origin": "https://elsewhere.example", "Access-Control-Request-Method": "GET"},
    )
    assert status == 204 and h.get("Access-Control-Allow-Origin") is None
    status, h, _ = _send(app, "GET", "/api/me", headers={"Origin": ORIGIN})
    assert status == 401 and h["Access-Control-Allow-Origin"] == ORIGIN


def test_bearer_round_trip(app):
    tok = _token(app)
    status, _, body = _send(app, "GET", "/api/me", headers=_bearer(tok))
    assert status == 200 and json.loads(body) == {"id": "7", "name": "Ann", "sent_authorization": True}
    assert _send(app, "GET", "/api/orders", headers=_bearer(tok))[0] == 200
    assert _send(app, "GET", "/api/orders", headers=_bearer(_token(app, "bob")))[0] == 403
    status, h, body = _send(app, "GET", "/api/orders", headers={"Accept": "application/json"})
    assert status == 401 and h["WWW-Authenticate"] == "Bearer" and "json" in h["Content-Type"]

    status, _, _ = _send(app, "POST", "/api/logout", headers={**_bearer(tok), "Origin": ORIGIN})
    assert status == 204
    status, h, body = _send(app, "GET", "/api/me", headers=_bearer(tok))
    assert status == 401 and "invalid or expired token" in body and "json" in h["Content-Type"]

    # a short token expires
    short = _token(app, ttl=0.05)
    time.sleep(0.1)
    assert _send(app, "GET", "/api/me", headers=_bearer(short))[0] == 401

    # revoke_user ends every token of the user
    a, b = _token(app), _token(app)
    _send(app, "POST", "/api/revoke_user", {"id": "7"}, {"Origin": ORIGIN})
    assert _send(app, "GET", "/api/me", headers=_bearer(a))[0] == 401
    assert _send(app, "GET", "/api/me", headers=_bearer(b))[0] == 401


def test_the_session_stays_off_the_api(app):
    status, _, _ = _send(app, "POST", "/signin", {"id": "7"}, {"Origin": app.url("")}, cookies=True)
    assert status == 303
    assert any(c.name == "vk_visitor" for c in app.cookies)
    status, _, _ = _send(app, "GET", "/api/me", cookies=True)
    assert status == 401


def test_token_logins_are_throttled(app):
    for _ in range(3):
        status, _, _ = _send(app, "POST", "/api/token", {"login": "ann", "password": "wrong"})
        assert status == 401
    status, h, body = _send(app, "POST", "/api/token", {"login": "ann", "password": "right"})
    assert status == 429 and "too many failed logins" in body and int(h["Retry-After"]) > 0


def test_jwt(app, secret):
    now = int(time.time())
    key = secret.encode()
    good = {"sub": "7", "aud": "shop", "exp": now + 3600}
    status, _, body = _send(app, "GET", "/api/me", headers=_bearer(_jwt(key, good)))
    assert status == 200 and json.loads(body)["id"] == "7"
    for name, tok in {
        "bad signature": _jwt(key + b"x", good),
        "wrong audience": _jwt(key, {**good, "aud": "elsewhere"}),
        "expired": _jwt(key, {**good, "exp": now - 3600}),
        "alg none": _jwt(key, good, "none"),
        "alg RS256": _jwt(key, good, "RS256"),
        "no such user": _jwt(key, {**good, "sub": "99"}),
    }.items():
        assert _send(app, "GET", "/api/me", headers=_bearer(tok))[0] == 401, name
