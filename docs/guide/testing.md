# Testing

[[toc]]

`vuka.testing` tests your pages against the real engine. It loads the app
exactly as `vuka.run()` does — the same compile step, the same binaries —
serves it on a free local port for the length of a test, and gives you a
client that renders pages over HTTP, joins their live sockets, clicks,
submits forms and waits for broadcasts. The page's Python runs in the
test's own process, so your fakes and fixtures are what the handlers see.

## Setting up

```console
$ pip install 'vuka[testing]'   # websockets, for joining live pages
```

Take a page to test:

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live()
class Counter(vuka.Live):
    count: int = 0
    step: vuka.Url[int] = 5

    def add(self, n: int):
        self.count += n

    def reset(self):
        self.count = 0
</script>

<main class="counter">
  <p class="count">{count}</p>
  <button class="one" onClick={add(1)}>+1</button>
  <button class="step" onClick={add(step)}>+{step}</button>
  <button class="reset" onClick={reset}>reset</button>
</main>
```

```vuka-html
<!-- pages/feed.vuka.html -->
<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class Post:
    text: str


@vuka.live(key="", subscribe="feed")
class Feed(vuka.Live):
    items: list = []
    posted: int = 0

    def post(self, form: Post):
        self.posted += 1
        vuka.publish("feed", {"id": self.posted, "text": form.text})

    def info(self, topic, data):
        self.items = [data] + self.items[:19]
</script>

<section class="feed">
  <form onSubmit={post}>
    <input name="text"/>
    <button>post</button>
  </form>
  <ul>
    for _, it := range items {
      <li key={it.id}>{it.text}</li>
    }
  </ul>
</section>
```

And its tests:

```python
# tests/test_pages.py
from pathlib import Path

import pytest

import vuka.testing

APP = Path(__file__).resolve().parent.parent   # the folder holding pages/

pytestmark = vuka.testing.requires_engine     # skip when the binaries aren't installed


@pytest.fixture(scope="module")
def app():
    with vuka.testing.start(APP) as a:
        yield a


def test_first_render(app):
    page = app.get("/?step=7")
    assert page.status == 200
    assert page.find("p.count").text == "0"
    assert page.find("button.step").text == "+7"


def test_click(app):
    live = app.join("/")
    live.click("add", 1)                       # waits for the reply; its patch is applied
    assert live.find("p.count").text == "1"
    with pytest.raises(vuka.testing.EventError, match="isn't a int"):
        live.click("add", "many")


def test_feed(app):
    a, b = app.join("/feed"), app.join("/feed")
    a.submit({"text": "hello"})                # the page's one form with a submit handler
    b.expect("hello")                          # a broadcast's patch: wait for it
    app.publish("feed", {"id": 100, "text": "from the test"})
    b.expect("from the test")
