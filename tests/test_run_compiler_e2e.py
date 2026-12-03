"""End to end: the compiler as ``python app.py`` wraps it (vuka-lang/python#55).

``vuka.testing`` hands the compiler to the app as is; ``python app.py``
wraps it — the startup stage counting pages, and the build's recorder and
artifact. Each wrapper must answer as the compiler does: a page's title
(``texts``), the document's head (``head``), the template variables
(``takes_context``) and the compile's keywords (components, signals,
context). An app using all of them is served in development, in production
without an artifact, and from its build.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at the
binaries (or a platform wheel bundles them).
"""

import subprocess
import sys

import pytest
from test_build_e2e import _build, _env, _serve, _stop, procs  # noqa: F401 — the fixture
from test_css_e2e import Proc, fetch
from test_e2e import log, pytestmark  # noqa: F401 — the same skip

APP = """\
import brand  # noqa: F401 — its context processor registers on import
import vuka

if __name__ == "__main__":
    vuka.run()
"""

BRAND = """\
import dataclasses

import vuka


@dataclasses.dataclass
class Brand:
    name: str


@vuka.context_processor
def brand() -> Brand:
    return Brand("Acme")
"""

INDEX = """\
<script lang="python">
import vuka


@vuka.live("/notes/{id}", title="Note {id}")
class Note(vuka.Live):
    id: vuka.Url[int] = 0
    count: int = 0
</script>

<main>
  <p class="count">{count}</p>
  <components.Badge label="new" />
</main>
"""

BADGE = """\
<span class="badge">{label}</span>
"""

LAYOUT = """\
<html lang="sw">
<head><link rel="icon" href="/favicon.ico" /></head>
<body>
<header>{brand.name}</header>
{children}
</body>
</html>
"""

SERVING = r"vuka: serving brandapp on (http://\S+) \(1 page\)"


@pytest.fixture
def app(tmp_path):
    root = tmp_path / "brandapp"
    for d in ("pages", "components", "layouts"):
        (root / d).mkdir(parents=True)
    (root / "app.py").write_text(APP)
    (root / "brand.py").write_text(BRAND)
    (root / "pages" / "index.vuka.html").write_text(INDEX)
    (root / "components" / "Badge.vuka.html").write_text(BADGE)
    (root / "layouts" / "default.vuka.html").write_text(LAYOUT)
    return root


def _check_page(base):
    status, _, page = fetch(base + "/notes/3")
    assert status == 200, page
    assert '<html lang="sw">' in page, page
    assert '<title>Note 3</title><link rel="icon" href="/favicon.ico">' in page, page
    assert "<header>Acme</header>" in page, page
    assert '<span class="badge">new</span>' in page, page
    assert '<p class="count">0</p>' in page, page


@pytest.mark.parametrize("dev", [True, False], ids=["dev", "production"])
def test_title_and_head_through_python_app_py(app, procs, dev):  # noqa: F811
    p = Proc(app, _env(VUKA_BUILD="off"), *(["--dev"] if dev else []))
    procs.append(p)
    p.base = p.wait_for(SERVING).group(1)
    _check_page(p.base)
    log("python app.py", "--dev" if dev else "", "-> title, head, component, context variable")
    _stop(p)


def test_title_and_head_served_from_the_build(app, procs):  # noqa: F811
    _build(app)
    p = _serve(app, procs, SERVING)
    assert any(line.startswith("vuka: loading 1 page") for line in p.lines), p.lines
    _check_page(p.base)
    log("python app.py build, served from the artifact -> title, head, component, context variable")
    _stop(p)


def test_template_variables_reach_the_compiler(app):
    """The wrapper passes ``takes_context`` on: the compiler checks the layout's
    reads of the template variables, as it does under vuka.testing."""
    (app / "pages" / "index.vuka.html").write_text(INDEX.replace(', title="Note {id}"', ""))
    (app / "layouts" / "default.vuka.html").write_text("<div><header>{brand.nmae}</header>{children}</div>\n")
    r = subprocess.run(
        [sys.executable, "app.py"],
        cwd=app,
        env=_env(VUKA_BUILD="off"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert r.returncode == 1, r.stdout + r.stderr
    assert "E0379]: brand.nmae: the template variable brand has no field nmae" in r.stderr, r.stderr


# -- the app `vuka new --lang python` generates -----------------------------

STARTER_APP = """\
import vuka

if __name__ == "__main__":
    vuka.run(name="My App")
"""

STARTER_INDEX = """\
<script lang="python">
import vuka


@vuka.live(title="Home")
class Home(vuka.Live):
    count: int = 0

    def reset(self):
        self.count = 0
        vuka.flash("Back to zero", level="success")
</script>

<p class="count">{count}</p>
"""

STARTER_LAYOUT = """\
<div class="min-h-full">
  <header><img src="/logo.svg" alt="" width="32" height="32" />My App</header>
  <main>
    if messages {
      <ul>
        for _, m := range messages {
          <li class="flash" data-level={m.level}>{m.text}</li>
        }
      </ul>
    }
    {children}
  </main>
</div>
"""

STARTER_HEAD = '<link rel="icon" href="/logo.svg" type="image/svg+xml" />\n'


@pytest.mark.parametrize("how", ["dev", "production", "build"])
def test_starter_app_title_and_favicon(tmp_path, procs, how):  # noqa: F811
    """The starter's shape: a titled page, a body-only layout and
    layouts/head.vuka.html linking the favicon."""
    root = tmp_path / "starter"
    for d in ("pages", "layouts"):
        (root / d).mkdir(parents=True)
    (root / "app.py").write_text(STARTER_APP)
    (root / "pages" / "index.vuka.html").write_text(STARTER_INDEX)
    (root / "layouts" / "default.vuka.html").write_text(STARTER_LAYOUT)
    (root / "layouts" / "head.vuka.html").write_text(STARTER_HEAD)
    serving = r"vuka: serving My App on (http://\S+) \(1 page\)"
    if how == "build":
        _build(root)
        p = _serve(root, procs, serving)
    else:
        p = Proc(root, _env(VUKA_BUILD="off"), *(["--dev"] if how == "dev" else []))
        procs.append(p)
        p.base = p.wait_for(serving).group(1)
    status, _, page = fetch(p.base + "/")
    assert status == 200, page
    assert '<title>Home</title><link rel="icon" href="/logo.svg" type="image/svg+xml">' in page, page
    assert '<p class="count">0</p>' in page, page
    log("starter app,", how, "-> <title>Home</title> and the favicon link")
    _stop(p)
