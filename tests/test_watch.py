"""The dev loop's watcher and rebuild decision, on a fake clock and file system."""

import io
import sys
import textwrap
from pathlib import Path

import pytest

from conftest import stub_compiler
from vuka._app import load_app
from vuka._dev import Console, DevLoop, dev_requested, same_manifest
from vuka._watch import Changes, Plan, Watcher, diff, plan, project_modules

P = Path("/app/pages")
MAIN = Path("/app/app.py")


class FakeFS:
    """Files as {path: (mtime, size)}; the watcher lists and stats them."""

    def __init__(self, files):
        self.files = dict(files)
        self.listed = None  # what files() lists; default every file

    def list(self):
        return list(self.files) if self.listed is None else self.listed

    def stat(self, p):
        return self.files.get(p)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def watcher(fs, clock, quiet=0.1):
    return Watcher(fs.list, clock=clock, stat=fs.stat, quiet=quiet)


# -- diff -------------------------------------------------------------------


def test_diff_added_removed_modified():
    a, b, c = Path("/a"), Path("/b"), Path("/c")
    old = {a: (1, 1), b: (1, 1)}
    new = {a: (2, 1), c: (1, 1)}
    ch = diff(old, new, gone=lambda p: True)
    assert ch == Changes(added=frozenset({c}), removed=frozenset({b}), modified=frozenset({a}))


def test_diff_dropped_from_the_watched_set_isnt_removed():
    # a module no longer imported leaves the set, but its file is still there
    b = Path("/b.py")
    assert not diff({b: (1, 1)}, {}, gone=lambda p: False)


def test_diff_size_alone_is_a_change():
    a = Path("/a")
    assert diff({a: (1, 1)}, {a: (1, 2)}, gone=lambda p: True).modified == {a}


# -- the watcher --------------------------------------------------------------


def test_no_change_is_quiet():
    fs, clock = FakeFS({P / "index.vuka.html": (1, 10)}), Clock()
    w = watcher(fs, clock)
    for _ in range(5):
        clock.t += 0.25
        assert w.poll() is None


def test_a_change_waits_for_calm():
    page = P / "index.vuka.html"
    fs, clock = FakeFS({page: (1, 10)}), Clock()
    w = watcher(fs, clock, quiet=0.1)
    fs.files[page] = (2, 10)
    assert w.poll() is None  # just seen: not calm yet
    clock.t += 0.05
    assert w.poll() is None
    clock.t += 0.06
    assert w.poll() == Changes(modified=frozenset({page}))
    clock.t += 1
    assert w.poll() is None  # reported once


def test_writes_in_a_burst_are_one_batch():
    a, b = P / "a.vuka.html", P / "b.vuka.html"
    fs, clock = FakeFS({a: (1, 1), b: (1, 1)}), Clock()
    w = watcher(fs, clock, quiet=0.1)
    fs.files[a] = (2, 1)
    assert w.poll() is None
    clock.t += 0.05
    fs.files[b] = (2, 1)
    assert w.poll() is None
    clock.t += 0.05
    fs.files[a] = (3, 1)  # the burst goes on: the calm starts again
    assert w.poll() is None
    clock.t += 0.2
    assert w.poll() == Changes(modified=frozenset({a, b}))


def test_new_and_deleted_files():
    a, new = P / "a.vuka.html", P / "new.vuka.html"
    fs, clock = FakeFS({a: (1, 1)}), Clock()
    w = watcher(fs, clock, quiet=0)
    fs.files[new] = (1, 1)
    del fs.files[a]
    assert w.poll() == Changes(added=frozenset({new}), removed=frozenset({a}))


# -- the plan -------------------------------------------------------------------


def test_plan_page_edit_add_remove():
    edit, add, gone = P / "index.vuka.html", P / "rooms" / "view.vuka.html", P / "old.vuka.html"
    p = plan(
        Changes(added=frozenset({add}), removed=frozenset({gone}), modified=frozenset({edit})),
        pages_dir=P,
        main_file=MAIN,
    )
    assert p.kind == "pages" and p.pages == {edit, add, gone}


def test_plan_module_edit_reimports():
    mod = Path("/app/helpers.py")
    p = plan(Changes(modified=frozenset({mod, P / "index.vuka.html"})), pages_dir=P, main_file=MAIN)
    assert p.kind == "modules" and p.files == [P / "index.vuka.html", mod]


def test_plan_module_deleted_reimports():
    mod = Path("/app/helpers.py")
    assert plan(Changes(removed=frozenset({mod})), pages_dir=P, main_file=MAIN).kind == "modules"


