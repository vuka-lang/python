# The same page, served by Go and by Python

One fixture — a counter page (events) and a feed page subscribed to a topic
(broadcasts) — served three ways and measured with one driver:

| target | what serves it | what runs the handlers |
|---|---|---|
| `go` | a vuka-lang/web app (`fixtures/go`): the pages as `.vuka.html` with Go headers | Go, in the app's process |
| `engine-stub` | `vuka-engine`, from the Python fixture's manifest | `driver/stubhost`: a Go host answering mount/event/info inline, one call at a time. A host that costs (almost) nothing |
| `python` | `vuka-engine`, started by the SDK (`python app.py`) | the v0 Python worker |

`go` against `engine-stub` is what the host engine costs over a native page:
the protocol round trip, and the host calls an operation makes. `engine-stub`
against `python` is what the Python host costs: the same engine, the same
manifest (the stub reads the one `fixtures/python/manifest.py` prints, which
is what `vuka.run()` sends), only the process answering the calls differs.

## The fixture

`fixtures/python/pages` is `examples/counter/pages`, copied unchanged;
`fixtures/go/pages` is the same markup with Go headers:

| page | state | events / topic |
|---|---|---|
| `/` Counter | `count`, `step` bound from `?step=` (default 5) | `add(n)`, `reset` |
| `/feed` Feed | `items`: the last 20 posts, newest first | subscribed to `feed`; one broadcast key for every feed page (`key=""` in Python, `BroadcastKey() "feed"` in Go), so a broadcast renders once per page state on all three targets |
| `/cached` CachedCounter | the counter, `cache=vuka.Cache(ttl="60s")` in Python (the engine keeps its mount, vuka-lang/web#202); a plain Go page in Go | as `/` |

The rendered markup is the same apart from the document head (the Go app
links its stylesheet and titles the page; 852 bytes against 802). The Go
feed's submit is `Say`, not `Post` (a page method named `Post` answers HTTP
POST); the bench doesn't use the form.

