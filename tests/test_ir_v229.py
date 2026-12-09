"""The v2.29.0 IR and declarations, without the binaries: the startup check
reads each new node by its shape (the trees here are the compiler's own
output for the markup beside each), and the manifest declares what the
engine takes (vuka-lang/vuka#800, #807, #821, #825, #827, #829)."""

import dataclasses
import datetime

import pytest
from conftest import stub_compiler

import vuka
from vuka import _ir
from vuka._app import load_app
from vuka._components import declaration
from vuka._errors import VukaError
from vuka._forms import clean, form_spec
from vuka._live import build_spec, coerce

HEADER = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    n: int = 3
    rows: list = []
    tab: vuka.State(sync=True)[str] = "all"
    open: vuka.State[bool] = False

    def pick(self, i: int):
        pass
"""


def load(write_page, ir, header=HEADER):
    d = write_page("index", header).parent
    return load_app(d, stub_compiler(ir))


def tree(*d):
    return {"s": [""] * (len(d) + 1), "d": list(d)}


# for i := range n { <li>{i}</li> }  /  for i, r := range rows { <li key={r.id} class="row">{i}:{r.name}</li> }
COUNT = tree({"t": "for", "count": ["n"], "as": "i", "key": None, "tree": tree({"t": "v", "p": ["i"], "esc": "text"})})
INDEX = tree(
    {
        "t": "for",
        "over": ["rows"],
        "as": "r",
        "index": "i",
        "keyat": [0, 3],
        "key": ["id"],
        "tree": tree({"t": "v", "p": ["i"], "esc": "text"}, {"t": "v", "p": ["r", "name"], "esc": "text"}),
    }
)
# total := n * 2  <p>{total}</p>
LET = tree(
    {"t": "let", "name": "total", "x": {"op": "*", "args": [{"p": ["n"]}, {"lit": 2}]}},
    {"t": "v", "p": ["total"], "esc": "text"},
)


@pytest.mark.parametrize("ir", [COUNT, INDEX, LET], ids=["count", "index", "let"])
def test_names_a_loop_or_statement_binds_are_no_fields(write_page, ir):
    app = load(write_page, ir)
    assert app.manifest["components"][0]["ir"] == ir


def test_a_count_reads_its_path(write_page):
    bad = tree({"t": "for", "count": ["m"], "as": "_", "key": None, "tree": tree()})
    with pytest.raises(VukaError, match="reads m, but m isn't a field"):
        load(write_page, bad)


def test_a_let_binds_only_after_it(write_page):
    early = tree({"t": "v", "p": ["total"], "esc": "text"}, LET["d"][0])
    with pytest.raises(VukaError, match="reads total"):
        load(write_page, early)


def test_a_slot_tree_is_the_callers(write_page):
    # <components.X><slot:row let={r}><b onClick={nope(r.id)}>{r.x}</b></slot:row></components.X>, as the args the call holds
    call = {
        "t": "call",
        "component": "components.X",
        "args": {"row": {"slot": {"tree": tree({"t": "send", "event": "nope", "args": [["r", "id"]]}), "let": ["r"]}}},
        "children": None,
    }
    assert list(_ir.events(tree(call))) == ["nope"]
    assert list(_ir.paths(tree(call))) == []


def test_sigval_names_a_synced_signal(write_page):
    ok = tree({"t": "let", "name": "t", "x": {"sigval": ["tab"]}}, {"t": "v", "p": ["t"], "esc": "text"})
    load(write_page, ok)
    unsynced = tree({"t": "let", "name": "t", "x": {"sigval": ["open"]}})
    with pytest.raises(VukaError, match="sync it"):
        load(write_page, unsynced)


def test_new_nodes_by_shape():
    nodes = tree(
        {"t": "icon", "name": "x", "class": "w-4"},
        {"t": "show", "x": {"sig": ["open"]}, "as": "attr"},
        {"t": "bclass", "parts": [{"lit": "a"}], "on": {"on": {"sig": ["open"]}}},
        {"t": "lazy", "when": {"sig": ["open"]}, "tree": tree({"t": "v", "p": ["n"]}), "init": tree({"t": "js", "on": "vkinit", "ops": []})},
        {"t": "spread", "p": ["Attrs"], "tag": "input", "mode": "all"},
        {"t": "call", "component": "components.Card", "args": {}, "children": None, "fwd": [{"name": "title", "x": ["n"]}]},
    )
    assert list(_ir.signal_paths(nodes)) == [["open"], ["open"], ["open"]]
    assert ["n"] in list(_ir.paths(nodes)) and ["Attrs"] in list(_ir.paths(nodes))


COMPONENT = """
import vuka

