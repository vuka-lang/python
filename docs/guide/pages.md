# Pages and Live State

[[toc]]

A page is what a visitor opens: a list of orders, a profile, a chat room.
In vuka a page is one `.vuka.html` file under `pages/`. It starts with a
`<script lang="python">` header declaring a class — the page's state and
the methods that change it — and the rest of the file is the markup that
shows that state. The engine serves the page, keeps its state between
calls, and calls your class only when something happens that your code
must answer.

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live()
class Pets(vuka.Live):
    pets: list = [{"id": 1, "name": "Rex"}, {"id": 2, "name": "Tom"}]
    filter: vuka.Url[str] = ""
    adopted: int = 0

    def adopt(self, id: int):
        self.pets = [p for p in self.pets if p["id"] != id]
        self.adopted += 1
</script>

<main>
  <h1>Pets ({adopted} adopted)</h1>
  <ul>
    for _, p := range pets {
      <li key={p.id}>{p.name} <button onClick={adopt(p.id)}>Adopt</button></li>
    }
  </ul>
</main>
```

Three things happen here. The plain annotated fields (`pets`, `adopted`)
are server state: the engine keeps them for every open copy of the page.
In a loop, each element's `key` names the row's identity — a field of the
row (`p.id`), or the item itself (`key={tag}`) when the list holds strings
or numbers — so the engine can patch rows in place.
`filter` is bound from the URL (`/?filter=r`). And `adopt` is an event: the
button sends it over the page's live socket, the engine calls the method
with the page's current state, renders the page again and patches the
browser with what changed.

## Files and routes

`vuka.run()` loads every `pages/**/*.vuka.html` beside the script. A
page's route comes from its place in the folder:

| file | route |
|---|---|
| `pages/index.vuka.html` | `/` |
| `pages/rooms/index.vuka.html` | `/rooms` |
| `pages/rooms/view.vuka.html` | `/rooms/view` |

`@vuka.live("/x")` sets the route explicitly. Path parameters are written
`{name}`, and a `vuka.Url` field of the same name receives them:

<!-- docs:app room -->
```vuka-html
<!-- pages/room.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/rooms/{room}")
class Room(vuka.Live):
    room: vuka.Url[str] = ""
</script>

<h1>Room {room}</h1>
```

### The header

- The file's **first element** is `<script lang="python"> … </script>`, and
  there is at most one. A `<script>` without `lang="python"` is a browser
  script and belongs in the markup.
- The header runs as a real Python module under the page file's own name,
  with its lines where they are in the file, so tracebacks, `inspect` and
  your editor all point into the `.vuka.html`.
- The **markup** after it is vuka's template language. The `vuka`
  compiler turns it into the form the engine renders, and its errors name
  the page's own `file:line:col`.

Startup is a compile step: every header runs, every markup compiles, and
the markup is checked against its class. An event with no method, a field
the class doesn't have or a subscribe template naming a missing field is
reported with its `file:line` and a did-you-mean, before anything serves.

## Fields

A plain annotated field is server state. Handlers change it by assigning
to `self`, and the engine keeps the new value for the page's next call.

```python
import vuka


@vuka.live("/orders")
class Orders(vuka.Live):
    status: str = "open"
    page: int = 1
    total: float = 0.0
    archived: bool = False
    rows: list = []
    note: str | None = None
    _cache: dict = {}  # starts with _: not state
```

The annotation decides the field's kind: `str`, `int`, `float` and `bool`
are themselves, and anything else (`list`, `dict`, a dataclass) holds any
JSON value. `Optional[T]` (or `T | None`) is `T`'s kind with null allowed.
Defaults are copied for each call, so `rows: list = []` is safe. Fields
whose names start with `_` are not state.

Each call builds a fresh instance from the state the engine sends, runs
your method, and sends the fields back. Nothing lives on the instance
between calls — the engine is where the page's state is.

### URL fields: `vuka.Url[T]`

`vuka.Url[T]` binds a field from the page's URL before `mount` runs: a
path parameter of the field's name, else a query parameter. A parameter
absent from the URL leaves the default. `vuka.Url("other")[T]` binds the
parameter `other` instead. `T` is `str`, `int`, `float` or `bool`.

The engine converts the value itself. A path parameter that doesn't
convert answers 404, a bad query parameter 422, both without calling your
code.

## Events

Events are the class's public methods: every method whose name doesn't
start with `_`, except the lifecycle names `mount`, `update`, `info`,
`on_change`, `presence_diff`, `key`, `subscribe`, `unmount`, `track` and
`untrack`. The markup binds them by name:

```vuka-html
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

