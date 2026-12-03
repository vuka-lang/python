"""The engine's caches: the page cache, and the shared cache of the app's own values.

**The page cache.** A page or a GET endpoint declares how long the engine
may keep what it answered::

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

**The shared cache.** Keys and JSON values the app keeps in the engine's
memory, so every worker thread and process of the app sees the same
cache — a module-level dict is each process's own::

    vuka.cache.set("fx:rates", rates, ttl="5m", tags=["rates"])
    rates = vuka.cache.get("fx:rates", default={})
    vuka.cache.delete("fx:rates")

    rates = vuka.cache.remember("fx:rates", fetch_rates, ttl="5m")

    @vuka.cache.memo(ttl="10m")
    def exchange_rate(base: str, quote: str) -> float: ...

:func:`remember` (and :func:`memo`, built on it) computes a missing value
once: of the callers missing one key at once — in any thread or process —
one runs the function and the others wait for its value. In an ``async
def``, await :func:`aget`, :func:`aset`, :func:`adelete` and
:func:`aremember` (a memoized ``async def`` is awaited as it was).

Values are JSON — str, int, float, bool, None, lists and dicts with string
keys — and are copies: what a get returns is what :func:`json.loads` makes
of the value set (a tuple comes back a list), never an object another
caller holds. An entry lives until its ttl passes (none given: until it is
deleted, purged or evicted); the engine bounds the cache and drops the
least recently used entries past it. Tags are the page cache's:
:func:`purge` and a publish drop the values tagged with what they name
too, and ``purge()`` drops every value.

Both caches live in the engine's memory: an engine's restart drops them,
and two engines (replicas) don't share them. The shared cache works in
development as in production.
"""

from __future__ import annotations

import asyncio
import builtins
import contextvars
import functools
import hashlib
import inspect
import json
import re
import sys
import types
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from ._errors import UserError, VukaError

__all__ = ["Cache", "adelete", "aget", "aremember", "aset", "delete", "get", "memo", "purge", "remember", "set"]

#: The longest ttl a cache may declare, in seconds: a day.
MAX_TTL = 24 * 60 * 60

_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)\s*$")

#: What a mount or an endpoint reading the visitor names: its attributes'
#: reads make it personal.
PERSONAL_ATTRS: tuple[str, ...] = ("visitor", "user")


