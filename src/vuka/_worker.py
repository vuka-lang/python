"""The engine's requests answered with the app's classes.

Every call builds a fresh instance from the state the engine sends, runs
the class's code, and serializes the instance's fields back: the host
holds nothing between calls.

With an engine taking resubscribing (``resubscribe`` in ready's caps), a
reply to ``event``, ``info`` or ``update`` carries ``"subscribe"`` — the
page's topics whole, replacing those it had — when they changed: the
decorator's templates expand differently from the new state than from
the one the engine sent, the call named topics with ``self.subscribe``,
or, for ``update``, always when the page has templates (the engine bound
the new URL into the state before the call, so the topics the page had
are not the sent state's).

With an engine taking pushes (``push`` in ready's caps), a reply to
``event``, ``info`` or ``update`` carries what the handler pushed —
``navigate``, ``patch`` (``self.navigate``, ``self.patch``) and ``events``
(``self.push_event``) — and an event's reply its handler's return value as
``result``, which a push's Success reads.

With an engine taking streamed bodies (``stream``), an endpoint's or a
raw handler's ``vuka.stream`` begins its stream in the call's result,
and the body follows as ``body_chunk`` requests from a producer outside
the worker pool (``vuka._stream``); ``request_raw`` answers the raw
prefixes (``vuka._raw``).

With an engine taking field errors (``form_errors``), an event handler
raising or returning :class:`vuka.Invalid` answers ``{"state", "errors"}``:
the state the engine sent — whatever the handler changed is dropped — and
the errors by field. Without the cap, or from any other call, it is an
``invalid`` error of the call.

Every handler runs through :meth:`Worker._call`, the injection seam: the
container (``vuka._di``) maps the wire arguments and injects the rest.
The call's visitor (``ctx.visitor``) rides its Context; what the handler
wrote of the session is the reply's ``"session"`` (``vuka._visitor``).

A ``load`` call runs a deferred group's loader (``@vuka.loads``) on an
instance built from the state sent and replies with the whole state; the
engine takes only the group's fields from it. Loads aren't ordered behind
their session's calls (``_protocol``): they run beside its events and each
other, as Go's loaders run on copies of the page.

An ``async def`` handler (endpoint, guard) runs on the event loop
(``vuka._aio``): the call's synchronous part — the page found, its instance
built — runs here, and the call answers a future the connection replies
from when the coroutine and the reply's building are done; the worker
thread is free meanwhile.
"""

from __future__ import annotations

import concurrent.futures
import sys
from collections.abc import Callable
from typing import Any

from . import _aio, _calls, _context, _crons, _di, _endpoints, _flash, _forms, _identity, _raw, _routes, _stream, _uploads
from . import jobs as _jobs
from ._errors import HandlerError, Invalid, UserError, did_you_mean, site
from ._guard import GuardSpec
from ._live import ComponentSpec, to_json
from ._visitor import with_writes

#: A call's reply: built, or a future of it (an async handler's, on the event loop).
Reply = dict[str, Any] | concurrent.futures.Future[dict[str, Any]]

#: How long one read_upload call may take, in seconds.
READ_TIMEOUT = 60.0

#: The protocol's optional parts this SDK takes, for ready's "caps".
CAPS = (
    "update",
    "resubscribe",
    "endpoints",
    "flash",
    "session",
    "config",
    "push",
    "form_errors",
    "cache",
    "stream",
    "raw",
    "call",
)


