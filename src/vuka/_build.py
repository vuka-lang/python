"""The production build: ``python app.py build`` and the artifact ``vuka.run()`` serves.

``python app.py build`` runs the app's script up to ``vuka.run()`` (so the
modules it imports — guards, providers, endpoints — register as they do
when it serves), then compiles every page and layout and builds the
stylesheet, minified, into ``.vuka/build/`` beside the script:

``manifest.json``
    the app's manifest as the engine takes it (``css`` names ``app.css``,
    relative to the build folder);
``app.css``
    the built stylesheet, when the app has one;
``islands/``
    the built islands (``vuka islands``, minified), when the app has an
    ``islands/`` folder beside ``pages/``;
``build.json``
    the build's hash, the hash of each input, the SDK and compiler
    versions, and each markup's IR keyed by the markup's digest.

Outside development, ``vuka.run()`` hashes the same inputs and, when they
match, takes every IR from ``build.json``, links ``app.css`` and serves the
built ``islands/`` instead of running the compiler, Tailwind or the islands
build: the compiler is not needed at runtime.
The pages' Python still runs as it always does, and every startup check
(events, fields, layouts, guards, providers) runs against the artifact's
IR. A stale artifact is reported and the app compiles as without one;
``VUKA_BUILD=required`` makes a missing or stale artifact a startup error
instead, ``VUKA_BUILD=off`` ignores it. Development never reads it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._errors import VukaError
from ._pages import SUFFIX, display_path

#: The artifact's folder, relative to the app's.
DIR = Path(".vuka") / "build"
MANIFEST = "manifest.json"
META = "build.json"
CSS = "app.css"
ISLANDS = "islands"
#: The artifact format this SDK writes and reads.
FORMAT = 1

#: The command line word that builds instead of serving: ``python app.py build``.
COMMAND = "build"
#: How the artifact is used: auto (fresh → used, stale → compiled with a warning), required, off.
MODE_ENV = "VUKA_BUILD"
MODES = ("auto", "required", "off")

#: Folders never hashed, beside hidden ones and virtualenvs (as the stylesheet's scan).
SKIPPED = ("node_modules", "__pycache__", "site-packages")
#: Files of the app's folder that are inputs wherever they are.
SUFFIXES = (SUFFIX, ".py", ".css")
#: Files of the app's folder that are inputs at its top.
TOP_FILES = ("vuka.toml",)
#: Folders beside ``pages/`` whose every file is an input, when present.
WHOLE_DIRS = ("islands",)


def requested(argv: list[str] | None = None) -> bool:
    """``build`` as the script's first argument."""
    args = sys.argv[1:] if argv is None else argv
    return bool(args) and args[0] == COMMAND


def mode() -> str:
    m = (os.environ.get(MODE_ENV) or "auto").strip().lower()
    if m not in MODES:
        raise VukaError(f"{MODE_ENV}={m}: not one of {', '.join(MODES)}")
    return m


# -- the inputs -------------------------------------------------------------


def _skipped(d: Path) -> bool:
    return d.name.startswith(".") or d.name in SKIPPED or (d / "pyvenv.cfg").is_file()


def _walk(root: Path) -> Iterator[Path]:
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return
    for p in entries:
        if p.is_dir():
            if not _skipped(p):
                yield from _walk(p)
        elif p.is_file():
            yield p


def inputs(app_dir: Path, pages_dir: Path) -> list[Path]:
    """Every file the build depends on: pages, layouts and any other
    ``.vuka.html`` (components, error pages), the app's Python modules,
    its stylesheets, ``vuka.toml``, and the files of ``islands/`` when
    there is one. Hidden folders, virtualenvs, ``node_modules`` and
    ``__pycache__`` are left out."""
    app_dir, pages_dir = app_dir.resolve(), pages_dir.resolve()
    found: set[Path] = set()
    roots = {app_dir}
    if not pages_dir.is_relative_to(app_dir):
        roots.add(pages_dir.parent)  # pages kept outside the app's folder
    for root in roots:
        found.update(p for p in _walk(root) if p.name.endswith(SUFFIXES))
    for name in TOP_FILES:
        if (app_dir / name).is_file():
            found.add(app_dir / name)
    for name in WHOLE_DIRS:
        d = pages_dir.parent / name
        if d.is_dir():
            found.update(_walk(d))
    return sorted(found)


def _rel(p: Path, app_dir: Path) -> str:
    try:
        return p.relative_to(app_dir).as_posix()
    except ValueError:
        return p.as_posix()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sdk_version() -> str:
    from ._console import version

    return version()


