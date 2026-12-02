"""Dependency injection: @vuka.provide, vuka.Context, vuka.override (vuka-lang/python#13)."""

import signal
import subprocess
import sys
import threading
from collections.abc import Iterator

import pytest
from conftest import stub_compiler
from test_run import _fake_app, _lines, _wait_line
from test_watch import _loop

import vuka
from vuka import VukaError, _di
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._watch import Plan
from vuka._worker import Worker


class Database:
    def __init__(self):
        self.rows = {}


class Billing:
    def __init__(self, db):
        self.db = db

    def pay(self, id):
        self.db.rows[id] = "paid"
        return "paid"


def services():
    @vuka.provide
    def database() -> Database:
        return Database()

    @vuka.provide
    def billing(db: Database) -> Billing:
        return Billing(db)

    return database, billing


def worker_for(*classes, dev=False):
    return Worker({c.__name__: c.__vuka__ for c in classes}, dev=dev)


def mount(w, comp, **kw):
    return w.handle("mount", {"component": comp, "session": "s1", "url": "/", "state": {}, **kw})


def event(w, comp, name, args, state=None):
    return w.handle(
        "event", {"component": comp, "session": "s1", "state": state or {}, "event": name, "args": list(args)}
    )


# -- injection in handlers ------------------------------------------------------


def test_mount_takes_context_and_a_service():
    services()
    seen = {}

    @vuka.live("/invoices/{id}")
    class Invoices(vuka.Live):
        id: vuka.Url[int] = 0
        status: str = ""

        def mount(self, ctx: vuka.Context, billing: Billing):
            seen["ctx"] = ctx
            self.status = type(billing).__name__

    w = worker_for(Invoices, dev=True)
    r = mount(w, "Invoices", url="/invoices/7", params={"id": "7"}, state={"id": 7})
    assert r["state"] == {"id": 7, "status": "Billing"}
    assert seen["ctx"] == vuka.Context(
        session="s1", url="/invoices/7", params={"id": "7"}, call="mount", event=None, dev=True
    )


def test_event_wire_args_and_services_in_any_order():
    services()

    @vuka.live("/pay")
    class Pay(vuka.Live):
        last: str = ""

        def pay(self, billing: Billing, id: int, ctx: vuka.Context, note: str = "-"):
            self.last = f"{billing.pay(id)} {id} {type(id).__name__} {ctx.call}:{ctx.event} {note}"

        def tail(self, id: int, billing: Billing):
            self.last = f"{id} {billing.db.rows}"

    w = worker_for(Pay)
    assert event(w, "Pay", "pay", ["4"])["state"] == {"last": "paid 4 int event:pay -"}
    assert event(w, "Pay", "pay", [5, "hi"])["state"] == {"last": "paid 5 int event:pay hi"}
    # the singleton Database kept both payments
    assert event(w, "Pay", "tail", [1])["state"] == {"last": "1 {4: 'paid', 5: 'paid'}"}
    # the argument count is the wire arguments'
    with pytest.raises(HandlerError) as e:
        event(w, "Pay", "tail", [])
    assert e.value.code == "bad_args" and "Pay.tail takes 1 argument (id); the page sent 0" in e.value.message
    with pytest.raises(HandlerError) as e:
        event(w, "Pay", "pay", ["x"])
    assert "Pay.pay(id): 'x' isn't a int" in e.value.message


def test_info_keeps_topic_and_data_positional():
    services()

    @vuka.live("/feed", subscribe="feed")
    class Feed(vuka.Live):
        got: list = []

        def info(self, topic, billing: Billing, data, ctx: vuka.Context):
            self.got = [topic, data, type(billing).__name__, ctx.call]

    w = worker_for(Feed)
    r = w.handle("info", {"component": "Feed", "session": "s", "state": {}, "topic": "feed", "data": {"a": 1}})
    assert r["state"] == {"got": ["feed", {"a": 1}, "Billing", "info"]}