<main>
  <p>{count}</p>
  <button onClick={add(1)}>+1</button>
  <button onClick={add(step)}>+{step}</button>
  <button onClick={reset}>reset</button>
</main>
```

Arguments are converted to the parameters' annotations: `int`, `float`,
`str`, `bool`, `list[T]`, `dict[str, T]` or a dataclass. An argument that
doesn't convert fails the event, and the page keeps its state.

### Reading the element

An argument may read the element the event fires on, in the browser, as
the event fires: `this.value` for an input's text, `this.checked` for a
checkbox, and `this.dataId` for a `data-id` attribute (an attribute's
dashed name in camelCase).

```vuka-html
<script lang="python">
import vuka


@vuka.live()
class Shipping(vuka.Live):
    query: str = ""
    shipped: list = []
    orders: list = [{"id": 1, "name": "Order 1"}, {"id": 2, "name": "Order 2"}]

    def search(self, text: str):
        self.query = text

    def ship(self, id: int, on: bool):
        self.shipped = [i for i in self.shipped if i != id] + ([id] if on else [])
</script>

<main>
  <input onInput={search(this.value)}/>
  for _, o := range orders {
    <label key={o.id}>
      <input type="checkbox" onChange={ship(o.id, this.checked)}/> {o.name}
    </label>
  }
</main>
```

### Forms as one argument

A form's submit arrives as one object of its fields, so a dataclass
parameter receives it whole:

```vuka-html
<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class Post:
    text: str


@vuka.live()
class Board(vuka.Live):
    posts: list = []

    def save(self, form: Post):
        self.posts = self.posts + [form.text]
</script>

<form onSubmit={save}>
  <input name="text"/>
  <button>Post</button>
</form>
```

For validated forms with field errors, see [Forms](/guide/forms).

An event's return value is its result, which a JS command's
[`Push`](#js-command-chains) can read. Services and the call's
`vuka.Context` are injected into any parameter annotated with them — see
[Services](/guide/services).

## Lifecycle

**`mount(self)`** runs when a page is opened, after the fields are set from
their defaults and the URL. It fills the rest of the state: rows from a
database, the signed-in user's name.

**`update(self)`** runs when the browser moves to another URL of the same
route — `/rooms/a` to `/rooms/b`, or another query. The page is kept: its
state is as it was, with the `Url` fields bound again from the new URL,
and `update` adjusts the rest. Without `update`, the state passes through
as bound.

```python
import vuka


@vuka.live("/orders/{status}")
class OrderList(vuka.Live):
    status: vuka.Url[str] = "open"
    rows: list = []

    def mount(self):
        self.rows = load_orders(self.status)

    def update(self):
        self.rows = load_orders(self.status)


def load_orders(status: str) -> list:
    return [{"id": 1, "status": status}]
```

## Broadcasts

A page that should change when something happens elsewhere — a new post in
a feed, an order shipped by a colleague — subscribes to a topic, and any
code in the process publishes to it.

```vuka-html
<script lang="python">
import vuka


@vuka.live("/feed", subscribe="feed", key="")
class Feed(vuka.Live):
    items: list = []

    def post(self, form: dict):
        vuka.publish("feed", {"text": form["text"]})

    def info(self, topic, data):
        self.items = [data] + self.items[:19]
</script>

<form onSubmit={post}>
  <input name="text"/>
  <button>Post</button>
</form>
<ul>
  for _, it := range items {
    <li>{it.text}</li>
  }
