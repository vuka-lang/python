"""End to end: vuka.graphql with the real engine.

An app mounting the registry schema: queries and mutations over POST,
services and ``ctx.user`` injected into resolvers, an ``auth=`` gate the
engine checks, a ``limit=`` the engine answers 429, GraphiQL gated to
development. Runs with the engine and compiler binaries (VUKA_ENGINE_BIN,
VUKA_BIN) and strawberry-graphql, skipped without either.
"""

import json
import sys
import urllib.error
import urllib.request

import pytest

pytest.importorskip("strawberry", reason="vuka.graphql needs strawberry-graphql (vuka[graphql])")

import vuka.graphql as gql
import vuka.testing
from vuka import _api, _endpoints, _identity

pytestmark = vuka.testing.requires_engine

SHOP = """
from dataclasses import dataclass, field

import vuka
import vuka.graphql as gql


@dataclass
class User:
    id: str
    name: str
    perms: list[str] = field(default_factory=list)


USERS = {"7": User("7", "Ann")}


@vuka.users
def load(id: str) -> User | None:
    return USERS.get(id)


class Store:
    def __init__(self):
        self.rows = [{"id": 1, "name": "Rex", "kind": "dog"}, {"id": 2, "name": "Mia", "kind": "cat"}]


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


@gql.query
def me(ctx: vuka.Context) -> str | None:
    return ctx.user.name if ctx.user else None


@gql.mutation
async def add_pet(store: Store, name: str, kind: str = "dog") -> Pet:
    row = {"id": len(store.rows) + 1, "name": name, "kind": kind}
    store.rows.append(row)
    return Pet(**row)


@gql.query
def boom() -> int:
    raise vuka.UserError("pets are asleep")


gql.mount("/graphql")
gql.mount("/limited", limit=vuka.Limit(2, per=60))
gql.mount("/locked", auth=vuka.require_user)
gql.mount("/open", graphiql=True)
"""

INDEX = """<script lang="python">
import vuka
import shopql  # noqa: F401 — the schema, the loader and the mounts


@vuka.live("/")
class Index(vuka.Live):
    pass
</script>

<p>home</p>
"""


@pytest.fixture
def app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(INDEX)
    (tmp_path / "shopql.py").write_text(SHOP)
    try:
        with vuka.testing.start(tmp_path, name="shopql") as a:
            yield a
    finally:
        sys.modules.pop("shopql", None)
        _endpoints.forget("shopql")
        _identity.reset()
        _api.reset()
        gql.forget(["shopql"])


def _post(app, path, query, variables=None, headers=None, cookies=False):
    handlers = [urllib.request.HTTPCookieProcessor(app.cookies)] if cookies else []
    opener = urllib.request.build_opener(*handlers)
    body = {"query": query}
    if variables is not None:
        body["variables"] = variables
    req = urllib.request.Request(app.url(path), data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    if cookies:
        req.add_header("Origin", app.url(""))  # a cookie-carrying POST passes the engine's same-origin check
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.headers, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw
        return e.code, e.headers, parsed


def test_query_and_mutation(app):
    status, headers, body = _post(app, "/graphql", '{ pets(kind: "cat") { id name } }')
    assert status == 200, body
    assert headers["Content-Type"].startswith("application/json")
    assert body == {"data": {"pets": [{"id": 2, "name": "Mia"}]}}

    status, _, body = _post(
        app, "/graphql", "mutation Add($name: String!) { addPet(name: $name) { id name kind } }", {"name": "Bo"}
    )
    assert status == 200, body
    assert body == {"data": {"addPet": {"id": 3, "name": "Bo", "kind": "dog"}}}

    status, _, body = _post(app, "/graphql", '{ pets { name } }')
    assert [p["name"] for p in body["data"]["pets"]] == ["Rex", "Bo"]


def test_user_reaches_resolvers(app):
    status, _, body = _post(app, "/graphql", "{ me }", cookies=True)
    assert status == 200 and body == {"data": {"me": None}}
    app.as_user("7")
    status, _, body = _post(app, "/graphql", "{ me }", cookies=True)
    assert status == 200 and body == {"data": {"me": "Ann"}}


def test_auth_gate_checked_by_the_engine(app):
    status, _, body = _post(app, "/locked", "{ me }", cookies=True)
    assert status == 401, body
    app.as_user("7")
    status, _, body = _post(app, "/locked", "{ me }", cookies=True)
    assert status == 200 and body == {"data": {"me": "Ann"}}


def test_rate_limited_429(app):
    for _ in range(2):
        status, _, body = _post(app, "/limited", "{ me }")
        assert status == 200, body
    status, headers, body = _post(app, "/limited", "{ me }")
    assert status == 429, body
    assert int(headers["Retry-After"]) > 0


def test_user_error_message_on_the_wire(app):
    status, _, body = _post(app, "/graphql", "{ boom }")
    assert status == 200
    (err,) = body["errors"]
    assert err["message"] == "pets are asleep" and err["path"] == ["boom"]


def test_graphiql_gated_to_development(app):
    # the engine runs without --dev: the default mount answers 404, graphiql=True serves the page
    status, _, _ = _get(app, "/graphql")
    assert status == 404
    status, headers, body = _get(app, "/open")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert "graphiql" in body.lower()


def _get(app, path):
    req = urllib.request.Request(app.url(path), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()
