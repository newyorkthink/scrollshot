#!/usr/bin/env python3
"""Universal X11 clipboard export for ScrollShot (xclip primary, copyq fallback)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

SYSTEM_XCLIP_PATHS = (
    Path("/usr/bin/xclip"),
    Path("/bin/xclip"),
    Path("/usr/local/bin/xclip"),
)

SYSTEM_COPYQ_PATHS = (
    Path("/usr/bin/copyq"),
    Path("/bin/copyq"),
    Path("/usr/local/bin/copyq"),
)


def host_environment() -> dict[str, str]:
    """Build a host environment stripped of launcher/AppImage library overrides."""

    environment = os.environ.copy()
    for variable in ("LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG", "LD_PRELOAD"):
        environment.pop(variable, None)
    return environment


def _find_executable(
    name: str,
    system_paths: tuple[Path, ...],
    environment: dict[str, str],
) -> str | None:
    for candidate in system_paths:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which(name, path=environment.get("PATH"))


def copy_png_to_clipboard(
    png_path: Path,
    *,
    environment: dict[str, str] | None = None,
    timeout: float = 3.0,
) -> bool:
    """Copy a PNG file to the X11 clipboard without tying ScrollShot to CopyQ.

    Uses standard X11 ``xclip`` first so any clipboard manager (CopyQ, Klipper,
    Diodon, Clipit) or plain X11 session receives the image. Falls back to
    ``copyq`` only when ``xclip`` is unavailable.
    """

    env = dict(environment) if environment is not None else host_environment()
    png_path = Path(png_path)
    if not png_path.is_file():
        return False

    xclip = _find_executable("xclip", SYSTEM_XCLIP_PATHS, env)
    if xclip is not None:
        try:
            # xclip forks a background helper to serve X11 CLIPBOARD selections.
            # Redirecting stdin/stdout/stderr to DEVNULL prevents subprocess.run
            # from hanging on inherited pipes while xclip stays alive.
            completed = subprocess.run(
                [
                    xclip,
                    "-selection",
                    "clipboard",
                    "-t",
                    "image/png",
                    "-i",
                    str(png_path),
                ],
                check=False,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
            if completed.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    copyq = _find_executable("copyq", SYSTEM_COPYQ_PATHS, env)
    if copyq is not None:
        try:
            png_bytes = png_path.read_bytes()
            write_result = subprocess.run(
                [copyq, "write", "image/png", "-"],
                input=png_bytes,
                check=False,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
            if write_result.returncode == 0:
                select_result = subprocess.run(
                    [copyq, "select", "0"],
                    check=False,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                )
                if select_result.returncode == 0:
                    return True
        except (OSError, subprocess.SubprocessError):
            pass

    return False
