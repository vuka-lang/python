"""End to end: ``python app.py`` serving the counter example through the real engine.

Runs when VUKA_ENGINE_BIN and VUKA_BIN point at the binaries
(vuka-lang/web's cmd/vuka-engine, vuka-lang/vuka's cmd/vuka), or when the
installed package is a platform wheel bundling them; skipped otherwise. The live
client speaks the runtime's websocket protocol with the frames
vuka-lang/web's TestEngineEndToEnd uses: join, then event messages whose
target is "<instance>:<Event>".
"""

import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from conftest import EXAMPLE
from vuka._run import BUNDLED, ENGINE_ENV, VUKA_ENV


def _have(env, name):
    return bool(os.environ.get(env)) or any((BUNDLED / (name + ext)).is_file() for ext in ("", ".exe"))


pytestmark = pytest.mark.skipif(
    not (_have(ENGINE_ENV, "vuka-engine") and _have(VUKA_ENV, "vuka")),
    reason="set VUKA_ENGINE_BIN and VUKA_BIN (or install a platform wheel) to run the end-to-end test",
)

TOKEN = re.compile(r'data-vk-token="([^"]+)"')
INSTANCE = re.compile(r'data-vk-id="(c\d+)"')


def log(*a):
    print("e2e:", *a, flush=True)


