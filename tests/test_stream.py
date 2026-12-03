"""Streamed responses (vuka-lang/web#192): vuka.stream and vuka.sse from
endpoints, the begin reply, body_chunk framing, the window of 4, cancels
and errors, over a socketpair with the test playing the engine."""

import asyncio
import base64
import socket
import threading
import time

import pytest
from test_protocol import FakeEngine

import vuka
from vuka import _endpoints, _flash, _stream
from vuka._protocol import AfterReply, Connection
from vuka._worker import Worker


@pytest.fixture(autouse=True)
def clean_registry():
    saved = dict(_endpoints._registry)
    _endpoints._registry.clear()
    yield
    _endpoints._registry.clear()
    _endpoints._registry.update(saved)


class Host:
    """The SDK's end over a socketpair, a Worker answering; the test is the engine."""

    def __init__(self, workers=2, stream=True):
        host_sock, self.engine_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.worker = Worker({})
        self.worker.stream = stream
        self.conn = Connection(
            host_sock,
            self.worker.handle,
            immediate=self.worker.immediate(),
            error_message=lambda e: f"{type(e).__name__}: {e}",
            workers=workers,
        ).start()
        self.worker.conn = self.conn
        self.engine = FakeEngine(self.engine_sock)
        self.reqs = 0
        self.body = {}  # req -> the request body read_body serves
        self.too_large = set()

    def close(self):
        self.conn.close()
        self.engine_sock.close()

    def request(self, method, endpoint, url=None, **extra):
        self.reqs += 1
        req = f"r{self.reqs}"
        params = {"endpoint": endpoint, "method": method, "url": url or endpoint, "req": req, **extra}
        return self.engine.request("request", params), req

    def raw(self, method, url, prefix, body=None, headers=None, **extra):
        self.reqs += 1
        req = f"r{self.reqs}"
        path = url.split("?", 1)[0]
        params = {"req": req, "prefix": prefix, "method": method, "url": url, "path": path, "query": {}}
        params.update(headers=headers or {}, remote="203.0.113.9", **extra)
        if body is not None:
            params["body"] = {"length": len(body)}
            self.body[req] = bytearray(body)
        return self.engine.request("request_raw", params), req

    def recv(self, timeout=5):
        """The next frame; read_body requests are answered on the way."""
        while True:
            f = self.engine.recv(timeout)
            assert f is not None, "the host closed the connection"
            if f.get("method") == "read_body":
                self._read_body(f)
                continue
            return f

    def _read_body(self, f):
        p = f["params"]
        req = p["req"]
        if req in self.too_large:
            self.engine.send({"id": f["id"], "err": {"code": "too_large", "message": "over the app's max_body"}})
            return
        buf = self.body.get(req)
        if buf is None:
            self.engine.send({"id": f["id"], "err": {"code": "gone", "message": "no such request"}})
            return
        n = min(p.get("max") or (1 << 20), 1 << 20)
        data, rest = bytes(buf[:n]), buf[n:]
        self.body[req] = rest
        self.engine.send({"id": f["id"], "r": {"data": base64.b64encode(data).decode(), "eof": not rest}})

    def answer(self, frame, err=None):
        if err is not None:
            self.engine.send({"id": frame["id"], "err": {"code": err, "message": err}})
        else:
            self.engine.send({"id": frame["id"], "r": {}})

    def drain(self, rid, credit=True, timeout=5):
        """The call's reply and its stream's chunks to the end, each answered."""
        reply, chunks = None, []
        while True:
            f = self.recv(timeout)
            if f.get("id") == rid and "method" not in f:
                reply = f
                if "err" in f or not f["r"].get("stream"):
                    return reply, chunks
                continue
            assert f["method"] == "body_chunk", f
            assert reply is not None, "a chunk before the begin"
            chunks.append(f["params"])
            if credit:
                self.answer(f)
            if f["params"].get("end"):
                return reply, chunks


@pytest.fixture
def host():
    h = Host()
    yield h
    h.close()


def data_of(chunks):
    return b"".join(base64.b64decode(c.get("data", "")) for c in chunks)


def wait_for(cond, timeout=5):
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.01)


def test_begin_chunks_and_end(host):
    @vuka.get("/files/{name}")
    def download(name: str):
        def gen():
            yield b"id,name\n"
            yield ""  # nothing to send: skipped
            yield f"1,{name}\n"

        return vuka.stream(gen(), content_type="text/csv", headers={"Content-Disposition": "attachment"})

    rid, req = host.request("GET", "/files/{name}", "/files/a.csv", params={"name": "a.csv"})
    reply, chunks = host.drain(rid)
    assert reply == {
        "id": rid,
        "r": {
            "status": 200,
            "headers": {"Content-Type": "text/csv", "Content-Disposition": "attachment"},
            "stream": True,
        },
    }
    assert [c["seq"] for c in chunks] == [0, 1, 2]
    assert all(c["req"] == req for c in chunks)
    assert chunks[-1] == {"req": req, "seq": 2, "end": True}
    assert data_of(chunks) == b"id,name\n1,a.csv\n"
    wait_for(lambda: not _stream._streams(host.conn))


