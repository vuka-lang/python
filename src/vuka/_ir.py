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
    elif isinstance(op, dict):
        yield from _expr(op, scope)
        if "if" in op:
            yield from _expr(op["if"], scope)


def _expr(x: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    """The paths an expression reads: {"p"}, or an operation's {"op", "args"}."""
    if not isinstance(x, dict):
        return
    if "p" in x:
        yield from _path(x["p"], scope)
    for a in x.get("args") or []:
        yield from _expr(a, scope)


def _path(p: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if isinstance(p, list) and p and p[0] not in scope:
        yield ("path", p)


def _dyn(d: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if not isinstance(d, dict):
        return
    t = d.get("t")
    if t == "v":
        yield from _path(d.get("p"), scope)
        if d.get("esc") == "html":
            yield ("html", d.get("p"))
    elif t in ("expr", "attr"):
        yield from _expr(d.get("x"), scope)
    elif t == "style":
        yield from _expr(d.get("style"), scope)
        for prop in d.get("props") or []:
            yield from _expr(prop.get("x") if isinstance(prop, dict) else None, scope)
    elif t == "cat":
        for part in d.get("parts") or []:
            yield from _operand(part, scope)
    elif t == "if":
        c = d.get("c")
        if isinstance(c, dict) and "args" in c:
            yield from _expr(c, scope)
        elif isinstance(c, dict) and "op" in c:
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


# -- checking the IR against the class ------------------------------------


def check(spec: ComponentSpec, tree: Any, display: str, markup: str) -> None:
    """Every event the markup binds is a method, every path a field, and
    markup written as is (innerHTML) a vuka.Html field's."""
    for ev in events(tree):
        if ev in spec.events:
            continue
        line = _line_of(markup, rf"\bon[A-Za-z]+\s*=\s*\{{\s*{re.escape(ev)}\b")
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
    for kind, p in _walk(tree, ()):
        if kind != "html":
            continue
        root = p[0]
        f = spec.fields.get(root)
        if f is not None and f.kind == "html":
            continue
        line = _line_of(markup, rf"innerHTML\s*=\s*\{{\s*{re.escape(root)}\b")
        where = f"{display}:{line}" if line else display
        what = f"{root} is a {f.kind} field" if f is not None else f"{root} isn't a field of {spec.name}"
        raise VukaError(
            f"{where}: innerHTML={{{root}}} writes markup as is, so {root} must be a vuka.Html field "
            f"({root}: vuka.Html), the app's mark that it trusts the markup; {what}"
        )


def _line_of(markup: str, pattern: str) -> int | None:
    m = re.search(pattern, markup)
    return markup.count("\n", 0, m.start()) + 1 if m else None
