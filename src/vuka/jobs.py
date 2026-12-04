"""``@vuka.job`` and :mod:`vuka.jobs`: background jobs the engine queues.

A job is a module function the engine runs from a queue
(vuka-lang/web#230). Enqueue it from anywhere — an event, an endpoint,
a cron, another job — and the engine keeps it in its store, claims it
under a lease, runs it as one more call of the host, and retries a failed
run after a backoff until its retries run out. On a shared store
(``[server] store`` ``redis`` or ``db``) jobs survive an engine's restart
and any replica may run them; a worker that dies mid-run loses its lease,
and the run's attempt is spent — delivery is at least once, so a job
should tolerate running twice::

    @vuka.job(retries=3, timeout=120)
    def send_welcome(to: str, mailer: Mailer):
        mailer.send(to, "Welcome!")

    # from an event, an endpoint, a cron…
    send_welcome.enqueue("pat@example.com")
    send_welcome.enqueue("pat@example.com", delay=3600)    # an hour from now

Parameters are the job's arguments first — plain data, coerced from the
enqueue's JSON by annotation, as an event's are — and then, by
annotation, provided services (``@vuka.provide``), :class:`vuka.Context`
(its ``call`` is ``"job"``; there is no page and no visitor) and
:class:`vuka.jobs.Job`, the run itself (its id, attempt and the
enqueuer's user id). A job may be an ``async def``: it runs on the event
loop.

Failing and stopping: a run that raises is a failed attempt, retried
``retries`` more times (0: none); raise :class:`vuka.jobs.Permanent` for
a failure no retry can mend. A long run calls :func:`vuka.jobs.progress`
now and then — it records how far the run is, and raises
:class:`vuka.jobs.Cancelled` once the job was cancelled or the engine is
shutting down (a shutdown puts the run back on the queue with the attempt
unspent).

``unique=seconds`` coalesces enqueues: while a job of the same name and
args was enqueued within the window, ``enqueue`` returns that job's id
instead of a new one. ``schedule="@every 15m"`` registers a cron of the
job's name that enqueues it at each tick — the engine's cron scheduler
(one tick across replicas) feeding the queue, so a scheduled job needs no
machinery of its own.

Reading the queue: :func:`vuka.jobs.get`, :func:`vuka.jobs.cancel` and
:func:`vuka.jobs.list` ask the engine (``job_get``, ``job_cancel``,
``job_list``).
"""

from __future__ import annotations

import builtins
import concurrent.futures
import contextvars
import datetime
import inspect
import json
import threading
import types
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _aio
from ._crons import _NAME
from ._errors import HandlerError, VukaError, did_you_mean

__all__ = [
    "Cancelled",
    "Job",
    "Permanent",
    "aprogress",
    "cancel",
    "get",
    "job",
    "list",
    "progress",
]

#: How long one engine call may take, in seconds.
CALL_TIMEOUT = 10.0


class Permanent(Exception):
    """A failure no retry can mend: the run fails the job at once, whatever
    retries it had left."""


class Cancelled(Exception):
    """The run was told to stop: :func:`progress` raises it once the job was
    cancelled or the engine is shutting down. Let it out of the handler —
    the engine settles the job either way."""


@dataclass(frozen=True)
class Job:
    """One run, injectable by annotation: ``def send(to: str, run: vuka.jobs.Job)``.

    ``attempt`` counts from 1; ``user_id`` is the enqueuer's signed-in user,
    when the enqueue happened in a visitor's call (``""`` otherwise)."""

    id: str
    name: str
    queue: str
    attempt: int
    enqueued: str
    user_id: str = ""


#: The slot of a parameter taking the run (vuka.jobs.Job).
RUN = "run"

#: The run a thread (or task) is in, for progress().
_current: contextvars.ContextVar[Job | None] = contextvars.ContextVar("vuka_job", default=None)


@dataclass
class ArgSpec:
    """One of the job's data parameters: bound from the enqueue's args."""

    name: str
    tp: Any
    required: bool


@dataclass
class JobSpec:
    name: str
    queue: str
    retries: int
    timeout: float
    unique: float
    schedule: str | None
    func: Any
    module: str
    source: str  # module.qualname: the same function re-registering replaces itself
    where: str  # file:line
    #: the data parameters, in order, once planned
    args: builtins.list[ArgSpec] = field(default_factory=builtins.list)
    #: each injected parameter's slot (vuka.Context, a provided type, or RUN), once planned
    slots: builtins.list[tuple[inspect.Parameter, Any]] = field(default_factory=builtins.list)

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "where": f"{self.source} at {self.where}"}
        if self.queue != "default":
            out["queue"] = self.queue
        if self.retries:
            out["retries"] = self.retries
        if self.timeout:
            out["timeout"] = self.timeout
        if self.unique:
            out["unique"] = self.unique
        return out


