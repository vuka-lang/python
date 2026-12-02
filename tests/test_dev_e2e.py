"""End to end: ``python app.py --dev`` rebuilding a copy of the counter example as it is edited.

Skipped unless VUKA_ENGINE_BIN and VUKA_BIN point at the binaries, as
tests/test_e2e.py is. The process must never exit: a page edit is served
after the reload, a broken edit keeps the last good page serving and prints
its error, a module edit is picked up, and a live page rendered before an
engine restart rejoins the new engine.
"""

import itertools
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from conftest import EXAMPLE

pytestmark = pytest.mark.skipif(
    not (os.environ.get("VUKA_ENGINE_BIN") and os.environ.get("VUKA_BIN")),
    reason="set VUKA_ENGINE_BIN and VUKA_BIN to run the end-to-end test",
)

TOKEN = re.compile(r'data-vk-token="([^"]+)"')


def log(*a):
    print("dev e2e:", *a, flush=True)


class DevApp:
    def __init__(self, cwd, env):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", "app.py", "--dev"],
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.out, self.err = queue.Queue(), queue.Queue()
        self.lines: list[str] = []
        for stream, q in ((self.proc.stdout, self.out), (self.proc.stderr, self.err)):
            threading.Thread(target=self._pump, args=(stream, q), daemon=True).start()

    def _pump(self, stream, q):
        for line in stream:
            self.lines.append(line)
            q.put(line)

    def wait_for(self, q, pattern, timeout=60):
        rx = re.compile(pattern)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = q.get(timeout=0.2)
            except queue.Empty:
                assert self.proc.poll() is None, "".join(self.lines)
                continue
            m = rx.search(line)
            if m:
                return m
        raise AssertionError(f"no {pattern!r} in the app's output:\n{''.join(self.lines)}")


def get(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read().decode()


def count_p(html):
    m = re.search(r'<p class="count[^"]*">[^<]*</p>', html)
    return m.group(0) if m else None


class Hammer:
    """GETs a URL back to back, recording when it answered and when it didn't."""

    def __init__(self, url):
        self.url = url
        self.results: list[tuple[float, bool]] = []
        self.stop = threading.Event()
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self):
        while not self.stop.is_set():
            try:
                get(self.url, timeout=2)
                self.results.append((time.monotonic(), True))
            except (urllib.error.URLError, OSError):
                self.results.append((time.monotonic(), False))
                time.sleep(0.002)

    def done(self):
        self.stop.set()
        self.t.join()
        failures = [t for t, ok in self.results if not ok]
        oks = [t for t, ok in self.results if ok]
        gap = max((b - a for a, b in itertools.pairwise(oks)), default=0.0)
        return len(failures), gap


@pytest.fixture
def dev_app(tmp_path):
    root = tmp_path / "counter"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    (root / "labels.py").write_text("START = 0\n")
    index = root / "pages" / "index.vuka.html"
    src = index.read_text()
    src = src.replace("import vuka\n", "import vuka\n\nimport labels\n", 1).replace(
        "count: int = 0", "count: int = labels.START"
    )
    index.write_text(src)
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", FEED_TICK="0", PYTHONUNBUFFERED="1")
    env.pop("VUKA_DEV", None)  # --dev alone turns development on
    env.pop("VUKA_DEV_LIVE_KEY", None)
    a = DevApp(root, env)
    a.root = root
    a.index = index
    a.base = a.wait_for(a.out, r"vuka: serving counter on (http://\S+) \(2 pages\)").group(1)
    yield a
    if a.proc.poll() is None:
        a.proc.kill()
        a.proc.wait()


def edit(path, old, new):
    src = path.read_text()
    assert old in src, (old, src)
    path.write_text(src.replace(old, new, 1))


def test_dev_loop_end_to_end(dev_app):
    a, base = dev_app, dev_app.base
    first = get(base + "/")
    assert count_p(first) == '<p class="count">0</p>'
    old_token = TOKEN.search(first).group(1)

    # a markup edit: recompiled, the engine restarted with the new manifest
    hammer = Hammer(base + "/")
    time.sleep(0.3)
    edit(a.index, '<p class="count">', '<p class="count edited">')
    m = a.wait_for(a.out, r"vuka: reloaded pages/index\.vuka\.html \((\d+)ms\)")
    time.sleep(0.3)
    failed, gap = hammer.done()
    log(f"markup edit -> reloaded in {m.group(1)}ms; {failed} failed GETs, longest gap {gap * 1000:.0f}ms")
    assert gap < 2.0
    assert count_p(get(base + "/")) == '<p class="count edited">0</p>'
    assert a.proc.poll() is None

    # the page rendered by the old engine rejoins the new one (same dev live key)
    from websockets.sync.client import connect

    with connect("ws" + base[len("http") :] + "/_vuka/live?t=" + old_token, origin=base, open_timeout=10) as ws:
        ws.send(json.dumps({"type": "join", "ref": 1}))
        msg = json.loads(ws.recv(timeout=10))
    assert msg["type"] == "render" and '<p class="count edited">0</p>' in msg["html"], msg
    log("a page rendered before the restart rejoined the new engine with the new markup")

    # a broken edit: the error with file:line, the last good page keeps serving
    edit(a.index, "onClick={reset}", "onClick={nope}")
    m = a.wait_for(a.err, r"pages/index\.vuka\.html:(\d+): the markup binds the event nope")
    log("broken edit ->", m.group(0))
    time.sleep(0.5)
    assert a.proc.poll() is None
    assert count_p(get(base + "/")) == '<p class="count edited">0</p>'

    # fixed: served again
    edit(a.index, "onClick={nope}", "onClick={reset}")
    a.wait_for(a.out, r"vuka: reloaded pages/index\.vuka\.html")

    # a module the page imports: re-imported; the manifest is the same, so no engine restart
    hammer = Hammer(base + "/")
    (a.root / "labels.py").write_text("START = 41\n")
    m = a.wait_for(a.out, r"vuka: reloaded labels\.py \((\d+)ms\)")
    time.sleep(0.3)
    failed, gap = hammer.done()
    log(f"module edit -> reloaded in {m.group(1)}ms; {failed} failed GETs, longest gap {gap * 1000:.0f}ms")
    assert failed == 0
    assert count_p(get(base + "/")) == '<p class="count edited">41</p>'

    a.proc.send_signal(signal.SIGINT)
    assert a.proc.wait(timeout=30) == 0, "".join(a.lines)
    assert "vuka: stopped\n" in a.lines
