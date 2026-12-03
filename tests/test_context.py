"""@vuka.context_processor and vuka.refresh: the SDK's side of vuka-lang/web#181 —
the manifest's context, the startup checks of every read, the context call,
and a handler's refresh in its result."""

import asyncio
import dataclasses
import json
import types
from typing import TypedDict

import pytest

import vuka
from vuka import VukaError, _context, _di
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._worker import Worker


@pytest.fixture(autouse=True)
def clean_processors():
    saved = dict(_context.registry)
    _context.registry.clear()
    yield
    _context.registry.clear()
    _context.registry.update(saved)


@dataclasses.dataclass
class Site:
    title: str
    year: int


class Cart(TypedDict):
    count: int


def ir_of(*paths):
    """A page's IR reading each path."""
    return {
        "s": ["<p>"] + ["|"] * (len(paths) - 1) + ["</p>"],
        "d": [{"t": "v", "p": list(p), "esc": "text"} for p in paths],
    }


class Compiler:
    """Every page compiles to ``ir``; records the keyword arguments it was given."""

    takes_context = True

    def __init__(self, ir, layouts=None):
        self.ir, self.layouts, self.kwargs = ir, layouts or {}, []

    def __call__(self, markup, filename, display, *, layout=False, **kw):
        self.kwargs.append((filename, layout, kw))
        return self.layouts[filename[: -len(".vuka.html")]] if layout else self.ir


PAGE = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    count: int = 0
    page: int = 1

    def add(self):
        self.count += 1
