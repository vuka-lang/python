"""vuka.graphql: the schema from the decorators, the mounted endpoints,
injection and errors — in process, no engine. Needs strawberry-graphql
(``pip install 'vuka[graphql]'``), skipped without it."""

import concurrent.futures
import inspect

import pytest

strawberry = pytest.importorskip("strawberry", reason="vuka.graphql needs strawberry-graphql (vuka[graphql])")

import vuka
import vuka.graphql as gql
from vuka import _di, _endpoints
from vuka._errors import UserError, VukaError


@pytest.fixture(autouse=True)
def _clean():
    endpoints = dict(_endpoints._registry)
    yield
    gql.reset()
    _endpoints._registry.clear()
    _endpoints._registry.update(endpoints)


class Store:
    def __init__(self):
        self.pets = [{"id": 1, "name": "Rex", "kind": "dog"}, {"id": 2, "name": "Mia", "kind": "cat"}]


@pytest.fixture
def store():
    s = Store()

    @vuka.provide
    def provide_store() -> Store:
        return s

    return s


def _handle(query, *, variables=None, dev=False, path="/graphql", container=None):
    graph = _di.Graph.build({})
    _endpoints.plan(graph)
    body = {"query": query}
    if variables is not None:
        body["variables"] = variables
    out = _endpoints.handle(
        {"method": "POST", "endpoint": path, "url": path, "body": {"kind": "json", "data": body}},
        None,
        container or _di.Container(graph),
        dev=dev,
    )
    if isinstance(out, concurrent.futures.Future):
        out = out.result(10)
    return out


def test_schema_from_decorators(store):
    @gql.type
    class Pet:
        id: int
        name: str

    @gql.query
    def pets(store: Store, kind: str = "dog") -> list[Pet]:
        return [Pet(id=p["id"], name=p["name"]) for p in store.pets if p["kind"] == kind]

    @gql.mutation
    def add_pet(store: Store, name: str) -> Pet:
        return Pet(id=3, name=name)

    gql.mount("/graphql")
    sdl = gql._mounts["/graphql"].schema.as_str()
    # injected parameters never reach the schema; wire ones do, defaults kept
    assert 'pets(kind: String! = "dog"): [Pet!]!' in sdl
    assert "addPet(name: String!): Pet!" in sdl  # strawberry's camelCase convention
    assert "store" not in sdl


def test_execution_injects_services_and_context(store):
    @gql.query
    def first(store: Store, ctx: vuka.Context) -> str:
        assert ctx.call == "request"
        return store.pets[0]["name"]

    gql.mount("/graphql")
    out = _handle("{ first }")
    assert out["status"] == 200
    assert out["body"]["data"] == {"data": {"first": "Rex"}}


def test_async_resolver_and_info(store):
    @gql.query
    async def shout(info: strawberry.Info, name: str) -> str:
        assert isinstance(info.context, gql.GraphQLContext)
        assert info.context.request.method == "POST"
        return name.upper()

    gql.mount("/graphql")
    out = _handle('{ shout(name: "rex") }')
    assert out["body"]["data"] == {"data": {"shout": "REX"}}


def test_variables_and_input_types(store):
    @gql.input
    class NewPet:
        name: str
        kind: str = "dog"

    @gql.mutation
    def add(store: Store, pet: NewPet) -> str:
        return f"{pet.name}/{pet.kind}"

    @gql.query
    def ping() -> str:
        return "pong"

    gql.mount("/graphql")
    out = _handle(
        "mutation Add($pet: NewPet!) { add(pet: $pet) }",
        variables={"pet": {"name": "Mia", "kind": "cat"}},
    )
    assert out["body"]["data"] == {"data": {"add": "Mia/cat"}}


def test_user_error_message_on_the_wire(store):
    @gql.query
    def boom() -> int:
        raise UserError("pets are asleep")

    gql.mount("/graphql")
    out = _handle("{ boom }", dev=False)
    (err,) = out["body"]["data"]["errors"]
    assert err["message"] == "pets are asleep"
    assert err["path"] == ["boom"]


def test_unexpected_error_hidden_outside_dev(store, capsys):
    @gql.query
    def crash() -> int:
        raise RuntimeError("kaput")

    gql.mount("/graphql")
    (err,) = _handle("{ crash }", dev=False)["body"]["data"]["errors"]
    assert err["message"] == "internal error"
    (err,) = _handle("{ crash }", dev=True)["body"]["data"]["errors"]
    assert err["message"] == "RuntimeError: kaput"
    assert "RuntimeError: kaput" in capsys.readouterr().err  # the traceback is on the console


