"""End to end: a copy of the islands example — a Python page placing a
browser component of ``islands/`` — served by the real engine, its islands
built by ``vuka islands``.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know islands (the manifest's ``islands``, the ``islands`` command and
``vuka ir -islands``), or a platform wheel bundles them.
"""

import json
import os
import re
import shutil
import time
import urllib.request
from pathlib import Path

import pytest

from test_css_e2e import Proc
from test_e2e import Live, _html, log, pytestmark  # noqa: F401 — the same skip

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "islands"
LOADER = re.compile(r'<script src="(/_vuka/c/loader\.js\?v=[^"]+)" defer></script>')
ISLANDS = re.compile(r'"i":(\{[^}]*\})')


def fetch(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.headers, r.read().decode()


@pytest.fixture
def islands(tmp_path):
    root = tmp_path / "islands"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("__pycache__", ".vuka", "vuka-island.d.ts"))
    procs = []

    def start(*args, dev=False):
        env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1")
        env.pop("VUKA_DEV", None)
        env.pop("VUKA_DEV_LIVE_KEY", None)
        p = Proc(root, env, *(["--dev"] if dev else []), *args)
        procs.append(p)
        p.base = p.wait_for(r"vuka: serving islands on (http://\S+) \(1 page\)").group(1)
        return p

    start.root = root
    yield start
    for p in procs:
        if p.proc.poll() is None:
            p.proc.kill()
            p.proc.wait()


def wait_err(a, pattern, timeout=60):
    """Wait for ``pattern`` in what the app wrote to stderr (its errors)."""
    rx = re.compile(pattern)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if rx.search("".join(a.err)):
            return
        time.sleep(0.05)
    raise AssertionError(f"no {pattern!r} in the app's errors:\n{''.join(a.err)}")


def chunks(base):
    """The islands the page's loader knows: name -> [chunk URL, adapter URL]."""
    status, _, page = fetch(base + "/")
    assert status == 200, page
    m = LOADER.search(page)
    assert m, page
    _, _, loader = fetch(base + m.group(1).split("?")[0])
    i = ISLANDS.search(loader)
    assert i, loader[:400]
    return json.loads(i.group(1))


def test_island_page(islands):
    a = islands()
    status, _, page = fetch(a.base + "/")
    assert status == 200
    # the host element, the island's props the page's state; its fallback
    assert (
        '<vk-island data-vk-s="host:Board#i0" data-vk-island="Counter" data-vk-client="load" '
        'data-vk-props="{&#34;count&#34;:1,&#34;label&#34;:&#34;Clicks&#34;,'
        '&#34;onPick&#34;:{&#34;$vk&#34;:&#34;fn&#34;,&#34;e&#34;:&#34;onpick&#34;}}" data-vk-on-onpick="'
    ) in page, page
    assert '<p class="fallback">Loading the counter…</p></vk-island>' in page, page
    # the built chunk, served as a built Go app's: immutable, minified
    url = chunks(a.base)["Counter"][0]
    assert re.fullmatch(r"/_vuka/i/counter\.[0-9a-f]{8}\.js", url), url
    status, headers, js = fetch(a.base + url)
    assert (
        status == 200
        and "immutable" in headers["Cache-Control"]
        and headers["Content-Type"].startswith("text/javascript")
    )
    assert "replaceChildren" in js and "\n  " not in js
    assert (islands.root / ".vuka" / ".gitignore").read_text() == "*\n"
    log("island chunk served:", url)

    # live: the page's event changes the island's props on its host element
    # (the same placement, which the browser runtime keeps mounted and
    # updates); the island's onPick is the page's pick, with the call's
    # argument
    c = Live(a.base, "/")
    m = c.reply(c.event("inc"))
    assert m["type"] == "patch" and not m.get("error"), m
    html = _html(m)
    assert 'data-vk-s="host:Board#i0" data-vk-island="Counter"' in html and "{&#34;count&#34;:2," in html, m
    c.ref += 1
    c.send(
        {"type": "event", "ref": c.ref, "target": f"{c.id}:pick", "event": "island", "data": {"day": "mon", "count": 2}}
    )
    m = c.reply(c.ref)
    assert not m.get("error") and "picked mon at 2" in _html(m) + json.dumps(m, ensure_ascii=False), m
    log("island props patched; onPick -> pick:", "picked mon at 2")


def test_island_dev_rebuild(islands):
    a = islands(dev=True)
    first = chunks(a.base)["Counter"][0]
    status, headers, js = fetch(a.base + first)
    assert status == 200 and "immutable" not in headers.get("Cache-Control", "") and "sourceMappingURL" in js
    # an edited island builds again; the engine, not restarted, serves the new build
    src = islands.root / "islands" / "Counter.ts"
    src.write_text(src.read_text().replace("(+${local} here)", "(+${local} in the browser)"))
    a.wait_for(r"vuka: reloaded islands/Counter\.ts")
    deadline = time.monotonic() + 10
    while (now := chunks(a.base)["Counter"][0]) == first and time.monotonic() < deadline:
        time.sleep(0.1)
    assert now != first
    _, _, js = fetch(a.base + now)
    assert "in the browser" in js
    assert not any("restarting engine" in line for line in a.lines), "".join(a.lines)
    log("island rebuilt in place:", first, "->", now)

    # a page naming a prop the island doesn't have: the error, the last good build serving
    page = islands.root / "pages" / "index.vuka.html"
    good = page.read_text()
    page.write_text(good.replace('label="Clicks"', 'lable="Clicks"'))
    wait_err(a, r"error\[E0380\]: <Counter> has no prop lable")
    wait_err(a, r"did you mean label\?")
    status, _, html = fetch(a.base + "/")
    assert status == 200 and "label&#34;:&#34;Clicks" in html
    # an island's prop renamed: the pages are checked against it anew
    page.write_text(good)
    a.wait_for(r"vuka: reloaded pages/index\.vuka\.html")
    src.write_text(src.read_text().replace("label: string", "title: string").replace("current.label", "current.title"))
    wait_err(a, r"<Counter> has no prop label: islands/Counter\.ts declares it nowhere")
    log("a page checked against an edited island:", "label -> title is an error")


def test_island_build_error_fails_startup(islands):
    (islands.root / "islands" / "Broken.ts").write_text(
        "import { nope } from './missing'\nexport function mount(el: HTMLElement, props: {}) { nope() }\n"
    )
    p = Proc(islands.root, dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1"))
    assert p.proc.wait(timeout=60) == 1
    wait_err(p, r"islands/Broken\.ts.*missing|missing.*islands/Broken\.ts", timeout=5)
