"""Build / timelapse videos: work segments, their speeds, voice gain, music playlist, outro clip."""

import json
import shutil
import xml.etree.ElementTree as ET
from fractions import Fraction

import numpy as np
import pytest

from vedit import digest as dg
from vedit import motion as mo
from vedit import music as mu
from vedit import plan as pl
from vedit import transcribe as tr
from vedit.cli import main
from vedit.exporters import fcpxml
from vedit.job import Job, load_job
from vedit.probe import AudioStream, MediaInfo
from vedit.timeline import Timeline

FPS = Fraction(30)
R = dg.SegmentRules()
SIL = {"threshold_db": -35.0, "min_silence": 0.5, "padding": 0.15, "min_clip": 0.3, "audio_stream": 0}
TL = {"min_work": 4.0, "chunk": 10.0, "speed": 8.0}


def W(start, end, text):
    return tr.Word(start, end, text, 1.0, False)


def video(path="D:/F/build.mp4", frames=1800, h_="v1", audio=True):
    return MediaInfo(path=path, kind="video", size=1, hash=h_, duration=frames / 30, fps="30/1", frames=frames,
                     width=1920, height=1080, audio=[AudioStream(0, "aac", 2, 48000)] if audio else [])


def song(path, duration):
    return MediaInfo(path=path, kind="audio", size=1, hash=path, duration=duration,
                     audio=[AudioStream(0, "pcm_s16le", 2, 48000)])


# ---------------------------------------------------------------- work spans


def test_work_spans_between_speech_and_at_the_edges():
    words = [W(10.0, 11.0, "Hola."), W(13.0, 14.0, "Ya."), W(40.0, 41.0, "Fin.")]
    spans = dg.work_spans(words, 60 * 30, FPS, R, min_work=4.0, chunk=10.0)
    edge = round(R.edge * 30)
    # 0-10 s (clip start), 14-40 s (26 s: three pieces), 41-60 s (two pieces); 11-13 s is too short
    assert spans[0] == dg.WorkSpan(0, 300 - edge)
    middle = [s for s in spans if 14 * 30 <= s.a < 40 * 30]
    assert len(middle) == 3 and middle[0].a == 420 + edge and middle[-1].b == 1200 - edge
    assert all(s.b - s.a <= 300 for s in spans)
    assert spans[-1].b == 1800
    assert not any(330 <= s.a < 390 for s in spans)


def test_a_source_without_words_is_all_work():
    assert dg.work_spans(None, 900, FPS, R, 4.0, 10.0) == [dg.WorkSpan(0, 300), dg.WorkSpan(300, 600),
                                                           dg.WorkSpan(600, 900)]
    assert dg.work_spans([], 30, FPS, R, 4.0, 10.0) == []  # 1 s: shorter than nonspeech_min


def tl_digest(outro=True):
    """Source 0: work 0-10 s, speech 'Voy a hacer una prueba.' 10-12 s, work 12-60 s. Source 1: no sound."""
    a, b = video(), video("D:/F/silent.mp4", 600, "v2", audio=False)
    words = [W(10.0, 10.5, "Voy"), W(10.5, 10.8, "a"), W(10.8, 11.2, "hacer"), W(11.2, 11.4, "una"),
             W(11.4, 12.0, "prueba.")]
    keeps = [(0, 60), (290, 370), (900, 1000)]  # the silence cut keeps little: work ignores it
    job = Job(sources=["x"], format="landscape", brief="build")
    act = [lambda x, y: (2.0, 9.0), None]
    o = {"name": "teaser.mp4", "path": "D:/F/teaser.mp4", "hash": "o1", "duration": 12.0, "frames": 360,
         "fps": "30/1"} if outro else None
    return dg.build("b", None, job, FPS, (1920, 1080), [a, b], [keeps, [(0, 600)]], [words, None], SIL, 0.3, {},
                    timelapse=TL, activity=act, outro=o)


