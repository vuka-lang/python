# How It Works

[[toc]]

An app has two processes working together: the **engine**, a compiled
program the package starts, and **your Python process**, which holds your
code. This page explains how the work is divided between them, what
happens on a click, and how your handlers are scheduled, so you can tell
what a line of your code costs and where it runs.

## Two processes, one app

`vuka.run()` does three things. It loads your app: every page's Python
runs, every markup compiles to a template the engine can render, and the
result is a **manifest** describing the pages, their fields, events,
routes, caches, guards and settings. It starts the engine, handing it the
manifest and a unix socket back to your process. Then it waits for the
engine's calls.

From then on the engine is the server. Browsers talk only to it: page
loads, live sockets, endpoint requests, uploads, static files. It calls
your process when, and only when, it needs an answer that only your code
can give:

| the engine calls your process for | when |
|---|---|
| `mount` | a page opens and needs its initial state |
| an event | the visitor clicked, submitted, typed into a bound field your page reacts to |
| `info` | a broadcast reached a page subscribed to its topic |
| `update` | the visitor moved to another URL of the same page |
| a load | a deferred field group needs its data |
| an endpoint | a request to one of your `@vuka.get`/`@vuka.post` routes |
| a guard, a context processor, the user loader | a page or request needs them |
| a cron | a scheduled tick |
| a job | a queued run is due ([Background Jobs](/guide/jobs)) |

Everything else happens in the engine without a call: rendering, diffing,
patching the browser, holding state, sessions and sign-ins, validation of
forms and URL parameters, permission gates, broadcasts' fan-out, the page
cache and the shared cache, database reads declared with `vuka.query`,
and the browser-side behaviour of signals and JS commands.

## A click, step by step

Take the counter from the [home page](/), with `count` at 3:

1. The browser's runtime sends `add(1)` over the page's live socket.
2. The engine finds the page's session and its state, `{"count": 3, "step": 5}`.
3. It calls your process: event `add`, arguments `[1]`, that state.
4. Your process builds a fresh `Counter` with `count = 3` and `step = 5`,
   runs `add(self, n=1)`, and sends back the fields: `{"count": 4, "step": 5}`.
5. The engine stores the new state, renders the page, compares it with
   what the browser has, and sends only the text that changed: the `4`.

Your process held nothing between steps 3 and 4 and holds nothing after.
That is why a handler is an ordinary method: there is no session object to
look up, no state to save, nothing to clean up. It is also why the state
is safe: it lives in the engine, so a Python worker process that dies
takes no page's state with it, and a page's next event simply runs on
another.

## How calls run