def test_plan_newly_imported_module_is_no_change():
    assert plan(Changes(added=frozenset({Path("/app/helpers.py")})), pages_dir=P, main_file=MAIN) is None


def test_plan_script_edit_restarts():
    p = plan(Changes(modified=frozenset({MAIN, Path("/app/helpers.py")})), pages_dir=P, main_file=MAIN)
    assert p.kind == "restart"


def test_plan_html_outside_pages_is_a_module_path_not_a_page():
    # only pages/**/*.vuka.html are pages; nothing else in the set is html
    p = plan(Changes(modified=frozenset({Path("/app/other/x.vuka.html")})), pages_dir=P, main_file=MAIN)
    assert p.kind == "modules"


# -- what is watched ------------------------------------------------------------


def test_project_modules(tmp_path, monkeypatch):
    (tmp_path / "helpers_mod_a.py").write_text("X = 1\n")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "venv_mod_a.py").write_text("")
    (tmp_path / "site-packages").mkdir()
    (tmp_path / "site-packages" / "sp_mod_a.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.syspath_prepend(str(tmp_path / ".venv" / "lib"))
    monkeypatch.syspath_prepend(str(tmp_path / "site-packages"))
    import helpers_mod_a  # noqa: F401
    import sp_mod_a  # noqa: F401
    import venv_mod_a  # noqa: F401

    try:
        mods = project_modules(tmp_path)
        assert mods.get("helpers_mod_a") == (tmp_path / "helpers_mod_a.py").resolve()
        assert "venv_mod_a" not in mods and "sp_mod_a" not in mods
        assert not any(n == "vuka" or n.startswith("vuka.") for n in mods)
    finally:
        for n in ("helpers_mod_a", "sp_mod_a", "venv_mod_a"):
            sys.modules.pop(n, None)


def test_dev_requested():
    assert dev_requested(["--dev"]) and dev_requested(["x", "--dev"])
    assert not dev_requested([]) and not dev_requested(["--devel"])


# -- rebuilding ------------------------------------------------------------------


def _ir(markup, filename, display):
    """IR naming the events the markup binds (onClick={name}), so markup edits change the manifest."""
    import re

    d = [{"t": "send", "event": e, "args": []} for e in re.findall(r"onClick=\{(\w+)\}", markup)]
    return {"s": [""] * (len(d) + 1), "d": d}


HEADER = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    n: int = 0

    def add(self):
        self.n += {step}
"""


def _loop(tmp_path, compile_ir=_ir):
    out, err = io.StringIO(), io.StringIO()
    clock = Clock()
    loop = DevLoop(
        tmp_path / "pages",
        tmp_path,
        compile_ir,
        "app",
        main_file=tmp_path / "app.py",
        clock=clock,
        console=Console(out, err),
    )
    return loop, out, err


def test_rebuild_handler_change_keeps_the_engine(tmp_path, write_page):
    page = write_page("index", HEADER.format(step=1), "<button onClick={add}></button>\n")
    loop, out, err = _loop(tmp_path)
    app = load_app(tmp_path / "pages", _ir)
    write_page("index", HEADER.format(step=5), "<button onClick={add}></button>\n")
    r = loop.rebuild(app, Plan("pages", frozenset({page}), [page]))
    assert r.app is not None and not r.engine and not r.restart
    assert same_manifest(app.manifest, r.app.manifest)
    inst = r.app.components["Index"].new({"n": 0}, "event")
    inst.add()
    assert inst.n == 5  # the new class
    assert err.getvalue() == ""


def test_rebuild_markup_change_restarts_the_engine(tmp_path, write_page):
    page = write_page("index", HEADER.format(step=1), "<button onClick={add}></button>\n")
    loop, _, _ = _loop(tmp_path)
    app = load_app(tmp_path / "pages", _ir)
    write_page("index", HEADER.format(step=1), "<p></p>\n")
    r = loop.rebuild(app, Plan("pages", frozenset({page}), [page]))
    assert r.app is not None and r.engine


def test_rebuild_only_recompiles_changed_pages(tmp_path, write_page):
    a = write_page("index", HEADER.format(step=1))
    write_page("other", HEADER.format(step=1).replace('"/"', '"/other"').replace("Index", "Other"))
    compiled = []

    def counting(markup, filename, display):
        compiled.append(filename)
        return _ir(markup, filename, display)

    app = load_app(tmp_path / "pages", counting)
    compiled.clear()
    loop, _, _ = _loop(tmp_path, counting)
    r = loop.rebuild(app, Plan("pages", frozenset({a}), [a]))
    assert r.app is not None and compiled == ["index.vuka.html"]
    assert r.app.pages[1] is app.pages[1]  # kept as it was


def test_rebuild_error_keeps_the_last_build(tmp_path, write_page):
    page = write_page("index", HEADER.format(step=1), "<button onClick={add}></button>\n")
    loop, out, err = _loop(tmp_path)
    app = load_app(tmp_path / "pages", _ir)
    write_page("index", HEADER.format(step=1), "<p></p>\n<button onClick={nope}></button>\n")
    r = loop.rebuild(app, Plan("pages", frozenset({page}), [page]))
    assert r.app is None
    assert "index.vuka.html:" in err.getvalue() and "has no method nope" in err.getvalue()
    assert "\x1b[" not in err.getvalue()  # not a terminal: no color


def test_rebuild_syntax_error_is_file_line(tmp_path, write_page):
    page = write_page("index", HEADER.format(step=1))
    loop, out, err = _loop(tmp_path)
    app = load_app(tmp_path / "pages", _ir)
    write_page("index", HEADER.format(step="(1"))
    r = loop.rebuild(app, Plan("pages", frozenset({page}), [page]))
    assert r.app is None
    line = err.getvalue().strip()
    assert line.startswith("vuka: ") and "index.vuka.html:9: SyntaxError" in line, line


def test_module_rebuild_reimports_and_restores_on_failure(tmp_path, write_page, monkeypatch):
    mod = tmp_path / "dev_helpers_b.py"
    mod.write_text("STEP = 2\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    header = textwrap.dedent(HEADER.format(step="dev_helpers_b.STEP")).replace(
        "import vuka", "import vuka\nimport dev_helpers_b"
    )
    write_page("index", header)
    try:
        loop, out, err = _loop(tmp_path)
        app = load_app(tmp_path / "pages", _ir)
        first = sys.modules["dev_helpers_b"]

        mod.write_text("STEP = 7\n")
        r = loop.rebuild(app, Plan("modules", frozenset(), [mod]))
        assert r.app is not None and not r.engine
        inst = r.app.components["Index"].new({}, "event")
        inst.add()
        assert inst.n == 7
        second = sys.modules["dev_helpers_b"]
        assert second is not first

        mod.write_text("STEP = (\n")
        r = loop.rebuild(r.app, Plan("modules", frozenset(), [mod]))
        assert r.app is None and "SyntaxError" in err.getvalue()
        assert sys.modules["dev_helpers_b"] is second  # put back
    finally:
        sys.modules.pop("dev_helpers_b", None)


def test_restart_plan_checks_the_script(tmp_path, write_page):
    page = write_page("index", HEADER.format(step=1))
    (tmp_path / "app.py").write_text("import vuka\nvuka.run(\n")
    loop, out, err = _loop(tmp_path)
    app = load_app(tmp_path / "pages", _ir)
    r = loop.rebuild(app, Plan("restart", frozenset(), [tmp_path / "app.py"]))
    assert r.app is None and "app.py:" in err.getvalue() and "SyntaxError" in err.getvalue()
    (tmp_path / "app.py").write_text("import vuka\nvuka.run()\n")
    r = loop.rebuild(app, Plan("restart", frozenset(), [tmp_path / "app.py", page]))
    assert r.app is not None and r.restart


def test_reloaded_line(tmp_path, write_page):
    page = write_page("index", HEADER.format(step=1))
    loop, out, err = _loop(tmp_path)
    app = load_app(tmp_path / "pages", _ir)
    r = loop.rebuild(app, Plan("pages", frozenset({page}), [page]))
    loop.clock.t += 0.12
    loop.reloaded(r)
    assert out.getvalue().startswith("vuka: reloaded ") and out.getvalue().endswith("index.vuka.html (120ms)\n")


def test_errors_red_on_a_terminal(monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    err = Tty()
    Console(io.StringIO(), err).error("vuka: x.vuka.html:3: boom")
    assert err.getvalue() == "\x1b[31mvuka: x.vuka.html:3: boom\x1b[0m\n"
    monkeypatch.setenv("NO_COLOR", "1")
    err = Tty()
    Console(io.StringIO(), err).error("e")
    assert err.getvalue() == "e\n"


@pytest.mark.parametrize("stub", [stub_compiler({"s": [""], "d": []})])
def test_until_fixed_waits_for_a_good_build(tmp_path, write_page, stub):
    page = write_page("index", HEADER.format(step="(1"))
    loop, out, err = _loop(tmp_path, stub)
    fixed = []

    def sleep(_):
        loop.clock.t += 1
        if not fixed:
            write_page("index", HEADER.format(step=1))
            page.touch()
            fixed.append(True)

    r = loop.until_fixed(sleep=sleep)
    assert r.app is not None and "Index" in r.app.components
    assert "waiting for a change" in out.getvalue()
