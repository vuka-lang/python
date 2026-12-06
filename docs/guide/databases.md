# Databases

[[toc]]

`vuka.db` connects an app to SQLite, PostgreSQL or MySQL through Python's
own drivers. You name the database once; a handler that wants to read or
write takes a connection as a parameter, and that connection is already
inside the call's transaction — committed when the handler returns,
rolled back when it raises.

## A complete example

A notes page over SQLite, in three files. `store.py` creates the table
when the app starts:

```python
# store.py
import vuka
from vuka.db import Database


class Schema: ...


@vuka.provide(eager=True)          # at startup, once the settings are resolved
def schema(database: Database) -> Schema:
    with database.transaction() as db:
        db.execute("create table if not exists notes (id integer primary key, text text not null)")
    return Schema()
```

The page takes a `vuka.Db` wherever it touches the database:

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka
import store  # noqa: F401 — the schema


@vuka.live("/")
class Notes(vuka.Live):
    notes: list = []

    def mount(self, db: vuka.Db):
        self.notes = db.fetchall("select id, text from notes order by id")

    def add(self, text: str, db: vuka.Db):
        db.execute("insert into notes (text) values (?)", (text,))
        self.notes = db.fetchall("select id, text from notes order by id")
</script>

<main>
  <ul>
    for _, n := range notes {
      <li key={n.id}>{n.text}</li>
    }
  </ul>
  <button onClick={add("another note")}>Add a note</button>
</main>
```

And `app.py` names the database:

```python
# app.py
import vuka
import vuka.db

vuka.db.use("sqlite:///notes.db")
vuka.run()
```

`add` commits when it returns. If it raises, the insert is rolled back,
the page keeps its previous state and shows the error.

## Installing a driver

The core package has no dependencies. SQLite's synchronous driver is in
the standard library; everything else is an extra:

```console
$ pip install 'vuka[postgres]'      # psycopg 3 + psycopg_pool
$ pip install 'vuka[mysql]'         # PyMySQL + aiomysql (utf8mb4, always)
$ pip install 'vuka[sqlite]'        # aiosqlite, for AsyncDb (sync SQLite is the standard library's)
$ pip install 'vuka[tortoise]'      # Tortoise ORM — the default ORM, on top of any of them
$ pip install 'vuka[sqlalchemy]'    # SQLAlchemy 2 (with asyncio), the alternative
```

| extra | installs | gives |
|---|---|---|
| none | — | SQLite, `vuka.Db` |
| `sqlite` | aiosqlite | SQLite, `vuka.AsyncDb` |
| `postgres` | `psycopg[binary]` ≥ 3, `psycopg_pool` | PostgreSQL, `vuka.Db` and `vuka.AsyncDb` |
| `mysql` | PyMySQL, aiomysql | MySQL / MariaDB, `vuka.Db` and `vuka.AsyncDb` |
| `tortoise` | `tortoise-orm` ≥ 0.21 | the default ORM, async models over any of the above |
| `sqlalchemy` | `SQLAlchemy[asyncio]` ≥ 2 | `Session` / `AsyncSession` over any of the above |

A driver is imported when the database is first used. A missing one stops
the app at startup, naming the extra to install:

```text
vuka.db: postgres://app:***@db/shop needs the postgres driver, which isn't installed: pip install 'vuka[postgres]'
```

## Naming the database

The database's URL is the `url` key of the `[db]` settings table, so it
resolves through the same layers as any other setting
([Configuration](/guide/configuration)): `DB_URL` in the environment wins
over the files. `vuka.db.use(url)` in code gives the default when no layer
sets it — handy for a development database that production overrides:

```python
import vuka.db

vuka.db.use("sqlite:///notes.db")   # development; DB_URL=postgres://… in production
```

```toml
[db]
url = "postgres://app:secret@localhost/shop"   # sqlite:///notes.db, sqlite://:memory:, mysql://app:pw@host/shop
pool_size = 10           # connections a pool holds (PostgreSQL, MySQL, async SQLite)
pool_timeout = "30s"     # how long a call waits for a free connection
busy_timeout = "5s"      # SQLite: how long a write waits for another's lock
models = ["app.models"]  # the modules holding the ORM's models (Tortoise); unset: models, else app.models
```

- **The scheme picks the backend:** `sqlite://`, `postgres://` (or
  `postgresql://`), `mysql://` (or `mariadb://`). A `+driver` suffix is
  accepted and ignored.
