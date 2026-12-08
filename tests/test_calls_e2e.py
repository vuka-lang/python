"""Calls from markup end to end (vuka-lang/ui#203, web#266): a page's markup
calls the modules its ``imports=`` lists and its ``@vuka.computed`` methods,
through the real engine and compiler."""

import pytest

import vuka
import vuka.testing

pytestmark = vuka.testing.requires_engine

MONEY = """\
import dataclasses
import datetime


def fmt(cents: int, code: str) -> str:
    return f"{code} {cents / 100:,.2f}"


class Rate:
    def __init__(self, n):
        self.n = n
        self.label = f"x{n}"

    def times(self, m: int) -> int:
        return self.n * m


def rate(n: int) -> Rate:
    return Rate(n)


@dataclasses.dataclass
class Pair:
    a: int
    b: str


def pair() -> Pair:
    return Pair(1, "two")


def boom() -> str:
    raise vuka.UserError("no rates today")


def table() -> dict:
    return {"usd": 2500, "eur": 2700}


async def slow(x: int) -> int:
    return x + 1


def stamp() -> datetime.date:
    return datetime.date(2026, 12, 8)


DEFAULT = "TZS"
_hidden = 1
"""

PAGE = """\
<script lang="python">
import vuka
import money


@vuka.live("/", imports=[money])
class Index(vuka.Live):
    fee: int = 150000
    n: int = 3

    @vuka.computed
    def total(self, extra: int = 0) -> int:
        return self.fee + extra

    @vuka.computed
    async def doubled(self) -> int:
        return self.n * 2

    def more(self):
        self.fee += 100
</script>

<main>
  <p class="fmt">{money.fmt(fee, money.DEFAULT)}</p>
  <p class="step">{money.rate(n).times(4)} {money.rate(n).label}</p>
  <p class="pair">{money.pair().b} {money.table().usd}</p>
  <p class="async">{money.slow(n)}</p>
  <p class="date">{money.stamp()}</p>
  <p class="own">{total()} {total(5)} {doubled()}</p>
  if money.rate(n).n > 2 {
    <p class="cond">big</p>
  }
  <button onClick={more}>more</button>
</main>
"""


def write(tmp_path, page=PAGE):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(page)
    (tmp_path / "money.py").write_text(MONEY.replace("import dataclasses", "import dataclasses\nimport vuka"))


def test_markup_calls_modules_and_computed_methods(tmp_path):
    write(tmp_path)
    with vuka.testing.start(tmp_path, name="calls") as app:
        page = app.get("/")
        assert page.status == 200, page.html
        assert page.find("p.fmt").text == "TZS 1,500.00"
        assert page.find("p.step").text == "12 x3"
        assert page.find("p.pair").text == "two 2500"
        assert page.find("p.async").text == "4"
        assert page.find("p.date").text == "2026-12-08"
        assert page.find("p.own").text == "150000 150005 6"
        assert page.find("p.cond").text == "big"
        with app.join("/") as live:
            live.click("more")
            assert live.find("p.fmt").text == "TZS 1,501.00"
            assert live.find("p.own").text == "150100 150105 6"


def test_a_call_that_fails_fails_the_render(tmp_path, capfd):
    write(tmp_path, PAGE.replace("{money.slow(n)}", "{money.boom()}"))
    with vuka.testing.start(tmp_path, name="calls") as app:
        page = app.get("/")
        assert page.status == 500
    assert "rendering expr: money.boom" in capfd.readouterr().err
