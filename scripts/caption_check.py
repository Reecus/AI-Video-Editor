"""Check a written timeline's subtitles and speech against the audio (read-only).

    python scripts/caption_check.py output/<name>/<name>_edit_vNNN.json

1. sync: how long before the voice each subtitle box appears (the voice = the first loud window after
   the box's start in the original audio). Boxes more than 0.3 s early are listed.
2. fillers: voiced stretches on the timeline that no word covers (an "eeh" the cut left in).
3. flashes: V1 clips shorter than 8 frames.
Uses the cached loudness envelopes (vedit.zooms.loudness) and cached transcripts (never runs Whisper).
"""

from __future__ import annotations

import json
import sys
from fractions import Fraction
from pathlib import Path

from vedit import subtitles as subs
from vedit import transcribe as tr
from vedit import zooms as zm
from vedit.probe import probe


def main(path: str) -> int:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    fps = Fraction(d["layout"]["fps"]) if isinstance(d["layout"].get("fps"), str) else Fraction(30000, 1001)
    v1 = [c for c in d["layout"]["clips"] if c["track"] == "V1"]
    lang = (d.get("job") or {}).get("language")
    src: dict[str, tuple] = {}
    for c in v1:
        m = c["media"]
        if m in src:
            continue
        info = probe(m)
        env = zm.loudness(info) if info.audio else None
        t = tr.cached(info, tr.TranscribeParams(language=lang)) if info.audio else None
        words = t.words if t else []
        if env is not None and words:
            subs.snap_source_words(words, env)  # as the build does
        src[m] = (env, words, subs.onset_levels(env, [w.start for w in words]) if env and words else None)

    def at(frame: int):
        return next((c for c in v1 if c["rec_in"] <= frame < c["rec_in"] + c["duration"]), None)

    early = []
    for cue in d.get("cues", []):
        c = at(cue["start"])
        if not c or not src[c["media"]][2]:
            continue
        env, _, (thr, _, _) = src[c["media"]]
        t0 = float((c["src_in"] + cue["start"] - c["rec_in"]) / fps)
        end = float((c["src_in"] + c["duration"]) / fps)
        k = int(t0 / env.step)
        while k * env.step < end and env.at(k) < thr:
            k += 1
        lead = k * env.step - t0
        if lead > 0.3:
            early.append((lead, float(cue["start"] / fps), cue["text"]))
    print(f"sync: {len(d.get('cues', []))} boxes, {len(early)} more than 0.3 s before the voice")
    for lead, t, text in sorted(early, reverse=True)[:12]:
        print(f"  {t:7.2f}s  {lead:.2f}s early  {text!r}")

    fill = []
    for c in v1:
        env, words, lv = src[c["media"]]
        if not lv:
            continue
        a, b = float(c["src_in"] / fps), float((c["src_in"] + c["duration"]) / fps)
        run, k = None, int(a / env.step)
        while k * env.step < b:
            t0 = k * env.step
            voiced = env.at(k) >= lv[0] and not any(w.start - 0.1 <= t0 <= w.end + 0.1 for w in words)
            if voiced:
                run = t0 if run is None else run
            else:
                if run is not None and t0 - run >= 0.25:
                    fill.append((float(c["rec_in"] / fps) + run - a, run, t0 - run))
                run = None
            k += 1
    print(f"fillers: {len(fill)} voiced stretch(es) of 0.25 s+ without a word, {sum(f[2] for f in fill):.1f} s")
    for t, s, n in fill[:12]:
        print(f"  {t:7.2f}s on the timeline (source {s:.2f}s)  {n:.2f}s")

    flashes = [float(c["rec_in"] / fps) for c in v1 if c["duration"] < 8]
    print(f"flashes: {len(flashes)} V1 clip(s) under 8 frames" + (f" at {', '.join(f'{t:.2f}s' for t in flashes)}" if flashes else ""))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
