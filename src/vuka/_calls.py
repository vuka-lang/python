"""Calls from markup: the engine's ``call`` (cap ``call``).

A page's markup calls what the page declares callable, in any expression::

    @vuka.live(imports=[money, "app.workflow"])
    class Order(vuka.Live):
        fee: int = 0

        @vuka.computed
        def crumbs(self) -> list: ...

    <p>{money.format(fee, "TZS")} {workflow.label(state).upper()} {crumbs()}</p>

``imports=`` lists the modules the markup may call — the Python
counterpart of a Go page's imports-only ``<script lang="go">`` — and every
public function, class, constant and variable of one is callable by its
name. A ``@vuka.computed`` method is a value-returning method of the page
itself, called on an instance built from the page's state. Arguments and
results are data: what JSON holds, plus dataclasses, dates and the like,
written as JSON. A constant or a variable is a call of no arguments; the
steps after a call are a method called on its result or an attribute (or a
key, for a dict) read from it. The calls run when the page renders, so a
call that waits holds the render.
"""

from __future__ import annotations

import dataclasses
import datetime
import decimal
import enum
import importlib
import inspect
import sys
import uuid
from collections.abc import Callable
from typing import Any

from . import _aio
from ._errors import HandlerError, UserError, VukaError, did_you_mean

#: Every module a page declared callable, by its dotted name.
declared: set[str] = set()


def module_name(m: Any, where: str) -> tuple[str, str]:
    """The markup name and dotted path of an ``imports=`` entry: a module, or its dotted name."""
    if isinstance(m, str):
        path = m.strip()
        if not path:
            raise VukaError(f"{where}: an empty module name in imports")
        try:
            importlib.import_module(path)
        except ImportError as e:
            raise VukaError(f"{where}: imports names {path!r}, which doesn't import: {e}") from None
    elif inspect.ismodule(m):
        path = m.__name__
    else:
        raise VukaError(f"{where}: imports lists modules (or their dotted names), not {type(m).__name__} {m!r}")
    return path.rsplit(".", 1)[-1], path


def imports_of(imports: Any, where: str) -> dict[str, str]:
    """``imports=``'s modules by the name markup calls them: a list (each by its last
    name) or a dict of name → module, as dotted paths."""
    if imports is None:
        return {}
    items: list[tuple[str | None, Any]]
    if isinstance(imports, dict):
        items = list(imports.items())
    elif isinstance(imports, (list, tuple)):
        items = [(None, m) for m in imports]
    else:
        raise VukaError(f"{where}: imports is a list of modules or a dict of name: module, not {imports!r}")
    out: dict[str, str] = {}
    for alias, m in items:
        name, path = module_name(m, where)
        name = alias if alias is not None else name
        if not isinstance(name, str) or not name.isidentifier():
            raise VukaError(f"{where}: {name!r} isn't a name markup can call a module by")
        if name in out and out[name] != path:
            raise VukaError(f"{where}: imports names {name} twice ({out[name]} and {path})")
        out[name] = path
        declared.add(path)
    return out


def failed(name: str, message: str) -> HandlerError:
    return HandlerError("call_failed", f"{name}: {message}")


def run(params: dict[str, Any], run_self: Callable[[dict[str, Any]], Any] | None = None) -> Any:
    """The engine's ``call`` for a module's member: ``{"value": …}`` or a future of it."""
    name = params.get("name")
    if not isinstance(name, str) or not name:
        raise HandlerError("bad_params", "call: name must be a string")
    args = params.get("args") or []
    steps = params.get("then") or []
    if not isinstance(args, list) or not isinstance(steps, list):
        raise HandlerError("bad_params", "call: args and then must be lists")
    path, _, member = name.rpartition(".")
    if path not in declared:
        raise HandlerError(
            "unknown_function",
            f"{name} isn't callable: its module isn't in a page's imports=" + did_you_mean(path, declared),
        )
    mod = sys.modules.get(path) or importlib.import_module(path)
    if member.startswith("_") or not hasattr(mod, member):
        raise HandlerError(
            "unknown_function",
            f"{name} isn't a public member of {path}" + did_you_mean(member, [n for n in dir(mod) if not n.startswith("_")]),
        )
    target = getattr(mod, member)
    if inspect.ismodule(target):
        raise failed(name, "is a module, not a function or a value")
    return advance(name, invoke(name, target, args), steps, 0)


