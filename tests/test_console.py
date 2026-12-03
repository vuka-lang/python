"""The console: banner, stages, heartbeats and engine output, on a fake clock and terminal."""

import io
import os
import pty
import re
import select
import signal
import subprocess
import sys
import time

import pytest

from test_run import _fake_app
from vuka import _console
from vuka._console import ERASE, Console, browse_url, duration

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


class Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture(autouse=True)
def _term(monkeypatch):
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)


def term(*, dev=True, tty=True, color=False, monkeypatch=None, width=200):
    """A console on one buffer for stdout and stderr (what a terminal shows), driven by hand."""
    if not color and monkeypatch is not None:
        monkeypatch.setenv("NO_COLOR", "1")
    buf = Tty() if tty else io.StringIO()
    clock = Clock()
    c = Console(buf, buf, dev=dev, version="0.1.0", clock=clock, ticker=False, width=lambda: width)
    return c, buf, clock


# -- the engine's lines -----------------------------------------------------

LISTEN = "vuka-engine: 2026/12/02 18:27:17 serving Testing on [::]:8080"


@pytest.mark.parametrize(
    "line",
    [
        LISTEN,
        "vuka-engine: 2026/12/02 18:27:17 serving counter on 127.0.0.1:18080",
        "vuka-engine: 2026/12/02 18:27:17.123456 serving my app on [::1]:9000",
        "vuka-engine: serving counter on :8080",
        "vuka-engine: 2026/12/02 18:27:19 the host sent stop",
    ],
)
def test_engine_lines_the_console_says_its_own_way(line):
    for dev in (True, False):
        assert Console(dev=dev).engine_filter(line) is None


@pytest.mark.parametrize(
    "line",
    [
        "note: vuka-engine: 2026/12/02 18:27:17 serving counter on [::]:8080",
        "vuka-engine: 2026/12/02 18:27:17 serving counter on [::]:8080 (tls)",
        "vuka-engine: 2026/12/02 18:27:17 serving counter",
        "the docs say vuka-engine: serving x on y",
        "vuka-engine: 2026/12/02 18:27:17 the host sent stop twice",
    ],
)
def test_only_a_whole_listen_line_is_absorbed(line):
    assert Console(dev=False).engine_filter(line) == line


def test_dev_drops_the_engine_timestamps():
    c = Console(dev=True)
    assert c.engine_filter("vuka-engine: 2026/12/02 18:27:17 the host closed the socket") == (
        "vuka-engine: the host closed the socket"
    )
    assert c.engine_filter("vuka-engine: 2026/12/02 18:27:17.000123 Index: boom") == "vuka-engine: Index: boom"
    assert c.engine_filter("2026/12/02 18:27:17 web: panic GET /: x") == "web: panic GET /: x"
    assert c.engine_filter("goroutine 1 [running]:") == "goroutine 1 [running]:"
    assert c.engine_filter("") == ""
    # outside development the lines are as the engine wrote them
    line = "vuka-engine: 2026/12/02 18:27:17 the host closed the socket"
    assert Console(dev=False).engine_filter(line) == line


def test_engine_line_on_a_terminal(monkeypatch):
    c, buf, _ = term(monkeypatch=monkeypatch)
    c.engine_line(LISTEN + "\n")
    c.engine_line("vuka-engine: 2026/12/02 18:27:18 Index.add: the host answered internal: x\r\n")
    assert buf.getvalue() == "vuka-engine: Index.add: the host answered internal: x\n"


def test_engine_stdio_and_follow(monkeypatch):
    c, buf, _ = term(monkeypatch=monkeypatch)
    assert c.engine_stdio() == {"stderr": subprocess.PIPE}
    assert Console(io.StringIO(), io.StringIO()).engine_stdio() == {}  # piped: the engine's stderr is the app's

    script = "import sys\nfor l in sys.argv[1:]: print(l, file=sys.stderr)\n"
    proc = subprocess.Popen(
        [sys.executable, "-c", script, LISTEN, "vuka-engine: 2026/12/02 18:27:18 hello", "plain"],
        **c.engine_stdio(),
    )
    c.follow(proc)
    proc.wait(timeout=30)
    deadline = time.monotonic() + 10
    while "plain\n" not in buf.getvalue() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert buf.getvalue() == "vuka-engine: hello\nplain\n"


