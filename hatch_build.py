"""Wheel build hook: a wheel carrying the engine and compiler is platform-tagged.

``scripts/build_wheels.py`` puts a target's ``vuka-engine`` and ``vuka`` in
``src/vuka/_bin`` and sets ``VUKA_WHEEL_PLATFORM`` to the target's wheel
platform tag (``macosx_12_0_arm64``, ``win_amd64``, …); the wheel is then
``py3-none-<platform>``. Without binaries the wheel stays pure
(``py3-none-any``) and the SDK finds the binaries on PATH or in the Go bin
dirs.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

PLATFORM_ENV = "VUKA_WHEEL_PLATFORM"


class BundledBinaries(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if self.target_name != "wheel" or version == "editable":
            return
        bin_dir = Path(self.root) / "src" / "vuka" / "_bin"
        binaries = sorted(p.name for p in bin_dir.iterdir() if not p.name.startswith(".")) if bin_dir.is_dir() else []
        platform = os.environ.get(PLATFORM_ENV, "").strip()
        if not binaries:
            if platform:
                raise RuntimeError(f"{PLATFORM_ENV}={platform} but {bin_dir} holds no binaries")
            return
        if not platform:
            raise RuntimeError(
                f"{bin_dir} holds {', '.join(binaries)} but {PLATFORM_ENV} isn't set: build platform wheels "
                "with scripts/build_wheels.py, or remove the directory for a pure wheel"
            )
        build_data["pure_python"] = False
        build_data["tag"] = f"py3-none-{platform}"
