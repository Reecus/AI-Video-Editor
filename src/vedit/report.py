"""Edit report (milestone 7): the JSON report of a timeline as readable Markdown.

`<name>_<kind>_vNNN_report.md` sits next to the timeline: what was decided (plan
segments and cuts with their reasons, zooms, beat moves), which media and assets
were used, every setting, the Resolve import steps, and the command that
reproduces the run. Built only from the `.json` report, so it can be
(re)made later for any timeline: `vedit report <timeline.json>`.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from vedit.timecode import fmt_hms


def _sec(frames: int | None, fps: Fraction) -> str:
    return "-" if frames is None else fmt_hms(frames / float(fps))


def _cell(x) -> str:
    return str(x).replace("|", "\\|").replace("\n", " / ")


def _table(head: list[str], rows: list[list]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return out + [""]


def _settings(d: dict | None, skip: tuple = ()) -> str:
    if not d:
        return "-"
    return ", ".join(f"{k} {v}" for k, v in d.items() if v is not None and k not in skip) or "-"


def _dur(s) -> str:
    return "to the segment end" if s is None else f"{s} s"


def _zoom_scale(z: dict) -> str:
    if z.get("keys"):
        vals = [k[1] for k in z["keys"]]
        peak = max(vals, key=lambda v: abs(v - 1))
        return f"up to {peak:g} (animated)"
    return "-" if z.get("scale") is None else f"{z['scale']:g}"


def outputs_for(json_path: Path) -> dict[str, Path]:
    """The files that belong to a timeline report (some may not exist)."""
    base = json_path.with_suffix("")
    return {
        "timeline": base.with_suffix(".fcpxml"),
        "subtitles": base.with_suffix(".srt"),
        "captions": base.with_name(base.name + "_captions.mov"),
        "timer": base.with_name(base.name + "_timer.mov"),
        "preview": base.with_name(base.name + "_preview.mp4"),
        "settings": json_path,
        "report": base.with_name(base.name + "_report.md"),
    }


def to_markdown(r: dict, json_path: Path) -> str:
    tl = r.get("timeline", {})
    fps = Fraction(tl.get("fps", "30"))
    job = r.get("job") or {}
    name = json_path.stem
    out: list[str] = [f"# Edit report: {name}", ""]

    plan = r.get("plan")
    if plan:
        out += [f"**{plan.get('title', '')}**", "", plan.get("story", ""), ""]
    w, h = (tl.get("size") or [None, None])[:2]
    out += [
        f"- Created {r.get('created', '?')} by vedit {r.get('vedit', '?')}",
        f"- Timeline: {w}x{h} {job.get('format', '')}, {tl.get('fps')} fps, "
        f"{_sec(tl.get('frames'), fps)} ({tl.get('frames')} frames, {tl.get('clips')} clips)",
    ]
    if job.get("target_duration"):
        out.append(f"- Target duration: {job['target_duration']}")
    out.append("")

    # ---- files
    out += ["## Files", ""]
    for label, p in outputs_for(json_path).items():
        if label == "report":
            continue
        if label == "preview":
            out.append(f"- preview: `{p.name}` (low-res check; if missing: `python -m vedit preview \"{json_path.resolve()}\"`)")
        elif p.exists():
            out.append(f"- {label}: `{p.name}`")
    out.append("")

    # ---- decisions
    if plan:
        out += [f"## Plan ({Path(plan.get('file', '')).name}, digest {plan.get('digest')})", ""]
        segs = plan.get("segments", [])
        out += _table(["#", "segment", "role", "at", "length", "zoom", "why"], [
            [i, s.get("id"), s.get("role", ""), _sec(s.get("rec_in"), fps),
             _sec(s.get("rec_out", 0) - s.get("rec_in", 0), fps),
             " ".join(x for x in (s.get("zoom") or "", (s.get("show") or "") + (f" {s['speed']:g}x" if s.get("speed") else ""))
                      if x), s.get("reason", "")]
            for i, s in enumerate(segs, 1)])
        if plan.get("cut"):
            out += ["**Cut**", ""]
            out += [f"- {', '.join(c['ids'])}: {c['reason']}" for c in plan["cut"]] + [""]
        if plan.get("broll"):
            out += ["**B-roll**", ""]
            out += [f"- {b['asset']} over {b['over']} (+{b.get('offset', 0)} s, {_dur(b.get('duration'))}, {b.get('fit')}): "
                    f"{b.get('reason', '')}" for b in plan["broll"]] + [""]
        end = r.get("ending") or {}
        if end.get("titles") or end.get("hold_frames"):
            out += ["**Titles and ending**", ""]
            out += [f"- \"{t['text']}\" on {t['track']}, {_sec(t['rec_in'], fps)}-{_sec(t['rec_out'], fps)} "
                    "(editable Basic Title in Resolve)" for t in end.get("titles", [])]
            if end.get("hold_frames") and end.get("still"):
                out.append(f"- last frame held {_sec(end['hold_frames'], fps)} (still `{Path(end['still']).name}`)")
            elif end.get("hold_frames"):
                out.append(f"- {_sec(end['hold_frames'], fps)} of black after the last segment (music continues)")
            out.append("")
        if plan.get("low_confidence"):
            out += ["**Low confidence (check these)**", ""]
            out += [f"- {x.get('id')}: {x.get('note')}" for x in plan["low_confidence"]] + [""]

    dr = r.get("drop_in")
    if dr:
        lead, fall, land = dr.get("lead_frames", 0), dr.get("fall_frames", 0), dr.get("landing_frames", 0)
        plate = dr.get("plate")
        plate_txt = (f"still `{plate}` (light matched)" if isinstance(plate, str)
                     else f"shot of `{Path((plate or {}).get('source', '')).name}` from frame {(plate or {}).get('frame')}")
        out += ["## Drop-in intro", "",
                f"- {_sec(lead, fps)} of empty room ({plate_txt}, V1), then he falls from above the frame in "
                f"{_sec(fall, fps)} (gravity: one position keyframe per frame on the cutout, V3; his shadow fades in "
                f"on V2), and the clip plays on from the contact frame {dr.get('contact_frame')} of "
                f"`{Path(dr.get('source', '')).name}` for {_sec(land, fps)} (V1). The cut where he lands is never moved "
                "by the beat sync.",
                "- Files: " + ", ".join(f"`{f}`" for f in (dr.get("files") or {}).values()), ""]

    for b in r.get("behind") or []:
        out += [f"## Title behind him: \"{b['title']}\"", ""]
        if b.get("twins"):
            out.append(f"- He passes under the title (the top of his body at {b['lowest_top']:.1%} of the height, its "
                       f"letters end at {b['letters_bottom']:.1%}) and is in front of it from {_sec(b['switch'], fps)}: "
                       "a cut-out of him (BiRefNet on the original, gated by the person model and a clean plate of the "
                       "room) plays above the title until it ends.")
            out += [f"- `{x['file']}` on {x['track']}: twin of {x['clip']}, him from {_sec(x['from'], fps)} to "
                    f"{_sec(x['to'], fps)}" for x in b["twins"]]
        else:
            low = f"{b['lowest_top']:.1%}" if b.get("lowest_top") is not None else "-"
            out.append(f"- Not made: no pass under the title found (the top of his body got down to {low} of the "
                       f"height, its letters end at {b['letters_bottom']:.1%}), or the cut-out was not confirmed. "
                       "The title stays in front of him.")
        out.append("")

    z = r.get("zooms")
    if z and z.get("zooms"):
        out += [f"## Zooms ({z.get('style')}, emphasis from {z.get('emphasis_from', '-')})", ""]
        out += _table(["at", "clip", "kind", "scale", "why"], [
            [_sec(x.get("rec_in"), fps), x.get("clip"), x.get("kind"), _zoom_scale(x), x.get("reason", "")]
            for x in z["zooms"]])
        if z.get("warnings"):
            out += [f"- ! {w_}" for w_ in z["warnings"]] + [""]

    m = r.get("music")
    if m and m.get("playlist"):
        prm = m.get("params") or {}
        out += ["## Music (playlist)", "",
                f"- {prm.get('volume_db')} dB under speech, {prm.get('gap_db')} dB elsewhere, "
                f"crossfade {m.get('crossfade')} s, fade-out {prm.get('fade_out')} s"
                + (f", stops at {_sec(m['end_frame'], fps)} (before the outro)" if m.get("end_frame") else "")]
        for x in m["playlist"]:
            out.append(f"- `{Path(x['file']).name}` on {x['track']}, {_sec(x['frames'], fps)}")
            out += [f"  - ! {w_}" for w_ in x.get("warnings", [])]
        out.append("")
        m = None
    if m:
        pl_ = m.get("placement") or {}
        b = m.get("beats") or {}
        s = m.get("sync") or {}
        out += ["## Music", "",
                f"- `{Path(m.get('file', '')).name}` on {pl_.get('track', 'A2')}, from {pl_.get('start_s', 0)} s, "
                f"{pl_.get('volume_db')} dB under speech, {pl_.get('keys', 0)} volume keyframes",
                f"- Tempo {b.get('tempo')} BPM ({'steady' if b.get('steady') else 'unsteady'})"]
        if s:
            out.append(f"- Cuts on the beat: {s.get('on_beat')}/{s.get('cuts')} ({s.get('mode')}), "
                       f"{s.get('frames_added', 0):+d} frames")
        out += [f"- ! {w_}" for w_ in pl_.get("warnings", [])] + [""]

    rf = r.get("reframe")
    if rf:
        out += ["## Framing", ""]
        if rf.get("mode") == "blur":
            out.append(f"- Blur background: picture at {rf.get('zoom')}x fit over a frame-filling copy on V0 "
                       f"({rf.get('background_clips')} clips). Blur them in Resolve (steps below).")
        else:
            out.append(f"- Mode {rf.get('mode')}")
        out += [f"- {n}" for n in rf.get("notes", [])] + [""]

    cap = r.get("captions")
    if cap is not None:
        out += ["## Subtitles", "",
                f"- {len(r.get('cues', []))} SRT cues (max {cap.get('srt_max_chars')} chars/line); "
                f"caption layer {cap.get('preset')}: " + ("rendered" if cap.get("overlay") else "not rendered")]
        low = r.get("low_confidence") or []
        if low:
            out.append(f"- {len(low)} unclear word(s): " + ", ".join(
                f"'{x['text']}' @ {_sec(x['frame'], fps)}" for x in low[:10]))
        dropped = r.get("dropped_words") or []
        if dropped:
            out.append(f"- ! {len(dropped)} word(s) fall in removed material: " + ", ".join(
                f"'{x['text']}'" for x in dropped[:10]))
        out.append("")

    # ---- media + settings
    out += ["## Media", ""]
    for s in r.get("sources", []):
        linked = f" (timeline uses `{s['linked']}`)" if s.get("linked") and s["linked"] != s["path"] else ""
        out.append(f"- `{s['path']}`, {s.get('frames')} frames @ {s.get('fps')}, hash {str(s.get('hash'))[:8]}{linked}")
    assets = job.get("assets") or {}
    for kind, items in assets.items():
        for a in items or []:
            out.append(f"- {kind}: `{a}`")
    out += ["", "## Settings", "",
            f"- Silence: {_settings(r.get('params'))}",
            f"- Job style (command-line options may override it, see above): {_settings(job.get('style'))}"]
    if z:
        out.append(f"- Zoom parameters: {_settings(z.get('params'))}")
    if m:
        out.append(f"- Music parameters: {_settings(m.get('params'))}")
    tr = r.get("transcribe")
    if tr:
        out.append(f"- Transcription: {_settings(tr.get('params'), skip=('prompt',))}")
    elif job.get("transcribe"):
        out.append(f"- Transcription (cached): model {job['transcribe'].get('model')}"
                   + (f", language {job['language']}" if job.get("language") else ""))
    out.append("")

    # ---- Resolve + reproduce
    out += ["## In Resolve", "",
            "1. File > Import > Timeline... the `.fcpxml` (keep *Use sizing information* on, color off)."]
    n = 2
    if r.get("srt_drop_at"):
        out.append(f"{n}. File > Import > Subtitle... the `.srt`, drag it to start at {r['srt_drop_at']['timecode']} "
                   "(the 'SRT' marker).")
        n += 1
    if rf and rf.get("mode") == "blur":
        out.append(f"{n}. Blur: Effects > Gaussian Blur on one ` bg` clip (V1 track in Resolve, the lowest), Ctrl+C, "
                   "select the other ` bg` clips, Ctrl+Alt+V > Plug-ins.")
        n += 1
    if dr:
        out.append(f"{n}. Drop-in: the cutout (`{(dr.get('files') or {}).get('cutout', 'dropin_cutout')}`) is on the top "
                   "drop-in track; to change the fall, move its Position Y keyframes (Inspector > Transform).")
        n += 1
    for b in (x for x in (r.get("behind") or []) if x.get("twins")):
        tw = b["twins"]
        out.append(f"{n}. \"{b['title']}\": his cut-out ({', '.join('`' + x['file'] + '`' for x in tw)}) is on "
                   f"{tw[0]['track']}, above the title, from {_sec(tw[0]['from'], fps)}; it is a copy of the clip under it "
                   "with the same zoom. Grade the clip: copy the grade onto the cut-out too. Moving the title up or down "
                   "is fine within the cut-out's band (6% of the height around the letters).")
        n += 1
    out.append(f"{n}. Optional: Proxy Media > Relink Proxy Media to `cache/edit_copies/proxy/` for smooth playback.")
    out += ["", "## Reproduce", ""]
    lines = []
    if r.get("job_file"):
        lines.append(f"- Job: `{r['job_file']}`")
    if plan:
        lines.append(f"- Plan: `{plan.get('file')}`")
    out += lines + ([""] if lines else [])
    if r.get("command"):
        out += ["```", r["command"], "```", ""]
    out.append("Re-running writes the next version; inputs are read-only and cached results are reused.")
    return "\n".join(out).rstrip() + "\n"
