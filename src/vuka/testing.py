"""Test an app's pages against the real engine.

``start`` loads the app and serves it as ``vuka.run()`` does — the same
compile step, the same engine binary — on a free local port, for the
length of a test::

    import vuka.testing

    def test_counter():
        with vuka.testing.start("examples/counter") as app:
            page = app.get("/")
            assert page.status == 200
            assert page.find("p.count").text == "0"

            live = app.join("/")
            live.click("add", 1)
            assert live.find("p.count").text == "1"

            app.publish("feed", {"id": 1, "text": "hi"})

            app.run_cron("sweep")  # an @vuka.cron, run now by the engine
            app.as_user("7")  # signed in as user 7 (the app's @vuka.users loads it)
            assert app.get("/account").status == 200

``app.get`` renders a page over HTTP; ``app.join`` opens the page's live
socket, as the browser's runtime does, and keeps the page's HTML current
as patches arrive. Joining needs the ``websockets`` package
(``pip install 'vuka[testing]'``); everything else is the standard library.

The page's Python runs in the test's own process, on the worker thread
``vuka.run()`` uses, so a test can reach into it: module globals, mocks
and anything else patched in the test are what the handlers see. The
engine is a child process, stopped when the app closes.

A test against the app's database wraps its calls in one transaction,
rolled back at its end, with :func:`db_rollback` (:func:`db_truncate`
empties the tables where that can't work): see :mod:`vuka.db`.
"""

from __future__ import annotations

import contextlib
import html
import http.cookiejar
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Self

from . import _di, _identity, _islands, _markup, _routes, _run
from . import config as _config
from ._app import load_app
from ._errors import RemoteError, VukaError
from ._ir import CliCompiler
from ._live import to_json
from ._markup import Element
from ._protocol import Connection
from ._worker import CAPS, Worker
from .db._testing import Rollback, db_rollback, db_truncate

_routes.testing = True  # a link's mistakes raise in tests, as a Go test's do

__all__ = [
    "CronError",
    "Element",
    "EventError",
    "LivePage",
    "Page",
    "Rollback",
    "TestApp",
    "available",
    "db_rollback",
    "db_truncate",
    "start",
]

#: How long a wait for the engine or a page takes before it fails, in seconds.
TIMEOUT = 10.0

#: The page's live token, in the HTML its HTTP render returns.
TOKEN = re.compile(r'data-vk-token="([^"]+)"')
#: A live instance's id.
INSTANCE = re.compile(r'data-vk-id="(c\d+)"')

#: The endpoint a test app signs its client in and out with (TestApp.as_user):
#: added to the manifest by vuka.testing only, never by vuka.run, as Go's
#: authtest honours its test identity in test binaries only.
SIGN_IN_PATH = "/_vuka_testing/sign-in"


class EventError(AssertionError):
    """The engine answered an event with an error: the handler raised, an argument didn't convert, or no such event.

    ``message`` is the text the page got; ``reply`` the whole message.
    """

    def __init__(self, target: str, message: str, reply: dict[str, Any]):
        super().__init__(f"{target}: {message}")
        self.target = target
        self.message = message
        self.reply = reply


class CronError(AssertionError):
    """A cron run by :meth:`TestApp.run_cron` failed: it raised, or its previous run is still going.

    ``code`` is the engine's (``cron_failed``, ``cron_running``,
    ``unknown_cron``), ``message`` what the cron raised as the engine logs it.
    """

    def __init__(self, name: str, code: str, message: str):
        super().__init__(f"cron {name}: {message}")
        self.name = name
        self.code = code
        self.message = message


# --- binaries -------------------------------------------------------------------


def _binaries() -> tuple[str, str]:
    """The engine and the compiler, found as ``vuka.run()`` finds them."""
    return (
        _run._binary(_run.ENGINE_ENV, None, "vuka-engine"),
        _run._binary(_run.VUKA_ENV, None, "vuka"),
    )


def available() -> bool:
    """Whether the engine and the compiler are installed, so :func:`start` can run."""
    try:
        _binaries()
    except VukaError:
        return False
    return True


