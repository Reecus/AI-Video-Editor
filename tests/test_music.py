"""Milestone 5: beat grid, cuts on beats, music track, ducking, CLI."""

import json
import shutil
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from vedit import beats as bt
from vedit import music as mu
from vedit import transcribe as tr
from vedit.cli import main
from vedit.exporters.fcpxml import export
from vedit.probe import AudioStream, MediaInfo, probe
from vedit.subtitles import TlWord
from vedit.timeline import Clip, from_keep_ranges

FPS = Fraction(30)
A = "D:/Footage/take1.mp4"


def video(path=A, frames=3000):
    return MediaInfo(path=path, kind="video", size=1, hash="h", duration=frames / 30, fps="30/1", frames=frames,
                     width=1920, height=1080, audio=[AudioStream(0, "aac", 2, 48000)])


def song(duration=60.0, path="D:/Music/song.wav"):
    return MediaInfo(path=path, kind="audio", size=1, hash="s", duration=duration,
                     audio=[AudioStream(0, "pcm_s16le", 2, 48000)])


def grid(period=0.5, duration=60.0, offset=0.0):
    beats = [round(offset + i * period, 4) for i in range(int((duration - offset) / period) + 1)]
    return bt.BeatGrid("D:/Music/song.wav", duration, 60 / period, beats, beats[::4], True, 0, 2.0)


def cut_tl(keeps, media=None):
    return from_keep_ranges("t", [(media or video(), keeps)], FPS, (1920, 1080))


# ---------------------------------------------------------------- beat grid


def test_fit_grid_regularises_jitter_skips_and_long_drift():
    true = [0.6 * i for i in range(125)]  # 100 BPM, 75 s
    jitter = [t + (0.011 if i % 3 == 0 else -0.006) for i, t in enumerate(true)]
    detected = jitter[4:60] + jitter[61:]  # first beats missed, one skipped beat
    g, period, steady = bt.fit_grid(detected, 75.0)
    assert steady and period == pytest.approx(0.6, abs=1e-3)
    assert g[0] == pytest.approx(0.0, abs=0.02) and len(g) == 126  # last beat at ~75.0 s
    assert max(abs(a - b) for a, b in zip(g, true)) < 0.02


def test_fit_grid_unsteady_keeps_detected_beats():
    rubato = [0.0, 0.5, 1.1, 1.5, 2.2, 2.6, 3.4, 3.7]
    g, _, steady = bt.fit_grid(rubato, 5.0)
    assert not steady and g == rubato


def test_align_to_attacks():
    grid = [0.022 + 0.5 * i for i in range(8)]
    attacks = [0.5 * i - 0.001 for i in range(8)]
    shifted = bt.align_to_attacks(grid, attacks, steady=True)
    assert shifted[0] == 0.0 and shifted[1] == pytest.approx(0.499, abs=1e-3)
    # unsteady: each beat snaps to its own attack, far ones stay
    assert bt.align_to_attacks([0.52, 1.3], [0.5, 1.0], steady=False) == [0.5, 1.3]


def test_analyse_test_music(vroot, media_dir):
    pytest.importorskip("librosa")
    g = bt.analyse(probe(media_dir / "music_120bpm.wav"))
    assert g.steady and g.tempo == pytest.approx(120, abs=0.1)
    assert g.beats[0] == pytest.approx(0, abs=0.01) and g.beats[4] == pytest.approx(2.0, abs=0.01)
    assert g.downbeats[:3] == pytest.approx([0, 2, 4], abs=0.01) and g.bar_confidence > 1.5
    assert list((vroot / "cache" / "beats").glob("*.json"))
    assert bt.analyse(probe(media_dir / "music_120bpm.wav")).beats == g.beats  # cached


# ---------------------------------------------------------------- beat sync


def test_beat_frames_with_start_and_bars():
    g = grid()
    assert mu.beat_frames(g, 0.0, FPS)[:3] == [0, 15, 30]
    assert mu.beat_frames(g, 1.0, FPS)[:2] == [0, 15]  # beats before the in-point dropped
    assert mu.beat_frames(g, 0.0, FPS, bars=True)[:3] == [0, 60, 90 + 30]
    p = mu.MusicParams(start="first-bar")
    assert mu.start_seconds(grid(offset=0.3), p) == pytest.approx(0.3)


