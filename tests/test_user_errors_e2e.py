"""End to end: ``python app.py --dev`` on a terminal, serving a page whose
context processor returns a string.

Every render of the page calls the processor, so every render hits the
mistake: the console says it once, as one line naming the processor's
file and line — no traceback — then how often it repeated; the engine's
echo of it is dropped. An endpoint raising its own exception still prints
its full traceback, the app's frame in it.

Skipped unless VUKA_ENGINE_BIN and VUKA_BIN point at the binaries, as
tests/test_dev_e2e.py is; needs a pseudo-terminal (not on Windows).
"""

import os
import re
import select
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

pytestmark = [
    pytest.mark.skipif(
        not (os.environ.get("VUKA_ENGINE_BIN") and os.environ.get("VUKA_BIN")),
        reason="set VUKA_ENGINE_BIN and VUKA_BIN to run the end-to-end test",
    ),
    pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo-terminal"),
]

APP = """\
import vuka


@vuka.context_processor
def user() -> dict:
    return "Hello world"


@vuka.get("/api/boom")
def boom():
    raise RuntimeError("the endpoint's own bug")


if __name__ == "__main__":
    vuka.run()
"""

PAGE = """\
<script lang="python">
import vuka


@vuka.live("/")
class Index(vuka.Live):
    count: int = 0
</script>

<main>
  <p class="who">{user.name}</p>
</main>
"""

LINE = "vuka: the context processor user (app.py:4) returned str 'Hello world': return a dataclass or a dict"


class Terminal:
    """The app on a pseudo-terminal: what it prints, as a terminal shows it."""

    def __init__(self, cwd, env):
        import pty

        self.master, slave = pty.openpty()
        self.proc = subprocess.Popen(
            [sys.executable, "-u", "app.py", "--dev"],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=slave,
            stderr=slave,
        )
        os.close(slave)
        self.buf = b""
        self.lock = threading.Lock()
        self.pump = threading.Thread(target=self._pump, daemon=True)
        self.pump.start()

    def _pump(self):
        while True:
            try:
                r, _, _ = select.select([self.master], [], [], 0.1)
            except (OSError, ValueError):
                return
            if not r:
                if self.proc.poll() is not None:
                    return
                continue
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                return
            if not chunk:
                return
            with self.lock:
                self.buf += chunk

    @property
    def text(self):
        with self.lock:
            raw = self.buf.decode("utf-8", "replace")
        raw = re.sub(r"\r\x1b\[K|\x1b\[[0-9;]*m", "", raw)
        return raw.replace("\r\n", "\n").replace("\r", "\n")

    def wait_for(self, pattern, timeout=60):
        rx = re.compile(pattern)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            m = rx.search(self.text)
            if m:
                return m
            assert self.proc.poll() is None, self.text
            time.sleep(0.05)
        raise AssertionError(f"no {pattern!r} in the app's output:\n{self.text}")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.pump.join(5)
        os.close(self.master)


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.fixture
def term(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "app.py").write_text(APP)
    (tmp_path / "pages" / "index.vuka.html").write_text(PAGE)
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1", NO_COLOR="1", TERM="xterm")
    env.pop("VUKA_DEV", None)
    t = Terminal(tmp_path, env)
    yield t
    t.stop()


def test_a_processor_returning_a_string_is_one_line(term):
    base = term.wait_for(r"Local:\s+(http://\S+)").group(1)
    # in development the failing processor fails the render too, with the
    # same located message on the dev error page (vuka-lang/web#218)
    for _ in range(4):
        assert get(base + "/") == 500
    term.wait_for(re.escape(LINE))
    # said once, then counted when the repeats settle
    term.wait_for(r"vuka: \(the last error repeated 3×\)", timeout=10)
    out = term.text
    assert out.count(LINE) == 1, out
    assert "Traceback" not in out, out
    assert "the host answered" not in out, out  # the engine's echo of the line is dropped

    # after the count, the next one is said again
    assert get(base + "/") == 500
    term.wait_for(rf"repeated 3×\)\n{re.escape(LINE)}")

    # the app's own exception keeps its traceback, its frame in it
    assert get(base + "/api/boom") == 500
    term.wait_for(r"RuntimeError: the endpoint's own bug")
    out = term.text
    assert "Traceback (most recent call last)" in out, out
    assert re.search(r'app\.py", line 11, in boom', out), out


SIGNAL_APP = """\
import vuka

if __name__ == "__main__":
    vuka.run()
"""

SIGNAL_PAGE = """\
<script lang="python">
import vuka


@vuka.live("/")
class Index(vuka.Live):
    clicks: vuka.State[int] = 0

    def add(self):
        self.clicks += 1
</script>

<main>
  <p class="n">{clicks}</p>
  <button onClick={add}>add</button>
</main>
"""


@pytest.fixture
def signal_term(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "app.py").write_text(SIGNAL_APP)
    (tmp_path / "pages" / "index.vuka.html").write_text(SIGNAL_PAGE)
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1", NO_COLOR="1", TERM="xterm")
    env.pop("VUKA_DEV", None)
    t = Terminal(tmp_path, env)
    yield t
    t.stop()


def test_a_signal_write_in_a_handler_is_one_located_line(signal_term):
    """A guided refusal (python#93): reading or writing a vuka.State signal in a
    handler prints one line at the handler's file:line, no SDK traceback, and
    the engine's echoes of it (the event answer, the live page's error line)
    are dropped."""
    import json

    websockets = pytest.importorskip("websockets.sync.client")

    base = signal_term.wait_for(r"Local:\s+(http://\S+)").group(1)
    with urllib.request.urlopen(base + "/", timeout=10) as r:
        page = r.read().decode()
    tok = re.search(r'data-vk-token="([^"]+)"', page)
    assert tok, page
    ws = websockets.connect(
        "ws" + base.removeprefix("http") + "/_vuka/live?t=" + tok.group(1),
        additional_headers={"Origin": base},
    )
    try:
        ws.send(json.dumps({"type": "join", "ref": 1, "v": 2}))
        joined = json.loads(ws.recv())
        assert joined.get("type") == "render", joined
        ws.send(json.dumps({"type": "event", "ref": 2, "target": "c1:add", "event": "click"}))
        reply = json.loads(ws.recv())
        assert "Index.clicks is a vuka.State signal" in reply.get("error", ""), reply
    finally:
        ws.close()

    want = r"vuka: pages/index\.vuka\.html:\d+, in add: Index\.clicks is a vuka\.State signal"
    signal_term.wait_for(want)
    out = signal_term.text
    assert "Traceback" not in out, out
    assert "the host answered" not in out, out
    assert out.count("vuka.State signal") == 1, out