def parse_ttl(ttl: Any, where: str = "vuka.Cache", most: float = MAX_TTL, most_text: str = "a day") -> float:
    """A ttl in seconds: a number, or ``"500ms"``, ``"60s"``, ``"5m"``, ``"1h"``."""
    if isinstance(ttl, bool):
        raise VukaError(f"{where}: ttl={ttl!r}: a number of seconds or a duration such as '60s'")
    if isinstance(ttl, (int, float)):
        secs = float(ttl)
    elif isinstance(ttl, str):
        m = _DURATION.match(ttl)
        if m is None:
            raise VukaError(f"{where}: ttl={ttl!r}: a duration is a number and a unit, ms, s, m or h: '60s', '5m'")
        secs = float(m.group(1)) * _UNITS[m.group(2)]
    else:
        raise VukaError(f"{where}: ttl={ttl!r}: a number of seconds or a duration such as '60s'")
    if not 0.001 <= secs <= most:
        raise VukaError(f"{where}: ttl={ttl!r}: from 1ms to {most_text} ({int(most)}s)")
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
        if len(builtins.set(tags)) != len(tags):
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
    """Drop the engine's cached pages and responses, and the shared cache's
    values, tagged with any of ``tags`` (every entry when none is given); the
    next load calls the app again.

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


# -- the shared cache (vuka-lang/web#204) ------------------------------------

T = TypeVar("T")

#: The longest ttl a value may have, in seconds: a year.
MAX_VALUE_TTL = 365 * 24 * 60 * 60

#: The longest key, in bytes of UTF-8.
MAX_KEY = 1024

#: How long :func:`remember`'s function may run by default, in seconds,
#: before another caller missing the key takes over; and at most.
FILL_TIMEOUT = 30.0
MAX_FILL = 600.0

#: A memo's key past this many bytes is hashed.
_LONG_KEY = 200

#: The keys this thread (task) is computing in :func:`remember`: asking for
#: one of them from its own function would wait on itself.
_filling: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar("vuka_cache_filling", default=frozenset())

_JSON_TYPES = "str, int, float, bool, None, lists and dicts with string keys"


def get(key: str, default: Any = None, *, timeout: float = 10.0) -> Any:
    """The value under ``key`` in the shared cache, ``default`` when there is none.

    The value is a copy, as :func:`json.loads` makes it. It waits up to
    ``timeout`` seconds for the engine to be serving. In an ``async def``,
    await :func:`aget`.
    """
    _not_on_loop("get")
    res = _call("get", "cache_get", {"key": _key(key, "get")}, timeout)
    return res.get("value") if res.get("hit") else default


def set(key: str, value: Any, *, ttl: Any = None, tags: Any = (), timeout: float = 10.0) -> None:
    """Keep ``value`` (JSON) under ``key`` in the shared cache, replacing what was there.

    ``ttl`` is seconds or a duration (``"60s"``, ``"5m"``); none keeps the
    value until it is deleted, purged or evicted. ``tags`` name it for
    :func:`purge` and :func:`vuka.publish`. In an ``async def``, await
    :func:`aset`.
    """
    _not_on_loop("set")
    _call("set", "cache_set", _set_params(key, value, ttl, tags, "set"), timeout)


def delete(key: str, *, timeout: float = 10.0) -> bool:
    """Drop ``key`` from the shared cache; whether it held a value. In an
    ``async def``, await :func:`adelete`."""
    _not_on_loop("delete")
    res = _call("delete", "cache_delete", {"key": _key(key, "delete")}, timeout)
    return bool(res.get("deleted"))


def remember(key: str, fn: Callable[[], T], *, ttl: Any = None, tags: Any = (), timeout: float = FILL_TIMEOUT) -> T:
    """The value under ``key``, computed by ``fn()`` and kept when missing.

    Of the callers missing ``key`` at once — in any thread or process of the
    app — one runs ``fn`` and the others wait for its value. When ``fn``
    raises, nothing is kept and the next waiter runs its own ``fn``; when it
    runs past ``timeout`` seconds, the next waiter stops waiting for it and
    runs its own. The value returned is the copy kept (``fn``'s result as
    :func:`json.loads` makes it), on the first call as on the later ones.
    In an ``async def``, await :func:`aremember`.
    """
    _not_on_loop("remember")
    if inspect.iscoroutinefunction(fn):
        raise VukaError("vuka.cache.remember: fn is an async def: await vuka.cache.aremember(…)")
    params, fill = _fill_params(key, ttl, tags, timeout, "remember")
    conn = _engine("remember", 10.0, on_loop=False)
    try:
        res = conn.call("cache_get", {"key": key, "fill": fill}, timeout=fill + 10.0)
    except TimeoutError as e:
        raise VukaError(f"vuka.cache.remember({key!r}): no value in {fill + 10.0:g}s") from e
    if res.get("hit"):
        return res.get("value")
    token = res.get("fill")
    mark = _filling.set(_filling.get() | {key})
    try:
        value = _value(fn(), key, "remember")
    except BaseException:
        if token:
            conn.send_request("cache_release", {"key": key, "fill": token})
        raise
    finally:
        _filling.reset(mark)
    params["value"] = value
    conn.call("cache_set", params, timeout=10.0)
    return value


def memo(
    fn: Callable[..., Any] | None = None, *, ttl: Any = None, tags: Any = (), timeout: float = FILL_TIMEOUT
) -> Any:
    """Memoize a function in the shared cache, keyed on its arguments.

    ::

        @vuka.cache.memo(ttl="10m", tags=["rates"])
        def exchange_rate(base: str, quote: str) -> float: ...

    A call with the same arguments — from any thread or process of the app —
    takes the kept result instead of running the function, until the ttl
    passes or a purge names one of the tags; concurrent first calls run it
    once (:func:`remember`). The arguments are the key, so they must be JSON
    (``f(1)`` and ``f(x=1)`` are one call); the result is kept as JSON and
    returned as the copy kept. An ``async def`` is memoized as one, its
    calls awaited.
    """

    def wrap(f: Callable[..., Any]) -> Callable[..., Any]:
        if not callable(f):
            raise VukaError(f"vuka.cache.memo: {f!r} isn't a function")
        sig = inspect.signature(f)
        name = f"{getattr(f, '__module__', '?')}.{getattr(f, '__qualname__', repr(f))}"

        def key_of(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            try:
                text = json.dumps(bound.arguments, sort_keys=True, separators=(",", ":"), allow_nan=False)
            except (TypeError, ValueError):
                for n, v in bound.arguments.items():
                    try:
                        json.dumps(v, allow_nan=False)
                    except (TypeError, ValueError) as e:
                        raise UserError(
                            f"vuka.cache.memo: {name}({n}={v!r}): the arguments are the memo's key, so JSON — "
                            f"{_JSON_TYPES} ({e})"
                        ) from None
                raise
            key = f"vuka.memo:{name}:{text}"
            if len(key.encode()) > _LONG_KEY:
                key = f"vuka.memo:{name}:#" + hashlib.sha256(text.encode()).hexdigest()
            return key

        if inspect.iscoroutinefunction(f):

            @functools.wraps(f)
            async def amemo(*args: Any, **kwargs: Any) -> Any:
                return await aremember(
                    key_of(args, kwargs), lambda: f(*args, **kwargs), ttl=ttl, tags=tags, timeout=timeout
                )

            return amemo

        @functools.wraps(f)
        def memoized(*args: Any, **kwargs: Any) -> Any:
            return remember(key_of(args, kwargs), lambda: f(*args, **kwargs), ttl=ttl, tags=tags, timeout=timeout)

        return memoized

    _ttl_tags({}, ttl, tags, "memo")  # checked once, at decoration
    _fill_timeout(timeout, "memo")
    if fn is not None:
        return wrap(fn)
    return wrap


async def aget(key: str, default: Any = None, *, timeout: float = 10.0) -> Any:
    """:func:`get`, awaited."""
    res = await _acall("aget", "cache_get", {"key": _key(key, "aget")}, timeout)
    return res.get("value") if res.get("hit") else default


async def aset(key: str, value: Any, *, ttl: Any = None, tags: Any = (), timeout: float = 10.0) -> None:
    """:func:`set`, awaited."""
    await _acall("aset", "cache_set", _set_params(key, value, ttl, tags, "aset"), timeout)


async def adelete(key: str, *, timeout: float = 10.0) -> bool:
    """:func:`delete`, awaited."""
    res = await _acall("adelete", "cache_delete", {"key": _key(key, "adelete")}, timeout)
    return bool(res.get("deleted"))


async def aremember(
    key: str, fn: Callable[[], Any], *, ttl: Any = None, tags: Any = (), timeout: float = FILL_TIMEOUT
) -> Any:
    """:func:`remember`, awaited: ``fn`` may be an ``async def`` (or return an awaitable)."""
    params, fill = _fill_params(key, ttl, tags, timeout, "aremember")
    try:
        res = await _acall("aremember", "cache_get", {"key": key, "fill": fill}, fill + 10.0)
    except TimeoutError as e:
        raise VukaError(f"vuka.cache.aremember({key!r}): no value in {fill + 10.0:g}s") from e
    if res.get("hit"):
        return res.get("value")
    token = res.get("fill")
    mark = _filling.set(_filling.get() | {key})
    try:
        out = fn()
        if inspect.isawaitable(out):
            out = await out
        value = _value(out, key, "aremember")
    except BaseException:
        if token:
            _engine("aremember", 0, on_loop=True).send_request("cache_release", {"key": key, "fill": token})
        raise
    finally:
        _filling.reset(mark)
    params["value"] = value
    await _acall("aremember", "cache_set", params, 10.0)
    return value


def _not_on_loop(where: str) -> None:
    from . import _aio

    if _aio.on_loop_thread():
        raise VukaError(f"vuka.cache.{where} in an async def would block the event loop: await vuka.cache.a{where}(…)")


def _engine(where: str, timeout: float, *, on_loop: bool) -> Any:
    from . import _run

    conn = _run._wait_conn(0 if on_loop else timeout)
    if conn is None:
        raise VukaError(
            f"vuka.cache.{where}: no engine is serving (the shared cache is the engine's: use it while vuka.run() serves the app)"
        )
    caps = getattr(conn, "engine_caps", None)
    if caps is not None and "cache" not in caps:
        raise VukaError(f"vuka.cache.{where}: this engine predates the shared cache: upgrade vuka-engine")
    return conn


def _call(where: str, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
    res = _engine(where, timeout, on_loop=False).call(method, params, timeout=timeout)
    return res if isinstance(res, dict) else {}


async def _acall(where: str, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
    conn = _engine(where, 0, on_loop=True)  # a coroutine never blocks waiting for an engine
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[Any] = loop.create_future()

    def settle(result: Any, err: BaseException | None) -> None:
        if fut.done():
            return
        if err is not None:
            fut.set_exception(err)
        else:
            fut.set_result(result)

    conn.send_request(method, params, callback=lambda r, e: loop.call_soon_threadsafe(settle, r, e))
    try:
        res = await asyncio.wait_for(fut, timeout)
    except TimeoutError:
        raise TimeoutError(f"{method}: no reply from the engine in {timeout}s") from None
    return res if isinstance(res, dict) else {}


def _key(key: Any, where: str) -> str:
    if not isinstance(key, str) or not key:
        raise TypeError(f"vuka.cache.{where}: a key is a non-empty string, not {key!r}")
    if len(key.encode()) > MAX_KEY:
        raise VukaError(f"vuka.cache.{where}: a key is at most {MAX_KEY} bytes; hash a longer one")
    return key


def _value(value: Any, key: str, where: str) -> Any:
    """``value`` as the cache keeps it: its JSON's copy."""
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError) as e:
        raise VukaError(f"vuka.cache.{where}({key!r}): the value isn't JSON — {_JSON_TYPES} ({e})") from None