def test_bad_request_is_400(store):
    @gql.query
    def ping() -> str:
        return "pong"

    gql.mount("/graphql")
    out = _handle("")
    assert out["status"] == 400
    assert "query" in out["body"]["data"]["errors"][0]["message"]


def test_missing_provider_is_a_startup_error():
    class Never:
        pass

    @gql.query
    def q(svc: Never) -> int:
        return 1

    gql.mount("/graphql")
    with pytest.raises(VukaError, match="isn't a provided type"):
        _endpoints.plan(_di.Graph.build({}))


def test_resolver_registered_after_mount_joins_at_finalize(store):
    @gql.query
    def ping() -> str:
        return "pong"

    gql.mount("/graphql")

    @gql.query
    def late(store: Store) -> int:
        return len(store.pets)

    gql.finalize()
    assert "late" in gql._mounts["/graphql"].schema.as_str()
    out = _handle("{ late }")
    assert out["body"]["data"] == {"data": {"late": 2}}


def test_duplicate_field_name_errors(store):
    @gql.query
    def ping() -> str:
        return "pong"

    with pytest.raises(VukaError, match="is taken by"):

        @gql.query(name="ping")
        def other() -> str:
            return "nope"


def test_mount_needs_a_query():
    with pytest.raises(VukaError, match="no @vuka.graphql.query"):
        gql.mount("/graphql")


def test_mount_takes_a_built_schema():
    @strawberry.type
    class Query:
        @strawberry.field
        def hello(self, info: strawberry.Info) -> str:
            return f"hi {info.context.user or 'anon'}"

    gql.mount("/graphql", schema=strawberry.Schema(query=Query))
    out = _handle("{ hello }")
    assert out["body"]["data"] == {"data": {"hello": "hi anon"}}


def test_auth_and_limit_sit_on_the_post_endpoint(store):
    @gql.query
    def ping() -> str:
        return "pong"

    gql.mount("/graphql", auth=vuka.require_user, limit=vuka.Limit(5, per=60))
    post = _endpoints._registry[("POST", "/graphql")]
    assert post.manifest()["auth"] == {"require": "user"}
    assert post.manifest()["limit"] == {"rate": 5, "per": "60s"}
    get = _endpoints._registry[("GET", "/graphql")]
    assert "auth" not in get.manifest() and "limit" not in get.manifest()


def test_graphiql_is_development_only(store):
    @gql.query
    def ping() -> str:
        return "pong"

    gql.mount("/graphql")
    graph = _di.Graph.build({})
    _endpoints.plan(graph)
    c = _di.Container(graph)
    params = {"method": "GET", "endpoint": "/graphql", "url": "/graphql"}
    assert _endpoints.handle(dict(params), None, c, dev=False)["status"] == 404
    out = _endpoints.handle(dict(params), None, c, dev=True)
    assert out["status"] == 200
    assert out["headers"]["Content-Type"].startswith("text/html")
    assert "graphiql" in out["body"]["data"].lower()


def test_graphiql_forced_on_and_off(store):
    @gql.query
    def ping() -> str:
        return "pong"

    gql.mount("/graphql", graphiql=True)
    gql.mount("/graphql2", graphiql=False)
    graph = _di.Graph.build({})
    _endpoints.plan(graph)
    c = _di.Container(graph)
    on = _endpoints.handle({"method": "GET", "endpoint": "/graphql", "url": "/graphql"}, None, c, dev=False)
    assert on["status"] == 200
    off = _endpoints.handle({"method": "GET", "endpoint": "/graphql2", "url": "/graphql2"}, None, c, dev=True)
    assert off["status"] == 404


def test_resolver_needs_annotations(store):
    with pytest.raises(VukaError, match="no annotation"):

        @gql.query
        def q(x) -> int:
            return x

        gql.mount("/graphql")

    gql.reset()
    with pytest.raises(VukaError, match="return annotation"):

        @gql.query
        def r(x: int):
            return x

        gql.mount("/graphql")


def test_mount_path_taken_by_another_module(store):
    @gql.query
    def ping() -> str:
        return "pong"

    gql.mount("/graphql")
    gql._mounts["/graphql"].module = "elsewhere"  # as if another module mounted it
    with pytest.raises(VukaError, match="mounted at"):
        gql.mount("/graphql")


def test_wrapper_signature_shows_only_wire_args(store):
    @gql.query
    def pets(store: Store, ctx: vuka.Context, kind: str, limit: int = 5) -> str:
        return kind

    gql.mount("/graphql")
    spec = _endpoints._registry[("POST", "/graphql")]
    names = [a.name for a in spec.args]
    assert names[:3] == ["request", "ctx", "body"]
    assert len([n for n in names if n.startswith("s")]) == 1  # Store, once
    sig = inspect.signature(spec.fn)
    assert list(sig.parameters) == names
