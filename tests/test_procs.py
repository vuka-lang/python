"""Worker processes (vuka._procs): settings, the spawner's respawns and shutdown,
per-process state, and the fallbacks to one process."""

import os
import socket
import tempfile
import time
from pathlib import Path

import pytest

from vuka import VukaError, _procs
from vuka._errors import RemoteError

fork_only = pytest.mark.skipif(not _procs.supported(), reason="worker processes need os.fork and socket.send_fds")


def test_parse_and_resolve(monkeypatch):
    assert _procs.parse(4, "x") == 4
    assert _procs.parse("4", "x") == 4
    assert _procs.parse(" Auto ", "x") == "auto"
    for bad in (0, -1, "many", 1.5, True, None):
        with pytest.raises(VukaError):
            _procs.parse(bad, "x")
    monkeypatch.delenv(_procs.PROCESSES_ENV, raising=False)
    assert _procs.resolve(None) is None
    assert _procs.resolve(2) == 2
    monkeypatch.setenv(_procs.PROCESSES_ENV, "3")
    assert _procs.resolve(None) == 3
    assert _procs.resolve(5) == 5  # the argument wins
    monkeypatch.setenv(_procs.PROCESSES_ENV, "x")
    with pytest.raises(VukaError, match="VUKA_PROCESSES=x"):
        _procs.resolve(None)


def test_count_auto(monkeypatch):
    assert _procs.count(3) == 3
    monkeypatch.setattr(os, "cpu_count", lambda: 6)
    monkeypatch.setattr(_procs, "free_threaded", lambda: False)
    assert _procs.count("auto") == 6
    monkeypatch.setattr(_procs, "free_threaded", lambda: True)
    assert _procs.count("auto") == 1


def test_configured_hint(monkeypatch, tmp_path):
    monkeypatch.delenv(_procs.CONFIG_ENV, raising=False)
    f = tmp_path / "vuka.toml"
    assert not _procs.configured([f])
    f.write_text('[server]\naddr = ":9000"\n')
    assert not _procs.configured([f])
    f.write_text("[server]\nprocesses = 4\n")
    assert _procs.configured([f])
    f.write_text('[profiles.prod.server]\nprocesses = "auto"\n')
    assert _procs.configured([f])
    f.write_text("not toml [")
    assert not _procs.configured([f])
    monkeypatch.setenv(_procs.CONFIG_ENV, "2")
    assert _procs.configured([])


def test_server_table_declares_processes():
    from vuka import config

    assert config._SERVER_FIELDS["processes"] == "any"


def _echo_serve(sock):
    """A worker process's connection: answer each line with this process's pid
    and its module-level counter (per process state)."""
    global _COUNTER
    f = sock.makefile("rwb", buffering=0)
    for line in f:
        if line.strip() == b"die":
            os._exit(3)
        _COUNTER += 1
        f.write(f"{os.getpid()} {_COUNTER}\n".encode())
    sock.close()


_COUNTER = 0


def _listener():
    d = tempfile.mkdtemp(prefix="vkt", dir="/tmp")
    path = os.path.join(d, "s")
    ln = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    ln.bind(path)
    ln.listen(8)
    ln.settimeout(0.2)
    return ln, path, d


