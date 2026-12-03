"""Identity (vuka-lang/python#38): the user loader, gates, sign-in writes, startup checks."""

import dataclasses
import json

import pytest
from conftest import stub_compiler

import vuka
from vuka import _endpoints, _identity
from vuka._app import load_app
from vuka._errors import VukaError
from vuka._visitor import Visitor, visitor_of, with_writes
from vuka._worker import Worker

IR = {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["name"], "esc": "text"}]}


@pytest.fixture(autouse=True)
def _clean():
    _identity.reset()
    yield
    _identity.reset()


@dataclasses.dataclass
class User:
    id: str
    name: str
    perms: list[str] = dataclasses.field(default_factory=list)


def test_gates():
    assert vuka.require_user.manifest() == {"require": "user"}
    assert vuka.requires("a", "b").manifest() == {"requires": ["a", "b"]}
    assert vuka.requires_any("a").manifest() == {"requires_any": ["a"]}
    assert repr(vuka.requires("x")) == "vuka.requires('x')"
    with pytest.raises(VukaError, match="name a perm"):
        vuka.requires()
    with pytest.raises(TypeError):
        vuka.requires("")
    gate, guards = _identity.split_gates([vuka.require_user, "owner"], "here")
    assert gate is vuka.require_user and guards == ("owner",)
    with pytest.raises(VukaError, match="2 gates"):
        _identity.split_gates([vuka.require_user, vuka.requires("x")], "here")
    assert _identity.perm_match("orders.*", "orders.read") and not _identity.perm_match("orders.*", "ordersx")
    assert _identity.perm_match("*", "x") and not _identity.perm_match("orders", "orders.read")


def test_users_decorator_and_config():
    @vuka.users(cache=300, roles={"clerk": ["orders.*"]}, throttle={"per_login": 3}, login="/signin")
    def load(id: str) -> User | None:
        return User(id, "Ann") if id == "7" else None

    spec = _identity.loader
    assert spec.returns is User
    assert spec.manifest() == {
        "user_cache": "300000ms",
        "login": "/signin",
        "roles": {"clerk": ["orders.*"]},
        "throttle": {"per_login": 3, "per_ip": 50, "window": "15m"},
    }
    # the same function again (a reload) replaces itself; another is an error
    vuka.users(load)

    def other(id: str):
        return None

    with pytest.raises(VukaError, match="give one loader"):
        vuka.users(other)
    with pytest.raises(VukaError, match="unknown keys"):
        _identity.reset()
        vuka.users(throttle={"burst": 1})(other)
    with pytest.raises(VukaError, match="takes the user's id first"):
        vuka.users(lambda: None)  # type: ignore[arg-type]


def test_result_and_record():
    @vuka.users
    def load(id: str) -> User | None: ...

    assert _identity.result_of(None) == {"user": None}
    assert _identity.result_of(User("7", "Ann", ["a.*"])) == {
        "user": {"id": "7", "name": "Ann", "perms": ["a.*"]},
        "perms": ["a.*"],
    }
    assert _identity.result_of({"name": "Bob", "roles": ["clerk"]}) == {
        "user": {"name": "Bob", "roles": ["clerk"]},
        "roles": ["clerk"],
    }
    with pytest.raises(vuka.UserError, match="a list of non-empty strings"):
        _identity.result_of({"perms": "admin"})
    with pytest.raises(vuka.UserError, match="a dataclass or a dict"):
        _identity.result_of("ann")
    u = _identity.record_of(
        {"id": "7", "perms": ["a.*"], "roles": [], "record": {"id": "7", "name": "Ann", "perms": ["a.*"], "extra": 1}}
    )
    assert u == User("7", "Ann", ["a.*"])
    assert _identity.record_of(None) is None


def _params(user=None, call="r1"):
    return {"visitor": {"id": "v", "values": {"cart": 1}, "user": user, "call": call}}


ANN = {"id": "7", "perms": ["orders.*"], "roles": ["clerk"], "record": {"id": "7", "name": "Ann", "perms": []}}


