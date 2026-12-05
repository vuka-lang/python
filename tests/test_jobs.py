"""@vuka.job and vuka.jobs: the SDK's side of vuka-lang/web#230 — the
decorator and its startup checks, the manifest's jobs and the jobs cap,
enqueue/get/cancel/list against a stand-in engine, the job call with bound
args and injected services (async too), progress and Cancelled, Permanent,
and a schedule riding the crons."""

import json
import threading

import pytest
from conftest import stub_compiler

import vuka
from vuka import VukaError, _crons, _di, _run, jobs
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._worker import Worker


@pytest.fixture(autouse=True)
def clean_registries():
    jsnap, csnap = jobs.registry.snapshot(), _crons.registry.snapshot()
    jobs.registry.restore({})
    _crons.registry.restore({})
    yield
    jobs.registry.restore(jsnap)
    _crons.registry.restore(csnap)


PAGE = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    count: int = 0
"""


def app_for(write_page, tmp_path):
    write_page("index", PAGE)
    return load_app(tmp_path / "pages", stub_compiler({"s": ["<p></p>"], "d": []}))


class JobConn:
    """The engine's side of the queue, in memory: enqueue keeps the params
    and answers ids in order; progress answers stop as told."""

    def __init__(self):
        self.calls, self.engine_caps = [], ["jobs"]
        self.stop = False
        self.jobs = {}
        self.closed = threading.Event()
        self.lock = threading.Lock()

    def on_worker_thread(self):
        return False

    def answer(self, method, params):
        with self.lock:
            self.calls.append((method, json.loads(json.dumps(params))))
            if method == "job_enqueue":
                id = f"j{len(self.calls)}"
                self.jobs[id] = {"id": id, "state": "pending", **params}
                return {"id": id}
            if method == "job_get":
                j = self.jobs.get(params["id"])
                return {"found": True, "job": j} if j else {"found": False}
            if method == "job_cancel":
                j = self.jobs.get(params["id"])
                if j and j["state"] in ("pending", "running"):
                    j["state"] = "cancelled"
                    return {"cancelled": True}
                return {"cancelled": False}
            if method == "job_list":
                return {"jobs": list(self.jobs.values())}
            if method == "job_progress":
                return {"stop": self.stop}
            raise AssertionError(method)

    def call(self, method, params, timeout=None):
        return self.answer(method, params)

    def send_request(self, method, params, callback=None):
        res = self.answer(method, params)
        if callback is not None:
            callback(res, None)


@pytest.fixture
def engine(monkeypatch):
    c = JobConn()
    monkeypatch.setattr(_run, "_live_conn", c)
    return c


# -- the decorator ------------------------------------------------------------


def test_the_decorator_names_and_manifest(write_page, tmp_path):
    @vuka.job
    def send(to: str):
        pass

    @vuka.job(name="mail.digest", queue="mail", retries=2, timeout=30, unique=60)
    async def digest():
        pass

    app = app_for(write_page, tmp_path)
    assert sorted(app.jobs) == ["mail.digest", "send"]
    line = send.__code__.co_firstlineno
    assert app.manifest["jobs"] == [
        {
            "name": "mail.digest",
            "queue": "mail",
            "retries": 2,
            "timeout": 30.0,
            "unique": 60.0,
            "where": f"{__name__}.{digest.__qualname__} at test_jobs.py:{line + 4}",
        },
        {"name": "send", "where": f"{__name__}.{send.__qualname__} at test_jobs.py:{line}"},
    ]
    assert "jobs" in app.caps()
    assert send.__vuka_job__ == "send"
    assert callable(send.enqueue) and callable(send.aenqueue)


def test_an_app_without_jobs_declares_none(write_page, tmp_path):
    app = app_for(write_page, tmp_path)
    assert "jobs" not in app.manifest and "jobs" not in app.caps() and app.jobs == {}


def test_the_decorator_refuses_what_it_must():
    with pytest.raises(VukaError, match="keywords"):
        vuka.job(3)
    with pytest.raises(VukaError, match="not a method"):

        class C:
            @vuka.job
            def m(self):
                pass

    with pytest.raises(VukaError, match="generator"):

        @vuka.job
        def g():
            yield

    with pytest.raises(VukaError, match="isn't a job's name"):

        @vuka.job(name="a b")
        def h():
            pass

    with pytest.raises(VukaError, match="queue"):

        @vuka.job(queue="q q")
        def i():
            pass

    with pytest.raises(VukaError, match="retries"):

        @vuka.job(retries=-1)
        def k():
            pass

    with pytest.raises(VukaError, match="timeout"):

        @vuka.job(timeout=0)
        def m2():
            pass

    @vuka.job
    def taken():
        pass

    with pytest.raises(VukaError, match="is taken by"):

        @vuka.job(name="taken")
        def other():
            pass


def test_arguments_come_before_services(write_page, tmp_path):
    @vuka.job
    def send(ctx: vuka.Context, to: str):
        pass

    with pytest.raises(VukaError, match="come first"):
        app_for(write_page, tmp_path)


def test_a_schedule_needs_no_required_arguments(write_page, tmp_path):
    @vuka.job(schedule="@every 15m")
    def digest(day: str):
        pass

    with pytest.raises(VukaError, match="schedule and required arguments"):
        app_for(write_page, tmp_path)


def test_a_schedule_registers_a_cron(write_page, tmp_path, engine):
    @vuka.job(schedule="@every 15m")
    def digest():
        pass

    app = app_for(write_page, tmp_path)
    assert "digest" in app.crons and app.crons["digest"].spec == "@every 15m"
    assert [c["name"] for c in app.manifest["crons"]] == ["digest"]
    # its tick enqueues the job
    w = Worker(app.components, container=_di.Container(app.graph), crons=app.crons, jobs=app.jobs)
    assert w.handle("cron", {"name": "digest", "tick": "2026-12-04T10:00:00Z"}) == {}
    assert engine.calls == [("job_enqueue", {"name": "digest", "args": []})]


# -- enqueue and the queue calls ----------------------------------------------


def test_enqueue_and_the_reads(engine):
    @vuka.job
    def send(to: str, n: int = 0):
        pass

    id = send.enqueue("pat", 7)
    assert id == "j1"
    assert engine.calls[-1] == ("job_enqueue", {"name": "send", "args": ["pat", 7]})
    assert send.enqueue("x", delay=60) == "j2"
    assert engine.calls[-1][1]["delay"] == 60.0
    assert send.enqueue("x", at="2030-01-01T00:00:00Z") == "j3"
    assert engine.calls[-1][1]["at"] == "2030-01-01T00:00:00Z"
    got = vuka.jobs.get("j1")
    assert got["id"] == "j1" and got["state"] == "pending"
    assert vuka.jobs.get("nope") is None
    assert vuka.jobs.cancel("j2") is True and vuka.jobs.cancel("j2") is False
    assert [j["id"] for j in vuka.jobs.list()] == ["j1", "j2", "j3"]
    assert vuka.jobs.list("mail") == [] or engine.calls[-1][1].get("queue") == "mail"


def test_enqueue_refuses_what_it_must(engine):
    @vuka.job
    def send(to: str):
        pass

    with pytest.raises(VukaError, match="must be JSON"):
        send.enqueue(object())
    with pytest.raises(VukaError, match="delay or at"):
        send.enqueue("x", delay=1, at="2030-01-01T00:00:00Z")
    with pytest.raises(VukaError, match="delay"):
        send.enqueue("x", delay=-1)
    with pytest.raises(VukaError, match="timezone-aware"):
        import datetime

        send.enqueue("x", at=datetime.datetime(2030, 1, 1))


def test_an_old_engine_is_named(engine):
    engine.engine_caps = ["cache"]

    @vuka.job
    def send():
        pass

    with pytest.raises(VukaError, match="predates background jobs"):
        send.enqueue()


def test_aenqueue_and_aprogress(engine):

    from vuka import _aio

    @vuka.job
    def send(to: str):
        pass

    async def go():
        return await send.aenqueue("pat")

    assert _aio.submit(go()).result(5) == "j1"


# -- the job call --------------------------------------------------------------


def test_the_job_call_binds_args_and_injects(write_page, tmp_path, engine):
    ran = {}

    class Mailer:
        pass

    @vuka.provide
    def make_mailer() -> Mailer:
        return Mailer()

    @vuka.job
    def send(to: str, n: int, mailer: Mailer, ctx: vuka.Context, run: vuka.jobs.Job):
        ran.update(to=to, n=n, mailer=type(mailer).__name__, call=ctx.call, run=run)

    app = app_for(write_page, tmp_path)
    w = Worker(app.components, container=_di.Container(app.graph), jobs=app.jobs)
    params = {
        "id": "j1",
        "name": "send",
        "queue": "default",
        "args": ["pat", "7"],
        "attempt": 2,
        "enqueued": "e",
        "user": "u9",
    }
    assert w.handle("job", params) == {}
    assert ran["to"] == "pat" and ran["n"] == 7 and ran["mailer"] == "Mailer" and ran["call"] == "job"
    assert ran["run"] == vuka.jobs.Job(id="j1", name="send", queue="default", attempt=2, enqueued="e", user_id="u9")


def test_the_job_call_errors(write_page, tmp_path):
    @vuka.job
    def send(to: str):
        raise RuntimeError("down")

    app = app_for(write_page, tmp_path)
    w = Worker(app.components, container=_di.Container(app.graph), jobs=app.jobs)
    with pytest.raises(HandlerError) as e:
        w.handle("job", {"id": "j1", "name": "nope", "args": []})
    assert e.value.code == "unknown_job"
    with pytest.raises(HandlerError) as e:
        w.handle("job", {"id": "j1", "name": "send", "args": []})
    assert e.value.code == "bad_args"
    with pytest.raises(HandlerError) as e:
        w.handle("job", {"id": "j1", "name": "send", "args": ["a", "b"]})
    assert e.value.code == "bad_args"
    with pytest.raises(RuntimeError, match="down"):
        w.handle("job", {"id": "j1", "name": "send", "args": ["pat"]})


def test_permanent_and_cancelled(write_page, tmp_path, engine):
    @vuka.job(retries=5)
    def doomed():
        raise vuka.jobs.Permanent("the address is bad")

    @vuka.job
    def polite():
        vuka.jobs.progress(1, 10)

    app = app_for(write_page, tmp_path)
    w = Worker(app.components, container=_di.Container(app.graph), jobs=app.jobs)
    with pytest.raises(HandlerError) as e:
        w.handle("job", {"id": "j1", "name": "doomed", "args": []})
    assert e.value.code == "job_permanent" and "address" in e.value.message
    # progress rides job_progress; stop raises Cancelled, which becomes job_cancelled
    assert w.handle("job", {"id": "j2", "name": "polite", "args": []}) == {}
    assert engine.calls[-1] == ("job_progress", {"id": "j2", "done": 1.0, "total": 10.0})
    engine.stop = True
    with pytest.raises(HandlerError) as e:
        w.handle("job", {"id": "j3", "name": "polite", "args": []})
    assert e.value.code == "job_cancelled"


def test_an_async_job_runs_on_the_loop(write_page, tmp_path, engine):
    ran = []

    @vuka.job
    async def send(to: str):
        await vuka.jobs.aprogress(1)
        ran.append(to)

    app = app_for(write_page, tmp_path)
    w = Worker(app.components, container=_di.Container(app.graph), jobs=app.jobs)
    assert w.handle("job", {"id": "j1", "name": "send", "args": ["pat"]}).result(5) == {}
    assert ran == ["pat"]


def test_progress_outside_a_job(engine):
    with pytest.raises(VukaError, match="outside a job"):
        vuka.jobs.progress(1)


def test_the_enqueuers_user_rides_along(engine, monkeypatch):
    from vuka import _visitor

    @vuka.job
    def send():
        pass

    v = _visitor.Visitor("v1", {}, {"id": "u7"}, call="event")
    token = _visitor._current.set(v)
    try:
        send.enqueue()
    finally:
        _visitor._current.reset(token)
    assert engine.calls[-1][1].get("user") == "u7"
