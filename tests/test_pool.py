"""The worker pool: per-session order, overlap across sessions, swaps and publish."""

import random
import socket
import threading
import time

import pytest

import vuka
from test_protocol import FakeEngine
from vuka import VukaError
from vuka._errors import HandlerError
from vuka._pool import DEFAULT_WORKERS, WORKERS_ENV, Pool, resolve_workers, session_key
from vuka._protocol import Connection
from vuka._run import _set_conn
from vuka._worker import Worker


def _log_class():
    @vuka.live("/log")
    class Log(vuka.Live):
        seen: list = []

        def add(self, n: int, jitter: float):
            time.sleep(jitter)
            self.seen = [*self.seen, n]

    return Log


class Engine:
    """A fake engine over a socketpair, holding each session's state between calls."""

    def __init__(self, handler, workers):
        host_sock, self.engine_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.conn = Connection(host_sock, handler, workers=workers).start()
        self.engine = FakeEngine(self.engine_sock)

    def replies(self, n, timeout=30):
        out = {}
        deadline = time.monotonic() + timeout
        while len(out) < n:
            f = self.engine.recv(timeout=max(0.1, deadline - time.monotonic()))
            assert f is not None
            out[f["id"]] = f
        return out

    def close(self):
        self.conn.close()
        self.engine_sock.close()


def _stateful(worker):
    """A handler applying each call to the state the last call of its session left:
    the engine's role, so a call run out of order or beside its session's
    previous one shows in the state sequence."""
    store: dict[str, dict] = {}
    active: dict[str, int] = {}
    overlaps = []
    lock = threading.Lock()

    def handle(method, params):
        s = params["session"]
        with lock:
            active[s] = active.get(s, 0) + 1
            if active[s] > 1:
                overlaps.append(s)
            state = store.get(s, {})
        try:
            r = worker.handle(method, {**params, "state": state})
            with lock:
                store[s] = r["state"]
            return r
        finally:
            with lock:
                active[s] -= 1

    return handle, store, overlaps


@pytest.mark.parametrize("workers", [1, 2, 4, 8])
def test_one_session_runs_in_arrival_order(workers):
    worker = Worker({"Log": _log_class().__vuka__})
    handle, store, overlaps = _stateful(worker)
    e = Engine(handle, workers)
    try:
        for n in range(40):
            e.engine.request("event", {"component": "Log", "session": "s", "event": "add", "args": [n, 0.003]})
        got = e.replies(40)
        assert all("r" in f for f in got.values())
        assert store["s"]["seen"] == list(range(40))
        assert overlaps == []
    finally:
        e.close()


@pytest.mark.parametrize("workers", [1, 3, 8])
def test_ordering_under_stress(workers):
    """Hundreds of calls over a few sessions, random jitter: each session's
    calls apply in the order sent, never two at once."""
    rng = random.Random(workers)
    worker = Worker({"Log": _log_class().__vuka__})
    handle, store, overlaps = _stateful(worker)
    e = Engine(handle, workers)
    sessions = [f"s{i}" for i in range(6)]
    sent: dict[str, list[int]] = {s: [] for s in sessions}
    try:
        for n in range(400):
            s = rng.choice(sessions)
            sent[s].append(n)
            e.engine.request(
                "event", {"component": "Log", "session": s, "event": "add", "args": [n, rng.random() * 0.002]}
            )
        got = e.replies(400)
        assert all("r" in f for f in got.values())
        for s in sessions:
            assert store[s]["seen"] == sent[s]
        assert overlaps == []
    finally:
        e.close()


def test_one_worker_keeps_global_arrival_order():
    """workers=1 is v0: every call, whatever its session, in arrival order."""
    order = []

    def handler(method, params):
        time.sleep(0.002)
        order.append(params["n"])
        return {}

    e = Engine(handler, 1)
    try:
        for n in range(30):
            e.engine.request("event", {"session": f"s{n % 3}", "n": n})
        e.replies(30)
        assert order == list(range(30))
    finally:
        e.close()


