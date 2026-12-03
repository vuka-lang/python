"""Template components (components/ beside pages/): the manifest's templates,
the call walk in the IR checks, and the dev loop's rebuild of a component's callers."""

import json
from pathlib import Path

import pytest

from vuka import VukaError, _ir
from vuka._app import load_app
from vuka._watch import Changes, plan, watched

CARD = {
    "name": "components.Card",
    "params": [{"name": "title", "kind": "any"}],
    "children": True,
    "ir": {"s": ["<div>", "", "</div>"], "d": [{"t": "v", "p": ["title"], "esc": "text"}, {"t": "children"}]},
}
# a card whose button sends an event to the page rendering it
BUTTON = {
    "name": "components.Button",
    "params": [{"name": "label", "kind": "any"}],
    "children": False,
    "ir": {
        "s": ["<button", ">", "</button>"],
        "d": [{"t": "send", "event": "add", "on": "click", "args": []}, {"t": "v", "p": ["label"], "esc": "text"}],
    },
}
# a list calling Button for each item: the event reaches the page through it
LIST = {
    "name": "components.List",
    "params": [{"name": "items", "kind": "list"}],
    "children": False,
    "ir": {
        "s": ["<ul>", "</ul>"],
        "d": [
            {
                "t": "for",
                "over": ["items"],
                "as": "it",
                "tree": {
                    "s": ["<li>", "</li>"],
                    "d": [
                        {
                            "t": "call",
                            "component": "components.Button",
                            "args": {"label": {"p": ["it"]}},
                            "children": None,
                        }
                    ],
                },
            }
        ],
    },
}


def card_call(arg=("title",), component="components.Card", children=None):
    return {"t": "call", "component": component, "args": {"title": {"p": list(arg)}}, "children": children}


def page_ir(*calls):
    return {"s": [""] * (len(calls) + 1), "d": list(calls)}


class Compiler:
    """Pages compile to ``page`` (or ``page[filename]``); the components folder to ``templates``. Records what it was asked."""

    def __init__(self, page, templates=()):
        self.page = page
        self.templates = list(templates)
        self.calls = []

    def __call__(self, markup, filename, display, *, layout=False, components=None, templates=None):
        self.calls.append((filename, components, templates))
        if templates is not None:
            return self.templates
        if "d" in self.page:
            return self.page
        return self.page.get(filename, page_ir())


PAGE = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    title: str = "t"
    rows: list = []

    def add(self):
        pass