def test_update_gets_the_new_url():
    @vuka.live("/rooms/{room}")
    class Room(vuka.Live):
        room: vuka.Url[str] = "lobby"
        seen: str = ""

        def update(self, ctx: vuka.Context):
            self.seen = f"{ctx.call} {ctx.url} {dict(ctx.params)}"

    w = worker_for(Room)
    r = w.handle(
        "update",
        {"component": "Room", "session": "s", "state": {"room": "b"}, "url": "/rooms/b", "params": {"room": "b"}},
    )
    assert r["state"]["seen"] == "update /rooms/b {'room': 'b'}"


def test_injected_keyword_only_parameters():
    services()

    @vuka.live("/kw")
    class Kw(vuka.Live):
        out: str = ""

        def go(self, n: int, *, billing: Billing):
            self.out = f"{n} {type(billing).__name__}"

    assert event(worker_for(Kw), "Kw", "go", [3])["state"] == {"out": "3 Billing"}


def test_a_provided_dataclass_is_injected_an_unprovided_one_is_a_wire_argument():
    from dataclasses import dataclass

    @dataclass
    class Settings:
        currency: str = "TZS"

    @dataclass
    class Form:
        text: str

    @vuka.provide
    def settings() -> Settings:
        return Settings("EUR")

    @vuka.live("/dc")
    class Dc(vuka.Live):
        out: str = ""

        def save(self, form: Form, s: Settings):
            self.out = f"{form.text} {s.currency}"

    assert event(worker_for(Dc), "Dc", "save", [{"text": "hi"}])["state"] == {"out": "hi EUR"}


# -- the graph ------------------------------------------------------------------


def _graph():
    return _di.Graph.build({})


def test_cycle_is_named_as_a_chain():
    class A: ...

    class B: ...

    class C: ...

    @vuka.provide
    def a(c: C) -> A: ...

    @vuka.provide
    def b(x: A) -> B: ...

    @vuka.provide
    def c(x: B) -> C: ...

    with pytest.raises(VukaError, match=r"test_di.py:\d+: a dependency cycle: A → C → B → A \(.*a \(.*\), .*c \("):
        _graph()


def test_duplicate_provider():
    @vuka.provide
    def one() -> Database: ...

    with pytest.raises(VukaError) as e:

        @vuka.provide
        def two() -> Database: ...

    msg = str(e.value)
    assert "two provides Database, which test_duplicate_provider.<locals>.one (" in msg
    assert "a type has one provider" in msg


def test_same_function_registering_again_replaces_it():
    def define(n):
        def database() -> Database:
            return n

        database.__qualname__ = "database"
        return vuka.provide(database)

    define(1)
    define(2)
    assert _di.registry.by_type[Database].func() == 2
    assert sum(1 for p in _di.registry.by_type.values() if p.qualname == "database") == 1


def test_unprovided_handler_parameter_names_the_page_line(write_page, tmp_path):
    write_page(
        "index",
        """
        import vuka

        class Billing: ...
        class Billings: ...

        @vuka.provide
        def billing() -> Billing:
            return Billing()

        @vuka.live("/")
        class Index(vuka.Live):
            def pay(self, id: int, billing: Billings):
                pass
        """,
    )
    with pytest.raises(VukaError) as e:
        load_app(tmp_path / "pages", stub_compiler({"s": [""], "d": []}))
    msg = str(e.value)
    assert msg.startswith("pages/index.vuka.html:13: Index.pay's parameter billing: ") or "index.vuka.html:13: " in msg
    assert 'Billings isn\'t a provided type (did you mean "Billing"?)' in msg


def test_unprovided_provider_parameter():
    class Biling: ...

    @vuka.provide
    def billing(x: Biling) -> Billing: ...

    @vuka.provide
    def other() -> Database: ...

    with pytest.raises(
        VukaError, match=r"test_di.py:\d+: the provider .*billing's parameter x: Biling isn't a provided"
    ):
        _graph()


