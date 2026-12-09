"""Live vuka pages from Python.

A page is a ``.vuka.html`` file under ``pages/``: a ``<script
lang="python">`` header declaring a :class:`Live` class, then its markup.
``vuka.run()`` loads the pages, compiles their markup, and serves them
through the vuka engine::

    @vuka.live("/", key="", subscribe="counts")
    class Index(vuka.Live):
        count: int = 0
        category: vuka.Url[str] = "all"

        def add(self, n: int):
            self.count += n

Services come from providers, injected by parameter annotation::

    @vuka.provide
    def billing(db: Database) -> Billing: ...

    @vuka.live("/invoices")
    class Invoices(vuka.Live):
        def pay(self, id: int, billing: Billing): ...  # id from the page, billing injected

The surface: :func:`live`, :class:`Live`, :class:`Url`, :class:`State`, :class:`Bind`, :class:`Html`, :func:`publish`,
:func:`run`, :func:`provide`, :class:`Context`, :class:`override`. Plain
request/response endpoints beside the pages: :func:`get`, :func:`post`,
:func:`put`, :func:`patch`, :func:`delete` (:class:`Request`, :class:`Response`);
:func:`stream` and :func:`sse` (:class:`Event`) for a body sent as it is produced;
:func:`raw` for path prefixes the app answers whole (:class:`RawRequest`,
:class:`RawResponse`, :class:`BodyError`).
:func:`guard` with :class:`Redirect` and :class:`Refuse` for guarded pages;
``layouts/`` beside ``pages/`` for the markup around them; :func:`flash`
for a message the next page shows once (read as ``messages``);
``errors/404.vuka.html`` (``errors/default.vuka.html``) for error pages.
:class:`Visitor` (``ctx.visitor``) for the visitor's session, which the engine keeps.
:func:`users` for the app's user loader, :func:`sign_in` / :func:`sign_out` (``ctx.user`` the
signed-in user), :data:`require_user` / :func:`requires` / :func:`requires_any` gates,
:func:`login_failed` / :func:`login_wait` for the login throttle, :func:`refresh_user`.
:mod:`vuka.config` for the app's ``vuka.toml`` settings.
:func:`url` (and :func:`url_path`) links to a route by its name, as ``route(…)``
does in markup; ``@vuka.live(..., name=…)`` names a route.
:func:`context_processor` for template variables every template reads, and
:func:`refresh` to recompute them after an event.
:class:`Invalid` for a form's field errors.
:class:`Deferred` fields (and :func:`defer`) load after the page renders,
filled by the method marked :func:`loads`.
:func:`cron` runs a module function on a schedule, in the engine's scheduler.
``Db`` and ``AsyncDb`` (:mod:`vuka.db`) for the app's database.
:func:`query` fills a page's fields from the database in the engine, with no
call to the app (``@vuka.live(..., load=vuka.query(…))`` for a detail page;
:class:`From` names a parameter's source). :func:`exec` is its write side: a
declared mutation that takes its event in the engine, its parameters bound
from the event, the URL or the visitor, rereading the page's queries.
:class:`Cache` (``@vuka.live(..., cache=…)``, ``@vuka.get(..., cache=…)``) lets
the engine answer a page's loads and an endpoint's hits without calling the
app; :func:`vuka.cache.purge` drops the entries by tag. :mod:`vuka.cache`
also keeps the app's own values in the engine, shared by every worker
(``get``/``set``/``delete``, ``remember``, ``@vuka.cache.memo``).

Any of the functions the app hands over — handlers, endpoints, guards,
providers, crons — may be an ``async def``; it runs on the SDK's event loop.
"""

from __future__ import annotations

from typing import Any

from . import cache, config, jobs, tokens
from ._api import CORS, api
from ._context import context_processor, refresh
from ._crons import cron
from ._di import Context, override, provide
from ._endpoints import Request, Response, delete, get, patch, post, put, route
from ._errors import Invalid, UserError, VukaError
from ._fields import Bind, Deferred, Presence, Slot, State, Stream, Upload, Url, defer
from ._flash import flash
from ._forms import Form, FormState, RowForm, configure_forms, field
from ._guard import Redirect, Refuse, guard
from ._html import Html
from ._identity import (
    Gate,
    Throttled,
    login_failed,
    login_wait,
    refresh_user,
    require_user,
    requires,
    requires_any,
    sign_in,
    sign_out,
    users,
)
from ._limit import Limit
from ._live import Live, component, computed, live, loads
from ._onerror import ErrorContext, on_error
from ._raw import BodyError, RawRequest, RawResponse, raw
from ._reads import From, query
from ._routes import url, url_path
from ._run import publish, run
from ._stream import Event, sse, stream
from ._uploads import FormFile, UploadedFile, UploadError
from ._visitor import Visitor
from ._writes import exec  # vuka.exec, a declared write
from .cache import Cache
from .jobs import job

__all__ = [
    "CORS",
    "Bind",
    "BodyError",
    "Cache",
    "Context",
    "Deferred",
    "ErrorContext",
    "Event",
    "Form",
    "FormFile",
    "FormState",
    "From",
    "Gate",
    "Html",
    "Invalid",
    "Limit",
    "Live",
    "Presence",
    "RawRequest",
    "RawResponse",
    "Redirect",
    "Refuse",
    "Request",
    "RowForm",
    "Response",
    "Slot",
    "State",
    "Stream",
    "Throttled",
    "Upload",
    "UploadError",
    "UploadedFile",
    "Url",
    "UserError",
    "Visitor",
    "VukaError",
    "api",
    "cache",
    "config",
    "configure_forms",
    "context_processor",
    "cron",
    "defer",
    "delete",
    "exec",
    "field",
    "flash",
    "get",
    "guard",
    "job",
    "jobs",
    "live",
    "loads",
    "computed",
    "component",
    "login_failed",
    "login_wait",
    "on_error",
    "override",
    "patch",
    "post",
    "provide",
    "publish",
    "put",
    "query",
    "raw",
    "refresh",
    "refresh_user",
    "require_user",
    "requires",
    "requires_any",
    "route",
    "run",
    "sign_in",
    "sign_out",
    "sse",
    "stream",
    "tokens",
    "url",
    "url_path",
    "users",
]

__version__ = "0.3.0"


def __getattr__(name: str) -> Any:
    # vuka.Prop is reserved: naming it (vuka.Prop[int], from vuka import
    # Prop) is a startup error saying what's pending
    if name == "Prop":
        from ._fields import Prop

        Prop.__class_getitem__(None)
    if name == "graphql":
        # GraphQL (vuka.graphql): naming it loads strawberry, and loads nothing otherwise
        import importlib

        return importlib.import_module(".graphql", __name__)
    if name in ("db", "Db", "AsyncDb"):
        # the database (vuka.db): naming its types declares it, and loads nothing otherwise
        import importlib

        db = importlib.import_module(".db", __name__)
        return db if name == "db" else getattr(db, name)
    if name == "spawn":
        # reserved: a coroutine run on the event loop beyond the call that started it
        raise VukaError("vuka.spawn is reserved: background coroutines aren't in this version")
    raise AttributeError(f"module 'vuka' has no attribute {name!r}")
