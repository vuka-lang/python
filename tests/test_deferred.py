"""Deferred loading: vuka.Deferred fields, @vuka.loads loaders, the load call (vuka-lang/web#185)."""

import asyncio
import threading
import time
from typing import Annotated

import pytest
from conftest import stub_compiler
from test_pool import Engine

import vuka
from vuka import VukaError, _ir
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._worker import Worker


class Shop:
    def __init__(self, orders):
        self.orders = orders


def _dashboard():
    @vuka.live("/")
    class Dashboard(vuka.Live):
        title: str = "Orders"
        orders: vuka.Deferred[list] = []
        total: Annotated[int, vuka.defer("orders")] = 0
        comments: vuka.Deferred[list] = []

        @vuka.loads("orders")
        def load_orders(self):
            self.orders = ["a", "b"]
            self.total = len(self.orders)
            self.title = "changed"  # not the group's: the engine drops it

        @vuka.loads("comments", when="visible")
        async def load_comments(self):
            await asyncio.sleep(0)
            self.comments = ["nice"]

        def rename(self, title: str):
            self.title = title

    return Dashboard


# -- the class --------------------------------------------------------------


def test_fields_groups_and_loaders():
    spec = _dashboard().__vuka__
    assert spec.fields["orders"].group == "orders"
    assert spec.fields["total"].group == "orders"
    assert spec.fields["comments"].group == "comments"
    assert spec.fields["title"].group is None
    assert spec.fields["total"].kind == "int" and spec.fields["orders"].kind == "any"
    assert list(spec.loaders) == ["orders", "comments"]
    assert spec.loaders["orders"].fields == ["orders", "total"]
    assert spec.loaders["orders"].when == "mount"
    assert spec.loaders["comments"].when == "visible"
    # loaders are never events, even public ones
    assert sorted(spec.events) == ["rename"]


def test_manifest_component():
    m = _dashboard().__vuka__.manifest()
    assert m["deferred"] == {
        "orders": {"fields": ["orders", "total"], "when": "mount"},
        "comments": {"fields": ["comments"], "when": "visible"},
    }
    # deferred fields stay ordinary state
    assert m["state"] == {
        "title": {"kind": "string"},
        "orders": {"kind": "any"},
        "total": {"kind": "int"},
        "comments": {"kind": "any"},
    }
    assert m["events"] == ["rename"]


def test_no_deferred_no_manifest_key():
    @vuka.live("/")
    class Plain(vuka.Live):
        n: int = 0

    assert "deferred" not in Plain.__vuka__.manifest()
    assert Plain.__vuka__.loaders == {}


def test_group_order_is_first_field():
    @vuka.live("/")
    class P(vuka.Live):
        b: Annotated[int, vuka.defer("late")] = 0
        a: vuka.Deferred[int] = 0
        c: Annotated[int, vuka.defer("late")] = 0

        @vuka.loads("a")
        def la(self): ...

        @vuka.loads("late")
        def ll(self): ...

    assert list(P.__vuka__.loaders) == ["late", "a"]
    assert P.__vuka__.loaders["late"].fields == ["b", "c"]


def test_private_loader_and_inherited_loader():
    class Base(vuka.Live):
        rows: vuka.Deferred[list] = []

        @vuka.loads("rows")
        def _load(self):
            self.rows = [1]

    @vuka.live("/")
    class Child(Base):
        pass

    assert Child.__vuka__.loaders["rows"].func is Base.__dict__["_load"]


def test_deferred_optional_type():
    @vuka.live("/")
    class P(vuka.Live):
        n: vuka.Deferred[int | None] = None

        @vuka.loads("n")
        def ln(self): ...

    assert P.__vuka__.fields["n"].kind == "int" and P.__vuka__.fields["n"].optional


# -- startup errors -----------------------------------------------------------


def test_group_without_a_loader():
    with pytest.raises(VukaError) as e:

        @vuka.live("/")
        class Dashboard(vuka.Live):
            orders: vuka.Deferred[list] = []

    assert str(e.value) == (
        "Dashboard.orders is deferred, and the group orders has no loader (Go's E0324); "
        'mark its loader @vuka.loads("orders")'
    )


def test_loader_for_a_group_no_field_defers():
    with pytest.raises(VukaError) as e:

        @vuka.live("/")
        class Dashboard(vuka.Live):
            orders: vuka.Deferred[list] = []

            @vuka.loads("orders")
            def lo(self): ...

            @vuka.loads("order")
            def lx(self): ...

    msg = str(e.value)
    assert msg.startswith('Dashboard.lx is marked @vuka.loads("order"), but Dashboard defers no group "order"')
    assert '(did you mean "orders"?)' in msg and "E0325" in msg


