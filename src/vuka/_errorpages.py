"""Error pages: ``errors/*.vuka.html`` beside ``pages/``, what the engine renders for an error.

``errors/404.vuka.html`` answers a 404 — a path no page or endpoint
serves, a guard's ``Refuse("not_found")``, a path parameter that doesn't
convert — ``errors/403.vuka.html`` a 403, and so on for any status
400–599; ``errors/default.vuka.html`` answers every status without a page
of its own. Without one for a status the engine writes its built-in page.

An error page is markup alone (no ``<script lang="python">``) reading
three names: ``status`` (the number), ``statusText`` ("Not Found") and
``message`` (what the visitor may read: a refusal's message; a failure's
own text only in development). It binds no events and renders in the
engine's document, outside any layout::

    <main class="error">
      <h1>{status} {statusText}</h1>
      <p>{message}</p>
    </main>
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _ir
from ._errors import VukaError, did_you_mean
from ._pages import SUFFIX, discover, display_path

#: The page answering every status without one of its own.
DEFAULT = "default"

#: What an error page's markup reads.
FIELDS = ("status", "statusText", "message")

_SCRIPT = re.compile(r"""\A\s*<script\b[^>]*\blang\s*=\s*["']?python""", re.IGNORECASE)


@dataclass
class ErrorPage:
    name: str  # "404", or "default"
    path: Path
    display: str
    source: str
    ir: Any = None

    @property
    def status(self) -> int | None:
        return None if self.name == DEFAULT else int(self.name)

    def manifest(self) -> dict[str, Any]:
        m: dict[str, Any] = {"ir": self.ir}
        if self.status is not None:
            m = {"status": self.status, **m}
        return m


def errors_dir(pages_dir: Path) -> Path:
    """Where an app's error pages are: ``errors/`` beside its ``pages/``."""
    return Path(pages_dir).parent / "errors"


def load_error_pages(
    dir: Path, compile_ir: Any, *, previous: dict[str, ErrorPage] | None = None
) -> dict[str, ErrorPage]:
    """Every error page under ``dir``, compiled and checked (one whose source is unchanged since ``previous`` is kept)."""
    out: dict[str, ErrorPage] = {}
    if not dir.is_dir():
        return out
    for path in discover(dir):
        display = display_path(path)
        if path.parent.resolve() != dir.resolve():
            raise VukaError(f"{display}: error pages sit in errors/ itself, named by their status (errors/404{SUFFIX})")
        name = path.name[: -len(SUFFIX)]
        if name != DEFAULT and not (name.isdigit() and 400 <= int(name) <= 599):
            raise VukaError(
                f"{display}: an error page is named by the status it answers, 400–599 (errors/404{SUFFIX}), "
                f"or default (errors/default{SUFFIX}) for every other{did_you_mean(name, [DEFAULT])}"
            )
        source = path.read_text(encoding="utf-8")
        old = (previous or {}).get(name)
        if old is not None and old.source == source and old.path == path.resolve():
            out[name] = old
            continue
        if _SCRIPT.match(source):
            raise VukaError(
                f'{display}:1: an error page is markup alone, reading {", ".join(FIELDS)} (no <script lang="python">)'
            )
        page = ErrorPage(name=name, path=path.resolve(), display=display, source=source)
        page.ir = compile_ir(source, path.name, display)
        _check(page)
        out[name] = page
    return out


def _check(page: ErrorPage) -> None:
    for ev in _ir.events(page.ir):
        raise VukaError(f"{page.display}: an error page binds no events (it binds {ev}): it renders once, over HTTP")
    for p in _ir.paths(page.ir):
        if p[0] not in FIELDS:
            raise VukaError(
                f"{page.display}: an error page reads {', '.join(FIELDS)}, not {'.'.join(map(str, p))}"
                f"{did_you_mean(str(p[0]), FIELDS)}"
            )


def manifest(pages: dict[str, ErrorPage]) -> list[dict[str, Any]]:
    """The manifest's ``errors``: by status, the default last."""
    named = sorted((p for p in pages.values() if p.status is not None), key=lambda p: p.status or 0)
    return [p.manifest() for p in named] + ([pages[DEFAULT].manifest()] if DEFAULT in pages else [])