</ul>
```

- **`subscribe=`** declares the page's topics: a string or a tuple of them,
  each possibly a template over the page's fields
  (`subscribe="room:{room}"`), checked at startup. Templates are expanded
  at mount and again after every call; when the expansion changes — a URL
  update moving `room`, a handler assigning it — the page leaves its old
  topics and joins the new ones.
- **`self.subscribe(topic, …)`** joins computed topics from `mount`,
  `update`, an event or `info`. When a page resubscribes it keeps only the
  topics the current call names, so name computed topics again in the
  handler that changes them.
- **`info(self, topic, data)`** runs when a subscribed topic gets a
  publish; the page then renders again. A class without `info` ignores
  broadcasts.
- **`vuka.publish(topic, data)`** broadcasts from anywhere in the process:
  a handler, a thread, a timer. `data` is any JSON value. Outside a
  handler it waits (up to `timeout`, 10s) for the engine to be serving, so
  a thread started before `vuka.run()` works.
- **`key=`** is a constant broadcast key: pages with the same key (and the
  same URL) may share one render of a broadcast instead of rendering once
  each. Without a key a page never shares, and pages with query-bound
  `Url` fields never share.

## Browser state: signals

Some state belongs to the browser alone: whether a menu is open, which tab
is showing. A `vuka.State[T]` field is a **signal**: it renders with its
default, and from then on the browser keeps it. The markup reads it in
text and attributes, which follow it as it changes, and writes it in an
`on…` attribute — with no round trip to the server.

```vuka-html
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

- **Reading.** A signal is read in a hole (`{open}`, `{n + 1}`) or an
  attribute (`hidden={!open}`, `title="Hi {name}"`), with `!`, `-`, `&&`,
  `||`, comparisons, `+`, `-` and `len`.
- **Writing.** `x = !x`, `x = "value"` (a literal or a state path), `n++`,
  `n--` or `ui.JS.Set(tab, "env")` — alone, or before an event:
  `onClick={open = false; save()}`.
