"""The engine's requests answered with the app's classes.

Every call builds a fresh instance from the state the engine sends, runs
the class's code, and serializes the instance's fields back: the host
holds nothing between calls.
"""

from __future__ import annotations

from typing import Any

from ._errors import HandlerError, did_you_mean
from ._live import ComponentSpec


class Worker:
    def __init__(self, components: dict[str, ComponentSpec]):
        self.components = components

    def handle(self, method: str, params: Any) -> Any:
        if not isinstance(params, dict):
            raise HandlerError("bad_params", f"{method}: params must be an object")
        if method == "mount":
            return self.mount(params)
        if method == "event":
            return self.event(params)
        if method == "info":
            return self.info(params)
        if method == "unmount":
            return {}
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

    def mount(self, params: dict[str, Any]) -> dict[str, Any]:
        spec = self._spec(params)
        inst = spec.new(self._state(params), "mount")
        if spec.has_mount:
            inst.mount()
        return {"state": spec.dump(inst), "subscribe": spec.topics(inst)}

    def event(self, params: dict[str, Any]) -> dict[str, Any]:
        spec = self._spec(params)
        event = params.get("event")
        if not isinstance(event, str):
            raise HandlerError("bad_params", "event must be a string")
        args = params.get("args") or []
        if not isinstance(args, list):
            raise HandlerError("bad_params", "args must be a list")
        inst = spec.new(self._state(params), "event")
        spec.call_event(inst, event, args)
        return {"state": spec.dump(inst)}

    def info(self, params: dict[str, Any]) -> dict[str, Any]:
        spec = self._spec(params)
        state = self._state(params)
        if not spec.has_info:
            return {"state": state}
        inst = spec.new(state, "info")
        inst.info(params.get("topic"), params.get("data"))
        return {"state": spec.dump(inst)}
