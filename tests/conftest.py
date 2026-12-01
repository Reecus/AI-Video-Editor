from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "tests" / "media"


@pytest.fixture(autouse=True)
def no_face_detection(monkeypatch):
    """Face framing (OpenCV) is slow on the synthetic clips and finds nothing there: skip it."""
    from vedit import reframe
    monkeypatch.setattr(reframe, "detect_faces", lambda info, use_cache=True, on_progress=None: [])


@pytest.fixture
def vroot(tmp_path, monkeypatch):
    """A throw-away vedit project root, so tests never touch the real output/ or cache/."""
    for d in ("input", "output", "cache", "transcripts", "edit_plans"):
        (tmp_path / d).mkdir()
    monkeypatch.setenv("VEDIT_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture
def media_dir():
    if not (MEDIA / "clip_A_portrait.mp4").exists():
        pytest.skip("test media missing: run python scripts/make_test_media.py")
    return MEDIA
