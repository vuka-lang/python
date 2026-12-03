"""Alembic migrations against the app's ``[db]``.

vuka doesn't vendor Alembic (``pip install alembic``, which brings
SQLAlchemy): this module gives Alembic's ``env.py`` the database the app
resolves, so the URL lives in one place, vuka.toml (``DB_URL`` overriding
it), never in ``alembic.ini``::

    # migrations/env.py
    from alembic import context

    import vuka.db.alembic

    vuka.db.alembic.configure(context.config)
    # … the rest of Alembic's generated env.py, unchanged

Without the engine the settings are read here: ``DB_URL`` (and the other
``DB_*`` variables), the ``--config`` / ``VUKA_CONFIG`` file, then the
``vuka.toml`` of the project (the working directory Alembic runs in).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._settings import Settings, settings, state

__all__ = ["configure", "url"]


def _resolved(project: str | Path | None) -> Settings:
    if project is not None:
        state.project = Path(project).resolve()
    return settings()


def url(*, project: str | Path | None = None, asynchronous: bool = False) -> str:
    """The app's database as a SQLAlchemy URL (``postgresql+psycopg://…``,
    ``mysql+pymysql://…?charset=utf8mb4``, ``sqlite+pysqlite:///…``);
    ``asynchronous`` names the async drivers (for an async ``env.py``)."""
    return _resolved(project).url.sqlalchemy(asynchronous=asynchronous)


def configure(config: Any, *, project: str | Path | None = None, asynchronous: bool = False) -> str:
    """Set ``sqlalchemy.url`` on Alembic's ``context.config`` to the app's
    database; the URL (``%`` escaped for Alembic's config parser)."""
    u = url(project=project, asynchronous=asynchronous)
    config.set_main_option("sqlalchemy.url", u.replace("%", "%%"))
    return u
