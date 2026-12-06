"""``vuka.run()``: load the app, supervise the engine, serve its calls.

The SDK owns a unix socket and spawns ``vuka-engine`` with it; the engine
connects, the SDK sends ``ready`` with the manifest and serves the engine's
calls until Ctrl-C (or SIGTERM), when it sends ``stop`` and waits for the
engine to exit. An engine that dies on its own is restarted with backoff.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from . import _aio, _build, _css, _di, _islands, _procs
from . import config as _config
from ._app import App, load_app
from ._console import Console
from ._dev import DevLoop, Rebuild, describe, dev_requested
from ._errors import RemoteError, UserError, VukaError
from ._ir import CliCompiler
from ._live import to_json
from ._pool import DEFAULT_WORKERS, WORKERS_ENV, resolve_workers
from ._protocol import Connection, ConnectionClosed
from ._watch import INTERVAL
from ._worker import CAPS, Worker

ENGINE_ENV = "VUKA_ENGINE_BIN"
VUKA_ENV = "VUKA_BIN"

#: Restarts in a row before giving up; an engine up for HEALTHY seconds resets the count.
MAX_RESTARTS = 3
HEALTHY = 30.0
BACKOFF = (0.5, 1.0, 2.0)

#: How long the engine has to connect (it retries for 10s itself), answer ready and stop.
CONNECT_TIMEOUT = 15.0
READY_TIMEOUT = 35.0
STOP_TIMEOUT = 20.0

_live_conn: Connection | None = None
_conn_cond = threading.Condition()


def _set_conn(conn: Connection | None) -> None:
    global _live_conn
    with _conn_cond:
        _live_conn = conn
        _conn_cond.notify_all()


def _wait_conn(timeout: float) -> Connection | None:
    deadline = time.monotonic() + timeout
    with _conn_cond:
        while _live_conn is None or _live_conn.closed.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            _conn_cond.wait(left)
        return _live_conn


def publish(topic: str, data: Any = None, *, timeout: float = 10.0) -> None:
    """Broadcast ``data`` on ``topic`` to every page subscribed to it.

    Each subscribed page's ``info(self, topic, data)`` runs and the page
    re-renders. Callable from anywhere: a handler, a thread, a timer. It
    waits up to ``timeout`` seconds for the engine to be serving (so a
    thread started before ``vuka.run()`` works). From a handler (any
    worker thread) the publish is sent without waiting for the engine's
    reply: the broadcast's ``info`` for the publishing page's own session
    is ordered behind the running call, and the other workers may all be
    waiting the same way, so waiting could deadlock with any pool size.
    From an ``async def`` (the event loop's thread) it never waits either,
    not even for an engine: a plain call, sent at once (an error when no
    engine is serving at that moment, as between two engines of the dev
    loop), that blocks no coroutine.
    """
    if not isinstance(topic, str) or not topic:
        raise TypeError(f"vuka.publish: a topic is a non-empty string, not {topic!r}")
    params = {"topic": topic, "data": to_json(data, "vuka.publish data")}
    on_loop = _aio.on_loop_thread()
    conn = _wait_conn(0 if on_loop else timeout)  # the event loop never blocks waiting for an engine
    if conn is None:
        raise VukaError("vuka.publish: no engine is serving (publish while vuka.run() serves the app)")
    if on_loop or conn.on_worker_thread():
        conn.send_request("publish", params, callback=_log_publish_error(topic))
        return
    conn.call("publish", params, timeout=timeout)


def _log_publish_error(topic: str):
    def done(_result: Any, err: BaseException | None) -> None:
        if err is not None:
            print(f"vuka: publish {topic!r}: {err}", file=sys.stderr)

    return done


#: Where a platform wheel puts the engine and the compiler (scripts/build_wheels.py).
BUNDLED = Path(__file__).resolve().parent / "_bin"

_EXE = ".exe" if os.name == "nt" else ""

#: The platforms with a wheel on PyPI (scripts/build_wheels.py PLATFORMS).
WHEEL_PLATFORMS = "macOS arm64 and x86_64, Linux x86_64 and arm64, Windows amd64"

#: Each binary's Go package, for ``go install`` without a platform wheel.
GO_PACKAGES = {
    "vuka-engine": "github.com/vuka-lang/web/v2/cmd/vuka-engine",
    "vuka": "github.com/vuka-lang/vuka/cmd/vuka/v2",
}

#: Each binary's pinned release (scripts/gopins/go.mod); the two may differ.
GO_RELEASE = {
    "vuka-engine": "v2.28.2",
    "vuka": "v2.28.2",
}


def _executable(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def _is_shim(p: Path | str) -> bool:
    """One of this package's own installed commands (``vuka._cli``), which
    exec whatever this lookup finds: never the binary itself."""
    try:
        with open(p, "rb") as f:
            head = f.read(4096)
            if b"vuka._cli" in head:
                return True
            f.seek(0, os.SEEK_END)
            size = f.tell()
            if size <= 4096:
                return False
            f.seek(max(size - 4096, 4096))  # a Windows launcher keeps the entry at the end
            return b"vuka._cli" in f.read(4096)
    except OSError:
        return False


def _binary(env: str, given: str | None, what: str) -> str:
    """The binary ``what``: ``env``, else the wheel's own, else PATH, else the Go bin dirs.

    The package's own installed commands (the ``vuka`` / ``vuka-engine``
    shims pip puts on PATH, :mod:`vuka._cli`) are skipped: they are this
    very lookup as a command, not the binary.
    """
    path = given or os.environ.get(env)
    if path:
        resolved = shutil.which(path) if os.sep not in path else path
        if not resolved or not os.path.isfile(resolved) or not os.access(resolved, os.X_OK):
            raise VukaError(f"{env}={path}: not an executable file")
        return resolved
    bundled = BUNDLED / (what + _EXE)
    if _executable(bundled):
        return str(bundled)
    for d in os.environ.get("PATH", os.defpath).split(os.pathsep):
        p = Path(d or os.curdir) / (what + _EXE)
        if _executable(p) and not _is_shim(p):
            return str(p)
    for d in _go_bins():
        p = d / (what + _EXE)
        if _executable(p) and not _is_shim(p):
            return str(p)
    raise VukaError(
        f"{what} not found in this install, on PATH or in {' or '.join(str(d) for d in _go_bins())}: "
        f"this install bundles no binaries (a source build such as the sdist or pip install -e, or a "
        f"platform without a wheel). Install a platform wheel ({WHEEL_PLATFORMS}: pip install vuka), "
        f"or go install {GO_PACKAGES[what]}@{GO_RELEASE[what]}, or point {env} at the binary"
    )


def _binary_or_exit(env: str, what: str) -> str:
    """:func:`_binary`, or the problem printed and exit status 1."""
    try:
        return _binary(env, None, what)
    except VukaError as e:
        print(f"vuka: {e}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None


def _go_bins() -> list[Path]:
    """Where ``go install`` puts binaries: $GOBIN, else $GOPATH/bin, else ~/go/bin."""
    gobin = os.environ.get("GOBIN")
    if gobin:
        return [Path(gobin)]
    gopath = os.environ.get("GOPATH")
    first = gopath.split(os.pathsep)[0] if gopath else "~/go"
    return [Path(first).expanduser() / "bin"]


def _app_dir() -> Path:
    main = sys.modules.get("__main__")
    f = getattr(main, "__file__", None)
    return Path(f).resolve().parent if f else Path.cwd()


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in ("1", "true", "yes", "on")


#: The dev loop's environment: the live-page key every engine of a session
#: signs tokens with, so a page rendered by one engine rejoins the next.
LIVE_KEY_ENV = "VUKA_DEV_LIVE_KEY"
#: The address a dev session pinned (a ``:0`` port, once bound), kept across a restart of the process.
_PINNED_ADDR_ENV = "_VUKA_DEV_ADDR"


#: Set by the dev loop when it trial-runs an edited app.py: run() exits at once,
#: so only the script's imports and top-level code are checked.
CHECK_ENV = "VUKA_DEV_CHECK"


def run(
    pages: str | os.PathLike[str] = "pages",
    *,
    addr: str | None = None,
    dev: bool | None = None,
    name: str | None = None,
    workers: int | None = None,
    processes: int | str | None = None,
) -> None:
    """Serve the app: every page under ``pages/`` (beside the script), live.

    ``addr`` is where the engine listens (``$VUKA_ADDR``, else the engine's
    default ``:$PORT`` or ``:8080``); ``dev`` turns on development — the
    engine's development behaviours and the dev loop, which rebuilds the
    app as its files change (``--dev`` on the command line, or
    ``$VUKA_DEV``); ``name`` is the app's name, the page title (default:
    the script's folder name); ``workers`` is how many threads run the
    page calls (``$VUKA_WORKERS``, default ``min(8, cpu count)``): calls of
    one session run one at a time in arrival order, calls of different
    sessions side by side; ``processes`` is how many processes serve the
    app's calls (``$VUKA_PROCESSES``, default 1; ``"auto"``: one per core),
    which the engine schedules as one pool — module-level state, singleton
    services and threads are then per process (see :mod:`vuka._procs`).
    Startup problems print with their file and line and exit with status 1
    (in development the app waits for a fix instead); Ctrl-C stops the
    engine and returns.

    Without ``addr``, ``workers`` and ``processes`` (and ``$VUKA_ADDR``,
    ``$VUKA_WORKERS``, ``$VUKA_PROCESSES``), ``[server]`` of the app's
    ``vuka.toml`` sets them, through the same layers as any setting
    (``SERVER_ADDR``, ``SERVER_WORKERS``, ``SERVER_PROCESSES``; see
    :mod:`vuka.config`). ``python app.py --config-dump`` prints every
    setting, its value and where it came from, and exits.
    """
    if os.environ.get(CHECK_ENV) == "1":
        # the dev loop's trial run of an edited app.py: it imported cleanly
        raise SystemExit(0)
    base = _app_dir()
    pages_dir = Path(pages)
    if not pages_dir.is_absolute():
        pages_dir = base / pages_dir
    if dev is None:
        dev = dev_requested() or _truthy(os.environ.get("VUKA_DEV"))
    addr = addr or os.environ.get("VUKA_ADDR") or None
    workers_given = workers is not None or bool(os.environ.get(WORKERS_ENV, "").strip())
    if dev:
        addr = os.environ.get(_PINNED_ADDR_ENV) or addr
        if len(os.environ.get(LIVE_KEY_ENV, "")) < 32:
            os.environ[LIVE_KEY_ENV] = secrets.token_hex(32)  # the engines inherit it
    name = name or base.name or "app"
    if _build.requested():
        _build.main(base, pages_dir, name, _binary_or_exit(VUKA_ENV, "vuka"))
        return
    try:
        n_workers = resolve_workers(workers)
        asked = _procs.resolve(processes)
        engine = _binary(ENGINE_ENV, None, "vuka-engine")
        prebuilt = None if dev else _build.prebuilt(base, pages_dir)
    except VukaError as e:
        print(f"vuka: {e}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    console = Console(dev=dev)
    islands = None
    islands_manifest: dict[str, str] | None = None
    if prebuilt is not None:
        compiler: Any = prebuilt
        css = None
        if prebuilt.islands is not None:
            islands_manifest = {"dir": str(prebuilt.islands)}
    else:
        vuka_bin = _binary_or_exit(VUKA_ENV, "vuka")
        islands = _islands.Islands.of(pages_dir, base, vuka_bin, dev=dev)
        compiler = CliCompiler(vuka_bin, islands=islands.source if islands is not None else None)
        css = _css.Stylesheet.of(base, pages_dir, vuka_bin, minify=not dev)
    if _config.dump_requested():
        raise SystemExit(_dump_config(pages_dir, base, compiler, name, engine))
    loop = (
        DevLoop(pages_dir, base, compiler, name, main_file=_main_file(), console=console, css=css, islands=islands)
        if dev
        else None
    )
    if loop is not None:
        loop.build_css(announce=True)  # a failure prints; the next good build is linked as it lands
        loop.build_islands(announce=True)  # likewise: the engine serves the next good build as it lands
    else:
        try:
            if css is not None:
                with console.stage("building", "css"):
                    css.build()
            if islands is not None:
                with console.stage("building", "islands"):
                    islands.build()
        except VukaError as e:
            print(f"vuka: {e}", file=sys.stderr, flush=True)
            raise SystemExit(1) from None
    try:
        verb = "loading" if prebuilt is not None else "compiling"
        with console.compiling(pages_dir, compiler, verb) as counted:
            sheet = prebuilt.css if prebuilt is not None else css.output if css is not None else None
            app = load_app(
                pages_dir,
                counted,
                name,
                css=sheet,
                islands=islands.manifest() if islands is not None else islands_manifest,
                project=base,
            )
    except Exception as e:
        if loop is None:
            if not isinstance(e, VukaError):
                raise
            print(f"vuka: {e}", file=sys.stderr, flush=True)
            raise SystemExit(1) from None
        loop.console.error(describe(e))
        try:
            r = loop.until_fixed()
        except KeyboardInterrupt:
            print("vuka: stopped", flush=True)
            return
        if r.restart:
            _reexec()
        assert r.app is not None
        app = r.app
    sup = Supervisor(
        app, engine, addr=addr, dev=dev, loop=loop, workers=n_workers, console=console, workers_given=workers_given
    )
    sup.processes = asked
    sup.processes_hint = asked is None and _procs.configured(_config.files(base))
    code = sup.run()
    if code == REEXEC:
        if sup.pinned:
            os.environ[_PINNED_ADDR_ENV] = sup.pinned
        _reexec()
    if code:
        raise SystemExit(code)


def _main_file() -> Path | None:
    f = getattr(sys.modules.get("__main__"), "__file__", None)
    return Path(f).resolve() if f else None


def _dump_config(pages_dir: Path, base: Path, compiler: CliCompiler, name: str, engine: str) -> int:
    """``--config-dump``: the engine resolves the app's settings, prints each
    with its value, layer and source (a Go app's dump), and exits; its status."""
    try:
        app = load_app(pages_dir, compiler, name, project=base)
    except VukaError as e:
        print(f"vuka: {e}", file=sys.stderr, flush=True)
        return 1
    manifest = dict(app.manifest)
    manifest.update(_config.manifest_part(base, force=True))
    short = not _use_tcp() and len(tempfile.gettempdir()) > 60  # sun_path is ~104 bytes on macOS
    tmp = Path(tempfile.mkdtemp(prefix="vk", dir="/tmp" if short else None))
    transport = Transport(tmp)
    listener = transport.listen()
    try:
        proc = subprocess.Popen([engine, *transport.args(), *_config_args(), "--config-dump"], env=transport.env())
        try:
            sock = _accept(listener, proc, transport)
            conn = Connection(sock, None).start()
            conn.send_request("ready", {"manifest": manifest, "caps": ["config"]})
            try:
                return proc.wait(timeout=READY_TIMEOUT)
            finally:
                conn.close()
        finally:
            _kill_proc(proc)
    finally:
        listener.close()
        shutil.rmtree(tmp, ignore_errors=True)


def _config_args() -> list[str]:
    """The engine's ``--config``: the file the script was started with."""
    f = _config.explicit_file()
    return ["--config", f] if f else []


#: The engine's copy of the TCP transport's per-run token travels in its
#: environment — never on the command line, which any local process can list.
TOKEN_ENV = "VUKA_HOST_TOKEN"
#: Forces the transport: "tcp" or "unix" (tests; the default is unix
#: wherever CPython offers it, else TCP — Windows).
TRANSPORT_ENV = "VUKA_HOST_TRANSPORT"
#: How long a TCP connection has to say hello, and the largest hello frame
#: an unauthenticated peer may send.
HELLO_TIMEOUT = 5.0
HELLO_MAX = 4096


def _use_tcp() -> bool:
    forced = os.environ.get(TRANSPORT_ENV, "").strip().lower()
    if forced == "tcp":
        return True
    if forced == "unix":
        return False
    return not hasattr(socket, "AF_UNIX")


class Transport:
    """Where the host listens and how the engine reaches it.

    Unix (the default wherever ``socket.AF_UNIX`` exists): the socket's
    path travels as ``--host-sock``, and the private temp directory is the
    guard, as ever. TCP (Windows, whose CPython has no ``AF_UNIX``): the
    host binds ``127.0.0.1:0``, mints a fresh 256-bit token for the run,
    hands it to the engine in its environment alone, and trusts a
    connection only once its first frame is the request ``hello`` carrying
    that token — compared constant-time, before ``ready`` or the manifest
    travel. A connection that says anything else is closed and the host
    keeps accepting, so a stray local connection can't take the engine's
    place or wedge the run.
    """

    def __init__(self, tmp: Path):
        self.tcp = _use_tcp()
        self.token = secrets.token_hex(32) if self.tcp else None
        self.path: Path | None = None if self.tcp else tmp / "host.sock"
        self.addr: str | None = None

    def listen(self) -> socket.socket:
        """The host's listener, bound: the engine's ``--host-sock``/``--host-tcp``."""
        if self.tcp:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: nobody rebinds the port out from under the engine
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", 0))
            host, port = listener.getsockname()[:2]
            self.addr = f"{host}:{port}"
        else:
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(self.path))
        listener.listen(1)
        listener.settimeout(0.2)
        return listener

    def args(self) -> list[str]:
        """The engine's transport flag."""
        if self.tcp:
            assert self.addr is not None, "args() before listen()"
            return ["--host-tcp", self.addr]
        return ["--host-sock", str(self.path)]

    def env(self) -> dict[str, str] | None:
        """``Popen``'s env: the run's token added, for the engine alone."""
        if not self.tcp:
            return None
        assert self.token is not None
        return {**os.environ, TOKEN_ENV: self.token}

    def authenticate(self, sock: socket.socket) -> bool:
        """Whether the accepted connection is the engine's: on TCP, its
        first frame is ``hello`` with the run's token, answered ``{}``."""
        if not self.tcp:
            return True
        assert self.token is not None
        try:
            sock.settimeout(HELLO_TIMEOUT)
            head = _recv_exact(sock, 4)
            if head is None:
                return False
            (n,) = struct.unpack(">I", head)
            if n > HELLO_MAX:
                return False
            body = _recv_exact(sock, n)
            if body is None:
                return False
            frame = json.loads(body)
            if not isinstance(frame, dict) or frame.get("method") != "hello":
                return False
            params = frame.get("params")
            token = params.get("token") if isinstance(params, dict) else None
            if not isinstance(token, str) or not hmac.compare_digest(token, self.token):
                return False
            reply = json.dumps({"id": frame.get("id", 0), "r": {}}).encode()
            sock.sendall(struct.pack(">I", len(reply)) + reply)
        except (OSError, ValueError):
            return False
        sock.settimeout(None)
        return True


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def _accept(listener: socket.socket, proc: subprocess.Popen[bytes], transport: Transport) -> socket.socket:
    """The engine's connection to the host socket."""
    deadline = time.monotonic() + CONNECT_TIMEOUT
    while True:
        sock = None
        try:
            sock, _ = listener.accept()
        except TimeoutError:
            pass
        if sock is not None:
            if transport.authenticate(sock):
                sock.settimeout(None)
                return sock
            sock.close()  # a stray local connection: keep accepting
        if proc.poll() is not None:
            raise VukaError(f"the engine exited ({proc.returncode}) before connecting to the host socket")
        if time.monotonic() > deadline:
            raise VukaError(f"the engine didn't connect to the host socket in {CONNECT_TIMEOUT:.0f}s")


