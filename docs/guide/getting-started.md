# Getting Started

[[toc]]

This page takes you from an empty folder to a live page you edit while it
runs: installing the package, the shape of an app, your first page, and the
dev loop that rebuilds the app as you save.

## Install

You need Python 3.11 or newer. Install the package into your project's
environment:

```console
$ python -m venv .venv && . .venv/bin/activate
$ pip install vuka
```

That is the whole setup. The platform wheel carries two compiled
programs beside the Python code: the engine (`vuka-engine`), which serves
your pages, and the compiler (`vuka`), which turns their markup into what
the engine renders. No Go toolchain, Node or system package is needed to
run an app.

The install also puts both programs on your `PATH` as commands: `vuka` is
the project tool (`vuka new --lang=python`, `vuka add island`, `vuka ui`,
`vuka doctor`, `vuka fmt`, `vuka upgrade` — see
[The vuka Command](/guide/cli)), and `vuka-engine` runs the engine by
hand, which helps when debugging a deployment.

### Platform notes

| platform | wheel | serves pages |
|---|---|---|
| macOS 12 or newer, arm64 and x86_64 | yes | yes |
| Linux x86_64 and arm64, glibc and musl | yes | yes |
| Windows amd64 | yes | yes |
| anything else | the sdist, no binaries | with binaries you install |

- **Windows.** The wheel installs and `vuka.run()` serves. The package
  talks to the engine over `127.0.0.1` there (CPython offers no unix
  sockets on Windows), authenticated with a per-run token; everywhere
  else it stays on a unix socket. `vuka.run(processes=N)` serves from
  one process on Windows (several need `fork`).
- **Without a platform wheel** (another platform, the sdist, a source
  checkout, `pip install -e .`), pip installs a package with no binaries,
  and `vuka.run()` — like the `vuka` and `vuka-engine` commands — stops
  with a message naming the wheels and the commands below. Install both
  binaries with Go (1.25 or newer):

  ```console
  $ go install github.com/vuka-lang/web/v2/cmd/vuka-engine@v2.28.3
  $ go install github.com/vuka-lang/vuka/cmd/vuka/v2@v2.28.3
  ```

The package looks for each binary in this order: the `VUKA_ENGINE_BIN` /
`VUKA_BIN` variable, then the wheel's own copy, then `PATH`, then
`$GOBIN`, `$GOPATH/bin` and `~/go/bin`. Set the variables to try an engine
or compiler built from a branch.

## Create an app

The `vuka` command scaffolds a complete app, with a test and, if you ask,
a database, sign-in and an island:

```console
$ vuka new shop --lang=python
$ cd shop && python -m venv .venv && . .venv/bin/activate
$ pip install -e '.[test]'
$ python app.py --dev
```