def test_two_loaders_of_one_group():
    with pytest.raises(VukaError, match=r'the group "orders" has two loaders, a and b'):

        @vuka.live("/")
        class Dashboard(vuka.Live):
            orders: vuka.Deferred[list] = []

            @vuka.loads("orders")
            def a(self): ...

            @vuka.loads("orders")
            def b(self): ...


def test_url_and_deferred():
    with pytest.raises(VukaError, match=r"Dashboard.room is both bound from the URL .* \(Go's E0323\)"):

        @vuka.live("/")
        class Dashboard(vuka.Live):
            room: Annotated[vuka.Url("r")[str], vuka.defer("room")] = ""

            @vuka.loads("room")
            def lr(self): ...

    with pytest.raises(VukaError, match="E0323"):

        @vuka.live("/")
        class Dashboard2(vuka.Live):
            room: vuka.Deferred[vuka.Url[str]] = ""

            @vuka.loads("room")
            def lr(self): ...


def test_bad_when():
    with pytest.raises(VukaError) as e:
        vuka.loads("orders", when="visble")
    assert 'when is "mount" or "visible"' in str(e.value) and '(did you mean "visible"?)' in str(e.value)


@pytest.mark.parametrize("bad", ["", "1x", "a-b", "a b", 3, None])
def test_group_name_not_an_identifier(bad):
    with pytest.raises(VukaError, match="must be an identifier"):
        vuka.loads(bad)
    with pytest.raises(VukaError, match="must be an identifier"):
        vuka.defer(bad)


def test_loads_on_a_non_function():
    with pytest.raises(VukaError, match="marks a method"):
        vuka.loads("x")(staticmethod(lambda: None))


def test_loader_on_a_lifecycle_method():
    with pytest.raises(VukaError, match="mount is a lifecycle method, so it can't be a loader"):

        @vuka.live("/")
        class P(vuka.Live):
            rows: vuka.Deferred[list] = []

            @vuka.loads("rows")
            def mount(self): ...


def test_loader_with_a_page_argument():
    with pytest.raises(VukaError, match=r"P.lr has the wrong parameters: it is called as lr\(self\) \(a loader"):

        @vuka.live("/")
        class P(vuka.Live):
            rows: vuka.Deferred[list] = []

            @vuka.loads("rows")
            def lr(self, n: int): ...


def test_loader_with_an_unprovided_service(write_page, tmp_path):
    write_page(
        "index",
        """
        import vuka

        class Missing:
            pass

        @vuka.live("/")
        class P(vuka.Live):
            rows: vuka.Deferred[list] = []

            @vuka.loads("rows")
            def lr(self, m: Missing): ...
        """,
    )
    with pytest.raises(VukaError, match=r"P.lr's parameter m: Missing isn't a provided type"):
        load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}))


# -- the app: manifest and caps ----------------------------------------------

PAGE = """
import vuka
from typing import Annotated

@vuka.live("/")
class Dashboard(vuka.Live):
    title: str = "Orders"
    orders: vuka.Deferred[list] = []
    total: Annotated[int, vuka.defer("orders")] = 0

    @vuka.loads("orders")
    def load_orders(self): ...
"""


def _await(**kw):
    node = {"t": "await", "then": {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["total"], "esc": "text"}]}}
    node.update(kw)
    return {"s": ["<main>", "</main>"], "d": [node]}


def test_app_manifest_and_caps(write_page, tmp_path):
    write_page("index", PAGE)
    write_page("plain", "import vuka\n\n@vuka.live()\nclass Plain(vuka.Live):\n    n: int = 0\n")
    irs = {"index.vuka.html": _await(groups=["orders"]), "plain.vuka.html": {"s": ["<p></p>"], "d": []}}
    app = load_app(tmp_path / "pages", lambda markup, filename, display: irs[filename])
    comps = {c["name"]: c for c in app.manifest["components"]}
    assert comps["Dashboard"]["deferred"] == {"orders": {"fields": ["orders", "total"], "when": "mount"}}
    assert "deferred" not in comps["Plain"]
    assert app.caps() == ["deferred"]


def test_no_deferred_no_cap(write_page, tmp_path):
    write_page("plain", "import vuka\n\n@vuka.live()\nclass Plain(vuka.Live):\n    n: int = 0\n")
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<p></p>"], "d": []}))
    assert app.caps() == []


# -- the IR ---------------------------------------------------------------------


