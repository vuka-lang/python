"""The dev loop: rebuild the app when its files change.

``python app.py --dev`` (or ``VUKA_DEV=1``) watches the pages and the
project modules the app imported. A batch of changes is rebuilt while the
running engine keeps serving the last good build:

- a page: its header runs again and its markup recompiles (the other pages
  are kept as they are), then the manifest is rebuilt;
- a project module: every project module is dropped from ``sys.modules``
  and every page loads afresh, so the headers import the new code;
- the script itself (``__main__``): after the same check, the process
  starts again (``os.execv``);
- the stylesheet (``app.css`` or ``styles/app.css``, see ``_css``): it builds
  again, the app as it is; a good rebuild of the app builds it too (a page
  may use new class names). The engine re-reads the built file itself, so
  this never restarts it; a failed build prints its error and the last
  good stylesheet stays.

A rebuild that fails prints its error (``file:line``) and changes nothing:
the last good build keeps serving until the next save. A good one swaps in:
when the manifest is the same, the worker takes the new classes and the
engine keeps running (no downtime, every live page keeps its state); when it
differs, the engine restarts with the new manifest (see ``Supervisor``).

Providers (``@vuka.provide``) register again as their modules run again; a
rebuild forgets those of the modules it re-imports first, and puts the
registry back when it fails. A good rebuild's container takes over the
built services whose providers are unchanged (a page edit keeps the
database pool) and tears down the rest, last built first.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from . import _css, _di
from ._app import App, Compiler, load_app
from ._errors import VukaError
from ._pages import display_path
from ._watch import INTERVAL, Plan, Watcher, plan, project_modules, watched

#: The dev loop's flag on the command line.
FLAG = "--dev"


def dev_requested(argv: list[str] | None = None) -> bool:
    """``--dev`` among the script's arguments."""
    return FLAG in (sys.argv[1:] if argv is None else argv)


