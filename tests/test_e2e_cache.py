"""End to end: the engine's page cache (vuka-lang/web#202) with the real engine.

A cached page's loads and live join make no call to the app — its mount
runs once — until vuka.cache.purge or a publish on a tag drops the entry;
a page whose mount reads the visitor is kept per visitor; a cached GET
endpoint answers with an ETag and a 304, its function run once. Runs with
the engine and compiler binaries (VUKA_ENGINE_BIN, VUKA_BIN), skipped
without.
"""

import sys
import urllib.error
import urllib.request

import pytest

import vuka
import vuka.testing
from vuka import _endpoints

pytestmark = vuka.testing.requires_engine

CALLS = """
counts = {}


def note(what):
    counts[what] = counts.get(what, 0) + 1
    return counts[what]
"""

COUNTER = """<script lang="python">
import vuka
import calls
import items  # noqa: F401 — the endpoint


@vuka.live("/", cache=vuka.Cache(ttl="60s", tags=["counts"]))
class Counter(vuka.Live):
    count: int = 0
    step: vuka.Url[int] = 5

    def mount(self):
        self.count = calls.note("mount Counter") * 100

    def add(self):
        calls.note("event add")
        self.count += self.step
</script>

<p class="count">{count}</p><p class="step">{step}</p><button onClick={add}>+</button>
"""

ME = """<script lang="python">
import vuka
import calls


@vuka.live("/me", cache=vuka.Cache(ttl=60))
class Me(vuka.Live):
    n: int = 0
    who: str = ""

    def mount(self, ctx: vuka.Context):
        self.n = calls.note("mount Me")
        self.who = ctx.visitor.id[:8]
</script>

<p class="n">{n}</p><p class="who">{who}</p>
"""

ITEMS = """
import vuka
import calls


@vuka.get("/api/items", cache=vuka.Cache(ttl="5m", tags=["items"]))
def items(q: str = ""):
    return {"n": calls.note("request items"), "q": q}
"""


@pytest.fixture
def app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(COUNTER)
    (tmp_path / "pages" / "me.vuka.html").write_text(ME)
    (tmp_path / "calls.py").write_text(CALLS)
    (tmp_path / "items.py").write_text(ITEMS)
    try:
        with vuka.testing.start(tmp_path, name="cache") as a:
            yield a
    finally:
        for m in ("calls", "items"):
            sys.modules.pop(m, None)
        _endpoints.forget("items")


def counts():
    return dict(sys.modules["calls"].counts)


def test_cached_page_makes_no_call(app):
    assert app.get("/?step=2").find("p.count").text == "100"
    before = counts()
    for _ in range(3):
        assert app.get("/?step=2").find("p.count").text == "100"
    app.cookies.clear()  # another visitor: the same entry
    assert app.get("/?step=2").find("p.count").text == "100"
    live = app.join("/?step=2")
    assert live.find("p.count").text == "100"
    assert counts() == before == {"mount Counter": 1}, "cached loads and a join called the app"

    live.click("add")  # the first call of the instance: an event, with the cached state
    assert live.find("p.count").text == "102"
    assert counts() == {"mount Counter": 1, "event add": 1}

    assert app.get("/?step=3").find("p.count").text == "200"  # another URL value: another entry


def test_purge_and_publish(app):
    app.get("/")
    app.get("/")
    assert counts() == {"mount Counter": 1}
    assert vuka.cache.purge("other") == 0
    assert vuka.cache.purge("counts") == 1
    assert app.get("/").find("p.count").text == "200"
    vuka.publish("counts", {"n": 1})  # a publish on a tag drops its entries too
    assert app.get("/").find("p.count").text == "300"
    assert app.get("/").find("p.count").text == "300"
    assert counts() == {"mount Counter": 3}


def test_a_page_reading_the_visitor_is_kept_per_visitor(app):
    a = app.get("/me")
    app.get("/me")
    first = dict(app.cookies._cookies)
    app.cookies.clear()
    b = app.get("/me")
    app.get("/me")
    assert counts() == {"mount Me": 2}
    assert a.find("p.who").text != b.find("p.who").text
    app.cookies._cookies = first
    assert app.get("/me").find("p.n").text == a.find("p.n").text
    assert counts() == {"mount Me": 2}


def _get(app, path, inm=None):
    req = urllib.request.Request(app.url(path))
    if inm:
        req.add_header("If-None-Match", inm)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def test_cached_endpoint(app):
    s1, h1, b1 = _get(app, "/api/items?q=a")
    s2, h2, b2 = _get(app, "/api/items?q=a")
    assert s1 == s2 == 200 and b1 == b2 == '{"n":1,"q":"a"}'
    assert h1["ETag"] and h1["ETag"] == h2["ETag"]
    s3, _, b3 = _get(app, "/api/items?q=a", inm=h1["ETag"])
    assert s3 == 304 and b3 == ""
    assert counts() == {"request items": 1}
    assert vuka.cache.purge("items") == 1
    assert _get(app, "/api/items?q=a")[2] == '{"n":2,"q":"a"}'
