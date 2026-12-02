"""Prints the fixture's manifest, the one vuka.run() sends the engine.

The stub host (bench/driver/stubhost) serves the same pages through the
same engine from it. Needs VUKA_BIN (or the compiler on the usual path).
"""

import json
import sys
from pathlib import Path

from vuka._app import load_app
from vuka._ir import CliCompiler
from vuka._run import VUKA_ENV, _binary

pages = Path(__file__).resolve().parent / "pages"
app = load_app(pages, CliCompiler(_binary(VUKA_ENV, None, "vuka")), "bench")
json.dump(app.manifest, sys.stdout, indent=2, ensure_ascii=False)
sys.stdout.write("\n")
