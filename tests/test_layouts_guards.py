"""Layouts (layouts/ beside pages/) and guards (@vuka.guard): the SDK's side of
vuka-lang/web#164 — the manifest's layouts, chains and guards, and the guard call."""

import json
from pathlib import Path

import pytest

from vuka import Redirect, Refuse, UserError, VukaError, guard
from vuka import _guard
from vuka._app import load_app
from vuka._errors import HandlerError
from vuka._watch import Changes, plan
from vuka._worker import Worker

PAGE_IR = {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["title"], "esc": "text"}]}
SITE_IR = {
    "s": ['<div class="site"><h1>', "</h1><main>", "</main></div>"],
    "d": [{"t": "v", "p": ["title"], "esc": "text"}, {"t": "slot"}],
}
PANEL_IR = {"s": ['<section class="panel">', "</section>"], "d": [{"t": "slot"}]}


@pytest.fixture(autouse=True)
def clean_guards():
    saved = dict(_guard.registry)
    _guard.registry.clear()
    yield
    _guard.registry.clear()
    _guard.registry.update(saved)


class Compiler:
    """Pages compile to PAGE_IR; each layout to its IR by file name. Records what it was asked."""

    def __init__(self, layouts=None):
        self.layouts = layouts or {}
        self.calls = []

    def __call__(self, markup, filename, display, *, layout=False):
        self.calls.append((filename, layout))
        if layout:
            return self.layouts[filename[: -len(".vuka.html")]]
        return PAGE_IR


@pytest.fixture
def write_layout(tmp_path):
    def write(rel: str, markup: str = "<div>{children}</div>\n") -> Path:
        p = tmp_path / "layouts" / f"{rel}.vuka.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(markup)
        return p

    return write


PAGE = """
import vuka

@vuka.live({args})
class {name}(vuka.Live):
    title: str = "t"
"""


def page(write_page, rel, name, args=""):
    write_page(rel, PAGE.format(args=args, name=name))


# -- layouts ----------------------------------------------------------------


def test_layouts_in_the_manifest(write_page, write_layout, tmp_path):
    page(write_page, "index", "Index", '"/"')
    page(write_page, "admin", "Admin", '"/admin", layout=("default", "admin/panel")')
    page(write_page, "bare", "Bare", '"/bare", layout=None')
    write_layout("default")
    write_layout("admin/panel")
    c = Compiler({"default": SITE_IR, "panel": PANEL_IR})
    app = load_app(tmp_path / "pages", c)
    m = app.manifest
    assert m["layouts"] == [{"name": "admin/panel", "ir": PANEL_IR}, {"name": "default", "ir": SITE_IR}]
    routes = {r["path"]: r for r in m["routes"]}
    assert routes["/"] == {"path": "/", "component": "Index", "layouts": ["default"]}
    assert routes["/admin"]["layouts"] == ["default", "admin/panel"]
    assert "layouts" not in routes["/bare"]
    assert sorted(f for f, layout in c.calls if layout) == ["default.vuka.html", "panel.vuka.html"]
    assert app.caps() == ["layouts"]
    assert app.layouts["default"].reads() == ["title"]
    json.dumps(m)  # the manifest is JSON


def test_without_layouts_the_manifest_is_as_before(write_page, tmp_path):
    page(write_page, "index", "Index", '"/"')
    app = load_app(tmp_path / "pages", Compiler())
    assert "layouts" not in app.manifest and app.manifest["routes"] == [{"path": "/", "component": "Index"}]
    assert app.caps() == []


def test_a_named_layout_that_isnt_there(write_page, write_layout, tmp_path):
    page(write_page, "index", "Index", '"/", layout="sight"')
    write_layout("site")
    with pytest.raises(VukaError, match=r'index.vuka.html:4: no layout named sight \(did you mean "site"\?\)'):
        load_app(tmp_path / "pages", Compiler({"site": SITE_IR}))


def test_a_layout_reading_what_the_page_lacks(write_page, write_layout, tmp_path):
    page(write_page, "index", "Index", '"/"')
    write_layout("default", "<div>{user}{children}</div>\n")
    ir = {"s": ["<div>", "", "</div>"], "d": [{"t": "v", "p": ["user", "name"], "esc": "text"}, {"t": "slot"}]}
    with pytest.raises(VukaError, match=r"default.vuka.html: the layout reads user, but user isn't a field of Index"):
        load_app(tmp_path / "pages", Compiler({"default": ir}))


def test_a_layout_is_markup_alone(write_page, write_layout, tmp_path):
    page(write_page, "index", "Index", '"/"')
    write_layout("default", '<script lang="python">\nx = 1\n</script>\n<div>{children}</div>\n')
    with pytest.raises(VukaError, match="a layout is markup alone"):
        load_app(tmp_path / "pages", Compiler({"default": SITE_IR}))


def test_a_layout_without_its_slot(write_page, write_layout, tmp_path):
    page(write_page, "index", "Index", '"/"')
    write_layout("default", "<div></div>\n")
    with pytest.raises(VukaError, match=r"writes \{children\}, once"):
        load_app(tmp_path / "pages", Compiler({"default": PAGE_IR}))


def test_layout_argument_checked():
    import vuka

    with pytest.raises(VukaError, match="layout is a layout's name"):

        @vuka.live("/", layout=3)
        class P(vuka.Live):
            pass


