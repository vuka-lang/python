"""The installed ``vuka`` / ``vuka-engine`` commands (vuka._cli).

The shim resolves the binary as the SDK does and hands it argv untouched,
argv[0] (the name it was invoked under) included: ``os.execv`` on POSIX,
``subprocess`` on Windows. Without binaries it
prints the SDK's pointer at ``go install`` and exits 1. The last test runs
``vuka version`` through the entry point pip installed, when the binaries
are around (as tests/test_e2e.py gates).
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from vuka import _cli
from vuka._run import BUNDLED, GO_RELEASE


def _exe(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


@pytest.fixture(autouse=True)
def no_bundled(monkeypatch, tmp_path):
    """The shim tests see no bundled binaries unless they add them; returns the bundle dir."""
    d = tmp_path / "bundled"
    monkeypatch.setattr("vuka._run.BUNDLED", d)
    return d


@pytest.fixture
def execv(monkeypatch):
    """``os.execv`` captured: records its arguments and ends the call as the real one would."""
    calls = []

    def fake(binary, args):
        calls.append((binary, args))
        raise SystemExit(0)

    monkeypatch.setattr(os, "execv", fake)
    return calls


def test_main_execs_the_resolved_binary(monkeypatch, tmp_path, execv):
    binary = _exe(tmp_path / "mine" / "vuka")
    monkeypatch.setenv("VUKA_BIN", str(binary))
    monkeypatch.setattr(sys, "argv", ["vuka", "version"])
    with pytest.raises(SystemExit):
        _cli.main()
    assert execv == [(str(binary), ["vuka", "version"])]


def test_engine_main_execs_the_engine(monkeypatch, tmp_path, execv):
    binary = _exe(tmp_path / "mine" / "vuka-engine")
    monkeypatch.setenv("VUKA_ENGINE_BIN", str(binary))
    monkeypatch.setattr(sys, "argv", ["vuka-engine", "-h"])
    with pytest.raises(SystemExit):
        _cli.engine_main()
    assert execv == [(str(binary), ["vuka-engine", "-h"])]


def test_argv_passes_through_untouched(monkeypatch, tmp_path, execv):
    binary = _exe(tmp_path / "vuka")
    monkeypatch.setenv("VUKA_BIN", str(binary))
    argv = ["vuka", "new", "shop", "--lang=python", "--db=sqlite", "--", "-x", ""]
    monkeypatch.setattr(sys, "argv", list(argv))
    with pytest.raises(SystemExit):
        _cli.main()
    assert execv[0][1] == argv


def test_bundled_binary_wins(monkeypatch, no_bundled, execv):
    bundled = _exe(no_bundled / "vuka")
    monkeypatch.delenv("VUKA_BIN", raising=False)
    monkeypatch.setattr(sys, "argv", ["vuka", "fmt"])
    with pytest.raises(SystemExit):
        _cli.main()
    assert execv[0][0] == str(bundled)


def _shim(path):
    """A fake installed command: what pip writes for [project.scripts]."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\nfrom vuka._cli import main\nmain()\n")
    path.chmod(0o755)
    return path


def test_shim_never_resolves_itself(monkeypatch, tmp_path, execv):
    """The shim pip put on PATH is skipped by the lookup: the real binary later on PATH wins."""
    shim = _shim(tmp_path / "venv-bin" / "vuka")
    real = _exe(tmp_path / "gobin" / "vuka")
    monkeypatch.delenv("VUKA_BIN", raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join([str(shim.parent), str(real.parent)]))
    monkeypatch.setenv("GOBIN", str(tmp_path / "empty"))
    monkeypatch.setattr(sys, "argv", [str(shim), "doctor"])
    with pytest.raises(SystemExit):
        _cli.main()
    assert execv == [(str(real), [str(shim), "doctor"])]


