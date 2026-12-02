"""The template IR: compiling a page's markup with ``vuka ir`` and reading it.

The markup is written to a temporary file of the page's own name with the
header blanked (lines and columns kept), so the compiler's ``file:line:col``
are the page's; the temporary path in its messages is replaced with the
page's path.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ._errors import VukaError, did_you_mean
from ._live import LIFECYCLE, ComponentSpec


class CliCompiler:
    """Compiles markup with the vuka CLI (``vuka ir -compact <file>``; a layout with ``-layout``)."""

    def __init__(self, vuka_bin: str):
        self.vuka_bin = vuka_bin

    def __call__(self, markup: str, filename: str, display: str, *, layout: bool = False) -> Any:
        with tempfile.TemporaryDirectory(prefix="vkir") as d:
            tmp = Path(d) / filename
            tmp.write_text(markup, encoding="utf-8")
            try:
                r = subprocess.run(
                    [self.vuka_bin, "ir", "-compact", *(["-layout"] if layout else []), str(tmp)],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            except OSError as e:
                raise VukaError(f"running {self.vuka_bin} (VUKA_BIN): {e}") from e
            if r.returncode != 0:
                out = (r.stderr or r.stdout).replace(str(tmp), display).rstrip()
                if "unknown command" in out.lower():
                    out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka with the `ir` command?)"
                elif layout and "-layout" in out:
                    out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka whose `ir` takes -layout?)"
                raise VukaError(out)
            try:
                return json.loads(r.stdout)
            except json.JSONDecodeError as e:
                raise VukaError(f"{display}: vuka ir printed something that isn't IR JSON: {e}") from e


# -- reading the IR -------------------------------------------------------


def events(tree: Any) -> Iterator[str]:
    """Every event a tree's send and submit bindings name."""
    for kind, value in _walk(tree, ()):
        if kind == "event":
            yield value


def paths(tree: Any) -> Iterator[list[str]]:
    """Every state path a tree reads (loop variables' paths excluded)."""
    for kind, value in _walk(tree, ()):
        if kind == "path":
            yield value


def _walk(tree: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if not isinstance(tree, dict):
        return
    for d in tree.get("d") or []:
        yield from _dyn(d, scope)


def _operand(op: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if isinstance(op, list):
        yield from _path(op, scope)
    elif isinstance(op, dict) and "p" in op:
        yield from _path(op["p"], scope)


def _path(p: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if isinstance(p, list) and p and p[0] not in scope:
        yield ("path", p)


def _dyn(d: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if not isinstance(d, dict):
        return
    t = d.get("t")
    if t == "v":
        yield from _path(d.get("p"), scope)
    elif t == "cat":
        for part in d.get("parts") or []:
            yield from _operand(part, scope)
    elif t == "if":
        c = d.get("c")
        if isinstance(c, dict) and "op" in c:
            yield from _operand(c.get("l"), scope)
            yield from _operand(c.get("r"), scope)
        else:
            yield from _operand(c, scope)
        yield from _walk(d.get("then"), scope)
        yield from _walk(d.get("else"), scope)
    elif t == "for":
        yield from _path(d.get("over"), scope)
        yield from _walk(d.get("tree"), scope + (d.get("as"),))
    elif t in ("send", "submit"):
        yield ("event", d.get("event"))
        for a in d.get("args") or []:
            yield from _operand(a, scope)
    else:
        yield from _node(d, scope)


#: members of a node that hold neither paths, events nor trees
_PLAIN = frozenset(("t", "component", "esc", "lit", "let", "name", "on"))


def _node(x: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    """The events and paths of a node by its shape alone, whatever its type
    (a call's args, a kit component's props and slots, nodes to come): a
    tree (``s`` and ``d``) is walked, ``{"event": …}`` names an event,
    ``{"p": […]}`` is a path, and a ``let`` binds a name for the ``tree``
    beside it, as a loop's ``as`` does."""
    if isinstance(x, list):
        for e in x:
            yield from _node(e, scope)
        return
    if not isinstance(x, dict):
        return
    if "s" in x and "d" in x:
        yield from _walk(x, scope)
        return
    if isinstance(x.get("p"), list) and len(x) == 1:
        yield from _path(x["p"], scope)
        return
    if isinstance(x.get("event"), str):
        yield ("event", x["event"])
    inner = scope + (x["let"],) if isinstance(x.get("let"), str) else scope
    for k, v in x.items():
        if k not in _PLAIN and k != "event":
            yield from _node(v, inner if k == "tree" else scope)


def uses_kit(tree: Any) -> bool:
    """Whether a tree renders a component of the ui kit (a ``kit`` node)."""
    if isinstance(tree, list):
        return any(uses_kit(e) for e in tree)
    if isinstance(tree, dict):
        return tree.get("t") == "kit" or any(uses_kit(v) for v in tree.values())
    return False


# -- checking the IR against the class ------------------------------------


def check(spec: ComponentSpec, tree: Any, display: str, markup: str) -> None:
    """Every event the markup binds is a method, every path a field."""
    for ev in events(tree):
        if ev in spec.events:
            continue
        line = _line_of(markup, rf"\bon[A-Za-z]*\s*=\s*\{{\s*{re.escape(ev)}\b")
        where = f"{display}:{line}" if line else display
        if ev in LIFECYCLE:
            why = f"{ev} is a lifecycle method, never an event"
        elif ev.startswith("_"):
            why = f"{ev} is private (a leading underscore), so it isn't an event"
        else:
            why = f"{spec.name} has no method {ev}{did_you_mean(ev, spec.events)}"
        raise VukaError(f"{where}: the markup binds the event {ev}, but {why}")
    for p in paths(tree):
        root = p[0]
        if root in spec.fields:
            continue
        line = _line_of(markup, rf"\{{[^}}]*\b{re.escape(root)}\b")
        where = f"{display}:{line}" if line else display
        hint = did_you_mean(root, spec.fields)
        if root in spec.events:
            hint = f" ({root} is a method: a template reads state, so keep the value in a field)"
        raise VukaError(
            f"{where}: the markup reads {'.'.join(map(str, p))}, but {root} isn't a field of {spec.name}{hint}"
        )


def _line_of(markup: str, pattern: str) -> int | None:
    m = re.search(pattern, markup)
    return markup.count("\n", 0, m.start()) + 1 if m else None
