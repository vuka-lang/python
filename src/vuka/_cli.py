"""The installed commands: ``vuka`` and ``vuka-engine`` on PATH.

``pip install vuka`` puts both commands on PATH (``[project.scripts]``).
Each is a shim around the binary the platform wheel bundles, resolved
exactly as the SDK resolves it (:func:`vuka._run._binary`: the
``VUKA_BIN`` / ``VUKA_ENGINE_BIN`` variable, the wheel's own ``_bin``,
PATH, the Go bin dirs — the lookup never takes these shims themselves).
The Go binary owns its command line, so the shim parses nothing and
passes argv through untouched, argv[0] included: the binary reads the
name it was invoked under (a link named ``gopls`` makes ``vuka`` a
drop-in gopls, one named ``go`` the go shim), so the shim's own name
reaches it, not the bundled binary's path. On POSIX it replaces the
process with ``os.execv`` (signals, exit codes and the TTY behave as the
binary's own), on Windows it runs the ``.exe`` and exits with its status. Without
bundled binaries (the sdist, ``pip install -e .``, a platform with no
wheel) it prints the SDK's usual message pointing at the wheels and
``go install`` and exits 1.
"""

from __future__ import annotations

import os
import subprocess
import sys

from . import _run


def _dispatch(env: str, what: str) -> int:
    binary = _run._binary_or_exit(env, what)
    args = [sys.argv[0] or binary, *sys.argv[1:]]
    if os.name != "nt":
        sys.stdout.flush()
        sys.stderr.flush()
        os.execv(binary, args)  # never returns
    try:
        return subprocess.run(args, executable=binary, check=False).returncode
    except KeyboardInterrupt:
        return 130


def main() -> int:
    """The ``vuka`` command: the bundled compiler/project tool."""
    return _dispatch(_run.VUKA_ENV, "vuka")


def engine_main() -> int:
    """The ``vuka-engine`` command: the bundled engine."""
    return _dispatch(_run.ENGINE_ENV, "vuka-engine")
