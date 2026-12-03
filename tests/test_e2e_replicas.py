"""End to end: two app processes, each with its engine, serving one app as
replicas (vuka-lang/web#186).

Runs as test_e2e does, with branch binaries in VUKA_ENGINE_BIN and VUKA_BIN.
The replicas' settings are ``[server]``'s — ``relay``, ``live_key``,
``replicas`` — set here by the environment, the engines sharing a Redis: a
small fake one in this process (PUBLISH, SUBSCRIBE, SET NX). A publish from
an endpoint of one replica patches a page joined on the other; replicas
without a relay don't start.
"""

import os
import socketserver
import textwrap
import threading
import time

import pytest
from test_css_e2e import Proc
from test_e2e import Live, call, log, pytestmark  # noqa: F401 — the same skip

PAGE = textwrap.dedent(
    """\
    <script lang="python">
    import vuka


    @vuka.live("/", subscribe="counts")
    class Index(vuka.Live):
        count: int = 0

        def info(self, topic, data):
            self.count += data


    @vuka.post("/bump")
    def bump():
        vuka.publish("counts", 5)
        return vuka.Response(204)
    </script>

    <p class="count">{count}</p>
    """
)

LIVE_KEY = "0123456789abcdef0123456789abcdef"


class FakeRedis(socketserver.ThreadingTCPServer):
    """The commands the engine's relay sends, over RESP2."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _RedisConn)
        self.lock = threading.Lock()
        self.subs: dict[str, list] = {}
        self.keys: dict[str, float] = {}
        self.published = 0
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        host, port = self.server_address[:2]
        return f"redis://{host}:{port}"


def _bulk(b: bytes) -> bytes:
    return b"$%d\r\n%s\r\n" % (len(b), b)


class _RedisConn(socketserver.StreamRequestHandler):
    def setup(self):
        super().setup()
        self.wlock = threading.Lock()

    def write(self, b: bytes) -> None:
        with self.wlock:
            self.wfile.write(b)
            self.wfile.flush()

    def command(self):
        line = self.rfile.readline()
        if not line:
            return None
        if not line.startswith(b"*"):
            return line.split()
        out = []
        for _ in range(int(line[1:])):
            n = int(self.rfile.readline()[1:])
            out.append(self.rfile.read(n + 2)[:n])
        return out

    def handle(self):
        srv: FakeRedis = self.server  # type: ignore[assignment]
        while (args := self.command()) is not None:
            cmd = args[0].upper()
            if cmd == b"PING":
                self.write(b"+PONG\r\n")
            elif cmd in (b"AUTH", b"SELECT"):
                self.write(b"+OK\r\n")
            elif cmd == b"SUBSCRIBE":
                with srv.lock:
                    srv.subs.setdefault(args[1].decode(), []).append(self)
                self.write(b"*3\r\n" + _bulk(b"subscribe") + _bulk(args[1]) + b":1\r\n")
            elif cmd == b"PUBLISH":
                with srv.lock:
                    srv.published += 1
                    to = list(srv.subs.get(args[1].decode(), []))
                msg = b"*3\r\n" + _bulk(b"message") + _bulk(args[1]) + _bulk(args[2])
                for c in to:
                    try:
                        c.write(msg)
                    except OSError:
                        pass
                self.write(b":%d\r\n" % len(to))
            elif cmd == b"SET":
                key, now = args[1].decode(), time.monotonic()
                with srv.lock:
                    if b"NX" in [a.upper() for a in args[3:]] and srv.keys.get(key, 0) > now:
                        self.write(b"$-1\r\n")
                        continue
                    srv.keys[key] = now + 3600
                self.write(b"+OK\r\n")
            else:
                self.write(b"-ERR unknown command\r\n")
        srv = self.server  # type: ignore[assignment]
        with srv.lock:
            for subs in srv.subs.values():
                if self in subs:
                    subs.remove(self)


@pytest.fixture
def redis():
    r = FakeRedis()
    yield r
    r.shutdown()
    r.server_close()


@pytest.fixture
def replica(tmp_path):
    procs = []

    def start(name, env, wait=True):
        root = tmp_path / name / "shop"
        (root / "pages").mkdir(parents=True)
        (root / "app.py").write_text("import vuka\n\nvuka.run()\n")
        (root / "pages" / "index.vuka.html").write_text(PAGE)
        e = {k: v for k, v in os.environ.items() if not k.startswith(("SERVER_", "VUKA_DEV", "PORT"))}
        e.update(PYTHONUNBUFFERED="1", VUKA_ADDR="127.0.0.1:0", **env)
        p = Proc(root, e)
        procs.append(p)
        if wait:
            p.base = p.wait_for(r"vuka: serving shop on (http://\S+) \(1 pages?\)").group(1)
        return p

    yield start
    for p in procs:
        if p.proc.poll() is None:
            p.proc.kill()
            p.proc.wait()


# A publish from one replica's endpoint patches the page joined on the other.
def test_publish_across_replicas(replica, redis):
    env = {"SERVER_RELAY": redis.url, "SERVER_LIVE_KEY": LIVE_KEY, "SERVER_REPLICAS": "2"}
    a, b = replica("a", env), replica("b", env)
    page = Live(b.base, "/")
    assert 'class="count">0</p>' in page.html, page.html
    status, _, body = call("POST", a.base + "/bump")
    assert status == 204, body
    page.until(">5</p>")  # until matches the message's JSON too, where quotes are escaped
    assert redis.published > 0
    log("a's publish reached b's page through", redis.url)


# Replicas without a relay: the app stops at startup with the engine's message.
def test_replicas_need_a_relay(replica):
    p = replica("solo", {"SERVER_REPLICAS": "2"}, wait=False)
    assert p.proc.wait(timeout=60) == 1
    out = "".join(p.lines) + "".join(p.err)
    assert "server.replicas is 2, and no server.relay is set" in out, out
