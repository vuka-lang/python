"""@vuka.cron: the SDK's side of vuka-lang/web#187 — the decorator and its
startup checks, the manifest's crons and the crons cap, the cron call with
injected services (async too), and the dev loop's registry."""

import asyncio
import datetime
import sys
import threading
import types

import pytest
from conftest import stub_compiler

import vuka
from vuka import VukaError, _crons, _di
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._pool import session_key
from vuka._worker import Worker


@pytest.fixture(autouse=True)
def clean_crons():
    snap = _crons.registry.snapshot()
    _crons.registry.restore({})
    yield
    _crons.registry.restore(snap)


PAGE = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    count: int = 0
"""


class Store:
    def __init__(self):
        self.swept = []


def app_for(write_page, tmp_path):
    write_page("index", PAGE)
    return load_app(tmp_path / "pages", stub_compiler({"s": ["<p></p>"], "d": []}))


# -- the decorator ------------------------------------------------------------


def test_the_decorator_names_and_manifest(write_page, tmp_path):
    @vuka.cron("*/10 * * * *")
    def sweep():
        pass

    @vuka.cron(" @every 30s ", name="jobs.beat")
    async def beat():
        pass

    app = app_for(write_page, tmp_path)
    assert sorted(app.crons) == ["jobs.beat", "sweep"]
    line = sweep.__code__.co_firstlineno
    assert app.manifest["crons"] == [
        {
            "name": "jobs.beat",
            "spec": "@every 30s",
            "where": f"{__name__}.{beat.__qualname__} at test_crons.py:{line + 4}",
        },
        {"name": "sweep", "spec": "*/10 * * * *", "where": f"{__name__}.{sweep.__qualname__} at test_crons.py:{line}"},
    ]
    assert "crons" in app.caps()
    assert sweep.__vuka_cron__ == "sweep"


def test_an_app_without_crons_declares_none(write_page, tmp_path):
    app = app_for(write_page, tmp_path)
    assert "crons" not in app.manifest and "crons" not in app.caps() and app.crons == {}


@pytest.mark.parametrize(
    "build, message",
    [
        (lambda: vuka.cron(""), "a schedule is a non-empty string"),
        (lambda: vuka.cron(None), "a schedule is a non-empty string"),
        (lambda: vuka.cron(lambda: None), r'@vuka.cron takes its schedule: @vuka.cron\("\*/10 \* \* \* \*"\)'),
        (lambda: vuka.cron("@hourly")(len), "a cron is a module function"),
        (lambda: vuka.cron("@hourly", name="two words")(lambda: None), "'two words' isn't a cron's name"),
        (lambda: vuka.cron("@hourly", name="9am")(lambda: None), "'9am' isn't a cron's name"),
    ],
)
def test_the_decorator_refuses(build, message):
    with pytest.raises(VukaError, match=message):
        build()


def test_a_generator_and_a_method_are_refused():
    with pytest.raises(VukaError, match="it is a generator"):

        @vuka.cron("@hourly")
        def gen():
            yield 1

    with pytest.raises(VukaError, match="a cron is a module function, not a method"):

        class Jobs:
            @vuka.cron("@hourly")
            def sweep(self):
                pass


def test_duplicate_names():
    def first():
        pass

    def second():
        pass

    vuka.cron("@hourly", name="sweep")(first)
    with pytest.raises(VukaError, match=r"the cron name sweep is taken by .*first .*name one otherwise"):
        vuka.cron("@daily", name="sweep")(second)
    # the same function registering again (a re-import) replaces itself, under its new name too
    vuka.cron("@daily", name="sweep")(first)
    assert _crons.registry.snapshot()["sweep"].spec == "@daily"
    vuka.cron("@daily", name="renamed")(first)
    assert sorted(_crons.registry.snapshot()) == ["renamed"]


def test_crons_are_their_own_namespace(write_page, tmp_path):
    # a cron may share its name with a guard, a context processor and a page's event
    @vuka.guard
    def add(ctx):
        return True

    @vuka.cron("@hourly", name="add")
    def add_cron():
        pass

    @vuka.cron("@hourly", name="Index")
    def index_cron():
        pass

    app = app_for(write_page, tmp_path)
    assert sorted(app.crons) == ["Index", "add"]


# -- injection --------------------------------------------------------------------


def test_startup_checks_the_parameters(write_page, tmp_path):
    @vuka.cron("@hourly")
    def bare(store):
        pass

    with pytest.raises(VukaError, match="the cron bare's parameter store has no annotation"):
        app_for(write_page, tmp_path)

    _crons.registry.restore({})

    @vuka.cron("@hourly")
    def unprovided(store: Store):
        pass

    with pytest.raises(VukaError, match=r"the cron unprovided's parameter store: Store isn't a provided type"):
        app_for(write_page, tmp_path)

    _crons.registry.restore({})

    @vuka.cron("@hourly")
    def star(*stores: Store):
        pass

    with pytest.raises(VukaError, match=r"the cron star takes \*stores"):
        app_for(write_page, tmp_path)


def test_the_cron_call(write_page, tmp_path):
    store = Store()

    @vuka.provide
    def the_store() -> Store:
        return store

    seen = {}

    @vuka.cron("*/10 * * * *")
    def sweep(s: Store, ctx: vuka.Context, tick: datetime.datetime, limit: int = 5):
        seen["sweep"] = (ctx.call, ctx.session, ctx.visitor.id, tick, limit)
        s.swept.append(tick)

    @vuka.cron("@every 1m")
    async def slow(s: Store, tick: datetime.datetime):
        await asyncio.sleep(0)
        seen["slow"] = threading.current_thread().name
        s.swept.append("slow")

    @vuka.cron("@hourly")
    def broken():
        raise RuntimeError("the mail server is down")

    app = app_for(write_page, tmp_path)
    w = Worker(app.components, container=_di.Container(app.graph), crons=app.crons)
    tick = "2026-12-03T10:10:00+03:00"
    assert w.handle("cron", {"name": "sweep", "tick": tick}) == {}
    want = datetime.datetime(2026, 12, 3, 10, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=3)))
    assert seen["sweep"] == ("cron", None, "", want, 5)
    assert w.handle("cron", {"name": "slow", "tick": "2026-12-03T07:10:00.123456Z"}).result(5) == {}
    assert store.swept == [want, "slow"]
    with pytest.raises(RuntimeError, match="the mail server is down"):
        w.handle("cron", {"name": "broken", "tick": tick})
    with pytest.raises(HandlerError, match=r"no cron 'swep' \(did you mean \"sweep\"\?\)"):
        w.handle("cron", {"name": "swep", "tick": tick})
    with pytest.raises(HandlerError, match="tick must be a string"):
        w.handle("cron", {"name": "sweep"})
    with pytest.raises(HandlerError, match="isn't an RFC 3339 time"):
        w.handle("cron", {"name": "sweep", "tick": "at ten"})


def test_a_cron_call_is_ordered_behind_no_session():
    # the pool runs it beside every page's calls: a slow cron never holds a page
    assert session_key({"name": "sweep", "tick": "2026-12-03T10:10:00Z"}, "cron") is None


# -- the dev loop ------------------------------------------------------------------


def test_the_registry_forgets_and_restores_a_module():
    mod = types.ModuleType("vuka_test_jobs")
    sys.modules[mod.__name__] = mod
    try:
        exec(  # noqa: S102 — a module imported again, in place
            "import vuka\n@vuka.cron('@hourly')\ndef sweep():\n    pass\n",
            mod.__dict__,
        )
        snap = _crons.registry.snapshot()
        assert list(snap) == ["sweep"] and snap["sweep"].module == "vuka_test_jobs"
        _crons.registry.forget(["vuka_test_jobs"])  # about to be imported again
        assert _crons.registry.snapshot() == {}
        # imported again, renamed: the old name is gone, not a duplicate
        exec("import vuka\n@vuka.cron('@daily', name='nightly')\ndef sweep():\n    pass\n", mod.__dict__)  # noqa: S102
        assert list(_crons.registry.snapshot()) == ["nightly"]
        _crons.registry.restore(snap)  # a rebuild that failed puts the registry back
        assert list(_crons.registry.snapshot()) == ["sweep"]
    finally:
        del sys.modules[mod.__name__]


def test_a_page_edited_reregisters_its_crons(write_page, tmp_path):
    page = write_page("index", PAGE + "\n@vuka.cron('@hourly')\ndef sweep():\n    pass\n")
    compiler = stub_compiler({"s": ["<p></p>"], "d": []})
    app = load_app(tmp_path / "pages", compiler)
    assert list(app.crons) == ["sweep"]
    # the page's header changes: its crons are those it declares now
    page.write_text(page.read_text().replace("def sweep", "def tidy").replace("'@hourly'", "'@daily'"))
    app = load_app(tmp_path / "pages", compiler, previous=app, changed=[page])
    assert [(c.name, c.spec) for c in app.crons.values()] == [("tidy", "@daily")]
    assert app.manifest["crons"][0]["name"] == "tidy"


JOBS = """
import vuka