@pytest.mark.parametrize(
    "src,want",
    [
        ("def f():\n    return 1\n", "no return annotation; it names the type provided: def f(deps…) -> Type"),
        ("def f() -> int:\n    return 1\n", "it provides int; a provided type is a class of the app's"),
        ("def f(*xs) -> Database: ...\n", "*xs has no type to inject"),
        ("async def f():\n    yield 1\n", "no return annotation"),
    ],
)
def test_invalid_constructor_shapes(src, want):
    ns = {"Database": Database}
    exec(compile(src, "shapes.py", "exec"), ns)
    with pytest.raises(VukaError, match=r"shapes.py:1: @vuka.provide on f: ") as e:
        vuka.provide(ns["f"])
    assert want in str(e.value)


@pytest.mark.parametrize(
    "future",
    [
        pytest.param("", marks=pytest.mark.skipif(sys.version_info < (3, 14), reason="eager annotations before 3.14")),
        "from __future__ import annotations\n",
    ],
)
def test_provider_parameters_may_name_classes_defined_later(future):
    src = future + (
        "import vuka\n"
        "class Ledger: ...\n"
        "@vuka.provide\n"
        "def ledger(db: Store) -> Ledger:\n"
        "    return Ledger()\n"
        "class Store: ...\n"
        "@vuka.provide\n"
        "def store() -> Store:\n"
        "    return Store()\n"
    )
    ns = {"__name__": "later_mod"}
    exec(compile(src, "later.py", "exec"), ns)
    c = _di.Container(_graph())
    assert isinstance(c._resolve(ns["Ledger"], None), ns["Ledger"])


def test_bad_scope_and_eager():
    with pytest.raises(
        VukaError, match=r'scope is "singleton", "worker" or "call", not \'call_\' \(did you mean "call"\?\)'
    ):

        @vuka.provide(scope="call_")
        def a() -> Database: ...

    with pytest.raises(VukaError, match=r'eager=True builds a singleton at startup; not scope="call"'):

        @vuka.provide(scope="call", eager=True)
        def b() -> Database: ...


def test_provider_parameter_without_annotation():
    @vuka.provide
    def billing(db) -> Billing: ...

    with pytest.raises(VukaError, match=r"billing's parameter db has no annotation"):
        _graph()


def test_call_scoped_into_singleton():
    @vuka.provide(scope="call")
    def database() -> Database: ...

    @vuka.provide
    def billing(db: Database) -> Billing: ...

    with pytest.raises(
        VukaError,
        match=r"billing is a singleton but depends on Database, which .*database \(.*\) provides "
        r'scope="call" \(it may take vuka.Context.*a value can\'t hold one that lives shorter',
    ):
        _graph()


def test_worker_scoped_into_singleton():
    @vuka.provide(scope="worker")
    def database() -> Database: ...

    @vuka.provide
    def billing(db: Database) -> Billing: ...

    with pytest.raises(VukaError, match=r'billing is a singleton but depends on Database.*scope="worker"'):
        _graph()


@pytest.mark.parametrize("scope,shown", [("singleton", "a singleton"), ("worker", 'scope="worker"')])
def test_context_into_a_longer_lived_provider(scope, shown):
    @vuka.provide(scope=scope)
    def database(ctx: vuka.Context) -> Database: ...

    with pytest.raises(
        VukaError,
        match=rf"database is {shown} but takes vuka.Context, which exists for one call: make it scope=\"call\"",
    ):
        _graph()


def test_lifecycle_hook_wire_parameters_are_checked_beside_injected_ones():
    from dataclasses import dataclass

    services()
    with pytest.raises(VukaError, match=r"M.mount has the wrong parameters: it is called as mount\(self\), plus any"):

        @vuka.live("/m")
        class M(vuka.Live):
            def mount(self, billing: Billing, extra):
                pass

    @dataclass
    class Form:
        text: str

    # a dataclass may be a service, so the decorator lets it by; unprovided it
    # is a wire argument, which mount doesn't take
    @vuka.live("/m2")
    class M2(vuka.Live):
        def mount(self, billing: Billing, form: Form):
            pass

    with pytest.raises(VukaError, match=r"test_di.py:\d+: M2.mount has the wrong parameters: it is called as mount"):
        worker_for(M2)


