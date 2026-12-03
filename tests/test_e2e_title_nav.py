"""End to end: page titles, the document head, and handlers moving the page
(vuka-lang/web#183, #184), through the real engine and compiler.

A notes app: the list saves a note and goes to its detail page
(``self.navigate``), titled from its URL; the detail page moves to the next
note (``self.patch``), fires an event (``self.push_event``) and returns a
value (the result a push's Success reads). Runs when the engine and the
compiler are found (VUKA_ENGINE_BIN, VUKA_BIN, or a platform wheel).
"""

import textwrap

import pytest

import vuka.testing
from vuka import VukaError

pytestmark = pytest.mark.skipif(not vuka.testing.available(), reason="needs the vuka engine and compiler")

LIST = """
<script lang="python">
import vuka

SAVED = []

@vuka.live("/notes", title="Notes", crumbs=["Notes"])
class Notes(vuka.Live):
    count: int = 0

    def save(self):
        SAVED.append(len(SAVED) + 7)
        self.navigate(f"/notes/{SAVED[-1]}")

    def bad(self):
        self.navigate("javascript:alert(1)")
</script>

<main>
  <button class="save" onClick={save()}>save</button>
  <button class="bad" onClick={bad()}>bad</button>
</main>
"""

NOTE = """
<script lang="python">
import vuka

@vuka.live("/notes/{id}", crumbs=[("Notes", "/notes"), "Note {id}"])
class Note(vuka.Live):
    id: vuka.Url[int] = 0
    text: str = ""

    def title(self):
        return f"Note {self.id}"

    def mount(self):
        self.text = f"the text of {self.id}"

    def update(self):
        self.text = f"the text of {self.id}"

    def next(self):
        self.patch(f"/notes/{self.id + 1}")

    def ping(self):
        self.push_event("pinged", {"id": self.id})
        return {"id": self.id, "ok": True}
</script>

<main>
  <p class="text">{text}</p>
  <button class="next" onClick={next()}>next</button>
  <button class="ping" onClick={ping()}>ping</button>
</main>
"""

SHELL = """
<html lang="sw">
<head><link rel="icon" href="/favicon.ico" /></head>
<body>
<div class="shell">
  <nav>
    for _, c := range ui.PageCrumbs(ctx) {
      <span class="crumb">{c.Label}</span>
    }
  </nav>
  <h1>{ui.PageTitle(ctx)}</h1>
  {children}
</div>
</body>
</html>
"""


@pytest.fixture
def notes_app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "layouts").mkdir()
    (tmp_path / "pages" / "notes.vuka.html").write_text(textwrap.dedent(LIST).lstrip())
    (tmp_path / "pages" / "note.vuka.html").write_text(textwrap.dedent(NOTE).lstrip())
    (tmp_path / "layouts" / "default.vuka.html").write_text(textwrap.dedent(SHELL).lstrip())
    with vuka.testing.start(tmp_path, name="notes", dev=True) as app:
        yield app


def test_titles_per_page_and_the_head(notes_app):
    page = notes_app.get("/notes/3")
    assert page.status == 200, page.html
    assert '<html lang="sw">' in page.html
    assert '<title>Note 3</title><link rel="icon" href="/favicon.ico">' in page.html
    assert page.find("h1").text == "Note 3"
    assert [c.text for c in page.find_all("span.crumb")] == ["Notes", "Note 3"]
    assert notes_app.get("/notes").find("title").text == "Notes"


def test_save_then_go_to_the_detail_page(notes_app):
    live = notes_app.join("/notes")
    assert live.title == "Notes"
    live.click("save")
    # the reply's navigate moved the page over the socket: the detail page, titled
    assert live.path == "/notes/7"
    assert live.title == "Note 7"
    live.expect("the text of 7").expect("Note 7")

    # a patch from the handler: the page kept, its title following the URL
    live.click("next")
    assert live.path == "/notes/8"
    assert live.title == "Note 8"
    live.expect("the text of 8")

    # an event the window hears, and the handler's return value as the result
    reply = live.click("ping")
    assert live.pushed[-1] == ("pinged", {"id": 8})
    assert reply["result"] == {"fields": {"id": 8, "ok": True}}


def test_an_unsafe_url_is_dropped(notes_app):
    """A move to a URL a script mustn't load is dropped, as a Go handler's
    redirect to one is: the call goes on and the page stays."""
    live = notes_app.join("/notes")
    live.click("bad")
    assert live.path == "/notes"


def test_a_title_that_cant_be_lowered(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "x.vuka.html").write_text(
        textwrap.dedent("""
        <script lang="python">
        import vuka

        @vuka.live("/x/{id}")
        class X(vuka.Live):
            id: vuka.Url[int] = 0

            def title(self):
                return "X " + str(self.id)
        </script>

        <p>{id}</p>
        """).lstrip()
    )
    with pytest.raises(VukaError, match=r"X\.title: it returns 'X ' \+ str\(self\.id\)"):
        vuka.testing.start(tmp_path)
