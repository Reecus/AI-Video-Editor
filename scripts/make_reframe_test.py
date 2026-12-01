"""Calibration timeline for reframing (resolve_notes §15): how Resolve reads FCPXML position.

Portrait 1080x1920 timeline, the landscape ruler clip (x-pixel labels every
60 px) scaled to fill, with a red centre line on V2. Each 2 s clip has a
known position; read the ruler label under the red line in Resolve.

  1 pos_0        position 0 0                    -> 960 (sanity check of the fill)
  2 pos_+20      position 20 0                   -> 744 if 1 unit = 1% of frame height (the assumption)
                                                    838 if 1% of width, 949 if timeline pixels
  3 pos_-20      position -20 0                  -> 1176 (the mirror of 2)
  4 pos_+20_x1.5 position 20 0, zoom 1.5 on top  -> 816 if position is not scaled by the zoom

Usage: python scripts/make_test_media.py   (once, for the ruler)
       python scripts/make_reframe_test.py  -> output/resolve_tests/reframe_test_vNNN.fcpxml
"""

from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from vedit import project  # noqa: E402
from vedit.exporters import fcpxml  # noqa: E402
from vedit.probe import probe  # noqa: E402
from vedit.reframe import fill_factor  # noqa: E402
from vedit.timeline import Clip, Timeline  # noqa: E402

UNIT = 1920 * fcpxml.POSITION_UNIT_OF_HEIGHT  # timeline px per position unit (the assumption)


def main() -> None:
    media = ROOT / "tests" / "media"
    ruler, mark = media / "ruler_landscape.mp4", media / "center_mark.png"
    if not ruler.exists() or not mark.exists():
        sys.exit("run python scripts/make_test_media.py first (ruler_landscape.mp4, center_mark.png)")
    r, m = probe(ruler), probe(mark)
    tl = Timeline("reframe_test", Fraction(30), 1080, 1920)
    fill = fill_factor(r, 1080, 1920)
    cases = [("pos_0", 0, None), ("pos_+20", 20, None), ("pos_-20", -20, None), ("pos_+20_x1.5", 20, 1.5)]
    for i, (name, units, zoom) in enumerate(cases):
        c = Clip(r, "V1", i * 60, 60, src_in=0, name=name, scale=zoom, frame_scale=round(fill, 4))
        c.position = (units * UNIT, 0.0)
        tl.clips.append(c)
    tl.clips.append(Clip(m, "V2", 0, 240, name="center line"))
    out_dir = project.project_dir("output") / "resolve_tests"
    path, _ = project.next_version(out_dir, "reframe_test", ".fcpxml")
    project.write_new(path, fcpxml.export(tl))
    print(f"wrote {path}")
    print("Import (sizing on), then for each clip note the ruler label under the red line (resolve_notes §15).")


if __name__ == "__main__":
    main()