def __getattr__(name: str) -> Any:
    # requires_engine is a pytest mark, built on first use: pytest isn't a
    # dependency of the package, only of the tests that use it
    if name == "requires_engine":
        import pytest

        try:
            _binaries()
            reason = ""
        except VukaError as e:
            reason = f"vuka.testing needs the engine: {e}"
        return pytest.mark.skipif(bool(reason), reason=reason or "the engine is installed")
    raise AttributeError(f"module 'vuka.testing' has no attribute {name!r}")


# --- the live socket's messages -------------------------------------------------


def join_message(ref: int = 1) -> dict[str, Any]:
    """The first message on a live socket: the page asks for its render."""
    return {"type": "join", "ref": ref}


def event_message(
    ref: int,
    target: str,
    event: str = "click",
    args: list[Any] | None = None,
    form: Mapping[str, Any] | None = None,
    value: str | None = None,
    states: Mapping[str, Any] | None = None,
    written: int = 0,
) -> dict[str, Any]:
    """An event, as the runtime sends a click or a submit: ``target`` is ``"<instance>:<handler>"``.

    A form's fields are lists of strings, as a browser form's are; a
    single value is wrapped. ``value`` is the element's value, as the
    runtime sends a bound field's write (``"<instance>:vkbind.<field>"``).
    ``states`` are the browser's writes of synced signals since its last
    event, by the signal's key (``"c1:tab:1"``, as the page renders it):
    each the value written, numbered as the browser counts its writes, after
    the ``written`` it sent before.
    """
    m: dict[str, Any] = {"type": "event", "ref": ref, "target": target, "event": event}
    if value is not None:
        m["value"] = value
    if states:
        m["states"] = {k: {"v": v, "n": written + i + 1} for i, (k, v) in enumerate(states.items())}
    if args is not None:
        m["args"] = list(args)
    if form is not None:
        m["form"] = {k: [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)] for k, v in form.items()}
    return m


def navigate_message(ref: int, url: str, patch: bool = True) -> dict[str, Any]:
    """A move to ``url``; ``patch`` keeps the page when ``url`` is another URL of its route."""
    return {"type": "navigate", "ref": ref, "url": url, "patch": patch}


def message_html(m: dict[str, Any]) -> str:
    """All the markup a server message carries: a render's HTML and every update's."""
    return m.get("html", "") + "".join(u.get("html", "") for u in m.get("updates") or [])


# --- pages ------------------------------------------------------------------------


class _Document:
    html: str

    @property
    def text(self) -> str:
        """The page's text: tags dropped (script, style and title with their content), whitespace collapsed."""
        return _markup.text_of(self.html)

    def find_all(self, selector: str) -> list[Element]:
        """The elements matching ``selector``: a tag, ``#id``, ``.class``, ``[attr]``, ``[attr=value]``,
        compounds of them (``button.step``) and descendants (``main p.count``)."""
        return _markup.select(self.html, selector)

    def find(self, selector: str) -> Element | None:
        """The first element matching ``selector`` (see :meth:`find_all`), else None."""
        found = self.find_all(selector)
        return found[0] if found else None

    def contains(self, text: str) -> bool:
        """Whether ``text`` is in the page's markup or in its text."""
        return text in self.html or text in self.text

    def __contains__(self, text: object) -> bool:
        return isinstance(text, str) and self.contains(text)


class Page(_Document):
    """A page rendered over HTTP: its status, headers and HTML."""

    def __init__(self, url: str, status: int, headers: Mapping[str, str], html: str):
        self.url = url
        self.status = status
        self.headers = dict(headers)
        self.html = html

    def __repr__(self) -> str:
        return f"<Page {self.url} {self.status}>"


