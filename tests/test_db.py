"""vuka.db: settings, providers, transactions, the testing helpers (vuka-lang/python#37).

SQLite runs everywhere (the standard library; aiosqlite for AsyncDb, a test
dependency). PostgreSQL and MySQL run against a real server when one is
reachable — ``VUKA_TEST_POSTGRES_URL`` (default: the local server's
``postgres`` database, in a scratch schema dropped afterwards) and
``VUKA_TEST_MYSQL_URL`` (a throwaway database; unset → skipped) — and are
skipped cleanly otherwise; their provider wiring is also tested with the
drivers mocked, so CI without servers still covers it.
"""

import importlib.machinery
import os
import sqlite3
import sys
import threading
import types
import uuid

import pytest

import vuka
import vuka.db
import vuka.testing
from vuka import VukaError, _aio, _di
from vuka import config as cfg
from vuka.db import _providers, _settings, _testing
from vuka.db._settings import Settings
from vuka.db._sync import Database, Db, WorkerConnection
from vuka.db._url import parse


@pytest.fixture(autouse=True)
def clean_db_state():
    """Each test's [db] declaration, config values and vuka.db state end with it."""
    sections, values = dict(cfg._sections), cfg._state.values
    default, project = _settings.state.default, _settings.state.project
    yield
    cfg._sections.clear()
    cfg._sections.update(sections)
    cfg.apply(values) if values is not None else setattr(cfg._state, "values", None)
    _settings.state.default, _settings.state.project = default, project
    _testing.active = None


# -- backends under test -------------------------------------------------------------


def _pg_url() -> str | None:
    url = os.environ.get("VUKA_TEST_POSTGRES_URL", "postgres://localhost/postgres")
    try:
        import psycopg
    except ImportError:
        return None
    try:
        with psycopg.connect(parse(url).psycopg(), connect_timeout=2, autocommit=True) as c:
            c.execute("select 1")
    except Exception:  # noqa: BLE001 — no server: skipped
        return None
    return url


def _mysql_url() -> str | None:
    url = os.environ.get("VUKA_TEST_MYSQL_URL")
    if not url:
        return None
    try:
        import pymysql

        pymysql.connect(**parse(url).pymysql(), connect_timeout=2).close()
    except Exception:  # noqa: BLE001
        return None
    return url


PG = _pg_url()
MYSQL = _mysql_url()


@pytest.fixture
def pg_schema():
    """A scratch schema on the test server, its URL searching it; dropped afterwards."""
    import psycopg

    schema = "vuka_test_" + uuid.uuid4().hex[:8]
    with psycopg.connect(parse(PG).psycopg(), autocommit=True) as c:
        c.execute(f"create schema {schema}")
    sep = "&" if "?" in PG else "?"
    yield f"{PG}{sep}options=-csearch_path%3D{schema}"
    with psycopg.connect(parse(PG).psycopg(), autocommit=True) as c:
        c.execute(f"drop schema {schema} cascade")


@pytest.fixture(params=["sqlite", "sqlite-memory", "postgres", "mysql"])
def url(request, tmp_path):
    """Each backend's URL, for the tests that run on all of them."""
    if request.param == "sqlite":
        return f"sqlite:///{tmp_path}/app.db"
    if request.param == "sqlite-memory":
        return "sqlite://:memory:"
    if request.param == "postgres":
        if PG is None:
            pytest.skip("no PostgreSQL reachable (VUKA_TEST_POSTGRES_URL) or psycopg not installed")
        return request.getfixturevalue("pg_schema")
    if MYSQL is None:
        pytest.skip("no MySQL reachable: set VUKA_TEST_MYSQL_URL to a throwaway database (and install vuka[mysql])")
    return MYSQL


def _container(*classes):
    return _di.Container(_di.Graph.build([c.__vuka__ for c in classes]))


def _call(container, cls, name, *args):
    return container.call(cls.__vuka__, cls(), getattr(cls, name), vuka.Context(call="event", event=name), args)


def _acall(container, cls, name, *args):
    return _aio.run(
        container.acall(cls.__vuka__, cls(), getattr(cls, name), vuka.Context(call="event", event=name), args)
    )


ID = {"sqlite": "integer primary key", "postgres": "serial primary key", "mysql": "integer primary key auto_increment"}


def _notes_page():
    @vuka.live("/notes")
    class Notes(vuka.Live):
        def setup(self, db: vuka.Db):
            db.execute("drop table if exists notes")
            db.execute(f"create table notes (id {ID[db.backend]}, text varchar(100) not null)")

        def add(self, text: str, db: vuka.Db):
            db.execute(f"insert into notes (text) values ({db.placeholder})", (text,))

        def add_then_fail(self, text: str, db: vuka.Db):
            db.execute(f"insert into notes (text) values ({db.placeholder})", (text,))
            raise ValueError("nope")

        def texts(self, db: vuka.Db):
            return [r["text"] for r in db.fetchall("select text from notes order by id")]

        def count(self, db: vuka.Db):
            return db.scalar("select count(*) from notes")

    return Notes


