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
    """Compiles markup with the vuka CLI (``vuka ir -compact <file>``; a layout with ``-layout``,
    a page's signals with ``-signals a,b``)."""

    def __init__(self, vuka_bin: str):
        self.vuka_bin = vuka_bin

    def __call__(
        self, markup: str, filename: str, display: str, *, layout: bool = False, signals: list[str] | None = None
    ) -> Any:
        with tempfile.TemporaryDirectory(prefix="vkir") as d:
            tmp = Path(d) / filename
            tmp.write_text(markup, encoding="utf-8")
            try:
                r = subprocess.run(
                    [
                        self.vuka_bin,
                        "ir",
                        "-compact",
                        *(["-layout"] if layout else []),
                        *(["-signals", ",".join(signals)] if signals else []),
                        str(tmp),
                    ],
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
                elif signals and "-signals" in out:
                    out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka whose `ir` takes -signals, for vuka.State?)"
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


def signal_paths(tree: Any) -> Iterator[list[str]]:
    """Every signal a tree's bindings read and its chains write."""
    for kind, value in _walk(tree, ()):
        if kind == "signal":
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
    elif t in ("bind", "battr"):
        yield from _expr(d.get("x"), scope)
    elif t == "js":
        yield from _ops(d.get("ops"), scope)


def _expr(x: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if not isinstance(x, dict):
        return
    if "op" in x:
        for a in x.get("args") or []:
            yield from _expr(a, scope)
    elif "sig" in x:
        yield ("signal", x["sig"])
    else:
        yield from _operand(x, scope)


def _ops(ops: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    for op in ops or []:
        if not (isinstance(op, list) and len(op) == 2 and isinstance(op[1], dict)):
            continue
        name, args = op
        if name == "push":
            yield ("event", args.get("event"))
            for a in args.get("args") or []:
                yield from _operand(a, scope)
            for hook in ("before", "on_ok", "on_error", "after"):
                yield from _ops(args.get(hook), scope)
        elif name in ("state_set", "state_toggle", "state_inc"):
            yield ("signal", args.get("sig"))
            yield from _operand(args.get("v"), scope)
        elif name in ("set_value", "set_text"):
            yield from _operand(args.get("value", args.get("text")), scope)
        elif name == "call":
            for a in args.get("args") or []:
                yield from _operand(a, scope)


# -- checking the IR against the class ------------------------------------


def check(spec: ComponentSpec, tree: Any, display: str, markup: str) -> None:
    """Every event the markup binds is a method, every path a field."""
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
    for p in signal_paths(tree):
        root = p[0] if isinstance(p, list) and p else p
        if root in spec.signals:
            continue
        raise VukaError(
            f"{display}: the markup binds the signal {root}, but {root} isn't a vuka.State field of {spec.name}"
        )
    for p in paths(tree):
        root = p[0]
        if root in spec.fields:
            continue
        if root in spec.signals:
            raise VukaError(
                f"{display}: the markup reads {'.'.join(map(str, p))} where the server renders, "
                f"but {root} is a vuka.State signal, which only the browser keeps"
            )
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
