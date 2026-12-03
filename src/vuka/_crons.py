"""``@vuka.cron``: a module function the engine runs on a schedule.

A cron is a function the engine runs at each tick of its schedule, the way
a Go app's ``app.Cron`` runs one — on Go's scheduler, in the engine
(vuka-lang/web#187)::

    @vuka.cron("*/10 * * * *")
    def sweep(sessions: Sessions):
        sessions.forget_expired()

    @vuka.cron("CRON_TZ=Africa/Dar_es_Salaam 0 7 * * 1-5", name="morning")
    async def report(mailer: Mailer, tick: datetime.datetime):
        await mailer.send_report(day=tick.date())

The spec is what Go's crons take: five fields (minute, hour, day of the
month, month, day of the week), a descriptor (``@hourly``, ``@daily``,
``@every 30s``…) and a ``CRON_TZ=`` prefix naming the time zone the
fields are read in. The engine parses it with Go's parser when the app
starts: a spec it doesn't take fails startup with its message.

The cron's name is the function's, else ``name``; it names the cron in
the engine's logs, its development toolbar (whose Crons panel runs one
now) and :meth:`vuka.testing.TestApp.run_cron`. Crons are their own
namespace: two crons can't share a name, but a cron may share one with a
guard, a page or anything else.

Parameters are injected by annotation, as a handler's: provided services
(``@vuka.provide``), :class:`vuka.Context` (its ``call`` is ``"cron"``;
there is no page and no visitor) and, annotated ``datetime.datetime``, the
tick the run is for — the schedule's, in the spec's time zone, or the time
a run started when it was run by hand. A cron may be an ``async def``: it
runs on the event loop (``vuka._aio``).

What Go's scheduler gives a Go cron, a Python cron gets: a cron's runs
never overlap (a tick finding the previous run still going is skipped and
logged), a tick missed is not run late, and a run that raises is logged as
a failure — in the toolbar too — while the schedule goes on. Each run is
one ``cron`` call, served by the worker pool as any call is, and ordered
behind no page's calls: a slow cron holds one worker, never a page. Each
process schedules its crons by itself, as each process of a Go app does
without a ``CronLock``: with several replicas, every replica runs every
tick until the engine's replica backend claims ticks across them.
"""

from __future__ import annotations

import concurrent.futures
import datetime
import inspect
import re
import threading
import types
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _aio
from ._errors import HandlerError, VukaError, did_you_mean

#: A cron's name: a letter or _, then letters, digits and _ . - : / (the manifest's rule).
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:/-]*$")

#: The slot of a parameter taking the run's tick.
TICK = "tick"


@dataclass
class CronSpec:
    name: str
    spec: str
    func: Any
    module: str
    source: str  # module.qualname: the same function re-registering replaces itself
    where: str  # file:line
    #: each parameter's injected type (vuka.Context, a provided type, or TICK), once planned
    slots: list[tuple[inspect.Parameter, Any]] = field(default_factory=list)

    def manifest(self) -> dict[str, Any]:
        return {"name": self.name, "spec": self.spec, "where": f"{self.source} at {self.where}"}


class Registry:
    """Every ``@vuka.cron`` in the process, by name: a module imported again
    replaces its own; the dev loop forgets those of the modules it re-imports,
    and puts the registry back when a rebuild fails (as ``_di.registry``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.by_name: dict[str, CronSpec] = {}

    def add(self, spec: CronSpec) -> None:
        with self._lock:
            old = self.by_name.get(spec.name)
            if old is not None and old.source != spec.source:
                raise VukaError(
                    f"{spec.where}: @vuka.cron on {spec.source}: the cron name {spec.name} is taken by "
                    f'{old.source} ({old.where}); name one otherwise: @vuka.cron(spec, name="…")'
                )
            # the same function re-registered (a re-import), maybe under a new name
            for n, s in list(self.by_name.items()):
                if s.source == spec.source and n != spec.name:
                    del self.by_name[n]
            self.by_name[spec.name] = spec

    def forget(self, modules: Collection[str]) -> None:
        """Drop the crons of ``modules``: they are about to be imported again."""
        mods = set(modules)
        with self._lock:
            for n, s in list(self.by_name.items()):
                if s.module in mods:
                    del self.by_name[n]

    def snapshot(self) -> dict[str, CronSpec]:
        with self._lock:
            return dict(self.by_name)

    def restore(self, snap: Mapping[str, CronSpec]) -> None:
        with self._lock:
            self.by_name = dict(snap)


registry = Registry()


def cron(spec: str, *, name: str | None = None) -> Any:
    """Run the decorated module function on a schedule: ``@vuka.cron("*/10 * * * *")``
    or ``@vuka.cron("@every 30s", name="beat")``.

    The name is the function's, else ``name``; cron names are app-wide, and
    their own namespace.
    """
    if callable(spec) and not isinstance(spec, str):
        raise VukaError('@vuka.cron takes its schedule: @vuka.cron("*/10 * * * *")')
    if not isinstance(spec, str) or not spec.strip():
        raise VukaError(
            f'@vuka.cron({spec!r}): a schedule is a non-empty string such as "*/10 * * * *" or "@every 30s"'
        )

    def decorate(func: Any) -> Any:
        if not isinstance(func, types.FunctionType):
            raise VukaError(f"@vuka.cron({spec!r}) on {func!r}: a cron is a module function: def sweep(…): …")
        code = func.__code__
        where = f"{Path(code.co_filename).name}:{code.co_firstlineno}"
        what = f"{where}: @vuka.cron on {func.__qualname__}"
        parts = func.__qualname__.split(".")
        if len(parts) > 1 and parts[-2] != "<locals>":
            raise VukaError(f"{what}: a cron is a module function, not a method: nothing would pass self")
        if inspect.isasyncgenfunction(func) or inspect.isgeneratorfunction(func):
            raise VukaError(f"{what}: it is a generator; a cron is a def or an async def")
        cname = func.__name__ if name is None else name
        if not isinstance(cname, str) or not _NAME.match(cname):
            raise VukaError(
                f"{what}: {cname!r} isn't a cron's name (a letter or _, then letters, digits and _ . - : /)"
            )
        module = getattr(func, "__module__", "?")
        registry.add(
            CronSpec(
                name=cname,
                spec=spec.strip(),
                func=func,
                module=module,
                source=f"{module}.{func.__qualname__}",
                where=where,
            )
        )
        func.__vuka_cron__ = cname  # type: ignore[attr-defined]
        return func

    return decorate


def manifest(crons: Mapping[str, CronSpec]) -> list[dict[str, Any]]:
    """The manifest's ``crons``, sorted by name."""
    return [crons[n].manifest() for n in sorted(crons)]


