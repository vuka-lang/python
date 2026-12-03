"""End to end: deferred loading through the real engine and compiler (vuka-lang/web#185).

A dashboard whose ``orders`` group takes a second to load: the page's HTTP
response arrives before the load is done, showing the fallback, and the
orders are patched in over the live socket once the loader returns. A
failing group shows its error slot; a ``<ui.Suspense for={…}>`` waits for
its group the same way.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know deferred groups (or a platform wheel bundles them).
"""

import textwrap
import time

import pytest

import vuka.testing
from test_e2e import pytestmark  # noqa: F401 — the same skip

PAGE = '''
<script lang="python">
import asyncio
from typing import Annotated

import vuka


@vuka.live("/")
class Dashboard(vuka.Live):
    title: str = "Orders"
    clicks: int = 0
    orders: vuka.Deferred[list] = []
    total: Annotated[int, vuka.defer("orders")] = 0
    tiles: vuka.Deferred[list] = []
    broken: vuka.Deferred[list] = []
    comments: vuka.Deferred[list] = []

    @vuka.loads("orders")
    async def load_orders(self):
        await asyncio.sleep(1)
        self.orders = ["A-1", "A-2", "A-3"]
        self.total = len(self.orders)
        self.title = "dropped"  # not the group's: never reaches the page

    @vuka.loads("tiles")
    async def load_tiles(self):
        await asyncio.sleep(0.3)
        self.tiles = ["open", "shipped"]

    @vuka.loads("broken")
    def load_broken(self):
        raise RuntimeError("the reports service is down")

    @vuka.loads("comments", when="visible")
    def load_comments(self):
        self.comments = ["first!"]

    def click(self):
        self.clicks += 1
</script>

<main>
  <h1 class="title">{title}</h1>
  <button class="click" onClick={click}>clicked {clicks}</button>
  <ui.Await key="orders" delay="0s">
    <slot:pending><p class="pending">Loading orders</p></slot:pending>
    <slot:error let={err}><p class="error">{err}</p></slot:error>
    <p class="total">{total} orders</p>
    <ul>
      for _, o := range orders {
        <li>{o}</li>
      }
    </ul>
  </ui.Await>
  <ui.Suspense for={tiles}>
    <slot:fallback><p class="tiles-pending">Loading tiles</p></slot:fallback>
    <ul class="tiles">
      for _, t := range tiles {
        <li class="tile">{t}</li>
      }
    </ul>
  </ui.Suspense>
  <ui.Await key="broken">
    <slot:pending><p class="broken-pending">Loading reports</p></slot:pending>
    <slot:error let={err}><p class="broken-error">reports: {err}</p></slot:error>
    <p class="reports">reports</p>
  </ui.Await>
  <ui.Await key="comments">
    <slot:pending><p class="comments-pending">Loading comments</p></slot:pending>
    <ul class="comments">
      for _, c := range comments {
        <li class="comment">{c}</li>
      }
    </ul>
  </ui.Await>
</main>
'''


@pytest.fixture
def app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(textwrap.dedent(PAGE).lstrip())
    with vuka.testing.start(tmp_path, name="deferred") as a:
        yield a


def test_a_slow_group_is_patched_in_after_the_page(app):
    t0 = time.monotonic()
    page = app.get("/")
    took = time.monotonic() - t0
    print(f"e2e: GET / answered in {took * 1000:.0f}ms (the orders' loader takes 1000ms)")
    assert page.status == 200, page.html
    assert took < 0.9, f"the page waited {took:.2f}s for the orders' loader"
    # delay="0s": the orders' fallback isn't hidden; the tiles' (default delay) is, but is in the HTML
    assert "visibility: hidden" not in page.find("p.pending").html
    assert page.find("p.tiles-pending") is not None, page.html
    assert page.find("p.pending") is not None, page.html
    assert page.find("p.total") is None, page.html
    assert page.find("p.tiles-pending") is not None, page.html

    t_join = time.monotonic()
    live = app.join("/")
    # an event is answered while the loads run
    live.click("click")
    assert live.find("button.click").text == "clicked 1"

    live.expect('<li class="tile">shipped</li>', timeout=5)
    live.expect("reports: ", timeout=5)
    assert "the reports service is down" in live.find("p.broken-error").text
    assert live.find("p.total") is None  # the slow group is still loading

    live.expect('<p class="total">3 orders</p>', timeout=5)
    patched = time.monotonic() - t_join
    print(f"e2e: the orders were patched in {patched * 1000:.0f}ms after the join")
    assert 0.9 < patched < 3, patched
    assert [li.text for li in live.find_all("li") if li.attr("class") is None] == ["A-1", "A-2", "A-3"]
    assert live.find("p.pending") is None
    # only the group's fields are taken from the loader
    assert live.find("h1.title").text == "Orders"
    assert live.find("button.click").text == "clicked 1"

    # when="visible": not loaded until the browser says its fallback is seen
    assert live.find("p.comments-pending") is not None
    assert live.find('[data-vk-seen="comments"]') is not None, live.html
    assert live.find("li.comment") is None
    live._send({"type": "loads", "groups": ["comments"]})
    live.expect('<li class="comment">first!</li>', timeout=5)
    assert live.find("p.comments-pending") is None
