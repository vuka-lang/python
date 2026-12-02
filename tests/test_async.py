"""async def handlers, endpoints, guards and providers (vuka-lang/python#15).

Timing thresholds sit at half the serial time (or further), so a slow
runner can't fail them by being slow; only running calls one after the
other can.
"""

import asyncio
import concurrent.futures
import random
import threading
import time
from collections.abc import AsyncIterator, Iterator

import pytest
from test_pool import Engine

import vuka
import vuka.testing
from vuka import VukaError, _aio, _di, _endpoints, _guard
from vuka._errors import HandlerError
from vuka._pool import Deferred, Pool
from vuka._run import _set_conn
from vuka._worker import Worker


@pytest.fixture(autouse=True)
def clean_registries():
    eps, guards = dict(_endpoints._registry), dict(_guard.registry)
    yield
    _endpoints._registry.clear()
    _endpoints._registry.update(eps)
    _guard.registry.clear()
    _guard.registry.update(guards)


def _log_class():
    """A page whose calls append to a log, as a plain def or an async def."""

    @vuka.live("/log")
    class Log(vuka.Live):
        seen: list = []

        def add(self, n: int, jitter: float):
            time.sleep(jitter)
            self.seen = [*self.seen, n]

        async def aadd(self, n: int, jitter: float):
            await asyncio.sleep(jitter)
            self.seen = [*self.seen, n]

    return Log


def _stateful(worker):
    """The engine's role (as tests/test_pool.py's): each call applied to the
    state its session's last call left, recording any call that starts
    before its session's previous one finished. A future reply (an async
    handler) counts as running until it completes."""
    store: dict[str, dict] = {}
    active: dict[str, int] = {}
    overlaps = []
    lock = threading.Lock()

    def finish(s, r):
        with lock:
            store[s] = r["state"]
            active[s] -= 1

    def handle(method, params):
        s = params["session"]
        with lock:
            active[s] = active.get(s, 0) + 1
            if active[s] > 1:
                overlaps.append(s)
            state = store.get(s, {})
        try:
            r = worker.handle(method, {**params, "state": state})
        except BaseException:
            with lock:
                active[s] -= 1
            raise
        if not isinstance(r, concurrent.futures.Future):
            finish(s, r)
            return r
        out = concurrent.futures.Future()

        def done(f):
            try:
                v = f.result()
            except BaseException as e:  # noqa: BLE001
                with lock:
                    active[s] -= 1
                out.set_exception(e)
                return
            finish(s, v)
            out.set_result(v)

        r.add_done_callback(done)
        return out

    return handle, store, overlaps


def _event(e, session, name, args, component="Log"):
    return e.engine.request("event", {"component": component, "session": session, "event": name, "args": args})


# -- the per-session order across sync and async ---------------------------------


@pytest.mark.parametrize("workers", [1, 2, 4, 8])
def test_one_session_mixing_sync_and_async_runs_in_arrival_order(workers):
    worker = Worker({"Log": _log_class().__vuka__})
    handle, store, overlaps = _stateful(worker)
    e = Engine(handle, workers)
    try:
        for n in range(40):
            _event(e, "s", "aadd" if n % 3 else "add", [n, 0.002])
        got = e.replies(40)
        assert all("r" in f for f in got.values())
        assert store["s"]["seen"] == list(range(40))
        assert overlaps == []
    finally:
        e.close()


@pytest.mark.parametrize("workers", [1, 2, 3, 8])
def test_mixed_ordering_under_stress(workers):
    """Hundreds of calls over a few sessions, sync and async at random with
    random jitter: each session's calls apply in the order sent, never two
    at once."""
    rng = random.Random(workers * 7)
    worker = Worker({"Log": _log_class().__vuka__})
    handle, store, overlaps = _stateful(worker)
    e = Engine(handle, workers)
    sessions = [f"s{i}" for i in range(6)]
    sent: dict[str, list[int]] = {s: [] for s in sessions}
    try:
        for n in range(500):
            s = rng.choice(sessions)
            sent[s].append(n)
            _event(e, s, rng.choice(("add", "aadd")), [n, rng.random() * 0.002])
        got = e.replies(500, timeout=60)
        assert all("r" in f for f in got.values())
        for s in sessions:
            assert store[s]["seen"] == sent[s]
        assert overlaps == []
    finally:
        e.close()


