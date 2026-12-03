"""Endpoints: @vuka.get/post/… collected at load, the manifest's
"endpoints", and the request call answered by the worker."""

import base64
import dataclasses
import json
import signal
import subprocess
import sys
import time

import pytest

import vuka
from conftest import fixture_compiler, stub_compiler
from test_run import _fake_app, _lines, _wait_line
from vuka import _endpoints
from vuka._app import load_app
from vuka._errors import HandlerError, VukaError
from vuka._worker import Worker


@pytest.fixture(autouse=True)
def clean_registry():
    saved = dict(_endpoints._registry)
    _endpoints._registry.clear()
    yield
    _endpoints._registry.clear()
    _endpoints._registry.update(saved)


@dataclasses.dataclass
class NewItem:
    name: str
    qty: int = 1


def register():
    @vuka.get("/api/items/{id}")
    def item(id: int, full: bool = False, tag: list[str] | None = None):
        return {"id": id, "full": full, "tag": tag}

    @vuka.post("/api/items")
    def create(body: NewItem, req: vuka.Request):
        return vuka.Response(
            201,
            {"name": body.name, "qty": body.qty, "ct": req.headers.get("content-type")},
            {"Location": "/api/items/9"},
        )

    @vuka.get("/api/export.csv")
    def export():
        return vuka.Response(body="id,name\n1,a\n", headers={"Content-Type": "text/csv"})

    @vuka.delete("/api/items/{id}")
    def remove(id: int):
        return None

    @vuka.put("/api/blob/{name}")
    def blob(name, body: bytes):
        return body[::-1]

    @vuka.patch("/api/echo")
    def echo(body=None):
        return {"body": body}

    @vuka.get("/api/boom")
    def boom():
        raise RuntimeError("boom")

    @vuka.get("/api/missing")
    def missing():
        return vuka.Response(404, {"code": "not_found"})


def req(method, endpoint, url=None, params=None, query=None, headers=None, body=None):
    p = {"endpoint": endpoint, "method": method, "url": url or endpoint, "params": params or {}, "query": query or {}}
    p["headers"] = headers or {}
    if body is not None:
        p["body"] = body
    return p


def call(params):
    return Worker({}).handle("request", params)


def test_manifest_from_the_decorators():
    register()
    assert _endpoints.manifest() == [
        {"method": "GET", "path": "/api/items/{id}", "params": {"id": "int"}},
        {"method": "POST", "path": "/api/items"},
        {"method": "GET", "path": "/api/export.csv"},
        {"method": "DELETE", "path": "/api/items/{id}", "params": {"id": "int"}},
        {"method": "PUT", "path": "/api/blob/{name}"},
        {"method": "PATCH", "path": "/api/echo"},
        {"method": "GET", "path": "/api/boom"},
        {"method": "GET", "path": "/api/missing"},
    ]


def test_app_manifest_carries_endpoints():
    from conftest import EXAMPLE

    plain = load_app(EXAMPLE / "pages", fixture_compiler, "counter").manifest
    assert "endpoints" not in plain  # an app without endpoints: the manifest as before
    register()
    m = load_app(EXAMPLE / "pages", fixture_compiler, "counter").manifest
    assert m["endpoints"][0] == {"method": "GET", "path": "/api/items/{id}", "params": {"id": "int"}}


def test_get_path_and_query():
    register()
    r = call(req("GET", "/api/items/{id}", params={"id": 7}, query={"full": ["true"], "tag": ["a", "b"]}))
    assert r == {"status": 200, "body": {"kind": "json", "data": {"id": 7, "full": True, "tag": ["a", "b"]}}}
    r = call(req("GET", "/api/items/{id}", params={"id": 7}))
    assert r["body"]["data"] == {"id": 7, "full": False, "tag": None}


def test_bad_query_is_invalid():
    register()
    with pytest.raises(HandlerError) as e:
        call(req("GET", "/api/items/{id}", params={"id": 7}, query={"full": ["maybe"]}))
    assert e.value.code == "invalid" and e.value.message == "full: 'maybe' isn't a bool"


