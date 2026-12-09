import json
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
EXAMPLE = ROOT / "examples" / "counter"


def fixture_compiler(markup: str, filename: str, display: str, **_):
    """IR from tests/fixtures/ir/<page>.ir.json: unit tests never need the vuka binary."""
    name = filename[: -len(".vuka.html")]
    return json.loads((FIXTURES / "ir" / f"{name}.ir.json").read_text())


def stub_compiler(ir):
    """A compiler answering every page with ``ir``."""

    def compile_ir(markup, filename, display, **_):
        return ir

    return compile_ir


@pytest.fixture
def write_page(tmp_path):
    """write_page("rooms/view", header, markup) -> the page's path under tmp_path/pages."""

    def write(rel: str, header: str, markup: str = "<div></div>\n") -> Path:
        p = tmp_path / "pages" / f"{rel}.vuka.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('<script lang="python">\n' + textwrap.dedent(header).lstrip("\n") + "</script>\n\n" + markup)
        return p

    return write


@pytest.fixture(autouse=True)
def _providers():
    """Each test's @vuka.provide registrations end with it."""
    from vuka import _di

    snap = _di.registry.snapshot()
    yield
    _di.registry.restore(snap)


def _compiler():
    """The vuka compiler the end-to-end tests run (VUKA_BIN, as vuka.run() finds it); None without one."""
    try:
        from vuka._run import _binary

        return _binary("VUKA_BIN", None, "vuka")
    except Exception:  # noqa: BLE001 — no compiler: the end-to-end tests skip anyway
        return None


def _ir_says(args, want):
    import subprocess
    import tempfile

    vuka_bin = _compiler()
    if vuka_bin is None:
        return False
    with tempfile.TemporaryDirectory() as d:
        try:
            r = subprocess.run([vuka_bin, "ir", *args, "-components", d], capture_output=True, text=True, timeout=60)
        except OSError:
            return False
    return want in (r.stdout + r.stderr)


def compiler_takes_slots():
    """Whether the compiler declares a live component's slots, scoped slots, markup methods
    (``name:html``) and signals (vuka-lang/vuka, the v2.29.0 ``vuka ir -live`` params)."""
    return _ir_says(["-live", '[{"name":"components.X","params":[{"name":"a","type":"slot","args":1}]}]'], "no component components.X")


def compiler_has_kit(component, prop=None, kind=None):
    """Whether the compiler's ui kit has ``component`` (and its ``prop``, of ``kind``): ``vuka ir -kit``."""
    import subprocess

    vuka_bin = _compiler()
    if vuka_bin is None:
        return False
    try:
        r = subprocess.run([vuka_bin, "ir", "-kit"], capture_output=True, text=True, timeout=60)
        kit = json.loads(r.stdout)
    except (OSError, ValueError):
        return False
    for c in kit.get("components") or []:
        if c.get("name") == component:
            return prop is None or any(
                p.get("name") == prop and (kind is None or p.get("kind") == kind) for p in c.get("props") or []
            )
    return False


#: tests of what vuka ir -live declares since v2.29.0 (slot params, name:html methods, a live component's signals)
needs_live_params = pytest.mark.skipif(
    not compiler_takes_slots(), reason="the vuka compiler doesn't declare a live component's slots (vuka ir -live params of type slot)"
)
