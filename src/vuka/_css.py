"""The app's stylesheet: built with ``vuka css``, linked by the engine.

The stylesheet is ``app.css`` beside the script, else ``styles/app.css``:
the files a Go app's ``vuka run`` and ``vuka build`` take. ``vuka css``
builds it as they do — with the Tailwind CLI when it imports
``tailwindcss``, scanning the pages, the layouts and the project's Python
files for class names; else copied as it is — into ``.vuka/css/app.css``,
which the CLI git-ignores. The manifest's ``css`` names that file, and the
engine links it from every page: in development it re-reads the file as
it changes and swaps it on open pages; otherwise it serves it by its
content's tag, cached for good.

Tailwind is the Tailwind CLI the vuka CLI finds for a Go app too:
``tailwindcss`` on PATH (``brew install tailwindcss``, or the standalone
binary), or ``node_modules/.bin/tailwindcss`` in the project; a
stylesheet without Tailwind needs neither.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ._errors import VukaError
from ._pages import SUFFIX, display_path

#: Where the stylesheet is looked for, in order, relative to the app's folder.
CANDIDATES = ("app.css", "styles/app.css")
#: The built stylesheet, relative to the app's folder.
OUTPUT = Path(".vuka") / "css" / "app.css"
#: Folders of the app never scanned for class names, beside hidden ones and virtualenvs.
SKIPPED = ("node_modules", "__pycache__")


def find(app_dir: Path) -> Path | None:
    """The app's stylesheet, or None."""
    for c in CANDIDATES:
        p = app_dir / c
        if p.is_file():
            return p.resolve()
    return None


class Stylesheet:
    """An app's stylesheet and how ``vuka css`` builds it.

    ``run`` is :func:`subprocess.run`'s shape, injectable for tests.
    """

    def __init__(
        self,
        sheet: Path,
        app_dir: Path,
        pages_dir: Path,
        vuka_bin: str,
        *,
        minify: bool = False,
        run: Callable[..., Any] = subprocess.run,
    ):
        self.sheet = Path(sheet).resolve()
        self.app_dir = Path(app_dir).resolve()
        self.pages_dir = Path(pages_dir).resolve()
        self.vuka_bin = vuka_bin
        self.minify = minify
        self.run = run
        self.output = self.app_dir / OUTPUT

    @classmethod
    def of(cls, app_dir: Path, pages_dir: Path, vuka_bin: str, **kw: Any) -> Stylesheet | None:
        """The app's stylesheet, when it has one."""
        sheet = find(app_dir)
        return cls(sheet, app_dir, pages_dir, vuka_bin, **kw) if sheet is not None else None

    def inputs(self) -> list[Path]:
        """The files whose change rebuilds the stylesheet (with any page's or
        module's): the stylesheet and the ones beside it it may import —
        every ``.css`` of ``styles/``, or of the app's folder itself."""
        d = self.sheet.parent
        found = d.rglob("*.css") if d != self.app_dir else d.glob("*.css")
        return sorted({self.sheet, *(p.resolve() for p in found)})

    def args(self) -> list[str]:
        """The ``vuka css`` command line, run in the app's folder."""
        layouts = self.pages_dir.parent / "layouts"
        args = [self.vuka_bin, "css", "-o", str(self.output)]
        for d in (self.pages_dir, layouts, self.pages_dir.parent / "components"):
            if d.is_dir():
                args += ["-source", f"{d.as_posix()}/**/*{SUFFIX}"]
        args += ["-source", "**/*.py"]
        for d in self._skipped():
            args += ["-not", d]
        if self.minify:
            args.append("-minify")
        args.append(str(self.sheet))
        return args

    def _skipped(self) -> list[str]:
        out = []
        try:
            children = sorted(p for p in self.app_dir.iterdir() if p.is_dir())
        except OSError:
            children = []
        for p in children:
            if p.name.startswith(".") or p.name in SKIPPED or (p / "pyvenv.cfg").is_file():
                out.append(p.name)
        return out

    def build(self) -> None:
        """Build the stylesheet into :attr:`output`; a failure is a VukaError
        with what the CLI (or Tailwind) said."""
        try:
            r = self.run(self.args(), cwd=self.app_dir, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            raise VukaError(f"{display_path(self.sheet)}: running {self.vuka_bin} css (VUKA_BIN): {e}") from e
        if r.returncode != 0:
            out = (r.stderr or r.stdout or "").strip()
            out = out.removeprefix("vuka: ")
            if "unknown command" in out.lower():
                out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka with the `css` command?)"
            raise VukaError(f"{display_path(self.sheet)}: {out}")
