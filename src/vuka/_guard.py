"""``@vuka.guard``: a check a page passes before it mounts.

A guard is a function the engine asks, with the ``guard`` call, before a
guarded page mounts — on its request, its live join and every navigation
to it — the way a Go page's ``GuardOf`` runs. It takes the call's context
first, a dict, then any parameters named after the page's URL-bound
fields or its route's path parameters::

    @vuka.guard
    def signed_in(ctx):
        if "user" not in ctx["query"]:
            return vuka.Redirect("/login?next=" + quote(ctx["url"]))

    @vuka.guard
    def owner(ctx, id: int):
        if id != 7:
            raise vuka.Refuse("forbidden", "not your account")

    @vuka.live("/accounts/{id}", guards=[signed_in, owner])
    class Account(vuka.Live):
        id: vuka.Url[int] = 0

Returning ``None`` or ``True`` passes; ``vuka.Redirect(url)`` (returned or
raised) sends the visitor there; ``vuka.Refuse(code, message)`` (returned
or raised) refuses the page — ``not_found`` answers 404, ``unauthorized``
401, ``bad_request`` 400, any other code 403 — and ``False`` is
``Refuse("forbidden")``. Anything else a guard raises is the page's error.

The context is ``{"guard", "component", "route", "url", "params",
"state", "query", "visitor"}``, each also an attribute (``ctx.visitor``):
the protocol's guard params, ``query`` the URL's query, each parameter's
first value, and ``visitor`` the browser asking (:class:`vuka.Visitor`,
read-only here) — ``ctx.visitor.get("user_id")`` is how a guard knows who
signed in. ``ctx.user`` is ``ctx.visitor.user``. Parameters after it are bound by
name from ``state`` (the URL-bound fields, converted to their kinds),
then ``params`` (the route's path parameters, as text).

A guard may be an ``async def``: it runs on the event loop (``vuka._aio``).

A parameter after the context whose annotation is a provided type
(``@vuka.provide``) or ``vuka.Context`` is injected instead — the page
handlers' rule (``vuka._di``), checked by :func:`plan` at startup::

    @vuka.guard
    def owner(ctx, id: int, accounts: Accounts):
        if not accounts.owned_by(id, ctx.user):
            raise vuka.Refuse("forbidden", "not your account")

Existing guards are untouched: the context stays first, and a parameter
without a provider-typed annotation binds from the URL as before.
"""

from __future__ import annotations

import concurrent.futures
import inspect
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import _aio
from ._errors import HandlerError, UserError, VukaError, did_you_mean, site
from ._visitor import visitor_of


class Redirect(Exception):
    """A guard's answer: the visitor goes to ``url`` instead (returned or raised)."""

    def __init__(self, url: str):
        if not isinstance(url, str) or not url:
            raise TypeError(f"vuka.Redirect: a URL is a non-empty string, not {url!r}")
        super().__init__(url)
        self.url = url


class Refuse(Exception):
    """A guard's answer: the page is refused with ``code`` and ``message`` (returned or raised)."""

    def __init__(self, code: str = "forbidden", message: str = ""):
        if not isinstance(code, str) or not code:
            raise TypeError(f"vuka.Refuse: a code is a non-empty string, not {code!r}")
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


