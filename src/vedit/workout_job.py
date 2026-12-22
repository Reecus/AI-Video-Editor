"""A workout job (jobs/dia<N>.yaml) from a day's folder, filled in from jobs/_workout.yaml.

`vedit workout-job <day folder> --music <workout track> [--focus "legs"]`:
  - name dia<N> from the folder name ("Dia 96" -> dia96);
  - sources: the folder's camera clips in recorded (name) order, top level only. Not: low-res DJI .LRF
    files (vedit.motion finds them itself), finished renders named like the day ("Dia92.mov"), and the
    folders vedit writes there (Archivos de edición, Export);
  - images: the folder's pictures (the macros screenshots for "esto fue lo que comí ayer");
  - b-roll: the template's Day-1 clips + the day's own clips (the after poses, filmed silent at the end);
  - music: the template's intro track + the workout track chosen with the user (scripts/music_library.py).
Never overwrites a job file.
"""

from __future__ import annotations

import re
from pathlib import Path

from vedit import project
from vedit.deliver import day_number

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".m4v", ".avi", ".mts"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
TEMPLATE = "_workout.yaml"
FOCUS_TODO = "<read it from the transcript>"
_RENDER = re.compile(r"d[ií]a\s*_?\d+.*", re.IGNORECASE)


def day_files(folder: Path) -> tuple[list[Path], list[Path]]:
    """(camera clips, pictures) at the top of a day's folder, sorted by name."""
    clips, pics = [], []
    for f in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
        if not f.is_file():
            continue
        ext = f.suffix.lower()
        if ext in VIDEO_EXT:
            if _RENDER.fullmatch(f.stem):
                continue  # a finished render of the day (Dia92.mov), not footage
            clips.append(f)
        elif ext in IMAGE_EXT:
            pics.append(f)
    return clips, pics


def _q(p: Path | str) -> str:
    return '"' + str(p).replace("\\", "/") + '"'


def job_text(folder: Path, music: Path, focus: str | None = None, template: str | None = None) -> tuple[str, str]:
    """(job name, YAML text) for a day's folder."""
    n = day_number(folder.name)
    if n is None:
        raise ValueError(f"no day number in the folder name: {folder.name!r} (expected e.g. 'Dia 96')")
    clips, pics = day_files(folder)
    if not clips:
        raise ValueError(f"no camera clips in {folder}")
    name = f"dia{n}"
    t = template if template is not None else (project.root() / "jobs" / TEMPLATE).read_text(encoding="utf-8")
    t = t.replace("\r\n", "\n")
    folder_s = str(folder).replace("\\", "/")

    def put(pattern: str, make, what: str) -> None:
        nonlocal t
        t, k = re.subn(pattern, make, t, count=1, flags=re.M)
        if k != 1:
            raise ValueError(f"jobs/{TEMPLATE} changed: cannot find {what}")

    header = (f"# Day {n} of the 20-minute exercise challenge, made by `vedit workout-job` from jobs/{TEMPLATE}.\n"
              f"# Folder: {folder_s}. Rules for the plan: docs/workout_template.md.\n")
    put(r"^# Template for a day.*\n(?:#.*<\.\.\.>.*\n)?", lambda m: header, "the header")
    put(r"^name: .*$", lambda m: f"name: {name}", "name:")
    sources = "\n".join(f"  - {_q(c)}" for c in clips)
    put(r'^  - ".*<NNN>.*$', lambda m: sources, "the sources placeholder")
    own = ("    # the day's own clips: the after poses (filmed silent at the end) come from here\n"
           + "".join(f"    - {_q(c)}\n" for c in clips))
    put(r"^  broll:\n(?:    - .*\n)+", lambda m: m.group(0) + own, "the broll list")
    if pics:
        images = ('  # pictures in the day folder (macros screenshots for "esto fue lo que comí ayer")\n  images:\n'
                  + "".join(f"    - {_q(p)}\n" for p in pics))
        put(r"^  # \[chill intro", lambda m: images + m.group(0), "the music comment")
    put(r'^    - "<an energetic track.*$', lambda m: f"    - {_q(music)}", "the workout track placeholder")
    t = t.replace("<NNN>", str(n)).replace("<upper body | legs | full body>", focus or FOCUS_TODO)
    left = [l for l in t.splitlines() if "<" in l and not l.lstrip().startswith("#") and FOCUS_TODO not in l]
    if left:
        raise ValueError(f"jobs/{TEMPLATE} has a placeholder this tool does not fill: {left[0].strip()}")
    return name, t


def write_job(folder: Path, music: Path, focus: str | None = None) -> Path:
    name, text = job_text(folder, music, focus)
    path = project.root() / "jobs" / f"{name}.yaml"
    if path.exists():
        raise project.UnsafeWriteError(f"job exists (not overwritten): {path}")
    with open(path, "x", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path
