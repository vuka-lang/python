# Changelog

All notable changes to the `vuka` Python package. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the package
uses [semantic versioning](https://semver.org/) with 0.x releases: a minor
release may change the API while the SDK is in beta.

## [Unreleased]

### Added

- A loop over strings or numbers may key its rows by the item itself:
  `<li key={tag}>` compiles to the IR's empty key path, and the engine
  keys each row by its own value (vuka-lang/vuka#699).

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

[Unreleased]: https://github.com/vuka-lang/python/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/vuka-lang/python/releases/tag/v0.1.0
