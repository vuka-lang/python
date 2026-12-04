"""Raw prefixes (vuka-lang/web#192): @vuka.raw, the manifest's "raw", the
request_raw call, read_body, raw responses and streamed echoes, over a
socketpair with the test playing the engine."""

import asyncio
import base64
import hashlib

import pytest
from conftest import stub_compiler
from test_stream import Host, data_of

import vuka
from vuka import _raw
from vuka._app import load_app
from vuka._errors import VukaError


@pytest.fixture(autouse=True)
def clean_registry():
    saved = dict(_raw._registry)
    _raw._registry.clear()
    yield
    _raw._registry.clear()
    _raw._registry.update(saved)


@pytest.fixture
def host():
    h = Host()
    yield h
    h.close()


def test_manifest(tmp_path, write_page):
    write_page(
        "index",
        "import vuka\n\n@vuka.raw('/hooks/')\ndef hooks(req):\n    return None\n\n"
        "@vuka.live()\nclass Index(vuka.Live):\n    n: int = 0\n",
    )
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}))
    assert app.manifest["raw"] == [{"prefix": "/hooks/"}]
    # loaded again without it: the prefix goes
    write_page("index", "import vuka\n\n@vuka.live()\nclass Index(vuka.Live):\n    n: int = 0\n")
    app2 = load_app(
        tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}), previous=app, changed=[app.pages[0].path]
    )
    assert "raw" not in app2.manifest
    assert "stream" in vuka._worker.CAPS and "raw" in vuka._worker.CAPS


def test_decoration_errors():
    for bad in ("hooks", "//x", "/a?b", "/_vuka/x", "/_vuka", "/{id}"):
        with pytest.raises(VukaError, match="vuka.raw"):
            vuka.raw(bad)
    with pytest.raises(VukaError, match="takes the request"):

        @vuka.raw("/a/")
        def two(req, other):
            pass

    with pytest.raises(VukaError, match="is a generator"):

        @vuka.raw("/b/")
        def gen(req):
            yield b""

    @vuka.raw("/c/")
    def first(req):
        pass

    with pytest.raises(VukaError, match="the prefix is taken by .*first"):

        @vuka.raw("/c")
        def second(req):
            pass

    @vuka.raw("/d/")
    def nothing():
        return "ok"

    @vuka.raw("/e/")
    def keyword(*, req=None):
        return "ok"


def test_raw_request_and_response(host):
    seen = {}

    @vuka.raw("/hooks/")
    def hooks(req: vuka.RawRequest):
        seen.update(
            method=req.method,
            url=req.url,
            path=req.path,
            prefix=req.prefix,
            query=req.query,
            headers=req.headers,
            remote=req.remote,
            length=req.length,
            visitor=req.visitor.id,
        )
        return vuka.RawResponse(
            202,
            "queued",
            {"Content-Type": "text/plain", "Set-Cookie": ["a=1; Path=/", "b=2; Path=/"], "X-Request-Id": "9"},
        )

    rid, _ = host.raw(
        "PROPFIND",
        "/hooks/git?x=1",
        "/hooks/",
        query={"x": ["1"]},
        headers={"authorization": "Bearer t", "x-signature": "s"},
        visitor={"id": "v1", "values": {}},
    )
    assert host.recv() == {
        "id": rid,
        "r": {
            "status": 202,
            "headers": {
                "Content-Type": "text/plain",
                "Set-Cookie": ["a=1; Path=/", "b=2; Path=/"],
                "X-Request-Id": "9",
            },
            "body": {"kind": "text", "data": "queued"},
        },
    }
    assert seen == {
        "method": "PROPFIND",
        "url": "/hooks/git?x=1",
        "path": "/hooks/git",
        "prefix": "/hooks/",
        "query": {"x": ["1"]},
        "headers": {"authorization": "Bearer t", "x-signature": "s"},
        "remote": "203.0.113.9",
        "length": None,
        "visitor": "v1",
    }


def test_return_values(host):
    @vuka.raw("/v/")
    def values(req):
        return {
            "/v/none": None,
            "/v/bytes": b"\x00\x01",
            "/v/json": {"ok": True},
            "/v/response": vuka.Response(404, {"code": "not_found"}),
        }[req.path]

    def ask(path):
        _rid, _ = host.raw("GET", path, "/v/")
        return host.recv()["r"]

    assert ask("/v/none") == {"status": 204}
    assert ask("/v/bytes") == {
        "status": 200,
        "body": {"kind": "base64", "data": base64.b64encode(b"\x00\x01").decode()},
    }
    assert ask("/v/json") == {"status": 200, "body": {"kind": "json", "data": {"ok": True}}}
    assert ask("/v/response") == {"status": 404, "body": {"kind": "json", "data": {"code": "not_found"}}}
    _rid, _ = host.raw("GET", "/nowhere", "/nowhere/")
    assert host.recv()["err"]["code"] == "not_found"