class Registry:
    """Every ``@vuka.job`` in the process, by name: a module imported again
    replaces its own; the dev loop forgets those of the modules it re-imports,
    and puts the registry back when a rebuild fails (as ``_di.registry``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.by_name: dict[str, JobSpec] = {}

    def add(self, spec: JobSpec) -> None:
        with self._lock:
            old = self.by_name.get(spec.name)
            if old is not None and old.source != spec.source:
                raise VukaError(
                    f"{spec.where}: @vuka.job on {spec.source}: the job name {spec.name} is taken by "
                    f'{old.source} ({old.where}); name one otherwise: @vuka.job(name="…")'
                )
            for n, s in builtins.list(self.by_name.items()):
                if s.source == spec.source and n != spec.name:
                    del self.by_name[n]
            self.by_name[spec.name] = spec

    def forget(self, modules: Collection[str]) -> None:
        """Drop the jobs of ``modules``: they are about to be imported again."""
        mods = set(modules)
        with self._lock:
            for n, s in builtins.list(self.by_name.items()):
                if s.module in mods:
                    del self.by_name[n]

    def snapshot(self) -> dict[str, JobSpec]:
        with self._lock:
            return dict(self.by_name)

    def restore(self, snap: Mapping[str, JobSpec]) -> None:
        with self._lock:
            self.by_name = dict(snap)


registry = Registry()


def job(
    func: Any = None,
    *,
    name: str | None = None,
    queue: str = "default",
    retries: int = 0,
    timeout: float | None = None,
    unique: float | None = None,
    schedule: str | None = None,
) -> Any:
    """Make the decorated module function a background job: ``@vuka.job`` or
    ``@vuka.job(retries=3, queue="mail")``.

    The name is the function's, else ``name``; job names are app-wide, and
    their own namespace. ``retries`` is how many more attempts a failed run
    gets (0: none); ``timeout`` bounds one attempt in seconds (the engine's
    default is 600); ``unique`` coalesces enqueues of the same args within
    the window, in seconds; ``schedule`` (a cron spec) enqueues it at each
    tick. The function gains ``.enqueue(*args, delay=None, at=None)`` and
    ``.aenqueue(…)``, each returning the job's id.
    """
    if func is not None and not callable(func):
        raise VukaError(f"@vuka.job({func!r}): its options are keywords: @vuka.job(retries=3)")

    def decorate(f: Any) -> Any:
        if not isinstance(f, types.FunctionType):
            raise VukaError(f"@vuka.job on {f!r}: a job is a module function: def send(…): …")
        code = f.__code__
        where = f"{Path(code.co_filename).name}:{code.co_firstlineno}"
        what = f"{where}: @vuka.job on {f.__qualname__}"
        parts = f.__qualname__.split(".")
        if len(parts) > 1 and parts[-2] != "<locals>":
            raise VukaError(f"{what}: a job is a module function, not a method: nothing would pass self")
        if inspect.isasyncgenfunction(f) or inspect.isgeneratorfunction(f):
            raise VukaError(f"{what}: it is a generator; a job is a def or an async def")
        jname = f.__name__ if name is None else name
        if not isinstance(jname, str) or not _NAME.match(jname):
            raise VukaError(f"{what}: {jname!r} isn't a job's name (a letter or _, then letters, digits and _ . - : /)")
        if not isinstance(queue, str) or not _NAME.match(queue):
            raise VukaError(f"{what}: queue {queue!r} isn't a queue's name")
        if not isinstance(retries, int) or isinstance(retries, bool) or not 0 <= retries <= 100:
            raise VukaError(f"{what}: retries is 0 to 100, not {retries!r}")
        for label, v, top in (("timeout", timeout, 24 * 60 * 60), ("unique", unique, 30 * 24 * 60 * 60)):
            if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 < v <= top):
                raise VukaError(f"{what}: {label} is a number of seconds up to {top}, not {v!r}")
        if schedule is not None and (not isinstance(schedule, str) or not schedule.strip()):
            raise VukaError(f'{what}: schedule is a cron spec such as "@every 15m", not {schedule!r}')
        module = getattr(f, "__module__", "?")
        spec = JobSpec(
            name=jname,
            queue=queue,
            retries=retries,
            timeout=float(timeout or 0),
            unique=float(unique or 0),
            schedule=schedule.strip() if schedule else None,
            func=f,
            module=module,
            source=f"{module}.{f.__qualname__}",
            where=where,
        )
        registry.add(spec)
        if spec.schedule:
            _register_schedule(spec)
        f.__vuka_job__ = jname  # type: ignore[attr-defined]
        f.enqueue = _enqueuer(jname, sync=True)  # type: ignore[attr-defined]
        f.aenqueue = _enqueuer(jname, sync=False)  # type: ignore[attr-defined]
        return f

    if func is not None:
        return decorate(func)
    return decorate


def _register_schedule(spec: JobSpec) -> None:
    """A scheduled job rides the crons: a cron of the job's name that
    enqueues it at each tick — the engine's scheduler (one tick across
    replicas, the toolbar's Run now) feeding the queue."""
    from . import _crons

    def tick() -> None:
        _call_engine("enqueue", "job_enqueue", {"name": spec.name, "args": []}, CALL_TIMEOUT)

    _crons.registry.add(
        _crons.CronSpec(
            name=spec.name,
            spec=spec.schedule or "",
            func=tick,
            module=spec.module,
            source=spec.source + "#schedule",
            where=spec.where,
        )
    )