def _set_params(key: Any, value: Any, ttl: Any, tags: Any, where: str) -> dict[str, Any]:
    params = _ttl_tags({"key": _key(key, where)}, ttl, tags, where)
    params["value"] = _value(value, key, where)
    return params


def _ttl_tags(params: dict[str, Any], ttl: Any, tags: Any, where: str) -> dict[str, Any]:
    if ttl is not None:
        params["ttl"] = parse_ttl(ttl, f"vuka.cache.{where}", MAX_VALUE_TTL, "a year")
    if isinstance(tags, str):
        tags = (tags,)
    if not isinstance(tags, (tuple, list)) or not all(isinstance(t, str) and t for t in tags):
        raise VukaError(f"vuka.cache.{where}: tags={tags!r}: non-empty strings")
    if tags:
        params["tags"] = list(tags)
    return params


def _fill_params(key: Any, ttl: Any, tags: Any, timeout: Any, where: str) -> tuple[dict[str, Any], float]:
    """A fill's cache_set params (no value yet) and its seconds."""
    params = _ttl_tags({"key": _key(key, where)}, ttl, tags, where)
    fill = _fill_timeout(timeout, where)
    if key in _filling.get():
        raise VukaError(f"vuka.cache.{where}({key!r}): its function asks for the key it is computing")
    return params, fill


def _fill_timeout(timeout: Any, where: str) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= MAX_FILL:
        raise VukaError(f"vuka.cache.{where}: timeout={timeout!r}: seconds, more than 0 and at most {MAX_FILL:g}")
    return float(timeout)
