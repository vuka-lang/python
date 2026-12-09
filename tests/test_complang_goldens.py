"""The Go embed's component-language goldens, on a Python page (vuka/embed
complang_test.go): the same markup, through the real compiler and engine,
renders the same bytes.

``goldens/complang/*.json`` are copies of vuka's
``transpile/testdata/complang`` files (vuka-lang/vuka#829): each case is a
page's markup and the ``<main>`` a Go page renders from it. The page here is
the embed test's ``FtPage``, its fields under their wire names (a Go field
without a ``json`` tag is sent under its own name), its ``Open`` method a
``@vuka.computed`` one. Cases with components are Go structs and stay the
Go suites'; the ones here are a page's markup alone.
"""

import json
import re
from pathlib import Path

import pytest

import vuka
import vuka.testing

pytestmark = vuka.testing.requires_engine

GOLDENS = Path(__file__).parent / "goldens" / "complang"

# The embed test's FtPage, as a Python page.
HEADER = """<script lang="python">
import vuka


def order(id, ref, seq, tags=None):
    return {"ID": id, "Ref": ref, "Seq": seq, "Tags": tags}


def cat(name, *kids):
    return {"Name": name, "Kids": list(kids) or None}


@vuka.live("/c{i}")
class FtPage{i}(vuka.Live):
    Email: str = "a@b.c"
    Busy: bool = False
    ID: str = "p1"
    Target: str = "x"
    Empty: str = ""
    Items: list = []
    Count: int = 3
    Note: vuka.Html = vuka.Html("<b>hi</b>")
    Orders: list = [order(7, "A-1", 70, ["x", "y"]), order(9, "B-2", 90)]
    Cats: list = [cat("a", cat("b", cat("c")), cat("d")), cat("e")]
    Tasks: list = [{"Title": "a"}, {"Title": "b"}, {"Title": "c"}]
    Groups: list = [[{"Title": "g"}, {"Title": "h"}]]
    Board: dict = {"Todo": [order(5, "T-1", 0)]}

    @vuka.computed
    def Open(self):
        return self.Tasks[:2]
</script>
"""

_MAIN = re.compile(r"(?s)<main[^>]*>(.*)</main>")


#: Cases a host without Go types can't compile yet: the compiler writes a
#: count loop (keyed by the number) only over a path whose Go type it knows,
#: and a Python page's fields reach it untyped (vuka ir -state takes names).
UNTYPED = {
    "range over a method's result",
    "a keyed range over an int field",
    "a keyed range over a list's index",
    "a keyed range over a nested list's index",
}


def cases(*files):
    out = []
    for f in files:
        for c in json.loads((GOLDENS / f).read_text()):
            if c["components"] or c.get("goOnly") or c["err"] or c["name"] in UNTYPED:
                continue
            out.append(c)
    return out


CASES = cases("rangeint.json", "keys.json", "recursion.json")


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    root = tmp_path_factory.mktemp("complang")
    (root / "pages").mkdir()
    for i, c in enumerate(CASES):
        (root / "pages" / f"c{i}.vuka.html").write_text(HEADER.replace("{i}", str(i)) + "<main>\n" + c["page"] + "\n</main>\n")
    with vuka.testing.start(root, name="complang") as a:
        yield a


@pytest.mark.parametrize("i", range(len(CASES)), ids=[c["name"] for c in CASES])
def test_a_page_renders_as_go(app, i):
    page = app.get(f"/c{i}")
    assert page.status == 200, page.html
    m = _MAIN.search(page.html)
    assert m, page.html
    assert m.group(1).strip() == CASES[i]["want"]
