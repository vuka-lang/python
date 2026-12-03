"""End to end: signing visitors in, with the real engine (vuka-lang/web#180, python#38).

An app with a users table (in memory) and passwords hashed with
``hashlib.scrypt``: register, sign in and out through endpoints; a page
gated with ``vuka.require_user`` reading ``ctx.user``; a code guard
reading ``ctx.user``; failed logins throttled by the engine;
``vuka.refresh_user`` after a permission change; ``vuka.testing``'s
``as_user``. Runs with the engine and compiler binaries (VUKA_ENGINE_BIN,
VUKA_BIN), skipped without.
"""

import json
import sys
import urllib.error
import urllib.request

import pytest

import vuka.testing
from vuka import _endpoints, _guard, _identity

pytestmark = vuka.testing.requires_engine

ACCOUNTS = '''
import hashlib
import hmac
import os
from dataclasses import dataclass, field

import vuka


@dataclass
class User:
    id: str
    email: str
    name: str
    perms: list[str] = field(default_factory=list)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + "$" + key.hex()


def check_password(password: str, encoded: str) -> bool:
    salt, key = encoded.split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(got.hex(), key)


class Users:
    """The users table."""

    def __init__(self):
        self.rows: dict[str, User] = {}
        self.passwords: dict[str, str] = {}
        self.loads = 0

    def add(self, email: str, name: str, password: str) -> User:
        u = User(str(len(self.rows) + 1), email, name)
        self.rows[u.id] = u
        self.passwords[u.id] = hash_password(password)
        return u

    def by_email(self, email: str) -> User | None:
        return next((u for u in self.rows.values() if u.email == email.lower()), None)


USERS = Users()


@vuka.provide
def users_table() -> Users:
    return USERS


@vuka.users(cache=3600, throttle={"per_login": 3, "per_ip": 50, "window": "15m"}, failed_login_time="-1s")
def load(id: str, users: Users) -> User | None:
    users.loads += 1
    return users.rows.get(id)


@vuka.guard
def staff(ctx):
    if ctx.user is None or "staff" not in ctx.user.perms:
        return vuka.Refuse("forbidden", "staff only")


def see(to: str) -> vuka.Response:
    return vuka.Response(303, headers={"Location": to})


@vuka.post("/register")
def register(body: dict):
    u = USERS.add(body["email"], body["name"], body["password"])
    vuka.sign_in(u.id)
    return see("/account")


@vuka.post("/login")
def login(body: dict):
    email = body["email"]
    u = USERS.by_email(email)
    if body.get("ask") and (wait := vuka.login_wait(email, u and u.id)) is not None:
        return vuka.Response(429, {"error": wait.message}, {"Retry-After": str(wait.retry_after)})
    if u is None or not check_password(body["password"], USERS.passwords[u.id]):
        vuka.login_failed(email, u and u.id)
        return vuka.Response(401, {"error": "invalid login or password"})
    vuka.sign_in(u.id, login=email)
    return see("/account")


@vuka.post("/logout")
def logout():
    vuka.sign_out()
    return see("/")


@vuka.post("/promote")
def promote(body: dict):
    USERS.rows[body["id"]].perms.append("staff")
    vuka.refresh_user(body["id"])


@vuka.get("/api/me", auth=vuka.require_user)
def me(visitor: vuka.Visitor):
    return {"id": visitor.user_id, "name": visitor.user.name, "perms": visitor.perms}
'''

INDEX = """<script lang="python">
import vuka
import accounts  # noqa: F401 — the loader, the guard and the endpoints


@vuka.live("/")
class Index(vuka.Live):
    who: str = ""

    def mount(self, ctx: vuka.Context):
        self.who = ctx.user.name if ctx.user else "anonymous"
</script>

<p class="who">{who}</p>
"""

ACCOUNT = """<script lang="python">
import vuka


@vuka.live("/account", guards=[vuka.require_user])
class Account(vuka.Live):
    name: str = ""

    def mount(self, ctx: vuka.Context):
        self.name = ctx.user.name

    def shout(self, ctx: vuka.Context):
        self.name = ctx.user.name.upper()
</script>

<p class="name">{name}</p><button onClick={shout}>!</button>
"""

