"""Check an installed platform wheel without serving: run from a venv the wheel is installed in.

    python scripts/smoke_wheel.py

The bundled engine and compiler are the ones found with no environment
overrides, the engine starts (``-h``), and the compiler compiles the
example's pages. CI runs it on every platform, and it is the whole check
on Windows, where the SDK's unix-socket transport can't serve yet.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import vuka
from vuka._app import load_app
from vuka._ir import CliCompiler
from vuka._run import BUNDLED, ENGINE_ENV, VUKA_ENV, _binary

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "counter"


def main() -> None:
    for env in (ENGINE_ENV, VUKA_ENV):
        os.environ.pop(env, None)
    if "site-packages" not in vuka.__file__:
        raise SystemExit(f"smoke: vuka is imported from {vuka.__file__}, not an installed wheel")
    engine = _binary(ENGINE_ENV, None, "vuka-engine")
    compiler = _binary(VUKA_ENV, None, "vuka")
    for b in (engine, compiler):
        if Path(b).parent != BUNDLED:
            raise SystemExit(f"smoke: {b} isn't the bundled binary (in {BUNDLED})")
        print("smoke: bundled", b)

    r = subprocess.run([engine, "-h"], capture_output=True, text=True, timeout=60, check=False)
    if "-host-sock" not in r.stdout + r.stderr:
        raise SystemExit(f"smoke: {engine} -h exited {r.returncode}:\n{r.stdout}{r.stderr}")
    print("smoke: the engine starts")

    app = load_app(EXAMPLE / "pages", CliCompiler(compiler), "counter")
    print(f"smoke: compiled {len(app.pages)} pages of {EXAMPLE.name}")

    # the installed commands ([project.scripts]): pip put them beside this python
    exe = ".exe" if os.name == "nt" else ""
    scripts = Path(sys.executable).parent
    for name in ("vuka", "vuka-engine"):
        script = scripts / (name + exe)
        if not script.is_file():
            raise SystemExit(f"smoke: {script} isn't installed (the {name} entry point)")
    r = subprocess.run(
        [str(scripts / ("vuka" + exe)), "version"], capture_output=True, text=True, timeout=60, check=False
    )
    if r.returncode != 0 or "vuka" not in r.stdout:
        raise SystemExit(f"smoke: vuka version through the entry point exited {r.returncode}:\n{r.stdout}{r.stderr}")
    print("smoke: the vuka command runs the bundled binary:", r.stdout.splitlines()[0])


if __name__ == "__main__":
    main()
