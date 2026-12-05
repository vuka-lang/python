# Configuration

[[toc]]

An app's settings — where it listens, how many workers it runs, its
database, its own values such as a payment provider's retries — live in
`vuka.toml` beside `app.py`, and every one of them can be overridden by an
environment variable. The app declares the tables it reads as dataclasses;
the engine resolves the values when the app starts and stops it with the
file and line of any key it doesn't recognise.

## vuka.toml

```toml
#:schema https://vuka-lang.github.io/vuka.toml.schema.json

[server]
addr = "127.0.0.1:8000"

[pay]
retries = 5
timeout = "1m"
```

The first line points editors at the schema, so the file's keys complete
and wrong ones are underlined. `[server]` and `[db]` are the SDK's own
tables; `[pay]` is the app's, declared in Python.

## Your own settings: sections

A table of the app's own is a dataclass, declared once at module level
with `vuka.config.section(name, Type)`. Each field is a key of the table,
and the field's default is the value when no layer sets it.

```vuka-html
<!-- pages/checkout.vuka.html -->
<script lang="python">
from dataclasses import dataclass
from datetime import timedelta

import vuka


@dataclass
class PayConfig:
    retries: int = 3
    timeout: timedelta = timedelta(seconds=30)
    currency: str = "USD"


Pay = vuka.config.section("pay", PayConfig)


@vuka.live("/checkout")
class Checkout(vuka.Live):
    attempts: int = 0

    def pay(self, pay: PayConfig):          # injected, as any service
        for _ in range(pay.retries):
            self.attempts += 1
</script>

<main>
  <p>{attempts} attempts</p>
  <button onClick={pay}>Pay</button>
</main>
```

There are three ways to read it:

- **Injected.** A handler or provider parameter annotated with the
  section's type (`pay: PayConfig`) receives the resolved table. It is a
  singleton, so a provider that builds a client from it builds the client
  once.
- **By its handle.** `Pay.get()` returns the table anywhere a handler,
  provider, endpoint or guard runs.
- **One key.** `vuka.config.get("pay.retries", 3)` reads a single key,
  converted to the default's type (or to `type=`).

Values exist once `vuka.run()` has started the engine, not at import time:
read them inside handlers and providers, not at module level.

**Field types** are `str`, `int`, `float`, `bool`, `timedelta` (written
`"30s"` or `"1h30m"` in the file), `Any`, and `list` or `dict[str, …]` of
those. A field whose type is itself a dataclass is a sub-table
(`[pay.smtp]`), and `field(metadata={"toml": "key"})` gives a field a
different key name in the file.

## Where a value comes from

Each key resolves on its own: the first layer that sets it wins.

| layer | where |
|---|---|
| environment | the key's variable: `pay.retries` is `PAY_RETRIES`, `server.addr` is `SERVER_ADDR` |
| env files | the files a top-level `dotenv = [".env", "!secrets.env"]` names (`!`: the file must exist); never over the real environment |
| `--config` | the file `python app.py --config ops.toml` (or `VUKA_CONFIG`) names |
| project | `vuka.toml` beside the script |
| default | the dataclass's default (or `get`'s argument) |

`${VAR}` and `${VAR:-default}` inside a file's strings are expanded at
startup, so a file can name a secret without holding it:

```toml
[pay]
timeout = "${PAY_TIMEOUT:-30s}"
```

### Mistakes stop the app

The engine resolves the layers — the SDK declares the tables in its
manifest and takes the values back — so a key no field takes, or a value
that doesn't convert, stops the app at startup. The message names the file
and line (or the variable) and suggests the nearest key; it never prints
the value:

```text
vuka: the engine refused the app (ready_failed): /srv/shop/vuka.toml:7: unknown key retrys in [pay]: did you mean retries? its keys are currency, retries, timeout (declared by Section at pages/checkout.vuka.html:12)
```

### Seeing what resolved: `--config-dump`

`python app.py --config-dump` prints every key, its value (secrets
masked), the layer that set it and where, then exits:

```text
# embedded: /srv/shop/vuka.toml
KEY             VALUE   LAYER     FROM
pay.currency    "TZS"   env       PAY_CURRENCY
pay.retries     5       embedded  /srv/shop/vuka.toml:6
pay.timeout     "30s"   default   [pay] at pages/checkout.vuka.html:12
```

The project's `vuka.toml` is the layer the dump calls `embedded`.
`--config`, `--config=file` and `--config-dump` are removed from
`sys.argv` when `vuka` is imported, so the script's own argument parser
never sees them.

## Running: `vuka.run()`

The signature is `vuka.run(pages="pages", *, addr=None, dev=None,
name=None, workers=None, processes=None)`. Each argument has an environment variable and, for the server's
settings, a key of `[server]`. An argument wins over the variable, the
variable over the file.

