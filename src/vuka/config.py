"""The app's settings: ``vuka.toml`` and the environment, as a Go vuka app reads them.

A table of the app's ``vuka.toml`` is a dataclass, declared once at module
level::

    from dataclasses import dataclass
    from datetime import timedelta

    import vuka

    @dataclass
    class PayConfig:
        retries: int = 3
        timeout: timedelta = timedelta(seconds=30)
        currency: str = "USD"

    Pay = vuka.config.section("pay", PayConfig)

``Pay.get()`` is the ``[pay]`` table as a ``PayConfig``, and a handler or
provider taking a ``PayConfig`` parameter gets it injected. One key reads
with ``vuka.config.get("pay.retries", 3)``.

Each key resolves on its own through the layers a Go app's do, the first
that sets it winning: its environment variable (``pay.retries`` is
``PAY_RETRIES``), an env file a ``dotenv = [...]`` names, the file
``python app.py --config ops.toml`` (or ``VUKA_CONFIG``) names, the
project's ``vuka.toml`` beside the script, then the dataclass's default.
The engine resolves them — the SDK declares the tables in the manifest and
reads the values from the engine's ``ready`` reply — so the rules, the
errors (a key no field takes, a value that doesn't convert, each with its
file and line) and ``python app.py --config-dump`` are the Go app's own.

Values are there once ``vuka.run()`` has started the engine: in handlers,
providers, endpoints and guards, never at import time.
"""

from __future__ import annotations

import dataclasses
import os
import sys
import threading
import types
import typing
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any, Generic, TypeVar

from ._errors import RemoteError, VukaError

__all__ = ["Section", "get", "section"]

T = TypeVar("T")

#: The project's settings file, beside the script.
FILE = "vuka.toml"
#: The environment variable naming the --config file, as for a Go app.
EXPLICIT_ENV = "VUKA_CONFIG"
#: The SDK's own table: where the engine listens, how many workers run calls,
#: and the replicas' settings the engine reads (relay, live_key, replicas,
#: store).
SERVER = "server"


# -- the command line -------------------------------------------------------


def _take_args(argv: list[str]) -> tuple[list[str], str | None, bool]:
    """``argv`` without ``--config file``, ``--config=file`` and
    ``--config-dump`` (one dash too), as a Go app's config package takes
    them out of ``os.Args``; the file and whether a dump was asked."""
    out, explicit, dump = argv[:1], None, False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--":
            out += argv[i:]
            break
        name = a.removeprefix("-").removeprefix("-")
        if name == "config-dump" and a != name:
            dump = True
        elif name == "config" and a != name and i + 1 < len(argv):
            explicit = argv[i + 1]
            i += 1
        elif name.startswith("config=") and a != name:
            explicit = name[len("config=") :]
        else:
            out.append(a)
        i += 1
    return out, explicit, dump


sys.argv[:], _explicit, _dump = _take_args(list(sys.argv))
if _explicit is not None:
    _explicit = os.path.abspath(_explicit)


def explicit_file() -> str | None:
    """The ``--config`` file the script was started with (absolute), if any."""
    return _explicit


def dump_requested() -> bool:
    """``--config-dump`` among the script's arguments."""
    return _dump


# -- sections ---------------------------------------------------------------


_SCALARS: dict[Any, str] = {str: "string", bool: "bool", int: "int", float: "float", timedelta: "duration"}


def _kind(tp: Any, where: str) -> str:
    """A field's kind in the manifest, from its annotation."""
    origin = typing.get_origin(tp)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return _kind(args[0], where)
    if tp in _SCALARS:
        return _SCALARS[tp]
    if tp is Any or tp is object:
        return "any"
    args = typing.get_args(tp)
    if origin in (list, tuple, set, frozenset) and args:
        inner = _kind(args[0], where)
        if inner.startswith(("[]", "map[")):
            raise VukaError(f"{where}: a list of {inner}: a list holds str, int, float, bool or timedelta")
        return "[]" + inner
    if origin in (dict, Mapping) and len(args) == 2 and args[0] is str:
        inner = _kind(args[1], where)
        if inner.startswith(("[]", "map[")):
            raise VukaError(f"{where}: a dict of {inner}: a table's values are str, int, float, bool or timedelta")
        return "map[string]" + inner
    raise VukaError(
        f"{where}: a {getattr(tp, '__name__', tp)} isn't a setting: a field is str, int, float, bool, timedelta, "
        "a list or dict[str, …] of those, Any, or a dataclass (a sub-table)"
    )


