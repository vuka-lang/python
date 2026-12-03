"""Expressions and attributes in the IR, and vuka.Html (vuka-lang/vuka#637, #638).

The compiler emits expressions (an "expr" node, an "attr" node, a "style"
node, {"op", "args"} operands and conditions, a cat's {"if"} parts); the
startup checks walk them for the fields they read. Markup written as is
(innerHTML, a v node with "esc": "html") must read a vuka.Html field.
"""

import pytest

import vuka
from vuka import VukaError
from vuka._ir import check, paths
from vuka._live import dump_value, load_value


def spec_of(cls):
    return cls.__vuka__


@vuka.live("/", key="")
class Page(vuka.Live):
    busy: bool = False
    n: int = 0
    items: list = []
    tone: str = ""
    w: str = ""
    body: vuka.Html = vuka.Html("")
    title: str = ""

    def add(self, n: int, flag: bool):
        self.n += n


def x(*p):
    return {"p": list(p)}


def op(name, *args):
    return {"op": name, "args": list(args)}


def tree(*d):
    return {"s": [""] * (len(d) + 1), "d": list(d)}


def test_html_is_a_marked_str():
    h = vuka.Html("<b>x</b>")
    assert isinstance(h, str) and h == "<b>x</b>"
    assert repr(h) == "vuka.Html('<b>x</b>')"
    assert "Html" in vuka.__all__


def test_html_field_is_kind_html():
    f = spec_of(Page).fields["body"]
    assert f.manifest() == {"kind": "html"}
    assert dump_value("Page", f, vuka.Html("<i>")) == "<i>"
    assert type(dump_value("Page", f, vuka.Html("<i>"))) is str
    assert dump_value("Page", f, "<plain str>") == "<plain str>"
    with pytest.raises(vuka.UserError, match="Page.body is a html field, but holds int 1"):
        dump_value("Page", f, 1)
    v = load_value("html", "<b>")
    assert isinstance(v, vuka.Html) and v == "<b>"
    assert spec_of(Page).new({"body": "<p>x</p>"}, "event").body == vuka.Html("<p>x</p>")


def test_html_field_binds_from_no_url():
    with pytest.raises(VukaError, match="a vuka.Html field is markup the app sets; it binds from no URL"):

        @vuka.live("/x")
        class Bad(vuka.Live):
            body: vuka.Url[vuka.Html] = vuka.Html("")


def test_paths_walk_expressions():
    t = tree(
        {"t": "expr", "x": op("+", x("n"), {"lit": 1}), "esc": "text"},
        {"t": "attr", "name": "disabled", "x": op("||", x("busy"), op("==", op("len", x("items")), {"lit": 0}))},
        {"t": "style", "style": {"lit": "color: red"}, "props": [{"name": "--w", "x": x("w")}]},
        {"t": "cat", "parts": [{"lit": "row "}, x("tone"), {"lit": "on", "if": op("!", x("busy"))}], "classes": True},
        {"t": "if", "c": op("&&", op(">", x("n"), {"lit": 0}), op("!", x("busy"))), "then": tree(), "else": None},
        {"t": "send", "event": "add", "on": "click", "args": [op("-", x("n"), {"lit": 1}), op("!", x("busy"))]},
        {
            "t": "for",
            "over": ["items"],
            "as": "it",
            "key": None,
            "tree": tree({"t": "expr", "x": op("+", x("it", "q"), x("n")), "esc": "text"}),
        },
    )
    assert sorted({".".join(p) for p in paths(t)}) == ["busy", "items", "n", "tone", "w"]
    check(spec_of(Page), t, "pages/index.vuka.html", "")


@pytest.mark.parametrize(
    "node, markup, want",
    [
        (
            {"t": "expr", "x": op("+", x("count"), {"lit": 1}), "esc": "text"},
            "<p>\n  {count + 1}</p>",
            r"pages/index.vuka.html:2: the markup reads count, but count isn't a field of Page",
        ),
        (
            {"t": "attr", "name": "disabled", "x": op("!", x("bsy"))},
            "<button disabled={!bsy}>",
            r"reads bsy, but bsy isn.t a field of Page \(did you mean \"busy\"\?\)",
        ),
        (
            {"t": "style", "style": None, "props": [{"name": "--w", "x": x("width")}]},
            "<p style:--w={width}>",
            "reads width, but width isn't a field",
        ),
        (
            {"t": "cat", "parts": [{"lit": "on", "if": x("active")}], "classes": True},
            '<p class="a" class:on={active}>',
            "reads active, but active isn't a field",
        ),
        (
            {"t": "if", "c": op("<", op("len", x("rows")), {"lit": 2}), "then": tree(), "else": None},
            "if len(rows) < 2 {",
            "reads rows, but rows isn't a field",
        ),
        (
            {"t": "send", "event": "add", "on": "click", "args": [op("neg", x("m")), {"lit": True}]},
            "<b onClick={add(-m, true)}>",
            "reads m, but m isn't a field",
        ),
    ],
)
def test_check_walks_expressions(node, markup, want):
    with pytest.raises(VukaError, match=want):
        check(spec_of(Page), tree(node), "pages/index.vuka.html", markup)


def test_inner_html_needs_an_html_field():
    check(spec_of(Page), tree({"t": "v", "p": ["body"], "esc": "html"}), "p.vuka.html", "")
    markup = "<article>\n<h1>{title}</h1>\n<div innerHTML={title}></div>"
    with pytest.raises(
        VukaError,
        match=r"p.vuka.html:3: innerHTML=\{title\} writes markup as is, so title must be a vuka.Html field "
        r"\(title: vuka.Html\), the app's mark that it trusts the markup; title is a string field",
    ):
        check(spec_of(Page), tree({"t": "v", "p": ["title"], "esc": "html"}), "p.vuka.html", markup)
