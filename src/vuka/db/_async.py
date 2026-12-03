"""The async side: :class:`AsyncDatabase` and :class:`AsyncDb`, for ``async def``
handlers, on the async drivers (aiosqlite, psycopg's async pool, aiomysql)."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import sqlite3
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any

from .._errors import VukaError
from ._settings import Settings, require, settings
from ._sync import Params, _Memory, sqlite_wal

_Release = Callable[[bool], Awaitable[None]]


class _ThreadCursor:
    """A sqlite3 cursor of the shared ``:memory:`` connection, read on a thread."""

    def __init__(self, cur: sqlite3.Cursor):
        self._cur = cur
        self.rowcount = cur.rowcount
        self.lastrowid = cur.lastrowid

    async def fetchone(self) -> Any:
        return await asyncio.to_thread(self._cur.fetchone)

    async def fetchall(self) -> list[Any]:
        return await asyncio.to_thread(self._cur.fetchall)


class AsyncDb:
    """:class:`vuka.db.Db` for ``async def`` handlers: every method awaited.

    One call's connection, inside a transaction committed when the call
    returns and rolled back when it raises; the driver's own SQL and
    placeholders (``?`` on SQLite, ``%s`` on PostgreSQL and MySQL).
    """

    def __init__(self, raw: Any, backend: str, *, threaded: bool = False):
        self.raw = raw
        self.backend = backend
        self._threaded = threaded  # sqlite :memory:: the shared sqlite3 connection, used on a thread

    def __repr__(self) -> str:
        return f"<vuka.db.AsyncDb {self.backend}>"

    @property
    def placeholder(self) -> str:
        return "?" if self.backend == "sqlite" else "%s"

    async def execute(self, sql: str, params: Params = ()) -> Any:
        """Run one statement; the driver's cursor (its ``fetch*`` awaited)."""
        if self._threaded:
            return _ThreadCursor(await asyncio.to_thread(self.raw.execute, sql, params))
        if self.backend == "sqlite":
            return await self.raw.execute(sql, params)
        if self.backend == "postgres":
            return await self.raw.execute(sql, params if params else None)
        cur = await self.raw.cursor()
        await cur.execute(sql, params if params else None)
        return cur

    async def executemany(self, sql: str, seq: Sequence[Params]) -> Any:
        if self._threaded:
            return _ThreadCursor(await asyncio.to_thread(self.raw.executemany, sql, seq))
        if self.backend == "sqlite":
            return await self.raw.executemany(sql, seq)
        cur = self.raw.cursor() if self.backend == "postgres" else await self.raw.cursor()
        await cur.executemany(sql, seq)
        return cur

    async def _dict_cursor(self, sql: str, params: Params) -> Any:
        if self.backend == "postgres":
            from psycopg.rows import dict_row

            cur = self.raw.cursor(row_factory=dict_row)
        else:
            import aiomysql

            cur = await self.raw.cursor(aiomysql.DictCursor)
        await cur.execute(sql, params if params else None)
        return cur

    async def fetchall(self, sql: str, params: Params = ()) -> list[dict[str, Any]]:
        """Every row of a query, each a dict by column name."""
        if self.backend == "sqlite":
            cur = await self.execute(sql, params)
            return [dict(r) for r in await cur.fetchall()]
        cur = await self._dict_cursor(sql, params)
        return [dict(r) for r in await cur.fetchall()]

    async def fetchone(self, sql: str, params: Params = ()) -> dict[str, Any] | None:
        """The first row as a dict, or None."""
        if self.backend == "sqlite":
            r = await (await self.execute(sql, params)).fetchone()
        else:
            r = await (await self._dict_cursor(sql, params)).fetchone()
        return None if r is None else dict(r)

    async def scalar(self, sql: str, params: Params = ()) -> Any:
        """The first column of the first row, or None."""
        r = await (await self.execute(sql, params)).fetchone()
        return None if r is None else r[0]


class _AsyncPool:
    """aiosqlite connections, at most ``size``, the idle ones reused."""

    def __init__(self, connect: Callable[[], Awaitable[Any]], size: int, timeout: float):
        self._connect = connect
        self._sem = asyncio.Semaphore(size)
        self._timeout = timeout
        self._size = size
        self._idle: list[Any] = []

    async def get(self) -> Any:
        try:
            await asyncio.wait_for(self._sem.acquire(), self._timeout)
        except TimeoutError:
            raise VukaError(
                f"vuka.db: no free SQLite connection in {self._timeout:g}s "
                f"(all {self._size} in use: raise [db] pool_size or pool_timeout)"
            ) from None
        if self._idle:
            return self._idle.pop()
        try:
            return await self._connect()
        except BaseException:
            self._sem.release()
            raise

    async def put(self, conn: Any, broken: bool) -> None:
        if broken:
            with contextlib.suppress(Exception):
                await conn.close()
        else:
            self._idle.append(conn)
        self._sem.release()

    async def close(self) -> None:
        idle, self._idle = self._idle, []
        for c in idle:
            with contextlib.suppress(Exception):
                await c.close()