def bundled_compiler() -> str:
    """The digest of the compiler bundled in this install, or "" (none bundled)."""
    from ._run import _EXE, BUNDLED

    p = BUNDLED / ("vuka" + _EXE)
    if not p.is_file():
        return ""
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Hash:
    """The build hash and what it covers."""

    value: str
    files: dict[str, str]
    sdk: str
    compiler: str


def compute(app_dir: Path, pages_dir: Path) -> Hash:
    """The hash over the inputs' paths and contents, the SDK's version and the bundled compiler."""
    app_dir = Path(app_dir).resolve()
    files = {_rel(p, app_dir): _digest(p.read_bytes()) for p in inputs(app_dir, Path(pages_dir))}
    sdk, compiler = sdk_version(), bundled_compiler()
    h = hashlib.sha256()
    h.update(f"vuka-build {FORMAT}\nsdk {sdk}\ncompiler {compiler}\n".encode())
    for rel in sorted(files):
        h.update(f"{rel}\0{files[rel]}\n".encode())
    return Hash(h.hexdigest(), files, sdk, compiler)


# -- the IR table ---------------------------------------------------------


def ir_key(markup: str, layout: bool = False, *, kind: str = "") -> str:
    """The IR table's key for ``markup``: a page's or a layout's, or ``kind``'s
    ("templates" for the components folder, "head", "texts")."""
    kind = kind or ("layout" if layout else "page")
    return _digest((kind + "\0" + markup).encode())


def _kind(kw: dict[str, Any]) -> str:
    return "templates" if kw.get("templates") is not None else "layout" if kw.get("layout") else "page"


def _texts_key(templates: list[str]) -> str:
    return ir_key(json.dumps(templates), kind="texts")


class Recorder:
    """A compiler recording every IR it returns, by markup: pages, layouts and
    the components folder, the document's head and the pages' texts."""

    def __init__(self, compile_ir: Any):
        self.compile_ir = compile_ir
        self.ir: dict[str, Any] = {}
        self.takes_context = getattr(compile_ir, "takes_context", False)

    def __call__(self, markup: str, filename: str, display: str, **kw: Any) -> Any:
        tree = self.compile_ir(markup, filename, display, **kw)
        self.ir[ir_key(markup, kind=_kind(kw))] = tree
        return tree

    def head(self, markup: str, filename: str, display: str) -> Any:
        doc = self.compile_ir.head(markup, filename, display)
        self.ir[ir_key(markup, kind="head")] = doc
        return doc

    def texts(self, templates: list[str], display: str) -> list[Any]:
        out = self.compile_ir.texts(templates, display)
        self.ir[_texts_key(templates)] = out
        return out


class Prebuilt:
    """A fresh artifact: a compiler answering from its IR table, and its stylesheet."""

    #: load_app passes context= and state= as to the compiler that built the table
    takes_context = True

    def __init__(self, folder: Path, meta: dict[str, Any]):
        self.folder = folder
        self.ir: dict[str, Any] = meta.get("ir") or {}
        self.css: Path | None = folder / CSS if meta.get("css") else None
        #: the built islands folder, when the app has islands
        self.islands: Path | None = folder / ISLANDS if meta.get("islands") else None

    def __call__(self, markup: str, filename: str, display: str, **kw: Any) -> Any:
        return self._lookup(ir_key(markup, kind=_kind(kw)), display)

    def head(self, markup: str, filename: str, display: str) -> Any:
        return self._lookup(ir_key(markup, kind="head"), display)

    def texts(self, templates: list[str], display: str) -> list[Any]:
        return self._lookup(_texts_key(templates), display)

    def _lookup(self, key: str, display: str) -> Any:
        if key not in self.ir:
            raise VukaError(f"{display}: not in the build artifact {display_path(self.folder)}; run the build again")
        return self.ir[key]


# -- building ---------------------------------------------------------------


