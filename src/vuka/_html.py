"""``vuka.Html``: markup the app trusts, written into a page unescaped.

A field annotated ``vuka.Html`` is server state of the manifest's kind
``html``: the engine writes its string as markup where the markup reads it
between tags — ``innerHTML={body}`` or ``{body}`` — as a Go page writes a
``ui.RawHTML``. Anywhere else (an attribute, an expression) it is text,
escaped as any string. The annotation is the trust marker: markup reaches
a page unescaped only from a field so declared, and the compiler refuses
``innerHTML`` of anything else (E0385).
"""

from __future__ import annotations


class Html(str):
    """A string of markup the app trusts: ``body: vuka.Html = vuka.Html("")``.

    Assign the field any ``str`` (``self.body = vuka.Html(rendered)`` says so
    where it is set); its value reaches the page as markup, never escaped,
    so it must never hold what a visitor typed unless the app sanitized it.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return f"vuka.Html({str.__repr__(self)})"
