"""End to end: a copy of the counter example with a ``public/`` folder, its
files served by the real engine beside the pages.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
whose engine knows the manifest's ``assets`` (or a platform wheel bundles
them).
"""

import os
import shutil
import time
import urllib.error
import urllib.request

import pytest

from conftest import EXAMPLE
from test_css_e2e import Proc
from test_e2e import log, pytestmark  # noqa: F401 — the same skip

LOGO = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><rect width="1" height="1"/></svg>\n'


def get(url, **headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


@pytest.fixture
def counter(tmp_path):
    root = tmp_path / "counter"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    (root / "public").mkdir()
    (root / "public" / "logo.svg").write_text(LOGO)
    (root / "public" / "app.3f9a1c2b.js").write_text("export default 1\n")
    (root / "public" / "index.html").write_text("<p>not the page</p>")
    (root / "public" / ".secret").write_text("SECRET")
    (tmp_path / "outside.txt").write_text("SECRET")
    procs = []

    def start(dev=False):
        env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", FEED_TICK="0", PYTHONUNBUFFERED="1")
        env.pop("VUKA_DEV", None)
        env.pop("VUKA_DEV_LIVE_KEY", None)
        p = Proc(root, env, *(["--dev"] if dev else []))
        procs.append(p)
        p.base = p.wait_for(r"vuka: serving counter on (http://\S+) \(2 pages\)").group(1)
        return p

    start.root = root
    yield start
    for p in procs:
        if p.proc.poll() is None:
            p.proc.kill()
            p.proc.wait()


@pytest.mark.parametrize("dev", [False, True], ids=["prod", "dev"])
def test_public_served_beside_the_counter(counter, dev):
    a = counter(dev=dev)
    status, headers, body = get(a.base + "/logo.svg")
    assert status == 200 and body == LOGO, (status, body, a.lines, a.err)
    assert headers["Content-Type"] == "image/svg+xml"
    assert headers["Cache-Control"] == "public, max-age=0, must-revalidate"
    etag = headers["ETag"]
    assert etag
    assert get(a.base + "/logo.svg", **{"If-None-Match": etag})[0] == 304

    status, headers, _ = get(a.base + "/app.3f9a1c2b.js")
    assert status == 200 and headers["Cache-Control"] == "public, max-age=31536000, immutable"

    assert get(a.base + "/missing.png")[0] == 404
    for p in ("/.secret", "/%2e%2e/outside.txt", "/..%2foutside.txt"):
        status, _, body = get(a.base + p)
        assert status == 404 and "SECRET" not in body, p

    # the page route wins over public/index.html
    status, _, page = get(a.base + "/")
    assert status == 200 and "not the page" not in page and "data-vk-token" in page

    # a changed file is served as it now is: nothing rebuilt, nothing restarted
    later = time.time() + 2
    logo = counter.root / "public" / "logo.svg"
    logo.write_text("<svg/>")
    os.utime(logo, (later, later))
    status, headers, body = get(a.base + "/logo.svg", **{"If-None-Match": etag})
    assert status == 200 and body == "<svg/>" and headers["ETag"] != etag
    if dev:
        time.sleep(0.5)
        assert not [ln for ln in a.lines if "reloaded" in ln], a.lines
    log("public/ served:", a.base + "/logo.svg")