# -- dependency injection ------------------------------------------------


def plan(graph: Any, crons: Mapping[str, CronSpec]) -> None:
    """Each cron's parameters checked against the providers: each a provided
    type, vuka.Context or the tick (``datetime.datetime``), by annotation."""
    from ._di import Context, _hints, _strip

    for c in crons.values():
        owner = f"the cron {c.name}"
        hints = _hints(c.func, c.where, owner)
        slots = []
        for prm in inspect.signature(c.func).parameters.values():
            tp = _strip(hints.get(prm.name, inspect.Parameter.empty))
            if prm.kind in (prm.VAR_POSITIONAL, prm.VAR_KEYWORD):
                raise VukaError(
                    f"{c.where}: {owner} takes *{prm.name}: its parameters are services, vuka.Context and the tick"
                )
            if tp is datetime.datetime:
                slots.append((prm, TICK))
                continue
            if tp is Context or (isinstance(tp, type) and tp in graph.providers):
                slots.append((prm, tp))
                continue
            if prm.default is not prm.empty:
                continue
            if tp is inspect.Parameter.empty:
                raise VukaError(
                    f"{c.where}: {owner}'s parameter {prm.name} has no annotation; a cron's parameters are provided "
                    "services, vuka.Context and the tick (datetime.datetime), by annotation"
                )
            raise VukaError(f"{c.where}: {owner}'s parameter {prm.name}: {graph._missing(tp)}")
        if not _aio.is_async(c.func):
            graph._check_sync_handler(c.where, owner, [(p, t) for p, t in slots if t is not TICK])
        c.slots = slots


# -- calls -----------------------------------------------------------------


def tick_of(params: Mapping[str, Any]) -> datetime.datetime:
    """The cron call's tick: an RFC 3339 time with its offset."""
    raw = params.get("tick")
    if not isinstance(raw, str):
        raise HandlerError("bad_params", "cron: tick must be a string")
    try:
        return datetime.datetime.fromisoformat(raw)
    except ValueError:
        raise HandlerError("bad_params", f"cron: tick {raw!r} isn't an RFC 3339 time") from None


def unknown(name: Any, crons: Mapping[str, CronSpec]) -> HandlerError:
    return HandlerError("unknown_cron", f"no cron {name!r}{did_you_mean(str(name), crons)}")


def call(
    spec: CronSpec, container: Any, ctx: Any, tick: datetime.datetime
) -> dict[str, Any] | concurrent.futures.Future[dict[str, Any]]:
    """The cron call's result, ``{}``: the cron run with its services, the
    call's Context and its tick (on the event loop for an ``async def``: a
    future)."""
    from ._di import CallScope

    if _aio.is_async(spec.func):

        async def run() -> dict[str, Any]:
            scope = CallScope(ctx)
            try:
                kw = {prm.name: tick if tp is TICK else await container._aresolve(tp, scope) for prm, tp in spec.slots}
                await spec.func(**kw)
            except BaseException as e:
                await scope.aclose(e)
                raise
            await scope.aclose(None)
            return {}

        return _aio.submit(run())
    scope = CallScope(ctx)
    try:
        kw = {prm.name: tick if tp is TICK else container._resolve(tp, scope) for prm, tp in spec.slots}
        spec.func(**kw)
    except BaseException as e:
        scope.close(e)
        raise
    scope.close(None)
    return {}
