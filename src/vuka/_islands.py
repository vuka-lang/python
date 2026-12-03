"""The app's islands: built with ``vuka islands``, served by the engine.

An island is a browser component — a ``.ts``/``.js`` module exporting
``mount(el, props, ctx)``, a React ``.tsx``/``.jsx``, a ``.vue`` or a
``.svelte`` component — in the ``islands/`` folder beside ``pages/``,
named by its file: ``islands/Counter.ts`` is ``<Counter/>`` in a page's
markup. ``vuka islands`` builds the folder as ``vuka build`` and ``vuka
run`` build a Go app's islands (the vuka CLI's own esbuild for TypeScript,
JavaScript and React; Node or the project's Vite for Vue and Svelte) into
``.vuka/islands``, which the CLI git-ignores, and ``vuka ir -islands``
checks the tags placing them against the props each component declares.
The manifest's ``islands`` names the built folder; the engine serves it
as a Go app's, and renders each placement as a Go page's island: the
browser mounts the component there, a re-render's new props reach it
without remounting it, and a function prop's call is the page's event.

In development the folder is built unminified and the engine follows it:
the dev loop builds it again when an island's file changes, the engine
re-reads its manifest and tells open pages, and the next load mounts the
new build — the engine isn't restarted for it.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ._errors import VukaError
from ._pages import display_path

#: The islands folder, beside the pages folder.
FOLDER = "islands"
#: The built islands, relative to the app's folder.
OUTPUT = Path(".vuka") / "islands"
#: Folders of the islands folder never watched.
SKIPPED = ("node_modules", "__pycache__", "dist")


def folder(pages_dir: Path) -> Path:
    """The islands folder of an app whose pages are in ``pages_dir``."""
    return Path(pages_dir).resolve().parent / FOLDER


class Islands:
    """An app's islands folder and how ``vuka islands`` builds it.

    ``run`` is :func:`subprocess.run`'s shape, injectable for tests.
    """

    def __init__(
        self,
        source: Path,
        app_dir: Path,
        vuka_bin: str,
        *,
        dev: bool = False,
        output: Path | None = None,
        run: Callable[..., Any] = subprocess.run,
    ):
        self.source = Path(source).resolve()
        self.app_dir = Path(app_dir).resolve()
        self.vuka_bin = vuka_bin
        self.dev = dev
        self.run = run
        self.output = Path(output).resolve() if output is not None else self.app_dir / OUTPUT
        #: what the last build printed: each island's name, chunk, file and props
        self.built: list[dict[str, Any]] = []

    @classmethod
    def of(cls, pages_dir: Path, app_dir: Path, vuka_bin: str, **kw: Any) -> Islands | None:
        """The app's islands, when it has an islands folder."""
        src = folder(pages_dir)
        return cls(src, app_dir, vuka_bin, **kw) if src.is_dir() else None

    def manifest(self) -> dict[str, str]:
        """The manifest's ``islands``: the built folder."""
        return {"dir": str(self.output)}

    def inputs(self) -> list[Path]:
        """The files whose change builds the islands again: every file of
        the islands folder (helpers an island imports from it included),
        installed packages and hidden folders left out."""
        out = []
        for p in sorted(self.source.rglob("*")):
            rel = p.relative_to(self.source).parts
            if any(part.startswith(".") or part in SKIPPED for part in rel):
                continue
            if p.is_file():
                out.append(p.resolve())
        return out

    def args(self) -> list[str]:
        """The ``vuka islands`` command line, run in the app's folder."""
        args = [self.vuka_bin, "islands", "-o", str(self.output)]
        if self.dev:
            args.append("-dev")
        args.append(str(self.source))
        return args

    def build(self) -> None:
        """Build the islands into :attr:`output`; a failure is a VukaError
        with what the CLI (or esbuild) said."""
        try:
            r = self.run(self.args(), cwd=self.app_dir, capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.SubprocessError) as e:
            raise VukaError(f"{display_path(self.source)}: running {self.vuka_bin} islands (VUKA_BIN): {e}") from e
        if r.returncode != 0:
            out = (r.stderr or r.stdout or "").strip()
            out = out.removeprefix("vuka: ")
            if "unknown command" in out.lower():
                out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka with the `islands` command?)"
            raise VukaError(out or f"{display_path(self.source)}: {self.vuka_bin} islands failed")
        try:
            summary = json.loads(r.stdout or "{}")
        except json.JSONDecodeError:
            summary = {}
        self.built = summary.get("islands") or [] if isinstance(summary, dict) else []

    def names(self) -> list[str]:
        """The islands the last build built, by name."""
        return [i.get("name", "") for i in self.built]
