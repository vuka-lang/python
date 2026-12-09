# Components and the ui Kit

[[toc]]

Pages repeat themselves: a post card in a feed and on a profile, a badge
for an order's status, a modal for every edit. This page covers the four
ways to reuse markup:

- **template components** of your own, in `components/`;
- **the ui kit** — buttons, cards, tables, modals — ready to use with
  nothing to install;
- **vendored components**: kit components copied into your app to change;
- **islands**: browser components (TypeScript, React, Vue, Svelte) placed
  in a page, for what needs JavaScript.

## Template components

A template component is a file in `components/` beside `pages/`: markup
alone, with no Python and no state, rendered wherever a page (or another
component) writes its tag.

```vuka-html
<!-- components/card.vuka.html -->
<article class="card">
  <h2>{post.title}</h2>
  <button onClick={like(post.id)}>Like</button>
  {children}
</article>
```

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/")
class Board(vuka.Live):
    posts: list = [{"id": 1, "title": "One", "body": "first"}, {"id": 2, "title": "Two", "body": "second"}]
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

- **Names.** A component is named by its folder and file:
  `components/card.vuka.html` is `components.Card`, and
  `components/order-row.vuka.html` is `components.OrderRow`.
- **Parameters** are the names its markup reads (`post` above). A tag
  passes each by name — `post={p}` — reading the caller's scope, its loop
  variables included. A parameter the tag leaves out is `null`.
- **Children.** `{children}` is where the content between the tags
  renders; that content reads the caller's scope too.
- **Events are the page's.** A component sees only its arguments, never
  the page's state, and the events it binds belong to the page rendering
  it: `like` above is `Board.like`. A component binding an event that a
  page rendering it lacks is a startup error naming the component's line.
- **Checked at startup.** An unknown component, a missing or unknown
  argument, or content passed to a component without `{children}` is a
  compile error at the page's line, with the nearest name.

There is nothing to import or register in Python. Under `--dev`, saving a
component recompiles it and every page that uses it.

## Live components

A template component has no state. When a part of a page needs state of
its own — a counter, a comment box, a row that edits in place — make it a
**live component**: a file in `components/` whose first element is a Python
header declaring a class with `@vuka.component`.

<!-- docs:app live -->
```vuka-html
<!-- components/counter.vuka.html -->
<script lang="python">
import vuka


@vuka.component
class Counter(vuka.Live):
    start: int = 0
    label: str = "Count"
    _n: int = 0

    def mount(self):
        self._n = self.start

    def inc(self, by: int = 1):
        self._n += by
</script>

<span><b>{label}</b> {_n} <button onClick={inc(1)}>+1</button></span>
```

<!-- docs:app live -->
```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/")
class Board(vuka.Live):
    names: list = ["a", "b"]
</script>

<main>
  for _, n := range names {
    <components.Counter label={n} start={5} key={n}/>
  }
</main>
```

- **Props are the public fields**, set by the tag (`start={5}`, `label={n}`);
  a field the tag leaves out keeps its default. **Server state is the
  underscore fields** (`_n`), kept for each instance between its events.
  A page's underscore fields aren't state; a component's are.
- **Every placement is an instance** with state of its own. Its events
  (`inc`) run on that instance alone and patch only its part of the page.
  `key` tells placements apart in a loop (`key={n}`), as it does for
  elements; without one an instance is its position, and two placements
  sharing a key is an error naming it.
- **Lifecycle.** `mount` runs when an instance appears, with its props set.
  When the page renders again with a prop that changed, the new values are
  written over the instance's state and `update` runs once (a component
  without it just takes the props). An instance whose placement is gone
  goes with its state. `info` and `subscribe` work as a page's:
  `@vuka.component(subscribe="news:{topic}")` expands over the fields, and a
  broadcast reaches the instances subscribed, each patched alone.
- **The class beside its markup.** Instead of a header, a component's class
  may live in a Python file beside the markup: `components/order_row.py`
  (hyphens as underscores) pairs with `components/order-row.vuka.html`,
  found by where it sits, with no list to keep. The file declares one
  `@vuka.component` class, named as the markup is (`OrderRow`); two classes,
  none, or a class of another name is a startup error naming the file and
  line. A markup file with a header of its own and a file beside it is an
  error too: one place for the class. A `.py` file in `components/` with no
  markup beside it is an error naming the file. Under `--dev`, saving the
  class file reloads the component.
