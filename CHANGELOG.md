# Changelog

All notable changes to the `vuka` Python package. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the package
uses [semantic versioning](https://semver.org/) with 0.x releases: a minor
release may change the API while the SDK is in beta.

## [Unreleased]

## [0.1.0]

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
- `vuka.Html` fields for trusted markup.
- Page titles, crumbs and the document head; `navigate`, `patch` and
  `push_event` from handlers.
- Flash messages and `errors/` error pages.

### Application structure

- Layouts and guards around pages.
- Template components from `components/`; a component under
  `components/ui/` takes the place of the ui kit's component of that name.
- `@vuka.context_processor` and `vuka.refresh`: template variables for every
  page, layout and component.
- Endpoints: `@vuka.get`, `post`, `put`, `patch` and `delete` beside the pages.
- Dependency injection: `@vuka.provide`, `vuka.Context`, `vuka.override`.
- Crons: `@vuka.cron`.
- `async def` handlers, endpoints, guards and providers.
- A worker pool with per-session ordering.

### Data, sessions and users

- `vuka.db`: SQLite, PostgreSQL and MySQL (drivers as extras: `vuka[sqlite]`,
  `vuka[postgres]`, `vuka[mysql]`, `vuka[sqlalchemy]`).
- Sessions: `ctx.visitor` and the engine's visitor session.
- Users and sign-in: `@vuka.users`, `vuka.sign_in` / `vuka.sign_out`,
  `ctx.user`, gates and a login throttle.
- `vuka.Cache` and `vuka.cache.purge`: the engine's page cache.
- `vuka.cache`: the engine's shared cache — `get` / `set` / `delete`,
  `remember` and `@vuka.cache.memo`.
- `vuka.toml` settings: `vuka.config`, `[server]`, `--config` and
  `--config-dump`.

### Frontend

- Styles: `app.css` (or `styles/app.css`) built and linked by the engine,
  Tailwind included when `tailwindcss` is on `PATH`.
- Islands: browser components from `islands/` placed in pages.
- The ui kit on Python pages.

### Tooling

- The dev loop (`--dev`): watches pages and modules, rebuilds, restarts the
  engine, and trial-runs an edited `app.py` before switching to it.
- `python app.py build`: an artifact `vuka.run()` serves without the compiler.
- `vuka.testing`: a page test harness on the real engine.
- A console banner with timed startup stages.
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
