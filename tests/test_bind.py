"""Bound fields and element reads (vuka-lang/vuka#639): ``vuka.Bind[T]``,
``on_change(self, changed)``, the manifest's ``bind`` and ``on_change``,
the ``change`` call and the ``bind`` cap."""

from datetime import timedelta

import pytest

import vuka
from conftest import stub_compiler
from vuka import VukaError
from vuka._app import load_app
from vuka._di import Container, Graph, provide
from vuka._worker import Worker

FRUITS = ["apple", "apricot", "banana", "cherry"]


def search_spec(on_change=True):
    @vuka.live("/")
    class Search(vuka.Live):
        q: vuka.Bind[str] = vuka.Bind(debounce=300)
        tag: vuka.Bind[vuka.Url[str]] = "all"
        n: vuka.Bind[int] = vuka.Bind(5)
        shown: list = []

        def pick(self, id: int, label: str):
            self.shown = [f"{id}:{label}"]

    @vuka.live("/")
    class Watched(Search):
        def on_change(self, changed):
            self.shown = [f for f in FRUITS if f.startswith(self.q)] + [",".join(changed)]

    return (Watched if on_change else Search).__vuka__


def test_bind_fields_in_the_manifest():
    spec = search_spec(on_change=False)
    c = spec.manifest()
    assert c["state"]["q"] == {"kind": "string", "bind": {"debounce": 300}}
    assert c["state"]["tag"] == {"kind": "string", "url": "tag", "bind": {"debounce": 0}}
    assert c["state"]["n"] == {"kind": "int", "bind": {"debounce": 0}}
    assert c["state"]["shown"] == {"kind": "any"}
    assert "on_change" not in c
    inst = spec.new({}, "mount")
    assert (inst.q, inst.tag, inst.n) == ("", "all", 5)


def test_on_change_in_the_manifest():
    c = search_spec().manifest()
    assert c["on_change"] is True
    assert "on_change" not in c["events"]


def test_debounce_forms():
    @vuka.live("/")
    class A(vuka.Live):
        a: vuka.Bind(debounce=250)[str] = ""
        b: vuka.Bind[float] = vuka.Bind(1.5, debounce=timedelta(seconds=1))

    s = A.__vuka__.fields
    assert (s["a"].bind, s["a"].default) == (250, "")
    assert (s["b"].bind, s["b"].default) == (1000, 1.5)


@pytest.mark.parametrize(
    "body, match",
    [
        ("q: str = vuka.Bind(debounce=1)", r"annotate it vuka.Bind\[str\]"),
        ("q: vuka.Bind(debounce=1)[str] = vuka.Bind(debounce=2)", "two debounces"),
        ("q: vuka.Bind[str] = vuka.Bind(debounce=-1)", "number of milliseconds"),
        ("q: str = ''\n    def on_change(self, changed): pass", "binds none"),
        ("q: vuka.Bind[str] = ''\n    def on_change(self): pass", r"on_change\(self, changed\)"),
    ],
)
def test_bind_errors(body, match):
    src = f"import vuka\n@vuka.live('/')\nclass P(vuka.Live):\n    {body}\n"
    with pytest.raises(VukaError, match=match):
        exec(compile(src, "<page>", "exec"), {})


def test_change_call_runs_on_change():
    spec = search_spec()
    w = Worker({"Search": spec})
    r = w.handle("change", {"component": "Search", "session": "s1", "state": {"q": "ap", "n": 5}, "changed": ["q"]})
    assert r["state"]["shown"] == ["apple", "apricot", "q"]
    assert r["state"]["q"] == "ap"


def test_change_without_a_hook_passes_the_state_through():
    w = Worker({"Search": search_spec(on_change=False)})
    st = {"q": "x", "n": 1}
    assert w.handle("change", {"component": "Search", "state": st, "changed": ["q"]}) == {"state": st}


def test_change_bad_params():
    w = Worker({"Search": search_spec()})
    with pytest.raises(Exception, match="changed must be a list"):
        w.handle("change", {"component": "Search", "state": {}, "changed": "q"})


def test_on_change_is_injected_and_may_be_async():
    class Fruits:
        def matching(self, q):
            return [f for f in FRUITS if f.startswith(q)]

    @provide
    def fruits() -> Fruits:
        return Fruits()

    @vuka.live("/")
    class Search(vuka.Live):
        q: vuka.Bind[str] = ""
        shown: list = []

        async def on_change(self, changed, fruits: Fruits, ctx: vuka.Context):
            self.shown = fruits.matching(self.q) + [ctx.call]

    spec = Search.__vuka__
    w = Worker({"Search": spec}, container=Container(Graph.build({"Search": spec})))
    r = w.handle("change", {"component": "Search", "session": "s", "state": {"q": "b"}, "changed": ["q"]})
    if not isinstance(r, dict):
        r = r.result(timeout=5)
    assert r["state"]["shown"] == ["banana", "change"]


IR_BIND = {
    "s": ["<input", "><button", ">x</button>"],
    "d": [
        {"t": "bindvalue", "field": "q", "pace": None},
        {"t": "send", "event": "pick", "on": "click", "args": [{"el": {"attr": "data-id"}}, {"el": "value"}]},
    ],
}


HEADER = """import vuka


@vuka.live()
class Index(vuka.Live):
    FIELD

    def pick(self, id: int, label: str):
        pass
HOOK"""
MARKUP = "<input bind:value={q}/>\n<button onClick={pick(this.dataId, this.value)}>x</button>\n"


def test_markup_bind_checks(write_page, tmp_path):
    def page(field, hook=""):
        write_page("index", HEADER.replace("FIELD", field).replace("HOOK", hook), MARKUP)

    page('q: str = ""')
    with pytest.raises(VukaError) as e:
        load_app(tmp_path / "pages", stub_compiler(IR_BIND))
    assert str(e.value).endswith(
        "index.vuka.html:13: the markup binds q (bind:value={q}), but Index.q isn't bound: mark it q: vuka.Bind[str]"
    )

    page('qq: vuka.Bind[str] = ""')
    with pytest.raises(VukaError, match=r'but q isn\'t a field of Index \(did you mean "qq"\?\)'):
        load_app(tmp_path / "pages", stub_compiler(IR_BIND))

    page('q: vuka.Bind[str] = ""')
    app = load_app(tmp_path / "pages", stub_compiler(IR_BIND))
    assert app.caps() == []
    assert app.manifest["components"][0]["state"]["q"] == {"kind": "string", "bind": {"debounce": 0}}

    page('q: vuka.Bind[str] = ""', "\n    def on_change(self, changed):\n        pass\n")
    app = load_app(tmp_path / "pages", stub_compiler(IR_BIND))
    assert app.caps() == ["bind"]
    assert app.manifest["components"][0]["on_change"] is True