def test_digest_work_segments_own_their_frames():
    d = tl_digest()
    kinds = [s.kind for s in d.segments]
    assert kinds.count("speech") == 1 and "nonspeech" not in kinds
    work = [s for s in d.segments if s.kind == "work"]
    assert len(work) == 1 + 5 + 2  # 0-10 s, 12-60 s in 10 s pieces, the silent source in 2
    sp = next(s for s in d.segments if s.kind == "speech")
    for w in work:
        assert len(w.clips) == 1 and w.clips[0] == w.span
        if w.source == sp.source:
            assert all(b <= w.span[0] or a >= w.span[1] for a, b in sp.clips)
    assert work[0].motion == 2.0 and work[0].change == 9.0
    assert work[-1].motion is None  # no activity for source 1
    text = dg.to_text(d)
    assert "[work: calm, motion 2, change 9; 1.2s at the default speed]" in text
    assert "outro: teaser.mp4 (12.0s)" in text and "8 work (timelapse)" in text
    back = dg.Digest.from_dict(json.loads(json.dumps(d.to_dict())))
    assert back.segments == d.segments and dg.content_hash(back) == d.hash
    assert dg.content_hash(tl_digest(outro=False)) != d.hash


def test_work_pieces_speed_seconds_and_cap():
    s = dg.DSegment("S001", "work", 0, (0, 300), [(0, 300)])
    (a, b, sp, tag, n), = dg.work_pieces(s, None, None, FPS, FPS, TL)
    assert (a, b, tag, n) == (0, 300, "work", 38) and sp == pytest.approx(300 / 38)  # 8x, whole frames
    assert dg.work_pieces(s, 5.0, None, FPS, FPS) == [(0, 300, 5.0, "work", 60)]
    assert dg.work_pieces(s, None, 2.0, FPS, FPS) == [(0, 300, 5.0, "work", 60)]  # 10 s into 2 s
    long = dg.DSegment("S002", "work", 0, (0, 600), [(0, 600)])
    (a, b, sp, _, n), = dg.work_pieces(long, None, 0.1, FPS, FPS)  # 200x would be needed: 100x, end left out
    assert (a, b, n) == (0, 300, 3) and sp == pytest.approx(100.0)
    slow = dg.work_pieces(dg.DSegment("S9", "work", 0, (0, 60), [(0, 60)]), 1.0, None, FPS, FPS)
    assert slow == [(0, 60, 1.0, "work", 60)]


# ---------------------------------------------------------------- plan


def plan_all(d, **work_kw):
    segs = [{"id": s.id, "reason": "kept"} | (work_kw if s.kind == "work" else {}) for s in d.segments]
    return pl.Plan.model_validate({"digest": d.hash, "story": "the build", "segments": segs})


def test_check_places_work_and_counts_the_outro():
    d = tl_digest()
    r = pl.check(plan_all(d, seconds=1.0), d)
    assert r.ok, r.errors
    work = [p for p in r.placed if p.show == "timelapse"]
    assert len(work) == 8 and all(p.rec_out - p.rec_in == 30 for p in work)
    speech = next(p for p in r.placed if p.show is None)
    assert r.outro_frames == 360
    assert r.frames == 8 * 30 + (speech.rec_out - speech.rec_in) + 360


def test_check_rejects_show_on_work_and_speed_with_seconds():
    d = tl_digest()
    errs = pl.check(plan_all(d, show="fast"), d).errors
    assert any("'show' is only for exercise sets" in e for e in errs)
    errs = pl.check(plan_all(d, speed=10, seconds=1.0), d).errors
    assert any("not both" in e for e in errs)
    with pytest.raises(Exception):
        plan_all(d, speed=150)


def test_build_timeline_work_clips_voice_gain_and_outro():
    d = tl_digest()
    a, b = video(), video("D:/F/silent.mp4", 600, "v2", audio=False)
    outro = video("D:/F/teaser.mp4", 360, "o1")
    p = plan_all(d, speed=10)
    tl, placed = pl.build_timeline(p, d, [a, b], {}, voice_db={0: 9.5}, outro=outro, outro_db=-2.0)
    v1 = tl.track("V1")
    work = [c for c in v1 if c.speed != 1.0]
    assert len(work) == 8 and all(c.video_only and c.scale == 1.0 for c in work)
    assert all(c.volume_db == -96.0 for c in work if c.media.audio)
    sp = next(c for c in v1 if c.speed == 1.0 and c.name != "outro")
    assert sp.volume_db == 9.5
    assert v1[-1].name == "outro" and v1[-1].duration == 360 and v1[-1].volume_db == -2.0
    assert not tl.validate()
    xml = fcpxml.export(tl)
    assert xml.count("<timeMap>") == 8 and 'amount="9.5dB"' in xml and 'amount="-2dB"' in xml
    assert placed[0].speed == pytest.approx(10.0, rel=0.05)


