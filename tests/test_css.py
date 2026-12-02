"""The app's stylesheet: finding it, the ``vuka css`` command line, the
manifest's ``css`` and the dev loop's rebuilds (the CLI faked)."""

import io
import subprocess
import time
from pathlib import Path

import pytest

from conftest import EXAMPLE, fixture_compiler
from vuka import VukaError
from vuka._app import load_app
from vuka._css import OUTPUT, Stylesheet, find
from vuka._dev import Console, DevLoop
from vuka._watch import Changes, Plan, Watcher, plan

HEADER = """
import vuka


@vuka.live("/")
class Index(vuka.Live):
    n: int = 0
"""


class FakeCLI:
    """``vuka css`` as subprocess.run sees it: writes the output, or fails."""

    def __init__(self, fail: str = ""):
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, args, cwd, **kw):
        self.calls.append(args)
        if self.fail:
            return subprocess.CompletedProcess(args, 1, "", self.fail)
        out = Path(args[args.index("-o") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(Path(args[-1]).read_text())
        return subprocess.CompletedProcess(args, 0, "", "")


def test_find_follows_the_go_convention(tmp_path):
    assert find(tmp_path) is None
    (tmp_path / "styles").mkdir()
    (tmp_path / "styles" / "app.css").write_text("p{}")
    assert find(tmp_path) == (tmp_path / "styles" / "app.css").resolve()
    (tmp_path / "app.css").write_text("p{}")
    assert find(tmp_path) == (tmp_path / "app.css").resolve()


def test_args(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "app.css").write_text('@import "tailwindcss";\n')
    (tmp_path / "env").mkdir()
    (tmp_path / "env" / "pyvenv.cfg").write_text("")
    (tmp_path / ".git").mkdir()
    (tmp_path / "lib").mkdir()
    css = Stylesheet.of(tmp_path, tmp_path / "pages", "/bin/vuka")
    assert css is not None and css.output == tmp_path.resolve() / OUTPUT
    args = css.args()
    assert args[:4] == ["/bin/vuka", "css", "-o", str(css.output)]
    assert args[-1] == str((tmp_path / "app.css").resolve())
    pairs = list(zip(args[4:-1:2], args[5:-1:2], strict=True))
    assert ("-source", f"{(tmp_path / 'pages').resolve().as_posix()}/**/*.vuka.html") in pairs
    assert ("-source", "**/*.py") in pairs
    assert {v for k, v in pairs if k == "-not"} == {".git", "env"}  # hidden, a virtualenv; lib/ is scanned
    assert not any("layouts" in v for _, v in pairs)  # no layouts folder: no source for it
    assert "-minify" not in args
    (tmp_path / "layouts").mkdir()
    minified = Stylesheet.of(tmp_path, tmp_path / "pages", "/bin/vuka", minify=True).args()
    assert "-minify" in minified and any(a.endswith("layouts/**/*.vuka.html") for a in minified)


def test_inputs(tmp_path):
    (tmp_path / "app.css").write_text("p{}")
    (tmp_path / "theme.css").write_text("p{}")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "x.css").write_text("p{}")
    css = Stylesheet.of(tmp_path, tmp_path / "pages", "vuka")
    assert css.inputs() == sorted([(tmp_path / "app.css").resolve(), (tmp_path / "theme.css").resolve()])

    styled = tmp_path / "styled"
    (styled / "styles" / "parts").mkdir(parents=True)
    (styled / "styles" / "app.css").write_text("p{}")
    (styled / "styles" / "parts" / "btn.css").write_text("p{}")
    css = Stylesheet.of(styled, styled / "pages", "vuka")
    assert [p.name for p in css.inputs()] == ["app.css", "btn.css"]


def test_build(tmp_path):
    (tmp_path / "app.css").write_text(".a{}")
    cli = FakeCLI()
    css = Stylesheet.of(tmp_path, tmp_path / "pages", "vuka", run=cli)
    css.build()
    assert css.output.read_text() == ".a{}" and len(cli.calls) == 1


def test_build_error_says_what_the_cli_said(tmp_path):
    (tmp_path / "app.css").write_text('@import "tailwindcss";')
    css = Stylesheet.of(
        tmp_path, tmp_path / "pages", "vuka", run=FakeCLI("vuka: Tailwind isn't installed: brew install tailwindcss\n")
    )
    with pytest.raises(VukaError, match=r"app\.css: Tailwind isn't installed: brew install tailwindcss$"):
        css.build()
    css.run = FakeCLI('vuka: unknown command "css"\n')
    with pytest.raises(VukaError, match="a vuka with the `css` command"):
        css.build()


def test_manifest_css_only_when_given(tmp_path):
    plain = load_app(EXAMPLE / "pages", fixture_compiler, "counter").manifest
    assert "css" not in plain
    out = tmp_path / ".vuka" / "css" / "app.css"
    m = load_app(EXAMPLE / "pages", fixture_compiler, "counter", css=out).manifest
    assert m["css"] == str(out)
    del m["css"]
    assert m == plain


def test_plan_css():
    sheet, page = Path("/app/app.css").resolve(), Path("/app/pages/index.vuka.html").resolve()
    pages_dir = Path("/app/pages")
    assert plan(Changes(modified=frozenset({sheet})), pages_dir=pages_dir, main_file=None, css=[sheet]) == Plan(
        "css", files=[sheet]
    )
    p = plan(Changes(modified=frozenset({sheet, page})), pages_dir=pages_dir, main_file=None, css=[sheet])
    assert p.kind == "pages" and p.pages == {page} and p.files == sorted([sheet, page])
    # without the stylesheet named, a .css file is a module change as any other file
    assert plan(Changes(modified=frozenset({sheet})), pages_dir=pages_dir, main_file=None).kind == "modules"


def _loop(tmp_path, cli):
    out, err = io.StringIO(), io.StringIO()
    css = Stylesheet.of(tmp_path, tmp_path / "pages", "vuka", run=cli)
    loop = DevLoop(
        tmp_path / "pages", tmp_path, lambda *a: {"s": [""], "d": []}, "app", css=css, console=Console(out, err)
    )
    return loop, css, err


def test_dev_loop_rebuilds_the_stylesheet(tmp_path, write_page):
    page = write_page("index", HEADER)
    (tmp_path / "app.css").write_text(".a{}")
    cli = FakeCLI()
    loop, css, err = _loop(tmp_path, cli)
    assert loop.build_css() and css.output.read_text() == ".a{}"
    app = load_app(tmp_path / "pages", lambda *a: {"s": [""], "d": []}, "app", css=css.output)
    assert app.manifest["css"] == str(css.output)

    # the stylesheet alone: built again, the app as it is (no engine restart)
    (tmp_path / "app.css").write_text(".b{}")
    r = loop.rebuild(app, Plan("css", files=[css.sheet]))
    assert r.app is app and not r.engine and css.output.read_text() == ".b{}"

    # a page: the app rebuilds, the stylesheet with it, the manifest keeps css
    write_page("index", HEADER.replace("n: int = 0", "n: int = 1"))
    r = loop.rebuild(app, Plan("pages", frozenset({page}), [page]))
    assert r.app is not None and r.app.manifest["css"] == str(css.output) and len(cli.calls) == 3
    assert err.getvalue() == ""


def test_dev_loop_stylesheet_error_keeps_the_last(tmp_path, write_page):
    write_page("index", HEADER)
    (tmp_path / "app.css").write_text(".a{}")
    loop, css, err = _loop(tmp_path, FakeCLI())
    loop.build_css()
    app = load_app(tmp_path / "pages", lambda *a: {"s": [""], "d": []}, "app", css=css.output)
    css.run = FakeCLI("vuka: tailwindcss: exit status 1\nCssSyntaxError: app.css:1:1: Unknown word\n")
    r = loop.rebuild(app, Plan("css", files=[css.sheet]))
    assert r.app is None and css.output.read_text() == ".a{}"
    assert "app.css: tailwindcss: exit status 1" in err.getvalue() and "Unknown word" in err.getvalue()


def test_dev_loop_watches_the_stylesheet(tmp_path, write_page):
    write_page("index", HEADER)
    sheet = tmp_path / "app.css"
    sheet.write_text(".a{}")
    cli = FakeCLI()
    loop, css, _ = _loop(tmp_path, cli)
    t = [0.0]
    loop.watcher = Watcher(loop.watcher.files, clock=lambda: t[0], quiet=0.1)
    app = load_app(tmp_path / "pages", lambda *a: {"s": [""], "d": []}, "app", css=css.output)
    assert loop.poll(app) is None
    sheet.write_text(".changed{}")  # another size: seen whatever the clock's resolution
    assert loop.poll(app) is None  # not calm yet
    t[0] = 1.0
    r = loop.poll(app)
    assert r is not None and r.plan.kind == "css" and r.app is app
    assert css.output.read_text() == ".changed{}"
    # a new file beside it is an input too
    (tmp_path / "theme.css").write_text(".t{}")
    time.sleep(0.01)
    loop.poll(app)
    t[0] = 2.0
    r = loop.poll(app)
    assert r is not None and r.plan.kind == "css"
