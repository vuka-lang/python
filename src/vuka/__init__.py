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
:func:`run`; :func:`guard` with :class:`Redirect` and :class:`Refuse` for
guarded pages; ``layouts/`` beside ``pages/`` for the markup around them.
"""

from __future__ import annotations

from typing import Any

from ._errors import VukaError
from ._fields import Url
from ._guard import Redirect, Refuse, guard
from ._live import Live, live
from ._run import publish, run

__all__ = ["Live", "Redirect", "Refuse", "Url", "VukaError", "guard", "live", "publish", "run"]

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
