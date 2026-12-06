"""End to end: ``python app.py build``, then the app served from the artifact
by the real engine, with ``VUKA_BIN`` pointing nowhere (vuka-lang/python#36).

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at the
binaries (or a platform wheel bundles them). The compiler is used by the
build only.
"""

import json
import os
import shutil
import signal
import subprocess
import sys

import pytest

from conftest import EXAMPLE, ROOT
from test_css_e2e import LINK, Proc, fetch
from test_e2e import Live, _html, log, pytestmark  # noqa: F401 — the same skip
from test_e2e_layouts import fetch as fetch_no_redirect


def _copy(src, tmp_path):
    root = tmp_path / src.name
    shutil.copytree(src, root, ignore=shutil.ignore_patterns("__pycache__", ".vuka"))
    return root


def _env(**kw):
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", FEED_TICK="0", PYTHONUNBUFFERED="1")
    for k in ("VUKA_DEV", "VUKA_DEV_LIVE_KEY", "VUKA_BUILD"):
        env.pop(k, None)
    return env | kw


def _build(root):
    r = subprocess.run(
        [sys.executable, "app.py", "build"], cwd=root, env=_env(), capture_output=True, text=True, timeout=180
    )
    assert r.returncode == 0, r.stdout + r.stderr
    log(r.stdout.strip())
    return root / ".vuka" / "build"


@pytest.fixture
def procs():
    started = []
    yield started
    for p in started:
        if p.proc.poll() is None:
            p.proc.kill()
            p.proc.wait()


def _serve(root, procs, pattern, **env):
    p = Proc(root, _env(VUKA_BUILD="required", VUKA_BIN=str(root / "nowhere" / "vuka"), **env))
    procs.append(p)
    p.base = p.wait_for(pattern).group(1)
    return p


def _stop(p):
    p.proc.send_signal(signal.SIGINT)
    assert p.proc.wait(timeout=30) == 0, "".join(p.err)
    assert not any("stale" in line for line in p.err), p.err


def test_counter_served_from_its_build(tmp_path, procs):
    root = _copy(EXAMPLE, tmp_path)
    (root / "app.css").write_text(".count { color: rebeccapurple; }\n")
    folder = _build(root)
    assert (folder / "app.css").is_file()
    meta = json.loads((folder / "build.json").read_text())
    assert meta["css"] and meta["compiler_version"], meta
    assert json.loads((folder / "manifest.json").read_text())["css"] == "app.css"

    p = _serve(root, procs, r"vuka: serving counter on (http://\S+) \(2 pages\)")
    assert any(line.startswith("vuka: loading 2 pages") for line in p.lines), p.lines
    assert not any("building css" in line for line in p.lines), p.lines
    status, _, page = fetch(p.base + "/?step=7")
    assert status == 200 and '<p class="count">0</p>' in page and "+7</button>" in page, page
    href = LINK.search(page).group(1)
    status, _, css = fetch(p.base + href)
    assert status == 200 and "rebeccapurple" in css and "\n" not in css.strip(), css
    log("GET / from the artifact -> 200, stylesheet", href)

    c = Live(p.base, "/")
    m = c.reply(c.event("add", args=[1]))
    assert '<p class="count">1</p>' in _html(m), m
    log("click add [1] -> count 1")
    _stop(p)

    # an edit after the build: refused in required mode, compiled with a warning otherwise
    page_file = root / "pages" / "index.vuka.html"
    page_file.write_text(page_file.read_text().replace("<h1>Counter</h1>", "<h1>Counted</h1>"))
    r = subprocess.run(
        [sys.executable, "app.py"],
        cwd=root,
        env=_env(VUKA_BUILD="required"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 1 and "is stale: pages/index.vuka.html changed" in r.stderr, r.stderr
    p = Proc(root, _env())
    procs.append(p)
    p.base = p.wait_for(r"vuka: serving counter on (http://\S+) \(2 pages\)").group(1)
    assert "<h1>Counted</h1>" in fetch(p.base + "/")[2]
    p.proc.send_signal(signal.SIGINT)
    assert p.proc.wait(timeout=30) == 0
    assert any("is stale: pages/index.vuka.html changed; compiling instead" in line for line in p.err), p.err
    log("edited page -> stale: refused when required, compiled otherwise")


def test_shop_layouts_and_guards_served_from_its_build(tmp_path, procs):
    root = _copy(ROOT / "examples" / "shop", tmp_path)
    _build(root)
    p = _serve(root, procs, r"vuka: serving shop on (http://\S+) \(3 pages\)")
    status, _, page = fetch_no_redirect(p.base + "/")
    assert status == 200 and '<section class="panel"><p class="home">0<button class="inc"' in page, page
    c = Live(p.base, "/")
    m = c.reply(c.event("inc"))
    assert "<footer>count 1</footer>" in _html(m), m
    status, loc, _ = fetch_no_redirect(p.base + "/accounts/7")
    assert status == 302 and loc == "/login?next=%2Faccounts%2F7", (status, loc)
    status, _, page = fetch_no_redirect(p.base + "/accounts/7?user=ann")
    assert status == 200 and '<p class="account">account 7</p>' in page, page
    log("shop from the artifact: layouts, a live event and guards")
    _stop(p)


def test_islands_built_and_served_from_its_build(tmp_path, procs):
    from test_islands_e2e import EXAMPLE as ISLANDS_EXAMPLE
    from test_islands_e2e import chunks
    from test_islands_e2e import fetch as fetch_headers

    root = _copy(ISLANDS_EXAMPLE, tmp_path)
    folder = _build(root)
    assert json.loads((folder / "build.json").read_text())["islands"]
    assert json.loads((folder / "manifest.json").read_text())["islands"] == {"dir": "islands"}
    assert (folder / "islands" / "manifest.json").is_file()

    p = _serve(root, procs, r"vuka: serving islands on (http://\S+) \(1 page\)")
    assert not any("building islands" in line for line in p.lines), p.lines
    url = chunks(p.base)["Counter"][0]
    status, headers, js = fetch_headers(p.base + url)
    assert status == 200 and "immutable" in headers["Cache-Control"] and "\n  " not in js, js[:200]
    log("island chunk served from the artifact:", url)
    _stop(p)

    # the built islands removed: the artifact is stale
    shutil.rmtree(folder / "islands")
    r = subprocess.run(
        [sys.executable, "app.py"],
        cwd=root,
        env=_env(VUKA_BUILD="required"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 1 and "islands/ is missing" in r.stderr, r.stderr