- **What a component doesn't hold.** `vuka.Url`, `vuka.Bind`, deferred
  fields, uploads, streams, presence and forms belong to pages, and a
  component declaring one is a startup error; pass a page's value down as a
  prop. A component has no `imports=` or `@vuka.computed` yet: compute in
  the page, or in `mount`. A tag passes a component its props, slots and
  content alone: no other attributes, and no action props (`onPick={…}`).

### Slots and content

A live component takes markup from the tag that places it. `{children}`
in its markup is the tag's content; a `vuka.Slot` field is a named place
the tag fills with `<slot:name>`; `vuka.Slot[T, int]` is a **scoped slot**,
which the component calls with values (`{row(r, i)}`) that the caller names
with `let`.

<!-- docs:app slots -->
<!-- docs:nobuild -->
```vuka-html
<!-- components/panel.vuka.html -->
<script lang="python">
import vuka


@vuka.component
class Panel(vuka.Live):
    title: str = ""
    rows: list = []
    actions: vuka.Slot
    row: vuka.Slot[dict, int]
    _opened: int = 0

    def open(self):
        self._opened += 1
</script>

<section class="panel">
  <h1>{title}</h1>
  if ui.Has(actions) {
    <nav>{actions}</nav>
  }
  <ul>
    for i, r := range rows {
      <li>{row(r, i)}</li>
    }
  </ul>
  <div>{children}</div>
  <button onClick={open}>opened {_opened}</button>
</section>
```

<!-- docs:app slots -->
<!-- docs:nobuild -->
```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/")
class Orders(vuka.Live):
    count: int = 2
    items: list = [{"name": "a"}, {"name": "b"}]

    def add(self):
        self.count += 1
</script>

<main>
  <components.Panel title="Orders" rows={items}>
    <slot:actions><button onClick={add}>New</button></slot:actions>
    <slot:row let={r, i}><b>{i + 1}.</b> {r.name}</slot:row>
    <p>{count} orders</p>
  </components.Panel>
</main>
```

- **The markup is the caller's.** A slot's content reads the page's state
  and binds the page's events (`add` above is the page's), wherever the
  component renders it; the component's own events (`open`) are its own.