@vuka.component
class Panel(vuka.Live):
    title: str = ""
    body: vuka.Html = vuka.Html("")
    actions: vuka.Slot
    row: vuka.Slot[dict, int]
"""


def test_slots_are_declared_and_no_state():
    ns: dict = {}
    exec(COMPONENT, ns)
    spec = build_spec(ns["Panel"], None, None, None, embedded=True)
    spec.name = "components.Panel"
    assert spec.slots == {"actions": None, "row": 2}
    assert "actions" not in spec.fields and "row" not in spec.fields
    assert declaration(spec) == {
        "name": "components.Panel",
        "params": [
            {"name": "title", "type": "string"},
            {"name": "body", "type": "html"},
            {"name": "actions", "type": "slot"},
            {"name": "row", "type": "slot", "args": 2},
        ],
    }
    spec.ir = tree({"t": "children"}, {"t": "cslot", "p": ["actions"], "fallback": None})
    m = spec.manifest()
    assert m["slots"] == ["actions", "row"] and m["children"] is True


def test_signal_options_in_the_manifest():
    ns: dict = {}
    exec(
        """
import vuka

@vuka.live("/")
class P(vuka.Live):
    tab: vuka.State(sync=True, keep="tab", notify="seen", throttle=50)[str] = "a"

    def seen(self, v: str):
        pass
""",
        ns,
    )
    spec = ns["P"].__vuka__
    assert spec.manifest()["state"]["tab"] == {
        "kind": "signal", "initial": "a", "sync": True, "keep": "tab", "notify": {"event": "seen", "throttle": 50}
    }  # fmt: skip
    inst = spec.new({}, "event", signals={"tab": "b"})
    assert inst.tab == "b"
    inst.tab = "c"
    assert spec.extras(inst)["signals"] == {"tab": "c"}


@dataclasses.dataclass
class Booking:
    day: datetime.date = vuka.field()
    starts: datetime.datetime | None = vuka.field()
    photo: vuka.FormFile | None = vuka.field(accept="image/*", max_size=100)
    email: str = vuka.field(widget="email")

    def clean_email(self, live=False):
        return None if live else "Taken"

    def clean(self):
        return {"": "Fix it"}


def test_dates_files_and_clean_in_the_form_spec():
    fs = form_spec("P", "f", Booking)
    by = {d["name"]: d for d in fs.decl}
    assert by["day"] == {"name": "day", "kind": "date", "widget": "date"}
    assert by["starts"] == {"name": "starts", "kind": "date", "optional": True, "widget": "datetime-local"}
    assert by["photo"] == {"name": "photo", "kind": "file", "accept": "image/*", "max_size": 100}
    assert by["email"]["clean"] is True and fs.manifest()["clean"] is True
    v = coerce({"day": "2026-12-08", "starts": "2026-12-08T14:30", "photo": {"name": "a.png", "size": 3, "type": "image/png"}, "email": "x"}, Booking, "f")
    assert v.day == datetime.date(2026, 12, 8) and v.starts == datetime.datetime(2026, 12, 8, 14, 30)
    assert v.photo.name == "a.png" and v.photo.json() == {"name": "a.png", "size": 3, "type": "image/png"}


def test_the_clean_call():
    class W:
        def _spec(self, params):
            class S:
                name = "P"
                fields = {}
                row_forms = {"f": form_spec("P", "f", Booking)}

            return S

    vals = {"day": "2026-12-08", "email": "x"}
    assert clean(W(), {"form": "f", "field": "email", "values": vals}) == {"errors": {"email": ["Taken"]}}
    assert clean(W(), {"form": "f", "field": "email", "values": vals, "live": True}) == {"errors": {}}
    assert clean(W(), {"form": "f", "values": vals}) == {"errors": {"": ["Fix it"]}}


def test_row_forms_are_declared():
    ns: dict = {"Booking": Booking}
    exec(
        """
import vuka

@vuka.live("/")
class P(vuka.Live):
    edit: vuka.RowForm[Booking]

    def save(self, id: int, f: Booking):
        pass
""",
        ns,
    )
    m = ns["P"].__vuka__.manifest()
    assert m["row_forms"]["edit"]["type"] == "Booking" and "edit" not in m["state"]


def test_html_methods_are_declared():
    ns: dict = {}
    exec(
        """
import vuka

@vuka.live("/")
class P(vuka.Live):
    @vuka.computed
    def lead(self) -> vuka.Html:
        return vuka.Html("<b>x</b>")

    @vuka.computed
    def plain(self) -> str:
        return "x"
""",
        ns,
    )
    assert ns["P"].__vuka__.manifest()["html_methods"] == ["lead"]
