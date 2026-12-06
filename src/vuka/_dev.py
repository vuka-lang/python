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
  good stylesheet stays;
- an island (a file of ``islands/``, see ``_islands``): the islands build
  again, then every page compiles again against them (a tag may name a
  prop the island no longer has). The engine follows the built folder
  itself, so this never restarts it either; a failed build prints its
  error and the last good islands stay.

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

import dataclasses
import importlib
import json
import os
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _api, _crons, _css, _di, _islands, _raw
from . import config as _config
from . import jobs as _jobs
from ._app import App, Compiler, load_app
from ._console import Console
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
    #: the app's settings files changed: the engine restarts and resolves
    #: them again, its services built afresh
    config: bool = False


def describe(e: BaseException) -> str:
    """A rebuild error as the console shows it: ``file:line: message`` where known."""
    if isinstance(e, (VukaError, MainCheckError)):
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
        islands: _islands.Islands | None = None,
    ):
        self.pages_dir = pages_dir
        self.app_dir = app_dir
        self.compile_ir = compile_ir
        self.name = name
        self.main_file = main_file
        self.clock = clock
        self.console = console or Console()
        self.css = css
        self.islands = islands
        self.watcher = watcher or Watcher(
            lambda: watched(pages_dir, app_dir, self._css_inputs() + self._island_inputs() + self._config_files()),
            clock=clock,
        )

    def _config_files(self) -> list[Path]:
        return _config.files(self.app_dir)

    def _island_inputs(self) -> list[Path]:
        return self.islands.inputs() if self.islands is not None else []

    def _islands_manifest(self) -> dict[str, str] | None:
        return self.islands.manifest() if self.islands is not None else None

    def _plan(self, changes: Any) -> Plan | None:
        return plan(
            changes,
            pages_dir=self.pages_dir,
            main_file=self.main_file,
            css=self._css_inputs(),
            islands=self._island_inputs(),
            islands_dir=self.islands.source if self.islands is not None else None,
            config=self._config_files(),
        )

    def build_islands(self, *, announce: bool = False) -> bool:
        """Build the islands, their error printed; whether they built (no
        islands: True). ``announce``: as a stage of its own, the startup's
        ``building islands… done`` line."""
        if self.islands is None:
            return True
        try:
            if announce:
                with self.console.stage("building", "islands"):
                    self.islands.build()
            else:
                self.islands.build()
        except VukaError as e:
            self.console.error(describe(e))
            return False
        return True

    def _css_inputs(self) -> list[Path]:
        return self.css.inputs() if self.css is not None else []

    def _css_output(self) -> Path | None:
        return self.css.output if self.css is not None else None

    def build_css(self, *, announce: bool = False) -> bool:
        """Build the stylesheet, its error printed; whether it built (no
        stylesheet: True). ``announce``: as a stage of its own, the
        startup's ``building css… done`` line."""
        if self.css is None:
            return True
        try:
            if announce:
                with self.console.stage("building", "css"):
                    self.css.build()
            else:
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
        p = self._plan(changes)
        if p is None:
            return None
        with self.console.heartbeat("rebuilding", ", ".join(display_path(f) for f in p.files) or "the app"):
            return self.rebuild(app, p)

    def rebuild(self, app: App | None, p: Plan) -> Rebuild:
        r = Rebuild(plan=p, started=self.clock(), files=[display_path(f) for f in p.files], config=p.config)
        if p.kind == "config" and app is not None:
            # the app as it is, served by an engine resolving the settings
            # again (a vuka.toml created or removed changes the manifest's file)
            m = {k: v for k, v in app.manifest.items() if k not in ("config", "config_file")}
            m.update(_config.manifest_part(self.app_dir))
            r.app, r.engine = dataclasses.replace(app, manifest=m), True
            return r
        if p.kind == "css" and app is not None:
            # the app as it is: the engine reads the rebuilt file itself
            if self.build_css():
                r.app = app
            return r
        if p.islands and not self.build_islands() and p.kind == "islands":
            return r  # the last good islands stay, and the pages checked against them
        providers = _di.registry.snapshot()
        crons = _crons.registry.snapshot()
        jobs = _jobs.registry.snapshot()
        gql = sys.modules.get("vuka.graphql")  # loaded only by an app using it
        graphql = gql.snapshot() if gql is not None else None
        try:
            if p.kind in ("pages", "islands") and app is not None:
                # an islands build: every page compiles again against them
                changed = p.pages if p.kind == "pages" else frozenset(pg.path for pg in app.pages)
                new = load_app(
                    self.pages_dir,
                    self.compile_ir,
                    self.name,
                    previous=app,
                    changed=changed,
                    css=self._css_output(),
                    islands=self._islands_manifest(),
                    project=self.app_dir,
                )
            else:
                new = self.reimport()
            if p.kind == "restart" and self.main_file is not None:
                compile(self.main_file.read_text(encoding="utf-8"), str(self.main_file), "exec", dont_inherit=True)
                check_main(self.main_file)
        except Exception as e:  # noqa: BLE001 — any failure keeps the last good build serving
            _di.registry.restore(providers)
            _crons.registry.restore(crons)
            _jobs.registry.restore(jobs)
            if gql is not None and graphql is not None:
                gql.restore(graphql)
            self.console.error(describe(e))
            return r
        r.app = new
        if p.kind != "restart":
            self.build_css()  # a page may use new class names; the app swaps in whatever it says
        r.restart = p.kind == "restart"
        r.engine = app is None or p.config or not same_manifest(app.manifest, new.manifest)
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
        _crons.registry.forget(saved)  # and their crons
        _jobs.registry.forget(saved)  # and their jobs
        _api.forget(saved)  # and their API prefixes
        _raw.forget(saved)  # and their raw prefixes
        gql = sys.modules.get("vuka.graphql")
        if gql is not None:
            gql.forget(saved)  # and their resolvers and mounts
        try:
            return load_app(
                self.pages_dir,
                self.compile_ir,
                self.name,
                css=self._css_output(),
                islands=self._islands_manifest(),
                project=self.app_dir,
            )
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

    def wait_change(self, interval: float = INTERVAL, sleep: Callable[[float], None] = time.sleep) -> None:
        """Wait for a calm batch of changes to the watched files (a settings
        file among them): after the engine refused the app at startup."""
        self.console.say("vuka: waiting for a change to try again")
        while not self.watcher.poll():
            sleep(interval)

    # -- a broken start -------------------------------------------------

    def until_fixed(self, interval: float = INTERVAL, sleep: Callable[[float], None] = time.sleep) -> Rebuild:
        """After a failed first build: wait for changes until one builds."""
        self.console.say("vuka: waiting for a change to try again")
        while True:
            sleep(interval)
            changes = self.watcher.poll()
            if not changes:
                continue
            p = self._plan(changes)
            if p is None:
                continue
            with self.console.heartbeat("rebuilding", ", ".join(display_path(f) for f in p.files) or "the app"):
                r = self.rebuild(
                    None, Plan("restart" if p.kind == "restart" else "modules", p.pages, p.files, islands=p.islands)
                )
            if r.app is not None:
                return r


class MainCheckError(Exception):
    """An edited app.py failed its trial run: the running build keeps serving."""


#: How long a trial run of app.py may take before it counts as failed.
MAIN_CHECK_TIMEOUT = 30.0


def check_main(main_file: Path) -> None:
    """Run the edited script in a separate process up to its ``vuka.run()``.

    The process the dev loop restarts into replaces this one, so a script
    that fails to import (a bad import, an error at module level) would
    leave nothing serving. The trial run catches that first: on failure the
    error is raised here, printed, and the last good build keeps serving
    until the next save. Top-level code runs once more in the trial process.
    """
    import subprocess

    from ._run import CHECK_ENV

    env = dict(os.environ, **{CHECK_ENV: "1"})
    try:
        done = subprocess.run(
            [sys.executable, str(main_file)],
            cwd=str(main_file.parent),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=MAIN_CHECK_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise MainCheckError(
            f"{display_path(main_file)}: still running after {MAIN_CHECK_TIMEOUT:.0f}s without reaching vuka.run()"
        ) from None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        raise MainCheckError(f"{display_path(main_file)} failed to start:\n{detail}")
