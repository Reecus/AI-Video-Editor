"""talking-vlog: the job from the clips (vedit vlog-job)."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from vedit import vlog_job as vj
from vedit.job import Job

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "jobs" / vj.TEMPLATE).read_text(encoding="utf-8")


def test_native_size_keeps_the_footage_resolution_in_the_asked_orientation():
    assert vj.native_size([(3840, 2160)], "landscape") == (3840, 2160)
    assert vj.native_size([(3840, 2160)], "portrait") == (2160, 3840)
    assert vj.native_size([(1080, 1920), (1920, 1080)], "landscape") == (1920, 1080)
    assert vj.native_size([(1280, 720), (2720, 1530)], "portrait") == (1530, 2720)


def test_clips_in_recorded_order_without_lrf_or_delivery_folders(tmp_path):
    for n in ("b.mp4", "a.mp4", "a.LRF"):
        (tmp_path / n).write_bytes(b"")
    (tmp_path / "Export").mkdir()
    (tmp_path / "Export" / "old.mp4").write_bytes(b"")
    when = {"a.mp4": datetime(2026, 12, 2, tzinfo=timezone.utc), "b.mp4": datetime(2026, 12, 1, tzinfo=timezone.utc)}
    files = vj.clips([str(tmp_path), str(tmp_path / "Export" / "*.mp4")], when=lambda f: when.get(f.name))
    assert [f.name for f in files] == ["b.mp4", "a.mp4"]  # creation_time, not the name
    files = vj.clips([str(tmp_path)], when=lambda f: None)
    assert [f.name for f in files] == ["a.mp4", "b.mp4"]  # no creation_time: name order


def test_job_text_is_a_valid_job(tmp_path):
    (tmp_path / "Mi Video").mkdir()
    a, b = tmp_path / "Mi Video" / "c1.mp4", tmp_path / "Mi Video" / "c2.mp4"
    (tmp_path / "Mi Video" / "broll").mkdir()
    name = vj.job_name([a, b], [str(tmp_path / "Mi Video")])
    assert name == "mi_video"
    assert vj.job_name([a], [str(a)]) == "c1"
    text = vj.job_text([a, b], name, "portrait", (2160, 3840), tmp_path / "chill.mp3", 3, "60s", template=TEMPLATE)
    job = Job.model_validate(yaml.safe_load(text))
    assert job.name == "mi_video" and job.format == "portrait" and job.size == (2160, 3840)
    assert job.captions.max_words == 3 and job.style.captions == "boxed" and job.style.zooms == "punchy"
    assert job.target_duration == "60s" and len(job.sources) == 2 and job.assets.music
    assert job.assets.broll == [str(tmp_path / "Mi Video" / "broll").replace("\\", "/")]
    assert "Delivery folder (vedit deliver --to): " + str(tmp_path / "Mi Video").replace("\\", "/") in text


def test_job_text_without_target_or_broll(tmp_path):
    a = tmp_path / "x.mp4"
    job = Job.model_validate(yaml.safe_load(
        vj.job_text([a], "x", "landscape", (1920, 1080), tmp_path / "m.mp3", 1, template=TEMPLATE)))
    assert job.target_duration is None and job.assets.broll == [] and job.captions.max_words == 1


def test_cli_vlog_job(vroot, media_dir, capsys):
    import shutil
    from vedit.cli import main
    (vroot / "jobs").mkdir()
    shutil.copy(ROOT / "jobs" / vj.TEMPLATE, vroot / "jobs" / vj.TEMPLATE)
    music = media_dir / "music_120bpm.wav"
    args = ["vlog-job", str(media_dir / "speech_es.mp4"), "--format", "portrait", "--music", str(music)]
    if not (media_dir / "speech_es.mp4").exists():
        pytest.skip("speech_es.mp4 missing")
    assert main(args + ["--dry-run"]) == 0
    assert not (vroot / "jobs" / "speech_es.yaml").exists()
    assert main(args) == 0
    job = Job.model_validate(yaml.safe_load((vroot / "jobs" / "speech_es.yaml").read_text(encoding="utf-8")))
    assert job.format == "portrait" and job.size[0] < job.size[1]
    assert main(args) != 0  # never overwrites
    capsys.readouterr()


def test_thumbnail_crop_follows_the_face():
    from vedit import thumbnail as th
    # 16:9 thumbnail from a 4K portrait frame: full width, the face in the upper part
    x0, y0, x1, y1 = th.crop_box(2160, 3840, (1280, 720), (0.4, 0.2, 0.2, 0.1))
    assert (x1 - x0, y1 - y0) == (2160, 1215) and y0 < 3840 * 0.25 < y1
    # 9:16 cover from a landscape frame, face on the right: the crop moves right, stays inside
    x0, y0, x1, y1 = th.crop_box(3840, 2160, (1080, 1920), (0.8, 0.3, 0.1, 0.2))
    assert (y0, y1) == (0, 2160) and x1 == 3840 and x0 > 1920


def test_thumbnail_score_prefers_sharp_frames():
    from PIL import Image, ImageFilter
    from vedit import thumbnail as th
    import numpy as np
    rng = np.random.default_rng(1)
    sharp = Image.fromarray((rng.random((270, 480)) * 255).astype("uint8")).convert("RGB")
    soft = sharp.filter(ImageFilter.GaussianBlur(6))
    assert th.score_image(sharp)[0] > th.score_image(soft)[0]


def test_thumbnail_compose_writes_a_new_file(vroot, media_dir):
    from vedit import thumbnail as th
    out = vroot / "output" / "t" / "t_miniatura_v001.png"
    made = th.compose(str(media_dir / "clip_B_landscape.mp4"), 0.5, "tres palabras clave", "youtube", out)
    from PIL import Image
    assert made == out and Image.open(out).size == (1280, 720)
    with pytest.raises(Exception):
        th.compose(str(media_dir / "clip_B_landscape.mp4"), 0.5, "otra", "youtube", out)  # never overwrites
