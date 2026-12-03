"""End to end: vendored components (``vuka ui init`` / ``vuka ui add``) on a Python page.

Runs when VUKA_ENGINE_BIN and VUKA_BIN point at the binaries (or a platform
wheel bundles them). Nothing here is the components': ``vuka ui add`` writes
them into ``components/ui`` as template components, the SDK compiles them
with the pages, and the engine merges their class lists as a Go component's
are merged.

``test_vendored_parity`` holds a Python page to the vendored components'
parity fixture (vuka-lang/ui ``live/host/hosttest/vendoredpage``): the Go
page's markup, each ``design.`` written ``ui.``, renders the Go page's HTML
(``vendored.html``) byte for byte, and the components ``vuka ui add`` wrote
are the fixture's host copies (``live/host/testdata/vendored``).
"""

import re
import subprocess
import textwrap

import pytest
from test_e2e import pytestmark  # noqa: F401 — the same skip
from test_e2e_kit import ui_dir

import vuka.testing
from vuka._run import VUKA_ENV, _binary

COMPONENTS = ["alert", "badge", "button", "card", "input", "label"]


def vendor(app, *names):
    """``vuka ui init`` and ``vuka ui add`` in the app's folder, from the registry built into vuka."""
    vuka_bin = _binary(VUKA_ENV, None, "vuka")
    for args in (["init"], ["add", *names]):
        r = subprocess.run(
            [vuka_bin, "ui", *args, "--offline"], cwd=app, capture_output=True, text=True, check=False
        )
        assert r.returncode == 0, r.stdout + r.stderr


def new_app(tmp_path, page: str):
    (tmp_path / "app.py").write_text("import vuka\n")
    (tmp_path / "vuka.toml").write_text("")
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "index.vuka.html").write_text(page)


def test_vendored_button(tmp_path):
    """A vendored button with a variant and extra classes: the extras win over its own."""
    new_app(
        tmp_path,
        textwrap.dedent(
            """\
            <script lang="python">
            import vuka


            @vuka.live("/")
            class Form(vuka.Live):
                tone: str = "secondary"
            </script>

            <form>
              <ui.Button type="submit" variant="outline" size="sm" class="w-full px-2">Save</ui.Button>
              <ui.Button variant={tone}>Later</ui.Button>
            </form>
            """
        ),
    )
    vendor(tmp_path, "button")
    assert not (tmp_path / "components" / "ui" / "cn.go").exists()
    assert "[ui]" in (tmp_path / "vuka.toml").read_text()
    with vuka.testing.start(tmp_path) as app:
        live = app.join("/")
        save = re.search(r'<button type="submit" class="([^"]*)">Save</button>', live.html)
        assert save, live.html
        classes = save.group(1).split()
        assert classes[-2:] == ["w-full", "px-2"]  # the extras, last
        assert "px-3" not in classes and "px-4" not in classes  # the size's padding, replaced
        assert "border" in classes and "h-8" in classes  # the variant's and the size's
        later = re.search(r'<button type="button" class="([^"]*)">Later</button>', live.html)
        assert later and "bg-secondary" in later.group(1) and "bg-primary" not in later.group(1), live.html
        live.close()


HEADER = """<script lang="python">
import vuka


@vuka.live("/")
class Vendored(vuka.Live):
    tone: str = "outline"
    label: str = "Go <on>"
</script>"""


def test_vendored_parity(tmp_path):
    """The fixture's markup on a Python page is the Go page's HTML, byte for byte."""
    d = ui_dir()
    fixture = d / "live" / "host" / "hosttest" / "vendoredpage" if d else None
    if fixture is None or not (fixture / "vendored.html").is_file():
        pytest.skip("the ui module's vendored fixture isn't found: set VUKA_UI_DIR")
    src = (fixture / "vendored.vuka.html").read_text()
    end = src.index("</script>") + len("</script>")
    new_app(tmp_path, HEADER + src[end:].replace("design.", "ui."))
    vendor(tmp_path, *COMPONENTS)
    copies = d / "live" / "host" / "testdata" / "vendored" / "components" / "ui"
    for name in COMPONENTS:
        got = (tmp_path / "components" / "ui" / f"{name}.vuka.html").read_text()
        assert got == (copies / f"{name}.vuka.html").read_text(), name
    want = (fixture / "vendored.html").read_text()
    with vuka.testing.start(tmp_path) as app:
        live = app.join("/")
        got = live.html[live.html.index('<main data-vk-id="') : live.html.index("</body>")]
        assert got == want
        live.close()
