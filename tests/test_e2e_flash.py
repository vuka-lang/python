"""End to end: the shop example's flash messages and error pages through
the real engine and compiler (vuka-lang/web#168).

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know them (or a platform wheel bundles them).
"""

import http.cookiejar
import signal
import urllib.error
import urllib.request

from test_e2e import Live, _html, log, pytestmark  # noqa: F401 — the same skip
from test_e2e_layouts import _NoRedirect, shop  # noqa: F401 — the shop fixture


class Browser:
    """Requests as a browser's: cookies kept, HTML asked for, redirects answered."""

    def __init__(self, base):
        self.base = base
        self.opener = urllib.request.build_opener(
            _NoRedirect, urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def go(self, method, path):
        req = urllib.request.Request(self.base + path, method=method, headers={"Accept": "text/html"})
        if method != "GET":
            req.add_header("Origin", self.base)
        try:
            with self.opener.open(req, timeout=10) as r:
                return r.status, r.headers.get("Location"), r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Location"), e.read().decode()


def test_error_pages_end_to_end(shop):  # noqa: F811
    b = Browser(shop.base)
    # a path nothing serves: errors/404.vuka.html, in the engine's document
    status, _, page = b.go("GET", "/nope")
    assert status == 404, page
    assert (
        "<title>404 Not Found</title>" in page and '<main class="error"><h1>404 Not Found</h1><p>not found</p>' in page
    ), page
    # a guard's refusal: 404 by its page, 403 by the default one
    status, _, page = b.go("GET", "/accounts/404?user=ann")
    assert status == 404 and "<h1>404 Not Found</h1><p>no such account</p>" in page, page
    status, _, page = b.go("GET", "/accounts/8?user=ann")
    assert status == 403 and '<main class="error other"><h1>403</h1><p>not your account</p></main>' in page, page
    log("error pages: 404 for an unknown path and a not_found refusal, default for the 403")
    shop.proc.send_signal(signal.SIGINT)
    assert shop.proc.wait(timeout=30) == 0, "".join(shop.err)


def test_flash_end_to_end(shop):  # noqa: F811
    base = shop.base
    b = Browser(base)

    # a guard's redirect carries its flash to the page it sends the visitor to, once
    status, loc, _ = b.go("GET", "/accounts/7")
    assert status == 302 and loc == "/login?next=%2Faccounts%2F7", (status, loc)
    status, _, page = b.go("GET", loc)
    assert status == 200 and '<ul class="flash"><li class="warning">Sign in first</li></ul>' in page, page
    status, _, page = b.go("GET", loc)
    assert status == 200 and "Sign in first" not in page, page
    log("guard redirect -> the login page shows its flash once")

    # an endpoint's 303 carries its flash
    status, loc, _ = b.go("POST", "/orders")
    assert status == 303 and loc == "/", (status, loc)
    _, _, page = b.go("GET", "/")
    assert '<li class="success">Order placed</li>' in page, page
    _, _, page = b.go("GET", "/")
    assert "Order placed" not in page, page
    log("POST /orders -> 303, the page shows the order's flash once")

    # live: an event's flash shows in its render, and goes with the next event
    c = Live(base, "/")
    m = c.reply(c.event("save"))
    assert not m.get("error") and '<li class="success">Saved</li>' in _html(m), m
    m = c.reply(c.event("inc"))
    assert not m.get("error") and "Saved" not in _html(m) and '<p class="home">1<button' in _html(m), m
    log("click save -> Saved, click inc -> gone")

    # a navigation a guard redirects: the page it lands on shows the flash
    c.ref += 1
    c.send({"type": "navigate", "ref": c.ref, "url": "/accounts/7"})
    m = c.reply(c.ref)
    assert m["type"] == "redirect" and m["url"] == "/login?next=%2Faccounts%2F7", m
    c.ref += 1
    c.send({"type": "navigate", "ref": c.ref, "url": m["url"]})
    m = c.reply(c.ref)
    assert not m.get("error") and '<li class="warning">Sign in first</li>' in _html(m), m
    log("navigate /accounts/7 -> redirect, the login page shows the guard's flash")

    shop.proc.send_signal(signal.SIGINT)
    assert shop.proc.wait(timeout=30) == 0, "".join(shop.err)
