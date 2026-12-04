"""End to end: a vuka.State signal and a JS command chain in a real browser.

A page with ``open: vuka.State[bool] = False`` toggles its panel entirely in
the browser — the engine renders the runtime's bindings and chains, the
runtime runs them — and the host is never called for it; an event's patch
then renders the signal's initial value again, and the browser's wins.

Runs as test_e2e does (VUKA_ENGINE_BIN and VUKA_BIN, or a platform wheel),
in headless Chrome over the DevTools protocol: VUKA_CHROME, else the usual
install places; skipped without one.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest
from conftest import FIXTURES
from test_e2e import AppProcess, log, pytestmark  # noqa: F401 — the same skip

APP = FIXTURES / "signals"


def _chrome():
    for c in (
        os.environ.get("VUKA_CHROME"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ):
        if c and Path(c).is_file():
            return c
    return None


CHROME = _chrome()


def _native(cmd):
    """cmd as the machine runs it: from a Python under Rosetta (the x86_64 wheel's
    tests on an arm64 Mac), Chrome would start translated too, and take a minute
    to open its DevTools port."""
    if sys.platform == "darwin":
        r = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"], check=False, capture_output=True, text=True)
        if r.stdout.strip() == "1":
            return ["arch", "-arm64", *cmd]
    return cmd


websockets = pytest.importorskip("websockets")


class SignalsProcess(AppProcess):
    def __init__(self, env):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(APP / "app.py")],
            cwd=APP,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        import queue
        import threading

        self.out = queue.Queue()
        self.lines, self.err = [], []
        threading.Thread(target=self._pump, args=(self.proc.stdout, self.out), daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()


@pytest.fixture
def signals_app(tmp_path):
    calls = tmp_path / "calls.txt"
    calls.write_text("")
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1", CALLS_FILE=str(calls))
    a = SignalsProcess(env)
    m = a.wait_for(r"vuka: serving signals on (http://\S+) \(1 page")
    a.base, a.calls = m.group(1), calls
    yield a
    if a.proc.poll() is None:
        a.proc.kill()
        a.proc.wait()


class Page:
    """One page of headless Chrome, driven over the DevTools protocol."""

    def __init__(self, ws):
        self.ws, self.n = ws, 0

    async def send(self, method, **params):
        self.n += 1
        n = self.n
        await self.ws.send(json.dumps({"id": n, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == n:
                if "error" in msg:
                    raise AssertionError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def eval(self, js):
        r = await self.send("Runtime.evaluate", expression=js, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise AssertionError(f"{js}: {r['exceptionDetails']}")
        return r["result"].get("value")

    async def until(self, js, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if await self.eval(js):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"never true: {js}\n{await self.eval('document.body.outerHTML')}")


def _browse(base, check):
    """Opens base in headless Chrome and runs check(page) on it."""
    profile = tempfile.mkdtemp(prefix="vkchrome")
    chrome = subprocess.Popen(
        _native(
            [
                CHROME,
                "--headless=new",
                "--remote-debugging-port=0",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "about:blank",
            ]
        ),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        port_file = Path(profile) / "DevToolsActivePort"
        deadline = time.monotonic() + 20
        while not port_file.is_file() or not port_file.read_text().strip():
            if time.monotonic() > deadline:
                raise AssertionError("Chrome never opened its DevTools port")
            time.sleep(0.05)
        port = port_file.read_text().split()[0]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=10) as r:
            target = next(t for t in json.load(r) if t["type"] == "page")
        asyncio.run(_session(target["webSocketDebuggerUrl"], base, check))
    finally:
        chrome.terminate()
        try:
            chrome.wait(timeout=10)
        except subprocess.TimeoutExpired:
            chrome.kill()
            chrome.wait()
        _rmtree_retry(profile)


def _rmtree_retry(path, attempts=20, delay=0.25):
    # the browser's helper processes may still be writing the profile as it
    # exits; retry briefly so a straggler doesn't fail the run — a real leak
    # still raises on the last attempt
    for i in range(attempts):
        try:
            shutil.rmtree(path)
            return
        except OSError:
            if i == attempts - 1:
                raise
            time.sleep(delay)


async def _session(ws_url, base, check):
    async with websockets.connect(ws_url, max_size=None) as ws:
        p = Page(ws)
        await p.send("Page.enable")
        await p.send("Page.navigate", url=base + "/")
        await p.until("document.querySelector('.box') !== null && document.readyState === 'complete'")
        await check(p)


@pytest.mark.skipif(CHROME is None, reason="set VUKA_CHROME (or install Chrome) to run the browser test")
def test_signal_and_chain_in_the_browser(signals_app):
    calls = signals_app.calls

    async def check(p):
        assert await p.eval("document.querySelector('.box').hidden") is True
        assert await p.eval("document.querySelector('.toggle').getAttribute('aria-expanded')") == "false"
        await p.until("document.querySelector('[data-vk-id]') !== null")
        mounted = calls.read_text()

        # the chain and the signal's write run in the browser
        await p.eval("document.querySelector('.tone').click()")
        await p.until("document.querySelector('.box').classList.contains('warm')")
        await p.eval("document.querySelector('.toggle').click()")
        await p.until("!document.querySelector('.box').hidden")
        assert await p.eval("document.querySelector('.toggle').getAttribute('aria-expanded')") == "true"
        await asyncio.sleep(0.3)
        assert calls.read_text() == mounted, "a chain or a signal's write called the host"
        log("toggled in the browser; the host's calls:", mounted.split())

        # an event reaches the host without the signal; its patch renders
        # the signal's initial value, and the browser's wins
        await p.eval("document.querySelector('.inc').click()")
        await p.until("document.querySelector('.count').textContent === '1'")
        await asyncio.sleep(0.2)
        assert not await p.eval("document.querySelector('.box').hidden"), "the patch took the browser's value"
        assert await p.eval("document.querySelector('.box').classList.contains('warm')")
        new = calls.read_text()[len(mounted) :].split("\n")
        assert new[0] == "inc count", new

        await p.eval("document.querySelector('.toggle').click()")
        await p.until("document.querySelector('.box').hidden")
        await asyncio.sleep(0.2)
        assert calls.read_text().count("inc") == 1

    _browse(signals_app.base, check)


def test_signal_page_html(signals_app):
    """The engine's first render: bindings at the initial value, the chain
    and the write as the runtime's attributes; the host's state lacks the
    signal."""
    with urllib.request.urlopen(signals_app.base + "/", timeout=10) as r:
        page = r.read().decode()
    assert 'aria-expanded="false" data-vk-b-aria-expanded=' in page, page
    assert "data-vk-js-click=" in page and "state_toggle" in page and "toggle_class" in page, page
    assert '<section data-vk-ref="box" class="box" hidden data-vk-b-hidden=' in page, page
    assert calls_lines(signals_app.calls)[:1] == ["mount"]


def calls_lines(p):
    return [x for x in p.read_text().split("\n") if x]
