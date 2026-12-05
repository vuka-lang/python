# Rate Limits

A busy or hostile client can send more requests than your app should
serve. A **rate limit** caps how many requests one client may make in a
window; the engine refuses the rest with **429 Too Many Requests** and a
**Retry-After** header, before your code runs. Nothing to wire — you
declare the limit, the engine enforces it.

```python
import vuka


@vuka.live("/reports", limit=vuka.Limit(10, per="1m"))
class Reports(vuka.Live):
    ...
```

Ten page loads a minute per client; the eleventh gets a 429.

## `vuka.Limit`

```python
vuka.Limit(rate, per=None, burst=0, key="user", events=False)
```

- **`rate`** — how many requests a window admits (at least 1).
- **`per`** — the window: a number of seconds or a `datetime.timedelta`,
  from one second to one hour. One minute when omitted.
- **`burst`** — extra requests a single window tolerates above `rate`
  (default 0). A client pacing at `rate` per `per` is never refused;
  `burst` is slack for a short spike.
- **`key`** — who a counter counts: `"user"` (the default) the signed-in
  user, falling back to the client address when nobody is signed in;
  `"ip"` the client address always.
- **`events`** — on a page only: also count the page's live events
  against the same budget as its renders (see below).

A window admits `rate + burst` requests and refuses the rest until it
turns over.

## Where a limit goes

A limit can sit on a page, an endpoint, an API prefix, a raw prefix, or
the whole app. The most specific one wins.

```python
# a page: its renders
@vuka.live("/reports", limit=vuka.Limit(10, per="1m"))
class Reports(vuka.Live): ...

# an endpoint
@vuka.get("/export.csv", limit=vuka.Limit(5, per="1m", burst=2))
def export(): ...

# an API prefix: one budget shared by every endpoint and raw request under it
vuka.api("/api/", limit=vuka.Limit(600, per="1m"))

# a raw prefix
@vuka.raw("/hooks/", limit=vuka.Limit(60, per="1m", key="ip"))
def hooks(req: vuka.RawRequest): ...
```

An endpoint or raw prefix without a `limit=` of its own answers to a
covering API prefix's limit, and failing that to the app-wide default. A
page without one answers to the app-wide default.

The **app-wide default** lives in `vuka.toml` (see
[Configuration](/guide/configuration#an-app-wide-rate-limit-server-ratelimit)):

```toml
[server.ratelimit]
rate  = 600
burst = 50
per   = "1m"
```

## Who a client is

By default a counter counts the **signed-in user** — so each user has
their own budget — and falls back to the **client address** for anonymous
visitors. With `key="ip"` it always counts the address, which is what you
want for a sign-in or sign-up endpoint that an anonymous client hits.

The client address is read as [sign-in throttling](/guide/users) reads
it: behind a load balancer, set `trusted_proxies` in `[server]` so the
engine trusts `X-Forwarded-For`, or every visitor shares the balancer's
address and one client's traffic refuses everyone.

## Live events

A live page's limit normally counts its renders — each HTTP page load. To
also limit a page's **live events** (clicks, form changes, anything the
browser sends over the socket), pass `events=True`:

```python
@vuka.live("/compose", limit=vuka.Limit(30, per="1m", events=True))
class Compose(vuka.Live):
    draft: str = ""

    def save(self):
        ...   # each save counts against the 30/min budget
```

A refused event doesn't fail the page — the browser gets an error for
that one event and the page keeps its state, just as a refused request
gets a 429.

## Across replicas

The counters live on the engine's [store](/guide/configuration#sign-ins-that-survive-a-restart).
With `store = "redis"` or `store = "db"`, every engine serving the app
counts against **one** budget, so a limit of 600/min is 600/min no matter
how many engines are behind the load balancer. With the default
`store = "memory"`, each engine counts on its own, so the effective limit
is multiplied by the number of engines — fine for one process, worth a
shared store when you run several.

If the store can't be reached, the engine lets the request through rather
than refuse everyone — availability over strict enforcement, the same
choice sign-in throttling makes.
