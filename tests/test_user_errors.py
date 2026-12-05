"""User errors: mistakes in the app's code the SDK catches while serving.

Each is one line naming the app's file and line — the definition of what
returned the wrong thing, or the app's line that made a bad call — with
no Python traceback; the engine is answered with the same message. An
exception the app's own code raises keeps its traceback.
"""

import inspect
import io
import socket
import time
from pathlib import Path

import pytest

import vuka
from conftest import stub_compiler
from test_protocol import FakeEngine
from vuka import _console, _di, _guard, _identity
from vuka._app import load_app
from vuka._console import Console
from vuka._errors import UserError, locate, site
from vuka._protocol import Connection
from vuka._worker import Worker

HERE = Path(__file__).name


def line_of(func) -> int:
    return inspect.unwrap(func).__code__.co_firstlineno


# -- the error ----------------------------------------------------------------


def test_site_is_the_definition():
    def handler():
        pass

    assert site(handler).endswith(f"{HERE}:{line_of(handler)}")


def test_at_locates_an_unlocated_error_once():
    e = UserError("Page.count is a int field, but holds str 'x'")
    located = e.at("app.py:12")
    assert located.where == "app.py:12"
    assert located.message == "app.py:12: Page.count is a int field, but holds str 'x'"
    assert located.at("other.py:1") is located  # a located error keeps its place


def bad_call():
    # the app's line making the call the SDK refuses
    raise_from_sdk()


def raise_from_sdk():
    from vuka._live import to_json

    to_json({1, 2}, "vuka.publish data")


def test_locate_names_the_apps_line_that_made_the_call():
    with pytest.raises(UserError) as info:
        bad_call()
    text = locate(info.value)
    line = line_of(raise_from_sdk) + 3
    assert text.endswith(f"{HERE}:{line}, in raise_from_sdk: vuka.publish data holds set {{1, 2}}, which has no JSON form")
    assert str(info.value) == text  # located once: the engine is answered with the same text
    assert locate(info.value) == text


def test_a_user_error_is_a_vuka_error():
    assert issubclass(vuka.UserError, vuka.VukaError)


# -- the protocol boundary ------------------------------------------------------


def serve(handler, **kw):
    host_sock, engine_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    conn = Connection(host_sock, handler, error_message=lambda e: str(e), **kw).start()
    return conn, FakeEngine(engine_sock), engine_sock


def test_a_user_error_is_one_line_and_its_message_is_the_answer(capsys):
    def handler(method, params):
        raise UserError("the context processor user (app.py:12) returned str 'Hello world'", where="app.py:12")

    conn, engine, sock = serve(handler)
    try:
        rid = engine.request("context", {})
        assert engine.recv() == {
            "id": rid,
            "err": {"code": "internal", "message": "the context processor user (app.py:12) returned str 'Hello world'"},
        }
    finally:
        conn.close()
        sock.close()
    err = capsys.readouterr().err
    assert err == "vuka: the context processor user (app.py:12) returned str 'Hello world'\n"


def test_the_apps_own_exception_keeps_its_traceback(capsys):
    def handler(method, params):
        raise RuntimeError("the handler's own bug")

    conn, engine, sock = serve(handler)
    try:
        engine.request("event", {})
        assert engine.recv()["err"]["code"] == "internal"
    finally:
        conn.close()
        sock.close()
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert "RuntimeError: the handler's own bug" in err


def test_a_user_error_goes_to_the_console():
    said = []

    def handler(method, params):
        raise UserError("x.py:1: wrong", where="x.py:1")

    conn, engine, sock = serve(handler, user_error=said.append)
    try:
        engine.request("event", {})
        engine.recv()
    finally:
        conn.close()
        sock.close()
    assert said == ["vuka: x.py:1: wrong"]


def test_the_engine_gets_the_message_in_development_only():
    from vuka._run import Supervisor

    r = Supervisor.__new__(Supervisor)
    e = UserError("app.py:3: wrong", where="app.py:3")
    r.dev = True
    assert r._error_message(e) == "app.py:3: wrong"
    assert r._error_message(RuntimeError("boom")) == "RuntimeError: boom"
    r.dev = False
    assert r._error_message(e) == "internal error"


# -- the sites ------------------------------------------------------------------


