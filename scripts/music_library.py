"""List a music library with what may be used (read-only).

    python scripts/music_library.py [E:/Proyectos/Musica] [--all]

A track is usable when it has no credits file next to it, or one without a note of the user's about a
copyright problem ("tiene pedos con tiktok", "no usar"); copies of a flagged song elsewhere are flagged too
(vedit.music.track_status / library). Epidemic Sound tracks (ES_ files) are marked: the user subscribes.
Prints usable tracks by folder with their length; --all also lists the flagged ones with the note.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vedit import music as mu  # noqa: E402
from vedit.probe import probe  # noqa: E402


def _length(path: str) -> str:
    try:
        s = probe(Path(path)).duration
    except Exception:  # noqa: BLE001 - unreadable files are listed without a length
        return "  ?  "
    return f"{int(s // 60)}:{int(s % 60):02d}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root", nargs="?", default="E:/Proyectos/Musica")
    ap.add_argument("--all", action="store_true", help="also list the flagged tracks")
    args = ap.parse_args(argv)
    root = Path(args.root)
    lib = mu.library(root)
    ok = [t for t in lib if t.status != "flagged"]
    bad = [t for t in lib if t.status == "flagged"]
    print(f"{root}: {len(lib)} tracks, {len(ok)} usable, {len(bad)} flagged\n")
    folder = None
    for t in ok:
        rel = Path(t.file).relative_to(root)
        if rel.parent != folder:
            folder = rel.parent
            print(f"[{folder}]")
        tag = "ES " if t.epidemic else ("   " if t.status == "ok" else "cr ")
        print(f"  {tag}{_length(t.file):>6}  {rel.name}")
    print("\nES = Epidemic Sound, cr = has a licence/credit to put in the description")
    if args.all and bad:
        print("\nflagged (do not use):")
        for t in bad:
            print(f"  {Path(t.file).relative_to(root)}\n      {' / '.join(t.notes)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
