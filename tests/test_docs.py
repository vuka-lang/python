"""The site's code samples are code a reader copies: every one is checked.

Each fenced block of ``docs/**/*.md`` is checked by its language:

``python``
    compiled (``compile()``), its errors at the Markdown file's line.
``vuka-html``
    a page, layout, component or error page file. Its ``<script
    lang="python">`` header, when it has one, is compiled the same way.
``toml``
    parsed with ``tomllib``.

Samples also build. When the ``vuka`` compiler is installed (found as
``vuka.run()`` finds it), the samples are put together into apps and each
app runs ``python app.py build``, the production build, which runs every
header and compiles every markup against its class — an event with no
method or a field the class doesn't have fails it:

- A sample whose first line names its file — ``<!-- pages/index.vuka.html
  -->``, ``<!-- components/card.vuka.html -->``, ``# store.py`` — is that
  file of the Markdown page's app; the page's named samples are one app
  (``app.py`` is ``import vuka; vuka.run()`` unless a sample names it).
  ``<!-- docs:app NAME -->`` before a sample puts it in another app of
  the page.
- A ``vuka-html`` sample with a header and no file name is a page of its
  own, built alone as ``pages/index.vuka.html``.

The marks a page's Markdown may hold, each on its own line:

``<!-- docs:context`` … ``-->``
    Python every built sample of the page sees without showing it: the
    services, dataclasses and providers a sample names (``from
    _docs_context import *`` is added to each module and header, keeping
    their lines; ``vuka`` is imported for it).
``<!-- docs:nobuild -->`` before a sample
    checked by its language, never built (a fragment of a class, a sample
    needing what an app can't hold in one folder).
``<!-- docs:skip reason -->`` before a sample
    not checked at all; the reason is required. Keep these rare.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"

FENCE = re.compile(r"^(\s*)```([\w-]*)")
MARK = re.compile(r"^<!--\s*docs:(skip|nobuild|app)\b\s*(.*?)\s*-->\s*$")
CONTEXT_OPEN = "<!-- docs:context"
SCRIPT_OPEN = re.compile(r'^\s*<script\b[^>]*\blang="python"[^>]*>\s*$')
SCRIPT_CLOSE = re.compile(r"^\s*</script>\s*$")
HTML_NAME = re.compile(r"^<!--\s*([\w./-]+\.vuka\.html)\s*-->\s*$")
PY_NAME = re.compile(r"^#\s*([\w./-]+\.py)\s*$")
CONTEXT_IMPORT = "from _docs_context import *  # noqa: F403"


@dataclass
class Sample:
    page: str  # guide/pages.md
    line: int  # of the first line of code
    lang: str
    code: str
    skip: str | None = None
    nobuild: bool = False
    app: str = ""

    @property
    def where(self) -> str:
        return f"docs/{self.page}:{self.line}"

    @property
    def lines(self) -> list[str]:
        return self.code.split("\n")

    def file_name(self) -> str | None:
        first = self.lines[0] if self.code else ""
        m = (HTML_NAME if self.lang == "vuka-html" else PY_NAME).match(first)
        return m.group(1) if m else None

    def header(self) -> tuple[int, list[str]] | None:
        """The ``<script lang="python">`` header: its first line's index and its lines."""
        lines = self.lines
        for i, ln in enumerate(lines):
            if SCRIPT_OPEN.match(ln):
                for j in range(i + 1, len(lines)):
                    if SCRIPT_CLOSE.match(lines[j]):
                        return i + 1, lines[i + 1 : j]
                return None
            if ln.strip() and not HTML_NAME.match(ln):
                return None
        return None


@dataclass
class Page:
    path: str
    samples: list[Sample] = field(default_factory=list)
    context: str = ""
    context_line: int = 0


def _pages() -> list[Page]:
    out = []
    for md in sorted(DOCS.rglob("*.md")):
        rel = md.relative_to(DOCS)
        if rel.parts[0] in ("node_modules", ".vitepress"):
            continue
        out.append(_parse(rel.as_posix(), md.read_text()))
    return out