@pytest.mark.parametrize("workers,overlap", [(1, False), (2, True), (4, True)])
def test_sessions_overlap_with_more_than_one_worker(workers, overlap):
    def handler(method, params):
        time.sleep(0.2)
        return {}

    e = Engine(handler, workers)
    try:
        t = time.monotonic()
        e.engine.request("event", {"session": "a"})
        e.engine.request("event", {"session": "b"})
        e.replies(2)
        took = time.monotonic() - t
        if overlap:
            assert took < 0.36, took  # well under the 0.4s a serial run takes
        else:
            assert took >= 0.4, took
    finally:
        e.close()


def test_helpers_sleep_when_idle_and_wake_again_on_a_stall():
    """A helper woken for blocked calls goes back to sleep once the queue
    drains, and is woken again by the next stall."""
    pool = Pool(3).start()
    for _ in range(2):
        done = threading.Barrier(4, timeout=5)
        t = time.monotonic()
        for k in ("a", "b", "c"):
            pool.submit(k, lambda done=done: (time.sleep(0.2), done.wait()))
        done.wait()
        assert time.monotonic() - t < 0.5  # well under the 0.6s a serial run takes
        deadline = time.monotonic() + 5
        while pool._dormant != 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert pool._dormant == 2
    pool.close()


def test_calls_that_finish_quickly_stay_on_one_worker():
    """No stall, no helper: a stream of short calls runs on the primary alone."""
    pool = Pool(4, stall=0.05).start()
    threads = set()
    done = threading.Event()
    for i in range(200):
        pool.submit(f"s{i}", lambda: threads.add(threading.current_thread().name))
    pool.submit(None, done.set)
    assert done.wait(5)
    assert threads == {"vuka-worker"}
    pool.close()


def test_a_session_never_overlaps_itself_even_with_free_workers():
    def handler(method, params):
        time.sleep(0.1)
        return {}

    e = Engine(handler, 4)
    try:
        t = time.monotonic()
        e.engine.request("event", {"session": "a"})
        e.engine.request("event", {"session": "a"})
        e.replies(2)
        assert time.monotonic() - t >= 0.2
    finally:
        e.close()


@pytest.mark.parametrize("workers", [1, 4])
def test_errors_keep_their_frames_and_the_session_going(workers, capsys):
    calls = []

    def handler(method, params):
        calls.append(params["n"])
        if params["n"] == 1:
            raise ValueError("boom")
        if params["n"] == 2:
            raise HandlerError("custom", "coded")
        return {"n": params["n"]}

    e = Engine(handler, workers)
    try:
        ids = [e.engine.request("event", {"session": "s", "n": n}) for n in range(4)]
        got = e.replies(4)
        assert got[ids[0]]["r"] == {"n": 0}
        assert got[ids[1]]["err"] == {"code": "internal", "message": "ValueError: boom"}
        assert got[ids[2]]["err"] == {"code": "custom", "message": "coded"}
        assert got[ids[3]]["r"] == {"n": 3}
        assert calls == [0, 1, 2, 3]
        assert "Traceback" in capsys.readouterr().err
    finally:
        e.close()


def _counter(step):
    @vuka.live("/c")
    class Counter(vuka.Live):
        n: int = 0
        by: list = []

        def add(self):
            time.sleep(0.001)
            self.n += step
            self.by = [*self.by, step]

    return Counter


def test_a_class_swapped_mid_stream_loses_no_call():
    """The dev loop's swap (Supervisor._tick: worker.components = new): calls
    in flight finish with the old class, later ones run the new; per session
    the switch happens once."""
    worker = Worker({"Counter": _counter(1).__vuka__})
    handle, store, overlaps = _stateful(worker)
    e = Engine(handle, 4)
    sessions = [f"s{i}" for i in range(5)]
    try:
        for i in range(300):
            if i == 150:
                worker.components = {"Counter": _counter(1000).__vuka__}
            e.engine.request("event", {"component": "Counter", "session": sessions[i % 5], "event": "add", "args": []})
        got = e.replies(300)
        assert [f for f in got.values() if "err" in f] == []
        for s in sessions:
            by = store[s]["by"]
            assert len(by) == 60
            assert by == sorted(by)  # old class's calls, then the new one's: never back
        # every call sent after the swap runs the new class (some sent before it may too)
        assert sum(store[s]["by"].count(1000) for s in sessions) >= 150
        assert overlaps == []
    finally:
        e.close()


