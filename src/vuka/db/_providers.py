"""The providers a declared database adds, and ``[db]`` as a settings table."""

from __future__ import annotations

import sys
import threading
from collections.abc import AsyncIterator, Iterator

from .. import _di
from .. import config as _config
from .._errors import VukaError
from . import _testing
from ._async import AsyncDatabase, AsyncDb
from ._settings import SECTION, DbConfig, available, settings
from ._sync import Database, Db, WorkerConnection

_lock = threading.Lock()


class DbCheck:
    """The startup check of ``[db]``: its URL parses and its driver is installed."""


def database() -> Iterator[Database]:
    d = Database(settings())
    try:
        yield d
    finally:
        d.close()


def worker_connection(database: Database) -> Iterator[WorkerConnection]:
    w = database.worker_connection()
    try:
        yield w
    finally:
        w.close()


def db(database: Database, worker: WorkerConnection) -> Iterator[Db]:
    rb = _testing.active
    with rb.call() if rb is not None else database.transaction(worker) as conn:
        yield conn


async def async_database() -> AsyncIterator[AsyncDatabase]:
    d = await AsyncDatabase(settings()).open()
    try:
        yield d
    finally:
        await d.close()


async def async_db(database: AsyncDatabase) -> AsyncIterator[AsyncDb]:
    if _testing.active is not None:
        raise VukaError(
            "vuka.testing.db_rollback covers vuka.db.Db, not AsyncDb (an async driver's connection can't join "
            "its transaction): empty the tables between tests with vuka.testing.db_truncate()"
        )
    async with database.transaction() as conn:
        yield conn


def check() -> DbCheck:
    s = settings()
    if not available(s.url):
        from ._url import EXTRAS

        raise VukaError(
            f"vuka.db: {s.url.redacted()} needs the {s.url.backend} driver, which isn't installed: "
            f"pip install 'vuka[{EXTRAS[s.url.backend][0]}]'"
        )
    return DbCheck()


def _named(func, qualname: str):
    func.__qualname__ = qualname
    return func


def declare() -> None:
    """Declare ``[db]`` and the database's providers (again: a no-op but for the registry's restores)."""
    with _lock:
        _config.section(SECTION, DbConfig)
        _di.provide(_named(database, "vuka.db.Database"))
        _di.provide(scope="worker")(_named(worker_connection, "vuka.db.WorkerConnection"))
        _di.provide(scope="call")(_named(db, "vuka.db.Db"))
        _di.provide(_named(async_database, "vuka.db.AsyncDatabase"))
        _di.provide(scope="call")(_named(async_db, "vuka.db.AsyncDb"))
        _di.provide(eager=True)(_named(check, "vuka.db.check"))
        sa = sys.modules.get("vuka.db.sqlalchemy")
        if sa is not None:
            sa.register()
        to = sys.modules.get("vuka.db.tortoise")
        if to is not None:
            to.register()
