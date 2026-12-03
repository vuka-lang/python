"""End to end: template components (components/ beside pages/) through the real
compiler and engine — a page rendering a component in a loop with children, an
event inside the component reaching the page, a compile error naming the page
line, and a component edit served by the dev loop.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know template components (or a platform wheel bundles them).
"""

import os
import re
import textwrap

import pytest
from conftest import ROOT
from test_dev_e2e import DevApp, edit, get
from test_e2e import pytestmark  # noqa: F401 — the same skip

import vuka.testing
from vuka import VukaError

PAGE = """\
<script lang="python">
import vuka


@vuka.live("/")
class Board(vuka.Live):
    posts: list = [
        {"id": 1, "title": "One", "body": "first"},
        {"id": 2, "title": "Two", "body": "second"},
    ]
    likes: int = 0

    def like(self, id: int):
        self.likes += id
</script>

<main>
  <p class="likes">{likes}</p>
  for _, p := range posts {
    <components.Card key={p.id} post={p}>
      <em>{p.body}</em>
    </components.Card>
  }
</main>
"""

CARD = """\
<article class="card">
  <h2>{post.title}</h2>
  <button onClick={like(post.id)}>Like</button>
  {children}
</article>
"""

APP = """\
import vuka

if __name__ == "__main__":
    vuka.run()
"""


@pytest.fixture
def board(tmp_path):
    root = tmp_path / "board"
    (root / "pages").mkdir(parents=True)
    (root / "components").mkdir()
    (root / "pages" / "index.vuka.html").write_text(PAGE)
    (root / "components" / "card.vuka.html").write_text(CARD)
    (root / "app.py").write_text(APP)
    return root


def cards(html):
    return re.findall(r'<article class="card">\s*<h2>([^<]*)</h2>.*?<em>([^<]*)</em>', html, re.DOTALL)


def test_a_page_renders_components(board):
    with vuka.testing.start(board) as app:
        page = app.get("/")
        assert page.status == 200, page.html
        assert cards(page.html) == [("One", "first"), ("Two", "second")], page.html

        # the card's button binds the page's like: the event reaches Board
        live = app.join("/")
        live.click("like", 2)
        assert live.find("p.likes").text == "2"
        live.click("like", 1)
        assert live.find("p.likes").text == "3"


def test_an_unknown_component_names_the_page_line(board):
    index = board / "pages" / "index.vuka.html"
    index.write_text(PAGE.replace("components.Card", "components.Crad"))
    with pytest.raises(
        VukaError, match=r"(?s)E0365.*Crad.*pages/index\.vuka\.html:20:5.*did you mean components\.Card\?"
    ) as e:
        vuka.testing.start(board).start()
    assert "vkir" not in str(e.value)  # the page's own path, not the temporary file's


def test_an_unknown_event_inside_a_component(board):
    (board / "components" / "card.vuka.html").write_text(CARD.replace("like(post.id)", "lik(post.id)"))
    with pytest.raises(
        VukaError,
        match=r"card\.vuka\.html:3: the component components\.Card binds the event lik.*did you mean \"like\"",
    ):
        vuka.testing.start(board).start()


def test_the_dev_loop_serves_a_component_edit(board):
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1")
    env.pop("VUKA_DEV", None)
    env.pop("VUKA_DEV_LIVE_KEY", None)
    a = DevApp(board, env)
    try:
        base = a.wait_for(a.out, r"vuka: serving board on (http://\S+) \(1 page\)").group(1)
        assert cards(get(base + "/")) == [("One", "first"), ("Two", "second")]

        card = board / "components" / "card.vuka.html"
        edit(card, "<h2>{post.title}</h2>", "<h2>{post.title}!</h2>")
        a.wait_for(a.out, r"vuka: reloaded components/card\.vuka\.html")
        assert cards(get(base + "/")) == [("One!", "first"), ("Two!", "second")]

        # a new param the page's call leaves out: null, as a Go component's
        # field left out is its zero value
        edit(card, "<h2>{post.title}!</h2>", "<h2>{post.title}{subtitle}</h2>")
        a.wait_for(a.out, r"vuka: reloaded components/card\.vuka\.html")
        assert cards(get(base + "/")) == [("One", "first"), ("Two", "second")]
        assert a.proc.poll() is None

        # the page passes it: both compile again and the new markup is served
        edit(board / "pages" / "index.vuka.html", "post={p}>", 'post={p} subtitle=" (new)">')
        a.wait_for(a.out, r"vuka: reloaded pages/index\.vuka\.html")
        assert cards(get(base + "/")) == [("One (new)", "first"), ("Two (new)", "second")]
    finally:
        if a.proc.poll() is None:
            a.proc.kill()
            a.proc.wait()


def test_docs_example_shape():
    # the components page's example is this test's app: keep them in step
    text = (ROOT / "docs" / "guide" / "components.md").read_text(encoding="utf-8")
    assert textwrap.dedent(CARD).strip() in text
