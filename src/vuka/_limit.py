"""Rate limits: how many requests of one client the engine admits (vuka-lang/web#229).

A page, an endpoint, an API prefix or a raw prefix may declare a
``limit=`` — the engine then admits ``rate`` (plus ``burst``) requests of
one client in each window of ``per`` and refuses the rest with 429 and
``Retry-After`` before the app's code runs, as it checks a gate::

    @vuka.live("/reports", limit=vuka.Limit(10, per="1m"))
    class Reports: ...

    @vuka.get("/export", limit=vuka.Limit(5, per="1m", burst=2))
    def export(): ...

    vuka.api("/api/", limit=vuka.Limit(600, per="1m"))   # one budget for the prefix

An app-wide default lives in ``vuka.toml`` under ``[server.ratelimit]``
(``rate``, ``burst``, ``per``) or the engine's ``--ratelimit`` flag; a
declared limit overrides it for its route or prefix.

Counters live on the engine's store (``[server] store``), so on a shared
store (``redis``, ``db``) every engine of the app counts together. A
window keyed by the signed-in user, the client address when nobody is
(``key="user"``, the default), or the client address always (``key="ip"``).
A page's limit with ``events=True`` counts the page's live events against
the same budget as its renders.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Any

from ._errors import VukaError

#: The keys a limit may be counted by.
KEYS = ("user", "ip")


@dataclass(frozen=True)
class Limit:
    """A rate limit (the manifest's ``limit``).

    ``rate`` is how many requests a window admits (at least 1); ``per`` the
    window, a number of seconds or a :class:`datetime.timedelta` (1s to 1h,
    1 minute when omitted); ``burst`` extra requests a single window
    tolerates above ``rate`` (0 by default); ``key`` who a counter counts —
    ``"user"`` the signed-in user (the client address when nobody is) or
    ``"ip"`` the client address always; ``events`` (a page's limit only)
    counts the page's live events with its renders.
    """

    rate: int
    per: float | datetime.timedelta | None = None
    burst: int = 0
    key: str = "user"
    events: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.rate, int) or isinstance(self.rate, bool) or self.rate < 1:
            raise VukaError(f"vuka.Limit: rate {self.rate!r}; a limit admits at least 1 request per window")
        if not isinstance(self.burst, int) or isinstance(self.burst, bool) or self.burst < 0:
            raise VukaError(f"vuka.Limit: burst {self.burst!r}; extra requests a window admits, 0 or more")
        if self.key not in KEYS:
            raise VukaError(f"vuka.Limit: key {self.key!r}; a counter counts the signed-in user (\"user\") or the client address (\"ip\")")
        if self.per is not None:
            s = self._seconds()
            if s < 1 or s > 3600:
                raise VukaError(f"vuka.Limit: per {self.per!r}; a window is 1s to 1h")

    def _seconds(self) -> float:
        if isinstance(self.per, datetime.timedelta):
            return self.per.total_seconds()
        if isinstance(self.per, (int, float)) and not isinstance(self.per, bool):
            return float(self.per)
        raise VukaError(f"vuka.Limit: per {self.per!r}; a number of seconds or a datetime.timedelta")

    def manifest(self, *, page: bool = False) -> dict[str, Any]:
        """The limit as the manifest carries it (``limit``)."""
        if self.events and not page:
            raise VukaError("vuka.Limit: events= is a page's limit; an endpoint or prefix has no events")
        out: dict[str, Any] = {"rate": self.rate}
        if self.per is not None:
            out["per"] = _duration(self._seconds())
        if self.burst:
            out["burst"] = self.burst
        if self.key != "user":
            out["key"] = self.key
        if self.events:
            out["events"] = True
        return out


def check(limit: Any, where: str, *, page: bool = False) -> dict[str, Any] | None:
    """A ``limit=`` argument as its manifest entry: a :class:`Limit` or None."""
    if limit is None:
        return None
    if not isinstance(limit, Limit):
        raise VukaError(f"{where}: limit={limit!r}: a vuka.Limit")
    try:
        return limit.manifest(page=page)
    except VukaError as e:
        raise VukaError(f"{where}: {e}") from None


def _duration(seconds: float) -> str:
    """Seconds as a Go duration the engine parses (``"90s"``, ``"1.5s"``)."""
    if seconds == int(seconds):
        return f"{int(seconds)}s"
    return f"{seconds}s"
