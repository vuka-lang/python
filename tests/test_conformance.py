"""The host conformance suite (vuka-lang/ui#153) against the Python SDK.

vuka-lang/web's ``vuka-conformance`` plays the corpus (vuka-lang/ui
live/host/conformance): for each case it writes the group's app, runs
``tests/conformance/host.py`` on it — which writes the app as a Python app
(tests/conformance/generate.py) and serves it with ``vuka.run()`` — and
plays the case over HTTP and the live socket.

Runs when VUKA_CONFORMANCE_BIN points at the runner and the engine and
compiler are found as ``vuka.run()`` finds them (VUKA_ENGINE_BIN, VUKA_BIN,
or a platform wheel); skipped otherwise. ``VUKA_CONFORMANCE_RUN`` narrows
it to the cases whose group/case name holds it.
"""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import vuka.testing

HERE = Path(__file__).resolve().parent
RUNNER = os.environ.get("VUKA_CONFORMANCE_BIN", "")

pytestmark = [
    pytest.mark.skipif(
        not RUNNER, reason="set VUKA_CONFORMANCE_BIN (vuka-lang/web cmd/vuka-conformance) to run the suite"
    ),
    pytest.mark.skipif(not vuka.testing.available(), reason="needs the vuka engine and compiler"),
]

sys.path.insert(0, str(HERE / "conformance"))

from generate import generate


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    subprocess.run([RUNNER, "corpus", str(out)], check=True)
    return sorted((out / "corpus").glob("*.json"))


def test_every_app_generates(corpus, tmp_path):
    """Each group's app writes as Python whose headers parse."""
    assert corpus
    for f in corpus:
        group = json.loads(f.read_text())
        out = generate(group["app"], tmp_path / group["group"])
        ast.parse((out.parent / "conf_app.py").read_text(), str(out.parent / "conf_app.py"))
        for page in (out.parent / "pages").glob("*.vuka.html"):
            src = page.read_text()
            header = src[src.index(">") + 1 : src.index("</script>")]
            ast.parse(header, str(page))


def test_the_corpus_passes():
    cmd = [RUNNER, "-json"]
    if os.environ.get("VUKA_CONFORMANCE_RUN"):
        cmd += ["-run", os.environ["VUKA_CONFORMANCE_RUN"]]
    cmd += ["--", sys.executable, str(HERE / "conformance" / "host.py"), "{app}"]
    done = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=1200)
    assert done.returncode in (0, 1), done.stderr
    report = json.loads(done.stdout)
    failed = []
    for g in report["groups"]:
        for c in g["cases"]:
            print(("PASS" if c["pass"] else "FAIL"), f"{g['group']}/{c['name']}")
            if not c["pass"]:
                failed.append(f"{g['group']}/{c['name']}:\n{c['failure']}")
    assert not failed, "\n\n".join(failed)