def test_limits_never_reuse_source_or_cut_speech():
    tl = cut_tl([(0, 100), (130, 250), (260, 400)])
    assert mu.extend_limits(tl) == [30, 10, 2600]
    words = [TlWord(10, 90, "hola", 1, A, 0.3), TlWord(100, 210, "mundo", 1, A, 4.3)]
    p = mu.MusicParams()
    assert mu.trim_limits(tl, words, p, padding=0.15) == [100 - 90 - 2, 220 - 210 - 2, 139]  # no words in clip 3
    assert mu.trim_limits(tl, None, p, padding=0.15) == [2, 2, 2]  # padding 4.5 fr -> 4, minus margin


def test_sync_cuts_moves_onto_beats_and_ripples():
    tl = cut_tl([(0, 100), (130, 250), (260, 400)])
    tl.clips.append(Clip(video("D:/broll.mp4"), "V2", 230, 30, name="broll"))
    tl.markers.append((230, "m"))
    beats = list(range(0, 600, 15))  # 120 BPM at 30 fps
    p = mu.MusicParams(sync="beat")
    moves = mu.sync_cuts(tl, beats, [30, 10, 0], [8, 8, 0], p)
    # cut 1 at 100: beats 90 (-10, beyond trim) / 105 (+5) -> 105; cut 2 at 220+5: beat 225 -> +0
    assert [(m.before, m.after, m.delta, m.on_beat) for m in moves] == [(100, 105, 5, True), (220, 225, 0, True)]
    v1 = tl.track("V1")
    assert [(c.rec_in, c.duration, c.src_in) for c in v1] == [(0, 105, 0), (105, 120, 130), (225, 140, 260)]
    assert tl.track("V2")[0].rec_in == 235 and tl.markers == [(235, "m")]


def test_sync_cuts_trims_and_reports_unreachable():
    tl = cut_tl([(0, 103), (200, 300), (400, 500)])
    beats = [0, 100, 150]
    moves = mu.sync_cuts(tl, beats, [0, 0, 0], [5, 0, 0], mu.MusicParams(sync="beat"))
    assert (moves[0].delta, moves[0].after) == (-3, 100)
    assert not moves[1].on_beat and moves[1].note == "music has ended"
    assert tl.track("V1")[0].duration == 100 and tl.track("V1")[1].src_in == 200


# ---------------------------------------------------------------- music track


def words_at(*spans):
    return [TlWord(a, b, "w", 1, A, a / 30) for a, b in spans]


def test_volume_keys_ducking_and_fade():
    p = mu.MusicParams(volume_db=-18, gap_db=-8, min_gap=1.0, ramp=0.2, fade_out=1.0)
    # intro 0-60 without speech, speech 60-150, pause 150-210 (2 s), speech 210-300
    keys = mu.volume_keys(300, words_at((60, 150), (210, 300)), p, FPS, fade=False)
    assert keys == [(0, -8), (54, -8), (60, -18), (150, -18), (156, -8), (204, -8), (210, -18)]
    # short pause: no ducking; nothing varies -> fixed level ([])
    assert mu.volume_keys(300, words_at((0, 150), (170, 300)), p, FPS, fade=False) == []
    keys = mu.volume_keys(300, words_at((0, 300)), p, FPS, fade=True)
    assert keys == [(0, -18), (270, -18), (299, mu.SILENT_DB)]


def test_place_music_on_free_track_trimmed_to_edit():
    tl = cut_tl([(0, 300)])
    tl.clips.append(Clip(song(path="D:/sfx.wav"), "A2", 0, 30, name="sfx"))
    pl = mu.place(tl, song(), grid(), mu.MusicParams(start=1.5), None)
    (c,) = tl.track("A3")
    assert (pl.track, c.rec_in, c.duration, c.src_in, c.role) == ("A3", 0, 300, 45, "music")
    assert c.volume_keys[-1] == (299, mu.SILENT_DB)  # cut before its end: fades
    tl2 = cut_tl([(0, 2400)])
    pl = mu.place(tl2, song(duration=30), grid(duration=30), mu.MusicParams(), None)
    assert tl2.track("A2")[0].duration == 900 and pl.warnings and tl2.track("A2")[0].volume_keys == []
    with pytest.raises(ValueError):
        mu.place(cut_tl([(0, 30)]), song(duration=2), grid(duration=2), mu.MusicParams(start=5.0), None)


def test_music_exports_volume_keyframes():
    tl = cut_tl([(0, 300)])
    mu.place(tl, song(), grid(), mu.MusicParams(), None)
    root = ET.fromstring(export(tl).split("\n", 2)[2])
    music = next(c for c in root.iter("asset-clip") if c.get("lane") == "-1")
    vol = music.find("adjust-volume")
    keys = vol.findall("./param[@name='amount']/keyframeAnimation/keyframe")
    assert vol.get("amount") == "-18dB" and [k.get("value") for k in keys] == ["-18dB", "-18dB", "-60dB"]
    assert music.get("audioRole") == "music"