def test_window_and_backpressure(host):
    yields = []

    @vuka.get("/many")
    def many():
        def gen():
            for i in range(10):
                yields.append(i)
                yield f"{i};"

        return vuka.stream(gen())

    _rid, _ = host.request("GET", "/many")
    assert host.recv()["r"]["stream"] is True
    held = [host.recv() for _ in range(4)]
    assert [f["params"]["seq"] for f in held] == [0, 1, 2, 3]
    # the window is full: no fifth chunk, and the generator wasn't advanced for one
    time.sleep(0.3)
    host.engine.sock.settimeout(0.2)
    with pytest.raises((TimeoutError, socket.timeout)):
        host.engine.sock.recv(1, socket.MSG_PEEK)
    assert yields == [0, 1, 2, 3]
    host.answer(held[0])  # one credit: one more chunk
    nxt = host.recv()
    assert nxt["params"]["seq"] == 4
    time.sleep(0.2)
    assert yields == [0, 1, 2, 3, 4]
    for f in held[1:] + [nxt]:
        host.answer(f)
    rest = []
    while True:
        f = host.recv()
        rest.append(f["params"])
        host.answer(f)
        if f["params"].get("end"):
            break
    assert [c["seq"] for c in rest] == [5, 6, 7, 8, 9, 10]
    assert data_of([f["params"] for f in held] + [nxt["params"]] + rest) == b"".join(
        f"{i};".encode() for i in range(10)
    )


def test_unanswered_never_passes_the_window(host):
    @vuka.get("/fast")
    def fast():
        return vuka.stream(b"x" * 10 for _ in range(50))

    _rid, _ = host.request("GET", "/fast")
    assert host.recv()["r"]["stream"] is True
    outstanding, peak, frames = [], 0, 0
    while True:
        f = host.recv()
        outstanding.append(f)
        frames += 1
        peak = max(peak, len(outstanding))
        if f["params"].get("end"):
            break
        if len(outstanding) == 4 or frames % 3 == 0:
            host.answer(outstanding.pop(0))  # answer in bursts, late
    assert peak == 4 and frames == 51


