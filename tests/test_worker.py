import pytest

from conftest import EXAMPLE, fixture_compiler
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._worker import Worker


@pytest.fixture(scope="module")
def worker():
    return Worker(load_app(EXAMPLE / "pages", fixture_compiler, "counter").components)


def test_mount_defaults_and_url_state(worker):
    r = worker.handle("mount", {"component": "Counter", "session": "s1", "url": "/", "state": {}})
    assert r == {"state": {"count": 0, "step": 5}, "subscribe": []}
    r = worker.handle("mount", {"component": "Counter", "session": "s1", "url": "/?step=10", "state": {"step": 10}})
    assert r["state"] == {"count": 0, "step": 10}
    r = worker.handle("mount", {"component": "Feed", "session": "s2", "url": "/feed", "state": {}})
    assert r == {"state": {"items": []}, "subscribe": ["feed"]}


def test_event_from_state(worker):
    r = worker.handle(
        "event",
        {"component": "Counter", "session": "s", "state": {"count": 4, "step": 5}, "event": "add", "args": ["3"]},
    )
    assert r == {"state": {"count": 7, "step": 5}}
    r = worker.handle(
        "event",
        {"component": "Counter", "session": "s", "state": {"count": 4, "step": 5}, "event": "reset", "args": []},
    )
    assert r == {"state": {"count": 0, "step": 5}}


def test_event_does_not_mutate_the_given_state(worker):
    state = {"items": [{"id": 1, "text": "a"}]}
    worker.handle(
        "info", {"component": "Feed", "session": "s", "state": state, "topic": "feed", "data": {"id": 2, "text": "b"}}
    )
    assert state == {"items": [{"id": 1, "text": "a"}]}


def test_info(worker):
    r = worker.handle(
        "info",
        {"component": "Feed", "session": "s", "state": {"items": []}, "topic": "feed", "data": {"id": 1, "text": "hi"}},
    )
    assert r == {"state": {"items": [{"id": 1, "text": "hi"}]}}
    # a class without info(): the state comes back as it was
    r = worker.handle(
        "info", {"component": "Counter", "session": "s", "state": {"count": 2, "step": 5}, "topic": "x", "data": 1}
    )
    assert r == {"state": {"count": 2, "step": 5}}


def test_unmount(worker):
    assert worker.handle("unmount", {"component": "Counter", "session": "s"}) == {}


@pytest.mark.parametrize(
    "method,params,code,msg",
    [
        (
            "event",
            {"component": "Countr", "state": {}, "event": "add", "args": [1]},
            "unknown_component",
            'did you mean "Counter"',
        ),
        (
            "event",
            {"component": "Counter", "state": {}, "event": "ad", "args": [1]},
            "unknown_event",
            'did you mean "add"',
        ),
        (
            "event",
            {"component": "Counter", "state": {}, "event": "add", "args": ["x"]},
            "bad_args",
            "Counter.add(n): 'x' isn't a int",
        ),
        ("event", {"component": "Counter", "state": {}, "event": "add", "args": []}, "bad_args", "the page sent 0"),
        ("event", {"component": "Counter", "state": [], "event": "add"}, "bad_params", "state must be an object"),
        ("dance", {}, "unknown_method", "dance"),
    ],
)
def test_coded_errors(worker, method, params, code, msg):
    with pytest.raises(HandlerError) as e:
        worker.handle(method, params)
    assert e.value.code == code and msg in e.value.message


# -- update and resubscribing (vuka-lang/web#156) ----------------------------


def room_worker(resubscribe=True):
    import vuka

    @vuka.live("/rooms/{room}", subscribe=("room:{room}", "all"))
    class Room(vuka.Live):
        room: vuka.Url[str] = "lobby"
        seen: str = ""
        n: int = 0

        def update(self):
            self.seen = "updated " + self.room

        def move(self, to: str):
            self.room = to

        def bump(self):
            self.n += 1

        def watch(self, topic: str):
            self.subscribe(topic)

        def info(self, topic, data):
            self.n += data

    @vuka.live("/plain/{id}", subscribe="plain")
    class Plain(vuka.Live):
        id: vuka.Url[int] = 0
        n: int = 0

    return Worker({"Room": Room.__vuka__, "Plain": Plain.__vuka__}, resubscribe=resubscribe)


def test_update_runs_the_hook_and_resubscribes():
    w = room_worker()
    r = w.handle(
        "update",
        {
            "component": "Room",
            "session": "s",
            "state": {"room": "b", "seen": "", "n": 3},
            "url": "/rooms/b",
            "params": {"room": "b"},
        },
    )
    # the engine bound room from the new URL: the page's topics are always
    # sent (it can't tell which room the engine had it on)
    assert r == {"state": {"room": "b", "seen": "updated b", "n": 3}, "subscribe": ["room:b", "all"]}


def test_update_without_a_hook_passes_the_state_through():
    w = room_worker()
    r = w.handle(
        "update",
        {"component": "Plain", "session": "s", "state": {"id": 7, "n": 2}, "url": "/plain/7", "params": {"id": "7"}},
    )
    assert r == {"state": {"id": 7, "n": 2}, "subscribe": ["plain"]}


def test_results_resubscribe_when_the_topics_change():
    w = room_worker()
    st = {"room": "a", "seen": "", "n": 0}
    # a state change that leaves the topics alone: no subscribe
    assert w.handle("event", {"component": "Room", "state": st, "event": "bump", "args": []}) == {
        "state": {"room": "a", "seen": "", "n": 1}
    }
    assert w.handle("info", {"component": "Room", "state": st, "topic": "all", "data": 2}) == {
        "state": {"room": "a", "seen": "", "n": 2}
    }
    # one moving a templated field: the topics whole
    r = w.handle("event", {"component": "Room", "state": st, "event": "move", "args": ["z"]})
    assert r == {"state": {"room": "z", "seen": "", "n": 0}, "subscribe": ["room:z", "all"]}
    # self.subscribe in a handler: the templates' topics and the call's
    r = w.handle("event", {"component": "Room", "state": st, "event": "watch", "args": ["extra"]})
    assert r["subscribe"] == ["room:a", "all", "extra"]


def test_an_engine_without_resubscribe_gets_no_topics(capsys):
    w = room_worker(resubscribe=False)
    st = {"room": "a", "seen": "", "n": 0}
    r = w.handle("event", {"component": "Room", "state": st, "event": "move", "args": ["z"]})
    assert r == {"state": {"room": "z", "seen": "", "n": 0}}
    r = w.handle("event", {"component": "Room", "state": st, "event": "watch", "args": ["extra"]})
    assert "subscribe" not in r
    assert "outside mount is ignored" in capsys.readouterr().err
    r = w.handle("update", {"component": "Room", "state": st, "url": "/rooms/a", "params": {"room": "a"}})
    assert r == {"state": {"room": "a", "seen": "updated a", "n": 0}}


def test_ready_declares_the_caps():
    from vuka._worker import CAPS

    assert CAPS == (
        "update",
        "resubscribe",
        "endpoints",
        "flash",
        "session",
        "config",
        "push",
        "form_errors",
        "cache",
        "stream",
        "raw",
        "call",
    )
