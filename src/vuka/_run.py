"""``vuka.run()``: load the app, supervise the engine, serve its calls.

The SDK owns a unix socket and spawns ``vuka-engine`` with it; the engine
connects, the SDK sends ``ready`` with the manifest and serves the engine's
calls until Ctrl-C (or SIGTERM), when it sends ``stop`` and waits for the
engine to exit. An engine that dies on its own is restarted with backoff.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from ._app import App, load_app
from ._errors import RemoteError, VukaError
from ._ir import CliCompiler
from ._live import to_json
from ._protocol import Connection
from ._worker import Worker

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
    thread started before ``vuka.run()`` works). From an event handler the
    publish is sent without waiting for the engine's reply, since the
    engine may need this same worker to answer the broadcast's ``info``.
    """
    if not isinstance(topic, str) or not topic:
        raise TypeError(f"vuka.publish: a topic is a non-empty string, not {topic!r}")
    params = {"topic": topic, "data": to_json(data, "vuka.publish data")}
    conn = _wait_conn(timeout)
    if conn is None:
        raise VukaError("vuka.publish: no engine is serving (publish while vuka.run() serves the app)")
    if conn.on_worker_thread():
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


def _executable(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def _binary(env: str, given: str | None, what: str) -> str:
    """The binary ``what``: ``env``, else the wheel's own, else PATH, else the Go bin dirs."""
    path = given or os.environ.get(env)
    if path:
        resolved = shutil.which(path) if os.sep not in path else path
        if not resolved or not os.path.isfile(resolved) or not os.access(resolved, os.X_OK):
            raise VukaError(f"{env}={path}: not an executable file")
        return resolved
    bundled = BUNDLED / (what + _EXE)
    if _executable(bundled):
        return str(bundled)
    found = shutil.which(what)
    if found:
        return found
    for d in _go_bins():
        p = d / (what + _EXE)
        if _executable(p):
            return str(p)
    raise VukaError(
        f"{what} not found in this install, on PATH or in {' or '.join(str(d) for d in _go_bins())}: "
        f"install a platform wheel (pip install vuka), go install it (see the README), "
        f"or point {env} at the binary"
    )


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


def run(
    pages: str | os.PathLike[str] = "pages",
    *,
    addr: str | None = None,
    dev: bool | None = None,
    name: str | None = None,
) -> None:
    """Serve the app: every page under ``pages/`` (beside the script), live.

    ``addr`` is where the engine listens (``$VUKA_ADDR``, else the engine's
    default ``:$PORT`` or ``:8080``); ``dev`` turns on the engine's
    development behaviours (``$VUKA_DEV``); ``name`` is the app's name, the
    page title (default: the script's folder name). Startup problems print
    with their file and line and exit with status 1; Ctrl-C stops the
    engine and returns.
    """
    base = _app_dir()
    pages_dir = Path(pages)
    if not pages_dir.is_absolute():
        pages_dir = base / pages_dir
    if dev is None:
        dev = _truthy(os.environ.get("VUKA_DEV"))
    addr = addr or os.environ.get("VUKA_ADDR") or None
    try:
        engine = _binary(ENGINE_ENV, None, "vuka-engine")
        vuka_bin = _binary(VUKA_ENV, None, "vuka")
        app = load_app(pages_dir, CliCompiler(vuka_bin), name or base.name or "app")
    except VukaError as e:
        print(f"vuka: {e}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    code = Supervisor(app, engine, addr=addr, dev=dev).run()
    if code:
        raise SystemExit(code)


class Supervisor:
    """Runs the engine for an app: spawn, ready, restart, stop."""

    def __init__(self, app: App, engine: str, *, addr: str | None, dev: bool):
        self.app = app
        self.engine = engine
        self.addr = addr
        self.dev = dev
        self.worker = Worker(app.components)
        self.proc: subprocess.Popen[bytes] | None = None
        self.conn: Connection | None = None

    def _error_message(self, e: BaseException) -> str:
        # what the engine shows the page for a raising handler: the exception
        # in development, nothing about the code otherwise (the traceback is
        # on stderr either way)
        return f"{type(e).__name__}: {e}" if self.dev else "internal error"

    def run(self) -> int:
        tmp = Path(tempfile.mkdtemp(prefix="vk"))
        sock_path = tmp / "host.sock"
        if len(str(sock_path)) > 100:  # sun_path is ~104 bytes on macOS
            tmp.rmdir()
            tmp = Path(tempfile.mkdtemp(prefix="vk", dir="/tmp"))
            sock_path = tmp / "host.sock"
        manifest_path = tmp / "manifest.json"
        manifest_path.write_text(json.dumps(self.app.manifest), encoding="utf-8")

        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(sock_path))
        listener.listen(1)
        listener.settimeout(0.2)
        old_signals = _signals_as_interrupt()
        restarts = 0
        try:
            while True:
                started = time.monotonic()
                served = self._start(listener, sock_path, manifest_path)
                host, port = served.rsplit(":", 1)
                if host in ("", "[::]", "0.0.0.0", "::"):
                    host = "localhost"
                pages = len(self.app.pages)
                print(
                    f"vuka: serving {self.app.name} on http://{host}:{port} ({pages} page{'s' if pages != 1 else ''})",
                    flush=True,
                )
                rc = self._wait()
                _set_conn(None)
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
            for s, old in old_signals.items():
                signal.signal(s, old)
            listener.close()
            for p in (sock_path, manifest_path):
                try:
                    p.unlink()
                except OSError:
                    pass
            try:
                tmp.rmdir()
            except OSError:
                pass

    def _start(self, listener: socket.socket, sock_path: Path, manifest_path: Path) -> str:
        args = [self.engine, "--host-sock", str(sock_path), "--manifest", str(manifest_path)]
        if self.addr:
            args += ["--addr", self.addr]
        if self.dev:
            args.append("--dev")
        # its own session: Ctrl-C reaches the SDK alone, which stops the engine
        # with the protocol's stop (unmounts and all) instead of a signal race
        self.proc = subprocess.Popen(args, start_new_session=True)

        deadline = time.monotonic() + CONNECT_TIMEOUT
        while True:
            try:
                sock, _ = listener.accept()
                break
            except TimeoutError:
                pass
            if self.proc.poll() is not None:
                raise VukaError(f"the engine exited ({self.proc.returncode}) before connecting to the host socket")
            if time.monotonic() > deadline:
                raise VukaError(f"the engine didn't connect to the host socket in {CONNECT_TIMEOUT:.0f}s")
        sock.settimeout(None)
        self.conn = Connection(
            sock,
            self.worker.handle,
            immediate={"unmount": lambda _p: {}},  # fire-and-forget: answered off the worker
            error_message=self._error_message,
        ).start()
        try:
            res = self.conn.call("ready", {"manifest": self.app.manifest}, timeout=READY_TIMEOUT)
        except RemoteError as e:
            raise VukaError(f"the engine refused the app ({e.code}): {e.message}") from None
        except Exception as e:  # noqa: BLE001
            raise VukaError(f"ready: {e}") from None
        addr = res.get("addr") if isinstance(res, dict) else None
        if not isinstance(addr, str) or ":" not in addr:
            raise VukaError(f"ready: the engine's reply has no addr: {res!r}")
        _set_conn(self.conn)
        return addr

    def _wait(self) -> int:
        assert self.proc is not None
        while True:
            try:
                return self.proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                continue

    def _stop(self) -> None:
        """stop, then wait for the engine; a second Ctrl-C kills it."""
        try:
            if self.conn is not None and not self.conn.closed.is_set():
                try:
                    self.conn.call("stop", {}, timeout=STOP_TIMEOUT)
                except Exception as e:  # noqa: BLE001
                    print(f"vuka: stop: {e}", file=sys.stderr, flush=True)
            if self.proc is not None and self.proc.poll() is None:
                if self.conn is None:
                    self.proc.terminate()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
        except KeyboardInterrupt:
            self._kill()
        finally:
            if self.conn is not None:
                self.conn.close()

    def _kill(self) -> None:
        if self.conn is not None:
            self.conn.close()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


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