class AsyncDatabase:
    """The app's database for ``async def`` code: an async pool, a singleton
    built (and closed) on the SDK's event loop."""

    def __init__(self, s: Settings | None = None):
        s = s or settings()
        if not s.url.memory:
            require(s.url, asynchronous=True)
        self.settings = s
        self.url = s.url
        self.backend = s.url.backend
        self._pool: Any = None
        self._memory: _Memory | None = None

    def __repr__(self) -> str:
        return f"<vuka.db.AsyncDatabase {self.url.redacted()}>"

    async def open(self) -> AsyncDatabase:
        s = self.settings
        if self.url.memory:
            self._memory = _Memory.take()
        elif self.backend == "sqlite":
            import aiosqlite

            await asyncio.to_thread(sqlite_wal, self.url.path, s.busy_timeout)

            async def connect() -> Any:
                conn = await aiosqlite.connect(self.url.path, timeout=s.busy_timeout, isolation_level=None)
                conn.row_factory = sqlite3.Row
                await conn.execute(f"PRAGMA busy_timeout = {int(s.busy_timeout * 1000)}")
                await conn.execute("PRAGMA foreign_keys = ON")
                await conn.execute("PRAGMA synchronous = NORMAL")
                return conn

            self._pool = _AsyncPool(connect, s.pool_size, s.pool_timeout)
        elif self.backend == "postgres":
            from psycopg_pool import AsyncConnectionPool

            self._pool = AsyncConnectionPool(
                self.url.psycopg(),
                min_size=1,
                max_size=s.pool_size,
                timeout=s.pool_timeout,
                kwargs={"autocommit": False},
                open=False,
                name="vuka.db.async",
            )
            await self._pool.open()
        else:
            import aiomysql

            kw = self.url.pymysql()
            if "ssl" in kw:
                raise VukaError(f"vuka.db: {self.url.redacted()}: ?ssl_* settings are for the sync driver only")
            kw["db"] = kw.pop("database", None)
            self._pool = await aiomysql.create_pool(minsize=1, maxsize=s.pool_size, autocommit=False, **kw)
        return self

    async def _acquire(self) -> tuple[Any, _Release]:
        s = self.settings
        m = self._memory
        if m is not None:
            ok = await asyncio.to_thread(m.lock.acquire, True, s.pool_timeout)
            if not ok:
                raise VukaError(f"vuka.db: sqlite :memory: is one connection, busy for {s.pool_timeout:g}s")

            async def release_memory(_broken: bool) -> None:
                m.lock.release()

            return m.conn, release_memory
        if self.backend == "sqlite":
            conn = await self._pool.get()
            return conn, lambda broken: self._pool.put(conn, broken)
        if self.backend == "postgres":
            conn = await self._pool.getconn()
            return conn, lambda _broken: self._pool.putconn(conn)
        conn = await asyncio.wait_for(self._pool.acquire(), s.pool_timeout)

        async def release_mysql(_broken: bool) -> None:
            r = self._pool.release(conn)
            if inspect.isawaitable(r):
                await r

        return conn, release_mysql

    async def _run(self, raw: Any, sql: str) -> None:
        if self._memory is not None:
            await asyncio.to_thread(raw.execute, sql)
        else:
            await raw.execute(sql)

    async def _begin(self, raw: Any) -> None:
        if self.backend == "sqlite":
            if raw.in_transaction:
                await self._run(raw, "ROLLBACK")
            await self._run(raw, "BEGIN")
        elif self.backend == "mysql":
            await raw.begin()

    async def _commit(self, raw: Any) -> None:
        if self.backend == "sqlite":
            if raw.in_transaction:
                await self._run(raw, "COMMIT")
        else:
            await raw.commit()

    async def _rollback(self, raw: Any) -> None:
        if self.backend == "sqlite":
            if raw.in_transaction:
                await self._run(raw, "ROLLBACK")
        else:
            await raw.rollback()

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncDb]:
        """A connection inside a transaction: committed when the block ends, rolled back when it raises."""
        if self._pool is None and self._memory is None:
            await self.open()
        raw, release = await self._acquire()
        broken = False
        try:
            await self._begin(raw)
            yield AsyncDb(raw, self.backend, threaded=self._memory is not None)
        except BaseException:
            try:
                await self._rollback(raw)
            except Exception as e:  # noqa: BLE001
                broken = True
                print(f"vuka.db: rolling back: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            raise
        else:
            try:
                await self._commit(raw)
            except BaseException:
                with contextlib.suppress(Exception):
                    await self._rollback(raw)
                broken = True
                raise
        finally:
            await release(broken)

    async def close(self) -> None:
        if self._memory is not None:
            _Memory.drop(self._memory)
            self._memory = None
        pool, self._pool = self._pool, None
        if pool is None:
            return
        if self.backend == "mysql":
            pool.close()
            await pool.wait_closed()
        else:
            await pool.close()
