# Changelog

All notable changes to the `vuka` Python package. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the package
uses [semantic versioning](https://semver.org/) with 0.x releases: a minor
release may change the API while the SDK is in beta.

## [Unreleased]

## [0.3.0] - 2026-12-09

Parity with the vuka v2.29.0 host protocol and IR (vuka-lang/vuka#800,
#807, #814, #821, #825, #826, #827, #828, #829). Needs the vuka v2.29.0
engine and compiler.

### Added

- Calls from markup (vuka-lang/ui#203, vuka-lang/web#266): a page's markup
  calls Python where it renders. `@vuka.live(imports=[money])` lists the
  modules markup may call — every public function, class, constant and
  variable, `{money.fmt(fee, "TZS")}` — and `@vuka.computed` marks a
  method of the page that markup calls, `{label()}`, on an instance built
  from the page's state. Arguments and results are data (JSON values,
  dataclasses, dates, decimals, enums, sets); the steps after a call (a
  method, an attribute or a dict key of its result) work; `async def`
  functions and methods are awaited; a failure fails the render naming the
  function. The host declares the `call` cap, and `vuka ir` takes
  `-imports` and `-methods`.
- Live components: a file in `components/` with a Python header and a
  `@vuka.component` class is a component with state per placement. Its
  public annotated fields are props, set by the tag
  (`<components.Counter start={5} key={n}/>`); its underscore fields are
  its server state, kept per instance; its public methods are its events;
  `mount` runs when an instance appears and `update` when its props change;
  `subscribe=` and `info` work as a page's, so a broadcast reaches the
  instances subscribed and patches each alone. `vuka ir` takes `-live`.
  The class may sit beside its markup instead of in a header:
  `components/order_row.py` pairs with `components/order-row.vuka.html` with
  no list to maintain; a class of another name, or two, is an error with
  its file and line.
- Slots on live components: a `vuka.Slot` field is a place the tag fills
  with `<slot:name>`, rendered where the markup writes `{name}`;
  `vuka.Slot[T, int]` is a scoped slot the markup calls, `{row(r, i)}`, the
  caller naming its values with `let`. `{children}` renders the tag's
  content. A slot's markup is the caller's: its reads and events are the
  page's. `ui.Has(name)` tells whether the tag filled it, a fallback inside
  the component's own `<slot:name>` shows when it didn't, and a quoted
  attribute sets it to its text. The manifest declares `slots` and
  `children`; `vuka ir -live` takes params of type `slot`, with `args` for
  a scoped one.
- Markup props: a live component's `vuka.Html` prop is declared as the
  compiler's `html` param, and takes only markup the caller trusts — a
  `vuka.Html` field, a literal, a `+` of those, or a `@vuka.computed` method
  declared `-> vuka.Html` (the manifest's `html_methods`, `vuka ir -methods
  name:html`).
- Synced signals and the `signals` cap: `vuka.State(sync=True)[T]` is read
  and written by the handlers (a call carries the browser's writes, a reply
  the handler's), with `keep=`, `shared=`, `scope="page"` and `notify=` with
  `debounce=` or `throttle=`. `<ui.ModalOf for={sig}>` renders its content
  from such a signal (`sigval`). A live component's signals are its own.
- Forms: file fields (`vuka.FormFile | None`, `vuka.field(accept=…,
  max_size=…)`), read in the submit's handler; date fields
  (`datetime.date`, `datetime.datetime`, `datetime.time`); `clean_<field>`
  and `clean` methods on the form's dataclass, answering the engine's
  `clean` call; forms in stream rows (`vuka.RowForm[T]` and
  `<ui.RowForm form="…" values={row} key={row.id} onSubmit={ev(row.id)}/>`,
  the manifest's `row_forms`); a form's `onSuccess`, `onError` and
  `onInvalid` chains.
- `vuka.testing`: an event carries the browser's writes of synced signals,
  `live.click("look", states={"tab": "env"})`, and `live.signal_key(name)`
  names a signal's key.
- The startup check reads the v2.29.0 IR: loops over a count (`for i :=
  range n`), a loop's index, statements (`n := x`, `switch`), markup funcs,
  slots and their `cslot`, `act` and `has`, `icon`, `show`, `bclass`,
  `lazy` (its `init`), `temporary`, forwarded attributes and `asChild`, and
  `sigval`. A loop's index and a statement's name were read as missing
  fields.

### Changed

- Arguments the markup writes whole ride the event's name
  (`data-vk-on-click="c1:add:7"`), and a keyed loop's items carry their
  key (`data-vk-key`), as a Go page's do (vuka-lang/vuka#828).
- `vuka.State` signals the page doesn't sync still raise when a handler
  reads them; the message names `sync=True`.

### Not yet

- A live component's `<slot:children>` fallback (the engine tells a
  template component's call alone whether it has content): a startup error
  says so. Repeated slots (a list of slot structs), required slots and
  slots on template components without a class. Layouts with state or
  signals (a Python layout is markup). A count loop over an untyped field
  keyed by its number (`for i := range items { <li key={i}> }`). Derived
  signals.

## [0.2.3] - 2026-12-06

### Changed

- The bundled engine and compiler move to the vuka v2.28.3 set
  (`vuka-engine` and `vuka` both at v2.28.3).

### Fixed

- The `vuka` command works as a drop-in gopls: it hands the bundled binary
  the name it was invoked under as argv[0], where it passed the binary's
  own path. A link named `gopls` to it (what an editor's Go extension runs
  through `go.alternateTools`) printed vuka's usage and exited 2; the
  binary is gopls under that name, the go shim under `go`.

## [0.2.2] - 2026-12-06

### Added

- GraphQL (`vuka.graphql`, the `graphql` extra — `pip install
  'vuka[graphql]'`; the core stays dependency-free). Strawberry types
  (`@vuka.graphql.type` and friends re-export Strawberry's) and
  `@vuka.graphql.query` / `@vuka.graphql.mutation` on module functions
  build one app schema, mounted with `vuka.graphql.mount(path, *,
  schema=None, auth=None, limit=None, graphiql=None)` as plain
  endpoints — so a `vuka.api` prefix's bearer tokens and CORS, `auth=`
  gates and `limit=` rate limits are the engine's, as for any endpoint.
  Resolver parameters follow the endpoints' rule (provided types and
  `vuka.Context` injected, `strawberry.Info` passed through, the rest
  GraphQL arguments), sync and `async def` both run, GraphiQL serves in
  development only unless `graphiql=True`, and a resolver's
  `vuka.UserError` travels as a clean GraphQL error while other
  exceptions answer `"internal error"` outside development.
  Subscriptions are not in this version.
- Engine-run writes: `vuka.exec(sql, params=…, reread=…)` as a class
  attribute declares a mutation the engine runs when the event of the
  attribute's name fires — the "archive this row", "increment this
  counter", "insert this form" class — with no call to the app
  (vuka-lang/web#251). One `INSERT`, `UPDATE` or `DELETE`, its `:name`
  placeholders always bound, never spliced: `vuka.From.arg(i)` binds the
  event's arguments, `vuka.From.form(field)` a submit's form, beside a
  query's URL/visitor/config sources (a signed-out visitor's `user.id`
  binds NULL, so `owner = :me` matches nothing). `reread` chains the
  page's queries in the same transaction, so the reply renders the new
  rows. Gates and rate limits run before the write as before any event;
  every write is prepared at startup, a wrong column named with its line.

### Changed

- The bundled engine and compiler move to the vuka v2.28.2 set
  (`vuka-engine` and `vuka` both at v2.28.2), which carries engine-run
  writes and the toolchain's fixes.

### Fixed

- `python app.py build` builds the app's islands: an app with an
  `islands/` folder no longer fails on its pages' `<ui.Island>` tags
  (E0388, no islands directory). The islands are built minified into
  `.vuka/build/islands/` and checked against the pages as in development,
  and the app served from the artifact serves them without the compiler;
  a missing `islands/` makes the artifact stale (vuka-lang/python#67).

## [0.2.1] - 2026-12-06

### Changed

- The bundled `vuka` command gains the interactive `vuka new` wizard
  (vuka-lang/vuka cmd/vuka v2.28.1); `pip install vuka` ships it. The
  engine is unchanged (v2.28.0).

## [0.2.0] - 2026-12-05

### Added

- A loop over strings or numbers may key its rows by the item itself:
  `<li key={tag}>` compiles to the IR's empty key path, and the engine
  keys each row by its own value (vuka-lang/vuka#699).
- A call timeout and a stuck-process watchdog (vuka-lang/web#241):
  `[server] call_timeout` (`SERVER_CALL_TIMEOUT`, default 60 seconds,
  `"0s"` for none) bounds every call into the app's code — mounts, events,
  endpoints, cron ticks; jobs keep their own per-job `timeout`. A call
  past it fails with an error naming the handler, and a worker process
  that then answers nothing — not even the engine's ping — has its
  connection closed and replaced like a crash; calls lost with it fail
  and are never retried. The limits page's "nothing ends a process that
  hangs" is retired.
- Rate limits (vuka-lang/web#229): `vuka.Limit(rate, per=, burst=, key=,
  events=)` on `@vuka.live`, `@vuka.get`/`post`/`…`, `vuka.api` and
  `@vuka.raw` (`limit=`), and an app-wide `[server.ratelimit]`
  (`rate`, `burst`, `per`). The engine admits `rate` (+ `burst`) requests
  of one client per window — the signed-in user, else the client address,
  or the address alone with `key="ip"` — and refuses the rest with 429 and
  Retry-After before the app runs; a page's `events=True` counts its live
  events too. Counters ride `[server] store`, so limits hold across
  replicas on a shared store.
- Background jobs (vuka-lang/web#230): `@vuka.job(name=, queue=, retries=,
  timeout=, unique=, schedule=)` makes a module function a queued job; the
  function gains `.enqueue(*args, delay=, at=)` and `.aenqueue(…)`, each
  returning the job's id. The engine keeps the queue in its `[server]
  store` (jobs survive a restart on `redis`/`db`, and any replica may run
  them), runs each job as a host call with its arguments bound and
  services injected (`vuka.Context`, `vuka.jobs.Job`), retries a failed
  run after a backoff, and carries the enqueuer's signed-in user id.
  `vuka.jobs.progress(done, total, message)` reports progress and raises
  `vuka.jobs.Cancelled` once the run should stop; `vuka.jobs.Permanent`
  fails a job with no retry; `vuka.jobs.get/cancel/list` read the queue.
  `schedule=` registers a cron of the job's name that enqueues it at each
  tick. The SDK declares the `jobs` cap when jobs are registered, and
  `vuka.ErrorContext` gains a `job` field.
- `@vuka.on_error`: the exceptions the app's code raises while serving
  (mount, events, endpoints, crons) reach the app's hooks with a
  `vuka.ErrorContext`, after the call is answered and off its path; a
  failing hook is logged and dropped (vuka-lang/web#227).
- `[server] health` and `[server] metrics`: the engine's health endpoint
  (`/healthz`, readiness and liveness) and Prometheus metrics; the SDK
  answers the engine's `ping` on the reader thread (vuka-lang/web#227).
- `[server] store` (vuka-lang/web#226): `memory` (the default), `redis`
  (the relay's Redis) or `db` (the app's `[db]` database) keeps the
  visitors' sessions and sign-ins, `vuka.tokens`' tokens, the login
  throttle and cron claims across restarts and replicas.
- Streamed responses (vuka-lang/web#192): `vuka.stream(source, content_type=,
  headers=, status=)` from an endpoint or a raw handler sends a generator's
  or an async generator's pieces as they are produced, with backpressure (a
  window of 4 chunks of at most 1 MiB) and the source closed when the client
  goes away; `vuka.sse(source, heartbeat=)` and `vuka.Event` for
  server-sent events.
- Raw prefixes (vuka-lang/web#192): `@vuka.raw(prefix)` answers every
  request under a path that no page or endpoint takes with a
  `vuka.RawRequest` (any method, every header, the body read as it arrives:
  `chunks()`, `achunks()`, `body()`, `text()`, `json()`) and a
  `vuka.RawResponse` (any header, list values) or a stream; `vuka.BodyError`.
- The SDK declares the `stream` and `raw` caps.
- Dependency injection in endpoints and guards (#81, #94): a parameter
  whose annotation is a provided type (`@vuka.provide`) or `vuka.Context`
  is injected — the page handlers' rule — while path, query, body,
  `vuka.Request`, `vuka.Visitor` and a guard's URL-bound parameters keep
  their bindings. `scope="call"` providers are built per request or guard
  call and torn down when it ends; `async def` endpoints and guards
  resolve on the event loop; `vuka.override` reaches both. Startup errors
  name a missing provider and the ambiguity of a provided type that would
  also read as the body; the limits page's "no dependency injection in
  endpoints or guards" is gone.
- Windows serves: `vuka.run()` now works on the Windows wheel
  (vuka-lang/web#240). Where CPython offers no unix sockets, the SDK
  listens on `127.0.0.1` instead and the engine authenticates every
  connection with a fresh per-run token — minted by the SDK, handed to
  the engine in its environment alone, and sent back as the engine's
  first frame — before `ready` or the manifest travel; everywhere else
  the unix socket stays the transport, unchanged. Several processes
  remain unix-only (`fork`), so Windows serves from one, with its note.
- Tortoise ORM, the default ORM (`pip install 'vuka[tortoise]'`):
  `vuka.db.tortoise` starts Tortoise over the app's one `[db]` at startup
  and closes it at shutdown; `models("app.models")` names the model
  modules; an `Atomic` handler parameter gives the call `vuka.AsyncDb`'s
  transaction semantics (without it Tortoise's queries autocommit);
  `config(aerich=True)` hands Aerich the resolved `[db]`; `db_truncate`
  leaves Aerich's `aerich` table alone (vuka-lang/python#92).
- `vuka.db.tortoise` needs no `models(...)` call any more: the model
  modules are named by the new `[db] models` key of vuka.toml
  (`models = ["app.models"]`, env `DB_MODELS`), and without the key the
  conventional `models` (else `app.models`) module is found on its own —
  a `models(...)` call still wins over both. `config(aerich=True)` hands
  Aerich the same modules, and the no-models startup error now names all
  three fixes: create `models.py`, set the key, or call `models(...)`.
- `pip install vuka` puts the `vuka` and `vuka-engine` commands on
  `PATH` (#88): console scripts that exec the wheel's bundled binaries,
  passing argv through untouched — `os.execv` on POSIX, `subprocess` on
  Windows. Without bundled binaries (the sdist, `pip install -e .`) a
  command prints the SDK's usual pointer at the wheels and `go install`
  and exits 1.

### Fixed

- A guided refusal of the SDK's own API caught while serving — reading or
  writing a `vuka.State` signal in a handler, naming `vuka.spawn` — now
  renders as a user error: one located line pointing at the app's code
  (`pages/index.vuka.html:15, in add: …`) with no SDK traceback, printed
  once, the engine's echo of it dropped (#93). A user error located from
  the traceback now also names the function (`, in add`).
- The IR's `"at"` positions (`"file:line"`, shown by the engine's render
  errors) name the page's own path instead of the temporary file the
  markup was compiled from (vuka-lang/web#245, closing the gap beside vuka-lang/web#218).

## [0.1.0] - 2026-12-04

The first release on PyPI.

### Pages and live state

- A page is one `.vuka.html` file: a Python class holding the page's state
  and event handlers, then its markup. `python app.py` with `vuka.run()`
  serves the app; the engine renders, diffs and keeps the live sockets, and
  calls Python only for `mount`, events and broadcast messages.
- `@vuka.live()` pages with typed state fields, `vuka.Url[T]` fields bound to
  the URL, the `update(self)` hook on a URL change, and `vuka.publish` /
  `info(self, topic, data)` broadcasts.
- `vuka.Bind` fields and `on_change` for bound inputs; element reads.
- `vuka.State[T]` browser signals.
- Streams and presence for live pages.
- Uploads: `vuka.Upload` fields and `ctx.uploads()`.
- Deferred loading: `vuka.Deferred` fields and `@vuka.loads`.
- Field errors from a form's submit handler with `vuka.Invalid`.
- Forms: a `vuka.Form[T]` field holding a dataclass of `vuka.field(...)`s —
  the engine keeps the form, renders its fields with the ui kit and
  validates them; choices given by the app's functions.
- `vuka.Html` fields for trusted markup.
- Page titles, crumbs and the document head; `navigate`, `patch` and
  `push_event` from handlers.
- Flash messages and `errors/` error pages.
- `ctx` in markup: `{ctx.user.name}`, `if ctx.user` and `ctx.can("perm")`,
  answered by the engine with no Python call.
- Named routes: `name=` on pages and endpoints, `vuka.url(...)` and
  `route(...)` links, moves by name.

### Application structure

- Layouts and guards around pages.
- Template components from `components/`; a component under
  `components/ui/` takes the place of the ui kit's component of that name.
- `@vuka.context_processor` and `vuka.refresh`: template variables for every
  page, layout and component.
- Endpoints: `@vuka.get`, `post`, `put`, `patch` and `delete` beside the pages.
- APIs: `vuka.api` token-only prefixes, bearer tokens with `vuka.tokens`, JWTs,
  and `vuka.CORS`.
- Dependency injection: `@vuka.provide`, `vuka.Context`, `vuka.override`.
- Crons: `@vuka.cron`.
- `async def` handlers, endpoints, guards and providers.
- A worker pool with per-session ordering.
- Several worker processes: `vuka.run(processes=N)` (default 1), scheduled
  by the engine with each session's calls kept in order.

### Data, sessions and users

- `vuka.db`: SQLite, PostgreSQL and MySQL (drivers as extras: `vuka[sqlite]`,
  `vuka[postgres]`, `vuka[mysql]`, `vuka[sqlalchemy]`).
- Sessions: `ctx.visitor` and the engine's visitor session.
- Users and sign-in: `@vuka.users`, `vuka.sign_in` / `vuka.sign_out`,
  `ctx.user`, gates and a login throttle.
- `vuka.Cache` and `vuka.cache.purge`: the engine's page cache.
- `vuka.cache`: the engine's shared cache — `get` / `set` / `delete`,
  `remember` and `@vuka.cache.memo`.
- Engine-run reads: `vuka.query(...)` fields and `load=vuka.query(...)`
  pages the engine fills from the database itself, with no Python call.
- `vuka.toml` settings: `vuka.config`, `[server]`, `--config` and
  `--config-dump`.
- Production settings in `[server]`: `trusted_proxies`, `compression`,
  `max_body` and response `headers`.
- Several replicas of one app behind a load balancer: `[server]` `relay`,
  `live_key` and `replicas`.

### Frontend

- Styles: `app.css` (or `styles/app.css`) built and linked by the engine,
  Tailwind included when `tailwindcss` is on `PATH`.
- Islands: browser components from `islands/` placed in pages.
- The ui kit on Python pages.
- Static files: a `public/` folder beside `pages/`, served by the engine.

### Tooling

- The dev loop (`--dev`): watches pages and modules, rebuilds, restarts the
  engine, and trial-runs an edited `app.py` before switching to it.
- `python app.py build`: an artifact `vuka.run()` serves without the compiler.
- `vuka.testing`: a page test harness on the real engine.
- A console banner with timed startup stages.
- Mistakes in the app's code caught while serving (`vuka.UserError`) are
  reported as one located line, without the SDK's traceback; repeats
  collapse.
- The host conformance suite (`tests/test_conformance.py`, with
  `VUKA_CONFORMANCE_BIN`) checks the SDK against the engine's corpus.
- Ships `py.typed`.

### Packaging

- Platform wheels bundle the engine (`vuka-engine`) and the compiler
  (`vuka`): macOS arm64 and x86_64, Linux x86_64 and arm64 (glibc and musl),
  and Windows amd64. The Windows wheel installs and compiles pages, but
  `vuka.run()` does not serve there yet.
- Without a platform wheel (the sdist, an editable install, another
  platform), the SDK finds `go install`ed binaries on `PATH` or in the Go bin
  directories, and says how to get them when it finds none.

[Unreleased]: https://github.com/vuka-lang/python/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/vuka-lang/python/compare/v0.2.3...v0.3.0
[0.2.3]: https://github.com/vuka-lang/python/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/vuka-lang/python/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/vuka-lang/python/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/vuka-lang/python/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/vuka-lang/python/releases/tag/v0.1.0
