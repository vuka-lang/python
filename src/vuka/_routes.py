"""Named routes: link to a page or an endpoint by its name, as a Go app does.

Every route has a name — the one it declares (``@vuka.live(path,
name="home")``, ``@vuka.get(path, name=…)``), else its path's: the path's
segments with dots, parameters left out (``/orders/{order}/edit`` is
``orders.edit``), or with them when two paths need them to differ
(``/orders`` and ``/orders/{order}`` are ``orders`` and ``orders.order``);
``/`` is ``index``. The engine names them by the same rule and checks them.

Markup links with Go's builtins, which the engine writes::

    <a href={route("orders.order", order.id, query{"tab": "items"})}>…</a>

A handler links with :func:`url`::

    vuka.url("orders.order", order=7, tab="items")   # "/orders/7?tab=items"
    self.navigate("orders.order", order=7)            # a move takes a name too

Path parameters are given by name or in order; any other keyword is the
query, left out at its zero value. The link carries the mount prefix of the
request the call serves (the engine's ``base``), as ``web.Route`` does in a
Go handler; :func:`url_path` leaves it out. An unknown name, or a missing
or extra parameter, raises in development and in tests (naming the closest
route), and is logged with the link ``"#"`` otherwise.
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from decimal import Decimal
from typing import Any
from urllib.parse import quote, quote_plus

from ._errors import VukaError, did_you_mean

log = logging.getLogger("vuka")

_PARAM = re.compile(r"\{([^{}]+)\}")

#: the app's route names and the path each names, set when the app builds
_table: dict[str, str] = {}

#: the call being served: its mount prefix and whether the app runs in development
_call: ContextVar[tuple[str, bool] | None] = ContextVar("vuka_route_call", default=None)

#: set by vuka.testing: a link's mistakes raise in tests, as Go's do
testing = False


def _name(path: str, params: bool) -> str:
    if path == "/":
        return "index"
    parts = []
    for seg in path.strip("/").split("/"):
        if seg.startswith("{"):
            if not params:
                continue
            seg = seg.strip("{}").removesuffix("...")
        if seg:
            parts.append(seg)
    return ".".join(parts)


def default_names(paths: Iterable[str]) -> dict[str, str]:
    """Each path's name by the rule Go's folder routes name theirs."""
    paths = list(paths)
    bases: dict[str, int] = {}
    for p in paths:
        n = _name(p, False)
        bases[n] = bases.get(n, 0) + 1
    out = {}
    for p in paths:
        n = _name(p, False)
        out[p] = _name(p, True) if bases[n] > 1 or n == "" else n
    return out


def check_name(name: Any, where: str) -> str | None:
    """A declared route name, checked; None for none."""
    if name is None:
        return None
    if not isinstance(name, str) or not name or name.strip() != name or re.search(r"[\s/?#{}]", name):
        raise VukaError(f"{where}: name={name!r}: a route's name is a word or words with dots, orders.edit")
    return name


def resolve(routes: list[tuple[str, str | None, str]]) -> tuple[list[str], dict[str, str]]:
    """Name the routes — ``(path, declared name, where)`` each, pages first,
    then endpoints: their names in order, and the names' table. A name two
    paths have is a startup error naming both; an endpoint at a page's
    path takes the page's name."""
    defaults = default_names(sorted({p for p, _, _ in routes}))
    table: dict[str, str] = {}
    seen: dict[str, str] = {}
    by_path: dict[str, str] = {}
    out = []
    for path, declared, where in routes:
        name = declared or by_path.get(path) or defaults[path]
        if name in table and table[name] != path:
            raise VukaError(
                f"{where}: the route name {name!r} is also {table[name]}'s ({seen[name]}): "
                "a name is one path's; give one of them another with name="
            )
        table.setdefault(name, path)
        seen.setdefault(name, where)
        by_path.setdefault(path, name)
        out.append(name)
    return out, table


def install(table: Mapping[str, str]) -> None:
    """The built app's names, which :func:`url` links by."""
    _table.clear()
    _table.update(table)


def names() -> dict[str, str]:
    """The app's route names and their paths."""
    return dict(_table)


def enter(base: Any, dev: bool) -> Any:
    """Serve a call: its mount prefix (the engine's ``base``) for its links."""
    return _call.set((base if isinstance(base, str) else "", dev))


def leave(token: Any) -> None:
    _call.reset(token)


def url(name: str, /, *args: Any, **params: Any) -> str:
    """The link to the route ``name``: its path parameters by name or in
    order, any other keyword its query, the call's mount prefix in front."""
    return _link(name, args, params, prefix=True)


def url_path(name: str, /, *args: Any, **params: Any) -> str:
    """:func:`url` without the mount prefix: Go's ``web.RoutePath``."""
    return _link(name, args, params, prefix=False)