def test_one_worker_keeps_global_order_for_sync_calls_beside_async_ones():
    """workers=1 is still v0 for plain calls; an async session's calls queue behind its await."""
    order = []

    @vuka.live("/o")
    class Order(vuka.Live):
        def s(self, n: int):
            order.append(n)

        async def a(self, n: int):
            await asyncio.sleep(0.05)
            order.append(n)

    worker = Worker({"Order": Order.__vuka__})
    e = Engine(worker.handle, 1)
    try:
        _event(e, "slow", "a", [0], "Order")
        for n in range(1, 20):
            _event(e, f"s{n % 3}", "s", [n], "Order")
        _event(e, "slow", "s", [20], "Order")
        e.replies(21)
        assert order[:19] == list(range(1, 20))  # the plain calls in arrival order, not behind the await
        assert order[19:] == [0, 20]  # the async session's next call waited for its await
    finally:
        e.close()


# -- awaiting holds no worker ---------------------------------------------------------


@pytest.mark.parametrize("workers", [1, 4])
def test_awaits_dont_occupy_workers(workers):
    """50 sessions awaiting 0.5s each finish in about one await's time, even
    with one worker; a plain call meanwhile isn't kept waiting either."""

    @vuka.live("/z")
    class Z(vuka.Live):
        done: bool = False

        async def nap(self):
            await asyncio.sleep(0.5)
            self.done = True

        def ping(self):
            self.done = True

    worker = Worker({"Z": Z.__vuka__})
    e = Engine(worker.handle, workers)
    try:
        _aio.loop()  # started before the clock
        t = time.monotonic()
        ids = [_event(e, f"s{i}", "nap", [], "Z") for i in range(50)]
        ping = _event(e, "other", "ping", [], "Z")
        got = {}
        while ping not in got:
            f = e.engine.recv(timeout=10)
            got[f["id"]] = (f, time.monotonic() - t)
        assert got[ping][1] < 0.25, got[ping][1]  # under half of one await
        rest = e.replies(len(ids) + 1 - len(got))
        took = time.monotonic() - t
        assert all(f["r"]["state"] == {"done": True} for f in rest.values())
        assert took < 12.5, took  # serial: 50 x 0.5 = 25s
        assert took < 2.5, took  # in fact about one await
    finally:
        e.close()


def test_one_session_still_awaits_one_call_at_a_time():
    @vuka.live("/z")
    class Z(vuka.Live):
        async def nap(self):
            await asyncio.sleep(0.1)

    e = Engine(Worker({"Z": Z.__vuka__}).handle, 4)
    try:
        t = time.monotonic()
        for _ in range(4):
            _event(e, "same", "nap", [], "Z")
        e.replies(4)
        assert time.monotonic() - t >= 0.4
    finally:
        e.close()


# -- the async counter, replies and errors ----------------------------------------------


def test_async_counter_mount_event_info_update():
    seen = []

    @vuka.live("/c", subscribe="counts")
    class Counter(vuka.Live):
        count: int = 0

        async def mount(self, ctx: vuka.Context):
            await asyncio.sleep(0)
            seen.append(("mount", ctx.call, threading.current_thread().name))
            self.count = 10

        async def add(self, n: int):
            await asyncio.sleep(0.01)
            self.count += n

        async def info(self, topic, data):
            self.count += data

        async def update(self):
            self.count = -self.count

    e = Engine(Worker({"Counter": Counter.__vuka__}).handle, 2)
    try:
        call = {"component": "Counter", "session": "s"}
        m = e.engine.request("mount", {**call, "url": "/c", "state": {}})
        assert e.replies(1)[m]["r"] == {"state": {"count": 10}, "subscribe": ["counts"]}
        assert seen == [("mount", "mount", _aio.THREAD_NAME)]
        ev = e.engine.request("event", {**call, "state": {"count": 10}, "event": "add", "args": [5]})
        assert e.replies(1)[ev]["r"]["state"] == {"count": 15}
        i = e.engine.request("info", {**call, "state": {"count": 15}, "topic": "counts", "data": 2})
        assert e.replies(1)[i]["r"]["state"] == {"count": 17}
        u = e.engine.request("update", {**call, "state": {"count": 17}, "url": "/c"})
        assert e.replies(1)[u]["r"]["state"] == {"count": -17}
    finally:
        e.close()


