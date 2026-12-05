# APIs

[[toc]]

Not every route is a page. A JSON API for a mobile app, a CSV export, a
webhook a payment provider calls — these are **endpoints**: plain
functions answering one request each, served beside your pages by the
same engine, with the same sessions, sign-in and permission gates.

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
        self.rows = {"7": User("7", "Pat", hashlib.sha256(b"secret").hexdigest(), ["orders.read"])}

    def user(self, id: str):
        return self.rows.get(id)

    def by_email(self, email: str):
        return self.rows.get("7") if email == "pat@example.com" else None


class Store:
    def orders_of(self, user_id: str) -> list[dict]:
        return [{"id": 1, "owner": user_id, "total": 12.5}]

    def pets(self, kind: str) -> list[dict]:
        return [{"id": 1, "kind": kind, "name": "Rex"}]


USERS = Users()
STORE = Store()
-->

## Endpoints

Decorate a module function with `@vuka.get`, `@vuka.post`, `@vuka.put`,
`@vuka.patch` or `@vuka.delete`. It can live in any module the app
imports, or in a page's header.

```python
# pets.py
from dataclasses import dataclass

import vuka


@dataclass
class NewPet:
    name: str
    kind: str = "dog"


@vuka.get("/api/pets/{id}")
def pet(id: int, full: bool = False):
    return {"id": id, "full": full}


@vuka.post("/api/pets")
def create(body: NewPet):               # a dataclass: the JSON body, checked
    return vuka.Response(201, {"id": 9, "name": body.name}, {"Location": "/api/pets/9"})


@vuka.get("/pets.csv")
def export(kind: str = "dog"):
    rows = STORE.pets(kind)
    csv = "id,name\n" + "".join(f"{p['id']},{p['name']}\n" for p in rows)
    return vuka.Response(200, csv, {"Content-Type": "text/csv"})
```

`GET /api/pets/4?full=true` answers `{"id": 4, "full": true}`.
`vuka.route(method, path)` is the same decorator with the method as an
argument. Pass `limit=vuka.Limit(…)` to any of them to rate-limit the
endpoint (see [Rate Limits](/guide/limits)).

### Where arguments come from

Each parameter is filled from the request by what it is:

