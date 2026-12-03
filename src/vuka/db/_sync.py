"""The synchronous side: :class:`Database` (the pool), :class:`Db` (one call's
connection and transaction) and the three backends under them."""

from __future__ import annotations

import contextlib
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any, Self

from .._errors import VukaError
from ._settings import Settings, require, settings

Params = Sequence[Any] | dict[str, Any]


# -- the connection a call holds ------------------------------------------------


class Db:
    """One call's connection, inside a transaction: committed when the call
    returns, rolled back when it raises.

    The SQL is the driver's own, placeholders included: ``?`` on SQLite,
    ``%s`` on PostgreSQL (psycopg) and MySQL (PyMySQL). ``raw`` is the
    driver's connection, for anything the helpers don't cover — but never
    commit or roll back on it: the call's end does.
    """

    def __init__(self, raw: Any, backend: str):
        self.raw = raw
        self.backend = backend

    def __repr__(self) -> str:
        return f"<vuka.db.Db {self.backend}>"

    @property
    def placeholder(self) -> str:
        """The driver's positional placeholder: ``?`` or ``%s``."""
        return "?" if self.backend == "sqlite" else "%s"

    def execute(self, sql: str, params: Params = ()) -> Any:
        """Run one statement; the driver's cursor (``rowcount``, ``lastrowid``, ``fetch*``)."""
        if self.backend == "sqlite":
            return self.raw.execute(sql, params)
        cur = self.raw.cursor()
        cur.execute(sql, params if params else None)
        return cur

    def executemany(self, sql: str, seq: Sequence[Params]) -> Any:
        """Run one statement once per parameter set."""
        if self.backend == "sqlite":
            return self.raw.executemany(sql, seq)
        cur = self.raw.cursor()
        cur.executemany(sql, seq)
        return cur

    def _dict_cursor(self) -> Any:
        if self.backend == "postgres":
            from psycopg.rows import dict_row

            return self.raw.cursor(row_factory=dict_row)
        import pymysql.cursors

        return self.raw.cursor(pymysql.cursors.DictCursor)

    def fetchall(self, sql: str, params: Params = ()) -> list[dict[str, Any]]:
        """Every row of a query, each a dict by column name."""
        if self.backend == "sqlite":
            return [dict(r) for r in self.raw.execute(sql, params).fetchall()]
        cur = self._dict_cursor()
        cur.execute(sql, params if params else None)
        return [dict(r) for r in cur.fetchall()]

    def fetchone(self, sql: str, params: Params = ()) -> dict[str, Any] | None:
        """The first row of a query as a dict, or None."""
        if self.backend == "sqlite":
            r = self.raw.execute(sql, params).fetchone()
        else:
            cur = self._dict_cursor()
            cur.execute(sql, params if params else None)
            r = cur.fetchone()
        return None if r is None else dict(r)

    def scalar(self, sql: str, params: Params = ()) -> Any:
        """The first column of the first row, or None."""
        cur = self.execute(sql, params)
        r = cur.fetchone()
        return None if r is None else r[0]


class WorkerConnection:
    """A worker thread's own SQLite connection (``scope="worker"``); for the
    pooled backends and ``:memory:``, empty: their calls take a connection
    from the pool (the one connection)."""

    def __init__(self, raw: sqlite3.Connection | None = None):
        self.raw = raw

    def close(self) -> None:
        if self.raw is not None:
            with contextlib.suppress(Exception):
                self.raw.close()
            self.raw = None


# -- the backends ------------------------------------------------------------------


class _Backend:
    """How one kind of database gives, wraps and takes back a connection."""

    name = ""

    def acquire(self, worker: WorkerConnection | None) -> tuple[Any, Callable[[bool], None]]:
        """A connection for one transaction, and how to give it back (``broken``: discard it)."""
        raise NotImplementedError

    def begin(self, raw: Any) -> None:
        pass

    def commit(self, raw: Any) -> None:
        raw.commit()

    def rollback(self, raw: Any) -> None:
        raw.rollback()

    def worker(self) -> WorkerConnection:
        return WorkerConnection()

    def close(self) -> None:
        pass


