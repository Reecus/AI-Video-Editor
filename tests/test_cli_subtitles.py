"""End to end: vedit subtitles / transcribe with Whisper stubbed out (fast, no model needed)."""

import json
import shutil
import xml.etree.ElementTree as ET

import pytest

from vedit import transcribe as tr
from vedit.cli import main


@pytest.fixture
def fake_whisper(monkeypatch):
    """Words while clip A's tone is on (4 s on / 2 s off); one word inside a silence."""
    def run(audio, p, device, on_progress=None):
        segs = []
        for k in range(10):
            t0 = 6 * k
            words = [tr.Word(t0 + 0.5 + i, t0 + 1.2 + i, w) for i, w in enumerate(["uno", "dos", "tres"])]
            words[-1].text += "."
            segs.append(tr.Segment(t0 + 0.5, t0 + 3.2, " ".join(w.text for w in words), words))
        segs.append(tr.Segment(4.8, 5.1, "perdida", [tr.Word(4.8, 5.1, "perdida")]))  # in the 4-6 s silence
        segs.sort(key=lambda s: s.start)

        class Info:
            language, language_probability = "es", 0.99
        return segs, Info

    monkeypatch.setattr(tr, "_run_whisper", run)
    monkeypatch.setattr(tr, "_cuda_available", lambda: False)


@pytest.fixture
def take(tmp_path_factory, media_dir):
    d = tmp_path_factory.mktemp("ext") / "Tomas"
    d.mkdir()
    shutil.copy(media_dir / "clip_A_portrait.mp4", d / "take1.mp4")
    return d / "take1.mp4"


def test_subtitles_srt_only(vroot, take, fake_whisper, capsys):
    assert main(["subtitles", str(take), "--name", "s", "--format", "portrait", "--captions", "off"]) == 0
    out = vroot / "output" / "s"
    srt = (out / "s_subs_v001.srt").read_text(encoding="utf-8")
    cues = srt.strip().split("\n\n")
    # default look (boxed): one word per cue, 4 frames after the word (0.5 s + 4/30 s)
    assert len(cues) == 30 and cues[0].splitlines()[2] == "uno"
    assert cues[0].splitlines()[1].startswith("00:00:00,633 -->")
    report = json.loads((out / "s_subs_v001.json").read_text(encoding="utf-8"))
    assert [d["text"] for d in report["dropped_words"]] == ["perdida"]
    assert report["captions"]["overlay"] is None
    assert "perdida" in capsys.readouterr().out
    xml = (out / "s_subs_v001.fcpxml").read_text(encoding="utf-8")
    assert "captions" not in xml
    # readable source-time transcript kept in transcripts/
    assert list((vroot / "transcripts").glob("take1_*.srt"))


def test_subtitles_overlay_needs_confirmation(vroot, take, fake_whisper, capsys):
    # non-interactive, no --yes: SRT + timeline written, caption layer skipped
    assert main(["subtitles", str(take), "--name", "s", "--format", "portrait"]) == 0
    out = vroot / "output" / "s"
    assert (out / "s_subs_v001.srt").exists() and not list(out.glob("*.mov"))
    assert "NOT rendered" in capsys.readouterr().out


def test_subtitles_with_caption_layer(vroot, take, fake_whisper):
    assert main(["subtitles", str(take), "--name", "s", "--format", "square", "--captions", "box", "--yes"]) == 0
    out = vroot / "output" / "s"
    mov = out / "s_subs_v001_captions.mov"
    assert mov.exists()
    xml = (out / "s_subs_v001.fcpxml").read_text(encoding="utf-8")
    root = ET.fromstring(xml.split("\n", 2)[2])
    seq = root.find(".//sequence")
    v2 = [c for c in root.iter("asset-clip") if c.get("lane") == "1"]
    assert len(v2) == 1 and v2[0].get("name") == "captions"
    assert v2[0].get("duration") == seq.get("duration")  # covers the whole timeline
    report = json.loads((out / "s_subs_v001.json").read_text(encoding="utf-8"))
    assert report["captions"]["preset"] == "box" and report["captions"]["overlay"].endswith(".mov")


def test_subtitles_dry_run_writes_nothing(vroot, take, fake_whisper):
    assert main(["subtitles", str(take), "--dry-run"]) == 0
    assert not any((vroot / "output").iterdir())
    assert not any((vroot / "transcripts").iterdir())


def test_transcribe_command(vroot, take, fake_whisper, capsys):
    assert main(["transcribe", str(take), "--language", "es", "--show"]) == 0
    out = capsys.readouterr().out
    assert "31 words" in out and "uno dos tres." in out
    assert main(["transcribe", str(take), "--language", "es"]) == 0
    assert "cached" in capsys.readouterr().out


def test_job_caption_settings_are_validated(vroot, take, fake_whisper, capsys):
    job = vroot / "jobs" / "j.yaml"
    job.parent.mkdir()
    job.write_text(f"sources: [{take.as_posix()}]\ncaptions: {{colour: red}}\n", encoding="utf-8")
    assert main(["subtitles", str(job)]) == 1
    assert "colour" in capsys.readouterr().err


def test_max_words_and_srt_drop_point(vroot, take, fake_whisper, capsys):
    assert main(["subtitles", str(take), "--name", "w", "--captions", "off", "--max-words", "1"]) == 0
    out = vroot / "output" / "w"
    cues = (out / "w_subs_v001.srt").read_text(encoding="utf-8").strip().split("\n\n")
    assert len(cues) == 30 and all(len(c.splitlines()[2].split()) == 1 for c in cues)
    # first word at 0.5 s = frame 15, shown 4 frames later (boxed) -> 01:00:00:19 on Resolve's default start
    assert "01:00:00:19" in capsys.readouterr().out
    report = json.loads((out / "w_subs_v001.json").read_text(encoding="utf-8"))
    assert report["srt_drop_at"] == {"frame": 19, "timecode": "01:00:00:19"}
    root = ET.fromstring((out / "w_subs_v001.fcpxml").read_text(encoding="utf-8").split(chr(10), 2)[2])
    marker = root.find(".//spine/asset-clip/marker")
    assert marker is not None and marker.get("start") == "19/30s" and "SRT" in marker.get("value")


def test_other_look_keeps_grouped_srt_without_delay(vroot, take, fake_whisper):
    job = vroot / "jobs" / "g.yaml"
    job.parent.mkdir(exist_ok=True)
    lines = ["name: g", f"sources: ['{take.as_posix()}']", "format: portrait", "style:", "  captions: word-highlight"]
    job.write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
    assert main(["subtitles", str(job), "--captions", "off"]) == 0
    cues = (vroot / "output" / "g" / "g_subs_v001.srt").read_text(encoding="utf-8").strip().split(chr(10) * 2)
    # clip A keeps 0-4.15 s (frames 0-124), so cue 1 is at 0.5 s; cue 2 starts after the first cut
    assert len(cues) == 10 and cues[0].splitlines()[2] == "uno dos tres."
    assert cues[0].splitlines()[1].startswith("00:00:00,500 -->")