@pytest.mark.parametrize("workers", [1, 4])
def test_async_exceptions_are_err_frames_and_the_session_goes_on(workers, capsys):
    @vuka.live("/x")
    class X(vuka.Live):
        n: int = 0

        async def go(self, n: int):
            await asyncio.sleep(0.005)
            if n == 1:
                raise ValueError("boom")
            if n == 2:
                raise HandlerError("custom", "coded")
            self.n = n

        async def bad(self, n: int):
            pass

    e = Engine(Worker({"X": X.__vuka__}).handle, workers)
    try:
        ids = [_event(e, "s", "go", [n], "X") for n in range(4)]
        coerced = _event(e, "s", "bad", ["many"], "X")
        got = e.replies(5)
        assert got[ids[0]]["r"]["state"] == {"n": 0}
        assert got[ids[1]]["err"] == {"code": "internal", "message": "ValueError: boom"}
        assert got[ids[2]]["err"] == {"code": "custom", "message": "coded"}
        assert got[ids[3]]["r"]["state"] == {"n": 3}
        assert got[coerced]["err"]["code"] == "bad_args"
        err = capsys.readouterr().err
        assert "Traceback" in err and "ValueError: boom" in err
    finally:
        e.close()


def test_a_class_swapped_mid_stream_with_async_handlers():
    """The dev loop's swap (worker.components = new) with async handlers:
    calls in flight finish with the old class, later ones run the new."""

    def counter(step):
        @vuka.live("/c")
        class Counter(vuka.Live):
            by: list = []

            async def add(self):
                await asyncio.sleep(0.001)
                self.by = [*self.by, step]

        return Counter

    worker = Worker({"Counter": counter(1).__vuka__})
    handle, store, overlaps = _stateful(worker)
    e = Engine(handle, 4)
    sessions = [f"s{i}" for i in range(5)]
    try:
        for i in range(300):
            if i == 150:
                worker.components = {"Counter": counter(1000).__vuka__}
            _event(e, sessions[i % 5], "add", [], "Counter")
        got = e.replies(300)
        assert [f for f in got.values() if "err" in f] == []
        for s in sessions:
            assert len(store[s]["by"]) == 60
            assert store[s]["by"] == sorted(store[s]["by"])
        assert sum(store[s]["by"].count(1000) for s in sessions) >= 150
        assert overlaps == []
    finally:
        e.close()


# -- publish from a coroutine -------------------------------------------------------------


@pytest.mark.parametrize("workers", [1, 2])
def test_publish_from_async_handlers_never_waits(workers):
    """The engine answers the publishes only after the publishing sessions'
    own infos came back (as tests/test_pool.py's): a waiting publish would
    deadlock; from the event loop it goes at once."""

    @vuka.live("/p", subscribe="t")
    class Pub(vuka.Live):
        got: int = 0

        async def shout(self):
            vuka.publish("t", 1)
            await asyncio.sleep(0)

        async def info(self, topic, data):
            self.got += data

    e = Engine(Worker({"Pub": Pub.__vuka__}).handle, workers)
    _set_conn(e.conn)
    try:
        n = 6
        ev_ids = {
            e.engine.request("event", {"component": "Pub", "session": f"s{i}", "event": "shout", "args": []})
            for i in range(n)
        }
        publishes, events = [], {}
        while len(publishes) < n or len(events) < n:
            f = e.engine.recv(timeout=10)
            assert f is not None, "no frame: deadlocked"
            (publishes.append(f) if f.get("method") == "publish" else events.__setitem__(f["id"], f))
        assert set(events) == ev_ids and all("r" in f for f in events.values())
        infos = {
            e.engine.request(
                "info", {"component": "Pub", "session": f"s{i}", "state": {"got": 0}, "topic": "t", "data": 1}
            )
            for i in range(n)
        }
        got = e.replies(n, timeout=10)
        assert set(got) == infos and all(f["r"]["state"] == {"got": 1} for f in got.values())
        for p in publishes:
            e.engine.send({"id": p["id"], "r": {}})
    finally:
        _set_conn(None)
        e.close()


def test_publish_from_the_loop_doesnt_wait_for_an_engine():
    async def go():
        t = time.monotonic()
        with pytest.raises(VukaError, match="no engine is serving"):
            vuka.publish("t", 1, timeout=5)
        return time.monotonic() - t

    _set_conn(None)
    assert _aio.run(go()) < 1


# -- endpoints and guards -------------------------------------------------------------------