@pytest.mark.parametrize("workers", [1, 2, 4])
def test_publish_from_handlers_never_deadlocks(workers):
    """Every worker publishing at once, and the engine answering each publish
    only after the publishing session's own info came back: a waiting
    publish would deadlock (the info is ordered behind the call that
    published); the handler's publish goes without waiting."""

    @vuka.live("/p", subscribe="t")
    class Pub(vuka.Live):
        got: int = 0

        def shout(self):
            vuka.publish("t", 1)

        def info(self, topic, data):
            self.got += data

    worker = Worker({"Pub": Pub.__vuka__})
    e = Engine(worker.handle, workers)
    _set_conn(e.conn)
    try:
        n = workers * 2
        ev_ids = {
            e.engine.request(
                "event", {"component": "Pub", "session": f"s{i}", "state": {}, "event": "shout", "args": []}
            )
            for i in range(n)
        }
        publishes, events = [], {}
        while len(publishes) < n or len(events) < n:
            f = e.engine.recv(timeout=10)
            assert f is not None, "no frame: deadlocked"
            if f.get("method") == "publish":
                publishes.append(f)
            else:
                events[f["id"]] = f
        assert set(events) == ev_ids and all("r" in f for f in events.values())
        info_ids = {
            e.engine.request(
                "info", {"component": "Pub", "session": f"s{i}", "state": {"got": 0}, "topic": "t", "data": 1}
            )
            for i in range(n)
        }
        infos = e.replies(n, timeout=10)
        assert set(infos) == info_ids and all(f["r"]["state"] == {"got": 1} for f in infos.values())
        for p in publishes:
            e.engine.send({"id": p["id"], "r": {}})
    finally:
        _set_conn(None)
        e.close()


def test_pool_runs_unkeyed_jobs_freely_and_survives_a_raising_job(capsys):
    pool = Pool(3).start()
    done = threading.Event()
    hits = []

    def boom():
        raise RuntimeError("job failed")

    pool.submit(None, boom)
    for i in range(3):
        pool.submit(None, lambda i=i: (time.sleep(0.05), hits.append(i)))
    pool.submit("k", done.set)
    assert done.wait(5)
    time.sleep(0.1)
    assert sorted(hits) == [0, 1, 2]
    assert "job failed" in capsys.readouterr().err
    pool.close()


def test_session_key():
    assert session_key({"session": "abc"}) == "abc"
    assert session_key({"session": ""}) is None
    assert session_key({"session": 5}) is None
    assert session_key({}) is None
    assert session_key(None) is None


def test_workers_setting(monkeypatch):
    monkeypatch.delenv(WORKERS_ENV, raising=False)
    assert resolve_workers(None) == DEFAULT_WORKERS == min(8, __import__("os").cpu_count() or 1)
    assert resolve_workers(3) == 3
    monkeypatch.setenv(WORKERS_ENV, "5")
    assert resolve_workers(None) == 5
    assert resolve_workers(2) == 2  # the argument wins
    monkeypatch.setenv(WORKERS_ENV, "lots")
    with pytest.raises(VukaError, match="VUKA_WORKERS=lots: not a whole number"):
        resolve_workers(None)
    monkeypatch.setenv(WORKERS_ENV, "0")
    with pytest.raises(VukaError, match="at least one"):
        resolve_workers(None)
    with pytest.raises(VukaError, match=r"vuka.run\(workers=0\)"):
        resolve_workers(0)
    with pytest.raises(VukaError, match="whole number"):
        resolve_workers(2.5)
    with pytest.raises(ValueError):
        Pool(0)