def _go_duration(td: timedelta) -> str:
    return f"{td // timedelta(microseconds=1)}us"


def _file_value(v: Any) -> Any:
    """A default as a file would write it: a timedelta as a duration string."""
    if isinstance(v, timedelta):
        return _go_duration(v)
    if isinstance(v, (list, tuple, set, frozenset)):
        return [_file_value(x) for x in v]
    if isinstance(v, Mapping):
        return {str(k): _file_value(x) for k, x in v.items()}
    return v


@dataclasses.dataclass
class _Field:
    key: str  # in the table, dotted for a sub-table's
    kind: str
    path: tuple[str, ...]  # the dataclass attributes leading to it


def _fields(cls: type, where: str, prefix: str = "", path: tuple[str, ...] = ()) -> list[_Field]:
    try:
        hints = typing.get_type_hints(cls)
    except Exception as e:  # noqa: BLE001 — an annotation that doesn't evaluate
        raise VukaError(f"{where}: {cls.__name__}'s annotations don't evaluate: {e}") from None
    out: list[_Field] = []
    for f in dataclasses.fields(cls):
        name = f.metadata.get("toml", f.name)
        key = prefix + name
        tp = hints.get(f.name, Any)
        if dataclasses.is_dataclass(tp) and isinstance(tp, type):
            out += _fields(tp, where, key + ".", path + (f.name,))
            continue
        out.append(_Field(key, _kind(tp, f"{where}: {cls.__name__}.{f.name}"), path + (f.name,)))
    return out


def _defaults(of: Any, prefix: str = "") -> dict[str, Any]:
    """The fields' defaults as a file would write them, by key: those of the
    class ``of``, or of the instance ``of`` (a sub-table's default)."""
    cls = of if isinstance(of, type) else type(of)
    hints = typing.get_type_hints(cls)
    out: dict[str, Any] = {}
    for f in dataclasses.fields(cls):
        key = prefix + f.metadata.get("toml", f.name)
        if not isinstance(of, type):
            v, has = getattr(of, f.name), True
        elif f.default is not dataclasses.MISSING:
            v, has = f.default, True
        elif f.default_factory is not dataclasses.MISSING:
            v, has = f.default_factory(), True
        else:
            v, has = None, False
        tp = hints.get(f.name)
        if dataclasses.is_dataclass(tp) and isinstance(tp, type):
            out.update(_defaults(v if has and v is not None else tp, key + "."))
        elif has and v is not None:
            out[key] = _file_value(v)
    return out


class Section(Generic[T]):
    """A table of ``vuka.toml``, declared by :func:`section`."""

    def __init__(self, name: str, cls: type[T], fields: list[_Field], defaults: dict[str, Any], where: str):
        self.name = name
        self.cls = cls
        self._fields = fields
        self._defaults = defaults
        self.where = where

    def __repr__(self) -> str:
        return f"<vuka.config.section [{self.name}] {self.cls.__name__}>"

    def manifest(self) -> dict[str, Any]:
        m: dict[str, Any] = {"section": self.name, "fields": {f.key: f.kind for f in self._fields}, "from": self.where}
        source = _code_defaults.get(self.name)
        defaults = {**self._defaults, **(source() if source is not None else {})}
        if defaults:
            m["defaults"] = defaults
        return m

    def get(self) -> T:
        """The table, resolved: a fresh ``cls`` instance with its values."""
        values = _state.values
        if values is None:
            raise VukaError(
                f"vuka.config: [{self.name}] read before the app's config is resolved: it is, once vuka.run() "
                "has started the engine; read it in a handler or a provider, not at import"
            )
        return _build(self.cls, values.get(self.name, {}), self._kinds())

    def _kinds(self) -> dict[str, str]:
        return {f.key: f.kind for f in self._fields}