def build(app_dir: Path, pages_dir: Path, name: str, vuka_bin: str) -> Path:
    """Compile the app and write the artifact; its folder."""
    from . import _css, _islands
    from ._app import load_app
    from ._ir import CliCompiler

    app_dir = Path(app_dir).resolve()
    folder = app_dir / DIR
    before = compute(app_dir, pages_dir)
    tmp = folder.with_name(folder.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        css = _css.Stylesheet.of(app_dir, pages_dir, vuka_bin, minify=True)
        if css is not None:
            css.output = tmp / CSS
            css.build()
        islands = _islands.Islands.of(pages_dir, app_dir, vuka_bin, output=tmp / ISLANDS)
        if islands is not None:
            islands.build()
        rec = Recorder(CliCompiler(vuka_bin, islands=islands.source if islands is not None else None))
        app = load_app(
            pages_dir,
            rec,
            name,
            css=CSS if css is not None else None,
            islands={"dir": ISLANDS} if islands is not None else None,
        )
        if compute(app_dir, pages_dir).value != before.value:
            raise VukaError("the app's files changed while it built; build again")
        meta = {
            "format": FORMAT,
            "hash": before.value,
            "sdk": before.sdk,
            "compiler": before.compiler,
            "compiler_version": _compiler_version(vuka_bin),
            "css": css is not None,
            "islands": islands is not None,
            "inputs": before.files,
            "ir": rec.ir,
        }
        (tmp / MANIFEST).write_text(json.dumps(app.manifest, indent=1) + "\n", encoding="utf-8")
        (tmp / META).write_text(json.dumps(meta, separators=(",", ":")) + "\n", encoding="utf-8")
        _gitignore(folder.parent)
        shutil.rmtree(folder, ignore_errors=True)
        tmp.rename(folder)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return folder


def _compiler_version(vuka_bin: str) -> str:
    try:
        r = subprocess.run([vuka_bin, "version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _gitignore(d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    g = d / ".gitignore"
    if not g.exists():
        g.write_text("*\n", encoding="utf-8")


def main(app_dir: Path, pages_dir: Path, name: str, vuka_bin: str) -> None:
    """``python app.py build``: build, print where, exit 1 on a problem."""
    try:
        folder = build(app_dir, pages_dir, name, vuka_bin)
    except VukaError as e:
        print(f"vuka: build: {e}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    meta = json.loads((folder / META).read_text(encoding="utf-8"))
    print(f"vuka: built {name} into {display_path(folder)} ({meta['hash'][:12]})", flush=True)


# -- serving ------------------------------------------------------------------


def prebuilt(app_dir: Path, pages_dir: Path) -> Prebuilt | None:
    """The fresh artifact to serve, or None (compile as without one).

    A stale artifact is a warning naming what changed, or, with
    ``VUKA_BUILD=required``, a :class:`VukaError` — as is a missing one.
    """
    m = mode()
    if m == "off":
        return None
    folder = Path(app_dir).resolve() / DIR
    where = display_path(folder)
    try:
        meta = json.loads((folder / META).read_text(encoding="utf-8"))
    except FileNotFoundError:
        if m == "required":
            raise VukaError(
                f"{MODE_ENV}=required, but there is no build artifact ({where}): run `python app.py build`"
            ) from None
        return None
    except (OSError, ValueError) as e:
        return _stale(m, f"{where}: unreadable ({e})")
    if not isinstance(meta, dict) or meta.get("format") != FORMAT:
        return _stale(m, f"{where}: written by another SDK version")
    now = compute(app_dir, pages_dir)
    if meta.get("hash") != now.value:
        return _stale(m, f"{where} is stale: {_changes(meta, now)}")
    if meta.get("css") and not (folder / CSS).is_file():
        return _stale(m, f"{where}: {CSS} is missing")
    if meta.get("islands") and not (folder / ISLANDS / "manifest.json").is_file():
        return _stale(m, f"{where}: {ISLANDS}/ is missing")
    return Prebuilt(folder, meta)


def _stale(m: str, why: str) -> None:
    if m == "required":
        raise VukaError(f"{why}; {MODE_ENV}=required: build the app again")
    print(f"vuka: {why}; compiling instead", file=sys.stderr, flush=True)
    return None


def _changes(meta: dict[str, Any], now: Hash) -> str:
    then = meta.get("inputs") if isinstance(meta.get("inputs"), dict) else {}
    changed = sorted(k for k in now.files.keys() | then.keys() if now.files.get(k) != then.get(k))
    out = []
    if meta.get("sdk") != now.sdk:
        out.append(f"the SDK is {now.sdk}, the build's {meta.get('sdk')}")
    if meta.get("compiler") != now.compiler:
        out.append("the bundled compiler changed")
    if changed:
        shown = ", ".join(changed[:5]) + (f" and {len(changed) - 5} more" if len(changed) > 5 else "")
        out.append(f"{shown} changed")
    return "; ".join(out) or "its inputs changed"
