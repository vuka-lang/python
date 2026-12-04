# Background Jobs

Some work shouldn't hold a request: sending a welcome mail, building a
report, calling a slow API. Mark a module function with `@vuka.job`,
enqueue it from a handler, and the engine queues it, runs it, and retries
it when it fails — the handler answers at once.

<!-- docs:context
import vuka


class Mailer:
    def send(self, to: str, subject: str) -> None:
        pass


@vuka.provide
def mailer() -> Mailer:
    return Mailer()
-->

```python
# tasks.py
import vuka


@vuka.job(retries=3, timeout=120)
def send_welcome(to: str, mailer: Mailer):
    mailer.send(to, "Welcome!")
```

```vuka-html
<!-- pages/signup.vuka.html -->
<script lang="python">
import vuka
from tasks import send_welcome


@vuka.live("/signup")
class Signup(vuka.Live):
    email: vuka.Bind[str] = vuka.Bind("")
    sent: bool = False

    def join(self):
        send_welcome.enqueue(self.email)               # returns at once
        send_welcome.enqueue(self.email, delay=86400)  # and a reminder a day later
        self.sent = True
</script>

<main>
  <input type="email" bind:value={email} />
  <button onClick={join}>Join</button>
</main>
```

A job registers when its module is imported, like a cron or a provider,
so make sure the app imports it. `enqueue(*args, delay=None, at=None)`
takes the job's arguments (JSON: strings, numbers, booleans, lists,
dicts) and returns the job's id; `delay` is seconds from now, `at` a
timezone-aware `datetime` or an RFC 3339 string. From an `async def`,
`await send_welcome.aenqueue(…)`.

The queue is the engine's, kept in its
[store](/guide/configuration#sign-ins-that-survive-a-restart)
(`[server] store`). On the default `memory` store it lives and dies with
the engine; on `redis` or `db` enqueued jobs survive a restart, every
replica shares one queue, and any replica may run a job.

## Options

`@vuka.job(name=None, queue="default", retries=0, timeout=None,
unique=None, schedule=None)`:

- **`name`** — the job's, else the function's; job names are app-wide and
  their own namespace.
- **`queue`** — the queue it waits in. Each queue is worked on its own,
  so a pile of slow exports doesn't delay the mail: an engine runs up to
  four jobs of one queue at a time.
- **`retries`** — how many more attempts a failed run gets (0: none),
  each after a backoff (half a second, doubling, capped at five
  minutes).
- **`timeout`** — one attempt's bound in seconds (the engine's default is
  600). A run past it fails that attempt.
- **`unique`** — a window in seconds: while a job of this name and the
  same arguments was enqueued within it, `enqueue` returns that job's id
  instead of a new one.
- **`schedule`** — a cron spec (`"@every 15m"`, `"0 7 * * 1-5"`): a cron
  of the job's name enqueues it at each tick, so a scheduled job rides
  the [cron scheduler](/guide/crons) — one tick across replicas, *Run
  now* in the toolbar — and a slow run never blocks the schedule. A
  scheduled job can't have required arguments.

## Parameters

A job's parameters are its **arguments first** — plain data, coerced from
the enqueue's JSON by annotation, like an event's — then, by annotation:

- provided [services](/guide/services);
- `vuka.Context`, with `ctx.call == "job"` (no page, no visitor);
- `vuka.jobs.Job` — the run itself: `id`, `name`, `queue`, `attempt`
  (from 1), `enqueued`, and `user_id`, the user who was signed in where
  the enqueue happened (`""` otherwise).

A job may be an `async def`: it runs on the event loop.

## Failing, retrying, cancelling

A run that raises is a failed attempt: the engine logs it, waits out the
backoff and tries again until `retries` run out, when the job is
`failed`. Delivery is **at least once** — a worker that dies mid-run
loses its lease, the next engine to look spends that attempt, and a run
cut short may run again — so make jobs tolerate running twice (an
idempotency key in the job's own data is the usual way).

Two exceptions change the course:

- raise **`vuka.jobs.Permanent("why")`** for a failure no retry can mend
  (a malformed address, a deleted record): the job fails at once,
  whatever retries it had left.
- **`vuka.jobs.Cancelled`** is raised *at* the handler by
  `vuka.jobs.progress` once the run should stop. Let it out — the engine
  settles the job either way.

A long run reports progress now and then:

```python
import vuka


@vuka.job(timeout=3600)
def export(rows: int):
    for i in range(rows):
        if i % 100 == 0:
            vuka.jobs.progress(i, rows, "exporting")  # raises Cancelled once told to stop
```

`progress(done, total=0, message=None)` records how far the run is —
readable through `vuka.jobs.get` — and raises `Cancelled` once the job
was cancelled or the engine is shutting down (a shutdown puts the run
back on the queue with the attempt unspent). In an `async def`, `await
vuka.jobs.aprogress(…)`.

## Reading the queue

```python
import vuka


def report(id: str) -> str:
    job = vuka.jobs.get(id)              # None once its record is gone
    if job is None:
        return "gone"
    return job["state"]                  # pending | running | done | failed | cancelled


def tidy():
    for job in vuka.jobs.list("mail"):   # one queue's; vuka.jobs.list() for all
        if job["state"] == "pending":
            vuka.jobs.cancel(job["id"])  # a running job is told to stop
```

A job's record holds `id`, `name`, `queue`, `state`, `attempt`,
`retries`, `args`, `enqueued`, `at` (a pending job's due time),
`started`, `finished`, `error` (`{"code", "message"}`), `progress` and
`user`. Finished records stay readable for an hour. `cancel` ends a
pending job at once and tells a running one to stop at its next
`progress`; it answers `False` once the job is finished.

## In the dev loop

Jobs reload like crons: a module saved again re-registers its jobs, and a
failed rebuild keeps the last good set. The queue itself is the engine's,
so pending jobs survive a code reload (not a dev-server restart, on the
memory store).

## Testing a job

Jobs run end to end under `vuka.testing.start` — the engine queues and
runs them as in production, so a test enqueues and waits on
`vuka.jobs.get`:

<!-- docs:skip a test, not app code -->

```python
import time

import vuka
from tasks import send_welcome


def test_welcome(app):
    id = send_welcome.enqueue("pat@example.com")
    deadline = time.time() + 10
    while vuka.jobs.get(id)["state"] != "done":
        assert time.time() < deadline
        time.sleep(0.05)
```

A unit test calls the function directly — it is a plain function.