- **SQLite paths.** A relative path (`sqlite:///notes.db`) resolves
  against the app's folder; `sqlite:////var/lib/app.db` is absolute.
- **MySQL** URLs may carry `unix_socket`, `connect_timeout` and
  `ssl_ca`/`ssl_cert`/`ssl_key`. The charset is always `utf8mb4`.

An app has a database as soon as any of these is true: its settings have
a `[db]` table, it calls `vuka.db.use(url)`, or it names one of the
database types (`vuka.Db`, `from vuka.db import Db`). Until then nothing
database-related is loaded.

::: warning Engine version
`[db]` in `vuka.toml` needs a vuka-engine that lets a Python app declare
the table; an older engine refuses it ("[db] is the Go build's"). The
environment variables (`DB_URL`, `DB_POOL_SIZE`, …) and `vuka.db.use(url)`
work with every engine.
:::

## Connections and queries

`vuka.Db` (and `vuka.AsyncDb`, its async twin) is one connection inside
the call's transaction:

| method | returns |
|---|---|
| `execute(sql, params)` | the driver's cursor (`rowcount`, `lastrowid`) |
| `executemany(sql, rows)` | runs the statement once per row |
| `fetchall(sql, params)` | every row, as dicts by column name |
| `fetchone(sql, params)` | the first row as a dict, or `None` |
| `scalar(sql, params)` | the first column of the first row |
| `placeholder` | the driver's placeholder: `?` on SQLite, `%s` on PostgreSQL and MySQL |
| `raw` | the driver's own connection, for anything else |

The SQL is the driver's own, placeholders included. Never commit or roll
back on `db.raw`: the end of the call does that.

### Async handlers

An `async def` handler takes `vuka.AsyncDb` and awaits every method:

```python
import vuka


@vuka.live("/async")
class AsyncNotes(vuka.Live):
    notes: list = []

    async def mount(self, db: vuka.AsyncDb):
        self.notes = await db.fetchall("select id, text from notes order by id")

    async def add(self, text: str, db: vuka.AsyncDb):
        await db.execute("insert into notes (text) values (?)", (text,))
        self.notes = await db.fetchall("select id, text from notes order by id")
```

A plain `def` handler can't take `AsyncDb` — it would block its worker on
the event loop — and saying so is a startup error. An `async def` handler
should take `AsyncDb`, not `Db`.

### The providers

The database types are ordinary [services](/guide/services), so any
handler, provider or cron can ask for them:

| type | scope | what it is |
|---|---|---|
| `vuka.db.Database` | singleton | the pool, closed at shutdown. `database.transaction()` is a transaction outside a call: startup code, a script |
| `vuka.db.WorkerConnection` | `"worker"` | SQLite: the worker thread's own connection; empty for the pooled backends |
| `vuka.Db` | `"call"` | a connection inside the call's transaction |
| `vuka.db.AsyncDatabase` | singleton (async) | the async pool, on the SDK's event loop |
| `vuka.AsyncDb` | `"call"` (async) | the same, for `async def` handlers |
| `vuka.db.DbConfig` | singleton | the resolved `[db]` table |

## SQLite in production

SQLite works well for a single server when it is set up for concurrent
use, and vuka does that for you:

- Each worker thread keeps one connection (`scope="worker"`), so a call's
  queries never wait for a pool.
- The file is switched to WAL once at startup, so readers don't block the
  writer.
- Each connection sets `busy_timeout` (a write waits for another's lock
  instead of failing at once), `foreign_keys = ON` and
  `synchronous = NORMAL`.
- Transactions are `BEGIN` (deferred) … `COMMIT`.

`sqlite://:memory:` is one database per process, so it is **one
connection**: every call — `AsyncDb` included — takes its turn on it, one
transaction at a time. Use it for tests and demos, not for an app serving
several visitors.

## Tortoise ORM