| setting | environment | default |
|---|---|---|
| where the engine listens | `VUKA_ADDR`, else `[server] addr` (`SERVER_ADDR`) | `:$PORT`, else `:8080` |
| development (the dev loop, errors in responses, verbose engine logs) | `--dev` or `VUKA_DEV=1` | off |
| the app's name (the default page title) | | the script's folder name |
| worker threads running calls ([Workers](/guide/how-it-works#worker-threads)) | `VUKA_WORKERS`, else `[server] workers` (`SERVER_WORKERS`) | `min(8, os.cpu_count())` |
| processes serving the app ([Processes](/guide/deploying#several-processes)); `"auto"` is one per core | `VUKA_PROCESSES`, else `[server] processes` (`SERVER_PROCESSES`) | `1` |
| the engine binary | `VUKA_ENGINE_BIN` | the wheel's, else `PATH`, else `$GOBIN` / `$GOPATH/bin` / `~/go/bin` |
| the compiler binary | `VUKA_BIN` | the wheel's, else `PATH`, else the Go bin dirs |
| the build artifact ([Deploying](/guide/deploying#the-artifact-and-vuka-build)) | `VUKA_BUILD` | `auto` |

A platform's `$PORT` wins over a file's `addr`, but not over
`SERVER_ADDR`. Development is a switch of the real environment only
(`--dev`, `VUKA_DEV`), never a file's: a `vuka.toml` deployed with the app
can't turn development on.

## Production settings in `[server]`

Behind a load balancer the engine needs to know which proxies to trust,
how much to compress and how large a body to accept. These settings live
in `[server]` too. Unset, each has the default shown:

```toml
[server]
trusted_proxies = ["10.0.0.0/8"]  # SERVER_TRUSTED_PROXIES="10.0.0.0/8,10.1.2.3"; default none
compression     = 5               # 1 (fastest) to 11 (smallest), or "off"; SERVER_COMPRESSION; default 5
max_body        = 67108864        # bytes, negative for no limit; SERVER_MAX_BODY; default 32 MiB
call_timeout    = "60s"           # how long one handler call may run, "0s" for no limit; SERVER_CALL_TIMEOUT

[server.headers]                  # SERVER_HEADERS_CSP, SERVER_HEADERS_HSTS, …
enabled              = true       # false: none of the security headers (a proxy sets them)
content_type_options = "nosniff"
referrer_policy      = "strict-origin-when-cross-origin"
frame_options        = "DENY"     # or "SAMEORIGIN"; "-" leaves a header out
csp                  = "frame-ancestors 'none'"
hsts                 = "8760h"    # sent on HTTPS requests; negative leaves it out
hsts_subdomains      = false
```

- **`trusted_proxies`** names the proxies in front of the app, as CIDRs
  or addresses. Only requests from them have their `X-Forwarded-For` read
  for the visitor's address and their `X-Forwarded-Proto` read for HTTPS
  (which `hsts` needs). This matters for sign-in: the login throttle
  ([Users](/guide/users)) counts failures per address, and behind a load
  balancer without this setting every visitor has the balancer's address,
  so one visitor's failures lock everyone out. Without it,
  `X-Forwarded-For` is ignored, so a client can't choose its own address.
- **`compression`** covers pages and endpoints; set `"off"` when a proxy
  compresses.
- **`max_body`** answers a longer request body — a form, a page's push, an
  endpoint's body — with 413 before any handler runs. Endpoint bodies are
  also capped at 1 MiB whatever `max_body` allows, and upload fields keep
  their own `max_size`: `max_body` doesn't cut a file an upload field
  takes.
- **`call_timeout`** bounds every call into the app's code — a page's
  mount, an event, an endpoint, a cron tick — at 60 seconds unless set
  (`"0s"` for none; jobs keep their own per-job `timeout`). A call past it
  fails with an error naming the handler (an endpoint answers 504; an
  event is an error reply, the page keeping its state), and a process
  that then answers nothing at all is replaced like a crashed one
  ([Limits](/reference/limits#processes-and-async)). Work that
  legitimately runs longer belongs in a background job.
- **`[server.headers]`** sets the security headers every response carries.

A value the engine can't serve — an entry of `trusted_proxies` that is
neither a CIDR nor an address, a `compression` outside 1–11, a `max_body`
of 0, a `frame_options` other than `DENY`/`SAMEORIGIN`, `enabled = false`
beside another header key — stops the app at startup, naming the key and
where it was set:

```text
vuka: the engine refused the app (ready_failed): server.compression (SERVER_COMPRESSION): a level from 1 (fastest) to 11 (smallest), or "off" for no compression
```

Setting only the environment variables is enough: the app reads
`[server]` whenever any of them is set.

## An app-wide rate limit: `[server.ratelimit]`

The engine can refuse a client that sends too many requests, with **429**
and **Retry-After**, before your code runs. An app-wide default lives in
`[server.ratelimit]`; a page, an endpoint or a prefix overrides it with
its own `limit=` (see [Rate limits](/guide/limits)).

```toml
[server.ratelimit]
rate  = 600    # requests one client may send per window
burst = 50     # extra a single window tolerates above rate (default 0)
per   = "1m"   # the window, "1s" to "1h" (default "1m")
```

The engine admits `rate` (plus `burst`) requests of one client per fixed
window and refuses the rest. A client is the signed-in user, or the
client address when nobody is (so set `trusted_proxies` above). The
counters live on the [store](#sign-ins-that-survive-a-restart), so with
`store = "redis"` or `"db"` every engine counts against one budget; on
`memory`, each engine counts on its own.

The engine's `--ratelimit` flag wins over the table:
`--ratelimit 600+50/1m`, or `--ratelimit off` to turn the app-wide limit
off whatever the file says.

## The database: `[db]`

`[db]` holds the database URL and its pool settings, resolved through the
same layers (`DB_URL` in the environment wins over the files). See
[Databases](/guide/databases) for the keys and how handlers get a
connection.

```toml
[db]
url = "postgres://app:secret@localhost/shop"
pool_size = 10
```

## Signed tokens: `[jwt]`

An app that accepts JWTs signed by another service declares the `[jwt]`
table with `@vuka.users(jwt=True)`; its keys are described under
[APIs](/guide/apis#jwts). The key itself belongs in the environment:

```toml
[jwt]
audience = "shop"
# key comes from the environment: JWT_KEY
```

## Replicas

Several copies of the app — each `python app.py` with its own engine —
can serve one hostname behind a load balancer. They coordinate through a
Redis every copy names, in `[server]` or the environment:

```toml
[server]
relay    = "redis://cache.internal:6379/0"   # SERVER_RELAY; rediss:// over TLS
live_key = "replace-me-with-at-least-32-bytes-shared-by-all"  # SERVER_LIVE_KEY
replicas = 3                                 # SERVER_REPLICAS
```

With a relay, the replicas share:

- **Broadcasts.** `vuka.publish` from any replica reaches the subscribed
  pages of all of them, and drops every replica's cached pages tagged with
  the topic.
- **Cache purges.** `vuka.cache.purge(...)` reaches every replica; each
  keeps its own cached pages.
- **Presence.** A topic's member list shows the members on every replica.
- **Crons.** Each tick runs on one replica, not on all of them.
- **Reconnects.** A page one replica rendered can reconnect to another,
  because every replica signs live pages with the same `live_key`.

Each replica keeps its own live pages, uploads, workers and shared cache.
With the default store each also keeps its own visitors' sessions and
sign-ins and API tokens; set [`store`](#sign-ins-that-survive-a-restart)
and they are shared.

::: warning The load balancer must keep sockets on their replica
- **Sockets stay where they landed.** A page's live socket stays on the
  replica that accepted it; the balancer must not move an open WebSocket.
- **Visitors need affinity on the default store.** Sessions and sign-ins
  then live in the engine that created them. Send each visitor to one
  replica — by cookie or by client address — or a visitor who signed in
  on one replica is anonymous on the next. With a shared `store` they
  need none.
:::

`replicas` above 1 without a `relay`, or a `relay` without a `live_key`,
stops the app at startup with the engine's message. As with the other
server settings, setting only the environment variables is enough.

## Sign-ins that survive a restart

The engine keeps the visitors' sessions and sign-ins, the tokens
`vuka.tokens` issues, the login throttle's counts, cron claims and the
[background jobs](/guide/jobs) queue in its
**store** — by default its memory, so a restart (every deploy) signs
everyone out and ends every token. Name a shared store and they survive
restarts and every replica shares them:

```toml
[server]
store    = "redis"                             # SERVER_STORE: memory (default) | redis | db
relay    = "redis://cache.internal:6379/0"
live_key = "replace-me-with-at-least-32-bytes-shared-by-all"
```

- `redis` keeps them on the `relay`'s Redis (a relay needs a `live_key`).
- `db` keeps them in a table `vuka_store` of the app's `[db]` database
  (SQLite, PostgreSQL or MySQL), made on the first start.

Nothing in the app changes: `vuka.sign_in`, `vuka.sign_out`,
`ctx.visitor`, `vuka.refresh_user` and the tokens work as before. With a
shared store a sign-out, `refresh_user` or a revoked user on one replica
reaches the next request on every replica, and visitors need no
affinity — only a live page's socket stays on its replica. Cached pages
and `vuka.cache` values stay each replica's own. `store = "redis"`
without a `relay`, or `"db"` without a `[db]` url, stops the app at
startup with the engine's message.

## The `vuka` command reads it too

`vuka fmt` and the editor lay out pages by the `[fmt]` table (`width`,
`tailwind`), and the editor completes `vuka.toml`'s keys from the schema
named on its first line. See [The vuka command](/guide/cli#formatting).

## In the dev loop

Saving `vuka.toml` (or the `--config` file) under `python app.py --dev`
restarts the engine, which resolves the settings again; services built
from the old values are built afresh from the new ones. If the settings no
longer resolve, the error is printed and the running build keeps serving
until the file is fixed.
