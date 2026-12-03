from dataclasses import dataclass
from typing import Optional

import pytest

import vuka
from vuka import VukaError
from vuka._errors import HandlerError
from vuka._live import bind_args, coerce


def spec_of(cls):
    return cls.__vuka__


def test_fields_kinds_and_url():
    @vuka.live("/items/{id}", key="")
    class Item(vuka.Live):
        id: vuka.Url[int] = 0
        category: vuka.Url("cat")[str] = "all"
        price: float = 1.5
        flag: bool = False
        name: str = ""
        maybe: Optional[int] = None
        tags: list = []
        meta: dict = {}
        _private: int = 3

        def set_category(self, c: str):
            self.category = c

    s = spec_of(Item)
    assert {n: f.manifest() for n, f in s.fields.items()} == {
        "id": {"kind": "int", "url": "id"},
        "category": {"kind": "string", "url": "cat"},
        "price": {"kind": "float"},
        "flag": {"kind": "bool"},
        "name": {"kind": "string"},
        "maybe": {"kind": "int"},
        "tags": {"kind": "any"},
        "meta": {"kind": "any"},
    }
    assert s.key == "" and s.manifest()["key"] == {"const": ""}
    assert list(s.events) == ["set_category"]


def test_events_exclude_private_and_lifecycle():
    @vuka.live("/x", subscribe="t")
    class X(vuka.Live):
        n: int = 0

        def mount(self):
            pass

        def info(self, topic, data):
            pass

        def _helper(self):
            pass

        @staticmethod
        def util():
            pass

        @property
        def double(self):
            return self.n * 2

        def go(self):
            pass

    assert list(spec_of(X).events) == ["go"]
    assert spec_of(X).has_mount and spec_of(X).has_info and not spec_of(X).has_update


def test_update_is_a_lifecycle_hook():
    @vuka.live("/u/{id}")
    class U(vuka.Live):
        id: vuka.Url[int] = 0

        def update(self):
            pass

        def go(self):
            pass

    assert list(spec_of(U).events) == ["go"] and spec_of(U).has_update

    with pytest.raises(VukaError, match=r"U2.update has the wrong parameters: it is called as update\(self\)"):

        @vuka.live("/u2")
        class U2(vuka.Live):
            def update(self, url):
                pass


def test_absent_key_is_not_in_the_manifest():
    @vuka.live("/k")
    class K(vuka.Live):
        pass

    assert "key" not in spec_of(K).manifest()


def test_key_method_is_a_v0_limitation():
    with pytest.raises(VukaError, match=r"computed broadcast key \(a key\(self\) method\) isn't supported in v0"):

        @vuka.live("/r")
        class R(vuka.Live):
            room: str = ""

            def key(self):
                return self.room


def test_key_method_and_decorator_key():
    with pytest.raises(VukaError, match="E0316"):

        @vuka.live("/r", key="x")
        class R(vuka.Live):
            def key(self):
                return "x"


def test_non_string_key():
    with pytest.raises(VukaError, match="key must be a string constant, not int 3"):

        @vuka.live("/r", key=3)
        class R(vuka.Live):
            pass


def test_subscribe_template_checked():
    with pytest.raises(VukaError, match=r'reads \{rom\}, which isn\'t a field of R \(did you mean "room"\?\)'):

        @vuka.live("/r", subscribe=("all", "room:{rom}"))
        class R(vuka.Live):
            room: str = ""


def test_subscribe_expanded_at_mount():
    @vuka.live("/r/{room}", subscribe=("all", "room:{room}"))
    class R(vuka.Live):
        room: vuka.Url[str] = "lobby"

        def mount(self):
            self.subscribe("extra", "all")

    s = spec_of(R)
    inst = s.new({"room": "kitchen"}, "mount")
    inst.mount()
    assert s.topics(inst) == ["all", "room:kitchen", "extra"]


def test_url_field_needs_a_scalar_kind():
    with pytest.raises(VukaError, match="a vuka.Url field binds from the URL"):

        @vuka.live("/r")
        class R(vuka.Live):
            ids: vuka.Url[list] = []


def test_prop_is_reserved():
    with pytest.raises(VukaError, match="embedded live components"):
        vuka.Prop[int]
    with pytest.raises(VukaError, match="embedded live components"):
        from vuka import Prop  # noqa: F401


def test_state_is_a_signal():
    from vuka import State  # importable now

    @vuka.live("/panel")
    class Panel(vuka.Live):
        count: int = 0
        open: State[bool] = False
        tab: vuka.State[str] = "home"
        draft: vuka.State[dict] = {"title": ""}

        def inc(self):
            self.count += 1

    s = spec_of(Panel)
    assert set(s.fields) == {"count"}
    assert s.signals == {"open": False, "tab": "home", "draft": {"title": ""}}
    assert s.manifest()["state"] == {
        "count": {"kind": "int"},
        "open": {"kind": "signal", "initial": False},
        "tab": {"kind": "signal", "initial": "home"},
        "draft": {"kind": "signal", "initial": {"title": ""}},
    }
    assert s.events.keys() == {"inc"}
    inst = s.new({"count": 2}, "event")
    assert s.dump(inst) == {"count": 2}  # a signal is never in the host's state
    with pytest.raises(
        VukaError, match="Panel.open is a vuka.State signal: the browser keeps it, so a handler can't read it"
    ):
        _ = inst.open
    with pytest.raises(VukaError, match="can't write it"):
        inst.open = True
    assert isinstance(Panel.open, vuka._fields.SignalField)


