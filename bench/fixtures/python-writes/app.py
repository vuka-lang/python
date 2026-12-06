"""The writes benchmark's fixture (BENCH.md, "Engine-run writes"): one
archive-a-row event twice over a SQLite file of 1,000 orders, 50 shown.

/orders-host's event writes through vuka.Db and rereads: every click is an
event call to this process. /orders-write declares the same statement with
vuka.exec: the engine runs it (and the reread) itself, and a click calls
nothing here. The statement bumps the clicked row's total, so the rows and
the rendered page stay the same size run after run. At exit it prints
"host calls: {method: n}", as the main fixture.
"""

import atexit
import json
import sqlite3
import time
from pathlib import Path

import vuka
from vuka import _worker

HERE = Path(__file__).resolve().parent
DB = HERE / "bench.db"

calls: dict[str, int] = {}
seconds: dict[str, float] = {}
_handle = _worker.Worker.handle


def _counted(self, method, params):
    t = time.perf_counter()
    try:
        return _handle(self, method, params)
    finally:
        calls[method] = calls.get(method, 0) + 1
        seconds[method] = seconds.get(method, 0.0) + time.perf_counter() - t


_worker.Worker.handle = _counted


@atexit.register
def _report():
    print("host calls:", json.dumps(calls), flush=True)
    print("handler seconds:", json.dumps({k: round(v, 4) for k, v in seconds.items()}), flush=True)


def seed() -> None:
    DB.unlink(missing_ok=True)
    with sqlite3.connect(DB) as c:
        c.execute("pragma journal_mode=wal")
        c.execute(
            "create table orders (id integer primary key, customer text not null, total real not null, status text not null)"
        )
        c.executemany(
            "insert into orders values (?, ?, ?, ?)",
            [(i, f"customer {i % 97}", round(i * 1.37, 2), "open" if i % 3 else "shipped") for i in range(1, 1001)],
        )
        c.execute("create index orders_status on orders (status, id)")


if __name__ == "__main__":
    seed()
    vuka.db.use(f"sqlite:///{DB}")
    vuka.run(name="writes")