def move_url(kind: str, url: Any, args: tuple[Any, ...], params: dict[str, Any]) -> Any:
    """A move's URL: ``url`` itself, or the link to the route it names."""
    if isinstance(url, str) and url in _table:
        return _link(url, args, params, prefix=True)
    if args or params:
        raise VukaError(
            f"{kind}({url!r}, …): arguments follow a route's name, and no route is named so{did_you_mean(str(url), _table)}"
        )
    return url


def _strict() -> bool:
    call = _call.get()
    if call is not None and call[1]:
        return True
    return testing or os.environ.get("VUKA_DEV", "").lower() in ("1", "true", "yes", "on")


def _link(name: Any, args: tuple[Any, ...], params: dict[str, Any], *, prefix: bool) -> str:
    try:
        path = build(name, args, params)
    except VukaError as e:
        if _strict():
            raise
        log.error("vuka: a route link: %s", e)
        return "#"
    call = _call.get()
    return (call[0] if prefix and call is not None else "") + path


def build(name: Any, args: tuple[Any, ...] | list[Any], params: Mapping[str, Any]) -> str:
    """The route's path with its parameters and query written in, as Go's
    ``web.RoutePath`` writes it; a :class:`VukaError` naming what is wrong."""
    if not isinstance(name, str) or name not in _table:
        if not _table:
            raise VukaError(f"vuka.url({name!r}): the app has no routes yet (it links once it is built)")
        raise VukaError(f"vuka.url: no route is named {name!r}{did_you_mean(str(name), _table)}")
    pattern = _table[name]
    wanted = _PARAM.findall(pattern)
    if len(args) > len(wanted):
        raise VukaError(f"vuka.url({name!r}): {pattern} takes {_takes(wanted)}, given {len(args)} in order")
    values = dict(zip(wanted, args))
    query = {}
    for k, v in params.items():
        if k in wanted:
            if k in values:
                raise VukaError(f"vuka.url({name!r}): the parameter {k} is given twice")
            values[k] = v
        else:
            query[k] = v
    missing = [p for p in wanted if p not in values]
    if missing:
        raise VukaError(f"vuka.url({name!r}): {pattern} takes {_takes(wanted)}; {', '.join(missing)} missing")

    def seg(m: re.Match[str]) -> str:
        p = m.group(1)
        try:
            return _segment(values[p])
        except ValueError as e:
            raise VukaError(f"vuka.url({name!r}): the parameter {p}: {e}") from None

    out = _PARAM.sub(seg, pattern) or "/"
    pairs = []
    for k in sorted(query):
        try:
            texts = _query_texts(query[k])
        except ValueError as e:
            raise VukaError(f"vuka.url({name!r}): the query {k}: {e}") from None
        pairs += [f"{quote_plus(k, safe='')}={quote_plus(t, safe='')}" for t in texts]
    return out + ("?" + "&".join(pairs) if pairs else "")


def _takes(params: list[str]) -> str:
    return f"{len(params)} path parameters ({', '.join(params)})" if params else "no path parameters"


def _segment(v: Any) -> str:
    """A path parameter's text, escaped as Go's url.PathEscape escapes it."""
    if isinstance(v, bool) or v is None:
        raise ValueError(f"{v!r} can't be a path segment: a string or a whole number")
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        raise ValueError(f"{v!r} isn't a whole number: a path segment is a string or a whole number")
    if isinstance(v, str):
        return quote(v, safe=":@&=+$")
    raise ValueError(f"a {type(v).__name__} can't be a path segment: a string or a whole number")


def _query_texts(v: Any) -> list[str]:
    """A query value's texts, none at its zero value, as a Go field writes them."""
    if v is None or v == "" or v is False or (isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0):
        return []
    if isinstance(v, (list, tuple)):
        return [_text(x) for x in v]
    return [_text(v)]


def _text(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else _go_float(v)
    if isinstance(v, str):
        return v
    raise ValueError(f"a {type(v).__name__}: a query value is a string, a number, a bool or a list of them")


def _go_float(f: float) -> str:
    """``f`` as Go's strconv.FormatFloat(f, 'g', -1, 64) writes it: the
    shortest digits, an exponent below 1e-4 and from 1e6 on."""
    if not math.isfinite(f):
        raise ValueError(f"{f!r} isn't a number a URL holds")
    t = Decimal(repr(f)).as_tuple()
    digits = "".join(map(str, t.digits)).rstrip("0") or "0"
    exp = len(t.digits) + int(t.exponent) - 1
    sign = "-" if t.sign else ""
    if exp < -4 or exp >= 6:
        mant = digits[0] + ("." + digits[1:] if len(digits) > 1 else "")
        return f"{sign}{mant}e{'-' if exp < 0 else '+'}{abs(exp):02d}"
    dp = exp + 1
    if dp <= 0:
        return f"{sign}0.{'0' * -dp}{digits}"
    if dp >= len(digits):
        return sign + digits + "0" * (dp - len(digits))
    return f"{sign}{digits[:dp]}.{digits[dp:]}"