# -- the banner -------------------------------------------------------------


def test_banner_once_restart_silent_new_address_one_line(monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch)
    clock.t += 1.9
    c.serving("counter", "[::]:8080", 3)
    banner = "\n  vuka v0.1.0  dev — 3 pages  ready in 1.9s\n\n  ➜  Local:   http://localhost:8080\n\n"
    assert buf.getvalue() == banner

    c.serving("counter", "[::]:8080", 3)  # the engine restarted where it was
    c.serving("counter", "0.0.0.0:8080", 3)  # the same place, spelt another way
    assert buf.getvalue() == banner

    c.serving("counter", "127.0.0.1:8081", 3)
    assert buf.getvalue() == banner + "  ➜  Local:   http://127.0.0.1:8081\n"
    c.serving("counter", "127.0.0.1:8081", 3)
    assert buf.getvalue().count("vuka v0.1.0") == 1
    assert buf.getvalue().count("Local:") == 2


def test_banner_outside_development(monkeypatch):
    c, buf, clock = term(dev=False, monkeypatch=monkeypatch)
    clock.t += 0.42
    c.serving("counter", "[::]:8080", 1)
    assert buf.getvalue().splitlines()[1] == "  vuka v0.1.0  1 page  ready in 420ms"


def test_banner_colours():
    c, buf, _ = term()
    c.serving("counter", "[::]:8080", 2)
    out = buf.getvalue()
    assert "\x1b[32mvuka v0.1.0\x1b[0m" in out and "\x1b[36mhttp://localhost:8080\x1b[0m" in out
    assert (
        ANSI.sub("", out) == "\n  vuka v0.1.0  dev — 2 pages  ready in 0ms\n\n  ➜  Local:   http://localhost:8080\n\n"
    )


