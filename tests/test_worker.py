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