def test_visitor_user_and_writes():
    @vuka.users
    def load(id: str) -> User | None: ...

    v = visitor_of(_params(ANN), "request")
    assert v.user == User("7", "Ann", []) and v.user_id == "7" and v.call_ref == "r1"
    assert v.can("orders.write") and not v.can("users.read") and v.roles == ["clerk"]
    v.sign_out()
    assert v.writes() == {"sign_out": True}
    v.sign_in(8, login="bob@example.com")
    assert v.writes() == {"sign_in": {"user": "8"}, "login": {"login": "bob@example.com", "user": "8", "ok": True}}

    anon = visitor_of(_params(), "mount")
    assert anon.user is None and anon.user_id is None and not anon.can("x")
    anon.sign_out()  # nobody signed in: nothing
    assert anon.writes() is None
    anon.login_failed("ann", 7)
    assert anon.writes() == {"login": {"login": "ann", "ok": False, "user": "7"}}

    # module-level calls write to the call's visitor
    req = visitor_of(_params(), "request")
    vuka.sign_in("7")
    assert with_writes({}, req) == {"session": {"sign_in": {"user": "7"}}}


def test_sign_in_rules():
    @vuka.users
    def load(id: str) -> User | None: ...

    ev = visitor_of(_params(ANN), "event")
    with pytest.raises(VukaError, match="needs an HTTP"):
        ev.sign_in("7")
    with pytest.raises(VukaError, match="needs an HTTP"):
        ev.sign_out()
    ev.login_failed("ann")  # counting a failure needs no cookie
    with pytest.raises(VukaError, match="info and guards read it"):
        visitor_of(_params(), "info").sign_out()
    _identity.reset()
    with pytest.raises(VukaError, match="no @vuka.users loader"):
        visitor_of(_params(), "request").sign_in("7")


def test_load_user_call_with_services():
    class Store:
        def __init__(self):
            self.users = {"7": User("7", "Ann", ["a"])}

    @vuka.provide
    def store() -> Store:
        return Store()

    @vuka.users
    def load(id: str, s: Store) -> User | None:
        return s.users.get(id)

    from vuka import _di

    graph = _di.Graph.build({})
    _identity.plan(graph)
    w = Worker({}, container=_di.Container(graph))
    assert w.handle("load_user", {"id": "7"}) == {"user": {"id": "7", "name": "Ann", "perms": ["a"]}, "perms": ["a"]}
    assert w.handle("load_user", {"id": "9"}) == {"user": None}


def test_load_user_async():
    @vuka.users
    async def load(id: str) -> dict | None:
        return {"name": id}

    from vuka import _di

    graph = _di.Graph.build({})
    _identity.plan(graph)
    out = Worker({}, container=_di.Container(graph)).handle("load_user", {"id": "7"})
    assert out.result(timeout=5) == {"user": {"name": "7"}}


def test_manifest_and_caps(write_page):
    page = write_page(
        "account",
        """
        import vuka

        @vuka.users
        def load(id: str) -> dict | None:
            return {"name": "Ann"}

        @vuka.get("/api/me", auth=vuka.requires("me.read"))
        def me():
            return {}

        @vuka.live("/account", guards=[vuka.require_user])
        class Account(vuka.Live):
            name: str = ""
        """,
    )
    app = load_app(page.parent, stub_compiler(IR), "shop")
    for p in app.pages:
        _endpoints.forget(p.module.__name__)
    assert app.manifest["routes"][0]["auth"] == {"require": "user"}
    assert "guards" not in app.manifest["routes"][0]
    assert {"method": "GET", "path": "/api/me", "auth": {"requires": ["me.read"]}} in app.manifest["endpoints"]
    assert app.manifest["identity"] == {}
    assert "identity" in app.caps()
    json.dumps(app.manifest)


def test_startup_checks(write_page):
    page = write_page(
        "account",
        """
        import vuka

        @vuka.live("/account", guards=[vuka.require_user])
        class Account(vuka.Live):
            name: str = ""
        """,
    )
    with pytest.raises(VukaError, match="no @vuka.users loader"):
        load_app(page.parent, stub_compiler(IR), "shop")


def test_startup_check_sign_in_without_loader(write_page):
    page = write_page(
        "index",
        """
        import vuka

        @vuka.live("/")
        class Index(vuka.Live):
            name: str = ""

            def mount(self, ctx: vuka.Context):
                if ctx.visitor.get("x"):
                    vuka.sign_in("7")
        """,
    )
    with pytest.raises(VukaError, match="sign_in signs visitors in or out, and the app has no @vuka.users loader"):
        load_app(page.parent, stub_compiler(IR), "shop")


def test_visitor_without_identity_is_as_before():
    v = Visitor("v", {}, None, call="mount")
    assert v.user is None and v.call_ref == "" and v.writes() is None
