"""An app: its pages loaded, their markup compiled, the manifest derived."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import (
    _api,
    _context,
    _crons,
    _di,
    _endpoints,
    _errorpages,
    _forms,
    _guard,
    _identity,
    _ir,
    _layouts,
    _live,
    _pages,
    _raw,
    _reads,
    _routes,
    _templates,
)
from . import config as _config
from . import jobs as _jobs
from ._errors import VukaError
from ._live import ComponentSpec

#: The manifest version this SDK writes (host protocol v0).
MANIFEST_VERSION = 0


def _graphql_hook(name: str, *args: Any) -> None:
    """``vuka.graphql``'s registries, touched only when the app imported it
    (the SDK itself never loads strawberry)."""
    gql = sys.modules.get("vuka.graphql")
    if gql is not None:
        getattr(gql, name)(*args)

#: compile(markup, filename, display) -> IR tree; a layout's with layout=True,
#: a page's with signals=[names] when it declares vuka.State fields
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
    #: the context processors, by the variable each gives
    processors: dict[str, _context.ProcessorSpec] = field(default_factory=dict)
    #: the error pages under errors/, by name ("404", "default")
    errors: dict[str, _errorpages.ErrorPage] = field(default_factory=dict)
    #: the template components under components/
    templates: _templates.Templates = field(default_factory=_templates.Templates)
    #: the crons (``@vuka.cron``), by name
    crons: dict[str, _crons.CronSpec] = field(default_factory=dict)
    #: the jobs (``@vuka.job``), by name
    jobs: dict[str, _jobs.JobSpec] = field(default_factory=dict)

    def caps(self) -> list[str]:
        """The caps the app needs beyond the SDK's own: guards, layouts, context, error pages, uploads, streams,
        presence, bind (an ``on_change`` hook), the kit, deferred groups, crons and identity, when it uses them.
        The SDK's own (``CAPS``) take the rest — ``cache`` among them, for :mod:`vuka.cache`."""
        out = []
        if any(p.spec.guards for p in self.pages):
            out.append("guards")
        if self.layouts:
            out.append("layouts")
        if self.processors:
            out.append("context")
        if self.errors:
            out.append("errors")
        if any(f.upload is not None for c in self.components.values() for f in c.fields.values()):
            out.append("uploads")
        kinds = {f.kind for p in self.pages for f in p.spec.fields.values()}
        if "stream" in kinds:
            out.append("streams")
        if "presence" in kinds or any(p.spec.has_presence_diff for p in self.pages):
            out.append("presence")
        if any(p.spec.has_on_change for p in self.pages):
            out.append("bind")
        if "form" in kinds or any(p.spec.row_forms for p in self.pages):
            out.append("forms")  # the choices and clean calls
        if _ir.uses_kit([p.spec.ir for p in self.pages] + [lay.ir for lay in self.layouts.values()]):
            out.append("kit")
        if any(p.spec.loaders for p in self.pages):
            out.append("deferred")
        if any(c.synced for c in self.components.values()):
            out.append("signals")  # synced signals: calls carry their values, replies the handlers' writes
        if self.crons:
            out.append("crons")
        if self.jobs:
            out.append("jobs")
        if _identity.loader is not None:
            out.append("identity")  # with the SDK's "session"
        return out


