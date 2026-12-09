"""The component language on live components, end to end (vuka-lang/vuka#821,
#829): slots and their events, a slot passed on, the tag's content, and
``vuka.Html`` props. Each test is the Python twin of a Go embed test (named
beside it); the markup is the Go test's, the fields named as a Python class
names them."""

import re

import pytest
from conftest import needs_live_params

import vuka
import vuka.testing

pytestmark = vuka.testing.requires_engine

_ID = re.compile(r' data-vk-id="c\d+"')
# a live component whose markup is one live component renders it in a wrapper of its own
_WRAP = re.compile(r'<vk-c style="display:contents;">|</vk-c>')
_MAIN = re.compile(r"(?s)<main[^>]*>(.*)</main>")


def main_of(html):
    """The page's <main>, as a Go page renders it: the instance ids and wrappers live components add dropped."""
    m = _MAIN.search(html)
    assert m, html
    return _WRAP.sub("", _ID.sub("", m.group(1).strip()))


def component(name, cls, fields, markup, extra=""):
    body = "\n".join(f"    {f}" for f in fields) or "    pass"
    return name, f'<script lang="python">\nimport vuka\n\n\n@vuka.component\nclass {cls}(vuka.Live):\n{body}\n{extra}</script>\n{markup}\n'


def app_dir(tmp_path, page, *components, page_fields=(), page_extra=""):
    (tmp_path / "pages").mkdir()
    (tmp_path / "components").mkdir()
    for name, src in components:
        (tmp_path / "components" / f"{name}.vuka.html").write_text(src)
    fields = "\n".join(f"    {f}" for f in page_fields) or "    pass"
    (tmp_path / "pages" / "index.vuka.html").write_text(
        f'<script lang="python">\nimport vuka\n\n\n@vuka.live("/")\nclass Home(vuka.Live):\n{fields}\n{page_extra}</script>\n<main>\n{page}\n</main>\n'
    )
    return tmp_path


DIALOG = component(
    "dialog",
    "Dialog",
    ["title: str = ''", "actions: vuka.Slot"],
    "<section>\n  <h2>{title}</h2>\n  <menu>\n    <slot:actions><button>Close</button></slot:actions>\n  </menu>\n</section>",
)


# slots.json "forwarding by attribute", "forwarding by slot", "forwarding a slot left out":
# a slot passed on to another live component, as an attribute or inside a slot.
@needs_live_params
@pytest.mark.parametrize(
    "wrap,page,want",
    [
        (
            '<components.Dialog title="Edit" actions={actions} />',
            "<components.Wrap><slot:actions><button>Go</button></slot:actions></components.Wrap>",
            "<section><h2>Edit</h2><menu><button>Go</button></menu></section>",
        ),
        (
            '<components.Dialog title="Edit">\n  <slot:actions>{actions}</slot:actions>\n</components.Dialog>',
            "<components.Wrap><slot:actions><button>Go</button></slot:actions></components.Wrap>",
            "<section><h2>Edit</h2><menu><button>Go</button></menu></section>",
        ),
        (
            '<components.Dialog title="Edit" actions={actions} />',
            "<components.Wrap />",
            "<section><h2>Edit</h2><menu><button>Close</button></menu></section>",
        ),
    ],
    ids=["by attribute", "by slot", "left out"],
)
def test_a_slot_passed_on(tmp_path, wrap, page, want):
    d = app_dir(tmp_path, page, DIALOG, component("wrap", "Wrap", ["actions: vuka.Slot"], wrap))
    with vuka.testing.start(d, name="slots") as app:
        assert main_of(app.get("/").html) == want


PANEL = component(
    "panel",
    "Panel",
    ["title: str = ''", "rows: list = []", "actions: vuka.Slot", "row: vuka.Slot[dict, int]", "_opened: int = 0"],
    """<section class="panel">
  <h1>{title}</h1>
  if ui.Has(actions) {
    <nav>{actions}</nav>
  }
  <ul>
    for i, r := range rows {
      <li>{row(r, i)}</li>
    }
  </ul>
  <div class="body">{children}</div>
  <button class="open" onClick={open}>{_opened}</button>
</section>""",
    "\n    def open(self):\n        self._opened += 1\n",
)

PANEL_PAGE = """<components.Panel title="Orders" rows={items}>
  <slot:actions><button class="add" onClick={add}>New</button></slot:actions>
  <slot:row let={r, i}><b>{i}</b> {r.name}</slot:row>
  <p class="count">{count} orders</p>
</components.Panel>"""


