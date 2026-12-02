"""End to end: the shop example — layouts around its pages, guards before them —
through the real engine and compiler (vuka-lang/web#164).

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know layouts and guards (or a platform wheel bundles them).
"""

import os
import signal
import subprocess
import sys
import urllib.error
import urllib.request

import pytest

from conftest import ROOT
from test_e2e import AppProcess, Live, _html, log, pytestmark  # noqa: F401 — the same skip

SHOP = ROOT / "examples" / "shop"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def fetch(url):
    """(status, Location, body), a redirect answered rather than followed."""
    try:
        with _opener.open(url, timeout=10) as r:
            return r.status, r.headers.get("Location"), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location"), e.read().decode()


class ShopProcess(AppProcess):
    def __init__(self, env):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(SHOP / "app.py")],
            cwd=SHOP,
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
def shop():
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1")
    a = ShopProcess(env)
    m = a.wait_for(r"vuka: serving shop on (http://\S+) \(3 pages\)")
    a.base = m.group(1)
    yield a
    if a.proc.poll() is None:
        a.proc.kill()
        a.proc.wait()


def test_layouts_and_guards_end_to_end(shop):
    base = shop.base

    # a page in its chain: default (title, the count's footer) around panel
    status, _, page = fetch(base + "/")
    assert status == 200, page
    assert (
        '<div data-vk-id="c1" class="site"><header><h1>Shop</h1></header><main><section class="panel">'
        '<p class="home">0<button class="inc"' in page
    ), page
    log("GET / -> the page in default and panel")

    # live: an event re-renders the chain against the new state
    c = Live(base, "/")
    m = c.reply(c.event("inc"))
    assert not m.get("error") and "<footer>count 1</footer>" in _html(m) and '<p class="home">1<button' in _html(m), m
    log("click inc -> the default layout's footer reads count 1")

    # a page in the default chain only
    status, _, page = fetch(base + "/login")
    assert status == 200 and '<h1>Sign in</h1></header><main><p class="login">' in page, page

    # guards: pass, redirect, refuse
    status, _, page = fetch(base + "/accounts/7?user=ann")
    assert status == 200 and '<p class="account">account 7</p>' in page and "<h1>Account</h1>" in page, page
    status, loc, _ = fetch(base + "/accounts/7")
    assert status == 302 and loc == "/login?next=%2Faccounts%2F7", (status, loc)
    status, _, page = fetch(base + "/accounts/8?user=ann")
    assert status == 403 and "not your account" in page, (status, page)
    status, _, page = fetch(base + "/accounts/404?user=ann")
    assert status == 404, (status, page)
    log("guards: 200 for the owner, 302 to /login signed out, 403 and 404 refused")

    # a live navigation to a guarded page: redirected where the guard sends it
    c.ref += 1
    c.send({"type": "navigate", "ref": c.ref, "url": "/accounts/7"})
    m = c.reply(c.ref)
    assert m["type"] == "redirect" and m["url"] == "/login?next=%2Faccounts%2F7", m
    log("navigate /accounts/7 signed out -> redirect", m["url"])

    shop.proc.send_signal(signal.SIGINT)
    assert shop.proc.wait(timeout=30) == 0, "".join(shop.err)
