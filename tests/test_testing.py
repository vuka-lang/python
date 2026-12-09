"""vuka.testing against the real engine: the example app, and pages written for the test.

Runs when the engine and the compiler are found as vuka.run() finds them;
skipped otherwise (the requires_engine mark).
"""

import threading
import time

import pytest

import vuka
import vuka.testing
from conftest import EXAMPLE

pytestmark = vuka.testing.requires_engine


@pytest.fixture(scope="module")
def app():
    with vuka.testing.start(EXAMPLE) as a:
        yield a


def test_get_renders_the_page(app):
    page = app.get("/?step=7")
    assert page.status == 200
    assert page.headers["Content-Type"].startswith("text/html")
    assert page.find("title").text == "counter"
    assert page.find("main.counter p.count").text == "0"
    assert page.find("button.step").text == "+7"
    assert "+7" in page
    assert [b.text for b in page.find_all("button")] == ["+1", "+7", "reset"]


def test_get_any_status(app):
    assert app.get("/nowhere").status == 404
    assert app.get("/?step=many").status == 422


def test_counter_click(app):
    live = app.join("/")
    assert live.find("p.count").text == "0"
    reply = live.click("add", 1)
    assert reply["type"] == "patch"
    assert live.find("p.count").text == "1"
    live.click("add", 5)
    live.expect('<p class="count">6</p>')
    live.click("reset")
    assert live.find("p.count").text == "0"
    live.close()


def test_url_patch_keeps_the_page(app):
    with app.join("/") as live:
        live.click("add", 3)
        live.patch("/?step=10")
        assert live.find("p.count").text == "3"
        assert live.find("button.step").text == "+10"


def test_event_errors(app):
    live = app.join("/")
    with pytest.raises(vuka.testing.EventError, match=r"'many' isn't a int") as e:
        live.click("add", "many")
    assert e.value.target == f"{live.instance}:add"
    with pytest.raises(vuka.testing.EventError, match="no handler"):
        live.click("nope")
    # the page kept its state and keeps working
    live.click("add", 2)
    assert live.find("p.count").text == "2"


def test_feed_submit_reaches_every_page(app):
    a, b = app.join("/feed"), app.join("/feed")
    a.submit({"text": "hello from a test"})
    a.expect("hello from a test")
    b.expect("hello from a test")
    assert [li.text for li in b.find_all("ul li")] == ["hello from a test"]


def test_publish(app):
    live = app.join("/feed")
    app.publish("feed", {"id": 1, "text": "published by the test"})
    live.expect("published by the test")
    assert live.find("ul li").text == "published by the test"


def test_vuka_publish_reaches_the_test_app(app):
    live = app.join("/feed")
    threading.Thread(target=vuka.publish, args=("feed", {"id": 2, "text": "from a thread"})).start()
    live.expect("from a thread")


def test_expect_times_out(app):
    live = app.join("/")
    t = time.monotonic()
    with pytest.raises(AssertionError, match="not there after 0.3s"):
        live.expect("never shown", timeout=0.3)
    assert time.monotonic() - t < 2


def test_concurrent_lives(app):
    pages = [app.join("/") for _ in range(2)]
    errors = []

    def drive(live, n):
        try:
            for _ in range(n):
                live.click("add", 1)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=drive, args=(p, n)) for p, n in zip(pages, (7, 4), strict=True)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    # each page has its own state
    assert pages[0].find("p.count").text == "7"
    assert pages[1].find("p.count").text == "4"


RAISING = """\
<script lang="python">
from dataclasses import dataclass

import vuka

import store


@dataclass
class Person:
    name: str


@vuka.live()
class Index(vuka.Live):
    name: str = ""

    def boom(self):
        raise ValueError("boom")

    def save(self, form: Person):
        self.name = form.name
        store.saved.append(form.name)
</script>

<main>
  <p class="name">{name}</p>
  <button onClick={boom}>boom</button>
  <form onSubmit={save}><input name="name"/></form>
</main>
"""


def test_handler_raising_and_module_state(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(RAISING)
    (tmp_path / "store.py").write_text("saved = []\n")
    with vuka.testing.start(tmp_path, name="raising") as app:
        assert app.get("/").find("title").text == "raising"
        live = app.join("/")
        with pytest.raises(vuka.testing.EventError, match="ValueError: boom"):
            live.click("boom")
        live.submit({"name": "ada"})
        assert live.find("p.name").text == "ada"
        # the handlers ran in this process: the test reads the module they wrote
        import store

        assert store.saved == ["ada"]


def test_startup_errors_raise(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(RAISING.replace("onClick={boom}", "onClick={bom}"))
    (tmp_path / "store.py").write_text("saved = []\n")
    with pytest.raises(vuka.VukaError, match=r"index\.vuka\.html:\d+: .*bom"):
        vuka.testing.start(tmp_path)


def test_closed_app_stops_the_engine(tmp_path):
    a = vuka.testing.start(EXAMPLE)
    proc = a._proc
    live = a.join("/")
    a.close()
    assert proc.poll() is not None
    with pytest.raises(AssertionError, match="closed"):
        live.click("add", 1)


def test_dev_engine_from_the_pages_folder():
    with vuka.testing.start(EXAMPLE / "pages", dev=True) as app:
        assert app.name == "counter"
        live = app.join("/")
        live.click("add", 4)
        assert live.find("p.count").text == "4"
