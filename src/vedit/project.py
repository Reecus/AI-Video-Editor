"""Project folders and the write-safety rules.

Originals are never written to: vedit only writes inside the project's
output/, cache/, transcripts/ and edit_plans/ folders, and generated outputs
are never overwritten (new files get a version suffix).

Original media usually lives *outside* the project (any drive or folder).
Every media path vedit resolves is recorded in cache/media_roots.txt; the
Claude Code hook (.claude/hooks/protect_input.py) reads that file and blocks
writes there, the same way it protects input/.

One exception, for finished work the user asked for next to his footage (vedit.deliver): new
files inside a folder named "Archivos de edición" or "Export" directly in a media folder
(`check_delivery`). Nothing there is ever overwritten, and those folders are never media roots.

Set VEDIT_ROOT to point vedit at another project folder (used by tests).
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

_DEFAULT_ROOT = Path(__file__).resolve().parents[2]
WRITABLE_DIRS = ("output", "cache", "transcripts", "edit_plans")
MEDIA_ROOTS_FILE = "media_roots.txt"
# folders vedit may create inside a media folder for finished work (vedit.deliver): Resolve files, final video
DELIVERY_DIRS = ("Archivos de edición", "Export")


class UnsafeWriteError(RuntimeError):
    """Raised when something tries to write outside the allowed folders or over an existing output."""


def root() -> Path:
    return Path(os.environ.get("VEDIT_ROOT") or _DEFAULT_ROOT).resolve()


def project_dir(name: str) -> Path:
    """Path of a top-level project folder, e.g. project_dir("output")."""
    return root() / name


def _is_under(path: Path, base: Path) -> bool:
    return path == base or base in path.parents


def check_writable(path: Path) -> Path:
    """Return the resolved path if vedit may write it, else raise UnsafeWriteError."""
    p = Path(path).resolve()
    r = root()
    if _is_under(p, r / "input"):
        raise UnsafeWriteError(f"refusing to write into input/ (read-only originals): {p}")
    for protected in media_roots():
        if _is_under(p, protected):
            raise UnsafeWriteError(f"refusing to write into an original media location: {p}")
    if not any(_is_under(p, r / d) for d in WRITABLE_DIRS):
        allowed = ", ".join(f"{d}/" for d in WRITABLE_DIRS)
        raise UnsafeWriteError(f"vedit only writes inside {allowed} of {r}; got {p}")
    return p


def _name(s: str) -> str:
    return unicodedata.normalize("NFC", s).casefold()


def delivery_dir_of(path: Path) -> Path | None:
    """The delivery folder (DELIVERY_DIRS) `path` is in, when that folder sits directly in a folder of originals."""
    p = Path(path).resolve()
    names = {_name(d) for d in DELIVERY_DIRS}
    for d in [p, *p.parents]:
        if _name(d.name) in names:
            parent = Path(str(d.parent).lower())
            for k in media_roots():  # a media folder, inside one, or holding an original file directly
                k = Path(str(k).lower())
                if _is_under(parent, k) or k.parent == parent:
                    return d
            return None
    return None


def check_delivery(path: Path) -> Path:
    """Resolved path of a NEW file in a delivery folder next to the footage (see the module doc).

    Raises UnsafeWriteError when the path is not inside such a folder, is the folder of an original,
    is under input/, or already exists (never overwritten).
    """
    p = Path(path).resolve()
    d = delivery_dir_of(p)
    if d is None:
        raise UnsafeWriteError(f"not inside an '{DELIVERY_DIRS[0]}' or '{DELIVERY_DIRS[1]}' folder of a media folder: {p}")
    if _is_under(p, root() / "input"):
        raise UnsafeWriteError(f"refusing to write into input/ (read-only originals): {p}")
    if p == d:
        return p
    if p.exists():
        raise UnsafeWriteError(f"refusing to overwrite existing output: {p}")
    return p


def write_new(path: Path, text: str) -> Path:
    """Write a new text file. Never overwrites: fails if the file exists."""
    p = check_writable(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(p, "x", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except FileExistsError as e:
        raise UnsafeWriteError(f"refusing to overwrite existing output: {p}") from e
    return p


def write_cache(path: Path, text: str) -> Path:
    """Write (or replace) a regenerable file under cache/. Atomic replace."""
    p = check_writable(path)
    if not _is_under(p, root() / "cache"):
        raise UnsafeWriteError(f"write_cache is only for cache/: {p}")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, p)
    return p


def next_version(folder: Path, stem: str, ext: str) -> tuple[Path, int]:
    """First free '<stem>_vNNN<ext>' in folder (folder need not exist)."""
    pat = re.compile(rf"^{re.escape(stem)}_v(\d{{3,}})\.", re.IGNORECASE)
    taken = [int(m.group(1)) for f in (folder.iterdir() if folder.exists() else []) if (m := pat.match(f.name))]
    n = max(taken, default=0) + 1
    return folder / f"{stem}_v{n:03d}{ext}", n


# ---------------------------------------------------------------- media roots registry


def _roots_file() -> Path:
    return root() / "cache" / MEDIA_ROOTS_FILE


def media_roots() -> list[Path]:
    """Original-media locations recorded so far (files or folders)."""
    f = _roots_file()
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(Path(line))
    return out


def register_media_roots(paths: list[Path]) -> None:
    """Record original-media files/folders so the hook and check_writable protect them."""
    r = root()
    known = media_roots()
    new: list[Path] = []
    for p in paths:
        p = Path(p).resolve()
        # input/ is protected anyway; generated folders and the synthetic
        # clips in tests/ are not originals.
        if any(_is_under(p, r / d) for d in ("input", "tests", *WRITABLE_DIRS)):
            continue
        if delivery_dir_of(p) is not None:  # our own finished work next to the footage, not an original
            continue
        # Already covered (case-insensitive, as on Windows)?
        if any(_is_under(Path(str(p).lower()), Path(str(k).lower())) for k in known + new):
            continue
        new.append(p)
    if not new:
        return
    header = (
        "# Original media locations used by vedit. Written automatically.\n"
        "# The Claude Code hook blocks writes, moves and deletes under these paths.\n"
    )
    lines = [str(p) for p in media_roots()] + [str(p) for p in new]
    write_cache(_roots_file(), header + "\n".join(lines) + "\n")
