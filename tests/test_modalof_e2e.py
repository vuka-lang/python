"""``<ui.ModalOf>`` on a Python page (vuka/embed modalof_test.go): a synced
signal holds the value the modal shows, the content renders on the server
from the engine's replica of it (``sigval``), and the close chain writes it
back to nothing. ``goldens/complang/modalof.go.html`` is a copy of vuka's
``transpile/testdata/complang/modalof.go.html``, the Go page's markup."""

import re
from pathlib import Path

import pytest

import vuka
import vuka.testing

pytestmark = vuka.testing.requires_engine

GOLDEN = Path(__file__).parent / "goldens" / "complang" / "modalof.go.html"

MO_DOC = """<table>
  for _, r := range Repos {
    <tr onClick={sync = &MoRepo{ID: r.ID, Name: r.Name}}><td>{r.Name}</td></tr>
  }
</table>

<ui.ModalOf for={sync} let={t} title={ui.Text("Sync")}>
  <p>Sync {t.Name} now?</p>
  <input name="note" value={t.Name} />
  <slot:footer let={t}>
    <button onClick={RunSync(t.ID)}>Sync now</button>
  </slot:footer>
</ui.ModalOf>"""

HEADER = """<script lang="python">
import vuka


@vuka.live("/")
class MoPage(vuka.Live):
    Repos: list = [{"ID": 1, "Name": "alpha"}, {"ID": 2, "Name": "beta"}]
    Last: str = ""
    sync: vuka.State(sync=True)[dict | None] = None

    def RunSync(self, id: int):
        self.Last = "synced"
</script>
"""


def norm(s):
    """modalof_test.go's normModalOf: the ids, the state's key and what a host state is marked with."""
    s = re.sub(r"c1:[a-z0-9]+:1", "c1:S:1", s)
    s = re.sub(r"vk-(c1-)?[a-z0-9]{8,}(-\d+)?", "vk-ID", s)
    s = re.sub(r"&#34;n&#34;:&#34;[^&]*&#34;,", "", s)
    return s.replace("&#34;sy&#34;:1,", "")


def write(tmp_path, markup, repos='[{"ID": 1, "Name": "alpha"}, {"ID": 2, "Name": "beta"}]'):
    (tmp_path / "pages").mkdir()
    header = HEADER.replace('[{"ID": 1, "Name": "alpha"}, {"ID": 2, "Name": "beta"}]', repos)
    (tmp_path / "pages" / "mopage.vuka.html").write_text(header + markup + "\n")
    return tmp_path


# TestModalOfRendersAsGo: the closed modal is the markup ui's ModalOf renders,
# but for the ids, the state's key and what a host state is marked with.
def test_modalof_renders_as_go(tmp_path):
    # moBody's page: MoPage{Repos: []MoRepo{{1, "a"}, {2, "b"}}}
    with vuka.testing.start(write(tmp_path, MO_DOC, '[{"ID": 1, "Name": "a"}, {"ID": 2, "Name": "b"}]'), name="modalof") as app:
        body = app.get("/").html
        i, j = body.find("<vk-c "), body.find("</vk-c>")
        assert i >= 0 and j >= 0, body
        assert norm(body[i : j + len("</vk-c>")]) == norm(GOLDEN.read_text().strip())


MO_LIVE = """<main>
  <table>
    for _, r := range Repos {
      <tr class="row" onClick={sync = &MoRepo{ID: r.ID, Name: r.Name}}><td>{r.Name}</td></tr>
    }
  </table>
  <p class="last">{Last}</p>
</main>
<ui.ModalOf for={sync} let={t} title={ui.Text("Sync")}>
  <p class="body">Sync {t.Name} now?</p>
  <slot:footer let={t}>
    <button class="go" onClick={RunSync(t.ID)}>Sync {t.ID}</button>
  </slot:footer>
</ui.ModalOf>"""


