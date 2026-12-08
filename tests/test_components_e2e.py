"""Live components end to end (vuka-lang/ui#201): a class in ``components/``
with a Python header, one instance per placement, through the real engine and
compiler."""

import re

import pytest

import vuka
import vuka.testing

pytestmark = vuka.testing.requires_engine

COUNTER = """\
<script lang="python">
import vuka


@vuka.component
class Counter(vuka.Live):
    start: int = 0
    label: str = "n"
    _n: int = 0
    _seen: list = []

    def mount(self):
        self._n = self.start
        self._seen = ["mount"]

    def update(self):
        self._seen = self._seen + ["update"]

    def inc(self, by: int = 1):
        self._n += by


</script>
<span class="c"><b>{label}</b> <i>{_n}</i> <u>{len(_seen)}</u>
  <button onClick={inc(2)}>+</button></span>
"""

PAGE = """\
<script lang="python">
import vuka


@vuka.live("/")
class Index(vuka.Live):
    base: int = 10
    names: list = ["a", "b"]

    def bump(self):
        self.base += 1
</script>

<main>
  <p class="base">{base}</p>
  <components.Counter label="first" start={base} key="x"/>
  for _, n := range names {
    <components.Counter label={n} start={5} key={n}/>
  }
  <button class="bump" onClick={bump}>bump</button>
</main>
"""


def write(tmp_path, page=PAGE, counter=COUNTER):
    (tmp_path / "pages").mkdir()
    (tmp_path / "components").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(page)
    (tmp_path / "components" / "counter.vuka.html").write_text(counter)


def values(live):
    return [e.text for e in live.find_all("span.c i")]


def test_each_placement_is_an_instance(tmp_path):
    write(tmp_path)
    with vuka.testing.start(tmp_path, name="live") as app:
        page = app.get("/")
        assert page.status == 200, page.html
        assert values(page) == ["10", "5", "5"]
        with app.join("/") as live:
            html = live.html
            ids = dict(re.findall(r'data-vk-id="(c\d+)" data-vk-key="(\w+)"', html)[i][::-1] for i in range(3))
            # an instance's event runs on its own state: the first placement alone moves
            live.click(f"{ids['x']}:inc", 2)
            assert values(live) == ["12", "5", "5"]
            live.click(f"{ids['a']}:inc", 2)
            live.click(f"{ids['a']}:inc", 2)
            assert values(live) == ["12", "9", "5"]
            # a prop that changes updates the instance once, its server state kept
            live.click("bump")
            assert values(live) == ["12", "9", "5"]
            assert [e.text for e in live.find_all("span.c u")] == ["2", "1", "1"]


def test_props_are_checked_at_startup(tmp_path):
    write(tmp_path, PAGE.replace('start={base}', 'strat={base}'))
    with pytest.raises(vuka.VukaError, match="strat"):
        vuka.testing.start(tmp_path, name="live")


def test_a_component_holds_no_url_field(tmp_path):
    write(tmp_path, counter=COUNTER.replace("_n: int = 0", "_n: vuka.Url[int] = 0"))
    with pytest.raises(vuka.VukaError, match="vuka.Url"):
        vuka.testing.start(tmp_path, name="live")


FEED = """\
<script lang="python">
import vuka


@vuka.component(subscribe="news:{topic}")
class Feed(vuka.Live):
    topic: str = "all"
    _items: list = []

    def info(self, topic, data):
        self._items = self._items + [data]

    def clear(self):
        self._items = []
</script>
<ul class="feed {topic}">
  for _, it := range _items {
    <li>{it}</li>
  }
</ul>
<button class="clear" onClick={clear}>x</button>
"""

FEED_PAGE = """\
<script lang="python">
import vuka


@vuka.live("/")
class Index(vuka.Live):
    pass
</script>
<main>
  <components.Feed topic="a" key="a"/>
  <components.Feed topic="b" key="b"/>
</main>
"""


def test_a_broadcast_reaches_the_instances_subscribed(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "components").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(FEED_PAGE)
    (tmp_path / "components" / "feed.vuka.html").write_text(FEED)
    with vuka.testing.start(tmp_path, name="feeds") as app:
        with app.join("/") as live:
            app.publish("news:a", "hello")
            live.expect("hello")
            assert [e.text for e in live.find_all("ul.a li")] == ["hello"]
            assert live.find_all("ul.b li") == []
            ids = re.findall(r'data-vk-id="(c\d+)" data-vk-key="a"', live.html)
            live.click(f"{ids[0]}:clear")
            assert live.find_all("ul.a li") == []


PAIR_PY = """\
import vuka


@vuka.component
class OrderRow(vuka.Live):
    total: int = 0
    _open: bool = False

    def toggle(self):
        self._open = not self._open
"""

PAIR_MD = '<div class="r"><b>{total}</b> <button onClick={toggle}>{_open}</button></div>\n'

PAIR_PAGE = """\
<script lang="python">
import vuka


@vuka.live("/")
class Index(vuka.Live):
    pass
</script>
<main><components.OrderRow total={7} key="a"/></main>
"""


def write_pair(tmp_path, py=PAIR_PY):
    (tmp_path / "pages").mkdir()
    (tmp_path / "components").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(PAIR_PAGE)
    (tmp_path / "components" / "order-row.vuka.html").write_text(PAIR_MD)
    (tmp_path / "components" / "order_row.py").write_text(py)


def test_a_class_beside_its_markup_is_found(tmp_path):
    write_pair(tmp_path)
    with vuka.testing.start(tmp_path, name="pairs") as app:
        with app.join("/") as live:
            assert live.find("div.r b").text == "7"
            cid = re.search(r'data-vk-id="(c\d+)" data-vk-key="a"', live.html).group(1)
            live.click(f"{cid}:toggle")
            assert live.find("div.r button").text == "true"


@pytest.mark.parametrize(
    "py, message",
    [
        (PAIR_PY.replace("class OrderRow", "class Row"), r"order_row.py:\d+: the class Row pairs with .*order-row.vuka.html, which is the component OrderRow"),
        (PAIR_PY + "\n\n@vuka.component\nclass Other(vuka.Live):\n    pass\n", r"order_row.py:\d+: 2 component classes \(OrderRow, Other\) pair with"),
        ("import vuka\n", r"order_row.py:1: pairs with .* and declares no @vuka.component class"),
    ],
)
def test_pairing_errors_name_file_and_line(tmp_path, py, message):
    write_pair(tmp_path, py)
    with pytest.raises(vuka.VukaError, match=message):
        vuka.testing.start(tmp_path, name="pairs")


def test_a_stray_class_file_is_an_error(tmp_path):
    write_pair(tmp_path)
    (tmp_path / "components" / "stray.py").write_text("import vuka\n")
    with pytest.raises(vuka.VukaError, match=r"stray.py:1: no markup beside it"):
        vuka.testing.start(tmp_path, name="pairs")


def test_a_header_and_a_class_beside_it_are_an_error(tmp_path):
    write_pair(tmp_path)
    (tmp_path / "components" / "order-row.vuka.html").write_text(COUNTER)
    with pytest.raises(vuka.VukaError, match=r"order-row.vuka.html:1: .*has its own Python header and .*order_row.py pairs"):
        vuka.testing.start(tmp_path, name="pairs")
