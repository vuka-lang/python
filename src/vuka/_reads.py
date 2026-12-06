"""Engine-run reads: page state the engine reads from the database itself.

A field whose default is :func:`vuka.query` is filled by the engine, which
runs the query against the app's database (``[db] url``, the one
:mod:`vuka.db` opens) before the page renders::

    @vuka.live("/orders")
    class Orders(vuka.Live):
        status: vuka.Url[str] = "open"
        orders: list[dict] = vuka.query("select id, total from orders where status = :status order by id")

A detail page reads one row into its fields by their columns' names: a
query given to the decorator's ``load=``. No row is the page's 404::

    @vuka.live("/orders/{id}", load=vuka.query("select id, total, status from orders where id = :id"))
    class Order(vuka.Live):
        id: vuka.Url[int] = 0
        total: float = 0
        status: str = ""

Each ``:name`` binds the page's ``vuka.Url`` field of that name, unless
``params=`` gives it another source: ``vuka.From.url(field)``,
``vuka.From.visitor("id" | "user.id" | "values.<key>")``,
``vuka.From.config("section.key")``. Parameters are always bound, never
written into the SQL. The engine prepares every query at startup — a
wrong column fails it, naming the query's line — and runs a page's
queries in one read-only transaction when it mounts and when a patch
moves it to another URL of its route. Simple declared mutations are
:func:`vuka.exec`'s (:mod:`vuka._writes`); anything with logic stays the
app's, through ``vuka.Db``.

A page with queries and no ``mount`` (nor ``update``, nor topics read
from its fields) is mounted by the engine alone: its loads cost the app no
call. With a ``mount``, the queries run first and ``mount`` sees their
rows. A handler that wrote what a query reads calls ``self.reread()``
(all of the page's queries, or those named): the engine runs them again
before the reply renders. Writes stay the app's, through ``vuka.Db``.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._errors import VukaError, did_you_mean

__all__ = ["From", "Query", "query"]

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_VISITOR = re.compile(r"(id|user\.id|values\..+)\Z")
# what the SQL holds that isn't a placeholder: quoted text and names, comments, dollar quotes, casts
_SKIP = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|--[^\n]*|/\*.*?\*/|\$([A-Za-z_]\w*)?\$.*?\$\1\$|::", re.DOTALL
)
_PLACEHOLDER = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")


@dataclass(frozen=True)
class Param:
    """A parameter's source: a URL field, the visitor or a setting — and, for
    a write's (:func:`vuka.exec`), an event argument or a form field."""

    field: str | None = None
    visitor: str | None = None
    config: str | None = None
    arg: int | None = None
    form: str | None = None


class From:
    """Where a query's or a write's ``:name`` reads its value: ``params={"me": vuka.From.visitor("user.id")}``."""

    @staticmethod
    def url(field: str) -> Param:
        """The page's ``vuka.Url`` field ``field`` (its default when the URL leaves it out)."""
        if not isinstance(field, str) or not _IDENT.match(field):
            raise VukaError(f"vuka.From.url({field!r}): a field's name")
        return Param(field=field)

    @staticmethod
    def visitor(path: str) -> Param:
        """The visitor's ``"id"`` (its session's), ``"user.id"`` (signed in; else null) or ``"values.<key>"``."""
        if not isinstance(path, str) or not _VISITOR.match(path):
            raise VukaError(f'vuka.From.visitor({path!r}): "id", "user.id" or "values.<key>"')
        return Param(visitor=path)

    @staticmethod
    def config(key: str) -> Param:
        """A setting of the app's configuration, by its dotted key (``"shop.page_size"``)."""
        if not isinstance(key, str) or not key or any(not p for p in key.split(".")):
            raise VukaError(f'vuka.From.config({key!r}): a dotted key, like "shop.page_size"')
        return Param(config=key)

    @staticmethod
    def arg(i: int) -> Param:
        """A write's event argument at position ``i`` (0 the first). A write's source alone."""
        if not isinstance(i, int) or isinstance(i, bool) or i < 0:
            raise VukaError(f"vuka.From.arg({i!r}): an argument's position, 0 the first")
        return Param(arg=i)

    @staticmethod
    def form(field: str) -> Param:
        """A field of the submit's form, by name. A write's source alone."""
        if not isinstance(field, str) or not _IDENT.match(field):
            raise VukaError(f"vuka.From.form({field!r}): a form field's name")
        return Param(form=field)


