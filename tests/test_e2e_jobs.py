"""End to end: background jobs through the real engine (vuka-lang/web#230).

An app whose jobs count into a module store: an enqueue runs the job with
its args and the engine records it done; a failing run is retried with the
attempt spent and a Permanent one is not; unique enqueues coalesce; a
delayed job can be read and cancelled; a scheduled job rides the cron
scheduler (run_cron enqueues one now).

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know jobs (or a platform wheel bundles them).
"""

import sys
import textwrap
import time

import pytest
from test_e2e import pytestmark  # noqa: F401 — the same skip

import vuka.testing

TASKS = """
import threading

import vuka


class Counts:
    def __init__(self):
        self.lock = threading.Lock()
        self.sent = []
        self.tries = 0
        self.digests = 0


COUNTS = Counts()


@vuka.provide
def counts() -> Counts:
    return COUNTS


@vuka.job
def send(to: str, c: Counts, ctx: vuka.Context, run: vuka.jobs.Job):
    assert ctx.call == "job"
    vuka.jobs.progress(1, 2, "sending")
    with c.lock:
        c.sent.append((to, run.attempt))
    vuka.publish("sent", to)


@vuka.job(retries=2)
def flaky(c: Counts):
    with c.lock:
        c.tries += 1
        tries = c.tries
    if tries == 1:
        raise RuntimeError("the mail server is down")
    vuka.publish("sent", f"attempt {tries}")


@vuka.job(retries=5)
def doomed():
    raise vuka.jobs.Permanent("the address is bad")


@vuka.job(unique=60, schedule="@every 1h")
def digest(c: Counts):
    with c.lock:
        c.digests += 1
"""

PAGE = """
<script lang="python">
import vuka
from tasks import send


@vuka.live("/", subscribe="sent")
class Index(vuka.Live):
    last: str = ""

    def info(self, topic, data):
        self.last = data

    def go(self, to: str):
        send.enqueue(to)
</script>

<main>
  <p class="last">last {last}</p>
</main>
"""


@pytest.fixture(autouse=True)
def _registries_end_with_the_test():
    from vuka import _crons, jobs

    csnap, jsnap = _crons.registry.snapshot(), jobs.registry.snapshot()
    yield
    _crons.registry.restore(csnap)
    jobs.registry.restore(jsnap)


@pytest.fixture
def app(tmp_path):
    sys.modules.pop("tasks", None)  # each test's app imports its own
    (tmp_path / "pages").mkdir()
    (tmp_path / "tasks.py").write_text(textwrap.dedent(TASKS).lstrip())
    (tmp_path / "pages" / "index.vuka.html").write_text(textwrap.dedent(PAGE).lstrip())
    with vuka.testing.start(tmp_path, name="jobs") as a:
        yield a
    sys.modules.pop("tasks", None)


def counts():
    return sys.modules["tasks"].COUNTS


def wait_state(id, state, timeout=10.0):
    deadline = time.time() + timeout
    while True:
        job = vuka.jobs.get(id)
        if job is not None and job["state"] == state:
            return job
        assert time.time() < deadline, f"job {id} never reached {state}: {job}"
        time.sleep(0.05)


def test_an_enqueued_job_runs_and_is_done(app):
    live = app.join("/")
    live.event("go", "pat")
    live.expect("last pat")  # the run's publish reached the page
    tasks = sys.modules["tasks"]
    id = tasks.send.enqueue("lee")
    job = wait_state(id, "done")
    assert job["attempt"] == 1 and job["args"] == ["lee"]
    assert job["progress"] == {"done": 1, "total": 2, "message": "sending"}
    assert ("lee", 1) in counts().sent
    assert any(j["id"] == id for j in vuka.jobs.list())


def test_a_failed_run_is_retried_and_a_permanent_one_is_not(app):
    tasks = sys.modules["tasks"]
    id = tasks.flaky.enqueue()
    job = wait_state(id, "done", timeout=15.0)
    assert job["attempt"] == 2 and counts().tries == 2
    bad = tasks.doomed.enqueue()
    job = wait_state(bad, "failed")
    assert job["attempt"] == 1
    assert job["error"]["code"] == "job_permanent" and "address" in job["error"]["message"]


def test_unique_delay_and_cancel(app):
    tasks = sys.modules["tasks"]
    a = tasks.send.enqueue("pat", delay=3600)
    b = tasks.send.enqueue("pat", delay=3600)
    assert a != b  # send has no unique window
    job = vuka.jobs.get(a)
    assert job["state"] == "pending" and "at" in job
    assert vuka.jobs.cancel(a) is True
    assert wait_state(a, "cancelled")["state"] == "cancelled"
    assert vuka.jobs.cancel(a) is False
    vuka.jobs.cancel(b)


def test_a_schedule_rides_the_crons(app):
    # the schedule registered a cron of the job's name; run_cron enqueues one now
    app.run_cron("digest")
    deadline = time.time() + 10
    while counts().digests < 1:
        assert time.time() < deadline, "the scheduled job never ran"
        time.sleep(0.05)
    # unique=60: a second tick inside the window coalesces on the first job
    app.run_cron("digest")
    time.sleep(0.5)
    assert counts().digests == 1
