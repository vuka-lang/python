"""``vuka.flash``: a message for the visitor, shown once by the next page that renders it.

Any handler may flash — a page's ``mount``, ``update``, ``info`` or event,
a guard, an endpoint::

    @vuka.post("/orders")
    def create(req: vuka.Request):
        ...
        vuka.flash("Order placed", level="success")
        return vuka.Response(303, headers={"Location": "/orders"})

The call's result carries the messages (``"flash": [{"level", "text"}]``)
and the engine keeps them as a Go page's ``web.Flash`` does: over HTTP in
a signed cookie the next page reads (a guard's redirect, an endpoint's
303), on a live page in its connection's messages, so a page shown after
a navigation shows them too. Every page and layout reads them by the bare
name ``messages``, a list of ``{level, text}``, each shown once::

    for _, m := range messages {
      <p class={m.level}>{m.text}</p>
    }

A page with a field named ``messages`` reads its own field instead.
``level`` is the app's own word ("info", "success", "warning", "error").
"""

from __future__ import annotations

import concurrent.futures
import copy
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from ._errors import VukaError

_sink: ContextVar[list[dict[str, str]] | None] = ContextVar("vuka_flash", default=None)


def flash(text: str, level: str = "info") -> None:
    """Add a message for the visitor to the result of the call being served."""
    if not isinstance(text, str) or not text:
        raise TypeError(f"vuka.flash: the text is a non-empty string, not {text!r}")
    if not isinstance(level, str) or not level:
        raise TypeError(f"vuka.flash: the level is a non-empty string, not {level!r}")
    sink = _sink.get()
    if sink is None:
        raise VukaError(
            "vuka.flash outside a handler: flash from a page's mount, update, info or event, a guard or an endpoint"
        )
    sink.append({"level": level, "text": text})


@contextmanager
def collecting() -> Iterator[list[dict[str, str]]]:
    """Collect what ``vuka.flash`` adds while the block runs (and in the
    coroutines it hands the event loop, which copy the context)."""
    from ._visitor import _current

    sink: list[dict[str, str]] = []
    token = _sink.set(sink)
    visitor = _current.set(None)  # the call's own, set when its params are read (vuka.sign_in)
    try:
        yield sink
    finally:
        _current.reset(visitor)
        _sink.reset(token)


def run(call: Callable[[], Any]) -> Any:
    """``call()`` — a reply dict, or a future of one — with the messages
    flashed while it ran added to the reply as ``"flash"``."""
    with collecting() as sink:
        out = call()
    if isinstance(out, concurrent.futures.Future):
        done: concurrent.futures.Future[Any] = concurrent.futures.Future()

        def chain(f: concurrent.futures.Future[Any]) -> None:
            try:
                done.set_result(_add(f.result(), sink))
            except BaseException as e:  # noqa: BLE001 — the call's own failure, passed on
                done.set_exception(e)

        out.add_done_callback(chain)
        return done
    return _add(out, sink)


def _add(reply: Any, sink: list[dict[str, str]]) -> Any:
    if sink and isinstance(reply, dict):
        reply = copy.copy(reply)  # keeps the reply's kind: a streamed response's begin stays one
        reply["flash"] = list(sink)
    return reply