def test_state_handler_reading_a_signal_raises_clearly():
    @vuka.live("/peek")
    class Peek(vuka.Live):
        open: vuka.State[bool] = False

        def look(self):
            return self.open

    s = spec_of(Peek)
    with pytest.raises(VukaError, match="Peek.open is a vuka.State signal"):
        s.event("look")(s.new({}, "event"))


def test_state_errors():
    with pytest.raises(VukaError, match="binds from no URL"):

        @vuka.live("/a")
        class A(vuka.Live):
            tab: vuka.State[vuka.Url[str]] = "x"

    with pytest.raises(VukaError, match="initial value in the browser, so it is JSON"):

        @vuka.live("/b")
        class B(vuka.Live):
            when: vuka.State[object] = object()

    with pytest.raises(VukaError, match="both a field and a method"):

        @vuka.live("/c")
        class C(vuka.Live):
            open: vuka.State[bool] = False

            def open(self):  # noqa: F811
                pass

    with pytest.raises(VukaError, match="isn't a field of D"):

        @vuka.live("/d", subscribe="room:{open}")
        class D(vuka.Live):
            open: vuka.State[bool] = False


def test_must_inherit_live():
    with pytest.raises(VukaError, match="must inherit vuka.Live"):

        @vuka.live("/r")
        class R:
            pass


def test_mount_signature():
    with pytest.raises(VukaError, match=r"called as mount\(self\)"):

        @vuka.live("/r")
        class R(vuka.Live):
            def mount(self, x):
                pass


def test_async_handlers_accepted_async_generators_refused():
    @vuka.live("/r")
    class R(vuka.Live):
        async def mount(self):
            pass

        async def go(self, n: int):
            pass

    assert R.__vuka__.has_mount and "go" in R.__vuka__.events
    with pytest.raises(VukaError, match="go is an async generator; an event handler is a def or an async def"):

        @vuka.live("/r2")
        class R2(vuka.Live):
            async def go(self):
                yield 1

    with pytest.raises(VukaError, match="mount is an async generator"):

        @vuka.live("/r3")
        class R3(vuka.Live):
            async def mount(self):
                yield 1


def test_dump_checks_kinds():
    @vuka.live("/d")
    class D(vuka.Live):
        n: int = 0
        f: float = 0.0
        s: str = ""
        items: list = []

    spec = spec_of(D)
    inst = spec.new({"n": 2.0, "f": 3}, "event")
    assert inst.n == 2 and isinstance(inst.n, int) and inst.f == 3.0 and isinstance(inst.f, float)
    inst.items.append({"id": 1})
    assert spec.dump(inst) == {"n": 2, "f": 3.0, "s": "", "items": [{"id": 1}]}
    # the default list is copied per instance
    assert spec.new({}, "event").items == []
    inst.s = 5
    with pytest.raises(vuka.UserError, match=r"D.s is a string field, but holds int 5"):
        spec.dump(inst)
    inst.s, inst.items = "", [object()]
    with pytest.raises(vuka.UserError, match=r"D.items\[0\] holds object"):
        spec.dump(inst)


@dataclass
class Form:
    text: str
    count: int = 1


@pytest.mark.parametrize(
    "value,tp,want",
    [
        (3, int, 3),
        (3.0, int, 3),
        ("42", int, 42),
        (2, float, 2.0),
        ("2.5", float, 2.5),
        (1, str, "1"),
        (True, str, "true"),
        ("on", bool, True),
        ("false", bool, False),
        (0, bool, False),
        (None, Optional[int], None),
        ("7", Optional[int], 7),
        (["1", 2], list[int], [1, 2]),
        ({"a": "1"}, dict[str, int], {"a": 1}),
        ({"text": "hi", "count": "3", "extra": "x"}, Form, Form("hi", 3)),
        ({"text": "hi"}, Form, Form("hi", 1)),
        ({"any": 1}, dict, {"any": 1}),
        ([1, "x"], list, [1, "x"]),
    ],
)
def test_coerce(value, tp, want):
    assert coerce(value, tp, "X.m(a)") == want


@pytest.mark.parametrize(
    "value,tp,msg",
    [
        ("x", int, "X.m(a): 'x' isn't a int"),
        (True, int, "X.m(a): True isn't a int"),
        (2.5, int, "X.m(a): 2.5 isn't a int"),
        ("maybe", bool, "X.m(a): 'maybe' isn't a bool"),
        ([1], str, "X.m(a): [1] isn't a str"),
        (None, int, "X.m(a): None isn't a int"),
        ({"count": 2}, Form, "X.m(a): the field 'text' is missing"),
    ],
)
def test_coerce_errors(value, tp, msg):
    with pytest.raises(HandlerError) as e:
        coerce(value, tp, "X.m(a)")
    assert e.value.code == "bad_args" and str(e.value) == msg


def test_bind_args_counts():
    @vuka.live("/b")
    class B(vuka.Live):
        def two(self, a: int, b: str = "x"):
            pass

        def many(self, *xs: int):
            pass

    s = spec_of(B)
    assert bind_args("B", s.events["two"], ["1"]) == [1]
    assert bind_args("B", s.events["two"], [1, 2]) == [1, "2"]
    assert bind_args("B", s.events["many"], ["1", 2]) == [1, 2]
    with pytest.raises(HandlerError, match=r"B.two takes 2 arguments \(a, b\); the page sent 0"):
        bind_args("B", s.events["two"], [])
    with pytest.raises(HandlerError, match="the page sent 3"):
        bind_args("B", s.events["two"], [1, 2, 3])