"""


def site_and_cart():
    @vuka.context_processor
    def site() -> Site:
        return Site("Shop", 2026)

    @vuka.context_processor("cart")
    def cart_of(ctx: vuka.Context) -> Cart:
        return {"count": len(ctx.visitor or ())}

    return site, cart_of


# -- the decorator ------------------------------------------------------------


def test_the_decorator_forms_and_fields():
    site_and_cart()

    @vuka.context_processor(name="prefs", personal=False)
    def anything() -> dict:
        return {}

    @vuka.context_processor
    def bare():
        return {}

    r = _context.registry
    assert r["site"].fields == ("title", "year") and not r["site"].personal
    assert r["cart"].fields == ("count",) and r["cart"].personal  # reads ctx.visitor
    assert r["prefs"].fields is None and r["bare"].fields is None
    assert _context.manifest(r) == [
        {"name": "bare"},
        {"name": "cart", "fields": ["count"], "personal": True},
        {"name": "prefs"},
        {"name": "site", "fields": ["title", "year"]},
    ]


def test_personal_by_what_it_reads():
    @vuka.context_processor
    def plain(ctx: vuka.Context) -> dict:
        return {"url": ctx.url}

    @vuka.context_processor
    def who(ctx: vuka.Context) -> dict:
        return {"id": ctx.user}

    @vuka.context_processor(personal=True)
    def told() -> dict:
        return {}

    r = _context.registry
    assert not r["plain"].personal and r["who"].personal and r["told"].personal


def test_the_decorator_refuses():
    with pytest.raises(
        VukaError, match=r"test_context.py:\d+: @vuka.context_processor on .*request: request is a built-in variable"
    ):

        @vuka.context_processor
        def request() -> dict:
            return {}

    @vuka.context_processor
    def site() -> dict:
        return {}

    with pytest.raises(VukaError, match=r"the template variable site is given by .*site \(test_context.py:\d+\) too"):

        @vuka.context_processor("site")
        def other() -> dict:
            return {}

    with pytest.raises(VukaError, match=r"it returns int; a processor returns a dataclass, a TypedDict"):

        @vuka.context_processor
        def number() -> int:
            return 1

    with pytest.raises(VukaError, match=r"'9x' isn't a template variable's name"):
        vuka.context_processor("9x")(lambda: {})


# -- the manifest and the startup checks ---------------------------------------


def test_the_manifest_and_caps(write_page, tmp_path):
    site_and_cart()
    write_page("index", PAGE)
    c = Compiler(ir_of(["site", "title"], ["cart", "count"], ["count"], ["page"], ["request", "path"]))
    app = load_app(tmp_path / "pages", c)
    assert app.manifest["context"] == [
        {"name": "cart", "fields": ["count"], "personal": True},
        {"name": "site", "fields": ["title", "year"]},
    ]
    assert "context" in app.caps()
    filename, layout, kw = c.kwargs[0]
    assert json.loads(kw["context"]) == app.manifest["context"] and kw["state"] == ["count", "page"]
    json.dumps(app.manifest)


def test_without_processors_nothing_changes(write_page, tmp_path):
    write_page("index", PAGE)
    c = Compiler(ir_of(["count"], ["request", "path"], ["csrfToken"]))
    app = load_app(tmp_path / "pages", c)
    assert "context" not in app.manifest and "context" not in app.caps()
    assert c.kwargs[0][2] == {}  # no -context for a vuka that may not take it


@pytest.mark.parametrize(
    "path, message",
    [
        (
            ["site", "titel"],
            r'index.vuka.html:\d+: the markup reads site.titel, but the template variable site has no field titel \(its fields: title, year\) \(did you mean "title"\?\)',
        ),
        (["sit", "title"], r'the markup reads sit.title, but sit isn\'t a field of Index \(did you mean "site"\?\)'),
        (["request", "pth"], r'the template variable request has no field pth .*did you mean "path"'),
        (["csrfToken", "value"], r"the template variable csrfToken has no fields"),
    ],
)
def test_reads_are_checked(write_page, tmp_path, path, message):
    site_and_cart()
    write_page("index", PAGE, "<p>{" + ".".join(path) + "}</p>\n")
    with pytest.raises(VukaError, match=message):
        load_app(tmp_path / "pages", Compiler(ir_of(path)))


def test_a_field_named_like_a_variable_wins(write_page, tmp_path):
    write_page("index", PAGE)
    load_app(tmp_path / "pages", Compiler(ir_of(["page", "anything"])))  # Index.page, not the built-in


def test_a_layout_reads_variables(write_page, tmp_path):
    site_and_cart()
    write_page("index", PAGE)
    layout_dir = tmp_path / "layouts"
    layout_dir.mkdir()
    (layout_dir / "default.vuka.html").write_text("<div>{site.title}{children}</div>\n")
    good = {"s": ["<div>", "", "</div>"], "d": [{"t": "v", "p": ["site", "title"], "esc": "text"}, {"t": "slot"}]}
    app = load_app(tmp_path / "pages", Compiler(ir_of(["count"]), {"default": good}))
    assert app.layouts["default"].reads(_context.variables(app.processors)) == []
    bad = {"s": ["<div>", "", "</div>"], "d": [{"t": "v", "p": ["site", "owner"], "esc": "text"}, {"t": "slot"}]}
    (layout_dir / "default.vuka.html").write_text("<div>{site.owner}{children}</div>\n")
    with pytest.raises(
        VukaError,
        match=r"default.vuka.html:1: the markup reads site.owner, but the template variable site has no field owner",
    ):
        load_app(tmp_path / "pages", Compiler(ir_of(["count"]), {"default": bad}))


def test_a_processor_needing_what_nothing_provides(write_page, tmp_path):
    class Carts:
        pass

    @vuka.context_processor
    def cart(carts: Carts) -> dict:
        return {}

    write_page("index", PAGE)
    with pytest.raises(
        VukaError,
        match=r"test_context.py:\d+: the context processor cart's parameter carts: Carts isn't a provided type",
    ):
        load_app(tmp_path / "pages", Compiler(ir_of(["count"])))


# -- the context call ---------------------------------------------------------


class Carts:
    def __init__(self):
        self.items = {"v1": 3}


def worker_for(write_page, tmp_path):
    write_page("index", PAGE)
    app = load_app(tmp_path / "pages", Compiler(ir_of(["count"])))
    return Worker(app.components, container=_di.Container(app.graph), processors=app.processors)


def test_the_context_call(write_page, tmp_path):
    @vuka.provide
    def carts() -> Carts:
        return Carts()

    site_and_cart()

    @vuka.context_processor
    def basket(ctx: vuka.Context, carts: Carts) -> Cart:
        assert ctx.call == "context" and ctx.session is None
        return {"count": carts.items[ctx.params["id"]]}

    @vuka.context_processor
    async def slow() -> dict:
        await asyncio.sleep(0)
        return {"ok": True, "at": (1, 2)}

    w = worker_for(write_page, tmp_path)
    assert w.handle("context", {"name": "site", "url": "/", "params": {}}) == {
        "values": {"title": "Shop", "year": 2026}
    }
    assert w.handle("context", {"name": "basket", "url": "/c/v1", "params": {"id": "v1"}}) == {"values": {"count": 3}}
    assert w.handle("context", {"name": "slow", "url": "/", "params": {}}).result(5) == {
        "values": {"ok": True, "at": [1, 2]}
    }
    with pytest.raises(HandlerError, match=r"no context processor 'sight' \(did you mean \"site\"\?\)"):
        w.handle("context", {"name": "sight"})


def test_a_processor_returning_another_field(write_page, tmp_path):
    @vuka.context_processor
    def cart() -> Cart:
        return {"count": 1, "total": 2}  # type: ignore[typeddict-unknown-key]

    w = worker_for(write_page, tmp_path)
    with pytest.raises(vuka.UserError, match=r"returned the field 'total', which its type doesn't declare"):
        w.handle("context", {"name": "cart", "params": {}})


# -- refresh -----------------------------------------------------------------


REFRESHING = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    count: int = 0

    def mount(self):
        vuka.refresh("cart")

    def add(self):
        self.count += 1
        vuka.refresh("cart")
        vuka.refresh("cart")

    async def later(self):
        vuka.refresh("cart")

    def typo(self):
        vuka.refresh("crat")

    def builtin(self):
        vuka.refresh("request")
"""


