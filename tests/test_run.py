import subprocess
import sys

import pytest

import vuka
from conftest import EXAMPLE
from vuka import VukaError
from vuka._run import BUNDLED, _binary


def _exe(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


@pytest.fixture(autouse=True)
def no_bundled(monkeypatch, tmp_path):
    """The lookup tests see no bundled binaries, as from a source checkout; returns the bundle dir."""
    d = tmp_path / "bundled"
    monkeypatch.setattr("vuka._run.BUNDLED", d)
    return d


def test_missing_binary_says_what_was_tried(monkeypatch, tmp_path):
    monkeypatch.delenv("VUKA_ENGINE_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("GOBIN", str(tmp_path))
    with pytest.raises(
        VukaError, match=r"vuka-engine not found in this install, on PATH or in .*point VUKA_ENGINE_BIN at the binary"
    ):
        _binary("VUKA_ENGINE_BIN", None, "vuka-engine")


def test_binary_found_on_path(monkeypatch, tmp_path):
    monkeypatch.delenv("VUKA_ENGINE_BIN", raising=False)
    f = tmp_path / "vuka-engine"
    f.write_text("#!/bin/sh\n")
    f.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert _binary("VUKA_ENGINE_BIN", None, "vuka-engine") == str(f)


def test_binary_found_in_go_bin(monkeypatch, tmp_path):
    monkeypatch.delenv("VUKA_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    gobin = tmp_path / "gobin"
    gobin.mkdir()
    f = gobin / "vuka"
    f.write_text("#!/bin/sh\n")
    f.chmod(0o755)
    monkeypatch.setenv("GOBIN", str(gobin))
    assert _binary("VUKA_BIN", None, "vuka") == str(f)


def test_env_var_wins_over_path(monkeypatch, tmp_path):
    chosen = tmp_path / "mine" / "vuka-engine"
    chosen.parent.mkdir()
    chosen.write_text("#!/bin/sh\n")
    chosen.chmod(0o755)
    other = tmp_path / "vuka-engine"
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("VUKA_ENGINE_BIN", str(chosen))
    assert _binary("VUKA_ENGINE_BIN", None, "vuka-engine") == str(chosen)


def test_bundled_wins_over_path_and_go_bin(monkeypatch, tmp_path, no_bundled):
    monkeypatch.delenv("VUKA_ENGINE_BIN", raising=False)
    bundled = _exe(no_bundled / "vuka-engine")
    _exe(tmp_path / "path" / "vuka-engine")
    _exe(tmp_path / "gobin" / "vuka-engine")
    monkeypatch.setenv("PATH", str(tmp_path / "path"))
    monkeypatch.setenv("GOBIN", str(tmp_path / "gobin"))
    assert _binary("VUKA_ENGINE_BIN", None, "vuka-engine") == str(bundled)


def test_env_var_wins_over_bundled(monkeypatch, tmp_path, no_bundled):
    _exe(no_bundled / "vuka")
    chosen = _exe(tmp_path / "mine" / "vuka")
    monkeypatch.setenv("VUKA_BIN", str(chosen))
    assert _binary("VUKA_BIN", None, "vuka") == str(chosen)


def test_bundled_not_executable_falls_through(monkeypatch, tmp_path, no_bundled):
    monkeypatch.delenv("VUKA_BIN", raising=False)
    no_bundled.mkdir()
    (no_bundled / "vuka").write_text("")
    on_path = _exe(tmp_path / "path" / "vuka")
    monkeypatch.setenv("PATH", str(tmp_path / "path"))
    assert _binary("VUKA_BIN", None, "vuka") == str(on_path)


def test_binary_not_executable(monkeypatch, tmp_path):
    f = tmp_path / "vuka"
    f.write_text("")
    monkeypatch.setenv("VUKA_BIN", str(f))
    with pytest.raises(VukaError, match="VUKA_BIN=.*not an executable file"):
        _binary("VUKA_BIN", None, "vuka")


def test_publish_without_an_engine():
    with pytest.raises(VukaError, match="no engine is serving"):
        vuka.publish("feed", {"x": 1}, timeout=0.05)
    with pytest.raises(TypeError, match="non-empty string"):
        vuka.publish("", None)
    with pytest.raises(vuka.UserError, match="has no JSON form"):
        vuka.publish("feed", object())


@pytest.mark.skipif(
    (BUNDLED / "vuka-engine").exists() or (BUNDLED / "vuka-engine.exe").exists(),
    reason="this install bundles the binaries",
)
def test_run_without_binaries_exits_1(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "GOBIN": str(tmp_path)}
    r = subprocess.run([sys.executable, str(EXAMPLE / "app.py")], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 1
    assert "vuka: vuka-engine not found in this install, on PATH or in" in r.stderr
    assert "point VUKA_ENGINE_BIN at the binary" in r.stderr
    # an sdist install has no binaries: the message names the wheels and the go install fallback
    assert "Install a platform wheel (macOS arm64" in r.stderr
    assert "go install github.com/vuka-lang/web/v2/cmd/vuka-engine@v2.28.3" in r.stderr
    assert "Traceback" not in r.stderr


def test_internal_error_message_dev_and_production():
    from vuka._run import Supervisor

    class FakeApp:
        components = {}

    e = ValueError("secret detail")
    assert Supervisor(FakeApp(), "x", addr=None, dev=True)._error_message(e) == "ValueError: secret detail"
    assert Supervisor(FakeApp(), "x", addr=None, dev=False)._error_message(e) == "internal error"


def _fake_app(tmp_path, crash):
    """An app whose engine and compiler are Python stand-ins."""
    import os
    import stat

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(
        '<script lang="python">\nimport vuka\n\n@vuka.live()\nclass Index(vuka.Live):\n    n: int = 0\n</script>\n<div></div>\n'
    )
    (tmp_path / "app.py").write_text("import vuka\nvuka.run()\n")
    engine = tmp_path / "engine"
    engine.write_text(
        f"#!{sys.executable}\nimport runpy\nrunpy.run_path({os.path.join(root, 'tests', 'fake_engine.py')!r}, run_name='__main__')\n"
    )
    compiler = tmp_path / "vuka"
    compiler.write_text(f'#!{sys.executable}\nprint(\'{{"s":["<div></div>"],"d":[]}}\')\n')
    for f in (engine, compiler):
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    env = dict(
        os.environ,
        VUKA_ENGINE_BIN=str(engine),
        VUKA_BIN=str(compiler),
        FAKE_ENGINE_SRC=os.path.join(root, "src"),
        FAKE_ENGINE_LOG=str(tmp_path / "launches"),
        FAKE_ENGINE_CRASH=str(crash),
        PYTHONUNBUFFERED="1",
    )
    env.pop("VUKA_ADDR", None)
    env.pop("VUKA_DEV", None)
    return env


def _lines(proc):
    """A queue of the process's output lines, read on a thread (never blocks a test)."""
    import queue
    import threading

    q = queue.Queue()

    def pump():
        for line in proc.stdout:
            q.put(line)
        q.put(None)

    threading.Thread(target=pump, daemon=True).start()
    return q


def _wait_line(q, needle, timeout=30):
    import queue

    seen = []
    try:
        while True:
            line = q.get(timeout=timeout)
            if line is None:
                break
            seen.append(line)
            if needle in line:
                return seen
    except queue.Empty:
        pass
    raise AssertionError(f"no {needle!r} in {seen}")


def test_engine_restarted_after_a_crash(tmp_path):
    import signal

    env = _fake_app(tmp_path, crash=1)
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "app.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    q = _lines(proc)
    try:
        seen = _wait_line(q, "vuka: serving")  # first launch: crashes after ready
        seen += _wait_line(q, "vuka: serving")  # restarted
        assert any("the engine exited unexpectedly (3); restarting in 0.5s" in s for s in seen), seen
        assert "http://127.0.0.1:9002" in seen[-1]
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=30) == 0
        _wait_line(q, "vuka: stopped", timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
    launches = (tmp_path / "launches").read_text().splitlines()
    assert len(launches) == 2 and all("--host-sock" in line and "--manifest" in line for line in launches)


def test_engine_closing_without_a_stop_reply_is_a_clean_stop(tmp_path):
    import signal

    env = _fake_app(tmp_path, crash=0)
    env["FAKE_ENGINE_STOP_SILENT"] = "1"
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "app.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    q = _lines(proc)
    try:
        _wait_line(q, "vuka: serving")
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=30) == 0
        seen = _wait_line(q, "vuka: stopped", timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert not any("stop:" in line for line in seen), seen


def test_stop_engine_takes_eof_as_stopped(capsys, caplog):
    import logging

    from vuka._protocol import ConnectionClosed
    from vuka._run import _stop_engine

    class Conn:
        def __init__(self):
            import threading

            self.closed = threading.Event()

        def call(self, method, params, timeout=None):
            assert method == "stop"
            self.closed.set()
            raise ConnectionClosed("the engine's connection closed before the reply")

        def close(self):
            pass

    with caplog.at_level(logging.DEBUG, logger="vuka"):
        _stop_engine(None, Conn())
    assert capsys.readouterr().err == ""
    assert any("taken as the engine stopping" in r.getMessage() for r in caplog.records)


def test_supervisor_gives_up(tmp_path, monkeypatch):
    env = _fake_app(tmp_path, crash=99)
    r = subprocess.run([sys.executable, str(tmp_path / "app.py")], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1
    assert "the engine exited (3) 4 times in a row; giving up" in r.stderr
    assert len((tmp_path / "launches").read_text().splitlines()) == 4
