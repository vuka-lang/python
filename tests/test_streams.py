"""vuka.Stream and vuka.Presence: the manifest, the reply's operations and tracks, the presence_diff call."""

from dataclasses import dataclass

import pytest

import vuka
from vuka._app import load_app
from vuka._errors import VukaError
from vuka._worker import Worker

FEED_IR = {
    "s": ['<ul class="log"', ">", "</ul><p>", "</p>"],
    "d": [
        {"t": "stream", "p": ["messages"]},
        {
            "t": "rows",
            "over": ["messages"],
            "as": "m",
            "key": ["id"],
            "tree": {
                "s": ['<li data-vk-row="', '">', "</li>"],
                "d": [{"t": "v", "p": ["m", "id"], "esc": "attr"}, {"t": "v", "p": ["m", "text"], "esc": "text"}],
            },
        },
        {"t": "v", "p": ["count"], "esc": "text"},
    ],
}

FEED = """
import vuka
from dataclasses import dataclass


@dataclass
class Message:
    id: int
    text: str


@vuka.live("/feed")
class Feed(vuka.Live):
    count: int = 0
    messages: vuka.Stream(limit=100, trim="end")[Message]

    def mount(self):
        self.messages.insert(Message(1, "a"), Message(2, "b"))

    def ops(self):
        self.messages.prepend({"id": 0, "text": "first"})
        self.messages.insert_at(1, {"id": 9, "text": "nine"})
        self.messages.delete(2, Message(1, "a"))
        self.messages.reset({"id": 5, "text": "five"})
        self.messages.limit(10, trim="start")

    def bad(self):
        self.messages.insert({"text": "no id"})
"""

ROOM = """
import vuka


@vuka.live("/room/{room}", subscribe="room:{room}")
class Room(vuka.Live):
    room: vuka.Url[str] = "lobby"
    online: vuka.Presence(field="room")
    lobby: vuka.Presence("lobby")
    seen: int = 0

    def mount(self):
        self.track(self.room, "ada", name="Ada")

    def leave(self):
        self.untrack(self.room)

    def presence_diff(self, topic, joins, leaves):
        self.seen += len(joins) - len(leaves)
"""


def _app(write_page, tmp_path, *pages):
    for rel, header, ir in pages:
        write_page(rel, header)
    irs = {rel.split("/")[-1]: ir for rel, _, ir in pages}
    return load_app(tmp_path / "pages", lambda markup, filename, display: irs[filename[: -len(".vuka.html")]])


ROOM_IR = {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["seen"], "esc": "text"}]}


def test_manifest(write_page, tmp_path):
    app = _app(write_page, tmp_path, ("feed", FEED, FEED_IR), ("room", ROOM, ROOM_IR))
    comps = {c["name"]: c for c in app.manifest["components"]}
    assert comps["Feed"]["state"] == {
        "count": {"kind": "int"},
        "messages": {"kind": "stream", "key": ["id"], "limit": 100, "trim": "end"},
    }
    assert comps["Room"]["state"]["online"] == {"kind": "presence", "topic": {"path": ["room"]}}
    assert comps["Room"]["state"]["lobby"] == {"kind": "presence", "topic": {"const": "lobby"}}
    assert app.caps() == ["streams", "presence"]


def test_stream_ops_in_replies(write_page, tmp_path):
    app = _app(write_page, tmp_path, ("feed", FEED, FEED_IR))
    w = Worker(app.components)
    r = w.mount({"component": "Feed", "session": "s", "url": "/feed", "state": {}})
    assert r["state"] == {"count": 0}
    assert r["streams"] == {"messages": [{"op": "insert", "rows": [{"id": 1, "text": "a"}, {"id": 2, "text": "b"}]}]}
    r = w.event({"component": "Feed", "session": "s", "state": {"count": 0}, "event": "ops", "args": []})
    assert r["streams"]["messages"] == [
        {"op": "prepend", "rows": [{"id": 0, "text": "first"}]},
        {"op": "insert_at", "at": 1, "rows": [{"id": 9, "text": "nine"}]},
        {"op": "delete", "keys": [2, 1]},
        {"op": "reset", "rows": [{"id": 5, "text": "five"}]},
        {"op": "limit", "limit": 10, "trim": "start"},
    ]
    assert "messages" not in r["state"]
    with pytest.raises(vuka.UserError, match="row 0 has no key at id"):
        w.event({"component": "Feed", "session": "s", "state": {}, "event": "bad", "args": []})


def test_tracks_and_presence_diff(write_page, tmp_path):
    app = _app(write_page, tmp_path, ("room", ROOM, ROOM_IR))
    w = Worker(app.components)
    r = w.mount({"component": "Room", "session": "s", "url": "/room/a", "state": {"room": "a"}})
    assert r["track"] == [{"topic": "a", "key": "ada", "meta": {"name": "Ada"}}]
    assert r["state"] == {"room": "a", "seen": 0}
    r = w.event({"component": "Room", "session": "s", "state": {"room": "a", "seen": 0}, "event": "leave", "args": []})
    assert r["untrack"] == ["a"] and "track" not in r
    diff = {"joins": {"bob": {"metas": [{}]}, "cy": {"metas": [{}]}}, "leaves": {"dee": {"metas": [{}]}}}
    r = w.info(
        {
            "component": "Room",
            "session": "s",
            "state": {"room": "a", "seen": 0},
            "topic": "a",
            "data": None,
            "presence": diff,
        }
    )
    assert r["state"]["seen"] == 1


def test_errors(write_page, tmp_path):
    with pytest.raises(VukaError, match="no such plain field"):
        _app(write_page, tmp_path, ("room", ROOM.replace('field="room"', 'field="rooms"'), ROOM_IR))
    with pytest.raises(VukaError, match="takes no default"):
        _app(write_page, tmp_path, ("feed", FEED.replace("[Message]\n", "[Message] = []\n"), FEED_IR))
    with pytest.raises(VukaError, match="trim is a limit's"):
        vuka.Stream(trim="end")
    with pytest.raises(VukaError, match="name the topic"):
        vuka.Presence()
    ops = vuka.Stream[dict]
    assert ops is not None


def test_markup_reading_a_stream(write_page, tmp_path):
    bad = {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["messages"], "esc": "text"}]}
    with pytest.raises(VukaError, match="messages is a stream"):
        _app(write_page, tmp_path, ("feed", FEED, bad))
    not_stream = dict(FEED_IR)
    with pytest.raises(VukaError, match="ranges over messages.Rows\\(\\), but messages is a int field"):
        _app(
            write_page,
            tmp_path,
            (
                "feed",
                FEED.replace('messages: vuka.Stream(limit=100, trim="end")[Message]', "messages: int = 0"),
                not_stream,
            ),
        )


@dataclass
class _Row:
    id: int


def test_stream_isnt_readable():
    from vuka._fields import StreamBinding, StreamOps

    s = StreamOps("messages", StreamBinding())
    with pytest.raises(vuka.UserError, match="a handler can't read them"):
        list(s)
    s.delete(_Row(3))
    assert s._ops == [{"op": "delete", "keys": [3]}]
