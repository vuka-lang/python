"""Field role markers: ``vuka.Url[T]``, ``vuka.Deferred[T]`` / ``vuka.defer(group)``,
and the reserved ``State`` / ``Prop``.

A plain annotated field is server state. A marker changes a field's role;
underneath it is ``typing.Annotated[T, marker]``, so ``T`` stays the type
an editor and a type checker see.
"""

from __future__ import annotations

import re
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


#: A deferred group's name: an identifier (Go's rule, ASCII).
GROUP_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


@dataclass(frozen=True)
class DeferBinding:
    """The ``Annotated`` metadata of a deferred field.

    ``group`` is the deferred group the field loads with; ``None`` means
    the field's own name.
    """

    group: str | None = None


def defer(group: str) -> DeferBinding:
    """The marker of a field deferred into the group ``group``.

    ``total: Annotated[int, vuka.defer("orders")] = 0`` loads ``total``
    with the group ``orders``, whose loader is the method marked
    ``@vuka.loads("orders")``. Fields of one group load together.
    """
    if not isinstance(group, str) or not GROUP_NAME.match(group):
        raise VukaError(f"vuka.defer(group): the group's name must be an identifier, not {group!r}")
    return DeferBinding(group)


class Deferred:
    """Server state loaded after the page renders: ``orders: vuka.Deferred[list] = []``.

    The field is deferred into the group of its own name; the class's
    method marked ``@vuka.loads("orders")`` fills it. Until the load
    completes the field holds its default, and the markup shows the
    fallback of the ``<ui.Await>`` or ``<ui.Suspense>`` around it. Name
    another group with ``Annotated[T, vuka.defer("group")]``.
    """

    def __class_getitem__(cls, tp: Any) -> Any:
        return Annotated[tp, DeferBinding()]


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
