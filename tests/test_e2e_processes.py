"""End to end: an app served from several processes (vuka-lang/python#52).

``python app.py`` with ``VUKA_PROCESSES=3`` through the real engine and
compiler: pages under concurrent clicks are answered by more than one
process, each page's events reach the handlers in the order they were sent
whichever process runs each, a broadcast reaches every subscribed page, a
cron fires once per tick, a worker process killed mid-run is replaced while
the app keeps serving, and Ctrl-C takes every process down.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
whose engine takes the processes call.
"""

import os
import signal
import sys
import textwrap
import threading
import time

import pytest
from test_e2e import AppProcess, Live, _html, pytestmark  # noqa: F401 — the same skip

from vuka import _run

if not hasattr(os, "fork"):
    pytest.skip("several processes need os.fork", allow_module_level=True)
if _run._use_tcp():
    pytest.skip("several processes need the unix-socket transport", allow_module_level=True)

APP = """
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import vuka

if __name__ == "__main__":
    vuka.run()
"""

JOBS = """
import os

import vuka

LOG = os.environ["MP_LOG"]
CRONS = os.environ["MP_CRONS"]


def note(path, line):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, (line + "\\n").encode())
    finally:
        os.close(fd)


def work():
    # a handler that computes: the host-bound work processes spread
    n = 0
    for i in range(20000):
        n += i * i
    return n


@vuka.cron("@every 1s")
def beat():
    note(CRONS, str(os.getpid()))
"""

INDEX = """
<script lang="python">
import os

import vuka
from jobs import LOG, note, work


@vuka.live()
class Index(vuka.Live):
    pid: int = 0
    seen: list = []
    peeked: str = ""

    def mount(self):
        self.pid = os.getpid()

    def add(self, client: str, n: int):
        work()
        note(LOG, f"{client} {n} {os.getpid()}")
        vuka.cache.set(f"{client}:{n}", os.getpid())
        self.seen = self.seen + [n]
        self.pid = os.getpid()

    def peek(self, key: str):
        self.peeked = f"{key}={vuka.cache.get(key)}"

    def shout(self, text: str):
        vuka.publish("feed", text)
</script>

<main>
  <p class="pid">pid {pid}</p>
  <p class="seen">seen {len(seen)}</p>
  <p class="peeked">peeked {peeked}</p>
</main>
"""

FEED = """
<script lang="python">
import vuka


@vuka.live("/feed", subscribe="feed")
class Feed(vuka.Live):
    last: str = ""

    def info(self, topic, data):
        self.last = data
</script>

<p class="last">last {last}</p>
"""


@pytest.fixture
def mp_app(tmp_path):
    d = tmp_path / "mpapp"
    (d / "pages").mkdir(parents=True)
    (d / "app.py").write_text(textwrap.dedent(APP))
    (d / "jobs.py").write_text(textwrap.dedent(JOBS))
    (d / "pages" / "index.vuka.html").write_text(textwrap.dedent(INDEX).lstrip())
    (d / "pages" / "feed.vuka.html").write_text(textwrap.dedent(FEED).lstrip())
    log, crons = tmp_path / "calls.log", tmp_path / "crons.log"
    env = dict(
        os.environ,
        VUKA_ADDR="127.0.0.1:0",
        VUKA_PROCESSES="3",
        PYTHONUNBUFFERED="1",
        MP_LOG=str(log),
        MP_CRONS=str(crons),
    )
    env.pop("VUKA_DEV", None)
    a = AppProcess.__new__(AppProcess)
    _start(a, d, env)
    m = a.wait_for(r"vuka: serving \S+ on (http://\S+) \(2 pages\)")
    a.base = m.group(1)
    a.wait_for(r"serving from 3 processes")
    a.log, a.crons = log, crons
    yield a
    if a.proc.poll() is None:
        a.proc.kill()
        a.proc.wait()