def test_async_endpoint():
    @vuka.get("/api/slow/{id}")
    async def slow(id: int, times: int = 1):
        await asyncio.sleep(0.01)
        return {"id": id, "times": times}

    @vuka.post("/api/boom")
    async def boom():
        raise ValueError("nope")

    e = Engine(Worker({}).handle, 1)
    try:
        ok = e.engine.request(
            "request",
            {
                "method": "GET",
                "endpoint": "/api/slow/{id}",
                "url": "/api/slow/7?times=3",
                "params": {"id": "7"},
                "query": {"times": ["3"]},
            },
        )
        bad = e.engine.request("request", {"method": "POST", "endpoint": "/api/boom", "url": "/api/boom"})
        got = e.replies(2)
        assert got[ok]["r"] == {"status": 200, "body": {"kind": "json", "data": {"id": 7, "times": 3}}}
        assert got[bad]["err"] == {"code": "internal", "message": "ValueError: nope"}
    finally:
        e.close()


def test_async_guard():
    @vuka.guard
    async def owner(ctx, id: int):
        await asyncio.sleep(0)
        if id == 0:
            raise vuka.Redirect("/login")
        return id == 7 or vuka.Refuse("forbidden", "not yours")

    w = Worker({}, guards=dict(_guard.registry))
    e = Engine(w.handle, 2)
    try:
        ids = [
            e.engine.request("guard", {"guard": "owner", "component": "A", "state": {"id": n}, "url": "/a"})
            for n in (7, 0, 3)
        ]
        got = e.replies(3)
        assert [got[i]["r"] for i in ids] == [
            {"ok": True},
            {"redirect": "/login"},
            {"error": {"code": "forbidden", "message": "not yours"}},
        ]
    finally:
        e.close()


# -- providers --------------------------------------------------------------------------------


class Database:
    pass


class Session:
    pass


class Billing:
    def __init__(self, db):
        self.db = db


def _worker(*classes):
    return Worker({c.__name__: c.__vuka__ for c in classes})


def _wait(r):
    return r.result(timeout=10) if isinstance(r, concurrent.futures.Future) else r


def _event_call(w, comp, name, args=(), session="s1"):
    return _wait(
        w.handle("event", {"component": comp, "session": session, "state": {}, "event": name, "args": list(args)})
    )


def test_async_providers_lifecycle_and_teardown_order():
    log = []

    @vuka.provide
    async def database() -> AsyncIterator[Database]:
        await asyncio.sleep(0)
        log.append(f"db+ {threading.current_thread().name}")
        yield Database()
        await asyncio.sleep(0)
        log.append(f"db- {threading.current_thread().name}")

    @vuka.provide
    def billing(db: Database) -> Iterator[Billing]:
        log.append("billing+")
        yield Billing(db)
        log.append("billing-")

    @vuka.provide(scope="call")
    async def session(b: Billing, ctx: vuka.Context) -> AsyncIterator[Session]:
        log.append(f"session+ {ctx.event}")
        try:
            yield Session()
            log.append("session- commit")
        except ValueError as e:
            log.append(f"session- rollback {e}")
            raise

    @vuka.live("/a")
    class A(vuka.Live):
        async def go(self, s: Session, b: Billing):
            await asyncio.sleep(0)
            log.append("go")

        async def boom(self, s: Session):
            raise ValueError("nope")

    w = _worker(A)
    _event_call(w, "A", "go")
    with pytest.raises(ValueError, match="nope"):
        _event_call(w, "A", "boom")
    w.container.close()
    assert log == [
        f"db+ {_aio.THREAD_NAME}",
        "billing+",
        "session+ go",
        "go",
        "session- commit",
        "session+ boom",
        "session- rollback nope",
        "billing-",
        f"db- {_aio.THREAD_NAME}",
    ]


def test_a_sync_handler_may_use_an_async_singleton_built_once():
    built = []

    @vuka.provide
    async def database() -> Database:
        await asyncio.sleep(0.05)
        built.append(threading.current_thread().name)
        return Database()

    @vuka.live("/s")
    class S(vuka.Live):
        who: str = ""

        def go(self, db: Database):
            self.who = type(db).__name__

    w = _worker(S)
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda i: _event_call(w, "S", "go", session=f"s{i}"), range(16)))
    assert all(r["state"] == {"who": "Database"} for r in results)
    assert built == [_aio.THREAD_NAME]


def test_sync_and_async_askers_share_one_build():
    """A singleton asked from worker threads and from coroutines at once is built once."""
    built = []

    @vuka.provide
    def database() -> Database:
        time.sleep(0.05)
        built.append(1)
        return Database()

    @vuka.live("/m")
    class M(vuka.Live):
        def s(self, db: Database):
            pass

        async def a(self, db: Database):
            pass

    w = _worker(M)
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda i: _event_call(w, "M", "a" if i % 2 else "s", session=f"s{i}"), range(16)))
    assert built == [1]


