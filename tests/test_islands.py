"""The app's islands: finding the folder, the ``vuka islands`` and ``vuka
ir -islands`` command lines, the manifest's ``islands``, the IR's island
node read against the class, and the dev loop's rebuilds (the CLI faked)."""

import io
import json
import subprocess
import time
import types
from pathlib import Path

import pytest

from conftest import EXAMPLE, fixture_compiler
from vuka import VukaError
from vuka import _ir
from vuka._app import load_app
from vuka._dev import Console, DevLoop
from vuka._ir import CliCompiler
from vuka._islands import OUTPUT, Islands, folder
from vuka._live import ComponentSpec
from vuka._watch import Changes, Plan, Watcher, plan

HEADER = """
import vuka


@vuka.live("/")
class Index(vuka.Live):
    count: int = 0

    def pick(self, choice):
        pass
"""

ISLAND = {
    "t": "island",
    "name": "Counter",
    "client": "load",
    "props": {"count": {"p": ["count"]}, "label": {"lit": "Clicks"}},
    "events": {"onPick": "pick"},
    "fallback": {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["note"], "esc": "text"}]},
    "children": None,
}


class FakeCLI:
    """``vuka islands`` as subprocess.run sees it: writes a manifest and
    prints the build, or fails."""

    def __init__(self, fail: str = ""):
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, args, cwd, **kw):
        self.calls.append(args)
        if self.fail:
            return subprocess.CompletedProcess(args, 1, "", self.fail)
        out = Path(args[args.index("-o") + 1])
        out.mkdir(parents=True, exist_ok=True)
        names = sorted(p.stem for p in Path(args[-1]).rglob("*.ts"))
        (out / "manifest.json").write_text(json.dumps({"islands": {n: {"name": n} for n in names}}))
        summary = {"dir": str(out), "islands": [{"name": n, "module": f"i/{n.lower()}.js"} for n in names]}
        return subprocess.CompletedProcess(args, 0, json.dumps(summary), "")


def test_folder_beside_the_pages(tmp_path):
    (tmp_path / "pages").mkdir()
    assert folder(tmp_path / "pages") == (tmp_path / "islands").resolve()
    assert Islands.of(tmp_path / "pages", tmp_path, "vuka") is None
    (tmp_path / "islands").mkdir()
    isl = Islands.of(tmp_path / "pages", tmp_path, "vuka")
    assert isl is not None and isl.output == (tmp_path / OUTPUT).resolve()
    assert isl.manifest() == {"dir": str((tmp_path / OUTPUT).resolve())}


def test_args(tmp_path):
    (tmp_path / "islands").mkdir()
    isl = Islands(tmp_path / "islands", tmp_path, "/bin/vuka")
    assert isl.args() == ["/bin/vuka", "islands", "-o", str(isl.output), str(isl.source)]
    isl.dev = True
    assert isl.args() == ["/bin/vuka", "islands", "-o", str(isl.output), "-dev", str(isl.source)]


def test_inputs(tmp_path):
    src = tmp_path / "islands"
    for rel in [
        "Counter.ts",
        "charts/Sales.vue",
        "lib/format.ts",
        "node_modules/x/index.js",
        ".cache/y.ts",
        "dist/z.js",
    ]:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("")
    isl = Islands(src, tmp_path, "vuka")
    assert [p.relative_to(src.resolve()).as_posix() for p in isl.inputs()] == [
        "Counter.ts",
        "charts/Sales.vue",
        "lib/format.ts",
    ]


def test_build(tmp_path):
    (tmp_path / "islands").mkdir()
    (tmp_path / "islands" / "Counter.ts").write_text("")
    cli = FakeCLI()
    isl = Islands(tmp_path / "islands", tmp_path, "vuka", run=cli)
    isl.build()
    assert isl.names() == ["Counter"] and (isl.output / "manifest.json").is_file()
    assert cli.calls[0][:2] == ["vuka", "islands"]


def test_build_error_says_what_the_cli_said(tmp_path):
    (tmp_path / "islands").mkdir()
    isl = Islands(
        tmp_path / "islands",
        tmp_path,
        "vuka",
        run=FakeCLI('vuka: island Broken: islands/Broken.ts:1:22: Could not resolve "./missing"\n'),
    )
    with pytest.raises(VukaError, match=r'^island Broken: islands/Broken\.ts:1:22: Could not resolve "\./missing"$'):
        isl.build()
    isl.run = FakeCLI('vuka: unknown command "islands"\n')
    with pytest.raises(VukaError, match="a vuka with the `islands` command"):
        isl.build()


def test_compiler_passes_the_islands(tmp_path, monkeypatch):
    seen = []

    def run(args, **kw):
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, '{"s":[""],"d":[]}', "")

    monkeypatch.setattr(subprocess, "run", run)
    CliCompiler("vuka", islands=tmp_path / "islands")("<p></p>", "index.vuka.html", "pages/index.vuka.html")
    CliCompiler("vuka", islands=tmp_path / "islands")(
        "<p></p>", "site.vuka.html", "layouts/site.vuka.html", layout=True
    )
    CliCompiler("vuka")("<p></p>", "index.vuka.html", "pages/index.vuka.html")
    assert seen[0][:5] == ["vuka", "ir", "-compact", "-islands", str(tmp_path / "islands")]
    assert "-islands" not in seen[1] and "-islands" not in seen[2]


