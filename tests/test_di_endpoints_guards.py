"""Dependency injection in endpoints and guards (vuka-lang/python#94, #81):
provider-typed parameters resolve through the page handlers' container, the
request/URL-bound ones keep their rules, ambiguities fail at startup."""

import concurrent.futures
import dataclasses

import pytest
from conftest import stub_compiler

import vuka
from vuka import VukaError, _di, _endpoints, _guard
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._worker import Worker


@pytest.fixture(autouse=True)
def clean_registries():
    saved_e = dict(_endpoints._registry)
    saved_g = dict(_guard.registry)
    _endpoints._registry.clear()
    _guard.registry.clear()
    yield
    _endpoints._registry.clear()
    _endpoints._registry.update(saved_e)
    _guard.registry.clear()
    _guard.registry.update(saved_g)


class Database:
    def __init__(self):
        self.rows = {7: "ann"}


class Billing:
    def __init__(self, db):
        self.db = db

    def owner_of(self, id):
        return self.db.rows.get(id)


def services():
    @vuka.provide
    def database() -> Database:
        return Database()

    @vuka.provide
    def billing(db: Database) -> Billing:
        return Billing(db)


def req(method, endpoint, url=None, params=None, query=None, headers=None, body=None):
    p = {"endpoint": endpoint, "method": method, "url": url or endpoint, "params": params or {}, "query": query or {}}
    p["headers"] = headers or {}
    if body is not None:
        p["body"] = body
    return p


def call(params, w=None):
    r = (w or Worker({})).handle("request", params)
    return r.result(timeout=10) if isinstance(r, concurrent.futures.Future) else r


def guard_call(w, name, **kw):
    r = w.handle("guard", {"guard": name, "component": "C", "route": "/c/{id}", **kw})
    return r.result(timeout=10) if isinstance(r, concurrent.futures.Future) else r


# -- endpoints ----------------------------------------------------------------


def test_endpoint_injects_a_service_beside_request_arguments():
    services()

    @vuka.get("/api/owner/{id}")
    def owner(id: int, billing: Billing, full: bool = False):
        return {"id": id, "owner": billing.owner_of(id), "full": full}

    spec = _endpoints._registry[("GET", "/api/owner/{}")]
    assert [(a.name, a.source) for a in spec.args] == [("id", "path"), ("billing", "service"), ("full", "query")]
    r = call(req("GET", "/api/owner/{id}", params={"id": 7}, query={"full": ["true"]}))
    assert r == {"status": 200, "body": {"kind": "json", "data": {"id": 7, "owner": "ann", "full": True}}}


def test_endpoint_injects_the_context():
    @vuka.get("/api/ctx/{id}")
    def ep(id: int, ctx: vuka.Context):
        return {"call": ctx.call, "url": ctx.url, "id_param": ctx.params.get("id"), "anonymous": ctx.user is None}

    r = call(req("GET", "/api/ctx/{id}", url="/api/ctx/7?x=1", params={"id": 7}))
    assert r["body"]["data"] == {"call": "request", "url": "/api/ctx/7?x=1", "id_param": 7, "anonymous": True}


def test_async_endpoint_injects():
    services()

    @vuka.get("/api/aowner/{id}")
    async def owner(id: int, billing: Billing):
        return {"owner": billing.owner_of(id)}

    r = call(req("GET", "/api/aowner/{id}", params={"id": 7}))
    assert r["body"]["data"] == {"owner": "ann"}


def test_call_scoped_provider_is_torn_down_when_the_endpoint_returns():
    done = []

    class Session:
        pass

    @vuka.provide(scope="call")
    def session() -> Session:
        s = Session()
        yield s
        done.append("closed")

    @vuka.get("/api/tx")
    def tx(s: Session):
        assert done == []
        return {"ok": True}

    assert call(req("GET", "/api/tx"))["status"] == 200
    assert done == ["closed"]


