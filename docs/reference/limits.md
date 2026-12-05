# Limits of This Version

What this version of the SDK doesn't do yet, in one place. Each limit is
also mentioned on the page of the feature it touches. Most are reported
at startup, with what to do instead, rather than discovered while
serving.

## Pages

- **One routed live component per page.** A page is one `vuka.Live` class;
  live components embedded in other pages, and the `vuka.Prop[T]` fields
  they would take, come later. Naming `vuka.Prop` is a startup error
  saying so.
- **A constant broadcast key.** A `key(self)` method is a startup error:
  give the key in the decorator, `@vuka.live(key="…")`. Pages with the
  same key and URL may share one render of a broadcast; pages with
  query-bound `Url` fields never share.
- **Handlers can't read signals.** A `vuka.State[T]` field is the
  browser's: reading or writing `self.<signal>` in a handler raises at
  the call, and the markup can't read a signal where the server decides
  what renders (an `if`, a loop, an event's argument: error
  [E0377](https://vuka-lang.github.io/errors/E0377)).
- **The markup language for Python pages is a subset**: state paths and
  literals in holes, expressions over them, `if`/`else`,
  `for _, it := range items` loops, event bindings, form submits, JS
  command chains, signals, template components, the ui kit and islands.
  The compiler names any construct outside it, at its line
  ([E0317](https://vuka-lang.github.io/errors/E0317),
  [E0318](https://vuka-lang.github.io/errors/E0318)).
- **Layouts are stateless.** A layout is markup reading the state of the
  page it wraps (every field it reads must exist on each page it wraps);
  it binds no events. Layouts with state, a load step or events of their
  own come later.

## Endpoints and guards

- **No dependency injection in endpoints or guards.** Services are
  injected into page handlers, providers, context processors, crons,
  deferred loaders and the user loader. An endpoint's parameters come from
  the request only (path, query, body, `vuka.Request`, `vuka.Visitor`);
  reach a service from an endpoint through a module-level object or a
  provider you call yourself. A guard takes `ctx` first and its URL
  parameters by name; injected services can join later without changing
  existing guards.
- **Endpoint bodies are capped at 1 MiB each way** unless the response
  is [streamed](/guide/apis#streamed-responses). A larger request is a 413
  before the function runs; a larger response is an error; a [raw
  prefix](/guide/apis#raw-prefixes) reads a body of any size up to
  `server.max_body`. Uploads to a page's upload field are not endpoint bodies and
  keep their own `max_size`.
- **Endpoint headers are an allowlist.** A function sees Accept,
  Accept-Language, Content-Type, the If-\* conditionals, Referer,
  User-Agent, X-Requested-With and, under a token-only API prefix,
  Authorization — never cookies. A response may set Cache-Control,
  Content-Disposition, Content-Language, Content-Type, ETag, Expires,
  Last-Modified, Location, Retry-After and Vary.
- **A GET endpoint can't take a page's route.**

## What lives in one engine's memory

These are kept by the engine and end when it exits; replicas don't share
them, even with a relay:

- with the default store, visitors' **sessions and sign-ins** (a session
  lasts 14 days) and **bearer tokens** issued with `vuka.tokens` — a
  shared `store` keeps them across restarts and replicas
  ([Configuration](/guide/configuration#sign-ins-that-survive-a-restart));
- the **page cache** and the **shared cache** (`vuka.cache`);
- **uploads** in progress.

Several replicas on the default store therefore need load-balancer
affinity ([Configuration](/guide/configuration#replicas)).

## Processes and async

- **`vuka.spawn` is reserved.** A coroutine that outlives the call that
  started it isn't in this version; naming `vuka.spawn` raises. Use a
  [cron](/guide/crons) for recurring work and a
  [background job](/guide/jobs) for work a call hands off.
- **Several processes need `fork`.** `vuka.run(processes=N)` runs one
  process under `--dev`, in `vuka.testing`, on Windows, and with an engine
  that predates it, each with a note.
- **A stuck process lingers until the app restarts.** A handler that
  never returns fails its call at `[server] call_timeout` (60 seconds
  unset; [Configuration](/guide/configuration#production-settings-in-server)),
  and a process that then answers nothing — not even the engine's ping —
  has its connection closed and replaced like a crash. The engine holds
  only the socket, though: the worker's operating-system process isn't
  killed. One that merely ran a long handler rejoins when it finishes; one
  wedged for good (native code that never returns) lingers until the app
  restarts. The main process is never cut off — the engine reports it and
  the health endpoint shows the host unhealthy. Calls in flight on a
  process that crashes, or that the watchdog cuts off, fail; they are not
  retried, since a handler might not be safe to run twice.

## Platforms

- **Windows** installs the wheel and `vuka.run()` serves. The SDK
  reaches the engine over a unix socket where CPython offers one; on
  Windows (which doesn't) it listens on `127.0.0.1` instead and the
  engine authenticates every connection with a fresh per-run token,
  passed in its environment, before anything else travels. Several
  processes stay unix-only (`fork`), so Windows serves from one, with
  its note.
- **Without a platform wheel** (the sdist, a source checkout, another
  platform) the package carries no binaries: install the engine and the
  compiler with `go install`
  ([Getting started](/guide/getting-started)).

## Older engines

The SDK declares what it uses to the engine, and an engine that predates
a feature says so at startup. An engine whose `ready` reply lists no
capabilities takes neither the `update` call nor resubscribing: a URL
change within a route remounts the page, subscriptions are those of its
mount, and `self.subscribe` outside `mount` is ignored with a warning.
Keep the engine and the SDK from one release — the platform wheel does —
and `vuka version` warns when they differ.
