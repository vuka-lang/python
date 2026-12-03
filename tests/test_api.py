"""APIs (vuka-lang/web#188): vuka.api and vuka.CORS in the manifest, vuka.tokens' calls, [jwt]."""

import datetime

import pytest
from conftest import stub_compiler

import vuka
from vuka import _api, _endpoints, _identity, tokens
from vuka import config as cfg
from vuka._app import load_app
from vuka._errors import VukaError

IR = {"s": ["<p>", "</p>"], "d": [{"t": "v", "p": ["name"], "esc": "text"}]}


@pytest.fixture(autouse=True)
def _clean():
    _api.reset()
    _identity.reset()
    saved = dict(cfg._sections)
    yield
    _api.reset()
    _identity.reset()
    cfg._sections.clear()
    cfg._sections.update(saved)


def test_api_manifest():
    vuka.api(
        "/api/",
        cors=vuka.CORS(
            ["https://shop.example"],
            methods=["GET", "POST"],
            expose_headers="ETag",
            max_age=datetime.timedelta(minutes=10),
        ),
    )
    vuka.api("/feeds", cors={"origins": "*"}, token_only=False)
    assert _api.manifest() == [
        {
            "prefix": "/api/",
            "token_only": True,
            "cors": {
                "origins": ["https://shop.example"],
                "methods": ["GET", "POST"],
                "expose_headers": ["ETag"],
                "max_age": "600000ms",
            },
        },
        {"prefix": "/feeds", "cors": {"origins": ["*"]}},
    ]
    vuka.api("/api")  # the same prefix, the same module: declared again (a reload)
    assert _api.manifest()[0] == {"prefix": "/api", "token_only": True}


def test_api_refuses():
    with pytest.raises(VukaError, match="a path prefix"):
        vuka.api("api/")
    with pytest.raises(VukaError, match="give cors="):
        vuka.api("/x", token_only=False)
    with pytest.raises(VukaError, match="credentials under a token-only prefix"):
        vuka.api("/x", cors=vuka.CORS(["https://a.example"], credentials=True))
    with pytest.raises(VukaError, match="no origins"):
        vuka.CORS([])
    with pytest.raises(TypeError):
        vuka.CORS(["https://a.example"], methods=[""])


def test_no_page_under_a_token_only_prefix(write_page):
    page = write_page(
        "shop",
        """
        import vuka

        vuka.api("/shop/")

        @vuka.live("/shop/{id}")
        class Shop(vuka.Live):
            name: str = ""
        """,
    )
    with pytest.raises(VukaError, match="the page /shop/{id} lies under it"):
        load_app(page.parent, stub_compiler(IR), "shop")


def test_manifest_holds_the_api_and_jwt(write_page):
    page = write_page(
        "account",
        """
        import vuka

        vuka.api("/api/", cors=vuka.CORS(["https://shop.example"]))

        @vuka.users(token_ttl="24h", jwt=True)
        def load(id: str) -> dict | None:
            return {"name": "Ann"}

        @vuka.get("/api/me", auth=vuka.require_user)
        def me(req: vuka.Request):
            return {"auth": "authorization" in req.headers}

        @vuka.live("/account", guards=[vuka.require_user])
        class Account(vuka.Live):
            name: str = ""
        """,
    )
    app = load_app(page.parent, stub_compiler(IR), "shop", project=page.parent)
    for p in app.pages:
        _endpoints.forget(p.module.__name__)
    m = app.manifest
    assert m["api"] == [{"prefix": "/api/", "token_only": True, "cors": {"origins": ["https://shop.example"]}}]
    assert m["identity"] == {"token_ttl": "24h"}
    jwt = next(s for s in m["config"] if s["section"] == "jwt")
    assert jwt["fields"] == {
        "key": "string",
        "public_key": "string",
        "issuer": "string",
        "audience": "string",
        "leeway": "duration",
    }


def test_tokens_need_the_engine():
    for call in (lambda: tokens.issue("7"), lambda: tokens.revoke("vka_x"), lambda: tokens.revoke_user("7")):
        with pytest.raises(VukaError, match="no engine connection"):
            call()
    with pytest.raises(VukaError, match="a positive duration"):
        tokens._ttl(0)
    assert tokens._ttl(datetime.timedelta(hours=1)) == "3600000ms" and tokens._ttl("720h") == "720h"


def test_token_repr_hides_the_token():
    t = tokens.Token("vka_secret", datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC), 60)
    assert "vka_secret" not in repr(t) and "vka_secret" not in str(t)


class _Conn:
    def __init__(self, answer=None):
        self.calls = []
        self.answer = answer

    def call(self, method, params, timeout=None):
        self.calls.append((method, params))
        return self.answer


def test_tokens_calls(monkeypatch):
    from vuka import _run

    c = _Conn({"token": "vka_t", "expires": "2030-01-01T00:00:00Z", "expires_in": 3600})
    monkeypatch.setattr(_run, "_live_conn", c)
    t = tokens.issue(7, name="cli", ttl=60)
    assert t.token == "vka_t" and t.expires_in == 3600 and t.expires.year == 2030
    tokens.revoke("Bearer vka_t")
    tokens.revoke_user(7)
    assert c.calls == [
        ("issue_token", {"user": "7", "name": "cli", "ttl": "60000ms"}),
        ("revoke_token", {"token": "vka_t"}),
        ("revoke_user", {"id": "7"}),
    ]