# -- enqueueing --------------------------------------------------------------


def _enqueuer(name: str, *, sync: bool) -> Any:
    if sync:

        def enqueue(*args: Any, delay: float | None = None, at: datetime.datetime | str | None = None) -> str:
            _not_on_loop("enqueue")
            res = _call_engine("enqueue", "job_enqueue", _enqueue_params(name, args, delay, at), CALL_TIMEOUT)
            return str(res.get("id", ""))

        return enqueue

    async def aenqueue(*args: Any, delay: float | None = None, at: datetime.datetime | str | None = None) -> str:
        res = await _acall_engine("aenqueue", "job_enqueue", _enqueue_params(name, args, delay, at), CALL_TIMEOUT)
        return str(res.get("id", ""))

    return aenqueue


def _enqueue_params(
    name: str, args: tuple[Any, ...], delay: float | None, at: datetime.datetime | str | None
) -> dict[str, Any]:
    try:
        json.dumps(args)
    except (TypeError, ValueError) as e:
        raise VukaError(
            f"{name}.enqueue: the arguments must be JSON (str, int, float, bool, None, lists, dicts): {e}"
        ) from None
    params: dict[str, Any] = {"name": name, "args": builtins.list(args)}
    if delay is not None and at is not None:
        raise VukaError(f"{name}.enqueue: delay or at, one of them")
    if delay is not None:
        if not isinstance(delay, (int, float)) or isinstance(delay, bool) or delay < 0:
            raise VukaError(f"{name}.enqueue: delay is a number of seconds, not {delay!r}")
        params["delay"] = float(delay)
    if at is not None:
        if isinstance(at, datetime.datetime):
            if at.tzinfo is None:
                raise VukaError(f"{name}.enqueue: at needs a timezone-aware datetime")
            params["at"] = at.isoformat()
        elif isinstance(at, str):
            params["at"] = at
        else:
            raise VukaError(f"{name}.enqueue: at is a datetime or an RFC 3339 string, not {at!r}")
    from ._visitor import current

    v = current()
    if v is not None and v.user_id:
        params["user"] = v.user_id
    return params


# -- reading the queue -------------------------------------------------------


def get(id: str, *, timeout: float = CALL_TIMEOUT) -> dict[str, Any] | None:
    """The job as the engine keeps it — ``id``, ``name``, ``queue``,
    ``state`` (``pending``, ``running``, ``done``, ``failed``,
    ``cancelled``), ``attempt``, ``args``, ``error``, ``progress``… — or
    None once its record is gone (an hour after it finished)."""
    _not_on_loop("get")
    res = _call_engine("get", "job_get", {"id": id}, timeout)
    return res.get("job") if res.get("found") else None


def cancel(id: str, *, timeout: float = CALL_TIMEOUT) -> bool:
    """Cancel the job: a pending one ends now, a running one is told to
    stop at its next :func:`progress`. False once it is finished (or was
    never there)."""
    _not_on_loop("cancel")
    res = _call_engine("cancel", "job_cancel", {"id": id}, timeout)
    return bool(res.get("cancelled"))


def list(queue: str | None = None, *, limit: int = 0, timeout: float = CALL_TIMEOUT) -> builtins.list[dict[str, Any]]:
    """The queues' jobs (one queue's with ``queue``): the pending ones due
    first, then the last finished, newest first — each as :func:`get`
    answers it."""
    _not_on_loop("list")
    params: dict[str, Any] = {}
    if queue is not None:
        params["queue"] = queue
    if limit:
        params["limit"] = limit
    res = _call_engine("list", "job_list", params, timeout)
    jobs = res.get("jobs")
    return jobs if isinstance(jobs, builtins.list) else []