class LivePage(_Document):
    """A page joined over its live socket, as a browser keeps it.

    :attr:`html` is the page's HTML as the browser would show it: the
    join's render, every patch applied since — the replies to this page's
    events and the patches broadcasts send it. An event method returns
    once the engine answered it, its patch applied; a broadcast's patch
    arrives when it arrives, so wait for it with :meth:`expect`.

    What a reply pushes the page does as the browser's runtime would: a
    ``navigate`` or ``patch`` moves it (:attr:`path`, :attr:`title`), and
    the events it fires are kept in :attr:`pushed` as ``(name, detail)``.
    """

    def __init__(self, app: TestApp, path: str, *, timeout: float = TIMEOUT):
        connect = _websockets()
        self.app = app
        self.path = path
        first = app.get(path)
        if first.status != 200:
            raise AssertionError(f"GET {path}: {first.status}\n{first.html}")
        tok = TOKEN.search(first.html)
        if tok is None:
            raise AssertionError(f"GET {path}: the page has no live token (is it a live page?)")
        self._cond = threading.Condition()
        self._replies: dict[int, dict[str, Any]] = {}
        self._failure: BaseException | None = None
        self._closed = False
        self._ref = 1
        self._written = 0  # the synced-state writes sent, as the browser numbers them
        #: every message the engine sent the page, in order
        self.messages: list[dict[str, Any]] = []
        base = app.url("")
        headers: dict[str, str] = {}
        cookie = app._cookie_header(path)
        if cookie:
            headers["Cookie"] = cookie  # the page's socket carries its cookies, as a browser's does
        self._ws = connect(
            "ws" + base[len("http") :] + "/_vuka/live?t=" + tok.group(1),
            origin=base,
            open_timeout=timeout,
            additional_headers=headers,
        ).__enter__()  # closed by close()
        self._send(join_message(1))
        first_msg = json.loads(self._ws.recv(timeout=timeout))
        self.messages.append(first_msg)
        if first_msg.get("type") != "render":
            self._ws.close()
            raise AssertionError(f"join {path}: {first_msg.get('error') or first_msg}")
        self.html: str = first_msg["html"]
        #: the document's title: the page's, then each navigation's
        self.title: str | None = _title_of(first.html)
        #: the events replies fired in the browser, (name, detail), in order
        self.pushed: list[tuple[str, Any]] = []
        found = INSTANCE.search(self.html)
        #: the page's live instance: an event's target is "<instance>:<handler>"
        self.instance: str = found.group(1) if found else "c0"
        self._reader = threading.Thread(target=self._read, name=f"vuka-testing-live {path}", daemon=True)
        self._reader.start()

    def __repr__(self) -> str:
        return f"<LivePage {self.path} {self.instance}>"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- the socket

    def _send(self, m: dict[str, Any]) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            self._ws.send(json.dumps(m))
        except ConnectionClosed as e:
            raise AssertionError(f"{self.path}: the live socket closed ({e})") from None

    def _read(self) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            while True:
                m = json.loads(self._ws.recv())
                with self._cond:
                    self.messages.append(m)
                    if m.get("updates"):
                        self.html = _updated(self.html, m["updates"])
                    ref = m.get("ref") or 0
                    if ref:
                        self._replies[ref] = m
                    self._cond.notify_all()
        except ConnectionClosed as e:
            failure: BaseException = e
        except BaseException as e:  # noqa: BLE001 — surfaced on the test's next wait
            failure = e
        with self._cond:
            self._closed = True
            if not isinstance(failure, ConnectionClosed) or self._failure is None:
                self._failure = failure
            self._cond.notify_all()

    def _next_ref(self) -> int:
        with self._cond:
            self._ref += 1
            return self._ref

    def _wait_reply(self, ref: int, what: str, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while ref not in self._replies:
                if self._closed:
                    raise AssertionError(f"{what}: the live socket closed ({self._failure})")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"{what}: no reply in {timeout}s")
                self._cond.wait(left)
            return self._replies.pop(ref)

    # -- events

    def event(
        self,
        handler: str,
        *args: Any,
        event: str = "click",
        form: Mapping[str, Any] | None = None,
        states: Mapping[str, Any] | None = None,
        timeout: float = TIMEOUT,
    ) -> dict[str, Any]:
        """Send an event to ``handler`` and wait for the engine's reply, its patch applied.

        ``handler`` is the method's name (``"add"``), sent to the page's
        instance, or a whole target (``"c1:add"``). ``states`` are the
        browser's writes of synced signals the event carries, by key or by
        the page's field name (``{"sync": {"ID": 2}}``). A reply carrying an
        error raises :class:`EventError`. Returns the reply message.
        """
        target = handler if ":" in handler else f"{self.instance}:{handler}"
        ref = self._next_ref()
        written = self._written
        if states:
            states = {k if ":" in k else self.signal_key(k): v for k, v in states.items()}
            self._written += len(states)
        self._send(event_message(ref, target, event, list(args) if args else None, form, states=states, written=written))
        reply = self._wait_reply(ref, f"{event} {target}", timeout)
        if reply.get("type") == "error" or reply.get("error"):
            raise EventError(target, str(reply.get("error", "")), reply)
        self._follow(reply, timeout)
        return reply

    def _follow(self, reply: dict[str, Any], timeout: float) -> None:
        """Do what the reply pushed, in order: fire its events (kept in
        :attr:`pushed`), then move the page."""
        for js in reply.get("js") or []:
            for op in js.get("ops") or []:
                if not (isinstance(op, list) and len(op) == 2 and isinstance(op[1], dict)):
                    continue
                name, args = op
                if name == "dispatch" and args.get("bubbles"):
                    self.pushed.append((args.get("event"), args.get("detail")))
                elif name == "navigate":
                    self.navigate(str(args.get("href")), timeout=timeout)
                elif name == "patch":
                    self.patch(str(args.get("href")), timeout=timeout)

    def click(
        self, handler: str, *args: Any, states: Mapping[str, Any] | None = None, timeout: float = TIMEOUT
    ) -> dict[str, Any]:
        """A click on an element bound to ``handler`` with ``args``: ``live.click("add", 1)``;
        ``states`` the synced signals the browser wrote before it (see :meth:`event`)."""
        return self.event(handler, *args, event="click", states=states, timeout=timeout)

    def signal_key(self, name: str) -> str:
        """The key the page renders its synced signal ``name`` under (``"c1:sync:1"``), as the browser sends its writes."""
        m = re.search(rf"&#34;s&#34;:&#34;({re.escape(self.instance)}:{re.escape(name)}:\d+)&#34;", self.html)
        if m is None:
            raise AssertionError(f"the page renders no synced signal {name!r}: is it vuka.State(sync=True)[…] and bound in the markup?")
        return m.group(1)

    def type(self, field: str, value: str, *, timeout: float = TIMEOUT) -> dict[str, Any]:
        """Type ``value`` into the input bound to ``field`` (``bind:value={q}``), as the
        browser sends it once the field's debounce is up: the engine applies the
        write, and calls ``on_change`` when the page has one."""
        target = f"{self.instance}:vkbind.{field}"
        ref = self._next_ref()
        self._send(event_message(ref, target, "input", value=value))
        reply = self._wait_reply(ref, f"type into {field}", timeout)
        if reply.get("type") == "error" or reply.get("error"):
            raise EventError(target, str(reply.get("error", "")), reply)
        return reply

    def submit(
        self, fields: Mapping[str, Any], handler: str | None = None, *, timeout: float = TIMEOUT
    ) -> dict[str, Any]:
        """Submit a form with ``fields`` (name → value, or a list of values).

        ``handler`` names the form's submit handler; without it, the page
        must have exactly one form with a submit binding, and that form is
        the one submitted.
        """
        if handler is None:
            forms = [f.attr("data-vk-on-submit") for f in self.find_all("form[data-vk-on-submit]")]
            if len(forms) != 1:
                raise AssertionError(
                    f"submit: the page has {len(forms)} forms with a submit handler"
                    + (f" ({', '.join(str(f) for f in forms)})" if forms else "")
                    + "; name the handler"
                )
            handler = str(forms[0])
        return self.event(handler, event="submit", form=fields, timeout=timeout)

    def patch(self, url: str, *, timeout: float = TIMEOUT) -> dict[str, Any]:
        """Move the page to another URL of its route (another query, another path parameter), keeping it."""
        return self._move(url, True, timeout)

    def navigate(self, url: str, *, timeout: float = TIMEOUT) -> dict[str, Any]:
        """Move to another page of the app over the live socket, as an in-app link does."""
        return self._move(url, False, timeout)

    def _move(self, url: str, patch: bool, timeout: float) -> dict[str, Any]:
        what = f"{'patch' if patch else 'navigate'} {url}"
        ref = self._next_ref()
        self._send(navigate_message(ref, url, patch=patch))
        reply = self._wait_reply(ref, what, timeout)
        if reply.get("type") == "error" or reply.get("error"):
            raise EventError(url, str(reply.get("error", "")), reply)
        if reply.get("type") == "redirect":
            raise AssertionError(f"{what}: the engine answered with a load of {reply.get('url')} (join it: app.join)")
        self.path = url
        with self._cond:
            if found := INSTANCE.search(self.html):
                self.instance = found.group(1)  # another page's instance, after a navigation
        if isinstance(reply.get("title"), str) and reply["title"]:
            self.title = reply["title"]
        return reply

    # -- uploads

    def upload(
        self,
        field: str,
        data: bytes | str | os.PathLike[str],
        *,
        name: str | None = None,
        content_type: str = "application/octet-stream",
        timeout: float = TIMEOUT,
    ) -> dict[str, Any]:
        """Send a file to the upload field ``field``, as a browser's form does.

        ``data`` is the file's bytes, or a path to read them from (its name
        the file's, unless ``name`` is given). The file goes to the engine's
        upload route as multipart, with the ticket the field's control
        rendered. Returns the engine's answer with its ``status``:
        ``{"status": 200, "ref", "name", "size"}``, or ``{"status": 413,
        "error": "max"}`` for a file the field refused. The page's patches
        follow; wait for them with :meth:`expect`.
        """
        if not isinstance(data, bytes):
            path = Path(data)
            data, name = path.read_bytes(), name or path.name
        m = re.search(rf'name="_vk_upload\.{re.escape(field)}" value="([^"]*)"', self.html)
        if m is None:
            raise AssertionError(f"upload {field}: the page renders no upload control for {field}")
        ticket = html.unescape(m.group(1))
        boundary = "vuka-testing-" + os.urandom(8).hex()

        def part(disposition: str, ctype: str | None, body: bytes) -> bytes:
            head = f"--{boundary}\r\nContent-Disposition: form-data; {disposition}\r\n"
            if ctype:
                head += f"Content-Type: {ctype}\r\n"
            return head.encode() + b"\r\n" + body + b"\r\n"

        filename = (name or "file").replace('"', "%22").replace("\r", "").replace("\n", "")
        body = (
            part(f'name="_vk_upload.{field}"', None, ticket.encode())
            + part(f'name="_vk_file.{field}"; filename="{filename}"', content_type, data)
            + f"--{boundary}--\r\n".encode()
        )
        req = urllib.request.Request(
            self.app.url("/_vuka/upload"),
            data=body,
            method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Origin": self.app.url("")},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read() if e.fp is not None else b"{}"
        try:
            answer = json.loads(raw or b"{}")
        except ValueError:
            answer = {"body": raw.decode("utf-8", "replace")}
        return {"status": status, **answer}

    # -- waiting

    def expect(self, text: str, *, timeout: float = 5.0) -> LivePage:
        """Wait until ``text`` is in the page (its markup or its text), as patches arrive; fail after ``timeout``."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while not self.contains(text):
                left = deadline - time.monotonic()
                if self._closed or left <= 0:
                    why = f"the live socket closed ({self._failure})" if self._closed else f"not there after {timeout}s"
                    raise AssertionError(f"expect {text!r} on {self.path}: {why}; the page's text: {self.text!r}")
                self._cond.wait(left)
        return self

    def expect_not(self, text: str, *, timeout: float = 5.0) -> LivePage:
        """Wait until ``text`` is gone from the page; fail after ``timeout``."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self.contains(text):
                left = deadline - time.monotonic()
                if self._closed or left <= 0:
                    raise AssertionError(f"expect_not {text!r} on {self.path}: still there; the page: {self.text!r}")
                self._cond.wait(left)
        return self

    def close(self) -> None:
        """Close the live socket: the engine unmounts the page."""
        self._ws.close()
        self._reader.join(timeout=5)


def _updated(html: str, updates: list[dict[str, Any]]) -> str:
    """``html`` with a patch's updates applied; an update carrying a whole
    document (a navigation's: the page it moved to) replaces it."""
    docs = [
        u
        for u in updates
        if str(u.get("html", "")).lstrip()[:9].lower() in ("<!doctype", "<html>")
        or str(u.get("html", "")).lstrip().lower().startswith("<html ")
    ]
    if docs:
        html = docs[-1]["html"]
        updates = [u for u in updates if u not in docs]
    return _markup.apply_updates(html, updates) if updates else html


_TITLE = re.compile(r"<title>(.*?)</title>", re.DOTALL | re.IGNORECASE)


def _title_of(html: str) -> str | None:
    import html as _html

    m = _TITLE.search(html)
    return _html.unescape(m.group(1)) if m else None


def _websockets() -> Any:
    try:
        from websockets.sync.client import connect
    except ImportError:
        raise VukaError(
            "vuka.testing: joining a live page needs the websockets package: pip install 'vuka[testing]'"
        ) from None
    return connect


# --- the app ---------------------------------------------------------------------


class TestApp:
    """An app served by the real engine on a free local port: see :func:`start`."""

    __test__ = False  # not a pytest test class, whatever its name

    def __init__(
        self,
        app: str | os.PathLike[str],
        *,
        name: str | None = None,
        dev: bool = False,
        env: Mapping[str, str] | None = None,
    ):
        self.pages_dir, self.app_dir = _locate(Path(app))
        self.name = name or self.app_dir.name or "app"
        self.dev = dev
        self.env = dict(env or {})
        self.base = ""
        self._proc: subprocess.Popen[bytes] | None = None
        self._conn: Connection | None = None
        self._tmp: Path | None = None
        self._listener: socket.socket | None = None
        self._transport: _run.Transport | None = None
        self._lives: list[LivePage] = []
        self._added_path = False
        self._previous_conn: Connection | None = None
        self._container: _di.Container | None = None
        #: the cookies the engine set, sent with every request and live socket, as a
        #: browser keeps them: the visitor's session cookie among them. A test
        #: becomes a new visitor with ``app.cookies.clear()``.
        self.cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def __repr__(self) -> str:
        return f"<TestApp {self.name} {self.base or '(not started)'}>"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- lifecycle

    def start(self) -> TestApp:
        engine, vuka_bin = _binaries()
        if str(self.app_dir) not in sys.path:
            # the pages import the app's own modules, as they do when its script runs
            sys.path.insert(0, str(self.app_dir))
            self._added_path = True
        try:
            # the islands, as vuka.run builds them in development
            islands = _islands.Islands.of(self.pages_dir, self.app_dir, vuka_bin, dev=True)
            if islands is not None:
                islands.build()
            app = load_app(
                self.pages_dir,
                CliCompiler(vuka_bin, islands=islands.source if islands is not None else None),
                self.name,
                islands=islands.manifest() if islands is not None else None,
                project=self.app_dir,
            )
            self._tmp = Path(tempfile.mkdtemp(prefix="vkt"))
            transport = _run.Transport(self._tmp)
            if transport.path is not None and len(str(transport.path)) > 100:  # sun_path is ~104 bytes on macOS
                shutil.rmtree(self._tmp, ignore_errors=True)
                self._tmp = Path(tempfile.mkdtemp(prefix="vkt", dir="/tmp"))
                transport = _run.Transport(self._tmp)
            self._transport = transport
            if _identity.loader is not None:
                # the test sign-in endpoint (as_user): the app's manifest plus it
                app.manifest = {
                    **app.manifest,
                    "endpoints": [*app.manifest.get("endpoints", []), {"method": "POST", "path": SIGN_IN_PATH}],
                }
            manifest = self._tmp / "manifest.json"
            manifest.write_text(json.dumps(app.manifest), encoding="utf-8")
            self._listener = transport.listen()

            args = [engine, *transport.args(), "--manifest", str(manifest), "--addr", "127.0.0.1:0"]
            if self.dev:
                args.append("--dev")
            self._proc = subprocess.Popen(
                args, start_new_session=True, env={**(transport.env() or os.environ), **self.env}
            )
            sock = self._accept()
            # the app's services, as vuka.run builds them: eager singletons now, torn down at close
            worker = Worker(
                app.components,
                container=_run._container(app),
                dev=self.dev,
                guards=app.guards,
                processors=app.processors,
                crons=app.crons,
                jobs=app.jobs,
            )
            self._container = worker.container
            self._conn = Connection(
                sock,
                _with_test_sign_in(worker.handle),
                immediate=worker.immediate(),
                # a test wants to read what a handler raised: the page gets its text, as in development
                error_message=lambda e: f"{type(e).__name__}: {e}",
            ).start()
            worker.conn = self._conn
            try:
                res = self._conn.call(
                    "ready", {"manifest": app.manifest, "caps": list(CAPS) + app.caps()}, timeout=_run.READY_TIMEOUT
                )
            except RemoteError as e:
                raise VukaError(f"the engine refused the app ({e.code}): {e.message}") from None
            caps = res.get("caps") if isinstance(res, dict) else None
            self._conn.engine_caps = list(caps) if isinstance(caps, list) else []  # vuka.cache.purge reads them
            worker.resubscribe = isinstance(caps, list) and "resubscribe" in caps
            worker.form_errors = isinstance(caps, list) and "form_errors" in caps
            worker.push = isinstance(caps, list) and "push" in caps
            worker.stream = isinstance(caps, list) and "stream" in caps
            _config.apply(res.get("config") if isinstance(res, dict) else None)
            # eager singletons, once the app's settings are resolved (vuka.config)
            self._container.start()
            addr = res.get("addr") if isinstance(res, dict) else None
            if not isinstance(addr, str) or ":" not in addr:
                raise VukaError(f"ready: the engine's reply has no addr: {res!r}")
            self.base = "http://" + addr
            # vuka.publish from the page's code (or the test) reaches this app
            self._previous_conn = _run._live_conn
            _run._set_conn(self._conn)
        except BaseException:
            self.close()
            raise
        return self

    def _accept(self) -> socket.socket:
        assert self._listener is not None and self._proc is not None and self._transport is not None
        return _run._accept(self._listener, self._proc, self._transport)

    def close(self) -> None:
        """Close the live pages, stop the engine (the protocol's ``stop``), and clean up."""
        for live in self._lives:
            with contextlib.suppress(Exception):
                live.close()
        self._lives.clear()
        if self._conn is not None and _run._live_conn is self._conn:
            prev = self._previous_conn
            _run._set_conn(prev if prev is not None and not prev.closed.is_set() else None)
        if self._proc is not None or self._conn is not None:
            _run._stop_engine(self._proc, self._conn)
        self._proc = self._conn = None
        if self._container is not None:
            self._container.close()
            self._container = None
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None
        if self._added_path:
            try:
                sys.path.remove(str(self.app_dir))
            except ValueError:
                pass
            self._added_path = False

    # -- requests

    def url(self, path: str) -> str:
        """``path`` on the app's address."""
        if not self.base:
            raise VukaError("vuka.testing: the app isn't started")
        return self.base + path

    def get(self, path: str, *, headers: Mapping[str, str] | None = None, timeout: float = TIMEOUT) -> Page:
        """``GET path``: the page's HTTP render. Any status returns (a 404 is a Page with status 404)."""
        req = urllib.request.Request(self.url(path), headers=dict(headers or {}))
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return Page(path, r.status, dict(r.headers.items()), r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace") if e.fp is not None else ""
            return Page(path, e.code, dict(e.headers.items()), body)

    def _cookie_header(self, path: str) -> str | None:
        req = urllib.request.Request(self.url(path))
        self.cookies.add_cookie_header(req)
        return req.get_header("Cookie")

    def as_user(self, user_id: Any, *, timeout: float = TIMEOUT) -> Self:
        """Sign this client in as ``user_id``, as a sign-in endpoint would: the engine
        loads the user with the app's ``@vuka.users`` loader and rotates the session
        cookie. Returns the app, so a test reads ``app.as_user("7").get("/account")``."""
        if _identity.loader is None:
            raise VukaError("vuka.testing: as_user: the app has no @vuka.users loader")
        self._test_sign({"user": str(user_id)}, timeout)
        return self

    def sign_out(self, *, timeout: float = TIMEOUT) -> Self:
        """Sign this client out: its session ends, and a new one begins."""
        if _identity.loader is None:
            raise VukaError("vuka.testing: sign_out: the app has no @vuka.users loader")
        self._test_sign({"sign_out": True}, timeout)
        return self

    def _test_sign(self, body: dict[str, Any], timeout: float) -> None:
        req = urllib.request.Request(
            self.url(SIGN_IN_PATH),
            data=json.dumps(body).encode(),
            method="POST",
            # same-origin, as a browser's form post is (the engine's CSRF check)
            headers={"Content-Type": "application/json", "Origin": self.url("")},
        )
        try:
            with self._opener.open(req, timeout=timeout) as r:
                r.read()
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace") if e.fp is not None else ""
            raise VukaError(f"vuka.testing: signing in: {e.code} {msg}") from None

    def join(self, path: str, *, timeout: float = TIMEOUT) -> LivePage:
        """Render ``path`` and join its live socket: a page the test drives with events."""
        live = LivePage(self, path, timeout=timeout)
        self._lives.append(live)
        return live

    def publish(self, topic: str, data: Any = None, *, timeout: float = TIMEOUT) -> None:
        """Broadcast ``data`` on ``topic`` to the app's subscribed pages, as ``vuka.publish`` does.

        Returns once the engine took the broadcast; the pages' patches
        follow, so wait for them with :meth:`LivePage.expect`.
        """
        if not isinstance(topic, str) or not topic:
            raise TypeError(f"publish: a topic is a non-empty string, not {topic!r}")
        if self._conn is None:
            raise VukaError("vuka.testing: the app isn't started")
        self._conn.call("publish", {"topic": topic, "data": to_json(data, "publish data")}, timeout=timeout)

    def run_cron(self, name: str, *, timeout: float = TIMEOUT) -> None:
        """Run the cron ``name`` now and wait for it, as the engine's scheduler runs it at a tick.

        The engine runs it through Go's ``RunCron`` — the ``cron`` call to
        this process, its toolbar record — and answers once the run is done,
        so what the cron did is there when this returns: no waiting for a
        tick. The run's tick is the time it started. A cron that raises
        raises :class:`CronError` here (its ``message`` the exception's
        type and text); so does a name the app has no cron for.
        """
        if not isinstance(name, str) or not name:
            raise TypeError(f"run_cron: a cron's name is a non-empty string, not {name!r}")
        if self._conn is None:
            raise VukaError("vuka.testing: the app isn't started")
        try:
            self._conn.call("run_cron", {"name": name}, timeout=timeout)
        except RemoteError as e:
            raise CronError(name, e.code, e.message) from None


def _with_test_sign_in(handle: Any) -> Any:
    """``handle`` answering the test sign-in endpoint (TestApp.as_user) itself."""

    def wrapped(method: str, params: Any) -> Any:
        if method == "request" and isinstance(params, dict) and params.get("endpoint") == SIGN_IN_PATH:
            body = (params.get("body") or {}).get("data") or {}
            if body.get("sign_out"):
                return {"status": 204, "session": {"sign_out": True}}
            return {"status": 204, "session": {"sign_in": {"user": str(body.get("user"))}}}
        return handle(method, params)

    return wrapped


def _locate(path: Path) -> tuple[Path, Path]:
    """The pages folder and the app's folder for ``path``: an app folder holding ``pages/``, or the pages folder."""
    path = path.resolve()
    if (path / "pages").is_dir():
        return path / "pages", path
    if path.is_dir():
        return path, path.parent
    raise VukaError(f"vuka.testing: {path}: no such folder (an app folder with pages/, or a pages folder)")


def start(
    app: str | os.PathLike[str] = ".",
    *,
    name: str | None = None,
    dev: bool = False,
    env: Mapping[str, str] | None = None,
) -> TestApp:
    """Load the app and serve it with the real engine on a free local port.

    ``app`` is the app's folder (the one holding ``pages/``) or its pages
    folder. Startup is ``vuka.run()``'s: every header runs, every markup
    compiles and is checked against its class — a problem raises
    :class:`vuka.VukaError` naming the file and line. ``name`` is the app's
    name (default: the folder's), ``dev`` gives the engine ``--dev``, and
    ``env`` adds variables to the engine's environment.

    The binaries are found as ``vuka.run()`` finds them (``VUKA_ENGINE_BIN``
    / ``VUKA_BIN``, the wheel's, ``PATH``, the Go bin dirs); without them
    it raises :class:`vuka.VukaError` — mark such tests with
    :data:`requires_engine` to skip them instead.

    The returned app is started; close it with :meth:`TestApp.close`, or
    use it as a context manager. A handler that raises fails its event
    with the exception's type and text (what development shows a page).
    """
    return TestApp(app, name=name, dev=dev, env=env).start()
