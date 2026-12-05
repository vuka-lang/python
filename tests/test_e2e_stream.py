"""End to end: streamed responses and raw prefixes with the real engine (vuka-lang/web#192).

An app whose endpoints return vuka.stream / vuka.sse and whose raw prefix
echoes requests: a download read whole and checked, server-sent events
arriving as they are yielded, a client going away closing its generator
(sync and async), and raw requests of several methods with their headers
and bodies streamed both ways; then the same from several processes. Runs
with the engine and compiler binaries (VUKA_ENGINE_BIN, VUKA_BIN), skipped
without.
"""

import hashlib
import http.client
import json
import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import pytest

import vuka.testing
from vuka import _endpoints, _raw
from vuka._run import _use_tcp

pytestmark = vuka.testing.requires_engine

FILES = """
import asyncio
import threading

import vuka

GATE = threading.Event()
AWAITING = threading.Event()
CLOSED = []


def block(i):
    return bytes((i * 7 + j) % 251 for j in range(1 << 16))


@vuka.get("/api/download")
def download(n: int = 4, length: bool = False):
    def gen():
        for i in range(n):
            yield block(i) * 4  # 256 KiB a yield
    headers = {"Content-Disposition": "attachment; filename=data.bin"}
    if length:
        headers["Content-Length"] = str(n << 18)
    return vuka.stream(gen(), headers=headers)


MIB = bytes(range(256)) * 4096


@vuka.get("/api/big")
def big(mib: int = 100):
    def gen():
        for _ in range(mib):
            yield MIB
    return vuka.stream(gen(), headers={"Content-Length": str(mib << 20)})


@vuka.get("/api/events")
def events():
    def feed():
        yield "first"
        GATE.wait(10)
        yield {"n": 2}
        yield vuka.Event("third", event="done", id="3")
    return vuka.sse(feed(), heartbeat=5)


@vuka.get("/api/forever")
def forever():
    def gen():
        try:
            while True:
                yield b"x" * 65536
        except GeneratorExit:
            CLOSED.append("sync")
            raise
    return vuka.stream(gen())


@vuka.get("/api/waiting")
async def waiting():
    async def feed():
        try:
            yield "hello"
            AWAITING.set()
            await asyncio.sleep(120)
            yield "never"
        except asyncio.CancelledError:
            CLOSED.append("async")
            raise
    return vuka.sse(feed())


@vuka.get("/api/agen")
async def agen(n: int = 3):
    async def gen():
        for i in range(n):
            await asyncio.sleep(0.01)
            yield f"line {i}\\n"
    return vuka.stream(gen(), content_type="text/plain; charset=utf-8")


@vuka.raw("/echo/")
def echo(req: vuka.RawRequest):
    headers = {
        "X-Method": req.method,
        "X-Path": req.path,
        "X-Query": ",".join(req.query.get("q", [])),
        "X-Length": str(req.length),
        "X-Thing": req.headers.get("x-thing", ""),
        "X-Multi": ["a", "b"],
    }
    if req.method in ("GET", "HEAD", "DELETE"):
        return vuka.RawResponse(200, "no body", headers)
    ct = req.headers.get("content-type") or "application/octet-stream"
    return vuka.RawResponse(201, vuka.stream(req.chunks(), content_type=ct), headers)


@vuka.raw("/digest/")
async def digest(req: vuka.RawRequest):
    import hashlib

    h, n = hashlib.sha256(), 0
    async for chunk in req.achunks():
        h.update(chunk)
        n += len(chunk)
    return {"sha256": h.hexdigest(), "n": n, "method": req.method}
"""

INDEX = """<script lang="python">
import vuka
import files  # noqa: F401 — the endpoints and raw handlers


@vuka.live("/")
class Index(vuka.Live):
    n: int = 0

    def add(self):
        self.n += 1
</script>

<main>
  <p class="n">{n}</p>
  <button onClick={add}>+1</button>
</main>
"""


def expected(n):
    return b"".join(bytes((i * 7 + j) % 251 for j in range(1 << 16)) * 4 for i in range(n))


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    d = tmp_path_factory.mktemp("streams")
    (d / "pages").mkdir()
    (d / "pages" / "index.vuka.html").write_text(INDEX)
    (d / "files.py").write_text(FILES)
    sys.path.insert(0, str(d))
    try:
        with vuka.testing.start(d, name="streams") as a:
            yield a
    finally:
        sys.path.remove(str(d))
        sys.modules.pop("files", None)
        _endpoints.forget("files")
        _raw.forget(["files"])


def conn(app, timeout=20):
    u = urllib.parse.urlsplit(app.base)
    return http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)


