"""End to end: engine-run reads (vuka-lang/web#203) with the real engine and a SQLite file.

A page whose fields are vuka.query fields, and no mount, is served with
no call to the app: its loads, its join and a patch to another URL of its
route. A detail page reads its fields by their columns, and no row is a
404. An event writing through vuka.Db and calling self.reread() shows the
new rows in its reply; a cached page keeps its rows until a publish on its
tag. The database is [db] url in vuka.toml, read by the app's vuka.Db and
the engine alike. Skipped without the binaries (VUKA_ENGINE_BIN, VUKA_BIN).
"""

import sqlite3
import textwrap

import pytest

import vuka
import vuka.testing
from vuka import _di
from vuka import config as cfg
from vuka._worker import Worker
from vuka.db import _settings

pytestmark = vuka.testing.requires_engine

ORDERS = textwrap.dedent(
    """\
    <script lang="python">
    import vuka


    @vuka.live("/orders", subscribe="orders")
    class Orders(vuka.Live):
        status: vuka.Url[str] = "open"
        orders: list[dict] = vuka.query("select id, total from orders where status = :status order by id")

        def ship(self, id: int, db: vuka.Db):
            db.execute("update orders set status = 'shipped' where id = ?", (id,))
            self.reread()
    </script>

    <ul class="orders">
      for _, o := range orders {
        <li key={o.id}>{o.id}:{o.total}</li>
      }
    </ul>
    """
)

ORDER = textwrap.dedent(
    """\
    <script lang="python">
    import vuka


    @vuka.live("/orders/{id}", load=vuka.query("select id, total, status from orders where id = :id"))
    class Order(vuka.Live):
        id: vuka.Url[int] = 0
        total: float = 0
        status: str = ""
    </script>

    <p class="order">{id}|{total}|{status}</p>
    """
)

CACHED = textwrap.dedent(
    """\
    <script lang="python">
    import vuka


    @vuka.live("/cached", cache=vuka.Cache(ttl="60s", tags=["orders"]))
    class Cached(vuka.Live):
        orders: list[dict] = vuka.query("select id, total from orders where status = 'open' order by id")
    </script>

    <ul class="orders">
      for _, o := range orders {
        <li key={o.id}>{o.id}:{o.total}</li>
      }
    </ul>
    """
)


@pytest.fixture
def app(tmp_path, monkeypatch):
    root = tmp_path / "shop"
    (root / "pages").mkdir(parents=True)
    (root / "vuka.toml").write_text('[db]\nurl = "sqlite:///shop.db"\n')
    with sqlite3.connect(root / "shop.db") as c:
        c.execute("create table orders (id integer primary key, total real not null, status text not null)")
        c.execute("insert into orders values (1, 10.5, 'open'), (2, 20, 'open'), (3, 30, 'shipped')")
    (root / "pages" / "orders.vuka.html").write_text(ORDERS)
    (root / "pages" / "order.vuka.html").write_text(ORDER)
    (root / "pages" / "cached.vuka.html").write_text(CACHED)

    calls = []
    handle = Worker.handle

    def counted(self, method, params):
        calls.append((method, (params or {}).get("component")))
        return handle(self, method, params)

    monkeypatch.setattr(Worker, "handle", counted)
    sections, values = dict(cfg._sections), cfg._state.values
    default, project = _settings.state.default, _settings.state.project
    providers = _di.registry.snapshot()
    try:
        try:
            a = vuka.testing.start(root, name="reads")
        except vuka.VukaError as e:
            if "unknown field" in str(e) or "is the Go build's" in str(e):
                pytest.skip(f"this vuka-engine predates engine-run reads (vuka-lang/web#203): {e}")
            raise
        with a:
            a.root, a.calls = root, calls
            yield a
    finally:
        _di.registry.restore(providers)
        cfg._sections.clear()
        cfg._sections.update(sections)
        cfg._state.values = values
        _settings.state.default, _settings.state.project = default, project


def _items(page):
    return [li.text for li in page.find_all("li")]


def test_a_list_page_makes_no_call(app):
    assert _items(app.get("/orders")) == ["1:10.5", "2:20"]
    assert _items(app.get("/orders?status=shipped")) == ["3:30"]
    live = app.join("/orders")
    assert _items(live) == ["1:10.5", "2:20"]
    live.patch("/orders?status=shipped")
    assert _items(live) == ["3:30"]
    live.close()
    assert app.calls == [], "loads, a join and a patch called the app"


def test_a_detail_page_reads_its_fields(app):
    assert app.get("/orders/2").find("p.order").text == "2|20|open"
    assert app.get("/orders/99").status == 404
    assert app.calls == []


def test_a_write_rereads(app):
    live = app.join("/orders")
    live.click("ship", 1)
    assert _items(live) == ["2:20"]
    assert [m for m, _ in app.calls] == ["event"]  # the event, and no mount
    with sqlite3.connect(app.root / "shop.db") as c:
        assert c.execute("select status from orders where id = 1").fetchone()[0] == "shipped"
    live.close()


def test_a_cached_page_keeps_its_rows(app):
    assert _items(app.get("/cached")) == ["1:10.5", "2:20"]
    with sqlite3.connect(app.root / "shop.db") as c:
        c.execute("update orders set total = 99 where id = 2")
    assert _items(app.get("/cached")) == ["1:10.5", "2:20"]
    vuka.publish("orders")  # the tag: the next load reads again
    assert _items(app.get("/cached")) == ["1:10.5", "2:99"]
    assert app.calls == []
