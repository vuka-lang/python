"""Rate limits (vuka-lang/web#229): vuka.Limit on pages, endpoints, API
prefixes and raw prefixes in the manifest, and its validation."""

import datetime

import pytest

import vuka
from vuka import _api, _endpoints, _raw
from vuka._errors import VukaError
from vuka._limit import Limit


@pytest.fixture(autouse=True)
def _clean():
    _api.reset()
    saved_e = dict(_endpoints._registry)
    saved_r = dict(_raw._registry)
    _endpoints._registry.clear()
    _raw._registry.clear()
    yield
    _api.reset()
    _endpoints._registry.clear()
    _endpoints._registry.update(saved_e)
    _raw._registry.clear()
    _raw._registry.update(saved_r)


def test_limit_manifest():
    assert Limit(10).manifest() == {"rate": 10}
    assert Limit(10, per=60).manifest() == {"rate": 10, "per": "60s"}
    assert Limit(10, per=datetime.timedelta(minutes=1), burst=5).manifest() == {
        "rate": 10,
        "per": "60s",
        "burst": 5,
    }
    assert Limit(10, key="ip").manifest() == {"rate": 10, "key": "ip"}
    assert Limit(10, events=True).manifest(page=True) == {"rate": 10, "events": True}
    assert Limit(10, per=1.5).manifest() == {"rate": 10, "per": "1.5s"}


def test_limit_validation():
    with pytest.raises(VukaError, match="admits at least 1"):
        Limit(0)
    with pytest.raises(VukaError, match="extra requests"):
        Limit(5, burst=-1)
    with pytest.raises(VukaError, match="counter counts"):
        Limit(5, key="session")
    with pytest.raises(VukaError, match="a window is 1s to 1h"):
        Limit(5, per=0)
    with pytest.raises(VukaError, match="a window is 1s to 1h"):
        Limit(5, per=datetime.timedelta(hours=2))
    with pytest.raises(VukaError, match="events= is a page's limit"):
        Limit(5, events=True).manifest()


def test_endpoint_limit_in_manifest():
    @vuka.get("/scarce", limit=Limit(2, per=60, burst=1))
    def scarce():
        return "ok"

    @vuka.get("/open")
    def open_():
        return "ok"

    specs = {(e.method, e.path): e for e in _endpoints.endpoints()}
    assert specs[("GET", "/scarce")].manifest()["limit"] == {"rate": 2, "per": "60s", "burst": 1}
    assert "limit" not in specs[("GET", "/open")].manifest()

    with pytest.raises(VukaError, match="a vuka.Limit"):

        @vuka.get("/bad", limit=7)
        def bad():
            return "ok"


def test_api_limit_in_manifest():
    vuka.api("/api/", limit=Limit(600, per=60))
    # limit alone satisfies "an api says one of them"
    vuka.api("/public/", token_only=False, limit=Limit(100))
    got = {a["prefix"]: a for a in _api.manifest()}
    assert got["/api/"]["limit"] == {"rate": 600, "per": "60s"}
    assert got["/public/"]["limit"] == {"rate": 100}

    with pytest.raises(VukaError, match="give cors= or limit="):
        vuka.api("/nope/", token_only=False)


def test_raw_limit_in_manifest():
    @vuka.raw("/hooks/", limit=Limit(5, per=60, key="ip"))
    def hooks(req: vuka.RawRequest):
        return vuka.RawResponse(200, body=b"ok")

    assert _raw.manifest()[0]["limit"] == {"rate": 5, "per": "60s", "key": "ip"}


def test_page_limit_in_manifest():
    @vuka.live("/reports", limit=Limit(10, per=60, events=True))
    class Reports(vuka.Live):
        n: int = 0

    assert Reports.__vuka__.limit == {"rate": 10, "per": "60s", "events": True}

    # events= is a page's; an endpoint or prefix rejects it
    with pytest.raises(VukaError, match="events= is a page's limit"):

        @vuka.get("/x", limit=Limit(5, events=True))
        def x():
            return "ok"