def test_call_scoped_teardown_sees_the_endpoint_failure():
    got = []

    class Session:
        pass

    @vuka.provide(scope="call")
    def session() -> Session:
        try:
            yield Session()
        except RuntimeError as e:
            got.append(str(e))
            raise

    @vuka.get("/api/fail")
    def fail(s: Session):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        call(req("GET", "/api/fail"))
    assert got == ["boom"]


def test_override_reaches_endpoints():
    services()

    class FakeBilling(Billing):
        def __init__(self):
            pass

        def owner_of(self, id):
            return "fake"

    @vuka.get("/api/owner/{id}")
    def owner(id: int, billing: Billing):
        return {"owner": billing.owner_of(id)}

    with vuka.override(Billing, FakeBilling()):
        assert call(req("GET", "/api/owner/{id}", params={"id": 7}))["body"]["data"] == {"owner": "fake"}
    assert call(req("GET", "/api/owner/{id}", params={"id": 7}))["body"]["data"] == {"owner": "ann"}


def test_service_endpoint_without_a_container_is_refused():
    services()

    @vuka.get("/api/owner/{id}")
    def owner(id: int, billing: Billing):
        return {}

    with pytest.raises(HandlerError) as e:
        _endpoints.handle(req("GET", "/api/owner/{id}", params={"id": 7}))
    assert "injected services" in e.value.message


def test_missing_provider_is_a_startup_error():
    class Unprovided:
        pass

    @vuka.get("/api/x")
    def ep(thing: Unprovided):
        return {}

    with pytest.raises(VukaError, match="parameter thing: Unprovided isn't a provided type"):
        _endpoints.plan(_di.Graph.build())


def test_provided_type_as_the_body_is_a_startup_ambiguity():
    @dataclasses.dataclass
    class Settings:
        theme: str = "light"

    @vuka.provide
    def settings() -> Settings:
        return Settings()

    @vuka.post("/api/settings")
    def ep(body: Settings):
        return {}

    with pytest.raises(VukaError, match="reads as the request's body.*is provided by"):
        _endpoints.plan(_di.Graph.build())


def test_provider_typed_parameter_named_body_is_a_startup_ambiguity():
    services()

    @vuka.post("/api/pay")
    def ep(body: Billing):
        return {}

    with pytest.raises(VukaError, match="parameter body reads as the request's body"):
        _endpoints.plan(_di.Graph.build())


def test_sync_endpoint_on_an_async_call_scoped_provider_is_a_startup_error():
    class Session:
        pass

    @vuka.provide(scope="call")
    async def session() -> Session:
        return Session()

    @vuka.get("/api/x")
    def ep(s: Session):
        return {}

    with pytest.raises(VukaError, match="plain def but its parameter s needs Session"):
        _endpoints.plan(_di.Graph.build())


def test_load_app_plans_the_endpoints(write_page, tmp_path):
    class Unprovided:
        pass

    @vuka.get("/api/x")
    def ep(thing: Unprovided):
        return {}

    write_page("index", "import vuka\n\n@vuka.live('/')\nclass Index(vuka.Live):\n    pass\n")
    with pytest.raises(VukaError, match="Unprovided isn't a provided type"):
        load_app(tmp_path / "pages", stub_compiler({"s": [""], "d": []}))


def test_untyped_and_scalar_parameters_bind_as_before():
    services()

    @vuka.get("/api/items/{id}")
    def item(id: int, q=None, tag: list[str] | None = None, body=None):
        return {"id": id, "q": q, "tag": tag, "body": body}

    spec = _endpoints._registry[("GET", "/api/items/{}")]
    assert [(a.name, a.source) for a in spec.args] == [
        ("id", "path"),
        ("q", "query"),
        ("tag", "query"),
        ("body", "body"),
    ]
    r = call(req("GET", "/api/items/{id}", params={"id": 3}, query={"q": ["x"], "tag": ["a", "b"]}))
    assert r["body"]["data"] == {"id": 3, "q": "x", "tag": ["a", "b"], "body": None}


# -- guards -------------------------------------------------------------------


def worker_with_guards():
    w = Worker({}, guards=dict(_guard.registry))
    return w


