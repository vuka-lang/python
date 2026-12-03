"""Flash messages (vuka.flash) and error pages (errors/ beside pages/): the
SDK's side of vuka-lang/web#168 — results carrying "flash", the manifest's
"errors"."""

from pathlib import Path

import pytest

import vuka
from vuka import VukaError, _endpoints, _guard
from vuka._app import load_app
from vuka._watch import Changes, plan, watched
from vuka._worker import Worker

PAGE_IR = {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["title"], "esc": "text"}]}
MESSAGES_IR = {
    "s": ["<ul>", "</ul>"],
    "d": [
        {
            "t": "for",
            "over": ["messages"],
            "as": "m",
            "tree": {"s": ["<li>", "</li>"], "d": [{"t": "v", "p": ["m", "text"], "esc": "text"}]},
        }
    ],
}
ERROR_IR = {
    "s": ["<h1>", " ", "</h1><p>", "</p>"],
    "d": [
        {"t": "v", "p": ["status"], "esc": "text"},
        {"t": "v", "p": ["statusText"], "esc": "text"},
        {"t": "v", "p": ["message"], "esc": "text"},
    ],
}


@pytest.fixture(autouse=True)
def clean_registries():
    guards, eps = dict(_guard.registry), dict(_endpoints._registry)
    yield
    _guard.registry.clear()
    _guard.registry.update(guards)
    _endpoints._registry.clear()
    _endpoints._registry.update(eps)


class Compiler:
    """Pages compile to ``page``; error pages to their IR by file name."""

    def __init__(self, errors=None, page=PAGE_IR):
        self.errors = errors or {}
        self.page = page

    def __call__(self, markup, filename, display, *, layout=False):
        name = filename[: -len(".vuka.html")]
        return self.errors.get(name, self.page)


@pytest.fixture
def write_error(tmp_path):
    def write(rel: str, markup: str = "<h1>{status}</h1>\n") -> Path:
        p = tmp_path / "errors" / f"{rel}.vuka.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(markup)
        return p

    return write


PAGE = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    title: str = "t"
    n: int = 0

    def mount(self):
        vuka.flash("Welcome")

    def save(self):
        self.n += 1
        vuka.flash("Saved", level="success")

    async def later(self):
        vuka.flash("Later", level="info")

    def quiet(self):
        pass

    def with_ctx(self, ctx: vuka.Context):
        ctx.flash("From the context", "warning")
"""


# -- error pages ----------------------------------------------------------------


def test_error_pages_in_the_manifest(write_page, write_error, tmp_path):
    write_page("index", PAGE)
    write_error("404")
    write_error("default")
    write_error("500")
    app = load_app(tmp_path / "pages", Compiler({"404": ERROR_IR, "500": ERROR_IR, "default": ERROR_IR}))
    assert app.manifest["errors"] == [
        {"status": 404, "ir": ERROR_IR},
        {"status": 500, "ir": ERROR_IR},
        {"ir": ERROR_IR},
    ]
    assert app.caps() == ["errors"]


def test_without_error_pages_the_manifest_is_as_before(write_page, tmp_path):
    write_page("index", PAGE)
    app = load_app(tmp_path / "pages", Compiler())
    assert "errors" not in app.manifest and app.caps() == []


@pytest.mark.parametrize(
    "name,markup,ir,want",
    [
        ("notfound", "<p/>", ERROR_IR, "an error page is named by the status it answers"),
        ("302", "<p/>", ERROR_IR, "an error page is named by the status it answers"),
        ("404", '<script lang="python">\nx = 1\n</script>\n<p/>', ERROR_IR, "an error page is markup alone"),
        ("404", "<p/>", PAGE_IR, "an error page reads status, statusText, message, not title"),
        ("404", "<p/>", MESSAGES_IR, "not messages"),
        ("404", "<p/>", {"s": ["<button", "></button>"], "d": [{"t": "send", "event": "go"}]}, "binds no events"),
    ],
)
def test_error_page_errors(write_page, write_error, tmp_path, name, markup, ir, want):
    write_page("index", PAGE)
    write_error(name, markup)
    with pytest.raises(VukaError, match=want):
        load_app(tmp_path / "pages", Compiler({name: ir}))


def test_error_pages_sit_in_errors_itself(write_page, write_error, tmp_path):
    write_page("index", PAGE)
    write_error("admin/404")
    with pytest.raises(VukaError, match="error pages sit in errors/ itself"):
        load_app(tmp_path / "pages", Compiler({"404": ERROR_IR}))


def test_error_pages_are_watched(write_page, write_error, tmp_path):
    write_page("index", PAGE)
    p = write_error("404").resolve()
    assert p in watched(tmp_path / "pages", tmp_path)
    got = plan(Changes(modified={p}), pages_dir=tmp_path / "pages", main_file=None)
    assert got is not None and got.kind == "pages"


# -- messages -------------------------------------------------------------------


def test_pages_read_messages(write_page, tmp_path):
    write_page("index", PAGE)
    load_app(tmp_path / "pages", Compiler(page=MESSAGES_IR))  # messages isn't a field: the engine gives it


def test_flash_in_results(write_page, tmp_path):
    write_page("index", PAGE)
    app = load_app(tmp_path / "pages", Compiler())
    w = Worker(app.components)
    base = {"component": "Index", "session": "s1", "url": "/"}
    assert w.handle("mount", {**base, "state": {}})["flash"] == [{"level": "info", "text": "Welcome"}]
    r = w.handle("event", {**base, "state": {"title": "t", "n": 0}, "event": "save", "args": []})
    assert r["state"]["n"] == 1 and r["flash"] == [{"level": "success", "text": "Saved"}]
    assert "flash" not in w.handle("event", {**base, "state": {"title": "t", "n": 0}, "event": "quiet", "args": []})
    r = w.handle("event", {**base, "state": {"title": "t", "n": 0}, "event": "with_ctx", "args": []})
    assert r["flash"] == [{"level": "warning", "text": "From the context"}]
    # an async handler's flash, from the event loop
    r = w.handle("event", {**base, "state": {"title": "t", "n": 0}, "event": "later", "args": []})
    assert r.result(timeout=5)["flash"] == [{"level": "info", "text": "Later"}]


def test_flash_from_guards_and_endpoints():
    @vuka.guard
    def signed_in(ctx):
        vuka.flash("Sign in first", level="warning")
        return vuka.Redirect("/login")

    @vuka.guard
    async def later(ctx):
        vuka.flash("Checked")

    @vuka.post("/orders")
    def create_order():
        vuka.flash("Order placed", level="success")
        return vuka.Response(303, headers={"Location": "/"})

    w = Worker({}, guards=dict(_guard.registry))
    req = {"component": "C", "route": "/", "url": "/", "params": {}, "state": {}}
    assert w.handle("guard", {**req, "guard": "signed_in"}) == {
        "redirect": "/login",
        "flash": [{"level": "warning", "text": "Sign in first"}],
    }
    assert w.handle("guard", {**req, "guard": "later"}).result(timeout=5) == {
        "ok": True,
        "flash": [{"level": "info", "text": "Checked"}],
    }
    r = w.handle("request", {"method": "POST", "endpoint": "/orders", "url": "/orders"})
    assert r["status"] == 303 and r["flash"] == [{"level": "success", "text": "Order placed"}]


def test_flash_checked():
    with pytest.raises(VukaError, match="vuka.flash outside a handler"):
        vuka.flash("nobody hears")
    with pytest.raises(TypeError, match="the text is a non-empty string"):
        vuka.flash("")
    with pytest.raises(TypeError, match="the level is a non-empty string"):
        vuka.flash("x", level="")
