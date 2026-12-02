"""Pages: ``pages/**/*.vuka.html`` files, each a Python header and markup.

A page's first element is ``<script lang="python">…</script>``. The header
is compiled under the page file's own name with the lines before it padded
as blank lines, so line numbers in tracebacks, ``inspect`` and linecache
are the ``.vuka.html``'s. The markup is the file with the header blanked —
every character up to the closing ``</script>`` replaced by a space, line
breaks kept — so the vuka compiler's errors report the file's own lines and
columns too.
"""

from __future__ import annotations

import os
import re
import sys
import textwrap
import traceback
import types
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import _di, _live
from ._errors import VukaError

SUFFIX = ".vuka.html"

_OPEN = re.compile(r"\A(?P<lead>\s*)<script\b(?P<attrs>[^>]*)>", re.IGNORECASE)
_CLOSE = re.compile(r"</script\s*>", re.IGNORECASE)
_LANG = re.compile(r"""\blang\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE)
_HOST_SCRIPT = re.compile(r"""<script\b[^>]*\blang\s*=\s*["']?python""", re.IGNORECASE)


@dataclass
class Header:
    """A page file split into its Python header and its markup."""

    code: str  # the header's Python, padded so its lines are the file's
    markup: str  # the file with the header blanked: same lines, same columns
    first_line: int  # the file line the header's code starts on
    end_line: int  # the line of the closing </script>


def split(source: str, filename: str) -> Header:
    """Split a page's source into its Python header and its markup."""
    m = _OPEN.match(source)
    if m is None:
        raise VukaError(
            f'{filename}:1: a page starts with its component: <script lang="python"> … </script> '
            "as the file's first element, then the markup"
        )
    open_line = source.count("\n", 0, m.start("attrs")) + 1
    lang = _LANG.search(m.group("attrs"))
    lang_value = next((g for g in lang.groups() if g is not None), "") if lang else ""
    if lang_value.lower() != "python":
        found = f'lang="{lang_value}"' if lang else "no lang"
        raise VukaError(
            f"{filename}:{open_line}: the first <script> has {found}; a page's component is "
            '<script lang="python"> (a <script> without it is a browser script, and goes in the markup)'
        )
    close = _CLOSE.search(source, m.end())
    if close is None:
        raise VukaError(f'{filename}:{open_line}: <script lang="python"> is never closed with </script>')
    again = _HOST_SCRIPT.search(source, close.end())
    if again is not None:
        line = source.count("\n", 0, again.start()) + 1
        raise VukaError(f'{filename}:{line}: a page has at most one <script lang="python">, its first element')

    body = source[m.end() : close.start()]
    lines_before = source.count("\n", 0, m.end())
    code = "\n" * lines_before + textwrap.dedent(body)
    head = source[: close.end()]
    markup = re.sub(r"[^\n]", " ", head) + source[close.end() :]
    first = lines_before + 1 + (1 if body.startswith("\n") or body.startswith("\r\n") else 0)
    return Header(code=code, markup=markup, first_line=first, end_line=source.count("\n", 0, close.start()) + 1)


def folder_route(rel: PurePosixPath | str) -> str:
    """The route of a page by its path under ``pages/``.

    ``index.vuka.html`` → ``/``; ``rooms/view.vuka.html`` → ``/rooms/view``;
    ``rooms/index.vuka.html`` → ``/rooms``.
    """
    parts = list(PurePosixPath(rel).parts)
    if not parts or not parts[-1].endswith(SUFFIX):
        raise ValueError(f"{rel}: not a {SUFFIX} file")
    parts[-1] = parts[-1][: -len(SUFFIX)]
    if parts[-1] == "index":
        parts.pop()
    return "/" + "/".join(parts)


@dataclass
class Page:
    path: Path  # the file
    rel: PurePosixPath  # its path under pages/
    display: str  # its path as messages show it
    header: Header
    module: types.ModuleType
    spec: _live.ComponentSpec


def discover(pages_dir: Path) -> list[Path]:
    """Every page file under ``pages_dir``, in path order (hidden ones skipped)."""
    out = []
    for p in sorted(pages_dir.rglob("*" + SUFFIX)):
        rel = p.relative_to(pages_dir)
        if any(part.startswith(".") for part in rel.parts):
            continue
        out.append(p)
    return out


def display_path(path: Path) -> str:
    try:
        return os.path.relpath(path)
    except ValueError:
        return str(path)


def load(path: Path, pages_dir: Path) -> Page:
    """Load one page: split it, run its header as a module, find its class."""
    path = path.resolve()
    rel = PurePosixPath(path.relative_to(pages_dir.resolve()).as_posix())
    display = display_path(path)
    source = path.read_text(encoding="utf-8")
    header = split(source, display)

    modname = "vuka_pages." + ".".join(_ident(part) for part in rel.with_name(rel.name[: -len(SUFFIX)]).parts)
    _di.registry.forget({modname})  # its providers register again as the header runs
    module = types.ModuleType(modname)
    module.__file__ = str(path)
    sys.modules[modname] = module
    compiled = compile(header.code, str(path), "exec", dont_inherit=True)  # not this module's __future__ flags

    before = len(_live.registry)
    token = _live.current_page.set(path)
    try:
        exec(compiled, module.__dict__)
    except VukaError as e:
        raise VukaError(_located(e, path, display)) from None
    finally:
        _live.current_page.reset(token)

    specs = [s for s in _live.registry[before:] if s.page == path]
    if not specs:
        raise VukaError(
            f"{display}:{header.first_line}: the page declares no live component: "
            "a class inheriting vuka.Live, decorated with @vuka.live"
        )
    if len(specs) > 1:
        names = ", ".join(s.name for s in specs)
        raise VukaError(
            f"{display}:{specs[1].source_line or header.first_line}: one live component per page in v0, this one has {names}"
        )
    spec = specs[0]
    spec.route = spec.path if spec.path is not None else folder_route(rel)
    return Page(path=path, rel=rel, display=display, header=header, module=module, spec=spec)


def _ident(part: str) -> str:
    s = re.sub(r"\W", "_", part)
    return "_" + s if s[:1].isdigit() else s


def _located(e: VukaError, path: Path, display: str) -> str:
    """The error's message prefixed with the page line that raised it."""
    msg = str(e)
    if msg.startswith(display):
        return msg
    line = None
    for frame in traceback.extract_tb(e.__traceback__):
        if frame.filename == str(path):
            line = frame.lineno
    return f"{display}:{line}: {msg}" if line else f"{display}: {msg}"