class AppProcess:
    def __init__(self, env):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(EXAMPLE / "app.py")],
            cwd=EXAMPLE,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.out: queue.Queue[str] = queue.Queue()
        self.lines: list[str] = []
        self.err: list[str] = []
        threading.Thread(target=self._pump, args=(self.proc.stdout, self.out), daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump(self, stream, q):
        for line in stream:
            self.lines.append(line)
            q.put(line)

    def _pump_err(self):
        for line in self.proc.stderr:
            self.err.append(line)

    def wait_for(self, pattern, timeout=60):
        deadline = time.monotonic() + timeout
        rx = re.compile(pattern)
        while time.monotonic() < deadline:
            try:
                line = self.out.get(timeout=0.2)
            except queue.Empty:
                if self.proc.poll() is not None:
                    break
                continue
            m = rx.search(line)
            if m:
                return m
        raise AssertionError(f"no {pattern!r} in the app's output:\n{''.join(self.lines)}\n{''.join(self.err)}")


@pytest.fixture
def app():
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", FEED_TICK="0.3", VUKA_DEV="1", PYTHONUNBUFFERED="1")
    a = AppProcess(env)
    m = a.wait_for(r"vuka: serving counter on (http://\S+) \(2 pages\)")
    a.base = m.group(1)
    log("started:", m.group(0))
    yield a
    if a.proc.poll() is None:
        a.proc.kill()
        a.proc.wait()


def get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.read().decode()


def call(method, url, body=None, ctype=None):
    """An HTTP request: (status, headers, body text), errors included."""
    req = urllib.request.Request(url, data=body, method=method)
    if ctype:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def oversize_post(base, path, size):
    """A POST of ``size`` bytes: the engine answers 413 from the Content-Length
    and may close before the body is sent, so a broken pipe is expected."""
    import http.client
    import urllib.parse

    u = urllib.parse.urlsplit(base)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    c.putrequest("POST", path)
    c.putheader("Content-Type", "application/octet-stream")
    c.putheader("Content-Length", str(size))
    c.endheaders()
    try:
        c.send(b"x" * size)
    except (BrokenPipeError, ConnectionResetError):
        pass
    try:
        return c.getresponse().status
    finally:
        c.close()


class Live:
    """A live page's socket, as the runtime drives it."""

    def __init__(self, base, path):
        from websockets.sync.client import connect

        status, html = get(base + path)
        assert status == 200, html
        tok = TOKEN.search(html)
        assert tok, html
        self.ws = connect(
            "ws" + base[len("http") :] + "/_vuka/live?t=" + tok.group(1), origin=base, open_timeout=10
        ).__enter__()
        self.ref = 1
        self.send({"type": "join", "ref": 1})
        m = self.recv()
        assert m["type"] == "render" and m["ref"] == 1, m
        self.html = m["html"]
        self.id = INSTANCE.search(self.html).group(1)

    def send(self, m):
        self.ws.send(json.dumps(m))

    def recv(self, timeout=10):
        return json.loads(self.ws.recv(timeout=timeout))

    def event(self, name, event="click", args=None, form=None):
        self.ref += 1
        m = {"type": "event", "ref": self.ref, "target": f"{self.id}:{name}", "event": event}
        if args is not None:
            m["args"] = args
        if form is not None:
            m["form"] = form
        self.send(m)
        return self.ref

    def reply(self, ref, timeout=10):
        """The reply to our event ref (broadcast patches, ref 0, skipped)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            m = self.recv(deadline - time.monotonic())
            if m.get("ref") == ref:
                return m
        raise AssertionError(f"no reply to {ref}")

    def until(self, text, timeout=10):
        """Messages until one's HTML holds ``text``."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            m = self.recv(deadline - time.monotonic())
            if text in json.dumps(m, ensure_ascii=False) and _html(m).find(text) >= 0:
                return m
        raise AssertionError(f"no {text!r}")


def _html(m):
    return m.get("html", "") + "".join(u.get("html", "") for u in m.get("updates") or [])


def test_python_app_end_to_end(app):
    base = app.base

    # HTTP: the counter's first render, with the URL-bound step
    status, page = get(base + "/?step=7")
    assert status == 200
    assert '<p class="count">0</p>' in page and "<title>counter</title>" in page and "+7</button>" in page
    # arguments the markup writes whole ride the event's name (vuka-lang/vuka#828, event targets)
    assert 'data-vk-on-click="c1:add:7"' in page, page
    log("GET /?step=7 ->", status, "count 0, +7 button bound to add(7)")

    # live: join, click +1, click +step (5, the default), a bad argument
    c = Live(base, "/")
    assert '<p class="count">0</p>' in c.html
    m = c.reply(c.event("add", args=[1]))
    assert m["type"] == "patch" and not m.get("error"), m
    assert '<p class="count">1</p>' in _html(m), m
    log(f"click {c.id}:add [1] -> patch", re.search(r'<p class="count">\d+</p>', _html(m)).group(0))
    m = c.reply(c.event("add", args=[5]))
    assert '<p class="count">6</p>' in _html(m), m
    m = c.reply(c.event("add", args=["many"]))
    assert "Counter.add(n): 'many' isn't a int" in m.get("error", ""), m
    log("click add ['many'] -> error:", m["error"])
    m = c.reply(c.event("reset"))
    assert '<p class="count">0</p>' in _html(m), m
    log("click reset -> count 0")

    # a patch to another URL of the route keeps the page (the update call):
    # the count survives, step is bound from the new query; x, which no
    # field keeps, would remount the page under protocol v0
    m = c.reply(c.event("add", args=[3]))
    assert '<p class="count">3</p>' in _html(m), m
    c.ref += 1
    c.send({"type": "navigate", "ref": c.ref, "url": "/?step=10&x=1", "patch": True})
    m = c.reply(c.ref)
    assert m["type"] == "patch" and not m.get("error"), m
    assert '<p class="count">3</p>' in _html(m) and "+10</button>" in _html(m), m
    log("patch /?step=10&x=1 -> count kept at 3, +10 button")

    # the feed: one page posts, both pages re-render from the publish
    a, b = Live(base, "/feed"), Live(base, "/feed")
    assert "Nothing yet." in a.html or "tick" in a.html
    a.event("post", event="submit", form={"text": ["hello from python"]})
    for name, page_ in (("A", a), ("B", b)):
        m = page_.until(">hello from python</li>")  # a keyed item carries data-vk-key
        log(f"feed {name}: broadcast patch holds hello from python")
    # the ticker thread publishes too
    m = b.until("tick ", timeout=10)
    log("feed B: ticker publish ->", re.search(r"<li[^>]*>tick \d+</li>", _html(m)).group(0))

    # endpoints beside the pages (examples/counter/api.py): JSON out, a bad
    # query parameter 422, a webhook POST publishing to the live feed, a
    # body over the 1 MiB cap refused before the host is called
    status, headers, text = call("GET", base + "/api/hello/ada?times=2")
    assert status == 200 and headers["Content-Type"] == "application/json", (status, text)
    assert json.loads(text) == {"greeting": "hello ada hello ada"}
    status, _, text = call("GET", base + "/api/hello/ada?times=many")
    assert status == 422 and "times: 'many' isn't a int" in text, (status, text)
    status, _, text = call("POST", base + "/api/feed", json.dumps({"text": "from the api"}).encode(), "application/json")
    assert status == 201 and json.loads(text) == {"posted": "from the api"}, (status, text)
    a.until(">from the api</li>")
    status, _, text = call("POST", base + "/api/feed", json.dumps({}).encode(), "application/json")
    assert status == 422 and json.loads(text) == {"errors": {"text": "required"}}, (status, text)
    assert oversize_post(base, "/api/feed", (1 << 20) + 1) == 413
    log("endpoints: GET json 200, bad query 422, POST -> feed patch, oversize 413")

    # Ctrl-C: stop, the engine closes the pages and exits, the app exits 0
    app.proc.send_signal(signal.SIGINT)
    assert app.proc.wait(timeout=30) == 0, "".join(app.err)
    assert "vuka: stopped\n" in app.lines
    from websockets.exceptions import ConnectionClosed

    with pytest.raises(ConnectionClosed) as e:
        while True:
            b.recv(timeout=5)
    assert e.value.rcvd is not None and e.value.rcvd.code == 1001  # going away
    with pytest.raises(urllib.error.URLError):
        get(base + "/")
    assert any("the host sent stop" in line for line in app.err), "".join(app.err)
    log("SIGINT -> exit 0, live sockets closed 1001 going-away, port closed")