# -- scopes -----------------------------------------------------------------------


def test_singleton_built_once_even_under_concurrency():
    built = []
    gate = threading.Barrier(8)

    @vuka.provide
    def database() -> Database:
        built.append(1)
        return Database()

    c = _di.Container(_graph())
    got = []

    def grab():
        gate.wait()
        got.append(c._resolve(Database, None))

    threads = [threading.Thread(target=grab) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(built) == 1 and all(g is got[0] for g in got)


def test_worker_scope_is_one_per_thread():
    @vuka.provide(scope="worker")
    def database() -> Database:
        return Database()

    @vuka.live("/w")
    class W(vuka.Live):
        def go(self, db: Database):
            seen.append((threading.get_ident(), id(db)))

    seen = []
    w = worker_for(W)
    both = threading.Barrier(2)  # alive together: a finished thread's ident may be reused

    def twice():
        event(w, "W", "go", [])
        both.wait()
        event(w, "W", "go", [])

    threads = [threading.Thread(target=twice) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    by_thread = {}
    for ident, obj in seen:
        by_thread.setdefault(ident, set()).add(obj)
    assert len(by_thread) == 2 and all(len(objs) == 1 for objs in by_thread.values())
    assert len(set().union(*by_thread.values())) == 2


def test_call_scope_is_fresh_per_call_and_torn_down_in_reverse():
    log = []

    class Session: ...

    @vuka.provide
    def database() -> Database:
        log.append("db+")
        return Database()

    @vuka.provide(scope="call")
    def session(db: Database, ctx: vuka.Context) -> Iterator[Session]:
        s = Session()
        log.append(f"session+ {ctx.event}")
        yield s
        log.append("session-")

    @vuka.provide(scope="call")
    def billing(s: Session) -> Iterator[Billing]:
        log.append("billing+")
        yield Billing(s)
        log.append("billing-")

    @vuka.live("/c")
    class C(vuka.Live):
        def go(self, b: Billing, s: Session):
            log.append("go")
            sessions.append(s)
            assert b.db is s

    sessions = []
    w = worker_for(C)
    event(w, "C", "go", [])
    event(w, "C", "go", [])
    assert log == ["db+", "session+ go", "billing+", "go", "billing-", "session-"] + [
        "session+ go",
        "billing+",
        "go",
        "billing-",
        "session-",
    ]
    assert sessions[0] is not sessions[1]


def test_a_failing_call_throws_into_call_scoped_teardown():
    log = []

    class Tx: ...

    @vuka.provide(scope="call")
    def tx() -> Iterator[Tx]:
        try:
            yield Tx()
            log.append("commit")
        except ValueError as e:
            log.append(f"rollback {e}")
            raise

    @vuka.live("/tx")
    class T(vuka.Live):
        def ok(self, t: Tx):
            pass

        def boom(self, t: Tx):
            raise ValueError("nope")

    w = worker_for(T)
    event(w, "T", "ok", [])
    with pytest.raises(ValueError, match="nope"):
        event(w, "T", "boom", [])
    assert log == ["commit", "rollback nope"]


def test_eager_at_start_and_shutdown_in_reverse_order():
    log = []

    class Cache: ...

    @vuka.provide(eager=True)
    def database() -> Iterator[Database]:
        log.append("db+")
        yield Database()
        log.append("db-")

    @vuka.provide
    def billing(db: Database) -> Iterator[Billing]:
        log.append("billing+")
        yield Billing(db)
        log.append("billing-")

    @vuka.provide(eager=True)
    def cache(b: Billing) -> Iterator[Cache]:
        log.append("cache+")
        yield Cache()
        log.append("cache-")

    c = _di.Container(_graph())
    assert log == []
    c.start()
    assert log == ["db+", "billing+", "cache+"]
    c.close()
    assert log == ["db+", "billing+", "cache+", "cache-", "billing-", "db-"]


def test_a_failing_teardown_doesnt_stop_the_others(capsys):
    log = []

    @vuka.provide
    def database() -> Iterator[Database]:
        yield Database()
        log.append("db-")

    @vuka.provide
    def billing(db: Database) -> Iterator[Billing]:
        yield Billing(db)
        raise RuntimeError("socket gone")

    c = _di.Container(_graph())
    c._resolve(Billing, None)
    c.close()
    assert log == ["db-"]
    assert (
        "vuka: tearing down test_a_failing_teardown_doesnt_stop_the_others.<locals>.billing ("
        in capsys.readouterr().err
    )


# -- override ---------------------------------------------------------------------


class FakeBilling:
    def pay(self, id):
        return "fake"


def _pay_worker():
    services()

    @vuka.live("/o")
    class Orders(vuka.Live):
        last: str = ""

        def pay(self, id: int, billing: Billing):
            self.last = billing.pay(id)

    return worker_for(Orders)


def _pay(w):
    return event(w, "Orders", "pay", [1])["state"]["last"]


def test_override_as_a_context_manager_bypasses_a_built_singleton_and_restores():
    w = _pay_worker()
    assert _pay(w) == "paid"  # the real singleton is built
    real = w.container._values[(_di.registry.by_type[Billing], None)]
    with vuka.override(Billing, FakeBilling()) as fake:
        assert isinstance(fake, FakeBilling)
        assert _pay(w) == "fake"
    assert _pay(w) == "paid"
    assert w.container._values[(_di.registry.by_type[Billing], None)] is real


def test_override_as_a_decorator():
    w = _pay_worker()

    @vuka.override(Billing, FakeBilling())
    def check(x):
        return _pay(w) + x

    assert check("!") == "fake!"
    assert _pay(w) == "paid"


def test_overrides_nest_innermost_wins():
    w = _pay_worker()

    class Other:
        def pay(self, id):
            return "other"

    with vuka.override(Billing, FakeBilling()):
        with vuka.override(Billing, Other):  # a factory: called per resolution
            assert _pay(w) == "other"
        assert _pay(w) == "fake"
    assert _pay(w) == "paid"


def test_overriding_a_dependency_doesnt_stick_in_a_singleton():
    w = _pay_worker()

    class FakeDb(Database): ...

    with vuka.override(Database, FakeDb()):
        assert event(w, "Orders", "pay", [1])["state"]["last"] == "paid"
        # Billing was built for the call, from the fake
        assert (_di.registry.by_type[Billing], None) not in w.container._values
    _pay(w)
    billing = w.container._values[(_di.registry.by_type[Billing], None)]
    assert type(billing.db) is Database


def test_override_of_an_unprovided_type():
    services()

    class Billings: ...

    with pytest.raises(
        VukaError, match=r'vuka.override\(Billings\): Billings isn\'t a provided type \(did you mean "Billing"\?\)'
    ):
        with vuka.override(Billings, object()):
            pass


# -- the dev loop ---------------------------------------------------------------

PAGE = """
import vuka
import di_services

@vuka.live("/")
class Index(vuka.Live):
    out: str = ""

    def go(self, b: di_services.Billing):
        self.out = b.tag
"""

SERVICES = """
import vuka

class Database: ...

class Billing:
    def __init__(self, tag):
        self.tag = tag

@vuka.provide
def database() -> Database:
    LOG.append("db+ {tag}")
    yield Database()
    LOG.append("db- {tag}")

@vuka.provide
def billing(db: Database) -> Billing:
    return Billing("{tag}")
"""


def test_module_swap_registers_again_revalidates_and_tears_replaced_singletons_down(tmp_path, write_page, monkeypatch):
    import builtins

    log = []
    monkeypatch.setattr(builtins, "LOG", log, raising=False)
    mod = tmp_path / "di_services.py"
    mod.write_text(SERVICES.format(tag="v1"))
    monkeypatch.syspath_prepend(str(tmp_path))
    page = write_page("index", PAGE)
    ir = stub_compiler({"s": [""], "d": []})
    try:
        loop, _, err = _loop(tmp_path, ir)
        app = load_app(tmp_path / "pages", ir)
        c1 = _di.Container(app.graph)
        w = Worker(app.components, container=c1)
        assert event(w, "Index", "go", [])["state"] == {"out": "v1"}

        # a page edit: the services module isn't imported again; its built values carry over
        write_page("index", PAGE + "\n")
        r = loop.rebuild(app, Plan("pages", frozenset({page}), [page]))
        assert r.app is not None
        c2 = _di.Container(r.app.graph, previous=c1)
        assert log == ["db+ v1"]

        # the module edited: its providers register again (no duplicate error), the
        # old singletons go, last built first, and the new graph serves
        mod.write_text(SERVICES.format(tag="v2"))
        r = loop.rebuild(r.app, Plan("modules", frozenset(), [mod]))
        assert r.app is not None, err.getvalue()
        c3 = _di.Container(r.app.graph, previous=c2)
        assert log == ["db+ v1", "db- v1"]
        w = Worker(r.app.components, container=c3)
        assert event(w, "Index", "go", [])["state"] == {"out": "v2"}

        # a broken graph keeps the last good build and its providers
        before = _di.registry.snapshot()
        mod.write_text(
            SERVICES.format(tag="v3")
            .replace("db: Database", "db: Databases")
            .replace("class Billing:", "class Databases: ...\n\nclass Billing:")
        )
        bad = loop.rebuild(r.app, Plan("modules", frozenset(), [mod]))
        assert bad.app is None
        assert 'parameter db: Databases isn\'t a provided type (did you mean "Database"?)' in err.getvalue()
        assert _di.registry.snapshot() == before
        c3.close()
        assert log == ["db+ v1", "db- v1", "db+ v2", "db- v2"]
    finally:
        sys.modules.pop("di_services", None)


def test_a_provider_removed_from_a_page_is_gone_after_its_rebuild(tmp_path, write_page):
    header = """
    import vuka

    class Clock: ...

    @vuka.provide
    def clock() -> Clock:
        return Clock()

    @vuka.live("/")
    class Index(vuka.Live):
        pass
    """
    page = write_page("index", header)
    ir = stub_compiler({"s": [""], "d": []})
    loop, _, _ = _loop(tmp_path, ir)
    app = load_app(tmp_path / "pages", ir)
    assert any(t.__name__ == "Clock" for t in _di.registry.by_type)
    write_page("index", header.replace("@vuka.provide", "").replace("def clock", "def unused"))
    r = loop.rebuild(app, Plan("pages", frozenset({page}), [page]))
    assert r.app is not None
    assert not any(t.__name__ == "Clock" for t in _di.registry.by_type)


# -- supervision ----------------------------------------------------------------


def test_run_builds_eager_services_and_tears_them_down_on_stop(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    log = tmp_path / "di.log"
    env["DI_LOG"] = str(log)
    (tmp_path / "pages" / "index.vuka.html").write_text(
        """<script lang="python">
import os
import vuka

def note(s):
    with open(os.environ["DI_LOG"], "a") as f:
        f.write(s + "\\n")

class A: ...
class B: ...

@vuka.provide(eager=True)
def a() -> A:
    note("a+")
    yield A()
    note("a-")

@vuka.provide(eager=True)
def b(x: A) -> B:
    note("b+")
    yield B()
    note("b-")

@vuka.live()
class Index(vuka.Live):
    n: int = 0
</script>
<div></div>
"""
    )
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "app.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    q = _lines(proc)
    try:
        _wait_line(q, "vuka: serving")
        assert log.read_text().split() == ["a+", "b+"]
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
    assert log.read_text().split() == ["a+", "b+", "b-", "a-"]
