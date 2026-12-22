"""A talking-to-camera job (jobs/<name>.yaml) from one or more clips, filled in from jobs/_talking_vlog.yaml.

`vedit vlog-job <files|folder|glob...> --format portrait|landscape --music <chill track> [--max-words 3]`:
  - sources: the clips in recorded order (the container's creation_time; name order when it is missing).
    Folders give their top-level clips. Not: DJI .LRF low-res files, the folders vedit writes there;
  - name: the single file's name, else the folder's (lower case, spaces -> _), or --name;
  - resolution: the footage's own size in the asked orientation (4K landscape -> 3840x2160, or 2160x3840
    on a portrait timeline), never above the source: "the best quality the footage allows";
  - b-roll: a `broll/` folder next to the footage, when there is one;
  - delivery folder (vedit deliver --to): the folder of the clips (their common folder).
Never overwrites a job file.
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

from vedit import project
from vedit.media import collect
from vedit.tools import find_exe

TEMPLATE = "_talking_vlog.yaml"
DELIVERY_DIRS = set(project.DELIVERY_DIRS)
DEFAULT_MAX_WORDS = 3


def creation_time(path: Path) -> datetime | None:
    """The container's creation_time tag (UTC), or None."""
    try:
        out = subprocess.run([find_exe("ffprobe"), "-v", "error", "-show_entries", "format_tags=creation_time",
                              "-of", "json", str(path)], capture_output=True, text=True, timeout=30).stdout
        t = json.loads(out or "{}").get("format", {}).get("tags", {}).get("creation_time")
        return datetime.fromisoformat(t.replace("Z", "+00:00")) if t else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def clips(specs: list[str], when=creation_time) -> list[Path]:
    """The camera clips of these files/folders/patterns, in recorded order."""
    files, _ = collect(specs, "video", Path.cwd())
    files = [f for f in files if f.suffix.lower() != ".lrf" and not (set(f.parts) & DELIVERY_DIRS)]
    if not files:
        raise ValueError("no camera clips found")
    stamps = {f: when(f) for f in files}
    if all(stamps.values()):
        files.sort(key=lambda f: (stamps[f], f.name.lower()))
    return files


def job_name(files: list[Path], specs: list[str]) -> str:
    one = Path(specs[0].strip('"')) if len(specs) == 1 else None
    base = files[0].stem if len(files) == 1 else (one.name if one and one.is_dir() else files[0].parent.name)
    name = re.sub(r"[^\w-]+", "_", base.strip().lower()).strip("_")
    return name or "vlog"


def delivery_folder(files: list[Path]) -> Path:
    parents = [f.parent for f in files]
    common = parents[0]
    while not all(p == common or common in p.parents for p in parents):
        common = common.parent
    return common


def native_size(sizes: list[tuple[int, int]], fmt: str) -> tuple[int, int]:
    """Timeline size from the footage: its largest short side, 16:9 (or 1:1) in the asked orientation."""
    short = max(min(w, h) for w, h in sizes)
    short -= short % 2
    long_ = round(short * 16 / 9 / 2) * 2
    return {"portrait": (short, long_), "landscape": (long_, short), "square": (short, short)}[fmt]


def _q(p: Path | str) -> str:
    return '"' + str(p).replace("\\", "/") + '"'


def job_text(files: list[Path], name: str, fmt: str, size: tuple[int, int], music: Path,
             max_words: int = DEFAULT_MAX_WORDS, target: str | None = None, template: str | None = None) -> str:
    t = template if template is not None else (project.root() / "jobs" / TEMPLATE).read_text(encoding="utf-8")
    t = t.replace("\r\n", "\n")
    folder = delivery_folder(files)
    header = (f"# Talking-to-camera video, made by `vedit vlog-job` from jobs/{TEMPLATE}.\n"
              f"# Delivery folder (vedit deliver --to): {str(folder).replace(chr(92), '/')}\n"
              f"# Rules for the plan: docs/talking_vlog_template.md.\n")
    t, k = re.subn(r"\A(?:#.*\n)+", header, t, count=1)
    if k != 1:
        raise ValueError(f"jobs/{TEMPLATE} changed: cannot find the header")

    def put(token: str, text: str) -> None:
        nonlocal t
        if token not in t:
            raise ValueError(f"jobs/{TEMPLATE} changed: cannot find {token}")
        t = t.replace(token, text)

    put('  - "<SOURCES>"   # every clip, in recorded order (creation_time)',
        "\n".join(f"  - {_q(f)}" for f in files))
    broll = folder / "broll"
    if broll.is_dir():
        put("  broll: []", f"  broll:\n    - {_q(broll)}   # the user's own b-roll clips")
    put("<NAME>", name)
    put('"<MUSIC>"', _q(music))
    put("<FORMAT>", fmt)
    put("<RESOLUTION>", f"[{size[0]}, {size[1]}]")
    put("<MAX_WORDS>", str(max_words))
    if target:
        put("# target_duration: 60s     # asked in phase 1; without one the plan keeps what is worth keeping",
            f"target_duration: {target}")
    left = [l for l in t.splitlines()
            if re.search(r"<[A-Z_]+>", l) and not l.lstrip().startswith("#")]
    if left:
        raise ValueError(f"jobs/{TEMPLATE} has a placeholder this tool does not fill: {left[0].strip()}")
    return t


def write_job(name: str, text: str) -> Path:
    path = project.root() / "jobs" / f"{name}.yaml"
    if path.exists():
        raise project.UnsafeWriteError(f"job exists (not overwritten): {path}")
    with open(path, "x", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path

