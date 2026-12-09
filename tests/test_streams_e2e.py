"""End to end: streams and presence through the real engine and compiler.

A feed page appends to a ``vuka.Stream`` — the reply to an event carries
the one row it inserted, never the list — and a room page tracks each
visitor, its ``vuka.Presence`` list showing both pages joined and dropping
one when its socket closes. Runs with VUKA_ENGINE_BIN and VUKA_BIN set (or
a platform wheel), as test_e2e does.
"""

import json
import os
import re
import subprocess
import sys
import time

import pytest
from test_e2e import INSTANCE, TOKEN, Live, _have, _html, get, log

from vuka._run import ENGINE_ENV, VUKA_ENV

pytestmark = pytest.mark.skipif(
    not (_have(ENGINE_ENV, "vuka-engine") and _have(VUKA_ENV, "vuka")),
    reason="set VUKA_ENGINE_BIN and VUKA_BIN (or install a platform wheel) to run the end-to-end test",
)

FEED = """<script lang="python">
import vuka


@vuka.live("/feed")
class Feed(vuka.Live):
    count: int = 0
    messages: vuka.Stream[dict]

    def mount(self):
        self.messages.insert(*[{"id": i, "text": f"message {i}"} for i in range(50)])
        self.count = 50

    def add(self, text: str):
        self.count += 1
        self.messages.insert({"id": 1000 + self.count, "text": text})

    def remove(self, id: int):
        self.count -= 1
        self.messages.delete(id)
</script>

<section>
  <ul class="log">
    for _, m := range messages.Rows() {
      <li key={m.id}>{m.text}<button onClick={remove(m.id)}>x</button></li>
    }
  </ul>
  <p class="count">{count}</p>
</section>
"""

ROOM = """<script lang="python">
import vuka


@vuka.live("/room/{room}", subscribe="room:{room}")
class Room(vuka.Live):
    room: vuka.Url[str] = "lobby"
    user: vuka.Url[str] = ""
    topic: str = ""
    online: vuka.Presence(field="topic")
    diffs: int = 0

    def mount(self):
        self.topic = f"room:{self.room}"
        self.track(self.topic, self.user, name=self.user.title())

    def presence_diff(self, topic, joins, leaves):
        self.diffs += 1
</script>

<main>
  <ul class="online">
    for _, p := range online {
      <li key={p.key}>{p.key}</li>
    }
  </ul>
  <p class="diffs">{diffs}</p>
</main>
"""


@pytest.fixture
def served(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "feed.vuka.html").write_text(FEED)
    (tmp_path / "pages" / "room.vuka.html").write_text(ROOM)
    (tmp_path / "app.py").write_text("import vuka\n\nvuka.run()\n")
    env = dict(os.environ, VUKA_ADDR="127.0.0.1:0", PYTHONUNBUFFERED="1")
    proc = subprocess.Popen(
        [sys.executable, "-u", "app.py"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    out = []
    deadline = time.monotonic() + 90
    base = None
    while time.monotonic() < deadline and base is None:
        line = proc.stdout.readline()
        if not line:
            break
        out.append(line)
        m = re.search(r"serving \S+ on (http://\S+)", line)
        if m:
            base = m.group(1)
    assert base, "".join(out)
    yield base
    proc.kill()
    proc.wait()


class Live2(Live):
    """A page joined with protocol v2 and the stream extension, as the runtime joins."""

    def __init__(self, base, path):
        from websockets.sync.client import connect

        status, html = get(base + path)
        assert status == 200, html
        self.page = html
        self.ws = connect(
            "ws" + base[len("http") :] + "/_vuka/live?t=" + TOKEN.search(html).group(1), origin=base, open_timeout=10
        ).__enter__()
        self.ref = 1
        self.send({"type": "join", "ref": 1, "v": 2, "ext": ["stream"]})
        m = self.recv()
        assert m["type"] == "render", m
        self.id = INSTANCE.search(html).group(1)


def test_stream_patch_carries_one_row(served):
    base = served
    page = Live2(base, "/feed")
    assert page.page.count("<li data-vk-row=") == 50 and 'data-vk-stream="messages"' in page.page
    ref = page.event("add", args=["hello stream"])
    raw = None
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        raw = page.ws.recv(timeout=10)
        if json.loads(raw).get("ref") == ref:
            break
    m = json.loads(raw)
    assert m["type"] == "patch" and not m.get("error"), m
    assert raw.count("hello stream") == 1 and "message " not in raw, raw
    assert '"o":[["e","1051"]]' in raw, raw
    log(f"add one row to 50: a {len(raw)}-byte reply (the page was {len(page.page)} bytes): {raw}")
    assert len(raw) < 600, raw

    ref = page.event("remove", args=[7])
    while True:
        raw = page.ws.recv(timeout=10)
        if json.loads(raw).get("ref") == ref:
            break
    assert '["d","7"]' in raw and "message " not in raw, raw
    log(f"remove one row: a {len(raw)}-byte reply: {raw}")


def _online(m):
    """The online list's items, the keys the engine writes on keyed items (data-vk-key) dropped."""
    found = re.findall(r'<ul class="online">(.*?)</ul>', _html(m))
    return re.sub(r' data-vk-key="[^"]*"', "", found[-1]) if found else None


def test_presence_two_pages(served):
    base = served
    ada = Live(base, "/room/lobby?user=ada")
    bob = Live(base, "/room/lobby?user=bob")
    # ada's page sees bob join; bob's own render already lists both
    m = ada.until(">bob</li>")
    assert _online(m) == "<li>ada</li><li>bob</li>", _html(m)
    assert _online({"html": bob.html}) == "<li>ada</li><li>bob</li>" or _online(bob.until(">ada</li>")) == "<li>ada</li><li>bob</li>"
    log("two pages joined: ada sees", _online(m))

    # bob's page closes: his membership ends, ada's list drops him
    bob.ws.close()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        m = ada.recv(deadline - time.monotonic())
        if _online(m) == "<li>ada</li>":
            break
    else:
        raise AssertionError("ada's list never dropped bob")
    diffs = re.findall(r'<p class="diffs">(\d+)</p>', _html(m))
    assert diffs and int(diffs[-1]) >= 2, _html(m)
    log("bob closed: ada sees", _online(m), "after", diffs[-1], "presence diffs")


def test_manifest_declares_streams_and_presence(tmp_path):
    """The manifest the SDK writes for the two pages, checked by the engine at ready (the fixture's start)."""
    from vuka._app import load_app
    from vuka._ir import CliCompiler
    from vuka._run import _binary

    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "feed.vuka.html").write_text(FEED)
    (tmp_path / "pages" / "room.vuka.html").write_text(ROOM)
    app = load_app(tmp_path / "pages", CliCompiler(_binary(VUKA_ENV, None, "vuka")))
    comps = {c["name"]: c for c in app.manifest["components"]}
    assert comps["Feed"]["state"]["messages"] == {"kind": "stream", "key": ["id"]}
    assert comps["Room"]["state"]["online"] == {"kind": "presence", "topic": {"path": ["topic"]}}
    assert set(app.caps()) >= {"streams", "presence"}
    feed_ir = json.dumps(comps["Feed"]["ir"])
    assert '"t": "stream"' in feed_ir and '"t": "rows"' in feed_ir