def test_params_validation():
    with pytest.raises(ValueError):
        mu.MusicParams(sync="downbeat")
    with pytest.raises(ValueError):
        mu.MusicParams(start="middle")


# ---------------------------------------------------------------- CLI


@pytest.fixture
def take(tmp_path_factory, media_dir):
    d = tmp_path_factory.mktemp("ext") / "Tomas"
    d.mkdir()
    shutil.copy(media_dir / "clip_A_portrait.mp4", d / "take1.mp4")
    shutil.copy(media_dir / "music_120bpm.wav", d / "song.wav")
    return d / "take1.mp4"


def test_music_command_syncs_cuts(vroot, take, capsys):
    pytest.importorskip("librosa")
    song_path = take.with_name("song.wav")
    assert main(["music", str(take), "--name", "m", "--music", str(song_path)]) == 0
    out = capsys.readouterr().out
    assert "120.0 BPM" in out and "6/9 cuts on a beat" in out
    folder = vroot / "output" / "m"
    report = json.loads((folder / "m_music_v001.json").read_text(encoding="utf-8"))
    sync = report["music"]["sync"]
    on = [m["after"] for m in sync["moves"] if m["on_beat"]]
    assert on and all(f % 15 == 0 for f in on)  # beats every 15 frames from frame 0
    root = ET.fromstring((folder / "m_music_v001.fcpxml").read_text(encoding="utf-8").split("\n", 2)[2])
    assert [c for c in root.iter("asset-clip") if c.get("lane") == "-1"]
    assert str(song_path.parent) in (vroot / "cache" / "media_roots.txt").read_text(encoding="utf-8")


def test_music_command_needs_music(vroot, take, capsys):
    assert main(["music", str(take), "--dry-run"]) == 1
    assert "no music" in capsys.readouterr().err


def test_job_music_with_subtitles(vroot, take, monkeypatch):
    pytest.importorskip("librosa")

    def run(audio, p, device, on_progress=None):
        segs = [tr.Segment(6 * k + 0.5, 6 * k + 3.5, "uno dos", [tr.Word(6 * k + 0.5, 6 * k + 1.5, "uno"),
                                                                  tr.Word(6 * k + 2.0, 6 * k + 3.5, "dos")])
                for k in range(10)]

        class Info:
            language, language_probability = "es", 0.99
        return segs, Info

    monkeypatch.setattr(tr, "_run_whisper", run)
    monkeypatch.setattr(tr, "_cuda_available", lambda: False)
    job = vroot / "jobs" / "j.yaml"
    job.parent.mkdir()
    job.write_text(
        f"sources: [{take.as_posix()}]\nassets: {{music: {take.with_name('song.wav').as_posix()}}}\n"
        "style: {music_sync: cuts-on-beat, captions: 'off'}\nmusic: {volume_db: -20, start: first-beat}\n",
        encoding="utf-8")
    assert main(["subtitles", str(job), "--name", "s"]) == 0
    folder = vroot / "output" / "s"
    report = json.loads((folder / "s_subs_v001.json").read_text(encoding="utf-8"))
    assert report["music"]["params"]["volume_db"] == -20 and report["music"]["sync"]["on_beat"] >= 5
    # cues follow the moved cuts: clip k+1 starts where cut k landed; its word is 0.65 s in
    # (clip 1: 0.5 s; later clips start 0.15 s of padding before the tone)
    starts = [0] + [m["after"] for m in report["music"]["sync"]["moves"]]
    cues = (folder / "s_subs_v001.srt").read_text(encoding="utf-8").strip().split("\n\n")
    assert len(cues) == 10
    from vedit.transcribe import srt_time
    for k, (start, cue) in enumerate(zip(starts, cues)):
        assert cue.splitlines()[1].startswith(srt_time((start + (15 if k == 0 else 20)) / 30)[:8])
    # --no-music turns the job's music off
    assert main(["subtitles", str(job), "--name", "s", "--no-music", "--dry-run"]) == 0


def test_job_rejects_unknown_sync(vroot, take, capsys):
    job = vroot / "jobs" / "j.yaml"
    job.parent.mkdir()
    job.write_text(f"sources: [{take.as_posix()}]\nstyle: {{music_sync: always}}\n", encoding="utf-8")
    assert main(["music", str(job), "--dry-run"]) == 1
    assert "music_sync" in capsys.readouterr().err