def _parse(path: str, text: str) -> Page:
    page = Page(path)
    lines = text.split("\n")
    i = 0
    pending: dict[str, str] = {}
    while i < len(lines):
        ln = lines[i]
        if ln.strip() == CONTEXT_OPEN:
            end = next(j for j in range(i + 1, len(lines)) if lines[j].strip() == "-->")
            page.context += "\n".join(lines[i + 1 : end]) + "\n"
            page.context_line = page.context_line or i + 2
            i = end + 1
            continue
        m = MARK.match(ln.strip())
        if m:
            pending[m.group(1)] = m.group(2)
            i += 1
            continue
        f = FENCE.match(ln)
        if f:
            indent, lang = f.group(1), f.group(2)
            ticks = ln.strip()[: len(ln.strip()) - len(ln.strip().lstrip("`"))]
            end = next(j for j in range(i + 1, len(lines)) if lines[j].strip() == ticks)
            code = "\n".join(x.removeprefix(indent) for x in lines[i + 1 : end])
            s = Sample(path, i + 2, lang, code)
            if "skip" in pending:
                assert pending["skip"], f"docs/{path}:{i + 1}: docs:skip needs a reason"
                s.skip = pending["skip"]
            s.nobuild = "nobuild" in pending
            s.app = pending.get("app", "")
            page.samples.append(s)
            pending = {}
            i = end + 1
            continue
        if ln.strip():
            pending = {}
        i += 1
    return page


PAGES = _pages()
SAMPLES = [s for p in PAGES for s in p.samples]


def _compile(code: str, where: str, first_line: int) -> None:
    """compile() with the code at its Markdown line, so a SyntaxError names it."""
    try:
        compile("\n" * (first_line - 1) + code, where.split(":")[0], "exec")
    except SyntaxError as e:
        pytest.fail(f"{where.split(':')[0]}:{e.lineno}: {e.msg}\n    {(e.text or '').strip()}")


def test_docs_have_samples():
    assert len(PAGES) > 10
    assert sum(s.lang == "python" for s in SAMPLES) > 40
    assert sum(s.lang == "vuka-html" for s in SAMPLES) > 20


@pytest.mark.parametrize("page", [p for p in PAGES if p.context], ids=lambda p: p.path)
def test_context_compiles(page: Page):
    _compile(page.context, f"docs/{page.path}:{page.context_line}", page.context_line)


@pytest.mark.parametrize(
    "sample",
    [s for s in SAMPLES if s.lang in ("python", "vuka-html", "toml")],
    ids=lambda s: s.where,
)
def test_sample(sample: Sample):
    if sample.skip:
        pytest.skip(sample.skip)
    if sample.lang == "python":
        _compile(sample.code, sample.where, sample.line)
    elif sample.lang == "toml":
        try:
            tomllib.loads(sample.code)
        except tomllib.TOMLDecodeError as e:
            pytest.fail(f"{sample.where}: {e}")
    else:
        h = sample.header()
        if h is not None:
            start, body = h
            _compile("\n".join(body), sample.where, sample.line + start)


# Links: every link into the site names a page that exists, and a heading on it.

LINK = re.compile(r"\]\((/[^)\s]*)\)|\blink: (/[^\s]*)")
HEADING = re.compile(r"^#{1,6} (.*?)(?:\s*\{#([\w-]+)\})?\s*$")
SLUG_DROP = re.compile(r"[\s~`!@#$%^&*()\-_+=\[\]{}|\\;:\"'“”‘’<>,.?/]+")


def _slug(heading: str) -> str:
    """The anchor VitePress gives a heading."""
    s = SLUG_DROP.sub("-", heading).strip("-").lower()
    return "_" + s if s[:1].isdigit() else s


def _anchors(md: Path) -> set[str]:
    out, fenced = set(), False
    for ln in md.read_text().split("\n"):
        if ln.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and (m := HEADING.match(ln)):
            out.add(m.group(2) or _slug(m.group(1)))
    return out


def _target(link: str) -> Path:
    path = link.split("#")[0]
    if path.endswith("/"):
        return DOCS / path.lstrip("/") / "index.md"
    return DOCS / (path.lstrip("/") + ".md")


def _links() -> list[tuple[str, str]]:
    out = []
    for md in sorted(DOCS.rglob("*.md")):
        rel = md.relative_to(DOCS)
        if rel.parts[0] in ("node_modules", ".vitepress"):
            continue
        fenced = False
        for n, ln in enumerate(md.read_text().split("\n"), 1):
            if ln.lstrip().startswith("```"):
                fenced = not fenced
            if not fenced:
                out += [(f"docs/{rel.as_posix()}:{n}", a or b) for a, b in LINK.findall(ln)]
    return out


