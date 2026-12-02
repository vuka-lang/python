import io
import socket
import struct
import threading
import time

import pytest

from conftest import EXAMPLE, fixture_compiler
from vuka._app import load_app
from vuka._errors import HandlerError, ProtocolError, RemoteError
from vuka._protocol import MAX_FRAME, Connection, ConnectionClosed, decode_frame, encode_frame, read_frame
from vuka._worker import Worker


def test_frame_bytes():
    b = encode_frame({"id": 1, "method": "publish", "params": {"topic": "feed", "data": "é"}})
    body = '{"id":1,"method":"publish","params":{"topic":"feed","data":"é"}}'.encode()
    assert b == struct.pack(">I", len(body)) + body
    assert read_frame(io.BytesIO(b)) == {"id": 1, "method": "publish", "params": {"topic": "feed", "data": "é"}}


def test_frame_round_trip_many():
    frames = [
        {"id": 1, "method": "mount", "params": {"component": "C", "state": {}}},
        {"id": 1, "r": {"state": {"n": 1}, "subscribe": []}},
        {"id": 2, "err": {"code": "internal", "message": "boom"}},
        {"id": 3, "r": None},
    ]
    stream = io.BytesIO(b"".join(encode_frame(f) for f in frames))
    assert [read_frame(stream) for _ in frames] == frames
    assert read_frame(stream) is None


@pytest.mark.parametrize(
    "body,msg",
    [
        (b"nope", "isn't JSON"),
        (b"[1]", "isn't a JSON object"),
        (b'{"method":"x"}', "without a valid id"),
        (b'{"id":-1,"r":1}', "without a valid id"),
        (b'{"id":true,"r":1}', "without a valid id"),
        (b'{"id":1,"method":"x","r":1}', "carrying a reply"),
        (b'{"id":1}', "exactly one of r and err"),
        (b'{"id":1,"r":1,"err":{"code":"x"}}', "exactly one of r and err"),
        (b'{"id":1,"err":"x"}', "isn't {code, message}"),
        (b'{"id":1,"method":5}', "method isn't a string"),
    ],
)
def test_decode_errors(body, msg):
    with pytest.raises(ProtocolError, match=None) as e:
        decode_frame(body)
    assert msg in str(e.value)


def test_oversized_and_truncated():
    with pytest.raises(ProtocolError, match="over the"):
        read_frame(io.BytesIO(struct.pack(">I", MAX_FRAME + 1)))
    with pytest.raises(ProtocolError, match="middle of a frame"):
        read_frame(io.BytesIO(struct.pack(">I", 10) + b"{}"))


class FakeEngine:
    """The engine's end of the socket, driven by the test."""

    def __init__(self, sock):
        self.sock = sock
        self.rfile = sock.makefile("rb")
        self.next = 100

    def send(self, frame):
        self.sock.sendall(encode_frame(frame))

    def recv(self, timeout=5):
        self.sock.settimeout(timeout)
        return read_frame(self.rfile)

    def request(self, method, params):
        self.next += 1
        self.send({"id": self.next, "method": method, "params": params})
        return self.next


@pytest.fixture(params=[1, 4], ids=["workers=1", "workers=4"])
def pair(request):
    host_sock, engine_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    worker = Worker(load_app(EXAMPLE / "pages", fixture_compiler, "counter").components)
    conn = Connection(
        host_sock,
        worker.handle,
        immediate={"unmount": lambda p: {}},
        error_message=lambda e: f"{type(e).__name__}: {e}",
        workers=request.param,
    ).start()
    engine = FakeEngine(engine_sock)
    yield conn, engine
    conn.close()
    engine_sock.close()


def test_engine_requests_answered(pair):
    conn, engine = pair
    rid = engine.request("mount", {"component": "Counter", "session": "s", "url": "/", "state": {}})
    assert engine.recv() == {"id": rid, "r": {"state": {"count": 0, "step": 5}, "subscribe": []}}
    rid = engine.request(
        "event", {"component": "Counter", "session": "s", "state": {"count": 1, "step": 5}, "event": "add", "args": [2]}
    )
    assert engine.recv() == {"id": rid, "r": {"state": {"count": 3, "step": 5}}}
    rid = engine.request("unmount", {"component": "Counter", "session": "s"})
    assert engine.recv() == {"id": rid, "r": {}}