def test_ir_walker_recurses_into_await():
    tree = {
        "s": ["<main>", "</main>"],
        "d": [
            {
                "t": "await",
                "groups": ["orders"],
                "then": {
                    "s": ["<b", ">", "</b>"],
                    "d": [{"t": "send", "event": "rename", "on": "click"}, {"t": "v", "p": ["total"], "esc": "text"}],
                },
                "fallback": {"s": ["<i>", "</i>"], "d": [{"t": "v", "p": ["title"], "esc": "text"}]},
                "error": {
                    "s": ["<p>", "", "</p>"],
                    "d": [{"t": "v", "p": ["err"], "esc": "text"}, {"t": "send", "event": "retry", "on": "click"}],
                },
                "let": "err",
                "wait": 200,
                "delay": 0,
                "minShow": 400,
            }
        ],
    }
    assert list(_ir.events(tree)) == ["rename", "retry"]
    assert list(_ir.paths(tree)) == [["total"], ["title"]]  # [err] is the let variable
    assert [a["groups"] for a in _ir.awaits(tree)] == [["orders"]]


def test_ir_await_with_nulls():
    tree = _await(groups=None, fields=None, fallback=None, error=None, let=None)
    assert list(_ir.paths(tree)) == [["total"]]


def test_await_passes(write_page, tmp_path):
    write_page("index", PAGE)
    for ir in (_await(groups=["orders"]), _await(fields=["orders", "total"]), _await()):
        load_app(tmp_path / "pages", stub_compiler(ir))


def test_await_unknown_group(write_page, tmp_path):
    write_page(
        "index",
        PAGE,
        '<main>\n  <ui.Await key="order">\n    <p>{total}</p>\n  </ui.Await>\n</main>\n',
    )
    with pytest.raises(VukaError) as e:
        load_app(tmp_path / "pages", stub_compiler(_await(groups=["order"])))
    # the header: 12 lines + </script> + blank, markup from line 15
    assert str(e.value).endswith(
        'index.vuka.html:16: <ui.Await key="order">: Dashboard defers no group "order" (did you mean "orders"?)'
    )


def test_await_key_naming_a_plain_field(write_page, tmp_path):
    write_page("index", PAGE)
    with pytest.raises(VukaError, match=r'defers no group "title" \(title is a field; defer it'):
        load_app(tmp_path / "pages", stub_compiler(_await(groups=["title"])))


def test_suspense_for_a_field_that_isnt_deferred(write_page, tmp_path):
    write_page(
        "index",
        PAGE,
        "<main>\n  <ui.Suspense for={orders, title}>\n    <p>{total}</p>\n  </ui.Suspense>\n</main>\n",
    )
    with pytest.raises(VukaError) as e:
        load_app(tmp_path / "pages", stub_compiler(_await(fields=["orders", "title"])))
    assert str(e.value).endswith(
        "index.vuka.html:16: <ui.Suspense for={title}>: title is a field of Dashboard, "
        "but not a deferred one (declare it title: vuka.Deferred[…])"
    )


def test_suspense_for_no_field(write_page, tmp_path):
    write_page("index", PAGE)
    with pytest.raises(VukaError, match=r"totl isn't a deferred field of Dashboard \(did you mean \"total\"\?\)"):
        load_app(tmp_path / "pages", stub_compiler(_await(fields=["totl"])))


def test_await_event_checked(write_page, tmp_path):
    write_page("index", PAGE)
    ir = _await(groups=["orders"], error={"s": ["<b", "></b>"], "d": [{"t": "send", "event": "nope", "on": "click"}]})
    with pytest.raises(VukaError, match="binds the event nope"):
        load_app(tmp_path / "pages", stub_compiler(ir))


def test_await_reads_checked(write_page, tmp_path):
    write_page("index", PAGE)
    ir = _await(groups=["orders"], fallback={"s": ["<i>", "</i>"], "d": [{"t": "v", "p": ["titel"], "esc": "text"}]})
    with pytest.raises(VukaError, match=r"reads titel, but titel isn't a field of Dashboard"):
        load_app(tmp_path / "pages", stub_compiler(ir))


# -- the load call ---------------------------------------------------------------


def _run(reply):
    return reply.result(timeout=5) if hasattr(reply, "result") else reply


def test_load_replies_the_whole_state():
    D = _dashboard()
    w = Worker({"Dashboard": D.__vuka__})
    state = {"title": "Orders", "orders": [], "total": 0, "comments": []}
    r = _run(w.handle("load", {"component": "Dashboard", "session": "s", "state": state, "group": "orders"}))
    assert r == {"state": {"title": "changed", "orders": ["a", "b"], "total": 2, "comments": []}}


def test_async_loader():
    D = _dashboard()
    w = Worker({"Dashboard": D.__vuka__})
    r = _run(w.handle("load", {"component": "Dashboard", "session": "s", "state": {}, "group": "comments"}))
    assert r["state"]["comments"] == ["nice"]


