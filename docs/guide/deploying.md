# Building and Deploying

[[toc]]

A vuka app deploys as what it is: a Python program. The server needs
Python 3.11 or newer and the `vuka` package's platform wheel, which brings
the engine with it. Build the app ahead of time with `python app.py
build`, and the server needs neither the compiler nor Tailwind — only
`python app.py`.

## The build: `python app.py build`

```console
$ python app.py build
vuka: built counter into .vuka/build (d912c691d546)
```

The script runs up to `vuka.run()` as it does to serve, so the guards,
providers and endpoints it imports register. Then every page, layout and
component compiles, every startup check runs, and the stylesheet is built
and minified, all into `.vuka/build/`:

| file | what it holds |
|---|---|
| `manifest.json` | the app's manifest, as the engine takes it |
| `app.css` | the built stylesheet, when the app has one |
| `build.json` | the build's hash, a digest of each input, the SDK and compiler versions, and each markup's compiled form |

The folder is written whole and swapped in, so a failed build leaves the
last good one in place. `.vuka/` is git-ignored.

### What the hash covers

The build's hash covers every `.vuka.html`, `.py` and `.css` file of the
app's folder — pages, layouts, components, error pages, modules,
stylesheets — plus `vuka.toml`, the files of `islands/`, the SDK's
version and the bundled compiler's. Hidden folders, virtualenvs,
`node_modules`, `__pycache__` and `.vuka/` itself are left out.

### The artifact and `VUKA_BUILD`

Outside development, `vuka.run()` hashes the same inputs at startup. When
they match the artifact, the pages come from it and its stylesheet is
linked; the compiler isn't even looked up. Your pages' Python still runs
as always, and every startup check (events, fields, layouts, guards,
providers) runs against the artifact. Development never reads it.

`VUKA_BUILD` says how strict to be:

| `VUKA_BUILD` | the artifact is |
|---|---|
| `auto` (default) | used when fresh; when stale, a warning names what changed and the app compiles as without one; when missing, the app compiles |
| `required` | used when fresh; when missing or stale, `vuka.run()` exits with status 1 |
| `off` | ignored |

A deployment builds in its image (or in CI) and sets
`VUKA_BUILD=required`, so an image whose sources drifted from its
artifact fails at startup instead of serving pages nobody built:

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir vuka && python app.py build
ENV VUKA_BUILD=required
CMD ["python", "app.py"]
```

The engine listens on `:$PORT` when the platform sets `PORT`, else on
`:8080`; `[server] addr` and `SERVER_ADDR` set it explicitly
([Configuration](/guide/configuration#running-vuka-run)).

## Several processes

A Python process runs one handler's computation at a time. When handlers
compute — rendering a large table, crunching numbers — serve the app from
several processes:

```python
import vuka

