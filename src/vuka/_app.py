"""An app: its pages loaded, their markup compiled, the manifest derived."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _di, _endpoints, _ir, _pages
from ._errors import VukaError
from ._live import ComponentSpec

#: The manifest version this SDK writes (host protocol v0).
MANIFEST_VERSION = 0

#: compile(markup, filename, display) -> IR tree
Compiler = Callable[[str, str, str], Any]


@dataclass
class App:
    name: str
    pages: list[_pages.Page]
    components: dict[str, ComponentSpec]
    manifest: dict[str, Any]
    #: the providers, checked against every page's handlers
    graph: _di.Graph | None = None


def load_app(
    pages_dir: Path,
    compile_ir: Compiler,
    name: str = "app",
    *,
    previous: App | None = None,
    changed: Collection[Path] = (),
) -> App:
    """Load every page under ``pages_dir`` and derive the app's manifest.

    This is the startup compile step: each header runs (its decorator
    validating the class), each markup compiles to IR, and the IR is
    cross-checked against the class. Then the providers (``@vuka.provide``)
    are checked as a graph, with every handler's injected parameters. Any problem is a :class:`VukaError`
    naming the file and line.

    With ``previous`` (the dev loop's rebuild), a page of ``previous`` whose
    file isn't in ``changed`` is kept as loaded and compiled; the rest load
    afresh. ``previous`` is never modified.
    """
    pages_dir = Path(pages_dir)
    if not pages_dir.is_dir():
        raise VukaError(f"{_pages.display_path(pages_dir)}: no pages folder (pages/**/*{_pages.SUFFIX})")
    files = _pages.discover(pages_dir)
    if not files:
        raise VukaError(f"{_pages.display_path(pages_dir)}: no pages (*{_pages.SUFFIX}) in it")

    kept = {p.path: p for p in previous.pages} if previous is not None else {}
    fresh = {Path(c).resolve() for c in changed}
    for path, gone in kept.items():
        if path not in {f.resolve() for f in files}:
            _endpoints.forget(gone.module.__name__)
    pages: list[_pages.Page] = []
    components: dict[str, ComponentSpec] = {}
    routes: dict[str, _pages.Page] = {}
    for f in files:
        page = kept.get(f.resolve()) if f.resolve() not in fresh else None
        reused = page is not None
        if page is None:
            if f.resolve() in kept:
                _endpoints.forget(kept[f.resolve()].module.__name__)
            page = _pages.load(f, pages_dir)
        spec = page.spec
        if spec.name in components:
            other = components[spec.name]
            raise VukaError(
                f"{page.display}:{spec.source_line}: the component name {spec.name} is taken by "
                f"{_pages.display_path(other.page) if other.page else 'another page'}; component names are app-wide"
            )
        if spec.route in routes:
            raise VukaError(
                f"{page.display}:{spec.source_line}: the route {spec.route} is also {routes[spec.route].display}'s"
            )
        if not reused:
            spec.ir = compile_ir(page.header.markup, page.path.name, page.display)
            _ir.check(spec, spec.ir, page.display, page.header.markup)
        components[spec.name] = spec
        routes[spec.route] = page
        pages.append(page)

    _endpoints.check_routes(routes)
    graph = _di.Graph.build(components)
    return App(name=name, pages=pages, components=components, manifest=manifest_of(name, pages), graph=graph)


def manifest_of(name: str, pages: list[_pages.Page]) -> dict[str, Any]:
    """The component manifest: the routes and each component's IR, state, events and key."""
    m = {
        "v": MANIFEST_VERSION,
        "name": name,
        "routes": [{"path": p.spec.route, "component": p.spec.name} for p in pages],
        "components": [p.spec.manifest() for p in pages],
    }
    if endpoints := _endpoints.manifest():
        m["endpoints"] = endpoints
    return m