def _from_json(kind: str, v: Any) -> Any:
    if v is None:
        return None
    if kind == "duration":
        return timedelta(seconds=v)
    if kind.startswith("[]"):
        return [_from_json(kind[2:], x) for x in v]
    if kind.startswith("map[string]"):
        return {k: _from_json(kind[len("map[string]") :], x) for k, x in v.items()}
    return v


def _build(cls: type, values: Mapping[str, Any], kinds: Mapping[str, str], prefix: str = "") -> Any:
    hints = typing.get_type_hints(cls)
    kw: dict[str, Any] = {}
    for f in dataclasses.fields(cls):
        name = f.metadata.get("toml", f.name)
        tp = hints.get(f.name)
        if dataclasses.is_dataclass(tp) and isinstance(tp, type):
            sub = values.get(name)
            kw[f.name] = _build(tp, sub if isinstance(sub, Mapping) else {}, kinds, prefix + name + ".")
            continue
        if name in values:
            v = _from_json(kinds.get(prefix + name, "any"), values[name])
            if typing.get_origin(tp) in (tuple, set, frozenset) and isinstance(v, list):
                v = typing.get_origin(tp)(v)
            kw[f.name] = v
    return cls(**kw)


_lock = threading.Lock()
_sections: dict[str, Section[Any]] = {}
#: defaults set in code over a section's dataclass defaults, by section: a
#: function giving them when the manifest is built (vuka.db.use's url), which
#: the engine resolves as the declared ones and any layer overrides
_code_defaults: dict[str, Any] = {}


def _defaults_from(section: str, source: Any) -> None:
    """Take ``[section]``'s code defaults from ``source()`` (a dict by key)."""
    with _lock:
        _code_defaults[section] = source


def section(name: str, cls: type[T]) -> Section[T]:
    """Declare the app's table ``[name]`` of ``vuka.toml``, decoded into ``cls``.

    ``cls`` is a dataclass: each field a key (its name, or
    ``field(metadata={"toml": "key"})``), its default the value when no
    layer sets it; a field that is a dataclass is a sub-table
    (``[pay.smtp]``). Fields are ``str``, ``int``, ``float``, ``bool``,
    ``timedelta`` (``"30s"`` in the file), ``Any``, or a ``list`` or
    ``dict[str, …]`` of those. Declare it once, at module level; the
    handle's :meth:`Section.get` is the table, and a handler or provider
    taking a ``cls`` parameter gets it injected.
    """
    frame = sys._getframe(1)
    where = f"{_display(frame.f_code.co_filename)}:{frame.f_lineno}"
    if not isinstance(name, str) or not name or any(c in name for c in " []") or "" in name.split("."):
        raise VukaError(
            f'{where}: vuka.config.section({name!r}): a table\'s name is a dotted key, like "pay" or "pay.cards"'
        )
    if not (isinstance(cls, type) and dataclasses.is_dataclass(cls)):
        raise VukaError(f"{where}: vuka.config.section({name!r}, {cls!r}): the table's type is a @dataclass")
    if name == SERVER:
        raise VukaError(
            f"{where}: [server] is the SDK's "
            "(addr, workers, processes, relay, live_key, replicas, and the engine's settings): "
            "name the app's table something else"
        )
    fields = _fields(cls, where)
    s = Section(name, cls, fields, _defaults(cls), where)
    module = frame.f_globals.get("__name__", "")
    with _lock:
        prev = _sections.get(name)
        if prev is not None and prev.where.rsplit(":", 1)[0] != where.rsplit(":", 1)[0]:
            raise VukaError(
                f"{where}: [{name}] has two owners: vuka.config.section at {prev.where} and here; "
                "declare it once and share the handle"
            )
        _sections[name] = s
    _provide(s, module, frame.f_code.co_filename, frame.f_lineno)
    return s