# -- inside a run ------------------------------------------------------------


def progress(done: float, total: float = 0, message: str | None = None, *, timeout: float = CALL_TIMEOUT) -> None:
    """Record how far the run is (``done`` of ``total``, with an optional
    message), readable through :func:`get` and ``job_list`` — and raise
    :class:`Cancelled` once the run should stop: the job was cancelled, or
    the engine is shutting down. Call it now and then from a long handler.
    In an ``async def``, await :func:`aprogress`."""
    _not_on_loop("progress")
    run = _run_or_raise("progress")
    res = _call_engine("progress", "job_progress", _progress_params(run, done, total, message), timeout)
    if res.get("stop"):
        raise Cancelled(f"the run of {run.name} ({run.id}) was told to stop")


async def aprogress(
    done: float, total: float = 0, message: str | None = None, *, timeout: float = CALL_TIMEOUT
) -> None:
    """:func:`progress` for an ``async def`` job."""
    run = _run_or_raise("aprogress")
    res = await _acall_engine("aprogress", "job_progress", _progress_params(run, done, total, message), timeout)
    if res.get("stop"):
        raise Cancelled(f"the run of {run.name} ({run.id}) was told to stop")


def _progress_params(run: Job, done: float, total: float, message: str | None) -> dict[str, Any]:
    params: dict[str, Any] = {"id": run.id, "done": float(done), "total": float(total)}
    if message:
        params["message"] = str(message)
    return params


def _run_or_raise(where: str) -> Job:
    run = _current.get()
    if run is None:
        raise VukaError(f"vuka.jobs.{where} outside a job: it reports the running job's progress")
    return run


# -- the engine's side -------------------------------------------------------


def _not_on_loop(where: str) -> None:
    if _aio.on_loop_thread():
        a = "a" + where if not where.startswith("a") else where
        raise VukaError(f"vuka.jobs.{where} in an async def would block the event loop: await vuka.jobs.{a}(…)")


def _engine(where: str, timeout: float, *, on_loop: bool) -> Any:
    from . import _run

    conn = _run._wait_conn(0 if on_loop else timeout)
    if conn is None:
        raise VukaError(
            f"vuka.jobs.{where}: no engine is serving (jobs are the engine's: use them while vuka.run() serves the app)"
        )
    caps = getattr(conn, "engine_caps", None)
    if caps is not None and "jobs" not in caps:
        raise VukaError(f"vuka.jobs.{where}: this engine predates background jobs: upgrade vuka-engine")
    return conn


