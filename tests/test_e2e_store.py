"""End to end: the engine's store (vuka-lang/web#226).

Runs as test_e2e does, with branch binaries in VUKA_ENGINE_BIN and VUKA_BIN.
``[server] store`` is configuration only: the same app, unchanged, signs a
visitor in; its process (and engine) restarts; with ``store = "redis"`` the
visitor is still signed in, with the default (memory) they are not. The
Redis is VUKA_TEST_REDIS_URL's when set, else a small fake one in this
process speaking the commands the engine's store and relay send.
"""

import http.cookiejar
import json
import os
import socketserver
import textwrap
import threading
import time
import urllib.error
import urllib.request

import pytest
from test_css_e2e import Proc
from test_e2e import log, pytestmark  # noqa: F401 — the same skip

PAGE = textwrap.dedent(
    """\
    <script lang="python">
    from dataclasses import dataclass, field

    import vuka


    @dataclass
    class User:
        id: str
        name: str
        perms: list[str] = field(default_factory=list)


    USERS = {"7": User("7", "Ann")}


    @vuka.users()
    def load(id: str) -> User | None:
        return USERS.get(id)


    @vuka.post("/signin")
    def signin():
        vuka.sign_in("7")
        return vuka.Response(204)


    @vuka.get("/api/me", auth=vuka.require_user)
    def me(visitor: vuka.Visitor):
        return {"id": visitor.user_id, "name": visitor.user.name}


    @vuka.live("/")
    class Index(vuka.Live):
        who: str = ""

        def mount(self, ctx: vuka.Context):
            self.who = ctx.user.name if ctx.user else "anonymous"
    </script>

    <p class="who">{who}</p>
    """
)

LIVE_KEY = "0123456789abcdef0123456789abcdef"


class FakeRedis(socketserver.ThreadingTCPServer):
    """The commands the engine's store and relay send, over RESP2: PING,
    AUTH, SELECT, SUBSCRIBE, PUBLISH, GET, SET (NX, PX, EX), DEL and
    WATCH / UNWATCH / MULTI / EXEC / DISCARD."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _RedisConn)
        self.lock = threading.Lock()
        self.subs: dict[bytes, list] = {}
        self.keys: dict[bytes, tuple[bytes, float]] = {}  # value, expiry (0: never)
        self.vers: dict[bytes, int] = {}
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        host, port = self.server_address[:2]
        return f"redis://{host}:{port}"

    def expire(self, k):
        e = self.keys.get(k)
        if e and e[1] and e[1] <= time.monotonic():
            del self.keys[k]
            self.vers[k] = self.vers.get(k, 0) + 1

    def run(self, args) -> bytes:
        """A data command's reply; self.lock held."""
        cmd = args[0].upper()
        if cmd == b"GET":
            self.expire(args[1])
            e = self.keys.get(args[1])
            return b"$-1\r\n" if e is None else _bulk(e[0])
        if cmd == b"DEL":
            n = 0
            for k in args[1:]:
                self.expire(k)
                if self.keys.pop(k, None) is not None:
                    self.vers[k] = self.vers.get(k, 0) + 1
                    n += 1
            return b":%d\r\n" % n
        if cmd == b"SET":
            k, v, nx, exp, i = args[1], args[2], False, 0.0, 3
            while i < len(args):
                opt = args[i].upper()
                if opt == b"NX":
                    nx = True
                elif opt in (b"PX", b"EX"):
                    n = int(args[i + 1])
                    exp = time.monotonic() + (n / 1000 if opt == b"PX" else n)
                    i += 1
                i += 1
            self.expire(k)
            if nx and k in self.keys:
                return b"$-1\r\n"
            self.keys[k] = (v, exp)
            self.vers[k] = self.vers.get(k, 0) + 1
            return b"+OK\r\n"
        return b"-ERR unknown command\r\n"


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
        watched: dict[bytes, int] = {}
        queued: list | None = None
        while (args := self.command()) is not None:
            cmd = args[0].upper()
            if queued is not None and cmd not in (b"EXEC", b"DISCARD"):
                queued.append(args)
                self.write(b"+QUEUED\r\n")
            elif cmd == b"PING":
                self.write(b"+PONG\r\n")
            elif cmd in (b"AUTH", b"SELECT"):
                self.write(b"+OK\r\n")
            elif cmd == b"WATCH":
                with srv.lock:
                    for k in args[1:]:
                        srv.expire(k)
                        watched[k] = srv.vers.get(k, 0)
                self.write(b"+OK\r\n")
            elif cmd == b"UNWATCH":
                watched = {}
                self.write(b"+OK\r\n")
            elif cmd == b"MULTI":
                queued = []
                self.write(b"+OK\r\n")
            elif cmd == b"DISCARD":
                queued, watched = None, {}
                self.write(b"+OK\r\n")
            elif cmd == b"EXEC":
                with srv.lock:
                    for k in watched:
                        srv.expire(k)
                    if any(srv.vers.get(k, 0) != v for k, v in watched.items()):
                        out = b"*-1\r\n"
                    else:
                        out = b"*%d\r\n" % len(queued or []) + b"".join(srv.run(a) for a in queued or [])
                queued, watched = None, {}
                self.write(out)
            elif cmd == b"SUBSCRIBE":
                with srv.lock:
                    srv.subs.setdefault(args[1], []).append(self)
                self.write(b"*3\r\n" + _bulk(b"subscribe") + _bulk(args[1]) + b":1\r\n")
            elif cmd == b"PUBLISH":
                with srv.lock:
                    to = list(srv.subs.get(args[1], []))
                msg = b"*3\r\n" + _bulk(b"message") + _bulk(args[1]) + _bulk(args[2])
                for c in to:
                    try:
                        c.write(msg)
                    except OSError:
                        pass
                self.write(b":%d\r\n" % len(to))
            else:
                with srv.lock:
                    out = srv.run(args)
                self.write(out)
        with srv.lock:
            for subs in srv.subs.values():
                if self in subs:
                    subs.remove(self)