# The slot's markup is the caller's: its event is the page's, its reads the
# page's state, rendered again when the page's state changes; the component's
# own event is the instance's.
@needs_live_params
def test_slot_events_are_the_callers(tmp_path):
    d = app_dir(
        tmp_path,
        PANEL_PAGE,
        PANEL,
        page_fields=["count: int = 3", "items: list = [{'name': 'a'}, {'name': 'b'}]"],
        page_extra="\n    def add(self):\n        self.count += 1\n        self.items = self.items + [{'name': 'c'}]\n",
    )
    with vuka.testing.start(d, name="slots") as app:
        page = app.get("/")
        assert page.status == 200, page.html
        assert main_of(page.html) == (
            '<section class="panel"><h1>Orders</h1><nav><button class="add" data-vk-on-click="c1:add">New</button>'
            "</nav><ul><li><b>0</b> a</li><li><b>1</b> b</li></ul>"
            '<div class="body"><p class="count">3 orders</p></div>'
            '<button class="open" data-vk-on-click="c2:open">0</button></section>'
        )
        with app.join("/") as live:
            live.click("add")
            assert live.find("p.count").text == "4 orders"
            assert [li.text for li in live.find_all("ul li")] == ["0 a", "1 b", "2 c"]
            live.click("c2:open")
            assert live.find("button.open").text == "1"
            assert live.find("p.count").text == "4 orders"


@needs_live_params
def test_the_manifest_declares_slots_and_children(tmp_path):
    from vuka._app import load_app
    from vuka._ir import CliCompiler
    from vuka._run import _binary

    d = app_dir(tmp_path, PANEL_PAGE, PANEL, page_fields=["count: int = 3", "items: list = []"],
                page_extra="\n    def add(self):\n        pass\n")  # fmt: skip
    app = load_app(d / "pages", CliCompiler(_binary("VUKA_BIN", None, "vuka")))
    panel = next(c for c in app.manifest["components"] if c["name"] == "components.Panel")
    assert panel["slots"] == ["actions", "row"]
    assert panel["children"] is True
    assert "actions" not in panel["state"] and "row" not in panel["state"]


# children_test.go TestLiveComponentTakesChildren: the content renders in the parent's scope.
def test_a_live_component_takes_children(tmp_path):
    d = app_dir(
        tmp_path,
        '<components.Toggle label="a"><p>{len(rows)}</p></components.Toggle>',
        component("toggle", "Toggle", ["label: str = ''", "_on: bool = False"],
                  "<i>{label}</i><div>{children}</div>\n<button onClick={flip}>f</button>",
                  "\n    def flip(self):\n        self._on = not self._on\n"),  # fmt: skip
        page_fields=["rows: list = []"],
    )
    with vuka.testing.start(d, name="slots") as app:
        assert "<i>a</i><div><p>0</p></div>" in app.get("/").html


# TestLiveComponentContentNeedsChildren
def test_content_needs_children(tmp_path):
    d = app_dir(
        tmp_path,
        '<components.Toggle label="a"><p>x</p></components.Toggle>',
        component("toggle", "Toggle", ["label: str = ''"], "<i>{label}</i>"),
    )
    with pytest.raises(vuka.VukaError, match=r"has no \{children\}"):
        vuka.testing.start(d, name="slots")


@needs_live_params
def test_a_slot_is_no_state(tmp_path):
    d = app_dir(
        tmp_path,
        "<components.Bad><slot:actions>x</slot:actions></components.Bad>",
        component("bad", "Bad", ["actions: vuka.Slot"], "<p>{actions}</p><button onClick={peek}>p</button>",
                  "\n    def peek(self):\n        return self.actions\n"),  # fmt: skip
    )
    with vuka.testing.start(d, name="slots") as app, app.join("/") as live:
        ids = re.findall(r'data-vk-on-click="(c\d+):peek"', live.html)
        with pytest.raises(Exception, match="vuka.Slot"):
            live.click(f"{ids[0]}:peek")


@needs_live_params
@pytest.mark.parametrize(
    "fields,why",
    [
        (["_actions: vuka.Slot"], "is public"),
        (["children: vuka.Slot"], "declared by nothing"),
    ],
)
def test_slot_declarations(tmp_path, fields, why):
    d = app_dir(tmp_path, "<components.Bad/>", component("bad", "Bad", fields, "<p>x</p>"))
    with pytest.raises(vuka.VukaError, match=why):
        vuka.testing.start(d, name="slots")


