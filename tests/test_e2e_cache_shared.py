"""End to end: the engine's shared cache (vuka-lang/web#204) with the real engine.

A memoized function runs once across page loads, events, endpoints and a
cron; values set on one thread are read on another; a ttl ends a value; of
many threads missing one key at once one computes it; vuka.cache.purge and
a publish drop tagged values while the page cache's purge goes on working.
Runs with the engine and compiler binaries (VUKA_ENGINE_BIN, VUKA_BIN),
skipped without.
"""

import json
import sys
import threading
import time
import urllib.request

import pytest

import vuka
import vuka.testing
from vuka import _endpoints

pytestmark = vuka.testing.requires_engine

SHARED = """
import threading

import vuka

lock = threading.Lock()
runs = {}


def note(what):
    with lock:
        runs[what] = runs.get(what, 0) + 1


@vuka.cache.memo(ttl="5m", tags=["rates"])
def rate(base: str, quote: str = "TZS") -> float:
    note(f"rate {base}")
    return {"USD": 2500.0, "EUR": 2700.0}[base]


@vuka.cache.memo(ttl=60)
async def arate(base: str) -> float:
    note(f"arate {base}")
    return {"USD": 2500.0}[base]


@vuka.cron("*/10 * * * *")
def warm():
    rate("USD")
    vuka.cache.set("cron:ran", True)


@vuka.get("/api/rate")
def api_rate(base: str = "USD"):
    return {"rate": rate(base)}


@vuka.get("/api/arate")
async def api_arate(base: str = "USD"):
    await vuka.cache.aset("async:last", base, ttl=60)
    return {"rate": await arate(base), "last": await vuka.cache.aget("async:last")}


@vuka.post("/api/note")
def api_note(text: str = ""):
    vuka.cache.set("note", {"text": text}, tags=["notes"])
    return {"ok": True}


@vuka.get("/api/note")
def api_get_note():
    return {"note": vuka.cache.get("note", default=None)}
"""

PAGE = """<script lang="python">
import vuka
import shared  # noqa: F401 — the endpoints


@vuka.live("/")
class Rates(vuka.Live):
    usd: float = 0
    note: str = ""

    def mount(self):
        self.usd = shared.rate("USD")
        self.note = (vuka.cache.get("note") or {}).get("text", "")

    def refresh(self):
        self.usd = shared.rate("USD") + 1
</script>

<p class="usd">{usd}</p><p class="note">{note}</p><button onClick={refresh}>r</button>
"""


@pytest.fixture(autouse=True)
def _crons_end_with_the_test():
    from vuka import _crons

    snap = _crons.registry.snapshot()
    yield
    _crons.registry.restore(snap)


@pytest.fixture
def app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(PAGE)
    (tmp_path / "shared.py").write_text(SHARED)
    try:
        with vuka.testing.start(tmp_path, name="kv") as a:
            yield a
    finally:
        sys.modules.pop("shared", None)
        _endpoints.forget("shared")


def runs():
    return dict(sys.modules["shared"].runs)


def fetch(app, path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(app.url(path), data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def test_memo_runs_once_across_pages_events_endpoints_and_crons(app):
    for _ in range(3):
        assert app.get("/").find("p.usd").text == "2500"
    live = app.join("/")
    live.click("refresh")
    assert live.find("p.usd").text == "2501"
    for _ in range(3):
        assert fetch(app, "/api/rate?base=USD") == {"rate": 2500.0}
    app.run_cron("warm")
    assert vuka.cache.get("cron:ran") is True
    assert runs() == {"rate USD": 1}
    assert fetch(app, "/api/rate?base=EUR") == {"rate": 2700.0}  # other arguments: another entry
    assert runs() == {"rate USD": 1, "rate EUR": 1}


def test_async_memo_and_calls(app):
    for _ in range(3):
        assert fetch(app, "/api/arate?base=USD") == {"rate": 2500.0, "last": "USD"}
    assert runs() == {"arate USD": 1}
    assert vuka.cache.get("async:last") == "USD"


def test_values_cross_threads_and_calls(app):
    fetch(app, "/api/note?text=hello", "POST", {})  # set on a worker thread
    assert app.get("/").find("p.note").text == "hello"  # read in a page's mount
    assert fetch(app, "/api/note") == {"note": {"text": "hello"}}

    def writer():
        vuka.cache.set("note", {"text": "from a thread"})

    t = threading.Thread(target=writer)
    t.start()
    t.join()
    assert fetch(app, "/api/note") == {"note": {"text": "from a thread"}}
    assert vuka.cache.delete("note") is True
    assert fetch(app, "/api/note") == {"note": None}


def test_ttl(app):
    vuka.cache.set("short", [1, 2], ttl=0.3)
    vuka.cache.set("long", {"a": 1})
    assert vuka.cache.get("short") == [1, 2]
    time.sleep(0.5)
    assert vuka.cache.get("short", default="gone") == "gone"
    assert vuka.cache.get("long") == {"a": 1}


def test_remember_computes_once_while_others_wait(app):
    ran, start = [], threading.Barrier(8)
    out = [None] * 8

    def fetch_rates():
        ran.append(1)
        time.sleep(0.3)
        return {"usd": 2500}

    def worker(i):
        start.wait()
        out[i] = vuka.cache.remember("fx:rates", fetch_rates, ttl=60)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ran) == 1
    assert out == [{"usd": 2500}] * 8


def test_purge_and_publish_drop_tagged_values(app):
    assert app.get("/").find("p.usd").text == "2500"
    vuka.cache.set("note", {"text": "x"}, tags=["notes"])
    assert vuka.cache.purge("rates") == 1  # the memo's entry
    assert app.get("/").find("p.usd").text == "2500"
    assert runs() == {"rate USD": 2}
    vuka.publish("notes", None)
    assert vuka.cache.get("note") is None
    vuka.cache.set("a", 1)
    vuka.cache.set("b", 2)
    assert vuka.cache.purge() >= 3  # everything: a, b and the memo's entry
    assert vuka.cache.get("a") is None and vuka.cache.get("b") is None