def files():
    return sys.modules["files"]


def wait_for(cond, timeout=10):
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.02)


def test_download(app):
    c = conn(app)
    c.request("GET", "/api/download?n=12")
    r = c.getresponse()
    assert r.status == 200
    assert r.getheader("Content-Type") == "application/octet-stream"
    assert r.getheader("Content-Disposition") == "attachment; filename=data.bin"
    assert r.getheader("Transfer-Encoding") == "chunked"
    body = r.read()
    assert len(body) == 12 << 18 and hashlib.sha256(body).digest() == hashlib.sha256(expected(12)).digest()
    c.close()


def test_download_with_a_length(app):
    c = conn(app)
    c.request("GET", "/api/download?n=3&length=true")
    r = c.getresponse()
    assert r.status == 200 and r.getheader("Content-Length") == str(3 << 18)
    assert r.read() == expected(3)
    c.close()


def test_sse_delivered_as_yielded(app):
    files().GATE.clear()
    c = conn(app)
    c.request("GET", "/api/events", headers={"Accept": "text/event-stream"})
    r = c.getresponse()
    assert r.status == 200
    assert r.getheader("Content-Type", "").startswith("text/event-stream")
    # no-cache unless the engine's session cookie made it no-store
    assert r.getheader("Cache-Control") in ("no-cache", "no-store")
    assert r.getheader("X-Accel-Buffering") == "no"

    def event():
        lines = []
        while True:
            line = r.readline()
            assert line, "the stream ended"
            line = line.decode().rstrip("\r\n")
            if line.startswith(":"):
                continue  # the engine's heartbeat
            if line == "" and lines:
                return lines
            if line:
                lines.append(line)

    # the first event arrives while the generator waits for the second
    assert event() == ["data: first"]
    assert not files().GATE.is_set()
    files().GATE.set()
    assert event() == ['data: {"n":2}']
    assert event() == ["event: done", "id: 3", "data: third"]
    c.close()


def _close_mid_stream(app, path, before_close=None):
    s = socket.create_connection(_addr(app), timeout=10)
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: test\r\n\r\n".encode())
    got = b""
    while b"\r\n\r\n" not in got or len(got) < 200:
        more = s.recv(65536)
        assert more
        got += more
    assert got.startswith(b"HTTP/1.1 200")
    if before_close is not None:
        before_close()
    s.close()


def _addr(app):
    u = urllib.parse.urlsplit(app.base)
    return (u.hostname, u.port)


def _rss_kib(pid):
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return int(out.stdout.strip() or 0)


def test_a_large_download_holds_little_in_the_engine(app):
    """100 MiB through the engine: its memory grows by far less than the body (the window of 4 chunks)."""
    pid = app._proc.pid
    base = _rss_kib(pid)
    samples, done = [], threading.Event()

    def sample():
        while not done.is_set():
            samples.append(_rss_kib(pid))
            time.sleep(0.05)

    t = threading.Thread(target=sample, daemon=True)
    t.start()
    c = conn(app, timeout=120)
    c.request("GET", "/api/big?mib=100")
    r = c.getresponse()
    assert r.status == 200 and r.getheader("Content-Length") == str(100 << 20)
    n, h = 0, hashlib.sha256()
    while chunk := r.read(1 << 20):
        n += len(chunk)
        h.update(chunk)
    done.set()
    t.join()
    c.close()
    assert n == 100 << 20 and h.digest() == hashlib.sha256(files().MIB * 100).digest()
    peak = max(samples + [base])
    print(
        f"engine RSS: before {base / 1024:.1f} MiB, peak {peak / 1024:.1f} MiB, "
        f"growth {(peak - base) / 1024:.1f} MiB over {len(samples)} samples for a 100 MiB body"
    )
    assert peak - base < 40 * 1024


def test_live_events_flow_while_an_event_stream_is_open(app):
    files().GATE.clear()
    c = conn(app)
    c.request("GET", "/api/events")
    r = c.getresponse()
    assert r.status == 200
    assert r.readline() == b"data: first\n"
    live = app.join("/")
    for _ in range(5):
        live.click("add")
    assert live.find("p.n").text == "5"
    assert not files().GATE.is_set()  # the stream is still open, its source waiting
    files().GATE.set()
    rest = r.read().decode()
    assert "data: third" in rest
    c.close()


def test_a_client_going_away_closes_the_generator(app):
    files().CLOSED.clear()
    _close_mid_stream(app, "/api/forever")
    wait_for(lambda: "sync" in files().CLOSED)


