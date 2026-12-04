# Sessions, Users and Sign-in

[[toc]]

The engine knows who is visiting. It keeps a session per browser, signs
visitors in and out when your code says so, loads the signed-in user
through a function you write, and checks permissions before your page or
endpoint runs. Your Python never reads or sets a cookie.

This page builds one small app: a cart kept in the session, a sign-in
endpoint, an account page only signed-in visitors reach, and a header
that greets the user.

<!-- docs:context
import hashlib
from dataclasses import dataclass, field


@dataclass
class User:
    id: str
    name: str
    hash: str = ""
    perms: list[str] = field(default_factory=list)


def check_password(password: str, hash: str) -> bool:
    return hashlib.sha256(password.encode()).hexdigest() == hash


class Users:
    def __init__(self):
        self.rows = {"7": User("7", "Pat", check_hash("secret"), ["orders.read"])}

    def user(self, id: str) -> "User | None":
        return self.rows.get(id)

    def by_email(self, email: str) -> "User | None":
        return self.rows.get("7") if email == "pat@example.com" else None


def check_hash(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


USERS = Users()


import vuka


@vuka.provide
def users() -> Users:
    return USERS
-->

## Sessions

Every call carries the **visitor** — the browser making it and its
session. A visitor is a mapping of the session's values: read it like a
dict, write it like a dict, and the engine keeps the changes for the
visitor's next request, in any tab.

```vuka-html
<!-- pages/cart.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/cart")
class Cart(vuka.Live):
    count: int = 0

    def mount(self, ctx: vuka.Context):
        self.count = ctx.visitor.get("cart", 0)   # what an earlier request left

    def add(self, ctx: vuka.Context):
        self.count += 1
        ctx.visitor["cart"] = self.count          # kept for the next request
</script>

<p>{count} items <button onClick={add}>Add one</button></p>
```

The visitor is `ctx.visitor` in page handlers and guards, and
`req.visitor` — or a parameter annotated `vuka.Visitor` — in endpoints.

- **Values are JSON**: `visitor["k"] = v`, `del visitor["k"]`, and the
  mapping's reads (`get`, `in`, iteration). Each call reads the session as
  it is then, so a value one tab sets is there for the next call of
  another.
- **Who may write.** `mount`, events, `update` and endpoints write the
  session. `info` (it may run for many visitors at once) and guards only
  read; writing there raises.
- **`ctx.visitor.id`** names the session: the same across the visitor's
  pages, tabs and requests until it is cycled. It is a hash, never the
  cookie itself, and it isn't `ctx.session` (one live page's id).
- **`visitor.cycle()`** gives the session a new id and cookie, its values
  kept. A cookie needs an HTTP response, so it works in endpoints and in
  `mount` during a page's first render; in an event it raises.
- **Lifetime.** The engine keeps sessions in its memory for 14 days. They
  end when the engine exits and aren't shared between engines (see
  [replicas](/guide/configuration#replicas)).

## Signing visitors in

Signing in has three parts: a **loader** that turns a user id into your
user, an **endpoint** that checks a password and calls `vuka.sign_in`,
and **gates** that say which pages need a user.

```python
# auth.py
import vuka


@vuka.users(cache="5m")                 # the engine keeps a loaded user 5 minutes
def load(id: str, users: Users) -> User | None:
    return users.user(id)


@vuka.post("/login")
def login(body: dict):
    email = body["email"]
    user = USERS.by_email(email)
    if vuka.login_wait(email, user and user.id) is not None:     # locked: don't check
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


@vuka.get("/api/orders", auth=vuka.requires("orders.read"))
def orders(req: vuka.Request):
    return [{"id": 1, "owner": req.visitor.user_id}]
```

```vuka-html
<!-- pages/account.vuka.html -->
<script lang="python">
import vuka
import auth  # noqa: F401 — the loader and the sign-in endpoints


@vuka.live("/account", guards=[vuka.require_user])      # checked by the engine
class Account(vuka.Live):
    name: str = ""

    def mount(self, ctx: vuka.Context):
        self.name = ctx.user.name
</script>

<h1>Hello, {name}</h1>
<form method="post" action="/logout"><button>Sign out</button></form>
```

### The loader

`@vuka.users` marks the one function that loads a user. It takes the id
(a `str`) first, then [services](/guide/services) by annotation, and
returns a dataclass, a dict or `None`; it may be an `async def`.

- **`ctx.user`** is what the loader returned — rebuilt as the dataclass the
  loader is annotated to return — or `None` for an anonymous visitor.
- **`ctx.visitor`** also has `user_id`, `perms`, `roles` and
  `can("orders.read")`.
- **Permissions.** A user's `perms` and `roles` are its own (attributes or
  keys). A role's perms come from `@vuka.users(roles={"clerk": ["orders.*"]})`.
  `orders.*` grants everything under `orders`, `*` grants everything.
