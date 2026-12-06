# GraphQL

[[toc]]

A GraphQL API serves clients that pick their fields — a mobile app, a
partner's dashboard, an internal tool — from one schema. `vuka.graphql`
builds that schema from decorated module functions and mounts it as an
ordinary endpoint, so everything an [endpoint](/guide/apis) gets, the
schema gets: the engine's routing, [sessions and sign-in](/guide/users),
`auth=` gates, [rate limits](/guide/limits), and a `vuka.api` prefix's
bearer tokens and CORS.

It needs the [Strawberry](https://strawberry.rocks) package — the types
below are Strawberry types, re-exported — which installs with the
`graphql` extra:

```sh
pip install 'vuka[graphql]'
```

<!-- docs:context
from dataclasses import dataclass, field

import vuka


@dataclass
class User:
    id: str
    name: str
    perms: list[str] = field(default_factory=list)


@vuka.users
def load_user(id: str) -> User | None:
    return User(id, "Ann")
-->

## The schema

Declare types with `@vuka.graphql.type`, and resolvers with
`@vuka.graphql.query` and `@vuka.graphql.mutation` on module functions.
Every resolver in every module the app imports joins **one app schema**,
the way `@vuka.cron` functions join one scheduler:

```python
# petql.py
import vuka
import vuka.graphql as gql


class Store:
    def __init__(self):
        self.rows = [
            {"id": 1, "name": "Rex", "kind": "dog"},
            {"id": 2, "name": "Mia", "kind": "cat"},
        ]


@vuka.provide
def store() -> Store:
    return Store()


@gql.type
class Pet:
    id: int
    name: str
    kind: str


@gql.query
def pets(store: Store, kind: str = "dog") -> list[Pet]:
    return [Pet(**r) for r in store.rows if r["kind"] == kind]


@gql.mutation
async def add_pet(store: Store, name: str, kind: str = "dog") -> Pet:
    row = {"id": len(store.rows) + 1, "name": name, "kind": kind}
    store.rows.append(row)
    return Pet(**row)


gql.mount("/graphql")
```

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka
import petql  # noqa: F401 — the schema and the mount


@vuka.live("/")
class Index(vuka.Live):
    pass
</script>

<p>See /graphql</p>
```

The field is named after the function, in GraphQL's camelCase (`add_pet`
→ `addPet`; `@gql.query(name="…")` names one by hand), its arguments
after the function's parameters, and its type after the return
annotation — the schema above is:

```
type Query {
  pets(kind: String! = "dog"): [Pet!]!
}

type Mutation {
  addPet(name: String!, kind: String! = "dog"): Pet!
}
```

Clients POST their documents to the mounted path:

```sh
curl -s localhost:8080/graphql -H 'Content-Type: application/json' \
  -d '{"query": "{ pets(kind: \"cat\") { id name } }"}'
```

`@vuka.graphql.input`, `interface`, `enum`, `field` and `ID` re-export
Strawberry's, so input types and the rest are [Strawberry's
documentation](https://strawberry.rocks/docs)'s. A schema you build with
Strawberry yourself mounts directly — `gql.mount("/graphql",
schema=my_schema)` — and skips the registry.

## Where a resolver's arguments come from

A resolver's parameters follow the [endpoints'
rule](/guide/apis#where-arguments-come-from):

- a parameter annotated with a **provided type** is injected
  (`store: Store` above; [Services](/guide/services)) and never appears
  in the schema;
- one annotated **`vuka.Context`** is the call — `ctx.user` the
  signed-in user, `ctx.visitor` the session
  ([Sessions](/guide/users#sessions));
- one annotated **`strawberry.Info`** is the field's info; its
  `context` carries the vuka call (`info.context.ctx`, `.user`,
  `.request`);
- every **other parameter is a GraphQL argument**: scalars, lists, and
  `@vuka.graphql.input` types. Non-pointer arguments are required; a
  default makes one optional.

```python
# whoami.py
import vuka
import vuka.graphql as gql


@gql.query
def me(ctx: vuka.Context) -> str | None:
    return ctx.user.name if ctx.user else None
```

Resolvers may be `def` or `async def`. An `async def` runs on the SDK's
event loop, so async database layers — `vuka.AsyncDb`
([Databases](/guide/databases)), Tortoise models — are awaited directly.
A plain `def` runs inline in the execution, so keep blocking work out of
it or make the resolver async. A parameter whose annotated class no
provider gives is a startup error naming the resolver and the type, as
an endpoint's is.

## Mounting: auth, rate limits, tokens and CORS

`vuka.graphql.mount(path)` registers two endpoints: `POST path` executes
queries and mutations, and `GET path` serves
[GraphiQL](#graphiql-in-development). Because they are endpoints, the
engine's machinery applies before your code runs:

```python
# gated.py
import vuka
import vuka.graphql as gql


@gql.query
def ping() -> str:
    return "pong"


gql.mount(
    "/api/graphql",
    auth=vuka.require_user,
    limit=vuka.Limit(60, per="1m"),
)
```

- **`auth=`** is a gate — `vuka.require_user`, `vuka.requires(…)`,
  `vuka.requires_any(…)` — the engine checks before execution
  ([Gates](/guide/users#gates)); an anonymous request is a 401, a
  refused one a 403.
- **`limit=`** is a [`vuka.Limit`](/guide/limits): past it the engine
  answers 429 with `Retry-After`, without calling the app. Without one
  the mount answers to a covering API prefix's limit, else the app's.
- Mounting **under a [`vuka.api` prefix](/guide/apis#vuka-api)** —
  `vuka.api("/api/", cors=…)` with the mount at `/api/graphql` — gives
  the schema the prefix's behavior whole: cookies off, sign-in by
  `Authorization: Bearer` ([Tokens](/guide/apis#tokens)), preflights and
  CORS answered by the engine.

Call `mount()` at module level. Resolvers may be declared in any module
the app imports, before or after the mount — the schema is finalized
once the app's modules are loaded.

## GraphiQL in development

`GET` on the mount path serves Strawberry's GraphiQL page **in
development only** (`python app.py --dev`). In production it answers
404, unless the mount opts in — `mount("/graphql", graphiql=True)` keeps
it on, `graphiql=False` turns it off everywhere. The page itself is
static; every query it runs goes through the mount's own gates.

## Errors

Execution errors travel as GraphQL-spec `errors` entries, and the
console gets what [Errors and Debugging](/guide/errors) promises:

- **`vuka.UserError`** is the app's own refusal: its message goes on the
  wire as it is, and the console prints one located line, no traceback.
- **Any other exception** answers `"internal error"` outside
  development (the exception's type and text in it), and the console
  gets the traceback.
- A query's own mistakes — parse errors, unknown fields, bad arguments —
  travel whole; they are the client's, like an endpoint's 422.

```python
# refusals.py
import vuka
import vuka.graphql as gql


@gql.query
def transfer(ctx: vuka.Context, amount: int) -> str:
    if amount <= 0:
        raise vuka.UserError("the amount must be positive")
    return "ok"
```

## Testing

A mounted schema is tested like any endpoint, with
[`vuka.testing`](/guide/testing): start the app, POST a document, read
the JSON.

<!-- docs:nobuild -->
```python
import json
import urllib.request

import vuka.testing


def test_pets():
    with vuka.testing.start(".") as app:
        req = urllib.request.Request(
            app.url("/graphql"),
            data=json.dumps({"query": "{ pets { name } }"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as r:
            assert json.loads(r.read())["data"]["pets"]
```

## Not yet: subscriptions

GraphQL subscriptions are not in this version: the mount executes
queries and mutations. For data pushed to the browser, live pages
already subscribe and re-render ([Broadcasts](/guide/pages#broadcasts)),
and other clients stream over [`vuka.sse`](/guide/apis#streamed-responses).
Subscriptions over the same seam are a planned follow-up.