# ---------------------------------------------------------------- music


def edit(frames):
    tl = Timeline("t", FPS, 1920, 1080)
    from vedit.timeline import Clip
    tl.clips.append(Clip(video(frames=frames), "V1", 0, frames))
    return tl


def test_playlist_alternates_tracks_with_crossfades_and_loops():
    tl = edit(30 * 100)
    songs = [song("D:/M/a.wav", 40.0), song("D:/M/b.wav", 30.0)]
    p = mu.MusicParams(volume_db=-28, gap_db=-20, fade_out=4)
    out = mu.place_playlist(tl, songs, p, None, crossfade=4.0, end=30 * 90)
    clips = sorted((c for c in tl.clips if c.role == "music"), key=lambda c: c.rec_in)
    assert [c.track for c in clips] == ["A2", "A3", "A2", "A3"][:len(clips)]
    assert [c.media.path for c in clips[:3]] == ["D:/M/a.wav", "D:/M/b.wav", "D:/M/a.wav"]
    for x, y in zip(clips, clips[1:]):
        assert x.rec_out - y.rec_in == 120  # 4 s overlap
    assert clips[-1].rec_out == 30 * 90  # stops at `end`
    assert any("played again" in w for x in out for w in x.warnings)
    second = clips[1]
    assert second.volume_keys[0] == (0, mu.SILENT_DB)  # fades in from silence
    assert max(k[0] for c in clips for k in c.volume_keys if c is clips[-1]) < clips[-1].duration
    assert clips[-1].volume_keys[-1][1] == mu.SILENT_DB  # fades out at the end
    assert not tl.validate()
    fcpxml.export(tl)


def test_single_track_stops_at_end():
    tl = edit(30 * 60)
    from vedit import beats as bt
    g = bt.BeatGrid("D:/M/a.wav", 100.0, 120, [0.5 * i for i in range(200)], [], True, 0, 1.0)
    pl_ = mu.place(tl, song("D:/M/a.wav", 100.0), g, mu.MusicParams(), None, end=30 * 50)
    assert pl_.frames == 1500
    c = next(c for c in tl.clips if c.role == "music")
    assert c.volume_keys[-1] == (1499, mu.SILENT_DB)


# ---------------------------------------------------------------- activity


def test_activity_and_labels():
    kf = np.zeros((20, 28, 48), dtype=np.uint8)
    kf[10:] = 50  # the scene changes at 10 s
    motion, change = mo.activity(kf, 0, 19)
    assert change == pytest.approx(50) and 0 < motion < 5
    assert mo.activity(kf, 0, 5) == (0.0, 0.0)
    assert mo.activity_label(0.2) == "still" and mo.activity_label(4) == "calm"
    assert mo.activity_label(10) == "busy" and mo.activity_label(30).startswith("very busy")


# ---------------------------------------------------------------- end to end


@pytest.fixture
def fake_whisper(monkeypatch):
    """One short sentence at 6-7.6 s of each clip ('frase uno.')."""
    def run(audio, p, device, on_progress=None):
        words = [tr.Word(6.0, 6.8, "frase"), tr.Word(6.9, 7.6, "uno.")]

        class Info:
            language, language_probability = "es", 0.99
        return [tr.Segment(6.0, 7.6, "frase uno.", words)], Info

    monkeypatch.setattr(tr, "_run_whisper", run)
    monkeypatch.setattr(tr, "_cuda_available", lambda: False)


