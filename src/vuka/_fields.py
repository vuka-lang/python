"""Field role markers: ``vuka.Url[T]``, ``vuka.State[T]``, and the reserved ``Prop``.

A plain annotated field is server state. A marker changes a field's role;
underneath it is ``typing.Annotated[T, marker]``, so ``T`` stays the type
an editor and a type checker see.
"""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass(frozen=True)
class SignalBinding:
    """The ``Annotated`` metadata of a browser signal."""


class State:
    """A browser signal (Go's ``ui.State[T]``): state the browser keeps.

    ``open: vuka.State[bool] = False`` renders with ``False``, and from then
    on the browser owns it: markup reads it (``hidden={!open}``, ``{open}``)
    and writes it in an on… attribute (``onClick={open = !open}``) with no
    round trip. It is never in the state the handlers see: reading or
    writing ``self.open`` in a handler raises.
    """

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[tp, SignalBinding()]


class SignalField:
    """A signal's class attribute: the browser keeps its value, so an
    instance has none to read or write."""

    def __init__(self, owner: str, name: str):
        self.owner, self.name = owner, name

    def _refuse(self, what: str) -> VukaError:
        return VukaError(
            f"{self.owner}.{self.name} is a vuka.State signal: the browser keeps it, so a handler can't {what} it. "
            "Keep what the handler needs in a plain field, or pass it as the event's argument."
        )

    def __get__(self, inst: Any, owner: Any = None) -> Any:
        if inst is None:
            return self
        raise self._refuse("read")

    def __set__(self, inst: Any, value: Any) -> None:
        raise self._refuse("write")

    def __delete__(self, inst: Any) -> None:
        raise self._refuse("delete")


class Prop:
    """Reserved for embedded live components (a later milestone)."""

    def __class_getitem__(cls, tp: Any) -> Any:
        raise VukaError(
            "vuka.Prop[...] isn't supported yet: props belong to embedded live components, "
            "a later milestone of the host engine. A v0 page is one routed component."
        )
