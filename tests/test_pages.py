import traceback

import pytest

from conftest import stub_compiler
from vuka import VukaError
from vuka._app import load_app
from vuka._pages import folder_route, split
from vuka._worker import Worker

SOURCE = """\
<script lang="python">
import vuka

@vuka.live("/")
class Index(vuka.Live):
    count: int = 0
</script>

<div>
  <p>{count}</p>
</div>
"""


def test_split_keeps_lines():
    h = split(SOURCE, "index.vuka.html")
    code_lines = h.code.split("\n")
    src_lines = SOURCE.split("\n")
    # every line of Python sits on its own file line
    assert code_lines[1] == "import vuka" == src_lines[1]
    assert code_lines[4] == src_lines[4] == "class Index(vuka.Live):"
    assert h.first_line == 2 and h.end_line == 7
    # the markup: the header blanked, every line and column kept
    m_lines = h.markup.split("\n")
    assert len(m_lines) == len(src_lines)
    assert all(len(a) == len(b) for a, b in zip(m_lines, src_lines, strict=True))
    assert m_lines[:7] == [" " * len(line) for line in src_lines[:7]]
    assert m_lines[8:] == src_lines[8:]
    compile(h.code, "index.vuka.html", "exec")


def test_split_dedents_an_indented_header():
    src = '<script lang="python">\n    import vuka\n    x = 1\n</script>\n<p></p>\n'
    h = split(src, "p.vuka.html")
    assert h.code == "\nimport vuka\nx = 1\n"


@pytest.mark.parametrize(
    "source,want",
    [
        ("<div></div>", "index.vuka.html:1: a page starts with its component"),
        ('<p>hi</p>\n<script lang="python">x=1</script>', "a page starts with its component"),
        ("<script>\nx = 1\n</script>", "the first <script> has no lang"),
        ('<script lang="php">\n</script>', 'the first <script> has lang="php"'),
        ('\n\n<script lang="python">\nx = 1\n', 'index.vuka.html:3: <script lang="python"> is never closed'),
        (
            '<script lang="python">\nx=1\n</script>\n<p></p>\n<script lang="python">\n</script>',
            "index.vuka.html:5: a page has at most one",
        ),
    ],
)
def test_split_errors(source, want):
    with pytest.raises(VukaError, match=None) as e:
        split(source, "index.vuka.html")
    assert want in str(e.value)


def test_browser_script_in_markup_is_fine():
    src = '<script lang="python">\nx = 1\n</script>\n<div><script>console.log(1)</script></div>\n'
    assert "<script>console.log(1)</script>" in split(src, "p.vuka.html").markup


@pytest.mark.parametrize(
    "rel,route",
    [
        ("index.vuka.html", "/"),
        ("about.vuka.html", "/about"),
        ("rooms/view.vuka.html", "/rooms/view"),
        ("rooms/index.vuka.html", "/rooms"),
        ("a/b/c.vuka.html", "/a/b/c"),
    ],
)
def test_folder_route(rel, route):
    assert folder_route(rel) == route


def test_routes_explicit_wins(write_page, tmp_path):
    write_page(
        "rooms/view",
        """
        import vuka

        @vuka.live()
        class View(vuka.Live):
            pass
    """,
    )
    write_page(
        "rooms/other",
        """
        import vuka

        @vuka.live("/elsewhere/{room}")
        class Other(vuka.Live):
            room: vuka.Url[str] = ""
    """,
    )
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}))
    assert app.manifest["routes"] == [
        {"path": "/elsewhere/{room}", "component": "Other"},
        {"path": "/rooms/view", "component": "View"},
    ]


def test_traceback_points_into_the_page(write_page, tmp_path):
    page = write_page(
        "index",
        """
        import vuka

        @vuka.live()
        class Index(vuka.Live):
            count: int = 0

            def boom(self):
                self.count += 1
                raise ValueError("handler failed")
    """,
    )
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}))
    worker = Worker(app.components)
    with pytest.raises(ValueError) as e:
        worker.handle(
            "event", {"component": "Index", "session": "s", "state": {"count": 0}, "event": "boom", "args": []}
        )
    frames = traceback.extract_tb(e.value.__traceback__)
    last = frames[-1]
    assert last.filename == str(page.resolve())
    # line 1 is <script lang="python">, the header's first line is 2
    assert last.lineno == 10
    assert last.line == 'raise ValueError("handler failed")'
    assert page.read_text().split("\n")[last.lineno - 1].strip() == last.line


def test_syntax_error_points_into_the_page(write_page, tmp_path):
    page = write_page(
        "index",
        """
        import vuka

        x = (
    """,
    )
    with pytest.raises(SyntaxError) as e:
        load_app(tmp_path / "pages", stub_compiler({"s": [""], "d": []}))
    assert e.value.filename == str(page.resolve())
    assert e.value.lineno == 4


def test_startup_error_raised_in_header_has_file_line(write_page, tmp_path):
    write_page(
        "index",
        """
        import vuka

        @vuka.live()
        class Index(vuka.Live):
            room: vuka.State[str] = ""
    """,
    )
    with pytest.raises(VukaError) as e:
        load_app(tmp_path / "pages", stub_compiler({"s": [""], "d": []}))
    msg = str(e.value)
    assert "index.vuka.html:6:" in msg
    assert "milestone 2 engine support" in msg and "pending" in msg


def test_page_without_a_component(write_page, tmp_path):
    write_page("index", "x = 1\n")
    with pytest.raises(VukaError, match="declares no live component"):
        load_app(tmp_path / "pages", stub_compiler({"s": [""], "d": []}))


def test_one_component_per_page(write_page, tmp_path):
    write_page(
        "index",
        """
        import vuka

        @vuka.live()
        class A(vuka.Live):
            pass

        @vuka.live("/b")
        class B(vuka.Live):
            pass
    """,
    )
    with pytest.raises(VukaError, match="one live component per page"):
        load_app(tmp_path / "pages", stub_compiler({"s": [""], "d": []}))


def test_duplicate_route(write_page, tmp_path):
    write_page("index", "import vuka\n\n@vuka.live()\nclass A(vuka.Live):\n    pass\n")
    write_page("other", "import vuka\n\n@vuka.live('/')\nclass B(vuka.Live):\n    pass\n")
    with pytest.raises(VukaError, match="the route / is also"):
        load_app(tmp_path / "pages", stub_compiler({"s": [""], "d": []}))


def test_future_annotations_in_a_header(write_page, tmp_path):
    write_page(
        "index",
        """
        from __future__ import annotations

        import vuka

        @vuka.live()
        class Index(vuka.Live):
            count: int = 0
            room: vuka.Url[str] = "lobby"

            def add(self, n: int):
                self.count += n
    """,
    )
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}))
    spec = app.components["Index"]
    assert {n: f.manifest() for n, f in spec.fields.items()} == {
        "count": {"kind": "int"},
        "room": {"kind": "string", "url": "room"},
    }
    assert (
        Worker(app.components).handle(
            "event", {"component": "Index", "state": {"count": 1}, "event": "add", "args": ["2"]}
        )["state"]["count"]
        == 3
    )


def test_header_without_future_flags_of_the_sdk(write_page, tmp_path):
    # the SDK's own modules use `from __future__ import annotations`; a page
    # doesn't inherit it, so its annotations evaluate where they're written
    write_page(
        "index",
        """
        import vuka

        @vuka.live()
        class Index(vuka.Live):
            count: int = 0
    """,
    )
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<div></div>"], "d": []}))
    assert app.components["Index"].cls.__annotations__["count"] is int
