"""The engine's page cache: pages and GET endpoints answered without calling the app.

A page or a GET endpoint declares how long the engine may keep what it
answered::

    @vuka.live("/products", cache=vuka.Cache(ttl="60s", tags=["products"]))
    class Products(vuka.Live): ...

    @vuka.get("/api/products", cache=vuka.Cache(ttl="5m", tags=["products"]))
    def products(): ...

The engine then keeps the page's mount (the endpoint's response) and
answers later loads from it with no call to the app, until the ttl passes
or a purge names one of its tags::

    vuka.cache.purge("products")      # the entries tagged products
    vuka.cache.purge()                # every entry

A :func:`vuka.publish` on a topic purges the entries tagged with it too,
so a tag that is also a topic stays fresh with no purge of its own.

A page is kept per route and the values its URL binds (its ``vuka.Url``
fields). Every load still renders, per request: the visitor's flash
messages, the CSRF token and the live token are never cached into a page.
A page is kept per visitor when it is personal: ``personal=True``, or its
``mount`` reads ``ctx.visitor`` / ``ctx.user`` (or takes a
:class:`vuka.Visitor`), or it reads a personal template variable. A mount
reaching the visitor some other way — a provider reading it — needs
``personal=True``. A mount that flashes or writes the session is never
kept. The engine's development mode (``--dev``) keeps nothing.

Entries live in the engine's memory: an engine's restart drops them.
"""

from __future__ import annotations

import re
import sys
import types
import typing
from dataclasses import dataclass
from typing import Any

from ._errors import VukaError

__all__ = ["Cache", "purge"]

#: The longest ttl a cache may declare, in seconds: a day.
MAX_TTL = 24 * 60 * 60

_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)\s*$")

#: What a mount or an endpoint reading the visitor names: its attributes'
#: reads make it personal.
PERSONAL_ATTRS: tuple[str, ...] = ("visitor", "user")


def parse_ttl(ttl: Any) -> float:
    """A ttl in seconds: a number, or ``"500ms"``, ``"60s"``, ``"5m"``, ``"1h"``."""
    if isinstance(ttl, bool):
        raise VukaError(f"vuka.Cache: ttl={ttl!r}: a number of seconds or a duration such as '60s'")
    if isinstance(ttl, (int, float)):
        secs = float(ttl)
    elif isinstance(ttl, str):
        m = _DURATION.match(ttl)
        if m is None:
            raise VukaError(f"vuka.Cache: ttl={ttl!r}: a duration is a number and a unit, ms, s, m or h: '60s', '5m'")
        secs = float(m.group(1)) * _UNITS[m.group(2)]
    else:
        raise VukaError(f"vuka.Cache: ttl={ttl!r}: a number of seconds or a duration such as '60s'")
    if not 0.001 <= secs <= MAX_TTL:
        raise VukaError(f"vuka.Cache: ttl={ttl!r}: from 1ms to a day ({MAX_TTL}s)")
    return secs


@dataclass(frozen=True)
class Cache:
    """How long the engine keeps a page's mount or a GET endpoint's response.

    ``ttl`` is seconds or a duration (``"60s"``, ``"5m"``); ``tags`` name the
    entries for :func:`purge` (and :func:`vuka.publish` on the same topic);
    ``personal`` keeps an entry per visitor — ``None`` works it out from
    what the page's ``mount`` (the endpoint) reads.
    """

    ttl: Any = 60
    tags: tuple[str, ...] = ()
    personal: bool | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ttl", parse_ttl(self.ttl))
        tags = self.tags
        if isinstance(tags, str):
            tags = (tags,)
        if not isinstance(tags, (tuple, list)) or not all(isinstance(t, str) and t for t in tags):
            raise VukaError(f"vuka.Cache: tags={self.tags!r}: non-empty strings")
        if len(set(tags)) != len(tags):
            raise VukaError(f"vuka.Cache: tags={self.tags!r}: a tag twice")
        object.__setattr__(self, "tags", tuple(tags))
        if self.personal is not None and not isinstance(self.personal, bool):
            raise VukaError(f"vuka.Cache: personal={self.personal!r}: True, False or None (worked out)")

    def manifest(self, personal: bool = False) -> dict[str, Any]:
        """The manifest's ``cache``; ``personal`` what the SDK worked out when not given."""
        ttl = self.ttl
        out: dict[str, Any] = {"ttl": int(ttl) if float(ttl).is_integer() else ttl}
        if self.tags:
            out["tags"] = list(self.tags)
        if self.personal if self.personal is not None else personal:
            out["personal"] = True
        return out


def check(cache: Any, where: str) -> Cache | None:
    """``cache=`` as given to a decorator: a :class:`Cache` or None."""
    if cache is None or isinstance(cache, Cache):
        return cache
    raise VukaError(f"{where}: cache={cache!r}: a vuka.Cache(ttl=…, tags=…)")


def reads_visitor(func: Any) -> bool:
    """Whether ``func`` reaches the visitor: it takes a :class:`vuka.Visitor`,
    or takes a :class:`vuka.Context` or :class:`vuka.Request` and reads
    ``visitor`` or ``user`` of something."""
    func = getattr(func, "__func__", func)
    if not isinstance(func, types.FunctionType):
        return False
    from ._di import Context, _strip
    from ._endpoints import Request
    from ._visitor import Visitor

    try:
        hints = typing.get_type_hints(func)
    except Exception:  # noqa: BLE001 — an annotation that doesn't resolve reads as written
        hints = dict(getattr(func, "__annotations__", {}))
    kinds = {_strip(t) for n, t in hints.items() if n != "return"}
    if Visitor in kinds:
        return True
    names = func.__code__.co_names
    return bool(kinds & {Context, Request}) and any(a in names for a in PERSONAL_ATTRS)


def purge(*tags: str, timeout: float = 10.0) -> int | None:
    """Drop the engine's cached pages and responses tagged with any of ``tags``
    (every entry when none is given); the next load calls the app again.

    Callable from anywhere, as :func:`vuka.publish` is: it waits up to
    ``timeout`` seconds for the engine to be serving and returns how many
    entries were dropped. From a handler (a worker thread) or an ``async
    def`` it is sent without waiting for the engine's reply, as a publish
    is, and returns None.
    """
    from . import _aio, _run

    for t in tags:
        if not isinstance(t, str) or not t:
            raise TypeError(f"vuka.cache.purge: a tag is a non-empty string, not {t!r}")
    on_loop = _aio.on_loop_thread()
    conn = _run._wait_conn(0 if on_loop else timeout)
    if conn is None:
        raise VukaError("vuka.cache.purge: no engine is serving (purge while vuka.run() serves the app)")
    caps = getattr(conn, "engine_caps", None)
    if caps is not None and "cache" not in caps:
        # the app declares no cache (an engine predating caches refuses a
        # manifest declaring one): there is nothing to purge
        return 0
    params = {"tags": list(tags)}
    if on_loop or conn.on_worker_thread():
        conn.send_request("cache_purge", params, callback=_log_error(tags))
        return None
    res = conn.call("cache_purge", params, timeout=timeout)
    return int(res.get("purged", 0)) if isinstance(res, dict) else 0


def _log_error(tags: tuple[str, ...]):
    def done(_result: Any, err: BaseException | None) -> None:
        if err is not None:
            print(f"vuka: cache.purge{tags!r}: {err}", file=sys.stderr)

    return done
