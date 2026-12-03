"""Static files: a ``public/`` folder beside ``pages/`` is the manifest's
``assets``; the engine serves it, so the dev loop leaves it alone."""

import io

from vuka._app import load_app, public_dir
from vuka._dev import Console, DevLoop
from vuka._watch import Watcher, watched

HEADER = """
import vuka


@vuka.live("/")
class Index(vuka.Live):
    n: int = 0
"""


def compile_ir(*a):
    return {"s": [""], "d": []}


def test_public_is_the_manifest_assets(tmp_path, write_page):
    write_page("index", HEADER)
    assert public_dir(tmp_path / "pages") is None
    plain = load_app(tmp_path / "pages", compile_ir, "app").manifest
    assert "assets" not in plain

    (tmp_path / "public").mkdir()
    (tmp_path / "public" / "logo.svg").write_text("<svg/>")
    m = load_app(tmp_path / "pages", compile_ir, "app").manifest
    assert m["assets"] == str((tmp_path / "public").resolve())
    del m["assets"]
    assert m == plain


def test_public_must_be_a_folder(tmp_path, write_page):
    write_page("index", HEADER)
    (tmp_path / "public").write_text("not a folder")
    assert "assets" not in load_app(tmp_path / "pages", compile_ir, "app").manifest


def test_public_is_absolute_whatever_the_pages_path(tmp_path, write_page, monkeypatch):
    write_page("index", HEADER)
    (tmp_path / "public").mkdir()
    monkeypatch.chdir(tmp_path)
    assert load_app(type(tmp_path)("pages"), compile_ir, "app").manifest["assets"] == str((tmp_path / "public").resolve())


def test_dev_loop_watches_nothing_in_public(tmp_path, write_page):
    write_page("index", HEADER)
    pub = tmp_path / "public"
    pub.mkdir()
    (pub / "logo.svg").write_text("<svg/>")
    (pub / "app.js").write_text("1")
    files = watched(tmp_path / "pages", tmp_path)
    assert not [f for f in files if pub.resolve() in f.parents]

    out, err = io.StringIO(), io.StringIO()
    loop = DevLoop(tmp_path / "pages", tmp_path, compile_ir, "app", console=Console(out, err))
    t = [0.0]
    loop.watcher = Watcher(loop.watcher.files, clock=lambda: t[0], quiet=0.1)
    app = load_app(tmp_path / "pages", compile_ir, "app")
    assert loop.poll(app) is None
    (pub / "logo.svg").write_text("<svg viewBox='0 0 1 1'/>")
    (pub / "new.png").write_bytes(b"\x89PNG")
    t[0] = 1.0
    assert loop.poll(app) is None
    t[0] = 2.0
    assert loop.poll(app) is None
    assert err.getvalue() == ""