STAFF = """<script lang="python">
import vuka


@vuka.live("/staff", guards=[vuka.require_user, "staff"])
class Staff(vuka.Live):
    pass
</script>

<p class="staff">staff room</p>
"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


@pytest.fixture
def app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(INDEX)
    (tmp_path / "pages" / "account.vuka.html").write_text(ACCOUNT)
    (tmp_path / "pages" / "staff.vuka.html").write_text(STAFF)
    (tmp_path / "accounts.py").write_text(ACCOUNTS)
    try:
        with vuka.testing.start(tmp_path, name="identity") as a:
            yield a
    finally:
        sys.modules.pop("accounts", None)
        _endpoints.forget("accounts")
        _guard.registry.pop("staff", None)
        _identity.reset()


def _send(app, method, path, body=None, accept=None):
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(app.cookies), _NoRedirect)
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(app.url(path), data=data, method=method)
    if method != "GET":
        req.add_header("Origin", app.url(""))
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if accept:
        req.add_header("Accept", accept)
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def _cookie(app):
    return next((c.value for c in app.cookies if c.name == "vk_visitor"), None)


def _users():
    return sys.modules["accounts"].USERS


def test_register_sign_in_sign_out(app):
    assert app.get("/").find("p.who").text == "anonymous"
    status, headers, _ = _send(app, "GET", "/account")
    assert status == 302 and headers["Location"] == "/login?next=%2Faccount"
    status, _, _ = _send(app, "GET", "/api/me")
    assert status == 401

    before = _cookie(app)
    status, headers, body = _send(
        app, "POST", "/register", {"email": "ann@example.com", "name": "Ann", "password": "s3cret!"}
    )
    assert status == 303 and headers["Location"] == "/account", body
    assert _cookie(app) != before  # the sign-in rotated the session
    assert app.get("/").find("p.who").text == "Ann"
    page = app.get("/account")
    assert page.status == 200 and page.find("p.name").text == "Ann"
    status, _, body = _send(app, "GET", "/api/me")
    assert status == 200 and json.loads(body) == {"id": "1", "name": "Ann", "perms": []}
    assert _users().loads == 1  # loaded at the sign-in, then cached

    # the live page's events read the user too
    live = app.join("/account")
    live.click("shout")
    assert live.find("p.name").text == "ANN"

    status, headers, _ = _send(app, "POST", "/logout")
    assert status == 303
    assert app.get("/").find("p.who").text == "anonymous"
    status, headers, _ = _send(app, "GET", "/account")
    assert status == 302

    # signing in again with the password
    status, headers, body = _send(app, "POST", "/login", {"email": "ann@example.com", "password": "s3cret!"})
    assert status == 303, body
    assert app.get("/account").find("p.name").text == "Ann"


def test_failed_logins_are_throttled(app):
    _send(app, "POST", "/register", {"email": "bob@example.com", "name": "Bob", "password": "right"})
    app.cookies.clear()
    for _ in range(3):
        status, _, _ = _send(app, "POST", "/login", {"email": "bob@example.com", "password": "wrong"})
        assert status == 401
    # the right password is refused by the engine while the login is locked
    status, headers, body = _send(app, "POST", "/login", {"email": "bob@example.com", "password": "right"})
    assert status == 429 and int(headers["Retry-After"]) > 800, body
    assert "too many failed logins" in body
    assert app.get("/").find("p.who").text == "anonymous"
    # login_wait asks before the password is checked
    status, headers, body = _send(app, "POST", "/login", {"email": "bob@example.com", "password": "right", "ask": True})
    assert status == 429 and "15 minutes" in json.loads(body)["error"]


def test_as_user_guards_and_refresh(app):
    users = _users()
    ann = users.add("ann@example.com", "Ann", "pw")
    app.as_user(ann.id)
    assert app.get("/account").find("p.name").text == "Ann"
    # the code guard reads ctx.user: Ann isn't staff
    assert app.get("/staff").status == 403
    status, _, _ = _send(app, "POST", "/promote", {"id": ann.id})
    assert status == 204
    page = app.get("/staff")
    assert page.status == 200 and page.find("p.staff") is not None
    app.sign_out()
    assert app.get("/").find("p.who").text == "anonymous"
    with pytest.raises(vuka.VukaError, match="signing in"):
        app.as_user("404")  # load_user finds no such user