def invoke(name: str, fn: Any, args: list[Any]) -> Any:
    """``fn`` called with ``args``; a value that isn't callable is read, with none."""
    if not callable(fn):
        if args:
            raise failed(name, "isn't a function: it takes no arguments")
        return fn
    return fn(*_bound(name, fn, args))


def _bound(name: str, fn: Any, args: list[Any]) -> list[Any]:
    """The JSON arguments as the function's annotations ask, when it has them."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return list(args)
    params = list(sig.parameters.values())
    try:
        sig.bind(*args)
    except TypeError as e:
        raise failed(name, str(e)) from None
    hints: dict[str, Any] = {}
    try:
        import typing

        hints = typing.get_type_hints(fn)
    except Exception:  # noqa: BLE001 — unresolvable annotations leave the arguments as sent
        pass
    from ._live import coerce

    out: list[Any] = []
    for i, a in enumerate(args):
        p = params[min(i, len(params) - 1)] if params else None
        tp = hints.get(p.name) if p is not None else None
        if tp is None or tp is Any or p.kind in (p.VAR_KEYWORD,):
            out.append(a)
            continue
        try:
            out.append(coerce(a, tp, f"{name}"))
        except HandlerError as e:
            raise failed(name, f"argument {i + 1}: {e.message}") from None
    return out


def step(value: Any, s: dict[str, Any]) -> Any:
    """One step over a result: a method called, a field read (an attribute, or a dict's key)."""
    n = s.get("name")
    if not isinstance(n, str) or not n:
        raise HandlerError("bad_params", "call: a step has a name")
    if value is None:
        raise failed(n, "has no value to step into")
    if n.startswith("_"):
        raise failed(n, "is private")
    if s.get("field"):
        if isinstance(value, dict) and n in value:
            return value[n]
        if not hasattr(value, n):
            raise failed(n, f"no field {n} in {type(value).__name__}")
        return getattr(value, n)
    attr = getattr(value, n, None)
    if not callable(attr):
        raise failed(n, f"no method {n} on {type(value).__name__}")
    return invoke(n, attr, s.get("args") or [])


def advance(name: str, value: Any, steps: list[Any], i: int) -> Any:
    """``value`` stepped through ``steps[i:]`` and written as data; a future when an awaitable is met."""
    while True:
        if inspect.isawaitable(value):
            return _aio.submit(_finish(name, value, steps, i))
        if i == len(steps):
            return {"value": data(value, name)}
        if not isinstance(steps[i], dict):
            raise HandlerError("bad_params", "call: a step is an object")
        value = step(value, steps[i])
        i += 1


async def _finish(name: str, awaitable: Any, steps: list[Any], i: int) -> Any:
    out = advance(name, await awaitable, steps, i)
    if hasattr(out, "result"):
        import asyncio

        return await asyncio.wrap_future(out)
    return out


def data(v: Any, name: str) -> Any:
    """``v`` as JSON data: dataclasses, dates, decimals, enums and sets written as JSON does."""
    try:
        return _data(v, name)
    except UserError as e:
        raise failed(name, e.message) from None


def _data(v: Any, where: str) -> Any:
    if v is None or isinstance(v, (str, bool, int)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise UserError(f"returns {v!r}, which has no JSON form")
        return v
    if isinstance(v, enum.Enum):
        return _data(v.value, where)
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, (decimal.Decimal, uuid.UUID)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [_data(x, where) for x in v]
    if isinstance(v, (set, frozenset)):
        return sorted((_data(x, where) for x in v), key=repr)
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if not isinstance(k, str):
                raise UserError(f"returns a dict with the key {k!r}: data's keys are strings")
            out[k] = _data(x, where)
        return out
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return {f.name: _data(getattr(v, f.name), where) for f in dataclasses.fields(v)}
    raise UserError(f"returns {type(v).__name__} {v!r}, which isn't data (JSON values, dataclasses, dates)")
