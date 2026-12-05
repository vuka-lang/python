"""Serve an installed platform wheel's example app and fetch a page.

    python scripts/serve_wheel.py

The strongest check a wheel gets: ``vuka.run()`` as a user runs it, with
the bundled engine and compiler, and a real HTTP GET of the counter page.
On Windows this exercises the loopback TCP transport (there is no
``socket.AF_UNIX`` there); everywhere else, the unix socket. CI's wheels
workflow runs it after ``smoke_wheel.py`` on every leg.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "counter"


def main() -> None:
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "VUKA_ADDR": "127.0.0.1:0"}
    for var in ("VUKA_ENGINE_BIN", "VUKA_BIN", "VUKA_DEV", "VUKA_HOST_TRANSPORT"):
        env.pop(var, None)
    proc = subprocess.Popen(
        [sys.executable, "app.py"],
        cwd=EXAMPLE,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    lines: list[str] = []
    url = None
    try:
        assert proc.stdout is not None
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            lines.append(line)
            m = re.search(r"serving \S+ on (http://\S+)", line)
            if m:
                url = m.group(1)
                break
        if url is None:
            raise SystemExit(f"serve: the app never said it was serving:\n{''.join(lines)}")
        with urllib.request.urlopen(url + "/", timeout=30) as res:
            status, html = res.status, res.read().decode()
        if status != 200 or "data-vk-" not in html:
            raise SystemExit(f"serve: GET {url}/ -> {status}, not a live page:\n{html[:800]}")
        transport = "loopback TCP" if os.name == "nt" else "the unix socket"
        print(f"serve: fetched {url}/ ({len(html)} bytes) over {transport}")
    finally:
        proc.kill()
        proc.wait()


if __name__ == "__main__":
    main()
