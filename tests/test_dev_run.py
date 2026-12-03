"""The dev loop under supervision, with the Python stand-ins for the engine and compiler."""

import queue
import signal
import subprocess
import sys
import threading
import time

from test_run import _fake_app

HEADER = '<script lang="python">\nimport vuka\n\n@vuka.live()\nclass Index(vuka.Live):\n{body}</script>\n<div></div>\n'


class Proc:
    def __init__(self, tmp_path, env):
        self.p = subprocess.Popen(
            [sys.executable, str(tmp_path / "app.py"), "--dev"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.out, self.err = queue.Queue(), queue.Queue()
        self.seen = []
        for stream, q in ((self.p.stdout, self.out), (self.p.stderr, self.err)):
            threading.Thread(target=self._pump, args=(stream, q), daemon=True).start()

    def _pump(self, stream, q):
        for line in stream:
            self.seen.append(line)
            q.put(line)

    def wait(self, q, needle, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = q.get(timeout=0.1)
            except queue.Empty:
                continue
            if needle in line:
                return line
        raise AssertionError(f"no {needle!r} in {self.seen}")


def _write(tmp_path, body):
    p = tmp_path / "pages" / "index.vuka.html"
    p.write_text(HEADER.format(body=body))


def test_dev_loop_swaps_hot_restarts_and_keeps_serving_through_errors(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    launches = tmp_path / "launches"
    _write(tmp_path, "    n: int = 0\n\n    def add(self):\n        self.n += 1\n")
    proc = Proc(tmp_path, env)
    try:
        proc.wait(proc.out, "vuka: serving")
        assert len(launches.read_text().splitlines()) == 1

        # a handler change: the manifest is the same, the engine keeps running
        _write(tmp_path, "    n: int = 0\n\n    def add(self):\n        self.n += 2\n")
        line = proc.wait(proc.out, "vuka: reloaded")
        assert "pages/index.vuka.html (" in line and line.rstrip().endswith("ms)"), line
        assert len(launches.read_text().splitlines()) == 1
        assert "--dev" in launches.read_text()

        # a new field: the manifest changes, a second engine takes over
        _write(tmp_path, "    n: int = 0\n    m: int = 0\n\n    def add(self):\n        self.n += 1\n")
        proc.wait(proc.out, "vuka: reloaded")
        engines = launches.read_text().splitlines()
        assert len(engines) == 2 and "manifest-2.json" in engines[1]
        assert proc.p.poll() is None

        # a broken header: the error with its line, no new engine, still running
        _write(tmp_path, "    n: int = (\n")
        line = proc.wait(proc.err, "SyntaxError")
        assert "index.vuka.html:6: SyntaxError" in line, line
        time.sleep(0.5)
        assert len(launches.read_text().splitlines()) == 2 and proc.p.poll() is None

        # fixed again
        _write(tmp_path, "    n: int = 0\n")
        proc.wait(proc.out, "vuka: reloaded")
        assert len(launches.read_text().splitlines()) == 3

        # the script with an import that fails: the error shows, nothing restarts,
        # the running build keeps serving
        pid = proc.p.pid
        (tmp_path / "app.py").write_text("from vuka import run, s\n\nrun()\n")
        line = proc.wait(proc.err, "ImportError")
        assert "cannot import name 's'" in line, line
        time.sleep(0.5)
        assert proc.p.poll() is None and proc.p.pid == pid

        # the script itself: the process starts again (same pid), serving again
        (tmp_path / "app.py").write_text("import vuka\n\nvuka.run()  # edited\n")
        proc.wait(proc.out, "restarting the process")
        proc.wait(proc.out, "vuka: serving")
        assert proc.p.pid == pid and proc.p.poll() is None

        proc.p.send_signal(signal.SIGINT)
        assert proc.p.wait(timeout=30) == 0
        proc.wait(proc.out, "vuka: stopped", timeout=5)
    finally:
        if proc.p.poll() is None:
            proc.p.kill()


def test_dev_start_with_a_broken_page_waits_for_the_fix(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    _write(tmp_path, "    n: int = (\n")
    proc = Proc(tmp_path, env)
    try:
        proc.wait(proc.err, "SyntaxError")
        proc.wait(proc.out, "waiting for a change")
        assert proc.p.poll() is None
        _write(tmp_path, "    n: int = 0\n")
        proc.wait(proc.out, "vuka: serving")
        proc.p.send_signal(signal.SIGINT)
        assert proc.p.wait(timeout=30) == 0
    finally:
        if proc.p.poll() is None:
            proc.p.kill()
