# Services

[[toc]]

Pages need things that outlive a single call: a database pool, an HTTP
client for a payment provider, your own `Billing` class. vuka builds them
for you and hands them to the handlers that ask, by type. You write a
**provider** — a function whose return annotation names what it provides
— and a handler asks for it by annotating a parameter with that type.

<!-- docs:context
import vuka


class Database:
    @classmethod
    def connect(cls, url: str) -> "Database":
        return cls()

    async def close(self):
        pass


class Billing:
    def __init__(self, db: Database):
        self.db = db

    def pay(self, id: int):
        pass

    def open_invoices(self) -> list:
        return []


class FakeBilling(Billing):
    def __init__(self):
        pass
-->

```python
# services.py
import os

import vuka


@vuka.provide
def database() -> Database:
    return Database.connect(os.environ.get("DATABASE_URL", "sqlite://"))


@vuka.provide                      # providers depend on providers, by annotation
def billing(db: Database) -> Billing:
    return Billing(db)
```

```vuka-html
<!-- pages/invoices.vuka.html -->
<script lang="python">
import vuka
import services  # noqa: F401 — the providers


@vuka.live("/invoices")
class Invoices(vuka.Live):
    invoices: list = []

    def mount(self, ctx: vuka.Context, billing: Billing):
        self.invoices = billing.open_invoices()

    def pay(self, id: int, billing: Billing):   # id from the page, billing injected
        billing.pay(id)
        self.invoices = billing.open_invoices()
</script>

<ul>
  for _, i := range invoices {
    <li key={i.id}>{i.number} <button onClick={pay(i.id)}>Pay</button></li>
  }
</ul>
```

The page never constructs a `Billing` or a `Database`. The first call
that asks for a `Billing` builds the database, then the billing service
around it, and every later call gets the same ones.

## The injection rule

A parameter of `mount`, `update`, `info`, `on_change`, an event or a
deferred loader is **injected** when its annotation is a provided type or
`vuka.Context`. Every other parameter is an **argument from the page**,
filled in order from what the markup passes and converted to its
annotation. In `pay(self, id: int, billing: Billing)` above, `id` comes
from `onClick={pay(i.id)}` and `billing` from the provider.

- Injected parameters can go anywhere in the signature, keyword-only ones
  included.