def test_refresh_in_a_result(write_page, tmp_path):
    @vuka.context_processor
    def cart() -> Cart:
        return {"count": 0}

    write_page("index", REFRESHING)
    app = load_app(tmp_path / "pages", Compiler(ir_of(["count"], ["cart", "count"])))
    w = Worker(app.components, container=_di.Container(app.graph), processors=app.processors)
    assert w.handle("mount", {"component": "Index", "session": "s", "state": {}}) == {
        "state": {"count": 0},
        "subscribe": [],
    }
    r = w.handle("event", {"component": "Index", "session": "s", "state": {"count": 0}, "event": "add", "args": []})
    assert r["state"] == {"count": 1} and r["refresh"] == ["cart"]
    r = w.handle(
        "event", {"component": "Index", "session": "s", "state": {"count": 1}, "event": "later", "args": []}
    ).result(5)
    assert r["refresh"] == ["cart"]
    with pytest.raises(
        VukaError, match=r'vuka.refresh\(\'crat\'\): no context processor gives crat \(did you mean "cart"\?\)'
    ):
        w.handle("event", {"component": "Index", "session": "s", "state": {}, "event": "typo", "args": []})
    with pytest.raises(VukaError, match=r"request is a built-in variable"):
        w.handle("event", {"component": "Index", "session": "s", "state": {}, "event": "builtin", "args": []})
    with pytest.raises(VukaError, match=r"vuka.refresh is called in a page's handler"):
        vuka.refresh("cart")


def test_messages_is_a_built_in():
    """The engine's flash messages are a built-in variable: every page and
    layout reads them, and no processor takes the name."""
    assert "messages" in _context.BUILTINS and _context.BUILTINS["messages"] is None
    with pytest.raises(VukaError, match=r"messages is a built-in variable"):

        @vuka.context_processor
        def messages() -> dict:
            return {}


def test_ctx_is_reserved():
    """ctx, the signed-in visitor, is a built-in: no processor, and no page
    field, takes its name (E0394)."""
    from vuka import _ir

    assert _context.BUILTINS["ctx"] == ("user",)
    with pytest.raises(VukaError, match=r"ctx is the engine's template built-in.*\(E0394\)"):

        @vuka.context_processor
        def ctx() -> dict:
            return {}

    spec = types.SimpleNamespace(name="Orders", fields={"ctx": object()})
    with pytest.raises(VukaError, match=r"Orders declares a field ctx.*\(E0394\).*ctx\.user"):
        _ir.check(spec, {"s": [""], "d": []}, "orders.vuka.html", "")