```

Each test reads like what a visitor does: `app.get` is a first page load,
`app.join` opens the page as a browser does, `click` and `submit` send
events and wait for the engine's reply, and `expect` waits for a patch
that arrives on its own — a broadcast.

## Starting the app

`vuka.testing.start(app=".", *, name=None, dev=False, env=None)` returns a
started `TestApp`. `app` is the app's folder (the one holding `pages/`)
or the pages folder itself. A startup problem — a page that doesn't
compile, an event with no method — raises `vuka.VukaError` with its
`file:line`, as `vuka.run()` prints it. `dev=True` starts the engine in
development; `env` adds variables to the engine's environment.

Use it as a context manager, or call `close()`: the live pages close and
the engine is stopped. Each `TestApp` has its own engine and port, so
several can run side by side — but startup compiles every page, so keep
one per test module (a module-scoped fixture, as above) unless a test
needs a fresh one.

| `TestApp` | |
|---|---|
| `get(path, *, headers=None)` | the HTTP render: a `Page` with `status`, `headers` and `html`; any status returns |
| `join(path)` | a `LivePage`: the page rendered and its live socket joined |
| `publish(topic, data)` | a broadcast, as `vuka.publish`; returns once the engine took it |
| `run_cron(name)` | the cron run now, as the engine's scheduler runs it at a tick; returns when the run is done, raises `vuka.testing.CronError` if it raised |
| `as_user(user_id)` | signs the test's client in as that user (your `@vuka.users` loader loads it); returns the app, so `app.as_user("7").get("/account")` reads |
| `sign_out()` | signs the client out: its session ends and a new one begins |
| `cookies` | the client's cookies; `app.cookies.clear()` makes it a new visitor |
| `url(path)`, `base` | the app's address |

The client keeps cookies as a browser does, so a test's `get` and `join`
are one visitor with one session. See [Users](/guide/users) for the
loader `as_user` relies on.

## Driving a live page

| `LivePage` | |
|---|---|
| `click(handler, *args)` | a click on an element bound to `handler(args…)`; waits for the reply |
| `submit(fields, handler=None)` | a form submit (`{"name": value}` or a list of values); without `handler`, the page's one form with a submit binding |
| `event(handler, *args, event="click", form=None)` | any event; `handler` is the method's name, or a whole `"c1:add"` target |
| `patch(url)` | another URL of the page's route, the page kept (its `update` runs) |
| `upload(field, data, *, name=None, content_type=…)` | a file sent to an upload field as a browser sends it; `data` is bytes or a path; returns the engine's answer, `{"status": 200, "ref", "name", "size"}` or `{"status": 413, "error": "max"}` |
| `expect(text, timeout=5)`, `expect_not(text, …)` | wait until `text` is (or isn't) in the page, as patches arrive |
| `html`, `messages`, `instance` | the page's current HTML, every message the engine sent, its live instance id |

An event method returns once the reply has arrived and its patch has been
applied, so the next line sees the new page. A broadcast reaches a page
whenever the engine sends it, so wait for it with `expect`.

**Event errors.** An event whose reply carries an error — the handler
raised, an argument didn't convert, no such handler — raises
`vuka.testing.EventError` (an `AssertionError`) with the text the page
got, and the page keeps its state. A raising handler's error is its
exception's type and text, as in development.

## Reading the HTML

`Page` and `LivePage` read their HTML with a few small helpers rather
than a full DOM:

- `find(selector)` and `find_all(selector)` take a tag, `#id`, `.class`,
  `[attr]`, `[attr=value]`, compounds such as `button.step`, and
  descendants such as `main p.count`. They return `Element`s with `tag`,
  `attrs`, `attr(name)`, `classes`, `html`, `inner_html` and `text`.
- `page.text` is the page's text, tags dropped and whitespace collapsed.
- `"hello" in page` looks in both the markup and the text.

## Your fakes are the handlers' fakes

The harness supervises the engine binary as `vuka.run()` does, and answers
the engine's calls on a worker thread of the test's own process. The test
and the handlers therefore share modules: a stub a test puts into a
module, or a counter a handler increments, is visible to both sides.
`vuka.publish` called from a handler or a thread reaches the most recently
started test app.