@dataclass(frozen=True)
class Query:
    """A query the engine runs for a page: :func:`query`'s result."""

    sql: str
    one: bool = False
    params: dict[str, Param] = field(default_factory=dict)
    name: str | None = None
    #: where it was written (``pages/orders.vuka.html:7``): the engine's errors name it
    where: str = ""

    def placeholders(self) -> list[str]:
        """The ``:name`` parameters of the SQL, each once, in order."""
        out: list[str] = []
        for m in _PLACEHOLDER.finditer(_SKIP.sub(" ", self.sql)):
            if m.group(1) not in out:
                out.append(m.group(1))
        return out


def query(sql: str, *, one: bool = False, params: dict[str, Param] | None = None, name: str | None = None) -> Any:
    """A query the engine runs to fill page state (:mod:`vuka._reads`).

    As a field's default, the rows fill the field: a list of dicts, or with
    ``one=True`` the first row's dict (``None`` for none). Given to
    ``@vuka.live(load=…)``, the one row's columns fill the fields they
    name. ``params`` maps a ``:name`` to a :class:`From` source; a
    parameter it doesn't name binds the page's ``vuka.Url`` field of that
    name. ``name`` names it for :meth:`vuka.Live.reread` (a field's query:
    the field's name; a ``load=`` query: ``"load"``).
    """
    frame = sys._getframe(1)
    where = f"{_display(frame.f_code.co_filename)}:{frame.f_lineno}"
    if not isinstance(sql, str) or not sql.strip():
        raise VukaError(f"{where}: vuka.query(sql): the query's SQL, a non-empty string")
    if not isinstance(one, bool):
        raise VukaError(f"{where}: vuka.query(one={one!r}): True or False")
    if name is not None and (not isinstance(name, str) or not _IDENT.match(name)):
        raise VukaError(f"{where}: vuka.query(name={name!r}): an identifier")
    ps = dict(params or {})
    for k, v in ps.items():
        if not isinstance(k, str) or not isinstance(v, Param):
            raise VukaError(
                f"{where}: vuka.query(params=…): each is a parameter's name and a vuka.From source, not {k!r}: {v!r}"
            )
    q = Query(sql=sql, one=one, params=ps, name=name, where=where)
    unused = set(ps) - set(q.placeholders())
    if unused:
        u = min(unused)
        raise VukaError(f"{where}: vuka.query: params names {u!r}, which the SQL doesn't bind as :{u}")
    return q


def _display(filename: str) -> str:
    from ._pages import display_path

    try:
        return display_path(Path(filename))
    except Exception:  # noqa: BLE001 — a frame without a real file
        return filename


# -- the page's reads ---------------------------------------------------------


def loads_arg(name: str, load: Any) -> tuple[Query, ...]:
    """``@vuka.live(load=…)``: a query or a tuple of them, each filling fields by its columns."""
    if load is None:
        return ()
    qs = load if isinstance(load, (tuple, list)) else (load,)
    for q in qs:
        if not isinstance(q, Query):
            raise VukaError(f"@vuka.live on {name}: load= takes vuka.query(…) (or a tuple of them), not {q!r}")
    return tuple(qs)


