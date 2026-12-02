"""An app: its pages loaded, their markup compiled, the manifest derived."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _di, _endpoints, _guard, _ir, _layouts, _pages
from ._errors import VukaError
from ._live import ComponentSpec

#: The manifest version this SDK writes (host protocol v0).
MANIFEST_VERSION = 0

#: compile(markup, filename, display) -> IR tree; a layout's with layout=True
Compiler = Callable[..., Any]


@dataclass
class App:
    name: str
    pages: list[_pages.Page]
    components: dict[str, ComponentSpec]
    manifest: dict[str, Any]
    #: the providers, checked against every page's handlers
    graph: _di.Graph | None = None
    #: the layouts under layouts/, by name
    layouts: dict[str, _layouts.Layout] = field(default_factory=dict)
    #: the guards the pages name, by name
    guards: dict[str, _guard.GuardSpec] = field(default_factory=dict)
    #: each page's layout chain, by route
    chains: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def caps(self) -> list[str]:
        """The caps the app needs beyond the SDK's own: guards and layouts, when it uses them."""
        out = []
        if any(p.spec.guards for p in self.pages):
            out.append("guards")
        if self.layouts:
            out.append("layouts")
        return out


def load_app(
    pages_dir: Path,
    compile_ir: Compiler,
    name: str = "app",
    *,
    previous: App | None = None,
    changed: Collection[Path] = (),
    css: Path | str | None = None,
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

    The layouts under ``layouts/`` beside ``pages_dir`` compile too, and
    each page's layout chain and guards are checked: a layout or a guard
    no page can find, a field a layout reads that a page it wraps lacks.

    ``css``, the built stylesheet's path (``_css.Stylesheet.output``), is
    the manifest's ``css``: the engine links it from every page.

    A ``public/`` folder beside ``pages_dir`` is the manifest's ``assets``
    (see :func:`public_dir`).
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

    layouts = _layouts.load_layouts(
        _layouts.layouts_dir(pages_dir), compile_ir, previous=previous.layouts if previous is not None else None
    )
    chains: dict[str, tuple[str, ...]] = {}
    guards: dict[str, _guard.GuardSpec] = {}
    for page in pages:
        spec = page.spec
        where = f"{page.display}:{spec.source_line}" if spec.source_line else page.display
        chain = _layouts.chain_of(spec, layouts, where)
        _layouts.check_reads(spec, chain, layouts, where)
        _guard.check_names(spec.guards, where)
        chains[spec.route] = chain
        for g in spec.guards:
            guards[g] = _guard.registry[g]

    _endpoints.check_routes(routes)
    graph = _di.Graph.build(components)
    return App(
        name=name,
        pages=pages,
        components=components,
        manifest=manifest_of(name, pages, layouts, chains, css=css, assets=public_dir(pages_dir)),
        layouts=layouts,
        guards=guards,
        chains=chains,
        graph=graph,
    )


def manifest_of(
    name: str,
    pages: list[_pages.Page],
    layouts: dict[str, _layouts.Layout] | None = None,
    chains: dict[str, tuple[str, ...]] | None = None,
    *,
    css: Path | str | None = None,
    assets: Path | str | None = None,
) -> dict[str, Any]:
    """The component manifest: the routes (with their layout chains and
    guards) and each component's IR, state, events and key, and the
    layouts, the endpoints, the stylesheet and the static assets folder,
    when there are any."""
    routes = []
    for p in pages:
        r: dict[str, Any] = {"path": p.spec.route, "component": p.spec.name}
        chain = (chains or {}).get(p.spec.route, ())
        if chain:
            r["layouts"] = list(chain)
        if p.spec.guards:
            r["guards"] = list(p.spec.guards)
        routes.append(r)
    m: dict[str, Any] = {
        "v": MANIFEST_VERSION,
        "name": name,
        "routes": routes,
        "components": [p.spec.manifest() for p in pages],
    }
    if layouts:
        m["layouts"] = [layouts[n].manifest() for n in sorted(layouts)]
    if endpoints := _endpoints.manifest():
        m["endpoints"] = endpoints
    if css is not None:
        m["css"] = str(css)
    if assets is not None:
        m["assets"] = str(assets)
    return m


def public_dir(pages_dir: Path) -> Path | None:
    """The app's static files: ``public/`` beside ``pages_dir``, when it is
    a folder, as an absolute path (the engine may run elsewhere).

    The engine serves its files at the root as a Go app's static mount
    serves its own — ``public/logo.svg`` at ``/logo.svg``, revalidated by its
    ETag, or cached for good when its name carries a content hash; page
    routes and endpoints win over a file at their path. It opens each file
    as it is asked for, so the dev loop watches nothing there: a changed or
    added file is served as it now is, with no rebuild.
    """
    d = Path(pages_dir).parent / "public"
    return d.resolve() if d.is_dir() else None
