"""Live components, the SDK's side: what a ``@vuka.component`` class declares."""

import pytest

import vuka
from vuka import _components
from vuka._live import registry


def test_public_fields_are_props_and_underscore_fields_state():
    @vuka.component
    class Tally(vuka.Live):
        start: int = 0
        tags: list = []
        _n: int = 0
        _log: dict = {}

        def inc(self):
            self._n += 1

        def mount(self):
            self._n = self.start

    spec = Tally.__vuka__
    assert spec.embedded and spec.route is None
    assert [f.name for f in spec.fields.values() if f.prop] == ["start", "tags"]
    assert [f.name for f in spec.fields.values() if not f.prop] == ["_n", "_log"]
    assert sorted(spec.events) == ["inc"]
    m = spec.manifest()
    assert m["embedded"] is True
    assert m["state"]["start"] == {"kind": "int", "prop": True}
    assert m["state"]["_n"] == {"kind": "int"}
    assert _components.declaration(spec)["params"] == [
        {"name": "start", "type": "int"},
        {"name": "tags", "type": "list"},
    ]
    inst = spec.new({"start": 4, "_n": 7}, "event")
    assert (inst.start, inst._n, inst._log) == (4, 7, {})
    inst.inc()
    assert spec.dump(inst)["_n"] == 8
    registry.remove(spec)


@pytest.mark.parametrize(
    "field",
    ["a: vuka.Url[int] = 0", "a: vuka.Bind[str] = vuka.Bind()", "a: vuka.Upload", "a: vuka.Stream[dict]"],
)
def test_page_only_fields_are_refused(field):
    ns: dict = {"vuka": vuka}
    with pytest.raises(vuka.VukaError, match="belongs to pages"):
        exec(f"@vuka.component\nclass C(vuka.Live):\n    {field}\n", ns)  # noqa: S102


def test_a_page_keeps_underscore_fields_out_of_its_state():
    @vuka.live("/zz")
    class P(vuka.Live):
        a: int = 0
        _cache: dict = {}

    assert list(P.__vuka__.fields) == ["a"]
    registry.remove(P.__vuka__)


PAIR = """\
import vuka


@vuka.component
class Row(vuka.Live):
    a: int = 0
    _n: int = {n}
"""


def test_an_edit_of_the_class_file_reloads_the_component(tmp_path):
    from vuka import _templates, _watch

    comps = tmp_path / "components"
    comps.mkdir()
    (tmp_path / "pages").mkdir()
    md, py = comps / "row.vuka.html", comps / "row.py"
    md.write_text("<p>{a}{_n}</p>\n")
    py.write_text(PAIR.format(n=1))

    def compile_ir(markup, filename, display, **kw):
        return [] if "templates" in kw else {"s": ["<p></p>"], "d": []}

    first = _templates.load_templates(comps, compile_ir)
    assert first.live["components.Row"].fields["_n"].default == 1
    assert _templates.load_templates(comps, compile_ir, previous=first) is first
    py.write_text(PAIR.format(n=2))
    second = _templates.load_templates(comps, compile_ir, previous=first)
    assert second is not first and second.live["components.Row"].fields["_n"].default == 2

    assert py.resolve() in _watch.watched(tmp_path / "pages", tmp_path)
    ch = _watch.Changes(frozenset(), frozenset(), frozenset({py.resolve()}))
    p = _watch.plan(ch, pages_dir=tmp_path / "pages", main_file=None)
    assert p is not None and p.kind == "pages" and py.resolve() in p.pages
    for spec in list(_components._live.registry):
        if spec.embedded:
            _components._live.registry.remove(spec)
