---
layout: home

hero:
  name: vuka for Python
  text: Plain Python, engine speed.
  tagline: Live pages written as Python classes and markup. A compiled Go engine serves them, renders them, keeps their state and patches the browser. Your Python runs only your handlers.
  actions:
    - theme: brand
      text: Get started
      link: /guide/getting-started
    - theme: alt
      text: How it works
      link: /guide/how-it-works
    - theme: alt
      text: GitHub
      link: https://github.com/vuka-lang/python
---

## A live page in one file

A page is one `.vuka.html` file, like the one above: a Python class
holding the page's state and its event handlers, then the markup that
shows them. Beside the `pages/` folder, a two-line script serves the app:

```python
# app.py
import vuka

vuka.run()
```

```console
$ pip install vuka
$ python app.py
vuka: serving counter on http://localhost:8080 (1 page)
```

Open the page and click. The click travels over the page's live socket to
the engine; the engine calls `add(1)` in your process with the page's
current state, renders the page again, and sends the browser only what
changed. `step` comes from the URL: `/?step=7` gives a `+7` button, with
no code to parse it.

## The engine is the point

`pip install vuka` installs two things: this Python package, and a
compiled engine (`vuka-engine`) that the package starts for you. No Go
toolchain is needed. The engine owns everything that has to be fast; your
process answers only what only your app can answer.

<div class="vk-split">
<div>

### The engine

- the HTTP server and the live sockets
- rendering, diffing and patching the browser
- every page's state, held between calls
- sessions, sign-in and permission gates
- form validation, uploads, flash messages
- broadcasts to subscribed pages
- the page cache, the shared cache, database reads it runs itself
- signals, bound inputs and JS commands, in the browser

</div>
<div>

### Your Python

- `mount`: fill a page's state when it opens
- events: the methods your markup binds
- `info`: a broadcast reached a subscribed page
- endpoints, crons, background jobs, guards and providers
- everything else your app does: databases, APIs, your own libraries

</div>
</div>

Because state lives in the engine, a handler is a plain method on a fresh
instance: no session objects to manage, and a Python worker process that
dies takes no page's state with it. Because the engine renders, a page that needs
no Python for a request costs no Python at all.

<div class="vk-numbers">
<div><strong>45,815 req/s</strong><span>a cached page, served by the engine without calling Python</span></div>
<div><strong>86%</strong><span>of the same page written in Go, on the same machine</span></div>
<div><strong>5.1×</strong><span>the requests of a list page once the engine runs its query</span></div>
</div>

The numbers come from the repository's own benchmark,
[bench/BENCH.md](https://github.com/vuka-lang/python/blob/main/bench/BENCH.md),
which serves one page from Go and from Python and measures both with the
same driver. [Performance](/guide/performance) walks through what each
step of the ladder buys.

## What you write

- **[Pages](/guide/pages)** are a class and markup. Fields are state,
  public methods are events, `vuka.Url` fields come from the URL.
- **[Forms](/guide/forms)** are dataclasses. The engine validates them as
  the visitor types and runs your submit handler only with valid values.
- **[Services](/guide/services)** are injected by annotation: a database
  pool, an API client, your own classes.
- **[Databases](/guide/databases)**: SQLite, PostgreSQL and MySQL through
  Python's own drivers, a transaction per call, Alembic for migrations.
- **[Users](/guide/users)**: sessions, sign-in, permissions and guards,
  with the engine holding the cookie.
- **[APIs](/guide/apis)**: JSON endpoints beside the pages, bearer
  tokens, JWTs and CORS.
- **[Testing](/guide/testing)**: `vuka.testing` runs your pages against
  the real engine, clicks included.

The same engine serves vuka's Go pages, and the same markup language and
[ui kit](https://vuka-lang.github.io/ui/components) work on both. The Go
side has [its own documentation](https://vuka-lang.github.io/).