def test_a_large_yield_is_split():
    h = Host()
    try:
        size = (5 << 20) // 2  # 2.5 MiB

        @vuka.get("/big")
        def big():
            return vuka.stream(iter([bytes(range(256)) * (size // 256)]))

        rid, _ = h.request("GET", "/big")
        _, chunks = h.drain(rid)
        lens = [len(base64.b64decode(c.get("data", ""))) for c in chunks]
        assert lens == [1 << 20, 1 << 20, size - (2 << 20), 0]
        assert chunks[-1]["end"] is True
    finally:
        h.close()


def test_cancel_closes_a_sync_generator(host):
    seen = []

    @vuka.get("/forever")
    def forever():
        def gen():
            try:
                while True:
                    yield b"tick"
            except GeneratorExit:
                seen.append("closed")
                raise

        return vuka.stream(gen())

    _rid, req = host.request("GET", "/forever")
    assert host.recv()["r"]["stream"] is True
    [host.recv() for _ in range(4)]  # the window full, the generator suspended at its yield
    cid = host.engine.request("stream_cancel", {"req": req})
    assert host.recv() == {"id": cid, "r": {}}
    wait_for(lambda: seen == ["closed"], timeout=2)
    wait_for(lambda: not _stream._streams(host.conn))


def test_cancel_while_the_generator_computes(host):
    started, release, seen = threading.Event(), threading.Event(), []

    @vuka.get("/slow")
    def slow():
        def gen():
            try:
                yield b"first"
                started.set()
                release.wait(5)  # busy with the next piece when the cancel comes
                yield b"second"
                seen.append("advanced past the cancel")
                yield b"third"
            except GeneratorExit:
                seen.append("closed")
                raise

        return vuka.stream(gen())

    _rid, req = host.request("GET", "/slow")
    assert host.recv()["r"]["stream"] is True
    host.answer(host.recv())
    started.wait(2)
    cid = host.engine.request("stream_cancel", {"req": req})
    assert host.recv() == {"id": cid, "r": {}}
    release.set()
    wait_for(lambda: seen == ["closed"], timeout=2)  # closed at the yield it reached
    time.sleep(0.1)
    assert seen == ["closed"]


def test_cancel_raises_cancelled_error_in_an_async_generator(host):
    seen = []

    @vuka.get("/events")
    async def events():
        async def feed():
            try:
                yield "hello"
                await asyncio.sleep(60)  # waiting on its source between events
                yield "never"
            except asyncio.CancelledError:
                seen.append("cancelled")
                raise

        return vuka.sse(feed())

    _rid, req = host.request("GET", "/events")
    begin = host.recv()
    assert begin["r"] == {
        "status": 200,
        "headers": {"Content-Type": "text/event-stream"},
        "stream": True,
        "heartbeat": 15,
    }
    assert type(begin["r"]["heartbeat"]) is int  # whole seconds go as an int
    first = host.recv()
    assert base64.b64decode(first["params"]["data"]) == b"data: hello\n\n"
    host.answer(first)
    time.sleep(0.05)
    t = time.monotonic()
    host.engine.request("stream_cancel", {"req": req})
    host.recv()
    wait_for(lambda: seen == ["cancelled"], timeout=2)
    assert time.monotonic() - t < 1
    wait_for(lambda: not _stream._streams(host.conn))


def test_gone_stops_the_producer(host):
    seen = []

    @vuka.get("/gone")
    def gone():
        def gen():
            try:
                for i in range(100):
                    yield str(i)
            except GeneratorExit:
                seen.append("closed")
                raise

        return vuka.stream(gen())

    _rid, _ = host.request("GET", "/gone")
    host.recv()
    first = host.recv()
    host.answer(first, err="gone")
    wait_for(lambda: seen == ["closed"], timeout=2)
    # what was in flight may still arrive; nothing past the window does
    host.engine.sock.settimeout(0.3)
    got = []
    try:
        while True:
            f = FakeEngine.recv(host.engine, 0.3)
            if f is None:
                break
            got.append(f["params"]["seq"])
    except TimeoutError:
        pass
    assert all(s <= 4 for s in got)


def test_the_connection_closing_closes_the_generator():
    h = Host()
    seen = []

    @vuka.get("/held")
    def held():
        def gen():
            try:
                while True:
                    yield b"."
            except GeneratorExit:
                seen.append("closed")
                raise

        return vuka.stream(gen())

    _rid, _ = h.request("GET", "/held")
    h.recv()
    [h.recv() for _ in range(4)]
    h.engine_sock.shutdown(socket.SHUT_RDWR)  # the engine went away
    wait_for(lambda: seen == ["closed"], timeout=2)
    h.conn.close()


def test_a_source_raising_ends_with_an_error(host, capsys):
    @vuka.get("/fails")
    def fails():
        def gen():
            yield b"partial"
            raise RuntimeError("disk gone")

        return vuka.stream(gen())

    rid, req = host.request("GET", "/fails")
    _, chunks = host.drain(rid)
    assert chunks[0]["seq"] == 0
    assert chunks[-1] == {
        "req": req,
        "seq": 1,
        "end": True,
        "error": {"code": "internal", "message": "RuntimeError: disk gone"},
    }
    assert "disk gone" in capsys.readouterr().err


def test_a_yield_that_isnt_bytes_ends_with_an_error(host, capsys):
    @vuka.get("/odd")
    def odd():
        return vuka.stream(iter([b"ok", 42]))

    rid, _ = host.request("GET", "/odd")
    _, chunks = host.drain(rid)
    assert chunks[-1]["end"] and "yielded int" in chunks[-1]["error"]["message"]
    assert "yield bytes or str" in capsys.readouterr().err


def test_sse_framing():
    ev = vuka.Event({"n": 1}, event="count", id="7", retry=1500)
    assert ev.encode() == b'event: count\nid: 7\nretry: 1500\ndata: {"n":1}\n\n'
    assert vuka.Event("a\nb\r\nc").encode() == b"data: a\ndata: b\ndata: c\n\n"
    assert vuka.Event(event="ping").encode() == b"event: ping\n\n"
    with pytest.raises(TypeError, match="one line"):
        vuka.Event("x", event="a\nb")
    with pytest.raises(TypeError, match="retry"):
        vuka.Event("x", retry=-1)
    with pytest.raises(TypeError, match="heartbeat"):
        vuka.sse([], heartbeat=0)


def test_sse_one_event_per_chunk(host):
    @vuka.get("/feed")
    def feed():
        return vuka.sse(iter(["hi", {"a": [1, 2]}, vuka.Event("x\ny", event="e", id="3")]), heartbeat=10)

    rid, _ = host.request("GET", "/feed")
    reply, chunks = host.drain(rid)
    assert reply["r"]["heartbeat"] == 10 and reply["r"]["headers"] == {"Content-Type": "text/event-stream"}
    assert [base64.b64decode(c.get("data", "")) for c in chunks] == [
        b"data: hi\n\n",
        b'data: {"a":[1,2]}\n\n',
        b"event: e\nid: 3\ndata: x\ndata: y\n\n",
        b"",
    ]
    rid, _ = host.request("GET", "/feed")
    assert "heartbeat" in host.drain(rid)[0]["r"]
    vuka.get("/quiet")(lambda: vuka.sse(iter(["a"]), heartbeat=None))
    rid, _ = host.request("GET", "/quiet")
    assert "heartbeat" not in host.drain(rid)[0]["r"]


def test_an_async_endpoint_streaming_an_async_generator(host):
    @vuka.get("/agen")
    async def agen(n: int = 3):
        async def gen():
            for i in range(n):
                await asyncio.sleep(0.01)
                yield f"{i}\n"

        return vuka.stream(gen(), content_type="text/plain")

    rid, _ = host.request("GET", "/agen", "/agen?n=5", query={"n": ["5"]})
    reply, chunks = host.drain(rid)
    assert reply["r"]["stream"] is True
    assert data_of(chunks) == b"0\n1\n2\n3\n4\n" and [c["seq"] for c in chunks] == list(range(6))


def test_async_window_and_errors(host):
    yields = []

    @vuka.get("/afast")
    def afast():
        async def gen():
            for i in range(8):
                yields.append(i)
                yield b"x"
            raise ValueError("late")

        return vuka.stream(gen())

    _rid, _req = host.request("GET", "/afast")
    host.recv()
    held = [host.recv() for _ in range(4)]
    time.sleep(0.3)
    assert yields == [0, 1, 2, 3]
    for f in held:
        host.answer(f)
    chunks = []
    while True:
        f = host.recv()
        chunks.append(f["params"])
        host.answer(f)
        if f["params"].get("end"):
            break
    assert chunks[-1]["error"] == {"code": "internal", "message": "ValueError: late"}
    assert chunks[-1]["seq"] == 8


def test_calls_keep_flowing_while_a_stream_waits():
    h = Host(workers=1)
    try:

        @vuka.get("/held")
        def held():
            return vuka.stream(b"." for _ in range(100))

        @vuka.get("/ping")
        def ping():
            return "pong"

        _rid, _ = h.request("GET", "/held")
        h.recv()
        [h.recv() for _ in range(4)]  # the stream's window full: its producer waits
        pid, _ = h.request("GET", "/ping")
        assert h.recv() == {"id": pid, "r": {"status": 200, "body": {"kind": "text", "data": "pong"}}}
    finally:
        h.close()


def test_an_engine_without_the_stream_cap():
    h = Host(stream=False)
    try:

        @vuka.get("/dl")
        def dl():
            return vuka.stream([b"x"])

        _rid, _ = h.request("GET", "/dl")
        got = h.recv()
        assert got["err"]["code"] == "internal" and "stream cap" in got["err"]["message"]
    finally:
        h.close()


def test_stream_headers_and_status(host):
    @vuka.get("/len")
    def with_length():
        return vuka.stream([b"abc"], headers={"Content-Length": "3"})

    @vuka.get("/bad")
    def bad_header():
        return vuka.stream([b"abc"], headers={"X-Custom": "1"})

    @vuka.get("/wrapped")
    def wrapped():
        return vuka.Response(201, vuka.stream([b"abc"], content_type="text/plain"), {"Content-Type": "text/csv"})

    rid, _ = host.request("GET", "/len")
    assert host.drain(rid)[0]["r"]["headers"] == {"Content-Type": "application/octet-stream", "Content-Length": "3"}
    rid, _ = host.request("GET", "/bad")
    got = host.recv()
    assert "X-Custom" in got["err"]["message"]
    rid, _ = host.request("GET", "/wrapped")
    reply = host.drain(rid)[0]
    assert reply["r"]["status"] == 201 and reply["r"]["headers"] == {"Content-Type": "text/csv"}
    with pytest.raises(TypeError, match="has no body"):
        vuka.stream([], status=204)
    with pytest.raises(TypeError, match="an iterable"):
        vuka.stream(b"bytes")
    with pytest.raises(TypeError, match="control character"):
        vuka.stream([], headers={"Content-Disposition": "a\nb"})


def test_flash_and_session_ride_the_begin(host):
    @vuka.post("/export")
    def export():
        vuka.flash("export started")
        return vuka.stream([b"data"])

    rid, _ = host.request("POST", "/export")
    reply, chunks = host.drain(rid)
    assert reply["r"]["flash"] == [{"level": "info", "text": "export started"}]
    assert reply["r"]["stream"] is True and data_of(chunks) == b"data"


def test_after_reply_survives_a_copy():
    r = AfterReply({"a": 1})
    r.then = print
    out = _flash._add(r, [{"level": "info", "text": "x"}])
    assert isinstance(out, AfterReply) and out.then is print and out["flash"] and "flash" not in r


def test_stream_cancel_for_an_unknown_stream(host):
    cid = host.engine.request("stream_cancel", {"req": "nope"})
    assert host.recv() == {"id": cid, "r": {}}
