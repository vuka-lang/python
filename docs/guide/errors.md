# Errors and Debugging

[[toc]]

Mistakes surface in three places: when the app starts (a page that
doesn't compile, an event the class doesn't have), while it serves (a
handler that raises, a value of the wrong type), and in front of the
visitor (a missing page, a refused one). This page covers each, and the
tools for telling visitors what happened: error pages and flash messages.

## Startup checks

Starting the app is its compile step. Every page's header runs (each
`@vuka.live` validating its class), every markup compiles, and the markup
is checked against the class: an event with no method, a field the class
doesn't have, a `Url` field of a kind a URL can't hold, a subscribe
template naming a missing field, a service no provider gives. Each problem
is printed with its `file:line` and, where there is one, the nearest name:

```text
vuka: pages/index.vuka.html:24: the markup binds the event nope, but Counter has no method nope
```

Outside development `vuka.run()` then exits with status 1, so a broken
deployment never starts serving. `python app.py build` runs the same
checks ahead of time ([Building and deploying](/guide/deploying)).

## When a handler raises

A handler that raises fails its call, and nothing else:

- **The page keeps its state.** Whatever the handler assigned to `self`
  before raising is dropped; the engine keeps the state the page had.
- **The traceback goes to stderr**, as any Python exception's.
- **The visitor sees the message in development** (`--dev` or
  `VUKA_DEV=1`) and `internal error` otherwise, so production pages never
  show your exception's text.

```vuka-html
<script lang="python">
import vuka


@vuka.live("/transfer")
class Transfer(vuka.Live):
    balance: int = 100

    def send(self, amount: int):
        self.balance -= amount
        if self.balance < 0:
            raise ValueError("not enough funds")   # balance goes back to what it was
</script>

<main>
  <p>{balance}</p>
  <button onClick={send(150)}>Send 150</button>
</main>
```

