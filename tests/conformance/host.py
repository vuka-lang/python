"""The Python SDK as a conformance host: ``python host.py <app dir>``.

vuka-lang/web's ``vuka-conformance`` runs this for each case of the corpus:
it writes the group's app to ``<app dir>/app.json``, and this writes that
app as a Python app under ``<app dir>/py`` (generate.py) and serves it
with ``vuka.run()`` — the SDK and its engine as an app runs them, on the
address the runner gives in ``VUKA_ADDR``.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from generate import generate


def main() -> None:
    app_dir = Path(sys.argv[1]).resolve()
    app = json.loads((app_dir / "app.json").read_text())
    main_py = generate(app, app_dir / "py")
    os.chdir(main_py.parent)
    os.execv(sys.executable, [sys.executable, "-u", main_py.name])


if __name__ == "__main__":
    main()