# TestModalOfOpensWithTheValueAndCloses, as the browser speaks it: a row's
# click writes the synced signal in the browser alone; the modal's region asks
# for its content (vkinit) carrying the write, and the server renders it from
# that value; the footer's event runs; closing writes null.
def test_modalof_opens_with_the_value_and_closes(tmp_path):
    with vuka.testing.start(write(tmp_path, MO_LIVE), name="modalof") as app, app.join("/") as live:
        assert live.find(".vk-modal-root").attr("hidden") is not None
        assert live.find(".body") is None
        init = re.search(r'data-vk-on-vkinit="(c1:\d+)"', live.html).group(1)
        live.event(init, event="vkinit", states={"sync": {"ID": 2, "Name": "beta"}})
        assert live.find(".body").text == "Sync beta now?"
        assert live.find(".go").text == "Sync 2"
        live.click("RunSync", 2)
        assert live.find(".last").text == "synced"
        live.event(init, event="vkinit", states={"sync": {"ID": 1, "Name": "alpha"}})
        assert live.find(".body").text == "Sync alpha now?"


SYNCED = """<script lang="python">
import vuka


@vuka.live("/")
class Tabs(vuka.Live):
    tab: vuka.State(sync=True)[str] = "all"
    seen: str = ""

    def look(self):
        self.seen = self.tab

    def pick(self, t: str):
        self.tab = t
</script>
<main>
  <button class="a" onClick={tab = "a"}>a</button>
  <i class="tab">{tab}</i>
  <p class="seen">{seen}</p>
  <button class="look" onClick={look}>look</button>
  <button class="pick" onClick={pick("b")}>pick</button>
</main>
"""


# The signals cap: a call carries a synced signal's value as the browser last
# wrote it; a handler's write is the browser's too.
def test_a_handler_reads_and_writes_a_synced_signal(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "tabs.vuka.html").write_text(SYNCED)
    with vuka.testing.start(tmp_path, name="signals") as app, app.join("/") as live:
        live.click("look")
        assert live.find(".seen").text == "all"
        live.click("look", states={"tab": "a"})
        assert live.find(".seen").text == "a"
        reply = live.click("pick", "b")
        live.click("look")
        assert live.find(".seen").text == "b", reply


def test_the_manifest_declares_a_signals_keeping(tmp_path):
    from vuka._app import load_app
    from vuka._ir import CliCompiler
    from vuka._run import _binary

    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "tabs.vuka.html").write_text(
        SYNCED.replace(
            'tab: vuka.State(sync=True)[str] = "all"',
            'tab: vuka.State(sync=True, keep="tab", shared=True, notify="look", debounce=300)[str] = "all"\n'
            '    theme: vuka.State(scope="page")[str] = "light"',
        )
    )
    app = load_app(tmp_path / "pages", CliCompiler(_binary("VUKA_BIN", None, "vuka")))
    state = app.manifest["components"][0]["state"]
    assert state["tab"] == {"kind": "signal", "initial": "all", "sync": True, "keep": "tab", "shared": True,
                            "notify": {"event": "look", "debounce": 300}}  # fmt: skip
    assert state["theme"] == {"kind": "signal", "initial": "light", "scope": "page"}
    assert "signals" in app.caps()


@pytest.mark.parametrize(
    "decl,why",
    [
        ('vuka.State(sync=True, scope="page")[str] = ""', "the browser's alone"),
        ('vuka.State(notify="nope")[str] = ""', "has no such method"),
        ('vuka.State(debounce=10)[str] = ""', "paces notify"),
    ],
)
def test_signal_declarations(tmp_path, decl, why):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "tabs.vuka.html").write_text(SYNCED.replace('vuka.State(sync=True)[str] = "all"', decl))
    with pytest.raises(vuka.VukaError, match=why):
        vuka.testing.start(tmp_path, name="signals")


def test_modalof_takes_a_synced_signal(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "mopage.vuka.html").write_text(HEADER.replace("vuka.State(sync=True)", "vuka.State") + MO_DOC + "\n")
    with pytest.raises(vuka.VukaError, match=r"sync it"):
        vuka.testing.start(tmp_path, name="modalof")