def test_unchanged_layouts_are_kept_on_rebuild(write_page, write_layout, tmp_path):
    page(write_page, "index", "Index", '"/"')
    write_layout("default")
    c = Compiler({"default": SITE_IR})
    first = load_app(tmp_path / "pages", c)
    c.calls.clear()
    again = load_app(tmp_path / "pages", c, previous=first, changed=[])
    assert [x for x in c.calls if x[1]] == [] and again.layouts["default"] is first.layouts["default"]


def test_a_layout_change_is_a_page_rebuild(tmp_path):
    (tmp_path / "pages").mkdir()
    lay = tmp_path / "layouts" / "default.vuka.html"
    p = plan(Changes(modified={lay}), pages_dir=tmp_path / "pages", main_file=None)
    assert p is not None and p.kind == "pages"


# -- guards -------------------------------------------------------------------


def test_guard_answers():
    @guard
    def g(ctx, id: int, room="lobby"):
        if id == 1:
            return None
        if id == 2:
            return vuka_redirect()
        if id == 3:
            raise Refuse("not_found", "no such thing")
        if id == 4:
            return False
        if id == 5:
            raise Redirect("/elsewhere")
        if id == 6:
            assert ctx["query"] == {"user": "ann"} and room == "r9"
            return True
        return "nope"

    def vuka_redirect():
        return Redirect("/login")

    spec = _guard.registry["g"]
    req = {"guard": "g", "component": "C", "route": "/c/{id}", "url": "/c/1?user=ann", "params": {"room": "r9"}}
    assert spec.call({**req, "state": {"id": 1}}) == {"ok": True}
    assert spec.call({**req, "state": {"id": 2}}) == {"redirect": "/login"}
    assert spec.call({**req, "state": {"id": 3}}) == {"error": {"code": "not_found", "message": "no such thing"}}
    assert spec.call({**req, "state": {"id": 4}}) == {"error": {"code": "forbidden", "message": ""}}
    assert spec.call({**req, "state": {"id": 5}}) == {"redirect": "/elsewhere"}
    assert spec.call({**req, "state": {"id": 6}}) == {"ok": True}
    with pytest.raises(UserError, match="returned str 'nope'"):
        spec.call({**req, "state": {"id": 7}})
    with pytest.raises(HandlerError, match="'id' is neither a URL-bound field of C nor a path parameter"):
        spec.call({**req, "state": {}})


def test_guard_declarations_checked():
    with pytest.raises(VukaError, match="takes the call's context first"):

        @guard
        def none():
            pass

    with pytest.raises(VukaError, match="is an async generator"):

        @guard
        async def slow(ctx):
            yield

    with pytest.raises(VukaError, match="parameters after the context are named"):

        @guard
        def star(ctx, *rest):
            pass

    @guard(name="admin")
    def first(ctx):
        pass

    with pytest.raises(VukaError, match="the guard name admin is taken"):

        @guard(name="admin")
        def second(ctx):
            pass


def test_guards_in_the_manifest_and_the_worker(write_page, tmp_path):
    write_page(
        "account",
        """
        import vuka

        @vuka.guard
        def signed_in(ctx):
            if "user" not in ctx["query"]:
                return vuka.Redirect("/login")

        @vuka.guard
        def owner(ctx, id: int):
            if id != 7:
                raise vuka.Refuse("forbidden", "not your account")

        @vuka.live("/accounts/{id}", guards=[signed_in, "owner"])
        class Account(vuka.Live):
            title: str = "t"
            id: vuka.Url[int] = 0
        """,
    )
    app = load_app(tmp_path / "pages", Compiler())
    assert app.manifest["routes"] == [
        {"path": "/accounts/{id}", "component": "Account", "guards": ["signed_in", "owner"]}
    ]
    assert app.caps() == ["guards"] and sorted(app.guards) == ["owner", "signed_in"]
    w = Worker(app.components, guards=app.guards)
    base = {"component": "Account", "route": "/accounts/{id}", "params": {"id": "7"}}
    assert w.handle("guard", {**base, "guard": "signed_in", "url": "/accounts/7", "state": {"id": 7}}) == {
        "redirect": "/login"
    }
    assert w.handle("guard", {**base, "guard": "owner", "url": "/accounts/8?user=a", "state": {"id": 8}}) == {
        "error": {"code": "forbidden", "message": "not your account"}
    }
    assert w.handle("guard", {**base, "guard": "owner", "url": "/accounts/7?user=a", "state": {"id": 7}}) == {
        "ok": True
    }
    with pytest.raises(HandlerError, match="no guard 'ownr'"):
        w.handle("guard", {**base, "guard": "ownr", "url": "/", "state": {}})


def test_a_page_naming_an_undeclared_guard(write_page, tmp_path):
    page(write_page, "index", "Index", '"/", guards=["signed_in"]')
    with pytest.raises(VukaError, match=r"index.vuka.html:4: no guard named signed_in \(declare it with @vuka.guard\)"):
        load_app(tmp_path / "pages", Compiler())


def test_guards_argument_checked():
    import vuka

    with pytest.raises(VukaError, match="guards are functions decorated with @vuka.guard"):

        @vuka.live("/", guards=[lambda ctx: None])
        class P(vuka.Live):
            pass
