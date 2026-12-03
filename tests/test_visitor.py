"""vuka.Visitor: the call's visitor read from its params, its writes as the result's session."""

import pytest

import vuka
from vuka import _di
from vuka._guard import GuardContext
from vuka._live import build_spec
from vuka._visitor import Visitor, visitor_of, with_writes
from vuka._worker import Worker


def test_visitor_reads_and_writes():
    v = visitor_of({"visitor": {"id": "ab12", "values": {"cart": 2, "user_id": 7}, "user": None}}, "event")
    assert v.id == "ab12" and v.user is None
    assert v["cart"] == 2 and v.get("missing") is None and "user_id" in v and len(v) == 2
    assert v.writes() is None
    v["cart"] = 3
    del v["user_id"]
    v["note"] = {"a": [1, 2]}
    assert dict(v) == {"cart": 3, "note": {"a": [1, 2]}}
    assert v.writes() == {"set": {"cart": 3, "note": {"a": [1, 2]}}, "delete": ["user_id"]}
    v["user_id"] = 8  # set after delete: a set
    assert v.writes() == {"set": {"cart": 3, "note": {"a": [1, 2]}, "user_id": 8}}
    with pytest.raises(KeyError):
        del v["nothing"]


def test_visitor_rules():
    with pytest.raises(vuka.VukaError, match="info and guards read it"):
        visitor_of({"visitor": {"id": "x", "values": {}}}, "info")["a"] = 1
    with pytest.raises(vuka.VukaError, match="needs an HTTP response"):
        visitor_of({"visitor": {"id": "x", "values": {}}}, "event").cycle()
    with pytest.raises(vuka.VukaError, match="keeps no session"):
        visitor_of({}, "event")["a"] = 1  # an engine predating the session cap
    with pytest.raises(TypeError):
        visitor_of({"visitor": {"id": "x", "values": {}}}, "event")[""] = 1
    with pytest.raises(vuka.UserError):
        visitor_of({"visitor": {"id": "x", "values": {}}}, "event")["a"] = object()
    v = visitor_of({"visitor": {"id": "x", "values": {}}}, "request")
    v.cycle()
    assert v.writes() == {"cycle": True}
    assert with_writes({"status": 204}, v) == {"status": 204, "session": {"cycle": True}}
    assert with_writes({"state": {}}, Visitor(call="event")) == {"state": {}}


def test_context_user_and_visitor():
    ctx = _di.context_of("event", {"session": "s1", "visitor": {"id": "v1", "values": {"cart": 1}, "user": None}})
    assert ctx.session == "s1" and ctx.visitor.id == "v1" and ctx.visitor["cart"] == 1
    assert ctx.user is None
    assert _di.Context().visitor.id == "" and _di.Context().user is None


def test_worker_reply_carries_the_session():
    class Cart(vuka.Live):
        count: int = 0

        def mount(self, ctx: vuka.Context):
            self.count = ctx.visitor.get("cart", 0)

        def add(self, ctx: vuka.Context):
            self.count += 1
            ctx.visitor["cart"] = self.count

        def info(self, topic, data, ctx: vuka.Context):
            ctx.visitor["cart"] = 0

    w = Worker({"Cart": build_spec(Cart, "/", None, None)})
    vis = {"id": "v1", "values": {"cart": 4}, "user": None}
    mounted = w.handle("mount", {"component": "Cart", "session": "s", "state": {}, "visitor": vis})
    assert mounted == {"state": {"count": 4}, "subscribe": []}
    out = w.handle(
        "event",
        {"component": "Cart", "session": "s", "state": {"count": 4}, "event": "add", "args": [], "visitor": vis},
    )
    assert out == {"state": {"count": 5}, "session": {"set": {"cart": 5}}}
    with pytest.raises(vuka.VukaError, match="info and guards read it"):
        w.handle("info", {"component": "Cart", "session": "s", "state": {}, "topic": "t", "data": None, "visitor": vis})


def test_guard_context_reads_as_attributes():
    ctx = GuardContext({"url": "/a", "visitor": Visitor("v", {"user_id": 7}, call="guard")})
    assert ctx.url == "/a" and ctx["url"] == "/a" and ctx.visitor["user_id"] == 7 and ctx.user is None
    with pytest.raises(AttributeError):
        ctx.nothing  # noqa: B018
