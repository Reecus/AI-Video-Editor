"""Check timeline for the workout set detection (vedit.motion): every source whole, uncut, on V1, with a
marker at each detected set start, first-rep start, first-rep end and set end. Scrub it in Resolve
and note the markers that are off; the list next to it holds the same times to correct.

    python scripts/set_check_timeline.py edit_plans/<name>/<name>_digest_<hash>.json

Writes output/<name>/<name>_setcheck_vNNN.fcpxml + .md + _markers.edl (never overwrites). Read-only on
the media. Resolve does not show the FCPXML clip markers (dia95, 2026-12-08): import the EDL instead, with
Media Pool -> right-click the timeline -> Timelines -> Import -> Timeline Markers from EDL.
"""

from __future__ import annotations

import json
import sys
from fractions import Fraction
from pathlib import Path

from vedit import project
from vedit.exporters import fcpxml
from vedit.probe import probe
from vedit.timeline import Clip, Timeline


COLORS = {"set start": "ResolveColorGreen", "rep 1 start": "ResolveColorYellow",
          "rep 1 end": "ResolveColorYellow", "set end": "ResolveColorRed"}
TL_START_H = 1  # Resolve starts timelines at 01:00:00:00 (resolve_notes §8)


def ndf_tc(frame: int, fps: Fraction) -> str:
    """Timeline frame -> Resolve non-drop timecode (counted at the rounded base, 30 for 29.97)."""
    base = round(fps)
    f = frame + TL_START_H * 3600 * base
    return f"{f // (3600 * base):02d}:{f // (60 * base) % 60:02d}:{f // base % 60:02d}:{f % base:02d}"


def edl(title: str, marks: list[tuple[int, str, str]], fps: Fraction) -> str:
    """Timeline markers as Resolve writes them in an EDL (Import -> Timeline Markers from EDL)."""
    out = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for i, (f, note, color) in enumerate(marks, 1):
        a, b = ndf_tc(f, fps), ndf_tc(f + 1, fps)
        out += [f"{i:03d}  001      V     C        {a} {b} {a} {b}  ", f" |C:{color} |M:{note} |D:1", ""]
    return "\r\n".join(out)  # EDLs are CRLF text


def main(digest_path: str) -> None:
    d = json.loads(Path(digest_path).read_text(encoding="utf-8"))
    name = d["name"]
    fps = Fraction(d["fps"])
    w, h = d["size"]
    tl = Timeline(name=f"{name}_setcheck", fps=fps, width=w, height=h)
    rec, offsets, rates = 0, {}, {}
    for i, src in enumerate(d["sources"]):
        m = probe(Path(src["path"]))
        rate = m.frame_rate or fps
        dur = src["frames"] if rate == fps else round(Fraction(src["frames"]) * fps / rate)
        tl.clips.append(Clip(m, "V1", rec, dur, src_in=0, name=m.name.rsplit(".", 1)[0]))
        offsets[i], rates[i] = rec, rate
        rec += dur

    rows = []
    marks: dict[int, list[str]] = {}
    color: dict[int, str] = {}
    for s in d["segments"]:
        if s["kind"] != "set":
            continue
        k, rate = s["source"], rates[s["source"]]
        to_tl = lambda f: offsets[k] + (f if rate == fps else round(Fraction(f) * fps / rate))  # noqa: E731
        a, b = s["span"]
        ra, rb = s["rep"]
        info = f"~{s['reps']} reps of {s['period']}s"
        for f, note in ((a, f"{s['id']} set start ({info})"), (ra, f"{s['id']} rep 1 start"),
                        (rb, f"{s['id']} rep 1 end"), (b - 1, f"{s['id']} set end")):
            marks.setdefault(to_tl(f), []).append(note)
            color.setdefault(to_tl(f), COLORS[note.split(" ", 1)[1].split(" (")[0]])
        t = lambda f: ndf_tc(to_tl(f), fps)  # noqa: E731  (the timecode Resolve shows)
        rows.append(f"| {s['id']} | {k + 1} | {t(a)} | {t(ra)} | {t(rb)} | {t(b - 1)} "
                    f"| {s['reps']} | {s['period']} | |")
    tl.markers = [(f, " + ".join(n)) for f, n in sorted(marks.items())]

    out_dir = project.root() / "output" / name
    out, _ = project.next_version(out_dir, f"{name}_setcheck", ".fcpxml")
    project.write_new(out, fcpxml.export(tl))
    ed = out.with_name(out.stem + "_markers.edl")
    project.write_new(ed, edl(tl.name, [(f, n, color[f]) for f, n in tl.markers], fps))
    md = out.with_suffix(".md")
    project.write_new(md, "\n".join([
        f"# Set check: {name} (digest {d['hash']})",
        "",
        f"Timeline: `{out.name}`, markers: `{ed.name}` (Media Pool -> right-click the timeline -> Timelines ->",
        "Import -> Timeline Markers from EDL). Green = set start, yellow = first rep start/end, red = set end.",
        "Times are the Resolve timeline timecode (starts 01:00:00:00). Fill in **real** only where a marker is",
        "off by more than ~15 frames, e.g. `start 01:03:34:00`, `end 01:03:44:10`, `squats start 01:04:12:00`.",
        "",
        "| set | src | start | rep 1 start | rep 1 end | end | reps | s/rep | real |",
        "|---|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        "Missed sets (not detected at all):",
        "",
    ]))
    print(f"wrote {out}\n      {ed.name}\n      {md.name}  ({len(rows)} sets, {len(tl.markers)} markers)")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
