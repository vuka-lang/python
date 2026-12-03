"""End to end: pages backed by SQLite through the real engine (vuka-lang/python#37).

The pages take ``vuka.Db`` / ``vuka.AsyncDb``; the engine resolves ``[db]``
(here from ``DB_URL``, the environment layer). ``[db]`` in the app's
vuka.toml needs an engine that lets a host app declare the table: the last
test checks it, and skips while the engine refuses it. Skipped without the
binaries.
"""

import sqlite3
import sys
import textwrap

import pytest

import vuka.testing
from vuka import _di
from vuka import config as cfg
from vuka.db import _settings

pytestmark = vuka.testing.requires_engine

STORE = textwrap.dedent(
    """\
    import vuka
    from vuka.db import Database


    class Schema:
        pass


    @vuka.provide(eager=True)
    def schema(database: Database) -> Schema:
        with database.transaction() as db:
            db.execute("create table if not exists notes (id integer primary key, text text not null)")
        return Schema()
    """
)

INDEX = textwrap.dedent(
    """\
    <script lang="python">
    import vuka
    import dbe2e_store  # noqa: F401 — the schema


    @vuka.live("/")
    class Notes(vuka.Live):
        notes: list = []

        def mount(self, db: vuka.Db):
            self.notes = db.fetchall("select id, text from notes order by id")

        def add(self, text: str, db: vuka.Db):
            db.execute("insert into notes (text) values (?)", (text,))
            self.notes = db.fetchall("select id, text from notes order by id")

        def fail(self, text: str, db: vuka.Db):
            db.execute("insert into notes (text) values (?)", (text,))
            raise ValueError("refused")
    </script>

    <main>
      <ul>
        for _, n := range notes {
          <li key={n.id}>{n.text}</li>
        }
      </ul>
    </main>
    """
)

ASYNC = textwrap.dedent(
    """\
    <script lang="python">
    import vuka
    import dbe2e_store  # noqa: F401


    @vuka.live("/async")
    class AsyncNotes(vuka.Live):
        notes: list = []

        async def mount(self, db: vuka.AsyncDb):
            self.notes = await db.fetchall("select id, text from notes order by id")

        async def add(self, text: str, db: vuka.AsyncDb):
            await db.execute("insert into notes (text) values (?)", (text,))
            self.notes = await db.fetchall("select id, text from notes order by id")
    </script>

    <main>
      <ul>
        for _, n := range notes {
          <li key={n.id}>{n.text}</li>
        }
      </ul>
    </main>
    """
)


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    pytest.importorskip("aiosqlite")
    root = tmp_path_factory.mktemp("notes")
    (root / "pages").mkdir()
    (root / "vuka.toml").write_text("[server]\n")
    (root / "dbe2e_store.py").write_text(STORE)
    (root / "pages" / "index.vuka.html").write_text(INDEX)
    (root / "pages" / "async.vuka.html").write_text(ASYNC)
    sections, values = dict(cfg._sections), cfg._state.values
    default, project = _settings.state.default, _settings.state.project
    providers = _di.registry.snapshot()
    try:
        with vuka.testing.start(root, env={"DB_URL": f"sqlite:///{root}/notes.db"}) as a:
            a.root = root
            yield a
    finally:
        sys.modules.pop("dbe2e_store", None)
        _di.registry.restore(providers)
        cfg._sections.clear()
        cfg._sections.update(sections)
        cfg._state.values = values
        _settings.state.default, _settings.state.project = default, project


def _rows(app):
    with sqlite3.connect(app.root / "notes.db") as c:
        return [r[0] for r in c.execute("select text from notes order by id")]


def test_a_page_lists_rows_and_an_event_inserts_one(app):
    vuka.testing.db_truncate()
    live = app.join("/")
    assert live.find_all("li") == []
    live.click("add", "first")
    assert [li.text for li in live.find_all("li")] == ["first"]
    with pytest.raises(vuka.testing.EventError, match="refused"):
        live.click("fail", "rolled back")
    assert _rows(app) == ["first"]
    assert [li.text for li in app.get("/").find_all("li")] == ["first"]
    live.close()


def test_the_file_is_in_wal(app):
    with sqlite3.connect(app.root / "notes.db") as c:
        assert c.execute("pragma journal_mode").fetchone()[0] == "wal"


def test_async_page(app):
    vuka.testing.db_truncate()
    live = app.join("/async")
    live.click("add", "from async")
    assert [li.text for li in live.find_all("li")] == ["from async"]
    assert _rows(app) == ["from async"]
    live.close()


def test_db_rollback_around_a_test(app):
    vuka.testing.db_truncate()
    with vuka.testing.db_rollback() as tx:
        tx.execute("insert into notes (text) values (?)", ("seeded",))
        live = app.join("/")
        assert [li.text for li in live.find_all("li")] == ["seeded"]
        live.click("add", "in the test")
        assert [li.text for li in live.find_all("li")] == ["seeded", "in the test"]
        live.close()
    assert _rows(app) == []
    assert app.get("/").find_all("li") == []


def test_db_table_in_vuka_toml(tmp_path):
    """[db] url in vuka.toml declares the database and reaches the pages."""
    root = tmp_path / "tomlapp"
    (root / "pages").mkdir(parents=True)
    (root / "vuka.toml").write_text('[db]\nurl = "sqlite:///toml.db"\n')
    (root / "pages" / "index.vuka.html").write_text(
        INDEX.replace("import dbe2e_store  # noqa: F401 — the schema", "").replace(
            "def mount(self, db: vuka.Db):",
            "def mount(self, db: vuka.Db):\n"
            '        db.execute("create table if not exists notes (id integer primary key, text text not null)")',
        )
    )
    sections, values = dict(cfg._sections), cfg._state.values
    default, project = _settings.state.default, _settings.state.project
    try:
        try:
            a = vuka.testing.start(root)
        except vuka.VukaError as e:
            if "is the Go build's" in str(e):
                pytest.skip("this vuka-engine refuses [db] in a host app's vuka.toml (needs the vuka-lang/web change)")
            raise
        with a:
            live = a.join("/")
            live.click("add", "from toml")
            assert [li.text for li in live.find_all("li")] == ["from toml"]
            live.close()
        assert (root / "toml.db").is_file()
    finally:
        cfg._sections.clear()
        cfg._sections.update(sections)
        cfg._state.values = values
        _settings.state.default, _settings.state.project = default, project