def test_a_client_going_away_cancels_an_async_generator_awaiting(app):
    files().CLOSED.clear()
    files().AWAITING.clear()
    # closed once the generator awaits its source: the cancel lands on that await
    _close_mid_stream(app, "/api/waiting", lambda: files().AWAITING.wait(5))
    wait_for(lambda: "async" in files().CLOSED)


def test_async_generator(app):
    c = conn(app)
    c.request("GET", "/api/agen?n=5")
    r = c.getresponse()
    assert r.status == 200 and r.read() == b"".join(f"line {i}\n".encode() for i in range(5))
    c.close()


@pytest.mark.parametrize("method", ["GET", "DELETE", "HEAD", "PROPFIND"])
def test_raw_methods_and_headers(app, method):
    c = conn(app)
    c.request(method, "/echo/a/b?q=1&q=2", headers={"X-Thing": "yes"})
    r = c.getresponse()
    body = r.read()
    if method == "PROPFIND":
        # a method of its own, without a body: the echo streams an empty one
        assert r.status == 201 and body == b""
    else:
        assert r.status == 200
        assert body == (b"" if method == "HEAD" else b"no body")
    assert r.getheader("X-Method") == method
    assert r.getheader("X-Path") == "/echo/a/b"
    assert r.getheader("X-Query") == "1,2"
    assert r.getheader("X-Thing") == "yes"
    assert r.getheader("X-Length") == "None"
    assert r.headers.get_all("X-Multi") == ["a", "b"]
    c.close()


def test_raw_echo_streams_both_ways(app):
    payload = os.urandom(3 << 20) + b"tail"
    c = conn(app)
    c.request("PUT", "/echo/upload", body=payload, headers={"Content-Type": "application/x-thing"})
    r = c.getresponse()
    assert r.status == 201
    assert r.getheader("Content-Type") == "application/x-thing"
    assert r.getheader("X-Length") == str(len(payload))
    assert r.read() == payload
    c.close()


def test_raw_echo_of_a_chunked_body(app):
    def parts():
        for i in range(5):
            yield bytes([i]) * 100_000

    c = conn(app)
    c.request("POST", "/echo/chunked", body=parts(), encode_chunked=True)
    r = c.getresponse()
    assert r.status == 201 and r.getheader("X-Length") == "-1"
    assert r.read() == b"".join(parts())
    c.close()


def test_raw_async_handler_reads_the_body(app):
    payload = os.urandom(2_500_000)
    c = conn(app)
    c.request("POST", "/digest/x", body=payload)
    r = c.getresponse()
    assert r.status == 200
    assert json.loads(r.read()) == {"sha256": hashlib.sha256(payload).hexdigest(), "n": len(payload), "method": "POST"}
    c.close()


def test_streams_side_by_side(app):
    def one(i):
        c = conn(app)
        c.request("GET", f"/api/download?n={i}")
        body = c.getresponse().read()
        c.close()
        return body == expected(i)

    with ThreadPoolExecutor(8) as ex:
        assert all(ex.map(one, [1, 2, 3, 4, 5, 6, 7, 8]))


# -- several processes ---------------------------------------------------------

APP = """
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import vuka

if __name__ == "__main__":
    vuka.run()
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="several processes need os.fork")
@pytest.mark.skipif(_use_tcp(), reason="several processes need the unix-socket transport")
def test_streams_from_several_processes(tmp_path):
    from test_e2e import AppProcess
    from test_e2e_processes import _start

    d = tmp_path / "mp"
    (d / "pages").mkdir(parents=True)
    (d / "app.py").write_text(textwrap.dedent(APP))
    (d / "files.py").write_text(FILES)
    (d / "pages" / "index.vuka.html").write_text(INDEX)
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", VUKA_PROCESSES="3", PYTHONUNBUFFERED="1")
    env.pop("VUKA_DEV", None)
    a = AppProcess.__new__(AppProcess)
    _start(a, d, env)
    try:
        a.base = a.wait_for(r"vuka: serving \S+ on (http://\S+)").group(1)
        a.wait_for(r"serving from 3 processes")

        def one(i):
            c = conn(a)
            if i % 2:
                c.request("GET", f"/api/download?n={i % 5 + 1}")
                ok = c.getresponse().read() == expected(i % 5 + 1)
            else:
                payload = os.urandom(1_500_000)
                c.request("PUT", "/echo/x", body=payload)
                ok = c.getresponse().read() == payload
            c.close()
            return ok

        with ThreadPoolExecutor(12) as ex:
            assert all(ex.map(one, range(24)))
    finally:
        if a.proc.poll() is None:
            a.proc.send_signal(__import__("signal").SIGINT)
            try:
                a.proc.wait(10)
            except Exception:  # noqa: BLE001
                a.proc.kill()
                a.proc.wait()
