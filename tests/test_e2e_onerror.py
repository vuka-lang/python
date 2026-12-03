"""End to end: @vuka.on_error and the engine's health endpoint through the
real engine and compiler (vuka-lang/web#227).

A page whose mount and event raise, an endpoint that raises, a cron that
raises: each exception reaches the app's hook with its context, while the
visitor gets what they would without a hook — the error page, the event's
error, the 500. A hook that raises is logged, and nothing it raised is
reported. The engine's /healthz answers ready, its ping answered by the
host's reader thread.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know health (or a platform wheel bundles them).
"""

import json
import sys
import textwrap
import time

import pytest
from test_e2e import pytestmark  # noqa: F401 — the same skip

import vuka.testing
from vuka import _crons, _endpoints, _onerror

HOOKS = """
import threading

import vuka


class Seen:
    def __init__(self):
        self.lock = threading.Lock()
        self.reports = []
        self.broken = 0


SEEN = Seen()


@vuka.on_error
def broken(exc, ctx):
    with SEEN.lock:
        SEEN.broken += 1
    raise RuntimeError("the tracker is down")


@vuka.on_error
def record(exc, ctx):
    with SEEN.lock:
        SEEN.reports.append((exc, ctx))


@vuka.get("/api/boom")
def boom():
    raise KeyError("no such item")


@vuka.cron("@every 1h")
def sweep():
    raise ValueError("the sweep failed")
"""

PAGE = """
<script lang="python">
import vuka
import hooks


@vuka.live("/")
class Index(vuka.Live):
    n: int = 0

    def add(self):
        self.n += 1

    def explode(self):
        raise ZeroDivisionError("the handler divided by zero")

    def mistake(self):
        raise vuka.UserError("a mistake of the app's, caught by the SDK")
</script>

<main>
  <p class="n">{n}</p>
  <button onClick={add}>add</button>
  <button onClick={explode}>explode</button>
  <button onClick={mistake}>mistake</button>
</main>
"""

BROKEN = """
<script lang="python">
import vuka
import hooks


@vuka.live("/broken")
class Broken(vuka.Live):
    def mount(self):
        raise LookupError("the record is gone")
</script>

<main>never</main>
"""


@pytest.fixture(autouse=True)
def _registries():
    snap, endpoints = _crons.registry.snapshot(), dict(_endpoints._registry)
    _onerror.clear()
    yield
    _onerror.flush()
    _onerror.clear()
    _crons.registry.restore(snap)
    _endpoints._registry.clear()
    _endpoints._registry.update(endpoints)


@pytest.fixture
def app(tmp_path):
    sys.modules.pop("hooks", None)
    (tmp_path / "pages").mkdir()
    (tmp_path / "hooks.py").write_text(textwrap.dedent(HOOKS).lstrip())
    (tmp_path / "pages" / "index.vuka.html").write_text(textwrap.dedent(PAGE).lstrip())
    (tmp_path / "pages" / "broken.vuka.html").write_text(textwrap.dedent(BROKEN).lstrip())
    with vuka.testing.start(tmp_path, name="onerror") as a:
        yield a
    sys.modules.pop("hooks", None)


def seen():
    return sys.modules["hooks"].SEEN


def reports(n, timeout=5.0):
    """The hook's reports once there are n."""
    s = seen()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _onerror.flush()
        with s.lock:
            if len(s.reports) >= n:
                return list(s.reports)
        time.sleep(0.02)
    with s.lock:
        raise AssertionError(f"{len(s.reports)} reports, want {n}: {s.reports}")


def test_a_raising_event_reaches_the_hook_and_the_visitor_sees_the_error(app, capsys):
    live = app.join("/")
    live.click("add")
    with pytest.raises(vuka.testing.EventError):
        live.click("explode")
    # the page goes on as without a hook
    live.click("add")
    live.expect("2")
    [(exc, ctx)] = reports(1)
    assert isinstance(exc, ZeroDivisionError) and str(exc) == "the handler divided by zero"
    assert exc.__traceback__ is not None
    assert ctx.kind == "event" and ctx.method == "event" and ctx.event == "explode"
    assert ctx.component and ctx.component.endswith("Index")
    assert ctx.visitor_id and ctx.call_id
    # the broken hook ran, was logged, and its own exception never came back
    assert seen().broken == 1
    err = capsys.readouterr().err
    assert "the on_error hook at" in err and "RuntimeError: the tracker is down" in err
    assert not any(isinstance(e, RuntimeError) for e, _ in seen().reports)


def test_a_user_error_is_not_reported(app):
    live = app.join("/")
    with pytest.raises(vuka.testing.EventError):
        live.click("mistake")
    live.click("add")
    _onerror.flush()
    time.sleep(0.2)
    _onerror.flush()
    assert seen().reports == []


def test_mount_endpoint_and_cron(app):
    page = app.get("/broken")
    assert page.status == 500  # the engine's error page, as without a hook
    assert "the record is gone" not in page.html
    res = app.get("/api/boom")
    assert res.status == 500
    with pytest.raises(vuka.testing.CronError):
        app.run_cron("sweep")
    got = reports(3)
    kinds = {ctx.kind: (exc, ctx) for exc, ctx in got}
    assert set(kinds) == {"mount", "endpoint", "cron"}
    exc, ctx = kinds["mount"]
    assert isinstance(exc, LookupError) and ctx.url == "/broken" and ctx.component.endswith("Broken")
    exc, ctx = kinds["endpoint"]
    assert isinstance(exc, KeyError) and ctx.route == "/api/boom"
    exc, ctx = kinds["cron"]
    assert isinstance(exc, ValueError) and ctx.cron == "sweep" and ctx.visitor_id is None


def test_health(app):
    page = app.get("/healthz")
    assert page.status == 200, page.html
    assert json.loads(page.html) == {"status": "ok", "host": {"processes": 1, "answering": 1}}
    assert "Set-Cookie" not in page.headers
    assert app.get("/healthz/live").status == 200