Each call builds an instance from the state the engine sends, runs your
method, and returns the instance's fields as the new state. Fields whose
names start with `_` are not state; anything you want between calls must
be a field (or live in a database, the [shared cache](/guide/performance#the-shared-cache),
or a [service](/guide/services)).

When a handler raises, the call fails and the page keeps its previous
state: nothing your method assigned before raising is kept. The traceback
goes to your terminal; the page sees the exception's text in development
and `internal error` otherwise. [Errors and Debugging](/guide/errors) has
the details.

## Worker threads

Calls run on a pool of up to `workers` threads, by default
`min(8, os.cpu_count())`, set with `vuka.run(workers=N)`, `VUKA_WORKERS`
or `[server] workers`.

- **One page's calls are ordered.** The calls of one live page never run
  at the same time and run in the order they arrived, so an event always
  sees the state the previous call left. Calls of different pages run side
  by side. The one exception is a [deferred](/guide/deferred) group's
  load, which runs beside its page's events.
- **Threads wake when calls wait.** One thread takes every call while
  calls finish promptly. When calls are queued and none has finished for
  half a millisecond (the running ones are waiting on a database, an HTTP
  call, a lock), another thread wakes, up to `workers`. Handlers that wait
  on I/O overlap; handlers that only compute stay on one thread, where
  they run fastest.
- **When to raise it.** `workers` is how many I/O-bound calls can wait at
  once before the rest queue. Raise it for handlers that wait on slow
  services under concurrent load. `workers=1` runs every call on one
  thread, in arrival order.
- **Module-level state needs a lock.** Two pages' handlers may run at the
  same time, so a global list, a counter or a client that isn't
  thread-safe needs a `threading.Lock` (or `workers=1`). The page's own
  fields are per call and need nothing.
- **Threads overlap waiting, not computing.** For handlers that compute,
  use a free-threaded Python (3.13t and later) or
  [several processes](/guide/performance#processes).

`vuka.publish` from a handler is sent without waiting for the engine's
reply, so a handler publishing to its own topic can't deadlock whatever
the pool's size; from any other thread it waits for the reply.

## Async handlers

Any function you hand to vuka may be an `async def`: `mount`, `update`,
`info`, events, loaders, endpoints, guards, providers, crons and context
processors. There is no mode to switch; each function runs as what it is.

<!-- docs:context
class WeatherApi:
    async def current(self, city: str) -> float:
        return 21.5


@vuka.provide
def weather_api() -> WeatherApi:
    return WeatherApi()
-->

```vuka-html
<script lang="python">
import vuka


@vuka.live("/weather/{city}")
class Weather(vuka.Live):
    city: vuka.Url[str] = ""
    temp: float = 0.0

    async def mount(self, api: WeatherApi):
        self.temp = await api.current(self.city)

    async def refresh(self, api: WeatherApi):
        self.temp = await api.current(self.city)
</script>

<main>
  <h1>{city}: {temp}°</h1>
  <button onClick={refresh}>Refresh</button>
</main>
```

- **One event loop.** Async functions run on a single asyncio loop with a
  thread of its own, started the first time something async runs. The
  synchronous part of a call (finding the page, building the instance)
  runs on a worker thread; then the coroutine goes to the loop and the
  thread goes back to the pool. **An awaiting call holds no thread**: a
  thousand pages waiting on the network are a thousand coroutines, with
  `workers=1` as with 8.
- **Ordering is unchanged.** A page's calls still run one at a time in
  arrival order, whatever mix of plain and async they are.
- **Never block inside `async def`.** The loop is shared: `time.sleep`, a
  blocking database driver or HTTP client, or heavy computation inside a
  coroutine stalls every other async call. Put blocking work in plain
  `def` handlers, where the thread pool absorbs it, or await an async
  library instead.

## Broadcasts

`vuka.publish(topic, data)` sends a message to every page subscribed to
`topic`, from anywhere in your process: a handler, a thread, a cron. The
engine delivers it: each subscribed page's `info(self, topic, data)` runs,
then the page re-renders and the engine patches every browser showing it.
Pages that declare the same broadcast `key` share one render.

The engine calls `info` once per subscribed page, so a publish to a topic
with a thousand open pages is a thousand calls to your process. Keep
`info` cheap, and leave it out of pages that don't need to react: a page
without `info` ignores broadcasts. [Pages and Live State](/guide/pages#broadcasts)
covers topics and keys.

## The protocol

The engine and your process speak a small JSON protocol over a unix
socket: the manifest at startup, then calls and their results. You never
see it, but it explains a few rules you will meet:

- **Values cross as JSON.** Fields, event arguments, broadcast data and
  session values must be JSON (strings, numbers, booleans, `None`, lists
  and dicts with string keys). An event's arguments are converted to
  its parameters' annotations, a dataclass included.
- **Everything is declared at startup.** Routes, fields, events, guards,
  caches and settings are in the manifest, which is why so many mistakes
  are startup errors with a `file:line` rather than surprises in
  production.
- **The engine restarts on its own.** If it exits unexpectedly, your
  process starts it again after 0.5s, 1s and 2s, and gives up (exit
  status 1) after three failures in a row.

The design is written up in the vuka repository's
[host engine RFC](https://github.com/vuka-lang/vuka/blob/main/docs/design/host-engine.md).