def test_ir_reads_an_island():
    tree = {"s": ["<main>", "</main>"], "d": [ISLAND]}
    assert list(_ir.events(tree)) == ["pick"]
    assert sorted(map(tuple, _ir.paths(tree))) == [("count",), ("note",)]
    spec = ComponentSpec.__new__(ComponentSpec)
    field = types.SimpleNamespace(kind="int", upload=None, group=None)
    spec.name, spec.events, spec.fields, spec.signals = "Index", {"pick"}, {"count": field}, {}
    with pytest.raises(VukaError, match="the markup reads note, but note isn't a field of Index"):
        _ir.check(spec, tree, "pages/index.vuka.html", "<Counter/>")
    spec.fields = {"count": field, "note": field}
    spec.events = set()
    with pytest.raises(VukaError, match="binds the event pick, but Index has no method pick"):
        _ir.check(spec, tree, "pages/index.vuka.html", "<Counter onPick={pick}/>")


def test_manifest_islands_only_when_given():
    plain = load_app(EXAMPLE / "pages", fixture_compiler, "counter").manifest
    assert "islands" not in plain
    m = load_app(EXAMPLE / "pages", fixture_compiler, "counter", islands={"dir": "/app/.vuka/islands"}).manifest
    assert m["islands"] == {"dir": "/app/.vuka/islands"}
    del m["islands"]
    assert m == plain


def test_plan_islands():
    root = Path("/app/islands").resolve()
    ts, page = root / "Counter.ts", Path("/app/pages/index.vuka.html").resolve()
    pages_dir = Path("/app/pages")
    p = plan(Changes(modified=frozenset({ts})), pages_dir=pages_dir, main_file=None, islands=[ts], islands_dir=root)
    assert p == Plan("islands", files=[ts], islands=True)
    # a deleted island, no longer an input: still the islands'
    gone = root / "Old.ts"
    p = plan(Changes(removed=frozenset({gone})), pages_dir=pages_dir, main_file=None, islands=[ts], islands_dir=root)
    assert p.kind == "islands"
    p = plan(
        Changes(modified=frozenset({ts, page})), pages_dir=pages_dir, main_file=None, islands=[ts], islands_dir=root
    )
    assert p.kind == "pages" and p.pages == {page} and p.islands and p.files == sorted([ts, page])
    # without the islands named, an island's file is a module change as any other
    assert plan(Changes(modified=frozenset({ts})), pages_dir=pages_dir, main_file=None).kind == "modules"


def _loop(tmp_path, cli, compiled):
    out, err = io.StringIO(), io.StringIO()
    isl = Islands.of(tmp_path / "pages", tmp_path, "vuka", dev=True, run=cli)

    def compile_ir(markup, filename, display, **kw):
        compiled.append(filename)
        return {"s": [""], "d": []}

    loop = DevLoop(tmp_path / "pages", tmp_path, compile_ir, "app", islands=isl, console=Console(out, err))
    return loop, isl, err


def test_dev_loop_rebuilds_the_islands(tmp_path, write_page):
    page = write_page("index", HEADER)
    (tmp_path / "islands").mkdir()
    (tmp_path / "islands" / "Counter.ts").write_text("a")
    compiled: list[str] = []
    cli = FakeCLI()
    loop, isl, err = _loop(tmp_path, cli, compiled)
    assert loop.build_islands() and isl.names() == ["Counter"]
    app = load_app(tmp_path / "pages", loop.compile_ir, "app", islands=isl.manifest())
    assert app.manifest["islands"] == isl.manifest()

    # an island: built again, every page checked against it anew, the
    # manifest the same (no engine restart)
    compiled.clear()
    (tmp_path / "islands" / "Counter.ts").write_text("b")
    r = loop.rebuild(app, Plan("islands", files=[isl.source / "Counter.ts"], islands=True))
    assert r.app is not None and not r.engine and len(cli.calls) == 2 and compiled == ["index.vuka.html"]
    assert r.app.manifest["islands"] == isl.manifest()

    # a page alone: the islands aren't built again
    r = loop.rebuild(r.app, Plan("pages", frozenset({page}), [page]))
    assert r.app is not None and len(cli.calls) == 2
    assert err.getvalue() == ""


def test_dev_loop_island_error_keeps_the_last(tmp_path, write_page):
    write_page("index", HEADER)
    (tmp_path / "islands").mkdir()
    compiled: list[str] = []
    loop, isl, err = _loop(tmp_path, FakeCLI(), compiled)
    loop.build_islands()
    app = load_app(tmp_path / "pages", loop.compile_ir, "app", islands=isl.manifest())
    isl.run = FakeCLI('vuka: island Counter: islands/Counter.ts:2:1: Unexpected "}"\n')
    r = loop.rebuild(app, Plan("islands", files=[isl.source / "Counter.ts"], islands=True))
    assert r.app is None
    assert 'islands/Counter.ts:2:1: Unexpected "}"' in err.getvalue()


def test_dev_loop_watches_the_islands(tmp_path, write_page):
    write_page("index", HEADER)
    (tmp_path / "islands").mkdir()
    ts = tmp_path / "islands" / "Counter.ts"
    ts.write_text("a")
    cli = FakeCLI()
    loop, isl, _ = _loop(tmp_path, cli, [])
    t = [0.0]
    loop.watcher = Watcher(loop.watcher.files, clock=lambda: t[0], quiet=0.1)
    app = load_app(tmp_path / "pages", loop.compile_ir, "app", islands=isl.manifest())
    assert loop.poll(app) is None
    ts.write_text("changed")
    assert loop.poll(app) is None  # not calm yet
    t[0] = 1.0
    r = loop.poll(app)
    assert r is not None and r.plan.kind == "islands" and r.app is not None
    # a new island is an input too
    (tmp_path / "islands" / "Chart.ts").write_text("")
    time.sleep(0.01)
    loop.poll(app)
    t[0] = 2.0
    r = loop.poll(app)
    assert r is not None and r.plan.kind == "islands" and isl.names() == ["Chart", "Counter"]
