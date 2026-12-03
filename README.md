# vuka for Python

Live pages from Python, served by a Go engine. A page is one
`.vuka.html` file: a Python class holding the page's state and event
handlers, then the markup. You run `python app.py` and the engine — a
compiled binary the wheel ships, no Go toolchain needed — owns
everything that has to be fast, while your Python runs only your
handlers.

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
vuka: serving counter on http://localhost:8080 (2 pages)
```

Open the page, click: the click goes over the page's live socket to the
engine, the engine calls `add(1)` in your process with the page's current
state, and patches the page with the new count. The design is the host
engine RFC, vuka-lang/vuka `docs/design/host-engine.md`.

## Installation

The SDK runs two Go binaries: the engine (`vuka-engine`, from
vuka-lang/web) and the compiler (`vuka`, from vuka-lang/vuka, with the
`ir` command). The platform wheels bundle both, so installing the wheel is
the whole setup:

```console
$ pip install vuka
```

**Platform notes.**

- Wheels: macOS (arm64, x86_64; macOS 12 or newer), Linux (x86_64,
  arm64; glibc and musl) and Windows (amd64). Python 3.11 or newer.
- **Windows:** the wheel installs and compiles pages, but `vuka.run()`
  doesn't serve there yet: the SDK reaches the engine over a unix socket,
  which CPython doesn't offer on Windows.
- **Anywhere else** pip installs the sdist, which carries no binaries:
  `vuka.run()` then stops with a message naming the wheels and the
  `go install` commands below.

Without a platform wheel (the sdist, a source checkout, `pip install -e .`,
another platform), `go install` both binaries; the SDK finds them on
`PATH`, else in `$GOBIN` / `$GOPATH/bin` / `~/go/bin`:

```console
$ go install github.com/vuka-lang/web/v2/cmd/vuka-engine@main
$ go install github.com/vuka-lang/vuka/cmd/vuka/v2@main
```

Each binary is looked up in this order: `VUKA_ENGINE_BIN` / `VUKA_BIN`,
then the wheel's own copy, then `PATH`, then the Go bin dirs.

## Pages

`vuka.run()` loads every `pages/**/*.vuka.html` beside the script.

- The file's **first element** is `<script lang="python"> … </script>`;
  at most one. A `<script>` without `lang="python"` is a browser script
  and belongs in the markup.
- The header runs as a real module under the page file's own name, with
  its lines where they are in the file: tracebacks, `inspect` and editors
  point into the `.vuka.html`.
- The **markup** after it is vuka's template language, compiled with the
  vuka compiler to the template IR the engine renders. Compile errors
  report the page's own `file:line:col`.
- The **route** is the page's folder route: `pages/index.vuka.html` is
  `/`, `pages/rooms/view.vuka.html` is `/rooms/view`,
  `pages/rooms/index.vuka.html` is `/rooms`. `@vuka.live("/x")` sets it
  explicitly; path parameters are `{name}` (`@vuka.live("/rooms/{room}")`).

## The surface

```python
@vuka.live(path=None, *, key=None, subscribe=None, layout=…, guards=(), cache=None, load=None)
class Page(vuka.Live):
    count: int = 0                 # server state
    room: vuka.Url[str] = "lobby"  # server state bound from the URL
    items: vuka.Stream[Item]       # rows the page keeps (see Streams)
    online: vuka.Presence("lobby") # a topic's members (see Presence)

    q: vuka.Bind[str] = vuka.Bind(debounce=300)  # server state inputs write: bind:value={q}

    def mount(self): ...           # optional: after the fields are bound
    def on_change(self, changed): ...  # optional: after a bound field's write
    def update(self): ...          # optional: the URL changed, the page kept
    def info(self, topic, data): ...   # optional: a broadcast arrived
    def presence_diff(self, topic, joins, leaves): ...  # optional (see Presence)
    def add(self, n: int): ...     # an event: a public method

    orders: list[dict] = vuka.query("select … where status = :room")  # read by the engine (Engine-run reads)

    rows: vuka.Deferred[list] = []     # loaded after the page renders (Deferred loading)
    @vuka.loads("rows")                # the group's loader: never an event
    async def load_rows(self): ...

@vuka.guard                        # a check before a page mounts
def signed_in(ctx): ...            # None/True, vuka.Redirect(url), vuka.Refuse(code, msg)

@vuka.cron("*/10 * * * *")         # run on a schedule, by the engine (see Crons)
def sweep(sessions: Sessions): ...

signup: vuka.Form[Signup]          # a form: a dataclass of vuka.field(...)s (see Forms)
raise vuka.Invalid(email="taken")  # a form's field errors, from its submit handler
vuka.publish(topic, data)          # broadcast, from anywhere
vuka.stream(rows(), content_type="text/csv")  # an endpoint's body as it is produced (see Streamed responses)
@vuka.raw("/hooks/")               # every request under a prefix, answered whole (see raw prefixes)
def hooks(req: vuka.RawRequest): ...
vuka.cache.purge("products")       # drop cached pages and responses by tag (see The page cache)
vuka.cache.remember("fx", fetch, ttl="5m")  # a value every worker shares (see The shared cache)
vuka.run()                         # serve the app

@vuka.provide                      # a service, injected by annotation (see Services)
def billing(db: Database) -> Billing: ...

Pay = vuka.config.section("pay", PayConfig)   # vuka.toml's [pay] (see Settings)
vuka.config.get("feature.beta", False)        # one key
```

**Fields.** A plain annotated field is server state: it is in the state
object the engine keeps, and handlers change it by assigning to `self`.
Its kind comes from the annotation: `str` → string, `int` → int, `float`
→ float, `bool` → bool, anything else (`list`, `dict`, a dataclass, …) →
any. `Optional[T]` is `T`'s kind, null allowed. Defaults are copied per
call, so `items: list = []` is safe. Fields starting with `_` are not
state.

**`vuka.Url[T]`** binds a field from the page's URL — a path parameter of
the field's name, else a query parameter — before `mount`; a parameter
absent from the URL leaves the default. `vuka.Url("other")[T]` binds the
parameter `other`. `T` is `str`, `int`, `float` or `bool`. A bad path
parameter is a 404 and a bad query parameter a 422, both from the engine
without calling Python.

**`vuka.State[T]`** is a browser signal: state the browser keeps, as a
Go page's `ui.State[T]` is. It renders with its default, and from then on
it is the browser's: the markup reads it in text and attributes, which
follow it as it changes, and writes it in an on… attribute — with no
round trip to Python.

```html
<script lang="python">
import vuka


@vuka.live()
class Panel(vuka.Live):
    count: int = 0
    open: vuka.State[bool] = False

    def inc(self):
        self.count += 1
</script>

<main>
  <button aria-expanded={open} onClick={open = !open}>menu</button>
  <section hidden={!open}>
    <p>{count}</p>
    <button onClick={inc}>+1</button>
  </section>
</main>
```

A signal is read in a hole (`{open}`, `{n + 1}`) or an attribute
(`hidden={!open}`, `title="Hi {name}"`), with `!`, `-`, `&&`, `||`,
comparisons, `+`, `-` and `len`; written with `x = !x`, `x = "value"`
(a literal or a state path), `n++` and `n--`, or `ui.JS.Set(tab, "env")`
— alone, or before an event: `onClick={open = false; save()}`. It is
never in the state a handler sees: reading or writing `self.open` raises.
Where the server decides what renders — an `if`, a loop, an event's
argument — a signal can't be read; the compiler says so (E0377). Its
default is its initial value in the browser, so it is JSON. A server
patch renders the initial value again, and the browser's value wins.

**JS command chains** run in the browser too: an on… attribute holding
`ui.JS…` commands — `Show`, `Hide`, `Toggle`, `AddClass`, `ToggleClass`,
`SetAttr`, `Focus`, `If(…)`, `Debounce`, … — and `Push(event, args…)`
for an event of the page, exactly as on a Go page:
`onClick={ui.JS.ToggleClass(ui.Ref("menu"), "open")}` with
`<ul ref="menu">`. Targets, texts and durations are literals; a chain
step that needs a Go value is a compile error naming it (E0376).

**Events** are the class's public methods — every method not starting
with `_`, except the lifecycle names `mount`, `update`, `info`, `key`,
`subscribe`, `unmount`, `track`, `untrack` and `presence_diff`. The markup binds them by name: `onClick={add(1)}`,

**`vuka.Bind[T]`** is a field the page's inputs write: `<input
bind:value={q}/>` (also a `<select>` or a `<textarea>`) shows its value
and sets it to what is typed, after the field's debounce —
`vuka.Bind(debounce=300)` as the default waits 300ms after the last
keystroke and starts the field at its type's zero value
(`vuka.Bind("all", debounce=300)` starts it at `"all"`); a plain default
binds with no wait. The engine applies the write to the page's state and
re-renders, **calling no Python**. A page that must react — filter a list
as a search box changes — defines `on_change(self, changed)`, which runs
once per write with the write applied, `changed` the names of the fields
it changed; it may take services and `vuka.Context` as any handler does,
and be an `async def`. A bound field may be URL state as well:
`q: vuka.Bind[vuka.Url[str]] = ""`. In the markup the field is named
bare (`bind:value={q}`), and `bind:value.debounce.500ms={q}` or
`.throttle.1s` paces one input otherwise. See `examples/search`.

**Events** are the class's public methods — every method not starting
with `_`, except the lifecycle names `mount`, `update`, `info`,
`on_change`, `key`, `subscribe` and `unmount`. The markup binds them by name: `onClick={add(1)}`,
`onClick={reset}`, `<form onSubmit={save}>`. Arguments are converted to
the parameters' annotations (`int`, `float`, `str`, `bool`, `list[T]`,
`dict[str, T]`, a dataclass). An argument may read the element the event
is on, in the browser as the event fires: `onInput={search(this.value)}`,
`onChange={ship(o.id, this.checked)}`, `onClick={pick(this.dataId)}` (an
attribute, its dashed name in camelCase). A form's submit arrives as one object of
its fields, so `def save(self, form: Post)` with `@dataclass class Post:
text: str` works. An argument that doesn't convert is the event's error;
the page keeps its state.

**`mount(self)`** runs when a page is opened, after the fields are set
from their defaults and the URL. It may call `self.subscribe(topic, …)`
to subscribe to computed topics.

**`update(self)`** runs when the browser moves to another URL of the
page's route (`/rooms/a` → `/rooms/b`, or another query): the page is
kept, its state as it was with the `Url` fields bound again from the new
URL, and `update` adjusts the rest. Without it the state passes through
as bound. (An engine predating the update call mounts the page afresh
instead.)

**`subscribe=`** declares the page's topics: a string, or a tuple of
them, each possibly a template over the page's fields
(`subscribe="room:{room}"`), checked at startup. Templates are expanded at
mount and again after every call: when the expansion changes — a URL
update moving `room`, a handler assigning it — the page resubscribes, its
old topics left. Topics a call names with `self.subscribe` (in `mount`,
`update`, an event or `info`) join the templates'; a page resubscribing
keeps only those the call names, so name computed topics again in
`update` or the handler that changes them.

**`info(self, topic, data)`** runs when a subscribed topic gets a
`vuka.publish`; the page then re-renders. A class without `info` ignores
broadcasts.

**`key=`** is a constant broadcast key: pages with the same key (and the
same URL) may share one render of a broadcast. Without a key a page never
shares. Pages with query-bound `Url` fields never share (the engine's
rule, as for Go pages).

**`vuka.publish(topic, data)`** broadcasts from anywhere in the process —
a handler, a thread, a timer. `data` is any JSON value. It waits (up to
`timeout`, 10s) for the engine to be serving, so a thread started before
`vuka.run()` works.

## Services

Pages get their services (a database pool, an API client, a billing
service) by dependency injection: a **provider** is a function whose return
annotation names the type it provides, and a handler asks for one by
annotating a parameter with that type.

```python
# services.py
import os

import vuka


@vuka.provide
def database() -> Database:
    return Database.connect(os.environ["DATABASE_URL"])


@vuka.provide                      # providers depend on providers, by annotation
def billing(db: Database) -> Billing:
    return Billing(db)
```

```python
@vuka.live("/invoices")
class Invoices(vuka.Live):
    def mount(self, ctx: vuka.Context, billing: Billing): ...
    def pay(self, id: int, billing: Billing): ...   # id from the page, billing injected
```

**The rule:** a parameter of `mount`, `update`, `info` or an event whose
annotation is a provided type or `vuka.Context` is injected; every other
parameter is the page's argument, mapped in order and converted as before
(`info(self, topic, data)` keeps its two). Injected parameters can go
anywhere in the signature, keyword-only ones included. A dataclass is
injected when a provider gives it, else it is a page argument (a form). A
provider's parameters are all dependencies.

**Scopes:**

| scope | one value per | may depend on | teardown (`yield` providers) |
|---|---|---|---|
| `"singleton"` (default) | process, built on first use | singletons | at shutdown, last built first |
| `"worker"` | worker thread | singletons, worker values | at shutdown, last built first |
| `"call"` | `mount` / event / `info` / `update` call | anything, `vuka.Context` | when the call ends, last built first |

`@vuka.provide(eager=True)` builds a singleton at startup even if nothing
asks for it (a pool that should fail fast, a warm cache). A provider that
`yield`s its value gets its teardown: the code after `yield` runs at the
end of its scope; a call that raises throws its exception in at the
`yield`, so `try: yield session; session.commit() except: session.rollback();
raise` works. Annotate a generator provider with the value's type or
`Iterator[T]`.

**Singletons are shared by every worker thread**, so a singleton must be
safe to use from several threads at once (a connection pool is; a single
connection usually isn't — make that `scope="worker"` or `scope="call"`).
Construction itself is safe: each singleton is built once — the first
asker builds it, any other waits for that build (no lock is held while a
constructor runs).

**Async providers.** A provider may be an `async def`, or an async
generator (`yield` once, annotated with the value's type or
`AsyncIterator[T]`) for teardown:

```python
@vuka.provide
async def database() -> AsyncIterator[Database]:
    db = await Database.connect(os.environ["DATABASE_URL"])
    yield db
    await db.close()
```

It is built, and torn down, on the event loop (see Async handlers below),
in the one reverse construction order with the plain providers. An
`async def` handler awaits its services; a plain handler may use an async
singleton or `scope="worker"` value too — its worker waits for the loop to
build it, once. A plain handler depending on an async `scope="call"`
provider (directly or through other call-scoped providers) is a startup
error: its worker would wait on the loop on every call. Make that handler
`async def`, or that provider a plain `def`.

**`vuka.Context`** describes the call being served: `session` (the live
session id), `url` and `params` (the page's URL and path parameters, as the
engine sent them for the call; absent ones are `None` / empty), `call`
(`"mount"`, `"event"`, `"info"` or `"update"`), `event` (the event's name on
an event call), `dev`, `visitor` (the browser the call is for and its
session, see [Sessions](#sessions)) and `user` (`ctx.visitor.user`: the
signed-in identity, `None` until the engine signs users in for host
apps). Handlers and call-scoped providers may take it.

**Startup checks** — part of the compile step, each with its `file:line`
and a did-you-mean: a handler or provider parameter annotated with a type
no provider gives (cited at the page's line), a dependency cycle (named as
the chain), two providers of one type, a provider without a return
annotation or with `*args`, a longer-lived provider depending on a
shorter-lived one, `vuka.Context` in a singleton or worker provider, and a
plain handler needing an async call-scoped provider.

**`vuka.override(Type, value_or_factory)`** replaces a provided type in
tests, as a context manager or a decorator:

```python
with vuka.override(Billing, FakeBilling()):
    ...