def test_a_processor_returning_a_string(write_page, tmp_path, capsys):
    @vuka.context_processor
    def user() -> dict:
        return "Hello world"

    write_page("index", '\nimport vuka\n\n@vuka.live("/")\nclass Index(vuka.Live):\n    count: int = 0\n')
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<p></p>"], "d": []}))
    w = Worker(app.components, container=_di.Container(app.graph), processors=app.processors)
    with pytest.raises(UserError) as info:
        w.handle("context", {"name": "user", "params": {}})
    where = f"{HERE}:{line_of(user)}"
    assert info.value.where == where
    assert str(info.value) == (
        f"the context processor user ({where}) returned str 'Hello world': return a dataclass or a dict"
    )


def test_a_processor_returning_what_isnt_json(write_page, tmp_path):
    @vuka.context_processor
    def tags() -> dict:
        return {"set": {1}}

    write_page("index", '\nimport vuka\n\n@vuka.live("/")\nclass Index(vuka.Live):\n    count: int = 0\n')
    app = load_app(tmp_path / "pages", stub_compiler({"s": ["<p></p>"], "d": []}))
    w = Worker(app.components, container=_di.Container(app.graph), processors=app.processors)
    with pytest.raises(UserError, match=rf"the context processor tags \({HERE}:\d+\)\.set holds set"):
        w.handle("context", {"name": "tags", "params": {}})


def test_a_guard_returning_something_else():
    @vuka.guard
    def wrong_guard(ctx):
        return "nope"

    with pytest.raises(UserError) as info:
        _guard.registry["wrong_guard"].call({"guard": "wrong_guard", "state": {}, "params": {}})
    where = info.value.where
    assert where.endswith(f"{HERE}:{line_of(wrong_guard)}")
    assert str(info.value).startswith(f"the guard wrong_guard ({where}) returned str 'nope': return None or True")


def test_a_user_loader_returning_something_else():
    with pytest.raises(UserError) as info:
        _identity.result_of("ann", "users.py:9")
    assert info.value.where == "users.py:9"
    assert str(info.value) == (
        "the user loader (users.py:9) returned str 'ann': return a dataclass or a dict (or None: no such user)"
    )
    with pytest.raises(UserError, match=r"the user loader \(users.py:9\) returned a user whose perms is 'admin'"):
        _identity.result_of({"perms": "admin"}, "users.py:9")
    with pytest.raises(UserError, match=r"the user returned by the user loader \(users.py:9\)\.x holds object"):
        _identity.result_of({"x": object()}, "users.py:9")


PAGE = """
import vuka


@vuka.live("/")
class Index(vuka.Live):
    count: int = 0

    def many(self):
        self.count = "many"

    def answer(self):
        return {1, 2}

    def rows(self):
        self.messages.insert({"text": "no id"})

    def own_bug(self):
        raise RuntimeError("the handler's own bug")

    messages: vuka.Stream[dict]

    clicks: vuka.State[int] = 0

    def add(self):
        self.clicks += 1
"""


def page_worker(write_page, tmp_path):
    path = write_page("index", PAGE)
    ir = {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["count"], "esc": "text"}]}
    app = load_app(tmp_path / "pages", stub_compiler(ir))
    return Worker(app.components), path.read_text().splitlines()


def lineno(lines, text):
    return next(i for i, line in enumerate(lines, 1) if text in line)


def event(w, name):
    return w.event({"component": "Index", "session": "s", "state": {"count": 0}, "event": name, "args": []})


def test_a_field_left_holding_the_wrong_kind(write_page, tmp_path):
    w, lines = page_worker(write_page, tmp_path)
    with pytest.raises(UserError) as info:
        event(w, "many")
    where = info.value.where
    assert where.endswith(f"index.vuka.html:{lineno(lines, 'def many')}")
    assert str(info.value) == f"{where}: Index.count is a int field, but holds str 'many'"


def test_an_event_returning_what_isnt_json(write_page, tmp_path):
    w, lines = page_worker(write_page, tmp_path)
    with pytest.raises(UserError) as info:
        event(w, "answer")
    assert info.value.where.endswith(f"index.vuka.html:{lineno(lines, 'def answer')}")
    assert "Index's event's return value holds set {1, 2}, which has no JSON form" in str(info.value)


def test_stream_misuse_names_the_apps_line(write_page, tmp_path):
    w, lines = page_worker(write_page, tmp_path)
    with pytest.raises(UserError) as info:
        event(w, "rows")
    text = locate(info.value)
    line = lineno(lines, "self.messages.insert")
    assert text.endswith(f"index.vuka.html:{line}, in rows: messages.insert: row 0 has no key at id: {{'text': 'no id'}}")


def test_the_handlers_own_exception_stays_its_own(write_page, tmp_path):
    w, _ = page_worker(write_page, tmp_path)
    with pytest.raises(RuntimeError, match="the handler's own bug"):
        event(w, "own_bug")


