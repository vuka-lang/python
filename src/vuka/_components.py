"""Live components: ``components/<name>.vuka.html`` files with a Python header.

A template component with no header is markup alone (``_templates``). One
whose first element is ``<script lang="python">`` declares a class
decorated ``@vuka.component``: each placement of its tag is an instance
with state of its own, kept by the engine between the instance's events
(vuka-lang/ui's embedded live components). The class's public annotated
fields are its props, set by the tag; its underscore fields are its server
state; its public methods are its events; ``mount``, ``update`` and
``info`` are its lifecycle, as a page's.
"""

from __future__ import annotations

import re
import sys
import types
from pathlib import Path

from . import _live
from ._errors import VukaError
from ._pages import display_path, split

_OPEN = re.compile(r"\A\s*<script\b[^>]*\blang\s*=\s*[\"']?python", re.IGNORECASE)


def is_live(source: str) -> bool:
    """Whether a component file's first element is a Python header."""
    return _OPEN.match(source) is not None


def load(path: Path, name: str) -> _live.ComponentSpec:
    """Run the header of the component file ``path`` and take its ``@vuka.component`` class, named ``name``."""
    path = path.resolve()
    display = display_path(path)
    header = split(path.read_text(encoding="utf-8"), display)
    module = types.ModuleType("vuka_components." + name.replace(".", "_"))
    module.__file__ = str(path)
    sys.modules[module.__name__] = module
    compiled = compile(header.code, str(path), "exec", dont_inherit=True)
    before = len(_live.registry)
    token = _live.current_page.set(path)
    try:
        exec(compiled, module.__dict__)
    finally:
        _live.current_page.reset(token)
    specs = [s for s in _live.registry[before:] if s.page == path]
    if any(not s.embedded for s in specs):
        raise VukaError(f"{display}: a component's class is declared @vuka.component, not @vuka.live: a page is routed")
    if not specs:
        raise VukaError(
            f"{display}:{header.first_line}: the component declares no class: "
            "a class inheriting vuka.Live, decorated with @vuka.component"
        )
    if len(specs) > 1:
        raise VukaError(f"{display}:{specs[1].source_line or header.first_line}: one class per component file")
    spec = specs[0]
    spec.name = name
    spec.markup = header.markup  # type: ignore[attr-defined]
    return spec


def sibling(path: Path) -> Path | None:
    """The ``x.py`` beside ``x.vuka.html``, when there is one."""
    py = path.with_name(path.name[: -len(".vuka.html")].replace("-", "_") + ".py")
    return py if py.is_file() else None


def load_pair(py: Path, markup: Path, name: str) -> _live.ComponentSpec:
    """The class of ``components/x.py``, paired with ``components/x.vuka.html`` by where it sits:
    one ``@vuka.component`` class, named as the file is (``order-row`` is ``OrderRow``)."""
    py = py.resolve()
    display = display_path(py)
    if is_live(markup.read_text(encoding="utf-8")):
        raise VukaError(
            f"{display_path(markup)}:1: {display_path(markup)} has its own Python header and {display} pairs "
            "with it: a component's class is in the header or in the file beside it, not both"
        )
    module = types.ModuleType("vuka_components." + name.replace(".", "_"))
    module.__file__ = str(py)
    sys.modules[module.__name__] = module
    compiled = compile(py.read_text(encoding="utf-8"), str(py), "exec", dont_inherit=True)
    before = len(_live.registry)
    token = _live.current_page.set(py)
    try:
        exec(compiled, module.__dict__)
    finally:
        _live.current_page.reset(token)
    specs = [s for s in _live.registry[before:] if s.page == py]
    if any(not s.embedded for s in specs):
        raise VukaError(f"{display}:{specs[0].source_line or 1}: a component's class is declared @vuka.component, not @vuka.live")
    if not specs:
        raise VukaError(f"{display}:1: pairs with {display_path(markup)} and declares no @vuka.component class")
    if len(specs) > 1:
        names = ", ".join(s.cls.__name__ for s in specs)
        raise VukaError(
            f"{display}:{specs[1].source_line or 1}: {len(specs)} component classes ({names}) pair with "
            f"{display_path(markup)}: a file has one"
        )
    spec = specs[0]
    want = name.rsplit(".", 1)[-1]
    if spec.cls.__name__ != want:
        raise VukaError(
            f"{display}:{spec.source_line or 1}: the class {spec.cls.__name__} pairs with {display_path(markup)}, "
            f"which is the component {want}: name the class {want}, or the file for the class"
        )
    spec.name = name
    spec.markup = markup.read_text(encoding="utf-8")  # type: ignore[attr-defined]
    return spec


def param(f: _live.FieldSpec) -> str:
    """A prop's type as the compiler declares it: a literal given a tag is checked against it,
    and a vuka.Html prop takes only markup the caller trusts."""
    if f.kind in ("string", "int", "float", "bool", "html"):
        return f.kind
    if isinstance(f.default, (list, tuple)):
        return "list"
    if isinstance(f.default, dict):
        return "object"
    return "any"


def declaration(spec: _live.ComponentSpec) -> dict[str, object]:
    """``vuka ir -live``'s entry for the component: its name and props."""
    params: list[dict[str, object]] = [{"name": f.name, "type": param(f)} for f in spec.fields.values() if f.prop]
    for name, args in spec.slots.items():
        params.append({"name": name, "type": "slot", **({"args": args} if args is not None else {})})
    out: dict[str, object] = {"name": spec.name, "params": params}
    if spec.signals:
        out["signals"] = sorted(spec.signals)  # its own browser state, as a page's -signals
    return out
