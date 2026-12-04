"""The console: what ``python app.py`` prints while it starts and serves.

On a terminal it reads like the Go CLI's dev loop. The engine's own listen
line and the SDK's ``serving`` line become one banner, printed once per
process::

      vuka v0.1.0  dev — 3 pages  ready in 1.9s

      ➜  Local:   http://localhost:8080

An engine restarted at the same address prints nothing; at another one, a
single ``➜  Local:`` line. A stage (compiling the pages, starting or
restarting the engine, a dev-loop rebuild) shows in place on one line while
it runs — after ``QUIET`` seconds with an ``(n/m)`` counter, after ``SLOW``
as a heartbeat (``still compiling pages/index.vuka.html… 3s``) — and ends
as one completed line with its duration. Engine output passes through with
its timestamps dropped in development.

Piped (not a terminal, or ``TERM=dumb``) every line is plain and
sequential: no banner, no in-place updates, no ANSI, engine output
untouched. ``NO_COLOR`` turns colour off on a terminal and keeps the rest.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib import metadata
from pathlib import Path
from typing import IO, Any, Self, TextIO

#: A stage shorter than this shows only its completed line.
QUIET = 0.3
#: A stage or rebuild longer than this shows a heartbeat with its elapsed seconds.
SLOW = 1.0
#: How often an in-place line is redrawn.
TICK = 0.1
#: How long a user error repeating back to back stays one line before its count is said.
REPEAT_FLUSH = 2.0

RESET = "\x1b[0m"
DIM = "\x1b[2m"
RED = "\x1b[31m"
GREEN = "\x1b[32m"
CYAN = "\x1b[36m"
ERASE = "\r\x1b[K"

_STAMP = r"\d{4}/\d\d/\d\d \d\d:\d\d:\d\d(?:\.\d+)? "
#: The engine's line saying where it listens (Go's log: prefix, date, message).
LISTEN = re.compile(rf"^vuka-engine: (?:{_STAMP})?serving \S.* on \S+$")
#: The engine acknowledging the SDK's own stop: said on every restart and Ctrl-C.
STOPPED = re.compile(rf"^vuka-engine: (?:{_STAMP})?the host sent stop$")
#: A Go log line's date, after its prefix (``vuka-engine: ``) or at the start.
_LEAD_STAMP = re.compile(rf"^((?:[\w.-]+: )?){_STAMP}")


def version() -> str:
    """This package's version, as installed (else the source's ``__version__``)."""
    try:
        return metadata.version("vuka")
    except metadata.PackageNotFoundError:
        from . import __version__

        return __version__


def duration(seconds: float) -> str:
    """``85ms`` under a second, ``1.8s`` from there."""
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    return f"{seconds:.1f}s"


def browse_url(addr: str) -> str:
    """The URL to open for an engine's listen address (a wildcard host is localhost)."""
    host, _, port = addr.rpartition(":")
    if host in ("", "[::]", "0.0.0.0", "::"):
        host = "localhost"
    return f"http://{host}:{port}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _is_tty(f: IO[Any]) -> bool:
    try:
        return f.isatty() and os.environ.get("TERM") != "dumb"
    except (AttributeError, ValueError):
        return False


def _color(f: IO[Any]) -> bool:
    return _is_tty(f) and not os.environ.get("NO_COLOR")


class Stage:
    """One step of the startup or the dev loop, timed.

    ``verb`` and ``what`` make its line (``compiling`` ``12 pages``);
    ``current`` names the item at work, which a heartbeat shows instead of
    ``what``; ``count``/``total`` make the ``(n/m)`` counter (shown for
    two or more); ``note`` follows in parentheses. A ``quiet`` stage has no
    completed line and shows in place only once slow.
    """

    def __init__(self, console: Console, verb: str, what: str, *, total: int = 0, note: str = "", quiet: bool = False):
        self.console = console
        self.verb = verb
        self.what = what
        self.total = total
        self.note = note
        self.quiet = quiet
        self.count = 0
        self.current = ""
        self.started = console.clock()
        self.ended = False

    def line(self, now: float) -> str | None:
        """The stage's in-place line at ``now``; None while it stays unseen."""
        elapsed = now - self.started
        if elapsed < (SLOW if self.quiet else QUIET):
            return None
        if elapsed >= SLOW:
            text = f"vuka: still {self.verb} {self.current or self.what}… {int(elapsed)}s"
        else:
            text = f"vuka: {self.verb} {self.what}…"
        if self.total > 1:
            text += f" ({self.count}/{self.total})"
        if self.note:
            text += f" ({self.note})"
        return text

    def done_line(self, now: float) -> str:
        note = f" ({self.note})" if self.note else ""
        took = duration(now - self.started)
        if self.console.color:
            took = f"{DIM}{took}{RESET}"
        return f"vuka: {self.verb} {self.what}…{note} done ({took})"

    def done(self) -> None:
        """The stage ended well: its completed line (none for a quiet one)."""
        if self.ended:
            return
        self.console._end(self, None if self.quiet else self.done_line(self.console.clock()))

    def abort(self) -> None:
        """The stage ended in an error: its in-place line goes, nothing is said."""
        if not self.ended:
            self.console._end(self, None)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if exc_type is None:
            self.done()
        else:
            self.abort()