def load_app(
    pages_dir: Path,
    compile_ir: Compiler,
    name: str = "app",
    *,
    previous: App | None = None,
    changed: Collection[Path] = (),
    css: Path | str | None = None,
    project: Path | None = None,
    islands: dict[str, str] | None = None,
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

    ``project`` is the app's folder, where its ``vuka.toml`` is: the
    manifest declares the config sections (``vuka.config``) and the file.
    ``islands`` (``_islands.Islands.manifest()``) is its ``islands``: the
    built islands folder the engine serves.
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
            _raw.forget([gone.module.__name__])
            _crons.registry.forget([gone.module.__name__])
            _jobs.registry.forget([gone.module.__name__])
            _graphql_hook("forget", [gone.module.__name__])
    templates = _templates.load_templates(
        _templates.components_dir(pages_dir), compile_ir, previous=previous.templates if previous is not None else None
    )
    comp_kw: dict[str, Any] = {"components": templates.dir} if templates.decls or templates.live else {}
    if templates.live:
        comp_kw["live"] = templates.live_decls()
    # a kept page calling a component whose declaration changed compiles again
    stale = _templates.affected(previous.templates, templates) if previous is not None else set()
    pages: list[_pages.Page] = []
    components: dict[str, ComponentSpec] = {}
    routes: dict[str, _pages.Page] = {}
    processors = dict(_context.registry)
    variables = _context.variables(processors)
    context = json.dumps(_context.manifest(processors), separators=(",", ":"))
    # the compiler checks the reads of the variables when the app has
    # processors (a vuka taking -context); the SDK checks them either way
    by_context = bool(processors) and getattr(compile_ir, "takes_context", False)
    for f in files:
        page = kept.get(f.resolve()) if f.resolve() not in fresh else None
        reused = page is not None and not (stale & set(_templates.calls(page.spec.ir)))
        if page is None:
            if f.resolve() in kept:
                _endpoints.forget(kept[f.resolve()].module.__name__)
                _raw.forget([kept[f.resolve()].module.__name__])
                _crons.registry.forget([kept[f.resolve()].module.__name__])
                _jobs.registry.forget([kept[f.resolve()].module.__name__])
                _graphql_hook("forget", [kept[f.resolve()].module.__name__])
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
        if reused and by_context and getattr(spec, "_vuka_context", None) != context:
            reused = False  # compiled with other template variables
        if not reused:
            kw = dict(comp_kw)
            if spec.signals:
                kw["signals"] = sorted(spec.signals)
            if spec.imports:
                kw["imports"] = dict(spec.imports)
            if spec.computed:
                # name:html: a method returning vuka.Html, markup a component's vuka.Html prop takes
                kw["methods"] = [n + (":html" if _live.returns_html(spec.computed[n].func) else "") for n in sorted(spec.computed)]
            if by_context:
                kw.update(context=context, state=list(spec.fields))
            spec.ir = compile_ir(page.header.markup, page.path.name, page.display, **kw)
            if by_context:
                spec._vuka_context = context  # type: ignore[attr-defined]
            _compile_texts(spec, compile_ir, page)
        _ir.check(spec, spec.ir, page.display, page.header.markup, variables)
        _templates.check(spec, spec.ir, templates, page.display, page.header.markup)
        components[spec.name] = spec
        routes[spec.route] = page
        pages.append(page)
    for cname, spec in templates.live.items():
        file = templates.files[cname]
        shown = _pages.display_path(file)
        _ir.check(spec, spec.ir, shown, getattr(spec, "markup", ""), variables)
        _templates.check(spec, spec.ir, templates, shown, getattr(spec, "markup", ""))
        components[cname] = spec

    layouts = _layouts.load_layouts(
        _layouts.layouts_dir(pages_dir),
        compile_ir,
        previous=previous.layouts if previous is not None else None,
        context=context if by_context else None,
    )
    document = _layouts.load_head(_layouts.layouts_dir(pages_dir), layouts, getattr(compile_ir, "head", None))
    chains: dict[str, tuple[str, ...]] = {}
    guards: dict[str, _guard.GuardSpec] = {}
    for page in pages:
        spec = page.spec
        where = f"{page.display}:{spec.source_line}" if spec.source_line else page.display
        chain = _layouts.chain_of(spec, layouts, where)
        _layouts.check_reads(spec, chain, layouts, where, variables)
        _guard.check_names(spec.guards, where)
        chains[spec.route] = chain
        for g in spec.guards:
            guards[g] = _guard.registry[g]

    errors = _errorpages.load_error_pages(
        _errorpages.errors_dir(pages_dir), compile_ir, previous=previous.errors if previous is not None else None
    )

    _endpoints.check_routes(routes)
    _api.check_routes(routes)  # no page under a token-only prefix
    if project is not None:
        from .db import auto as _db_auto

        _db_auto(project)  # a [db] table in vuka.toml declares the database (vuka.db)
    _reads.declare([p.spec for p in pages])  # a page's queries (vuka.query) read the database
    _graphql_hook("finalize")  # mounted schemas built with every resolver imported
    graph = _di.Graph.build(components)
    _context.plan(graph, processors)
    crons = _crons.registry.snapshot()
    _crons.plan(graph, crons)
    jobs = _jobs.registry.snapshot()
    _jobs.plan(graph, jobs)
    _identity.plan(graph)
    _endpoints.plan(graph)
    _guard.plan(graph, guards)
    _identity.check_app(pages)
    return App(
        name=name,
        pages=pages,
        components=components,
        manifest=manifest_of(
            name,
            pages,
            layouts,
            chains,
            live=[s.manifest() for s in templates.live.values()],
            css=css,
            processors=processors,
            errors=errors,
            templates=templates.manifest(),
            config=_config.manifest_part(project),
            islands=islands,
            document=document,
            crons=crons,
            jobs=jobs,
            assets=public_dir(pages_dir),
        ),
        layouts=layouts,
        guards=guards,
        chains=chains,
        graph=graph,
        processors=processors,
        errors=errors,
        templates=templates,
        crons=crons,
        jobs=jobs,
    )


def manifest_of(
    name: str,
    pages: list[_pages.Page],
    layouts: dict[str, _layouts.Layout] | None = None,
    chains: dict[str, tuple[str, ...]] | None = None,
    *,
    css: Path | str | None = None,
    processors: dict[str, _context.ProcessorSpec] | None = None,
    config: dict[str, Any] | None = None,
    errors: dict[str, _errorpages.ErrorPage] | None = None,
    templates: list[dict[str, Any]] | None = None,
    islands: dict[str, str] | None = None,
    document: dict[str, Any] | None = None,
    crons: dict[str, _crons.CronSpec] | None = None,
    jobs: dict[str, _jobs.JobSpec] | None = None,
    assets: Path | str | None = None,
    live: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The component manifest: the routes (with their layout chains and
    guards) and each component's IR, state, events and key, and the
    layouts, the endpoints, the stylesheet, the static assets folder,
    the error pages and the islands, when there are any."""
    # the routes' names (vuka._routes): the manifest carries the declared
    # ones, and the engine names the rest by the rule the table follows
    eps = _endpoints.specs()
    _, table = _routes.resolve(
        [(p.spec.route, p.spec.route_name, f"{p.display}:{p.spec.source_line or 1}") for p in pages]
        + [(e.path, e.name, f"{e.where}: {e.method} {e.path}") for e in eps]
    )
    _routes.install(table)
    routes = []
    for p in pages:
        r: dict[str, Any] = {"path": p.spec.route, "component": p.spec.name}
        if p.spec.route_name is not None:
            r["name"] = p.spec.route_name
        chain = (chains or {}).get(p.spec.route, ())
        if chain:
            r["layouts"] = list(chain)
        if p.spec.guards:
            r["guards"] = list(p.spec.guards)
        if p.spec.auth is not None:
            r["auth"] = p.spec.auth.manifest()
        if (c := p.spec.cache_manifest()) is not None:
            r["cache"] = c
        if p.spec.limit is not None:
            r["limit"] = p.spec.limit
        routes.append(r)
    m: dict[str, Any] = {
        "v": MANIFEST_VERSION,
        "name": name,
        "routes": routes,
        "components": [p.spec.manifest() for p in pages] + (live or []),
    }
    if layouts:
        m["layouts"] = [layouts[n].manifest() for n in sorted(layouts)]
    if endpoints := _endpoints.manifest():
        m["endpoints"] = endpoints
    if templates:
        m["templates"] = templates
    if css is not None:
        m["css"] = str(css)
    if assets is not None:
        m["assets"] = str(assets)
    if processors:
        m["context"] = _context.manifest(processors)
    if config:
        m.update(config)  # "config" and "config_file" (vuka.config)
    if errors:
        m["errors"] = _errorpages.manifest(errors)
    if islands is not None:
        m["islands"] = dict(islands)
    if _identity.loader is not None:
        m["identity"] = _identity.loader.manifest()
    if apis := _api.manifest():
        m["api"] = apis
    if raws := _raw.manifest():
        m["raw"] = raws
    m.update(document or {})
    if crons:
        m["crons"] = _crons.manifest(crons)
    if jobs:
        m["jobs"] = _jobs.manifest(jobs)
    if _forms.forms_config is not None:
        m["forms"] = dict(_forms.forms_config)  # vuka.configure_forms
    m.update(_reads.manifest_part([p.spec for p in pages], None))  # "db", for the pages' queries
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


def _compile_texts(spec: ComponentSpec, compile_ir: Compiler, page: _pages.Page) -> None:
    """The page's title and crumbs compiled (``vuka ir -text``) for its manifest."""
    texts = spec.texts()
    if not texts:
        spec.set_texts([])
        return
    compile_texts = getattr(compile_ir, "texts", None)
    where = f"{page.display}:{spec.source_line}" if spec.source_line else page.display
    if compile_texts is None:
        raise VukaError(f"{where}: {spec.name}'s title compiles with vuka ir -text, which this compiler hasn't")
    spec.set_texts(compile_texts(texts, where))
