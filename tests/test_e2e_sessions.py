"""End to end: the visitor's session, kept by the real engine (vuka-lang/web#167).

A cart whose count lives in the session survives a reload; a guard reads
``ctx.visitor``; an endpoint signs in by writing the session and cycling
it. Runs with the engine and compiler binaries (VUKA_ENGINE_BIN,
VUKA_BIN), skipped without.
"""

import json
import sys
import urllib.error
import urllib.request

import pytest

import vuka.testing
from vuka import _endpoints, _guard

pytestmark = vuka.testing.requires_engine

CART = """<script lang="python">
import vuka
import shop  # noqa: F401 — the guard and the endpoints


@vuka.live("/")
class Cart(vuka.Live):
    count: int = 0
    visitor: str = ""

    def mount(self, ctx: vuka.Context):
        self.count = ctx.visitor.get("cart", 0)
        self.visitor = ctx.visitor.id[:8]

    def add(self, ctx: vuka.Context):
        self.count += 1
        ctx.visitor["cart"] = self.count
</script>

<p class="count">{count}</p><p class="visitor">{visitor}</p><button onClick={add}>+</button>
"""

ACCOUNT = """<script lang="python">
import vuka


@vuka.live("/account", guards=["signed_in"])
class Account(vuka.Live):
    name: str = ""

    def mount(self, ctx: vuka.Context):
        self.name = ctx.visitor["user"]
</script>

<p class="name">{name}</p>
"""

SHOP = """
import vuka


@vuka.guard
def signed_in(ctx):
    if ctx.visitor.get("user") is None:
        return vuka.Redirect("/?signin")


@vuka.post("/signin")
def signin(req: vuka.Request):
    req.visitor["user"] = req.body["name"]
    req.visitor.cycle()
    return vuka.Response(303, headers={"Location": "/account"})


@vuka.get("/me")
def me(visitor: vuka.Visitor):
    return {"id": visitor.id, "values": dict(visitor), "user": visitor.user}
"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


@pytest.fixture
def app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(CART)
    (tmp_path / "pages" / "account.vuka.html").write_text(ACCOUNT)
    (tmp_path / "shop.py").write_text(SHOP)
    try:
        with vuka.testing.start(tmp_path, name="sessions") as a:
            yield a
    finally:
        # the module's endpoints and guard leave the process's registries with it
        sys.modules.pop("shop", None)
        _endpoints.forget("shop")
        _guard.registry.pop("signed_in", None)


def _send(app, method, path, body=None):
    """``method path`` with the app's cookies, a redirect answered rather than followed."""
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(app.cookies), _NoRedirect)
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(app.url(path), data=data, method=method)
    req.add_header("Origin", app.url(""))
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def _cookie(app):
    return next((c.value for c in app.cookies if c.name == "vk_visitor"), None)


def test_cart_survives_reload(app):
    page = app.get("/")
    assert page.find("p.count").text == "0"
    cookie = _cookie(app)
    assert cookie and len(cookie) == 43
    first = page.find("p.visitor").text
    assert first and first not in cookie  # the id is the cookie's hash, not its value

    live = app.join("/")
    live.click("add")
    live.click("add")
    assert live.find("p.count").text == "2"

    # a reload of the same browser reads the session
    page = app.get("/")
    assert page.find("p.count").text == "2"
    assert page.find("p.visitor").text == first

    # another browser is another visitor
    app.cookies.clear()
    page = app.get("/")
    assert page.find("p.count").text == "0"
    assert page.find("p.visitor").text != first


def test_guard_reads_the_visitor_and_signin_cycles(app):
    app.get("/")
    before = _cookie(app)
    status, headers, _ = _send(app, "GET", "/account")
    assert status == 302 and headers["Location"] == "/?signin"

    live = app.join("/")
    live.click("add")

    status, headers, body = _send(app, "POST", "/signin", {"name": "ann"})
    assert status == 303, body
    assert _cookie(app) != before  # cycled

    status, _, body = _send(app, "GET", "/account")
    assert status == 200 and 'class="name">ann</p>' in body, body
    status, _, body = _send(app, "GET", "/me")
    me = json.loads(body)
    assert me["values"] == {"cart": 1, "user": "ann"} and me["user"] is None
