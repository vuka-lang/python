# Crons

Some work runs on the clock, not on a request: sweeping expired carts
every ten minutes, mailing a report at seven on weekday mornings,
refreshing exchange rates hourly. Mark a module function with
`@vuka.cron(spec)` and the engine's scheduler calls it at each tick.

<!-- docs:context
import datetime

import vuka


class Carts:
    def forget_expired(self) -> int:
        return 0


class Mailer:
    async def send_report(self, day: datetime.date) -> None:
        pass


@vuka.provide
def carts() -> Carts:
    return Carts()


@vuka.provide
def mailer() -> Mailer:
    return Mailer()
-->

```python
# jobs.py
import datetime

import vuka


@vuka.cron("*/10 * * * *")
def sweep(carts: Carts):
    carts.forget_expired()


@vuka.cron("CRON_TZ=Africa/Dar_es_Salaam 0 7 * * 1-5", name="morning")
async def report(mailer: Mailer, tick: datetime.datetime):
    await mailer.send_report(day=tick.date())
```

```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka
import jobs  # noqa: F401 — the crons register when the module is imported


@vuka.live("/")
class Home(vuka.Live):
    pass
</script>

<p>Reports go out at seven.</p>
```

A cron registers when its module is imported, like a provider or an
endpoint, so make sure the app imports it — from `app.py` or a page.

## The schedule

The spec is a standard cron expression:

- **five fields** — minute, hour, day of the month, month, day of the
  week: `*/10 * * * *` is every ten minutes, `0 7 * * 1-5` seven o'clock
  Monday to Friday;
- **a descriptor** — `@hourly`, `@daily`, `@every 30s`, …;
- **a `CRON_TZ=` prefix** naming the time zone the fields are read in.

The engine parses every spec at startup: one it doesn't accept stops the
app with the parser's message.

## Names

A cron's name is its function's, or `name=`. The name appears in the
engine's logs, in the development toolbar's Crons panel — whose *Run now*
runs it at once — and in `TestApp.run_cron`. Two crons can't share a name
(a startup error naming both). Crons are their own namespace, so a cron
may share its name with a guard, a page or an event.

## Parameters

A cron's parameters are injected by annotation, like a handler's:

- provided [services](/guide/services);
- `vuka.Context`, with `ctx.call == "cron"` (no page, no visitor);
- a parameter annotated `datetime.datetime`: the tick — the scheduled
  time, in the spec's zone, or the moment a run by hand started.

An unannotated parameter, or one no provider gives, is a startup error. A
cron may be an `async def`.

## How runs behave

- **Never overlapping.** A tick that finds the previous run still going
  is skipped and logged.
- **No catching up.** A tick missed while the app was down isn't run
  late.
- **Failures are logged, not fatal.** A run that raises is logged by the
  engine as a failed run (the toolbar shows it), and the schedule goes on.
- **No page waits for a cron.** Each run is one call served by the worker
  pool like any other, ordered behind no page's session: a slow cron
  holds one worker thread (an `async def` one holds none), never a page.

## Several processes and replicas

With several worker processes ([Performance](/guide/performance#processes)),
each tick is one call to one process — never one per process. This is
also the right home for background work: threads an app starts at import
run in the main process only.

With several replicas behind a relay
([Configuration](/guide/configuration#replicas)), a tick runs on
one replica, not on each of them.

## In the dev loop

Under `--dev`, a module or page edit registers the crons again. When a
cron is renamed, rescheduled or removed, the engine restarts with the new
schedule; when only a body changed, the new body runs at the next tick.

## Testing a cron

`TestApp.run_cron(name)` has the engine run a cron now, as its scheduler
does at a tick, and returns once the run is done. A run that raised
raises `vuka.testing.CronError`:

<!-- docs:nobuild -->
```python
def test_sweep(app):
    app.run_cron("sweep")
```

See [Testing](/guide/testing).