- **Caching.** The engine loads a user once per request, or keeps it for
  `cache`. A live page keeps the user it joined with.

### Signing in and out

`vuka.sign_in(id)` and `vuka.sign_out()` (also `ctx.visitor.sign_in` /
`sign_out`) take effect when the call returns.

- **A sign-in** loads the user, gives the session a new id and cookie
  (its values kept, so a cart survives signing in) and reloads the
  visitor's other live pages.
- **A sign-out** ends the session — the sign-in and its values — and
  begins a new one.
- Both set a cookie, so they belong in endpoints and in a page's
  first-render `mount`. In an event they raise.
- Signing in without a loader is a startup error.

### Gates

A gate is a check the engine makes **before your app hears of the
request**. A page lists one among its `guards=`; an endpoint takes one as
`auth=`.

| gate | passes when |
|---|---|
| `vuka.require_user` | someone is signed in |
| `vuka.requires(*perms)` | the user has every one of the perms |
| `vuka.requires_any(*perms)` | the user has at least one |

When a gate refuses, an anonymous page visit goes to the login page
(`"/login"`) with `?next=` set to where the visitor was going; a missing
perm is a 403; an API client gets a 401.

### Keeping users current

After you change a user's perms or record, call `vuka.refresh_user(id)`:
the next request loads it again, and its live pages at their next call.
Every `live_recheck` (60s) a live page reloads its user, and reloads
itself when the user is gone or its perms changed. `vuka.tokens.revoke_user(id)`
ends every session and token of a user ([APIs](/guide/apis#tokens)).

### The login throttle

Failed logins reported with `vuka.login_failed(login, user_id)` are
counted by the engine per login, per account and per client address.

- The default limits are 5 failures per login and 50 per address in 15
  minutes; set them with
  `@vuka.users(throttle={"per_login": …, "per_ip": …, "window": …})`.
- A failed login's answer takes at least `failed_login_time` (300ms), so
  timing doesn't reveal whether an account exists.
- `vuka.login_wait(login, user_id)` asks before checking a password, and
  returns `None` or a `vuka.Throttled(retry_after, message)`.
- `vuka.sign_in(id, login=…)` of a locked login is answered 429 with
  `Retry-After` by the engine.

Behind a load balancer, the engine needs `trusted_proxies` to see each
client's real address — without it every visitor shares the balancer's
address, and one visitor's failures lock everyone out
([Configuration](/guide/configuration#production-settings-in-server)).

## Guards

A gate covers "signed in" and "has a perm". Anything else — the visitor
owns this account, the order is still open — is a **guard**: a function
asked before a page mounts, on its first request, its live join and every
navigation to it.

```python
# guards.py
from urllib.parse import quote

import vuka


@vuka.guard
def signed_in(ctx):
    if ctx.user is None:
        return vuka.Redirect("/login?next=" + quote(ctx.url, safe=""))


@vuka.guard
def owner(ctx, id: int):
    if ctx.user is None or ctx.user.id != str(id):
        raise vuka.Refuse("forbidden", "not your account")
```

```vuka-html
<!-- pages/accounts/view.vuka.html -->
<script lang="python">
import vuka
import guards


@vuka.live("/accounts/{id}", guards=[vuka.require_user, guards.owner])
class AccountView(vuka.Live):
    id: vuka.Url[int] = 0
</script>

<h1>Account {id}</h1>
```

- **`ctx`** holds `guard`, `component`, `route`, `url`, `params` (the
  route's path parameters, as text), `state` (the page's URL-bound fields,
  converted), `query` (each query parameter's first value) and `visitor`
  (the session, read-only here). Each is a key and an attribute:
  `ctx["url"]` and `ctx.url` are the same. `ctx.user` is the signed-in
  user.
- **Parameters after `ctx`** bind by name from `state`, then `params`:
  `owner(ctx, id: int)` gets the page's `id`. A parameter whose annotation
  is a [provided type](/guide/services) is **injected** instead — the page
  handlers' rule — so a guard can ask the data it checks against:

  ```python
  @vuka.guard
  def owner(ctx, id: int, accounts: Accounts):
      if ctx.user is None or not accounts.owned_by(id, ctx.user.id):
          raise vuka.Refuse("forbidden", "not your account")
  ```

  A class annotation that no provider gives (and that isn't a dataclass)
  is a startup error naming the missing provider; `vuka.override`
  replaces a guard's service as anywhere.
- **The answer.** Returning `None` or `True` passes. `vuka.Redirect(url)`
  (returned or raised) sends the visitor there. `vuka.Refuse(code, message)`
  refuses the page with an error page — `not_found` 404, `unauthorized`
  401, `bad_request` 400, any other code 403 — and returning `False` is
  `Refuse("forbidden")`. Anything else a guard raises is the page's error.
- Guards are listed in order and asked in order; a page names them by
  function or by name. Guard names are app-wide.
- A guard may be an `async def`; it resolves its services on the event
  loop. `ctx` stays the first parameter, so guards written before
  injection keep working unchanged.

## The visitor in markup

Templates read the signed-in visitor with no code of yours: `ctx` is
built into every page, layout and component, filled by the engine from
the user it already holds.

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live("/")
class Home(vuka.Live):
    pass
</script>

<nav>
  if ctx.user {
    <a href="/account">{ctx.user.name}</a>
    if ctx.can("orders.read") {
      <a href="/orders">Orders</a>
    }
  } else {
    <a href="/login">Sign in</a>
  }
</nav>
```

`ctx.user` is the loader's record (its fields as the dataclass or dict
has them), `None` for an anonymous visitor; `ctx.can("perm")` matches the
user's perms as the gates do. A page reading `ctx` is personal: it shares
no broadcast render, and a cached page is kept per visitor. The name is
reserved: a field or a template variable named `ctx` is a startup error
([E0394](https://vuka-lang.github.io/errors/E0394)).

## A ready-made sign-in

`vuka new shop --lang=python --auth` scaffolds all of this against a
real users table ([The vuka command](/guide/cli)):

- `accounts.py`: the users table's queries, passwords hashed with
  `hashlib.scrypt` (a random salt per password; nothing to install), the
  `@vuka.users` loader, and the `/login` and `/logout` endpoints with the
  throttle, going on only to a `next` path of the app.
- `migrations/versions/0001_create_users.py`: the `users` table;
  `alembic upgrade head` creates it.
- `pages/register.vuka.html`, `pages/login.vuka.html` and
  `pages/account/index.vuka.html`, the last gated with
  `guards=[vuka.require_user]`.
- `tests/test_accounts.py`: register, sign in, the account page and sign
  out over the real engine, plus field errors, a wrong password and the
  lock after failed sign-ins.

`--auth` keeps users in the database, so it implies `--db` (SQLite unless
you pick another).

## Testing signed-in pages

`vuka.testing` keeps cookies as a browser does, so a test's `app.get` and
`app.join` are one visitor; `app.cookies.clear()` makes a new one.
`app.as_user("7")` signs the test's client in as user 7 (the loader loads
it) and `app.sign_out()` signs it out:

<!-- docs:nobuild -->
```python
def test_account(app):
    app.as_user("7")
    assert "Hello, Pat" in app.get("/account")
    app.sign_out()
    assert "Hello, Pat" not in app.get("/account")
```

See [Testing](/guide/testing).
