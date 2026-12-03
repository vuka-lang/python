"""vuka.Cache and vuka.cache.purge: the SDK's side of vuka-lang/web#202 — the
manifest's route and endpoint caches, personal worked out from what a
mount or an endpoint reads, and the purge call."""

import pytest
from conftest import stub_compiler

import vuka
from vuka import VukaError, _endpoints, _identity, _run
from vuka._app import load_app
from vuka._worker import CAPS

IR = {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["count"], "esc": "text"}]}


@pytest.fixture(autouse=True)
def clean_endpoints():
    saved = dict(_endpoints._registry)
    _endpoints._registry.clear()
    yield
    _endpoints._registry.clear()
    _endpoints._registry.update(saved)


@pytest.mark.parametrize(
    "ttl, secs",
    [
        (60, 60.0),
        (0.5, 0.5),
        ("60s", 60.0),
        ("500ms", 0.5),
        ("5m", 300.0),
        ("1h", 3600.0),
        ("1.5s", 1.5),
        (" 2 s ", 2.0),
    ],
)
def test_ttl(ttl, secs):
    assert vuka.Cache(ttl=ttl).ttl == secs


@pytest.mark.parametrize(
    "kw, message",
    [
        ({"ttl": 0}, "from 1ms to a day"),
        ({"ttl": "0s"}, "from 1ms to a day"),
        ({"ttl": "2d"}, "a duration is a number and a unit"),
        ({"ttl": 86401}, "from 1ms to a day"),
        ({"ttl": True}, "a number of seconds"),
        ({"ttl": None}, "a number of seconds"),
        ({"tags": [""]}, "non-empty strings"),
        ({"tags": [1]}, "non-empty strings"),
        ({"tags": ["a", "a"]}, "a tag twice"),
        ({"personal": "yes"}, "True, False or None"),
    ],
)
def test_cache_refuses(kw, message):
    with pytest.raises(VukaError, match=message):
        vuka.Cache(**kw)


def test_cache_manifest():
    assert vuka.Cache(ttl="60s", tags=["products"]).manifest() == {"ttl": 60, "tags": ["products"]}
    assert vuka.Cache(ttl=0.25, tags="a").manifest() == {"ttl": 0.25, "tags": ["a"]}
    assert vuka.Cache().manifest(personal=True) == {"ttl": 60, "personal": True}
    assert vuka.Cache(personal=False).manifest(personal=True) == {"ttl": 60}  # said: never worked out
    assert vuka.Cache(personal=True).manifest() == {"ttl": 60, "personal": True}


PAGES = {
    "index": """
import vuka

@vuka.live("/", cache=vuka.Cache(ttl="60s", tags=["counts"]))
class Index(vuka.Live):
    count: int = 0
""",
    "me": """
import vuka

@vuka.live("/me", cache=vuka.Cache(ttl=5))
class Me(vuka.Live):
    count: int = 0

    def mount(self, ctx: vuka.Context):
        self.count = ctx.visitor.get("n", 0)
""",
    "said": """
import vuka

@vuka.live("/said", cache=vuka.Cache(ttl=5, personal=False))
class Said(vuka.Live):
    count: int = 0

    def mount(self, ctx: vuka.Context):
        self.count = ctx.visitor.get("n", 0)
""",
    "plain": """
import vuka

@vuka.live("/plain")
class Plain(vuka.Live):
    count: int = 0

    def mount(self, ctx: vuka.Context):
        self.count = 1
""",
}


