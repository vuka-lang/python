"""Engine-run writes: declared mutations the engine runs in an event's place.

A class attribute whose value is :func:`vuka.exec` takes the event of its
name — the "archive this row", "increment this counter", "insert this
form" class — and the engine runs it against the app's database with no
call to the app::

    @vuka.live("/orders")
    class Orders(vuka.Live):
        status: vuka.Url[str] = "open"
        orders: list[dict] = vuka.query("select id, title, status from orders where status = :status order by id")
        archive = vuka.exec(
            "update orders set status = 'done' where id = :id and owner = :me",
            params={"id": vuka.From.arg(0), "me": vuka.From.visitor("user.id")},
            reread="orders",
        )

The markup binds ``archive`` like any event (``onClick={archive(o.id)}``).
A write is exactly one ``INSERT``, ``UPDATE`` or ``DELETE`` whose ``:name``
placeholders are always bound, never written into the SQL, from the
event's arguments (``vuka.From.arg(0)``, by position; ``vuka.From.form("title")``,
a submit's field), a ``vuka.Url`` field (a ``:name`` not in ``params``, as
a query's), the visitor or the configuration. A signed-out visitor's
``user.id`` binds NULL, so an ownership test in the WHERE clause matches
nothing. ``reread`` names the page's queries the engine runs after the
statement — statement and queries in one transaction — so the event's
reply renders the new rows. The route's gate and rate limit run before the
write, as before any event; the engine prepares every write at startup (a
wrong column fails it, naming the write's line) and in production executes
nothing but what the manifest declared.

A write returns no rows and runs no app code: anything with logic —
branching, derived values, several statements — stays an event method,
through :class:`vuka.Db`.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any

from ._errors import VukaError, did_you_mean
from ._reads import _PLACEHOLDER, _SKIP, Param, _display

__all__ = ["Exec", "exec"]


@dataclass(frozen=True)
class Exec:
    """A write the engine runs for an event: :func:`exec`'s result."""

    sql: str
    params: dict[str, Param] = dc_field(default_factory=dict)
    reread: tuple[str, ...] = ()
    #: where it was written (``pages/orders.vuka.html:9``): the engine's errors name it
    where: str = ""

    def placeholders(self) -> list[str]:
        """The ``:name`` parameters of the SQL, each once, in order."""
        out: list[str] = []
        for m in _PLACEHOLDER.finditer(_SKIP.sub(" ", self.sql)):
            if m.group(1) not in out:
                out.append(m.group(1))
        return out


def exec(sql: str, *, params: dict[str, Param] | None = None, reread: Any = ()) -> Any:
    """A write the engine runs in an event's place (:mod:`vuka._writes`).

    Assigned to a class attribute of a live page, it takes the event of the
    attribute's name: one ``INSERT``, ``UPDATE`` or ``DELETE``. ``params``
    maps a ``:name`` to a :class:`vuka.From` source — ``vuka.From.arg(i)``
    and ``vuka.From.form(field)`` bind the event's arguments and a submit's
    form, beside a query's sources — and a parameter it doesn't name binds
    the page's ``vuka.Url`` field of that name. ``reread`` names the
    page's queries (:func:`vuka.query`) run after the statement, in the
    same transaction.
    """
    frame = sys._getframe(1)
    where = f"{_display(frame.f_code.co_filename)}:{frame.f_lineno}"
    if not isinstance(sql, str) or not sql.strip():
        raise VukaError(f"{where}: vuka.exec(sql): the write's SQL, a non-empty string")
    if isinstance(reread, str):
        reread = (reread,)
    if not isinstance(reread, (tuple, list)) or any(not isinstance(r, str) or not r for r in reread):
        raise VukaError(f"{where}: vuka.exec(reread={reread!r}): a query's name, or a tuple of them")
    ps = dict(params or {})
    for k, v in ps.items():
        if not isinstance(k, str) or not isinstance(v, Param):
            raise VukaError(
                f"{where}: vuka.exec(params=…): each is a parameter's name and a vuka.From source, not {k!r}: {v!r}"
            )
    w = Exec(sql=sql, params=ps, reread=tuple(reread), where=where)
    unused = set(ps) - set(w.placeholders())
    if unused:
        u = min(unused)
        raise VukaError(f"{where}: vuka.exec: params names {u!r}, which the SQL doesn't bind as :{u}")
    return w


# -- the page's writes --------------------------------------------------------


def of(cls: type, spec: Any) -> dict[str, Exec]:
    """The class's writes: its :class:`Exec` attributes, each taking the
    event of its name."""
    from ._live import LIFECYCLE, PUSHES

    out: dict[str, Exec] = {}
    for base in reversed(cls.__mro__):
        for aname, obj in vars(base).items():
            if not isinstance(obj, Exec):
                continue
            where = obj.where or spec.name
            if aname.startswith("_"):
                raise VukaError(f"{where}: {spec.name}.{aname}: a write's name is its event's, so it isn't private")
            if aname in LIFECYCLE or aname in PUSHES:
                raise VukaError(f"{where}: {spec.name}.{aname}: a lifecycle method's name isn't an event's")
            if aname in spec.fields:
                raise VukaError(
                    f"{where}: {spec.name}.{aname} is a field: a write is a plain class attribute, not a "
                    "field's default (its event carries the values; the page's state doesn't)"
                )
            if aname in spec.events:
                raise VukaError(
                    f"{where}: {spec.name}.{aname} is a method too: a write's event is the engine's alone"
                )
            out[aname] = obj
    return out


def build(spec: Any, writes: dict[str, Exec]) -> list[dict[str, Any]]:
    """The manifest's ``writes`` of a page: each statement with its
    parameters' sources and the queries it rereads."""
    out: list[dict[str, Any]] = []
    reads = [r["name"] for r in spec.reads]
    for wname, w in sorted(writes.items()):
        where = w.where or spec.name
        params: dict[str, Any] = {}
        for ph in w.placeholders():
            p = w.params.get(ph) or Param(field=ph)
            if p.arg is not None:
                entry: dict[str, Any] = {"arg": p.arg}
            elif p.form is not None:
                entry = {"form": p.form}
            elif p.field is not None:
                f = spec.fields.get(p.field)
                if f is None or f.url is None:
                    urls = [n for n, x in spec.fields.items() if x.url is not None]
                    raise VukaError(
                        f"{where}: the write binds :{ph} from the page's vuka.Url field {p.field!r}, and {spec.name} "
                        f"has none{did_you_mean(p.field, urls)}: declare it ({p.field}: vuka.Url[…]) or give "
                        f'params={{"{ph}": vuka.From.arg(…) / vuka.From.form(…) / vuka.From.visitor(…) / '
                        "vuka.From.config(…)}"
                    )
                entry = {"field": p.field}
                if f.default is not None:
                    entry["default"] = f.default
            elif p.visitor is not None:
                entry = {"visitor": p.visitor}
            else:
                entry = {"config": p.config}
            params[ph] = entry
        for r in w.reread:
            if r not in reads:
                raise VukaError(
                    f"{where}: {spec.name}.{wname} rereads {r!r}, and {spec.name} has no query named "
                    f"{r}{did_you_mean(r, reads)}"
                )
        m: dict[str, Any] = {"name": wname, "sql": w.sql}
        if params:
            m["params"] = params
        if w.reread:
            m["reread"] = list(dict.fromkeys(w.reread))
        if w.where:
            m["where"] = w.where
        out.append(m)
    return out