def test_no_color_keeps_the_banner(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    c, buf, _ = term()
    c.serving("counter", "[::]:8080", 2)
    assert "\x1b" not in buf.getvalue() and "Local:   http://localhost:8080" in buf.getvalue()


def test_piped_serving_lines_are_plain_and_sequential():
    c, buf, _ = term(tty=False, color=True)
    c.serving("counter", "[::]:8080", 2)
    c.serving("counter", "[::]:8080", 2)
    c.serving("counter", "127.0.0.1:9001", 1)
    assert buf.getvalue() == (
        "vuka: serving counter on http://localhost:8080 (2 pages)\n"
        "vuka: serving counter on http://localhost:8080 (2 pages)\n"
        "vuka: serving counter on http://127.0.0.1:9001 (1 page)\n"
    )


def test_dumb_terminal_is_piped(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    c = Console(Tty(), Tty())
    assert not c.tty and c.engine_stdio() == {}


def test_browse_url_and_duration():
    assert browse_url("[::]:8080") == "http://localhost:8080"
    assert browse_url(":8080") == "http://localhost:8080"
    assert browse_url("0.0.0.0:80") == "http://localhost:80"
    assert browse_url("127.0.0.1:9000") == "http://127.0.0.1:9000"
    assert browse_url("[::1]:9000") == "http://[::1]:9000"
    assert duration(0.0004) == "0ms"
    assert duration(0.32) == "320ms"
    assert duration(1.0) == "1.0s"
    assert duration(1.84) == "1.8s"


def test_version_is_the_package_s():
    from importlib.metadata import version

    assert _console.version() == version("vuka")


# -- stages -----------------------------------------------------------------


def test_fast_stage_prints_only_its_completed_line(monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch)
    with c.stage("compiling", "12 pages", total=12) as st:
        clock.t += 0.2
        st.count = 12
        c.tick()
    assert buf.getvalue() == "vuka: compiling 12 pages… done (200ms)\n"


def test_slow_stage_counter_then_heartbeat_in_place(monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch)
    st = c.stage("compiling", "12 pages", total=12)
    clock.t += 0.29
    c.tick()
    assert buf.getvalue() == ""  # under QUIET: nothing yet
    clock.t += 0.21
    st.count, st.current = 3, "pages/index.vuka.html"
    c.tick()
    assert buf.getvalue() == ERASE + "vuka: compiling 12 pages… (3/12)"
    c.tick()  # the same line isn't drawn again
    assert buf.getvalue() == ERASE + "vuka: compiling 12 pages… (3/12)"
    clock.t += 2.7
    st.count = 7
    c.tick()
    assert buf.getvalue().endswith(ERASE + "vuka: still compiling pages/index.vuka.html… 3s (7/12)")
    clock.t += 0.6
    st.done()
    assert buf.getvalue().endswith(ERASE + "vuka: compiling 12 pages… done (3.8s)\n")
    assert c._stage is None
    c.tick()  # nothing more after the stage
    assert buf.getvalue().endswith("done (3.8s)\n")


def test_stage_with_a_note_and_one_item(monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch)
    st = c.stage("restarting", "engine", note="manifest changed")
    clock.t += 0.5
    c.tick()
    assert buf.getvalue() == ERASE + "vuka: restarting engine… (manifest changed)"
    clock.t += 1.0
    c.tick()
    assert buf.getvalue().endswith(ERASE + "vuka: still restarting engine… 1s (manifest changed)")
    st.done()
    assert buf.getvalue().endswith(ERASE + "vuka: restarting engine… (manifest changed) done (1.5s)\n")


def test_heartbeat_is_silent_unless_slow(monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch)
    with c.heartbeat("rebuilding", "pages/a.vuka.html"):
        clock.t += 0.9
        c.tick()
    assert buf.getvalue() == ""

    with c.heartbeat("rebuilding", "pages/a.vuka.html"):
        clock.t += 1.2
        c.tick()
        assert buf.getvalue() == ERASE + "vuka: still rebuilding pages/a.vuka.html… 1s"
        clock.t += 2.0
        c.tick()
        assert buf.getvalue().endswith(ERASE + "vuka: still rebuilding pages/a.vuka.html… 3s")
    assert buf.getvalue().endswith(ERASE)  # erased, no completed line: the dev loop says its own


def test_failed_stage_leaves_no_line(monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch)
    with pytest.raises(ValueError), c.stage("compiling", "2 pages", total=2):
        clock.t += 0.5
        c.tick()
        raise ValueError
    assert buf.getvalue() == ERASE + "vuka: compiling 2 pages… (0/2)" + ERASE
    assert c._stage is None


def test_lines_said_during_a_stage_go_above_it(monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch)
    st = c.stage("starting", "engine")
    clock.t += 0.5
    c.tick()
    pin = ERASE + "vuka: starting engine…"
    c.say("vuka: hello")
    c.error("vuka: oops")
    c.engine_line("vuka-engine: 2026/12/02 18:27:17 up\n")
    assert buf.getvalue() == (
        pin + ERASE + "vuka: hello\n" + pin + ERASE + "vuka: oops\n" + pin + ERASE + "vuka-engine: up\n" + pin
    )
    st.abort()


def test_in_place_line_fits_the_terminal(monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch, width=20)
    c.stage("compiling", "a-very-long-page-name.vuka.html")
    clock.t += 0.5
    c.tick()
    assert buf.getvalue() == ERASE + "vuka: compiling a-…"
    assert len(buf.getvalue()) - len(ERASE) == 19


def test_piped_stage_never_draws(monkeypatch):
    c, buf, clock = term(tty=False)
    with c.stage("compiling", "12 pages", total=12):
        clock.t += 5
        c.tick()
    assert buf.getvalue() == "vuka: compiling 12 pages… done (5.0s)\n"
    with c.heartbeat("rebuilding", "x"):
        clock.t += 5
        c.tick()
    assert buf.getvalue() == "vuka: compiling 12 pages… done (5.0s)\n"


def test_done_line_colours_its_duration():
    c, buf, _ = term()
    with c.stage("compiling", "1 page", total=1):
        pass
    assert buf.getvalue() == "vuka: compiling 1 page… done (\x1b[2m0ms\x1b[0m)\n"


def test_a_new_stage_ends_the_last(monkeypatch):
    c, buf, _ = term(monkeypatch=monkeypatch)
    a = c.stage("starting", "engine")
    c.stage("compiling", "1 page")
    assert a.ended
    a.done()  # already over: says nothing
    assert buf.getvalue() == ""


def test_compiling_counts_the_pages(tmp_path, monkeypatch):
    c, buf, clock = term(monkeypatch=monkeypatch)
    for n in ("a", "b", "sub/c", ".hidden/d"):
        p = tmp_path / f"{n}.vuka.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
    calls = []

    def compile_ir(markup, filename, display, **kw):
        calls.append((display, kw))
        clock.t += 0.2
        return {"ok": display}

    with c.compiling(tmp_path, compile_ir) as counted:
        st = c._stage
        assert (st.what, st.total) == ("3 pages", 3)
        assert counted("m", "a.vuka.html", "pages/a.vuka.html") == {"ok": "pages/a.vuka.html"}
        counted("m", "_layout.vuka.html", "pages/_layout.vuka.html", layout=True)
        counted("m", "b.vuka.html", "pages/b.vuka.html")
        assert (st.count, st.current) == (2, "pages/b.vuka.html")
        assert buf.getvalue().endswith(ERASE + "vuka: compiling 3 pages… (2/3)")
    assert calls[1] == ("pages/_layout.vuka.html", {"layout": True})
    assert buf.getvalue().endswith(ERASE + "vuka: compiling 3 pages… done (600ms)\n")


def test_ticker_redraws_on_its_own(monkeypatch):
    monkeypatch.setattr(_console, "QUIET", 0.0)
    monkeypatch.setattr(_console, "TICK", 0.01)
    buf = Tty()
    c = Console(buf, buf, version="0.1.0", width=lambda: 200)
    with c.stage("compiling", "2 pages", total=2):
        deadline = time.monotonic() + 5
        while "(0/2)" not in buf.getvalue() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ERASE + "vuka: compiling 2 pages… (0/2)" in buf.getvalue()
    assert re.search(r"\x1b\[Kvuka: compiling 2 pages… done \(\S+ms\S*\)\n$", buf.getvalue())


# -- the app under a terminal, with the stand-in engine ---------------------


def _read_pty(fd, until, seen, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if until in seen.decode("utf-8", "replace"):
            return
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            seen.extend(chunk)
    raise AssertionError(f"no {until!r} in {seen.decode('utf-8', 'replace')!r}")


def test_terminal_banner_once_restarts_silent(tmp_path):
    env = _fake_app(tmp_path, crash=1)
    env.update(FAKE_ENGINE_ADDR="[::]:8080", TERM="xterm", NO_COLOR="1")
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "app.py"), "--dev"],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=slave,
        stderr=slave,
    )
    os.close(slave)
    seen = bytearray()
    try:
        # the first engine crashes after ready, the second comes up where it was
        _read_pty(master, "launch 2 is up", seen)
        # a new field: the manifest changes, the engine restarts
        (tmp_path / "pages" / "index.vuka.html").write_text(
            '<script lang="python">\nimport vuka\n\n@vuka.live()\nclass Index(vuka.Live):\n'
            "    n: int = 0\n    m: int = 0\n</script>\n<div></div>\n"
        )
        _read_pty(master, "vuka: reloaded", seen)
        proc.send_signal(signal.SIGINT)
        _read_pty(master, "vuka: stopped", seen)
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
        os.close(master)
    out = seen.decode("utf-8").replace("\r\n", "\n")
    shown = re.sub(r"\r\x1b\[K[^\n\r]*(?=\r\x1b\[K)", "", out).replace(ERASE, "")  # what stays on screen
    assert "\x1b[3" not in out  # NO_COLOR
    assert shown.count("vuka v") == 1 and shown.count("Local:") == 1, shown
    assert "\n  vuka v" in shown and "  dev — 1 page  ready in " in shown
    assert "  ➜  Local:   http://localhost:8080\n" in shown
    assert re.search(r"^vuka: compiling 1 page… done \(\d+(?:\.\d+)?(?:ms|s)\)$", shown, re.MULTILINE), shown
    assert "the engine exited unexpectedly (3); restarting in 0.5s" in shown
    assert re.search(r"^vuka: restarting engine… \(manifest changed\) done \(\d+(?:\.\d+)?(?:ms|s)\)$", shown, re.MULTILINE), shown
    assert "vuka-engine: launch 1 is up\n" in shown and "vuka-engine: launch 3 is up\n" in shown  # no dates
    assert "serving" not in shown and "the host sent stop" not in shown
    assert not re.search(r"\d{4}/\d\d/\d\d", shown), shown