| parameter | filled with |
|---|---|
| named like a path parameter (`id` for `{id}`) | that path segment, converted to its annotation: `str`, `int`, `float` or `bool`. A value that doesn't convert is a 404, the function never called |
| annotated `vuka.Request` | the request: `method`, `url`, `params`, `query`, `headers`, `body`, `kind`, `visitor` |
| annotated `vuka.Visitor` | the visitor's session ([Sessions](/guide/users#sessions)) |
| named `body`, or annotated with a dataclass | the request's body: a JSON value, a `str` for text, `bytes` for anything else (a `bytes` annotation takes any body) |
| annotated with a [provided type](/guide/services), or `vuka.Context` | injected — see [Services in endpoints](#services-in-endpoints) |
| anything else | a query parameter; `list[...]` takes every value |

A value that doesn't convert, or a missing required one, is answered 422.

### Services in endpoints

A parameter whose annotation is a provided type (`@vuka.provide`) is
injected, exactly as in a page's handlers — the
[injection rule](/guide/services#the-injection-rule) is the same one:

```python
import vuka


class Catalog:
    def pets(self, kind: str) -> list[dict]: ...


@vuka.provide
def catalog() -> Catalog:
    return Catalog()


@vuka.get("/api/pets/{id}")
def pet(id: int, catalog: Catalog, full: bool = False):
    return catalog.pets("dog")[id]
```

`id` and `full` still come from the request; `catalog` comes from the
container. `vuka.Context` injects too (`call` is `"request"`; its
`visitor` is the request's). A `scope="call"` provider is built per
request and torn down when the function returns; an `async def` endpoint
resolves its services on the event loop; `vuka.override` replaces a
service here as anywhere ([Testing](/guide/testing)).

Mistakes surface at startup, not at the first request: a class annotation
that is neither provided, a dataclass, `vuka.Request` nor `vuka.Visitor`
is a startup error naming the missing provider, and a provided type that
would also read as the body — a provided dataclass annotation, or a
provider-typed parameter named `body` — is a startup error asking you to
disambiguate.

### What a function returns

| return value | response |
|---|---|
| `vuka.Response(status, body, headers)` | exactly that |
| `vuka.stream(...)`, `vuka.sse(...)` | a body sent as it is produced ([Streamed responses](#streamed-responses)) |
| `None` | 204 No Content |
| `bytes` | `application/octet-stream` |
| `str` | `text/plain` |
| any other JSON value | `application/json` |

An exception is a 500; its text is shown only in development. A function
may be an `async def`.

### Limits of this version

- **Bodies** are capped at 1 MiB each way: a larger request is a 413
  before the function runs, a larger response is an error — unless the
  response is [streamed](#streamed-responses). A [raw
  prefix](#raw-prefixes) reads a request's body as it arrives.
- **Request headers** a function sees: Accept, Accept-Language,
  Content-Type, the If-* conditionals, Referer, User-Agent and
  X-Requested-With — no cookies, and Authorization only under a token API
  prefix (below).
- **Response headers** a function may set: Cache-Control,
  Content-Disposition, Content-Language, Content-Type, ETag, Expires,
  Last-Modified, Location, Retry-After and Vary.
- **Cross-site writes.** A browser's cross-site POST, PUT, PATCH or DELETE
  is refused (403); scripts and servers aren't browsers and pass.
- A GET endpoint can't take a page's route.

### Caching a GET

A GET endpoint whose answer is the same for everyone can be cached by the
engine, which then answers repeat requests without calling Python, with
an `ETag` and a 304 when the client's copy is current:

```python
import vuka


@vuka.get("/api/pets", cache=vuka.Cache(ttl="5m", tags=["pets"]))
def pets():
    return STORE.pets("dog")
```

`vuka.cache.purge("pets")` drops it after a change. See
[the page cache](/guide/performance#the-page-cache).

### Gates on endpoints

`auth=` takes the same gates as pages ([Users](/guide/users#gates)):

```python
import vuka


@vuka.get("/api/me", auth=vuka.require_user)
def me(req: vuka.Request):
    return {"id": req.visitor.user_id, "perms": list(req.visitor.perms)}
```

## Streamed responses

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

## Raw prefixes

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
prefix, the cross-origin check, a rate limit). A raw handler writes no
session and flashes nothing. Handlers may be `async def`.
`@vuka.raw(prefix, limit=vuka.Limit(…))` rate-limits the prefix (see
[Rate Limits](/guide/limits)).

## Token APIs and CORS

Clients that aren't your pages — a mobile app, a CLI, a partner's server,
a script on another origin — sign in with a **bearer token** instead of
the browser's cookie. Declare the API's prefix with `vuka.api`, issue
tokens from an endpoint, and gate the rest:

```python
# api.py
import vuka

vuka.api("/api/v1/", cors=vuka.CORS(origins=["https://shop.example"]))


@vuka.users
def load(id: str) -> User | None:
    return USERS.user(id)


@vuka.post("/api/v1/token")
def token(body: dict):
    email = body["email"]
    u = USERS.by_email(email)
    if (wait := vuka.login_wait(email, u and u.id)) is not None:
        return vuka.Response(429, {"error": wait.message}, {"Retry-After": str(wait.retry_after)})
    if u is None or not check_password(body["password"], u.hash):
        vuka.login_failed(email, u and u.id)
        return vuka.Response(401, {"error": "invalid login or password"})
    t = vuka.tokens.issue(u.id, name="mobile")
    return {"access_token": t.token, "token_type": "Bearer", "expires_in": t.expires_in}


@vuka.get("/api/v1/orders", auth=vuka.requires("orders.read"))
def orders(req: vuka.Request):
    return STORE.orders_of(req.visitor.user_id)


@vuka.post("/api/v1/logout")
def logout(req: vuka.Request):
    vuka.tokens.revoke(req.headers["authorization"])
```

A client then calls:

```console
$ curl -X POST https://shop.example/api/v1/token -H 'Content-Type: application/json' \
    -d '{"email": "pat@example.com", "password": "secret"}'
{"access_token": "vka_…", "token_type": "Bearer", "expires_in": 2592000}
$ curl https://shop.example/api/v1/orders -H 'Authorization: Bearer vka_…'
```

### `vuka.api`

`vuka.api(prefix, cors=None, token_only=True, limit=None)` declares a
prefix an API. Pass `limit=vuka.Limit(…)` to rate-limit the whole prefix —
one budget shared by every endpoint and raw request under it (see
[Rate Limits](/guide/limits)).
Under a token-only prefix the engine strips the request's cookies and
drops any `Set-Cookie` from the answer, so a browser's session never signs
a request in and a cross-site script can't ride it; for the same reason
the cross-site write check is lifted there.

- Its endpoints see the `Authorization` header in `req.headers`.
- `req.visitor` has no session (`id` is `""`, and writing the session
  raises), but `login_failed` and `login_wait` count in the throttle as
  anywhere.
- No page may live under a token-only prefix: pages need the cookie.

### `vuka.CORS`

`vuka.CORS(origins, methods=…, headers=…, expose_headers=…, credentials=False, max_age=…)`
lets scripts on other origins read the API's answers. The engine answers
preflight requests (204) before any route or gate runs. By default it
allows GET, HEAD and POST and the `Content-Type` header (plus
`Authorization` under a token-only prefix). `["*"]` allows any origin; an
origin not listed gets answers without the CORS headers, which its
browser then hides from the script.

CORS is not access control — it only says which pages may *read* an
answer. Gate the endpoints.

### Tokens {#tokens}

`vuka.tokens.issue(user_id, name="", ttl=None)` returns a
`vuka.tokens.Token` with `token`, `expires` and `expires_in`.

- The token is `vka_` followed by 32 random bytes, shown once: the engine
  keeps only its SHA-256.
- It lasts `ttl` (seconds, a `timedelta`, or text such as `"720h"`), else
  `@vuka.users(token_ttl=…)`, 30 days by default.
- `vuka.tokens.revoke(token)` ends one token (its live pages close).
  `vuka.tokens.revoke_user(id)` ends every token and session of a user,
  and the JWTs issued for it before now.

A request carrying `Authorization: Bearer <token>` — on any route, not
only under the API prefix — is signed in as the token's user, loaded with
the `@vuka.users` loader, for the gates, `req.visitor.user` and
`ctx.user`.

- A token that doesn't verify (unknown, expired, revoked) is answered 401
  by the engine before your app hears of it; it is never served as
  anonymous.
- A gate refusing an anonymous API client answers 401 JSON with
  `WWW-Authenticate: Bearer`. A browser's page visit (`Accept: text/html`)
  goes to the login page instead. A missing perm is 403.

::: warning Tokens live in the engine's memory
Restarting the engine ends every token (clients sign in again), and two
engines don't share them. When that matters, use JWTs.
:::

## JWTs

When another service signs your tokens — an identity provider, a
gateway — accept its JWTs with `@vuka.users(jwt=True)`. That declares a
`[jwt]` settings table:

| key | meaning |
|---|---|
| `key` | HS256's shared secret, at least 32 bytes |
| `public_key` | RS256's public key: a PEM block or a file's path |
| `issuer` | the `iss` a token must carry, when set |
| `audience` | the `aud` a token must carry, when set |
| `leeway` | clock skew allowed (default a minute) |

Set exactly one of `key` and `public_key`; it also pins the algorithm.
Keep secrets out of files — `JWT_KEY` in the environment sets `key`:

```toml
[jwt]
audience = "shop"
# key comes from the environment: JWT_KEY
```

A token's `sub` is the user id passed to your loader; `exp` is required.
Without a key, JWTs are refused.