LOG = []

@vuka.cron("{spec}", name="{name}")
def sweep():
    LOG.append("{name}")
"""

JOBS_PAGE = """
import vuka
import cron_jobs

@vuka.live("/")
class Index(vuka.Live):
    count: int = 0
"""


def test_a_module_swap_registers_its_crons_again(tmp_path, write_page, monkeypatch):
    from test_watch import _loop

    from vuka._watch import Plan

    mod = tmp_path / "cron_jobs.py"
    mod.write_text(JOBS.format(spec="@hourly", name="sweep"))
    monkeypatch.syspath_prepend(str(tmp_path))
    write_page("index", JOBS_PAGE)
    ir = stub_compiler({"s": [""], "d": []})
    try:
        loop, _, err = _loop(tmp_path, ir)
        app = load_app(tmp_path / "pages", ir)
        assert app.manifest["crons"] == [
            {"name": "sweep", "spec": "@hourly", "where": "cron_jobs.sweep at cron_jobs.py:6"}
        ]

        # the module edited: its cron registers again (no duplicate), renamed and
        # rescheduled; the manifest changes, so the engine restarts with it
        mod.write_text(JOBS.format(spec="@every 30s", name="tidy"))
        r = loop.rebuild(app, Plan("modules", frozenset(), [mod]))
        assert r.app is not None, err.getvalue()
        assert r.engine
        assert r.app.manifest["crons"] == [
            {"name": "tidy", "spec": "@every 30s", "where": "cron_jobs.sweep at cron_jobs.py:6"}
        ]
        w = Worker(r.app.components, container=_di.Container(r.app.graph), crons=r.app.crons)
        assert w.handle("cron", {"name": "tidy", "tick": "2026-12-03T10:00:30Z"}) == {}
        assert sys.modules["cron_jobs"].LOG == ["tidy"]  # the new module's function

        # a broken edit keeps the last good build and its crons
        before = _crons.registry.snapshot()
        mod.write_text(JOBS.format(spec="@hourly", name="two words"))
        bad = loop.rebuild(r.app, Plan("modules", frozenset(), [mod]))
        assert bad.app is None
        assert "'two words' isn't a cron's name" in err.getvalue()
        assert _crons.registry.snapshot() == before
    finally:
        sys.modules.pop("cron_jobs", None)
