import json
import os

import pytest

from conftest import EXAMPLE, FIXTURES, fixture_compiler, stub_compiler
from vuka import VukaError
from vuka._app import load_app

GOLDEN = FIXTURES.parent / "golden" / "counter.manifest.json"


def test_example_manifest_golden():
    """The counter example's manifest, from checked-in IR (no Go binaries needed).

    VUKA_UPDATE_GOLDEN=1 rewrites the golden file.
    """
    app = load_app(EXAMPLE / "pages", fixture_compiler, "counter")
    got = json.dumps(app.manifest, indent=2, ensure_ascii=False) + "\n"
    if os.environ.get("VUKA_UPDATE_GOLDEN"):
        GOLDEN.write_text(got)
    assert got == GOLDEN.read_text()


def test_manifest_shape():
    m = load_app(EXAMPLE / "pages", fixture_compiler, "counter").manifest
    assert m["v"] == 0 and m["name"] == "counter"
    comps = {c["name"]: c for c in m["components"]}
    assert comps["Counter"]["state"] == {"count": {"kind": "int"}, "step": {"kind": "int", "url": "step"}}
    assert comps["Counter"]["events"] == ["add", "reset"]
    assert "key" not in comps["Counter"]
    assert comps["Feed"]["key"] == {"const": ""}
    assert comps["Feed"]["state"] == {"items": {"kind": "any"}}
    assert comps["Feed"]["events"] == ["post"]
    assert {r["path"]: r["component"] for r in m["routes"]} == {"/": "Counter", "/feed": "Feed"}


IR_ADD = {
    "s": ["<div><p>", "</p><button", ">+</button></div>"],
    "d": [
        {"t": "v", "p": ["count"], "esc": "text"},
        {"t": "send", "event": "ad", "on": "click", "args": [{"lit": 1}]},
    ],
}


def test_event_without_a_method(write_page, tmp_path):
    write_page(
        "index",
        """
        import vuka

        @vuka.live()
        class Index(vuka.Live):
            count: int = 0

            def add(self, n: int):
                self.count += n
        """,
        "<div>\n  <p>{count}</p>\n  <button onClick={ad(1)}>+</button>\n</div>\n",
    )
    with pytest.raises(VukaError) as e:
        load_app(tmp_path / "pages", stub_compiler(IR_ADD))
    # header: 9 lines + </script> + blank, markup from line 12
    assert str(e.value).endswith(
        'index.vuka.html:14: the markup binds the event ad, but Index has no method ad (did you mean "add"?)'
    )


def test_event_naming_a_lifecycle_method(write_page, tmp_path):
    write_page("index", "import vuka\n\n@vuka.live()\nclass Index(vuka.Live):\n    def mount(self):\n        pass\n")
    ir = {"s": ["<b", "></b>"], "d": [{"t": "send", "event": "mount", "on": "click"}]}
    with pytest.raises(VukaError, match="mount is a lifecycle method, never an event"):
        load_app(tmp_path / "pages", stub_compiler(ir))


def test_path_without_a_field(write_page, tmp_path):
    write_page(
        "index",
        "import vuka\n\n@vuka.live()\nclass Index(vuka.Live):\n    count: int = 0\n    items: list = []\n",
        "<div>\n  <p>{cont}</p>\n</div>\n",
    )
    ir = {
        "s": ["<div><p>", "</p>", "</div>"],
        "d": [
            {"t": "v", "p": ["cont"], "esc": "text"},
            {
                "t": "for",
                "over": ["items"],
                "as": "it",
                "key": None,
                "tree": {"s": ["<i>", "</i>"], "d": [{"t": "v", "p": ["it", "x"], "esc": "text"}]},
            },
        ],
    }
    with pytest.raises(VukaError) as e:
        load_app(tmp_path / "pages", stub_compiler(ir))
    assert str(e.value).endswith(
        'index.vuka.html:11: the markup reads cont, but cont isn\'t a field of Index (did you mean "count"?)'
    )