class Worker:
    def __init__(
        self,
        components: dict[str, ComponentSpec],
        *,
        resubscribe: bool = True,
        container: _di.Container | None = None,
        dev: bool = False,
        guards: dict[str, GuardSpec] | None = None,
        processors: dict[str, _context.ProcessorSpec] | None = None,
        form_errors: bool = True,
        crons: dict[str, _crons.CronSpec] | None = None,
        jobs: dict[str, _jobs.JobSpec] | None = None,
    ):
        self.components = components
        #: whether replies may carry "subscribe": the engine listed the cap
        self.resubscribe = resubscribe
        #: whether event replies may carry "errors": the engine listed the cap
        self.form_errors = form_errors
        #: the services handlers are injected with
        self.container = container if container is not None else _di.Container(_di.Graph.build(components))
        #: vuka.Context.dev
        self.dev = dev
        #: the guards the guard call runs, by name
        self.guards = guards or {}
        #: whether replies may carry pushes and an event's result: the engine listed the cap
        self.push = True
        #: the context processors the context call runs, by variable
        self.processors = processors or {}
        #: the engine's connection, which an event's uploaded files are read over
        self.conn: Any = None
        #: the crons the cron call runs, by name
        self.crons = crons or {}
        #: the jobs the job call runs, by name
        self.jobs = jobs or {}
        #: whether a result may begin a streamed body: the engine listed the cap
        self.stream = True

    def immediate(self) -> dict[str, Callable[[Any], Any]]:
        """The calls the connection answers on its reader thread, off the
        worker pool: ``unmount`` (fire and forget) and ``stream_cancel``
        (a stream's source stopped at once, whatever the workers are doing)."""
        return {"unmount": lambda _p: {}, "stream_cancel": lambda p: _stream.cancel(self.conn, p)}

    def _starter(self, params: dict[str, Any]) -> _endpoints.Starter | None:
        """What begins a streamed response for this call; None when the engine takes none."""
        if not self.stream or not isinstance(params.get("req"), str):
            return None
        conn, req = self.conn, params["req"]
        return lambda body, head: _stream.begin(conn, req, body, head)

    def read_upload(self, params: dict[str, Any]) -> Any:
        """The engine's read_upload: a chunk of an event's uploaded file."""
        if self.conn is None:
            from ._uploads import UploadError

            raise UploadError("no_engine", "no engine connection to read the file over")
        return self.conn.call("read_upload", params, timeout=READ_TIMEOUT)

    def handle(self, method: str, params: Any) -> Any:
        if not isinstance(params, dict):
            raise HandlerError("bad_params", f"{method}: params must be an object")
        # the links the call writes carry its mount prefix (vuka.url)
        token = _routes.enter(params.get("base"), self.dev)
        try:
            return self._handle(method, params)
        finally:
            _routes.leave(token)

    def _handle(self, method: str, params: dict[str, Any]) -> Any:
        if method == "mount":
            return _flash.run(lambda: self.mount(params))
        if method == "event":
            return _flash.run(lambda: self.event(params))
        if method == "info":
            return _flash.run(lambda: self.info(params))
        if method == "update":
            return _flash.run(lambda: self.update(params))
        if method == "change":
            return _flash.run(lambda: self.change(params))
        if method == "load":
            return self.load(params)
        if method == "unmount":
            return {}
        if method == "request":
            return _flash.run(lambda: _endpoints.handle(params, self._starter(params), self.container, dev=self.dev))
        if method == "request_raw":
            # a raw request writes no session and flashes nothing
            return _raw.handle(params, self.conn, self._starter(params))
        if method == "guard":
            return _flash.run(lambda: self.guard(params))
        if method == "context":
            return self.context(params)
        if method == "cron":
            return self.cron(params)
        if method == "job":
            return self.job(params)
        if method == "load_user":
            return _identity.load_user(params, self.container)
        if method == "call":
            return self.call(params)
        if method == "choices":
            return _forms.choices(self, params)
        if method == "clean":
            return _forms.clean(self, params)
        raise HandlerError("unknown_method", f"the host has no method {method!r}")

    def _spec(self, params: dict[str, Any]) -> ComponentSpec:
        name = params.get("component")
        spec = self.components.get(name) if isinstance(name, str) else None
        if spec is None:
            raise HandlerError("unknown_component", f"no component {name!r}{did_you_mean(str(name), self.components)}")
        return spec

    @staticmethod
    def _state(params: dict[str, Any]) -> dict[str, Any]:
        state = params.get("state")
        if state is None:
            return {}
        if not isinstance(state, dict):
            raise HandlerError("bad_params", "state must be an object")
        return state

    def mount(self, params: dict[str, Any]) -> Reply:
        spec = self._spec(params)
        inst = spec.new(self._state(params), "mount", signals=params.get("signals"))

        def reply() -> dict[str, Any]:
            return {"state": spec.dump(inst), "subscribe": spec.topics(inst), **spec.extras(inst)}

        if spec.has_mount:
            return self._call(spec, inst, spec.method("mount"), "mount", params, reply)
        return reply()

    def event(self, params: dict[str, Any]) -> Reply:
        spec = self._spec(params)
        event = params.get("event")
        if not isinstance(event, str):
            raise HandlerError("bad_params", "event must be a string")
        args = params.get("args") or []
        if not isinstance(args, list):
            raise HandlerError("bad_params", "args must be a list")
        state = self._state(params)
        func = spec.event(event)
        inst = self._new(spec, state, "event", params)
        return self._call(spec, inst, func, "event", params, lambda: self._result(spec, inst, state), args, event)

    def info(self, params: dict[str, Any]) -> Reply:
        spec = self._spec(params)
        state = self._state(params)
        diff = params.get("presence")
        if diff is not None:
            # a presence diff on a topic the page subscribes to
            if not spec.has_presence_diff:
                return {"state": state}
            if not isinstance(diff, dict):
                raise HandlerError("bad_params", "presence must be an object")
            inst = self._new(spec, state, "info", params)
            return self._call(
                spec,
                inst,
                spec.method("presence_diff"),
                "info",
                params,
                lambda: self._result(spec, inst, state),
                [params.get("topic"), diff.get("joins") or {}, diff.get("leaves") or {}],
            )
        if not spec.has_info:
            return {"state": state}
        inst = self._new(spec, state, "info", params)
        return self._call(
            spec,
            inst,
            spec.method("info"),
            "info",
            params,
            lambda: self._result(spec, inst, state),
            [params.get("topic"), params.get("data")],
        )

    def update(self, params: dict[str, Any]) -> Reply:
        """The page's new URL: its URL fields are bound already (the engine
        rebinds them into the state it sends), so without an ``update(self)``
        hook the state passes through."""
        spec = self._spec(params)
        inst = self._new(spec, self._state(params), "update", params)
        if spec.has_update:
            return self._call(
                spec, inst, spec.method("update"), "update", params, lambda: self._result(spec, inst, None)
            )
        return self._result(spec, inst, None)

    def change(self, params: dict[str, Any]) -> Reply:
        """A write of bound fields the engine applied: ``on_change(self, changed)``
        runs on the state with the write in, ``changed`` the fields' names."""
        spec = self._spec(params)
        state = self._state(params)
        changed = params.get("changed") or []
        if not isinstance(changed, list) or not all(isinstance(c, str) for c in changed):
            raise HandlerError("bad_params", "changed must be a list of field names")
        if not spec.has_on_change:
            return {"state": state}
        inst = self._new(spec, state, "change", params)
        return self._call(
            spec,
            inst,
            spec.method("on_change"),
            "change",
            params,
            lambda: self._result(spec, inst, state),
            [list(changed)],
        )

    def load(self, params: dict[str, Any]) -> Reply:
        """A deferred group loaded: its loader run on the state sent, the whole
        state replied (the engine takes the group's fields from it)."""
        spec = self._spec(params)
        group = params.get("group")
        if not isinstance(group, str):
            raise HandlerError("bad_params", "group must be a string")
        loader = spec.loader(group)
        inst = self._new(spec, self._state(params), "load", params)
        return self._call(spec, inst, loader.func, "load", params, lambda: {"state": spec.dump(inst)})

    def call(self, params: dict[str, Any]) -> Reply:
        """A call expression of a template, run as the page renders: a function of a
        declared module (``imports=``), or with ``self`` a ``@vuka.computed`` method of
        the component on an instance built from its state (_calls). ``{"value": …}``."""
        if not params.get("self"):
            return _calls.run(params)
        spec = self._spec(params)
        name = params.get("name")
        c = spec.computed.get(name) if isinstance(name, str) else None
        if c is None:
            names = list(spec.computed)
            raise HandlerError(
                "unknown_function",
                f"{spec.name} has no computed method {name!r}{did_you_mean(str(name), names)}: mark it @vuka.computed",
            )
        args, steps = params.get("args") or [], params.get("then") or []
        if not isinstance(args, list) or not isinstance(steps, list):
            raise HandlerError("bad_params", "call: args and then must be lists")
        inst = self._new(spec, self._state(params), "call", params)
        ctx = _di.context_of("call", params, name, dev=self.dev)
        container = self.container
        if not _aio.is_async(c.func):
            try:
                out = container.call(spec, inst, c.func, ctx, args)
            except HandlerError as e:
                raise _calls.failed(name, e.message) from None
            return _calls.advance(name, out, steps, 0)

        async def run() -> Any:
            try:
                out = await container.acall(spec, inst, c.func, ctx, args)
            except HandlerError as e:
                raise _calls.failed(name, e.message) from None
            done = _calls.advance(name, out, steps, 0)
            if hasattr(done, "result"):
                import asyncio

                return await asyncio.wrap_future(done)
            return done

        return _aio.submit(run())

    def guard(self, params: dict[str, Any]) -> Reply:
        """A guard's answer: ``{"ok": true}``, ``{"redirect"}`` or ``{"error"}`` (_guard.answer)."""
        name = params.get("guard")
        g = self.guards.get(name) if isinstance(name, str) else None
        if g is None:
            raise HandlerError("unknown_guard", f"no guard {name!r}{did_you_mean(str(name), self.guards)}")
        if not isinstance(params.get("state") or {}, dict) or not isinstance(params.get("params") or {}, dict):
            raise HandlerError("bad_params", "guard: state and params must be objects")
        return g.call(params, self.container, dev=self.dev)

    def context(self, params: dict[str, Any]) -> Reply:
        """A template variable's values: ``{"values": {…}}`` (_context.call)."""
        name = params.get("name")
        p = self.processors.get(name) if isinstance(name, str) else None
        if p is None:
            raise _context.unknown(name, self.processors)
        if not isinstance(params.get("params") or {}, dict):
            raise HandlerError("bad_params", "context: params must be an object")
        return _context.call(p, self.container, _di.context_of("context", params, dev=self.dev))

    def cron(self, params: dict[str, Any]) -> Reply:
        """A cron's run: ``{}`` once it returned (_crons.call). A cron runs for no
        session, so the pool orders it behind no page's calls."""
        name = params.get("name")
        c = self.crons.get(name) if isinstance(name, str) else None
        if c is None:
            raise _crons.unknown(name, self.crons)
        return _crons.call(c, self.container, _di.context_of("cron", params, dev=self.dev), _crons.tick_of(params))

    def job(self, params: dict[str, Any]) -> Reply:
        """A job's run: ``{}`` once it returned (vuka.jobs.call). A job runs for
        no session, so the pool orders it behind no page's calls."""
        name = params.get("name")
        j = self.jobs.get(name) if isinstance(name, str) else None
        if j is None:
            raise _jobs.unknown(name, self.jobs)
        return _jobs.call(j, self.container, _di.context_of("job", params, dev=self.dev), params)

    def _call(
        self,
        spec: ComponentSpec,
        inst: Any,
        func: Any,
        call: str,
        params: dict[str, Any],
        reply: Callable[[], dict[str, Any]],
        args: Any = (),
        event: str | None = None,
    ) -> Reply:
        """Run a handler — wire ``args`` in order, services and the call's
        Context injected — then build its ``reply``: here for a plain
        handler, on the event loop for an ``async def`` one (a future)."""
        ctx = _di.context_of(call, params, event, dev=self.dev, read=self.read_upload)
        container = self.container

        def refreshed(names: list[str]) -> dict[str, Any]:
            try:
                out = reply()
            except UserError as e:
                # the state or the return value the handler left can't be sent:
                # the handler's mistake, located at its definition
                raise e.at(site(func)) from None
            # mount's result has no refresh: its render reads every variable afresh
            if names and call != "mount":
                out["refresh"] = names
            return out

        if not _aio.is_async(func):
            token = _context.begin()
            reading = _uploads.current_reader.set(self.read_upload)  # a form's files read with this event
            try:
                try:
                    result = container.call(spec, inst, func, ctx, args)
                except Invalid as e:
                    return self._invalid(call, params, e)
            finally:
                names = _context.end(token)
                _uploads.current_reader.reset(reading)
            if isinstance(result, Invalid):
                return self._invalid(call, params, result)
            inst._vuka_result = result
            return with_writes(refreshed(names), ctx.visitor)

        async def run() -> dict[str, Any]:
            token = _context.begin()
            _uploads.current_reader.set(self.read_upload)
            try:
                try:
                    result = await container.acall(spec, inst, func, ctx, args)
                except Invalid as e:
                    return self._invalid(call, params, e)
            finally:
                names = _context.end(token)
            if isinstance(result, Invalid):
                return self._invalid(call, params, result)
            inst._vuka_result = result
            return with_writes(refreshed(names), ctx.visitor)

        return _aio.submit(run())

    def _invalid(self, call: str, params: dict[str, Any], inv: Invalid) -> dict[str, Any]:
        """A handler's field errors as its reply: the state the engine sent
        (the handler's changes dropped) and the errors."""
        if call != "event":
            raise HandlerError("invalid", f"vuka.Invalid answers a form's submit, not {call}: {inv.message}")
        if not self.form_errors:
            # an engine that can't show them: the call fails with the message
            raise HandlerError("invalid", inv.message)
        return {"state": self._state(params), "errors": inv.errors}

    def _pushes(self, spec: ComponentSpec, inst: Any, out: dict[str, Any]) -> None:
        """What the call pushed, and an event's return value as its result, into the reply ``out``."""
        pushes = dict(getattr(inst, "_vuka_pushes", None) or {})
        result = getattr(inst, "_vuka_result", None)
        if inst._vuka_phase == "event" and result is not None:
            pushes["result"] = to_json(result, f"{spec.name}'s event's return value")
        if not pushes:
            return
        if not self.push:
            print(
                f"vuka: {spec.name}: {', '.join(sorted(pushes))} ignored (the engine doesn't take pushes: "
                "it didn't list the push cap)",
                file=sys.stderr,
            )
            return
        out.update(pushes)

    def _new(self, spec: ComponentSpec, state: dict[str, Any], phase: str, params: dict[str, Any] | None = None) -> Any:
        """An instance for a call: its state, and its synced signals' values as the call carries them."""
        return spec.new(state, phase, resubscribe=self.resubscribe, signals=(params or {}).get("signals"))

    def _result(self, spec: ComponentSpec, inst: Any, before: dict[str, Any] | None) -> dict[str, Any]:
        """A call's reply: the new state, and the topics when they changed
        from those of ``before`` (the state the engine sent; None: always,
        when the page has topics templates)."""
        out: dict[str, Any] = {"state": spec.dump(inst), **spec.extras(inst)}
        if getattr(inst, "_vuka_reread", None):
            out["reread"] = list(inst._vuka_reread)  # the engine runs these queries again (vuka._reads)
        self._pushes(spec, inst, out)
        if not self.resubscribe:
            return out
        changed = bool(inst._vuka_topics)
        if not changed and spec.subscribe:
            changed = before is None or spec.template_topics(spec.new(before, "peek")) != spec.template_topics(inst)
        if changed:
            out["subscribe"] = spec.topics(inst)
        return out