def field_query(cls: type, fname: str, kind: str, url: Any, deferred: Any, bind: Any, query: Query) -> Any:
    """A field whose default is a query: checked, and its real default (``[]``, or ``None`` with one=True)."""
    where = f"{cls.__name__}.{fname}"
    if url is not None or deferred is not None or bind is not None:
        raise VukaError(
            f"{where}: a field the engine reads (vuka.query) is neither bound from the URL, nor bound, nor deferred"
        )
    if kind != "any":
        raise VukaError(
            f"{where}: vuka.query fills it with rows (a list of dicts; with one=True a dict or None): "
            "annotate it list[dict], dict | None, or a type of your own"
        )
    return None if query.one else []


def build(spec: Any, fields_queries: dict[str, Query], loads: tuple[Query, ...]) -> list[dict[str, Any]]:
    """The manifest's ``reads`` of a page: each query with its parameters' sources."""
    out: list[dict[str, Any]] = []
    names: set[str] = set()
    items: list[tuple[str, str | None, Query]] = [(q.name or f, f, q) for f, q in fields_queries.items()]
    for i, q in enumerate(loads):
        items.append((q.name or ("load" if len(loads) == 1 else f"load{i + 1}"), None, q))
    for rname, into, q in items:
        where = q.where or spec.name
        if rname in names:
            raise VukaError(
                f"{where}: {spec.name} has two queries named {rname!r}: name one with vuka.query(…, name=…)"
            )
        names.add(rname)
        params: dict[str, Any] = {}
        for ph in q.placeholders():
            p = q.params.get(ph) or Param(field=ph)
            if p.arg is not None or p.form is not None:
                raise VukaError(
                    f"{where}: the query binds :{ph} from the event, and a query runs before any event: its "
                    "parameters come from the URL, the visitor or the configuration (vuka.From.arg and "
                    "vuka.From.form bind a write's, vuka.exec)"
                )
            if p.field is not None:
                f = spec.fields.get(p.field)
                if f is None or f.url is None:
                    urls = [n for n, x in spec.fields.items() if x.url is not None]
                    raise VukaError(
                        f"{where}: the query binds :{ph} from the page's vuka.Url field {p.field!r}, and {spec.name} "
                        f"has none{did_you_mean(p.field, urls)}: declare it ({p.field}: vuka.Url[…]) or give "
                        f'params={{"{ph}": vuka.From.visitor(…) / vuka.From.config(…)}}'
                    )
                entry: dict[str, Any] = {"field": p.field}
                if f.default is not None:
                    entry["default"] = f.default
            elif p.visitor is not None:
                entry = {"visitor": p.visitor}
            else:
                entry = {"config": p.config}
            params[ph] = entry
        r: dict[str, Any] = {"name": rname, "sql": q.sql}
        if params:
            r["params"] = params
        if into is not None:
            r["into"] = into
        if q.one or into is None:
            r["one"] = True
        if q.where:
            r["where"] = q.where
        out.append(r)
    return out


def engine_mount(spec: Any) -> dict[str, Any] | None:
    """The manifest's ``mount`` of a page with queries the engine mounts alone:
    no ``mount``, no ``update``, and topics that read no field. None otherwise."""
    if not spec.reads or spec.has_mount or spec.has_update or any("{" in t for t in spec.subscribe):
        return None
    out: dict[str, Any] = {"state": spec.dump(spec.new({}, "mount"))}
    if spec.subscribe:
        out["subscribe"] = list(spec.subscribe)
    return out


def declare(specs: list[Any]) -> None:
    """The database declared (vuka.db) when a page has queries or writes: the engine opens its ``[db]``."""
    if any(s.reads or s.writes for s in specs):
        from .db import _declare, _ours

        if _ours() is None:
            _declare()


def manifest_part(specs: list[Any], project: Path | None) -> dict[str, Any]:
    """The manifest's ``db`` when a page has queries or writes: the folder a relative SQLite path is read from."""
    if not any(s.reads or s.writes for s in specs):
        return {}
    from .db import state

    d = state.project or project
    return {"db": {"dir": str(Path(d).resolve())}} if d is not None else {"db": {}}