@vuka.override(Billing, FakeBilling)          # a factory: called per resolution
def test_pay(): ...
```

It is looked up before the container, so it wins over a singleton already
built (which comes back when the override ends), it reaches the worker
threads, and overrides nest, the innermost winning. A singleton built from
an overridden type is built afresh per call while the override lasts, so a
fake never sticks. Overriding a type no provider gives is an error.

**In the dev loop** providers register again as their modules run again.
A page edit keeps the services built from unchanged providers (the
database pool survives); a module edit re-imports the project's modules,
so the services they provide are torn down (last built first) and built
afresh by the new code on first use. A rebuild whose graph doesn't check
out prints the error and keeps the last good build. A call already running
when a rebuild swaps in may still be using a service that is being torn
down (development only: a production process never swaps).

## Endpoints

Plain request/response routes beside the pages — a JSON API, a CSV
export, a webhook — are module functions decorated with `@vuka.get`,
`@vuka.post`, `@vuka.put`, `@vuka.patch` or `@vuka.delete`, in any module
the app imports or in a page's header:

```python
import vuka

@vuka.get("/api/items/{id}")
def item(id: int, full: bool = False):
    return {"id": id, "full": full}

@vuka.post("/api/items")
def create(body: NewItem):            # a dataclass: the JSON body, checked
    return vuka.Response(201, {"id": 9}, {"Location": "/api/items/9"})
```

Arguments come from the request by parameter: a path parameter by its
name (its annotation, `str`, `int`, `float` or `bool`, is its kind — a
value that doesn't convert is a 404, the function not called); a
parameter annotated `vuka.Request` the request itself (`method`, `url`,
`params`, `query`, `headers`, `body`, `kind`); a parameter named `body`,
or annotated with a dataclass, the request's body (a JSON value, a `str`
for text, `bytes` for anything else; a `bytes` annotation takes any);
any other parameter a query parameter (`list[...]` takes every value).
A value that doesn't convert, or a required one missing, answers 422.

The return value is the response: a `vuka.Response(status, body,
headers)`, else `None` (204), `bytes` (application/octet-stream), `str`
(text/plain) or a JSON value (application/json). An exception is a 500
(its text only in development).

Limits of this version: bodies are capped at 1 MiB each way (a larger
request is a 413 before the function runs; a larger response is an
error), unless the response is streamed (below); the request headers a function sees are
Accept, Accept-Language, Content-Type, the If-* conditionals, Referer,
User-Agent and X-Requested-With (no cookies or Authorization); a
response may set Cache-Control, Content-Disposition, Content-Language,
Content-Type, ETag, Expires, Last-Modified, Location, Retry-After and
Vary. A browser's cross-site POST/PUT/PATCH/DELETE is refused (403);
scripts and servers pass. Functions may be `async def` (see Async
handlers). A GET
endpoint can't take a page's route. Services are injected into pages'
handlers only, not into endpoint functions, in this version.

## Streamed responses and raw prefixes

A body of any size — a download, a CSV export, server-sent events — is
returned as `vuka.stream(source, content_type=…, headers=…, status=200)`
from an endpoint: `source` is an iterable or async iterable of `bytes`
or `str` (UTF-8), a generator or an async generator. The engine writes
the status and headers at once and each piece as it comes:

```python
@vuka.get("/exports/orders.csv")
def export():
    def rows():
        yield "id,total\n"
        for o in orders.all():
            yield f"{o.id},{o.total}\n"

    return vuka.stream(rows(), content_type="text/csv",
                       headers={"Content-Disposition": "attachment; filename=orders.csv"})


@vuka.get("/events")
def events():
    async def feed():
        async for item in bus.subscribe("items"):
            yield vuka.Event(item, event="item")   # or a str, or a JSON value

    return vuka.sse(feed(), heartbeat=15)
```

The source runs outside the worker threads (a thread of its own, or a
task on the event loop for an async iterable), so pages keep being
served while a download is open. It is advanced only while the engine
has room for more — 4 chunks of at most 1 MiB, a larger yield split — so
a client reading slowly suspends it. When the client goes away the
source is closed: a generator gets `GeneratorExit` at its `yield`, an
async generator `CancelledError` at its `await` (a `try`/`finally` in it
runs). A source raising after the headers went out cuts the response
short (the client sees an incomplete body, never a clean end) and is
logged. `vuka.sse` sends each item as one server-sent event
(`text/event-stream`): a `str` is the event's data, a JSON value its
data as JSON, `vuka.Event(data, event=, id=, retry=)` the whole event;
`heartbeat` is the seconds of quiet after which the engine writes a
comment line keeping proxies from closing the stream (`None`: none). An
endpoint's streamed response may set the endpoint headers plus
Content-Length; it is never cached.

A **raw prefix** hands the app every request under a path that no page
and no endpoint takes — any method, every header but the cookie and the
connection's own, the body read as it arrives — for a webhook, a proxy,
a file server or a protocol the engine doesn't model:

```python
@vuka.raw("/hooks/")
def hooks(req: vuka.RawRequest):
    if not valid(req.headers.get("x-signature"), req.body()):
        return vuka.RawResponse(401, "bad signature")
    queue.put(req.json())
    return vuka.RawResponse(202, "queued", {"Content-Type": "text/plain"})


@vuka.raw("/files/")
def files(req: vuka.RawRequest):
    if req.method == "PUT":
        with open(store_path(req.path), "wb") as f:
            for chunk in req.chunks():       # 1 MiB at a time, as it arrives
                f.write(chunk)
        return None                          # 204
    return vuka.stream(read_file(req.path))
```

`vuka.RawRequest` has `method`, `url`, `path`, `query`, `headers` (every
request header by lower-case name, Authorization included), `remote`
(the client's address), `length` (the body's Content-Length; -1 when
chunked, `None` without a body) and `visitor` (read-only); the body is
read once: `chunks()` / `async for … in achunks()` hand it over as it
arrives, `body()` / `await abody()`, `text()` and `json()` read it
whole. A body past `server.max_body` raises `vuka.BodyError`
(`too_large`; uncaught, the request is answered 413). The return value
is the response: `vuka.RawResponse(status, body, headers)` — any header
but the connection's own, a list for one sent several times
(`Set-Cookie`) — a `vuka.Response`, `None` (204), `bytes`, `str`, a JSON
value, or a stream. `/hooks/` covers `/hooks` and every path under it,
`/` everything; the longest prefix takes a path. What the engine does
before routing applies to raw requests too (CORS, a token-only API
prefix, the cross-origin check). A raw handler writes no session and
flashes nothing. Handlers may be `async def`.

## Uploads

An upload field takes files a visitor sends. The engine keeps them, not
your code: it streams each file to its own store as it arrives, shows
its progress in the page, refuses what the field doesn't take, and hands
your event handler the finished files to read.

```html
<script lang="python">
import vuka

@vuka.live("/profile")
class Profile(vuka.Live):
    avatar: vuka.Upload = vuka.Upload(accept="image/*", max_size="2MB")
    attachments: vuka.Upload = vuka.Upload(max_entries=3)
    saved: list = []

    def save(self, form: dict, ctx: vuka.Context):
        for f in ctx.uploads("avatar"):
            storage.put(f.name, f.type, f.open())     # a binary stream
        for f in ctx.uploads("attachments"):
            self.saved = self.saved + [f"{f.name} ({f.size} bytes)"]
            archive.write(f.name, f.read())           # the whole file
</script>

<form onSubmit={save}>
  <input type="file" upload={avatar}/>
  <ul>
    for _, e := range avatar.entries {
      <li>{e.name} {e.progress}%</li>
    }
  </ul>
  if avatar.error {
    <p class="error">{avatar.error}</p>
  }
  <input type="file" upload={attachments}/>
  <button>Save</button>
</form>
```

- **The field.** `avatar: vuka.Upload` takes any file of up to 10 MB,
  one at a time; `vuka.Upload(accept=…, max_size=…, max_entries=…)` as
  its default configures it. `accept` lists what it takes, as the HTML
  attribute does (`"image/*"`, `".pdf"`, `"application/pdf"`), matched
  against the file's name, declared type and first bytes; `max_size` is
  bytes or text like `"5MB"`; `max_entries` is how many files it holds
  (with one, a new file replaces the one held). An upload field is never
  part of the page's state: your code doesn't set it.
- **The control.** `<input type="file" upload={avatar}/>` renders the
  field's file input (with a static `class` if you give one). The
  browser sends a chosen file at once, over HTTP, before the form is
  submitted.
- **What the page reads.** `avatar.entries` lists the field's files,
  each with `name`, `size`, `type`, `progress` (0–100) and `done`;
  `avatar.busy` is whether one is going up; `avatar.error` why the last
  one was refused — `max` (too large), `accept` (not a type it takes),
  `entries` (the field is full) or `failed` — until a file is taken. A
  refused file never reaches your code.
- **Reading the files.** In an event handler `ctx.uploads("avatar")` is
  the field's finished files, `vuka.UploadedFile`s with `name`, `size`,
  `type`, `read()` (bytes), `open()` (a binary stream) and `chunks()`.
  The bytes come from the engine in chunks of at most 1 MiB, as you read
  them. A file can be read only while the event it was given to runs.
- **Once.** When an event that read a file succeeds, the file is gone:
  the next event doesn't see it, and the page's entries drop it. A
  handler that raises keeps every file, so the visitor can try again;
  an event that reads nothing keeps them too. Files a page never
  consumed go when the page closes; the engine's store removes any left
  behind after 24 hours.

`ctx.uploads()` reads over the engine's connection, so call it on the
worker thread; in an `async def` handler a read blocks the event loop
while its chunk arrives.

## Layouts and guards

**Layouts** live in `layouts/` beside `pages/`: markup alone (no
`<script lang="python">`), with `{children}` where the page renders —
once, outside any `if` or `for`. A layout is named by its path under
`layouts/` without the suffix (`layouts/admin/panel.vuka.html` is
`admin/panel`). A page names its chain, outermost first, with
`layout="site"` or `layout=("site", "admin/panel")`; without `layout=` a
page renders in `layouts/default.vuka.html` when there is one, and
`layout=None` renders it in none.

```html
<!-- layouts/default.vuka.html -->
<div class="site">
  <header><h1>{title}</h1></header>
  <main>{children}</main>
</div>
```

Layouts are stateless in this version: a layout reads the state of the
page it wraps by the same bare paths as the page's markup — every field
it reads must be one of each page it wraps, a startup error otherwise —
binds no events, and renders again with every render of the page. A
layout with state of its own, a load step or events comes later.

**Guards** are functions decorated with `@vuka.guard`, named in a page's
`guards=[…]` (the functions, or their names) and asked in order before
the page mounts: on its request, its live join and every navigation to
it.

```python
@vuka.guard
def signed_in(ctx):
    if not ctx["query"].get("user"):
        return vuka.Redirect("/login?next=" + quote(ctx["url"], safe=""))

@vuka.guard
def owner(ctx, id: int):
    if id != 7:
        raise vuka.Refuse("forbidden", "not your account")

@vuka.live("/accounts/{id}", guards=[signed_in, owner])
class Account(vuka.Live):
    id: vuka.Url[int] = 0
```

`ctx` is `{"guard", "component", "route", "url", "params", "state",
"query", "visitor"}`, each key also an attribute (`ctx.visitor`,
`ctx.url`); `visitor` is the browser asking, its session read-only here
(see [Sessions](#sessions)): the route's path parameters as text, `state` the page's
URL-bound fields converted to their kinds, `query` the URL's query (each
parameter's first value). Parameters after `ctx` bind by name from
`state`, then `params`. Returning `None` or `True` passes;
`vuka.Redirect(url)` (returned or raised) sends the visitor there — a 302,
or a live navigation's redirect; `vuka.Refuse(code, message)` refuses the
page with the engine's error page — `not_found` 404, `unauthorized` 401,
`bad_request` 400, any other code 403 — and `False` is
`Refuse("forbidden")`. Anything else a guard raises is the page's error.
Guard names are app-wide. A guard may be an `async def`. Dependency
injection is not wired into guards yet; `ctx` stays the first parameter, so injected services can join
later without changing existing guards.

An app using layouts or guards declares the `layouts` and `guards` caps in
`ready`; an app using neither sends the manifest an older engine knows.

## Template components

**Template components** live in `components/` beside `pages/`: markup
alone, stateless, rendered wherever a page (or another component) writes
its tag. A component is named by its directory and its file
(`components/card.vuka.html` is `components.Card`,
`components/order-row.vuka.html` is `components.OrderRow`); its params are
the names its markup reads, and `{children}` is where the caller's content
renders.

```html
<!-- components/card.vuka.html -->
<article class="card">
  <h2>{post.title}</h2>
  <button onClick={like(post.id)}>Like</button>
  {children}
</article>
```

```html
<!-- pages/index.vuka.html -->
<script lang="python">

## Deferred loading

A page can go out before its slow data is ready: a report's totals, a
feed, a count from another service. Mark those fields deferred, give
their group a loader, and wrap the markup reading them in `<ui.Await>`
or `<ui.Suspense>`. The page renders at once with the fallback; once its
live socket joins, the engine asks for each group and patches the
content in as each loader returns — a fast group doesn't wait for a slow
one.

```python
from typing import Annotated

import vuka


@vuka.live("/")
class Board(vuka.Live):
    posts: list = [{"id": 1, "title": "One", "body": "first"}]
    likes: int = 0

    def like(self, id: int):
        self.likes += 1
</script>

<main>
  <p class="likes">{likes}</p>
  for _, p := range posts {
    <components.Card key={p.id} post={p}>
      <em>{p.body}</em>
    </components.Card>
  }
</main>
```

A tag passes every param by name — `post={p}` reads the caller's scope,
its loops included, as does the content between the tags. A component
sees its args alone, never the page's state, and its events are the
page's: `like` above is `Board.like`, and an event a component binds —
through the components it calls — that a page rendering it lacks is a
startup error naming the component's line. An unknown component, a
missing or unknown argument, or content for a component without
`{children}` are the compiler's errors, at the page's line, with the
nearest name. The manifest carries the compiled components in
`templates`; there is nothing to import or register in Python. In
`--dev`, saving a component recompiles it and the pages calling it, as
saving a page does.

## Crons

A function to run on a schedule — expired sessions swept every ten
minutes, a report at seven on weekday mornings — is a module function
marked `@vuka.cron(spec)`. The engine schedules it on Go's cron scheduler,
the one a Go app's `app.Cron` uses, and calls your process at each tick
(vuka-lang/web#187):

```python
import datetime

import vuka


@vuka.cron("*/10 * * * *")
def sweep(sessions: Sessions):
    sessions.forget_expired()


@vuka.cron("CRON_TZ=Africa/Dar_es_Salaam 0 7 * * 1-5", name="morning")
async def report(mailer: Mailer, tick: datetime.datetime):
    await mailer.send_report(day=tick.date())
```

- **The spec** is what Go's crons take: five fields (minute, hour, day of
  the month, month, day of the week), a descriptor (`@hourly`, `@daily`,
  `@every 30s`…) and a `CRON_TZ=` prefix naming the zone the fields are
  read in. The engine parses it with Go's parser at startup: a spec it
  doesn't take fails startup with the parser's message.
