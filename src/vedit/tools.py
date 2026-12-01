"""Locating and running FFmpeg / ffprobe."""

from __future__ import annotations

import functools
import glob
import json
import os
import shutil
import subprocess
from pathlib import Path


class ToolError(RuntimeError):
    pass


@functools.cache
def find_exe(name: str) -> str:
    """Locate ffmpeg/ffprobe: $FFMPEG/$FFPROBE, then PATH, then the winget install folder."""
    candidates = [os.environ.get(name.upper()), shutil.which(name)]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates += glob.glob(
            os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "*", "bin", f"{name}.exe")
        )
    for c in candidates:
        if c and Path(c).exists():
            return c
    raise ToolError(f"{name} not found. Install FFmpeg (winget install Gyan.FFmpeg) or set {name.upper()}=path")


def ffprobe_json(path: Path) -> dict:
    cmd = [
        find_exe("ffprobe"), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise ToolError(f"ffprobe failed on {path}: {r.stderr.strip()}")
    return json.loads(r.stdout)


def ffmpeg_stderr(args: list[str]) -> str:
    """Run ffmpeg (analysis only, output to null) and return its stderr log."""
    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostats", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise ToolError(f"ffmpeg failed: {' '.join(args)}\n{r.stderr[-2000:]}")
    return r.stderr


def ffmpeg_stdout(args: list[str]) -> str:
    """Run ffmpeg (analysis only) and return what it prints on stdout (e.g. filter metadata)."""
    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostats", "-nostdin", "-loglevel", "error", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise ToolError(f"ffmpeg failed: {' '.join(args)}\n{r.stderr[-2000:]}")
    return r.stdout
