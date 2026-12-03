"""End to end: the ctx built-in in markup, with the real engine (vuka-lang/web#217).

A page, its layout and a template component read the signed-in visitor
as ``{ctx.user.name}``, ``if ctx.user`` and ``if ctx.can("perm")`` — no
context processor, no field: the engine fills ``ctx`` from the identity it
holds. ``vuka.testing``'s ``as_user`` signs the client in. Runs with the
engine and compiler binaries (VUKA_ENGINE_BIN, VUKA_BIN), skipped without.
"""

import sys

import pytest

import vuka
import vuka.testing
from vuka import _identity

pytestmark = vuka.testing.requires_engine

ACCOUNTS = '''
from dataclasses import dataclass, field

import vuka


@dataclass
class User:
    id: str
    name: str
    perms: list[str] = field(default_factory=list)


USERS = {"7": User("7", "Ann", ["orders.*"]), "8": User("8", "Bob")}
LOADS = []


@vuka.users(cache=3600)
def load(id: str) -> User | None:
    LOADS.append(id)
    return USERS.get(id)
'''

LAYOUT = """<div>
  <header>
    if ctx.user {
      <span class="who">{ctx.user.name}</span>
    } else {
      <a class="signin" href="/login">Sign in</a>
    }
  </header>
  {children}
</div>
"""

ORDERS = """if ctx.can("orders.read") {
  <a class="orders" href="/orders">Orders</a>
}
"""

INDEX = """<script lang="python">
import vuka
import accounts  # noqa: F401 — the users loader


@vuka.live("/", layout="site")
class Index(vuka.Live):
    count: int = 0

    def add(self):
        self.count += 1
</script>

<main>
  <components.Orders/>
  if ctx.user {
    <p class="hello">Hello, {ctx.user.name}</p>
  }
  <p class="count">{count}</p><button onClick={add}>+</button>
</main>
"""


@pytest.fixture
def app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "components").mkdir()
    (tmp_path / "layouts").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(INDEX)
    (tmp_path / "components" / "orders.vuka.html").write_text(ORDERS)
    (tmp_path / "layouts" / "site.vuka.html").write_text(LAYOUT)
    (tmp_path / "accounts.py").write_text(ACCOUNTS)
    try:
        with vuka.testing.start(tmp_path, name="ctx") as a:
            yield a
    finally:
        sys.modules.pop("accounts", None)
        _identity.reset()


def test_ctx_in_markup(app):
    page = app.get("/")
    assert page.find("a.signin") is not None
    assert page.find("span.who") is None and page.find("a.orders") is None and page.find("p.hello") is None

    loads = len(sys.modules["accounts"].LOADS)
    app.as_user("7")
    page = app.get("/")
    assert page.find("span.who").text == "Ann"
    assert page.find("p.hello").text == "Hello, Ann"
    assert page.find("a.orders") is not None  # orders.* grants orders.read
    assert page.find("a.signin") is None
    # one load at the sign-in, then the cache: ctx is the engine's, no call per render
    assert len(sys.modules["accounts"].LOADS) == loads + 1

    live = app.join("/")
    live.click("add")
    assert live.find("p.count").text == "1"
    assert live.find("span.who").text == "Ann"

    app.as_user("8")
    page = app.get("/")
    assert page.find("span.who").text == "Bob" and page.find("a.orders") is None

    app.sign_out()
    assert app.get("/").find("a.signin") is not None

