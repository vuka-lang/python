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
from ._flash import ENGINE_VARS
from ._live import LIFECYCLE, ComponentSpec
from ._pages import display_path


class CliCompiler:
    """Compiles markup with the vuka CLI (``vuka ir -compact <file>``; a layout with ``-layout``)."""

    def __init__(self, vuka_bin: str):
        self.vuka_bin = vuka_bin

    def __call__(
        self,
        markup: str,
        filename: str,
        display: str,
        *,
        layout: bool = False,
        components: Path | None = None,
        templates: Path | None = None,
    ) -> Any:
        if templates is not None:
            return self._templates(Path(templates), display)
        extra = ["-components", str(components)] if components is not None else []
        with tempfile.TemporaryDirectory(prefix="vkir") as d:
            tmp = Path(d) / filename
            tmp.write_text(markup, encoding="utf-8")
            try:
                r = subprocess.run(
                    [self.vuka_bin, "ir", "-compact", *(["-layout"] if layout else []), *extra, str(tmp)],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            except OSError as e:
                raise VukaError(f"running {self.vuka_bin} (VUKA_BIN): {e}") from e
            if r.returncode != 0:
                out = (r.stderr or r.stdout).replace(str(tmp), display).rstrip()
                if components is not None:
                    out = _relative(out, Path(components))
                if "unknown command" in out.lower():
                    out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka with the `ir` command?)"
                elif components is not None and "not defined: -components" in out:
                    out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka whose `ir` takes -components?)"
                elif layout and "-layout" in out:
                    out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka whose `ir` takes -layout?)"
                raise VukaError(out)
            try:
                return json.loads(r.stdout)
            except json.JSONDecodeError as e:
                raise VukaError(f"{display}: vuka ir printed something that isn't IR JSON: {e}") from e

    def _templates(self, dir: Path, display: str) -> Any:
        """Every template component under ``dir``: ``vuka ir -compact -components <dir>``."""
        try:
            r = subprocess.run(
                [self.vuka_bin, "ir", "-compact", "-components", str(dir)],
                check=False,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except OSError as e:
            raise VukaError(f"running {self.vuka_bin} (VUKA_BIN): {e}") from e
        if r.returncode != 0:
            out = _relative((r.stderr or r.stdout).rstrip(), dir)
            if "not defined: -components" in out:
                out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka whose `ir` takes -components?)"
            raise VukaError(out)
        try:
            return json.loads(r.stdout)
        except json.JSONDecodeError as e:
            raise VukaError(f"{display}: vuka ir printed something that isn't component JSON: {e}") from e


def _relative(out: str, dir: Path) -> str:
    """The compiler's output with the components folder's absolute path shown as messages show paths."""
    return out.replace(str(dir), display_path(dir))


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
    elif t == "upload":
        yield ("upload", d.get("field"))
    elif t == "stream":
        p = d.get("p")
        if isinstance(p, list) and p:
            yield ("stream", p[0])
    elif t == "rows":
        over = d.get("over")
        if isinstance(over, list) and over:
            yield ("stream", over[0])
        yield from _walk(d.get("tree"), scope + (d.get("as"),))
    elif t in ("send", "submit"):
        yield ("event", d.get("event"))
        for a in d.get("args") or []:
            yield from _operand(a, scope)
    elif t == "call":
        # a template component: its args and its children read the caller's scope
        yield ("call", d.get("component"))
        args = d.get("args")
        for a in args.values() if isinstance(args, dict) else ():
            yield from _operand(a, scope)
        yield from _walk(d.get("children"), scope)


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
    for kind, name in _walk(tree, ()):
        if kind == "upload" and not (name in spec.fields and spec.fields[name].upload is not None):
            line = _line_of(markup, rf"\bupload\s*=\s*\{{\s*{re.escape(str(name))}\b")
            where = f"{display}:{line}" if line else display
            if name in spec.fields:
                why = f"{name} is a {spec.fields[name].kind} field: declare it {name}: vuka.Upload"
            else:
                why = f"{name} isn't a field of {spec.name}{did_you_mean(str(name), spec.fields)}"
            raise VukaError(f"{where}: the markup renders an upload control for {name}, but {why}")
        if kind != "stream":
            continue
        f = spec.fields.get(name)
        if f is None or f.kind != "stream":
            line = _line_of(markup, rf"\b{re.escape(name)}\.Rows\(\)")
            where = f"{display}:{line}" if line else display
            what = "isn't a field" if f is None else f"is a {f.kind} field"
            raise VukaError(
                f"{where}: the markup ranges over {name}.Rows(), but {name} {what} of {spec.name}: "
                f"declare it a stream, {name}: vuka.Stream[Row]"
            )
    for p in paths(tree):
        root = p[0]
        if root in spec.fields and spec.fields[root].kind == "stream":
            line = _line_of(markup, rf"\{{[^}}]*\b{re.escape(root)}\b")
            where = f"{display}:{line}" if line else display
            raise VukaError(
                f"{where}: the markup reads {'.'.join(map(str, p))}, but {root} is a stream, whose rows the page "
                f"keeps: range over {root}.Rows() as its element's only content"
            )
        if root in spec.fields or root in ENGINE_VARS:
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