def test_post_json_body_into_a_dataclass():
    register()
    r = call(
        req(
            "POST",
            "/api/items",
            headers={"content-type": "application/json"},
            body={"kind": "json", "data": {"name": "pen", "qty": "3"}},
        )
    )
    assert r == {
        "status": 201,
        "headers": {"Location": "/api/items/9"},
        "body": {"kind": "json", "data": {"name": "pen", "qty": 3, "ct": "application/json"}},
    }
    with pytest.raises(HandlerError) as e:
        call(req("POST", "/api/items", body={"kind": "json", "data": {"qty": 1}}))
    assert e.value.code == "invalid" and "'name' is missing" in e.value.message
    with pytest.raises(HandlerError) as e:
        call(req("POST", "/api/items"))
    assert e.value.code == "invalid" and e.value.message == "body: the request has no body"
    with pytest.raises(HandlerError) as e:
        call(req("POST", "/api/items", body={"kind": "base64", "data": "AAE="}))
    assert e.value.code == "invalid" and "isn't text or JSON" in e.value.message


def test_bodies_and_responses_by_kind():
    register()
    r = call(
        req(
            "PUT",
            "/api/blob/{name}",
            params={"name": "x"},
            body={"kind": "base64", "data": base64.b64encode(b"\x00\x01\x02").decode()},
        )
    )
    assert r == {"status": 200, "body": {"kind": "base64", "data": base64.b64encode(b"\x02\x01\x00").decode()}}
    r = call(req("PUT", "/api/blob/{name}", params={"name": "x"}, body={"kind": "text", "data": "abc"}))
    assert base64.b64decode(r["body"]["data"]) == b"cba"
    assert call(req("PATCH", "/api/echo", body={"kind": "text", "data": "a=1"}))["body"]["data"] == {"body": "a=1"}
    assert call(req("PATCH", "/api/echo"))["body"]["data"] == {"body": None}
    r = call(req("GET", "/api/export.csv"))
    assert r == {
        "status": 200,
        "headers": {"Content-Type": "text/csv"},
        "body": {"kind": "text", "data": "id,name\n1,a\n"},
    }
    assert call(req("DELETE", "/api/items/{id}", params={"id": 3})) == {"status": 204}
    assert call(req("GET", "/api/missing")) == {"status": 404, "body": {"kind": "json", "data": {"code": "not_found"}}}


def test_errors():
    register()
    with pytest.raises(RuntimeError):
        call(req("GET", "/api/boom"))  # the connection answers it as internal
    with pytest.raises(HandlerError) as e:
        call(req("GET", "/api/nowhere"))
    assert e.value.code == "not_found"
    with pytest.raises(HandlerError) as e:
        call(req("GET", "/api/items/{id}", params={"id": 1}, body={"kind": "xml", "data": ""}))
    assert e.value.code == "bad_params"


def test_response_over_the_cap():
    @vuka.get("/big")
    def big():
        return "x" * (_endpoints.MAX_BODY + 1)

    with pytest.raises(vuka.UserError, match="over the 1048576-byte cap"):
        call(req("GET", "/big"))


def test_response_checks_status_and_headers():
    with pytest.raises(TypeError, match="status 99"):
        vuka.Response(99)
    with pytest.raises(TypeError, match="header 'Set-Cookie' isn't one an endpoint can set"):
        vuka.Response(200, None, {"Set-Cookie": "a=b"})


def test_decoration_errors():
    with pytest.raises(VukaError, match="a path starts with /"):
        vuka.get("api")
    with pytest.raises(VukaError, match=r"parameter \{a\} twice"):
        vuka.get("/{a}/{a}")
    with pytest.raises(VukaError, match="takes no parameter id, the path's {id}"):

        @vuka.get("/x/{id}")
        def f():
            pass

    with pytest.raises(VukaError, match="path parameter id: list isn't str, int, float or bool"):

        @vuka.get("/y/{id}")
        def g(id: list):
            pass

    with pytest.raises(VukaError, match="is an async generator"):

        @vuka.get("/z")
        async def h():
            yield b""

    with pytest.raises(VukaError, match=r"every parameter is a named one"):

        @vuka.get("/w")
        def k(**kw):
            pass

    with pytest.raises(VukaError, match="method 'OPTIONS'"):
        vuka.route("OPTIONS", "/x")


