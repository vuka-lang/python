"""End to end: crons through the real engine and compiler (vuka-lang/web#187).

An app whose crons count into a provided store: ``run_cron`` runs one now
through the engine (the scheduler's ``RunCron``) and the page shows the
count; a live page sees the publish a cron makes; an ``@every 1s`` cron
ticks on the engine's own schedule; a cron that raises fails its run —
``CronError`` from ``run_cron`` — and its schedule goes on.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know crons (or a platform wheel bundles them).
"""

import sys
import textwrap
import time

import pytest
from test_e2e import pytestmark  # noqa: F401 — the same skip

import vuka.testing

JOBS = """
import asyncio
import datetime
import threading

import vuka


class Counts:
    def __init__(self):
        self.lock = threading.Lock()
        self.swept = 0
        self.beats = 0
        self.fails = 0
        self.ticks = []


COUNTS = Counts()


@vuka.provide
def counts() -> Counts:
    return COUNTS


@vuka.cron("*/10 * * * *")
def sweep(c: Counts, tick: datetime.datetime, ctx: vuka.Context):
    assert ctx.call == "cron"
    with c.lock:
        c.swept += 1
        c.ticks.append(tick)
    vuka.publish("counts", c.swept)


@vuka.cron("@every 1s", name="beat")
async def heartbeat(c: Counts):
    await asyncio.sleep(0)
    with c.lock:
        c.beats += 1


@vuka.cron("@every 1s")
def flaky(c: Counts):
    with c.lock:
        c.fails += 1
    raise RuntimeError("the mail server is down")
"""

PAGE = """
<script lang="python">
import vuka
from jobs import Counts


@vuka.live("/", subscribe="counts")
class Index(vuka.Live):
    swept: int = 0
    beats: int = 0

    def mount(self, c: Counts):
        self.swept, self.beats = c.swept, c.beats

    def info(self, topic, data):
        self.swept = data
</script>

<main>
  <p class="swept">swept {swept}</p>
  <p class="beats">beats {beats}</p>
</main>
"""


@pytest.fixture(autouse=True)
def _crons_end_with_the_test():
    from vuka import _crons

    snap = _crons.registry.snapshot()
    yield
    _crons.registry.restore(snap)


@pytest.fixture
def app(tmp_path):
    sys.modules.pop("jobs", None)  # each test's app imports its own
    (tmp_path / "pages").mkdir()
    (tmp_path / "jobs.py").write_text(textwrap.dedent(JOBS).lstrip())
    (tmp_path / "pages" / "index.vuka.html").write_text(textwrap.dedent(PAGE).lstrip())
    with vuka.testing.start(tmp_path, name="crons") as a:
        yield a
    sys.modules.pop("jobs", None)


def counts(app):
    return sys.modules["jobs"].COUNTS


def test_run_cron_runs_one_now_and_the_page_shows_it(app):
    live = app.join("/")
    assert live.find("p.swept").text == "swept 0"
    before = time.time()
    app.run_cron("sweep")
    # done when run_cron returns: the store holds the run, its tick the time it started
    c = counts(app)
    assert c.swept == 1
    assert before - 1 < c.ticks[0].timestamp() < time.time() + 1
    assert app.get("/").find("p.swept").text == "swept 1"
    live.expect("swept 1")  # the cron's publish reached the live page
    app.run_cron("sweep")
    live.expect("swept 2")


def test_a_failing_run_raises_and_unknown_names(app):
    with pytest.raises(vuka.testing.CronError) as e:
        app.run_cron("flaky")
    assert e.value.code == "cron_failed"
    assert "RuntimeError: the mail server is down" in e.value.message
    with pytest.raises(vuka.testing.CronError) as e:
        app.run_cron("swep")
    assert e.value.code == "unknown_cron" and "the manifest's are" in e.value.message


def test_the_schedule_ticks_and_a_failure_stops_nothing(app):
    c = counts(app)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline and (c.beats < 2 or c.fails < 2):
        time.sleep(0.1)
    # the async beat ran each second; flaky raised each second and was run again
    assert c.beats >= 2 and c.fails >= 2, (c.beats, c.fails)
    assert app.get("/").find("p.beats").text == f"beats {c.beats}"
