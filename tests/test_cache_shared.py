"""vuka.cache.get/set/delete/remember/memo: the SDK's side of the engine's
shared cache (vuka-lang/web#204) — the calls' params, JSON values and keys,
a fill's lease, and the async forms — against a stand-in for the engine."""

import asyncio
import json
import threading

import pytest

import vuka
from vuka import VukaError, _aio, _run


class KVConn:
    """The engine's side of the shared cache, in memory: no ttl, no leases'
    waiting (a miss with fill hands out a lease)."""

    def __init__(self):
        self.values, self.calls, self.engine_caps = {}, [], ["cache"]
        self.closed = threading.Event()
        self.lock = threading.Lock()

    def on_worker_thread(self):
        return False

    def answer(self, method, params):
        with self.lock:
            self.calls.append((method, json.loads(json.dumps(params))))
            key = params.get("key")
            if method == "cache_get":
                if key in self.values:
                    return {"hit": True, "value": json.loads(self.values[key])}
                return {"hit": False, "fill": "tok"} if params.get("fill") else {"hit": False}
            if method == "cache_set":
                self.values[key] = json.dumps(params["value"])
                return {}
            if method == "cache_delete":
                return {"deleted": self.values.pop(key, None) is not None}
            if method == "cache_release":
                return {"released": True}
            raise AssertionError(method)

    def call(self, method, params, timeout=None):
        return self.answer(method, params)

    def send_request(self, method, params, callback=None):
        res = self.answer(method, params)
        if callback is not None:
            callback(res, None)


@pytest.fixture
def kv(monkeypatch):
    c = KVConn()
    monkeypatch.setattr(_run, "_live_conn", c)
    return c


def test_set_get_delete(kv):
    assert vuka.cache.get("k") is None
    assert vuka.cache.get("k", default=7) == 7
    vuka.cache.set("k", {"a": (1, 2)}, ttl="5m", tags=["t"])
    assert kv.calls[-1] == ("cache_set", {"key": "k", "value": {"a": [1, 2]}, "ttl": 300.0, "tags": ["t"]})
    assert vuka.cache.get("k") == {"a": [1, 2]}  # JSON: the tuple comes back a list
    vuka.cache.set("none", None, tags="one")
    assert kv.calls[-1] == ("cache_set", {"key": "none", "value": None, "tags": ["one"]})
    assert vuka.cache.get("none", default=1) is None  # a kept None is a hit
    assert vuka.cache.delete("k") is True and vuka.cache.delete("k") is False


def test_values_are_copies(kv):
    v = {"n": [1]}
    vuka.cache.set("k", v)
    v["n"].append(2)
    got = vuka.cache.get("k")
    got["n"].append(3)
    assert vuka.cache.get("k") == {"n": [1]}


def test_values_keys_and_params_are_checked(kv):
    with pytest.raises(VukaError, match=r"vuka.cache.set\('k'\): the value isn't JSON"):
        vuka.cache.set("k", {1, 2})
    with pytest.raises(VukaError, match="the value isn't JSON"):
        vuka.cache.set("k", float("nan"))
    with pytest.raises(TypeError, match="a key is a non-empty string"):
        vuka.cache.get("")
    with pytest.raises(TypeError, match="a key is a non-empty string"):
        vuka.cache.set(1, 1)
    with pytest.raises(VukaError, match="a key is at most 1024 bytes"):
        vuka.cache.get("k" * 1025)
    with pytest.raises(VukaError, match=r"vuka.cache.set: ttl='1d'"):
        vuka.cache.set("k", 1, ttl="1d")
    with pytest.raises(VukaError, match="from 1ms to a year"):
        vuka.cache.set("k", 1, ttl=400 * 24 * 3600)
    with pytest.raises(VukaError, match="tags=.*non-empty strings"):
        vuka.cache.set("k", 1, tags=[""])
    assert kv.calls == []


def test_remember(kv):
    runs = []

    def fetch():
        runs.append(1)
        return {"usd": 2500, "at": (1, 2)}

    assert vuka.cache.remember("rates", fetch, ttl=60) == {"usd": 2500, "at": [1, 2]}
    assert vuka.cache.remember("rates", fetch, ttl=60) == {"usd": 2500, "at": [1, 2]}
    assert len(runs) == 1
    assert kv.calls[0] == ("cache_get", {"key": "rates", "fill": 30.0})
    assert kv.calls[1] == ("cache_set", {"key": "rates", "ttl": 60.0, "value": {"usd": 2500, "at": [1, 2]}})


