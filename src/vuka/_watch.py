"""The dev loop's watcher: what changed on disk, and what to rebuild for it.

Stdlib only: the watcher polls each watched file's modification time and
size every :data:`INTERVAL` seconds, and reports a batch of changes once the
files have been calm for :data:`QUIET` seconds (an editor's save is often
several writes). The watched files are the app's pages and the project
modules it has imported, listed afresh on every poll.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ._pages import SUFFIX, discover

#: Seconds between two looks at the watched files.
INTERVAL = 0.25
#: Seconds a change waits for the files to be calm before it is reported.
QUIET = 0.1

#: A file's (modification time in ns, size); None when it doesn't exist.
Stamp = tuple[int, int]


def stamp(path: Path) -> Stamp | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


@dataclass(frozen=True)
class Changes:
    """Files that appeared, disappeared or changed between two looks."""

    added: frozenset[Path] = frozenset()
    removed: frozenset[Path] = frozenset()
    modified: frozenset[Path] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.modified)

    def __or__(self, other: Changes) -> Changes:
        return Changes(self.added | other.added, self.removed | other.removed, self.modified | other.modified)


def diff(old: dict[Path, Stamp], new: dict[Path, Stamp], gone: Callable[[Path], bool]) -> Changes:
    """What changed from ``old`` to ``new``.

    A path in ``old`` but not in ``new`` is *removed* only when ``gone``
    says the file no longer exists: a module the app stopped importing drops
    out of the watched set without being a change.
    """
    added = frozenset(p for p in new if p not in old)
    removed = frozenset(p for p in old if p not in new and gone(p))
    modified = frozenset(p for p in new if p in old and new[p] != old[p])
    return Changes(added, removed, modified)


class Watcher:
    """Polls ``files()`` and reports calm batches of changes.

    ``clock`` and ``stat`` are injectable, so tests drive it with a fake
    clock and a fake file system.
    """

    def __init__(
        self,
        files: Callable[[], Iterable[Path]],
        *,
        clock: Callable[[], float] = time.monotonic,
        stat: Callable[[Path], Stamp | None] = stamp,
        quiet: float = QUIET,
    ):
        self.files = files
        self.clock = clock
        self.stat = stat
        self.quiet = quiet
        self.snapshot = self._scan()
        self._pending = Changes()
        self._last = 0.0

    def _scan(self) -> dict[Path, Stamp]:
        out: dict[Path, Stamp] = {}
        for p in self.files():
            s = self.stat(p)
            if s is not None:
                out[p] = s
        return out

    def poll(self) -> Changes | None:
        """One look: the batch of changes once they are calm, else None."""
        new = self._scan()
        ch = diff(self.snapshot, new, lambda p: self.stat(p) is None)
        self.snapshot = new
        now = self.clock()
        if ch:
            self._pending = self._pending | ch
            self._last = now
        if self._pending and now - self._last >= self.quiet:
            out, self._pending = self._pending, Changes()
            return out
        return None


# -- what the app watches -------------------------------------------------


def project_modules(app_dir: Path) -> dict[str, Path]:
    """The imported modules whose file is in the app's folder, by name.

    The script itself (``__main__``) is one; the pages' header modules
    (``vuka_pages.*``, watched as pages), the SDK, and anything installed
    (a ``site-packages`` or a hidden folder such as ``.venv``) are not.
    """
    app_dir = app_dir.resolve()
    out: dict[str, Path] = {}
    for name, mod in list(sys.modules.items()):
        if name == "vuka" or name.startswith(("vuka.", "vuka_pages", "vuka_components")):
            continue
        f = getattr(mod, "__file__", None)
        if not isinstance(f, str) or not f.endswith(".py"):
            continue
        try:
            p = Path(f).resolve()
            rel = p.relative_to(app_dir)
        except (OSError, ValueError):
            continue
        if any(part == "site-packages" or part.startswith(".") for part in rel.parts):
            continue
        out[name] = p
    return out


def watched(pages_dir: Path, app_dir: Path, extra: Iterable[Path] = ()) -> list[Path]:
    """The files the dev loop watches: every page, every layout, every
    error page, template component, every project module, and ``extra``
    (the stylesheet's and the islands' inputs)."""
    pages = [p.resolve() for p in discover(pages_dir)] if pages_dir.is_dir() else []
    ldir = pages_dir.parent / "layouts"
    layouts = [p.resolve() for p in discover(ldir)] if ldir.is_dir() else []
    edir = pages_dir.parent / "errors"
    errors = [p.resolve() for p in discover(edir)] if edir.is_dir() else []
    cdir = pages_dir.parent / "components"
    components = [p.resolve() for p in discover(cdir)] if cdir.is_dir() else []
    components += [p.resolve() for p in cdir.rglob("*.py")] if cdir.is_dir() else []  # a class beside its markup
    return (
        pages
        + layouts
        + errors
        + components
        + list(project_modules(app_dir).values())
        + [Path(p).resolve() for p in extra]
    )


# -- what to rebuild ----------------------------------------------------


@dataclass
class Plan:
    """What a batch of changes asks for.

    ``kind`` is ``"pages"`` (recompile the changed pages, rebuild the
    manifest), ``"modules"`` (re-import the project's modules and reload
    every page), ``"restart"`` (the script itself changed: start the
    process again), ``"css"`` (only the stylesheet's files changed:
    build it again, the app as it is) or ``"islands"`` (only the islands'
    files changed: build them again, the pages checked against them anew).
    ``pages`` are the page files to recompile; ``files`` every changed
    file, for the console; ``islands`` says an island's file is among them,
    so the islands build again with whatever the plan rebuilds.
    """

    kind: str
    pages: frozenset[Path] = field(default_factory=frozenset)
    files: list[Path] = field(default_factory=list)
    islands: bool = False
    #: the app's settings files changed (``vuka.toml``, the --config file):
    #: the engine restarts to resolve them again, whatever the rebuild
    config: bool = False


def plan(
    changes: Changes,
    *,
    pages_dir: Path,
    main_file: Path | None,
    css: Collection[Path] = (),
    islands: Collection[Path] = (),
    islands_dir: Path | None = None,
    config: Collection[Path] = (),
) -> Plan | None:
    """The rebuild a batch of changes needs, or None for none.

    A page added, removed or edited is a page rebuild. A project module
    edited or deleted is a module rebuild; one merely appearing in the
    watched set (newly imported) is not a change. The script is a restart.
    A batch changing only the stylesheet's files (``css``) is a css build;
    one changing only the islands' (``islands``, or any file under
    ``islands_dir``, which catches a deleted one) an islands build.
    A settings file changing (``config``: ``vuka.toml``, the ``--config``
    file) marks the plan ``config``; alone, it is a ``"config"`` plan.
    """
    settings = frozenset(Path(p).resolve() for p in config)
    touched = sorted(p for p in changes.added | changes.removed | changes.modified if p in settings)
    if touched:
        rest = Changes(changes.added - settings, changes.removed - settings, changes.modified - settings)
        p = (
            plan(rest, pages_dir=pages_dir, main_file=main_file, css=css, islands=islands, islands_dir=islands_dir)
            if rest
            else None
        )
        if p is None:
            return Plan("config", files=touched, config=True)
        p.files = sorted(p.files + touched)
        p.config = True
        return p
    isl = frozenset(Path(p).resolve() for p in islands)
    root = Path(islands_dir).resolve() if islands_dir is not None else None

    def is_island(p: Path) -> bool:
        return p in isl or root is not None and p.is_relative_to(root)

    touched = sorted(p for p in changes.added | changes.removed | changes.modified if is_island(p))
    if touched:
        rest = Changes(
            frozenset(p for p in changes.added if not is_island(p)),
            frozenset(p for p in changes.removed if not is_island(p)),
            frozenset(p for p in changes.modified if not is_island(p)),
        )
        p = plan(rest, pages_dir=pages_dir, main_file=main_file, css=css) if rest else None
        if p is None:
            return Plan("islands", files=touched, islands=True)
        p.files = sorted(p.files + touched)
        p.islands = True
        return p
    styles = frozenset(Path(p).resolve() for p in css)
    sheets = sorted(p for p in changes.added | changes.removed | changes.modified if p in styles)
    if sheets:
        rest = Changes(changes.added - styles, changes.removed - styles, changes.modified - styles)
        p = plan(rest, pages_dir=pages_dir, main_file=main_file) if rest else None
        if p is None:
            return Plan("css", files=sheets)
        p.files = sorted(p.files + sheets)
        return p
    pages_dir = pages_dir.resolve()
    layouts_dir = pages_dir.parent / "layouts"
    errors_dir = pages_dir.parent / "errors"
    components_dir = pages_dir.parent / "components"

    def is_page(p: Path) -> bool:
        # a layout, an error page or a template component rebuilds as a page
        # does: they compile again with the pages it rebuilds (a component's
        # callers too)
        return (p.name.endswith(SUFFIX) and any(
            p.is_relative_to(d) for d in (pages_dir, layouts_dir, errors_dir, components_dir)
        )) or (p.name.endswith(".py") and p.is_relative_to(components_dir))

    pages = frozenset(p for p in changes.added | changes.removed | changes.modified if is_page(p))
    modules = sorted(p for p in changes.removed | changes.modified if not is_page(p))
    files = sorted(pages) + modules
    if main_file is not None and main_file.resolve() in modules:
        return Plan("restart", pages, files)
    if modules:
        return Plan("modules", pages, files)
    if pages:
        return Plan("pages", pages, files)
    return None