def test_errors_as_err_frames(pair, capsys):
    conn, engine = pair
    rid = engine.request("event", {"component": "Counter", "state": {}, "event": "add", "args": ["x"]})
    assert engine.recv() == {"id": rid, "err": {"code": "bad_args", "message": "Counter.add(n): 'x' isn't a int"}}
    # a handler's exception: internal, the traceback on stderr
    rid = engine.request("event", {"component": "Counter", "state": {"count": "oops"}, "event": "add", "args": [1]})
    got = engine.recv()
    assert got["id"] == rid and got["err"]["code"] == "internal"
    assert got["err"]["message"].startswith("TypeError: ")
    assert "Traceback" in capsys.readouterr().err
    rid = engine.request("nope", {})
    assert engine.recv()["err"]["code"] == "unknown_method"


def test_host_calls_and_out_of_order_replies(pair):
    conn, engine = pair
    results = {}

    def call(topic):
        results[topic] = conn.call("publish", {"topic": topic, "data": None}, timeout=5)

    threads = [threading.Thread(target=call, args=(t,)) for t in ("a", "b")]
    for t in threads:
        t.start()
    reqs = [engine.recv(), engine.recv()]
    assert sorted(r["params"]["topic"] for r in reqs) == ["a", "b"]
    assert {r["method"] for r in reqs} == {"publish"} and reqs[0]["id"] != reqs[1]["id"]
    # answered last-first, and an engine request interleaved between them
    engine.send({"id": reqs[1]["id"], "r": {"n": reqs[1]["params"]["topic"]}})
    rid = engine.request("unmount", {"component": "Counter", "session": "s"})
    assert engine.recv() == {"id": rid, "r": {}}
    engine.send({"id": reqs[0]["id"], "r": {"n": reqs[0]["params"]["topic"]}})
    for t in threads:
        t.join(5)
    assert results == {"a": {"n": "a"}, "b": {"n": "b"}}


def test_err_reply_raises(pair):
    conn, engine = pair
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("e", _catch(lambda: conn.call("stop", {}, timeout=5))))
    t.start()
    req = engine.recv()
    engine.send({"id": req["id"], "err": {"code": "not_ready", "message": "stop before ready"}})
    t.join(5)
    assert isinstance(out["e"], RemoteError) and out["e"].code == "not_ready"


def test_peer_close_fails_pending_calls(pair):
    conn, engine = pair
    out = {}
    t = threading.Thread(
        target=lambda: out.setdefault("e", _catch(lambda: conn.call("publish", {"topic": "x"}, timeout=5)))
    )
    t.start()
    engine.recv()
    engine.sock.shutdown(socket.SHUT_RDWR)
    engine.sock.close()
    t.join(5)
    assert isinstance(out["e"], ConnectionClosed)
    assert conn.closed.wait(5)
    with pytest.raises(ConnectionClosed):
        conn.call("publish", {"topic": "x"}, timeout=1)


def test_protocol_violation_closes(pair):
    conn, engine = pair
    engine.sock.sendall(struct.pack(">I", 2) + b"[]")
    assert conn.closed.wait(5)
    assert isinstance(conn.close_reason, ProtocolError)


def test_handlers_run_one_at_a_time():
    """One worker (Connection's default): requests run one at a time, in arrival order."""
    host_sock, engine_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    active, peak, order = [0], [0], []
    lock = threading.Lock()

    def handler(method, params):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.02)
        order.append(params["n"])
        with lock:
            active[0] -= 1
        return {}

    conn = Connection(host_sock, handler).start()
    engine = FakeEngine(engine_sock)
    for n in range(10):
        engine.request("event", {"n": n})
    replies = [engine.recv() for _ in range(10)]
    assert all("r" in r for r in replies)
    assert peak[0] == 1 and order == list(range(10))
    conn.close()
    engine_sock.close()


def test_handler_error_codes_pass_through():
    host_sock, engine_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)

    def handler(method, params):
        raise HandlerError("custom", "a coded failure")

    conn = Connection(host_sock, handler).start()
    engine = FakeEngine(engine_sock)
    rid = engine.request("event", {})
    assert engine.recv() == {"id": rid, "err": {"code": "custom", "message": "a coded failure"}}
    conn.close()
    engine_sock.close()


def _catch(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return e
    return None