class GuardContext(dict[str, Any]):
    """A guard's context: a dict, its keys also read as attributes (``ctx.visitor``, ``ctx.url``)."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"a guard's context has no {name!r}") from None

    @property
    def user(self) -> Any:
        """The signed-in user, as the ``@vuka.users`` loader returned it; None for anonymous."""
        v = self.get("visitor")
        return getattr(v, "user", None)


#: A wire (URL-bound) parameter's slot: the injected ones carry their type.
_WIRE = None


@dataclass
class GuardSpec:
    name: str
    func: Any
    params: list[str]  # the parameters after the context, bound by name
    defaults: dict[str, Any]
    source: str  # where it was declared, for duplicate checks and messages
    where: str = ""  # file:line
    #: each parameter's injected type (vuka.Context or a provided type) or
    #: None (URL-bound), in order, once planned; None before plan() ran
    slots: list[tuple[str, Any]] | None = None

    def call(
        self, req: dict[str, Any], container: Any = None, *, dev: bool = False
    ) -> dict[str, Any] | concurrent.futures.Future[dict[str, Any]]:
        """The guard's answer to the engine's guard call, as its result (an
        ``async def`` guard's on the event loop: a future of it). Parameters
        whose annotation is a provided type resolve from ``container``; the
        rest bind from the URL as before."""
        ctx = GuardContext(req)
        visitor = visitor_of(req, "guard")
        ctx["visitor"] = visitor
        state = req.get("state") or {}
        params = req.get("params") or {}
        query = parse_qs(urlsplit(str(req.get("url") or "")).query, keep_blank_values=True)
        ctx["query"] = {k: v[0] for k, v in query.items()}
        slots = self.slots
        if slots is None:
            if container is not None:
                plan(container.graph, {self.name: self})
                slots = self.slots
            else:
                slots = [(p, _WIRE) for p in self.params]
        if container is None and any(tp is not _WIRE for _, tp in slots):
            raise HandlerError(
                "bad_params", f"guard {self.name}: it takes injected services, but the call has no container"
            )
        args: list[Any] = []
        for p, tp in slots:
            if tp is not _WIRE:
                args.append(tp)  # resolved below, in the call's scope
            elif p in state:
                args.append(state[p])
            elif p in params:
                args.append(params[p])
            elif p in self.defaults:
                args.append(self.defaults[p])
            else:
                raise HandlerError(
                    "bad_params",
                    f"guard {self.name}: its parameter {p!r} is neither a URL-bound field of "
                    f"{req.get('component')} nor a path parameter of {req.get('route')}",
                )
        injected = [i for i, (_, tp) in enumerate(slots) if tp is not _WIRE]
        from ._di import CallScope, Context

        url = req.get("url")
        call_ctx = Context(
            call="guard",
            url=url if isinstance(url, str) else None,
            params=dict(params) if isinstance(params, dict) else {},
            dev=dev,
            visitor=visitor,
        )
        if _aio.is_async(self.func):
            return _aio.submit(self._acall(ctx, args, injected, container, call_ctx))
        scope = CallScope(call_ctx)
        try:
            for i in injected:
                args[i] = container._resolve(args[i], scope)
            try:
                out = self.func(ctx, *args)
            except (Redirect, Refuse) as e:
                out = e
            out = answer(self.name, out, self.func)
        except BaseException as e:
            scope.close(e)
            raise
        scope.close(None)
        return out

    async def _acall(
        self, ctx: dict[str, Any], args: list[Any], injected: list[int], container: Any, call_ctx: Any
    ) -> dict[str, Any]:
        from ._di import CallScope

        scope = CallScope(call_ctx)
        try:
            for i in injected:
                args[i] = await container._aresolve(args[i], scope)
            try:
                out = await self.func(ctx, *args)
            except (Redirect, Refuse) as e:
                out = e
            out = answer(self.name, out, self.func)
        except BaseException as e:
            await scope.aclose(e)
            raise
        await scope.aclose(None)
        return out


def answer(name: str, out: Any, func: Any = None) -> dict[str, Any]:
    """A guard's return value as the guard call's result."""
    if out is None or out is True:
        return {"ok": True}
    if out is False:
        return {"error": {"code": "forbidden", "message": ""}}
    if isinstance(out, Redirect):
        return {"redirect": out.url}
    if isinstance(out, Refuse):
        return {"error": {"code": out.code, "message": out.message}}
    where = site(func) if func is not None else None
    raise UserError(
        f"the guard {name}{f' ({where})' if where else ''} returned {type(out).__name__} {out!r}: "
        "return None or True (pass), False, vuka.Redirect(url) or vuka.Refuse(code, message)",
        where=where,
    )


#: Every guard, by name.
registry: dict[str, GuardSpec] = {}


# -- dependency injection ------------------------------------------------


def plan(graph: Any, guards: dict[str, GuardSpec]) -> None:
    """Each guard's parameters after the context checked against the
    providers — the page handlers' rule (``vuka._di``): a parameter whose
    annotation is a provided type or ``vuka.Context`` is injected, a class
    annotation nothing converts a URL value into and no provider gives is a
    startup error, and the rest stay URL-bound by name."""
    from ._di import Context, _dependency_only, _hints, _strip

    for g in guards.values():
        owner = f"the guard {g.name}"
        where = g.where or g.source
        hints = _hints(g.func, where, owner)
        slots: list[tuple[str, Any]] = []
        for p in g.params:
            tp = _strip(hints.get(p, inspect.Parameter.empty))
            if tp is inspect.Parameter.empty:
                slots.append((p, _WIRE))
            elif tp is Context or (isinstance(tp, type) and tp in graph.providers):
                slots.append((p, tp))
            elif _dependency_only(tp):
                raise VukaError(f"{where}: {owner}'s parameter {p}: {graph._missing(tp)}")
            else:
                slots.append((p, _WIRE))
        if not _aio.is_async(g.func):
            checked = [
                (inspect.Parameter(p, inspect.Parameter.POSITIONAL_OR_KEYWORD), tp)
                for p, tp in slots
                if tp is not _WIRE
            ]
            if checked:
                graph._check_sync_handler(where, owner, checked)
        g.slots = slots


def guard(func: Any = None, *, name: str | None = None):
    """Declare a guard: ``@vuka.guard`` or ``@vuka.guard(name="…")`` on a function.

    The guard's name — the function's, else ``name`` — is how pages and
    the manifest name it; names are app-wide.
    """
    if func is None:
        return lambda f: guard(f, name=name)
    if not isinstance(func, types.FunctionType):
        raise VukaError(f"@vuka.guard on {func!r}: a guard is a plain function: def name(ctx): …")
    gname = name or func.__name__
    if not _is_name(gname):
        raise VukaError(f"@vuka.guard on {func.__name__}: {gname!r} isn't a guard's name (letters, digits, _, - and /)")
    if inspect.isasyncgenfunction(func):
        raise VukaError(f"@vuka.guard on {gname}: it is an async generator; a guard is a def or an async def")
    sig = inspect.signature(func)
    ps = list(sig.parameters.values())
    if not ps or ps[0].kind not in (ps[0].POSITIONAL_ONLY, ps[0].POSITIONAL_OR_KEYWORD):
        raise VukaError(f"@vuka.guard on {gname}: a guard takes the call's context first: def {gname}(ctx, …)")
    names, defaults = [], {}
    for p in ps[1:]:
        if p.kind not in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            raise VukaError(
                f"@vuka.guard on {gname}: {p.name!r}: a guard's parameters after the context are named, "
                "each a URL-bound field or a path parameter of the page it guards"
            )
        names.append(p.name)
        if p.default is not p.empty:
            defaults[p.name] = p.default
    source = f"{getattr(func, '__module__', '?')}.{func.__qualname__}"
    code = getattr(func, "__code__", None)
    where = f"{Path(code.co_filename).name}:{code.co_firstlineno}" if code else source
    old = registry.get(gname)
    if old is not None and old.source != source:
        raise VukaError(
            f"@vuka.guard on {func.__qualname__} ({where}): the guard name {gname} is taken by {old.source}"
        )
    spec = GuardSpec(name=gname, func=func, params=names, defaults=defaults, source=source, where=where)
    registry[gname] = spec
    func.__vuka_guard__ = spec  # type: ignore[attr-defined]
    return func


def name_of(g: Any, where: str) -> str:
    """The name a page's ``guards=`` item stands for: a decorated function's, or a name."""
    if isinstance(g, str):
        return g
    spec = getattr(g, "__vuka_guard__", None)
    if isinstance(spec, GuardSpec):
        return spec.name
    raise VukaError(f"{where}: guards are functions decorated with @vuka.guard, or their names, not {g!r}")


def check_names(names: tuple[str, ...], where: str) -> None:
    """Every guard a page names is declared."""
    for n in names:
        if n not in registry:
            raise VukaError(f"{where}: no guard named {n}{did_you_mean(n, registry)} (declare it with @vuka.guard)")


def _is_name(s: str) -> bool:
    if not s or not (s[0].isalpha() or s[0] == "_") or not s.isascii():
        return False
    return all(c.isalnum() or c in "_-/" for c in s)
