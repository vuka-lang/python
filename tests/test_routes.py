"""Named routes (vuka._routes): the names Go's folder routes give paths, and
``vuka.url`` writing the URLs Go's ``web.Route`` writes for the same values
(the expected strings are Go's own output)."""

import logging

import pytest

import vuka
from vuka import VukaError, _routes


@pytest.fixture
def table():
    saved = _routes.names()
    _routes.install(
        {
            "orders": "/orders",
            "orders.order": "/orders/{order}",
            "home": "/",
            "items.item": "/lists/{list}/items/{item}",
        }
    )
    yield
    _routes.install(saved)


def test_default_names_follow_go():
    got = _routes.default_names(
        [
            "/",
            "/orders",
            "/orders/new",
            "/orders/{order}",
            "/orders/{order}/edit",
            "/api/orders/{order}",
            "/{slug}",
            "/rooms/",
        ]
    )
    assert got == {
        "/": "index",
        "/orders": "orders",
        "/orders/new": "orders.new",
        "/orders/{order}": "orders.order",
        "/orders/{order}/edit": "orders.edit",
        "/api/orders/{order}": "api.orders",
        "/{slug}": "slug",
        "/rooms/": "rooms",
    }


def test_resolve_keeps_declared_names_and_refuses_one_for_two_paths():
    names, table = _routes.resolve([("/a", None, "a.py:1"), ("/", "home", "i.py:1"), ("/a", None, "api.py:3: POST /a")])
    assert names == ["a", "home", "a"]
    assert table == {"a": "/a", "home": "/"}
    with pytest.raises(VukaError, match=r"b.py:2: the route name 'a' is also /a's \(a.py:1\): a name is one path's"):
        _routes.resolve([("/a", None, "a.py:1"), ("/x/a", "a", "b.py:2")])
    with pytest.raises(VukaError, match=r"name='a b': a route's name is a word or words with dots"):
        _routes.check_name("a b", "x")


def test_url_matches_go(table):
    cases = [
        (("orders",), {}, "/orders"),
        (("home",), {}, "/"),
        (("orders.order", 7), {}, "/orders/7"),
        (("orders.order",), {"order": 1234567}, "/orders/1234567"),
        (("orders.order", 7.0), {}, "/orders/7"),
        (("orders.order", "a b/ç?#:@&=+$,;!*'()~"), {}, "/orders/a%20b%2F%C3%A7%3F%23:@&=+$%2C%3B%21%2A%27%28%29~"),
        (
            ("orders.order", 8),
            {
                "tab": "a b&c",
                "page": 2,
                "q": "",
                "n": 0,
                "on": True,
                "off": False,
                "tags": ["x", "y"],
                "f": 2.5,
                "none": None,
            },
            "/orders/8?f=2.5&on=true&page=2&tab=a+b%26c&tags=x&tags=y",
        ),
        (("orders",), {"q": "a b&c=d/ç~!*'()"}, "/orders?q=a+b%26c%3Dd%2F%C3%A7~%21%2A%27%28%29"),
        (("items.item", 3), {"item": 4}, "/lists/3/items/4"),
    ]
    for args, kw, want in cases:
        assert vuka.url(*args, **kw) == want, (args, kw)


def test_floats_in_the_query_as_go_writes_them(table):
    for f, want in [
        (1234567.5, "1.2345675e%2B06"),
        (0.0001, "0.0001"),
        (0.00001, "1e-05"),
        (123456.5, "123456.5"),
        (-2.5, "-2.5"),
        (0.1, "0.1"),
        (2.5e-7, "2.5e-07"),
        (999999.5, "999999.5"),
    ]:
        assert vuka.url("orders", f=f) == f"/orders?f={want}", f


def test_mistakes_raise_in_tests_and_development(table, monkeypatch):
    monkeypatch.setattr(_routes, "testing", True)
    with pytest.raises(VukaError, match=r"no route is named 'order.order' \(did you mean \"orders.order\"\?\)"):
        vuka.url("order.order", 1)
    with pytest.raises(VukaError, match=r"/orders/\{order\} takes 1 path parameters \(order\); order missing"):
        vuka.url("orders.order")
    with pytest.raises(VukaError, match=r"takes no path parameters, given 1 in order"):
        vuka.url("orders", 1)
    with pytest.raises(VukaError, match="the parameter order is given twice"):
        vuka.url("orders.order", 1, order=2)
    with pytest.raises(VukaError, match=r"the parameter order: 1.5 isn't a whole number"):
        vuka.url("orders.order", 1.5)
    with pytest.raises(VukaError, match=r"the parameter order: True can't be a path segment"):
        vuka.url("orders.order", True)
    with pytest.raises(VukaError, match=r"the query q: a dict"):
        vuka.url("orders", q={"a": 1})


def test_mistakes_are_logged_in_production(table, monkeypatch, caplog):
    monkeypatch.setattr(_routes, "testing", False)
    monkeypatch.delenv("VUKA_DEV", raising=False)
    with caplog.at_level(logging.ERROR, logger="vuka"):
        assert vuka.url("order.order", 1) == "#"
    assert 'did you mean "orders.order"' in caplog.text
    token = _routes.enter("", True)  # a call of an app in development
    try:
        with pytest.raises(VukaError):
            vuka.url("order.order", 1)
    finally:
        _routes.leave(token)


def test_the_calls_mount_prefix(table):
    assert vuka.url("orders") == "/orders"  # outside a call: the path alone
    token = _routes.enter("/gw", False)
    try:
        assert vuka.url("orders.order", 7, tab="x") == "/gw/orders/7?tab=x"
        assert vuka.url_path("orders.order", 7) == "/orders/7"
        assert _routes.move_url("navigate", "orders.order", (7,), {}) == "/gw/orders/7"
    finally:
        _routes.leave(token)


def test_moves_take_a_name_or_a_url(table):
    assert _routes.move_url("navigate", "/x?y=1", (), {}) == "/x?y=1"
    assert _routes.move_url("patch", "home", (), {}) == "/"
    with pytest.raises(VukaError, match=r"navigate\('order', …\): arguments follow a route's name"):
        _routes.move_url("navigate", "order", (1,), {})


def test_the_worker_serves_each_call_with_its_base(table):
    from vuka._worker import Worker

    seen = []
    w = Worker({}, dev=False)
    w._handle = lambda method, params: seen.append(vuka.url("orders")) or {}
    w.handle("mount", {"base": "/gw"})
    w.handle("mount", {})
    assert seen == ["/gw/orders", "/orders"]