- `info(self, topic, data)` keeps its two arguments; services come after.
- A dataclass is injected when a provider gives it, otherwise it is a page
  argument (a form's fields, for example).
- Every parameter of a provider is a dependency.

Crons, context processors, the user loader, deferred loaders,
[endpoints](/guide/apis#services-in-endpoints) and
[guards](/guide/users#guards) take services the same way: a parameter
whose annotation is a provided type is injected, and the rest keep their
own binding (an endpoint's from the request, a guard's from the URL).

## Scopes

A provider has a scope: how long one value lives.

| scope | one value per | may depend on | teardown (`yield` providers) |
|---|---|---|---|
| `"singleton"` (default) | process, built on first use | singletons | at shutdown, last built first |
| `"worker"` | worker thread | singletons, worker values | at shutdown, last built first |
| `"call"` | `mount` / event / `info` / `update` / endpoint / guard call | anything, `vuka.Context` | when the call ends, last built first |

```python
import vuka


@vuka.provide(scope="call")
def request_id(ctx: vuka.Context) -> str:
    return f"{ctx.session}:{ctx.call}"
```

**Building at startup.** `@vuka.provide(eager=True)` builds a singleton
when the app starts even if nothing asks for it: a pool that should fail
fast on a bad URL, a cache to warm.

**Teardown.** A provider that `yield`s its value gets a teardown: the code
after `yield` runs at the end of its scope. A call that raises throws its
exception in at the `yield`, so a session that commits on success and
rolls back on failure is a few lines:

```python
from collections.abc import Iterator

import vuka


class Session:
    def commit(self): ...
    def rollback(self): ...


@vuka.provide(scope="call")
def session() -> Iterator[Session]:
    s = Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
```

Annotate a generator provider with the value's type or `Iterator[T]`.

### Threads and singletons

Calls run on a pool of worker threads ([How it works](/guide/how-it-works)),
and **a singleton is shared by every one of them**. A singleton must be
safe to use from several threads at once: a connection pool is, a single
connection usually isn't. Give that one `scope="worker"` (one per thread)
or `scope="call"` (one per call).

Construction itself is safe: each singleton is built once. The first
caller builds it, and any other caller waits for that build; no lock is
held while your constructor runs.

With several processes ([Performance](/guide/performance#processes)),
singletons are built once *per process*.

## Async providers

A provider may be an `async def`, or an async generator — `yield` once,
annotated with the value's type or `AsyncIterator[T]` — for teardown:

```python
from collections.abc import AsyncIterator

import vuka


@vuka.provide
async def database() -> AsyncIterator[Database]:
    db = Database.connect("sqlite://")
    yield db
    await db.close()
```

It is built and torn down on the SDK's event loop, in one reverse
construction order together with the plain providers.

- An `async def` handler awaits its services.
- A plain handler may use an async singleton or `scope="worker"` value
  too: its worker waits for the loop to build it, once.
- A plain handler depending on an async `scope="call"` provider — directly
  or through other call-scoped providers — is a startup error, because its
  worker would wait on the loop on every call. Make that handler
  `async def`, or that provider a plain `def`.

## `vuka.Context`

`vuka.Context` describes the call being served. Handlers and call-scoped
providers take it like a service.

| attribute | what it is |
|---|---|
| `session` | the live page's session id |
| `url`, `params` | the page's URL and path parameters, as the engine sent them (absent ones are `None` / empty) |
| `call` | `"mount"`, `"event"`, `"info"`, `"update"`, `"load"`, `"cron"` or `"job"` |
| `event` | the event's name, on an event call |
| `dev` | whether the app runs in development |
| `visitor` | the browser the call is for and its session ([Sessions](/guide/users#sessions)) |
| `user` | the signed-in user, `None` for an anonymous visitor ([Users](/guide/users)) |
| `uploads(field)` | an upload field's finished files ([Uploads](/guide/streams#uploads)) |
| `flash(text, level)` | a message for the next page shown ([Errors](/guide/errors)) |

## Settings as services

A settings table declared with `vuka.config.section` is injected like any
service: a parameter annotated with its dataclass gets the resolved
values, as a singleton.

```python
from dataclasses import dataclass

import vuka


@dataclass
class PayConfig:
    retries: int = 3


Pay = vuka.config.section("pay", PayConfig)


@vuka.provide
def payments(pay: PayConfig) -> Billing:
    return Billing(Database.connect(f"retries={pay.retries}"))
```

See [Configuration](/guide/configuration#your-own-settings-sections).

## Startup checks

The service graph is checked when the app starts, before it serves
anything. Each problem is printed with its `file:line` and a
did-you-mean:

- a handler or provider parameter annotated with a type no provider gives
  (cited at the page's line);
- a dependency cycle, named as the chain;
- two providers of one type;
- a provider without a return annotation, or with `*args`;
- a longer-lived provider depending on a shorter-lived one;
- `vuka.Context` in a singleton or worker provider;
- a plain handler needing an async call-scoped provider.

## Replacing a service in tests

`vuka.override(Type, value_or_factory)` replaces a provided type, as a
context manager or a decorator:

<!-- docs:nobuild -->
```python
import vuka

with vuka.override(Billing, FakeBilling()):
    ...


@vuka.override(Billing, FakeBilling)          # a factory: called per resolution
def test_pay(): ...
```

An override is looked up before the container, so it wins even over a
singleton already built (which comes back when the override ends). It
reaches the worker threads, and overrides nest, the innermost winning. A
singleton built from an overridden type is built afresh per call while
the override lasts, so a fake never sticks. Overriding a type no provider
gives is an error. More in [Testing](/guide/testing).

## Services in the dev loop

Under `python app.py --dev`, providers register again as their modules
run again:

- **A page edit** keeps the services built from unchanged providers: the
  database pool survives.
- **A module edit** re-imports the project's modules, so the services
  they provide are torn down (last built first) and built afresh by the
  new code on first use.
- **A graph that doesn't check out** prints its error and the last good
  build keeps serving.

A call already running when a rebuild swaps in may still use a service
that is being torn down. That happens in development only: a production
process never swaps.