vuka.run(processes=4)      # or VUKA_PROCESSES=4, or processes = 4 under [server]; "auto": one per core
```

The process you started forks three worker processes right after the app
has loaded, each with its own pool of worker threads. The engine schedules
every call across all of them: one queue, any free process takes the next
call, and a page's calls still run one at a time in the order they were
made, whichever process runs each. The page's state lives in the engine,
so any process can answer any page. Your code doesn't change.

On a page whose `mount` does about 2 ms of Python arithmetic, four
processes served 1,399 requests a second against 360 for one — 3.9× — on
the SDK's benchmark machine (vuka-lang/python#65).

::: warning Everything module-level is per process
- **Globals and caches.** Each process has its own copy of what your
  modules hold: a dict used as a cache is N caches, a counter is N
  counters. Keep shared values in the database, or in the engine's
  [shared cache](/guide/performance), which every process reads.
- **Singleton services** are built once per process. A database pool per
  process means up to N times its connections: size the pool, and the
  database's connection limit, for that.
- **Threads started at import** run in the main process only. Background
  work belongs in a [cron](/guide/crons), which the engine runs once per
  tick on one process.
:::

What the engine holds is shared by every process: pages' state, visitors'
sessions, the page cache (a purge from any process purges it for all) and
broadcasts.

A worker process that dies is replaced at once, with a line on stderr
(`vuka: worker process 4312 exited (signal 9) after 812.4s; starting
another`). Calls it was running fail as a raising handler's do — the page
keeps its state — and other calls go to the remaining processes meanwhile.
Ctrl-C or SIGTERM to the main process stops the engine, then every worker
process.

A worker process that *hangs* is cut off rather than waited on: a call
past `[server] call_timeout` (60 seconds unset) fails with an error naming
the handler, and a process that then answers nothing — not even the
engine's ping, which is answered beside your handlers — has its connection
closed and replaced like a crashed one. A process still answering is left
alone, however long one of its calls ran
([Limits](/reference/limits#processes-and-async)).

The default is one process. Under `--dev` the app runs as one process,
with a note (the dev loop reloads code in place, which only one process
would see); `vuka.testing` is one process too; Windows, which has no
`fork`, runs as one process with a note.

## Several replicas

To serve from several machines, run several copies of the app — each
`python app.py` with its own engine — behind a load balancer, connected
by a Redis relay so broadcasts, purges, presence and crons work across
them. The load balancer must keep a page's socket on its replica, and —
unless a shared [`store`](/guide/configuration#sign-ins-that-survive-a-restart)
keeps sign-ins — send each visitor to one replica. The settings and the
affinity requirements are in [Configuration](/guide/configuration#replicas).

## Behind a load balancer

Tell the engine which proxies to trust with `[server] trusted_proxies`,
so it reads the visitor's real address and HTTPS from the forwarded
headers. Without it, every visitor appears to come from the balancer's
address, and the login throttle locks everyone out together. The
compression, body-size and security-header settings sit beside it
([Production settings](/guide/configuration#production-settings-in-server)).

## Health and metrics

The engine answers a load balancer's probe itself, at `/healthz` unless
`[server] health` moves it (`false` turns it off):

- `GET /healthz` is readiness: `{"status": "ok", "host": {"processes": 1,
  "answering": 1}}` (200) when the engine serves and your Python process
  answers its ping within 750ms; `"degraded"` (200) when some of several
  processes don't; `"down"` (503) when none does. The ping is answered on
  the process's reader thread, so a process whose workers are all busy
  still answers: only a process that stopped reading its socket is down.
- `GET /healthz/live` is liveness: 200 while the engine serves, with no
  call to Python.

Neither sets a cookie, is cached or logged, or counts in the metrics.

`[server] metrics` turns on Prometheus metrics (off by default); an
address of their own keeps them off the public port:

```toml
[server]
health  = "/healthz"  # the default; SERVER_HEALTH
metrics = ":9100"     # served at http://…:9100/metrics; or "/metrics" (true) on the app's port; SERVER_METRICS
```

The engine counts requests by route pattern and their latency, calls to
your app by kind (`mount`, `event`, `request`, `cron`…) with their latency
and errors, each process's calls in flight and the calls waiting for one,
the page and shared caches' hits and misses, live connections,
broadcasts and their fan-out, and cron runs — once for the app, however
many processes serve it. Labels are route patterns (`/items/{id}`), never
a visitor's path or query. The full list is in the engine's README,
"Health and metrics". Exceptions your code raises can go to an error
tracker with [`@vuka.on_error`](/guide/errors#error-reports-vuka-on-error).

## Platforms

- **Wheels** exist for macOS (arm64 and x86_64, macOS 12 or newer), Linux
  (x86_64 and arm64, glibc and musl) and Windows (amd64), for Python 3.11
  or newer. Each bundles the engine and the compiler.
- **Windows** installs and serves. The SDK reaches the engine over a
  unix socket where CPython offers one; on Windows it listens on
  `127.0.0.1` and the engine authenticates each connection with a
  per-run token from its environment before anything else travels.
  Windows serves from one process (several need `fork`).
- **Elsewhere**, pip installs the source distribution, which carries no
  binaries. `vuka.run()` then stops with a message naming the wheels and
  the `go install` commands for the two binaries; see
  [Getting started](/guide/getting-started).

## Building the wheels from source

This section is for maintainers and anyone packaging the SDK themselves.

```console
$ pip install build
$ python scripts/build_wheels.py                  # the host's platform
$ python scripts/build_wheels.py darwin/amd64 linux/arm64 windows/amd64
$ python scripts/build_wheels.py all
```

For each GOOS/GOARCH target the script `go build`s both binaries with
`CGO_ENABLED=0` (so they are static) into `src/vuka/_bin/` (git-ignored),
builds the wheel with `python -m build --wheel`, checks its tag and
contents, and empties `src/vuka/_bin/` again. Wheels land in `dist/`.

**Tagging.** A hatchling build hook (`hatch_build.py`) tags the wheel:
when `src/vuka/_bin/` holds binaries it marks the wheel non-pure and tags
it `py3-none-<platform>` from `VUKA_WHEEL_PLATFORM`, which the script
sets per target (`macosx_12_0_arm64`, `macosx_12_0_x86_64`,
`manylinux_2_17_x86_64.manylinux2014_x86_64.musllinux_1_2_x86_64`, the
aarch64 equivalent, `win_amd64`). Without binaries the wheel is the pure
`py3-none-any` one. The sdist never carries binaries.

**Pinning.** The binaries' versions are pinned in `scripts/gopins/go.mod`,
a module that holds only the two as `tool` dependencies. The script builds
them from there, so every wheel of a commit carries the same engine and
compiler, built against one set of dependencies. To move the pins:

```console
$ cd scripts/gopins
$ go get -tool github.com/vuka-lang/web/v2/cmd/vuka-engine@v2.27.0   # or @main
$ go get -tool github.com/vuka-lang/vuka/cmd/vuka/v2@v2.27.0
$ go mod tidy
```

The `go` line of that `go.mod` is the Go version CI builds with.

**CI.** `.github/workflows/wheels.yml` (manual dispatch, `v*` tags, and
pull requests touching the build) builds one wheel per platform, installs
each into a fresh virtualenv on a runner of that platform, and runs the
test suite against it with no binary overrides — so the end-to-end tests
run on the bundled binaries, and the job fails if they are skipped. The
macOS x86_64 wheel is cross-compiled on the arm64 runner and tested under
Rosetta; the Windows wheel gets the smoke check (`scripts/smoke_wheel.py`)
and then serves a page for real and fetches it over the loopback TCP
transport (`scripts/serve_wheel.py`, run on every leg).
`.github/workflows/release.yml` runs it on a `v*` tag, builds and checks
the sdist beside the wheels, and publishes them to PyPI with Trusted
Publishing.
