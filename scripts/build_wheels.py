"""Build platform wheels bundling ``vuka-engine`` and ``vuka``.

    python scripts/build_wheels.py                    # the host's platform
    python scripts/build_wheels.py darwin/arm64 linux/amd64 ...
    python scripts/build_wheels.py all

For each GOOS/GOARCH target: ``go build`` both binaries at the versions
pinned in ``scripts/gopins/go.mod`` into ``src/vuka/_bin``, build the wheel
with ``python -m build --wheel`` (the hatch hook in ``hatch_build.py`` tags
it ``py3-none-<platform>``), check it, and empty ``src/vuka/_bin`` again.
Wheels land in ``dist/`` (``--outdir``). Needs Go and ``pip install build``.

The binaries are built with CGO_ENABLED=0, so they are static: a linux wheel
runs on glibc and musl alike and carries both tags.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PINS = ROOT / "scripts" / "gopins"
BIN = ROOT / "src" / "vuka" / "_bin"

#: The Go packages bundled, by binary name; their versions are in scripts/gopins/go.mod.
PACKAGES = {
    "vuka-engine": "github.com/vuka-lang/web/v2/cmd/vuka-engine",
    "vuka": "github.com/vuka-lang/vuka/cmd/vuka/v2",
}

#: GOOS/GOARCH -> wheel platform tag. macOS 12 is the oldest the Go toolchain supports.
PLATFORMS = {
    "darwin/arm64": "macosx_12_0_arm64",
    "darwin/amd64": "macosx_12_0_x86_64",
    "linux/amd64": "manylinux_2_17_x86_64.manylinux2014_x86_64.musllinux_1_2_x86_64",
    "linux/arm64": "manylinux_2_17_aarch64.manylinux2014_aarch64.musllinux_1_2_aarch64",
    "windows/amd64": "win_amd64",
}


def host_target() -> str:
    goos = {"darwin": "darwin", "linux": "linux", "win32": "windows"}.get(sys.platform)
    machine = platform.machine().lower()
    goarch = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    if not goos or not goarch:
        raise SystemExit(f"build_wheels: no wheel target for this host ({sys.platform}/{machine})")
    return f"{goos}/{goarch}"


def run(cmd: list[str], **kw) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def build_binaries(target: str) -> None:
    goos, goarch = target.split("/")
    shutil.rmtree(BIN, ignore_errors=True)
    BIN.mkdir(parents=True)
    env = dict(os.environ, GOOS=goos, GOARCH=goarch, CGO_ENABLED="0", GOWORK="off", GOFLAGS="-mod=readonly")
    run(["go", "build", "-trimpath", "-ldflags=-s -w", "-o", str(BIN) + os.sep, *PACKAGES.values()], cwd=PINS, env=env)


def build_wheel(target: str, outdir: Path) -> Path:
    before = set(outdir.glob("*.whl")) if outdir.is_dir() else set()
    env = dict(os.environ, VUKA_WHEEL_PLATFORM=PLATFORMS[target])
    run([sys.executable, "-m", "build", "--wheel", "--outdir", str(outdir), str(ROOT)], env=env)
    new = sorted(set(outdir.glob("*.whl")) - before) or sorted(outdir.glob(f"*{PLATFORMS[target]}.whl"))
    if len(new) != 1:
        raise SystemExit(f"build_wheels: expected one new wheel in {outdir}, found {[p.name for p in new]}")
    return new[0]


def check_wheel(wheel: Path, target: str) -> None:
    """The wheel is tagged for the target and carries both binaries, executable."""
    exe = ".exe" if target.startswith("windows/") else ""
    if not wheel.name.endswith(f"-py3-none-{PLATFORMS[target]}.whl"):
        raise SystemExit(f"build_wheels: {wheel.name} isn't tagged py3-none-{PLATFORMS[target]}")
    with zipfile.ZipFile(wheel) as z:
        names = {i.filename: i for i in z.infolist()}
        for name in PACKAGES:
            info = names.get(f"vuka/_bin/{name}{exe}")
            if info is None:
                raise SystemExit(f"build_wheels: {wheel.name} has no vuka/_bin/{name}{exe}")
            if not exe and not (info.external_attr >> 16) & stat.S_IXUSR:
                raise SystemExit(f"build_wheels: vuka/_bin/{name} isn't executable in {wheel.name}")
        meta = next(n for n in names if n.endswith(".dist-info/WHEEL"))
        wheel_file = z.read(meta).decode()
        if "Root-Is-Purelib: false" not in wheel_file:
            raise SystemExit(f"build_wheels: {wheel.name} is marked purelib")
    print(f"build_wheels: {wheel.name} ({wheel.stat().st_size / 1e6:.1f} MB)", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("targets", nargs="*", help="GOOS/GOARCH targets, or 'all' (default: the host)")
    ap.add_argument("--outdir", type=Path, default=ROOT / "dist")
    args = ap.parse_args()

    targets = args.targets or [host_target()]
    if targets == ["all"]:
        targets = list(PLATFORMS)
    for t in targets:
        if t not in PLATFORMS:
            raise SystemExit(f"build_wheels: unknown target {t!r}; known: {', '.join(PLATFORMS)}")
    outdir = args.outdir.resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    try:
        for t in targets:
            build_binaries(t)
            check_wheel(build_wheel(t, outdir), t)
    finally:
        shutil.rmtree(BIN, ignore_errors=True)


if __name__ == "__main__":
    main()
