"""``[db]`` of vuka.toml: the URL and the pool's settings, and the drivers they need."""

from __future__ import annotations

import dataclasses
import importlib.util
import os
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from .. import config as _config
from .._errors import VukaError
from ._url import EXTRAS, DbUrl, parse

#: The table vuka.db reads.
SECTION = "db"


@dataclass
class DbConfig:
    """``[db]``: ``url`` picks the backend by its scheme; the rest tune it."""

    #: ``sqlite:///app.db``, ``postgres://user:pw@host/name``, ``mysql://user:pw@host/name``
    url: str = ""
    #: connections a pool holds at most (PostgreSQL, MySQL; async SQLite)
    pool_size: int = 10
    #: how long a call waits for a free connection before it fails
    pool_timeout: timedelta = timedelta(seconds=30)
    #: SQLite: how long a write waits for another's lock (``PRAGMA busy_timeout``)
    busy_timeout: timedelta = timedelta(seconds=5)
    #: the modules holding the app's ORM models (``vuka.db.tortoise``); empty,
    #: the ORM looks for ``models`` then ``app.models``
    models: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Settings:
    """``[db]`` resolved: the parsed URL and the numbers, in seconds."""

    url: DbUrl
    pool_size: int = 10
    pool_timeout: float = 30.0
    busy_timeout: float = 5.0
    models: tuple[str, ...] = ()


class _State:
    def __init__(self) -> None:
        #: the URL vuka.db.use() gave: the default when no layer sets [db] url
        self.default: str | None = None
        #: the app's folder (where vuka.toml is), once the app loads
        self.project: Path | None = None


state = _State()

# the engine resolves [db] with use()'s URL as the url's default, as
# settings() does: its reads (vuka.query) open the database the app's
# handlers open
_config._defaults_from(SECTION, lambda: {"url": state.default} if state.default else {})


def use(url: str) -> None:
    """Declare the app's database, with ``url`` as its default.

    The app's ``vuka.Db`` and ``vuka.AsyncDb`` then inject. ``[db] url`` of
    vuka.toml (or ``DB_URL``, or any layer the settings read) overrides it,
    so ``vuka.db.use("sqlite:///dev.db")`` is a development default that a
    deployment's environment replaces. Call it at module level, before
    ``vuka.run()``.
    """
    parse(url, state.project)  # a malformed URL fails here, where it is written
    state.default = url
    from ._providers import declare

    declare()


def _section() -> Any:
    for s in _config.sections():
        if s.name == SECTION:
            return s
    return None


def settings() -> Settings:
    """``[db]`` as the app resolves it.

    Under ``vuka.run()`` (and ``vuka.testing``) the engine resolved it: the
    six layers of every setting. Without the engine (a script, Alembic's
    ``env.py``) it is read here: ``DB_URL`` and the other ``DB_*``
    variables, the ``--config`` / ``VUKA_CONFIG`` file, the project's
    ``vuka.toml``. Either way ``vuka.db.use(url)`` is the URL's default.
    """
    s = _section()
    if s is not None and _config._state.values is not None:
        cfg = s.get()
    else:
        cfg = standalone()
    url = cfg.url or state.default or ""
    return Settings(
        url=parse(url, state.project),
        pool_size=max(1, int(cfg.pool_size)),
        pool_timeout=_seconds(cfg.pool_timeout),
        busy_timeout=_seconds(cfg.busy_timeout),
        models=_modules(cfg.models),
    )


def _modules(v: Any) -> tuple[str, ...]:
    if isinstance(v, str):  # DB_MODELS: comma-separated
        v = v.split(",")
    return tuple(s for s in (str(m).strip() for m in v) if s)


def _seconds(v: Any) -> float:
    return v.total_seconds() if isinstance(v, timedelta) else float(v)


def project() -> Path:
    """The app's folder: the one it loaded from, else the running script's, else the working directory."""
    if state.project is not None:
        return state.project
    main = getattr(sys.modules.get("__main__"), "__file__", None)
    if main and Path(main).name not in ("alembic", "pytest", "__main__.py"):
        return Path(main).resolve().parent
    return Path.cwd()


def _files(where: Path) -> list[Path]:
    out = [p for p in (_config.explicit_file(), os.environ.get(_config.EXPLICIT_ENV)) if p]
    return [Path(p) for p in out] + [where / _config.FILE]


def _table(file: Path) -> dict[str, Any] | None:
    try:
        with open(file, "rb") as f:
            doc = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    t = doc.get(SECTION)
    return t if isinstance(t, dict) else None


def standalone(where: Path | None = None) -> DbConfig:
    """``[db]`` read without the engine: each key from ``DB_<KEY>``, else the
    first file setting it (the ``--config`` file, then vuka.toml), else its default."""
    where = where or project()
    tables = [t for t in (_table(f) for f in _files(where)) if t is not None]
    kw: dict[str, Any] = {}
    for f in dataclasses.fields(DbConfig):
        env = os.environ.get(f"{SECTION}_{f.name}".upper())
        v: Any = env
        if v is None:
            v = next((t[f.name] for t in tables if f.name in t), None)
        if v is None:
            continue
        if f.name in ("pool_timeout", "busy_timeout"):
            v = _duration(v, f.name)
        elif f.name == "pool_size":
            v = int(v)
        kw[f.name] = v
    return DbConfig(**kw)


def _duration(v: Any, name: str) -> timedelta:
    if isinstance(v, (int, float)):
        return timedelta(seconds=v)
    s = str(v).strip()
    units = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}
    for u in sorted(units, key=len, reverse=True):
        if s.endswith(u):
            try:
                return timedelta(seconds=float(s[: -len(u)]) * units[u])
            except ValueError:
                break
    raise VukaError(f'vuka.db: [db] {name} = {v!r} isn\'t a duration (like "5s" or "250ms")')


def declared_in(project_dir: Path) -> bool:
    """Whether the app's settings files name a database: a ``[db]`` table in
    its vuka.toml or ``--config`` file. (``DB_URL`` alone doesn't: an app may
    read it for code of its own.)"""
    return any(_table(f) is not None for f in _files(project_dir))


def require(url: DbUrl, *, asynchronous: bool) -> None:
    """Fail with the extra to install when ``url``'s driver isn't."""
    extra, sync, aio = EXTRAS[url.backend]
    if url.backend == "sqlite" and not asynchronous:
        return
    for mod in aio if asynchronous else sync:
        if importlib.util.find_spec(mod) is None:
            what = "async " if asynchronous else ""
            raise VukaError(
                f"vuka.db: {url.redacted()} needs the {what}{url.backend} driver ({mod}), which isn't installed: "
                f"pip install 'vuka[{extra}]'"
            )


def available(url: DbUrl) -> bool:
    """Whether any of ``url``'s drivers, sync or async, is installed."""
    _, sync, aio = EXTRAS[url.backend]
    return all(importlib.util.find_spec(m) is not None for m in sync) or all(
        importlib.util.find_spec(m) is not None for m in aio
    )
