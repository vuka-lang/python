"""vuka.testing's HTML helpers and live-socket messages, without the binaries."""

import pytest

from conftest import EXAMPLE
from vuka import _markup
from vuka.testing import Page, event_message, join_message, message_html, navigate_message

DOC = (
    '<!DOCTYPE html><html><head><title>t &amp; co</title><script>var x = "<p>";</script></head><body>'
    '<main data-vk-id="c1" class="counter big" id="m"><h1>Counter</h1><p class="count">0</p>'
    '<input name="q" value="a"><br/><button class="one" data-vk-on-click="c1:add">+1</button>'
    '<ul><li data-k="1">a</li><li data-k="2">b &lt;c&gt;</li></ul></main>'
    '<footer><p class="count">x</p></footer></body></html>'
)


def test_elements_spans():
    els = _markup.elements(DOC)
    main = next(e for e in els if e.tag == "main")
    assert main.html.startswith('<main data-vk-id="c1"') and main.html.endswith("</main>")
    assert main.inner_html.startswith("<h1>Counter</h1>")
    inp = next(e for e in els if e.tag == "input")
    assert inp.html == '<input name="q" value="a">' and inp.inner_html == ""
    br = next(e for e in els if e.tag == "br")
    assert br.html == "<br/>"


def test_text():
    page = Page("/", 200, {}, DOC)
    assert page.text == "Counter 0 +1 a b <c> x"  # no title, no script
    assert page.find("li[data-k=2]").text == "b <c>"
    assert "b <c>" in page and "data-k" in page and "nope" not in page


@pytest.mark.parametrize(
    ("selector", "want"),
    [
        ("p.count", ["0", "x"]),
        ("main p.count", ["0"]),
        ("body .count", ["0", "x"]),
        ("#m h1", ["Counter"]),
        ("main.counter.big h1", ["Counter"]),
        ("main.counter.small h1", []),
        ("[data-vk-on-click]", ["+1"]),
        ('[data-vk-on-click="c1:add"]', ["+1"]),
        ("[data-vk-on-click='c1:add']", ["+1"]),
        ("[data-vk-on-click=c1:reset]", []),
        ("li", ["a", "b <c>"]),
        ("ul *", ["a", "b <c>"]),
        ("footer p", ["x"]),
    ],
)
def test_select(selector, want):
    assert [e.text for e in _markup.select(DOC, selector)] == want


def test_element_attrs():
    page = Page("/", 200, {}, DOC)
    inp = page.find("input")
    assert inp.attr("name") == "q" and inp.attr("value") == "a" and inp.attr("x") is None
    assert page.find("main").classes == ["counter", "big"]
    assert page.find("nothing") is None


@pytest.mark.parametrize("selector", ["a > b", "a, b", "a + b", "", "p:first-child"])
def test_select_unsupported(selector):
    with pytest.raises(ValueError):
        _markup.select(DOC, selector)


def test_apply_updates():
    doc = '<body><main data-vk-id="c1"><p>0</p><div data-vk-id="c2"><b>x</b></div></main><p>after</p></body>'
    out = _markup.apply_updates(doc, [{"id": "c2", "html": '<div data-vk-id="c2"><b>y</b></div>'}])
    assert out == '<body><main data-vk-id="c1"><p>0</p><div data-vk-id="c2"><b>y</b></div></main><p>after</p></body>'
    out = _markup.apply_updates(out, [{"id": "c1", "html": '<main data-vk-id="c1"><p>1</p></main>'}])
    assert out == '<body><main data-vk-id="c1"><p>1</p></main><p>after</p></body>'
    with pytest.raises(ValueError, match="c9"):
        _markup.apply_updates(out, [{"id": "c9", "html": ""}])
    with pytest.raises(TypeError):
        _markup.apply_updates(out, [{"id": "c1"}])


def test_apply_updates_multiline():
    doc = '<main data-vk-id="c1">\n  <ul>\n    <li>a</li>\n  </ul>\n</main>\n<p>tail</p>'
    out = _markup.apply_updates(doc, [{"id": "c1", "html": '<main data-vk-id="c1"><ul></ul></main>'}])
    assert out == '<main data-vk-id="c1"><ul></ul></main>\n<p>tail</p>'


def test_messages():
    assert join_message() == {"type": "join", "ref": 1}
    assert event_message(2, "c1:add", args=[1]) == {
        "type": "event",
        "ref": 2,
        "target": "c1:add",
        "event": "click",
        "args": [1],
    }
    assert event_message(3, "c1:post", "submit", form={"text": "hi", "tags": ["a", 2]})["form"] == {
        "text": ["hi"],
        "tags": ["a", "2"],
    }
    assert navigate_message(4, "/?step=10") == {"type": "navigate", "ref": 4, "url": "/?step=10", "patch": True}
    assert message_html({"updates": [{"id": "c1", "html": "<a>"}, {"id": "c2", "html": "<b>"}]}) == "<a><b>"


def test_start_without_pages(tmp_path):
    import vuka
    import vuka.testing

    with pytest.raises(vuka.VukaError, match="no such folder"):
        vuka.testing.start(tmp_path / "missing")


def test_without_binaries(monkeypatch):
    import vuka
    import vuka.testing
    from vuka import _run

    def missing(env, given, what):
        raise vuka.VukaError(f"{what} not found")

    monkeypatch.setattr(_run, "_binary", missing)
    assert not vuka.testing.available()
    mark = vuka.testing.requires_engine
    assert mark.args == (True,) and "vuka-engine not found" in mark.kwargs["reason"]
    with pytest.raises(vuka.VukaError, match="vuka-engine not found"):
        vuka.testing.start(EXAMPLE)


def test_join_without_websockets(monkeypatch):
    import sys

    import vuka
    import vuka.testing

    monkeypatch.setitem(sys.modules, "websockets.sync.client", None)
    with pytest.raises(vuka.VukaError, match=r"pip install 'vuka\[testing\]'"):
        vuka.testing.LivePage(None, "/")