def test_a_sync_handler_needing_an_async_call_scoped_value_is_a_startup_error():
    @vuka.provide(scope="call")
    async def session() -> Session:
        return Session()

    @vuka.live("/bad")
    class Bad(vuka.Live):
        def go(self, s: Session):
            pass

    with pytest.raises(VukaError, match=r"Bad\.go is a plain def but its parameter s needs Session, which .*session"):
        _di.Graph.build([Bad.__vuka__])


def test_the_startup_error_reaches_through_a_sync_call_scoped_provider():
    @vuka.provide(scope="call")
    async def session() -> Session:
        return Session()

    @vuka.provide(scope="call")
    def billing(s: Session) -> Billing:
        return Billing(s)

    @vuka.live("/bad")
    class Bad(vuka.Live):
        def mount(self, b: Billing):
            pass

    with pytest.raises(VukaError, match=r"needs Session \(through Billing\).*make the handler async def"):
        _di.Graph.build([Bad.__vuka__])

    @vuka.live("/good")
    class Good(vuka.Live):
        async def mount(self, b: Billing):
            pass

    _di.Graph.build([Good.__vuka__])  # an async handler may


def test_async_eager_singleton_at_start():
    log = []

    @vuka.provide(eager=True)
    async def database() -> AsyncIterator[Database]:
        log.append("db+")
        yield Database()
        log.append("db-")

    c = _di.Container(_di.Graph.build())
    c.start()
    assert log == ["db+"]
    c.close()
    assert log == ["db+", "db-"]


def test_async_provider_returning_without_yield():
    @vuka.provide
    async def database() -> AsyncIterator[Database]:
        return
        yield

    c = _di.Container(_di.Graph.build())
    with pytest.raises(VukaError, match="returned without yielding its value"):
        c._resolve(Database, None)


def test_a_failed_async_build_is_retried():
    tries = []

    @vuka.provide
    async def database() -> Database:
        tries.append(1)
        if len(tries) == 1:
            raise OSError("down")
        return Database()

    c = _di.Container(_di.Graph.build())
    with pytest.raises(OSError, match="down"):
        c._resolve(Database, None)
    assert isinstance(c._resolve(Database, None), Database)
    assert len(tries) == 2


# -- the pool's deferral ----------------------------------------------------------------------


@pytest.mark.parametrize("size", [1, 3])
def test_pool_holds_a_deferred_session_without_a_worker(size):
    pool = Pool(size).start()
    order = []
    d = Deferred()
    pool.submit("k", lambda: (order.append("first"), d)[1])
    pool.submit("k", lambda: order.append("second"))
    other = threading.Event()
    pool.submit("j", other.set)
    assert other.wait(5)  # the one worker is free while "k" is deferred
    time.sleep(0.05)
    assert order == ["first"]
    d.finish()
    deadline = time.monotonic() + 5
    while (order != ["first", "second"] or pool._held) and time.monotonic() < deadline:
        time.sleep(0.005)  # the key is let go just after the second job returns
    assert order == ["first", "second"]
    assert pool._held == {}
    pool.close()


def test_spawn_is_reserved():
    with pytest.raises(VukaError, match="vuka.spawn is reserved"):
        vuka.spawn  # noqa: B018


# -- the real engine ------------------------------------------------------------------------------

ASYNC_COUNTER = """\
<script lang="python">
import asyncio
from collections.abc import AsyncIterator

import vuka

import labels


class Clock:
    def __init__(self, start):
        self.start = start


@vuka.provide
async def clock() -> AsyncIterator[Clock]:
    await asyncio.sleep(0)
    yield Clock(labels.START)


@vuka.live()
class Counter(vuka.Live):
    count: int = 0
    step: vuka.Url[int] = 5

    async def mount(self, clock: Clock):
        await asyncio.sleep(0.01)
        self.count = clock.start

    async def add(self, n: int):
        await asyncio.sleep(0.01)
        self.count += n

    def reset(self):
        self.count = 0
</script>

<main class="counter">
  <p class="count">{count}</p>
  <button class="one" onClick={add(1)}>+1</button>
  <button class="step" onClick={add(step)}>+{step}</button>
  <button class="reset" onClick={reset}>reset</button>
</main>
"""