"""


@pytest.fixture
def write_component(tmp_path):
    def write(rel: str, markup: str = "<div>{title}{children}</div>\n") -> Path:
        p = tmp_path / "components" / f"{rel}.vuka.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(markup)
        return p

    return write


def test_the_manifest_carries_the_templates(write_page, write_component, tmp_path):
    write_page("index", PAGE, "<components.Card title={title}>hi</components.Card>\n")
    write_component("card")
    c = Compiler(page_ir(card_call(children={"s": ["hi"], "d": []})), [CARD])
    app = load_app(tmp_path / "pages", c)
    assert app.manifest["templates"] == [CARD]
    json.dumps(app.manifest)
    comps = (tmp_path / "components").resolve()
    # the folder compiles once, and each page against it
    assert c.calls == [("", None, comps), ("index.vuka.html", comps, None)]


def test_without_components_the_manifest_is_as_before(write_page, tmp_path):
    write_page("index", PAGE)
    c = Compiler(page_ir())
    app = load_app(tmp_path / "pages", c)
    assert "templates" not in app.manifest
    assert c.calls == [("index.vuka.html", None, None)]


def test_the_ir_walk_reads_calls():
    tree = page_ir(
        card_call(("title",), children={"s": ["", ""], "d": [{"t": "send", "event": "add", "args": [["rows"]]}]})
    )
    assert list(_ir.events(tree)) == ["add"]
    assert list(_ir.paths(tree)) == [["title"], ["rows"]]
    # loop variables are the caller's scope inside a call too
    loop = {"s": ["", ""], "d": [{"t": "for", "over": ["rows"], "as": "r", "tree": page_ir(card_call(("r", "name")))}]}
    assert list(_ir.paths(loop)) == [["rows"]]


def test_a_call_argument_is_a_page_field(write_page, write_component, tmp_path):
    write_page("index", PAGE, "\n<components.Card title={titel}/>\n")
    write_component("card")
    with pytest.raises(
        VukaError, match=r"index.vuka.html:14: the markup reads titel, but titel isn't a field of Index"
    ):
        load_app(tmp_path / "pages", Compiler(page_ir(card_call(("titel",))), [CARD]))


def test_an_unknown_component_is_named_at_the_page_line(write_page, write_component, tmp_path):
    write_page("index", PAGE, "<main>\n  <components.Crad title={title}/>\n</main>\n")
    write_component("card")
    with pytest.raises(
        VukaError,
        match=r'pages/index.vuka.html:14: <components.Crad> names no component \(did you mean "components.Card"\?\)',
    ):
        load_app(tmp_path / "pages", Compiler(page_ir(card_call(component="components.Crad")), [CARD]))


def test_an_event_inside_a_component_is_the_pages(write_page, write_component, tmp_path):
    write_page("index", PAGE, "<components.List items={rows}/>\n")
    write_component("list", "<ul>{for it in items}<li><Button label={it}/></li>{end}</ul>\n")
    write_component("button", "<button\n  onClick={add}>{label}</button>\n")
    call = {"t": "call", "component": "components.List", "args": {"items": {"p": ["rows"]}}, "children": None}
    app = load_app(tmp_path / "pages", Compiler(page_ir(call), [LIST, BUTTON]))
    assert [t["name"] for t in app.manifest["templates"]] == ["components.List", "components.Button"]

    # the button's event, two calls down, isn't a method of the page
    bad = dict(BUTTON, ir={**BUTTON["ir"], "d": [{"t": "send", "event": "ad", "args": []}, BUTTON["ir"]["d"][1]]})
    write_component("button", "<button\n  onClick={ad}>{label}</button>\n")
    with pytest.raises(
        VukaError,
        match=r"components/button.vuka.html:2: the component components.Button binds the event ad, "
        r'and \S*pages/index.vuka.html renders it, but Index has no method ad \(did you mean "add"\?\)',
    ):
        load_app(tmp_path / "pages", Compiler(page_ir(call), [LIST, bad]))


def test_a_component_edit_recompiles_its_callers(write_page, write_component, tmp_path):
    index = write_page("index", PAGE, "<components.Card title={title}/>\n")
    other = write_page("other", PAGE.replace('"/"', '"/other"').replace("Index", "Other"))
    write_component("card")
    c = Compiler({"index.vuka.html": page_ir(card_call())}, [CARD])
    app = load_app(tmp_path / "pages", c)

    # nothing changed in components/: neither the folder nor a page compiles again
    c.calls.clear()
    load_app(tmp_path / "pages", c, previous=app, changed=[other])
    assert [f for f, _, t in c.calls] == ["other.vuka.html"]

    # the card's declaration changed: the folder compiles, and the page calling it
    card = write_component("card", "<section>{title}{children}</section>\n")
    c.templates = [dict(CARD, ir={**CARD["ir"], "s": ["<section>", "", "</section>"]})]
    c.calls.clear()
    new = load_app(tmp_path / "pages", c, previous=app, changed=[card])
    assert [(f, t is not None) for f, _, t in c.calls] == [("", True), ("index.vuka.html", False)]
    assert new.manifest["templates"][0]["ir"]["s"][0] == "<section>"
    assert index.resolve() in {p.path for p in new.pages}


def test_the_dev_loop_watches_components(write_page, write_component, tmp_path):
    pages = tmp_path / "pages"
    write_page("index", PAGE)
    card = write_component("ui/card").resolve()
    assert card in watched(pages, tmp_path)
    p = plan(Changes(modified=frozenset({card})), pages_dir=pages, main_file=None)
    assert p is not None and p.kind == "pages" and p.pages == {card}
