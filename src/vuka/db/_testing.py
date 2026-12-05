"""Tests against a real database: each test's calls inside one transaction,
rolled back at its end (:func:`db_rollback`); or the tables emptied
(:func:`db_truncate`) where that can't work."""

from __future__ import annotations

import contextlib
import itertools
import threading
from collections.abc import Iterator
from typing import Any

from .._errors import VukaError
from ._settings import settings
from ._sync import Database, Db, Params


class Rollback:
    """One test's transaction. Every ``vuka.db.Db`` a call injects while it
    lasts is this connection, the call inside a savepoint of it (released on
    success, rolled back to on error, as the call's own transaction would
    be); at the end the whole transaction rolls back. The calls take turns
    on the connection.

    It is a :class:`Db` itself, for seeding rows the calls then see::

        with vuka.testing.db_rollback() as db:
            db.execute("insert into notes (text) values (?)", ("seeded",))
    """

    def __init__(self, database: Database | None = None):
        self._given = database
        self._database: Database | None = None
        self._raw: Any = None
        self._release: Any = None
        self.lock = threading.Lock()
        self._n = itertools.count(1)
        #: SQLAlchemy's connection, when its Session is used (vuka.db.sqlalchemy)
        self.sa: Any = None

    @property
    def database(self) -> Database:
        if self._database is None:
            self._database = self._given or Database(settings())
        return self._database

    def _ensure(self) -> Db:
        if self._raw is None:
            d = self.database
            raw, release = d._impl.acquire(None)
            try:
                d._impl.begin(raw)
            except BaseException:
                release(True)
                raise
            self._raw, self._release = raw, release
        return Db(self._raw, self.database.backend)

    @contextlib.contextmanager
    def call(self) -> Iterator[Db]:
        """One call's connection: a savepoint of the test's transaction."""
        with self.lock:
            db = self._ensure()
            name = f"vuka_call_{next(self._n)}"
            db.execute(f"SAVEPOINT {name}")
            try:
                yield db
            except BaseException:
                db.execute(f"ROLLBACK TO SAVEPOINT {name}")
                db.execute(f"RELEASE SAVEPOINT {name}")
                raise
            else:
                db.execute(f"RELEASE SAVEPOINT {name}")

    # the Db surface, for the test's own rows
    def execute(self, sql: str, params: Params = ()) -> Any:
        with self.lock:
            return self._ensure().execute(sql, params)

    def executemany(self, sql: str, seq: Any) -> Any:
        with self.lock:
            return self._ensure().executemany(sql, seq)

    def fetchall(self, sql: str, params: Params = ()) -> list[dict[str, Any]]:
        with self.lock:
            return self._ensure().fetchall(sql, params)

    def fetchone(self, sql: str, params: Params = ()) -> dict[str, Any] | None:
        with self.lock:
            return self._ensure().fetchone(sql, params)

    def scalar(self, sql: str, params: Params = ()) -> Any:
        with self.lock:
            return self._ensure().scalar(sql, params)

    def close(self) -> None:
        with self.lock:
            if self.sa is not None:
                conn, trans = self.sa
                self.sa = None
                with contextlib.suppress(Exception):
                    trans.rollback()
                with contextlib.suppress(Exception):
                    conn.close()
            if self._raw is not None:
                raw, release = self._raw, self._release
                self._raw = self._release = None
                broken = False
                try:
                    self.database._impl.rollback(raw)
                except Exception:  # noqa: BLE001
                    broken = True
                release(broken)
            if self._database is not None and self._given is None:
                self._database.close()
            self._database = None


#: The rollback in effect, if any: the Db provider reads it on every call.
active: Rollback | None = None
_lock = threading.Lock()


@contextlib.contextmanager
def db_rollback(database: Database | None = None) -> Iterator[Rollback]:
    """Run the block's calls inside one transaction, rolled back at its end.

    Every ``vuka.db.Db`` (and ``sqlalchemy.orm.Session`` from
    ``vuka.db.sqlalchemy``) injected while it lasts shares one connection,
    each call in a savepoint, so a test sees its calls' writes and the next
    test starts from the database as it was::

        @pytest.fixture
        def app():
            with vuka.testing.start(APP) as app, vuka.testing.db_rollback():
                yield app

    The limits: it covers the sync ``Db`` (and SQLAlchemy's sync
    ``Session``) on every backend, all three support savepoints; an
    ``AsyncDb`` call under it fails with a pointer to :func:`db_truncate`,
    since an async driver's connection can't join the sync transaction.
    Code that commits for itself (``db.raw.commit()``, a
    ``Database.transaction()`` of its own) bypasses it. Calls take turns
    on the one connection. The database is the app's ``[db]`` (resolved
    when first used, so enter it before or after ``vuka.testing.start``),
    or ``database``.
    """
    global active
    rb = Rollback(database)
    with _lock:
        if active is not None:
            raise VukaError("vuka.testing.db_rollback: one is in effect already; they don't nest")
        active = rb
    try:
        yield rb
    finally:
        with _lock:
            active = None
        rb.close()


#: Tables db_truncate leaves alone: the migration tools' bookkeeping.
KEEP = ("alembic_version", "aerich")


def db_truncate(*tables: str, database: Database | None = None) -> list[str]:
    """Empty ``tables`` (default: every table but the migration tools'
    bookkeeping, Alembic's ``alembic_version`` and Aerich's ``aerich``);
    the tables emptied.

    For what :func:`db_rollback` can't cover — ``AsyncDb`` calls, code that
    commits for itself — call it between tests. PostgreSQL restarts the
    identities and cascades (``TRUNCATE … RESTART IDENTITY CASCADE``);
    MySQL truncates with the foreign-key checks off; SQLite deletes the rows
    and resets ``AUTOINCREMENT`` counters.
    """
    own = database is None
    d = database or Database(settings())
    try:
        with d.transaction() as db:
            names = list(tables) or [t for t in _tables(db) if t not in KEEP]
            if not names:
                return []
            if db.backend == "postgres":
                db.execute("TRUNCATE " + ", ".join(_quote(db, t) for t in names) + " RESTART IDENTITY CASCADE")
            elif db.backend == "mysql":
                db.execute("SET FOREIGN_KEY_CHECKS = 0")
                try:
                    for t in names:
                        db.execute(f"TRUNCATE TABLE {_quote(db, t)}")
                finally:
                    db.execute("SET FOREIGN_KEY_CHECKS = 1")
            else:
                db.execute("PRAGMA defer_foreign_keys = ON")
                for t in names:
                    db.execute(f"DELETE FROM {_quote(db, t)}")
                if db.scalar("SELECT name FROM sqlite_master WHERE name = 'sqlite_sequence'"):
                    db.executemany("DELETE FROM sqlite_sequence WHERE name = ?", [(t,) for t in names])
            return names
    finally:
        if own:
            d.close()


def _tables(db: Db) -> list[str]:
    if db.backend == "sqlite":
        rows = db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
    elif db.backend == "postgres":
        rows = db.fetchall(
            "SELECT table_name AS name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
        )
    else:
        rows = db.fetchall(
            "SELECT table_name AS name FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE'"
        )
    return sorted(str(r["name"] if "name" in r else next(iter(r.values()))) for r in rows)


def _quote(db: Db, name: str) -> str:
    q = "`" if db.backend == "mysql" else '"'
    return ".".join(q + part.replace(q, q + q) + q for part in name.split("."))
