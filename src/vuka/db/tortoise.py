"""Tortoise ORM over the app's ``[db]``: ``pip install 'vuka[tortoise]'``.

The default ORM: importing this module (once, anywhere in the app) declares
the database and starts Tortoise over the same ``[db]``::

    import vuka.db.tortoise

The model modules are found on their own — ``models``, else ``app.models``,
whichever imports. Models elsewhere are named in vuka.toml::

    [db]
    models = ["notes.models", "shop.models"]

or in code with ``vuka.db.tortoise.models("notes.models")``. A
:func:`models` call wins over the ``[db] models`` key, which wins over the
default discovery.

A handler then uses the models directly (Tortoise is asyncio-only, so
handlers that touch models are ``async def``)::

    from app.models import Note

    @vuka.live("/notes")
    class Notes(vuka.Live):
        async def mount(self):
            self.notes = [n.text for n in await Note.all().order_by("id")]

- :class:`Orm` — an eager singleton: ``Tortoise.init(...)`` at startup, the
  URL derived from ``[db]`` (``pool_size`` and ``busy_timeout`` applied),
  ``Tortoise.close_connections()`` at shutdown;
- :class:`Atomic` — ``scope="call"``: a handler taking it runs inside
  ``in_transaction()``, committed when the call returns and rolled back when
  it raises, like ``vuka.AsyncDb``. **Without it each query commits on its
  own** — Tortoise's connections autocommit, so the per-call transaction is
  the parameter's to ask for, not something vuka can impose on model calls
  it never sees.

Tortoise's drivers are the extras vuka already has: ``vuka[sqlite]``
(aiosqlite), ``vuka[postgres]`` (psycopg), ``vuka[mysql]`` (aiomysql).
``sqlite://:memory:`` is private to Tortoise's own connection — a memory
database is per connection, so ``vuka.Db`` and the engine's reads would see
another one; use a file. Under ``vuka.testing.db_rollback`` an ``Atomic``
call fails with a pointer to ``vuka.testing.db_truncate`` (an async
connection can't join the sync test transaction).

Migrations are Aerich's (:func:`config` hands it the app's ``[db]``).
"""

from __future__ import annotations

import importlib.util
import inspect
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from .._errors import VukaError

if importlib.util.find_spec("tortoise") is None:
    raise VukaError("vuka.db.tortoise needs Tortoise ORM, which isn't installed: pip install 'vuka[tortoise]'")

from tortoise import Tortoise
from tortoise.transactions import in_transaction

from .. import _di
from . import _testing
from ._settings import Settings, require, settings, state

__all__ = ["Atomic", "Orm", "config", "models", "register", "url"]

#: The model modules Tortoise loads, as :func:`models` declared them.
_models: list[str] = []


def models(*modules: str) -> None:
    """Name the modules holding the app's Tortoise models.

    Optional: unset, the ``[db] models`` key of vuka.toml names them, and
    without that key the conventional ``models`` (else ``app.models``)
    module is found on its own. Call it at module level, next to the
    import, before ``vuka.run()``::

        import vuka.db.tortoise

        vuka.db.tortoise.models("app.models")

    Calls add up; a module named twice is loaded once. Any call replaces
    the ``[db] models`` key and the discovery entirely.
    """
    for m in modules:
        if not isinstance(m, str) or not m:
            raise VukaError('vuka.db.tortoise.models: a model module is its import path, like "app.models"')
        if m not in _models:
            _models.append(m)


def _resolved(project: str | Path | None) -> Settings:
    if project is not None:
        state.project = Path(project).resolve()
    return settings()


def url(*, project: str | Path | None = None) -> str:
    """The app's database as a Tortoise ``db_url`` (``psycopg://…``,
    ``mysql://…?charset=utf8mb4``, ``sqlite://…``), with ``[db]``'s
    ``pool_size`` (``maxsize``) and ``busy_timeout`` (a SQLite pragma)
    applied. Read like :mod:`vuka.db.alembic`'s: under the app the resolved
    settings, without it ``DB_URL`` and the files; ``project`` names another
    folder."""
    s = _resolved(project)
    u = s.url.tortoise()
    sep = "&" if "?" in u else "?"
    if s.url.backend == "sqlite":
        if not s.url.memory:
            u += f"{sep}busy_timeout={int(s.busy_timeout * 1000)}"
    else:
        u += f"{sep}minsize=1&maxsize={s.pool_size}"
    return u


