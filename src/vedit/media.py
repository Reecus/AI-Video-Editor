"""Turn user-given media paths (files, folders, glob patterns) into file lists.

Paths can point anywhere: another drive, a camera card, a network share.
Rules:
  - a file is taken as is (it must have an extension of the expected kind)
  - a folder contributes its matching files, not recursive, in natural order
    (take2 before take10)
  - a glob pattern (*, ?, [..], ** for recursion) contributes its matches
  - ~ and environment variables are expanded; relative paths are resolved
    against `base` (the job's media_root, or the project root)
Hidden files and macOS "._" resource files are skipped.
"""

from __future__ import annotations

import glob
import os
import re
from pathlib import Path

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".mxf", ".avi", ".m4v", ".webm", ".mts", ".m2ts", ".braw"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".exr", ".dpx"}
AUDIO_EXT = {".wav", ".mp3", ".aac", ".m4a", ".flac", ".ogg", ".aif", ".aiff", ".opus"}

KIND_EXT = {
    "video": VIDEO_EXT,
    "image": IMAGE_EXT,
    "audio": AUDIO_EXT,
    "any": VIDEO_EXT | IMAGE_EXT | AUDIO_EXT,
}
_GLOB_CHARS = re.compile(r"[*?\[]")


class MediaPathError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("\n".join(problems))


def expand(spec: str | Path, base: Path) -> Path:
    """Expand ~ / env vars and make the path absolute (relative to base)."""
    p = Path(os.path.expandvars(os.path.expanduser(str(spec).strip().strip('"'))))
    return p if p.is_absolute() else base / p


def _natural_key(p: Path) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def _visible(p: Path) -> bool:
    return not (p.name.startswith(".") or p.name.startswith("._"))


def kind_of(path: Path) -> str | None:
    ext = path.suffix.lower()
    for kind in ("video", "image", "audio"):
        if ext in KIND_EXT[kind]:
            return kind
    return None


def glob_base(p: Path) -> Path:
    """The folder part of a glob pattern before the first wildcard."""
    parts = []
    for part in p.parts:
        if _GLOB_CHARS.search(part):
            break
        parts.append(part)
    return Path(*parts) if parts else Path(".")


def collect(specs: list[str | Path], kind: str, base: Path) -> tuple[list[Path], list[Path]]:
    """Resolve path specs to media files.

    Returns (files, roots): the matching files in order, and the file/folder
    locations they came from (to register as protected originals).
    Raises MediaPathError listing every problem at once.
    """
    exts = KIND_EXT[kind]
    files: list[Path] = []
    roots: list[Path] = []
    problems: list[str] = []

    for spec in specs:
        p = expand(spec, base)
        # a real file or folder named with brackets ("Track [NCS Release].mp3") is that
        # path, not a pattern: only paths that do not exist are tried as globs
        if _GLOB_CHARS.search(str(p)) and not p.exists():
            matches = sorted(
                (Path(m) for m in glob.glob(str(p), recursive=True)),
                key=lambda m: [_natural_key(x) for x in [m.parent, m]],
            )
            found = [m for m in matches if m.is_file() and _visible(m) and m.suffix.lower() in exts]
            if not found:
                problems.append(f"no {kind} files match {spec}")
            files += found
            roots.append(glob_base(p))
        elif p.is_dir():
            found = sorted(
                (m for m in p.iterdir() if m.is_file() and _visible(m) and m.suffix.lower() in exts),
                key=_natural_key,
            )
            if not found:
                problems.append(f"no {kind} files in folder {p} (extensions: {', '.join(sorted(exts))})")
            files += found
            roots.append(p)
        elif p.is_file():
            if p.suffix.lower() not in exts:
                problems.append(f"not a {kind} file (by extension): {p}")
            else:
                files.append(p)
                roots.append(p)
        else:
            problems.append(f"path not found: {p}" + (f"  (from '{spec}')" if str(spec) != str(p) else ""))

    if problems:
        raise MediaPathError(problems)

    seen, unique = set(), []
    for f in files:
        key = str(f.resolve()).lower()
        if key not in seen:
            seen.add(key)
            unique.append(f.resolve())
    return unique, [r.resolve() for r in roots]