def test_a_page_has_no_slots(tmp_path):
    d = app_dir(tmp_path, "<p>x</p>", page_fields=["actions: vuka.Slot"])
    with pytest.raises(vuka.VukaError, match="a page has no caller"):
        vuka.testing.start(d, name="slots")


ARTICLE = component(
    "article",
    "Article",
    ["Title: str = ''", "Body: vuka.Html = vuka.Html('')"],
    '<article><h1>{Title}</h1><div class="prose" innerHTML={Body} /></article>',
)

HTML_PAGE = [
    "Target: str = 'x'",
    "Note: vuka.Html = vuka.Html('<b>hi</b>')",
]
HTML_METHODS = """
    @vuka.computed
    def Lead(self) -> vuka.Html:
        return vuka.Html("<em>lead</em>")

    @vuka.computed
    def Plain(self) -> str:
        return "plain"
"""


# html.json, on a live component: a vuka.Html prop is markup, given only what the caller trusts.
@needs_live_params
@pytest.mark.parametrize(
    "page,want",
    [
        ("<components.Article title={Target} body={Note}/>", '<article><h1>x</h1><div class="prose"><b>hi</b></div></article>'),
        ('<components.Article title="t" body="<b>x</b>"/>', '<article><h1>t</h1><div class="prose"><b>x</b></div></article>'),
        ('<components.Article title={Target} body={Note + "<i>x</i>"}/>', '<article><h1>x</h1><div class="prose"><b>hi</b><i>x</i></div></article>'),
        ("<components.Article title={Target} body={Lead()}/>", '<article><h1>x</h1><div class="prose"><em>lead</em></div></article>'),
        ("<components.Article title={Target} body={Lead() + Note}/>", '<article><h1>x</h1><div class="prose"><em>lead</em><b>hi</b></div></article>'),
    ],
    ids=["a field", "a literal", "concatenated", "a computed method", "a method and a field"],
)
def test_an_html_prop_is_markup(tmp_path, page, want):
    d = app_dir(tmp_path, page, ARTICLE, page_fields=HTML_PAGE, page_extra=HTML_METHODS)
    with vuka.testing.start(d, name="html") as app:
        got = app.get("/")
        assert got.status == 200, got.html
        assert main_of(got.html) == want


@needs_live_params
@pytest.mark.parametrize(
    "page,want",
    [
        ('<components.Article title="t" body={Target}/>', "kind html"),
        ('<components.Article title={Target} body={Target + "x"}/>', "holds something else"),
        ("<components.Article title={Target} body={Plain()}/>", "isn't markup it trusts"),
    ],
    ids=["a plain string", "a plain string concatenated", "a method returning a string"],
)
def test_an_html_prop_takes_only_trusted_markup(tmp_path, page, want):
    d = app_dir(tmp_path, page, ARTICLE, page_fields=HTML_PAGE, page_extra=HTML_METHODS)
    with pytest.raises(vuka.VukaError, match=re.escape(want)):
        vuka.testing.start(d, name="html")


# A live component's signals are its own, as a page's (each placement its own
# browser state); a synced one is read by the instance's handlers.
@needs_live_params
def test_a_live_component_holds_signals(tmp_path):
    d = app_dir(
        tmp_path,
        '<components.Toggle label="a" key="a"/><components.Toggle label="b" key="b"/>',
        component(
            "toggle",
            "Toggle",
            ["label: str = ''", "open: vuka.State[bool] = False", "tab: vuka.State(sync=True)[str] = 'one'", "_seen: str = ''"],
            '<div class="t"><button onClick={open = !open}>t</button><p hidden={!open}>{label}</p>'
            '<b class="tab">{tab}</b><i class="seen">{_seen}</i><button onClick={look}>look</button></div>',
            "\n    def look(self):\n        self._seen = self.tab\n",
        ),
    )
    with vuka.testing.start(d, name="signals") as app:
        html = app.get("/").html
        keys = re.findall(r"&#34;s&#34;:&#34;(c\d+):open:\d+&#34;", html)
        assert len(set(keys)) == 2, html  # each placement keeps its own
        with app.join("/") as live:
            ids = re.findall(r'data-vk-on-click="(c\d+):look"', live.html)
            key = re.search(rf"&#34;s&#34;:&#34;({ids[0]}:tab:\d+)&#34;", live.html).group(1)
            live.click(f"{ids[0]}:look", states={key: "two"})
            assert [e.text for e in live.find_all("i.seen")] == ["two", ""]