# -- URLs -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "backend", "path"),
    [
        ("sqlite://", "sqlite", ":memory:"),
        ("sqlite://:memory:", "sqlite", ":memory:"),
        ("sqlite:///:memory:", "sqlite", ":memory:"),
        ("sqlite:///app.db", "sqlite", "/base/app.db"),
        ("sqlite:///data/app.db", "sqlite", "/base/data/app.db"),
        ("sqlite:////var/app.db", "sqlite", "/var/app.db"),
        ("postgres://u:p@h/n", "postgres", ""),
        ("postgresql+psycopg://u@h:6543/n", "postgres", ""),
        ("mysql://u:p@h/n", "mysql", ""),
        ("mariadb://u@h/n", "mysql", ""),
    ],
)
def test_url_parsing(raw, backend, path):
    u = parse(raw, "/base")
    assert u.backend == backend and u.path == path


def test_url_details_and_redaction():
    u = parse("postgres://ann:s%40cret@db.example:6543/shop")
    assert (u.user, u.password, u.host, u.port, u.database) == ("ann", "s@cret", "db.example", 6543, "shop")
    assert "s%40cret" not in u.redacted() and "***" in u.redacted()
    assert u.sqlalchemy() == "postgresql+psycopg://ann:s%40cret@db.example:6543/shop"
    m = parse("mysql://ann:pw@db/shop?unix_socket=/tmp/m.sock")
    assert m.pymysql() == {
        "host": "db",
        "port": 3306,
        "charset": "utf8mb4",
        "user": "ann",
        "password": "pw",
        "database": "shop",
        "unix_socket": "/tmp/m.sock",
    }
    assert m.sqlalchemy().startswith("mysql+pymysql://ann:pw@db/shop?") and m.sqlalchemy().endswith("charset=utf8mb4")
    assert m.sqlalchemy(asynchronous=True).startswith("mysql+aiomysql://")
    assert parse("sqlite:///a.db", "/x").sqlalchemy(asynchronous=True) == "sqlite+aiosqlite:////x/a.db"


@pytest.mark.parametrize(
    ("raw", "msg"),
    [
        ("", "no database URL"),
        ("postgress://h/n", 'did you mean "postgres"'),
        ("oracle://h/n", "starts sqlite://, postgres:// or mysql://"),
        ("mysql://h/n?charset=latin1", "utf8mb4, always"),
        ("mysql://h/n?sslmode=on", "isn't a MySQL setting"),
        ("sqlite:///a.db?mode=ro", r"takes no \?settings"),
    ],
)
def test_bad_urls(raw, msg):
    with pytest.raises(VukaError, match=msg):
        parse(raw)


# -- settings ---------------------------------------------------------------------------


def test_settings_from_the_engine_resolved_values(tmp_path):
    vuka.db.use("sqlite:///fallback.db")
    _settings.state.project = tmp_path
    cfg.apply({"db": {"url": "sqlite:///from-engine.db", "pool_size": 3, "busy_timeout": 2.5}})
    s = _settings.settings()
    assert s.url.path == str(tmp_path / "from-engine.db")
    assert (s.pool_size, s.busy_timeout, s.pool_timeout) == (3, 2.5, 30.0)
    cfg.apply({"db": {}})  # no layer sets the url: use()'s default
    assert _settings.settings().url.path == str(tmp_path / "fallback.db")


def test_settings_without_the_engine_read_vuka_toml_and_the_environment(tmp_path, monkeypatch):
    cfg._state.values = None
    monkeypatch.delenv("DB_URL", raising=False)
    monkeypatch.delenv("DB_POOL_SIZE", raising=False)
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "sqlite:///toml.db"\npool_size = 4\nbusy_timeout = "250ms"\n')
    _settings.state.project = tmp_path
    s = _settings.settings()
    assert s.url.path == str(tmp_path / "toml.db") and s.pool_size == 4 and s.busy_timeout == 0.25
    monkeypatch.setenv("DB_URL", "postgres://u@h/n")
    monkeypatch.setenv("DB_POOL_SIZE", "7")
    s = _settings.settings()
    assert s.url.backend == "postgres" and s.pool_size == 7


def test_vuka_toml_wins_over_use(tmp_path, monkeypatch):
    cfg._state.values = None
    monkeypatch.delenv("DB_URL", raising=False)
    _settings.state.project = tmp_path
    vuka.db.use("sqlite:///code.db")
    assert _settings.settings().url.path == str(tmp_path / "code.db")
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "sqlite:///file.db"\n')
    assert _settings.settings().url.path == str(tmp_path / "file.db")