def test_guard_injects_a_service_beside_url_parameters():
    services()

    @vuka.guard
    def owner(ctx, id: int, billing: Billing):
        if billing.owner_of(id) != "ann":
            return vuka.Refuse("forbidden", "not yours")

    w = worker_with_guards()
    assert guard_call(w, "owner", url="/c/7", state={"id": 7}) == {"ok": True}
    assert guard_call(w, "owner", url="/c/8", state={"id": 8}) == {
        "error": {"code": "forbidden", "message": "not yours"}
    }
    assert _guard.registry["owner"].slots == [("id", None), ("billing", Billing)]


def test_async_guard_injects():
    services()

    @vuka.guard
    async def owner(ctx, id: int, billing: Billing):
        return billing.owner_of(id) == "ann"

    w = worker_with_guards()
    assert guard_call(w, "owner", url="/c/7", state={"id": 7}) == {"ok": True}


def test_guard_injects_the_context():
    seen = {}

    @vuka.guard
    def spy(ctx, di_ctx: vuka.Context):
        seen["call"] = di_ctx.call
        seen["url"] = di_ctx.url

    w = worker_with_guards()
    assert guard_call(w, "spy", url="/c/7", state={}) == {"ok": True}
    assert seen == {"call": "guard", "url": "/c/7"}


def test_guard_without_services_binds_as_before():
    @vuka.guard
    def owner(ctx, id: int, room="r1"):
        return id == 7 and room == "r9"

    w = worker_with_guards()
    assert guard_call(w, "owner", url="/c/7", state={"id": 7}, params={"room": "r9"}) == {"ok": True}
    # and with no container at all, the legacy direct call still works
    assert _guard.registry["owner"].call(
        {
            "guard": "owner",
            "component": "C",
            "route": "/c/{id}",
            "url": "/c/7",
            "state": {"id": 7},
            "params": {"room": "r9"},
        }
    ) == {"ok": True}


def test_override_reaches_guards():
    services()

    class FakeBilling(Billing):
        def __init__(self):
            pass

        def owner_of(self, id):
            return "ann"

    @vuka.guard
    def owner(ctx, id: int, billing: Billing):
        return billing.owner_of(id) == "ann"

    w = worker_with_guards()
    assert guard_call(w, "owner", url="/c/8", state={"id": 8}) == {"error": {"code": "forbidden", "message": ""}}
    with vuka.override(Billing, FakeBilling()):
        assert guard_call(w, "owner", url="/c/8", state={"id": 8}) == {"ok": True}


def test_guard_missing_provider_is_a_startup_error():
    class Unprovided:
        pass

    @vuka.guard
    def g(ctx, thing: Unprovided):
        return True

    with pytest.raises(VukaError, match="the guard g's parameter thing: Unprovided isn't a provided type"):
        _guard.plan(_di.Graph.build(), dict(_guard.registry))


def test_sync_guard_on_an_async_call_scoped_provider_is_a_startup_error():
    class Session:
        pass

    @vuka.provide(scope="call")
    async def session() -> Session:
        return Session()

    @vuka.guard
    def g(ctx, s: Session):
        return True

    with pytest.raises(VukaError, match="plain def but its parameter s needs Session"):
        _guard.plan(_di.Graph.build(), dict(_guard.registry))


def test_load_app_plans_the_guards(write_page, tmp_path):
    class Unprovided:
        pass

    @vuka.guard
    def g(ctx, thing: Unprovided):
        return True

    write_page("index", "import vuka\n\n@vuka.live('/', guards=['g'])\nclass Index(vuka.Live):\n    pass\n")
    with pytest.raises(VukaError, match="Unprovided isn't a provided type"):
        load_app(tmp_path / "pages", stub_compiler({"s": [""], "d": []}))


def test_guard_call_scoped_provider_is_torn_down():
    done = []

    class Session:
        pass

    @vuka.provide(scope="call")
    def session() -> Session:
        yield Session()
        done.append("closed")

    @vuka.guard
    def g(ctx, s: Session):
        return True

    w = worker_with_guards()
    assert guard_call(w, "g", url="/c/1", state={}) == {"ok": True}
    assert done == ["closed"]
