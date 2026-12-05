"""Errors the SDK raises."""

from __future__ import annotations

import difflib
import inspect
import os
from collections.abc import Iterable, Mapping
from typing import Any


class VukaError(Exception):
    """A startup error: a page, a class or the toolchain is wrong.

    ``vuka.run()`` prints it without a Python traceback and exits with
    status 1; its message names the file (and line, when known) to fix.
    """


class UserError(VukaError):
    """A mistake in the app's code the SDK caught while serving: a context
    processor returning a string, a state field holding a set, a memo
    called with an argument that isn't JSON.

    It is the app's to fix, not the SDK's, so the call that hit it prints
    one line naming the app's file and line — no Python traceback, whose
    frames would all be the SDK's — and the engine is answered with the
    same message. ``where`` is the app's ``file:line`` the message already
    names (the definition of what returned the wrong thing); None when the
    mistake is in a call the app made, whose line :func:`locate` reads
    from the traceback.
    """

    def __init__(self, message: str, *, where: str | None = None):
        super().__init__(message)
        self.message = message
        self.where = where

    def at(self, where: str) -> UserError:
        """The error located at the app's ``where``, unless it names a place already."""
        if self.where is not None:
            return self
        return UserError(f"{where}: {self.message}", where=where)


def site(func: Any) -> str:
    """Where ``func`` is defined: ``file:line``."""
    code = getattr(inspect.unwrap(func), "__code__", None)
    if code is None:
        return getattr(func, "__qualname__", repr(func))
    return f"{_shown(code.co_filename)}:{code.co_firstlineno}"


def _shown(file: str) -> str:
    """``file`` relative to the working directory when it is under it."""
    try:
        rel = os.path.relpath(file)
    except ValueError:
        return file
    return file if rel.startswith("..") else rel


#: The SDK's own source, whose frames a user error's traceback skips.
_PACKAGE = os.path.dirname(os.path.abspath(__file__)) + os.sep


def locate(e: UserError) -> str:
    """The one line a user error prints: its message, located — when it
    names no place — at the app's line that made the call (the innermost
    frame of the traceback outside the SDK), with the function's name
    when the frame has one (``pages/index.vuka.html:15, in add``)."""
    if e.where is None:
        caller = None
        shown = None
        tb = e.__traceback__
        while tb is not None:
            f = tb.tb_frame.f_code.co_filename
            if not f.startswith("<") and not os.path.abspath(f).startswith(_PACKAGE):
                caller = f"{_shown(f)}:{tb.tb_lineno}"
                shown = caller
                name = tb.tb_frame.f_code.co_name
                if name and name != "<module>" and not name.startswith("<"):
                    shown = f"{caller}, in {name}"
            tb = tb.tb_next
        if caller is not None:
            e.where = caller
            e.message = f"{shown}: {e.message}"
            e.args = (e.message,)
    return e.message


def refusal(e: VukaError) -> UserError:
    """A guided refusal of the SDK's own API — a ``vuka.State`` signal read
    or written in a handler, naming ``vuka.spawn`` — as the user error it
    is: the app's mistake, rendered as one located line (python#93)."""
    if isinstance(e, UserError):
        return e
    u = UserError(str(e))
    u.__traceback__ = e.__traceback__
    return u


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
