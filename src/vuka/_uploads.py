"""An event's uploaded files, read from the engine.

The engine keeps an upload field's files (see ``vuka.Upload``); an event's
call lists the completed ones, and :meth:`vuka.Context.uploads` hands them
to the handler as :class:`UploadedFile`. Reading one calls the engine's
``read_upload`` for a chunk at a time (1 MiB at most), so a file never sits
whole in a frame, and the host may be another machine than the engine.

A file can be read only while the event it was given to runs. When that
event succeeds, every file it read is gone: a file is consumed once. A
handler that raises keeps them, and the page still shows them.
"""

from __future__ import annotations

import base64
import contextvars
import io
from collections.abc import Callable, Iterator
from typing import Any

from ._errors import RemoteError

#: read_upload(params) -> its result
Reader = Callable[[dict[str, Any]], Any]

#: the running event's read_upload (set by the worker around a handler): a form's file reads with it
current_reader: contextvars.ContextVar[Reader | None] = contextvars.ContextVar("vuka_upload_reader", default=None)

#: The most one read_upload call returns: the engine's cap.
CHUNK = 1 << 20



class UploadError(Exception):
    """Reading an uploaded file failed: ``code`` is the engine's (``gone``,
    ``not_in_event``, ``bad_params``), or ``no_engine``."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class UploadedFile:
    """A file a visitor sent to an upload field.

    ``name`` is what the visitor's device called it — show it, never use
    it as a path; ``size`` its bytes; ``type`` its content type, as its
    first bytes show it, else as the browser declared it.
    """

    def __init__(self, entry: dict[str, Any], read: Reader | None):
        self.ref: str = str(entry.get("ref", ""))
        self.name: str = str(entry.get("name", ""))
        self.size: int = int(entry.get("size") or 0)
        self.type: str = str(entry.get("type", ""))
        self._read = read

    def __repr__(self) -> str:
        return f"<UploadedFile {self.name!r} {self.size} bytes {self.type}>"

    def _chunk(self, offset: int, n: int) -> tuple[bytes, bool]:
        if self._read is None:
            raise UploadError("no_engine", "this file has no engine to read it from")
        try:
            res = self._read({"ref": self.ref, "offset": offset, "max": min(n, CHUNK)})
        except RemoteError as e:
            raise UploadError(e.code, e.message) from None
        data = base64.b64decode(res.get("data") or "") if isinstance(res, dict) else b""
        return data, bool(res.get("eof")) if isinstance(res, dict) else True

    def chunks(self, size: int = CHUNK) -> Iterator[bytes]:
        """The file's bytes, a chunk of at most ``size`` at a time."""
        offset = 0
        while True:
            data, eof = self._chunk(offset, size)
            if data:
                yield data
            offset += len(data)
            if eof or not data:
                return

    def read(self) -> bytes:
        """The whole file."""
        return b"".join(self.chunks())

    def open(self) -> io.BufferedReader:
        """The file as a binary stream (``shutil.copyfileobj``, ``PIL.Image.open``…)."""
        return io.BufferedReader(_Raw(self), buffer_size=CHUNK)


class _Raw(io.RawIOBase):
    def __init__(self, f: UploadedFile):
        self._f = f
        self._pos = 0
        self._eof = f.size == 0

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        if self._eof or len(b) == 0:
            return 0
        data, eof = self._f._chunk(self._pos, len(b))
        n = len(data)
        b[:n] = data
        self._pos += n
        self._eof = eof or n == 0
        return n


def files_of(params: Any, read: Reader | None) -> dict[str, list[UploadedFile]]:
    """An event call's ``uploads``, by field."""
    ups = params.get("uploads") if isinstance(params, dict) else None
    if not isinstance(ups, dict):
        return {}
    return {
        k: [UploadedFile(e, read) for e in v if isinstance(e, dict)]
        for k, v in ups.items()
        if isinstance(k, str) and isinstance(v, list)
    }


class FormFile(UploadedFile):
    """A form's file field (Go's ``ui.File``): ``avatar: vuka.FormFile | None = vuka.field(accept="image/*")``.

    The browser sends the file ahead, as it sends an upload field's, and the
    form keeps a reference to it, so a submit failing elsewhere keeps the
    file. In the submit's handler the field is the file — ``name``, ``size``,
    ``type``, ``read()``, ``open()``, ``chunks()`` — read while that event
    runs, and consumed when it succeeds; ``None`` when the form holds none.
    A handler never sets one: it hands the form's value back, or clears it
    with ``None``.
    """

    def __init__(self, entry: dict[str, Any], read: Reader | None = None):
        super().__init__(entry, read if read is not None else current_reader.get())
        self._entry = dict(entry)

    def __repr__(self) -> str:
        return f"<FormFile {self.name!r} {self.size} bytes {self.type}>"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FormFile) and other._entry == self._entry

    def __hash__(self) -> int:
        return hash((self.ref, self.name, self.size))

    def json(self) -> dict[str, Any]:
        """The value as the engine gave it, for the state."""
        return dict(self._entry)