def config(
    *, project: str | Path | None = None, models: Sequence[str] | None = None, aerich: bool = False
) -> dict[str, Any]:
    """The dict ``Tortoise.init(config=…)`` takes, over the app's ``[db]``:
    the URL from :func:`url`, the model modules as the app resolves them
    (the ``models`` argument, else :func:`models` calls, the ``[db] models``
    key, or the discovered ``models`` / ``app.models``). ``aerich=True``
    adds Aerich's own models — the ``TORTOISE_ORM`` an ``aerich`` command
    reads::

        # settings.py — aerich init -t settings.TORTOISE_ORM
        import vuka.db.tortoise

        TORTOISE_ORM = vuka.db.tortoise.config(aerich=True)
    """
    u = url(project=project)  # resolves the settings models() and _modules read
    mods = list(models) if models is not None else _modules()
    if not mods:
        raise VukaError(
            "vuka.db.tortoise: no model modules: put the models in models.py (or app/models.py) beside the app, "
            'name them in vuka.toml ([db] models = ["app.models"]), '
            'or call vuka.db.tortoise.models("app.models") before vuka.run()'
        )
    if aerich and "aerich.models" not in mods:
        mods.append("aerich.models")
    return {
        "connections": {"default": u},
        "apps": {"models": {"models": mods, "default_connection": "default"}},
    }


def _modules() -> list[str]:
    """The model modules, by precedence: :func:`models` calls, the
    ``[db] models`` key, then the conventional names that import."""
    if _models:
        return list(_models)
    declared = settings().models
    if declared:
        return list(declared)
    return next(([m] for m in ("models", "app.models") if _importable(m)), [])


def _importable(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


class Orm:
    """Tortoise started over ``[db]``: an eager singleton, initialized when
    the app starts and closed at shutdown. ``config`` is the dict it was
    initialized with. Handlers rarely take it — the models are the API —
    but startup code can (``await Tortoise.generate_schemas()`` in an eager
    provider, say, while the app has no migrations)."""

    def __init__(self, config: dict[str, Any]):
        self.config = config


class Atomic:
    """One call's transaction: a handler taking it runs its model queries
    inside ``in_transaction()`` — committed when the call returns, rolled
    back when it raises. ``connection`` is the transaction's client, for
    ``execute_query`` and friends."""

    def __init__(self, connection: Any):
        self.connection = connection


async def _orm() -> AsyncIterator[Orm]:
    s = settings()
    require(s.url, asynchronous=True)
    cfg = config()
    kw: dict[str, Any] = {}
    if "_enable_global_fallback" in inspect.signature(Tortoise.init).parameters:
        # Tortoise ≥ 0.25 scopes its state to a context; the fallback is its
        # own cross-task mechanism, so models resolve connections from any
        # call's task (older versions hold global state and need nothing).
        kw["_enable_global_fallback"] = True
    await Tortoise.init(config=cfg, **kw)
    try:
        yield Orm(cfg)
    finally:
        await Tortoise.close_connections()


async def _atomic(orm: Orm) -> AsyncIterator[Atomic]:
    if _testing.active is not None:
        raise VukaError(
            "vuka.testing.db_rollback covers vuka.db.Db, not Tortoise's connections (an async driver's "
            "connection can't join its transaction): empty the tables between tests with vuka.testing.db_truncate()"
        )
    async with in_transaction() as tx:
        yield Atomic(tx)


def _named(func: Any, qualname: str) -> Any:
    func.__qualname__ = qualname
    return func


def register() -> None:
    """Add the Tortoise providers (importing the module does)."""
    _di.provide(eager=True)(_named(_orm, "vuka.db.tortoise.Orm"))
    _di.provide(scope="call")(_named(_atomic, "vuka.db.tortoise.Atomic"))


def _declare() -> None:
    from ._providers import declare

    declare()  # registers this module's providers too


_declare()
