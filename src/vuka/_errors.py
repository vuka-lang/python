"""Errors the SDK raises."""

from __future__ import annotations

import difflib
from collections.abc import Iterable, Mapping


class VukaError(Exception):
    """A startup error: a page, a class or the toolchain is wrong.

    ``vuka.run()`` prints it without a Python traceback and exits with
    status 1; its message names the file (and line, when known) to fix.
    """


class ProtocolError(Exception):
    """The engine's socket broke the protocol's framing."""


class RemoteError(Exception):
    """The engine answered a request with an ``err`` frame."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class HandlerError(Exception):
    """An error the worker answers with a specific ``err`` code.

    Anything else a handler raises is answered as ``internal``.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def did_you_mean(name: str, choices: Iterable[str]) -> str:
    """`` (did you mean "x"?)`` for the closest choice, else ``""``."""
    close = difflib.get_close_matches(name, list(choices), n=1, cutoff=0.6)
    return f' (did you mean "{close[0]}"?)' if close else ""


class Invalid(Exception):
    """Field errors a form's submit handler answers with: ``email`` already
    taken, a code that has expired — what only the handler can tell.

    Raise it (or return it) from the handler the form's ``onSubmit`` names::

        def save(self, form: Signup, users: Users):
            if users.exists(form.email):
                raise vuka.Invalid(email="That email address is already registered")
            users.create(form.email)

    Each keyword is a field — the ``name`` of a control in the form — and
    its message (a string, or a list of them; the field shows the first);
    ``_`` is the form's own, shown in the error summary. A field name that
    isn't an identifier goes in a mapping: ``vuka.Invalid({"address.city":
    "Enter a city"})``.

    The page shows them as a Go form shows a handler's errors: each under
    its field, the field marked invalid, and the error summary at the top
    of the form — focus moving to it — until the form is submitted again;
    the next submit without errors clears them. A field with no control in
    the form shows in the summary only.

    **The page's state doesn't change.** Whatever the handler set on
    ``self`` before raising is dropped: the engine keeps the state it sent.
    Returning ``vuka.Invalid(...)`` instead of raising it is the same.
    Only a form's submit takes field errors; from any other handler it is
    an error of the call.
    """

    def __init__(self, errors: Mapping[str, str | Iterable[str]] | None = None, /, **fields: str | Iterable[str]):
        merged: dict[str, str | Iterable[str]] = dict(errors or {})
        merged.update(fields)
        out: dict[str, list[str]] = {}
        for name, msgs in merged.items():
            if not isinstance(name, str):
                raise TypeError(f"vuka.Invalid: a field's name is a string, not {name!r}")
            key = "" if name == "_" else name
            if key.startswith("_vk"):
                raise ValueError(f"vuka.Invalid: {name!r} is the runtime's field, never the form's")
            listed = [msgs] if isinstance(msgs, str) else list(msgs)
            if not listed:
                raise ValueError(f"vuka.Invalid: {name!r} has no message")
            for m in listed:
                if not isinstance(m, str) or not m.strip():
                    raise ValueError(f"vuka.Invalid: {name!r}'s messages must be text, not {m!r}")
            out.setdefault(key, []).extend(listed)
        if not out:
            raise ValueError("vuka.Invalid needs at least one error: vuka.Invalid(email='…')")
        #: the errors as the engine takes them: by field, "" for the form's own
        self.errors = out
        super().__init__(self.message)

    @property
    def message(self) -> str:
        """The first of the form's own messages, else the first field's."""
        if "" in self.errors:
            return self.errors[""][0]
        return next(iter(self.errors.values()))[0]
