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

With an engine taking field errors (``form_errors``), an event handler
raising or returning :class:`vuka.Invalid` answers ``{"state", "errors"}``:
the state the engine sent — whatever the handler changed is dropped — and
the errors by field. Without the cap, or from any other call, it is an
``invalid`` error of the call.

Every handler runs through :meth:`Worker._call`, the injection seam: the
container (``vuka._di``) maps the wire arguments and injects the rest.

An ``async def`` handler (endpoint, guard) runs on the event loop
(``vuka._aio``): the call's synchronous part — the page found, its instance
built — runs here, and the call answers a future the connection replies
from when the coroutine and the reply's building are done; the worker
thread is free meanwhile.
"""

from __future__ import annotations

import concurrent.futures
from collections.abc import Callable
from typing import Any

from . import _aio, _di, _endpoints
from ._errors import HandlerError, Invalid, did_you_mean
from ._guard import GuardSpec
from ._live import ComponentSpec

#: A call's reply: built, or a future of it (an async handler's, on the event loop).
Reply = dict[str, Any] | concurrent.futures.Future[dict[str, Any]]

#: The protocol's optional parts this SDK takes, for ready's "caps".
CAPS = ("update", "resubscribe", "endpoints", "form_errors")


class Worker:
    def __init__(
        self,
        components: dict[str, ComponentSpec],
        *,
        resubscribe: bool = True,
        container: _di.Container | None = None,
        dev: bool = False,
        guards: dict[str, GuardSpec] | None = None,
        form_errors: bool = True,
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

    def handle(self, method: str, params: Any) -> Any:
        if not isinstance(params, dict):
            raise HandlerError("bad_params", f"{method}: params must be an object")
        if method == "mount":
            return self.mount(params)
        if method == "event":
            return self.event(params)
        if method == "info":
            return self.info(params)
        if method == "update":
            return self.update(params)
        if method == "unmount":
            return {}
        if method == "request":
            return _endpoints.handle(params)
        if method == "guard":
            return self.guard(params)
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
        inst = spec.new(self._state(params), "mount")

        def reply() -> dict[str, Any]:
            return {"state": spec.dump(inst), "subscribe": spec.topics(inst)}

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
        inst = self._new(spec, state, "event")
        return self._call(spec, inst, func, "event", params, lambda: self._result(spec, inst, state), args, event)

    def info(self, params: dict[str, Any]) -> Reply:
        spec = self._spec(params)
        state = self._state(params)
        if not spec.has_info:
            return {"state": state}
        inst = self._new(spec, state, "info")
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
        inst = self._new(spec, self._state(params), "update")
        if spec.has_update:
            return self._call(
                spec, inst, spec.method("update"), "update", params, lambda: self._result(spec, inst, None)
            )
        return self._result(spec, inst, None)

    def guard(self, params: dict[str, Any]) -> Reply:
        """A guard's answer: ``{"ok": true}``, ``{"redirect"}`` or ``{"error"}`` (_guard.answer)."""
        name = params.get("guard")
        g = self.guards.get(name) if isinstance(name, str) else None
        if g is None:
            raise HandlerError("unknown_guard", f"no guard {name!r}{did_you_mean(str(name), self.guards)}")
        if not isinstance(params.get("state") or {}, dict) or not isinstance(params.get("params") or {}, dict):
            raise HandlerError("bad_params", "guard: state and params must be objects")
        return g.call(params)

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
        ctx = _di.context_of(call, params, event, dev=self.dev)
        container = self.container
        if not _aio.is_async(func):
            try:
                result = container.call(spec, inst, func, ctx, args)
            except Invalid as e:
                return self._invalid(call, params, e)
            if isinstance(result, Invalid):
                return self._invalid(call, params, result)
            return reply()

        async def run() -> dict[str, Any]:
            try:
                result = await container.acall(spec, inst, func, ctx, args)
            except Invalid as e:
                return self._invalid(call, params, e)
            if isinstance(result, Invalid):
                return self._invalid(call, params, result)
            return reply()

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

    def _new(self, spec: ComponentSpec, state: dict[str, Any], phase: str) -> Any:
        return spec.new(state, phase, resubscribe=self.resubscribe)

    def _result(self, spec: ComponentSpec, inst: Any, before: dict[str, Any] | None) -> dict[str, Any]:
        """A call's reply: the new state, and the topics when they changed
        from those of ``before`` (the state the engine sent; None: always,
        when the page has topics templates)."""
        out: dict[str, Any] = {"state": spec.dump(inst)}
        if not self.resubscribe:
            return out
        changed = bool(inst._vuka_topics)
        if not changed and spec.subscribe:
            changed = before is None or spec.template_topics(spec.new(before, "peek")) != spec.template_topics(inst)
        if changed:
            out["subscribe"] = spec.topics(inst)
        return out