def sqlite_connect(path: str, busy_timeout: float) -> sqlite3.Connection:
    """A SQLite connection as vuka sets one up: explicit transactions
    (``BEGIN`` / ``COMMIT``), ``busy_timeout``, foreign keys on, rows by name
    (the file is in WAL already: :func:`sqlite_wal`)."""
    conn = sqlite3.connect(path, timeout=busy_timeout, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout * 1000)}")
    conn.execute("PRAGMA foreign_keys = ON")
    if path != ":memory:":
        conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def sqlite_wal(path: str, busy_timeout: float) -> None:
    """Put the database file in WAL mode, once, before any worker connects:
    the switch takes an exclusive lock, which connections opening side by
    side would fight over. (WAL is a property of the file: it stays.)"""
    conn = sqlite3.connect(path, timeout=busy_timeout, isolation_level=None)
    try:
        if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            conn.execute("PRAGMA journal_mode = WAL")
    finally:
        conn.close()


class _Memory:
    """``:memory:``: one connection per process, every user taking turns on it."""

    _lock = threading.Lock()
    _current: _Memory | None = None

    def __init__(self) -> None:
        self.conn = sqlite_connect(":memory:", 0)
        self.lock = threading.Lock()
        self.users = 0

    @classmethod
    def take(cls) -> _Memory:
        with cls._lock:
            if cls._current is None:
                cls._current = _Memory()
            cls._current.users += 1
            return cls._current

    @classmethod
    def drop(cls, m: _Memory) -> None:
        with cls._lock:
            m.users -= 1
            if m.users <= 0 and cls._current is m:
                cls._current = None
                with contextlib.suppress(Exception):
                    m.conn.close()


class _Sqlite(_Backend):
    name = "sqlite"

    def __init__(self, s: Settings):
        self.path = s.url.path
        self.busy = s.busy_timeout
        self.wait = s.pool_timeout
        self.memory = _Memory.take() if s.url.memory else None
        if self.memory is None:
            sqlite_wal(self.path, self.busy)

    def worker(self) -> WorkerConnection:
        if self.memory is not None:
            return WorkerConnection()
        return WorkerConnection(sqlite_connect(self.path, self.busy))

    def acquire(self, worker: WorkerConnection | None) -> tuple[Any, Callable[[bool], None]]:
        m = self.memory
        if m is not None:
            if not m.lock.acquire(timeout=self.wait):
                raise VukaError(
                    f"vuka.db: sqlite :memory: is one connection, busy for {self.wait:g}s "
                    "(another call holds it, or vuka.testing.db_rollback)"
                )
            return m.conn, lambda _broken: m.lock.release()
        if worker is not None and worker.raw is not None:
            return worker.raw, lambda _broken: None
        conn = sqlite_connect(self.path, self.busy)
        return conn, lambda _broken: conn.close()

    def begin(self, raw: Any) -> None:
        if raw.in_transaction:  # left open by a failed rollback: start clean
            raw.execute("ROLLBACK")
        raw.execute("BEGIN")

    def commit(self, raw: Any) -> None:
        if raw.in_transaction:
            raw.execute("COMMIT")

    def rollback(self, raw: Any) -> None:
        if raw.in_transaction:
            raw.execute("ROLLBACK")

    def close(self) -> None:
        if self.memory is not None:
            _Memory.drop(self.memory)
            self.memory = None


class _Postgres(_Backend):
    name = "postgres"

    def __init__(self, s: Settings):
        require(s.url, asynchronous=False)
        from psycopg_pool import ConnectionPool

        self.pool = ConnectionPool(
            s.url.psycopg(),
            min_size=1,
            max_size=s.pool_size,
            timeout=s.pool_timeout,
            kwargs={"autocommit": False},
            open=True,
            name="vuka.db",
        )

    def acquire(self, worker: WorkerConnection | None) -> tuple[Any, Callable[[bool], None]]:
        conn = self.pool.getconn()
        return conn, lambda broken: self.pool.putconn(conn)

    def close(self) -> None:
        self.pool.close()


