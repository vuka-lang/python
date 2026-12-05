# vuka for Python

Live pages from Python, served by a Go engine. A page is one
`.vuka.html` file: a Python class holding the page's state and event
handlers, then the markup. You run `python app.py` and the engine — a
compiled binary the wheel ships, no Go toolchain needed — owns
everything that has to be fast, while your Python runs only your
handlers.

**Documentation: [vuka-lang.github.io/python](https://vuka-lang.github.io/python/)**

**The engine is the point.** It is the HTTP server and the socket
server; it renders pages, diffs them and patches the browser; it holds
every session's state, fans out broadcasts, enforces guards and runs
validation; it serves cached pages, static responses, signal updates
and JS chains without calling Python at all. What reaches your process
is the part only your app can answer: `mount`, an event, a broadcast
message. The split shows up directly in the numbers
([bench/BENCH.md](https://github.com/vuka-lang/python/blob/main/bench/BENCH.md)): a cached page serves **45,815
requests/s — 86% of the same page written in Go** — because a cached
GET never leaves the engine, and your state is safe in the engine's
memory whatever happens to the Python process. Plain Python, engine
speed.

## Quickstart

```console
$ pip install vuka
```

```html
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
  <button onClick={add(1)}>+1</button>
  <button onClick={add(step)}>+{step}</button>
  <button onClick={reset}>reset</button>
</main>
```

```python
# app.py
import vuka

vuka.run()
```

```console
$ python app.py
vuka: serving counter on http://localhost:8080 (1 page)
```

Open the page, click: the click goes over the page's live socket to the
engine, the engine calls `add(1)` in your process with the page's current
state, and patches the page with the new count. `python app.py --dev`
rebuilds the app as you save, and keeps serving the last good build when a
save breaks it.

To start from a complete app (a page, a layout, a test, and optionally a
database, sign-in and an island), use the `vuka` command:
`vuka new shop --lang=python` ([The vuka Command](https://vuka-lang.github.io/python/guide/cli)).

## Platform notes

The SDK runs two Go binaries: the engine (`vuka-engine`) and the compiler
(`vuka`). The platform wheels bundle both, and the install puts both on
`PATH` as the `vuka` and `vuka-engine` commands, so installing the wheel
is the whole setup.

- Wheels: macOS (arm64, x86_64; macOS 12 or newer), Linux (x86_64,
  arm64; glibc and musl) and Windows (amd64). Python 3.11 or newer.
- **Windows:** the wheel installs and compiles pages, but `vuka.run()`
  doesn't serve there yet: the SDK reaches the engine over a unix socket,
  which CPython doesn't offer on Windows.
- **Anywhere else** pip installs the sdist, which carries no binaries:
  `vuka.run()` then stops with a message naming the wheels and these
  commands, which install both binaries with Go:

```console
$ go install github.com/vuka-lang/web/v2/cmd/vuka-engine@v2.28.0
$ go install github.com/vuka-lang/vuka/cmd/vuka/v2@v2.28.0
```

Each binary is looked up in this order: `VUKA_ENGINE_BIN` / `VUKA_BIN`,
then the wheel's own copy, then `PATH`, then `$GOBIN` / `$GOPATH/bin` /
`~/go/bin`.

## The guide

- [Getting Started](https://vuka-lang.github.io/python/guide/getting-started) — install, a first app, the dev loop
- [How It Works](https://vuka-lang.github.io/python/guide/how-it-works) — what the engine runs and what Python runs; workers and async handlers
- [Pages and Live State](https://vuka-lang.github.io/python/guide/pages) — fields, URL state, events, signals, bound inputs, titles, links
- [Layouts and Template Variables](https://vuka-lang.github.io/python/guide/layouts) · [Forms](https://vuka-lang.github.io/python/guide/forms) · [Components and the ui Kit](https://vuka-lang.github.io/python/guide/components) · [Deferred Loading](https://vuka-lang.github.io/python/guide/deferred) · [Streams, Presence and Uploads](https://vuka-lang.github.io/python/guide/streams) · [Styles and Static Files](https://vuka-lang.github.io/python/guide/assets)
- [Services](https://vuka-lang.github.io/python/guide/services) · [Databases](https://vuka-lang.github.io/python/guide/databases) · [Sessions, Users and Sign-in](https://vuka-lang.github.io/python/guide/users) · [APIs](https://vuka-lang.github.io/python/guide/apis) · [Crons](https://vuka-lang.github.io/python/guide/crons) · [Background Jobs](https://vuka-lang.github.io/python/guide/jobs)
- [Performance](https://vuka-lang.github.io/python/guide/performance) — the page cache, the shared cache, engine-run reads, processes, with their numbers
- [Configuration](https://vuka-lang.github.io/python/guide/configuration) · [Errors and Debugging](https://vuka-lang.github.io/python/guide/errors) · [Testing](https://vuka-lang.github.io/python/guide/testing) · [Building and Deploying](https://vuka-lang.github.io/python/guide/deploying) · [The vuka Command](https://vuka-lang.github.io/python/guide/cli)
- [Reference](https://vuka-lang.github.io/python/reference/) — every `vuka.*` name, one line each · [Limits of This Version](https://vuka-lang.github.io/python/reference/limits)

The site's sources are in [`docs/`](https://github.com/vuka-lang/python/tree/main/docs);
every code sample on it is compiled, and built as an app, by
`tests/test_docs.py`. The examples in
[`examples/`](https://github.com/vuka-lang/python/tree/main/examples) run
with `python app.py`. The design is the host engine RFC, vuka-lang/vuka
[`docs/design/host-engine.md`](https://github.com/vuka-lang/vuka/blob/main/docs/design/host-engine.md).

## Developing the SDK

```console
$ pip install -e '.[test]'
$ pytest
```

The unit tests need no Go binaries; the end-to-end tests run when the
engine and compiler are found and are skipped otherwise. The docs site
builds with `npm ci && npm run build` in `docs/`. Building the platform
wheels and the conformance suite are covered in
[Building and Deploying](https://vuka-lang.github.io/python/guide/deploying#building-the-wheels-from-source)
and [Testing](https://vuka-lang.github.io/python/guide/testing#the-conformance-suite);
RELEASING.md is the maintainer's checklist.

## License

MIT