@pytest.fixture
def redis_url():
    if url := os.environ.get("VUKA_TEST_REDIS_URL"):
        yield url
        return
    r = FakeRedis()
    yield r.url
    r.shutdown()
    r.server_close()


@pytest.fixture
def app(tmp_path):
    procs = []
    root = tmp_path / "shop"
    (root / "pages").mkdir(parents=True)
    (root / "app.py").write_text("import vuka\n\nvuka.run()\n")
    (root / "pages" / "index.vuka.html").write_text(PAGE)

    def start(env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("SERVER_", "VUKA_DEV", "PORT"))}
        e.update(PYTHONUNBUFFERED="1", VUKA_ADDR="127.0.0.1:0", **env)
        p = Proc(root, e)
        procs.append(p)
        p.base = p.wait_for(r"vuka: serving shop on (http://\S+) \(1 pages?\)").group(1)
        return p

    yield start
    for p in procs:
        if p.proc.poll() is None:
            p.proc.kill()
            p.proc.wait()


class _Browser:
    """A browser's cookies across the app's restarts (one host, any port)."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def send(self, method, url, origin):
        req = urllib.request.Request(url, method=method, data=b"" if method != "GET" else None)
        req.add_header("Accept", "application/json")
        if method != "GET":
            req.add_header("Origin", origin)
        try:
            with self.opener.open(req, timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()


def _stop(p):
    p.proc.kill()
    p.proc.wait()


# The same app, configured: a sign-in survives the restart with the store
# on Redis; on the default memory store it is gone.
@pytest.mark.parametrize("store", ["memory", "redis"])
def test_sign_in_survives_a_restart(app, redis_url, store):
    env = {}
    if store == "redis":
        env = {"SERVER_STORE": "redis", "SERVER_RELAY": redis_url, "SERVER_LIVE_KEY": LIVE_KEY}
    b = _Browser()
    a = app(env)
    assert b.send("GET", a.base + "/api/me", a.base)[0] == 401
    status, body = b.send("POST", a.base + "/signin", a.base)
    assert status == 204, body
    status, body = b.send("GET", a.base + "/api/me", a.base)
    assert status == 200 and json.loads(body) == {"id": "7", "name": "Ann"}, body
    _stop(a)

    again = app(env)
    status, body = b.send("GET", again.base + "/api/me", again.base)
    if store == "memory":
        assert status == 401, body  # the engine's memory went with it
        return
    assert status == 200 and json.loads(body) == {"id": "7", "name": "Ann"}, body
    log(f"a sign-in outlived the app's restart on {redis_url}")


# A store on Redis without the relay naming it: the app stops at startup
# with the engine's message.
def test_store_redis_needs_a_relay(tmp_path):
    root = tmp_path / "shop"
    (root / "pages").mkdir(parents=True)
    (root / "app.py").write_text("import vuka\n\nvuka.run()\n")
    (root / "pages" / "index.vuka.html").write_text(PAGE)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("SERVER_", "VUKA_DEV", "PORT"))}
    e.update(PYTHONUNBUFFERED="1", VUKA_ADDR="127.0.0.1:0", SERVER_STORE="redis")
    p = Proc(root, e)
    assert p.proc.wait(timeout=60) == 1
    out = "".join(p.lines) + "".join(p.err)
    assert 'server.store is "redis", and no server.relay is set' in out, out