def _provide(s: Section[Any], module: str, file: str, line: int) -> None:
    """The table as a service: a parameter annotated with its dataclass is injected."""
    from . import _di

    def config_section() -> Any:
        return s.get()

    config_section.__annotations__ = {"return": s.cls}
    config_section.__module__ = module
    config_section.__qualname__ = f"vuka.config.section({s.name!r})"
    config_section.__code__ = config_section.__code__.replace(co_filename=file, co_firstlineno=line)
    _di.provide(config_section)


def _display(filename: str) -> str:
    try:
        return os.path.relpath(filename)
    except ValueError:
        return filename


def sections() -> list[Section[Any]]:
    with _lock:
        return [_sections[n] for n in sorted(_sections)]


# -- the manifest ---------------------------------------------------------------


#: [server]'s fields, declared by the SDK for every app reading config. relay,
#: live_key and replicas are the engine's alone (several engines serving the
#: app, vuka-lang/web#186): the SDK declares them and the engine reads them.
#: So is store (vuka-lang/web#226): where the engine keeps sessions, sign-ins,
#: tokens, the login throttle and cron claims — memory, redis (the relay's)
#: or db (the app's [db]).
_SERVER_FIELDS = {
    "addr": "string",
    "workers": "int",
    "processes": "any",
    "relay": "string",
    "live_key": "string",
    "replicas": "int",
    "store": "string",
}

#: The replicas' settings set by the environment alone still make the engine
#: resolve the config: a deployment may set nothing else.
_REPLICA_ENV = ("SERVER_RELAY", "SERVER_LIVE_KEY", "SERVER_REPLICAS", "SERVER_STORE")

#: [server]'s production settings, the engine's alone (vuka-lang/web#193): the
#: SDK declares them without defaults (unset, the engine's are a Go app's) and
#: the engine reads them, as a Go app's TrustedProxies, Compression,
#: MaxRequestBody and Headers / NoSecurityHeaders.
_SERVER_SETTINGS = {
    "trusted_proxies": "[]string",
    "compression": "any",
    "max_body": "int",
    "headers.enabled": "bool",
    "headers.content_type_options": "string",
    "headers.referrer_policy": "string",
    "headers.frame_options": "string",
    "headers.csp": "string",
    "headers.hsts": "duration",
    "headers.hsts_subdomains": "bool",
    # the health endpoint and the metrics (vuka-lang/web#227)
    "health": "any",
    "metrics": "any",
    # the call timeout and the stuck-process watchdog (vuka-lang/web#241)
    "call_timeout": "duration",
    # the app-wide rate limit (vuka-lang/web#229): the engine admits
    # rate (+ burst) requests of one client per window and refuses the
    # rest with 429
    "ratelimit.rate": "int",
    "ratelimit.burst": "int",
    "ratelimit.per": "duration",
}
_SERVER_FIELDS.update(_SERVER_SETTINGS)


def _settings_in_env() -> bool:
    """Whether the environment sets one of the production settings
    (``SERVER_MAX_BODY``, ``SERVER_HEADERS_CSP``, …): a deployment setting
    nothing else still has the engine resolve ``[server]``."""
    return any(os.environ.get("SERVER_" + k.replace(".", "_").upper()) for k in _SERVER_SETTINGS)


