"""The host transport: the unix socket default, and the loopback TCP +
per-run-token transport a platform without ``socket.AF_UNIX`` (Windows)
uses. The TCP path runs everywhere, so these tests cover it on every
platform's CI."""

import json
import socket
import struct
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from test_run import _fake_app, _lines, _wait_line

from vuka._run import HELLO_MAX, TOKEN_ENV, TRANSPORT_ENV, Transport, _use_tcp


def _frame(obj) -> bytes:
    body = json.dumps(obj).encode()
    return struct.pack(">I", len(body)) + body


def _read_frame(sock: socket.socket):
    head = sock.recv(4)
    (n,) = struct.unpack(">I", head)
    body = b""
    while len(body) < n:
        body += sock.recv(n - len(body))
    return json.loads(body)


def _pair(transport: Transport) -> tuple[socket.socket, socket.socket]:
    """A client connected to the transport's listener, and the accepted end."""
    listener = transport.listen()
    assert transport.addr is not None
    host, _, port = transport.addr.rpartition(":")
    client = socket.create_connection((host, int(port)), timeout=5)
    accepted, _ = listener.accept()
    listener.close()
    return client, accepted


@pytest.fixture
def tcp(monkeypatch, tmp_path):
    monkeypatch.setenv(TRANSPORT_ENV, "tcp")
    return Transport(tmp_path)


def test_transport_default_is_unix_where_it_exists(monkeypatch, tmp_path):
    monkeypatch.delenv(TRANSPORT_ENV, raising=False)
    assert _use_tcp() == (not hasattr(socket, "AF_UNIX"))
    if hasattr(socket, "AF_UNIX"):
        t = Transport(tmp_path)
        assert not t.tcp and t.token is None and t.path == tmp_path / "host.sock"
        assert t.args() == ["--host-sock", str(t.path)]
        assert t.env() is None


def test_tcp_transport_shape(tcp):
    assert tcp.tcp and tcp.path is None
    assert tcp.token is not None and len(tcp.token) == 64  # 256 bits, hex
    listener = tcp.listen()
    try:
        assert tcp.addr is not None and tcp.addr.startswith("127.0.0.1:")
        assert tcp.args() == ["--host-tcp", tcp.addr]
        env = tcp.env()
        assert env is not None and env[TOKEN_ENV] == tcp.token
    finally:
        listener.close()


def test_hello_right_token_accepted(tcp):
    client, accepted = _pair(tcp)
    try:
        client.sendall(_frame({"id": 0, "method": "hello", "params": {"token": tcp.token}}))
        done = []
        t = threading.Thread(target=lambda: done.append(tcp.authenticate(accepted)))
        t.start()
        assert _read_frame(client) == {"id": 0, "r": {}}
        t.join(5)
        assert done == [True]
    finally:
        client.close()
        accepted.close()


@pytest.mark.parametrize(
    "first",
    [
        _frame({"id": 0, "method": "hello", "params": {"token": "not-the-token"}}),
        _frame({"id": 0, "method": "hello", "params": {}}),
        _frame({"id": 1, "method": "ready", "params": {"manifest": {}}}),
        _frame([1, 2, 3]),
        struct.pack(">I", HELLO_MAX + 1),  # a frame too big to be a hello
        b"GET / HTTP/1.1\r\n\r\n",  # not a frame at all
        b"",  # the peer goes away without a word
    ],
)
def test_hello_anything_else_refused(tcp, first):
    client, accepted = _pair(tcp)
    try:
        if first:
            client.sendall(first)
        client.shutdown(socket.SHUT_WR)
        assert tcp.authenticate(accepted) is False
    finally:
        client.close()
        accepted.close()


def test_supervisor_serves_over_tcp(tmp_path):
    """The whole run over the TCP transport: the fake engine dials
    --host-tcp, says hello with the token from its environment, serves,
    and stops cleanly on Ctrl-C."""
    import signal

    env = _fake_app(tmp_path, crash=0)
    env[TRANSPORT_ENV] = "tcp"
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "app.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    q = _lines(proc)
    try:
        _wait_line(q, "vuka: serving")
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=30) == 0
        _wait_line(q, "vuka: stopped", timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
    launches = Path(tmp_path / "launches").read_text().splitlines()
    assert len(launches) == 1 and "--host-tcp" in launches[0] and "--host-sock" not in launches[0]
    assert tcp_token_not_in(launches[0])


def tcp_token_not_in(line: str) -> bool:
    # the token travels in the environment, never on the command line
    return TOKEN_ENV not in line and not any(len(a) == 64 for a in line.split())