def test_declaring_adds_the_table_and_the_providers():
    vuka.db.use("sqlite://")
    assert "db" in cfg._sections
    m = cfg._sections["db"].manifest()
    assert m["fields"] == {
        "url": "string",
        "pool_size": "int",
        "pool_timeout": "duration",
        "busy_timeout": "duration",
        "models": "[]string",
    }
    provided = _di.registry.snapshot()
    for t in (Database, Db, WorkerConnection, vuka.AsyncDb, vuka.db.AsyncDatabase, vuka.db.DbConfig):
        assert t in provided
    assert provided[WorkerConnection].scope == "worker"
    assert provided[Db].scope == provided[vuka.AsyncDb].scope == "call"
    assert provided[Database].scope == "singleton" and provided[_providers.DbCheck].eager


def test_auto_declares_from_a_db_table_and_leaves_an_app_owned_one(tmp_path):
    cfg._sections.pop("db", None)
    vuka.db.auto(tmp_path)
    assert "db" not in cfg._sections  # no [db]: nothing
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "sqlite://"\n')
    vuka.db.auto(tmp_path)
    assert cfg._sections["db"].cls is _settings.DbConfig

    from dataclasses import dataclass

    @dataclass
    class Mine:
        url: str = ""

    cfg._sections.pop("db")
    vuka.config.section("db", Mine)
    vuka.db.auto(tmp_path)
    assert cfg._sections["db"].cls is Mine


# -- transactions --------------------------------------------------------------------------


def test_commit_on_success_rollback_on_raise(url):
    vuka.db.use(url)
    Notes = _notes_page()
    c = _container(Notes)
    try:
        _call(c, Notes, "setup")
        _call(c, Notes, "add", "one")
        with pytest.raises(ValueError, match="nope"):
            _call(c, Notes, "add_then_fail", "two")
        assert _call(c, Notes, "texts") == ["one"]
    finally:
        with Database() as d, d.transaction() as db:
            db.execute("drop table if exists notes")
        c.close()


