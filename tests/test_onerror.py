"""@vuka.on_error (vuka-lang/web#227): the app's exceptions reach the hooks,
off the call's path, with their context; answers and the SDK's own errors
don't; a failing hook is logged and dropped, never reported."""

import socket
import threading
import time

import pytest

import vuka
from vuka import _onerror
from vuka._errors import HandlerError, UserError
from vuka._protocol import Connection, encode_frame, read_frame


@pytest.fixture(autouse=True)
def _no_hooks():
    _onerror.clear()
    yield
    _onerror.flush()
    _onerror.clear()


def test_a_handler_exception_reaches_the_hook_after_its_reply():
    got = []
    replied = threading.Event()

    @vuka.on_error
    def hook(exc, ctx):
        # the reply goes out without waiting for the hook: a hook on the
        # reply's path would hold it, and this wait would time out
        got.append((exc, ctx, replied.wait(5)))

    def handler(method, params):
        if method == "event":
            raise ZeroDivisionError("the handler divided by zero")
        if method == "request":
            raise UserError("app.py:3: returned a set")
        raise HandlerError("not_found", "no such page")

    a, b = socket.socketpair()
    conn = Connection(a, handler).start()
    try:
        rfile = b.makefile("rb")
        visitor = {"id": "e3b0", "values": {}, "user": None}
        b.sendall(
            encode_frame(
                {
                    "id": 7,
                    "method": "event",
                    "params": {"component": "Cart", "session": "s1", "event": "add", "visitor": visitor, "state": {}},
                }
            )
        )
        reply = read_frame(rfile)
        replied.set()
        assert reply == {
            "id": 7,
            "err": {"code": "internal", "message": "ZeroDivisionError: the handler divided by zero"},
        }
        # neither a UserError nor a HandlerError is reported
        b.sendall(encode_frame({"id": 8, "method": "request", "params": {"endpoint": "/api/x"}}))
        b.sendall(encode_frame({"id": 9, "method": "mount", "params": {"component": "Cart"}}))
        assert read_frame(rfile)["err"]["code"] == "internal"
        assert read_frame(rfile)["err"]["code"] == "not_found"
        # ping is answered on the reader thread
        b.sendall(encode_frame({"id": 10, "method": "ping", "params": {}}))
        assert read_frame(rfile) == {"id": 10, "r": {}}
        _onerror.flush()
    finally:
        conn.close()
        b.close()
    assert len(got) == 1
    exc, ctx, after_reply = got[0]
    assert isinstance(exc, ZeroDivisionError) and exc.__traceback__ is not None
    assert after_reply
    assert ctx.kind == "event" and ctx.method == "event"
    assert (ctx.component, ctx.event, ctx.visitor_id, ctx.call_id) == ("Cart", "add", "e3b0", 7)


def test_contexts_by_kind():
    c = _onerror.context("request", {"endpoint": "/api/items/{id}", "url": "/api/items/7"}, 3)
    assert (c.kind, c.route, c.url) == ("endpoint", "/api/items/{id}", "/api/items/7")
    c = _onerror.context("cron", {"name": "sweep", "tick": "2026-12-04T10:00:00Z"}, 4)
    assert (c.kind, c.cron, c.component, c.visitor_id) == ("cron", "sweep", None, None)
    c = _onerror.context("mount", {"component": "Home", "url": "/?q=1", "visitor": {"id": "v"}}, 5)
    assert (c.kind, c.component, c.url, c.visitor_id, c.event) == ("mount", "Home", "/?q=1", "v", None)
    assert _onerror.context("change", {}, 1).kind == "event"


def test_a_failing_hook_is_logged_and_never_reported(capsys):
    calls = []

    @vuka.on_error
    def broken(exc, ctx):
        calls.append(("broken", exc))
        raise RuntimeError("the tracker is down")

    @vuka.on_error
    def second(exc, ctx):
        calls.append(("second", exc))

    first = ValueError("one")
    _onerror.report(first, "event", {"component": "C"}, 1)
    _onerror.flush()
    # each hook saw the app's exception once; the hook's own never came back
    assert calls == [("broken", first), ("second", first)]
    err = capsys.readouterr().err
    assert "the on_error hook at" in err and "RuntimeError: the tracker is down" in err
    # reporting goes on after a hook failed
    second_exc = KeyError("two")
    _onerror.report(second_exc, "event", {}, 2)
    _onerror.flush()
    assert calls[-2:] == [("broken", second_exc), ("second", second_exc)]


def test_the_hook_runs_off_the_call():
    gate = threading.Event()
    done = threading.Event()

    @vuka.on_error
    def slow(exc, ctx):
        gate.wait(5)
        done.set()

    t = time.monotonic()
    _onerror.report(ValueError("x"), "event", {}, 1)
    assert time.monotonic() - t < 0.5  # queued, not run
    assert not done.is_set()
    gate.set()
    assert done.wait(5)


def test_a_full_queue_drops_the_newest(monkeypatch, capsys):
    gate = threading.Event()
    seen = []

    @vuka.on_error
    def blocked(exc, ctx):
        gate.wait(5)
        seen.append(exc)

    monkeypatch.setattr(_onerror, "QUEUE_SIZE", 2)
    monkeypatch.setattr(_onerror, "_current", None)
    for i in range(6):
        _onerror.report(ValueError(i), "event", {}, i)
    gate.set()
    _onerror.flush()
    assert 2 <= len(seen) <= 3  # one taken by the thread, two queued
    assert "report(s) dropped" in capsys.readouterr().err


def test_no_hooks_no_reporter(monkeypatch):
    monkeypatch.setattr(_onerror, "_current", None)
    _onerror.report(ValueError("x"), "event", {}, 1)
    assert _onerror._current is None


def test_on_error_checks_its_function():
    with pytest.raises(vuka.VukaError, match="takes"):

        @vuka.on_error
        def one(exc):
            pass

    with pytest.raises(vuka.VukaError, match="isn't a function"):
        vuka.on_error(3)


def test_async_hook():
    got = threading.Event()

    @vuka.on_error
    async def hook(exc, ctx):
        got.set()

    _onerror.report(ValueError("x"), "cron", {"name": "sweep"}, 1)
    assert got.wait(5)