A form's submit handler has one more option: raising `vuka.Invalid` shows
messages at the form's fields instead of failing the call. See
[Forms](/guide/forms#errors-only-your-code-can-find).

## Mistakes caught while serving: `vuka.UserError`

Some mistakes only show once your code has run: a context processor
returning a plain string, a `mount` leaving a field holding the wrong
type, an endpoint returning something that isn't JSON. The SDK catches
these and reports them as `vuka.UserError` — one line, no traceback,
naming the line of your code responsible:

```text
vuka: the context processor user (app.py:4) returned str 'Hello world': return a dataclass or a dict
vuka: (the last error repeated 3×)
```

The location is where the faulty value came from: the definition of the
processor, loader or handler that returned it, or, for a bad call your
code made (a stream row without a key, `vuka.publish` with data that isn't
JSON), the line that made the call. In development the same message is
shown on the page's error page — a mount that left a field with the wrong
type shows, for example, `pages/bad.vuka.html:9: Bad.count is a int field,
but holds str 'many'`. In production the visitor still sees `internal
error`.

The SDK reports these as user errors:

- a context processor's return value: not a dataclass or dict, a field
  its type doesn't declare, or a value that isn't JSON;
- a guard returning anything but `None`, `True`, `False`, a `Redirect`
  or a `Refuse`;
- the `@vuka.users` loader's return value: not a dataclass, dict or
  `None`, `perms` or `roles` that aren't lists of strings, or not JSON;
- the state a call leaves (mount, event, info, update, change or a
  deferred load): a field holding the wrong kind, or a value that isn't
  JSON;
- an event's or endpoint's return value that isn't JSON, or an endpoint
  response over its 1 MiB cap;
- misuse of a call: a stream row without its key, `insert_at` without an
  int position, a `@vuka.cache.memo` function called with arguments that
  aren't JSON, and data that isn't JSON in `vuka.publish`, `push_event`,
  presence meta or session values.

**Exceptions your own code raises are not user errors**: they keep their
full traceback, since the bug is inside your code and the traceback is
how you find it. `vuka.UserError` is a `vuka.VukaError`, so code catching
`VukaError` catches it too.

In development, when the same line comes back to back (a broken processor
fails on every page load), it prints once; the count follows as
`(the last error repeated N×)` when a different error arrives or two
seconds after the first repeat. Outside development every occurrence
prints.

## Error reports: `@vuka.on_error`

`@vuka.on_error` hands the exceptions your code raises while serving — a
page's `mount`, an event handler, an endpoint, a cron — to a function of
yours, for an error tracker:

```python
import sentry_sdk
import vuka


@vuka.on_error
def report(exc: BaseException, ctx: vuka.ErrorContext) -> None:
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("vuka.kind", ctx.kind)  # mount, event, endpoint, cron, …
        scope.set_tag("vuka.page", ctx.component or ctx.route)
        scope.set_user({"id": ctx.visitor_id})
        sentry_sdk.capture_exception(exc)
```

- The exception is the one your code raised, its traceback intact.
  `ctx` holds the call's `kind` and `method`, the page's `component`, the
  `route` (an endpoint's pattern), the `url`, the `event`, `cron` or `job` name,
  the visitor's id (the engine's digest of the session, never its cookie)
  and the `call_id` on the process (`pid`).
- The visitor gets what they get without a hook — the error page, the
  event's error, the endpoint's 500. The hook runs afterwards on a thread
  of its own: it never delays or changes a response.
- `vuka.UserError` (the mistakes the SDK points out on one line),
  `vuka.Invalid` and a guard's `Redirect` or `Refuse` aren't reported.
- A hook that raises is logged and its report dropped; what it raised is
  never reported. Reports arriving faster than the hooks take them are
  dropped past 1,000 waiting, and the drop logged. Several hooks run in
  the order they were marked; an `async def` hook runs on the event loop.
  Each process reports its own calls.

## The dev loop recovers

Under `python app.py --dev`, a save that breaks the app — a Python error
in a header or module, a template error, a markup/class mismatch — prints
its error with `file:line` and changes nothing else: **the last good build
keeps serving** until the next save fixes it. An app that is broken when
it starts waits for a fix in the same way instead of exiting. What each
kind of save rebuilds is described in
[Getting started](/guide/getting-started).

## The console

On a terminal, the engine's listen line and the SDK's merge into one
banner, printed once per process:

```text
$ python app.py --dev
vuka: compiling 2 pages… done (210ms)

  vuka v0.1.0  dev — 2 pages  ready in 430ms

  ➜  Local:   http://localhost:8080
```

A stage that takes longer than 0.3s shows its progress in place with an
`(n/m)` counter, and past a second a heartbeat
(`vuka: still compiling pages/index.vuka.html… 3s`). In development the
engine's log lines lose their timestamps.

Piped to a file or another program (or with `TERM=dumb`), every line is
plain and sequential: `vuka: serving counter on http://localhost:8080 (2
pages)` and the engine's lines as it wrote them. `NO_COLOR` turns colour
off.

## When the engine stops

The SDK supervises the engine. Ctrl-C (or SIGTERM) sends it `stop`: the
engine closes the live pages and exits, and the app exits with it. An
engine that exits on its own is restarted after 0.5s, then 1s, then 2s;
after three failed restarts in a row the app exits with status 1.

## Error pages

When the engine answers with an error status — a path nothing serves, a
guard's refusal, a path parameter that doesn't convert — it renders an
error page. Put your own in `errors/` beside `pages/`, named by the
status:

- `errors/404.vuka.html` for a path no page or endpoint serves, a guard's
  `vuka.Refuse("not_found")`, or a path parameter that doesn't convert;
- `errors/403.vuka.html` for a refusal, and likewise any status from 400
  to 599;
- `errors/default.vuka.html` for every status without a page of its own.

Without one for a status, the engine writes its built-in page. An error
page is markup alone. It reads `status`, `statusText` and `message` (a
refusal's message; a failure's own text only in development), binds no
events, and renders outside any layout:

```vuka-html
<!-- errors/404.vuka.html -->
<main class="error">
  <h1>{status} {statusText}</h1>
  <p>{message}</p>
</main>
```

## Flash messages

A flash message tells the visitor what just happened — "Order placed",
"Saved" — once, on the next page they see. Call `vuka.flash(text,
level="info")` from a page's `mount`, `update`, `info` or an event, a
guard, or an endpoint (`ctx.flash(…)` on an injected `vuka.Context` does
the same):

```python
# orders.py
import vuka


@vuka.post("/orders")
def create_order():
    vuka.flash("Order placed", level="success")
    return vuka.Response(303, headers={"Location": "/"})
```

Every page and layout reads the pending messages by the name `messages`,
a list of `{level, text}`. The usual place to show them is the layout:

```vuka-html
<!-- layouts/default.vuka.html -->
<div class="site">
  if messages {
    <ul class="flash">
      for _, m := range messages {
        <li class={m.level}>{m.text}</li>
      }
    </ul>
  }
  <main>{children}</main>
</div>
```

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/")
class Home(vuka.Live):
    saved: int = 0

    def save(self):
        self.saved += 1
        vuka.flash("Saved")
</script>

<form method="post" action="/orders"><button>Place an order</button></form>
<button onClick={save}>Save</button>
```

```python
# app.py
import orders  # noqa: F401 — the endpoint

import vuka

vuka.run()
```

- **Over HTTP** — a guard's redirect, an endpoint's 303 — the messages
  travel in a signed cookie the next page reads.
- **On a live page** an event's messages show in its own render, and a
  page reached by live navigation shows those not shown yet.
- **Once shown, they're gone**: a page that renders them clears them with
  its next event.

`level` is your own word (`info`, `success`, `warning`, `error`), used
here as a class. A page with a field named `messages` reads its own field
instead.
