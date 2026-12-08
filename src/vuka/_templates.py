"""Template components: ``components/**/*.vuka.html`` beside ``pages/``.

A template component is markup alone — stateless, no
``<script lang="python">`` — rendered where a page (or another component)
writes its tag: ``<components.Card title={t}>…</components.Card>``. Its
name is its directory's and its file's (``components/order-row.vuka.html``
is ``components.OrderRow``); its params are the names its markup reads,
and ``{children}`` is where the caller's content renders.

The vuka compiler does the work: ``vuka ir -components <dir>`` compiles
every component to a declaration (the manifest's ``templates``), and a
page compiled with ``-components <dir>`` checks its tags against them.
Here the SDK checks what only it knows: that every event a component
binds — through the components it calls — is a method of each page that
renders it, as the engine checks at startup.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _components, _ir
from ._errors import VukaError, did_you_mean
from ._live import LIFECYCLE
from ._pages import SUFFIX, discover, display_path


@dataclass
class Templates:
    """An app's template components, compiled."""

    #: the components folder, resolved; None when the app has none
    dir: Path | None = None
    #: each declaration ({"name", "params", "children", "ir"}) by name, in compile order
    decls: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: each component's file, by name
    files: dict[str, Path] = field(default_factory=dict)
    #: every component file's source, to tell whether the folder changed
    sources: dict[Path, str] = field(default_factory=dict)
    #: the live components (a Python header, @vuka.component), by name; their trees are their specs' ir
    live: dict[str, Any] = field(default_factory=dict)

    def manifest(self) -> list[dict[str, Any]]:
        return list(self.decls.values())

    def live_decls(self) -> list[dict[str, Any]]:
        """``vuka ir -live``'s list: each live component and its props."""
        return [_components.declaration(s) for s in self.live.values()]

    def known(self) -> set[str]:
        return set(self.decls) | set(self.live)


def components_dir(pages_dir: Path) -> Path:
    """Where an app's template components are: ``components/`` beside its ``pages/``."""
    return Path(pages_dir).parent / "components"


def template_name(path: Path) -> str:
    """The component a template file declares: its directory's name and the
    type name its file's name gives (``order-row.vuka.html`` → ``OrderRow``)."""
    stem = path.name[: -len(SUFFIX)]
    out, up = [], True
    for ch in stem:
        if ch in "_-.[]":
            up = True
        elif up:
            out.append(ch.upper())
            up = False
        else:
            out.append(ch)
    return f"{path.parent.name}.{''.join(out)}"


def load_templates(dir: Path, compile_ir: Any, *, previous: Templates | None = None) -> Templates:
    """Every template under ``dir``, compiled with ``compile_ir(..., templates=dir)``.

    The folder compiles as one: kept from ``previous`` when no file of it changed."""
    dir = Path(dir)
    if not dir.is_dir():
        return Templates()
    files = discover(dir)
    if not files:
        return Templates()
    root = dir.resolve()
    sources = {p.resolve(): p.read_text(encoding="utf-8") for p in files}
    for py in dir.rglob("*.py"):  # a class beside its markup: an edit or a stray file changes the folder
        sources[py.resolve()] = py.read_text(encoding="utf-8")
    if previous is not None and previous.dir == root and previous.sources == sources:
        return previous
    out = Templates(dir=root, sources=sources)
    markups = {_components.sibling(p): p for p in files if _components.sibling(p) is not None}
    for py in sorted(dir.rglob("*.py")):
        if py not in markups:
            raise VukaError(
                f"{display_path(py)}:1: no markup beside it: a component's class pairs with a {py.stem}.vuka.html "
                "(hyphens in its name as underscores) in the same folder"
            )
    for p in files:
        py = _components.sibling(p)
        if py is not None or _components.is_live(sources[p.resolve()]):
            spec = (
                _components.load_pair(py, p, template_name(p))
                if py is not None
                else _components.load(p, template_name(p))
            )
            if spec.name in out.live:
                raise VukaError(f"{display_path(p)}: the component {spec.name} is declared twice")
            out.live[spec.name] = spec
            out.files[spec.name] = p.resolve()
    live = out.live_decls()
    decls = compile_ir("", "", display_path(dir), templates=root, **({"live": live} if live else {}))
    if not isinstance(decls, list):
        raise VukaError(f"{display_path(dir)}: vuka ir printed something that isn't a list of components")
    by_file = {template_name(p): p.resolve() for p in files}
    for spec in out.live.values():
        spec.ir = compile_ir("", out.files[spec.name].name, display_path(out.files[spec.name]), components=root, component=out.files[spec.name], live=live)
    for d in decls:
        if not isinstance(d, dict) or not isinstance(d.get("name"), str):
            raise VukaError(f"{display_path(dir)}: vuka ir printed a component without a name: {d!r}")
        out.decls[d["name"]] = d
        if d["name"] in by_file:
            out.files[d["name"]] = by_file[d["name"]]
    return out