def _reexec() -> None:
    """Start the process again, as it was started: the dev loop's answer to an edited script."""
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, list(sys.orig_argv))


#: Supervisor.run's return when the process must start again.
REEXEC = -1


class _Reexec(Exception):
    """The dev loop rebuilt an edited script: the process starts again."""


class Supervisor:
    """Runs the engine for an app: spawn, ready, restart, stop.

    With a dev loop, it also polls the loop between looks at the engine and
    swaps a rebuilt app in (see :meth:`_swap`).
    """

    def __init__(
        self,
        app: App,
        engine: str,
        *,
        addr: str | None,
        dev: bool,
        loop: DevLoop | None = None,
        workers: int = DEFAULT_WORKERS,
        console: Console | None = None,
        workers_given: bool = True,
    ):
        self.console = console or Console(dev=dev)
        #: whether ``workers`` was chosen (an argument, $VUKA_WORKERS): else [server] workers sets it
        self.workers_given = workers_given
        self.app = app
        self.engine = engine
        self.addr = addr
        self.dev = dev
        self.loop = loop
        self.workers = workers
        self.worker = Worker(
            app.components,
            container=_container(app),
            dev=dev,
            guards=getattr(app, "guards", None),
            processors=getattr(app, "processors", None),
            crons=getattr(app, "crons", None),
            jobs=getattr(app, "jobs", None),
        )
        self.proc: subprocess.Popen[bytes] | None = None
        #: the run's transport (set by :meth:`_serve`): the unix socket, or loopback TCP + token
        self.transport: Transport | None = None
        self.conn: Connection | None = None
        #: the address a ``:0`` port bound, reused by every later engine
        self.pinned: str | None = None
        self._tmp: Path | None = None
        self._gen = 0
        self._services_started = False
        #: the processes asked for (vuka.run, $VUKA_PROCESSES); None: [server] processes, else 1
        self.processes: int | str | None = None
        #: whether the config may ask for processes: the spawner is forked in case
        self.processes_hint = False
        self._procs: _procs.Processes | None = None

    def _error_message(self, e: BaseException) -> str:
        # what the engine shows the page for a raising handler: the exception
        # in development, nothing about the code otherwise (the traceback is
        # on stderr either way, or a user error's line)
        if not self.dev:
            return "internal error"
        if isinstance(e, UserError):
            return e.message  # the line the console printed: located, no exception type
        return f"{type(e).__name__}: {e}"

    def run(self) -> int:
        """Serve until stopped; the services are torn down on the way out,
        whatever the way (stop, a fatal error, the dev loop's restart)."""
        try:
            return self._serve()
        finally:
            self.worker.container.close()

    def _serve(self) -> int:
        self._procs = self._spawner()  # before this process starts a thread
        tmp = Path(tempfile.mkdtemp(prefix="vk"))
        transport = Transport(tmp)
        if transport.path is not None and len(str(transport.path)) > 100:  # sun_path is ~104 bytes on macOS
            tmp.rmdir()
            tmp = Path(tempfile.mkdtemp(prefix="vk", dir="/tmp"))
            transport = Transport(tmp)
        self._tmp = tmp
        self.transport = transport

        listener = transport.listen()
        old_signals = _signals_as_interrupt()
        restarts = 0
        try:
            while True:
                started = time.monotonic()
                with self.console.heartbeat("starting", "engine"):
                    served = self._start(listener)
                if not self._services_started:
                    # eager singletons, once the app's settings are resolved (vuka.config)
                    self._services_started = True
                    try:
                        self.worker.container.start()
                    except BaseException:
                        self._stop()
                        raise
                self.console.serving(self.app.name, served, len(self.app.pages))
                self._grow(listener)
                rc = self._wait(listener)
                _set_conn(None)
                if self._procs is not None:
                    self._procs.pause()  # the next engine's first connection is this process's
                if time.monotonic() - started > HEALTHY:
                    restarts = 0
                if restarts >= MAX_RESTARTS:
                    print(
                        f"vuka: the engine exited ({rc}) {restarts + 1} times in a row; giving up",
                        file=sys.stderr,
                        flush=True,
                    )
                    return 1
                delay = BACKOFF[min(restarts, len(BACKOFF) - 1)]
                restarts += 1
                print(
                    f"vuka: the engine exited unexpectedly ({rc}); restarting in {delay}s", file=sys.stderr, flush=True
                )
                time.sleep(delay)
        except _Reexec as e:
            self._stop()
            print(f"vuka: {e}; restarting the process", flush=True)
            return REEXEC
        except _Refused as e:
            self._kill()
            if self.loop is None:
                print(f"vuka: {e}", file=sys.stderr, flush=True)
                return 1
            # development: the settings (or the app) are fixed by a save
            self.loop.console.error(f"vuka: {e}")
            self.loop.wait_change()
            return REEXEC
        except KeyboardInterrupt:
            self._stop()
            print("vuka: stopped", flush=True)
            return 0
        except VukaError as e:
            self._kill()
            print(f"vuka: {e}", file=sys.stderr, flush=True)
            return 1
        finally:
            _set_conn(None)
            if self._procs is not None:
                self._procs.close()
            for s, old in old_signals.items():
                signal.signal(s, old)
            listener.close()
            for p in tmp.iterdir():
                try:
                    p.unlink()
                except OSError:
                    pass
            try:
                tmp.rmdir()
            except OSError:
                pass

    def _spawner(self) -> _procs.Processes | None:
        """The worker processes' spawner, forked now when the app may run as
        several processes (asked for, or the config may ask): None otherwise,
        and under --dev or where processes can't be forked (with a note)."""
        asked = self.processes
        if asked is None and not self.processes_hint:
            return None
        if asked is not None and _procs.count(asked) <= 1:
            return None
        if self.dev:
            if asked is not None:
                print(
                    f"vuka: processes={asked} runs as one process under --dev (the dev loop reloads code in place)",
                    file=sys.stderr,
                    flush=True,
                )
            self.processes_hint = False
            self.processes = None
            return None
        if not _procs.supported() or _use_tcp():
            why = "the unix-socket transport" if _procs.supported() else "os.fork and socket.send_fds"
            print(
                f"vuka: several processes need {why}: serving from one",
                file=sys.stderr,
                flush=True,
            )
            self.processes_hint = False
            self.processes = None
            return None
        serve = _procs.worker_serve(
            self.app,
            dev=self.dev,
            threads=self.workers,
            threads_given=self.workers_given,
            error_message=self._error_message,
        )
        return _procs.Processes(serve).fork()

    def _grow(self, listener: socket.socket) -> None:
        """Once the engine is ready: the worker processes running and the
        engine asked for their connections (the processes call)."""
        if self._procs is None or self.conn is None:
            return
        asked = self.processes
        if asked is None:
            raw = _config.server().get("processes")
            try:
                asked = _procs.parse(raw, "[server] processes") if raw is not None else 1
            except VukaError as e:
                print(f"vuka: {e}; serving from one process", file=sys.stderr, flush=True)
                asked = 1
        n = _procs.count(asked)
        if n <= 1:
            self._procs.close()
            self._procs = None
            return
        self._procs.run(n - 1)
        self._procs.accept(listener)
        try:
            self.conn.call("processes", {"count": n, "concurrency": self.workers}, timeout=READY_TIMEOUT)
        except RemoteError as e:
            if e.code != "unknown_method":
                raise VukaError(f"processes: {e.message}") from None
            print(
                "vuka: this engine predates serving from several processes: serving from one",
                file=sys.stderr,
                flush=True,
            )
            self._procs.close()
            self._procs = None
            return
        self.console.say(f"vuka: serving from {n} processes")

    def _write_manifest(self, app: App) -> Path:
        """The app's manifest in a file of its own: an engine reads the one it was started with."""
        assert self._tmp is not None
        self._gen += 1
        path = self._tmp / f"manifest-{self._gen}.json"
        path.write_text(json.dumps(app.manifest), encoding="utf-8")
        return path

    def _start(self, listener: socket.socket) -> str:
        self.proc, sock = self._spawn(listener, self._write_manifest(self.app))
        return self._ready(sock)

    def _spawn(self, listener: socket.socket, manifest_path: Path) -> tuple[subprocess.Popen[bytes], socket.socket]:
        """An engine started and connected to the host socket, not yet ready."""
        assert self.transport is not None
        args = [self.engine, *self.transport.args(), "--manifest", str(manifest_path), *_config_args()]
        if self.addr:
            args += ["--addr", self.addr]
        if self.dev:
            args.append("--dev")
        # its own session: Ctrl-C reaches the SDK alone, which stops the engine
        # with the protocol's stop (unmounts and all) instead of a signal race
        proc = subprocess.Popen(args, start_new_session=True, env=self.transport.env(), **self.console.engine_stdio())
        self.console.follow(proc)
        try:
            deadline = time.monotonic() + CONNECT_TIMEOUT
            while True:
                sock = None
                try:
                    sock, _ = listener.accept()
                except TimeoutError:
                    pass
                if sock is not None:
                    if self.transport.authenticate(sock):
                        break
                    sock.close()  # a stray local connection: keep accepting
                if proc.poll() is not None:
                    raise VukaError(f"the engine exited ({proc.returncode}) before connecting to the host socket")
                if time.monotonic() > deadline:
                    raise VukaError(f"the engine didn't connect to the host socket in {CONNECT_TIMEOUT:.0f}s")
        except BaseException:
            if self.proc is not proc:
                _kill_proc(proc)
            raise
        sock.settimeout(None)
        return proc, sock

    def _ready(self, sock: socket.socket) -> str:
        """``ready`` with the app's manifest on a connected engine: the address it serves."""
        self.conn = Connection(
            sock,
            self.worker.handle,
            immediate=self.worker.immediate(),  # unmount, stream_cancel: answered off the workers
            error_message=self._error_message,
            user_error=self.console.user_error,
            workers=self.workers,
        ).start()
        self.worker.conn = self.conn
        try:
            # guards and layouts are declared only by an app using them, so an
            # app without either works with an engine predating them
            caps = list(CAPS) + (self.app.caps() if hasattr(self.app, "caps") else [])
            conn = self.conn
            # the settings and [server] workers apply on the reader thread,
            # before it reads the engine's first call
            pending = conn.send_request(
                "ready", {"manifest": self.app.manifest, "caps": caps}, callback=self._on_ready(conn)
            )
            if not pending.done.wait(READY_TIMEOUT):
                raise TimeoutError(f"ready: no reply from the engine in {READY_TIMEOUT}s")
            if pending.error is not None:
                raise pending.error
            res = pending.result
        except RemoteError as e:
            raise _Refused(f"the engine refused the app ({e.code}): {e.message}") from None
        except Exception as e:  # noqa: BLE001
            raise VukaError(f"ready: {e}") from None
        addr = res.get("addr") if isinstance(res, dict) else None
        if not isinstance(addr, str) or ":" not in addr:
            raise VukaError(f"ready: the engine's reply has no addr: {res!r}")
        # an engine predating caps lists none: replies then carry no topics
        caps = res.get("caps")
        self.conn.engine_caps = list(caps) if isinstance(caps, list) else []  # vuka.cache.purge reads them
        self.worker.resubscribe = isinstance(caps, list) and "resubscribe" in caps
        self.worker.form_errors = isinstance(caps, list) and "form_errors" in caps
        self.worker.push = isinstance(caps, list) and "push" in caps
        self.worker.stream = isinstance(caps, list) and "stream" in caps
        asked = self.addr or _config.server().get("addr")
        if isinstance(asked, str) and asked.rsplit(":", 1)[-1] == "0":
            # a free port, once bound, is the app's: a restarted engine binds it again
            self.addr = self.pinned = addr
        _set_conn(self.conn)
        return addr

    def _on_ready(self, conn: Connection):
        def applied(res: Any, err: BaseException | None) -> None:
            if err is not None or not isinstance(res, dict):
                return
            _config.apply(res.get("config"))
            n = _config.server().get("workers")
            if not self.workers_given and isinstance(n, int) and not isinstance(n, bool) and n >= 1:
                conn.set_workers(n)
                self.workers = n

        return applied

    def _check_config(self, listener: socket.socket, app: App) -> str | None:
        """The rebuilt app's settings resolved by a throwaway engine (its
        --config-dump), while the running one serves: None when they resolve,
        else the errors."""
        assert self.transport is not None
        args = [self.engine, *self.transport.args(), *_config_args(), "--config-dump"]
        proc = subprocess.Popen(
            args,
            start_new_session=True,
            env=self.transport.env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            conn = Connection(_accept(listener, proc, self.transport), None).start()
            conn.send_request("ready", {"manifest": app.manifest, "caps": ["config"]})
            try:
                _, err = proc.communicate(timeout=READY_TIMEOUT)
            finally:
                conn.close()
        except (VukaError, subprocess.TimeoutExpired) as e:
            return str(e)
        finally:
            _kill_proc(proc)
        if proc.returncode == 0:
            return None
        return (
            "\n".join(line for line in (err or "").splitlines() if line.strip())
            or f"the engine exited ({proc.returncode})"
        )

    def _wait(self, listener: socket.socket) -> int:
        assert self.proc is not None
        while True:
            try:
                return self.proc.wait(timeout=INTERVAL if self.loop else 0.5)
            except subprocess.TimeoutExpired:
                pass
            if self.loop is not None:
                self._tick(listener)

    def _tick(self, listener: socket.socket) -> None:
        """One look of the dev loop; a good rebuild swaps in."""
        assert self.loop is not None
        r = self.loop.poll(self.app)
        if r is None or r.app is None:
            return
        if r.restart:
            raise _Reexec(f"{', '.join(r.files)} changed")
        if r.engine:
            try:
                self._swap(r, listener)
            except _SwapFailed as e:
                self.loop.console.error(f"vuka: {e}")
                return
        else:
            # the same manifest: the engine keeps serving, the worker takes the new
            # classes (one assignment: a call running now finishes with the class it
            # looked up, every later one looks up the new)
            self.app = r.app
            container = _container(r.app, previous=self.worker.container)
            self.worker.components, self.worker.container = r.app.components, container
            self.worker.guards = getattr(r.app, "guards", {})
            self.worker.processors = getattr(r.app, "processors", {})
            self.worker.crons = getattr(r.app, "crons", {})
            self.worker.jobs = getattr(r.app, "jobs", {})
            container.start()
        self.loop.reloaded(r)

    def _swap(self, r: Rebuild, listener: socket.socket) -> None:
        """Serve a rebuilt app whose manifest changed: restart the engine with it.

        The engine binds its address only when ``ready`` arrives, and two
        engines can't hold it at once, so the hand-off is as close as the
        protocol allows: the new engine starts and connects while the old
        one serves; then the old one stops (its live pages close; they
        rejoin the new one, which mounts them again) and the new one gets
        ``ready``. The gap is the old engine's stop plus the new one's
        ``ready``.
        """
        assert r.app is not None
        configured = getattr(r, "config", False) or self.app.manifest.get("config") != r.app.manifest.get("config")
        if configured and "config" in r.app.manifest:
            # settings that don't resolve keep the running build serving
            problems = self._check_config(listener, r.app)
            if problems is not None:
                raise _SwapFailed(f"{problems}\nvuka: the previous build keeps serving")
        try:
            proc, sock = self._spawn(listener, self._write_manifest(r.app))
        except VukaError as e:
            raise _SwapFailed(f"{e}; the previous build keeps serving") from None
        old_proc, old_conn = self.proc, self.conn
        # from here, an interrupt stops the new engine (not yet ready: terminated)
        self.proc, self.conn = proc, None
        _set_conn(None)
        with self.console.stage("restarting", "engine", note="manifest changed"):  # the gap: stop to ready
            try:
                _stop_engine(old_proc, old_conn)
            except KeyboardInterrupt:
                sock.close()
                raise
            self.app = r.app
            old = self.worker.container
            if configured:
                old.close()  # services built from the old settings go: built afresh on first use
            self.worker = Worker(
                r.app.components,
                container=_container(r.app, previous=None if configured else old),
                dev=self.dev,
                guards=getattr(r.app, "guards", None),
                processors=getattr(r.app, "processors", None),
                crons=getattr(r.app, "crons", None),
                jobs=getattr(r.app, "jobs", None),
            )
            self._ready(sock)
            self.worker.container.start()

    def _stop(self) -> None:
        """stop, then wait for the engine; a second Ctrl-C kills it."""
        try:
            _stop_engine(self.proc, self.conn)
        except KeyboardInterrupt:
            self._kill()

    def _kill(self) -> None:
        if self.conn is not None:
            self.conn.close()
        if self.proc is not None:
            _kill_proc(self.proc)


def _container(app: App, previous: _di.Container | None = None) -> _di.Container:
    """The app's services; a rebuilt app's container keeps the values its
    providers still build the same way and tears the others down."""
    return _di.Container(getattr(app, "graph", None) or _di.Graph.build(app.components), previous=previous)


class _Refused(VukaError):
    """The engine refused ready: the app's manifest or its settings."""


class _SwapFailed(Exception):
    """The new engine didn't start; the old one still serves."""


def _stop_engine(proc: subprocess.Popen[bytes] | None, conn: Connection | None) -> None:
    """The protocol's stop, then wait for the engine to exit (killed after 10s)."""
    try:
        if conn is not None and not conn.closed.is_set():
            try:
                conn.call("stop", {}, timeout=STOP_TIMEOUT)
            except (ConnectionClosed, ConnectionError) as e:
                # the engine closed the socket on its way out before its reply
                # reached us: it stopped all the same, its exit is waited for below
                logging.getLogger("vuka").debug("stop: %s; taken as the engine stopping", e)
            except Exception as e:  # noqa: BLE001
                print(f"vuka: stop: {e}", file=sys.stderr, flush=True)
        if proc is not None and proc.poll() is None:
            if conn is None:
                proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    finally:
        if conn is not None:
            conn.close()


def _kill_proc(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        proc.kill()
        proc.wait()


def _signals_as_interrupt() -> dict[int, Any]:
    """SIGINT and SIGTERM raise KeyboardInterrupt while the app serves.

    SIGINT is set explicitly too: a shell starting ``python app.py &``
    leaves it ignored, and a server should still stop on it.
    """
    if threading.current_thread() is not threading.main_thread():
        return {}

    def on_signal(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    return {s: signal.signal(s, on_signal) for s in (signal.SIGINT, signal.SIGTERM)}
