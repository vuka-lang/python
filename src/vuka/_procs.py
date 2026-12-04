"""Several worker processes, scheduled by the engine.

``vuka.run(processes=4)`` (``$VUKA_PROCESSES``, ``[server] processes``)
serves the app from four processes: the one ``python app.py`` started (the
*main* process) and three *worker processes*. The engine schedules every
call over all of them as Go's scheduler runs goroutines — one ready queue,
any free process takes the next call, a page's calls one at a time in
order whichever process answers each — so host-bound work (rendering a
page's state, a handler computing) runs on as many cores as there are
processes. The host holds no state between calls, so any process can
answer any page.

How the processes come about:

- right after the app loaded, before the main process starts any thread of
  its own, it forks a *spawner*: a single-threaded process that forks the
  worker processes (each from the app as loaded) and watches them. A
  worker process that dies is reaped and replaced, and the line saying so
  goes to stderr; the replacement serves the next connection the engine
  dials. Forking only from the single-threaded spawner keeps each worker
  process free of locks some other thread held at the fork;
- once the engine answered ``ready``, the main process asks it for N
  connections (the ``processes`` call). The engine dials the host socket
  N-1 more times; the main process accepts each connection and hands it
  over a socket (``SCM_RIGHTS``) to whichever worker process is idle, which
  sends its own ``ready`` and serves the engine's calls on its own thread
  pool until the connection ends, then waits for the next;
- Ctrl-C stops the engine with the protocol's ``stop`` (the worker
  processes ignore SIGINT); then the spawner terminates the worker
  processes and exits. The main process exiting in any way ends the
  spawner, which ends the worker processes.

Module-level state is per process: each process has its own copy of what
the app's modules hold, its own singleton services (a database pool per
process: N times the connections), its own threads (a thread started at
import runs in the main process only; a timer belongs in a cron, which the
engine runs once per tick on one process). What the engine holds is shared:
pages' state, the visitor's session, the page cache, ``vuka.publish``;
anything else shared belongs in the database.

``processes="auto"`` is one per core (one on a free-threaded build, whose
threads already run on every core). Under ``--dev`` the app runs as one
process (the dev loop reloads code in place, which only one process
sees), with a note; without ``os.fork`` and ``socket.send_fds`` (Windows),
likewise. An engine predating the ``processes`` call answers it
``unknown_method``: the app runs as one process, with a note.
"""

from __future__ import annotations

import os
import select
import signal
import socket
import sys
import threading
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ._errors import VukaError

#: The environment variable setting the process count, when ``vuka.run(processes=)`` doesn't.
PROCESSES_ENV = "VUKA_PROCESSES"
#: The config layer's environment variable for ``[server] processes``.
CONFIG_ENV = "SERVER_PROCESSES"

#: A worker process that died within this many seconds of starting is
#: replaced only after a pause, doubling up to :data:`MAX_PAUSE`.
CRASH_WINDOW = 1.0
MAX_PAUSE = 5.0
#: How long the worker processes have to exit once told, before they are killed.
TERM_TIMEOUT = 3.0


def supported() -> bool:
    """Whether this platform can run worker processes: fork and fd passing."""
    return hasattr(os, "fork") and hasattr(socket, "send_fds") and hasattr(socket, "AF_UNIX")


def free_threaded() -> bool:
    is_gil = getattr(sys, "_is_gil_enabled", None)
    return is_gil is not None and not is_gil()


def parse(value: Any, where: str) -> int | str:
    """A processes setting: a whole number ≥ 1, or ``"auto"``."""
    if isinstance(value, str):
        v = value.strip().lower()
        if v == "auto":
            return "auto"
        try:
            value = int(v)
        except ValueError:
            raise VukaError(f'{where}: processes is a whole number or "auto", not {value!r}') from None
    if isinstance(value, bool) or not isinstance(value, int):
        raise VukaError(f'{where}: processes is a whole number or "auto", not {value!r}')
    if value < 1:
        raise VukaError(f"{where}: at least one process")
    return value


def resolve(given: int | str | None) -> int | str | None:
    """The process count asked for: ``given``, else ``$VUKA_PROCESSES``; None
    when neither says (``[server] processes`` may, once the engine resolved it)."""
    if given is not None:
        return parse(given, f"vuka.run(processes={given!r})")
    raw = os.environ.get(PROCESSES_ENV, "").strip()
    if raw:
        return parse(raw, f"{PROCESSES_ENV}={raw}")
    return None


def count(value: int | str) -> int:
    """How many processes ``value`` is: ``"auto"`` one per core (one when free-threaded)."""
    if value == "auto":
        return 1 if free_threaded() else max(1, os.cpu_count() or 1)
    assert isinstance(value, int)
    return value


def configured(files: list[Path]) -> bool:
    """Whether the config may set ``[server] processes``: its environment
    variable, or a config file naming the key. A hint only — the engine
    resolves the value — for whether to start the spawner before ready."""
    if os.environ.get(CONFIG_ENV, "").strip():
        return True
    for f in files:
        try:
            with open(f, "rb") as fh:
                doc = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if _names_processes(doc):
            return True
    return False


