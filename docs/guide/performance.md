# Performance

[[toc]]

A page's cost is mostly a question of how often it calls your Python. The
engine renders, diffs and patches at the same speed whoever answers its
calls; what your process adds is the calls themselves. So making an app
faster is a ladder of ways to call Python less, or to spread the calls
over more cores:

| rung | what it saves | measured |
|---|---|---|
| [Signals and bound inputs](#signals-and-bound-inputs) | the call for browser-only state and typing | no call at all |
| [The page cache](#the-page-cache) | the `mount` of pages most visitors see alike | 45,815 req/s, 86% of the same page in Go |
| [The shared cache](#the-shared-cache) | recomputing a costly value in every thread and process | one computation for every process |
| [Engine-run reads](#engine-run-reads) | the `mount` of pages that only show query results | 1,248 → 6,404 req/s |
| [Processes](#processes) | the one-core limit on handlers that compute | 360 → 1,399 req/s on 4 processes |

Climb only as far as you need: each rung is a line or two of code, but
each also has rules about what it may keep. The numbers on this page come
from [bench/BENCH.md](https://github.com/vuka-lang/python/blob/main/bench/BENCH.md)
and the pull requests that added each feature; how they were measured is
[below](#how-these-numbers-were-measured).

## The baseline: what a call costs

Without any of the rungs, every page load mounts the page in your process
and every click is an event call. Those calls are fast:

- **Events.** At 500, 2,000 and 10,000 clicks a second, the time from a
  click to its patch had a median of 0.16 to 0.37 ms on the Python target,
  every 99th percentile in single-digit milliseconds and every click
  answered. The Go page measured 0.08 to 0.23 ms on the same rows.
- **Handler time.** Inside your process, building the instance, running
  the handler and returning the state took 4.4 µs per `mount` and 8.9 µs
  per event on the counter page.
- **Page loads.** An uncached load of the counter page, which mounts it,
  served 19,958 requests a second, against 50,505 for the same page in
  Go. That gap is the call per request, which is what the next rungs
  remove.

## Signals and bound inputs

The cheapest call is the one the browser never makes. Three kinds of page
behaviour never reach your process:

- **Signals** (`vuka.State[T]`) are state the browser keeps: a menu's
  open flag, a selected tab. The markup reads and writes them, and they
  change with no round trip at all.
- **Bound inputs** (`vuka.Bind[T]`, `bind:value={q}`) write the typed
  value into the page's state in the engine, which re-renders, with no
  Python call, unless the page defines `on_change` to react.
- **JS command chains** (`ui.JS.Show(…)`, `ToggleClass`, `Focus`, …) run
  in the browser.

<!-- docs:context
from dataclasses import dataclass


@dataclass
class Product:
    id: int
    name: str


CATALOG = {"all": [Product(1, "Lamp"), Product(2, "Chair")], "books": [Product(3, "Atlas")]}


class Catalog:
    def list(self, category: str) -> list[dict]:
        return [{"id": p.id, "name": p.name} for p in CATALOG.get(category, [])]

    def save(self, product: dict) -> None:
        pass


@vuka.provide
def catalog() -> Catalog:
    return Catalog()
-->

```vuka-html
<script lang="python">
import vuka


@vuka.live("/help")
class Help(vuka.Live):
    open: vuka.State[bool] = False
    q: vuka.Bind[str] = vuka.Bind(debounce=300)
</script>

<main>
  <button aria-expanded={open} onClick={open = !open}>Show help</button>
  <section hidden={!open}>
    <input bind:value={q} placeholder="Search the help"/>
    <p>Searching for: {q}</p>
  </section>
</main>
```

Opening the section and typing into the box cost this page no Python. Use
them for anything the server doesn't need to decide.
[Pages and Live State](/guide/pages#browser-state-signals) covers what a
signal can and can't do.

## The page cache

A page most visitors see the same way (a catalogue, an article, a
landing page) doesn't need your process for every load. Give it a cache:
the engine keeps its mount and answers later loads from it.

```vuka-html
<script lang="python">
import vuka


@vuka.live("/products", cache=vuka.Cache(ttl="60s", tags=["products"]))
class Products(vuka.Live):
    category: vuka.Url[str] = "all"
    items: list = []

    def mount(self, catalog: Catalog):
        self.items = catalog.list(self.category)

    def save(self, product: dict, catalog: Catalog):
        catalog.save(product)
        vuka.cache.purge("products")
</script>

<main>
  <ul>
    for _, p := range items {
      <li key={p.id}>{p.name}</li>
    }
  </ul>
</main>
```

**The numbers.** The benchmark's counter page, declared with
`cache=vuka.Cache(ttl="60s")`, served **45,815 requests a second**:
2.3 times its uncached rate and 86% of the same page written in Go, which
served 53,342 on that row. Its ~250,000 cached loads added exactly one
mount call to the Python process. What remains per request is the
engine's own render, which a cached load still does because each visitor
gets their own CSRF token, live token and flash messages.

**How long an entry lives.** For its `ttl` (seconds, or `"500ms"`,
`"60s"`, `"5m"`, `"1h"`, up to a day), or until something drops it:

- `vuka.cache.purge("products")` drops every entry tagged `products`;
  `vuka.cache.purge()` drops them all. It returns how many entries it
  dropped, or, called from a handler, is sent without waiting and returns
  `None`.
- `vuka.publish("products", …)` drops them too: a tag that is also a
  broadcast topic stays fresh with no purge of its own.

**What makes two loads one entry.** A page is kept per route and per the
values its URL binds: `/products?category=books` and
`/products?category=toys` are two entries, while a query parameter the
page binds no field from (`?utm_source=…`) is the same entry.

**Personal pages.** A page whose content depends on who is looking is
kept per visitor. The engine works this out: a `mount` reading
`ctx.visitor` or `ctx.user`, or taking a `vuka.Visitor`, a page reading a
personal [template variable](/guide/layouts#personal-variables), or
markup reading `ctx` makes the page personal. A mount that reaches the
visitor some other way (through a provider) needs `personal=True`.

**What is never kept.** One visitor's moment: a mount that flashes a
message or writes the session is not cached. Guards still run on every
load. The cached mount also serves the page's live socket, so your
process first hears of the page at its first event, with the state the
engine holds.

**Cached endpoints.** A GET endpoint takes the same `cache=`. Its
response is kept, answered with an `ETag` and `Cache-Control: no-cache`,
and a request whose copy is current gets a 304. Only a plain 200 is kept:
another status, a `Vary` header, or `Cache-Control: no-store` or
`private` is not. An endpoint taking a `vuka.Visitor`, or reading
`req.visitor`, is kept per visitor.

```python
import vuka

PRODUCTS = [{"id": 1, "name": "Lamp"}, {"id": 2, "name": "Chair"}]


@vuka.get("/api/products", cache=vuka.Cache(ttl="5m", tags=["products"]))
def products():
    return PRODUCTS
```

The entries are in the engine's memory: restarting it drops them, and
development (`--dev`) keeps none, so you always see your latest code.

## The shared cache

A module-level dict is one process's: with several
[processes](#processes) each computes its own copy, and a restart loses
it. `vuka.cache` keeps your own values in the engine's memory instead, one
cache shared by every thread and process of the app, readable from pages,
events, endpoints, crons and your own threads.

```python
import vuka


def fetch_rates() -> dict:
    return {"EUR": 0.92, "GBP": 0.79}


vuka.cache.set("fx:rates", fetch_rates(), ttl="5m", tags=["rates"])
rates = vuka.cache.get("fx:rates", default={})
vuka.cache.delete("fx:rates")

rates = vuka.cache.remember("fx:rates", fetch_rates, ttl="5m")


@vuka.cache.memo(ttl="10m", tags=["rates"])
def exchange_rate(base: str, quote: str) -> float:
    return fetch_rates().get(quote, 1.0)
```

- **`remember(key, fn)`** runs `fn` only when the key is missing, and
  only once: of all the callers missing it at the same moment, in any
  thread of any process, one runs it and the others wait for its value.
  If it raises, nothing is kept.
- **`@vuka.cache.memo`** keys a function's result on its arguments, which
  must be JSON; `f(1)` and `f(x=1)` are one call. An `async def` is
  memoized as one.
- **Values are JSON**, and every read is a copy: a tuple comes back as a
  list, and no two callers share an object.
- **Expiry.** `ttl` is seconds or a duration. Without one a value lives
  until it is deleted or purged, or until the engine evicts it: the cache
  is bounded and drops the least recently used values past its size.
  Tags work as the page cache's do: `vuka.cache.purge("rates")` and
  `vuka.publish("rates", …)` drop the values tagged `rates`.
- **In `async def` code** use `aget`, `aset`, `adelete` and `aremember`;
  the plain calls would block the event loop, and refuse to.

The shared cache pays when a value is costly to compute and the app runs
more than one process. In a single process a dict is faster. The cache
lives in the engine's memory: an engine restart empties it, and
[replicas](/guide/configuration#replicas) each have their own.

## Engine-run reads

A list or detail page whose state is just the rows of a query can leave
the query to the engine. It runs the query on its own connection pool
against the same database, before the page renders, and a page with
queries and no `mount` costs your process no call to load, join or patch.

<!-- docs:nobuild -->
```python
@vuka.live("/orders", subscribe="orders")
class Orders(vuka.Live):
    status: vuka.Url[str] = "open"
    orders: list[dict] = vuka.query("select id, total from orders where status = :status order by id limit 50")
```

**The numbers.** The benchmark served one 50-row list page from a
1,000-row SQLite file both ways. With the query in the page's `mount`:
1,248 requests a second, p50 20.2 ms. With `vuka.query` and no `mount`:
**6,404 requests a second, p50 4.06 ms**, and zero calls to the Python
process. That is 5.1 times the requests at a fifth of the latency.

Writes stay yours, through `vuka.Db`; after one, `self.reread()` has the
engine run the page's queries again before the reply.
[Databases](/guide/databases#engine-run-reads) covers parameters, detail
pages and the rules.

## Processes

Threads let handlers overlap while they wait, but Python computation on
a standard build runs on one core at a time. For handlers that compute
(rendering a large table, crunching numbers), serve the app from several
processes:

```python
import vuka

vuka.run(processes=4)       # or "auto": one per core
```

or `VUKA_PROCESSES=4`, or `processes = 4` under `[server]` in
`vuka.toml`. The process you started forks the others right after the
app has loaded, and the engine schedules every call across all of them:
one queue, the least busy process takes the next call, and a page's calls
still run one at a time in order, whichever process runs each. A page's
state lives in the engine, so any process can answer any page, and your
code doesn't change.

**The numbers.** A page whose `mount` does about 2 ms of Python
arithmetic served 360 requests a second from one process and **1,399 from
four**, 3.9 times as many, with the median latency falling from 80.7 to
20.7 ms. The uncached counter page went from 11.0k to 22.1k requests a
second on the same machine.

::: warning Everything module-level is per process
Each process has its own copy of what your modules hold: a dict used as a
cache is N caches, a counter is N counters. Singleton services are built
once per process, so a database pool becomes N pools; size the
database's connection limit for that. Threads started at import run in
the first process only; scheduled work belongs in a [cron](/guide/crons).
What the engine holds is shared: pages' state, sessions, both caches and
broadcasts.
:::

A worker process that dies is replaced at once; the calls it was running
fail as a raising handler's would, with the pages' state intact.
`--dev`, `vuka.testing` and Windows run as one process.
[Building and Deploying](/guide/deploying#several-processes) covers
running processes in production.

## Broadcasts at scale

A publish costs one `info` call per subscribed page, so its cost grows
with the number of open pages. In the benchmark, one publish reached the
last of 10 subscribed pages in 1.62 ms (median) and the last of 100 in
6.56 ms; the engine merged back-to-back broadcasts so each page received
about 6 frames for 530 publishes. To keep large fan-outs cheap:

- subscribe only the pages that need the message: a page without
  `info` ignores broadcasts;
- give pages that render a broadcast identically the same `key`, so they
  share one render;
- keep `info` light: it runs once per page per publish.

## How these numbers were measured

The benchmark serves one fixture (a counter page and a feed page) three
ways: as a Go page, from the engine with a stand-in host that does no
work, and from Python. One driver speaks to each as a browser's runtime
does. Each target ran 5 times, interleaved, and the tables report the
median. The machine was an Apple M1 Pro shared with other work (load
average 9 to 20 during the runs), the engine and driver limited to 4
cores, all on loopback.

Read the numbers as the benchmark itself asks: compare columns within a
row, treat differences under about 20% as noise, and expect absolute
numbers to differ on your hardware. The page-load and event rows were
measured with the first version of the Python worker, a single thread;
the process numbers come from the pull request that added processes,
measured on the same machine. The full method, raw results and the
commands to run it yourself are in
[bench/BENCH.md](https://github.com/vuka-lang/python/blob/main/bench/BENCH.md).
