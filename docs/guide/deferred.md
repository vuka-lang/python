# Deferred Loading

[[toc]]

A page shouldn't wait for its slowest part. A dashboard's recent orders
come from a busy database, its comments from another service, and the
visitor could already be reading the rest. Mark those fields **deferred**,
give each group a loader, and wrap the markup that reads them in
`<ui.Await>` or `<ui.Suspense>`. The page goes out at once with a
fallback in their place; once its live socket joins, the engine asks for
each group and patches the content in as each loader returns. A fast
group never waits for a slow one.

<!-- docs:context
import asyncio

import vuka


class Shop:
    async def recent(self, n: int) -> list:
        await asyncio.sleep(0)
        return [{"id": i, "number": f"#{1000 + i}"} for i in range(n)]


class Posts:
    def comments(self) -> list:
        return [{"id": 1, "text": "Nice"}]


@vuka.provide
def shop() -> Shop:
    return Shop()


@vuka.provide
def posts() -> Posts:
    return Posts()
-->

```vuka-html
<script lang="python">
from typing import Annotated

import vuka


@vuka.live("/")
class Dashboard(vuka.Live):
    title: str = "Orders"
    orders: vuka.Deferred[list] = []  # the group "orders"
    total: Annotated[int, vuka.defer("orders")] = 0  # loads with "orders" too
    comments: vuka.Deferred[list] = []  # the group "comments"

    @vuka.loads("orders")
    async def load_orders(self, shop: Shop):  # services injected, as in handlers
        self.orders = await shop.recent(10)
        self.total = len(self.orders)

    @vuka.loads("comments", when="visible")
    def load_comments(self, posts: Posts):
        self.comments = posts.comments()
</script>

<main>
  <h1>{title}</h1>
  <ui.Await key="orders">
    <slot:pending><p>Loading orders…</p></slot:pending>
    <slot:error let={err}><p role="alert">Orders are unavailable: {err}</p></slot:error>
    <p>{total} orders</p>
    <ul>
      for _, o := range orders {
        <li key={o.id}>{o.number}</li>
      }
    </ul>
  </ui.Await>
  <ui.Await key="comments">
    <slot:pending><p>Loading comments…</p></slot:pending>
    <ul>
      for _, c := range comments {
        <li key={c.id}>{c.text}</li>
      }
    </ul>
  </ui.Await>
</main>
```

The title renders with the page. "Loading orders…" shows until
`load_orders` returns, then the list replaces it. The comments sit far
down the page, so they load only once their fallback scrolls into view.

## Deferred fields

- **`vuka.Deferred[T]`** defers a field into a group named after the
  field: `orders` above is the group `"orders"`.
- **`Annotated[T, vuka.defer("group")]`** names the group, so several
  fields load together: `total` loads with `orders`.
- A deferred field is ordinary state. Until its group has loaded it holds
  its default, and after that it behaves like any other field — events
  and broadcasts can change it.
- A deferred field can't also be `vuka.Url`: URL fields are bound before
  the first render. Group names are identifiers.

## Loaders

`@vuka.loads("group")` marks the method that loads a group.

- **What it takes.** A loader is a `def` or an `async def` taking provided
  [services](/guide/services) and `vuka.Context` (`ctx.call == "load"`).
  It takes no arguments from the page, and it is never an event.
- **What it sees.** It runs on an instance built from the page's state,
  like an event, so it reads what `mount` set and what the URL bound.
- **What it may change.** Only the group's own fields are taken from it.
  Anything else it changes is dropped.
- **When it runs.** `when="mount"` (the default) loads the group once the
  page's live socket joins. `when="visible"` loads it only once its
  fallback scrolls near the viewport — for sections far below the fold
  that many visits never reach. The engine marks the fallback; there is
  nothing else to write.

### Loads run side by side

A page's loaders run beside each other and beside its events, not queued
behind them; the engine applies their results in order. An `async def`
loader holds no worker thread while it awaits; a slow plain `def` loader
holds one (see [How it works](/guide/how-it-works)).

### When a loader fails

A loader that raises fails its own group only. The group's
`<slot:error>` shows, with `let={err}` naming the error's message — the
exception's text in development, `internal error` otherwise. The rest of
the page goes on loading and taking events.

## Awaiting in the markup

**`<ui.Await key="group">`** shows one group:

- `<slot:pending>` while it loads;
- `<slot:error>` once its loader failed;
- the rest of its content once it loaded.

Both slots are optional.

**`<ui.Suspense>`** waits for several groups at once.
`<ui.Suspense for={orders, comments}>` names deferred fields and waits for
their groups; without `for`, it waits for the groups of the deferred
fields its content reads. Its slots are `<slot:fallback>` and
`<slot:error>`.

```vuka-html
<ui.Suspense for={orders, comments}>
  <slot:fallback><p>Loading the dashboard…</p></slot:fallback>
  <p>{total} orders</p>
</ui.Suspense>
```

### Avoiding flashes

Both take three timings, written as durations
(`wait="200ms" delay="150ms" minShow="400ms"`):

| timing | what it does |
|---|---|
| `wait` | holds the first render up to that long for the loaders, so a quick one never shows its fallback at all |
| `delay` | keeps the fallback invisible that long (default 150ms), so a fast load never flashes it; `delay="0s"` shows it at once |
| `minShow` | keeps a fallback that did show for at least that long, so it doesn't blink |

## Mistakes caught at startup

Each of these stops the app at startup, naming the class or the
template's file and line:

- a group with no loader, or a loader for a group no field defers;
- two loaders of one group;
- a deferred `vuka.Url` field;
- an `<ui.Await key>` naming no group;
- a `<ui.Suspense for>` naming a field that isn't deferred.
