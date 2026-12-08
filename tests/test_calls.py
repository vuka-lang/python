"""Calls from markup, the host's side (``vuka._calls``): the engine's ``call`` answered."""

import dataclasses
import sys
import types

import pytest

import vuka
from vuka import _calls
from vuka._errors import HandlerError
from vuka._worker import Worker


@dataclasses.dataclass
class Box:
    n: int


class Money:
    label = "TZS"

    def __init__(self, c):
        self.c = c

    def fmt(self, code: str) -> str:
        return f"{code} {self.c}"


@pytest.fixture
def mod():
    m = types.ModuleType("callmod")
    m.new = lambda c: Money(c)
    m.add = lambda a, b: a + b
    m.typed = lambda x: x
    m.box = lambda: Box(3)
    m.CONST = 7
    m.items = lambda: {"a": [1, (2, 3)], "s": {1}}
    m.bad = lambda: object()

    async def slow(x):
        return Money(x)

    m.slow = slow

    def typed(n: int) -> int:
        return n + 1

    m.typed = typed
    m._hidden = 1
    sys.modules["callmod"] = m
    _calls.declared.add("callmod")
    yield m
    _calls.declared.discard("callmod")
    del sys.modules["callmod"]


def call(name, args=(), then=()):
    out = _calls.run({"name": name, "args": list(args), "then": list(then)})
    if hasattr(out, "result"):
        out = out.result(5)
    return out["value"]


def test_functions_constants_and_steps(mod):
    assert call("callmod.add", [1, 2]) == 3
    assert call("callmod.CONST") == 7
    assert call("callmod.new", [150], [{"name": "fmt", "args": ["TZS"]}]) == "TZS 150"
    assert call("callmod.new", [1], [{"name": "label", "field": True}]) == "TZS"
    assert call("callmod.box") == {"n": 3}
    assert call("callmod.box", then=[{"name": "n", "field": True}]) == 3
    assert call("callmod.items") == {"a": [1, [2, 3]], "s": [1]}


def test_async_functions_and_steps(mod):
    assert call("callmod.slow", [9], [{"name": "fmt", "args": ["x"]}]) == "x 9"


def test_arguments_follow_annotations(mod):
    assert call("callmod.typed", [4]) == 5
    with pytest.raises(HandlerError, match=r"argument 1"):
        call("callmod.typed", ["x"])


@pytest.mark.parametrize(
    "name, args, code, msg",
    [
        ("nomod.f", [], "unknown_function", "isn't callable: its module isn't in a page's imports="),
        ("callmod.nope", [], "unknown_function", "isn't a public member"),
        ("callmod._hidden", [], "unknown_function", "isn't a public member"),
        ("callmod.add", [1], "call_failed", "missing a required argument"),
        ("callmod.CONST", [1], "call_failed", "takes no arguments"),
        ("callmod.bad", [], "call_failed", "isn't data"),
    ],
)
def test_errors(mod, name, args, code, msg):
    with pytest.raises(HandlerError) as e:
        call(name, args)
    assert e.value.code == code and msg in e.value.message


def test_a_step_into_nothing_or_private(mod):
    with pytest.raises(HandlerError, match="has no value"):
        _calls.step(None, {"name": "x"})
    with pytest.raises(HandlerError, match="is private"):
        _calls.step(Money(1), {"name": "_x", "field": True})


def test_imports_names_modules(mod):
    assert _calls.imports_of([mod], "w") == {"callmod": "callmod"}
    assert _calls.imports_of({"cm": "callmod"}, "w") == {"cm": "callmod"}
    with pytest.raises(vuka.VukaError, match="which doesn't import"):
        _calls.imports_of(["no_such_module_x"], "w")
    with pytest.raises(vuka.VukaError, match="lists modules"):
        _calls.imports_of([3], "w")


def test_computed_methods_are_no_events(mod):
    @vuka.live("/x", imports=[mod])
    class P(vuka.Live):
        fee: int = 5

        @vuka.computed
        def total(self, extra: int = 0) -> int:
            self.fee = 99  # dropped
            return self.fee + extra

        @vuka.computed
        async def later(self) -> int:
            return self.fee * 2

        def go(self):
            pass

    spec = P.__vuka__
    assert list(spec.events) == ["go"]
    assert sorted(spec.computed) == ["later", "total"]
    assert spec.imports == {"callmod": "callmod"}
    w = Worker({"P": spec})

    def call_self(name, args=(), then=()):
        out = w.handle(
            "call", {"self": True, "component": "P", "state": {"fee": 5}, "name": name, "args": list(args), "then": list(then)}
        )
        return (out.result(5) if hasattr(out, "result") else out)["value"]

    assert call_self("total") == 99
    assert call_self("total", [1]) == 100
    assert call_self("later") == 10
    with pytest.raises(HandlerError, match="no computed method"):
        w.handle("call", {"self": True, "component": "P", "state": {}, "name": "go"})
    with pytest.raises(HandlerError, match=r"call_failed|takes"):
        call_self("total", [1, 2, 3])


def test_a_computed_method_is_not_an_event_name_clash():
    with pytest.raises(vuka.VukaError, match="both computed and a field"):

        @vuka.live("/y")
        class Q(vuka.Live):
            total: int = 0

            @vuka.computed
            def total(self):  # noqa: F811
                return 1
