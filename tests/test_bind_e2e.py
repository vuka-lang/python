"""Bound fields and element reads end to end (vuka-lang/vuka#639): the
search example through the real engine and compiler.

A write of a bound field is the engine's: a page without ``on_change``
(the greeting) runs no Python for it, and a page with one (the search
box) runs it exactly once per write. Runs when the engine and the
compiler are found as vuka.run() finds them (the requires_engine mark).
"""

import json
import threading
from pathlib import Path

import pytest

import vuka.testing
from vuka import _worker

pytestmark = vuka.testing.requires_engine

SEARCH = Path(__file__).resolve().parent.parent / "examples" / "search"


@pytest.fixture
def calls(monkeypatch):
    """Every call the engine makes of the app's Python, as (method, component)."""
    seen: list[tuple[str, str]] = []
    lock = threading.Lock()
    handle = _worker.Worker.handle

    def recording(self, method, params):
        with lock:
            seen.append((method, params.get("component", "") if isinstance(params, dict) else ""))
        return handle(self, method, params)

    monkeypatch.setattr(_worker.Worker, "handle", recording)
    return seen


@pytest.fixture
def app(calls):
    with vuka.testing.start(SEARCH, name="search") as a:
        yield a


def test_manifest_declares_binds_and_caps(app):
    comps = {c["name"]: c for c in json.loads((app._tmp / "manifest.json").read_text())["components"]}
    assert comps["Search"]["state"]["q"] == {"kind": "string", "url": "q", "bind": {"debounce": 250}}
    assert comps["Search"]["on_change"] is True
    assert comps["Greet"]["state"]["name"] == {"kind": "string", "bind": {"debounce": 300}}
    assert "on_change" not in comps["Greet"]


def test_bound_input_without_on_change_runs_no_python(app, calls):
    live = app.join("/greet")
    box = live.find("main.greet input")
    assert box.attr("value") == "world"
    assert '{"ms":300}' in box.attr("data-vk-js-input")
    assert live.find("p.hello").text == "Hello, world!"
    mounted = list(calls)
    assert [m for m, _ in mounted] == ["mount"]

    for typed in ("A", "Ad", "Ada"):
        live.type("name", typed)
        assert live.find("p.hello").text == f"Hello, {typed}!"
    live.type("loud", "true")
    assert live.find("p.loud").text == "LOUD"
    live.type("loud", "false")
    assert live.find("p.loud") is None
    assert calls == mounted, f"the engine called Python for a bound write: {calls[len(mounted) :]}"


def test_live_search_box_filters_the_list(app, calls):
    live = app.join("/")
    assert [b.text for b in live.find_all("li button")] == [
        "apple",
        "apricot",
        "banana",
        "blueberry",
        "cherry",
        "grape",
        "lemon",
        "mango",
    ]
    del calls[:]
    live.type("q", "ap")
    assert [b.text for b in live.find_all("li button")] == ["apple", "apricot", "grape"]
    assert live.find("main.search input").attr("value") == "ap"
    live.type("q", "ap")  # the same value: nothing changed, nothing called
    live.type("q", "berry")
    assert [b.text for b in live.find_all("li button")] == ["blueberry"]
    assert calls == [("change", "Search"), ("change", "Search")]

    # an element read: the button's data-name, read when the click fires
    live.click("pick", "blueberry")
    assert live.find("p.picked").text == "blueberry"
    assert '{"$read":{"attr":"data-name"}}' in live.find("li button").attr("data-vk-js-click")


def test_url_bound_field_mounts_from_the_address(app):
    page = app.get("/?q=lem")
    assert [b.text for b in page.find_all("li button")] == ["lemon"]
    assert page.find("main.search input").attr("value") == "lem"