def calls(tree: Any) -> Iterator[str]:
    """Every component a tree calls (in call children too)."""
    for kind, value in _ir._walk(tree, ()):
        if kind == "call" and isinstance(value, str):
            yield value


def affected(old: Templates | None, new: Templates) -> set[str]:
    """The components whose declaration changed between two builds (added and
    removed ones too), with every component calling one of them."""
    before = {**old.decls, **{n: s.ir for n, s in old.live.items()}} if old is not None else {}
    after = {**new.decls, **{n: s.ir for n, s in new.live.items()}}
    before_live = {d["name"]: d for d in old.live_decls()} if old is not None else {}
    after_live = {d["name"]: d for d in new.live_decls()}
    out = {n for n in before.keys() | after.keys() if before.get(n) != after.get(n) or before_live.get(n) != after_live.get(n)}
    grew = True
    while grew:
        grew = False
        for n, ir in after.items():
            if n not in out and any(c in out for c in calls(ir.get("ir") if n in new.decls else ir)):
                out.add(n)
                grew = True
    return out


def check(spec: Any, tree: Any, templates: Templates, display: str, markup: str) -> None:
    """Every component the page calls exists, and every event those
    components bind (through the components they call) is the page's."""
    for name in calls(tree):
        if name not in templates.decls and name not in templates.live:
            short = name.rsplit(".", 1)[-1]
            line = _ir._line_of(markup, rf"<(?:{re.escape(name)}|{re.escape(short)})\b")
            where = f"{display}:{line}" if line else display
            have = (
                f" (components/ has {', '.join(sorted(templates.decls))})"
                if templates.decls
                else " (there is no components/ folder, or it is empty)"
            )
            raise VukaError(f"{where}: <{name}> names no component{did_you_mean(name, templates.decls)}{have}")
    seen: set[str] = set()
    todo = list(calls(tree))
    while todo:
        name = todo.pop()
        if name in seen or name not in templates.decls:  # a live component's events are its own
            continue
        seen.add(name)
        ir = templates.decls[name].get("ir")
        for ev in _ir.events(ir):
            if ev not in spec.events:
                _unknown_event(spec, name, ev, templates, display)
        todo.extend(calls(ir))


def _unknown_event(spec: Any, name: str, ev: str, templates: Templates, display: str) -> None:
    path = templates.files.get(name)
    where = display_path(path) if path else name
    if path is not None:
        try:
            line = _ir._line_of(path.read_text(encoding="utf-8"), rf"\bon[A-Za-z]+\s*=\s*\{{\s*{re.escape(ev)}\b")
        except OSError:
            line = None
        if line:
            where = f"{where}:{line}"
    if ev in LIFECYCLE:
        why = f"{ev} is a lifecycle method, never an event"
    elif ev.startswith("_"):
        why = f"{ev} is private (a leading underscore), so it isn't an event"
    else:
        why = f"{spec.name} has no method {ev}{did_you_mean(ev, spec.events)}"
    raise VukaError(f"{where}: the component {name} binds the event {ev}, and {display} renders it, but {why}")