- **A slot left out renders nothing**, or the markup inside the component's
  own `<slot:actions>…</slot:actions>` as a fallback; `ui.Has(actions)`
  tells whether the tag filled it. A quoted attribute sets a slot to its
  text (`actions="Save"`). The tag's content has no fallback in a live
  component (`<slot:children>` is a template component's).
- **A slot is no state.** It isn't a prop and no handler reads it: reading
  `self.actions` raises. A component passes a slot on to another as an
  attribute (`actions={actions}`) or inside a slot of its own.

### Markup props

A `vuka.Html` prop takes markup and writes it as is (`innerHTML={body}`, or
a hole). It takes only what the caller trusts: a `vuka.Html` field, a
string literal, a `+` of those, or a `@vuka.computed` method declared
`-> vuka.Html`. A plain string field, or a method returning `str`, is a
startup error naming the argument.

### Signals in a component

A component's `vuka.State` fields are its own browser state, each placement
its own: `open: vuka.State[bool] = False` and `onClick={open = !open}` in
its markup work as on a page, and a synced one
(`vuka.State(sync=True)[T]`) is read by the instance's handlers.

## The ui kit

The vuka ui kit's components — `<ui.Button>`, `<ui.Card>`, `<ui.Badge>`,
`<ui.Input>`, `<ui.Modal>`, `<ui.DataTable>` and
[the rest of the kit](https://vuka-lang.github.io/ui/components#kit) —
work on a Python page with nothing to install or import. The engine runs
the kit's components itself and links their stylesheet for you.

```vuka-html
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

This is
[`examples/kit`](https://github.com/vuka-lang/python/tree/main/examples/kit).

- **Props** are the attributes the [kit's reference](https://vuka-lang.github.io/ui/components)
  lists, set from state or a literal: `variant="primary"` (or
  `variant={ui.Primary}`), `open={editing}`, a bare `soft` for true. A prop
  the component doesn't have, a variant it has no constant for, or a
  string given for a bool is a compile error at startup, with the nearest
  name. `vuka ir -kit` prints every component's props.
- **Callbacks** — `on`, `onClose`, `onPage`, `onSearch`, `onSort` — take
  one of the page's methods: `onClose={close}`, or with arguments
  `on={remove(row.id)}`. The component calls it with what it passes:
  `onPage` passes the page number, which the `n: int` annotation converts.
  A method the page doesn't have is a startup error.
- **Slots** fill a component's named parts: `<slot:title>`,
  `<slot:footer>`, and one `<slot:column let={p}>` per table column, with
  `p` bound to each row.
- **What the kit does on its own never calls Python**: opening and closing
  by `ref`, the modal's Escape key and backdrop, a table paging its own
  `rows` from the URL.
- `ui.DataTable`'s `page` is a dict of `items`, `total`, `page` and `size`;
  the pager's counts are worked out for you.

Forms have their own kit components, `<ui.Form>` and `<ui.Field>` — see
[Forms](/guide/forms).

## Vendored components

When a kit component should look different in your app — another padding,
your own variants — copy it into the app and edit it. The `vuka` command
does the copying:

```console
$ vuka ui init
$ vuka ui add button
```

`vuka ui init` sets the app up (it writes a `[ui]` table to `vuka.toml`)
and `vuka ui add button` writes the button's markup into `components/ui/`.
A component of your own named `ui.X` — `components/ui/button.vuka.html` —
wins over the kit's, so every `<ui.Button>` in the app now renders yours.
The copies are ordinary template components; the SDK needs nothing for
them.

Classes merge the way you'd want: on `<ui.Button variant="outline"
size="sm" class="w-full px-2">`, your classes come last, and a size's
padding is replaced by the `px-2` you gave rather than doubled. A variant
read from state (`variant={tone}`) picks its classes as the state changes.

`vuka ui diff`, `vuka ui upgrade` and `vuka ui list` compare and update
the copies; see [the vuka command](https://vuka-lang.github.io/tools/cli).

## Islands: browser components

Some parts of a page need JavaScript in the browser: a chart, a date
picker, a map. An **island** is a browser component placed in a page: the
engine renders where it goes, and the browser mounts it there.

Islands live in `islands/` beside `pages/`, one file each, named by the
file: `islands/Counter.ts` is `<Counter/>` in a page's markup.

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

<!-- docs:nobuild -->
```vuka-html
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

This is
[`examples/islands`](https://github.com/vuka-lang/python/tree/main/examples/islands).

### What an island can be

- A `.ts` or `.js` module exporting `mount(el, props, ctx)`, returning
  `update` and `unmount`. It needs nothing installed.
- A React (`.tsx`/`.jsx`), Vue (`.vue`) or Svelte (`.svelte`) component,
  with its packages in the app's `node_modules`. Vue and Svelte need Node
  for the build.

`vuka add island Chart` writes a new script island, `islands/Chart.ts`
(`--react`, `--vue` or `--svelte` for the others), and a `tsconfig.json`
when the app has none; see [the vuka command](/guide/cli).

### Props

- **Values** are attributes: a state path (`count={count}`), read when the
  page renders, or a literal (`label="Clicks"`). They are checked at
  startup against the props the component declares in its own types: a
  prop it doesn't have, or a literal of the wrong type, is a compile error
  with its `file:line` and a did-you-mean.
- **Live props.** When an event or a broadcast changes the state, the
  page's patch carries the island's new props, and the mounted component
  gets them through `update`, keeping its own state — it is never
  remounted. `once` keeps the first render's props.
- **Function props** (`onPick={pick}`, or a Vue component's emitted
  events) name a method of the page: calling the function in the browser
  runs it, with the call's first argument as its one argument.

### When it mounts

| strategy | the island mounts |
|---|---|
| `client:load` | as soon as the page loads |
| `client:idle` | when the browser is idle |
| `client:visible` (the default) | when it scrolls into view; `client:visible={"200px"}` widens the margin |
| `client:media={"(max-width: 600px)"}` | when the media query matches |
| `client:only` | in the browser only |

Content between the island's tags is the component's own children.
Wrapping it in `<ui.Island>` with a `<ui.Template fallback>` adds what
shows until it mounts.

### How islands are built

The SDK builds `islands/` with the `vuka` command's island build into
`.vuka/islands` (git-ignored), and the engine serves the chunks — outside
development by their content's name, cached for good. The build runs once
at startup, minified outside development; a failure stops the app with
status 1. Under `--dev`, saving a file in `islands/` builds them again and
checks every page against them anew; the engine serves the new build
without restarting, and the next load of a page mounts it. The build also
writes `vuka-island.d.ts` beside the script: the types of the
`vuka:island` helper module.
