"""Template variables end to end (vuka-lang/web#181): a counter in a layout
showing the site's title and a personal cart, through the real engine and
compiler — the processors run when a render reads them, once per request,
an event's vuka.refresh updates the cart in its reply, the built-ins need
no processor, and a read the processors don't give is a startup error
with its file and line.

Runs when the engine and the compiler are found as vuka.run() finds them
(VUKA_ENGINE_BIN / VUKA_BIN), built with template variables.
"""

import dataclasses
import textwrap
import threading

import pytest

import vuka
import vuka.testing
from vuka import VukaError, _context

pytestmark = vuka.testing.requires_engine


@pytest.fixture(autouse=True)
def clean_processors():
    saved = dict(_context.registry)
    _context.registry.clear()
    yield
    _context.registry.clear()
    _context.registry.update(saved)


@dataclasses.dataclass
class Site:
    title: str
    year: int


#: what the processors were asked, by variable
calls: dict[str, int] = {}
lock = threading.Lock()
#: the host's own store: the cart's items
cart_items: list[str] = []


def ran(name):
    with lock:
        calls[name] = calls.get(name, 0) + 1


PAGE = """\
<script lang="python">
import vuka
import cartstore


@vuka.live("/", title="Counter")
class Index(vuka.Live):
    count: int = 0

    def add(self):
        self.count += 1
        cartstore.items.append("item")
        vuka.refresh("cart")

    def inc(self):
        self.count += 1
</script>

<main>
  <p class="count">{count}</p>
  <button onClick={add}>add</button>
  <button onClick={inc}>inc</button>
</main>
"""

PLAIN = """\
<script lang="python">
import vuka


@vuka.live("/plain/{id}", layout=None)
class Plain(vuka.Live):
    id: vuka.Url[int] = 0
</script>

<main>
  <p class="path">{request.path}</p>
  <p class="q">{request.query.tab}</p>
  <p class="id">{request.params.id}</p>
  <p class="page">{page.title}|{page.component}|{page.route}</p>
  <form><input type="hidden" name="csrf" value={csrfToken}/></form>
</main>
"""

LAYOUT = """\
<div class="site">
  <header><h1>{site.title}</h1><span class="cart">{cart.count}</span><span class="title">{page.title}</span></header>
  {children}
  <footer>{site.year}</footer>
</div>
"""


def write_app(tmp_path, page=PAGE, layout=LAYOUT):
    (tmp_path / "pages").mkdir()
    (tmp_path / "layouts").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(page)
    (tmp_path / "pages" / "plain.vuka.html").write_text(PLAIN)
    (tmp_path / "layouts" / "default.vuka.html").write_text(layout)
    (tmp_path / "cartstore.py").write_text("items = []\n")


def processors():
    calls.clear()

    @vuka.context_processor
    def site() -> Site:
        ran("site")
        return Site("Shop", 2026)

    @vuka.context_processor(personal=True)
    def cart() -> dict:
        import cartstore

        ran("cart")
        return {"count": len(cartstore.items)}


def test_context_end_to_end(tmp_path, monkeypatch):
    write_app(tmp_path)
    processors()
    with vuka.testing.start(tmp_path, name="shop") as app:
        page = app.get("/")
        assert page.status == 200, page.html
        assert page.find("header h1").text == "Shop"
        assert page.find("span.cart").text == "0"
        assert page.find("span.title").text == "Counter"
        assert page.find("footer").text == "2026"
        assert page.find("title").text == "Counter"
        assert calls == {"site": 1, "cart": 1}  # one call each though the layout reads site twice

        with app.join("/") as live:
            joined = dict(calls)
            assert joined == {"site": 3, "cart": 3}  # the join's page load and its join: one each
            live.click("inc")
            assert live.find("p.count").text == "1"
            assert calls == joined  # no refresh: the values hold
            live.click("add")
            assert live.find("p.count").text == "2"
            assert live.find("span.cart").text == "1"
            assert calls == {"site": 3, "cart": 4}  # the refresh ran cart alone

        plain = app.get("/plain/7?tab=all")
        assert plain.status == 200, plain.html
        assert plain.find("p.path").text == "/plain/7"
        assert plain.find("p.q").text == "all"
        assert plain.find("p.id").text == "7"
        assert plain.find("p.page").text == "shop|Plain|/plain/{id}"
        assert plain.find("input").attrs.get("value")
        assert calls == {"site": 3, "cart": 4}  # the built-ins call nothing


