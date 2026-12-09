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
from ._context import BUILTINS, CTX
from ._live import LIFECYCLE, ComponentSpec
from ._pages import display_path


class CliCompiler:
    """Compiles markup with the vuka CLI (``vuka ir -compact <file>``; a layout with ``-layout``,
    a page's signals with ``-signals a,b``, the modules it may call with ``-imports name=path,…``, its computed methods with ``-methods a,b``, a build's islands with ``-islands dir``).
    :meth:`texts` compiles title and crumb templates (``vuka ir -text``),
    :meth:`head` the document's head (``vuka ir -head``).

    With ``context`` — the app's template variables, the manifest's
    ``context`` as JSON — the compiler checks the markup's reads of them
    and of the built-ins (``-context``); with ``state`` too, a page's
    fields (``-state``), which win a read named like a variable.
    ``islands``, the app's islands folder, is what its tags place (``-islands``).
    """

    #: load_app passes context= and state=
    takes_context = True

    def __init__(self, vuka_bin: str, islands: Path | None = None):
        self.vuka_bin = vuka_bin
        self.islands = islands

    def __call__(
        self,
        markup: str,
        filename: str,
        display: str,
        *,
        layout: bool = False,
        components: Path | None = None,
        templates: Path | None = None,
        signals: list[str] | None = None,
        imports: dict[str, str] | None = None,
        methods: list[str] | None = None,
        live: list[dict[str, Any]] | None = None,
        component: Path | None = None,
        context: str | None = None,
        state: list[str] | None = None,
    ) -> Any:
        if templates is not None:
            return self._templates(Path(templates), display, live)
        if component is not None:
            return self._component(Path(component), Path(components), display, live)
        flags = ["-layout"] if layout else []
        flags += ["-live", json.dumps(live, separators=(",", ":"))] if live else []
        flags += ["-components", str(components)] if components is not None else []
        if signals:
            flags += ["-signals", ",".join(signals)]
        if imports:
            flags += ["-imports", ",".join(f"{n}={p}" for n, p in imports.items())]
        if methods:
            flags += ["-methods", ",".join(methods)]
        if context is not None:
            flags += ["-context", context]
            if state is not None and not layout:
                flags.append("-state=" + ",".join(state))
        if self.islands is not None and not layout:
            flags += ["-islands", str(self.islands)]
        return self._file(flags, markup, filename, display, components)

    def head(self, markup: str, filename: str, display: str) -> Any:
        """The document a head file or a root layout compiles to: ``{"head", "lang"}``."""
        return self._file(["-head"], markup, filename, display)

    def texts(self, templates: list[str], display: str) -> list[Any]:
        """Title and crumb templates (``"Room {room}"``) compiled to the manifest's texts, in order."""
        if not templates:
            return []
        args = [a for t in templates for a in ("-text", t)]
        out = self._run(args, display, lambda s: s)
        if not isinstance(out, list) or len(out) != len(templates):
            raise VukaError(f"{display}: vuka ir -text printed {out!r}, not one text per template")
        return out

    def _file(self, flags: list[str], markup: str, filename: str, display: str, components: Path | None = None) -> Any:
        with tempfile.TemporaryDirectory(prefix="vkir") as d:
            tmp = Path(d) / filename
            tmp.write_text(markup, encoding="utf-8")

            def place(out: str) -> str:
                out = out.replace(str(tmp), display)
                return _relative(out, Path(components)) if components is not None else out

            out = self._run([*flags, str(tmp)], display, place)
            _rebase_at(out, str(tmp), display)
            if components is not None:
                _rebase_at(out, str(components), display_path(Path(components)))
            return out

    def _run(self, args: list[str], display: str, place: Any) -> Any:
        try:
            r = subprocess.run(
                [self.vuka_bin, "ir", "-compact", *args],
                capture_output=True,
                text=True,
                timeout=120,
            )
        except OSError as e:
            raise VukaError(f"running {self.vuka_bin} (VUKA_BIN): {e}") from e
        if r.returncode != 0:
            out = place(r.stderr or r.stdout).rstrip()
            if "unknown command" in out.lower():
                out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka with the `ir` command?)"
            else:
                for flag in ("-layout", "-head", "-text", "-components", "-context", "-signals", "-islands", "-imports", "-methods", "-live"):
                    if flag in args and f"flag provided but not defined: {flag}" in out:
                        out += f"\n(is VUKA_BIN={self.vuka_bin} a vuka whose `ir` takes {flag}?)"
            if "-text" in args:
                out = f"{display}: {out}"
            raise VukaError(out)
        try:
            return json.loads(r.stdout)
        except json.JSONDecodeError as e:
            raise VukaError(f"{display}: vuka ir printed something that isn't IR JSON: {e}") from e

    def _component(self, path: Path, dir: Path, display: str, live: list[dict[str, Any]] | None) -> Any:
        """A live component's tree: its own file compiled in place (the header is the
        compiler's to skip), ``vuka ir -compact -live <json> -components <dir> <file>``."""
        flags = ["-live", json.dumps(live or [], separators=(",", ":"))]
        out = self._run([*flags, "-components", str(dir), str(path)], display, lambda s: _relative(s, dir))
        _rebase_at(out, str(dir), display_path(dir))
        return out

    def _templates(self, dir: Path, display: str, live: list[dict[str, Any]] | None = None) -> Any:
        """Every template component under ``dir``: ``vuka ir -compact -components <dir>``."""
        try:
            r = subprocess.run(
                [self.vuka_bin, "ir", "-compact", *(["-live", json.dumps(live, separators=(",", ":"))] if live else []), "-components", str(dir)],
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
            out = json.loads(r.stdout)
        except json.JSONDecodeError as e:
            raise VukaError(f"{display}: vuka ir printed something that isn't component JSON: {e}") from e
        _rebase_at(out, str(dir), display_path(dir))
        return out


def _relative(out: str, dir: Path) -> str:
    """The compiler's output with the components folder's absolute path shown as messages show paths."""
    return out.replace(str(dir), display_path(dir))


def _rebase_at(x: Any, frm: str, to: str) -> None:
    """Rewrites a compiled tree's "at" positions ("file:line") so they name
    the page's path, not the temporary file the markup was compiled from —
    the engine shows them in its render errors."""
    if isinstance(x, dict):
        at = x.get("at")
        if isinstance(at, str) and at.startswith(frm):
            x["at"] = to + at[len(frm):]
        for v in x.values():
            _rebase_at(v, frm, to)
    elif isinstance(x, list):
        for v in x:
            _rebase_at(v, frm, to)


# -- reading the IR -------------------------------------------------------


def events(tree: Any) -> Iterator[str]:
    """Every event a tree's send and submit bindings name."""
    for kind, value in _walk(tree, ()):
        if kind == "event":
            yield value


def awaits(tree: Any) -> Iterator[dict[str, Any]]:
    """Every await node (``<ui.Await>``, ``<ui.Suspense>``) of a tree, outer ones first."""
    for kind, value in _walk(tree, ()):
        if kind == "await":
            yield value


def binds(tree: Any) -> Iterator[str]:
    """Every field a tree's bind:value bindings name."""
    for kind, value in _walk(tree, ()):
        if kind == "bind":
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


def sigvals(tree: Any) -> Iterator[list[str]]:
    """Every synced signal a tree reads where the server renders (``{"sigval": [...]}``, ``ui.ModalOf``'s value)."""
    for kind, value in _walk(tree, ()):
        if kind == "sigval":
            yield value


def _walk(tree: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if not isinstance(tree, dict):
        return
    for d in tree.get("d") or []:
        yield from _dyn(d, scope)
        if isinstance(d, dict) and d.get("t") == "let" and not d.get("set") and isinstance(d.get("name"), str):
            # a statement's name (n := x) is bound for the rest of its tree and the trees inside it
            scope = scope + (d["name"],)


def _operand(op: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if isinstance(op, list):
        yield from _path(op, scope)
    elif isinstance(op, dict):
        yield from _expr(op, scope)
        if "if" in op:
            yield from _expr(op["if"], scope)


def _expr(x: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    """What an expression reads: the paths ({"p"}) and the signals ({"sig"}),
    an operation's ({"op", "args"}) its operands'."""
    if not isinstance(x, dict):
        return
    if "p" in x:
        yield from _path(x["p"], scope)
    if "sig" in x:
        yield ("signal", x["sig"])
    if "sigval" in x:
        yield ("sigval", x["sigval"])
    slot = x.get("slot")
    if isinstance(slot, dict):
        # markup handed to a component (a slot, an action, a markup func): the caller's scope, with its let names
        lets = tuple(n for n in slot.get("let") or () if isinstance(n, str))
        yield from _walk(slot.get("tree"), scope + lets)
    for a in x.get("args") or []:
        yield from _expr(a, scope)
    for st in x.get("then") or []:  # the steps over a call's result
        for a in st.get("args") or [] if isinstance(st, dict) else []:
            yield from _expr(a, scope)
    if "url" in x and isinstance(x.get("query"), dict):  # a link by route name (vuka._routes)
        for q in x["query"].values():
            yield from _expr(q, scope)


#: The root of the paths reading the page's title and crumbs (ui.PageTitle(ctx), ui.PageCrumbs(ctx)).
PAGE_ROOT = "$page"


#: The engine's own names a compiled tree reads: whether the tag gave the component content
#: (``<slot:children>``'s fallback); the page's title and crumbs.
CHILDREN = "__children"
_ENGINE = frozenset((PAGE_ROOT, CHILDREN))


def _path(p: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    if isinstance(p, list) and p and p[0] not in scope and p[0] not in _ENGINE:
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
        # over a list (over) or a count (count: a path, a literal or an expression);
        # as names the item (or the number), index the item's position
        yield from _path(d.get("over"), scope)
        if "count" in d:
            yield from _operand(d.get("count"), scope)
        bound = tuple(n for n in (d.get("as"), d.get("index")) if isinstance(n, str) and n != "_")
        yield from _walk(d.get("tree"), scope + bound)
    elif t == "let":
        # n := x (or, with set, n = x): the value read where it stands; _walk binds the name after it.
        # A markup func (a slot bound to a name) sees its own name, so it may call itself.
        x = d.get("x")
        name = d.get("name")
        own = (name,) if isinstance(x, dict) and "slot" in x and isinstance(name, str) else ()
        yield from _expr(x, scope + own)
    elif t == "cslot":
        # a component renders a slot it was given ({actions}, {row(r, i)}): the slot's path, its let values
        yield from _path(d.get("p"), scope)
        for a in d.get("args") or []:
            yield from _operand(a, scope)
        yield from _walk(d.get("fallback"), scope)
    elif t in ("act", "spread"):
        # an action prop forwarded to an element, a param's attributes spread on one: the prop's path
        yield from _path(d.get("p"), scope)
    elif t == "icon":
        return  # ui.Icon(name, class): constants
    elif t == "show":
        yield from _expr(d.get("x"), scope)
    elif t == "bclass":
        for part in d.get("parts") or []:
            yield from _operand(part, scope)
        on = d.get("on")
        for x in on.values() if isinstance(on, dict) else ():
            yield from _expr(x, scope)
    elif t == "temporary":
        yield from _operand(d.get("of"), scope)
        yield from _walk(d.get("tree"), scope)
    elif t == "lazy":
        yield from _expr(d.get("when"), scope)
        for k in ("tree", "loading", "init"):
            yield from _walk(d.get(k), scope)
    elif t == "fwdel":
        # a component's forward element: its own attributes and content
        for a in d.get("attrs") or []:
            yield from _fwd_attr(a, scope)
        yield from _walk(d.get("kids"), scope)
    elif t == "await":
        # then and the fallback read the page's state; the error tree also
        # its let variable (the error's message), which isn't a field
        yield ("await", d)
        yield from _walk(d.get("then"), scope)
        yield from _walk(d.get("fallback"), scope)
        let = d.get("let")
        yield from _walk(d.get("error"), scope + ((let,) if isinstance(let, str) and let else ()))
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
        if "key" in d:
            yield from _operand(d.get("key"), scope)
        # what the tag passes on to the forward element, and its asChild
        for a in d.get("fwd") or []:
            yield from _fwd_attr(a, scope)
        child = d.get("aschild")
        if isinstance(child, dict):
            for a in child.get("attrs") or []:
                yield from _fwd_attr(a, scope)
            yield from _walk(child.get("kids"), scope)
    elif t == "island":
        for op in (d.get("props") or {}).values():
            yield from _operand(op, scope)
        for ev in (d.get("events") or {}).values():
            yield ("event", ev)
        yield from _walk(d.get("fallback"), scope)
        yield from _walk(d.get("children"), scope)
    elif t == "bindvalue":
        yield ("bind", d.get("field"))
    elif t in ("bind", "battr"):
        yield from _expr(d.get("x"), scope)
    elif t == "js":
        yield from _ops(d.get("ops"), scope)
    else:
        yield from _node(d, scope)


def _fwd_attr(a: Any, scope: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    """An attribute a tag passes on, or a forward element's own: a value, the parts of a text, or a tree."""
    if not isinstance(a, dict):
        return
    if "x" in a:
        yield from _operand(a["x"], scope)
    for part in a.get("parts") or []:
        yield from _operand(part, scope)
    yield from _walk(a.get("tree"), scope)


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


def check(spec: ComponentSpec, tree: Any, display: str, markup: str, variables: Any = None) -> None:
    """Every event the markup binds is a method, every path a field or a
    template variable (``variables``: _context.variables) — a field named
    like a variable wins the read — reading what the variable gives,
    markup written as is (innerHTML) a vuka.Html field's, and every await
    names the class's deferred groups and fields."""
    if CTX in spec.fields:
        raise VukaError(
            f"{display}: {spec.name} declares a field ctx, but ctx is the engine's template built-in, the signed-in "
            'visitor (ctx.user, ctx.can("perm")), so no field takes its name (E0394); name the field otherwise '
            "(did you mean to read the signed-in user, ctx.user?)"
        )
    _check_awaits(spec, tree, display, markup)
    if getattr(spec, "embedded", False) and _reads_children_flag(tree):
        line = _line_of(markup, r"<slot:children\b")
        where = f"{display}:{line}" if line else display
        raise VukaError(
            f"{where}: <slot:children> gives a fallback for the tag's content, and {spec.name} is a live component, "
            "whose content the engine renders without telling it whether there is any: write {children} alone "
            "(a template component, with no Python class, takes the fallback)"
        )
    for ev in events(tree):
        if ev in spec.events or ev in spec.write_names:
            continue
        line = _line_of(markup, rf"\bon[A-Za-z]*\s*=\s*\{{\s*{re.escape(ev)}\b")
        where = f"{display}:{line}" if line else display
        if ev in LIFECYCLE:
            why = f"{ev} is a lifecycle method, never an event"
        elif ev.startswith("_"):
            why = f"{ev} is private (a leading underscore), so it isn't an event"
        else:
            why = f"{spec.name} has no method {ev}{did_you_mean(ev, set(spec.events) | spec.write_names)}"
        raise VukaError(f"{where}: the markup binds the event {ev}, but {why}")
    if variables is None:
        variables = BUILTINS
    check_vars(tree, variables, display, markup, shadow=spec.fields)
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
    for p in sigvals(tree):
        root = p[0] if isinstance(p, list) and p else p
        if root in getattr(spec, "synced", ()):
            continue
        why = (
            f"{root} is the browser's alone: sync it, {root}: vuka.State(sync=True)[…]"
            if root in spec.signals
            else f"{root} isn't a vuka.State field of {spec.name}"
        )
        raise VukaError(f"{display}: the markup reads the signal {root}'s value where the server renders (ui.ModalOf), but {why}")
    for p in signal_paths(tree):
        root = p[0] if isinstance(p, list) and p else p
        if root in spec.signals:
            continue
        raise VukaError(
            f"{display}: the markup binds the signal {root}, but {root} isn't a vuka.State field of {spec.name}"
        )
    for b in binds(tree):
        f = spec.fields.get(b)
        if f is not None and f.bind is not None:
            continue
        line = _line_of(markup, rf"bind:value[.\w]*\s*=\s*\{{\s*{re.escape(b)}\b")
        where = f"{display}:{line}" if line else display
        if f is None:
            why = f"{b} isn't a field of {spec.name}{did_you_mean(b, spec.fields)}"
        else:
            why = f"{spec.name}.{b} isn't bound: mark it {b}: vuka.Bind[{_type_name(f.kind)}]"
        raise VukaError(f"{where}: the markup binds {b} (bind:value={{{b}}}), but {why}")
    for p in paths(tree):
        root = p[0]
        if root in spec.fields and spec.fields[root].kind == "stream":
            line = _line_of(markup, rf"\{{[^}}]*\b{re.escape(root)}\b")
            where = f"{display}:{line}" if line else display
            raise VukaError(
                f"{where}: the markup reads {'.'.join(map(str, p))}, but {root} is a stream, whose rows the page "
                f"keeps: range over {root}.Rows() as its element's only content"
            )
        if root in spec.fields or root in variables or root in getattr(spec, "slots", ()):
            continue
        if root in spec.signals:
            raise VukaError(
                f"{display}: the markup reads {'.'.join(map(str, p))} where the server renders, "
                f"but {root} is a vuka.State signal, which only the browser keeps"
            )
        line = _line_of(markup, rf"\{{[^}}]*\b{re.escape(root)}\b")
        where = f"{display}:{line}" if line else display
        hint = did_you_mean(root, spec.fields) or did_you_mean(root, variables or ())
        if root in spec.events:
            hint = f" ({root} is a method: a template reads state, so keep the value in a field)"
        elif root in spec.write_names:
            hint = f" ({root} is a write (vuka.exec): the markup sends it as an event, onClick={{{root}(…)}})"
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


def _reads_children_flag(x: Any) -> bool:
    """Whether a tree reads the engine's flag for content given (``<slot:children>``'s fallback)."""
    if isinstance(x, list):
        return x == [CHILDREN] or any(_reads_children_flag(e) for e in x)
    if isinstance(x, dict):
        return any(_reads_children_flag(v) for v in x.values())
    return False


def check_vars(tree: Any, variables: Any, display: str, markup: str, *, shadow: Any = ()) -> None:
    """Every read of a template variable in ``tree`` names what it gives: a
    field of its type (fields known), and nothing after a value with no
    members. A root in ``shadow`` (the page's fields) isn't a variable."""
    for p in paths(tree):
        root = p[0]
        if root in shadow or root not in variables or len(p) < 2:
            continue
        fields = variables[root]
        member = str(p[1])
        if fields is None or member in fields:
            continue
        line = _line_of(markup, rf"\b{re.escape(root)}\s*\.\s*{re.escape(member)}\b")
        where = f"{display}:{line}" if line else display
        if not fields:
            raise VukaError(
                f"{where}: the markup reads {'.'.join(map(str, p))}, but the template variable {root} has no fields"
            )
        raise VukaError(
            f"{where}: the markup reads {'.'.join(map(str, p))}, but the template variable {root} has no field "
            f"{member} (its fields: {', '.join(fields)}){did_you_mean(member, fields)}"
        )


def _type_name(kind: str) -> str:
    return {"string": "str", "int": "int", "float": "float", "bool": "bool"}.get(kind, "Any")


def _check_awaits(spec: ComponentSpec, tree: Any, display: str, markup: str) -> None:
    deferred = spec.deferred_fields()
    for node in awaits(tree):
        for g in node.get("groups") or []:
            if g in spec.loaders:
                continue
            line = _line_of(markup, rf"<ui\.Await\b[^>]*\bkey\s*=\s*[\"'{{]\s*{re.escape(str(g))}\b")
            where = f"{display}:{line}" if line else display
            hint = did_you_mean(str(g), spec.loaders)
            if not hint and g in spec.fields:
                hint = f' ({g} is a field; defer it: {g}: vuka.Deferred[…], with a loader @vuka.loads("{g}"))'
            raise VukaError(f'{where}: <ui.Await key="{g}">: {spec.name} defers no group "{g}"{hint}')
        for f in node.get("fields") or []:
            if f in deferred:
                continue
            line = _line_of(markup, rf"<ui\.Suspense\b[^>]*\bfor\s*=\s*\{{[^}}]*\b{re.escape(str(f))}\b")
            where = f"{display}:{line}" if line else display
            if f in spec.fields:
                why = f"{f} is a field of {spec.name}, but not a deferred one (declare it {f}: vuka.Deferred[…])"
            else:
                why = f"{f} isn't a deferred field of {spec.name}{did_you_mean(str(f), deferred)}"
            raise VukaError(f"{where}: <ui.Suspense for={{{f}}}>: {why}")


def _line_of(markup: str, pattern: str) -> int | None:
    m = re.search(pattern, markup)
    return markup.count("\n", 0, m.start()) + 1 if m else None
