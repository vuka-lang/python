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


def param(f: _live.FieldSpec) -> str:
    """A prop's type as the compiler declares it: a literal given a tag is checked against it."""
    if f.kind in ("string", "int", "float", "bool"):
        return f.kind
    if isinstance(f.default, (list, tuple)):
        return "list"
    if isinstance(f.default, dict):
        return "object"
    return "any"


def declaration(spec: _live.ComponentSpec) -> dict[str, object]:
    """``vuka ir -live``'s entry for the component: its name and props."""
    return {
        "name": spec.name,
        "params": [{"name": f.name, "type": param(f)} for f in spec.fields.values() if f.prop],
    }
