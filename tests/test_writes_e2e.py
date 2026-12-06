"""End to end: engine-run writes (vuka-lang/web#251) with the real engine and a SQLite file.

A vuka.exec attribute takes the event of its name in the engine: the
statement runs, its reread shows the new rows in the reply, and the app is
never called — a whole archive-and-refresh round trip with zero host
calls. An argument binds by position, a submit's form by field name, and
an ownership test against the signed-out visitor's user.id matches
nothing. An argument the event didn't send is refused. Skipped without
the binaries (VUKA_ENGINE_BIN, VUKA_BIN).
"""

import sqlite3
import textwrap

import pytest

import vuka
import vuka.testing
from vuka import _di
from vuka import config as cfg
from vuka._worker import Worker
from vuka.db import _settings

pytestmark = vuka.testing.requires_engine

BOARD = textwrap.dedent(
    """\
    <script lang="python">
    import vuka


    @vuka.live("/board")
    class Board(vuka.Live):
        status: vuka.Url[str] = "open"
        rows: list[dict] = vuka.query("select id, title, status from orders where status = :status order by id")
        archive = vuka.exec(
            "update orders set status = 'done' where id = :id",
            params={"id": vuka.From.arg(0)},
            reread="rows",
        )
        mine = vuka.exec(
            "update orders set status = 'done' where id = :id and owner = :me",
            params={"id": vuka.From.arg(0), "me": vuka.From.visitor("user.id")},
            reread="rows",
        )
        add = vuka.exec(
            "insert into orders (title, status) values (:title, 'open')",
            params={"title": vuka.From.form("title")},
            reread="rows",
        )
    </script>

    <ul class="rows">
      for _, o := range rows {
        <li key={o.id}>{o.id}:{o.title}</li>
      }
    </ul>
    <button onClick={archive(1)}>archive</button>
    <button onClick={mine(1)}>mine</button>
    <form onSubmit={add}>
      <input name="title"/>
      <button>add</button>
    </form>
    """
)


@pytest.fixture
def app(tmp_path, monkeypatch):
    root = tmp_path / "shop"
    (root / "pages").mkdir(parents=True)
    (root / "vuka.toml").write_text('[db]\nurl = "sqlite:///shop.db"\n')
    with sqlite3.connect(root / "shop.db") as c:
        c.execute(
            "create table orders (id integer primary key, title text not null, "
            "status text not null, owner text)"
        )
        c.execute("insert into orders values (1, 'One', 'open', 'u1'), (2, 'Two', 'open', null)")
    (root / "pages" / "board.vuka.html").write_text(BOARD)

    calls = []
    handle = Worker.handle

    def counted(self, method, params):
        calls.append((method, (params or {}).get("component")))
        return handle(self, method, params)

    monkeypatch.setattr(Worker, "handle", counted)
    sections, values = dict(cfg._sections), cfg._state.values
    default, project = _settings.state.default, _settings.state.project
    providers = _di.registry.snapshot()
    try:
        try:
            a = vuka.testing.start(root, name="writes")
        except vuka.VukaError as e:
            if "unknown field" in str(e) or "is the Go build's" in str(e):
                pytest.skip(f"this vuka-engine predates engine-run writes (vuka-lang/web#251): {e}")
            raise
        with a:
            a.root, a.calls = root, calls
            yield a
    finally:
        _di.registry.restore(providers)
        cfg._sections.clear()
        cfg._sections.update(sections)
        cfg._state.values = values
        _settings.state.default, _settings.state.project = default, project


def _items(page):
    return [li.text for li in page.find_all("li")]


def _status(app, id):
    with sqlite3.connect(app.root / "shop.db") as c:
        return c.execute("select status from orders where id = ?", (id,)).fetchone()[0]


def test_a_write_event_makes_no_call(app):
    live = app.join("/board")
    assert _items(live) == ["1:One", "2:Two"]
    live.click("archive", 2)
    assert _items(live) == ["1:One"]
    assert _status(app, 2) == "done"
    live.close()
    assert app.calls == [], "a load, a join and a write called the app"


def test_ownership_binds_the_visitor(app):
    live = app.join("/board")
    live.click("mine", 1)  # signed out: user.id is NULL, and NULL = NULL matches nothing
    assert _items(live) == ["1:One", "2:Two"]
    assert _status(app, 1) == "open"
    assert app.calls == []


def test_a_form_insert_binds_its_fields(app):
    live = app.join("/board")
    live.submit({"title": "Three"}, "add")
    assert _items(live) == ["1:One", "2:Two", "3:Three"]
    assert app.calls == []


def test_a_missing_argument_is_refused(app):
    live = app.join("/board")
    with pytest.raises(vuka.testing.EventError, match="argument 0"):
        live.click("archive")
    assert _status(app, 1) == "open" and _status(app, 2) == "open"
