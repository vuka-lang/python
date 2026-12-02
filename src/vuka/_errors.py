"""Errors the SDK raises."""

from __future__ import annotations

import difflib
from collections.abc import Iterable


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
