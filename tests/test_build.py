import json
import signal
import subprocess
import sys

import pytest
from test_run import _fake_app, _lines, _wait_line

from vuka import VukaError, _build


def _tree(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text("<div></div>\n")
    (tmp_path / "layouts").mkdir()
    (tmp_path / "layouts" / "base.vuka.html").write_text("<main></main>\n")
    (tmp_path / "components").mkdir()
    (tmp_path / "components" / "card.vuka.html").write_text("<p></p>\n")
    (tmp_path / "services.py").write_text("x = 1\n")
    (tmp_path / "app.css").write_text("@import 'tailwindcss';\n")
    (tmp_path / "vuka.toml").write_text("")
    (tmp_path / "islands").mkdir()
    (tmp_path / "islands" / "chart.tsx").write_text("export default 1\n")
    for skipped in (".vuka", ".venv", "__pycache__", "node_modules"):
        (tmp_path / skipped).mkdir()
        (tmp_path / skipped / "x.py").write_text("")
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("")


@pytest.mark.parametrize(
    "rel",
    [
        "pages/index.vuka.html",
        "layouts/base.vuka.html",
        "components/card.vuka.html",
        "services.py",
        "app.css",
        "vuka.toml",
        "islands/chart.tsx",
    ],
)
def test_hash_changes_with_each_input(tmp_path, rel):
    _tree(tmp_path)
    before = _build.compute(tmp_path, tmp_path / "pages")
    assert rel in before.files
    with (tmp_path / rel).open("a") as f:
        f.write("\n")
    after = _build.compute(tmp_path, tmp_path / "pages")
    assert after.value != before.value
    assert _build._changes({"inputs": before.files, "sdk": before.sdk, "compiler": before.compiler}, after) == (
        f"{rel} changed"
    )


def test_hash_skips_hidden_folders_virtualenvs_and_caches(tmp_path):
    _tree(tmp_path)
    before = _build.compute(tmp_path, tmp_path / "pages")
    assert not any(k.startswith((".vuka", ".venv", "__pycache__", "node_modules")) for k in before.files)
    for skipped in (".vuka", ".venv", "__pycache__", "node_modules"):
        (tmp_path / skipped / "x.py").write_text("changed\n")
    assert _build.compute(tmp_path, tmp_path / "pages").value == before.value


def test_hash_covers_the_sdk_version(tmp_path, monkeypatch):
    _tree(tmp_path)
    before = _build.compute(tmp_path, tmp_path / "pages")
    monkeypatch.setattr(_build, "sdk_version", lambda: "9.9.9")
    assert _build.compute(tmp_path, tmp_path / "pages").value != before.value


def test_prebuilt_compiler_refuses_markup_it_has_not_seen(tmp_path):
    p = _build.Prebuilt(tmp_path, {"ir": {_build.ir_key("<div></div>", False): {"s": ["x"]}}})
    assert p("<div></div>", "index.vuka.html", "pages/index.vuka.html") == {"s": ["x"]}
    with pytest.raises(VukaError, match="not in the build artifact"):
        p("<div></div>", "index.vuka.html", "pages/index.vuka.html", layout=True)


class _Compiler:
    takes_context = True

    def __init__(self):
        self.calls = []

    def __call__(self, markup, filename, display, **kw):
        self.calls.append(kw)
        if kw.get("templates") is not None:
            return [{"name": "components.Card"}]
        return {"markup": markup, "layout": bool(kw.get("layout"))}

    def texts(self, templates, display):
        return [f"text {t}" for t in templates]

    def head(self, markup, filename, display):
        return {"head": markup}


def test_recorder_and_prebuilt_answer_as_the_compiler(tmp_path):
    """The build's recorder and its artifact are the compiler to load_app: every
    call the compiler takes, they take, and the artifact answers what the
    recorder saw (vuka-lang/python#55)."""
    from vuka._ir import CliCompiler

    surface = {n for n in dir(CliCompiler) if not n.startswith("_")}
    assert surface == {"takes_context", "texts", "head"}  # a new attribute: pass it through and test it here
    inner = _Compiler()
    rec = _build.Recorder(inner)
    page = rec("<div/>", "a.vuka.html", "a", components=tmp_path, signals=["x"], context="[]", state=["n"])
    layout = rec("<div/>", "l.vuka.html", "l", layout=True, context="[]")
    decls = rec("", "", "components", templates=tmp_path)
    head = rec.head("<head/>", "head.vuka.html", "head")
    texts = rec.texts(["Note {id}", "Notes"], "a")
    assert inner.calls[0] == {"components": tmp_path, "signals": ["x"], "context": "[]", "state": ["n"]}
    assert rec.takes_context is True

    built = _build.Prebuilt(tmp_path, {"ir": json.loads(json.dumps(rec.ir))})
    for w in (rec, built):
        for name in surface:
            assert hasattr(w, name), (w, name)
    assert built.takes_context is True
    assert built("<div/>", "a.vuka.html", "a", components=tmp_path, signals=["x"], context="[]", state=["n"]) == page
    assert built("<div/>", "l.vuka.html", "l", layout=True, context="[]") == layout
    assert built("", "", "components", templates=tmp_path) == decls
    assert built.head("<head/>", "head.vuka.html", "head") == head
    assert built.texts(["Note {id}", "Notes"], "a") == texts
    with pytest.raises(VukaError, match="not in the build artifact"):
        built.texts(["Other"], "b")
    with pytest.raises(VukaError, match="not in the build artifact"):
        built.head("<head lang='x'/>", "head.vuka.html", "head")


def test_mode(monkeypatch):
    monkeypatch.delenv("VUKA_BUILD", raising=False)
    assert _build.mode() == "auto"
    monkeypatch.setenv("VUKA_BUILD", "Required")
    assert _build.mode() == "required"
    monkeypatch.setenv("VUKA_BUILD", "sometimes")
    with pytest.raises(VukaError, match="VUKA_BUILD=sometimes"):
        _build.mode()


def _build_app(tmp_path, env):
    r = subprocess.run(
        [sys.executable, str(tmp_path / "app.py"), "build"], env=env, capture_output=True, text=True, timeout=60
    )
    assert r.returncode == 0, r.stderr
    assert "vuka: built" in r.stdout and ".vuka/build" in r.stdout
    return tmp_path / ".vuka" / "build"


def _serve(tmp_path, env):
    """Start the app, wait for it to serve, stop it; its output lines."""
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "app.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    q = _lines(proc)
    try:
        seen = _wait_line(q, "vuka: serving")
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=30) == 0
        return seen + _wait_line(q, "vuka: stopped", timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()


def test_build_writes_the_artifact(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    folder = _build_app(tmp_path, env)
    assert sorted(p.name for p in folder.iterdir()) == ["build.json", "manifest.json"]
    assert (tmp_path / ".vuka" / ".gitignore").read_text() == "*\n"
    meta = json.loads((folder / "build.json").read_text())
    assert meta["format"] == 1 and meta["css"] is False
    assert set(meta["inputs"]) == {"app.py", "pages/index.vuka.html"}
    assert list(meta["ir"].values()) == [{"s": ["<div></div>"], "d": []}]
    manifest = json.loads((folder / "manifest.json").read_text())
    assert [p["path"] for p in manifest["routes"]] == ["/"]


def test_fresh_artifact_serves_without_the_compiler(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    _build_app(tmp_path, env)
    env["VUKA_BIN"] = str(tmp_path / "nowhere" / "vuka")
    env["VUKA_BUILD"] = "required"
    seen = _serve(tmp_path, env)
    assert not any("stale" in line or "not an executable" in line for line in seen), seen


def test_stale_artifact_compiles_with_a_warning(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    _build_app(tmp_path, env)
    with (tmp_path / "pages" / "index.vuka.html").open("a") as f:
        f.write("\n")
    seen = _serve(tmp_path, env)
    assert any("is stale: pages/index.vuka.html changed; compiling instead" in line for line in seen), seen


def test_stale_artifact_without_the_compiler_says_so(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    _build_app(tmp_path, env)
    (tmp_path / "pages" / "index.vuka.html").write_text("<p></p>\n")
    env["VUKA_BIN"] = str(tmp_path / "nowhere" / "vuka")
    r = subprocess.run([sys.executable, str(tmp_path / "app.py")], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1
    assert "is stale" in r.stderr and "VUKA_BIN=" in r.stderr


@pytest.mark.parametrize("stale", [False, True])
def test_required_mode_fails_on_a_missing_or_stale_artifact(tmp_path, stale):
    env = _fake_app(tmp_path, crash=0)
    if stale:
        _build_app(tmp_path, env)
        (tmp_path / "app.py").write_text("import vuka\n\nvuka.run()\n")
    env["VUKA_BUILD"] = "required"
    r = subprocess.run([sys.executable, str(tmp_path / "app.py")], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1
    if stale:
        assert "is stale: app.py changed; VUKA_BUILD=required: build the app again" in r.stderr
    else:
        assert "VUKA_BUILD=required, but there is no build artifact" in r.stderr
    assert "Traceback" not in r.stderr
    assert not (tmp_path / "launches").exists()


def test_off_mode_ignores_the_artifact(tmp_path):
    env = _fake_app(tmp_path, crash=0)
    _build_app(tmp_path, env)
    env["VUKA_BUILD"] = "off"
    env["VUKA_BIN"] = str(tmp_path / "nowhere" / "vuka")
    r = subprocess.run([sys.executable, str(tmp_path / "app.py")], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "VUKA_BIN=" in r.stderr