def _call_engine(where: str, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
    res = _engine(where, timeout, on_loop=False).call(method, params, timeout=timeout)
    return res if isinstance(res, dict) else {}


async def _acall_engine(where: str, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
    import asyncio

    conn = _engine(where, 0, on_loop=True)
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[Any] = loop.create_future()

    def settle(result: Any, err: BaseException | None) -> None:
        if fut.done():
            return
        if err is not None:
            fut.set_exception(err)
        else:
            fut.set_result(result)

    conn.send_request(method, params, callback=lambda r, e: loop.call_soon_threadsafe(settle, r, e))
    res = await fut
    return res if isinstance(res, dict) else {}


# -- manifest and dependency injection ---------------------------------------


def manifest(jobs: Mapping[str, JobSpec]) -> builtins.list[dict[str, Any]]:
    """The manifest's ``jobs``, sorted by name."""
    return [jobs[n].manifest() for n in sorted(jobs)]


def plan(graph: Any, jobs: Mapping[str, JobSpec]) -> None:
    """Each job's parameters checked: the data arguments first (bound from
    the enqueue's args, coerced by annotation), then — by annotation —
    provided services, vuka.Context and vuka.jobs.Job."""
    from ._di import Context, _hints, _strip

    for j in jobs.values():
        owner = f"the job {j.name}"
        hints = _hints(j.func, j.where, owner)
        args: builtins.list[ArgSpec] = []
        slots: builtins.list[tuple[inspect.Parameter, Any]] = []
        for prm in inspect.signature(j.func).parameters.values():
            tp = _strip(hints.get(prm.name, inspect.Parameter.empty))
            if prm.kind in (prm.VAR_POSITIONAL, prm.VAR_KEYWORD):
                raise VukaError(
                    f"{j.where}: {owner} takes *{prm.name}: its parameters are its arguments, then services, "
                    "vuka.Context and vuka.jobs.Job"
                )
            if tp is Job:
                slots.append((prm, RUN))
                continue
            if tp is Context or (isinstance(tp, type) and tp in graph.providers):
                slots.append((prm, tp))
                continue
            if slots:
                raise VukaError(
                    f"{j.where}: {owner}'s parameter {prm.name} comes after an injected one; the job's arguments "
                    "come first, services after them"
                )
            args.append(
                ArgSpec(
                    name=prm.name, tp=hints.get(prm.name, inspect.Parameter.empty), required=prm.default is prm.empty
                )
            )
        if j.schedule and any(a.required for a in args):
            raise VukaError(
                f"{j.where}: {owner} has a schedule and required arguments; a scheduled tick enqueues it with none"
            )
        if not _aio.is_async(j.func):
            graph._check_sync_handler(j.where, owner, [(p, t) for p, t in slots if t is not RUN])
        j.args = args
        j.slots = slots


# -- the job call ------------------------------------------------------------


def unknown(name: Any, jobs: Mapping[str, JobSpec]) -> HandlerError:
    return HandlerError("unknown_job", f"no job {name!r}{did_you_mean(str(name), jobs)}")


def run_of(params: Mapping[str, Any]) -> Job:
    """The job call's run."""
    attempt = params.get("attempt")
    return Job(
        id=str(params.get("id") or ""),
        name=str(params.get("name") or ""),
        queue=str(params.get("queue") or ""),
        attempt=attempt if isinstance(attempt, int) else 1,
        enqueued=str(params.get("enqueued") or ""),
        user_id=str(params.get("user") or ""),
    )


def bind(spec: JobSpec, params: Mapping[str, Any]) -> dict[str, Any]:
    """The handler's data arguments, bound from the call's args in order
    and coerced by annotation."""
    from ._live import coerce

    raw = params.get("args")
    args = raw if isinstance(raw, builtins.list) else []
    if len(args) > len(spec.args):
        raise HandlerError("bad_args", f"{spec.name} takes {len(spec.args)} arguments, not {len(args)}")
    out: dict[str, Any] = {}
    for i, a in enumerate(spec.args):
        if i >= len(args):
            if a.required:
                raise HandlerError("bad_args", f"{spec.name}: missing argument {a.name}")
            continue
        if a.tp is inspect.Parameter.empty:
            out[a.name] = args[i]
        else:
            try:
                out[a.name] = coerce(args[i], a.tp, f"{spec.name}({a.name})")
            except HandlerError:
                raise
            except Exception as e:  # noqa: BLE001 — a coercion failure is the caller's
                raise HandlerError("bad_args", f"{spec.name}({a.name}): {e}") from None
    return out


def call(
    spec: JobSpec, container: Any, ctx: Any, params: Mapping[str, Any]
) -> dict[str, Any] | concurrent.futures.Future[dict[str, Any]]:
    """The job call's result, ``{}``: the handler run with its arguments,
    its services and the run (on the event loop for an ``async def``: a
    future). :class:`Permanent` becomes the ``job_permanent`` err frame,
    :class:`Cancelled` the ``job_cancelled`` one."""
    from ._di import CallScope

    run = run_of(params)
    data = bind(spec, params)

    def kw_sync(scope: Any) -> dict[str, Any]:
        out = dict(data)
        for prm, tp in spec.slots:
            out[prm.name] = run if tp is RUN else container._resolve(tp, scope)
        return out

    if _aio.is_async(spec.func):

        async def arun() -> dict[str, Any]:
            scope = CallScope(ctx)
            token = _current.set(run)
            try:
                out = dict(data)
                for prm, tp in spec.slots:
                    out[prm.name] = run if tp is RUN else await container._aresolve(tp, scope)
                await spec.func(**out)
            except Permanent as e:
                await scope.aclose(e)
                raise HandlerError("job_permanent", str(e) or "a permanent failure") from e
            except Cancelled as e:
                await scope.aclose(e)
                raise HandlerError("job_cancelled", str(e) or "the run was told to stop") from e
            except BaseException as e:
                await scope.aclose(e)
                raise
            finally:
                _current.reset(token)
            await scope.aclose(None)
            return {}

        return _aio.submit(arun())
    scope = CallScope(ctx)
    token = _current.set(run)
    try:
        spec.func(**kw_sync(scope))
    except Permanent as e:
        scope.close(e)
        raise HandlerError("job_permanent", str(e) or "a permanent failure") from e
    except Cancelled as e:
        scope.close(e)
        raise HandlerError("job_cancelled", str(e) or "the run was told to stop") from e
    except BaseException as e:
        scope.close(e)
        raise
    finally:
        _current.reset(token)
    scope.close(None)
    return {}