Each fixture serves `POST /publish?seq=N` on a second port, which publishes
`{"id": N, "text": "~SN~"}` on `feed` and answers once the publish call
returned (`app.Broadcast`, `vuka.publish`, the stub's `publish` request).
The driver finds `~SN~` in the frames a feed page receives.

## What is measured

`driver run` speaks to a fixture as the browser's runtime does: GET the page,
take its `data-vk-token`, dial `/_vuka/live`, join (`{"type":"join","v":2}`),
send events and match replies by `ref`. Nothing in it is random: client *i*
of *n* starts at *i/n* of the period, rates and durations are fixed, rows run
in a fixed order.

| row | what one measurement is |
|---|---|
| `event n=N @R/s` | N counter pages, each clicking +1 R times a second (open loop: a click goes at its time whether or not the last was answered, so falling behind shows as latency). Click → the reply with its ref, which carries the patch. 2s warm-up, 8s measured |
| `fanout m=M` | M feed pages; 30 publishes one at a time, each waited for on every page, 50ms apart. Publish request → the first page and the last page showing it; p50 and max over the 30 |
| `pubrate m=M` | the same pages; 500 publishes back to back (each request waits for the publish call). `pubs_s` is 500 over the time from the first request to the last page showing the last post; `accepted_s` how fast the publish calls returned; `frames_per_sub` the frames each page received (below 500: the engine merged broadcasts) |
| `http cached c=32` | as `http c=32`, GETting `/cached?step=5`; run just before it |
| `http c=32` | 32 connections GETting `/?step=5` for 5s after 1s of warm-up: requests a second, latency p50/p99. Last in each run: every GET parks a session until its join times out |

`m=1000` runs on `go` only: `vuka-engine` keeps web's default cap of 100 live
sockets per client address and has no flag to lift it, and the driver has
one address.

## Method

- Every target, 5 runs, targets interleaved within a run (go, engine-stub,
  python, go, …) so the machine's load drifts across all three alike; each
  run starts a fresh server. The table is the median of the 5 runs; "spread"
  is the range of the middle three runs over the median, for the row's first
  measure (RENDER_BENCH.md's definition).
- `GOMAXPROCS=4` for the Go fixture and for `vuka-engine` (both host
  targets), and `GOMAXPROCS=4` for the driver. The Python worker is one
  thread.
- Binaries from merged mains: `vuka-engine` and `vuka` `go install`ed
  `@main`; the Go fixture requires `web@main`/`ui@main` and is built by that
  `vuka`. Versions are in `results/2026-12-02-m1pro.meta.txt`.
- Loopback only; the driver, the server and other processes share the CPU.

### Machine

Apple M1 Pro (8 performance + 2 efficiency cores), 16 GB, macOS (Darwin
27.2.0), Go 1.27.3, Python 3.12.6; engine and fixture at web `1aa97d1`
(v2.26.1-0.20261202093555), ui v2.26.1-0.20261202091318. The machine was
shared with other agents' test suites: load average 9–20 on 10 cores during
every run. RENDER_BENCH re-ran rows until their spread was under 10%; on this
machine that was not reachable for several rows, and their spreads are
printed as measured. Read differences under ~20% as noise.

## Numbers

Median of 5 runs (`results/2026-12-02-m1pro.jsonl`). Latencies in ms.

### Events: click → patch

| row | go p50 / p99 | engine-stub p50 / p99 | python p50 / p99 | spread (go · stub · py) |
|---|---:|---:|---:|---:|
| n=50 @10/s (500 ev/s) | 0.23 / 1.98 | 0.29 / 9.59 | 0.37 / 4.20 | 15% · 7% · 7% |
| n=100 @20/s (2,000 ev/s) | 0.15 / 0.97 | 0.19 / 2.54 | 0.22 / 1.90 | 7% · 15% · 3% |
| n=100 @100/s (10,000 ev/s) | 0.08 / 1.63 | 0.16 / 4.02 | 0.16 / 3.43 | 16% · 32% · 18% |

Every click was answered on every target (0 errors, 0 lost).

### Broadcast fan-out: one publish, time to the last page

| row | go | engine-stub | python | spread (go · stub · py) |
|---|---:|---:|---:|---:|
| m=10: to last p50 / max | 0.56 / 3.50 | 0.98 / 3.27 | 1.62 / 6.07 | 18% · 12% · 13% |
| m=10: to first p50 | 0.49 | 0.73 | 1.24 | |
| m=100: to last p50 / max | 1.62 / 8.48 | 4.60 / 12.7 | 6.56 / 17.8 | 9% · 20% · 6% |
| m=100: to first p50 | 0.49 | 0.79 | 1.30 | |
| m=1000: to last p50 / max | 10.6 / 25.2 | — | — | 6% |

### Publishes a second, every page keeping up

| row | go | engine-stub | python | spread (go · stub · py) |
|---|---:|---:|---:|---:|
| m=10 | 6,007 | 2,166 | 1,102 | 1% · 17% · 16% |
| m=100 | 1,044 | 270 | 192 | 13% · 44% · 3% |
| m=1000 | 228 | — | — | 35% |
| m=100: publish calls accepted /s | 1,054 | 1,394 | 866 | |
| m=100: frames per page (of 530) | 170 | 6.2 | 6.2 | |

### HTTP render of the counter page, c=32

| | go | engine-stub | python |
|---|---:|---:|---:|
| requests/s | 50,505 | 35,529 | 19,958 |
| p50 / p99 | 0.43 / 3.45 | 0.73 / 3.52 | 1.47 / 4.61 |
| spread | 13% | 13% | 6% |

### HTTP render of a cached page, c=32 (vuka-lang/web#202)

`/cached` is the counter again, declared
`@vuka.live(cache=vuka.Cache(ttl="60s"))`: the engine keeps its mount and
serves every later GET of `/cached?step=5` with no host call (the Go
fixture's `/cached` is a plain Go page, rendered as `/` is). The row runs
just before the uncached one, which keeps its place last in each run.
Median of 5 runs (`results/2026-12-03-m1pro-cache.jsonl`), engine at web
`feat/page-cache-202` (5e3ad0c), ui `v2.26.1-0.20261203115319-d7cd543de5d4`;
load average 13–20 throughout.

| | go | engine-stub | python |
|---|---:|---:|---:|
| uncached `/`: requests/s | 54,852 | 31,111 | 19,866 |
| uncached `/`: p50 / p99 | 0.42 / 3.12 | 0.82 / 5.03 | 1.31 / 6.89 |
| cached `/cached`: requests/s | 53,342 | 51,827 | 45,815 |
| cached `/cached`: p50 / p99 | 0.43 / 2.89 | 0.43 / 2.89 | 0.48 / 3.45 |
| spread (cached) | 38% | 32% | 13% |

Cached, the Python target serves 86% of the Go page's requests (2.3× its
uncached rate) and the stub 97%: what is left is the engine's own render
of the page per request, which a cached load still does (its live token,
CSRF token and flash messages are per request). The host calls confirm
it: a Python run's ~100,000–145,000 mounts
(`results/2026-12-03-m1pro-cache.hostcalls.txt`) are the uncached row's
GETs; the cached row's ~250,000 GETs add one mount, and their parked
sessions expire with no unmount sent. The Go column's spread is the
shared machine's (load 13–20), not the cache.

### Engine-run reads: a list page over SQLite (vuka-lang/web#203)

`fixtures/python-reads`: one Python app, a SQLite file of 1,000 orders
(seeded at start, WAL), and the same list page twice — 50 rows of
`status = 'open'`, the same 3,090-byte markup:

| page | how its rows are read |
|---|---|
| `/orders-host` (before) | the app's `mount(self, db: vuka.Db)` runs the query: every GET is a mount call to the Python worker |
| `/orders-read` (after) | `orders: list[dict] = vuka.query("… where status = :status order by id limit 50")`, no `mount`: the engine runs the query on its own pool and calls the app for nothing |

`./reads.sh` (`driver http`): 5 runs, a fresh server each, the two rows'
order alternating run to run, each row as `http c=32` (32 connections,
1s warm-up, 5s measured); `MAX_LOAD=14`, `GOMAXPROCS=4` for the engine and
the driver. Median of 5 (`results/2026-12-03-m1pro-reads.jsonl`), engine at
web `feat/engine-reads` (d895b8d), ui `v2.26.1-0.20261203145515-f57d1611fac5`;
load average 13–17 throughout.

| | before: `/orders-host` | after: `/orders-read` |
|---|---:|---:|
| requests/s | 1,248 | 6,404 |
| p50 / p99 ms | 20.2 / 65.9 | 4.06 / 17.4 |
| spread | 18% | 16% |
| host calls per run | 6,100–9,100 mounts | 0 |

5.1× the requests at a fifth of the latency: the after row is the engine's
query (one read-only transaction, 50 rows) and its render, with the Python
worker idle (`results/2026-12-03-m1pro-reads.hostcalls.txt`: every mount
counted is the before row's). An earlier 5-run pass at load 10–30 gave
the same ratio (652 against 3,791 requests/s, spread up to 95%); on this
shared machine read the absolute numbers loosely, the ratio less so.

### Engine-run writes: an archive-row event over SQLite (vuka-lang/web#251)

`fixtures/python-writes`: the reads fixture's database and list page, and
the same archive-a-row event twice — `update orders set total = total + 1
where id = :id`, then the list query again, so the reply renders the new
rows (the bump keeps the row set stable run after run):

| page | how the event is handled |
|---|---|
| `/orders-host` (before) | `def archive(self, id, db: vuka.Db)` runs the UPDATE and `self.reread("orders")`: every click is an event call to the Python worker |
| `/orders-write` (after) | `archive = vuka.exec("…where id = :id", params={"id": vuka.From.arg(0)}, reread="orders")`: the engine runs the statement and the reread in one transaction, calling the app for nothing |

`./writes.sh` (`driver event`): 5 runs, a fresh server each, the two rows'
order alternating, each row 32 live pages clicking at 50/s each (1,600
events a second, `driver`'s open loop: latency shows a server falling
behind; 2s warm-up, 8s measured). Median of 5
(`results/2026-12-06-m1pro-writes.jsonl`), engine at web
`feat/engine-writes` (64baaa5), ui `v2.28.1-0.20261206081507-0e56a76f43bb`;
an unrelated benchmark loaded the machine (load average 13–24) throughout.

| | before: `/orders-host` | after: `/orders-write` |
|---|---:|---:|
| events/s (the open loop's rate) | 1,600 | 1,600 |
| p50 / p99 ms | 0.84 / 50.8 | 0.37 / 0.86 |
| host calls per run | ~16,000 events, 2.8–6.5 s of worker time | 0 |

Both rows hold the rate; the difference is the tail and the worker. The
before row's p99 swings 1.4–1,570 ms run to run (the Python worker
contending with the loaded machine); the after row's p99 stays under a
millisecond in every run, with the worker idle
(`results/2026-12-06-m1pro-writes.hostcalls.txt`: every event counted is
the before row's). Half the p50, a steady tail, and the per-click Python
cost gone — that is the win; the database itself is the same SQLite file
either way. Pushed to saturation (64 pages at 100/s) both rows serialize
on SQLite's one writer and neither sustains the rate: engine-run writes
remove the host call, not the database's write lock.

### Where the Python host's time goes

The Python fixture times its worker's calls (`app.py` wraps
`Worker.handle`: building the instance, the handler, dumping the state; not
the protocol's framing, JSON or socket). Per run, median
(`results/2026-12-02-m1pro.hostcalls.txt`):

| call | calls | worker time | per call |
|---|---:|---:|---:|
| mount | ~124,000 (one per GET and per join) | 0.55 s | 4.4 µs |
| event | 125,000 | 1.11 s | 8.9 µs |
| info | 58,300 | 1.02 s | 17.5 µs |

58,300 info calls per run is exactly Σ subscribers × publishes
(10 × 530 + 100 × 530): one host call per subscribed session per publish,
on both host targets, although the render is shared.

## What matched and what didn't

**Matched: event round trips.** At 500, 2,000 and 10,000 events a second
the click → patch p50 is within 0.15 ms across all three targets
(0.08–0.37 ms) and every p99 is single-digit ms; no target fell behind. The
engine's half of an event (session, render, diff, the socket) costs what a
Go page's does, and one round trip to a host, Go or Python, adds tenths of a
millisecond at these rates. The bench does not find where the single Python
worker saturates on events: in a smoke run at a load of ~13 the 10,000/s row
reached p50 5 ms / p99 194 ms on `python` only, in the counted runs it did
not; it is close.

**Matched in shape: frames.** Both host targets merge back-to-back
broadcasts into the same frames (6.2 frames per page for 530 publishes) and
send the same 802-byte page; the engine's delivery is the same whichever
host answers.

**Didn't: broadcast fan-out, and it isn't Python.** The gap opens between
`go` and `engine-stub` — a host that does no work: to the last of 100 pages
1.6 ms against 4.6 ms, 1,044 publishes a second against 270. A broadcast
costs a host page one `info` call per subscribed session (vuka-lang/web#159),
so with 100 pages a publish is 100 protocol round trips, serialized through
one host connection, where the Go page runs 100 in-process `Update`s and
shares one render. Python adds to that (6.6 ms, 192/s: 17.5 µs of worker
time per info call plus the protocol), but the larger share is the per-session
call itself. #159 — one info call per broadcast group, its state applied to
every member — is the fix this bench exists to measure; with it the m=100
rows should approach the m=10 rows' host cost.

**Didn't: HTTP render.** Every GET mounts, and a host page's mount is a host
call: `engine-stub` serves 70% of `go`'s requests, `python` 40%. The Python
worker spent ~9% of the wall time in handlers (4.4 µs a mount at ~20,000/s);
the rest of the gap to `engine-stub` is the v0 host's plumbing — one worker
thread taking every call in arrival order, JSON and framing in Python, the
GIL (vuka-lang/python#8: a pool, with per-session ordering). "Only handler
execution differs" is not what this measures: the handlers are a small part
of the Python host's cost; the single-threaded protocol loop is most of it.

## Caveats

- **The Python worker is single-threaded v0** (vuka-lang/python#8): every
  mount, event and info of every session runs on one thread in arrival
  order. The HTTP and pubrate rows are bounded by it; the event rows are
  not, yet.
- **Broadcasts cost one info call per session** (vuka-lang/web#159), on
  both host targets: the fan-out and pubrate rows measure that, not the
  engine's shared render.
- The engine caps live sockets at 100 per client address, so the host
  targets stop at m=100 and n=100.
- The `http` row measures a page whose first render mounts. The `http
  cached` row is a page whose GET needs no host call (the engine's page
  cache): the engine's render alone.
- Shared machine, loopback, driver on the same cores: absolute numbers are
  this machine's on this day; compare columns within a row.

## Running it

```sh
cd bench
make bench                     # 5 runs of every target, then the table
make bench RUNS=1 TARGETS=python
make table                     # the table of the latest results
```

`run.sh` installs `vuka-engine` and `vuka` `@main` into `build/gobin` unless
`VUKA_ENGINE_BIN` and `VUKA_BIN` are set, builds the Go fixture (`vuka
build`), the driver and the stub host, prints the manifest with the repo's
venv (`../.venv/bin/python`, or `PYTHON`; `pip install -e .` first), then runs.
Its settings are at its top: `RUNS`, `SERVER_PROCS`, `DRIVER_PROCS`, `PORT`
(18310; +1 for the publish endpoint), `MAX_LOAD` (wait for the load average
to fall below it before each run), `DRIVER_ARGS` (`./build/driver run -h`:
durations, publish counts, concurrency). Results land in `out/`: the rows
(`results-*.jsonl`), the versions (`meta-*.txt`), each server's log and the
Python host's call counts (`hostcalls-*.txt`).

`./reads.sh` runs the engine-run reads rows alone (same settings;
`RUNS=1 ./reads.sh` for a quick look).

A quick check that the harness works, ~2 minutes:

```sh
RUNS=1 DRIVER_ARGS="-http-for 2s -event-for 3s -event-warmup 1s -fanout-publishes 10 -pubrate-publishes 200" ./run.sh
```

The Go modules under `bench/` (`fixtures/go`, `driver`) are their own; update
them with `GOWORK=off GOFLAGS=-mod=mod GOPROXY=direct GOSUMDB=off go get
github.com/vuka-lang/web/v2@main`.

## Parity with full vuka (`parity.sh`)

The twin of vuka's `embed/parity_bench_test.go`: the same cases, played
through the real engine and socket by one client at a time, against a Go
fixture (full vuka, the table's rows guarded on the cells' version as the
compiler writes a loop reading only tracked state) and against Python. The
bar is every row within 10% of full vuka (ratio at most 1.10).

```console
$ VUKA_ENGINE_BIN=… VUKA_BIN=… ./parity.sh          # RUNS=5, medians and ratios
```

| row | what it is |
|---|---|
| `counter click` | click → reply, p50/p95, and the reply's bytes |
| `table title` | the 1000-row table's title changing (the guarded case) |
| `table cell` | one cell changing |
| `table join` | the page's HTML bytes, the join's render bytes and time |
| `memory counter`, `memory table` | resident bytes a joined page adds (100 pages), over the server's whole process tree: the engine and, for Python, the worker |
| `memory shared` | the same for a page whose nav (40 links) and props are the same on every page: full vuka's fields point at one Go value, Python's state is JSON the engine holds per session |
| `fanout m=100` | a broadcast to 100 pages: first and last page |

Baseline before the instance cache and change tracking (2026-12-08, vuka
main a1567b99, Python 3.12, medians of 5 runs on an M1 Pro whose load
average was above 100 from other work, so absolute times are inflated and
ratios are what to read):

| row | metric | full vuka | Python | Python / full |
|---|---|---:|---:|---:|
| counter click | p50 µs | 154.5 | 544.6 | 3.52 |
| counter click | p95 µs | 455.4 | 2758.3 | 6.06 |
| counter click | patch bytes | 85 | 73 | 0.86 |
| table title | p50 µs | 255.0 | 13721.8 | 53.80 |
| table title | p95 µs | 2044.4 | 50020.4 | 24.47 |
| table cell | p50 µs | 19255.2 | 13650.5 | 0.71 |
| table cell | p95 µs | 57084.5 | 45466.2 | 0.80 |
| table cell | patch bytes | 111 | 99 | 0.89 |
| table join | HTML bytes | 182041 | 163211 | 0.90 |
| table join | render bytes | 158043 | 134266 | 0.85 |
| table join | ms | 14.9 | 13.4 | 0.90 |
| memory counter | bytes per page | 1311 | 2130 | 1.62 |
| memory table | bytes per page | 616694 | 805929 | 1.31 |
| fanout m=100 | to first page p50 ms | 1.5 | 4.8 | 3.22 |
| fanout m=100 | to last page p50 ms | 3.6 | 10.7 | 3.00 |
| fanout m=100 | to last page max ms | 19.3 | 30.2 | 1.57 |

Outside the bar today: the counter click (the protocol round trip to the
worker, 3.5x), the title change (Python renders every row again where full
vuka keeps the guarded frame, 54x), memory per page and the broadcast
fan-out (every page gets its own `info` call). Patch bytes are equal to
within a few bytes (the Python page patches fewer: the fixtures' markup
differs in the handler attributes) and the join is smaller. Not covered
yet: the shared-nav-and-props memory scenario.

Every row records the machine's one-minute load average (`load1`) and the
run prints its median and maximum: timings taken under load are not valid,
so a baseline is rerun on a quiet machine before it is quoted.

The shared-nav-and-props scenario, one run at load average 28 (so only the
byte counts mean anything; they are not timings): a page holds 491 bytes in
full vuka, whose fields share one value, and 38,175 in Python, 78 times,
because the engine holds each session's JSON copy of the nav and props. The
engine-side interning of identical state (W5) is what closes it.