def test_route_caches_in_the_manifest(write_page, tmp_path):
    for name, header in PAGES.items():
        write_page(name, header)

    @vuka.get("/api/items", cache=vuka.Cache(ttl="5m", tags=["items"]))
    def items():
        return []

    @vuka.get("/api/mine", cache=vuka.Cache(ttl=1))
    def mine(visitor: vuka.Visitor):
        return dict(visitor)

    @vuka.get("/api/whoami", cache=vuka.Cache(ttl=1))
    def whoami(req: vuka.Request):
        return {"user": req.visitor.user}

    @vuka.get("/api/plain")
    def plain():
        return []

    app = load_app(tmp_path / "pages", stub_compiler(IR))
    routes = {r["path"]: r for r in app.manifest["routes"]}
    assert routes["/"]["cache"] == {"ttl": 60, "tags": ["counts"]}
    assert routes["/me"]["cache"] == {"ttl": 5, "personal": True}  # its mount reads ctx.visitor
    assert routes["/said"]["cache"] == {"ttl": 5}
    assert "cache" not in routes["/plain"]
    eps = {e["path"]: e for e in app.manifest["endpoints"]}
    assert eps["/api/items"]["cache"] == {"ttl": 300, "tags": ["items"]}
    assert eps["/api/mine"]["cache"] == {"ttl": 1, "personal": True}
    assert eps["/api/whoami"]["cache"] == {"ttl": 1, "personal": True}
    assert "cache" not in eps["/api/plain"]
    assert "cache" in CAPS and "cache" not in app.caps()  # the SDK's own cap: vuka.cache is every app's


@pytest.fixture
def no_loader():
    _identity.reset()
    yield
    _identity.reset()


def test_a_gated_endpoint_keeps_its_cache(write_page, tmp_path, no_loader):
    write_page("plain", PAGES["plain"])

    @vuka.users
    def load(id: str) -> dict | None:
        return {"name": "Ann"}

    @vuka.get("/api/account", auth=vuka.require_user, cache=vuka.Cache(ttl=1))
    def account(ctx: vuka.Context):
        return {"name": ctx.user["name"]}

    app = load_app(tmp_path / "pages", stub_compiler(IR))
    ep = {e["path"]: e for e in app.manifest["endpoints"]}["/api/account"]
    assert ep["auth"] == {"require": "user"}
    assert ep["cache"] == {"ttl": 1, "personal": True}  # it reads ctx.user


def test_no_cache_in_the_manifest(write_page, tmp_path):
    write_page("plain", PAGES["plain"])
    app = load_app(tmp_path / "pages", stub_compiler(IR))
    assert "cache" not in app.manifest["routes"][0]


def test_cache_is_a_get_endpoints():
    with pytest.raises(VukaError, match="cache= is a GET endpoint's; a POST changes something"):
        vuka.route("POST", "/api/x", cache=vuka.Cache())
    with pytest.raises(VukaError, match=r"cache=60: a vuka.Cache"):
        vuka.get("/api/x", cache=60)
    with pytest.raises(VukaError, match=r"cache=\{'ttl': 1\}: a vuka.Cache"):

        @vuka.live("/x", cache={"ttl": 1})
        class X(vuka.Live):
            pass


class FakeConn:
    def __init__(self, worker_thread=False):
        self.calls, self.sent, self.worker_thread = [], [], worker_thread
        self.engine_caps = ["cache"]
        self.closed = type("E", (), {"is_set": lambda self: False})()

    def on_worker_thread(self):
        return self.worker_thread

    def call(self, method, params, timeout=None):
        self.calls.append((method, params))
        return {"purged": 3}

    def send_request(self, method, params, callback=None):
        self.sent.append((method, params))


@pytest.fixture
def conn(monkeypatch):
    c = FakeConn()
    monkeypatch.setattr(_run, "_live_conn", c)
    return c


def test_purge(conn):
    assert vuka.cache.purge("products", "home") == 3
    assert vuka.cache.purge() == 3
    assert conn.calls == [("cache_purge", {"tags": ["products", "home"]}), ("cache_purge", {"tags": []})]
    with pytest.raises(TypeError, match="a tag is a non-empty string"):
        vuka.cache.purge("")


def test_purge_from_a_handler_doesnt_wait(conn):
    conn.worker_thread = True
    assert vuka.cache.purge("products") is None
    assert conn.sent == [("cache_purge", {"tags": ["products"]})] and conn.calls == []


def test_purge_without_the_engines_cache(conn):
    conn.engine_caps = []
    assert vuka.cache.purge("products") == 0  # the app declares no cache: nothing to purge
    assert conn.calls == []


def test_purge_without_an_engine(monkeypatch):
    monkeypatch.setattr(_run, "_live_conn", None)
    with pytest.raises(VukaError, match="no engine is serving"):
        vuka.cache.purge("products", timeout=0)
