"""Layouts: ``layouts/**/*.vuka.html`` beside ``pages/``, the markup around pages.

A layout is markup alone — no ``<script lang="python">``: layouts are
stateless in this version — with ``{children}`` where the page renders,
once, outside any ``if`` or ``for``. It reads the state of the page it
wraps by the same bare paths as the page's markup, so every field it reads
must be one of each page it wraps; it binds no events. Its name is its
path under ``layouts/`` without the suffix (``layouts/admin/panel.vuka.html``
is ``admin/panel``). A page names its chain, outermost first, with
``@vuka.live(layout="site")`` or ``layout=("site", "admin/panel")``;
without ``layout=``, a page renders in ``layouts/default.vuka.html`` when
there is one, and ``layout=None`` renders it in none.

Layouts compile with ``vuka ir -layout``; the manifest carries them and
each route's chain, and the engine renders the chain around the page.

The document's head: ``layouts/head.vuka.html`` is markup every page's
``<head>`` holds (no layout), or a root layout writes the document —
``<html lang="…"><head>…</head><body>…{children}…</body></html>`` — its
``<body>`` the layout, its ``<head>`` and lang the document's. Both
compile with ``vuka ir -head``; an app has one head.
Layouts with state of their own, a load step or events come later.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from . import _ir
from ._errors import VukaError, did_you_mean
from ._context import BUILTINS
from ._pages import SUFFIX, discover, display_path

#: A page without layout= renders in this layout, when the app has it.
DEFAULT = "default"

#: layouts/head.vuka.html: the document's head, not a layout.
HEAD = "head"

_DOCUMENT = re.compile(r"<html[\s>]", re.IGNORECASE)

_SCRIPT = re.compile(r"""\A\s*<script\b[^>]*\blang\s*=\s*["']?python""", re.IGNORECASE)


@dataclass
class Layout:
    name: str
    path: Path
    display: str
    source: str
    ir: Any = None
    #: the template variables it was compiled with (vuka ir -context), as JSON
    context: str | None = None

    def reads(self, variables: Any = ()) -> list[str]:
        """The state fields the layout reads, sorted: a root naming a
        template variable reads the variable (a layout has no state of its
        own to shadow it)."""
        return sorted({p[0] for p in _ir.paths(self.ir) if p[0] not in variables})

    def manifest(self) -> dict[str, Any]:
        return {"name": self.name, "ir": self.ir}

    def is_document(self) -> bool:
        """Whether the layout writes the document, ``<html>`` and its ``<head>``: a root layout."""
        return bool(_DOCUMENT.search(self.source))


def layouts_dir(pages_dir: Path) -> Path:
    """Where an app's layouts are: ``layouts/`` beside its ``pages/``."""
    return Path(pages_dir).parent / "layouts"


def load_layouts(
    dir: Path, compile_ir: Any, *, previous: dict[str, Layout] | None = None, context: str | None = None
) -> dict[str, Layout]:
    """Every layout under ``dir``, compiled (a layout whose source and
    ``context`` — the template variables, as ``vuka ir -context`` takes
    them — are unchanged since ``previous`` is kept)."""
    out: dict[str, Layout] = {}
    if not dir.is_dir():
        return out
    for path in discover(dir):
        rel = PurePosixPath(path.resolve().relative_to(dir.resolve()).as_posix())
        name = str(rel)[: -len(SUFFIX)]
        if name == HEAD:
            continue  # the document's head (load_head)
        display = display_path(path)
        source = path.read_text(encoding="utf-8")
        old = (previous or {}).get(name)
        if old is not None and old.source == source and old.path == path.resolve() and old.context == context:
            out[name] = old
            continue
        if _SCRIPT.match(source):
            raise VukaError(
                f"{display}:1: a layout is markup alone: layouts are stateless, reading the state of "
                'the page they wrap (no <script lang="python">)'
            )
        layout = Layout(name=name, path=path.resolve(), display=display, source=source, context=context)
        if context is not None and getattr(compile_ir, "takes_context", False):
            layout.ir = compile_ir(source, path.name, display, layout=True, context=context)
        else:
            layout.ir = compile_ir(source, path.name, display, layout=True)
        _check_slot(layout)
        out[name] = layout
    return out


def load_head(dir: Path, layouts: dict[str, Layout], compile_head: Any) -> dict[str, Any]:
    """The document's head and lang, ``{"head", "lang"}`` (either absent):
    ``layouts/head.vuka.html``'s, or the root layout's; {} with neither."""
    sources = []
    head = dir / (HEAD + SUFFIX)
    if head.is_file():
        sources.append((head.read_text(encoding="utf-8"), head.name, display_path(head)))
    for n in sorted(layouts):
        if layouts[n].is_document():
            sources.append((layouts[n].source, layouts[n].path.name, layouts[n].display))
    if not sources:
        return {}
    if compile_head is None:
        raise VukaError(f"{sources[0][2]}: the document's head compiles with vuka ir -head, which this compiler hasn't")
    docs = [(compile_head(src, fname, display) or {}, display) for src, fname, display in sources]
    first, where = docs[0]
    for d, display in docs[1:]:
        if d != first:
            raise VukaError(
                f"{display}: a second document head (beside {where}): an app's pages share one <head> and lang, "
                "layouts/head.vuka.html or one root layout's"
            )
    return {k: v for k, v in first.items() if k in ("head", "lang") and v}


def _check_slot(layout: Layout) -> None:
    n = sum(1 for d in (layout.ir or {}).get("d") or [] if isinstance(d, dict) and d.get("t") == "slot")
    if n != 1:
        raise VukaError(f"{layout.display}: a layout renders the page where it writes {{children}}, once")


def chain_of(spec: Any, layouts: dict[str, Layout], where: str) -> tuple[str, ...]:
    """A page's layout chain, outermost first, its names checked."""
    names = spec.layouts
    if names is None:
        return (DEFAULT,) if DEFAULT in layouts else ()
    seen: set[str] = set()
    for n in names:
        if n not in layouts:
            have = (
                f" (layouts/ has {', '.join(sorted(layouts))})"
                if layouts
                else " (there is no layouts/ folder, or it is empty)"
            )
            raise VukaError(f"{where}: no layout named {n}{did_you_mean(n, layouts)}{have}")
        if n in seen:
            raise VukaError(f"{where}: layout {n} twice in the chain")
        seen.add(n)
    return tuple(names)


def check_reads(
    spec: Any, chain: tuple[str, ...], layouts: dict[str, Layout], where: str, variables: Any = None
) -> None:
    """Every field a page's layouts read is one of the page's; their reads
    of ``variables`` (_context.variables) name what the variables give."""
    for n in chain:
        if variables is None:
            variables = BUILTINS
        _ir.check_vars(layouts[n].ir, variables, layouts[n].display, layouts[n].source, shadow=())
        for f in layouts[n].reads(variables):
            if f not in spec.fields:
                raise VukaError(
                    f"{layouts[n].display}: the layout reads {f}, but {f} isn't a field of {spec.name} "
                    f"({where}), which renders in it{did_you_mean(f, spec.fields)}"
                )
