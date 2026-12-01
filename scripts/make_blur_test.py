"""Does free Resolve import a blur from FCPXML? (resolve_notes §17)

Portrait 1080x1920 timeline, the landscape ruler clip filling the frame,
four 2 s clips. Clip 1 has no filter (reference); clips 2-4 carry Final Cut
Pro's Gaussian Blur written in the ways found in public FCPXML references
(unverified: the effect uid and the Amount key differ between sources).
If any clip comes out blurred, the blur mode can add the blur by itself.

Usage: python scripts/make_test_media.py   (once, for the ruler)
       python scripts/make_blur_test.py     -> output/resolve_tests/blur_test_vNNN.fcpxml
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

GAUSSIAN = ".../Filters.localized/Blur.localized/Gaussian.effectBundle"
VARIANTS = [
    ("1_reference_no_blur", []),
    ("2_gaussian_key_9999-100", [(GAUSSIAN, "Gaussian Blur", [("Amount", "9999/100/100/1/0/0", "50")])]),
    ("3_gaussian_key_radius", [(GAUSSIAN, "Gaussian Blur", [("Amount", "9999/gaussianBlur/radius", "50")])]),
    ("4_gaussian_defaults", [(GAUSSIAN, "Gaussian Blur", [])]),
]


def main() -> None:
    ruler = ROOT / "tests" / "media" / "ruler_landscape.mp4"
    if not ruler.exists():
        sys.exit("run python scripts/make_test_media.py first (ruler_landscape.mp4)")
    r = probe(ruler)
    tl = Timeline("blur_test", Fraction(30), 1080, 1920)
    for i, (name, filters) in enumerate(VARIANTS):
        tl.clips.append(Clip(r, "V1", i * 60, 60, name=name, frame_scale=round(fill_factor(r, 1080, 1920), 4),
                             filters=filters))
    path, _ = project.next_version(project.project_dir("output") / "resolve_tests", "blur_test", ".fcpxml")
    project.write_new(path, fcpxml.export(tl))
    print(f"wrote {path}")
    print("Import (sizing on). Note which clips are blurred and whether the Inspector lists an effect (resolve_notes §17).")


if __name__ == "__main__":
    main()
