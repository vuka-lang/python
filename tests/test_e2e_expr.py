"""End to end: expressions and computed attributes (vuka-lang/vuka#637, #638)
through the real compiler and engine: disabled={busy}, if len(items) == 0,
and a class toggle, first render and live patches.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know expressions (or a platform wheel bundles them).
"""

import os
import signal
import subprocess
import sys
import textwrap

import pytest
from test_e2e import AppProcess, Live, _html, get, log, pytestmark  # noqa: F401 — the same skip

PAGE = textwrap.dedent(
    """\
    <script lang="python">
    import vuka


    @vuka.live()
    class Todo(vuka.Live):
        busy: bool = False
        items: list[str] = []

        def toggle(self):
            self.busy = not self.busy

        def add(self, text: str):
            self.items = self.items + [text]
    </script>

    <main class="todo" class:busy={busy}>
      <button class="add" disabled={busy} onClick={add("x")}>add</button>
      <button class="toggle" onClick={toggle}>toggle</button>
      if len(items) == 0 {
        <p class="empty">Nothing yet.</p>
      } else {
        <p class="count">{len(items)} items</p>
      }
    </main>
    """
)


class ExprApp(AppProcess):
    def __init__(self, root, env):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(root / "app.py")],
            cwd=root,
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
def app(tmp_path):
    root = tmp_path / "todo"
    (root / "pages").mkdir(parents=True)
    (root / "pages" / "index.vuka.html").write_text(PAGE)
    (root / "app.py").write_text("import vuka\n\nif __name__ == '__main__':\n    vuka.run()\n")
    a = ExprApp(root, dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1"))
    m = a.wait_for(r"vuka: serving \S+ on (http://\S+) \(1 page")
    a.base = m.group(1)
    yield a
    if a.proc.poll() is None:
        a.proc.kill()
        a.proc.wait()


# add("x") renders its argument in the event's name (vuka-lang/vuka#828, event targets)
ADD = '<button class="add" disabled data-vk-on-click='
ADD_ON = '<button class="add" data-vk-on-click='


def test_expressions_end_to_end(app):
    status, page = get(app.base + "/")
    assert status == 200, page
    assert 'class="todo">' in page and ADD_ON in page and " disabled" not in page, page
    assert '<p class="empty">Nothing yet.</p>' in page, page
    log("GET / -> class todo, add enabled, the empty branch")

    c = Live(app.base, "/")
    m = c.reply(c.event("toggle"))
    out = _html(m)
    assert not m.get("error") and 'class="busy todo">' in out and ADD in out, m
    assert '<p class="empty">Nothing yet.</p>' in out, m
    log("click toggle -> class:busy on, disabled={busy} written bare")

    m = c.reply(c.event("add", args=["x"]))
    out = _html(m)
    assert not m.get("error") and '<p class="count">1 items</p>' in out and "empty" not in out, m
    log("click add -> if len(items) == 0 takes the else branch: 1 items")

    m = c.reply(c.event("toggle"))
    out = _html(m)
    assert not m.get("error") and 'class="todo">' in out and ADD_ON in out and " disabled" not in out, m
    log("click toggle -> class:busy off, disabled omitted")

    app.proc.send_signal(signal.SIGINT)
    assert app.proc.wait(timeout=30) == 0, "".join(app.err)