def manifest_part(project: Path | None, *, force: bool = False) -> dict[str, Any]:
    """The manifest's ``config`` and ``config_file`` for an app whose project
    is ``project``: empty for an app reading no config (no ``vuka.toml``, no
    section, no ``--config``), so an engine predating config still takes it."""
    file = project / FILE if project is not None else None
    has_file = file is not None and file.is_file()
    secs = sections()
    settings = _settings_in_env()
    replicas = any(os.environ.get(v) for v in _REPLICA_ENV)
    if not (force or has_file or secs or settings or replicas or _explicit or os.environ.get(EXPLICIT_ENV)):
        return {}
    out: dict[str, Any] = {
        "config": [{"section": SERVER, "fields": dict(_SERVER_FIELDS), "from": "the vuka SDK"}]
        + [s.manifest() for s in secs]
    }
    if has_file:
        assert file is not None
        out["config_file"] = str(file.resolve())
    return out


def files(project: Path | None) -> list[Path]:
    """The files the config is read from that the dev loop watches: the
    project's ``vuka.toml`` (whether or not it exists yet) and the
    ``--config`` / ``VUKA_CONFIG`` file."""
    out = []
    if project is not None:
        out.append((project / FILE).resolve())
    for f in (_explicit, os.environ.get(EXPLICIT_ENV)):
        if f:
            out.append(Path(f).resolve())
    return out


# -- the resolved values ------------------------------------------------------


class _State:
    def __init__(self) -> None:
        self.values: dict[str, Any] | None = None
        self.cache: dict[tuple[str, str], Any] = {}
        self.warned: set[str] = set()


_state = _State()


def apply(values: Mapping[str, Any] | None) -> None:
    """The values a ``ready`` reply carried: what :meth:`Section.get` reads from now on."""
    _state.values = dict(values or {})
    _state.cache = {}


def server() -> dict[str, Any]:
    """The resolved ``[server]`` table (empty before the engine resolved it)."""
    v = (_state.values or {}).get(SERVER)
    return dict(v) if isinstance(v, Mapping) else {}


_MISSING: Any = object()


def _kind_of(default: Any, tp: Any, key: str) -> str:
    if tp is not None:
        return _kind(tp, f"vuka.config.get({key!r}, type={tp!r})")
    if default is None or default is _MISSING:
        return "any"
    if isinstance(default, bool):
        return "bool"
    for t, k in _SCALARS.items():
        if isinstance(default, t):
            return k
    if isinstance(default, (list, tuple)):
        return "[]" + (_kind_of(default[0], None, key) if default else "string")
    if isinstance(default, Mapping):
        return "map[string]" + (_kind_of(next(iter(default.values())), None, key) if default else "string")
    return "any"


def get(key: str, default: Any = None, *, type: Any = None) -> Any:
    """One key, by its dotted name, through the layers: ``PAY_RETRIES``, the
    env files, the ``--config`` file, ``vuka.toml``; ``default`` when none
    sets it. The value converts to ``type`` (else ``default``'s type: ``int``,
    ``float``, ``bool``, ``str``, ``timedelta``, a list or dict of those; no
    default reads the value as written). A value that doesn't convert gives
    ``default``, and its error — where it was set, never the value — is
    printed once.
    """
    if not isinstance(key, str) or not key:
        raise TypeError(f"vuka.config.get: a key is a dotted name, not {key!r}")
    kind = _kind_of(default, type, key)
    hit = _state.cache.get((key, kind), _MISSING)
    if hit is not _MISSING:
        return default if hit is None else hit
    from . import _run

    conn = _run._wait_conn(0 if _state.values is None else 10.0)
    if conn is None:
        raise VukaError(
            f"vuka.config.get({key!r}): the app's config is resolved once vuka.run() has started the engine; "
            "read it in a handler or a provider, not at import"
        )
    try:
        res = conn.call("config", {"key": key, "kind": kind}, timeout=10.0)
    except RemoteError as e:
        if e.code != "bad_value":
            raise VukaError(f"vuka.config.get({key!r}): {e.message}") from None
        if key not in _state.warned:
            _state.warned.add(key)
            print(f"vuka: {e.message}", file=sys.stderr, flush=True)
        _state.cache[(key, kind)] = None
        return default
    value = _from_json(kind, res.get("value")) if isinstance(res, dict) and "value" in res else None
    _state.cache[(key, kind)] = value
    return default if value is None else value
