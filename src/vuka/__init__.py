"""Live vuka pages from Python.

A page is a ``.vuka.html`` file under ``pages/``: a ``<script
lang="python">`` header declaring a :class:`Live` class, then its markup.
``vuka.run()`` loads the pages, compiles their markup, and serves them
through the vuka engine::

    @vuka.live("/", key="", subscribe="counts")
    class Index(vuka.Live):
        count: int = 0
        category: vuka.Url[str] = "all"

        def add(self, n: int):
            self.count += n

The surface: :func:`live`, :class:`Live`, :class:`Url`, :func:`publish`,
:func:`run`. Plain request/response endpoints beside the pages:
:func:`get`, :func:`post`, :func:`put`, :func:`patch`, :func:`delete`
(:class:`Request`, :class:`Response`).
"""

from __future__ import annotations

from typing import Any

from ._endpoints import Request, Response, delete, get, patch, post, put, route
from ._errors import VukaError
from ._fields import Url
from ._live import Live, live
from ._run import publish, run

__all__ = [
    "Live",
    "Request",
    "Response",
    "Url",
    "VukaError",
    "delete",
    "get",
    "live",
    "patch",
    "post",
    "publish",
    "put",
    "route",
    "run",
]

__version__ = "0.1.0"


def __getattr__(name: str) -> Any:
    # vuka.State and vuka.Prop are reserved: naming them (vuka.State[int],
    # from vuka import State) is a startup error saying what's pending
    if name == "State":
        from ._fields import State

        State.__class_getitem__(None)
    if name == "Prop":
        from ._fields import Prop

        Prop.__class_getitem__(None)
    raise AttributeError(f"module 'vuka' has no attribute {name!r}")