[The vuka Command](/guide/cli#creating-an-app-vuka-new-lang-python) covers
its questions and where to get the command. You can also start by hand:
an app is a folder with a `pages/` directory and a script that calls
`vuka.run()`.

```text
shop/
  app.py              # import vuka; vuka.run()
  pages/
    index.vuka.html   # /
    orders/
      index.vuka.html # /orders
      view.vuka.html  # /orders/view
  layouts/            # optional: markup around the pages
  components/         # optional: markup the pages reuse
  errors/             # optional: 404 and other error pages
  public/             # optional: static files, served at /
  islands/            # optional: browser components
  app.css             # optional: the stylesheet, Tailwind or plain CSS
  vuka.toml           # optional: settings
```

Only `pages/` and the script are required. Each optional folder has its own
page in this guide.

## Your first page

A page file starts with a `<script lang="python">` block holding one class
decorated with `@vuka.live()`. Everything after the block is the page's
markup.

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live()
class Todos(vuka.Live):
    items: list = []
    done: int = 0

    def add(self, form: dict):
        text = form["text"].strip()
        if text:
            self.items = self.items + [{"id": len(self.items) + 1, "text": text}]

    def finish(self, id: int):
        self.items = [i for i in self.items if i["id"] != id]
        self.done += 1
</script>

<main>
  <h1>To do</h1>
  <form onSubmit={add}>
    <input name="text" placeholder="What needs doing?"/>
    <button>Add</button>
  </form>
  <ul>
    for _, item := range items {
      <li key={item.id}>
        {item.text}
        <button onClick={finish(item.id)}>done</button>
      </li>
    }
  </ul>
  <p>{done} finished</p>
</main>
```

```python
# app.py
import vuka

vuka.run()
```

Three things to notice:

- **Fields are the page's state.** `items` and `done` are annotated class
  attributes. The engine keeps their values between calls; each call gets
  a fresh instance holding them, and whatever your method assigns to
  `self` becomes the new state.
- **Public methods are events.** The markup names them: `onSubmit={add}`
  sends the form's fields as one `dict`, `onClick={finish(item.id)}` sends
  the row's id, converted to the `int` the parameter is annotated with.
- **The markup reads fields by name.** `{done}` is the field, and `for _,
  item := range items` loops over a list, each row keyed by its id so the
  engine can patch one row without redrawing the list (a list of strings
  or numbers keys each item by itself, `key={item}`).

[Pages and Live State](/guide/pages) covers fields, events, URL-bound
state and the state the browser keeps by itself.

## Run it

```console
$ python app.py
vuka: serving shop on http://localhost:8080 (1 page)
```

Startup is also the compile step. Every page's Python runs, every markup
compiles, and the markup is checked against its class: an event with no
method, a field the class doesn't have, a `key` that isn't a field of the
row. Each mistake prints with its `file:line` and a suggestion, and the
app exits before serving anything:

```text
vuka: pages/index.vuka.html:30: the markup binds the event finsh, but Todos has no method finsh (did you mean "finish"?)
```

The app listens on `:8080`, or `$PORT` when the platform sets it; see
[Configuration](/guide/configuration#running-vuka-run) for the address,
worker threads and processes.

## The dev loop

Run the app with `--dev` while you work:

```console
$ python app.py --dev
vuka: compiling 2 pages… done (210ms)

  vuka v0.1.0  dev — 2 pages  ready in 430ms

  ➜  Local:   http://localhost:8080

vuka: reloaded pages/index.vuka.html (43ms)
vuka: reloaded labels.py (68ms)
```

The process stays up while you edit. It watches every page, every file
of `islands/`, and every module of your project the app imported, and
rebuilds once your editor has finished saving:

| you edit | what happens |
|---|---|
| a page | that page's Python runs again and its markup recompiles; the other pages are kept |
| a module of your project | every project module is imported afresh, so the pages see the new code |
| `app.py` | the process restarts itself, same terminal |
| an island | the islands build again and the pages are checked against them |
| `vuka.toml` | the engine restarts with the new settings |
| `app.css` | the stylesheet builds again and open pages swap it in without a reload |

**Open pages keep working.** When an edit changes only Python logic, the
engine keeps running and every open page keeps its state: the next click
runs the new code. When the markup or the page's fields change, the engine
restarts in place (in about 15ms on a laptop) and open pages reconnect by
themselves, their URL-bound fields restored from the URL.

**A broken save breaks nothing.** A syntax error, a template error or a
markup that no longer matches its class prints its error with `file:line`,
and the last good build keeps serving until your next save fixes it.
[Errors and Debugging](/guide/errors) covers the dev console and the
recovery rules in detail.

`--dev` also shows errors' text in responses and makes the engine's logs
verbose. It is a switch of the real environment only (`--dev` or
`VUKA_DEV=1`), never of a settings file, so a deployed app can't turn it
on by accident.

## Examples

The repository's [examples](https://github.com/vuka-lang/python/tree/main/examples)
folder holds small complete apps, each runnable with `python app.py`:

| example | shows |
|---|---|
| [`counter`](https://github.com/vuka-lang/python/tree/main/examples/counter) | the counter, a feed every open page shares through broadcasts, a ticker thread publishing to it, and two endpoints |
| [`search`](https://github.com/vuka-lang/python/tree/main/examples/search) | a search box bound to a field, filtering as you type |
| [`shop`](https://github.com/vuka-lang/python/tree/main/examples/shop) | layouts, guards, flash messages and error pages |
| [`kit`](https://github.com/vuka-lang/python/tree/main/examples/kit) | the ui kit: a card, a paged data table and a modal |
| [`islands`](https://github.com/vuka-lang/python/tree/main/examples/islands) | a browser component placed in a page, its props live |

## Next

- [How It Works](/guide/how-it-works): what runs where, and how calls are
  scheduled.
- [Pages and Live State](/guide/pages): everything a page can hold.
- [Testing](/guide/testing): drive your pages from pytest against the
  real engine.