def _ask(path, line=b"hi\n"):
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(10)
    c.connect(path)
    f = c.makefile("rwb", buffering=0)
    f.write(line)
    out = f.readline().decode().split()
    return c, f, out


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@fork_only
def test_spawner_hands_connections_respawns_and_closes(capfd):
    ln, path, d = _listener()
    procs = _procs.Processes(_echo_serve).fork()
    try:
        procs.run(2)
        procs.accept(ln)
        held = []
        pids = set()
        for _ in range(2):  # each connection held: two processes serve them
            c, f, (pid, n) = _ask(path)
            held.append((c, f))
            pids.add(int(pid))
            assert n == "1"  # each process's own counter
        assert len(pids) == 2 and os.getpid() not in pids
        # module-level state is per process: a second line on a connection counts on in its process only
        c, f = held[0]
        f.write(b"again\n")
        pid, n = f.readline().decode().split()
        assert n == "2"

        # a worker process dying is replaced, and the replacement serves
        victim_c, victim_f = held.pop()
        victim_f.write(b"die\n")
        victim_c.close()
        deadline = time.monotonic() + 10
        out = ""
        while "exited (status 3)" not in out and time.monotonic() < deadline:
            out += capfd.readouterr().err
            time.sleep(0.05)
        assert "worker process" in out and "exited (status 3)" in out and "starting another" in out, out
        c2, f2, (pid2, n2) = _ask(path)
        assert int(pid2) not in pids and n2 == "1"
        held.append((c2, f2))
        pids.add(int(pid2))
    finally:
        procs.close()
        ln.close()
        for p in Path(d).iterdir():
            p.unlink()
        os.rmdir(d)
    deadline = time.monotonic() + 5
    while any(_alive(p) for p in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not [p for p in pids if _alive(p)], "worker processes outlived close"


@fork_only
def test_spawner_ends_with_the_main_process():
    """The main process gone (its end of the command pipe closed), the
    spawner ends the worker processes and exits."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:  # a stand-in main process
        os.close(r)
        procs = _procs.Processes(_echo_serve).fork()
        procs.run(2)
        time.sleep(0.5)
        os.write(w, f"{procs.pid}\n".encode())
        os._exit(0)  # gone without closing anything: the pipe closes with it
    os.close(w)
    spawner = int(os.read(r, 64).decode())
    os.close(r)
    os.waitpid(pid, 0)
    deadline = time.monotonic() + 8
    while _alive(spawner) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(spawner)


def test_spawner_not_forked_under_dev(capsys):
    from vuka._run import Supervisor

    s = Supervisor(_FakeApp(), "x", addr=None, dev=True)
    s.processes = 4
    assert s._spawner() is None
    assert "runs as one process under --dev" in capsys.readouterr().err
    assert s.processes is None

    s = Supervisor(_FakeApp(), "x", addr=None, dev=False)
    s.processes = 1
    assert s._spawner() is None  # one process: nothing to fork
    s.processes = None
    assert s._spawner() is None  # nothing asked, the config can't ask


def test_spawner_unsupported(monkeypatch, capsys):
    from vuka._run import Supervisor

    monkeypatch.setattr(_procs, "supported", lambda: False)
    s = Supervisor(_FakeApp(), "x", addr=None, dev=False)
    s.processes = 3
    assert s._spawner() is None
    assert "os.fork" in capsys.readouterr().err


def test_old_engine_falls_back_to_one(capsys):
    from vuka._run import Supervisor

    class OldEngine:
        def call(self, method, params, timeout=None):
            assert method == "processes" and params["count"] == 3
            raise RemoteError("unknown_method", "no method processes")

    closed = []

    class FakeProcs:
        def run(self, n):
            self.n = n

        def accept(self, ln):
            pass

        def close(self):
            closed.append(True)

    s = Supervisor(_FakeApp(), "x", addr=None, dev=False)
    s.processes = 3
    s.conn = OldEngine()
    s._procs = FakeProcs()
    s._grow(None)
    assert closed and s._procs is None
    assert "predates serving from several processes" in capsys.readouterr().err


def test_grow_reads_the_server_table(monkeypatch):
    from vuka import config
    from vuka._run import Supervisor

    asked = []

    class Engine:
        def call(self, method, params, timeout=None):
            asked.append(params)
            return {"count": params["count"]}

    class FakeProcs:
        def run(self, n):
            self.n = n

        def accept(self, ln):
            pass

        def close(self):
            pass

    monkeypatch.setattr(config, "server", lambda: {"processes": 2})
    s = Supervisor(_FakeApp(), "x", addr=None, dev=False)
    s.conn = Engine()
    s._procs = p = FakeProcs()
    s._grow(None)
    assert p.n == 1 and asked == [{"count": 2, "concurrency": s.workers}]

    monkeypatch.setattr(config, "server", lambda: {})  # not set: one process, the spawner ends
    closed = []
    p2 = FakeProcs()
    p2.close = lambda: closed.append(True)
    s._procs = p2
    s._grow(None)
    assert closed and s._procs is None


class _FakeApp:
    name = "app"
    components = {}
    pages = []
    manifest = {"name": "app"}