def _names_processes(t: Any) -> bool:
    if not isinstance(t, dict):
        return False
    s = t.get("server")
    if isinstance(s, dict) and "processes" in s:
        return True
    return any(_names_processes(v) for v in t.values() if isinstance(v, dict))


#: Serves one connection the engine dialed, in a worker process, until it closes.
Serve = Callable[[socket.socket], None]


class Processes:
    """The main process's side: the spawner, and the connections handed to
    the worker processes it runs."""

    def __init__(self, serve: Serve):
        self._serve = serve
        #: the connections handed over: the main process sends, worker processes receive
        self._send, self._recv = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        #: a worker process's receipt of one (its token): only then does the main
        #: process close its copy — a connection closed while in flight can be
        #: closed by the kernel's collector of in-flight descriptors (macOS)
        self._ack_send, self._ack_recv = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._held: dict[bytes, socket.socket] = {}
        self._token = 0
        self._cmd_r, self._cmd_w = os.pipe()
        self.pid: int | None = None
        self.children = 0
        self._acceptor: threading.Thread | None = None
        self._accepting = threading.Event()

    def fork(self) -> Processes:
        """Fork the spawner; call before the main process starts threads."""
        pid = os.fork()
        if pid == 0:  # the spawner
            try:
                os.close(self._cmd_w)
                self._send.close()
                self._ack_recv.close()
                code = _Spawner(self._cmd_r, self._recv, self._ack_send, self._serve).run()
            except BaseException:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                code = 1
            finally:
                sys.stdout.flush()
                sys.stderr.flush()
            os._exit(code)
        self.pid = pid
        os.close(self._cmd_r)
        self._recv.close()
        self._ack_send.close()
        return self

    def run(self, children: int) -> None:
        """Have the spawner keep ``children`` worker processes."""
        if self.pid is None:
            return
        self.children = children
        os.write(self._cmd_w, f"{children}\n".encode())

    def accept(self, listener: socket.socket) -> None:
        """Hand every connection the engine dials on ``listener`` to a worker
        process, until :meth:`pause` (on its own thread)."""
        self.pause()
        self._accepting.set()
        t = threading.Thread(target=self._accept, args=(listener,), name="vuka-processes", daemon=True)
        self._acceptor = t
        t.start()

    def _accept(self, listener: socket.socket) -> None:
        while self._accepting.is_set():
            try:
                ready, _, _ = select.select([listener, self._ack_recv], [], [], 0.2)
            except (OSError, ValueError):
                return
            if self._ack_recv in ready:
                self._acked()
            if listener not in ready:
                continue
            try:
                sock, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self._token += 1
            token = self._token.to_bytes(8, "big")
            try:
                socket.send_fds(self._send, [token], [sock.fileno()])
            except OSError as e:
                print(f"vuka: handing a connection to a worker process: {e}", file=sys.stderr, flush=True)
                sock.close()
                continue
            self._held[token] = sock

    def _acked(self) -> None:
        """Close the copies of the connections worker processes received."""
        while True:
            try:
                token = self._ack_recv.recv(16, socket.MSG_DONTWAIT)
            except (BlockingIOError, OSError):
                return
            sock = self._held.pop(token, None)
            if sock is not None:
                sock.close()

    def pause(self) -> None:
        """Stop handing connections over (the engine is gone: the next one
        to dial is a new engine's first connection, the main process's)."""
        self._accepting.clear()
        t, self._acceptor = self._acceptor, None
        if t is not None:
            t.join()

    def close(self) -> None:
        """End the worker processes and the spawner, and wait for it."""
        self.pause()
        if self.pid is None:
            return
        try:
            os.close(self._cmd_w)  # the spawner reads its end
        except OSError:
            pass
        self._send.close()
        self._ack_recv.close()
        for sock in self._held.values():
            sock.close()
        self._held.clear()
        deadline = time.monotonic() + TERM_TIMEOUT + 2
        while time.monotonic() < deadline:
            try:
                pid, _ = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                break
            if pid:
                break
            time.sleep(0.02)
        else:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
        self.pid = None


