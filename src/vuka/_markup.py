"""A small, stdlib-only look into rendered HTML: elements, text, and the live patch.

Not a DOM: it finds elements by a compact CSS subset (a tag, ``#id``,
``.class``, ``[attr]``, ``[attr=value]``, and the descendant combinator, a
space), reads their attributes, markup and text, and replaces an
element's markup the way a live patch's update does. It reads the HTML
the engine renders, which is well formed; other HTML gets a best effort.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

#: Elements without an end tag.
VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
#: Elements whose text isn't the page's text.
_HIDDEN = frozenset({"script", "style", "template", "title"})
#: Elements whose edges separate words in the text (``<p>a</p><p>b</p>`` reads "a b").
_BLOCK = frozenset(
    {
        "p",
        "div",
        "li",
        "ul",
        "ol",
        "tr",
        "td",
        "th",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "main",
        "form",
        "button",
        "option",
        "label",
        "header",
        "footer",
        "nav",
        "article",
        "table",
        "dt",
        "dd",
        "pre",
        "blockquote",
    }
)


@dataclass(eq=False)
class Element:
    """One element of a document: its tag, attributes, and where it is in the source."""

    tag: str
    attrs: dict[str, str]
    #: the document's source, and the element's span in it: [start, end) whole, [inner_start, inner_end) inside
    source: str = field(repr=False)
    start: int = field(repr=False)
    end: int = field(repr=False)
    inner_start: int = field(repr=False)
    inner_end: int = field(repr=False)

    @property
    def html(self) -> str:
        """The element's markup, its own tags included."""
        return self.source[self.start : self.end]

    @property
    def inner_html(self) -> str:
        """The markup between the element's tags."""
        return self.source[self.inner_start : self.inner_end]

    @property
    def text(self) -> str:
        """The element's text: tags dropped, entities decoded, whitespace collapsed."""
        return text_of(self.inner_html)

    def attr(self, name: str, default: str | None = None) -> str | None:
        """The attribute ``name``'s value (``""`` for a bare attribute), else ``default``."""
        return self.attrs.get(name, default)

    @property
    def classes(self) -> list[str]:
        return (self.attrs.get("class") or "").split()

    def contains(self, other: Element) -> bool:
        return self.start < other.start and other.end <= self.end