def test_cli_timelapse_digest_plan_build(vroot, media_dir, tmp_path_factory, fake_whisper, capsys):
    ext = tmp_path_factory.mktemp("ext") / "Build"
    ext.mkdir()
    for name in ("clip_A_portrait.mp4", "clip_B_landscape.mp4", "music_120bpm.wav", "music_100bpm_long.wav"):
        shutil.copy(media_dir / name, ext / name)
    shutil.copy(media_dir / "clip_B_landscape.mp4", ext / "teaser.mp4")
    job = vroot / "jobs" / "b.yaml"
    job.parent.mkdir()
    job.write_text(
        f"name: b\nmedia_root: '{ext.as_posix()}'\nsources: [clip_B_landscape.mp4, clip_A_portrait.mp4]\n"
        "assets: {music: [music_120bpm.wav, music_100bpm_long.wav], outro: teaser.mp4}\n"
        "format: landscape\nfps: 30\nlanguage: es\nbrief: build\n"
        "style: {zooms: 'off', music_sync: 'off', reframe: blur, reframe_zoom: 1}\n"
        "timelapse: {enabled: true, chunk: 10}\n"
        "music: {playlist: true, crossfade: 2, volume_db: -28, gap_db: -20}\n"
        "voice_lufs: -20\noutro: {silence: 1, music_fade: 2}\n", encoding="utf-8")
    assert load_job(job).timelapse.enabled
    assert main(["digest", str(job)]) == 0
    folder = vroot / "edit_plans" / "b"
    js = next(folder.glob("b_digest_*.json"))
    d = dg.Digest.from_dict(json.loads(js.read_text(encoding="utf-8")))
    assert {s.kind for s in d.segments} >= {"work", "speech"} and d.outro["name"] == "teaser.mp4"
    assert all(s.motion is not None for s in d.segments if s.kind == "work")
    segs = [{"id": s.id, "reason": "kept"} | ({"seconds": 3.0} if s.kind == "work" else {}) for s in d.segments]
    pfile = folder / "b_plan_v001.json"
    pfile.write_text(json.dumps({"digest": d.hash, "story": "build", "segments": segs}), encoding="utf-8")
    assert main(["plan", str(pfile)]) == 0
    out_text = capsys.readouterr().out
    assert "plan OK" in out_text and "[work clip_B_landscape.mp4: timelapse" in out_text and "outro: teaser.mp4" in out_text

    assert main(["build", str(pfile), "--captions", "off", "--preview", "--yes"]) == 0
    printed = capsys.readouterr().out
    assert "music on A2" in printed and "LUFS ->" in printed and "outro: teaser.mp4" in printed
    out = vroot / "output" / "b"
    assert (out / "b_edit_v001_preview.mp4").stat().st_size > 0
    root = ET.fromstring((out / "b_edit_v001.fcpxml").read_text(encoding="utf-8").split("\n", 2)[2])
    spine = [c for c in root.find(".//spine")]
    assert spine[-1].get("name") == "outro"
    music = [c for c in root.iter("asset-clip") if c.get("audioRole") == "music"]
    assert len(music) >= 2 and len({c.get("lane") for c in music}) == 2  # alternating audio tracks
    report = json.loads((out / "b_edit_v001.json").read_text(encoding="utf-8"))
    assert report["music"]["playlist"] and report["music"]["end_frame"] < report["timeline"]["frames"]
    md = (out / "b_edit_v001_report.md").read_text(encoding="utf-8")
    assert "## Music (playlist)" in md and "timelapse" in md


# ---------------------------------------------------------------- dropped words (background audio, hallucinations)


def test_drop_fix_removes_words_in_a_range_or_a_whole_source():
    from vedit.job import TranscriptFix

    def transcript():
        ws = [tr.Word(1.0, 1.5, "hola"), tr.Word(8.0, 8.5, "aprovecha"), tr.Word(9.0, 9.5, "el"), tr.Word(9.5, 10.0, "cupón")]
        return tr.Transcript("D:/F/compra_4.mp4", "h", "es", "m", [tr.Segment(1.0, 10.0, "x", ws)])

    t = transcript()
    notes = tr.apply_fixes(t, [TranscriptFix(source="compra_4.mp4", at=(7.0, 11.0), drop=True)])
    assert [w.text for w in t.words] == ["hola"] and "dropped 3 word(s)" in notes[0]
    t = transcript()
    tr.apply_fixes(t, [TranscriptFix(source="compra_4", drop=True)])
    assert t.words == []
    tr.apply_fixes(t2 := transcript(), [TranscriptFix(source="other.mp4", drop=True)])
    assert len(t2.words) == 4
    with pytest.raises(Exception):
        TranscriptFix(drop=True)  # needs a source
    with pytest.raises(Exception):
        TranscriptFix(source="a.mp4", drop=True, text="x")
