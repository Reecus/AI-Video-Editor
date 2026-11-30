from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "tests" / "media"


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
