"""Silence detection and keep-range math."""

from fractions import Fraction

import pytest

from vedit import silence as sil
from vedit.probe import probe

FPS = Fraction(30)
P = sil.SilenceParams(threshold_db=-35, min_silence=0.5, padding=0.15, min_clip=0.3)

LOG = """
[silencedetect @ 0x1] silence_start: 3.99998
[silencedetect @ 0x1] silence_end: 6.00004 | silence_duration: 2.00006
size=N/A time=00:00:10.00
[silencedetect @ 0x1] silence_start: -0.02
[silencedetect @ 0x1] silence_end: 1 | silence_duration: 1
[silencedetect @ 0x1] silence_start: 8.5
"""


def test_parse_silencedetect():
    assert sil.parse_silencedetect(LOG, 10.0) == [(3.99998, 6.00004), (0.0, 1.0), (8.5, 10.0)]


def test_keep_ranges_padding_and_rounding():
    # 10 s clip, silence 4-6 s: cut [4.15, 5.85] -> frames [125, 175); padding rounds inward (keeps more).
    assert sil.keep_ranges([(4.0, 6.0)], 300, FPS, P) == [(0, 125), (175, 300)]


def test_leading_and_trailing_silence_dropped():
    keeps = sil.keep_ranges([(0.0, 1.0), (4.0, 6.0), (9.0, 10.0)], 300, FPS, P)
    # leading: cut [0.15, 0.85] leaves a 0.15 s stub < min_clip -> dropped; same at the end
    assert keeps == [(25, 125), (175, 275)]


def test_short_silence_and_no_silence():
    assert sil.keep_ranges([(4.0, 4.3)], 300, FPS, P) == [(0, 300)]
    assert sil.keep_ranges([], 300, FPS, P) == [(0, 300)]


def test_padding_larger_than_silence_keeps_everything():
    p = sil.SilenceParams(threshold_db=-35, min_silence=0.5, padding=0.5, min_clip=0.3)
    assert sil.keep_ranges([(4.0, 4.9)], 300, FPS, p) == [(0, 300)]


def test_presets_and_overrides():
    p = sil.SilenceParams.from_preset("fast", padding=0.3, threshold_db=None)
    assert p.padding == 0.3 and p.threshold_db == sil.PRESETS["fast"]["threshold_db"]


def test_detect_on_synthetic_clip(vroot, media_dir):
    """clip A: tone 4 s on / 2 s off for 60 s -> silences at 4-6, 10-12, ..., 58-60."""
    info = probe(media_dir / "clip_A_portrait.mp4")
    found = sil.detect(info, P)
    assert len(found) == 10
    for i, (s, e) in enumerate(found):
        assert s == pytest.approx(4 + 6 * i, abs=0.03)
        assert e == pytest.approx(min(6 + 6 * i, 60), abs=0.03)
    # second call comes from cache/ in the temp project
    assert (vroot / "cache" / "silence").is_dir()
    assert sil.detect(info, P) == found