def test_sqlite_worker_connections_are_one_per_thread_in_wal(tmp_path):
    vuka.db.use(f"sqlite:///{tmp_path}/app.db")
    seen = []

    @vuka.live("/w")
    class W(vuka.Live):
        def go(self, w: WorkerConnection, db: vuka.Db):
            assert db.raw is w.raw  # the call's transaction is on the worker's connection
            seen.append(
                (
                    threading.get_ident(),
                    id(w.raw),
                    db.scalar("pragma journal_mode"),
                    db.scalar("pragma busy_timeout"),
                    db.scalar("pragma foreign_keys"),
                )
            )

    c = _container(W)
    both = threading.Barrier(2, timeout=10)

    def twice():
        _call(c, W, "go")
        both.wait()
        _call(c, W, "go")

    threads = [threading.Thread(target=twice) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    c.close()
    by_thread: dict[int, set[int]] = {}
    for ident, conn, mode, busy, fks in seen:
        by_thread.setdefault(ident, set()).add(conn)
        assert (mode, busy, fks) == ("wal", 5000, 1)
    assert len(by_thread) == 2 and all(len(v) == 1 for v in by_thread.values())
    assert len(set().union(*by_thread.values())) == 2


def test_sqlite_memory_is_one_connection_for_every_thread():
    vuka.db.use("sqlite://")
    seen = []

    @vuka.live("/m")
    class M(vuka.Live):
        def go(self, db: vuka.Db):
            seen.append(id(db.raw))

    c = _container(M)
    threads = [threading.Thread(target=_call, args=(c, M, "go")) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    c.close()
    assert len(set(seen)) == 1


def test_database_outside_a_call(tmp_path):
    with Database.connect(f"sqlite:///{tmp_path}/x.db") as d:
        with d.transaction() as db:
            db.execute("create table t (v integer)")
            db.executemany("insert into t values (?)", [(1,), (2,)])
        with pytest.raises(RuntimeError), d.transaction() as db:
            db.execute("insert into t values (3)")
            raise RuntimeError
        with d.transaction() as db:
            assert db.fetchall("select v from t order by v") == [{"v": 1}, {"v": 2}]
            assert db.fetchone("select v from t where v = 9") is None


# -- async --------------------------------------------------------------------------------


def _async_notes():
    @vuka.live("/anotes")
    class ANotes(vuka.Live):
        async def setup(self, db: vuka.AsyncDb):
            await db.execute("drop table if exists anotes")
            await db.execute(f"create table anotes (id {ID[db.backend]}, text varchar(100) not null)")

        async def add(self, text: str, db: vuka.AsyncDb):
            await db.execute(f"insert into anotes (text) values ({db.placeholder})", (text,))

        async def add_then_fail(self, text: str, db: vuka.AsyncDb):
            await db.execute(f"insert into anotes (text) values ({db.placeholder})", (text,))
            raise ValueError("nope")

        async def texts(self, db: vuka.AsyncDb):
            return [r["text"] for r in await db.fetchall("select text from anotes order by id")]

        async def count(self, db: vuka.AsyncDb):
            return await db.scalar("select count(*) from anotes")

    return ANotes


def test_async_commit_on_success_rollback_on_raise(url):
    if url.startswith("sqlite:///"):
        pytest.importorskip("aiosqlite")
    vuka.db.use(url)
    ANotes = _async_notes()
    c = _container(ANotes)
    try:
        _acall(c, ANotes, "setup")
        _acall(c, ANotes, "add", "one")
        with pytest.raises(ValueError, match="nope"):
            _acall(c, ANotes, "add_then_fail", "two")
        assert _acall(c, ANotes, "texts") == ["one"]
        assert _acall(c, ANotes, "count") == 1
    finally:
        c.close()
        with Database() as d, d.transaction() as db:
            db.execute("drop table if exists anotes")


def test_a_plain_handler_taking_asyncdb_is_a_startup_error():
    vuka.db.use("sqlite://")

    @vuka.live("/bad")
    class Bad(vuka.Live):
        def go(self, db: vuka.AsyncDb): ...

    with pytest.raises(VukaError, match="is a plain def but its parameter db needs AsyncDb"):
        _container(Bad)


# -- drivers --------------------------------------------------------------------------------


def _hide(monkeypatch, *mods):
    real = importlib.util.find_spec

    def find_spec(name, *a, **kw):
        return None if name in mods else real(name, *a, **kw)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)


def test_a_missing_driver_names_the_extra(monkeypatch):
    _hide(monkeypatch, "psycopg", "psycopg_pool", "pymysql", "aiomysql", "aiosqlite")
    with pytest.raises(VukaError, match=r"pip install 'vuka\[postgres\]'"):
        Database(Settings(parse("postgres://h/n")))
    with pytest.raises(VukaError, match=r"needs the async mysql driver \(aiomysql\).*vuka\[mysql\]"):
        vuka.db.AsyncDatabase(Settings(parse("mysql://h/n")))
    with pytest.raises(VukaError, match=r"vuka\[sqlite\]"):
        vuka.db.AsyncDatabase(Settings(parse("sqlite:///x.db")))
    vuka.db.use("mysql://u@h/n")
    with pytest.raises(VukaError, match=r"needs the mysql driver.*vuka\[mysql\]"):
        _providers.check()  # the eager startup check


def _fake_module(monkeypatch, name, **attrs):
    m = types.ModuleType(name)
    m.__spec__ = importlib.machinery.ModuleSpec(name, None)
    for k, v in attrs.items():
        setattr(m, k, v)
    monkeypatch.setitem(sys.modules, name, m)
    return m


class _FakeConn:
    def __init__(self, log, **kw):
        self.log, self.kw = log, kw
        log.append(("connect", kw))

    def ping(self, reconnect):
        self.log.append(("ping", reconnect))

    def begin(self):
        self.log.append("begin")

    def commit(self):
        self.log.append("commit")

    def rollback(self):
        self.log.append("rollback")

    def cursor(self, *a):
        log = self.log

        class Cur:
            def execute(self, sql, params=None):
                log.append(("execute", sql, params))

        return Cur()

    def close(self):
        self.log.append("close")


def test_mysql_wiring_with_the_driver_mocked(monkeypatch):
    log = []
    _fake_module(monkeypatch, "pymysql", connect=lambda **kw: _FakeConn(log, **kw))
    vuka.db.use("mysql://ann:pw@db/shop")
    Notes = _notes_page()
    c = _container(Notes)
    _call(c, Notes, "add", "x")
    with pytest.raises(ValueError):
        _call(c, Notes, "add_then_fail", "y")
    c.close()
    connect = log[0]
    assert connect[0] == "connect" and connect[1]["charset"] == "utf8mb4" and connect[1]["autocommit"] is False
    assert [e for e in log if e in ("begin", "commit", "rollback")] == ["begin", "commit", "begin", "rollback"]
    assert sum(1 for e in log if isinstance(e, tuple) and e[0] == "connect") == 1  # the pool reused it
    assert log[-1] == "close"


def test_postgres_wiring_with_the_driver_mocked(monkeypatch):
    log = []

    class Pool:
        def __init__(self, conninfo, **kw):
            log.append(("pool", conninfo, kw["max_size"], kw["kwargs"]))
            self.conn = _FakeConn(log)

        def getconn(self):
            return self.conn

        def putconn(self, conn):
            log.append("put")

        def close(self):
            log.append("closed")

    _fake_module(monkeypatch, "psycopg")
    _fake_module(monkeypatch, "psycopg_pool", ConnectionPool=Pool)
    vuka.db.use("postgres://ann@db/shop")
    cfg.apply({"db": {"url": "", "pool_size": 4}})
    Notes = _notes_page()
    c = _container(Notes)
    _call(c, Notes, "add", "x")
    with pytest.raises(ValueError):
        _call(c, Notes, "add_then_fail", "y")
    c.close()
    assert log[0] == ("pool", "postgresql://ann@db/shop", 4, {"autocommit": False})
    assert [e for e in log if e in ("commit", "rollback", "put")] == ["commit", "put", "rollback", "put"]
    assert log[-1] == "closed"


# -- vuka.testing --------------------------------------------------------------------------


def test_db_rollback_undoes_every_call_and_keeps_savepoint_semantics(url):
    vuka.db.use(url)
    Notes = _notes_page()
    c = _container(Notes)
    _call(c, Notes, "setup")
    _call(c, Notes, "add", "before")
    try:
        with vuka.testing.db_rollback() as tx:
            tx.execute(f"insert into notes (text) values ({'?' if url.startswith('sqlite') else '%s'})", ("seeded",))
            _call(c, Notes, "add", "in-test")
            with pytest.raises(ValueError):
                _call(c, Notes, "add_then_fail", "undone")  # its savepoint rolled back, the rest kept
            assert _call(c, Notes, "texts") == ["before", "seeded", "in-test"]
            seen = []
            t = threading.Thread(target=lambda: seen.append(_call(c, Notes, "count")))  # another worker
            t.start()
            t.join()
            assert seen == [3]
        assert _call(c, Notes, "texts") == ["before"]
    finally:
        with Database() as d, d.transaction() as db:
            db.execute("drop table if exists notes")
        c.close()


def test_db_rollback_refuses_asyncdb_and_nesting():
    vuka.db.use("sqlite://")
    ANotes = _async_notes()
    c = _container(ANotes)
    with vuka.testing.db_rollback():
        with pytest.raises(VukaError, match="db_truncate"):
            _acall(c, ANotes, "count")
        with pytest.raises(VukaError, match="don't nest"), vuka.testing.db_rollback():
            pass
    c.close()


def test_db_truncate(tmp_path):
    vuka.db.use(f"sqlite:///{tmp_path}/t.db")
    with Database() as d, d.transaction() as db:
        db.execute("create table a (id integer primary key autoincrement, v text)")
        db.execute("create table b (id integer primary key, a_id integer references a(id))")
        db.execute("create table alembic_version (version_num text)")
        db.execute("insert into a (v) values ('x')")
        db.execute("insert into b (a_id) values (1)")
        db.execute("insert into alembic_version values ('abc')")
    assert vuka.testing.db_truncate() == ["a", "b"]
    with Database() as d, d.transaction() as db:
        assert db.scalar("select count(*) from a") == db.scalar("select count(*) from b") == 0
        assert db.scalar("select count(*) from alembic_version") == 1
        db.execute("insert into a (v) values ('y')")
        assert db.scalar("select id from a") == 1  # AUTOINCREMENT reset


@pytest.mark.skipif(PG is None, reason="no PostgreSQL reachable (VUKA_TEST_POSTGRES_URL)")
def test_db_truncate_postgres(pg_schema):
    vuka.db.use(pg_schema)
    with Database() as d, d.transaction() as db:
        db.execute("create table a (id serial primary key, v text)")
        db.execute("create table b (id serial primary key, a_id integer references a(id))")
        db.execute("insert into a (v) values ('x')")
        db.execute("insert into b (a_id) values (1)")
    assert vuka.testing.db_truncate() == ["a", "b"]
    with Database() as d, d.transaction() as db:
        db.execute("insert into a (v) values ('y')")
        assert db.scalar("select id from a") == 1


# -- SQLAlchemy and Alembic ---------------------------------------------------------------------


def test_sqlalchemy_session_commits_and_rolls_back(tmp_path):
    pytest.importorskip("sqlalchemy")
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    import vuka.db.sqlalchemy as vsa

    vuka.db.use(f"sqlite:///{tmp_path}/sa.db")
    vsa.register()

    @vuka.live("/sa")
    class SA(vuka.Live):
        def setup(self, s: Session):
            s.execute(text("create table t (v text)"))

        def add(self, v: str, s: Session):
            s.execute(text("insert into t values (:v)"), {"v": v})

        def fail(self, v: str, s: Session):
            s.execute(text("insert into t values (:v)"), {"v": v})
            raise ValueError("nope")

        def rows(self, s: Session):
            return [r[0] for r in s.execute(text("select v from t"))]

        def mode(self, s: Session):
            return s.execute(text("pragma journal_mode")).scalar()

    c = _container(SA)
    _call(c, SA, "setup")
    _call(c, SA, "add", "a")
    with pytest.raises(ValueError):
        _call(c, SA, "fail", "b")
    assert _call(c, SA, "rows") == ["a"]
    assert _call(c, SA, "mode") == "wal"
    with vuka.testing.db_rollback():
        _call(c, SA, "add", "c")
        with pytest.raises(ValueError):
            _call(c, SA, "fail", "d")
        assert _call(c, SA, "rows") == ["a", "c"]
    assert _call(c, SA, "rows") == ["a"]
    c.close()


def test_sqlalchemy_async_session(tmp_path):
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("aiosqlite")
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession

    import vuka.db.sqlalchemy as vsa

    vuka.db.use(f"sqlite:///{tmp_path}/asa.db")
    vsa.register()

    @vuka.live("/asa")
    class ASA(vuka.Live):
        async def setup(self, s: AsyncSession):
            await s.execute(text("create table t (v text)"))

        async def fail(self, v: str, s: AsyncSession):
            await s.execute(text("insert into t values (:v)"), {"v": v})
            raise ValueError("nope")

        async def add(self, v: str, s: AsyncSession):
            await s.execute(text("insert into t values (:v)"), {"v": v})

        async def rows(self, s: AsyncSession):
            return [r[0] for r in await s.execute(text("select v from t"))]

    c = _container(ASA)
    _acall(c, ASA, "setup")
    _acall(c, ASA, "add", "a")
    with pytest.raises(ValueError):
        _acall(c, ASA, "fail", "b")
    assert _acall(c, ASA, "rows") == ["a"]
    c.close()


def test_alembic_url_and_configure(tmp_path, monkeypatch):
    import vuka.db.alembic

    cfg._state.values = None
    monkeypatch.delenv("DB_URL", raising=False)
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "postgres://ann:p%25w@db/shop"\n')
    assert vuka.db.alembic.url(project=tmp_path) == "postgresql+psycopg://ann:p%25w@db/shop"

    class Config:
        def set_main_option(self, k, v):
            self.opt = (k, v)

    c = Config()
    vuka.db.alembic.configure(c, project=tmp_path)
    assert c.opt == ("sqlalchemy.url", "postgresql+psycopg://ann:p%%25w@db/shop")
    monkeypatch.setenv("DB_URL", "sqlite:///env.db")
    assert vuka.db.alembic.url(project=tmp_path) == f"sqlite+pysqlite:///{tmp_path}/env.db"


def test_alembic_upgrade_against_sqlite(tmp_path, monkeypatch):
    """The recipe's files (what a --db scaffold writes) migrate the [db] database."""
    pytest.importorskip("alembic")
    from alembic import command
    from alembic.config import Config

    cfg._state.values = None
    monkeypatch.delenv("DB_URL", raising=False)
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "sqlite:///app.db"\n')
    mig = tmp_path / "migrations"
    (mig / "versions").mkdir(parents=True)
    (tmp_path / "alembic.ini").write_text("[alembic]\nscript_location = %(here)s/migrations\n")
    (mig / "env.py").write_text(
        "from alembic import context\n"
        "from sqlalchemy import create_engine\n"
        "import vuka.db.alembic\n"
        f"url = vuka.db.alembic.configure(context.config, project={str(tmp_path)!r})\n"
        "with create_engine(url).connect() as conn:\n"
        "    context.configure(connection=conn, target_metadata=None)\n"
        "    with context.begin_transaction():\n"
        "        context.run_migrations()\n"
    )
    (mig / "script.py.mako").write_text(
        "revision = ${repr(up_revision)}\ndown_revision = ${repr(down_revision)}\n"
        "from alembic import op\nimport sqlalchemy as sa\n\n"
        "def upgrade():\n    ${upgrades if upgrades else 'pass'}\n\n"
        "def downgrade():\n    ${downgrades if downgrades else 'pass'}\n"
    )
    (mig / "versions" / "0001_notes.py").write_text(
        'revision = "0001"\ndown_revision = None\n'
        "from alembic import op\nimport sqlalchemy as sa\n\n"
        "def upgrade():\n"
        '    op.create_table("notes", sa.Column("id", sa.Integer, primary_key=True), sa.Column("text", sa.Text))\n\n'
        'def downgrade():\n    op.drop_table("notes")\n'
    )
    command.upgrade(Config(str(tmp_path / "alembic.ini")), "head")
    with sqlite3.connect(tmp_path / "app.db") as c:
        assert c.execute("select version_num from alembic_version").fetchone() == ("0001",)
        assert c.execute("select count(*) from notes").fetchone() == (0,)


# -- Tortoise ORM ---------------------------------------------------------------------


def test_tortoise_url_mapping():
    assert parse("sqlite://:memory:").tortoise() == "sqlite://:memory:"
    assert parse("sqlite:///a.db", "/x").tortoise() == "sqlite:///x/a.db"
    u = parse("postgres://ann:s%40cret@db.example:6543/shop").tortoise()
    assert u == "psycopg://ann:s%40cret@db.example:6543/shop"
    m = parse("mysql://ann:pw@db/shop").tortoise()
    assert m.startswith("mysql://ann:pw@db/shop?") and m.endswith("charset=utf8mb4")


def test_tortoise_url_and_config(tmp_path, monkeypatch, clean_providers):
    pytest.importorskip("tortoise")
    import vuka.db.tortoise as vto

    cfg._state.values = None
    monkeypatch.delenv("DB_URL", raising=False)
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "postgres://ann:pw@db/shop"\npool_size = 7\n')
    assert vto.url(project=tmp_path) == "psycopg://ann:pw@db/shop?minsize=1&maxsize=7"
    c = vto.config(project=tmp_path, models=["app.models"], aerich=True)
    assert c["connections"]["default"] == "psycopg://ann:pw@db/shop?minsize=1&maxsize=7"
    assert c["apps"]["models"] == {"models": ["app.models", "aerich.models"], "default_connection": "default"}
    with pytest.raises(VukaError, match="no model modules"):
        vto.config(project=tmp_path, models=[])
    monkeypatch.setenv("DB_URL", "sqlite:///app.db")
    assert vto.url(project=tmp_path) == f"sqlite://{tmp_path}/app.db?busy_timeout=5000"


def test_tortoise_models_from_vuka_toml(tmp_path, monkeypatch, clean_providers):
    """[db] models names the modules; a models() call wins over it."""
    pytest.importorskip("tortoise")
    import vuka.db.tortoise as vto

    cfg._state.values = None
    monkeypatch.delenv("DB_URL", raising=False)
    monkeypatch.delenv("DB_MODELS", raising=False)
    monkeypatch.setattr(vto, "_models", [])
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "sqlite:///app.db"\nmodels = ["notes.models", "shop.models"]\n')
    c = vto.config(project=tmp_path, aerich=True)
    assert c["apps"]["models"]["models"] == ["notes.models", "shop.models", "aerich.models"]
    monkeypatch.setenv("DB_MODELS", "env.models")  # the key's env var, comma-separated
    assert vto.config(project=tmp_path)["apps"]["models"]["models"] == ["env.models"]
    vto.models("called.models")  # an explicit call wins over the key
    assert vto.config(project=tmp_path)["apps"]["models"]["models"] == ["called.models"]


def test_tortoise_models_discovered(tmp_path, monkeypatch, clean_providers):
    """No call, no key: the conventional models module is found on its own."""
    pytest.importorskip("tortoise")
    import importlib

    import vuka.db.tortoise as vto

    cfg._state.values = None
    monkeypatch.delenv("DB_URL", raising=False)
    monkeypatch.delenv("DB_MODELS", raising=False)
    monkeypatch.setattr(vto, "_models", [])
    monkeypatch.delitem(sys.modules, "models", raising=False)
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "sqlite:///app.db"\n')
    (tmp_path / "models.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    assert vto.config(project=tmp_path)["apps"]["models"]["models"] == ["models"]


def test_tortoise_no_models_error_names_the_fixes(tmp_path, monkeypatch, clean_providers):
    pytest.importorskip("tortoise")
    import vuka.db.tortoise as vto

    cfg._state.values = None
    monkeypatch.delenv("DB_URL", raising=False)
    monkeypatch.delenv("DB_MODELS", raising=False)
    monkeypatch.setattr(vto, "_models", [])
    monkeypatch.setattr(vto, "_importable", lambda m: False)
    (tmp_path / "vuka.toml").write_text('[db]\nurl = "sqlite:///app.db"\n')
    with pytest.raises(VukaError) as e:
        vto.config(project=tmp_path)
    msg = str(e.value)
    assert "models.py" in msg and '[db] models = ["app.models"]' in msg and "vuka.db.tortoise.models(" in msg


def _tortoise_models(monkeypatch, name):
    """A models module for Tortoise to load, in sys.modules for the test."""
    from tortoise import fields
    from tortoise.models import Model

    import vuka.db.tortoise as vto

    table = f"vuka_tort_{uuid.uuid4().hex[:8]}"
    mod = types.ModuleType(name)

    class Note(Model):
        id = fields.IntField(primary_key=True)
        text = fields.TextField()

        Meta = type("Meta", (), {"table": table})  # a class body can't read the function's variable

    mod.Note = Note
    monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(vto, "_models", [name])
    return Note, table


@pytest.fixture
def clean_providers():
    """The providers a test registers end with it — vuka.db.tortoise unloaded
    too, or declare() would re-add its eager Orm to every later app."""
    snap = _di.registry.snapshot()
    yield
    _di.registry.restore(snap)
    sys.modules.pop("vuka.db.tortoise", None)


def _tortoise_page(Note, table):
    from tortoise import Tortoise, connections

    import vuka.db.tortoise as vto

    @vuka.live(f"/tort-{uuid.uuid4().hex[:8]}")
    class T(vuka.Live):
        async def setup(self, orm: vto.Orm):
            await Tortoise.generate_schemas()

        async def add(self, v: str, orm: vto.Orm):  # no Atomic: each query commits on its own
            await Note.create(text=v)

        async def add_atomic(self, v: str, tx: vto.Atomic):
            await Note.create(text=v)

        async def fail(self, v: str, tx: vto.Atomic):
            await Note.create(text=v)
            raise ValueError("nope")

        async def rows(self, orm: vto.Orm):
            return [n.text for n in await Note.all().order_by("id")]

        async def drop(self, orm: vto.Orm):
            await connections.get("default").execute_script(f"drop table if exists {table}")

    return T


def test_tortoise_orm_and_atomic_sqlite(tmp_path, monkeypatch, clean_providers):
    """Startup init, models used directly (autocommit), and Atomic's call transaction."""
    pytest.importorskip("tortoise")
    import vuka.db.tortoise as vto

    Note, table = _tortoise_models(monkeypatch, "t_tortoise_models")
    vuka.db.use(f"sqlite:///{tmp_path}/tort.db")
    vto.register()
    T = _tortoise_page(Note, table)
    c = _container(T)
    c.start()  # the eager Orm: Tortoise.init at startup
    try:
        _acall(c, T, "setup")
        _acall(c, T, "add", "a")
        _acall(c, T, "add_atomic", "b")
        with pytest.raises(ValueError):
            _acall(c, T, "fail", "x")  # Atomic rolls the call's writes back
        assert _acall(c, T, "rows") == ["a", "b"]
        with vuka.testing.db_rollback(), pytest.raises(VukaError, match="db_truncate"):
            _acall(c, T, "add_atomic", "z")
    finally:
        c.close()  # Tortoise.close_connections at shutdown


def test_tortoise_init_without_models_fails(tmp_path, monkeypatch, clean_providers):
    pytest.importorskip("tortoise")
    import vuka.db.tortoise as vto

    monkeypatch.setattr(vto, "_models", [])
    monkeypatch.setattr(vto, "_importable", lambda m: False)
    vuka.db.use(f"sqlite:///{tmp_path}/none.db")
    vto.register()
    c = _di.Container(_di.Graph.build([]))
    with pytest.raises(VukaError, match="vuka.db.tortoise.models"):
        c.start()
    c.close()


@pytest.mark.parametrize("server", ["postgres", "mysql"])
def test_tortoise_server_roundtrip(server, monkeypatch, clean_providers):
    url_ = PG if server == "postgres" else MYSQL
    if url_ is None:
        pytest.skip(f"no {server} reachable (VUKA_TEST_{server.upper()}_URL)")
    pytest.importorskip("tortoise")
    if server == "mysql":
        pytest.importorskip("aiomysql")
    import vuka.db.tortoise as vto

    Note, table = _tortoise_models(monkeypatch, f"t_tortoise_{server}_models")
    vuka.db.use(url_)
    vto.register()
    T = _tortoise_page(Note, table)
    c = _container(T)
    c.start()
    try:
        _acall(c, T, "setup")
        _acall(c, T, "add_atomic", "a")
        with pytest.raises(ValueError):
            _acall(c, T, "fail", "b")
        assert _acall(c, T, "rows") == ["a"]
    finally:
        try:
            _acall(c, T, "drop")
        finally:
            c.close()


def test_db_truncate_keeps_aerich(tmp_path):
    vuka.db.use(f"sqlite:///{tmp_path}/a.db")
    with Database() as d, d.transaction() as db:
        db.execute("create table aerich (id integer primary key)")
        db.execute("create table notes (id integer primary key)")
        db.execute("insert into aerich (id) values (1)")
    assert vuka.testing.db_truncate() == ["notes"]
    with Database() as d, d.transaction() as db:
        assert db.scalar("select count(*) from aerich") == 1
