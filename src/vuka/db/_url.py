"""A database URL, parsed: which backend, and what its driver connects with."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from .._errors import VukaError, did_you_mean

#: The schemes each backend answers to; a ``+driver`` suffix is accepted and ignored.
SCHEMES = {
    "sqlite": "sqlite",
    "postgres": "postgres",
    "postgresql": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
}

#: The extra that installs a backend's drivers, and the modules it brings: (sync, async).
EXTRAS = {
    "sqlite": ("sqlite", ("sqlite3",), ("aiosqlite",)),
    "postgres": ("postgres", ("psycopg", "psycopg_pool"), ("psycopg", "psycopg_pool")),
    "mysql": ("mysql", ("pymysql",), ("aiomysql",)),
}

#: The query parameters a MySQL URL may carry, passed to the driver.
_MYSQL_QUERY = {"unix_socket", "connect_timeout", "ssl_ca", "ssl_cert", "ssl_key", "charset"}

MEMORY = ":memory:"


@dataclass(frozen=True)
class DbUrl:
    """A parsed database URL. ``backend`` is ``"sqlite"``, ``"postgres"`` or ``"mysql"``."""

    raw: str
    backend: str
    #: SQLite: the file's absolute path, or ``":memory:"``
    path: str = ""
    host: str = ""
    port: int | None = None
    user: str = ""
    password: str = field(default="", repr=False)
    database: str = ""
    query: dict[str, str] = field(default_factory=dict)

    @property
    def memory(self) -> bool:
        return self.backend == "sqlite" and self.path == MEMORY

    def redacted(self) -> str:
        """The URL with its password hidden: what errors show."""
        if not self.password:
            return self.raw
        return self.raw.replace(":" + quote(self.password, safe="") + "@", ":***@").replace(
            ":" + self.password + "@", ":***@"
        )

    def psycopg(self) -> str:
        """The conninfo psycopg connects with."""
        return "postgresql://" + self.raw.split("://", 1)[1]

    def pymysql(self) -> dict[str, Any]:
        """PyMySQL's (and aiomysql's) connect arguments: utf8mb4, always."""
        kw: dict[str, Any] = {"host": self.host or "localhost", "port": self.port or 3306, "charset": "utf8mb4"}
        if self.user:
            kw["user"] = self.user
        if self.password:
            kw["password"] = self.password
        if self.database:
            kw["database"] = self.database
        q = dict(self.query)
        q.pop("charset", None)
        if "unix_socket" in q:
            kw["unix_socket"] = q.pop("unix_socket")
        if "connect_timeout" in q:
            kw["connect_timeout"] = int(q.pop("connect_timeout"))
        ssl = {k[4:]: v for k, v in q.items() if k.startswith("ssl_")}
        if ssl:
            kw["ssl"] = ssl
        return kw

    def tortoise(self) -> str:
        """The URL Tortoise ORM (and Aerich) connect with, on the backends
        vuka's extras install (aiosqlite, psycopg, aiomysql)."""
        if self.backend == "sqlite":
            return "sqlite://:memory:" if self.memory else f"sqlite://{self.path}"
        _, rest = self.raw.split("://", 1)
        if self.backend == "postgres":
            return "psycopg://" + rest
        base, _, query = rest.partition("?")
        params = [(k, v) for k, v in parse_qsl(query) if k != "charset"] + [("charset", "utf8mb4")]
        return f"mysql://{base}?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in params)

    def sqlalchemy(self, *, asynchronous: bool = False) -> str:
        """The URL SQLAlchemy (and Alembic) connect with, naming the driver vuka's extras install."""
        if self.backend == "sqlite":
            driver = "sqlite+aiosqlite" if asynchronous else "sqlite+pysqlite"
            return f"{driver}://" if self.memory else f"{driver}:///{self.path}"
        _, rest = self.raw.split("://", 1)
        if self.backend == "postgres":
            return "postgresql+psycopg://" + rest
        base, _, query = rest.partition("?")
        params = [(k, v) for k, v in parse_qsl(query) if k != "charset"] + [("charset", "utf8mb4")]
        driver = "mysql+aiomysql" if asynchronous else "mysql+pymysql"
        return f"{driver}://{base}?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in params)


def parse(url: str, base: Path | str | None = None) -> DbUrl:
    """Parse ``url``; a relative SQLite path resolves against ``base`` (the
    app's folder, else the working directory)."""
    if not isinstance(url, str) or not url.strip():
        raise VukaError("vuka.db: no database URL: set [db] url in vuka.toml (or DB_URL), or call vuka.db.use(url)")
    url = url.strip()
    scheme, sep, rest = url.partition(":")
    name = scheme.split("+", 1)[0].lower()
    backend = SCHEMES.get(name)
    if not sep or backend is None:
        raise VukaError(
            f"vuka.db: {url.split('@')[-1]!r} isn't a database URL vuka knows: it starts sqlite://, postgres:// "
            f"or mysql://{did_you_mean(name, SCHEMES)}"
        )
    if backend == "sqlite":
        return DbUrl(url, "sqlite", path=_sqlite_path(url, rest, base))
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    try:
        port = parts.port
    except ValueError:
        raise VukaError(f"vuka.db: {url!r}: the port isn't a number") from None
    out = DbUrl(
        url,
        backend,
        host=parts.hostname or "",
        port=port,
        user=unquote(parts.username or ""),
        password=unquote(parts.password or ""),
        database=unquote(parts.path.lstrip("/")),
        query=query,
    )
    if backend == "mysql":
        unknown = set(query) - _MYSQL_QUERY
        if unknown:
            k = min(unknown)
            raise VukaError(
                f"vuka.db: {out.redacted()}: ?{k}= isn't a MySQL setting vuka passes on "
                f"({', '.join(sorted(_MYSQL_QUERY))}){did_you_mean(k, _MYSQL_QUERY)}"
            )
        if query.get("charset", "utf8mb4").lower() != "utf8mb4":
            raise VukaError(f"vuka.db: {out.redacted()}: the connection's charset is utf8mb4, always")
    return out


def _sqlite_path(url: str, rest: str, base: Path | str | None) -> str:
    rest, _, query = rest.partition("?")
    if query:
        raise VukaError(f"vuka.db: {url!r}: a SQLite URL takes no ?settings ([db] busy_timeout sets the wait)")
    rest = rest.removeprefix("//")
    if rest in ("", MEMORY, "/" + MEMORY):
        return MEMORY
    if rest.startswith("/"):  # sqlite:///relative.db, sqlite:////abs/path.db
        path = Path(rest[1:])
    else:
        path = Path(rest)
    path = Path(os.path.expanduser(str(path)))
    if not path.is_absolute():
        path = Path(base or os.getcwd()) / path
    return str(path)
