"""Small JSON cache under cache/<kind>/, keyed by a content hash of the media.

The hash reads the file size plus three 1 MiB samples (start, middle, end),
so it is fast on multi-GB footage and stays the same when a file is copied
or moved to another drive.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from vedit import project

_CHUNK = 1 << 20


def quick_hash(path: Path) -> str:
    path = Path(path)
    size = path.stat().st_size
    h = hashlib.sha256(str(size).encode())
    with open(path, "rb") as f:
        for pos in (0, max(0, size // 2 - _CHUNK // 2), max(0, size - _CHUNK)):
            f.seek(pos)
            h.update(f.read(_CHUNK))
    return h.hexdigest()[:24]


def _path(kind: str, key: str) -> Path:
    return project.project_dir("cache") / kind / f"{key}.json"


def load(kind: str, key: str) -> dict | None:
    p = _path(kind, key)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def save(kind: str, key: str, data: dict) -> None:
    project.write_cache(_path(kind, key), json.dumps(data, indent=1, ensure_ascii=False))