def test_loader_with_services_and_context():
    seen = {}

    @vuka.provide
    def shop() -> Shop:
        return Shop(["x", "y", "z"])

    @vuka.live("/")
    class P(vuka.Live):
        orders: vuka.Deferred[list] = []
        n: Annotated[int, vuka.defer("orders")] = 0

        @vuka.loads("orders")
        async def lo(self, shop: Shop, ctx: vuka.Context):
            seen["ctx"] = ctx
            self.orders = shop.orders
            self.n = len(shop.orders)

    w = Worker({"P": P.__vuka__})
    r = _run(w.handle("load", {"component": "P", "session": "s1", "url": "/", "state": {}, "group": "orders"}))
    assert r == {"state": {"orders": ["x", "y", "z"], "n": 3}}
    assert seen["ctx"].call == "load" and seen["ctx"].session == "s1"

    with vuka.override(Shop, Shop(["only"])):
        r = _run(w.handle("load", {"component": "P", "session": "s1", "state": {}, "group": "orders"}))
    assert r["state"] == {"orders": ["only"], "n": 1}


def test_unknown_group():
    w = Worker({"Dashboard": _dashboard().__vuka__})
    with pytest.raises(HandlerError) as e:
        w.handle("load", {"component": "Dashboard", "session": "s", "state": {}, "group": "order"})
    assert e.value.code == "unknown_group" and '(did you mean "orders"?)' in e.value.message
    with pytest.raises(HandlerError) as e:
        w.handle("load", {"component": "Dashboard", "session": "s", "state": {}})
    assert e.value.code == "bad_params"


@pytest.mark.parametrize("workers", [1, 4])
def test_load_errors_are_err_frames(workers, capsys):
    @vuka.live("/")
    class P(vuka.Live):
        a: vuka.Deferred[int] = 0
        b: vuka.Deferred[int] = 0

        @vuka.loads("a")
        def la(self):
            raise RuntimeError("the database is down")

        @vuka.loads("b")
        async def lb(self):
            raise HandlerError("not_found", "no such order")

    e = Engine(Worker({"P": P.__vuka__}).handle, workers)
    try:
        ra = e.engine.request("load", {"component": "P", "session": "s", "state": {}, "group": "a"})
        rb = e.engine.request("load", {"component": "P", "session": "s", "state": {}, "group": "b"})
        got = e.replies(2)
    finally:
        e.close()
    assert got[ra]["err"] == {"code": "internal", "message": "RuntimeError: the database is down"}
    assert got[rb]["err"] == {"code": "not_found", "message": "no such order"}


@pytest.mark.parametrize("workers", [1, 4])
def test_loads_of_one_session_run_side_by_side_and_beside_its_events(workers):
    started = threading.Event()

    @vuka.live("/")
    class P(vuka.Live):
        n: int = 0
        a: vuka.Deferred[int] = 0
        b: vuka.Deferred[int] = 0

        @vuka.loads("a")
        async def la(self):
            started.set()
            await asyncio.sleep(0.3)
            self.a = 1

        @vuka.loads("b")
        async def lb(self):
            await asyncio.sleep(0.3)
            self.b = 2

        def add(self):
            self.n += 1

    e = Engine(Worker({"P": P.__vuka__}).handle, workers)
    try:
        t0 = time.monotonic()
        ra = e.engine.request("load", {"component": "P", "session": "s", "state": {}, "group": "a"})
        rb = e.engine.request("load", {"component": "P", "session": "s", "state": {}, "group": "b"})
        assert started.wait(5)
        rev = e.engine.request("event", {"component": "P", "session": "s", "state": {}, "event": "add", "args": []})
        first = e.engine.recv(timeout=5)
        # the event's reply comes first: it didn't wait for the loads
        assert first["id"] == rev and first["r"]["state"]["n"] == 1, first
        rest = e.replies(2)
        elapsed = time.monotonic() - t0
    finally:
        e.close()
    assert rest[ra]["r"]["state"]["a"] == 1 and rest[rb]["r"]["state"]["b"] == 2
    assert elapsed < 0.5, elapsed  # side by side, not one after the other (0.6s)


def test_events_of_a_session_stay_ordered_beside_loads():
    """A load doesn't hold its session, and events still queue behind each other."""
    order = []

    @vuka.live("/")
    class P(vuka.Live):
        a: vuka.Deferred[int] = 0

        @vuka.loads("a")
        async def la(self):
            await asyncio.sleep(0.2)
            order.append("load")

        async def slow(self):
            await asyncio.sleep(0.1)
            order.append("slow")

        def fast(self):
            order.append("fast")

    e = Engine(Worker({"P": P.__vuka__}).handle, 4)
    try:
        e.engine.request("load", {"component": "P", "session": "s", "state": {}, "group": "a"})
        e.engine.request("event", {"component": "P", "session": "s", "state": {}, "event": "slow", "args": []})
        e.engine.request("event", {"component": "P", "session": "s", "state": {}, "event": "fast", "args": []})
        e.replies(3)
    finally:
        e.close()
    assert order == ["slow", "fast", "load"]
