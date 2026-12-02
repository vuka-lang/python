"""Field role markers: ``vuka.Url[T]``, and the reserved ``State`` / ``Prop``.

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


_SIZES = (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10), ("B", 1))


def parse_size(size: int | str) -> int:
    """A size in bytes: an int, or text like ``"5MB"``, ``"500KB"``, ``"1.5GB"``."""
    if isinstance(size, bool):
        raise VukaError(f"a size is bytes (an int) or text like '5MB', not {size!r}")
    if isinstance(size, int):
        n = size
    elif isinstance(size, str):
        t = size.replace(" ", "").upper()
        unit = 1
        for suffix, mult in _SIZES:
            if t.endswith(suffix):
                t, unit = t[: -len(suffix)], mult
                break
        try:
            n = int(float(t) * unit)
        except ValueError:
            raise VukaError(f"a size is bytes (an int) or text like '5MB', not {size!r}") from None
    else:
        raise VukaError(f"a size is bytes (an int) or text like '5MB', not {size!r}")
    if n <= 0:
        raise VukaError(f"a size is more than 0 bytes, not {size!r}")
    return n


class Upload:
    """An upload field: files a visitor sends, which the engine keeps.

    ``avatar: vuka.Upload`` takes any file of up to 10 MB, one at a time;
    configure it with a default::

        avatar: vuka.Upload = vuka.Upload(accept="image/*", max_size="2MB")
        docs: vuka.Upload = vuka.Upload(max_entries=3)

    ``accept`` lists what the field takes, as the HTML attribute does
    (``"image/*"``, ``".pdf"``, ``"application/pdf"``); ``max_size`` is the
    largest file (bytes, or text like ``"5MB"``); ``max_entries`` how many
    files the field holds at once (one by default: a new file replaces the
    one held). The markup renders its control with
    ``<input type="file" upload={avatar}/>`` and reads its files as
    ``avatar.entries`` (each ``name``, ``size``, ``type``, ``progress``,
    ``done``), ``avatar.error`` (why the last file was refused: ``max``,
    ``accept``, ``entries``, ``failed``) and ``avatar.busy``. The engine
    keeps the files and enforces the limits before your code hears of a
    file; an event reads them with ``ctx.uploads("avatar")``. The field
    is never part of the page's state.
    """

    def __init__(self, accept: str = "", max_size: int | str | None = None, max_entries: int = 1):
        if not isinstance(accept, str):
            raise VukaError(f"vuka.Upload(accept=…): a string like 'image/*', not {accept!r}")
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise VukaError(
                f"vuka.Upload(max_entries=…): how many files the field holds, 1 or more, not {max_entries!r}"
            )
        self.accept = accept.strip()
        self.max_size = parse_size(max_size) if max_size is not None else None
        self.max_entries = max_entries

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": "upload"}
        if self.accept:
            out["accept"] = self.accept
        if self.max_size is not None:
            out["max_size"] = self.max_size
        if self.max_entries != 1:
            out["max_entries"] = self.max_entries
        return out

    def __repr__(self) -> str:
        return f"vuka.Upload(accept={self.accept!r}, max_size={self.max_size!r}, max_entries={self.max_entries!r})"