Plain SQL through `vuka.Db` and [engine-run reads](#engine-run-reads) need
no ORM at all. When you want models, [Tortoise
ORM](https://tortoise.github.io/) is the default: async models that fit
vuka's `async def` handlers, configured from the same `[db]` — nothing is
named twice. `pip install 'vuka[tortoise]'`, then one import in `app.py`
and the models in `models.py`:

<!-- docs:nobuild -->
```python
# app.py
import vuka
import vuka.db.tortoise  # noqa: F401 — starts Tortoise over [db]

vuka.run()
```

<!-- docs:nobuild -->
```python
# models.py — found on its own: models, else app.models
from tortoise import fields
from tortoise.models import Model


class Note(Model):
    id = fields.IntField(primary_key=True)
    text = fields.TextField()
```

```toml
# vuka.toml
[db]
url = "sqlite:///notes.db"           # or vuka.db.use() / DB_URL, as ever
```

Models living elsewhere are named in the same table — or in code with
`vuka.db.tortoise.models("notes.models")`, which wins over the key:

<!-- docs:nobuild -->
```toml
[db]
models = ["notes.models", "shop.models"]
```

That is the whole setup. Tortoise is initialized when the app starts — the
URL derived from `[db]` (`pool_size` and `busy_timeout` applied), its
drivers the extras above (aiosqlite, psycopg, aiomysql) — and its
connections are closed at shutdown. Handlers use the models directly;
Tortoise is asyncio-only, so handlers that touch models are `async def`:

```python
import vuka
from vuka.db.tortoise import Atomic

from models import Note


@vuka.live("/notes")
class Notes(vuka.Live):
    notes: list = []

    async def mount(self):
        self.notes = [{"id": n.id, "text": n.text} for n in await Note.all().order_by("id")]

    async def add(self, text: str, tx: Atomic):
        await Note.create(text=text)
        self.notes = [{"id": n.id, "text": n.text} for n in await Note.all().order_by("id")]
```

- **Transactions are the parameter's to ask for.** Tortoise's connections
  autocommit — each query commits on its own, and vuka can't wrap model
  calls it never sees, so by default a handler's queries are *not* one
  transaction (`vuka.AsyncDb` differs here, honestly). A handler that
  takes a `vuka.db.tortoise.Atomic` parameter, like `add` above, runs
  inside `in_transaction()`: committed when the call returns, rolled back
  when it raises. Concurrent calls get separate transactions.
- **Startup schema.** While the app has no migrations, an eager provider
  can create the tables (`safe=True` keeps existing ones):

  ```python
  import vuka
  from tortoise import Tortoise
  from vuka.db.tortoise import Orm


  class Schema: ...


  @vuka.provide(eager=True)
  async def schema(orm: Orm) -> Schema:
      await Tortoise.generate_schemas(safe=True)
      return Schema()
  ```

  For real migrations, use [Aerich](#migrations-with-aerich) below.
- **One database, separate connections.** The models, `vuka.Db` and the
  engine's reads all open the `[db]` database, each over its own
  connections — so `sqlite://:memory:`, which is one private database per
  connection, gives Tortoise a database of its own. Use a file.
- **Testing.** `vuka.testing.db_rollback` can't cover an async ORM (its
  connections can't join the sync test transaction): an `Atomic` call
  under it fails with a pointer to `vuka.testing.db_truncate()`, which
  empties the tables between tests and leaves Aerich's `aerich` table
  alone, like Alembic's `alembic_version`.
- `vuka.db.tortoise.url()` and `config()` give the Tortoise `db_url` and
  the `Tortoise.init(config=…)` dict for the app's `[db]` — resolved like
  `vuka.db.alembic`'s: under the app the settings as the engine reads
  them, without it `DB_URL` and the files.

## Migrations with Aerich

Tortoise's migration tool is [Aerich](https://github.com/tortoise/aerich)
(`pip install aerich`; vuka doesn't bundle it).
`vuka.db.tortoise.config(aerich=True)` hands it the database the app
resolves, so the URL lives in one place:

<!-- docs:nobuild -->
```python
# settings.py
import vuka.db.tortoise

TORTOISE_ORM = vuka.db.tortoise.config(aerich=True)   # [db]'s URL + the app's model modules + aerich.models
```

```console
$ aerich init -t settings.TORTOISE_ORM     # once; writes aerich's own config
$ aerich init-db                           # first migration from the models
$ aerich migrate && aerich upgrade         # after a model change
```

Aerich runs without the engine, so the settings are read as
`vuka.db.alembic` reads them: `DB_URL` (and the other `DB_*` variables),
the `--config` / `VUKA_CONFIG` file, then the `vuka.toml` of the folder
Aerich runs in; `config(project=…)` names another folder.

## SQLAlchemy

SQLAlchemy is the fully supported alternative ORM.
`import vuka.db.sqlalchemy` (once, anywhere) adds SQLAlchemy's own types
as providers over the same `[db]`:

```python
import vuka
import vuka.db.sqlalchemy
from sqlalchemy import Integer, String, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class Base(DeclarativeBase):
    pass


class Note(Base):
    __tablename__ = "notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(String)


@vuka.live("/notes")
class Notes(vuka.Live):
    notes: list = []

    def mount(self, session: Session):
        self.notes = [n.text for n in session.scalars(select(Note).order_by(Note.id))]
```

- `sqlalchemy.Engine` is a singleton (`postgresql+psycopg`, `mysql+pymysql`
  with utf8mb4, `sqlite+pysqlite` in WAL).
- `sqlalchemy.orm.Session` is per call, inside `session.begin()`: committed
  when the handler returns, rolled back when it raises.
- `AsyncEngine` and `AsyncSession` serve `async def` handlers (psycopg
  async, aiomysql, aiosqlite).

## Migrations with Alembic

vuka doesn't bundle Alembic (`pip install alembic`). `vuka.db.alembic`
hands Alembic's `env.py` the database the app resolves, so the URL lives
in one place and `alembic.ini` names none. These are the files
`vuka new --lang=python --db=…` writes:

```ini
# alembic.ini
[alembic]
script_location = %(here)s/migrations
```

<!-- docs:nobuild -->
```python
# migrations/env.py
from alembic import context
from sqlalchemy import create_engine

import vuka.db.alembic

url = vuka.db.alembic.configure(context.config)   # sets sqlalchemy.url from [db]
target_metadata = None                            # or your models' Base.metadata

if context.is_offline_mode():
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    with create_engine(url).connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
```

Add Alembic's own `migrations/script.py.mako` and `migrations/versions/`,
then run `alembic upgrade head` in the app's folder.

Alembic runs without the engine, so `vuka.db.alembic` reads the settings
itself: `DB_URL` (and the other `DB_*` variables), the `--config` /
`VUKA_CONFIG` file, then the project's `vuka.toml`. `url(project=…)` names
another folder; env files aren't read. `url(asynchronous=True)` gives the
async driver's URL for an async `env.py`.

## Engine-run reads

Many pages only show a query's rows: an order list, a product page. Such a
page can leave the query to the engine. The engine runs it on its own pool
against the same database before the page renders, and a page with
queries and no `mount` costs your app **no call at all** to load, join or
patch.

<!-- docs:app reads -->
```vuka-html
<!-- pages/orders/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/orders", subscribe="orders")
class Orders(vuka.Live):
    status: vuka.Url[str] = "open"
    orders: list[dict] = vuka.query("select id, total from orders where status = :status order by id limit 50")

    def ship(self, id: int, db: vuka.Db):
        db.execute("update orders set status = 'shipped' where id = ?", (id,))
        self.reread()                 # the engine runs the page's queries again before the reply
</script>

<ul>
  for _, o := range orders {
    <li key={o.id}>#{o.id} {o.total} <button onClick={ship(o.id)}>Ship</button></li>
  }
</ul>
```

<!-- docs:app reads -->
```vuka-html
<!-- pages/orders/view.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/orders/{id}", load=vuka.query("select id, total, status from orders where id = :id"))
class Order(vuka.Live):               # the row's columns fill the fields; no row is a 404
    id: vuka.Url[int] = 0
    total: float = 0
    status: str = ""
</script>

<h1>Order {id}</h1>
<p>{total} · {status}</p>
```

<!-- docs:app reads -->
```python
# app.py
import vuka
import vuka.db

vuka.db.use("sqlite:///shop.db")
vuka.run()
```

On the repository's benchmark, the same 50-row list page served
**1,248 requests/s** with a `mount` running the query and **6,404
requests/s** as an engine-run read — 5.1× the requests at a fifth of the
latency, with the Python process idle
([bench/BENCH.md](https://github.com/vuka-lang/python/blob/main/bench/BENCH.md#engine-run-reads-a-list-page-over-sqlite-vuka-langweb203)).

- **Two forms.** A field's query fills it with rows (a list of dicts), or
  with `one=True` the first row (a dict, or `None`). `load=` on the page
  — a query or a tuple of them — fills the fields its columns name from
  its one row.
- **Parameters.** `:name` binds the page's `vuka.Url` field of that name.
  Other sources go in `params=`:
  `params={"me": vuka.From.visitor("user.id"), "n": vuka.From.config("shop.page_size")}`
  (`vuka.From.visitor` takes `"id"`, `"user.id"` or `"values.<key>"`).
  Parameters are always bound, never written into the SQL.
- **Reads only.** A query is one `SELECT` (or `WITH … SELECT`) and runs in
  a read-only transaction. Simple declared mutations are `vuka.exec`'s
  ([Engine-run writes](#engine-run-writes)); anything with logic stays the
  app's, through `vuka.Db`.
- **Checked at startup.** The engine prepares every query when the app
  starts: a wrong table or column stops it with the database's message
  and the query's line.
- **With a `mount`**, the queries run first and `mount` sees their rows.
  A page with `mount` or `update`, or with topics read from its fields,
  is mounted by the app as usual.
- **Reading again.** `self.reread()` (every query of the page) or
  `self.reread("orders")` from an event, `info`, `update` or `on_change`
  has the engine run them over the state the handler left. A cached page
  keeps its rows with its mount; a `vuka.publish` on its tag reads them
  again.
- **A real database.** The engine reads a database file or server, so a
  `sqlite://:memory:` database — the app process's alone — fails startup.

## Engine-run writes

The write side of the same idea: the "archive this row", "increment this
counter", "insert this form" class of event needs no app call either. A
class attribute whose value is `vuka.exec` takes the event of its name,
and the engine runs the statement itself:

```python
@vuka.live("/orders")
class Orders(vuka.Live):
    status: vuka.Url[str] = "open"
    orders: list[dict] = vuka.query(
        "select id, title, status from orders where status = :status order by id")
    archive = vuka.exec(
        "update orders set status = 'done' where id = :id and owner = :me",
        params={"id": vuka.From.arg(0), "me": vuka.From.visitor("user.id")},
        reread="orders")
```

The markup binds it like any event — `<button onClick={archive(o.id)}>` —
and the whole round trip (gate, rate limit, the UPDATE, the queries
`reread` names, the patched render) runs in the engine, with no call to
the app.

- **One statement.** A write is one `INSERT`, `UPDATE` or `DELETE`; a
  `SELECT`, a second statement, `RETURNING` or DDL is refused at startup.
  It returns no rows: `reread` names the page's queries run after it, in
  one transaction with it, so the reply renders what it wrote.
- **Parameters.** Beside a query's sources, a write binds the event:
  `vuka.From.arg(0)` is the event's first argument, `vuka.From.form("title")`
  a field of the submitted form. An unnamed `:name` binds the `vuka.Url`
  field of its name, as a query's. Parameters are always bound, never
  written into the SQL.
- **Ownership stays declared.** `vuka.From.visitor("user.id")` is `NULL`
  for a signed-out visitor, so `owner = :me` matches nothing: the WHERE
  clause carries the check, and the route's gate
  (`vuka.require_user`, `vuka.requires(…)`) runs before the write as
  before any event.
- **Checked at startup.** Every write is prepared when the app starts — a
  wrong table or column stops it with the database's message and the
  write's line — and in production the engine executes nothing but what
  the manifest declared.
- **For simple mutations only.** Branching, derived values, several
  statements, side effects: write an event method and use `vuka.Db` (with
  `self.reread()` for the refresh).

## Testing against the database

`vuka.testing.db_rollback()` runs a test's calls inside one transaction
that rolls back at its end. Every `vuka.Db` (and SQLAlchemy `Session`)
injected while it lasts shares one connection, each call in a savepoint —
released when the call succeeds, rolled back to when it raises. It is a
`Db` itself, for seeding rows the calls see:

<!-- docs:context
from pathlib import Path

APP = Path(".")
-->

```python
import pytest

import vuka.testing


@pytest.fixture
def app():
    with vuka.testing.start(APP) as app, vuka.testing.db_rollback() as db:
        db.execute("insert into notes (text) values (?)", ("seeded",))
        yield app
```

Its limits:

- It covers the sync `Db` and SQLAlchemy's sync `Session` (all three
  backends support savepoints). An `AsyncDb`, `AsyncSession` or Tortoise
  `Atomic` call under it fails: an async driver's connection can't join
  the transaction.
- Code that commits for itself (`db.raw.commit()`, its own
  `Database.transaction()`) bypasses it, and on MySQL a DDL statement
  commits implicitly.
- Engine-run reads see only committed rows, so they don't see rows seeded
  inside it.

For those cases, `vuka.testing.db_truncate()` empties every table (except
the migration tools' bookkeeping, Alembic's `alembic_version` and Aerich's
`aerich`) between tests: `TRUNCATE … RESTART IDENTITY
CASCADE` on PostgreSQL, `TRUNCATE` with the foreign-key checks off on
MySQL, `DELETE` plus the `AUTOINCREMENT` counters on SQLite.
`db_truncate("notes")` names the tables. More in [Testing](/guide/testing).