def test_raw_response_checks():
    with pytest.raises(TypeError, match="status"):
        vuka.RawResponse(99)
    with pytest.raises(TypeError, match="the connection's"):
        vuka.RawResponse(200, "x", {"Transfer-Encoding": "chunked"})
    with pytest.raises(TypeError, match="Content-Length is the engine's"):
        vuka.RawResponse(200, "x", {"Content-Length": "1"})
    vuka.RawResponse(200, vuka.stream([b"x"]), {"Content-Length": "1"})
    with pytest.raises(TypeError, match="control character"):
        vuka.RawResponse(200, "x", {"X-A": "a\r\nb"})
    with pytest.raises(TypeError, match="header name"):
        vuka.RawResponse(200, "x", {"X A": "a"})
    with pytest.raises(TypeError, match="list of strings"):
        vuka.RawResponse(200, "x", {"X-A": 3})


def test_body_read_in_chunks(host):
    got = {}

    @vuka.raw("/upload/")
    def upload(req: vuka.RawRequest):
        sizes = [len(c) for c in req.chunks(size=4096)]
        got["sizes"] = sizes
        return {"n": sum(sizes)}

    @vuka.raw("/whole/")
    def whole(req: vuka.RawRequest):
        return {"sha": hashlib.sha256(req.body()).hexdigest(), "again": len(req.body()), "json": req.json()}

    body = b'{"items": [' + b",".join(b"%d" % i for i in range(3000)) + b"]}"
    _rid, _ = host.raw("POST", "/upload/x", "/upload/", body=body)
    assert host.recv()["r"]["body"]["data"] == {"n": len(body)}
    assert got["sizes"] == [4096] * (len(body) // 4096) + [len(body) % 4096]
    _rid, _ = host.raw("POST", "/whole/x", "/whole/", body=body)
    assert host.recv()["r"]["body"]["data"] == {
        "sha": hashlib.sha256(body).hexdigest(),
        "again": len(body),
        "json": {"items": list(range(3000))},
    }


def test_text_charset(host):
    @vuka.raw("/t/")
    def text(req):
        return req.text()

    _rid, _ = host.raw(
        "POST", "/t/", "/t/", body="é".encode("latin-1"), headers={"content-type": "text/plain; charset=latin-1"}
    )
    assert host.recv()["r"]["body"]["data"] == "é"


def test_no_body_reads_nothing(host):
    @vuka.raw("/n/")
    def none(req):
        return {"body": req.body().decode(), "chunks": list(req.chunks())}

    rid, _ = host.raw("GET", "/n/", "/n/")
    assert host.recv() == {
        "id": rid,
        "r": {"status": 200, "body": {"kind": "json", "data": {"body": "", "chunks": []}}},
    }


def test_too_large(host):
    @vuka.raw("/big/")
    def big(req):
        return len(req.body())

    @vuka.raw("/caught/")
    def caught(req):
        try:
            req.body()
        except vuka.BodyError as e:
            return vuka.RawResponse(413, e.code)

    _rid, req = host.raw("POST", "/big/", "/big/", body=b"x" * 10)
    host.too_large.add(req)
    assert host.recv()["err"]["code"] == "too_large"
    _rid, req = host.raw("POST", "/caught/", "/caught/", body=b"x" * 10)
    host.too_large.add(req)
    assert host.recv()["r"] == {"status": 413, "body": {"kind": "text", "data": "too_large"}}


def test_streamed_echo(host):
    @vuka.raw("/echo/")
    def echo(req: vuka.RawRequest):
        ct = req.headers.get("content-type") or "application/octet-stream"
        return vuka.RawResponse(200, vuka.stream(req.chunks(), content_type=ct), {"X-Method": req.method})

    body = bytes(range(256)) * 9000  # 2.3 MB: three reads, three chunks
    rid, _ = host.raw("PUT", "/echo/x", "/echo/", body=body, headers={"content-type": "application/x-thing"})
    reply, chunks = host.drain(rid)
    assert reply["r"] == {
        "status": 200,
        "headers": {"Content-Type": "application/x-thing", "X-Method": "PUT"},
        "stream": True,
    }
    assert data_of(chunks) == body and chunks[-1]["end"]


def test_async_handler_and_achunks(host):
    @vuka.raw("/a/")
    async def handler(req: vuka.RawRequest):
        if req.path == "/a/sum":
            total = 0
            async for c in req.achunks(size=1000):
                total += len(c)
            return {"total": total, "whole": len(await req.abody())}

        async def echo():
            async for c in req.achunks():
                await asyncio.sleep(0)
                yield c

        return vuka.stream(echo())

    body = b"abc" * 5000
    rid, _ = host.raw("POST", "/a/sum", "/a/", body=body)
    assert host.recv()["r"]["body"]["data"] == {"total": len(body), "whole": 0}
    rid, _ = host.raw("POST", "/a/echo", "/a/", body=body)
    reply, chunks = host.drain(rid)
    assert reply["r"]["stream"] and data_of(chunks) == body


def test_raw_writes_no_session(host):
    @vuka.raw("/s/")
    def s(req):
        req.visitor["x"] = 1

    _rid, _ = host.raw("GET", "/s/", "/s/", visitor={"id": "v", "values": {}})
    got = host.recv()
    assert got["err"]["code"] == "internal" and "session" in got["err"]["message"]


def test_raw_without_the_stream_cap():
    h = Host(stream=False)
    try:

        @vuka.raw("/x/")
        def x(req):
            return vuka.stream([b"x"])

        _rid, _ = h.raw("GET", "/x/", "/x/")
        got = h.recv()
        assert got["err"]["code"] == "internal" and "stream cap" in got["err"]["message"]
    finally:
        h.close()


def test_conformance_generator_writes_streams_and_raw(tmp_path, monkeypatch, host):
    """tests/conformance/generate.py's raw[], stream, echo, {"method"} and {"header"}, run over the socketpair."""
    import importlib
    import sys
    from pathlib import Path

    from vuka import _endpoints

    sys.path.insert(0, str(Path(__file__).parent / "conformance"))
    try:
        from generate import generate
    finally:
        sys.path.pop(0)
    app = {
        "name": "streams",
        "pages": [],
        "endpoints": [
            {
                "method": "GET",
                "path": "/api/export",
                "do": [
                    {
                        "stream": {
                            "type": {"lit": "text/csv"},
                            "headers": {"Content-Disposition": {"lit": "attachment"}},
                            "chunks": [{"lit": "a,b\n"}, {"concat": [{"query": "n"}, {"lit": ",2\n"}]}],
                        }
                    }
                ],
            },
            {
                "method": "GET",
                "path": "/api/events",
                "do": [{"stream": {"type": {"lit": "x"}, "sse": True, "chunks": [{"lit": "one"}, {"lit": "two"}]}}],
            },
        ],
        "raw": [
            {
                "prefix": "/hooks/",
                "do": [
                    {
                        "if": {"eq": [{"method": True}, {"lit": "GET"}]},
                        "then": [
                            {
                                "respond": {
                                    "status": 201,
                                    "text": {"concat": [{"method": True}, {"lit": " "}, {"header": "X-Name"}]},
                                    "headers": {"X-Seen": {"header": "x-missing"}},
                                }
                            }
                        ],
                    },
                    {"echo": {"status": 200, "headers": {"X-Method": {"method": True}}}},
                ],
            }
        ],
    }
    out = generate(app, tmp_path / "app").parent
    monkeypatch.syspath_prepend(str(out))
    saved = dict(_endpoints._registry)
    try:
        importlib.import_module("conf_app")
        rid, _ = host.request("GET", "/api/export", "/api/export?n=7", query={"n": ["7"]})
        reply, chunks = host.drain(rid)
        assert reply["r"]["headers"] == {"Content-Type": "text/csv", "Content-Disposition": "attachment"}
        assert data_of(chunks) == b"a,b\n7,2\n"
        rid, _ = host.request("GET", "/api/events")
        reply, chunks = host.drain(rid)
        assert reply["r"]["headers"] == {"Content-Type": "text/event-stream"}
        assert data_of(chunks) == b"data: one\n\ndata: two\n\n"
        rid, _ = host.raw("GET", "/hooks/x", "/hooks/", headers={"x-name": "ann"})
        assert host.recv()["r"] == {
            "status": 201,
            "headers": {"X-Seen": ""},
            "body": {"kind": "text", "data": "GET ann"},
        }
        rid, _ = host.raw("POST", "/hooks/x", "/hooks/", body=b"ping" * 1000)
        reply, chunks = host.drain(rid)
        assert reply["r"]["headers"] == {"Content-Type": "application/octet-stream", "X-Method": "POST"}
        assert data_of(chunks) == b"ping" * 1000
    finally:
        for m in ("conf_app", "conf_rt"):
            sys.modules.pop(m, None)
        _endpoints._registry.clear()
        _endpoints._registry.update(saved)
