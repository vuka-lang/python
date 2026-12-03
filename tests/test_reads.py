"""vuka.query: the SDK's side of engine-run reads (vuka-lang/web#203) — the
manifest's reads, its engine mount and its db, the parameters' sources, a
handler's reread, and the [db] url the engine resolves."""

import pytest
from conftest import stub_compiler

import vuka
from vuka import VukaError
from vuka import config as cfg
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._worker import Worker
from vuka.db import _settings

IR = {"s": ["<p></p>"], "d": []}


@pytest.fixture(autouse=True)
def _db_state():
    sections, values = dict(cfg._sections), cfg._state.values
    default, project = _settings.state.default, _settings.state.project
    yield
    cfg._sections.clear()
    cfg._sections.update(sections)
    cfg._state.values = values
    _settings.state.default, _settings.state.project = default, project


def _orders():
    @vuka.live("/orders", subscribe="orders")
    class Orders(vuka.Live):
        status: vuka.Url[str] = "open"
        title: str = "Orders"
        orders: list[dict] = vuka.query("select id, total from orders where status = :status order by id")
        mine: dict | None = vuka.query(
            "select count(*) as n from orders where owner = :me limit :n",
            one=True,
            params={"me": vuka.From.visitor("user.id"), "n": vuka.From.config("shop.page_size")},
        )

        def ship(self, id: int):
            self.reread("orders")

        def everything(self):
            self.reread()

    return Orders


def test_field_queries_in_the_manifest():
    spec = _orders().__vuka__
    m = spec.manifest()
    assert m["state"]["orders"] == {"kind": "any"} and m["state"]["mine"] == {"kind": "any"}
    orders, mine = m["reads"]
    assert orders == {
        "name": "orders",
        "sql": "select id, total from orders where status = :status order by id",
        "params": {"status": {"field": "status", "default": "open"}},
        "into": "orders",
        "where": orders["where"],
    }
    assert orders["where"].endswith("test_reads.py:35")  # the line vuka.query is called on
    assert mine["one"] is True and mine["into"] == "mine"
    assert mine["params"] == {"me": {"visitor": "user.id"}, "n": {"config": "shop.page_size"}}
    # no mount, no update, constant topics: the engine mounts it alone, from the fields' defaults
    assert m["mount"] == {
        "state": {"status": "open", "title": "Orders", "orders": [], "mine": None},
        "subscribe": ["orders"],
    }
    assert spec.fields["orders"].default == [] and spec.fields["mine"].default is None


def test_load_fills_fields_by_columns():
    @vuka.live("/orders/{id}", load=vuka.query("select id, total, status from orders where id = :id"))
    class Order(vuka.Live):
        id: vuka.Url[int] = 0
        total: float = 0
        status: str = ""

    (r,) = Order.__vuka__.manifest()["reads"]
    assert r["name"] == "load" and r["one"] is True and "into" not in r
    assert r["params"] == {"id": {"field": "id", "default": 0}}


def test_the_app_mounts_a_page_with_a_mount():
    @vuka.live("/a", subscribe="room:{room}")
    class A(vuka.Live):
        room: vuka.Url[str] = "x"
        rows: list = vuka.query("select 1")

    @vuka.live("/b")
    class B(vuka.Live):
        rows: list = vuka.query("select 1")

        def mount(self):
            self.rows = self.rows[:1]

    assert "mount" not in A.__vuka__.manifest()  # its topics read a field
    assert "mount" not in B.__vuka__.manifest()
    assert B.__vuka__.manifest()["reads"][0]["into"] == "rows"


@pytest.mark.parametrize(
    "header, message",
    [
        ('    n: int = vuka.query("select 1")', r"annotate it list\[dict\]"),
        ('    q: vuka.Url[str] = vuka.query("select 1")', "neither bound from the URL"),
        ('    rows: list = vuka.query("select * from t where a = :a")', "binds :a from the page's vuka.Url field 'a'"),
        ('    rows: list = vuka.query("select :x", params={"y": vuka.From.config("a")})', "the SQL doesn't bind as :y"),
        ('    rows: list = vuka.query("")', "a non-empty string"),
    ],
)
def test_query_refuses(header, message):
    src = "import vuka\n\n\n@vuka.live('/x')\nclass X(vuka.Live):\n" + header + "\n"
    with pytest.raises(VukaError, match=message):
        exec(compile(src, "x.py", "exec"), {})  # noqa: S102 — a class body the decorator refuses


def test_sources_refuse():
    with pytest.raises(VukaError, match="user.id"):
        vuka.From.visitor("user.name")
    with pytest.raises(VukaError, match="dotted key"):
        vuka.From.config("a..b")
    with pytest.raises(VukaError, match="load= takes vuka.query"):

        @vuka.live("/y", load="select 1")
        class Y(vuka.Live):
            pass


def test_placeholders_skip_text():
    q = vuka.query("select ':no', \"a:b\", x::int -- :no\n from t /* :no */ where a = :a and b = :b or a = :a")
    assert q.placeholders() == ["a", "b"]


def test_reread_in_a_reply():
    w = Worker({"Orders": _orders().__vuka__})
    state = {"status": "open", "title": "Orders", "orders": [], "mine": None}
    r = w.handle("event", {"component": "Orders", "session": "s", "state": state, "event": "ship", "args": [1]})
    assert r["reread"] == ["orders"]
    r = w.handle("event", {"component": "Orders", "session": "s", "state": state, "event": "everything", "args": []})
    assert r["reread"] == ["orders", "mine"]


def test_reread_refuses_a_name():
    @vuka.live("/z")
    class Z(vuka.Live):
        rows: list = vuka.query("select 1")

        def go(self):
            self.reread("row")

    w = Worker({"Z": Z.__vuka__})
    with pytest.raises((VukaError, HandlerError), match="no query 'row' \\(did you mean \"rows\"\\?\\)"):
        w.handle("event", {"component": "Z", "session": "s", "state": {"rows": []}, "event": "go", "args": []})


def test_the_app_manifest_declares_the_database(write_page, tmp_path):
    write_page(
        "orders",
        """
import vuka

@vuka.live("/orders")
class Orders(vuka.Live):
    status: vuka.Url[str] = "open"
    orders: list = vuka.query("select id from orders where status = :status")
""",
    )
    write_page(
        "plain",
        """
import vuka

@vuka.live("/plain")
class Plain(vuka.Live):
    n: int = 0
""",
    )
    vuka.db.use("sqlite:///shop.db")
    app = load_app(tmp_path / "pages", stub_compiler(IR), project=tmp_path)
    m = app.manifest
    assert m["db"] == {"dir": str(tmp_path.resolve())}
    (db,) = [s for s in m["config"] if s["section"] == "db"]
    assert db["fields"]["url"] == "string"
    assert db["defaults"]["url"] == "sqlite:///shop.db"  # use()'s URL: the engine's default too
    comps = {c["name"]: c for c in m["components"]}
    assert "reads" in comps["Orders"] and "reads" not in comps["Plain"]


def test_an_app_without_queries_has_no_db(write_page, tmp_path):
    write_page(
        "plain",
        """
import vuka

@vuka.live("/plain")
class Plain(vuka.Live):
    n: int = 0
""",
    )
    app = load_app(tmp_path / "pages", stub_compiler(IR), project=tmp_path)
    assert "db" not in app.manifest