@vuka.testing.requires_engine
def test_async_counter_on_the_real_engine(tmp_path, monkeypatch):
    import sys

    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(ASYNC_COUNTER)
    (tmp_path / "labels.py").write_text("START = 3\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        with vuka.testing.start(tmp_path, name="async") as app:
            assert app.get("/").find("p.count").text == "3"
            pages = [app.join("/") for _ in range(3)]
            errors = []

            def drive(live, n):
                try:
                    for _ in range(n):
                        live.click("add", 1)
                except BaseException as e:  # noqa: BLE001
                    errors.append(e)

            threads = [threading.Thread(target=drive, args=(p, n)) for p, n in zip(pages, (5, 3, 8), strict=True)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert not errors
            assert [p.find("p.count").text for p in pages] == ["8", "6", "11"]
            pages[0].click("reset")  # a plain handler on the same page
            pages[0].click("add", 2)
            assert pages[0].find("p.count").text == "2"
    finally:
        sys.modules.pop("labels", None)


def _click(base, path, n):
    """GET ``path``, join its live socket and click ``add(n)``: the count shown after."""
    import json
    import re
    import urllib.request

    from websockets.sync.client import connect

    from vuka import _markup

    with urllib.request.urlopen(base + path, timeout=10) as r:
        html = r.read().decode()
    token = vuka.testing.TOKEN.search(html).group(1)
    with connect("ws" + base[len("http") :] + "/_vuka/live?t=" + token, origin=base, open_timeout=10) as ws:
        ws.send(json.dumps(vuka.testing.join_message(1)))
        page = json.loads(ws.recv(timeout=10))["html"]
        inst = vuka.testing.INSTANCE.search(page).group(1)
        ws.send(json.dumps(vuka.testing.event_message(2, f"{inst}:add", args=[n])))
        while True:
            m = json.loads(ws.recv(timeout=10))
            if m.get("updates"):
                page = _markup.apply_updates(page, m["updates"])
            if m.get("ref") == 2:
                assert m.get("type") == "patch", m
                break
    return re.search(r'<p class="count[^"]*">([^<]*)</p>', page).group(1)


@pytest.mark.skipif(
    not (__import__("os").environ.get("VUKA_ENGINE_BIN") and __import__("os").environ.get("VUKA_BIN")),
    reason="set VUKA_ENGINE_BIN and VUKA_BIN to run the end-to-end test",
)
def test_dev_loop_swaps_async_handlers(tmp_path):
    """``python app.py --dev`` with async handlers and an async provider: a
    module edit swaps the classes and services in (same engine), a markup
    edit restarts the engine; async calls are served throughout."""
    import os
    import shutil
    import signal

    from conftest import EXAMPLE
    from test_dev_e2e import DevApp, count_p, edit, get

    root = tmp_path / "counter"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    (root / "labels.py").write_text("START = 3\n")
    index = root / "pages" / "index.vuka.html"
    src = index.read_text()
    tail = src.split("</script>", 1)[1]
    index.write_text(ASYNC_COUNTER.split("</script>", 1)[0] + "</script>" + tail)
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", FEED_TICK="0", PYTHONUNBUFFERED="1")
    env.pop("VUKA_DEV", None)
    env.pop("VUKA_DEV_LIVE_KEY", None)
    a = DevApp(root, env)
    try:
        base = a.wait_for(a.out, r"vuka: serving counter on (http://\S+) \(2 pages\)").group(1)
        assert count_p(get(base + "/")) == '<p class="count">3</p>'
        assert _click(base, "/", 2) == "5"

        # a module edit: same manifest, the worker takes the new classes and container
        time.sleep(1)  # the watcher's first look, so it knows labels.py as imported, before the edit
        (root / "labels.py").write_text("START = 40\n")
        a.wait_for(a.out, r"vuka: reloaded labels\.py")
        assert count_p(get(base + "/")) == '<p class="count">40</p>'
        assert _click(base, "/", 1) == "41"

        # a markup edit: the engine restarts with the new manifest
        edit(index, '<p class="count">', '<p class="count edited">')
        a.wait_for(a.out, r"vuka: reloaded pages/index\.vuka\.html")
        assert count_p(get(base + "/")) == '<p class="count edited">40</p>'
        assert _click(base, "/", 5) == "45"

        a.proc.send_signal(signal.SIGINT)
        assert a.proc.wait(timeout=30) == 0, "".join(a.lines)
        assert "vuka: stopped\n" in a.lines
        assert not any("Traceback" in line for line in a.lines), "".join(a.lines)
    finally:
        if a.proc.poll() is None:
            a.proc.kill()
            a.proc.wait()