def _start(a, d, env):
    import queue
    import subprocess

    a.proc = subprocess.Popen(
        [sys.executable, "-u", str(d / "app.py")],
        cwd=d,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    a.out = queue.Queue()
    a.lines, a.err = [], []
    threading.Thread(target=a._pump, args=(a.proc.stdout, a.out), daemon=True).start()
    threading.Thread(target=a._pump_err, daemon=True).start()


def _lines(path):
    try:
        return [ln.split() for ln in path.read_text().splitlines() if ln.strip()]
    except FileNotFoundError:
        return []


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _clicks(base, clients, clicks):
    """``clients`` pages each sending ``clicks`` events back to back
    (without waiting between them), every reply checked."""
    errors = []

    def run(name):
        try:
            c = Live(base, "/")
            refs = [c.event("add", args=[name, k]) for k in range(1, clicks + 1)]
            for ref in refs:
                m = c.reply(ref, timeout=30)
                assert not m.get("error"), m
            c.ws.close()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=run, args=(f"c{i}",)) for i in range(clients)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors, errors


def test_processes_end_to_end(mp_app):
    a = mp_app
    main_pid = a.proc.pid

    # concurrent pages: more than one process answers, each page's events in order
    _clicks(a.base, clients=8, clicks=12)
    rows = _lines(a.log)
    assert len(rows) == 8 * 12, rows
    pids = {int(r[2]) for r in rows}
    assert len(pids) > 1, f"every event ran in one process: {pids}"
    by_client = {}
    for client, n, _pid in rows:
        by_client.setdefault(client, []).append(int(n))
    for client, seq in by_client.items():
        assert seq == list(range(1, 13)), f"{client}: events ran in the order {seq}"
    per_client_pids = {c: {int(r[2]) for r in rows if r[0] == c} for c in by_client}
    assert any(len(p) > 1 for p in per_client_pids.values()), "no page's events crossed processes"

    # one cache for every process: each click's value, set by whichever
    # process ran it, reads back from any
    by_key = {f"{r[0]}:{r[1]}": r[2] for r in rows}
    peeker = Live(a.base, "/")
    for key in ("c0:1", "c3:6", "c7:12"):
        m = peeker.reply(peeker.event("peek", args=[key]))
        assert f"peeked {key}={by_key[key]}" in _html(m), m
    peeker.ws.close()

    # a broadcast from any process reaches every subscribed page
    feeds = [Live(a.base, "/feed") for _ in range(4)]
    shouter = Live(a.base, "/")
    shouter.reply(shouter.event("shout", args=["hello all"]))
    for f in feeds:
        f.until("last hello all")

    # crons fire on the engine's schedule, once per tick (not once per process)
    deadline = time.monotonic() + 10
    while len(_lines(a.crons)) < 3 and time.monotonic() < deadline:
        time.sleep(0.1)
    ticks = _lines(a.crons)
    assert len(ticks) >= 3, ticks
    start = time.monotonic()
    before = len(_lines(a.crons))
    time.sleep(2.2)
    fired = len(_lines(a.crons)) - before
    assert fired <= int(time.monotonic() - start) + 2, f"{fired} cron runs in {time.monotonic() - start:.1f}s"

    # a worker process killed mid-run: replaced, the app keeps serving
    victim = next(p for p in pids if p != main_pid)
    os.kill(victim, signal.SIGKILL)
    deadline = time.monotonic() + 10
    while not any(f"worker process {victim} exited" in ln for ln in a.err) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert any(f"worker process {victim} exited" in ln for ln in a.err), "".join(a.err)
    a.log.write_text("")
    deadline = time.monotonic() + 20
    seen = set()
    while time.monotonic() < deadline:
        _clicks(a.base, clients=6, clicks=5)
        seen = {int(r[2]) for r in _lines(a.log)}
        if len(seen - pids - {victim}) >= 1:
            break
    assert victim not in seen
    assert seen - pids, f"no replacement process served: {seen} (before {pids})"

    # Ctrl-C: the engine stopped, every process gone
    all_pids = (pids | seen) - {main_pid}
    a.proc.send_signal(signal.SIGINT)
    assert a.proc.wait(timeout=30) == 0, "".join(a.err)
    deadline = time.monotonic() + 10
    while any(_alive(p) for p in all_pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not [p for p in all_pids if _alive(p)], "worker processes outlived the app"