def test_an_endpoint_returning_what_isnt_json():
    @vuka.get("/api/odd")
    def odd():
        return {"when": object()}

    where = f"{HERE}:{line_of(odd)}"
    params = {"endpoint": "/api/odd", "method": "GET", "url": "/api/odd", "params": {}, "query": {}, "headers": {}}
    with pytest.raises(UserError) as info:
        Worker({}).handle("request", params)
    assert info.value.where.endswith(where)
    assert "the response of the endpoint GET /api/odd (" in str(info.value)
    assert ".when holds object" in str(info.value)


def test_a_memo_called_with_what_isnt_json():
    @vuka.cache.memo
    def rate(base):
        return 1

    with pytest.raises(UserError) as info:
        rate({1})  # the app's call
    line = inspect.currentframe().f_lineno - 1
    text = locate(info.value)
    assert f"{HERE}:{line}, in test_a_memo_called_with_what_isnt_json: vuka.cache.memo: " in text
    assert "(base={1}): the arguments are the memo's key, so JSON" in text


# -- the console ----------------------------------------------------------------


def console(dev=True):
    err = io.StringIO()
    return Console(out=io.StringIO(), err=err, dev=dev, tty=False, ticker=False), err


def test_a_repeating_user_error_is_said_once_then_counted():
    c, err = console()
    for _ in range(4):
        c.user_error("vuka: app.py:4: wrong")
    assert err.getvalue() == "vuka: app.py:4: wrong\n"
    c.user_error("vuka: app.py:9: another")  # a change says the count first
    assert err.getvalue().splitlines() == [
        "vuka: app.py:4: wrong",
        "vuka: (the last error repeated 3×)",
        "vuka: app.py:9: another",
    ]


def test_the_repeat_count_is_flushed_after_a_while(monkeypatch):
    monkeypatch.setattr(_console, "REPEAT_FLUSH", 0.05)
    c, err = console()
    c.user_error("vuka: app.py:4: wrong")
    c.user_error("vuka: app.py:4: wrong")
    c.user_error("vuka: app.py:4: wrong")
    deadline = time.monotonic() + 5
    while "repeated" not in err.getvalue() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert err.getvalue().splitlines() == ["vuka: app.py:4: wrong", "vuka: (the last error repeated 2×)"]
    c.user_error("vuka: app.py:4: wrong")  # after the flush it is said again
    assert err.getvalue().splitlines()[-1] == "vuka: app.py:4: wrong"
    c.flush_repeats()


def test_repeats_are_kept_in_development_only():
    c, err = console(dev=False)
    c.user_error("vuka: app.py:4: wrong")
    c.user_error("vuka: app.py:4: wrong")
    assert err.getvalue().splitlines() == ["vuka: app.py:4: wrong"] * 2


def test_the_engines_echo_of_a_user_error_is_dropped():
    c, _ = console()
    c.user_error("vuka: app.py:4: wrong")
    assert c.engine_filter("vuka-engine: context user of /: the host answered internal: app.py:4: wrong") is None
    shown = "vuka-engine: event boom of Index: the host answered internal: RuntimeError: boom"
    assert c.engine_filter(shown) == shown


# -- guided refusals (python#93) ------------------------------------------------


def test_a_signal_read_in_a_handler_is_one_located_line(write_page, tmp_path, capsys):
    w, lines = page_worker(write_page, tmp_path)

    def handler(method, params):
        return event(w, "add")

    conn, engine, sock = serve(handler)
    try:
        rid = engine.request("event", {})
        reply = engine.recv()
        line = lineno(lines, "self.clicks += 1")
        assert reply["id"] == rid
        assert reply["err"]["code"] == "internal"
        assert f"index.vuka.html:{line}, in add: " in reply["err"]["message"]
        assert "Index.clicks is a vuka.State signal" in reply["err"]["message"]
    finally:
        conn.close()
        sock.close()
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert err.count("vuka: ") == 1
    assert ", in add: Index.clicks is a vuka.State signal" in err


def test_a_refusals_engine_echo_is_dropped():
    out, errs = io.StringIO(), io.StringIO()
    c = Console(out=out, err=errs, dev=True, tty=False, ticker=False)
    c.user_error("vuka: pages/index.vuka.html:15, in add: Index.clicks is a vuka.State signal: the browser keeps it")
    dropped = c.engine_filter(
        "vuka-engine: event add of Index: the host answered internal: "
        "pages/index.vuka.html:15, in add: Index.clicks is a vuka.State signal: the browser keeps it"
    )
    assert dropped is None