- **The name** is the function's, else `name=`. It names the cron in the
  engine's logs, the development toolbar's Crons panel (whose *Run now*
  runs it at once) and `TestApp.run_cron`. Two crons can't share a name (a
  startup error naming both); crons are their own namespace, so a cron may
  share its name with a guard, a page or an event.
- **Parameters** are injected by annotation, as a handler's: provided
  services, `vuka.Context` (`ctx.call == "cron"`; no page, no visitor),
  and, annotated `datetime.datetime`, the tick — the schedule's, in the
  spec's zone, or the time a run by hand started. An unannotated or
  unprovided parameter is a startup error. A cron may be an `async def`.
- **Runs** behave as a Go cron's: never overlapping (a tick finding the
  previous run still going is skipped and logged), a missed tick not run
  late, and a run that raises logged by the engine as a failed run (the
  toolbar shows it) while the schedule goes on.
- **Workers.** Each run is one `cron` call, served by the worker pool like
  any call, and ordered behind no page's session: a slow cron holds one
  worker thread (an `async def` one, none), never a page.
- **Replicas.** Each engine schedules its app's crons by itself, as each
  process of a Go app does without a shared `CronLock`: run several
  replicas and every one runs every tick, until the engine's replica
  backend claims ticks across them (vuka-lang/web#186).

In `--dev`, a module or page edit registers its crons again: renamed,
rescheduled or removed, the engine restarts with the new schedule, and a
cron's new body runs at its next tick when only the body changed.

## The page cache

A page most visitors see the same way — a catalogue, an article, a
landing page — doesn't need the app for every load. Give it a cache, and
the engine keeps its mount and answers later loads from it without
calling Python; a GET endpoint the same way:

```python
@vuka.live("/products", cache=vuka.Cache(ttl="60s", tags=["products"]))
class Products(vuka.Live):
    category: vuka.Url[str] = "all"
    items: list = []

    def mount(self, catalog: Catalog):
        self.items = catalog.list(self.category)


@vuka.get("/api/products", cache=vuka.Cache(ttl="5m", tags=["products"]))
def products(catalog: Catalog):
    return catalog.list("all")
```

An entry lives for its `ttl` (seconds, or `"500ms"`, `"60s"`, `"5m"`,
`"1h"`), until `vuka.cache.purge("products")` drops the entries tagged
`products` (`vuka.cache.purge()` drops every one), or until a
`vuka.publish` on a topic one of its tags names — so a tag that is also a
topic stays fresh with no purge of its own:

```python
def save(self, product: dict, catalog: Catalog):
    catalog.save(product)
    vuka.cache.purge("products")
```

- A page is kept per route and the values its URL binds: `/products?category=books`
  and `/products?category=toys` are two entries; a query parameter the
  page binds no field from (`?utm_source=…`) is the same entry.
- Every load still renders: the visitor's flash messages, the CSRF token
  and the live token are never cached into a page. The cached mount also
  serves the page's live join; Python first hears of the page at its first
  event, with the state the engine holds.
- A page is kept per visitor when it is personal: `personal=True`, or its
  `mount` reads `ctx.visitor` / `ctx.user` (or takes a `vuka.Visitor`), or
  it reads a personal template variable. A mount reaching the visitor
  another way — a provider reading it — needs `personal=True`. An endpoint
  the same: one taking a `vuka.Visitor`, or reading `req.visitor`, is kept
  per visitor.
- Nothing that is one visitor's moment is kept: a mount that flashes or
  writes the session, an endpoint response other than a plain 200 (another
  status, a `Vary` header, `Cache-Control: no-store` or `private`).
- A cached endpoint answers with an `ETag` and `Cache-Control: no-cache`,
  and a 304 when the browser's copy is current.
- Guards still run on every load. The entries are in the engine's memory:
  restarting it drops them, and development (`--dev`) keeps none.

`vuka.cache.purge` waits for the engine's reply and returns how many
entries it dropped; from a handler it is sent without waiting, as
`vuka.publish` is, and returns `None`.

## The shared cache

A module-level dict is one process's: with several worker processes each
computes its own copy, and a restart loses it. `vuka.cache` keeps the
app's own values in the engine's memory instead, one cache for every
thread and process of the app — from pages, events, endpoints, crons and
your own threads:

```python
vuka.cache.set("fx:rates", rates, ttl="5m", tags=["rates"])
rates = vuka.cache.get("fx:rates", default={})
vuka.cache.delete("fx:rates")

rates = vuka.cache.remember("fx:rates", fetch_rates, ttl="5m")

@vuka.cache.memo(ttl="10m", tags=["rates"])
def exchange_rate(base: str, quote: str) -> float: ...
```

- `remember` runs `fetch_rates` only when the key is missing, and once:
  of the callers missing it at once — any thread, any process — one runs
  it and the others wait for its value. If it raises, nothing is kept.
- `@vuka.cache.memo` keys a function's result on its arguments, which must
  be JSON (`f(1)` and `f(x=1)` are one call). An `async def` is memoized
  as one.
- Values are JSON — str, int, float, bool, None, lists, dicts with string
  keys — and every get is a copy: a tuple comes back a list, and no two
  callers share an object.
- `ttl` is seconds or a duration; without one a value lives until it is
  deleted, purged or evicted (the engine bounds the cache and drops the
  least recently used values past it). Tags are the page cache's:
  `vuka.cache.purge("rates")` and `vuka.publish("rates", …)` drop the
  values tagged `rates` too, and `vuka.cache.purge()` drops every value.
- In an `async def`, await `vuka.cache.aget`, `aset`, `adelete` and
  `aremember`; the plain calls would block the event loop and refuse to.
- The cache lives in the engine's memory: restarting the engine drops it,
  and two engines (replicas) don't share it. Development keeps it as
  production does. In one process a dict is faster; the shared cache pays
  when the value is costly and the app runs more than one process.

## Flash messages and error pages

**`vuka.flash(text, level="info")`** adds a message for the visitor,
shown once by the next page that renders it — from a page's `mount`,
`update`, `info` or event, a guard, or an endpoint (`ctx.flash(…)` on an
injected `vuka.Context` is the same):

```python
@vuka.post("/orders")
def create_order():
    vuka.flash("Order placed", level="success")
    return vuka.Response(303, headers={"Location": "/orders"})
```

The call's result carries the messages and the engine keeps them as a Go
page's `web.Flash` does: over HTTP in a signed cookie the next page reads
(a guard's redirect, an endpoint's 303), on a live page in the
connection's messages — an event's show in its own render, and a page
reached by a live navigation shows those not shown yet. Every page and
layout reads them by the bare name `messages`, a list of `{level, text}`;
a page that shows them clears them (they go with its next event):

```html
<!-- layouts/default.vuka.html -->
if messages {
  <ul class="flash">
    for _, m := range messages {
      <li class={m.level}>{m.text}</li>
    }
  </ul>
}
```

A page with a field named `messages` reads its own field instead.
`level` is the app's own word (`info`, `success`, `warning`, `error`).

**Error pages** live in `errors/` beside `pages/`, named by the status
they answer: `errors/404.vuka.html` for a path no page or endpoint serves,
a guard's `Refuse("not_found")` or a path parameter that doesn't convert;
`errors/403.vuka.html` for a 403; any status 400–599; and
`errors/default.vuka.html` for every status without a page of its own.
Without one for a status the engine writes its built-in page. An error
page is markup alone reading `status`, `statusText` and `message` (a
refusal's message; a failure's own text only in development), binds no
events, and renders in the engine's document, outside any layout:

```html
<!-- errors/404.vuka.html -->
<main class="error">
  <h1>{status} {statusText}</h1>
  <p>{message}</p>
</main>
```

An app with error pages declares the `errors` cap in `ready`; the SDK
always declares `flash` (an engine that predates it ignores a result's
messages, and leaves the cap out of its reply).

## Sessions

The engine keeps a session per visitor — the cookie, the store, its id —
as a Go app's auth module keeps its sign-in session; Python never sees or
sets a cookie. Every call carries the visitor: `ctx.visitor` in handlers,
`ctx.visitor` in guards, `req.visitor` (or a parameter annotated
`vuka.Visitor`) in endpoints. A visitor is a mapping of the session's
values; a call writes the session by changing it, and the SDK sends the
changes back with the call's result.

```python
@vuka.live("/")
class Cart(vuka.Live):
    count: int = 0

    def mount(self, ctx: vuka.Context):
        self.count = ctx.visitor.get("cart", 0)   # what an earlier request left

    def add(self, ctx: vuka.Context):
        self.count += 1
        ctx.visitor["cart"] = self.count          # kept for the next request

@vuka.guard
def signed_in(ctx):
    if ctx.visitor.get("user_id") is None:
        return vuka.Redirect("/login")

@vuka.post("/login")
def login(req: vuka.Request, users: Users):
    user = users.check(req.body["email"], req.body["password"])
    if user is None:
        return vuka.Response(422, {"error": "invalid login"})
    req.visitor["user_id"] = user.id
    req.visitor.cycle()                           # a sign-in: a new session id
    return vuka.Response(303, headers={"Location": "/"})
```

- `ctx.visitor.id` names the session: the same across the visitor's
  pages, tabs and requests until it is cycled, and not `ctx.session`
  (the page's live instance). It is a hash, never the cookie itself.
- Values are JSON values: `visitor["k"] = v`, `del visitor["k"]`, and
  the mapping's reads (`get`, `in`, iteration). Each call reads the
  session as it is then, so a value one tab sets is there for the next
  call of another.
- `mount`, events, `update` and endpoints write; `info` (it may run for
  many visitors at once) and guards only read — writing there raises.
- `visitor.cycle()` gives the session a new id and cookie, its values
  kept: do it on sign-in, so an id planted before it is worth nothing
  after. A cookie needs an HTTP response, so it is for endpoints (and
  `mount` in a page's first render); in an event it raises. The live
  pages of the old session reload under the new one.
- `ctx.user` / `visitor.user` is the signed-in user once the app has a
  `@vuka.users` loader and signs visitors in — see [Users and sign-in](#users-and-sign-in);
  `None` otherwise.
- The engine keeps sessions in its memory: they end when it exits and
  aren't shared between engines; one lasts 14 days. An engine predating
  sessions sends no visitor: `ctx.visitor` is then empty, and writing it
  raises.

`vuka.testing` keeps cookies as a browser does (`app.cookies`), so a
test's `app.get` and `app.join` are one visitor; `app.cookies.clear()`
makes it a new one.

## Users and sign-in

The engine signs visitors in, as a Go app's auth module does: the app
gives one loader — the user's id in, the user (or `None`) out, services
injected — and signs visitors in and out from its handlers. The engine
keeps the sign-in in the visitor's session, loads the user with the
loader, and hands it to every call as `ctx.user`.

```python
@dataclass
class User:
    id: str
    name: str
    perms: list[str]

@vuka.users(cache="5m")                 # the engine keeps a loaded user 5 minutes
def load(id: str, db: Database) -> User | None:
    return db.user(id)

@vuka.post("/login")
def login(body: dict):
    email = body["email"]
    user = DB.by_email(email)
    if vuka.login_wait(email, user and user.id) is not None:     # throttled: don't check
        return vuka.Response(303, headers={"Location": "/login?error=throttled"})
    if user is None or not check_password(body["password"], user.hash):
        vuka.login_failed(email, user and user.id)               # counted by the engine
        return vuka.Response(303, headers={"Location": "/login?error=invalid"})
    vuka.sign_in(user.id, login=email)
    return vuka.Response(303, headers={"Location": "/"})

@vuka.post("/logout")
def logout():
    vuka.sign_out()
    return vuka.Response(303, headers={"Location": "/"})

@vuka.live("/account", guards=[vuka.require_user])      # checked by the engine
class Account(vuka.Live):
    name: str = ""

    def mount(self, ctx: vuka.Context):
        self.name = ctx.user.name

@vuka.get("/api/orders", auth=vuka.requires("orders.read"))
def orders(): ...
```

- The loader takes the id (a `str`) first, then services by annotation,
  and returns a dataclass or a dict (an `async def` is fine). `ctx.user`
  is it again — a dataclass the loader is annotated to return is built
  from its fields — or `None`. `ctx.visitor.user_id`, `.perms`, `.roles`
  and `.can("orders.read")` read the rest; a user's `perms` and `roles`
  are its own (attributes or keys), a role's perms come from
  `@vuka.users(roles={"clerk": ["orders.*"]})`. `orders.*` grants
  everything under orders, `*` everything.
- `vuka.sign_in(id)` and `vuka.sign_out()` (or `ctx.visitor.sign_in`)
  apply when the call returns. A sign-in loads the user, gives the
  session a new id and cookie (its values kept) and reloads the
  visitor's other live pages; a sign-out ends the session — sign-in and
  values — and begins another. Both set a cookie, so they belong in
  endpoints and a page's first-render `mount`; in an event they raise.
  Signing in without a loader is a startup error.
- Gates: `vuka.require_user`, `vuka.requires(*perms)` (all of them) and
  `vuka.requires_any(*perms)`, one per page among its `guards=` or an
  endpoint's `auth=`. The engine decides them before the app hears of the
  request: an anonymous page visit goes to `login` (`"/login"`) with
  `?next=`, a missing perm is a 403, an API client gets 401. A guard
  reading `ctx.user` covers the rest (an owner check).
- The engine loads a user once per request (or keeps it `cache` long);
  a live page keeps the user it joined with. After changing a user's
  perms or record, `vuka.refresh_user(id)`: the next request loads it,
  and its live pages at their next call. Every `live_recheck` (60s) a
  live page reloads its user, and reloads itself when the user is gone
  or its perms changed.
- Failed logins (`vuka.login_failed`) are throttled per login, per
  account and per client address: 5 per login and 50 per address in
  15 minutes (`throttle={"per_login", "per_ip", "window"}`); a failed
  login's answer takes at least `failed_login_time` (300ms). A sign-in
  of a locked login (`sign_in(id, login=…)`) is answered 429 with
  `Retry-After` by the engine; `vuka.login_wait` asks first and returns a
  `vuka.Throttled(retry_after, message)` or `None`.

Markup reads the signed-in visitor with no code of the app's: `ctx` is a
built-in of every page, layout and component, filled by the engine from
the user it already holds (no call to the app):

```html
if ctx.user {
  <a href="/account">{ctx.user.name}</a>
  if ctx.can("orders.read") {
    <a href="/orders">Orders</a>
  }
} else {
  <a href="/login">Sign in</a>
}
```

`ctx.user` is the loader's record (its fields as the dataclass or dict
has them), `None` for an anonymous visitor; `ctx.can("perm")` matches the
user's perms as the gates do (`orders.*`, `*`). A page reading `ctx` is
the visitor's own: it shares no broadcast render, and a cached page
(`vuka.Cache`) is kept per visitor. `ctx` is reserved: a field or a
processor named `ctx` is a startup error (E0394).

`vuka.testing`: `app.as_user("7")` signs the test's client in as user 7
(the loader loads it), `app.sign_out()` signs it out.

## APIs: tokens and CORS

Clients that aren't the app's pages — a mobile app, a CLI, a partner's
server, a script on another origin — call endpoints under a prefix the
app declares an API, and sign in with a bearer token rather than the
visitor's cookie:

```python
import vuka

vuka.api("/api/", cors=vuka.CORS(origins=["https://shop.example"]))


@vuka.post("/api/token")
def token(body: dict, users: Users):
    email = body["email"]
    u = users.by_email(email)
    if (wait := vuka.login_wait(email, u and u.id)) is not None:
        return vuka.Response(429, {"error": wait.message}, {"Retry-After": str(wait.retry_after)})
    if u is None or not check_password(body["password"], u.hash):
        vuka.login_failed(email, u and u.id)
        return vuka.Response(401, {"error": "invalid login or password"})
    t = vuka.tokens.issue(u.id, name="mobile")
    return {"access_token": t.token, "token_type": "Bearer", "expires_in": t.expires_in}


@vuka.get("/api/orders", auth=vuka.requires("orders.read"))
def orders(req: vuka.Request, store: Store):
    return store.orders_of(req.visitor.user_id)


@vuka.post("/api/logout")
def logout(req: vuka.Request):
    vuka.tokens.revoke(req.headers["authorization"])
```

- `vuka.api(prefix, cors=None, token_only=True)` — Go's `web.TokenOnly`
  and `web.CORS`. Under a token-only prefix the engine takes the
  request's cookies off and drops its answer's `Set-Cookie`: a browser's
  session never signs it in, so a cross-site script can't ride it, and
  the cross-origin check is lifted there. Its endpoints see the
  `Authorization` header in `req.headers`; `req.visitor` has no session
  (`id` is `""`, and writing the session raises), but `login_failed` and
  `login_wait` count in the throttle as anywhere. No page may live under a
  token-only prefix: pages need the cookie.
- `vuka.CORS(origins, methods=…, headers=…, expose_headers=…,
  credentials=False, max_age=…)` — Go's `web.CORSConfig` and its
  defaults: the engine answers preflights (204) before any route or gate,
  allows GET, HEAD and POST and the `Content-Type` header (and
  `Authorization` under a token-only prefix), and says which origin may
  read each answer; `["*"]` allows any origin; an origin not listed gets
  answers without the CORS headers, which its browser keeps from the
  page. CORS is not access control: gate the endpoints.
- `vuka.tokens.issue(user_id, name="", ttl=None)` returns a
  `vuka.tokens.Token` (`token`, `expires`, `expires_in`) — the token is
  `vka_` and 32 random bytes, shown once: the engine keeps only its
  SHA-256. It lasts `ttl` (seconds, a timedelta or `"720h"`), else
  `@vuka.users(token_ttl=…)`, 30 days by default. `vuka.tokens.revoke(token)`
  ends one (its live pages close); `vuka.tokens.revoke_user(id)` ends
  every token and session of a user and the JWTs issued for it before now.
- A request with `Authorization: Bearer <token>` — on any route, as in a
  Go app — is signed in as the token's user (the `@vuka.users` loader
  loads it) for the gates, `req.visitor.user` and `ctx.user`. A token
  that doesn't verify (unknown, expired, revoked) is answered 401 by the
  engine before the app hears of it, never served as anonymous. A gate
  refusing an anonymous API client answers 401 JSON with
  `WWW-Authenticate: Bearer` (a browser's page visit, `Accept:
  text/html`, goes to the login page instead), a missing perm 403.
- **Tokens live in the engine's memory**, as the Go auth module's default
  store: an engine restart ends them all (clients sign in again), and two
  engines don't share them. Use JWTs when that matters.
- **JWTs** another service signs (an identity provider, a gateway):
  `@vuka.users(jwt=True)` declares the `[jwt]` table, Go's `auth.JWT`
  fields — `key` (HS256's secret, at least 32 bytes) or `public_key`
  (RS256's, a PEM block or a file's path), one of them, which also pins
  the algorithm; `issuer` and `audience` a token must carry when set;
  `leeway` (a minute). Set it in `vuka.toml` or the environment
  (`JWT_KEY`); without a key JWTs are refused. A token's `sub` is the user
  id, its `exp` required.

```toml
[jwt]
audience = "shop"
# key comes from the environment: JWT_KEY
```

## Settings: vuka.toml

An app's settings live in `vuka.toml` beside the script, and in
environment variables, read the way a Go vuka app reads its own: a table is
a dataclass, declared once at module level.

```toml
#:schema https://vuka-lang.github.io/vuka.toml.schema.json

[server]
addr = "127.0.0.1:8000"

[pay]
retries = 5
timeout = "1m"
```

```python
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
    def pay(self, pay: PayConfig):          # injected, as any service
        for _ in range(pay.retries): ...
```

`Pay.get()` is the table anywhere a handler, provider, endpoint or guard
runs; a parameter annotated `PayConfig` gets it injected (a singleton, so
a provider building a client from it builds it once). One key reads with
`vuka.config.get("pay.retries", 3)`, converted to the default's type (or
`type=`).

**Where a value comes from.** Each key resolves on its own, the first
layer that sets it winning:

| layer | where |
|---|---|
| env | the key's variable: `pay.retries` is `PAY_RETRIES`, `server.addr` is `SERVER_ADDR` |
| env file | the files a top-level `dotenv = [".env", "!secrets.env"]` names (`!`: must exist), never over the real environment |
| `--config` | the file `python app.py --config ops.toml` (or `VUKA_CONFIG`) names |
| project | `vuka.toml` beside the script |
| default | the dataclass's default (`get`'s argument) |

`${VAR}` and `${VAR:-default}` in a file's strings expand at startup. The
engine resolves the layers — the SDK declares the tables in the manifest
and takes the values from the engine's `ready` reply — so the rules and
the errors are the Go app's own: a key of `[pay]` no field takes, or a
value that doesn't convert, stops the app at startup naming the file and
line (or the variable), never the value:

```text
vuka: the engine refused the app (ready_failed): /srv/shop/vuka.toml:7: unknown key retrys in [pay]: did you mean retries? its keys are currency, retries, timeout (declared by Section at pages/checkout.vuka.html:12)
```

Values are there once `vuka.run()` has started the engine, not at import:
read them in handlers and providers. `--config`, `--config=file` and
`--config-dump` are taken out of `sys.argv` when `vuka` is imported, so the
script's own argument parser never sees them.

**Fields** are `str`, `int`, `float`, `bool`, `timedelta` (`"30s"`, `"1h30m"`
in the file; a number of seconds from the engine), `Any`, or a `list` or
`dict[str, …]` of those; a field that is a dataclass is a sub-table
(`[pay.smtp]`), and `field(metadata={"toml": "key"})` names a field's key.

**`python app.py --config-dump`** prints every key, its value (a secret's
masked), the layer and where, then exits:

```text
# embedded: /srv/shop/vuka.toml
KEY             VALUE   LAYER     FROM
pay.currency    "TZS"   env       PAY_CURRENCY
pay.retries     5       embedded  /srv/shop/vuka.toml:6
pay.timeout     "30s"   default   [pay] at pages/checkout.vuka.html:12
```

(The project's file is the layer the dump calls `embedded`, as a Go app's
module file is under `vuka run`.)

**`[server]`** is the SDK's own table, the documented home of the settings
the `VUKA_*` variables set: `addr` (where the engine listens), `workers`
(the worker threads) and `processes` (see [Processes](#processes)).
`vuka.run(addr=, workers=, processes=)` and `VUKA_ADDR` / `VUKA_WORKERS` /
`VUKA_PROCESSES` still win over it; a platform's `$PORT` wins over a file's
`addr`, not over `SERVER_ADDR`. Development stays a switch of the real
environment (`--dev`, `VUKA_DEV`), never a file's: a `vuka.toml` deployed
with the app can't turn development on.

**Production settings.** `[server]` also holds the engine's settings for
serving behind a load balancer, read by the engine as a Go vuka app reads
its own (`web.TrustedProxies`, `web.Compression`, `web.MaxRequestBody`,
`web.Headers`). Unset, each is the Go app's default:

```toml
[server]
trusted_proxies = ["10.0.0.0/8"]  # SERVER_TRUSTED_PROXIES="10.0.0.0/8,10.1.2.3"; default none
compression     = 5               # 1 (fastest) to 11 (smallest), or "off"; SERVER_COMPRESSION; default 5
max_body        = 67108864        # bytes, negative for no limit; SERVER_MAX_BODY; default 32 MiB

[server.headers]                  # SERVER_HEADERS_CSP, SERVER_HEADERS_HSTS, …
enabled              = true       # false: none of the security headers (a proxy sets them)
content_type_options = "nosniff"
referrer_policy      = "strict-origin-when-cross-origin"
frame_options        = "DENY"     # or "SAMEORIGIN"; "-" leaves a header out
csp                  = "frame-ancestors 'none'"
hsts                 = "8760h"    # sent on HTTPS requests; negative leaves it out
hsts_subdomains      = false
```

- `trusted_proxies` names the proxies in front of the app (CIDRs or
  addresses). Only from them does the engine read `X-Forwarded-For` for
  the visitor's address and `X-Forwarded-Proto` for HTTPS (which `hsts`
  needs). The login throttle (see [Users and sign-in](#users-and-sign-in))
  counts failures by that address: behind a load balancer without it, every
  visitor is the balancer's address, and one visitor's failures lock all of
  them out. Without it, `X-Forwarded-For` is ignored, so a client can't pick
  its own address.
- `compression` covers pages and endpoints; `"off"` for a proxy that
  compresses.
- `max_body` answers a longer request body — a form, a page's push, an
  endpoint's — with 413 before a handler runs. An endpoint's body is also
  capped at 1 MiB whatever `max_body` allows, and upload fields keep their
  own `max_size`: `max_body` doesn't cut a file an upload field takes.
- A value the engine can't serve — an entry of `trusted_proxies` that is
  neither a CIDR nor an address, a `compression` outside 1–11, a `max_body`
  of 0, a `frame_options` other than `DENY`/`SAMEORIGIN`, `enabled = false`
  beside another header key — stops the app at startup, naming the key and
  where it was set:

```text
vuka: the engine refused the app (ready_failed): server.compression (SERVER_COMPRESSION): a level from 1 (fastest) to 11 (smallest), or "off" for no compression
```

Setting only the environment variables is enough: the app reads `[server]`
when any of them is set.

**The `vuka` command** reads the same file: `vuka fmt` (and the editor)
lays out the pages by `[fmt]` (`width`, `tailwind`), and the editor
completes the file's keys from the schema on its first line. `[db]` is the
Go build's (the orm's dialects and migrations): a Python app opens its
database itself, and the engine refuses the table.

**In the dev loop** a save of `vuka.toml` (or of the `--config` file)
restarts the engine, which resolves the settings again; the services are
built afresh from the new values. Settings that don't resolve print their
error, and the running build keeps serving.

## Databases

`vuka.db` connects an app to SQLite, PostgreSQL or MySQL with Python's own
drivers. The app names its database once and handlers take a connection
that is already inside the call's transaction.

```console
$ pip install 'vuka[postgres]'      # psycopg 3 + psycopg_pool
$ pip install 'vuka[mysql]'         # PyMySQL + aiomysql (utf8mb4, always)
$ pip install 'vuka[sqlite]'        # aiosqlite, for AsyncDb (sync SQLite is the standard library's)
$ pip install 'vuka[sqlalchemy]'    # SQLAlchemy 2 (with asyncio), on top of any of them
```

| extra | installs | gives |
|---|---|---|
| none | — | SQLite, `vuka.Db` |
| `sqlite` | aiosqlite | SQLite, `vuka.AsyncDb` |
| `postgres` | `psycopg[binary]` ≥ 3, `psycopg_pool` | PostgreSQL, `vuka.Db` and `vuka.AsyncDb` |
| `mysql` | PyMySQL, aiomysql | MySQL / MariaDB, `vuka.Db` and `vuka.AsyncDb` |
| `sqlalchemy` | `SQLAlchemy[asyncio]` ≥ 2 | `Session` / `AsyncSession` over any of the above |

The core package stays dependency-free: a driver is imported when the
database is first used, and a missing one fails at startup naming the
extra to install (`vuka.db: postgres://app:***@db/shop needs the postgres
driver, which isn't installed: pip install 'vuka[postgres]'`).

**The URL.** `url` is a setting of the `[db]` table, so it resolves through
the same layers as any other: `DB_URL` in the environment wins over the
files. `vuka.db.use(url)` in code gives the default when no layer sets it:

```python
vuka.db.use("sqlite:///notes.db")   # development; DB_URL=postgres://… in production
```

```toml
[db]
url = "postgres://app:secret@localhost/shop"   # sqlite:///notes.db, sqlite://:memory:, mysql://app:pw@host/shop
pool_size = 10           # connections a pool holds (PostgreSQL, MySQL, async SQLite)
pool_timeout = "30s"     # how long a call waits for a free connection
busy_timeout = "5s"      # SQLite: how long a write waits for another's lock
```

The scheme picks the backend: `sqlite://`, `postgres://` (or
`postgresql://`), `mysql://` (or `mariadb://`); a `+driver` suffix is
accepted and ignored. A relative SQLite path (`sqlite:///notes.db`)
resolves against the app's folder; `sqlite:////var/lib/app.db` is
absolute. MySQL URLs may carry `unix_socket`, `connect_timeout` and
`ssl_ca`/`ssl_cert`/`ssl_key`; the charset is always `utf8mb4`.

> `[db]` in `vuka.toml` needs a vuka-engine that lets a host app declare
> the table (vuka-lang/web#207); an engine that predates it refuses the
> table ("[db] is the Go build's"). The environment layer (`DB_URL`,
> `DB_POOL_SIZE`, …) and `vuka.db.use(url)` work with every engine.

The database is declared — its providers added and `[db]` declared to the
engine — by a `[db]` table in the app's settings files, by
`vuka.db.use(url)`, or by naming one of its types (`vuka.Db`,
`from vuka.db import Db`).

### A worked example

```python
# store.py
import vuka
from vuka.db import Database


class Schema: ...


@vuka.provide(eager=True)          # at startup, once the settings are resolved
def schema(database: Database) -> Schema:
    with database.transaction() as db:
        db.execute("create table if not exists notes (id integer primary key, text text not null)")
    return Schema()
```

```html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka
import store  # noqa: F401 — the schema


@vuka.live("/")
class Notes(vuka.Live):
    notes: list = []

    def mount(self, db: vuka.Db):
        self.notes = db.fetchall("select id, text from notes order by id")

    def add(self, text: str, db: vuka.Db):
        db.execute("insert into notes (text) values (?)", (text,))
        self.notes = db.fetchall("select id, text from notes order by id")
</script>

<main>
  <ul>
    for _, n := range notes {
      <li key={n.id}>{n.text}</li>
    }
  </ul>
</main>
```

```python
# app.py
import vuka
import vuka.db

vuka.db.use("sqlite:///notes.db")
vuka.run()
```

`add` commits when it returns; if it raises, the insert is rolled back
and the page gets the error. The async variant takes `vuka.AsyncDb`,
every method awaited:

```python
@vuka.live("/async")
class AsyncNotes(vuka.Live):
    notes: list = []

    async def mount(self, db: vuka.AsyncDb):
        self.notes = await db.fetchall("select id, text from notes order by id")

    async def add(self, text: str, db: vuka.AsyncDb):
        await db.execute("insert into notes (text) values (?)", (text,))
        self.notes = await db.fetchall("select id, text from notes order by id")
```

**`Db` and `AsyncDb`.** `execute(sql, params)` returns the driver's cursor
(`rowcount`, `lastrowid`); `executemany(sql, rows)`; `fetchall` and
`fetchone` return rows as dicts by column name; `scalar` the first column
of the first row. The SQL is the driver's own, placeholders included:
`?` on SQLite, `%s` on PostgreSQL and MySQL (`db.placeholder` says which).
`db.raw` is the driver's connection for anything else — but never commit
or roll back on it: the end of the call does.

**The providers.**

| type | scope | what it is |
|---|---|---|
| `vuka.db.Database` | singleton | the pool (psycopg_pool; a small pool of PyMySQL connections; SQLite: see below), closed at shutdown. `database.transaction()` is a transaction outside a call: startup code, a script |
| `vuka.db.WorkerConnection` | `"worker"` | SQLite: the worker thread's own connection; empty for the pooled backends |
| `vuka.Db` | `"call"` | a connection inside the call's transaction: committed when the handler returns, rolled back when it raises |
| `vuka.db.AsyncDatabase` | singleton (async) | the async pool (psycopg's `AsyncConnectionPool`, aiomysql's pool, a pool of aiosqlite connections), on the SDK's event loop |
| `vuka.AsyncDb` | `"call"` (async) | the same for `async def` handlers |
| `vuka.db.DbConfig` | singleton | the resolved `[db]` table |

A plain `def` handler can't take `AsyncDb` (it would block its worker on
the event loop): that is a startup error. An `async def` handler should
take `AsyncDb`, not `Db`.

**SQLite.** Each worker thread keeps one connection (`scope="worker"`), so
a call's queries never wait for a pool. The file is switched to WAL once at
startup (readers don't block the writer), each connection sets
`busy_timeout` (a write waits for another's lock instead of failing at
once), `foreign_keys = ON` and `synchronous = NORMAL`. Transactions are
`BEGIN` (deferred) … `COMMIT`. `sqlite://:memory:` is one database per
process, so it is **one connection**: every call — and `AsyncDb`, run on a
thread — takes its turn on it, one transaction at a time. Use it for
tests and demos, not for an app serving several visitors.

**SQLAlchemy.** `import vuka.db.sqlalchemy` (once, anywhere) adds
SQLAlchemy's own types as providers over the same `[db]`:

```python
import vuka.db.sqlalchemy
from sqlalchemy import select
from sqlalchemy.orm import Session


@vuka.live("/notes")
class Notes(vuka.Live):
    notes: list = []

    def mount(self, session: Session):
        self.notes = [n.text for n in session.scalars(select(Note).order_by(Note.id))]
```

`sqlalchemy.Engine` (singleton; `postgresql+psycopg`, `mysql+pymysql` with
utf8mb4, `sqlite+pysqlite` in WAL) and `sqlalchemy.orm.Session` (`"call"`,
inside `session.begin()`), and `AsyncEngine` / `AsyncSession` for `async
def` handlers (psycopg async, aiomysql, aiosqlite).

### Migrations: Alembic

vuka doesn't vendor Alembic (`pip install alembic`). `vuka.db.alembic`
hands Alembic's `env.py` the database the app resolves, so the URL lives
in one place and `alembic.ini` names none. The files (what a `--db`
scaffold writes, vuka#643):

```ini
# alembic.ini
[alembic]
script_location = %(here)s/migrations
```

```python
# migrations/env.py
from alembic import context
from sqlalchemy import create_engine

import vuka.db.alembic

url = vuka.db.alembic.configure(context.config)   # sets sqlalchemy.url from [db]
target_metadata = None                            # or your models' Base.metadata

if context.is_offline_mode():
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    with create_engine(url).connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
```

plus Alembic's own `migrations/script.py.mako` and `migrations/versions/`.
Run `alembic upgrade head` in the app's folder. Without the engine,
`vuka.db.alembic` reads the settings itself: `DB_URL` (and the other
`DB_*` variables), the `--config` / `VUKA_CONFIG` file, then the
project's `vuka.toml` (`url(project=…)` names another folder; env files
aren't read). `url(asynchronous=True)` gives the async driver's URL for an
async `env.py`.

### Engine-run reads: pages the engine fills itself

A list or a detail page whose state is a query's rows can leave the query
to the engine: it runs it on its own pool against the same `[db]` (the
URL resolved by the same layers, `vuka.db.use`'s included), before the
page renders, and a page with queries and no `mount` costs the app **no
call** to load, join or patch (vuka-lang/web#203):

```python
@vuka.live("/orders", subscribe="orders")
class Orders(vuka.Live):
    status: vuka.Url[str] = "open"
    orders: list[dict] = vuka.query("select id, total from orders where status = :status order by id limit 50")

    def ship(self, id: int, db: vuka.Db):
        db.execute("update orders set status = 'shipped' where id = ?", (id,))
        self.reread()                 # the engine runs the page's queries again before the reply


@vuka.live("/orders/{id}", load=vuka.query("select id, total, status from orders where id = :id"))
class Order(vuka.Live):               # the row's columns fill the fields; no row is a 404
    id: vuka.Url[int] = 0
    total: float = 0
    status: str = ""
```

- A field's query fills it with rows (a list of dicts), or with
  `one=True` the first row (a dict, or `None`); `load=` (a query or a
  tuple of them) fills the fields its columns name from its one row.
- `:name` binds the page's `vuka.Url` field of that name. Other sources:
  `params={"me": vuka.From.visitor("user.id"), "n": vuka.From.config("shop.page_size")}`
  (`vuka.From.visitor` takes `"id"`, `"user.id"` or `"values.<key>"`).
  Parameters are always bound, never written into the SQL; a query is one
  `SELECT` (or `WITH … SELECT`) and runs in a read-only transaction. Writes
  stay the app's, through `vuka.Db`.
- The engine prepares every query at startup: a wrong table or column
  fails it with the database's message and the query's line.
- With a `mount`, the queries run first and `mount` sees their rows; a
  page with `mount` or `update`, or topics read from its fields, is
  mounted by the app as before.
- `self.reread()` (every query of the page, or `self.reread("orders")`)
  from an event, `info`, `update` or `on_change` has the engine run them
  over the state the handler left. A cached page (`cache=vuka.Cache(…)`)
  keeps its rows with its mount; `vuka.publish` on its tag reads them
  again.
- The engine reads a database file or server: a `sqlite://:memory:`
  database is the app's process's alone and fails startup.
  `vuka.testing.db_rollback()` doesn't reach the engine's reads (they see
  committed rows): seed with a committing connection, and empty the
  tables with `db_truncate()`.

### Testing against the database

`vuka.testing.db_rollback()` runs a test's calls inside one transaction
that rolls back at its end: every `vuka.Db` (and SQLAlchemy `Session`)
injected while it lasts shares one connection, each call in a savepoint —
released when the call succeeds, rolled back to when it raises, as the
call's own transaction would be. It is a `Db` itself, for seeding rows the
calls see:

```python
@pytest.fixture
def app():
    with vuka.testing.start(APP) as app, vuka.testing.db_rollback() as db:
        db.execute("insert into notes (text) values (?)", ("seeded",))
        yield app
```

The limits: it covers the sync `Db` and SQLAlchemy's sync `Session` (all
three backends support savepoints); an `AsyncDb` or `AsyncSession` call
under it fails, since an async driver's connection can't join the
transaction. Code that commits for itself (`db.raw.commit()`, its own
`Database.transaction()`) bypasses it, and on MySQL a DDL statement
commits implicitly. Calls take turns on the one connection. For those
cases, `vuka.testing.db_truncate()` empties every table (but Alembic's
`alembic_version`) between tests: `TRUNCATE … RESTART IDENTITY CASCADE` on
PostgreSQL, `TRUNCATE` with the foreign-key checks off on MySQL, `DELETE`
plus the `AUTOINCREMENT` counters on SQLite; `db_truncate("notes")` names
the tables.

The SDK's own database tests run SQLite everywhere; PostgreSQL runs
against `VUKA_TEST_POSTGRES_URL` (default: the local server, in a scratch
schema) and MySQL against `VUKA_TEST_MYSQL_URL` (a throwaway database),
each skipped when no server answers.

## Template variables

A context processor computes values every page, layout and component
reads by name, with no field passing them down — the site's title in a
layout, the visitor's cart:

```python
@dataclasses.dataclass
class Site:
    title: str
    year: int

@vuka.context_processor
def site() -> Site:
    return Site("Shop", 2026)

@vuka.context_processor("cart")
def cart_of(ctx: vuka.Context, carts: Carts) -> dict:
    return {"count": carts.count_for(ctx)}
```

```html
<header>{site.title} <span>{cart.count}</span></header>
```

The variable is the function's name, or the decorator's. A processor takes
what a handler takes — provided services and `vuka.Context` — and may be an
`async def`. It returns a dataclass or a `TypedDict`, whose fields startup
checks every read against (a typo is an error with its file and line and
the nearest field), or a `dict`, whose members aren't checked; a page's
field named like a variable wins the read. The engine runs a processor
only when a render reads its variable, once per request or live event; the
value never joins the page's state, `mount` or an event. On a live page it
holds while the page stays on its URL: an event changing what a processor
computes calls `vuka.refresh("cart")`, and the event's reply shows the new
value. A processor reading who the visitor is (`ctx.visitor`, `ctx.user`) is
personal, which keeps the pages reading it from sharing broadcast renders;
`@vuka.context_processor(personal=True)` says so outright.

The engine gives built-ins with no processor: `request` (`path`, `query` —
each parameter's first value — and `params`), `csrfToken`, `page`
(`title` — `@vuka.live(title="…")`, else the app's name — `component` and
`route`) and `ctx`, the signed-in visitor (see Users and sign-in). A
processor can't take one of their names. An app with
processors declares the `context` cap in `ready`.

## The ui kit

The vuka ui kit's components — `<ui.Button>`, `<ui.Card>`, `<ui.Badge>`,
`<ui.Input>`, `<ui.Modal>`, `<ui.DataTable>` and the rest of
[the kit](https://vuka-lang.github.io/ui/components#kit) — render on a
Python page as they do on a Go page: the engine runs the kit's own Go
components, and their HTML is a Go page's byte for byte. There is nothing
to install or import; the stylesheet is linked for you.

```html
<!-- examples/kit/pages/index.vuka.html -->
<script lang="python">
import vuka

PEOPLE = [{"id": i, "name": f"Person {i}", "role": ("admin", "editor", "viewer")[i % 3]} for i in range(1, 13)]
SIZE = 5


def page_of(n: int) -> dict:
    return {"items": PEOPLE[(n - 1) * SIZE : n * SIZE], "total": len(PEOPLE), "page": n, "size": SIZE}


@vuka.live("/")
class Team(vuka.Live):
    editing: bool = False
    saved: int = 0
    page: dict = page_of(1)

    def edit(self):
        self.editing = True

    def close(self):
        self.editing = False

    def save(self):
        self.saved += 1
        self.editing = False

    def go_to(self, n: int):
        self.page = page_of(n)
</script>

<main>
  <ui.Card>
    <slot:title>Team</slot:title>
    <slot:header><ui.Badge variant="info">{saved} saved</ui.Badge></slot:header>
    <ui.DataTable page={page} onPage={go_to}>
      <slot:column header="Name" let={p}>{p.name}</slot:column>
      <slot:column header="Role" let={p}><ui.Badge soft>{p.role}</ui.Badge></slot:column>
    </ui.DataTable>
    <ui.Button id="edit" variant="primary" on={edit}>Edit team</ui.Button>
  </ui.Card>
  <ui.Modal ref="edit" title="Edit team" open={editing} onClose={close}>
    <ui.Input name="name" label="Team name" value="Core"/>
    <slot:footer>
      <ui.Button variant="primary" on={save}>Save</ui.Button>
    </slot:footer>
  </ui.Modal>
</main>
```

- **Props** are the attributes the Go docs list, set from the state or a
  literal: `variant="primary"` (or `variant={ui.Primary}`), `open={editing}`,
  a bare `soft` for true. A prop the component doesn't have, a variant it
  has no constant for, or a string for a bool is a compile error at
  startup, with the nearest name.
- **Callbacks** — `on`, `onClose`, `onPage`, `onSearch`, `onSort` — take
  one of the page's methods: `onClose={close}`, or with arguments
  `on={remove(row.id)}`. The component calls it and your method runs,
  given what the component passes (`onPage` the page number, which the
  `n: int` annotation converts). A method the page doesn't have is a
  startup error.
- **Slots** fill the component's markup props: `<slot:title>`,
  `<slot:footer>`, and one `<slot:column let={p}>` per table column, `p`
  each row.
- **What the kit does on its own** never calls Python: opening and closing
  by `ref`, the modal's Escape and backdrop, a table paging its own `rows`
  from the URL.
- `ui.DataTable`'s `page` is a dict of `items`, `total`, `page` and `size`;
  the pager's counts are worked out for you.

A component of your own named `ui.X` (a `components/ui/button.vuka.html`)
wins over the kit's. `vuka ir -kit` prints every component's props.

## Titles and the document head

`title=` titles the document, a template over the page's `vuka.Url`
fields; `crumbs=` are its breadcrumbs, each a label or a `(label, href)`
pair of such templates. They are read from the URL before the page
mounts — as a Go page's `Title()` and `Crumbs()` are — so a navigation's
reply retitles the browser's tab, a patch's included. A `title(self)`
method returning a string, an f-string of `self.<field>`, or a field is
the same, lowered at startup; anything else is a startup error. Without
either, the page is titled with the app's name.

```python
@vuka.live("/rooms/{room}", title="Room {room}", crumbs=[("Rooms", "/rooms"), "{room}"])
class Room(vuka.Live):
    room: vuka.Url[str] = ""
```

A layout reads them as a Go layout does, `{ui.PageTitle(ctx)}` and
`for _, c := range ui.PageCrumbs(ctx) { <a href={c.Href}>{c.Label}</a> }`.
`layouts/head.vuka.html` is markup every page's `<head>` holds (no
`<title>`: the engine writes the page's); or a root layout writes the
document, `<html lang="sw"><head>…</head><body>…{children}…</body></html>`,
its `<body>` the layout and its `<head>` and `lang` the document's. An app
has one head.

## Moving the page from a handler

An event handler, `info` or `update` moves the page once the reply is
applied — `self.navigate(url, replace=False)` to another page,
`self.patch(url)` to another URL of its own route — and
`self.push_event(name, detail)` fires a `CustomEvent` the window hears.
An event handler's return value is its result, what a push's Success
reads. A move to a URL a script mustn't load (`javascript:`, `data:`…)
is dropped, as a Go handler's redirect to one is (the engine logs it in
development); the call goes on. They need an engine taking the `push` cap.

```python
def save(self, form: dict, notes: Notes):
    note = notes.add(form["text"])
    self.navigate(f"/notes/{note.id}")
```

## Forms

A form is a dataclass. A page holds it as a `vuka.Form[T]` field and
renders it with `<ui.Form for={…}>`; the engine keeps it as a Go page's
form is kept — binding what the visitor sends, checking the declared rules
with Go's messages as the visitor goes, keeping what was typed, the error
summary, the dirty state — and runs the submit handler only once every rule
passed, with the checked values as a `T`:

```python
@dataclass
class Signup:
    name: str = vuka.field(label="Full name", validate="max=80")
    email: str = vuka.field(widget="email", validate="email")
    plan: str = vuka.field(widget="radio", choices=[("free", "Free"), ("pro", "Pro")])
    country: str = vuka.field(choices={"tz": "Tanzania", "ke": "Kenya"})
    city: str = vuka.field(depends="country")
    nickname: str | None = vuka.field(help="What we call you")
    agree: bool = vuka.field(label="I accept the terms", validate="required",
                             msg={"required": "Accept the terms to continue"})

    def city_choices(self):            # the city's choices, from the form's values
        return CITIES.get(self.country, [])

@vuka.live("/join")
class Join(vuka.Live):
    signup: vuka.Form[Signup]

    def mount(self):
        self.signup.load(current_user_profile())   # optional: a record to edit

    def save(self, form: Signup, users: Users):
        if users.exists(form.email):
            raise vuka.Invalid(email="That email address is already registered")
        users.create(form)
```

```html
<ui.Form for={signup} onSubmit={save} submitLabel="Join"/>
```

- **What is required follows the type**: a plain `str`, `int` or `float`
  must be filled, `T | None` may stay empty (and is `None`), a `bool` is a
  checkbox (unticked is `False`; `validate="required"` makes it a must),
  `list[str]` a checkbox per choice. `validate` takes the Go form's rules
  (`required`, `min=n`, `max=n`, `len=n`, `email`, `oneof=a b`), `widget`
  its controls (`textarea`, `radio`, `password`, `email`, `numeric`, …).
- **The markup** is the form's own when `<ui.Form>` has none: every field
  and a submit button. Between its tags it is yours, `<ui.Field
  for={signup.email}/>` being one whole field.
- **In a handler** `self.signup` is the form: `self.signup.values` (a
  `Signup`; `self.signup.email` reads and writes it), `dirty`,
  `changed`, `touched`, `errors`, `valid`, `submitted`, `saved`, and
  `load(record)` (a dict, a dataclass or an object: the values the form
  edits and compares with, taken by every control) and `reset()`. The
  templates read the same: `{signup.values.email}`, `if signup.dirty`.
- **On success** the form empties, unless the handler loaded or reset it.
  `vuka.Invalid` answers with errors, shown at their fields and in the
  summary. Without script, the form posts to its page: 422 with its
  errors, 303 once the handler succeeded.
- **Messages** come from the app's catalogue, in the visitor's language:
  `vuka.configure_forms(messages={"sw": {"validate.required": "Weka
  {label}", "form.problem": "Kuna tatizo"}})` (beside `mark_required`,
  `required_attr` and `browser_checks`, a Go app's `ui.Configure`).

## Linking by name

Every route has a name: the one it declares — `@vuka.live("/", name="home")`,
`@vuka.get("/api/export", name="export")` — else its path's, as a Go app
names its folder routes: the segments with dots, parameters left out
(`/orders/{order}/edit` is `orders.edit`), or with them when two paths
need them to differ (`/orders` and `/orders/{order}` are `orders` and
`orders.order`); `/` is `index`. Markup links with Go's builtins, which
the engine checks when the app starts (a name no route has names the
closest one) and writes as a Go page's links:

```html
<a href={route("orders.order", order.id, query{"tab": "items"})}>{order.name}</a>
<p>{routePath("orders", query{"page": 2})}</p>
```

A handler links with `vuka.url(name, …)`: path parameters by name or in
order, any other keyword the query (left out at its zero value), the mount
prefix of the request it serves in front (`vuka.url_path` leaves it out).
`self.navigate` and `self.patch` take a name where they take a URL:

```python
def open(self, id: int):
    self.navigate("orders.order", order=id, tab="items")   # /orders/7?tab=items
```

A name no route has, or a missing parameter, raises in development and in
tests, naming the closest route; otherwise it is logged and the link is `#`.

## Field errors

A check only the handler can make — an email already registered — answers
the form with `vuka.Invalid`:

```python
@dataclass
class Signup:
    email: str

@vuka.live("/register")
class Register(vuka.Live):
    def save(self, form: Signup, users: Users):
        if users.exists(form.email):
            raise vuka.Invalid(email="That email address is already registered", _="Please fix the form")
        users.create(form.email)
```

```html
<form onSubmit={save}>
  <label for="email">Email</label>
  <input type="email" name="email" id="email"/>
  <button>Create account</button>
</form>
```

Each keyword names a control of the form (its `name`) with its message, a
string or a list (the field shows the first); `_` is the form's own; a
mapping takes names that aren't identifiers (`vuka.Invalid({"address.city":
"Enter a city"})`). The page shows them as a Go form does: the message
before its control, the control marked invalid, and the error summary at
the top of the form, where focus moves. They stay until the form is
submitted again; the next submit without errors clears them. The markup
needs nothing for it.

**The page's state doesn't change**: whatever the handler set on `self`
before raising is dropped, and the engine keeps the state it had.
Returning `vuka.Invalid(...)` is the same. Only a form's submit handler
takes field errors; from any other handler (or with an engine without the
`form_errors` cap) it fails the call with code `invalid`.

class Dashboard(vuka.Live):
    title: str = "Orders"
    orders: vuka.Deferred[list] = []                    # the group "orders"
    total: Annotated[int, vuka.defer("orders")] = 0     # loads with "orders" too
    comments: vuka.Deferred[list] = []                  # the group "comments"

    @vuka.loads("orders")
    async def load_orders(self, shop: Shop):            # services injected, as in handlers
        self.orders = await shop.recent(10)
        self.total = len(self.orders)

    @vuka.loads("comments", when="visible")
    def load_comments(self, posts: Posts):
        self.comments = posts.comments()
```

```html
<ui.Await key="orders">
  <slot:pending><p>Loading orders…</p></slot:pending>
  <slot:error let={err}><p role="alert">Orders are unavailable: {err}</p></slot:error>
  <p>{total} orders</p>
  <ul>
    for _, o := range orders {
      <li key={o.id}>{o.number}</li>
    }
  </ul>
</ui.Await>
```

- **`vuka.Deferred[T]`** defers a field into the group of its own name;
  `Annotated[T, vuka.defer("group")]` names the group, so several fields
  load together. A deferred field is ordinary state: until its group has
  loaded it holds its default. It can't also be `vuka.Url` (bound before
  the first render). Group names are identifiers.
- **`@vuka.loads("group")`** marks the group's loader: a `def` or an
  `async def` taking provided services and `vuka.Context`
  (`ctx.call == "load"`), no arguments from the page; it is never an
  event. It runs on an instance built from the page's state, like an
  event, so it reads what `mount` set and what the URL bound. **Only the
  group's fields are taken** from it: anything else it changes is
  dropped.
- **Loads run side by side.** A page's loads run beside each other and
  beside its events, not queued behind them (the engine applies their
  results in order). An `async def` loader holds no worker while it
  awaits; a slow plain `def` loader holds one.
- **Errors.** A loader that raises fails its group only: the await's
  `<slot:error>` shows, with `let={err}` naming the error's message (the
  exception's text in development, `internal error` otherwise, as for
  events). The rest of the page goes on loading and taking events.
- **`<ui.Await key="group">`** shows one group: `<slot:pending>` while it
  loads, `<slot:error>` once its loader failed, the rest once it loaded.
  Both slots are optional.
- **`<ui.Suspense>`** waits for several: `<ui.Suspense for={orders,
  comments}>` names deferred fields and waits for their groups; without
  `for` it waits for the groups of the deferred fields its content reads.
  Its slots are `<slot:fallback>` and `<slot:error>`.
- **Timings.** Both take `wait`, `delay` and `minShow` (`wait="200ms"
  delay="150ms" minShow="400ms"`): `wait` holds the first render up to
  that long for the loaders, so a quick one never shows its fallback;
  `delay` (default 150ms) keeps the fallback invisible that long, so a
  fast load never flashes it (`delay="0s"` shows it at once); `minShow`
  keeps a fallback that did show for at least that long.
- **`when="visible"`** loads the group only once its fallback scrolls
  near the viewport — for sections far below the fold that many visits
  never reach. The engine marks the fallback; nothing else to write.
  The default, `when="mount"`, loads once the page's live socket joins.
- **Mistakes are startup errors**, naming the class or the template's
  file and line: a group with no loader, a loader for a group no field
  defers, two loaders of one group, a deferred `Url` field, an
  `<ui.Await key>` naming no group, a `<ui.Suspense for>` naming a field
  that isn't deferred.

An app deferring fields declares the `deferred` cap in `ready`; an app
deferring none sends the manifest an older engine knows.

## Running

`vuka.run(pages="pages", *, addr=None, dev=None, name=None, workers=None, processes=None)`:

| setting | environment | default |
|---|---|---|
| where the engine listens | `VUKA_ADDR`, else `[server] addr` (`SERVER_ADDR`) | the engine's: `:$PORT`, else `:8080` |
| development (the dev loop, errors in responses, verbose engine logs) | `--dev` or `VUKA_DEV=1` | off |
| the app's name (the page title) | | the script's folder name |
| worker threads running page calls (see [Workers](#workers)) | `VUKA_WORKERS`, else `[server] workers` (`SERVER_WORKERS`) | `min(8, os.cpu_count())` |
| processes serving the app (see [Processes](#processes)); `"auto"` is one per core | `VUKA_PROCESSES`, else `[server] processes` (`SERVER_PROCESSES`) | `1` |
| the engine binary | `VUKA_ENGINE_BIN` | the wheel's, else on `PATH`, else `$GOBIN` / `$GOPATH/bin` / `~/go/bin` |
| the compiler binary | `VUKA_BIN` | the wheel's, else on `PATH`, else `$GOBIN` / `$GOPATH/bin` / `~/go/bin` |
| the build artifact (see [Deploying](#deploying-python-apppy-build)) | `VUKA_BUILD` | `auto` |

Startup is the compile step: every header runs (each `@vuka.live`
validating its class), every markup compiles, and the markup is checked
against the class — an event with no method, a field the class doesn't
have, a non-string key, a `Url` field of a kind a URL can't hold, a
subscribe template naming a missing field. Each is printed with its
`file:line` (and a did-you-mean) and `vuka.run()` exits with status 1.

Then the SDK opens a unix socket, starts the engine with it and the app's
manifest, and answers the engine's calls. Ctrl-C (or SIGTERM) sends the
engine `stop`; the engine closes the live pages and exits, and so does
the app. An engine that exits on its own is restarted, after 0.5s, 1s
and 2s; after three failed restarts in a row the app exits with status 1.

### Styles: app.css and Tailwind

A stylesheet beside the script — `app.css`, else `styles/app.css`, the
files a Go vuka app uses — is the app's: the SDK builds it with the vuka
CLI's `vuka css` into `.vuka/css/app.css` (git-ignored by a `.gitignore`
the CLI writes in `.vuka/`), and the engine links it from every page's
`<head>`.

```css
/* app.css */
@import "tailwindcss";
```

A stylesheet importing `tailwindcss` is compiled by the Tailwind CLI, as
a Go app's is: the classes the pages, the layouts, the components and the project's
Python files use are built (hidden folders, virtualenvs, `node_modules`
and `__pycache__` are left out). The vuka CLI finds Tailwind where it
does for a Go app: `tailwindcss` on `PATH` (`brew install tailwindcss`,
or Tailwind's standalone binary), else `node_modules/.bin/tailwindcss` in
the project; neither Node nor npm is needed with the standalone binary.
A stylesheet without that import is plain CSS, copied as it is, and
needs no Tailwind.

The stylesheet builds once at startup (minified outside development) and
a failure exits with status 1, as a compile error does. Outside
development pages link `/_vuka/app.css?v=<content tag>`, served immutable.
In development pages inline it, and the dev loop builds it again whenever
the stylesheet (or a `.css` beside it, or in `styles/`), a page, a layout
or a module changes; open pages swap the new one in without a reload,
and the engine isn't restarted for it. A failed build prints its error
and the last good stylesheet stays.

### Static files: public/

A `public/` folder beside `pages/` holds the app's static files — images,
fonts, icons, a `robots.txt`, what the stylesheet's `url()`s name. Its
files are served at the root, `public/logo.svg` at `/logo.svg`:

```html
<img src="/logo.svg" alt="Logo" />
```

The engine serves them as a Go app's static files are served: each with
its content type and an ETag, revalidated on each use, or cached for good
(`immutable`) when its name carries a content hash (`logo.3f9a1c2b.svg`);
a folder is its `index.html`, never a listing; dotfiles (but
`.well-known/`) and paths leading out of the folder are 404s. A page or an
endpoint at the same path wins over a file. Each request reads the file
as it is, so an edited or added file is served at once, in development or
not: the dev loop watches nothing there and restarts nothing for it.

### Deploying: `python app.py build`

`python app.py build` compiles the app ahead of time, so the server it
is deployed to needs neither the compiler nor Tailwind:

```console
$ python app.py build
vuka: built counter into .vuka/build (d912c691d546)
```

The script runs up to `vuka.run()` as it does to serve (so the guards,
providers and endpoints it imports register), then every page and layout
compiles and the stylesheet builds, minified, into `.vuka/build/`:

| file | what it holds |
|---|---|
| `manifest.json` | the app's manifest, as the engine takes it |
| `app.css` | the built stylesheet, when the app has one |
| `build.json` | the build's hash, a digest of each input, the SDK and compiler versions, and each markup's compiled form |

The hash covers every `.vuka.html`, `.py` and `.css` file of the app's
folder (pages, layouts, components, error pages, modules, stylesheets),
`vuka.toml`, the files of `islands/` when there is one, the SDK's version
and the compiler the wheel bundles. Hidden folders, virtualenvs,
`node_modules` and `__pycache__` are left out, as `.vuka/` itself is. The
folder is written whole and swapped in, so a failed build leaves the last
one in place, and `.vuka/` is git-ignored.

Outside development, `vuka.run()` hashes the same inputs. When they match
the artifact, the pages come from it and its stylesheet is linked: `VUKA_BIN`
isn't looked up. The pages' Python still runs as it always does and every
startup check (events, fields, layouts, guards, providers) runs against
the artifact. Development never reads the artifact.

| `VUKA_BUILD` | the artifact is |
|---|---|
| `auto` (default) | used when fresh; when stale, a warning names what changed and the app compiles as without one; when missing, the app compiles |
| `required` | used when fresh; missing or stale, `vuka.run()` exits with status 1 |
| `off` | ignored |

A deployment builds in its image (or CI) and sets `VUKA_BUILD=required`,
so an image whose sources drifted from its artifact fails at startup
instead of serving pages it didn't build:

```dockerfile
RUN python app.py build
ENV VUKA_BUILD=required
CMD ["python", "app.py"]
```

### Several replicas

Several copies of the app — each `python app.py` with its engine — can
serve one hostname behind a load balancer. They share what the engine
shares between replicas through a Redis every copy names, in `[server]`
or the environment:

```toml
[server]
relay    = "redis://cache.internal:6379/0"   # SERVER_RELAY; rediss:// over TLS
live_key = "…at least 32 bytes, the same on every replica…"  # SERVER_LIVE_KEY
replicas = 3                                 # SERVER_REPLICAS
```

- `vuka.publish` from any replica reaches the subscribed pages of all of
  them, and drops every replica's cached pages tagged with the topic.
- `vuka.cache.purge(...)` reaches every replica; each keeps its own
  cached pages.
- Presence lists show the members of every replica.
- A cron's tick runs on one replica.
- A page one replica rendered can reconnect to another (`live_key`).

Each replica keeps its own live pages, visitors' sessions and sign-ins,
uploads, and workers: the load balancer keeps a page's socket on the
replica that accepted it, and should send a visitor to one replica
(cookie or address affinity), or a sign-in made on one isn't known on
another. `replicas` above 1 without a `relay`, or a `relay` without a
`live_key`, stops the app at startup with the engine's message. Setting
only the environment variables is enough: the app reads `[server]` when
any of them is set.

### Islands: browser components

An island is a browser component placed in a page: the engine renders
where it goes, and the browser mounts it there — a chart, a date picker,
anything that needs JavaScript in the page. Islands live in `islands/`
beside `pages/`, one file each, named by the file: `islands/Counter.ts`
is `<Counter/>` in a page's markup. A `.ts`/`.js` module exporting
`mount(el, props, ctx)` needs nothing installed; React (`.tsx`/`.jsx`),
Vue (`.vue`) and Svelte (`.svelte`) components work too, with their
packages in the app's `node_modules` (Vue and Svelte need Node, as for a
Go app).

```ts
// islands/Counter.ts
interface Props {
  count: number
  label: string
  onPick?: (choice: { day: string; count: number }) => void
}

export function mount(el: HTMLElement, props: Props) {
  let current = props
  const button = document.createElement("button")
  const show = () => { button.textContent = `${current.label}: ${current.count}` }
  button.addEventListener("click", () => current.onPick?.({ day: "mon", count: current.count }))
  el.replaceChildren(button)
  show()
  return {
    update(next: Props) { current = next; show() },  // new props, no remount
    unmount() {},
  }
}
```

```html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live()
class Board(vuka.Live):
    count: int = 1
    picked: str = ""

    def inc(self):
        self.count += 1

    def pick(self, choice: dict):
        self.picked = f"picked {choice['day']} at {choice['count']}"
</script>

<main>
  <ui.Island>
    <ui.Template fallback><p>Loading the counter…</p></ui.Template>
    <Counter count={count} label="Clicks" onPick={pick} client:load />
  </ui.Island>
  <p>{picked}</p>
  <button onClick={inc}>+1 from the server</button>
</main>
```

The tag is the one a Go page writes for an imported component:

- **Props** are attributes: a state path (`count={count}`), read when the
  page renders, or a literal (`label="Clicks"`). They are checked at
  startup against the props the component declares in its own types — a
  prop it doesn't have, or a literal of the wrong type, is a compile error
  with its `file:line` and a did-you-mean.
- **Live props**: when an event or a broadcast changes the state, the
  page's patch carries the island's new props and the mounted component
  gets them through `update`, keeping its own state — it is never
  remounted. `once` keeps the first render's props.
- **Function props** (`onPick={pick}`, a Vue `defineEmits` too) name a
  method of the page: calling the function in the browser runs it, with
  the call's first argument as its one argument.
- **Strategies**: `client:load`, `client:idle`, `client:visible` (the
  default; `client:visible={"200px"}` widens it), `client:media={"(max-width:
  600px)"}`, `client:only`. Content between the tags is the component's
  own children; `<ui.Island>` with a `<ui.Template fallback>` adds what
  shows until it mounts.

The SDK builds the folder with the vuka CLI's `vuka islands` — the
build `vuka build` and `vuka run` give a Go app's islands — into
`.vuka/islands` (git-ignored), and the manifest's `islands` names it; the
engine serves the chunks as a Go app's (outside development by their
content's name, cached for good). The build runs once at startup
(minified outside development; a failure exits with status 1). In
development the dev loop builds it again when a file of `islands/`
changes and checks every page against it anew; the engine follows the
built folder without restarting, and the next load of a page mounts the
new build. The CLI also writes `vuka-island.d.ts`, the types of the
`vuka:island` helper module, beside the script.

### Development: the dev loop

`python app.py --dev` (or `VUKA_DEV=1`) runs the app in development: the
engine gets `--dev` (errors in responses, verbose logs), and the SDK
watches the app's files and rebuilds it as you save, without the process
exiting:

```console
$ python app.py --dev
vuka: compiling 2 pages… done (210ms)

  vuka v0.1.0  dev — 2 pages  ready in 430ms

  ➜  Local:   http://localhost:8080

vuka: reloaded pages/index.vuka.html (43ms)
vuka: pages/index.vuka.html:24: the markup binds the event nope, but Counter has no method nope
vuka: restarting engine… (manifest changed) done (12ms)
vuka: reloaded pages/index.vuka.html (41ms)
vuka: reloaded labels.py (68ms)
```

**The console**: on a terminal the engine's listen line and the SDK's
own become one banner, printed once per process; an engine restarted at
the same address prints nothing, at another one a single `➜  Local:` line.
A stage past 0.3s shows in place with a `(n/m)` counter, past 1s as a
heartbeat (`vuka: still compiling pages/index.vuka.html… 3s`), the way a
slow rebuild does too; the engine's log lines lose their timestamps in
development. Piped (or `TERM=dumb`), every line is plain and sequential —
`vuka: serving counter on http://localhost:8080 (2 pages)` and the
engine's lines as it wrote them. `NO_COLOR` turns colour off.

**What is watched**: every `pages/**/*.vuka.html`, every file of
`islands/`, and every project module the app has imported — a module whose file is in the script's
folder (installed packages, `site-packages` and hidden folders such as
`.venv` excluded). The watcher polls modification times and sizes every
0.25s (stdlib only, no dependency) and rebuilds once the files have been
calm for 0.1s, so an editor's multi-write save is one rebuild.

**What a save rebuilds**, while the running build keeps serving:

| you edit | the rebuild |
|---|---|
| a page | that page's header runs again and its markup recompiles; the other pages are kept as compiled; the manifest is rebuilt |
| a project module | every project module is dropped from `sys.modules`, every page loads afresh (so the headers import the new code) |
| the script (`app.py`) | the same check, then the process starts again (`os.execv`, same pid and terminal) |
| an island (a file of `islands/`) | the islands build again (`vuka islands`), every page is checked against them again; the engine serves the new build without a restart |

A rebuild that fails — a Python error in a header or module, a template
error, a markup/class mismatch — prints its error with `file:line` (red on
a terminal) and changes nothing: the last good build keeps serving until
the next save. A broken app at startup waits for a fix the same way
instead of exiting.

**What a good rebuild restarts, and what survives:**

- **The manifest is unchanged** (a handler's body, a module's logic, a
  field's default): the worker takes the new classes and the engine keeps
  running. No downtime; every open live page keeps its state, and its next
  event runs the new code.
- **The manifest changed** (markup, a field, an event, a route, a key): the
  engine restarts with the new manifest. The new engine is started and
  connected while the old one serves; then the old one gets `stop` (its
  live pages close) and the new one gets `ready`, binding the same address.
  Two engines can't hold one address, so this is the closest hand-off the
  protocol allows: requests in the gap between the old engine's stop and
  the new one's listen are refused — about 15ms on a laptop for the
  example. Open live pages reconnect and rejoin the new engine (one signing
  key, `VUKA_DEV_LIVE_KEY`, is shared by every engine of the session), which
  mounts them again with the new markup: URL-bound fields come back from the
  URL, other state starts over from `mount`.
- **The script changed**: the engine stops and the process starts again —
  every page remounts, and the gap is Python's startup plus the full compile.

A `:0` address is pinned to the port first bound, so the URL stays the
same across restarts.

Module reloading is in-process: code the old modules already started — a
thread, a timer, a connection — keeps running the old code until the
process restarts (edit the script to restart it). `--dev` stays in
`sys.argv`, so a script with its own argument parser should accept it.

### How calls run

The host holds nothing between calls: each `mount`, `update`, event, `info` or load builds
a fresh instance from the state the engine sends, runs your method, and
sends the fields back as the new state. The calls run on a pool of
worker threads (next section). Services built per thread (`scope="worker"`)
and shared singletons fit that pool (see Services).

When a handler raises, the event fails and the page keeps its previous
state. The traceback goes to stderr; the page sees the exception's text
in development (`VUKA_DEV=1`) and `internal error` otherwise.

### Workers

Page calls run on up to `workers` threads (`vuka.run(workers=N)` or
`VUKA_WORKERS`; default `min(8, os.cpu_count())`).

- **Ordering.** Calls of one session — one live page — never run at the
  same time and run in the order they arrived, so an event always sees the
  state the previous call left. Calls of different sessions run side by
  side. A page's `mount` is its session's first call. A deferred group's
  load is the exception: it runs beside its session's calls.
- **Workers wake when calls stall.** One worker takes every call while
  calls finish promptly; when calls are queued and none has finished for
  0.5ms (the running ones are waiting on a database, an HTTP call, a
  lock), another worker is woken, up to `workers`. Handlers that wait on
  I/O overlap; handlers that only compute stay on one thread, where they
  run fastest under the GIL.
- **When to raise it**: handlers that wait on I/O, under concurrent load —
  `workers` is how many such calls can be waiting at once before the rest
  queue. `workers=1` runs every call on one thread in arrival order.
- **Shared state needs a lock now.** Two pages' handlers may run at the
  same time, so module-level state they both change (a global list, a
  counter, a client that isn't thread-safe) needs a `threading.Lock`, or
  `workers=1`. The page's own fields are per call and need nothing.
- **The GIL**: threads overlap I/O, not Python computation. CPU-bound
  handlers run in parallel on a free-threaded Python (3.13t and later), or
  on a GIL build across [processes](#processes).
- `vuka.publish` from a handler is sent without waiting for the engine's
  reply (the publishing page's own `info` is ordered behind the running
  call), so it can't deadlock whatever the pool's size; from any other
  thread it waits for the reply.

### Processes

`vuka.run(processes=4)` (or `VUKA_PROCESSES=4`, or `processes = 4` under
`[server]`; `"auto"` is one per core) serves the app from four processes:
the one you started and three worker processes forked from it right after
the app loaded, each with its own pool of `workers` threads. The engine
schedules every call over all of them, as Go's scheduler runs goroutines:
one queue, any free process takes the next call, and a page's calls still
run one at a time in the order they were made — whichever process runs
each. The page's state lives in the engine, so any process can answer any
page. Handlers that compute (rendering a big table, crunching numbers) then
use as many cores as there are processes. App code changes nothing.

**Everything module-level is per process.** Read this before turning it on:

- **Globals and caches**: each process has its own copy of what the app's
  modules hold. A dict used as a cache is N caches; a counter is N
  counters. Keep anything shared in the database (or another store all
  processes reach).
- **Singleton services** (`@vuka.provide`) are built once *per process*:
  a database pool per process, so N processes open up to N times its
  connections — size the pool (and the database's limit) for that.
- **Threads** started at import run in the main process only; worker
  processes start none. Timers and background jobs belong in a
  [cron](#crons), which the engine runs once per tick on one process.
- **What the engine holds is shared**: pages' state, the visitor's
  session, the [page cache](#the-page-cache) (a `vuka.cache.purge` from any
  process purges it for all), `vuka.publish` (a publish from any process
  reaches every subscribed page).

A worker process that dies is replaced at once and the line saying so goes
to stderr (`vuka: worker process 4312 exited (signal 9) after 812.4s;
starting another`); calls it was running fail as a raising handler's do
(the page keeps its state), every other call goes to the others meanwhile.
Ctrl-C (or SIGTERM to the main process) stops the engine, then every
worker process. Under `--dev` the app runs as one process, with a note:
the dev loop reloads code in place, which one process sees. `vuka.testing`
is one process too. Windows (no `fork`) runs as one process, with a note,
as does an engine predating the `processes` call.

### Async handlers

Any function the app hands over may be an `async def`: `mount`, `update`,
`info`, events, endpoint functions, guards and providers. There is no
decorator and no mode to switch; each function is run as what it is.

```python
@vuka.live("/weather/{city}")
class Weather(vuka.Live):
    city: vuka.Url[str] = ""
    temp: float = 0.0

    async def mount(self, api: WeatherApi):
        self.temp = await api.current(self.city)

    async def refresh(self, api: WeatherApi):
        self.temp = await api.current(self.city)
```

- **One event loop.** Async functions run on a single asyncio loop, on a
  thread of its own, started the first time something async runs. A
  call's synchronous part (finding the page, building its instance) runs
  on a worker; then the coroutine goes to the loop and the worker goes
  back to the pool. **An awaiting call holds no worker**: a thousand pages
  waiting on the network cost a thousand coroutines, not a thousand
  threads — with `workers=1` as with 8.
- **Ordering is unchanged.** A session's calls still run one at a time in
  arrival order, whichever mix of plain and async they are: the session's
  next call starts only once the async one has finished and been answered.
  Other sessions' calls run meanwhile.
- **`vuka.Context`, errors and `vuka.publish` are the same.** An exception
  from a coroutine fails the call as a plain handler's does. `vuka.publish`
  is a plain call from a coroutine too: it sends at once and never waits.
- **Never block inside `async def`.** The loop is shared: a coroutine that
  blocks — `time.sleep`, a blocking database driver, `requests`, heavy
  computation — stalls every other async call in the process until it
  returns. Blocking work belongs in plain (`def`) handlers, where the
  worker pool absorbs it; in an `async def`, await an async library
  instead (`asyncio.sleep`, an async driver or client).
- Reserved: `vuka.spawn(coro)`, for a coroutine that outlives its call,
  is not in this version.

## Streams and presence

### Streams

A list that grows while the page is open — a chat, a log, a feed — is a
`vuka.Stream`: the engine sends its rows to the page and forgets them, so
each event's reply carries the rows that changed, never the list, and the
page costs the server the same with ten rows or ten thousand.

```html
<script lang="python">
import vuka


@vuka.live("/feed")
class Feed(vuka.Live):
    count: int = 0
    messages: vuka.Stream[dict]          # rows keyed by "id"

    def mount(self):
        self.messages.insert(*load_recent())
        self.count = 50

    def post(self, form: dict):
        row = save(form["text"])
        self.count += 1
        self.messages.insert(row)        # the reply carries this row alone

    def remove(self, id: int):
        self.count -= 1
        self.messages.delete(id)         # …and this key alone
</script>

<ul class="log">
  for _, m := range messages.Rows() {
    <li key={m.id}>{m.text} <button onClick={remove(m.id)}>x</button></li>
  }
</ul>
```

In a handler the field queues operations, which apply in order:
`insert(*rows)` (at the end; a row whose key the page shows is updated in
place), `prepend(*rows)`, `insert_at(i, *rows)`, `delete(*keys)` (a key,
or a row standing for its key), `reset(*rows)` (replace every row) and
`limit(n, trim=None)`. A row is a dict or a dataclass with the stream's
key. `vuka.Stream(key="uid", limit=200, trim="end")[Row]` sets the key
path, the most rows the page keeps and the end the limit trims.

The rows aren't the server's, so a handler can't read or count them: keep
a count in a field beside the stream. The container is the loop over
`messages.Rows()`, all its element holds, each row one element with a
`key`; the compiler reports anything else (E0353, E0354, E0355), as it
does for Go pages.

### Presence

A page joins a topic's members with `self.track(topic, key, **meta)` and
leaves with `self.untrack(topic)`, or when it closes. A `vuka.Presence`
field lists a topic's members, `[{"key": …, "metas": [meta, …]}, …]` by key
(a meta per page tracking under it), filled by the engine as the page
renders:

```html
<script lang="python">
import vuka


@vuka.live("/rooms/{room}", subscribe="room:{room}")
class Room(vuka.Live):
    room: vuka.Url[str] = "lobby"
    user: vuka.Url[str] = ""
    topic: str = ""
    online: vuka.Presence(field="topic")   # or vuka.Presence("lobby")

    def mount(self):
        self.topic = f"room:{self.room}"
        self.track(self.topic, self.user, name=self.user.title())

    def presence_diff(self, topic, joins, leaves):
        ...                                   # optional: who came and went
</script>

<ul class="online">
  for _, p := range online {
    <li key={p.key}>{p.key}</li>
  }
</ul>
```

Every page showing the list renders again when someone joins or leaves. A
page subscribed to the topic also gets `presence_diff(self, topic, joins,
leaves)`, each a dict of key → `{"metas": […]}`. The list is the engine
process's: with several engines behind a relay, each lists the pages it
serves, while the diffs reach every one. Handlers see the presence field
as an empty list; it is the engine's, never state.

## v0 limits

- **No computed broadcast key.** A `key(self)` method is a startup error:
  the v0 manifest carries a constant key (or a state path), so use
  `@vuka.live(key="…")`.
- **An older engine** (one whose `ready` reply lists no caps) takes
  neither the update call nor resubscribing: a URL change of the same
  route remounts the page, subscriptions are those of its mount, and
  `self.subscribe` outside `mount` is ignored with a warning.
- **A handler can't read a signal.** `vuka.State[T]` fields are the
  browser's; reading `self.<signal>` in a handler raises at the call (a
  startup check would have to read the handler's body). `vuka.Prop[T]` is
  reserved for embedded components.

- **No browser signals yet.** `vuka.State[T]` waits for milestone 2
  engine support (the manifest's "signal" kind); using it, or importing
  it, is a startup error saying so. `vuka.Prop[T]` is reserved for
  embedded components.
- **Islands read no browser signals yet.** A `vuka.State[T]` prop (an
  island reading and writing page state in the browser, Go's state props)
  waits for browser signals; props are the page's server state, one way,
  and function props call the page.
- One routed live component per page.
- The template language for host pages is the IR v0 subset: state paths
  and literals in holes, `if`/`else`, `for _, it := range items` loops,
  event bindings, form submits, JS command chains and signals. The
  compiler names any construct outside it.

## The example

[`examples/counter`](examples/counter) is a counter (`/`) and a broadcast
feed (`/feed`) that every open feed page shares: posting publishes to the
`feed` topic and every subscribed page's `info` adds the post. A ticker
thread (`ticker.py`) publishes to the same topic every few seconds. `api.py` adds two endpoints: `GET /api/hello/{name}?times=2` and
`POST /api/feed` (`{"text": "…"}`), a webhook that posts to the feed.

```console
$ cd examples/counter && python app.py
vuka: serving counter on http://localhost:8080 (2 pages)
```

`FEED_TICK=0` turns the ticker off; `VUKA_DEV=1` turns on development.

[`examples/islands`](examples/islands) is the island above: a page placing
`islands/Counter.ts`, whose count is the page's state and whose clicks
call the page's `pick`.

[`examples/shop`](examples/shop) has layouts and guards: a `default`
layout (the title, and a footer reading the page's count) around a
`panel` layout around the home page, and an account page behind
`signed_in` and `owner` (`/accounts/7?user=ann` passes, `/accounts/7`
redirects to `/login` flashing "Sign in first", `/accounts/8?user=ann`
is refused with `errors/default.vuka.html`, an unknown path gets
`errors/404.vuka.html`), a `save` button flashing "Saved", and
`POST /orders` (`orders.py`) flashing "Order placed" on its 303 back to `/`.

## Tests

```console
$ pip install -e '.[test]'
$ pytest
```

The unit tests need no Go binaries: the manifest test compiles against
checked-in IR (`tests/fixtures/ir`), and the supervision tests run a
Python stand-in for the engine. `tests/test_e2e.py` starts the example with
`python app.py`, loads and joins its pages over HTTP and the live socket,
clicks, posts to the feed, and stops it with SIGINT; it runs when
`VUKA_ENGINE_BIN` and `VUKA_BIN` are set or when the installed package is a
platform wheel, and is skipped otherwise.
`tests/test_e2e_layouts.py` does the same with `examples/shop`: layouts
around its pages, guards passing, redirecting and refusing, over HTTP
and a live navigation.
`tests/test_e2e_templates.py` serves an app with a component in a loop
with children, clicks an event bound inside it, and edits it under
`--dev`.
`tests/test_dev_e2e.py` runs a copy of the example with `--dev`, edits a
page (the new markup is served, a page rendered before the restart rejoins
the new engine), breaks it (the error is printed, the last good page keeps
serving), fixes it and edits a module it imports.
`tests/test_css_e2e.py` serves a copy of the example with an `app.css`:
the page links the built stylesheet and serves it (plain CSS, and
Tailwind when `tailwindcss` is on `PATH`), and `--dev` swaps an edited one
in.
`tests/test_build_e2e.py` builds copies of both examples with
`python app.py build` and serves them from the artifact with `VUKA_BIN`
pointing nowhere, then edits a page: refused with `VUKA_BUILD=required`,
compiled with a warning otherwise.

`tests/test_config_e2e.py` serves an app reading `vuka.toml`: a section's
values through the layers in a handler (injected and by its handle) and a
key by `vuka.config.get`, a typo stopping it at startup with the engine's
message, `--config-dump`, and `--dev` picking up an edited `vuka.toml`.

`tests/test_islands_e2e.py` serves a copy of `examples/islands`: the
island's host element and its built chunk, a page event patching its
props, its function prop calling the page, a `--dev` rebuild served by
the running engine, a page checked against an edited island, and a
broken island failing startup.

`tests/test_public_e2e.py` serves a copy of the example with a `public/`
folder, with and without `--dev`: `public/logo.svg` at `/logo.svg` with its
type, ETag and caching, a hashed name immutable, 404s for a missing file, a
dotfile and a path out of the folder, the page winning at `/`, and an
edited file served at once.

`tests/test_testing.py` tests `vuka.testing` with itself against the
example and pages written for the test; it runs when the binaries are found
as `vuka.run()` finds them (`PATH` and the Go bin dirs too), and is skipped
otherwise. `tests/test_markup.py` covers its HTML helpers and live-socket
messages without the binaries.

## Testing

`vuka.testing` tests an app's pages against the real engine: it loads the
app as `vuka.run()` does (the same compile step, the same binaries, found
the same way) and serves it on a free local port for the length of a
test. `app.get` renders a page over HTTP; `app.join` opens its live
socket as the browser's runtime does, sends events, and keeps the page's
HTML current from the engine's patches.

```console
$ pip install 'vuka[testing]'   # websockets, for joining live pages
```

```python
# tests/test_pages.py
from pathlib import Path

import pytest

import vuka.testing

APP = Path(__file__).resolve().parent.parent   # the folder holding pages/

pytestmark = vuka.testing.requires_engine     # skip when the binaries aren't installed


@pytest.fixture(scope="module")
def app():
    with vuka.testing.start(APP) as a:
        yield a


def test_first_render(app):
    page = app.get("/?step=7")
    assert page.status == 200
    assert page.find("p.count").text == "0"
    assert page.find("button.step").text == "+7"


def test_click(app):
    live = app.join("/")
    live.click("add", 1)                       # waits for the reply; its patch is applied
    assert live.find("p.count").text == "1"
    with pytest.raises(vuka.testing.EventError, match="isn't a int"):
        live.click("add", "many")


def test_feed(app):
    a, b = app.join("/feed"), app.join("/feed")
    a.submit({"text": "hello"})                # the page's one form with a submit handler
    b.expect("<li>hello</li>")                 # a broadcast's patch: wait for it
    app.publish("feed", {"id": 1, "text": "from the test"})
    b.expect("from the test")
```

**`vuka.testing.start(app=".", *, name=None, dev=False, env=None)`** →
`TestApp`, started. `app` is the app's folder (the one holding `pages/`)
or the pages folder; a startup problem raises `vuka.VukaError` with its
`file:line`, as `vuka.run()` prints it. `dev=True` gives the engine
`--dev`; `env` adds variables to the engine's environment. Use it as a
context manager, or call `close()`: the live pages close and the engine
gets the protocol's `stop`.

| `TestApp` | |
|---|---|
| `get(path, *, headers=None)` | the HTTP render: a `Page` with `status`, `headers`, `html`; any status returns |
| `join(path)` | a `LivePage`: the page rendered, its live socket joined |
| `publish(topic, data)` | a broadcast, as `vuka.publish`; returns once the engine took it |
| `run_cron(name)` | the cron run now by the engine, as its scheduler runs it at a tick; returns once the run is done, raises `vuka.testing.CronError` when it raised |
| `url(path)`, `base` | the app's address |

| `LivePage` | |
|---|---|
| `click(handler, *args)` | a click on an element bound to `handler(args…)`; waits for the reply |
| `submit(fields, handler=None)` | a form submit (`{"name": value}` or a list of values); without `handler`, the page's one form with a submit binding |
| `event(handler, *args, event="click", form=None)` | any event; `handler` is the method's name, or a whole `"c1:add"` target |
| `patch(url)` | another URL of the page's route, the page kept (its `update`) |
| `upload(field, data, *, name=None, content_type=…)` | a file sent to an upload field, as a browser's form sends it: `data` is bytes or a path; returns the engine's answer with its `status` (`{"status": 200, "ref", "name", "size"}`, or `{"status": 413, "error": "max"}`) |
| `expect(text, timeout=5)`, `expect_not(text, …)` | wait until `text` is (or isn't) in the page, as patches arrive |
| `html`, `messages`, `instance` | the page's current HTML, every message the engine sent, its live instance id |

An event whose reply carries an error — the handler raised, an argument
didn't convert, no such handler — raises `vuka.testing.EventError`
(an `AssertionError`) with the text the page got; the page keeps its
state. A raising handler's error is its exception's type and text, as in
development. An event method returns once its reply arrived and was
applied; a broadcast reaches the page whenever the engine sends it, so
wait for it with `expect`.

`Page` and `LivePage` read their HTML with a few stdlib helpers, not a
DOM: `find(selector)` / `find_all(selector)` (a tag, `#id`, `.class`,
`[attr]`, `[attr=value]`, compounds such as `button.step`, and
descendants such as `main p.count`) return `Element`s with `tag`,
`attrs`, `attr(name)`, `classes`, `html`, `inner_html` and `text`;
`page.text` is the page's text (tags dropped, whitespace collapsed); and
`"x" in page` looks in both the markup and the text.

**The page's Python runs in the test's process.** The harness supervises
the engine binary, as `vuka.run()` does, and answers the engine's calls
on a worker thread of the test's own process — the same worker
`vuka.run()` uses. So the test and the handlers share modules: what a
test patches or sets in a module (a fake, a stub, a counter) is what the
handlers see, and what the handlers write the test can read. `vuka.publish`
called from a handler or a thread reaches the most recently started test
app. Each `TestApp` has its own engine and port; they can run side by
side, but keep one per test module (a module-scoped fixture) unless a
test needs a fresh one: startup compiles every page.

`vuka.testing.requires_engine` is a pytest mark skipping a test (or, as
`pytestmark`, a module) when the engine or the compiler isn't installed;
`vuka.testing.available()` is the same check as a bool. Without the mark
`start` raises `vuka.VukaError` saying what's missing.

## Building the wheels

```console
$ pip install build
$ python scripts/build_wheels.py                  # the host's platform
$ python scripts/build_wheels.py darwin/amd64 linux/arm64 windows/amd64
$ python scripts/build_wheels.py all
```

For each GOOS/GOARCH target the script `go build`s both binaries
(`CGO_ENABLED=0`, so they are static) into `src/vuka/_bin/` (gitignored),
builds the wheel with `python -m build --wheel`, checks its tag and
contents, and empties `src/vuka/_bin/` again. Wheels land in `dist/`.

**Tagging.** The wheel is tagged by a hatchling build hook
(`hatch_build.py`): when `src/vuka/_bin/` holds binaries it marks the
wheel non-pure and tags it `py3-none-<platform>` from
`VUKA_WHEEL_PLATFORM`, which the script sets per target
(`macosx_12_0_arm64`, `macosx_12_0_x86_64`,
`manylinux_2_17_x86_64.manylinux2014_x86_64.musllinux_1_2_x86_64`, the
aarch64 equivalent, `win_amd64`). Without binaries the wheel is the pure
`py3-none-any` one. The sdist never carries binaries.

**Pinning.** The binaries' versions are pinned in `scripts/gopins/go.mod`,
a module that only holds the two as `tool` dependencies (with its
`go.sum`); the script builds them from there, so every wheel of a commit
carries the same engine and compiler, built against one shared set of
dependencies. To move the pins:

```console
$ cd scripts/gopins
$ go get -tool github.com/vuka-lang/web/v2/cmd/vuka-engine@main   # or @vX.Y.Z
$ go get -tool github.com/vuka-lang/vuka/cmd/vuka/v2@main
$ go mod tidy
```

The `go` line of that go.mod is the Go version CI builds with.

**CI.** `.github/workflows/wheels.yml` (manual dispatch, `v*` tags, and
pull requests touching the build) builds one wheel per platform, installs
it into a fresh venv on a runner of that platform, and runs the test suite
against it with no binary overrides — so the end-to-end test runs on the
bundled binaries, and the job fails if it is skipped. The macOS x86_64
wheel is cross-compiled on the arm64 runner and tested with an x64 Python
under Rosetta; the Windows wheel gets the smoke check
(`scripts/smoke_wheel.py`) only. The wheels are uploaded as workflow
artifacts. `.github/workflows/release.yml` calls it on a `v*` tag, builds
and checks the sdist beside the wheels, and publishes them all to PyPI
with Trusted Publishing; RELEASING.md is the maintainer's checklist.

## License

MIT