def test_duplicates_and_reloads():
    @vuka.get("/a/{id}")
    def one(id: int):
        return 1

    with pytest.raises(VukaError, match=r"GET /a/\{key\} is taken by .*one"):

        @vuka.get("/a/{key}")
        def two(key: int):
            return 2

    # the same function registered again (its module loaded again) replaces it
    def one(id: int):  # noqa: F811
        return 3

    vuka.get("/a/{id}")(one)
    assert call(req("GET", "/a/{id}", params={"id": 1}))["body"]["data"] == 3
    _endpoints.forget(one.__module__)
    assert _endpoints.manifest() == []


def test_get_endpoint_on_a_page_route(tmp_path, write_page):
    write_page("index", "import vuka\n\n@vuka.live()\nclass Index(vuka.Live):\n    n: int = 0\n")

    @vuka.get("/")
    def root():
        return 1

    with pytest.raises(VukaError, match="GET / takes the requests of the page route /"):
        load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}))


def test_endpoints_declared_in_a_page(tmp_path, write_page):
    write_page(
        "index",
        "import vuka\n\n@vuka.get('/api/n')\ndef n():\n    return 5\n\n"
        "@vuka.live()\nclass Index(vuka.Live):\n    n: int = 0\n",
    )
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}))
    assert app.manifest["endpoints"] == [{"method": "GET", "path": "/api/n"}]
    # the dev loop's rebuild of the page: loaded again, its endpoints re-registered, not duplicated
    write_page("index", "import vuka\n\n@vuka.live()\nclass Index(vuka.Live):\n    n: int = 0\n")
    app2 = load_app(
        tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}), previous=app, changed=[app.pages[0].path]
    )
    assert "endpoints" not in app2.manifest


def test_request_call_through_the_fake_engine(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    (tmp_path / "app.py").write_text(
        "import vuka\n\n"
        "@vuka.get('/api/items/{id}')\n"
        "def item(id: int, q: str = ''):\n"
        "    return {'id': id, 'q': q}\n\n"
        "@vuka.post('/api/items')\n"
        "def create(body: dict):\n"
        "    return vuka.Response(201, body)\n\n"
        "@vuka.get('/api/boom')\n"
        "def boom():\n"
        "    raise RuntimeError('secret')\n\n"
        "vuka.run()\n"
    )
    calls = [
        req("GET", "/api/items/{id}", url="/api/items/7?q=x", params={"id": 7}, query={"q": ["x"]}),
        req("POST", "/api/items", body={"kind": "json", "data": {"a": 1}}),
        req("GET", "/api/items/{id}", params={"id": 7}, query={"q": []}),
        req("POST", "/api/items", body={"kind": "text", "data": "nope"}),
        req("GET", "/api/boom"),
    ]
    (tmp_path / "requests.json").write_text(json.dumps(calls))
    env.update(FAKE_ENGINE_REQUESTS=str(tmp_path / "requests.json"), FAKE_ENGINE_REPLIES=str(tmp_path / "replies.json"))
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "app.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    q = _lines(proc)
    try:
        _wait_line(q, "vuka: serving")
        for _ in range(200):
            if (tmp_path / "replies.json").exists() and (tmp_path / "replies.json").stat().st_size:
                break
            time.sleep(0.05)
        out = json.loads((tmp_path / "replies.json").read_text())
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
    assert out["endpoints"] == [
        {"method": "GET", "path": "/api/items/{id}", "params": {"id": "int"}},
        {"method": "POST", "path": "/api/items"},
        {"method": "GET", "path": "/api/boom"},
    ]
    r = out["replies"]
    assert r[0] == {"r": {"status": 200, "body": {"kind": "json", "data": {"id": 7, "q": "x"}}}}
    assert r[1] == {"r": {"status": 201, "body": {"kind": "json", "data": {"a": 1}}}}
    assert r[2] == {"r": {"status": 200, "body": {"kind": "json", "data": {"id": 7, "q": ""}}}}
    assert r[3]["err"]["code"] == "invalid", r[3]
    assert r[4] == {"err": {"code": "internal", "message": "internal error"}}  # not development: no details