def test_compiling_answers_as_the_compiler(tmp_path):
    """The counting wrapper is the compiler to load_app: the compiler's whole
    surface passes through (vuka-lang/python#55)."""
    from vuka._ir import CliCompiler

    seen = []

    class Compiler:
        takes_context = True

        def __call__(self, markup, filename, display, **kw):
            seen.append(kw)
            return {"d": []}

        def texts(self, templates, display):
            return [f"text {t}" for t in templates]

        def head(self, markup, filename, display):
            return {"head": markup}

    surface = {n for n in dir(CliCompiler) if not n.startswith("_")}
    assert surface == {"takes_context", "texts", "head"}  # a new attribute: pass it through and test it here
    (tmp_path / "a.vuka.html").write_text("")
    c = Console(io.StringIO(), ticker=False)
    with c.compiling(tmp_path, Compiler()) as counted:
        for name in surface:
            assert hasattr(counted, name), name
        assert counted.takes_context is True
        assert counted.texts(["Home"], "a") == ["text Home"]
        assert counted.head("<head/>", "h.vuka.html", "h") == {"head": "<head/>"}
        counted("<div/>", "a.vuka.html", "a", signals=["x"], context="[]", state=[])
    assert seen == [{"signals": ["x"], "context": "[]", "state": []}]
    with c.compiling(tmp_path, lambda markup, filename, display, **kw: None) as counted:
        assert getattr(counted, "texts", None) is None and getattr(counted, "takes_context", False) is False


def test_compiling_keeps_the_compilers_other_calls(tmp_path, monkeypatch):
    """The startup compile's counting wrapper is still the compiler: its
    title (texts), head and template-variable support reach load_app."""

    class Compiler:
        takes_context = True

        def __call__(self, markup, filename, display, **kw):
            return {"ir": markup}

        def texts(self, templates, display):
            return [{"lit": t} for t in templates]

        def head(self, source, display):
            return {"head": None}

    c, _, _ = term(monkeypatch=monkeypatch)
    (tmp_path / "index.vuka.html").write_text("<p></p>")
    compiler = Compiler()
    with c.compiling(tmp_path, compiler) as counted:
        assert counted("<p></p>", "index.vuka.html", "pages/index.vuka.html") == {"ir": "<p></p>"}
        assert counted.texts(["Notes"], "x") == [{"lit": "Notes"}]
        assert counted.head("<head></head>", "x") == {"head": None}
        assert getattr(counted, "takes_context", False) is True
        assert getattr(counted, "nothing", None) is None