- **Never on the server.** A signal is not in the state a handler sees:
  reading or writing `self.open` raises. Where the server decides what
  renders — an `if`, a loop, an event's argument — a signal can't be read,
  and the compiler says so ([E0377](https://vuka-lang.github.io/errors/E0377)).
- Its default is its initial value in the browser, so it is JSON. When
  the server patches the page, the browser's current value wins.

### Signals the handlers share

`vuka.State(sync=True)[T]` is a signal the server keeps a copy of. The
browser still writes it with no round trip; the writes ride its next event,
so a handler reads `self.tab` as the browser last wrote it, and a value the
handler sets is the browser's too, whatever the browser wrote since.

```vuka-html
<script lang="python">
import vuka


@vuka.live()
class Reports(vuka.Live):
    tab: vuka.State(sync=True)[str] = "all"
    shown: str = ""

    def refresh(self):
        self.shown = self.tab

    def reset(self):
        self.tab = "all"
</script>

<main>
  <button onClick={tab = "env"}>env</button>
  <button onClick={refresh}>refresh</button>
  <button onClick={reset}>reset</button>
  <p>{tab} / {shown}</p>
</main>
```

The other options are the browser's: `keep="tab"` stores the value in
the browser (`localStorage`, under `vuka:tab`) and starts from it,
`shared=True` sends its writes to the page's other tabs, `scope="page"`
makes it one value every component of the page shares by name, and
`notify="on_tab"` calls that event with each value the browser writes,
paced by `debounce=` or `throttle=` (milliseconds).

`<ui.ModalOf for={repo} let={r}>` opens while a synced signal holds a
value and renders its content on the server from that value: a row's
`onClick={repo = &Repo{ID: r.id, Name: r.name}}` opens it with no round
trip, the content arrives as the modal shows, and its close button writes
`nil` back.

## Bound inputs: `vuka.Bind`

A search box or a filter writes server state as the visitor types. A
`vuka.Bind[T]` field is written by the page's inputs: `<input
bind:value={q}/>` (also a `<select>` or a `<textarea>`) shows the field's
value and sets it to what is typed. The engine applies the write to the
page's state and renders again **without calling Python** — unless the
page asks to react.

```vuka-html
<script lang="python">
import vuka

FRUITS = ["apple", "apricot", "banana", "blueberry", "cherry", "grape", "lemon", "mango"]


def matching(q: str) -> list[str]:
    q = q.strip().lower()
    return [f for f in FRUITS if q in f]


@vuka.live()
class Search(vuka.Live):
    q: vuka.Bind[vuka.Url[str]] = vuka.Bind(debounce=250)
    shown: list = []
    picked: str = ""

    def mount(self):
        self.shown = matching(self.q)

    def on_change(self, changed):
        self.shown = matching(self.q)

    def pick(self, name: str):
        self.picked = name
</script>

<main class="search">
  <input type="search" bind:value={q} placeholder="search fruit" autocomplete="off"/>
  <ul>
    for _, f := range shown {
      <li><button data-name={f} onClick={pick(this.dataName)}>{f}</button></li>
    }
  </ul>
  if picked {
    <p class="picked">{picked}</p>
  }
</main>
```

This is
[`examples/search`](https://github.com/vuka-lang/python/tree/main/examples/search).

- **The default.** `vuka.Bind(debounce=300)` waits 300ms after the last
  keystroke and starts the field at its type's zero value;
  `vuka.Bind("all", debounce=300)` starts it at `"all"`. A plain default
  (`loud: vuka.Bind[bool] = False`) binds with no wait.
- **Reacting.** A page that must react — filter a list as the search box
  changes — defines `on_change(self, changed)`. It runs once per write,
  with the write already applied; `changed` holds the names of the fields
  that changed. It takes services and `vuka.Context` like any handler, and
  may be an `async def`.
- **URL state too.** `vuka.Bind[vuka.Url[str]]` keeps the field in the
  URL as well, so a search is bookmarkable.
- **Pacing one input.** In the markup the field is named bare
  (`bind:value={q}`); `bind:value.debounce.500ms={q}` or
  `bind:value.throttle.1s={q}` paces one input differently.

## JS command chains

Showing a menu, toggling a class or focusing an input needs no server. An
`on…` attribute may hold `ui.JS` commands, which run in the browser:
`Show`, `Hide`, `Toggle`, `AddClass`, `ToggleClass`, `SetAttr`, `Focus`,
`If(…)`, `Debounce` and the rest, plus `Push(event, args…)` to send one
of the page's events.

```vuka-html
<script lang="python">
import vuka


@vuka.live()
class Nav(vuka.Live):
    pass
</script>

<nav>
  <button onClick={ui.JS.ToggleClass(ui.Ref("menu"), "open")}>Menu</button>
  <ul ref="menu">
    <li><a href="/orders">Orders</a></li>
  </ul>
</nav>
```

Targets, texts and durations are literals. A chain step that needs a
value computed on the server is a compile error naming it
([E0376](https://vuka-lang.github.io/errors/E0376)). The full command list
is in the [JS commands guide](https://vuka-lang.github.io/ui/js).

## Trusted markup: `vuka.Html`

Text a page shows is escaped. When the app has markup it trusts — an
article rendered from Markdown by your own code — annotate the field
`vuka.Html`:

```vuka-html
<script lang="python">
import vuka


@vuka.live()
class Article(vuka.Live):
    body: vuka.Html = vuka.Html("")

    def mount(self):
        self.body = vuka.Html("<p>Rendered <em>markup</em></p>")
</script>

<article innerHTML={body}></article>
```

The engine writes the field's string as markup where the markup reads it
between tags — `innerHTML={body}` or `{body}`. Anywhere else (an
attribute, an expression) it is text, escaped as any string. The
annotation is the trust marker: markup reaches a page unescaped only from a
field declared this way, and the compiler refuses `innerHTML` of anything
else ([E0385](https://vuka-lang.github.io/errors/E0385)). Never put what a
visitor typed in a `vuka.Html` field unless your code sanitized it.

## Calling Python from markup

Markup shows state, and sometimes needs a value state doesn't hold: a
price formatted for a currency, a label for a status, a link computed from
the page. It calls Python where it renders, in any expression — a hole, an
`if`, an attribute, a loop's body.

<!-- docs:app calls -->
```python
# money.py
def fmt(cents: int, code: str) -> str:
    return f"{code} {cents / 100:,.2f}"


DEFAULT = "TZS"
```

<!-- docs:app calls -->
```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka
import money


@vuka.live("/", imports=[money])
class Order(vuka.Live):
    fee: int = 150000
    status: str = "open"

    @vuka.computed
    def label(self, upper: bool = False) -> str:
        text = "Order is " + self.status
        return text.upper() if upper else text
</script>

<main>
  <p>{money.fmt(fee, money.DEFAULT)}</p>
  <h1>{label(true)}</h1>
</main>
```

- **`imports=`** lists the modules markup may call, by module or dotted
  name (`imports={"m": money}` renames one). It is the counterpart of a Go
  page's imports-only `<script lang="go">`: every public function, class,
  constant and variable of a listed module is callable as `module.name(…)`;
  a name starting with `_` never is, and a module no page lists is never
  reachable from markup.
- **`@vuka.computed`** marks a method of the page that markup calls:
  `{label(true)}`. It is no event — the browser can't name it — and it runs
  on an instance built from the page's state, so what it assigns is
  dropped. It may take provided services and `vuka.Context`, and be an
  `async def`.
- **Data in, data out.** Arguments are the page's values as JSON, coerced
  to the function's annotations when it has them. A result is data: JSON
  values, dataclasses, dates, decimals, enums, sets. A constant or a
  variable is a call without arguments, and the steps after a call — a
  method called on its result or an attribute (or key, for a dict) read —
  work: `{money.rate(n).label}`.
- A call that raises fails the render, naming the function; a `vuka.UserError`
  shows its message in development. A call is a render's work: it holds the
  page's render while it waits, and a page using one is never shared
  between visitors by a cached render.

## Titles and breadcrumbs

`title=` titles the document and `crumbs=` gives its breadcrumbs, each a
label or a `(label, href)` pair. Both are templates over the page's
`vuka.Url` fields:

```python
import vuka


@vuka.live("/rooms/{room}", title="Room {room}", crumbs=[("Rooms", "/rooms"), "{room}"])
class Room(vuka.Live):
    room: vuka.Url[str] = ""
```

They are read from the URL before the page mounts, so a navigation's reply
retitles the browser tab, a patch's included. A `title(self)` method
returning a string, an f-string of `self.<field>`, or a field works the
same way; anything else is a startup error. Without either, the page is
titled with the app's name. A layout shows them with `{ui.PageTitle(ctx)}`
and `ui.PageCrumbs(ctx)` — see [Layouts](/guide/layouts#the-document-head).

## Moving the page from a handler

After saving a note you want to show it; after a filter changes you want
the URL to follow. An event handler, `info` or `update` can move the page,
which happens once the reply is applied:

- `self.navigate(url, replace=False)` goes to another page;
- `self.patch(url)` goes to another URL of the page's own route (the page
  is kept, and its `update` runs);
- `self.push_event(name, detail)` fires a `CustomEvent` the window hears.

```python
import vuka


@vuka.live("/notes/new")
class NewNote(vuka.Live):
    def save(self, form: dict):
        note_id = 7  # your code saves the note
        self.navigate(f"/notes/{note_id}")
```

A move to a URL a script mustn't load (`javascript:`, `data:` and the
like) is dropped, and the engine logs it in development; the call goes on.

## Linking by name

Every route has a name, so links don't spell out paths. A route takes the
name it declares — `@vuka.live("/", name="home")`,
`@vuka.get("/api/export", name="export")` — or else its path's: the
segments joined with dots, parameters left out (`/orders/{order}/edit` is
`orders.edit`), or kept when two paths need them to differ (`/orders` and
`/orders/{order}` are `orders` and `orders.order`). `/` is `index`.

Markup links with `route` (the full URL) and `routePath` (the path alone),
which the engine checks when the app starts — a name no route has is an
error naming the closest one:

```vuka-html
<a href={route("orders.order", order.id, query{"tab": "items"})}>{order.name}</a>
<p>{routePath("orders", query{"page": 2})}</p>
```

A handler links with `vuka.url(name, …)`: path parameters by name or in
order, and any other keyword is the query (left out at its zero value).
`vuka.url` puts the mount prefix of the request in front; `vuka.url_path`
leaves it out. `self.navigate` and `self.patch` take a name where they
take a URL:

```python
import vuka


@vuka.live("/orders", name="orders")
class OrderIndex(vuka.Live):
    def open(self, id: int):
        self.navigate("orders.order", order=id, tab="items")  # /orders/7?tab=items


@vuka.live("/orders/{order}")
class OrderView(vuka.Live):
    order: vuka.Url[int] = 0
```

A name no route has, or a missing parameter, raises in development and in
tests, naming the closest route; in production it is logged and the link
is `#`.
