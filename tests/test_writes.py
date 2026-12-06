"""vuka.exec: the SDK's side of engine-run writes (vuka-lang/web#251) — the
manifest's writes, the parameters' sources (the event's arguments and a
submit's form beside a query's), the rereads they chain, the names the
events keep off the app, and what the SDK refuses."""

import pytest
from conftest import stub_compiler

import vuka
from vuka import VukaError
from vuka import config as cfg
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._worker import Worker
from vuka.db import _settings

IR = {"s": ["<p></p>"], "d": []}


@pytest.fixture(autouse=True)
def _db_state():
    sections, values = dict(cfg._sections), cfg._state.values
    default, project = _settings.state.default, _settings.state.project
    yield
    cfg._sections.clear()
    cfg._sections.update(sections)
    cfg._state.values = values
    _settings.state.default, _settings.state.project = default, project


def _board():
    @vuka.live("/board")
    class Board(vuka.Live):
        status: vuka.Url[str] = "open"
        rows: list[dict] = vuka.query("select id, title, status from orders where status = :status order by id")
        archive = vuka.exec(
            "update orders set status = 'done' where id = :id and owner = :me",
            params={"id": vuka.From.arg(0), "me": vuka.From.visitor("user.id")},
            reread="rows",
        )
        add = vuka.exec(
            "insert into orders (title, status) values (:title, :status)",
            params={"title": vuka.From.form("title")},
            reread=["rows"],
        )

        def rename(self, id: int, title: str):
            pass

    return Board


def test_writes_in_the_manifest():
    m = _board().__vuka__.manifest()
    add, archive = m["writes"]  # sorted by name
    assert archive == {
        "name": "archive",
        "sql": "update orders set status = 'done' where id = :id and owner = :me",
        "params": {"id": {"arg": 0}, "me": {"visitor": "user.id"}},
        "reread": ["rows"],
        "where": archive["where"],
    }
    assert archive["where"].endswith("test_writes.py:36")  # the line vuka.exec is called on
    # an unnamed placeholder binds the URL field of its name, as a query's
    assert add["params"] == {"title": {"form": "title"}, "status": {"field": "status", "default": "open"}}
    # the writes' events are the engine's: the app's events don't list them
    assert m["events"] == ["rename"]
    # with no mount and no update, the engine still mounts the page alone
    assert m["mount"]["state"]["rows"] == []


def test_a_write_event_never_reaches_the_app():
    w = Worker({"Board": _board().__vuka__})
    with pytest.raises(HandlerError, match="has no event"):
        w.handle("event", {"component": "Board", "session": "s", "state": {}, "event": "archive", "args": [1]})


def test_markup_binds_a_write(write_page, tmp_path):
    write_page(
        "board",
        """
import vuka

@vuka.live("/board")
class Board(vuka.Live):
    rows: list = vuka.query("select id, title from orders")
    archive = vuka.exec("update orders set status = 'done' where id = :id",
                        params={"id": vuka.From.arg(0)}, reread="rows")
""",
    )
    vuka.db.use("sqlite:///board.db")
    ir = {
        "s": ["<button", "></button>"],
        "d": [{"t": "send", "event": "archive", "args": [{"lit": 1}]}],
    }
    app = load_app(tmp_path / "pages", stub_compiler(ir), project=tmp_path)
    (comp,) = app.manifest["components"]
    assert comp["writes"][0]["name"] == "archive" and comp["events"] == []
    assert app.manifest["db"] == {"dir": str(tmp_path.resolve())}


def test_markup_binding_an_unknown_event_names_the_writes(write_page, tmp_path):
    write_page(
        "board",
        """
import vuka

@vuka.live("/board")
class Board(vuka.Live):
    rows: list = vuka.query("select id from orders")
    archive = vuka.exec("delete from orders", reread="rows")
""",
    )
    vuka.db.use("sqlite:///board.db")
    ir = {"s": ["<button", "></button>"], "d": [{"t": "send", "event": "archvie"}]}
    with pytest.raises(VukaError, match='did you mean "archive"'):
        load_app(tmp_path / "pages", stub_compiler(ir), project=tmp_path)


def test_an_app_with_writes_alone_declares_the_database(write_page, tmp_path):
    write_page(
        "zap",
        """
import vuka

@vuka.live("/zap")
class Zap(vuka.Live):
    clear = vuka.exec("delete from notes")
""",
    )
    vuka.db.use("sqlite:///notes.db")
    app = load_app(tmp_path / "pages", stub_compiler(IR), project=tmp_path)
    assert app.manifest["db"] == {"dir": str(tmp_path.resolve())}
    (db,) = [s for s in app.manifest["config"] if s["section"] == "db"]
    assert db["defaults"]["url"] == "sqlite:///notes.db"


@pytest.mark.parametrize(
    "header, message",
    [
        ('    archive: list = vuka.exec("delete from t")', "not a field's default"),
        ('    archive = vuka.exec("")', "a non-empty string"),
        ('    archive = vuka.exec("delete from t where a = :a")', "binds :a from the page's vuka.Url field 'a'"),
        (
            '    archive = vuka.exec("delete from t", params={"y": vuka.From.arg(0)})',
            "the SQL doesn't bind as :y",
        ),
        ('    archive = vuka.exec("delete from t", reread="rows")', "has no query named rows"),
        ('    archive = vuka.exec("delete from t", reread=7)', "a query's name, or a tuple of them"),
        (
            '    rows: list = vuka.query("select :a", params={"a": vuka.From.arg(0)})',
            "a query runs before any event",
        ),
    ],
)
def test_exec_refuses(header, message):
    src = "import vuka\n\n\n@vuka.live('/x')\nclass X(vuka.Live):\n" + header + "\n"
    with pytest.raises(VukaError, match=message):
        exec(compile(src, "x.py", "exec"), {})  # noqa: S102 — a class body the decorator refuses


def test_sources_refuse():
    with pytest.raises(VukaError, match="an argument's position"):
        vuka.From.arg(-1)
    with pytest.raises(VukaError, match="an argument's position"):
        vuka.From.arg(True)
    with pytest.raises(VukaError, match="a form field's name"):
        vuka.From.form("a b")


def test_a_lifecycle_name_is_no_write():
    with pytest.raises(VukaError, match="must be a plain method"):

        @vuka.live("/x")
        class X(vuka.Live):
            mount = vuka.exec("delete from t")


def test_a_write_and_a_method_cannot_share_an_event():
    class Base(vuka.Live):
        archive = vuka.exec("delete from t")

    with pytest.raises(VukaError, match="a write's event is the engine's alone"):

        @vuka.live("/x")
        class X(Base):
            def archive(self):
                pass
