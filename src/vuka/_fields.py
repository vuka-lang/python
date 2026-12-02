"""Field role markers: ``vuka.Url[T]``, ``vuka.Bind[T]``, and the reserved ``State`` / ``Prop``.

A plain annotated field is server state. A marker changes a field's role;
underneath it is ``typing.Annotated[T, marker]``, so ``T`` stays the type
an editor and a type checker see.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

from ._errors import VukaError


@dataclass(frozen=True)
class UrlBinding:
    """The ``Annotated`` metadata of a URL-bound field.

    ``name`` is the URL parameter's name; ``None`` means the field's own.
    """

    name: str | None = None


class Url:
    """Server state bound from the page's URL (a path or query parameter).

    ``room: vuka.Url[str] = "lobby"`` binds the parameter ``room``;
    ``room: vuka.Url("r")[str]`` binds ``r`` instead. The engine fills the
    field before ``mount``; a parameter absent from the URL leaves the
    default.
    """

    def __init__(self, name: str):
        if not isinstance(name, str) or not name:
            raise VukaError(f"vuka.Url(name): the parameter name must be a non-empty string, not {name!r}")
        self._name = name

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[tp, UrlBinding()]

    def __getitem__(self, tp: Any) -> Any:
        return Annotated[tp, UrlBinding(self._name)]

    def __repr__(self) -> str:
        return f"vuka.Url({self._name!r})"


class State:
    """Reserved: a browser signal (Go's ``ui.State[T]``).

    Host components get signals in milestone 2, when the engine's manifest
    has the "signal" state kind; until then using it is a startup error.
    """

    def __class_getitem__(cls, tp: Any) -> Any:
        raise VukaError(
            "vuka.State[...] isn't supported yet: browser signals for host components "
            'need milestone 2 engine support (the manifest\'s "signal" kind), which is pending. '
            "Use a plain field (server state) for now."
        )


class Prop:
    """Reserved for embedded live components (a later milestone)."""

    def __class_getitem__(cls, tp: Any) -> Any:
        raise VukaError(
            "vuka.Prop[...] isn't supported yet: props belong to embedded live components, "
            "a later milestone of the host engine. A v0 page is one routed component."
        )


@dataclass(frozen=True)
class BindBinding:
    """The ``Annotated`` metadata of a bound field.

    ``debounce`` is the browser's wait, in milliseconds, after the last
    keystroke before it sends a write; ``None`` takes the default's (or 0).
    """

    debounce: int | None = None


_NO_DEFAULT: Any = object()


def _ms(debounce: Any) -> int | None:
    if debounce is None:
        return None
    if isinstance(debounce, timedelta):
        debounce = debounce.total_seconds() * 1000
        if debounce != int(debounce):
            raise VukaError(f"vuka.Bind(debounce=…): {debounce}ms isn't a whole number of milliseconds")
        debounce = int(debounce)
    if isinstance(debounce, bool) or not isinstance(debounce, int) or debounce < 0:
        raise VukaError(
            f"vuka.Bind(debounce=…) is a number of milliseconds (an int, 0 or more) or a timedelta, not {debounce!r}"
        )
    return debounce


class Bind:
    """Server state the page's inputs write: ``bind:value={q}`` in the markup.

    ``q: vuka.Bind[str] = ""`` binds ``q``; ``q: vuka.Bind[str] =
    vuka.Bind(debounce=300)`` waits 300ms after the last keystroke before
    the write is sent, the field starting at its type's zero value (or
    ``vuka.Bind("all", debounce=300)``'s first argument). The engine applies
    a write to the page's state itself — no Python runs — unless the page
    defines ``on_change(self, changed)``, which then runs once per write,
    ``changed`` naming the fields it changed. A bound field may be URL
    state too: ``q: vuka.Bind[vuka.Url[str]]``.
    """

    def __init__(self, default: Any = _NO_DEFAULT, *, debounce: int | timedelta | None = None):
        self.default = default
        self.debounce = _ms(debounce)

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[tp, BindBinding()]

    def __getitem__(self, tp: Any) -> Any:
        return Annotated[tp, BindBinding(self.debounce)]

    def __repr__(self) -> str:
        parts = [] if self.default is _NO_DEFAULT else [repr(self.default)]
        if self.debounce is not None:
            parts.append(f"debounce={self.debounce}")
        return f"vuka.Bind({', '.join(parts)})"
