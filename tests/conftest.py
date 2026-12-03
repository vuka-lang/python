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