To replace a service the handlers are injected with, use
`vuka.override(Type, value_or_factory)` as a context manager or decorator
— see [Services](/guide/services). The fake reaches the worker threads,
wins over a singleton already built, and covers every injection point:
page handlers, [endpoints](/guide/apis#services-in-endpoints) and
[guards](/guide/users#guards) included.

<!-- docs:context
from dataclasses import dataclass

import vuka


class Billing:
    def charge(self, amount: int) -> None: ...


class FakeBilling(Billing):
    def __init__(self) -> None:
        self.charged: list[int] = []

    def charge(self, amount: int) -> None:
        self.charged.append(amount)


@vuka.provide
def billing() -> Billing:
    return Billing()
-->

```python
import vuka


def test_pay(app):
    fake = FakeBilling()
    with vuka.override(Billing, fake):
        app.join("/checkout").click("pay", 30)
    assert fake.charged == [30]
```

## Skipping without the binaries

`vuka.testing.requires_engine` is a pytest mark that skips a test — or,
as `pytestmark`, a whole module — when the engine or the compiler isn't
installed. `vuka.testing.available()` is the same check as a bool.
Without the mark, `start` raises `vuka.VukaError` saying what's missing.
A platform wheel bundles both binaries, so with `pip install vuka` on a
supported platform the tests run.

## Tests against the database

`vuka.testing.db_rollback()` runs a test's calls inside one transaction
that rolls back when the test ends, so each test starts from the same
rows. Every `vuka.Db` (and SQLAlchemy `Session`) injected while it lasts
shares one connection, each call in a savepoint: released when the call
succeeds, rolled back to when it raises — as the call's own transaction
would be. It is a `Db` itself, for seeding rows the calls will see:

```python
import pytest

import vuka.testing


@pytest.fixture
def app():
    with vuka.testing.start(".") as app, vuka.testing.db_rollback() as db:
        db.execute("insert into notes (text) values (?)", ("seeded",))
        yield app
```

It covers the sync `Db` and SQLAlchemy's sync `Session` on SQLite,
PostgreSQL and MySQL. It can't cover:

- an `AsyncDb`, `AsyncSession` or Tortoise `Atomic` call, whose connection
  can't join the transaction (the call fails) — an async ORM's models in
  general;
- code that commits for itself (`db.raw.commit()`, its own
  `Database.transaction()`), or a DDL statement on MySQL, which commits
  implicitly;
- the engine's own reads (`vuka.query` fields), which see only committed
  rows.

For those, `vuka.testing.db_truncate()` empties every table between tests
(except the migration tools' bookkeeping, Alembic's `alembic_version` and
Aerich's `aerich`): `TRUNCATE … RESTART IDENTITY CASCADE`
on PostgreSQL, `TRUNCATE` with foreign-key checks off on MySQL, `DELETE`
and the `AUTOINCREMENT` counters reset on SQLite. `db_truncate("notes")`
names the tables. See [Databases](/guide/databases) for the connection
types.

## Crons and sign-in in tests

<!-- docs:nobuild -->
```python
def test_sweep(app):
    app.run_cron("sweep")                       # runs now; raises CronError if it raised


def test_who(app):
    assert app.as_user("7").get("/").find("p.who").text == "Ann"   # signed in as user 7
    app.sign_out()
    assert app.get("/").find("p.who").text == "anonymous"
```

`run_cron` runs the cron by name through the engine, with the services it
is injected with — see [Crons](/guide/crons).

## The conformance suite

Every host SDK of the vuka engine is checked against one shared corpus of
cases: the host conformance suite, from the engine's repository
(`cmd/vuka-conformance` in vuka-lang/web). Each case is a small app plus
the requests to make and the HTML and messages to expect. The Python SDK
runs it in `tests/test_conformance.py`:

- `tests/conformance/generate.py` writes each corpus app as a Python app —
  pages with generated `<script lang="python">` headers over the corpus's
  unchanged markup, its layouts, components, error pages, and an
  `conf_app.py` with the guards, endpoints, context processors, crons,
  config sections and user loader. Each operation of the corpus is one
  statement of the SDK's API.
- `tests/conformance/host.py` generates the app and runs it with
  `python app.py`.
- `tests/test_conformance.py` runs the corpus through
  `vuka-conformance`, one failure per failing case with the runner's diff.

The SDK passes all 86 cases: pages 6, protocol 3, broadcasts 3, endpoints
5, layouts 2, guards 2, components 2, kit 1, signals 2, bind 2,
form_errors 1, deferred 2, streams 1, presence 1, uploads 2, flash 4,
error_pages 2, sessions 3, context 3, config 1, titles 2, push 4, crons
1, identity 7, cache 3, api 4, routes 2, streamed 4, raw 6, jobs 5.

It runs when `VUKA_CONFORMANCE_BIN` points at the runner and the engine
and compiler are found; otherwise it is skipped. `VUKA_CONFORMANCE_RUN`
narrows it to one capability:

```console
$ VUKA_CONFORMANCE_BIN=…/vuka-conformance VUKA_ENGINE_BIN=… VUKA_BIN=… pytest tests/test_conformance.py
$ VUKA_CONFORMANCE_RUN=identity pytest tests/test_conformance.py
```

## The SDK's own tests

For contributors to the SDK:

```console
$ pip install -e '.[test]'
$ pytest
```

The unit tests need no Go binaries: they compile against checked-in IR
(`tests/fixtures/ir`) and talk to a Python stand-in for the engine. The
end-to-end tests (`tests/test_e2e*.py`, `tests/test_*_e2e.py`) start real
apps with `python app.py` — over HTTP and the live socket, under `--dev`,
from a build artifact — and run when `VUKA_ENGINE_BIN` and `VUKA_BIN` are
set or the installed package is a platform wheel; they are skipped
otherwise. PostgreSQL and MySQL tests run against `VUKA_TEST_POSTGRES_URL`
and `VUKA_TEST_MYSQL_URL` and are skipped when no server answers.
`tests/test_docs.py` checks every code sample of this site.
