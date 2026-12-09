"""Slots on live components, against vuka's slot goldens (vuka-lang/vuka#821,
#829): ``goldens/complang/slots.json`` is a copy of vuka's
``transpile/testdata/complang/slots.json``, each case a page placing
components and the ``<main>`` a Go build renders.

Here each Go component becomes a ``@vuka.component`` class with the same
markup: a ``string`` field a ``str`` prop, a ``vuka.Node`` a ``vuka.Slot``, a
``func(T, int) vuka.Node`` a ``vuka.Slot[T, int]``, ``Children`` the tag's
content (``{children}``). A live component's root carries its instance id
(``data-vk-id``), which a Go template component's hasn't: the comparison
drops it, and nothing else. The page holds the Go case's ``Page`` values.
"""

import json
import re
from pathlib import Path

import pytest
from conftest import needs_live_params

import vuka
import vuka.testing

pytestmark = [vuka.testing.requires_engine, needs_live_params]

GOLDENS = Path(__file__).parent / "goldens" / "complang"

PAGE = """<script lang="python">
import vuka


@vuka.live("/c{i}")
class Page{i}(vuka.Live):
    Title: str = "Page title"
    Count: int = 3
    Open: list = [{{"Title": "one"}}, {{"Title": "two"}}]
    People: list = [{{"Name": "Ann", "Email": "ann@x.io"}}, {{"Name": "Bob", "Email": "bob@x.io"}}]
    Orders: list = [{{"ID": 7, "Number": "A-7"}}, {{"ID": 9, "Number": "B-9"}}]
</script>
<main>
{page}
</main>
"""

_GO = re.compile(r"^(\w+)\s+(.+?)(\s+`[^`]*`)?$")


def python_field(line):
    """A Go struct field as a component class's annotation; None for the tag's content (Children)."""
    name, tp, tag = _GO.match(line.strip()).groups()
    if tag:
        raise NotImplementedError(f"the struct tag {tag.strip()}")
    if name == "Children":
        return None
    if tp == "ui.Node":
        return f"    {name}: vuka.Slot"
    m = re.fullmatch(r"func\((.*)\) ui\.Node", tp)
    if m:
        args = [a.strip() for a in m.group(1).split(",") if a.strip()]
        return f"    {name}: vuka.Slot[{', '.join('object' for _ in args)}]"
    simple = {"string": 'str = ""', "bool": "bool = False", "int": "int = 0"}
    if tp in simple:
        return f"    {name}: {simple[tp]}"
    if re.fullmatch(r"\[\]\w+", tp):
        return f"    {name}: list = []"
    raise NotImplementedError(f"the Go type {tp}")


def component(comp):
    cls = comp["name"][0].upper() + comp["name"][1:]
    fields = [f for f in (python_field(line) for line in comp["fields"].splitlines() if line.strip()) if f]
    markup = comp["markup"].replace("{Children}", "{children}")
    body = "\n".join(fields) or "    pass"
    return f'<script lang="python">\nimport vuka\n\n\n@vuka.component\nclass {cls}(vuka.Live):\n{body}\n</script>\n{markup}\n'


def build(c):
    """The case's components as live ones; NotImplementedError for what a Python component can't declare."""
    return {comp["name"]: component(comp) for comp in c["components"]}


#: A live component's content has no fallback yet: <slot:children> compiles to
#: a read of the engine's flag for content given, which the engine sets for a
#: template component's call alone (test_a_live_component_has_no_children_fallback).
NO_CHILDREN_FALLBACK = "<slot:children>"

CASES = []
for c in json.loads((GOLDENS / "slots.json").read_text()):
    if c["err"] or not c["components"]:
        continue
    if any(NO_CHILDREN_FALLBACK in comp["markup"] for comp in c["components"]):
        continue
    try:
        files = build(c)
    except NotImplementedError:
        continue  # repeated slots and struct tags (required): the Go suites'
    CASES.append((c, files))

_MAIN = re.compile(r"(?s)<main[^>]*>(.*)</main>")
_ID = re.compile(r' data-vk-id="c\d+"')


@pytest.fixture(scope="module")
def apps(tmp_path_factory):
    """One app per case: each case's components are its own."""
    out = []
    for i, (c, files) in enumerate(CASES):
        root = tmp_path_factory.mktemp(f"slots{i}")
        (root / "pages").mkdir()
        (root / "components").mkdir()
        for name, src in files.items():
            (root / "components" / f"{name}.vuka.html").write_text(src)
        (root / "pages" / "index.vuka.html").write_text(PAGE.format(i=i, page=c["page"]))
        out.append(root)
    return out


@pytest.mark.parametrize("i", range(len(CASES)), ids=[c["name"] for c, _ in CASES])
def test_a_slot_renders_as_go(apps, i):
    c, _ = CASES[i]
    with vuka.testing.start(apps[i], name="slots") as app:
        page = app.get(f"/c{i}")
        assert page.status == 200, page.html
        m = _MAIN.search(page.html)
        assert m, page.html
        assert _ID.sub("", m.group(1).strip()) == c["want"]


def test_a_live_component_has_no_children_fallback(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "components").mkdir()
    (tmp_path / "components" / "dialog.vuka.html").write_text(
        '<script lang="python">\nimport vuka\n\n\n@vuka.component\nclass Dialog(vuka.Live):\n    title: str = ""\n</script>\n'
        "<section><h2>{title}</h2><slot:children><p>Nothing to show.</p></slot:children></section>\n"
    )
    (tmp_path / "pages" / "index.vuka.html").write_text(PAGE.format(i=0, page='<components.Dialog title="Edit"/>'))
    with pytest.raises(vuka.VukaError, match=r"dialog.vuka.html:\d+: <slot:children> gives a fallback"):
        vuka.testing.start(tmp_path, name="slots")