def same_manifest(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


@dataclass
class Rebuild:
    """A rebuild's outcome.

    ``app`` is the new build (None when it failed); ``restart`` says the
    process must start again (the script changed); ``engine`` that the
    manifest changed, so the engine must restart to serve the new build.
    """

    plan: Plan
    started: float
    app: App | None = None
    restart: bool = False
    engine: bool = False
    files: list[str] = field(default_factory=list)


class Console:
    """The dev loop's lines: progress on stdout, errors on stderr (red on a terminal)."""

    def __init__(self, out: TextIO | None = None, err: TextIO | None = None):
        self._out = out
        self._err = err

    @property
    def out(self) -> TextIO:
        return self._out or sys.stdout

    @property
    def err(self) -> TextIO:
        return self._err or sys.stderr

    def say(self, line: str) -> None:
        print(line, file=self.out, flush=True)

    def error(self, text: str) -> None:
        if _color(self.err):
            text = f"\x1b[31m{text}\x1b[0m"
        print(text, file=self.err, flush=True)


def _color(f: TextIO) -> bool:
    try:
        return f.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    except (AttributeError, ValueError):
        return False


def describe(e: BaseException) -> str:
    """A rebuild error as the console shows it: ``file:line: message`` where known."""
    if isinstance(e, VukaError):
        return f"vuka: {e}"
    if isinstance(e, SyntaxError) and e.filename:
        where = f"{display_path(Path(e.filename))}:{e.lineno}" if e.lineno else display_path(Path(e.filename))
        return f"vuka: {where}: {type(e).__name__}: {e.msg}"
    return "vuka: " + "".join(traceback.format_exception(e)).rstrip()


class DevLoop:
    """Watches an app's files and rebuilds it; the supervisor applies the result."""

    def __init__(
        self,
        pages_dir: Path,
        app_dir: Path,
        compile_ir: Compiler,
        name: str,
        *,
        main_file: Path | None = None,
        watcher: Watcher | None = None,
        clock: Callable[[], float] = time.monotonic,
        console: Console | None = None,
        css: _css.Stylesheet | None = None,
    ):
        self.pages_dir = pages_dir
        self.app_dir = app_dir
        self.compile_ir = compile_ir
        self.name = name
        self.main_file = main_file
        self.clock = clock
        self.console = console or Console()
        self.css = css
        self.watcher = watcher or Watcher(lambda: watched(pages_dir, app_dir, self._css_inputs()), clock=clock)

    def _css_inputs(self) -> list[Path]:
        return self.css.inputs() if self.css is not None else []

    def _css_output(self) -> Path | None:
        return self.css.output if self.css is not None else None

    def build_css(self) -> bool:
        """Build the stylesheet, its error printed; whether it built (no stylesheet: True)."""
        if self.css is None:
            return True
        try:
            self.css.build()
        except VukaError as e:
            self.console.error(describe(e))
            return False
        return True

    # -- rebuilding ---------------------------------------------------

    def poll(self, app: App | None) -> Rebuild | None:
        """One look at the files: the rebuild a calm batch of changes needs, done."""
        changes = self.watcher.poll()
        if not changes:
            return None
        p = plan(changes, pages_dir=self.pages_dir, main_file=self.main_file, css=self._css_inputs())
        if p is None:
            return None
        return self.rebuild(app, p)

    def rebuild(self, app: App | None, p: Plan) -> Rebuild:
        r = Rebuild(plan=p, started=self.clock(), files=[display_path(f) for f in p.files])
        if p.kind == "css" and app is not None:
            # the app as it is: the engine reads the rebuilt file itself
            if self.build_css():
                r.app = app
            return r
        providers = _di.registry.snapshot()
        try:
            if p.kind == "pages" and app is not None:
                new = load_app(
                    self.pages_dir, self.compile_ir, self.name, previous=app, changed=p.pages, css=self._css_output()
                )
            else:
                new = self.reimport()
            if p.kind == "restart" and self.main_file is not None:
                compile(self.main_file.read_text(encoding="utf-8"), str(self.main_file), "exec", dont_inherit=True)
        except Exception as e:  # noqa: BLE001 — any failure keeps the last good build serving
            _di.registry.restore(providers)
            self.console.error(describe(e))
            return r
        r.app = new
        if p.kind != "restart":
            self.build_css()  # a page may use new class names; the app swaps in whatever it says
        r.restart = p.kind == "restart"
        r.engine = app is None or not same_manifest(app.manifest, new.manifest)
        return r

    def reimport(self) -> App:
        """Every page loaded afresh, the project's modules imported again.

        On failure the modules are put back, so the running build's
        imports stay as they were.
        """
        saved = {name: sys.modules[name] for name in project_modules(self.app_dir) if name != "__main__"}
        for name, mod in saved.items():
            sys.modules.pop(name, None)
            # a .pyc is trusted by its source's mtime in whole seconds and its
            # size: an edit within the same second keeping the size would
            # import the old code, so the cached bytecode goes
            cached = getattr(mod, "__cached__", None)
            if isinstance(cached, str):
                try:
                    os.unlink(cached)
                except OSError:
                    pass
        importlib.invalidate_caches()
        _di.registry.forget(saved)  # their providers register again as they import
        try:
            return load_app(self.pages_dir, self.compile_ir, self.name, css=self._css_output())
        except BaseException:
            for name in project_modules(self.app_dir):
                if name != "__main__":
                    sys.modules.pop(name, None)
            sys.modules.update(saved)
            raise

    def reloaded(self, r: Rebuild) -> None:
        """The rebuild's console line: ``vuka: reloaded pages/index.vuka.html (120ms)``."""
        ms = (self.clock() - r.started) * 1000
        what = ", ".join(r.files) or "the app"
        self.console.say(f"vuka: reloaded {what} ({ms:.0f}ms)")

    # -- a broken start -------------------------------------------------

    def until_fixed(self, interval: float = INTERVAL, sleep: Callable[[float], None] = time.sleep) -> Rebuild:
        """After a failed first build: wait for changes until one builds."""
        self.console.say("vuka: waiting for a change to try again")
        while True:
            sleep(interval)
            changes = self.watcher.poll()
            if not changes:
                continue
            p = plan(changes, pages_dir=self.pages_dir, main_file=self.main_file, css=self._css_inputs())
            if p is None:
                continue
            r = self.rebuild(None, Plan("restart" if p.kind == "restart" else "modules", p.pages, p.files))
            if r.app is not None:
                return r