def test_remember_releases_its_lease_when_fn_raises(kv):
    def boom():
        raise RuntimeError("down")

    with pytest.raises(RuntimeError, match="down"):
        vuka.cache.remember("k", boom)
    assert kv.calls[-1] == ("cache_release", {"key": "k", "fill": "tok"})
    with pytest.raises(VukaError, match="the value isn't JSON"):
        vuka.cache.remember("k", object)
    assert kv.calls[-1] == ("cache_release", {"key": "k", "fill": "tok"})
    assert "k" not in kv.values


def test_remember_asking_for_its_own_key(kv):
    def again():
        return vuka.cache.remember("k", lambda: 1)

    with pytest.raises(VukaError, match="asks for the key it is computing"):
        vuka.cache.remember("k", again)
    assert vuka.cache.remember("other", lambda: vuka.cache.remember("inner", lambda: 2)) == 2


def test_memo(kv):
    runs = []

    @vuka.cache.memo(ttl="10m", tags=["rates"])
    def rate(base: str, quote: str = "TZS", *, scale: int = 1) -> float:
        runs.append((base, quote, scale))
        return 2500.0 * scale

    assert rate("USD") == 2500.0
    assert rate("USD", "TZS") == 2500.0  # a default given is the same call
    assert rate(base="USD", quote="TZS", scale=1) == 2500.0
    assert rate("USD", scale=2) == 5000.0
    assert runs == [("USD", "TZS", 1), ("USD", "TZS", 2)]
    assert rate.__name__ == "rate"
    keys = [p["key"] for m, p in kv.calls if m == "cache_set"]
    assert keys == [
        'vuka.memo:test_cache_shared.test_memo.<locals>.rate:{"base":"USD","quote":"TZS","scale":1}',
        'vuka.memo:test_cache_shared.test_memo.<locals>.rate:{"base":"USD","quote":"TZS","scale":2}',
    ]
    sets = [p for m, p in kv.calls if m == "cache_set"]
    assert sets[0]["ttl"] == 600.0 and sets[0]["tags"] == ["rates"]


def test_memo_bare_and_long_keys(kv):
    @vuka.cache.memo
    def echo(s):
        return s

    assert echo("x" * 500) == "x" * 500
    assert echo("x" * 500) == "x" * 500
    key = next(p["key"] for m, p in kv.calls if m == "cache_set")
    assert key.startswith("vuka.memo:test_cache_shared.") and "#" in key and len(key) < 200


def test_memo_arguments_must_be_json(kv):
    @vuka.cache.memo(ttl=1)
    def f(a, b=None):
        return 1

    with pytest.raises(VukaError, match=r"f\(b=\{1\}\): the arguments are the memo's key, so JSON"):
        f(1, b={1})
    with pytest.raises(VukaError, match="the value isn't JSON"):
        vuka.cache.memo(lambda: object())()
    with pytest.raises(VukaError, match=r"vuka.cache.memo: ttl='soon'"):
        vuka.cache.memo(ttl="soon")
    with pytest.raises(VukaError, match="timeout=0"):
        vuka.cache.memo(timeout=0)


def test_without_an_engine(monkeypatch):
    monkeypatch.setattr(_run, "_live_conn", None)
    with pytest.raises(VukaError, match="no engine is serving"):
        vuka.cache.get("k", timeout=0)


def test_an_engine_predating_the_shared_cache(kv):
    kv.engine_caps = ["session"]
    with pytest.raises(VukaError, match="predates the shared cache"):
        vuka.cache.set("k", 1)


def test_async(kv):
    runs = []

    @vuka.cache.memo(ttl=60)
    async def slow(n: int) -> int:
        runs.append(n)
        await asyncio.sleep(0)
        return n * 2

    async def main():
        await vuka.cache.aset("k", [1, 2], ttl=5)
        assert await vuka.cache.aget("k") == [1, 2]
        assert await vuka.cache.aget("missing", default="d") == "d"
        assert await vuka.cache.adelete("k") is True
        assert await slow(2) == 4 and await slow(2) == 4
        assert await vuka.cache.aremember("r", lambda: 5) == 5
        with pytest.raises(VukaError, match=r"await vuka.cache.aget"):
            vuka.cache.get("k")  # a sync call on the loop would block it
        return True

    assert _aio.run(main())
    assert runs == [2]
