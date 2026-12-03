"""SQLAlchemy over the app's ``[db]``: ``pip install 'vuka[sqlalchemy]'``.

Importing this module (once, anywhere in the app) declares the database
and adds SQLAlchemy's providers: a handler then takes SQLAlchemy's own
types::

    import vuka.db.sqlalchemy
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    @vuka.live("/notes")
    class Notes(vuka.Live):
        def mount(self, session: Session):
            self.notes = [n.text for n in session.scalars(select(Note))]

- ``sqlalchemy.Engine`` — a singleton over the URL (``postgresql+psycopg``,
  ``mysql+pymysql`` with utf8mb4, ``sqlite+pysqlite`` in WAL with
  ``busy_timeout``), disposed at shutdown;
- ``sqlalchemy.orm.Session`` — ``scope="call"``, inside ``session.begin()``:
  committed when the call returns, rolled back when it raises;
- ``AsyncEngine`` / ``AsyncSession`` (``sqlalchemy.ext.asyncio``) — the same
  for ``async def`` handlers, over ``psycopg``'s async mode, ``aiomysql``
  and ``aiosqlite``.

Under ``vuka.testing.db_rollback`` the ``Session`` joins the test's
transaction (``join_transaction_mode="create_savepoint"``).
"""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator, Iterator
from typing import Any

from .._errors import VukaError

if importlib.util.find_spec("sqlalchemy") is None:
    raise VukaError("vuka.db.sqlalchemy needs SQLAlchemy, which isn't installed: pip install 'vuka[sqlalchemy]'")

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from .. import _di
from . import _testing
from ._settings import Settings, require, settings

__all__ = ["AsyncEngine", "AsyncSession", "Engine", "Session", "async_engine", "engine", "register"]


def _options(s: Settings, *, asynchronous: bool) -> dict[str, Any]:
    if s.url.backend == "sqlite":
        if s.url.memory:
            return {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
        return {"connect_args": {"timeout": s.busy_timeout}}
    return {"pool_size": s.pool_size, "pool_timeout": s.pool_timeout, "pool_pre_ping": True}


def _sqlite_pragmas(engine: Any, s: Settings) -> None:
    if s.url.backend != "sqlite":
        return

    # SQLAlchemy's recipe for SQLite: the driver's own transaction handling
    # off, SQLAlchemy emitting BEGIN, so SAVEPOINTs (db_rollback) work
    @event.listens_for(engine, "begin")
    def on_begin(conn: Any) -> None:
        conn.exec_driver_sql("BEGIN")

    @event.listens_for(engine, "connect")
    def on_connect(dbapi_conn: Any, _record: Any) -> None:
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        cur.execute(f"PRAGMA busy_timeout = {int(s.busy_timeout * 1000)}")
        cur.execute("PRAGMA foreign_keys = ON")
        if not s.url.memory:
            cur.execute("PRAGMA journal_mode = WAL")
        cur.close()


def engine(s: Settings | None = None) -> Engine:
    """A sync engine for ``[db]`` (or ``s``)."""
    s = s or settings()
    require(s.url, asynchronous=False)
    e = create_engine(s.url.sqlalchemy(), **_options(s, asynchronous=False))
    _sqlite_pragmas(e, s)
    return e


def async_engine(s: Settings | None = None) -> AsyncEngine:
    """An async engine for ``[db]`` (or ``s``)."""
    s = s or settings()
    require(s.url, asynchronous=True)
    e = create_async_engine(s.url.sqlalchemy(asynchronous=True), **_options(s, asynchronous=True))
    _sqlite_pragmas(e.sync_engine, s)
    return e


def _engine() -> Iterator[Engine]:
    e = engine()
    try:
        yield e
    finally:
        e.dispose()


def _session(engine: Engine) -> Iterator[Session]:
    rb = _testing.active
    if rb is not None:
        with rb.lock:
            if rb.sa is None:
                conn = engine.connect()
                rb.sa = (conn, conn.begin())
            with Session(bind=rb.sa[0], join_transaction_mode="create_savepoint") as session, session.begin():
                yield session
        return
    with Session(engine) as session, session.begin():
        yield session


async def _async_engine() -> AsyncIterator[AsyncEngine]:
    e = async_engine()
    try:
        yield e
    finally:
        await e.dispose()


async def _async_session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    if _testing.active is not None:
        raise VukaError(
            "vuka.testing.db_rollback covers SQLAlchemy's sync Session, not AsyncSession: "
            "empty the tables between tests with vuka.testing.db_truncate()"
        )
    async with AsyncSession(engine) as session, session.begin():
        yield session


def _named(func: Any, qualname: str) -> Any:
    func.__qualname__ = qualname
    return func


def register() -> None:
    """Add the SQLAlchemy providers (importing the module does)."""
    _di.provide(_named(_engine, "vuka.db.sqlalchemy.Engine"))
    _di.provide(scope="call")(_named(_session, "vuka.db.sqlalchemy.Session"))
    _di.provide(_named(_async_engine, "vuka.db.sqlalchemy.AsyncEngine"))
    _di.provide(scope="call")(_named(_async_session, "vuka.db.sqlalchemy.AsyncSession"))


def _declare() -> None:
    from ._providers import declare

    declare()  # registers this module's providers too


_declare()