class _Spawner:
    """The spawner process: keeps the worker processes the main process asks for."""

    def __init__(self, cmd: int, recv: socket.socket, ack: socket.socket, serve: Serve):
        self.cmd = cmd
        self.recv = recv
        self.ack = ack
        self.serve = serve
        self.want = 0
        #: pid → (slot, started)
        self.live: dict[int, tuple[int, float]] = {}
        #: slot → when it may be started again, and the pause after its next quick death
        self.wait_until: dict[int, float] = {}
        self.pause: dict[int, float] = {}
        self.stopping = False

    def run(self) -> int:
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is the main process's to act on
        signal.signal(signal.SIGTERM, self._term)
        buf = b""
        while not self.stopping:
            self._spawn()
            try:
                r, _, _ = select.select([self.cmd], [], [], 0.1)
            except InterruptedError:
                r = []
            if r:
                data = os.read(self.cmd, 64)
                if not data:  # the main process is gone, or closing us
                    break
                buf += data
                *lines, buf = buf.split(b"\n")
                for line in lines:
                    if line.strip():
                        self.want = int(line)
            self._reap()
        self._end()
        return 0

    def _term(self, signum: int, frame: Any) -> None:
        self.stopping = True

    def _spawn(self) -> None:
        busy = {slot for slot, _ in self.live.values()}
        now = time.monotonic()
        for slot in range(1, self.want + 1):
            if slot in busy or self.wait_until.get(slot, 0) > now:
                continue
            pid = os.fork()
            if pid == 0:
                code = 0
                try:
                    os.close(self.cmd)
                    signal.signal(signal.SIGTERM, signal.SIG_DFL)
                    _worker_loop(self.recv, self.ack, self.serve)
                except BaseException:  # noqa: BLE001
                    import traceback

                    traceback.print_exc()
                    code = 1
                finally:
                    sys.stdout.flush()
                    sys.stderr.flush()
                os._exit(code)
            self.live[pid] = (slot, now)

    def _reap(self) -> None:
        while self.live:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            slot, started = self.live.pop(pid, (0, 0.0))
            if self.stopping or not slot:
                continue
            ran = time.monotonic() - started
            pause = 0.0
            if ran < CRASH_WINDOW:
                pause = min(max(self.pause.get(slot, 0.0) * 2, 0.25), MAX_PAUSE)
            self.pause[slot] = pause
            self.wait_until[slot] = time.monotonic() + pause
            how = (
                f"signal {os.WTERMSIG(status)}"
                if os.WIFSIGNALED(status)
                else f"status {os.waitstatus_to_exitcode(status)}"
            )
            later = f" in {pause:.2f}s" if pause else ""
            print(
                f"vuka: worker process {pid} exited ({how}) after {ran:.1f}s; starting another{later}",
                file=sys.stderr,
                flush=True,
            )

    def _end(self) -> None:
        self.stopping = True
        for pid in self.live:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + TERM_TIMEOUT
        while self.live and time.monotonic() < deadline:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                time.sleep(0.02)
                continue
            self.live.pop(pid, None)
        for pid in self.live:
            try:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass


def _worker_loop(recv: socket.socket, ack: socket.socket, serve: Serve) -> None:
    """A worker process: serve each connection handed to it, one at a time."""
    while True:
        try:
            token, fds, _flags, _addr = socket.recv_fds(recv, 16, 4)
        except OSError:
            return
        if not fds:
            return
        try:
            ack.send(token)  # received: the main process may close its copy
        except OSError:
            pass
        for extra in fds[1:]:
            os.close(extra)
        sock = socket.socket(fileno=fds[0])
        sock.settimeout(None)
        serve(sock)


def worker_serve(
    app: Any, *, dev: bool, threads: int, threads_given: bool, error_message: Callable[[BaseException], str]
) -> Serve:
    """What a worker process runs per connection: the app's calls on its own
    :class:`~vuka._worker.Worker` (its own services, started once the first
    ``ready`` resolved the settings) and thread pool, as the main process
    serves its own connection."""
    from . import _run
    from . import config as _config
    from ._protocol import Connection
    from ._worker import CAPS, Worker

    state: dict[str, Any] = {"worker": None, "started": False}

    def serve(sock: socket.socket) -> None:
        worker = state["worker"]
        if worker is None:
            worker = state["worker"] = Worker(
                app.components,
                container=_run._container(app),
                dev=dev,
                guards=getattr(app, "guards", None),
                processors=getattr(app, "processors", None),
                crons=getattr(app, "crons", None),
                jobs=getattr(app, "jobs", None),
            )
        conn = Connection(
            sock, worker.handle, immediate=worker.immediate(), error_message=error_message, workers=threads
        ).start()
        worker.conn = conn

        def applied(res: Any, err: BaseException | None) -> None:
            if err is not None or not isinstance(res, dict):
                return
            _config.apply(res.get("config"))
            n = _config.server().get("workers")
            if not threads_given and isinstance(n, int) and not isinstance(n, bool) and n >= 1:
                conn.set_workers(n)

        try:
            caps = list(CAPS) + (app.caps() if hasattr(app, "caps") else [])
            pending = conn.send_request("ready", {"manifest": app.manifest, "caps": caps}, callback=applied)
            if not pending.done.wait(_run.READY_TIMEOUT) or pending.error is not None:
                if pending.error is not None and not conn.closed.is_set():
                    print(f"vuka: worker process {os.getpid()}: ready: {pending.error}", file=sys.stderr, flush=True)
                return
            res = pending.result if isinstance(pending.result, dict) else {}
            got = res.get("caps")
            conn.engine_caps = list(got) if isinstance(got, list) else []
            worker.resubscribe = "resubscribe" in conn.engine_caps
            worker.form_errors = "form_errors" in conn.engine_caps
            worker.push = "push" in conn.engine_caps
            worker.stream = "stream" in conn.engine_caps
            if not state["started"]:
                state["started"] = True
                worker.container.start()
            _run._set_conn(conn)
            conn.closed.wait()
        finally:
            if _run._live_conn is conn:
                _run._set_conn(None)
            conn.close()

    return serve