@pytest.mark.parametrize(
    "layout, page, message",
    [
        (
            LAYOUT.replace("site.title", "site.titel"),
            PAGE,
            r"(?s)E0379\]: site.titel: the template variable site has no field titel.*default.vuka.html:2:16.*did you mean site.title",
        ),
        (
            LAYOUT,
            PAGE.replace("{count}", "{cuont}"),
            r"(?s)E0380\]: cuont: cuont is no field of the page's state and no template variable.*index.vuka.html:20:\d+.*did you mean count",
        ),
        (
            LAYOUT,
            PAGE.replace("{count}", "{sitee.title}"),
            r"(?s)E0380\]: sitee.title: sitee is no field.*did you mean site\?",
        ),
    ],
)
def test_startup_errors(tmp_path, layout, page, message):
    write_app(tmp_path, page, layout)
    processors()
    with pytest.raises(VukaError, match=message):
        vuka.testing.start(tmp_path, name="shop")


def test_a_processor_named_like_a_built_in():
    with pytest.raises(VukaError, match=r"page is a built-in variable"):
        exec(  # noqa: S102 — a module declaring it
            textwrap.dedent(
                """
                import vuka

                @vuka.context_processor
                def page() -> dict:
                    return {}
                """
            ),
            {},
        )


CART_PAGE = """\
<script lang="python">
import vuka
import carts


@vuka.live("/")
class Shop(vuka.Live):
    def add(self, ctx: vuka.Context):
        carts.items[ctx.visitor.id] = carts.items.get(ctx.visitor.id, 0) + 1
        vuka.flash("Added")
        vuka.refresh("cart")
</script>

<main><button onClick={add}>add</button></main>
"""

CART_LAYOUT = """\
<div class="site">
  <ul class="flash">
    for _, m := range messages {
      <li>{m.text}</li>
    }
  </ul>
  <span class="cart">{cart.count}</span>
  {children}
</div>
"""


def test_messages_and_the_visitor(tmp_path):
    """A layout reads the engine's messages beside a personal variable the
    processor computes from ctx.visitor: an event's one reply carries its
    flash and the refreshed cart, and two visitors' carts stay apart."""
    (tmp_path / "pages").mkdir()
    (tmp_path / "layouts").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(CART_PAGE)
    (tmp_path / "layouts" / "default.vuka.html").write_text(CART_LAYOUT)
    (tmp_path / "carts.py").write_text("items = {}\n")

    @vuka.context_processor
    def cart(ctx: vuka.Context) -> dict:
        import carts

        return {"count": carts.items.get(ctx.visitor.id, 0)}

    assert _context.registry["cart"].personal  # it reads ctx.visitor
    with vuka.testing.start(tmp_path, name="carts") as app:
        assert app.get("/").find("span.cart").text == "0"
        with app.join("/") as live:
            live.click("add")
            assert live.find("span.cart").text == "1"
            assert [li.text for li in live.find_all("ul.flash li")] == ["Added"]
        a = list(app.cookies)

        app.cookies.clear()  # another browser
        page = app.get("/")
        assert page.find("span.cart").text == "0", page.html
        assert not page.find_all("ul.flash li")

        app.cookies.clear()
        for c in a:
            app.cookies.set_cookie(c)
        assert app.get("/").find("span.cart").text == "1"