class Console:
    """Progress on stdout, errors and engine output on stderr.

    ``tty`` (default: stdout is a terminal) turns on the banner and the
    in-place lines; ``ticker`` runs a thread redrawing them (tests drive
    :meth:`tick` with their own clock instead).
    """

    def __init__(
        self,
        out: TextIO | None = None,
        err: TextIO | None = None,
        *,
        dev: bool = False,
        tty: bool | None = None,
        version: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        ticker: bool = True,
        width: Callable[[], int] | None = None,
    ):
        self._out = out
        self._err = err
        self.dev = dev
        self._tty = tty
        self._version = version
        self.clock = clock
        self.ticker = ticker
        self._width = width
        self.started = clock()
        self.url: str | None = None  # where the engine last listened; None until it did
        self._lock = threading.RLock()
        self._stage: Stage | None = None
        self._drawn = ""  # the in-place line on screen, "" when none
        self._last_user_error = ""  # the user error said last, while its repeats are counted
        self._repeats = 0  # how often it came again since it was said
        self._repeat_timer: threading.Timer | None = None
        self._user_error_said = ""  # the last user error's message, which the engine's answer line repeats

    @property
    def out(self) -> TextIO:
        return self._out or sys.stdout

    @property
    def err(self) -> TextIO:
        return self._err or sys.stderr

    @property
    def tty(self) -> bool:
        return _is_tty(self.out) if self._tty is None else self._tty

    @property
    def color(self) -> bool:
        return self.tty and not os.environ.get("NO_COLOR")

    @property
    def version(self) -> str:
        if self._version is None:
            self._version = version()
        return self._version

    # -- lines ----------------------------------------------------------

    def say(self, line: str) -> None:
        with self._lock:
            self._erase()
            print(line, file=self.out, flush=True)
            self._draw()

    def error(self, text: str) -> None:
        with self._lock:
            self._erase()
            if _color(self.err):
                text = f"{RED}{text}{RESET}"
            print(text, file=self.err, flush=True)
            self._draw()

    def user_error(self, line: str) -> None:
        """A mistake in the app's code, as one line (``_errors.UserError``).

        Every render of a page can hit the same one, so in development a
        line repeating back to back is said once; its repeats are counted and said as
        ``(the last error repeated N×)`` when another one comes or
        ``REPEAT_FLUSH`` seconds after the first repeat.
        """
        with self._lock:
            self._user_error_said = line.removeprefix("vuka: ")
            if self.dev and line == self._last_user_error:
                self._repeats += 1
                if self._repeat_timer is None:
                    self._repeat_timer = threading.Timer(REPEAT_FLUSH, self.flush_repeats)
                    self._repeat_timer.daemon = True
                    self._repeat_timer.start()
                return
            self.flush_repeats()
            self._last_user_error = line
            self.error(line)

    def flush_repeats(self) -> None:
        """Say how often the last user error repeated, if it did; the next one is said again."""
        with self._lock:
            if self._repeat_timer is not None:
                self._repeat_timer.cancel()
                self._repeat_timer = None
            n, self._repeats, self._last_user_error = self._repeats, 0, ""
            if n:
                self.error(f"vuka: (the last error repeated {n}×)")

    def _erase(self) -> None:
        if self._drawn:
            self.out.write(ERASE)
            self.out.flush()
            self._drawn = ""

    def _draw(self) -> None:
        if not self.tty or self._stage is None:
            return
        line = self._stage.line(self.clock())
        if not line or line == self._drawn:
            return
        shown = line
        cols = self._width() if self._width else shutil.get_terminal_size((0, 0)).columns
        if cols > 1 and len(shown) > cols - 1:
            shown = shown[: cols - 2] + "…"  # a wrapped line isn't erased by \r
        self.out.write(ERASE + shown)
        self.out.flush()
        self._drawn = line

    def tick(self) -> None:
        """Redraw the in-place line for the clock's time."""
        with self._lock:
            self._draw()

    # -- stages ---------------------------------------------------------

    def stage(self, verb: str, what: str, *, total: int = 0, note: str = "", quiet: bool = False) -> Stage:
        """A stage begins; use it as a context manager or end it with ``done``/``abort``."""
        st = Stage(self, verb, what, total=total, note=note, quiet=quiet)
        with self._lock:
            if self._stage is not None:
                self._stage.ended = True
            self._erase()
            self._stage = st
        if self.tty and self.ticker:
            threading.Thread(target=self._spin, args=(st,), name="vuka-console", daemon=True).start()
        return st

    def heartbeat(self, verb: str, what: str) -> Stage:
        """A quiet stage: unseen unless it runs past ``SLOW``, and no completed line."""
        return self.stage(verb, what, quiet=True)

    def _spin(self, st: Stage) -> None:
        while not st.ended:
            time.sleep(TICK)
            with self._lock:
                if st.ended:
                    return
                self.tick()

    def _end(self, st: Stage, line: str | None) -> None:
        with self._lock:
            st.ended = True
            if self._stage is st:
                self._stage = None
            self._erase()
            if line is not None:
                print(line, file=self.out, flush=True)

    @contextmanager
    def compiling(
        self, pages_dir: Path, compile_ir: Callable[..., Any], verb: str = "compiling"
    ) -> Iterator[Callable[..., Any]]:
        """The startup compile as a stage: yields ``compile_ir`` counting the pages it compiles
        (``verb`` "loading" for pages taken from the build artifact)."""
        total = _count_pages(pages_dir)
        with self.stage(verb, plural(total, "page"), total=total) as st:
            yield _Counted(self, st, compile_ir)

    # -- the engine -----------------------------------------------------

    def serving(self, name: str, addr: str, pages: int) -> None:
        """The engine is ready at ``addr``: the banner, a new address, or nothing."""
        url = browse_url(addr)
        if not self.tty:
            self.say(f"vuka: serving {name} on {url} ({plural(pages, 'page')})")
            return
        with self._lock:
            if self.url == url:
                return
            first = self.url is None
            self.url = url
            self._erase()
            self.out.write(self.banner(url, pages) if first else self.local(url) + "\n")
            self.out.flush()
            self._draw()

    def local(self, url: str) -> str:
        c = self.color
        arrow = f"{GREEN}➜{RESET}" if c else "➜"
        shown = f"{CYAN}{url}{RESET}" if c else url
        return f"  {arrow}  Local:   {shown}"

    def banner(self, url: str, pages: int) -> str:
        c = self.color
        name = f"vuka v{self.version}"
        detail = ("dev — " if self.dev else "") + plural(pages, "page")
        ready = f"ready in {duration(self.clock() - self.started)}"
        if c:
            head = f"{GREEN}{name}{RESET}  {DIM}{detail}{RESET}  {DIM}{ready}{RESET}"
        else:
            head = f"{name}  {detail}  {ready}"
        return f"\n  {head}\n\n{self.local(url)}\n\n"

    def engine_stdio(self) -> dict[str, Any]:
        """``Popen`` arguments for the engine: its stderr through :meth:`follow` on a terminal."""
        return {"stderr": subprocess.PIPE} if self.tty else {}

    def follow(self, proc: subprocess.Popen[bytes]) -> None:
        """Pass the engine's piped stderr through :meth:`engine_line`, on a thread."""
        stream = proc.stderr
        if stream is None:
            return

        def pump() -> None:
            with stream:
                for raw in stream:
                    try:
                        self.engine_line(raw.decode("utf-8", "replace"))
                    except (OSError, ValueError):
                        pass  # the terminal went away: keep draining, or the engine blocks writing

        threading.Thread(target=pump, name="vuka-engine-output", daemon=True).start()

    def engine_line(self, line: str) -> None:
        shown = self.engine_filter(line.rstrip("\r\n"))
        if shown is None:
            return
        with self._lock:
            self._erase()
            print(shown, file=self.err, flush=True)
            self._draw()

    def engine_filter(self, line: str) -> str | None:
        """An engine line as the terminal shows it; None when the console says it its own way."""
        if LISTEN.match(line) or STOPPED.match(line):
            return None
        said = self._user_error_said
        if said and said in line:
            # the engine's echo of a user error the console said already:
            # its answer line, the request log of the failing render, the
            # live page's error line
            return None
        if self.dev:
            return _LEAD_STAMP.sub(r"\1", line, count=1)
        return line


class _Counted:
    """A compiler counting the pages it compiles into a stage; the rest of the
    compiler's surface (``texts``, ``head``, ``takes_context``) is the compiler's."""

    def __init__(self, console: Console, stage: Stage, compile_ir: Callable[..., Any]):
        self._console = console
        self._stage = stage
        self._compile_ir = compile_ir

    def __call__(self, markup: str, filename: str, display: str, **kw: Any) -> Any:
        self._stage.current = display
        try:
            return self._compile_ir(markup, filename, display, **kw)
        finally:
            if not (kw.get("layout") or kw.get("templates")):  # layouts and components: uncounted
                self._stage.count += 1
            self._console.tick()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._compile_ir, name)


def _count_pages(pages_dir: Path) -> int:
    from ._pages import discover

    try:
        return len(discover(Path(pages_dir)))
    except OSError:
        return 0
