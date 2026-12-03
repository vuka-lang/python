"""End to end: named routes (vuka-lang/web#189), through the real engine and
compiler. Markup links by name with route(…) and routePath(…), which the
engine checks when the app starts and writes as a Go page's links; a
handler links with vuka.url and moves the page by a route's name. Runs when
the engine and the compiler are found (VUKA_ENGINE_BIN, VUKA_BIN, or a
platform wheel)."""

import textwrap

import pytest

import vuka.testing
from vuka import VukaError, _endpoints

pytestmark = pytest.mark.skipif(not vuka.testing.available(), reason="needs the vuka engine and compiler")

ORDERS = """
<script lang="python">
import vuka

@vuka.live()
class Orders(vuka.Live):
    id: int = 7
    code: str = "a b/ç"
    text: str = ""

    def open(self, id: int):
        self.navigate("orders.order", order=id, tab="items", page=0)

    def home(self):
        self.navigate("home")

    def where(self):
        self.text = vuka.url("orders.order", 3, tab="a b") + "|" + vuka.url_path("api.export")

    def bad(self):
        vuka.url("order.order", order=1)
</script>

<main>
  <a class="one" href={route("orders.order", id)}>one</a>
  <a class="code" href={route("orders.order", code, query{"tab": "items", "page": 0})}>code</a>
  <a class="home" href={route("home")}>home</a>
  <p class="path">{routePath("orders.order", id + 1, query{"page": 2})}</p>
  <p class="text">{text}</p>
  <button class="open" onClick={open(9)}>open</button>
  <button class="go-home" onClick={home()}>home</button>
  <button class="where" onClick={where()}>where</button>
  <button class="bad" onClick={bad()}>bad</button>
</main>
"""

ORDER = """
<script lang="python">
import vuka

@vuka.live("/orders/{order}")
class Order(vuka.Live):
    order: vuka.Url[str] = ""
    tab: vuka.Url[str] = ""
    page: vuka.Url[int] = 0
</script>

<main><p class="order">order {order} {tab} {page}</p><a class="back" href={route("orders")}>back</a></main>
"""

HOME = """
<script lang="python">
import vuka

@vuka.live("/", name="home")
class Home(vuka.Live):
    pass

@vuka.get("/api/export")
def export():
    return {"ok": True}
</script>

<main><p class="home">home</p></main>
"""


@pytest.fixture(autouse=True)
def endpoints_restored():
    """The page headers' endpoints leave the registry as it was."""
    saved = dict(_endpoints._registry)
    yield
    _endpoints._registry.clear()
    _endpoints._registry.update(saved)


def write(tmp_path, pages):
    (tmp_path / "pages").mkdir()
    for rel, src in pages.items():
        p = tmp_path / "pages" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(src).lstrip())


@pytest.fixture
def orders_app(tmp_path):
    write(tmp_path, {"orders/index.vuka.html": ORDERS, "orders/show.vuka.html": ORDER, "index.vuka.html": HOME})
    with vuka.testing.start(tmp_path, name="routes", dev=True) as app:
        yield app


def test_links_in_markup(orders_app):
    page = orders_app.get("/orders")
    assert page.status == 200, page.html
    assert page.find("a.one").attrs["href"] == "/orders/7"
    assert page.find("a.code").attrs["href"] == "/orders/a%20b%2F%C3%A7?tab=items"
    assert page.find("a.home").attrs["href"] == "/"
    assert page.find("p.path").text == "/orders/8?page=2"
    order = orders_app.get("/orders/a%20b%2F%C3%A7?tab=items")
    assert order.find("p.order").text == "order a b/ç items 0"
    assert order.find("a.back").attrs["href"] == "/orders"


def test_a_handler_links_by_name(orders_app):
    live = orders_app.join("/orders")
    live.click("where")
    live.expect("/orders/3?tab=a+b|/api/export")
    live.click("open", 9)
    assert live.path == "/orders/9?tab=items"
    live.expect("order 9 items 0")


def test_a_move_by_name(orders_app):
    live = orders_app.join("/orders")
    live.click("home")
    assert live.path == "/"


def test_a_name_no_route_has_fails_the_handler(orders_app):
    live = orders_app.join("/orders")
    with pytest.raises(Exception, match=r"no route is named 'order.order' \(did you mean \"orders.order\"\?\)"):
        live.click("bad")


def test_a_link_no_route_takes_fails_the_start(tmp_path):
    write(
        tmp_path,
        {
            "orders/index.vuka.html": ORDERS.replace('route("home")', 'route("hom")'),
            "orders/show.vuka.html": ORDER,
            "index.vuka.html": HOME,
        },
    )
    with pytest.raises(VukaError, match=r'a link to route "hom": no route is named so, did you mean home\?'):
        vuka.testing.start(tmp_path)


def test_a_link_giving_the_wrong_parameters_fails_the_start(tmp_path):
    write(
        tmp_path,
        {
            "orders/index.vuka.html": ORDERS.replace('route("orders.order", id)', 'route("orders.order")'),
            "orders/show.vuka.html": ORDER,
            "index.vuka.html": HOME,
        },
    )
    with pytest.raises(VukaError, match=r"gives 0 path parameters, and the path takes 1 \(order\)"):
        vuka.testing.start(tmp_path)


def test_one_name_for_two_paths_fails_the_start(tmp_path):
    write(
        tmp_path,
        {
            "orders/index.vuka.html": ORDERS,
            "orders/show.vuka.html": ORDER.replace(
                '@vuka.live("/orders/{order}")', '@vuka.live("/orders/{order}", name="home")'
            ),
            "index.vuka.html": HOME,
        },
    )
    with pytest.raises(VukaError, match=r"the route name 'home' is also"):
        vuka.testing.start(tmp_path)
