"""The startup check reads any IR node by its shape: a kit component's
callback props and slots are checked as a send's events and a value's
paths are, with nothing in the SDK about the kit."""

import pytest
from conftest import stub_compiler

from vuka._app import load_app
from vuka._errors import VukaError

HEADER = """
import vuka

@vuka.live()
class Index(vuka.Live):
    editing: bool = False
    rows: list = []

    def close(self):
        self.editing = False
"""

KIT = {
    "s": ["<main>", "</main>"],
    "d": [
        {
            "t": "kit",
            "component": "ui.Modal",
            "props": {"open": {"p": ["editing"]}, "onClose": {"event": "close"}},
            "children": {
                "s": ["", ""],
                "d": [
                    {
                        "t": "kit",
                        "component": "ui.Table",
                        "props": {
                            "rows": {"p": ["rows"]},
                            "columns": {
                                "items": [
                                    {
                                        "props": {"header": {"lit": "A"}},
                                        "let": "r",
                                        "tree": {"s": ["", ""], "d": [{"t": "v", "p": ["r", "a"], "esc": "text"}]},
                                    }
                                ]
                            },
                        },
                    }
                ],
            },
        }
    ],
}


def test_kit_nodes_check_and_cap(write_page, tmp_path):
    write_page("index", HEADER, "<main>\n  <ui.Modal open={editing} onClose={close}></ui.Modal>\n</main>\n")
    app = load_app(tmp_path / "pages", stub_compiler(KIT))
    assert "kit" in app.caps()


def test_kit_callback_without_a_method(write_page, tmp_path):
    write_page("index", HEADER, "<main>\n  <ui.Modal open={editing} onClose={clsoe}></ui.Modal>\n</main>\n")
    ir = {**KIT, "d": [{**KIT["d"][0], "props": {"onClose": {"event": "clsoe"}}}]}
    with pytest.raises(VukaError) as e:
        load_app(tmp_path / "pages", stub_compiler(ir))
    assert str(e.value).endswith(
        'index.vuka.html:14: the markup binds the event clsoe, but Index has no method clsoe (did you mean "close"?)'
    )


def test_kit_prop_without_a_field(write_page, tmp_path):
    write_page("index", HEADER, "<main>\n  <ui.Modal open={editng}></ui.Modal>\n</main>\n")
    ir = {**KIT, "d": [{**KIT["d"][0], "props": {"open": {"p": ["editng"]}}}]}
    with pytest.raises(VukaError, match="the markup reads editng, but editng isn't a field of Index"):
        load_app(tmp_path / "pages", stub_compiler(ir))


def test_no_kit_no_cap(write_page, tmp_path):
    write_page("index", HEADER)
    assert "kit" not in load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []})).caps()
