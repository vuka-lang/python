"""End to end: a copy of the counter example with a stylesheet, served by the
real engine with the stylesheet ``vuka css`` built linked from its pages.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know the manifest's ``css`` and the ``css`` command (or a platform wheel
bundles them). The Tailwind case needs the Tailwind CLI too (tailwindcss on
PATH); a plain stylesheet needs nothing more.
"""

import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import urllib.request

import pytest

from conftest import EXAMPLE
from test_e2e import AppProcess, log, pytestmark  # noqa: F401 — the same skip

LINK = re.compile(r'<link rel="stylesheet" href="(/_vuka/app\.css\?v=[^"]+)">')


class Proc(AppProcess):
    def __init__(self, root, env, *args):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", "app.py", *args],
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.out = queue.Queue()
        self.lines, self.err = [], []
        threading.Thread(target=self._pump, args=(self.proc.stdout, self.out), daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()


def fetch(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.headers, r.read().decode()


@pytest.fixture
def counter(tmp_path):
    root = tmp_path / "counter"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    procs = []

    def start(css, *args, dev=False):
        (root / "app.css").write_text(css)
        env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", FEED_TICK="0", PYTHONUNBUFFERED="1")
        env.pop("VUKA_DEV", None)
        env.pop("VUKA_DEV_LIVE_KEY", None)
        p = Proc(root, env, *(["--dev"] if dev else []), *args)
        procs.append(p)
        p.base = p.wait_for(r"vuka: serving counter on (http://\S+) \(2 pages\)").group(1)
        return p

    start.root = root
    yield start
    for p in procs:
        if p.proc.poll() is None:
            p.proc.kill()
            p.proc.wait()


def linked(base):
    status, _, page = fetch(base + "/")
    assert status == 200, page
    m = LINK.search(page)
    assert m, page
    head = page.index("</head>")
    assert page.index(m.group(0)) < head, page
    return m.group(1)


def test_plain_stylesheet(counter):
    a = counter(".counter { color: #123456 }\n")
    href = linked(a.base)
    status, headers, css = fetch(a.base + href)
    assert status == 200 and css == ".counter { color: #123456 }\n"
    assert headers["Content-Type"].startswith("text/css") and "immutable" in headers["Cache-Control"]
    assert (counter.root / ".vuka" / ".gitignore").read_text() == "*\n"
    log("plain stylesheet linked:", href)


@pytest.mark.skipif(not shutil.which("tailwindcss"), reason="no Tailwind CLI (tailwindcss) on PATH")
def test_tailwind_stylesheet(counter):
    # the class only the page uses, the one a Python module uses, a .venv's left out
    index = counter.root / "pages" / "index.vuka.html"
    index.write_text(index.read_text().replace('class="count"', 'class="count text-red-500"', 1))
    (counter.root / "styles.py").write_text('BADGE = "font-bold"\n')
    (counter.root / ".venv" / "lib").mkdir(parents=True)
    (counter.root / ".venv" / "lib" / "dep.py").write_text('X = "bg-blue-700"\n')
    a = counter('@import "tailwindcss";\n')
    status, _, css = fetch(a.base + linked(a.base))
    assert status == 200
    assert ".text-red-500" in css and ".font-bold" in css and "bg-blue-700" not in css
    assert "\n  " not in css  # minified outside development


def test_dev_stylesheet_reloads(counter):
    a = counter(".counter{color:red}", dev=True)
    status, _, page = fetch(a.base + "/")
    assert "<style data-vk-app>.counter{color:red}</style>" in page, page
    (counter.root / "app.css").write_text(".counter{color:blue}")
    a.wait_for(r"vuka: reloaded app\.css")
    status, _, css = fetch(a.base + "/_vuka/app.css")
    assert status == 200 and css == ".counter{color:blue}"