@pytest.mark.parametrize("where,link", _links(), ids=lambda v: v if v.startswith("docs/") else "")
def test_link(where: str, link: str):
    if link.startswith("/python/") or link.split("#")[0].endswith((".svg", ".png")):
        return
    page = _target(link)
    assert page.exists(), f"{where}: {link}: no page docs/{page.relative_to(DOCS)}"
    if "#" in link:
        anchor = link.split("#", 1)[1]
        assert anchor in _anchors(page), f"{where}: {link}: docs/{page.relative_to(DOCS)} has no heading #{anchor}"


# Building: the samples put together into apps.


def _compiler() -> str | None:
    from vuka import _run
    from vuka._errors import VukaError

    try:
        return _run._binary(_run.VUKA_ENV, None, "vuka")
    except VukaError:
        return None


@dataclass
class App:
    id: str
    page: Page
    files: dict[str, Sample] = field(default_factory=dict)


def _apps() -> list[App]:
    apps: list[App] = []
    for page in PAGES:
        named: dict[str, App] = {}
        for s in page.samples:
            if s.skip or s.nobuild or s.lang not in ("python", "vuka-html"):
                continue
            name = s.file_name()
            if name is None:
                if s.lang == "vuka-html" and s.header() is not None:
                    a = App(s.where, page)
                    a.files["pages/index.vuka.html"] = s
                    apps.append(a)
                continue
            a = named.setdefault(s.app, App(f"docs/{page.path}" + (f"#{s.app}" if s.app else ""), page))
            assert name not in a.files, f"{s.where}: {name} is already {a.files[name].where}"
            a.files[name] = s
        apps += [a for a in named.values() if any(n.startswith("pages/") for n in a.files)]
    return apps


def _with_context(lines: list[str], at: int) -> None:
    """Make the page's context importable at line ``at`` without moving any line."""
    ln = lines[at] if at < len(lines) else ""
    if not ln.strip() or ln.lstrip().startswith("#"):
        lines[at] = CONTEXT_IMPORT
    elif ln.startswith(("import ", "from ")):
        lines[at] = CONTEXT_IMPORT.split("  #")[0] + "; " + ln
    else:
        lines.insert(at, CONTEXT_IMPORT)


def _write(app: App, folder: Path) -> None:
    ctx = app.page.context
    if ctx:
        (folder / "_docs_context.py").write_text("import vuka  # noqa: F401\n" + ctx)
    for name, s in app.files.items():
        lines = s.lines
        if s.file_name():
            lines[0] = ""  # the name comment; the line stays, so lines match the sample's
        if ctx:
            if s.lang == "python" and name != "app.py":
                _with_context(lines, 0)
            elif (h := s.header()) is not None:
                _with_context(lines, h[0])
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + "\n")
    if "app.py" not in app.files:
        (folder / "app.py").write_text("import vuka\n\nvuka.run()\n")


APPS = _apps()


@pytest.mark.parametrize("app", APPS, ids=lambda a: a.id)
def test_app_builds(app: App, tmp_path: Path):
    compiler = _compiler()
    if compiler is None:
        pytest.skip("the vuka compiler isn't installed (VUKA_BIN, PATH or the Go bin dirs)")
    if any("vuka.graphql" in s.code for s in app.files.values()) and importlib.util.find_spec("strawberry") is None:
        pytest.skip("the app's samples use vuka.graphql, and strawberry-graphql isn't installed (vuka[graphql])")
    folder = tmp_path / "app"
    folder.mkdir()
    _write(app, folder)
    env = {**os.environ, "VUKA_BIN": compiler, "NO_COLOR": "1"}
    env.pop("VUKA_DEV", None)
    r = subprocess.run(
        [sys.executable, "app.py", "build"],
        check=False,
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if r.returncode != 0:
        sources = "\n".join(f"    {n}: {s.where}" for n, s in app.files.items())
        pytest.fail(f"python app.py build failed:\n{r.stdout}{r.stderr}\nthe app's files:\n{sources}")
