"""Score the workout set detection (vedit.motion) against hand-marked sets.

    python scripts/score_sets.py edit_plans/dia95/dia95_sets_truth.json

Finds the sets exactly as `vedit digest <truth job>` does (cached transcript and motion frames, no files
written) and compares them with the truth file:
  missed  = seconds of real exercise that no detected set covers (pictures the edit would lose)
  rest    = seconds inside detected sets that are not exercise (rest the edit would show), except the short
            changeover (<= CHANGEOVER s) between two exercises of the same round: joined exercises are fine
  per set: start / end error (s, + = detected later), or the detected set it was joined into
Read-only; prints only.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from fractions import Fraction
from pathlib import Path

from vedit import cli
from vedit import motion as mo

CHANGEOVER = 6.0  # s between two exercises of one round that a joined set may cover


def detect(job: str, source_name: str) -> tuple[list[mo.SetInfo], Fraction]:
    """The sets exactly as `vedit digest <job>` finds them (same silence cut, transcript fixes, stretches)."""
    args = cli.build_parser().parse_args(["digest", job, "--dry-run"])
    with contextlib.redirect_stdout(io.StringIO()):
        cut = cli._silence_cut(args)
        tr = cli._transcribe_all([m for m in cut.infos if m.audio], cli._transcribe_params(cut.job, args),
                                 use_cache=True, write_files=False)
        cli._fix_transcripts(tr, cut.job)
        words = [tr[m.path].words if m.path in tr else None for m in cut.infos]
        sets = cli._find_sets(cut, words, args)
    k = next(i for i, m in enumerate(cut.infos) if m.name == source_name)
    return sets[k], cut.infos[k].frame_rate


def overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


def score(truth: list[dict], found: list[tuple[float, float]]) -> dict:
    real = [(t["start"], t["end"]) for t in truth]
    allowed = list(real)  # exercise + changeovers inside a round
    for x, y in zip(truth, truth[1:]):
        if x["round"] == y["round"] and y["start"] - x["end"] <= CHANGEOVER:
            allowed.append((x["end"], y["start"]))
    missed = sum((b - a) - sum(overlap((a, b), f) for f in found) for a, b in real)
    rest = sum((b - a) - sum(overlap((a, b), r) for r in allowed) for a, b in found)
    rows = []
    for t, (a, b) in zip(truth, real):
        hits = [f for f in found if overlap((a, b), f) > 0]
        if not hits:
            rows.append((t, "MISSED"))
            continue
        f = max(hits, key=lambda f: overlap((a, b), f))
        shared = [u for u in truth if u is not t and overlap((u["start"], u["end"]), f) > 0.5 * (u["end"] - u["start"])]
        note = f"joined with {', '.join(u['exercise'] for u in shared)}" if shared else ""
        rows.append((t, f"{f[0] - a:+6.1f} {f[1] - b:+6.1f}  {note}"))
    return {"missed": missed, "rest": rest, "rows": rows,
            "total": sum(b - a for a, b in real), "found": len(found)}


def main(truth_path: str) -> None:
    truth = json.loads(Path(truth_path).read_text(encoding="utf-8"))
    sets, rate = detect(truth["job"], truth["source"])
    found = [(s.a / float(rate), s.b / float(rate)) for s in sets]
    r = score(truth["sets"], found)
    hms = lambda s: f"{int(s // 60)}:{s % 60:04.1f}"  # noqa: E731
    print(f"{len(found)} sets detected ({truth['job']})")
    for a, b in found:
        print(f"  {hms(a)}-{hms(b)}")
    print("\nreal set                  start    end   (s, + = detected later)")
    for t, txt in r["rows"]:
        print(f"  R{t['round']} {t['exercise']:9s} {hms(t['start']):>7s}  {txt}")
    print(f"\nmissed exercise: {r['missed']:.1f} s of {r['total']:.0f} s"
          f"\nrest shown:      {r['rest']:.1f} s")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(*sys.argv[1:])
