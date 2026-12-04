"""End to end: dependency injection in endpoints and guards with the real
engine (vuka-lang/python#94) — an endpoint and a guard injecting a provided
service beside their request/URL parameters."""

import json
import sys
import urllib.error
import urllib.request

import pytest

import vuka.testing
from vuka import _endpoints, _guard

pytestmark = vuka.testing.requires_engine

SHOP = """
import vuka


class Catalog:
    def __init__(self):
        self.pets = {1: "Rex", 2: "Mia"}

    def name_of(self, id):
        return self.pets.get(id)


@vuka.provide
def catalog() -> Catalog:
    return Catalog()


@vuka.get("/api/pets/{id}")
def pet(id: int, catalog: Catalog, upper: bool = False):
    name = catalog.name_of(id)
    if name is None:
        return vuka.Response(404, {"error": "no such pet"})
    return {"id": id, "name": name.upper() if upper else name}


@vuka.guard
def known_pet(ctx, id: int, catalog: Catalog):
    if catalog.name_of(id) is None:
        raise vuka.Refuse("not_found", "no such pet")
"""

PAGE = """<script lang="python">
import vuka
import shop  # noqa: F401 — the provider, the endpoint and the guard


@vuka.live("/pets/{id}", guards=[shop.known_pet])
class PetPage(vuka.Live):
    id: vuka.Url[int] = 0
</script>

<h1>Pet {id}</h1>
"""


@pytest.fixture
def app(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "pet.vuka.html").write_text(PAGE)
    (tmp_path / "shop.py").write_text(SHOP)
    saved = dict(_guard.registry)
    try:
        with vuka.testing.start(tmp_path, name="shop") as a:
            yield a
    finally:
        sys.modules.pop("shop", None)
        _endpoints.forget("shop")
        _guard.registry.clear()
        _guard.registry.update(saved)


def _get(app, path):
    try:
        with urllib.request.urlopen(app.url(path), timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_endpoint_injects_the_service(app):
    status, body = _get(app, "/api/pets/1?upper=true")
    assert (status, json.loads(body)) == (200, {"id": 1, "name": "REX"})
    status, body = _get(app, "/api/pets/9")
    assert (status, json.loads(body)) == (404, {"error": "no such pet"})


def test_guard_injects_the_service(app):
    status, body = _get(app, "/pets/2")
    assert status == 200 and "Mia" not in body  # the page renders (the guard passed)
    status, _ = _get(app, "/pets/9")
    assert status == 404  # the guard refused with not_found
