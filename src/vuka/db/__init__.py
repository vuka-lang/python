"""Databases for vuka apps: SQLite, PostgreSQL and MySQL, with Python's own drivers.

The app's database is ``[db] url`` in vuka.toml (``DB_URL`` overrides it,
like any setting), or ``vuka.db.use(url)`` in code::

    [db]
    url = "sqlite:///app.db"     # postgres://user:pw@host/name, mysql://user:pw@host/name

A handler takes ``vuka.Db``: a connection inside the call's transaction,
committed when the call returns and rolled back when it raises::

    @vuka.live("/notes")
    class Notes(vuka.Live):
        notes: list[dict] = []

        def mount(self, db: vuka.Db):
            self.notes = db.fetchall("select id, text from notes order by id")

        def add(self, text: str, db: vuka.Db):
            db.execute("insert into notes (text) values (?)", (text,))
            self.notes = db.fetchall("select id, text from notes order by id")

``async def`` handlers take ``vuka.AsyncDb`` (every method awaited).

The providers: :class:`Database` (the pool) and :class:`AsyncDatabase`
are singletons, :class:`Db` and :class:`AsyncDb` are ``scope="call"``;
SQLite keeps one connection per worker thread (:class:`WorkerConnection`,
``scope="worker"``), in WAL mode with a ``busy_timeout``. The drivers are
extras: ``vuka[postgres]`` (psycopg 3 and its pool), ``vuka[mysql]``
(PyMySQL, aiomysql; utf8mb4 always), ``vuka[sqlite]`` (aiosqlite, for
``AsyncDb``; the sync side is the standard library's), ``vuka[tortoise]``
for :mod:`vuka.db.tortoise` (Tortoise ORM, the default ORM), and
``vuka[sqlalchemy]`` for :mod:`vuka.db.sqlalchemy`'s ``Session``.

The database is declared — its providers and the ``[db]`` table added —
by a ``[db]`` table in vuka.toml, by :func:`use`, or by naming one of the
types (``vuka.Db``, ``from vuka.db import Db``).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import config as _config
from ._settings import DbConfig as _DbConfig
from ._settings import Settings, declared_in, settings, state, use
from ._url import DbUrl, parse

if TYPE_CHECKING:
    from ._async import AsyncDatabase, AsyncDb
    from ._settings import DbConfig
    from ._sync import Database, Db, WorkerConnection

__all__ = [
    "AsyncDatabase",
    "AsyncDb",
    "Database",
    "Db",
    "DbConfig",
    "DbUrl",
    "Settings",
    "WorkerConnection",
    "parse",
    "settings",
    "use",
]

#: The types naming one declares the database.
_DECLARING = {
    "Db": "._sync",
    "Database": "._sync",
    "WorkerConnection": "._sync",
    "AsyncDb": "._async",
    "AsyncDatabase": "._async",
}


def __getattr__(name: str) -> Any:
    if name == "DbConfig":
        _declare()
        return _DbConfig
    mod = _DECLARING.get(name)
    if mod is None:
        raise AttributeError(f"module 'vuka.db' has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(mod, __name__), name)
    _declare()
    return value


def _declare() -> None:
    from ._providers import declare

    declare()


def _ours() -> bool | None:
    """Whether ``[db]`` is declared by vuka.db (True), by the app (False), or not at all (None)."""
    for s in _config.sections():
        if s.name == "db":
            return s.cls is _DbConfig
    return None


def auto(project: Path) -> None:
    """At load: the app's folder noted, and the database declared when its
    settings files have a ``[db]`` table (unless the app owns ``[db]`` itself)."""
    state.project = Path(project).resolve()
    owner = _ours()
    if owner is False:
        return
    if owner or state.default is not None or declared_in(state.project):
        _declare()