class _Spans(HTMLParser):
    """Every element of a document, with its span."""

    def __init__(self, source: str):
        super().__init__(convert_charrefs=True)
        self.source = source
        self._lines = [0]
        for m in re.finditer("\n", source):
            self._lines.append(m.end())
        self.elements: list[Element] = []
        self._open: list[Element] = []

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._lines[line - 1] + col

    def _start(self, tag: str, attrs: list[tuple[str, str | None]]) -> Element:
        start = self._offset()
        raw = self.get_starttag_text() or ""
        el = Element(
            tag=tag,
            attrs={k: (v if v is not None else "") for k, v in attrs},
            source=self.source,
            start=start,
            end=start + len(raw),
            inner_start=start + len(raw),
            inner_end=start + len(raw),
        )
        self.elements.append(el)
        return el

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        el = self._start(tag, attrs)
        if tag not in VOID:
            self._open.append(el)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._start(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if not any(el.tag == tag for el in self._open):
            return  # a stray end tag
        at = self._offset()
        close = self.source.find(">", at)
        end = close + 1 if close >= 0 else len(self.source)
        while self._open:
            el = self._open.pop()
            el.inner_end = at
            el.end = end
            if el.tag == tag:
                break

    def finish(self) -> list[Element]:
        self.close()
        for el in self._open:  # unclosed: it runs to the end
            el.inner_end = el.end = len(self.source)
        self._open = []
        return self.elements


def elements(source: str) -> list[Element]:
    """Every element of ``source``, in document order."""
    p = _Spans(source)
    p.feed(source)
    return p.finish()


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in _HIDDEN:
            self._hidden += 1
        elif tag in VOID or tag in _BLOCK:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN:
            self._hidden = max(0, self._hidden - 1)
        elif tag in _BLOCK:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def text_of(source: str) -> str:
    """The text of ``source``: tags dropped (script and style with their content), whitespace collapsed."""
    p = _Text()
    p.feed(source)
    p.close()
    return " ".join("".join(p.parts).split())


# --- selectors ---------------------------------------------------------------

_SIMPLE = re.compile(
    r"""
    (?P<tag>\*|[A-Za-z][\w-]*)
  | \#(?P<id>[\w-]+)
  | \.(?P<cls>[\w-]+)
  | \[\s*(?P<attr>[^\s=\]~|^$*]+)\s*(?:=\s*(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<bare>[^\]\s]+))\s*)?\]
    """,
    re.VERBOSE,
)


@dataclass
class _Compound:
    tag: str | None = None
    id: str | None = None
    classes: list[str] = field(default_factory=list)
    attrs: list[tuple[str, str | None]] = field(default_factory=list)

    def matches(self, el: Element) -> bool:
        if self.tag is not None and self.tag != "*" and el.tag != self.tag.lower():
            return False
        if self.id is not None and el.attrs.get("id") != self.id:
            return False
        have = el.classes
        if any(c not in have for c in self.classes):
            return False
        for name, value in self.attrs:
            got = el.attrs.get(name.lower())
            if got is None or (value is not None and got != value):
                return False
        return True


def _compound(src: str, selector: str) -> _Compound:
    c = _Compound()
    pos = 0
    while pos < len(src):
        m = _SIMPLE.match(src, pos)
        if m is None or (m.group("tag") is not None and pos != 0):
            raise ValueError(
                f"selector {selector!r}: can't read {src[pos:]!r} (supported: tag, #id, .class, [attr], [attr=value], and a space between)"
            )
        if m.group("tag") is not None:
            c.tag = m.group("tag")
        elif m.group("id") is not None:
            c.id = m.group("id")
        elif m.group("cls") is not None:
            c.classes.append(m.group("cls"))
        else:
            value = next((v for v in (m.group("dq"), m.group("sq"), m.group("bare")) if v is not None), None)
            c.attrs.append((m.group("attr"), value))
        pos = m.end()
    return c


def _split(selector: str) -> list[str]:
    """The selector's compounds: split on whitespace outside brackets and quotes."""
    parts, cur, depth, quote = [], "", 0, ""
    for ch in selector.strip():
        if quote:
            cur += ch
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'" and depth:
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch.isspace() and not depth:
            if cur:
                parts.append(cur)
                cur = ""
            continue
        elif ch in ">+~," and not depth:
            raise ValueError(f"selector {selector!r}: only the descendant combinator (a space) is supported")
        cur += ch
    if cur:
        parts.append(cur)
    if not parts:
        raise ValueError("an empty selector")
    return parts


def select(source: str, selector: str) -> list[Element]:
    """The elements of ``source`` matching ``selector``, in document order."""
    chain = [_compound(p, selector) for p in _split(selector)]
    els = elements(source)
    out = []
    for el in els:
        if not chain[-1].matches(el):
            continue
        # the ancestors, nearest first, must match the rest of the chain right to left
        want = len(chain) - 2
        for anc in reversed([a for a in els if a.contains(el)]):
            if want < 0:
                break
            if chain[want].matches(anc):
                want -= 1
        if want < 0:
            out.append(el)
    return out


# --- the live patch ------------------------------------------------------------


def apply_updates(source: str, updates: list[dict[str, Any]]) -> str:
    """``source`` with each update applied: the element ``data-vk-id=<id>`` replaced by the update's markup.

    This is what the live runtime does with a ``patch`` message's
    ``updates`` (protocol v1: each is ``{"id", "html"}``, the instance's
    whole new markup).
    """
    for u in updates:
        uid, markup = u.get("id"), u.get("html")
        if not isinstance(uid, str) or not isinstance(markup, str):
            raise TypeError(f"an update without an id and html: {u!r}")
        target = next((el for el in elements(source) if el.attrs.get("data-vk-id") == uid), None)
        if target is None:
            raise ValueError(f"an update for {uid}, which the page doesn't show")
        source = source[: target.start] + markup + source[target.end :]
    return source
