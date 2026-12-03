"""End to end: the ui kit on a Python page, through the real engine.

Runs when VUKA_ENGINE_BIN and VUKA_BIN point at the binaries (or a
platform wheel bundles them); skipped otherwise. Nothing here is the
kit's: the SDK compiles the markup with ``vuka ir`` and the engine renders
the kit's Go components; these tests check the result.

``test_kit_parity`` holds a Python page to the ui kit's parity fixture
(vuka-lang/ui ``live/host/hosttest/kitpage``): its markup with a Python
header renders the Go page's HTML (``kit.html``) byte for byte. It finds
the fixture in the ui module the engine is built from: ``VUKA_UI_DIR``, or
``go list -m`` in ``scripts/gopins``.
"""

import html
import os
import re
import shutil
import subprocess
import textwrap
import urllib.request
from pathlib import Path

import pytest
from conftest import ROOT

import vuka.testing
from vuka._run import BUNDLED, ENGINE_ENV, VUKA_ENV


def _have(env, name):
    return bool(os.environ.get(env)) or any((BUNDLED / (name + ext)).is_file() for ext in ("", ".exe"))


pytestmark = pytest.mark.skipif(
    not (_have(ENGINE_ENV, "vuka-engine") and _have(VUKA_ENV, "vuka")),
    reason="set VUKA_ENGINE_BIN and VUKA_BIN (or install a platform wheel) to run the end-to-end test",
)

KIT = ROOT / "examples" / "kit"
CSS = re.compile(r'<link rel="stylesheet" href="(/_vuka/ui\.css\?v=[0-9a-f]+)">')


def push_target(page_html: str, attr_re: str) -> str:
    """The handler a kit control's push names (``c1:4``), its attribute found by ``attr_re``."""
    m = re.search(attr_re + r'[^>]*?data-vk-js-click="([^"]*)"', page_html)
    assert m, f"no {attr_re} in {page_html}"
    return re.search(r'"h":"([^"]+)"', html.unescape(m.group(1))).group(1)


def push(live, target: str, value: str) -> None:
    """A click on a control whose push carries a value (a pager's page), as the runtime sends it."""
    ref = live._next_ref()
    live._send({"type": "event", "ref": ref, "target": target, "event": "click", "value": value})
    reply = live._wait_reply(ref, f"click {target}", vuka.testing.TIMEOUT)
    assert not reply.get("error"), reply


def test_kit_example():
    """The README's example: a Card, a DataTable paging by onPage, a Modal closing by onClose."""
    with vuka.testing.start(KIT) as app:
        page = app.get("/")
        assert page.status == 200
        link = CSS.search(page.html)
        assert link, page.html
        with urllib.request.urlopen(app.url(link.group(1))) as r:
            assert r.status == 200
            assert r.headers["Content-Type"] == "text/css; charset=utf-8"
            assert b".vk-btn" in r.read()

        live = app.join("/")
        assert 'class="vk-card"' in live.html
        assert "Person 5" in live.html and "Person 6" not in live.html
        assert 'style="display:none;"' in live.html  # the modal, closed

        edit = re.search(r'id="edit" data-vk-on-click="(c\d+:\d+)"', live.html).group(1)
        live.event(edit)
        assert 'class="vk-modal-root">' in live.html  # shown

        live.event(push_target(live.html, r'class="vk-modal__close"'))  # onClose: close
        assert 'class="vk-modal-root" style="display:none;"' in live.html

        push(live, push_target(live.html, r'aria-label="Page 2"'), "2")  # onPage: go_to(2)
        assert "Person 6" in live.html and "Person 5<" not in live.html

        edit = re.search(r'id="edit" data-vk-on-click="(c\d+:\d+)"', live.html).group(1)  # renumbered: the pager grew
        live.event(edit)
        save = re.search(r'class="vk-modal__footer">.*?data-vk-on-click="(c\d+:\d+)"', live.html).group(1)
        live.event(save)
        assert "1 saved" in live.html
        live.close()


def ui_dir() -> Path | None:
    if os.environ.get("VUKA_UI_DIR"):
        return Path(os.environ["VUKA_UI_DIR"])
    go = shutil.which("go")
    if not go:
        return None
    r = subprocess.run(
        [go, "list", "-m", "-f", "{{.Dir}}", "github.com/vuka-lang/ui/v2"],
        cwd=ROOT / "scripts" / "gopins",
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "GOWORK": "off", "GOFLAGS": "-mod=mod"},
    )
    return Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None


HEADER = """<script lang="python">
import vuka

ROWS = [{"name": f"Person {i + 1}", "role": ("admin", "editor", "viewer")[i % 3]} for i in range(12)]


def page_of(n):
    return {"items": ROWS[(n - 1) * 5 : n * 5], "total": len(ROWS), "page": n, "size": 5}


@vuka.live("/")
class Kit(vuka.Live):
    status: str = "active"
    title: str = "Members"
    count: int = 3
    note: str = "Three <people> & counting"
    email: str = "ann@example.com"
    ageError: str = ""
    editing: bool = False
    page: dict = page_of(1)

    def save(self):
        pass

    def open(self):
        self.editing = True

    def cancel(self):
        self.editing = False

    def goTo(self, n: int):
        self.page = page_of(n)
</script>"""


def test_kit_parity(tmp_path):
    """The kit fixture's markup on a Python page is the Go page's HTML, byte for byte."""
    d = ui_dir()
    fixture = d / "live" / "host" / "hosttest" / "kitpage" if d else None
    if fixture is None or not (fixture / "kit.html").is_file():
        pytest.skip("the ui module's kit fixture isn't found: set VUKA_UI_DIR")
    src = (fixture / "kit.vuka.html").read_text()
    end = src.index("</script>") + len("</script>")
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "index.vuka.html").write_text(HEADER + src[end:])
    (tmp_path / "app.py").write_text(textwrap.dedent("import vuka\n"))
    want = (fixture / "kit.html").read_text()
    with vuka.testing.start(tmp_path) as app:
        live = app.join("/")
        got = live.html[live.html.index('<main data-vk-id="') : live.html.index("</body>")]
        assert got == want
        live.close()