def test_windows_launcher_shim_is_skipped(monkeypatch, tmp_path, execv):
    """pip's .exe launcher keeps the entry spec at its end: skipped all the same."""
    launcher = tmp_path / "venv-bin" / "vuka"
    launcher.parent.mkdir(parents=True)
    launcher.write_bytes(b"MZ" + b"\0" * 100_000 + b"from vuka._cli import main")
    launcher.chmod(0o755)
    real = _exe(tmp_path / "gobin" / "vuka")
    monkeypatch.delenv("VUKA_BIN", raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join([str(launcher.parent), str(real.parent)]))
    monkeypatch.setenv("GOBIN", str(tmp_path / "empty"))
    monkeypatch.setattr(sys, "argv", [str(launcher), "fmt"])
    with pytest.raises(SystemExit):
        _cli.main()
    assert execv == [(str(real), [str(launcher), "fmt"])]


def test_missing_binaries_print_the_sdk_error(monkeypatch, tmp_path, capsys):
    shim = _shim(tmp_path / "venv-bin" / "vuka")  # only the shim itself is on PATH: not a loop, the SDK's error
    monkeypatch.delenv("VUKA_BIN", raising=False)
    monkeypatch.setenv("PATH", str(shim.parent))
    monkeypatch.setenv("GOBIN", str(tmp_path / "empty"))
    monkeypatch.setattr(sys, "argv", [str(shim), "version"])
    with pytest.raises(SystemExit) as e:
        _cli.main()
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert "go install" in err and GO_RELEASE["vuka"] in err and "vuka not found" in err


def test_windows_path_runs_and_propagates_the_exit_code(monkeypatch, tmp_path):
    binary = _exe(tmp_path / "vuka.exe")
    monkeypatch.setenv("VUKA_BIN", str(binary))
    monkeypatch.setattr(sys, "argv", ["vuka", "build"])
    monkeypatch.setattr(os, "name", "nt")
    runs = []

    def fake_run(args, **kwargs):
        runs.append((args, kwargs.get("executable")))
        return subprocess.CompletedProcess(args, 7)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert _cli.main() == 7
    assert runs == [(["vuka", "build"], str(binary))]


_ARGV_C = r"""
#include <stdio.h>
int main(int argc, char **argv) { for (int i = 0; i < argc; i++) printf("%s\n", argv[i]); return 0; }
"""


@pytest.mark.skipif(os.name == "nt" or not shutil.which("cc"), reason="needs symlinks and a C compiler")
def test_invoked_name_reaches_the_binary(tmp_path):
    """A link named gopls to the pip command: the binary sees gopls as argv[0] (vuka is gopls under that name).

    The fake binary is native: a shebang script's interpreter is handed the script's path, never argv[0].
    """
    real = tmp_path / "gobin" / "vuka"
    real.parent.mkdir(parents=True)
    src = tmp_path / "argv.c"
    src.write_text(_ARGV_C)
    subprocess.run(["cc", "-o", str(real), str(src)], check=True, timeout=120)
    shim = _shim(tmp_path / "venv-bin" / "vuka")
    link = tmp_path / "editor-bin" / "gopls"
    link.parent.mkdir()
    link.symlink_to(shim)
    env = dict(os.environ, VUKA_BIN=str(real), PYTHONPATH=os.pathsep.join(sys.path))
    r = subprocess.run([str(link), "serve", "-x"], capture_output=True, text=True, timeout=60, check=False, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines() == [str(link), "serve", "-x"]


def _have(env, name):
    return bool(os.environ.get(env)) or any((BUNDLED / (name + ext)).is_file() for ext in ("", ".exe"))


def _entry_point():
    """The ``vuka`` command pip installed beside this interpreter."""
    p = Path(sys.executable).parent / ("vuka.exe" if os.name == "nt" else "vuka")
    return p if p.is_file() else None


@pytest.mark.skipif(
    not (_have("VUKA_BIN", "vuka") and _entry_point()),
    reason="needs the vuka binary (VUKA_BIN or a platform wheel) and the installed entry point",
)
def test_entry_point_runs_vuka_version():
    r = subprocess.run([str(_entry_point()), "version"], capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "vuka" in r.stdout