class Pool:
    """A small blocking pool: at most ``size`` connections, the idle ones reused, last in first out."""

    def __init__(self, connect: Callable[[], Any], size: int, timeout: float, what: str):
        self._connect = connect
        self._size = size
        self._timeout = timeout
        self._what = what
        self._idle: list[Any] = []
        self._open = 0
        self._cond = threading.Condition()
        self._closed = False

    def get(self) -> Any:
        deadline = time.monotonic() + self._timeout
        with self._cond:
            while True:
                if self._closed:
                    raise VukaError(f"vuka.db: the {self._what} pool is closed")
                if self._idle:
                    return self._idle.pop()
                if self._open < self._size:
                    self._open += 1
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    raise VukaError(
                        f"vuka.db: no free {self._what} connection in {self._timeout:g}s "
                        f"(all {self._size} in use: raise [db] pool_size or pool_timeout)"
                    )
                self._cond.wait(left)
        try:
            return self._connect()
        except BaseException:
            with self._cond:
                self._open -= 1
                self._cond.notify()
            raise

    def put(self, conn: Any, broken: bool = False) -> None:
        with self._cond:
            if broken or self._closed:
                self._open -= 1
                with contextlib.suppress(Exception):
                    conn.close()
            else:
                self._idle.append(conn)
            self._cond.notify()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            idle, self._idle = self._idle, []
            self._open -= len(idle)
            self._cond.notify_all()
        for c in idle:
            with contextlib.suppress(Exception):
                c.close()


class _Mysql(_Backend):
    name = "mysql"

    def __init__(self, s: Settings):
        require(s.url, asynchronous=False)
        import pymysql

        kw = s.url.pymysql()
        self.pool = Pool(lambda: pymysql.connect(**kw, autocommit=False), s.pool_size, s.pool_timeout, "MySQL")

    def acquire(self, worker: WorkerConnection | None) -> tuple[Any, Callable[[bool], None]]:
        conn = self.pool.get()
        try:
            conn.ping(reconnect=True)
        except BaseException:
            self.pool.put(conn, broken=True)
            raise
        return conn, lambda broken: self.pool.put(conn, broken)

    def begin(self, raw: Any) -> None:
        raw.begin()

    def close(self) -> None:
        self.pool.close()


_BACKENDS: dict[str, type[_Backend]] = {"sqlite": _Sqlite, "postgres": _Postgres, "mysql": _Mysql}


# -- the database ------------------------------------------------------------------


class Database:
    """The app's database: a connection pool (one SQLite connection per worker
    thread), a singleton built from ``[db]``.

    Handlers take :class:`Db` instead — a connection already inside the call's
    transaction. ``Database`` is for code outside a call: a script, a startup
    hook, a test seeding rows::

        with database.transaction() as db:
            db.execute("insert into notes (text) values (?)", ("hi",))
    """

    def __init__(self, s: Settings | None = None):
        s = s or settings()
        self.settings = s
        self.url = s.url
        self.backend = s.url.backend
        self._impl = _BACKENDS[self.backend](s)

    @classmethod
    def connect(cls, url: str) -> Database:
        """A database for ``url``, outside the app's settings (close it when done)."""
        from ._url import parse

        return cls(Settings(parse(url)))

    def __repr__(self) -> str:
        return f"<vuka.db.Database {self.url.redacted()}>"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def worker_connection(self) -> WorkerConnection:
        """A connection for one worker thread (SQLite), else an empty one."""
        return self._impl.worker()

    @contextlib.contextmanager
    def transaction(self, worker: WorkerConnection | None = None) -> Iterator[Db]:
        """A connection inside a transaction: committed when the block ends,
        rolled back when it raises."""
        impl = self._impl
        raw, release = impl.acquire(worker)
        broken = False
        try:
            impl.begin(raw)
            yield Db(raw, self.backend)
        except BaseException:
            try:
                impl.rollback(raw)
            except Exception as e:  # noqa: BLE001 — the call's own error is the one that matters
                broken = True
                print(f"vuka.db: rolling back: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            raise
        else:
            try:
                impl.commit(raw)
            except BaseException:
                with contextlib.suppress(Exception):
                    impl.rollback(raw)
                broken = True
                raise
        finally:
            release(broken)

    def close(self) -> None:
        """Close the pool (and SQLite's shared ``:memory:`` connection, when last)."""
        self._impl.close()
