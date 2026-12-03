# Layouts and Template Variables

[[toc]]

Most pages of an app share a frame: a header with the site's name, a
navigation bar, a footer, the flash messages. A **layout** is that frame,
written once in `layouts/`. And most frames show a few values every page
needs — the site's title, the visitor's cart, who is signed in. A
**template variable** computes such a value once per render, for every
page, layout and component, with no field passing it down.

<!-- docs:context
from dataclasses import dataclass

import vuka


class Carts:
    def count_for(self, ctx) -> int:
        return 0


@vuka.provide
def carts() -> Carts:
    return Carts()
-->

```vuka-html
<!-- layouts/default.vuka.html -->
<div class="site">
  <header>
    <a href="/">{site.title}</a>
    <span class="cart">{cart.count} in your cart</span>
  </header>
  <main>{children}</main>
  <footer>© {site.year}</footer>
</div>
```

```python
# shop.py
import dataclasses

import vuka


@dataclasses.dataclass
class Site:
    title: str
    year: int


@vuka.context_processor
def site() -> Site:
    return Site("Pet shop", 2026)


@vuka.context_processor("cart")
def cart_of(ctx: vuka.Context, carts: Carts) -> dict:
    return {"count": carts.count_for(ctx)}
```

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/")
class Home(vuka.Live):
    pets: list = [{"id": 1, "name": "Rex"}]
</script>

<ul>
  for _, p := range pets {
    <li key={p.id}>{p.name}</li>
  }
</ul>
```

```python
# app.py
import vuka

import shop  # noqa: F401 — the template variables

vuka.run()
```

The page renders inside `layouts/default.vuka.html` because that layout
exists; `{children}` is where the page goes. `site` and `cart` are
template variables, readable by name in any template of the app.
Declare processors in a module the script imports before `vuka.run()`
(here `shop.py`, imported by `app.py`), so they are registered before the
layouts are checked.

## Layouts

A layout lives in `layouts/` beside `pages/`. It is markup alone — no
`<script lang="python">` — with `{children}` once, outside any `if` or
`for`, where the page renders.

A layout is named by its path under `layouts/` without the suffix:
`layouts/admin/panel.vuka.html` is `admin/panel`. A page chooses its chain,
outermost first:

```python
import vuka


@vuka.live("/admin", layout=("default", "admin/panel"))
class Admin(vuka.Live):
    pass


@vuka.live("/embed", layout=None)  # no layout at all
class Embed(vuka.Live):
    pass
```

Without `layout=`, a page renders in `layouts/default.vuka.html` when
there is one. `layout="site"` names one layout, a tuple names a chain, and
`layout=None` renders the page bare.

### What a layout can read

Layouts are stateless in this version. A layout reads:

- the state of the page it wraps, by the same bare names as the page's
  markup — every field it reads must exist on each page it wraps, or
  startup fails naming the page;
- template variables, including the built-ins below, and `messages`, the
  [flash messages](/guide/errors#flash-messages);
- nothing else: it binds no events and renders again with every render of
  the page.

A layout with state of its own, a load step or events is not in this
version.

### The document head

Two ways to control the `<head>` of every page:

- `layouts/head.vuka.html` holds markup every page's `<head>` gets: a
  font, a favicon, a meta tag. Leave `<title>` out; the engine writes the
  page's own.
- A root layout writes the whole document instead:
  `<html lang="en"><head>…</head><body>…{children}…</body></html>`. Its
  `<body>` is the layout, and its `<head>` and `lang` are the document's.

An app has one head. Page titles and breadcrumbs
([`title=` and `crumbs=`](/guide/pages#titles-and-breadcrumbs)) show in a
layout through `{ui.PageTitle(ctx)}` and `ui.PageCrumbs(ctx)`:

```vuka-html
<nav class="crumbs">
  for _, c := range ui.PageCrumbs(ctx) {
    <a href={c.Href}>{c.Label}</a>
  }
</nav>
<h1>{ui.PageTitle(ctx)}</h1>
```

## Template variables

A context processor is a function decorated `@vuka.context_processor`.
The variable is named after the function, or after the decorator's
argument (`@vuka.context_processor("cart")`).

- **What it takes.** A processor takes what a handler takes: provided
  [services](/guide/services) and `vuka.Context`. It may be an `async def`.
- **What it returns.** A dataclass or a `TypedDict`, whose fields startup
  checks every read against — a typo like `{site.titel}` is an error with
  its file, its line and the nearest field — or a `dict`, whose members
  aren't checked.
- **When it runs.** Only when a render reads its variable, and once per
  request or live event. The value never joins the page's state, `mount`
  or an event.
- **Names.** A page field named like a variable wins the read on that
  page.

### Refreshing after an event

On a live page a variable's value holds while the page stays on its URL.
An event that changes what a processor computes — adding to the cart —
calls `vuka.refresh("cart")`, and the event's reply shows the new value:

```python
import vuka


@vuka.live("/pets/{id}")
class PetPage(vuka.Live):
    id: vuka.Url[int] = 0

    def add_to_cart(self, ctx: vuka.Context):
        ctx.visitor["cart"] = ctx.visitor.get("cart", 0) + 1
        vuka.refresh("cart")
```

### Personal variables

A processor that reads who the visitor is (`ctx.visitor`, `ctx.user`) is
**personal**: pages reading it don't share broadcast renders, and a cached
page is kept per visitor. Reading `ctx.visitor` or `ctx.user` is detected;
a processor reaching the visitor another way says so with
`@vuka.context_processor(personal=True)`.

### Built-in variables

The engine gives these with no processor:

| name | what it holds |
|---|---|
| `request` | `path`, `query` (each parameter's first value) and `params` |
| `csrfToken` | the request's CSRF token, for a plain HTML form |
| `page` | `title` (`@vuka.live(title=…)`, else the app's name), `component` and `route` |
| `ctx` | the signed-in visitor: `ctx.user` and `ctx.can("perm")` — see [Users](/guide/users#the-visitor-in-markup) |
| `messages` | the visitor's flash messages — see [Errors](/guide/errors#flash-messages) |

A processor can't take one of these names.
