"""Rule-based zooms (milestone 4): envelope parsing, candidates, rules, splitting, export, CLI."""

import json
import shutil
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from vedit import transcribe as tr
from vedit import zooms as zm
from vedit.cli import main
from vedit.exporters.fcpxml import export
from vedit.probe import AudioStream, MediaInfo, probe
from vedit.subtitles import TlWord
from vedit.timeline import Clip, Timeline, from_keep_ranges, split_clip

FPS = Fraction(30)
A = "D:/Footage/take1.mp4"


def video(path=A, fps="30/1", frames=3000, w=3840, h=2160):
    return MediaInfo(path=path, kind="video", size=1, hash="h", duration=frames / float(Fraction(fps)), fps=fps,
                     frames=frames, width=w, height=h, audio=[AudioStream(0, "aac", 2, 48000)])


def cut_tl(*lengths, gap=30, media=None):
    """V1 jump cuts of one source: pieces of the given lengths with `gap` removed frames between."""
    m = media or video()
    keeps, pos = [], 0
    for n in lengths:
        keeps.append((pos, pos + n))
        pos += n + gap
    return from_keep_ranges("t", [(m, keeps)], FPS, (1920, 1080))


def params(style="punchy", **kw):
    return zm.ZoomParams.from_preset(style, **kw)


def contiguous(tl):
    v1 = tl.track("V1")
    return all(a.rec_out == b.rec_in for a, b in zip(v1, v1[1:]))


# ---------------------------------------------------------------- loudness


def test_parse_astats_and_level():
    text = "\n".join([
        "frame:0    pts:0       pts_time:0", "lavfi.astats.Overall.RMS_level=-inf",
        "frame:1    pts:800     pts_time:0.05", "lavfi.astats.Overall.RMS_level=-30.04",
        "frame:3    pts:2400    pts_time:0.15", "lavfi.astats.Overall.RMS_level=-12.5",
    ])
    db = zm.parse_astats(text)
    assert db == [zm.FLOOR_DB, -30.0, zm.FLOOR_DB, -12.5]  # missing window -> floor
    env = zm.Envelope(db)
    assert env.level(0.05, 0.1) == -30.0 and env.level(0.0, 0.2) == -12.5
    assert env.level(5, 6) == zm.FLOOR_DB  # past the end


def test_loudness_of_real_media_is_cached(vroot, media_dir):
    m = probe(media_dir / "clip_A_portrait.mp4")
    env = zm.loudness(m)
    # 4 s tone / 2 s silence: loud at 1 s, floor-ish at 5 s
    assert env.level(1.0, 1.1) > -30 and env.level(4.8, 5.2) < -50
    assert len(env.db) == pytest.approx(m.duration / zm.ENV_STEP, abs=3)
    assert list((vroot / "cache" / "loudness").glob("*.json"))
    assert zm.loudness(m).db == env.db  # from the cache


# ---------------------------------------------------------------- splitting


def test_split_clip_is_contiguous_in_source_and_timeline():
    c = Clip(video(), "V1", 100, 90, src_in=500, name="c")
    a, b = split_clip(c, 130, FPS, ("c", "c_z"))
    assert (a.rec_in, a.duration, a.src_in) == (100, 30, 500)
    assert (b.rec_in, b.duration, b.src_in, b.name) == (130, 60, 530, "c_z")
    with pytest.raises(ValueError):
        split_clip(c, 100, FPS)


def test_split_clip_other_frame_rate():
    c = Clip(video(fps="25/1"), "V1", 0, 60, src_in=0)  # 2 s of 25 fps on a 30 fps timeline
    a, b = split_clip(c, 30, FPS)
    assert b.src_in == 25


# ---------------------------------------------------------------- rules


def test_every_nth_cut_alternates_and_long_clips_push():
    tl = cut_tl(60, 60, 60, 200)
    zooms = zm.apply(tl, params(emphasis="off", max_static=0), {})
    v1 = tl.track("V1")
    assert [c.scale for c in v1] == [None, 1.15, None, 1.15]
    assert v1[0].scale_keys == [] and v1[2].scale_keys == []  # 2 s: too short for the slow push
    tl = cut_tl(200, 60)
    zm.apply(tl, params(emphasis="off"), {})
    assert tl.track("V1")[0].scale_keys == [(0, 1.0), (199, 1.08)]
    assert [z.kind for z in zooms] == ["punch", "punch"]


def test_punchy_keeps_something_changing_on_screen():
    # a punch-in held longer than max_static (6 s) creeps in; long pieces around an emphasis zoom push
    tl = cut_tl(60, 200)
    zooms = zm.apply(tl, params(emphasis="off"), {})
    c = tl.track("V1")[1]
    assert c.scale is None and c.scale_keys == [(0, 1.15), (199, round(1.15 * 1.08, 4))]
    assert "creeping in" in zooms[0].reason
    tl = cut_tl(400)
    zooms = zm.apply(tl, params(), {0: zm.Emphasis(200, 240, 9, "w")})
    assert [z.kind for z in zooms] == ["push", "emphasis", "push"]  # 6.6 s before, 5.3 s after
    assert contiguous(tl)


def test_rhythm_punch_skips_short_pieces():
    # pieces of one shot under 1.5 s (a plank cut by the silence pass): a 1.08 in/out there looks like shake;
    # they do not count for the rhythm and keep the framing before them (user, dia_94_5: in / out / in
    # within a second looked like a stutter)
    tl = cut_tl(30, 30, 20, 30, 30, 60)
    zooms = zm.apply(tl, params("subtle", emphasis="off"), {})
    assert [c.scale for c in tl.track("V1")] == [None] * 6 and zooms == []  # one long clip: no punch yet
    tl = cut_tl(60, 30, 60, 20, 60, 60)
    zm.apply(tl, params("punchy", emphasis="off"), {})
    assert [c.scale for c in tl.track("V1")] == [None, None, 1.15, 1.15, None, 1.15]


def test_emphasis_cut_splits_clip_and_returns():
    tl = cut_tl(300)
    e = zm.Emphasis(frame=100, end=140, score=9, reason="w")
    zooms = zm.apply(tl, params(every=0), {0: e})
    v1 = tl.track("V1")
    assert [(c.rec_in, c.duration, c.scale, c.name) for c in v1] == [
        (0, 98, None, "take1_001"), (98, 42, 1.3, "take1_001_z"), (140, 160, None, "take1_001_r")]
    assert [c.src_in for c in v1] == [0, 98, 140] and contiguous(tl)
    assert zooms[0].kind == "emphasis" and zooms[0].scale == 1.3


def test_emphasis_near_clip_edges_does_not_leave_slivers():
    # word 5 frames into the clip: zoom from the clip start; hold reaches near the end: to the end
    tl = cut_tl(70)
    zm.apply(tl, params(every=0), {0: zm.Emphasis(5, None, 9, "w")})
    v1 = tl.track("V1")
    assert len(v1) == 1 and v1[0].scale == 1.3
    # hold (2 s = 60 frames) from frame 0 leaves 140 frames: split once
    tl = cut_tl(200)
    zm.apply(tl, params(every=0, push_to=1.0), {0: zm.Emphasis(0, None, 9, "w")})
    v1 = tl.track("V1")
    assert [(c.duration, c.scale) for c in v1] == [(60, 1.3), (140, None)] and contiguous(tl)


def test_emphasis_push_uses_keyframes_without_splitting():
    tl = cut_tl(300)
    zm.apply(tl, params("subtle", every=0), {0: zm.Emphasis(100, 160, 9, "w")})
    (c,) = tl.track("V1")
    assert c.scale is None
    assert c.scale_keys == [(98, 1.0), (110, 1.08), (160, 1.08), (172, 1.0)]
    keys = [k for k, _ in c.scale_keys]
    assert keys == sorted(set(keys))


def test_existing_zoom_is_kept():
    tl = cut_tl(60, 60)
    tl.track("V1")[1].scale = 1.5  # e.g. set by an edit plan
    zm.apply(tl, params(emphasis="off"), {})
    assert tl.track("V1")[1].scale == 1.5


def test_params_validation():
    with pytest.raises(ValueError):
        params(punch=2.5)
    with pytest.raises(ValueError):
        zm.ZoomParams.from_preset("wild")
    with pytest.raises(ValueError):
        params(emphasis_style="spin")


# ---------------------------------------------------------------- candidates


def words_with_levels(spec, env_db):
    """spec: (start_s, end_s, text, seg_end) -> TlWords on a 1:1 timeline; envelope from env_db."""
    words = [TlWord(round(s * 30), round(e * 30), t, 0.9, A, s, seg) for s, e, t, seg in spec]
    return words, {A: zm.Envelope(env_db)}


def test_word_candidates_loud_word_numbers_and_stopwords():
    db = [-25.0] * 200
    for k in range(40, 50):  # 2.0-2.5 s: 10 dB louder
        db[k] = -15.0
    for k in range(60, 70):  # 3.0-3.5 s: a loud stopword
        db[k] = -12.0
    words, envs = words_with_levels([
        (0.5, 1.0, "hola", False), (1.0, 1.5, "chicos", False),
        (2.0, 2.5, "increíble", False), (2.5, 2.9, "esto", False),
        (3.0, 3.5, "pero", False), (4.0, 4.4, "19", False), (4.4, 4.9, "minutos.", True),
        (6.0, 6.5, "vale", True),
    ], db)
    cands = zm.word_candidates(words, envs, FPS, params())
    by_text = {c.reason.split("'")[1]: c for c in cands}
    assert set(by_text) == {"increíble"}  # 19 alone scores only +2 (number bonus) < 4 dB
    assert by_text["increíble"].frame == 60 and by_text["increíble"].end == round(4.9 * 30)  # to the phrase end
    cands = zm.word_candidates(words, envs, FPS, params(emphasis_db=2))
    assert {c.reason.split("'")[1] for c in cands} == {"increíble", "19"}


def test_peak_candidates_and_selection():
    db = [-60.0] * 400
    for k in range(0, 400, 10):  # speech peaks every 0.5 s at -25 dB
        db[k] = -25.0
    db[100], db[99], db[98] = -10.0, -20.0, -30.0  # 5 s: peak, onset walks back over the loud ramp
    db[300] = -12.0  # 15 s
    tl = cut_tl(600, gap=0)
    cands = zm.peak_candidates(tl, {A: zm.Envelope(db)}, params())
    assert sorted(c.frame for c in cands) == [round(4.95 * 30), 450]
    # one per clip, strongest first, gap respected
    tl = cut_tl(300, 300, gap=0)
    picked = zm.select([zm.Emphasis(10, None, 5, "a"), zm.Emphasis(50, None, 9, "b"),
                        zm.Emphasis(320, None, 6, "c"), zm.Emphasis(400, None, 7, "d")], tl, params())
    assert {i: e.reason for i, e in picked.items()} == {0: "b", 1: "d"}
    picked = zm.select([zm.Emphasis(280, None, 9, "a"), zm.Emphasis(320, None, 8, "b")], tl, params())
    assert list(picked.values())[0].reason == "a" and len(picked) == 1  # 40 frames < 3.5 s gap


def test_plan_falls_back_to_loudness_without_words():
    tl = cut_tl(300)
    _, mode = zm.plan(tl, params(), {}, None)
    assert mode == "loudness"
    _, mode = zm.plan(cut_tl(300), params(emphasis="words"), {}, None)
    assert mode.startswith("off")


def test_upscale_warning_only_for_small_sources():
    small = video(w=1920, h=1080)
    tl = cut_tl(60, 60, media=small)
    zooms = zm.apply(tl, params(emphasis="off"), {})
    assert zm.upscale_warnings(tl, zooms) and "1.15x" in zm.upscale_warnings(tl, zooms)[0]
    tl = cut_tl(60, 60)  # 4K source on a 1080p timeline
    assert zm.upscale_warnings(tl, zm.apply(tl, params(emphasis="off"), {})) == []


def test_zoomed_timeline_exports_transforms():
    tl = cut_tl(300, 60)
    zm.apply(tl, params(max_static=0), {0: zm.Emphasis(100, 140, 9, "w")})
    assert tl.validate() == []
    root = ET.fromstring(export(tl).split("\n", 2)[2])
    clips = root.findall(".//spine/asset-clip")
    assert len(clips) == 4
    scales = [c.find("adjust-transform").get("scale") if c.find("adjust-transform") is not None else None
              for c in clips]
    assert scales == [None, "1.3 1.3", None, "1.15 1.15"]


# ---------------------------------------------------------------- transcripts from the cache


def test_cached_transcript_lookup(vroot):
    m = video()
    p = tr.TranscribeParams(language="es")
    assert tr.cached(m, p) is None
    t = tr.Transcript(A, "h", "es", "small", [tr.Segment(0, 1, "hola", [tr.Word(0, 1, "hola")])])
    from vedit import cache
    other = tr.TranscribeParams(model="small", language=None)  # different settings, same file
    cache.save("transcribe", other.cache_key("h"), {"_v": tr.TRANSCRIBE_VERSION, **t.to_dict()})
    found = tr.cached(m, p)
    assert found is not None and found.cached and [w.text for w in found.words] == ["hola"]
    assert tr.cached(m, tr.TranscribeParams(audio_stream=1)) is None


# ---------------------------------------------------------------- CLI


@pytest.fixture
def take(tmp_path_factory, media_dir):
    d = tmp_path_factory.mktemp("ext") / "Tomas"
    d.mkdir()
    shutil.copy(media_dir / "clip_A_portrait.mp4", d / "take1.mp4")
    return d / "take1.mp4"


def test_zooms_command(vroot, take, capsys):
    assert main(["zooms", str(take), "--name", "z", "--format", "portrait", "--zooms", "punchy"]) == 0
    out = capsys.readouterr().out
    assert "no cached transcript" in out and "punch-in" in out
    folder = vroot / "output" / "z"
    xml = (folder / "z_zooms_v001.fcpxml").read_text(encoding="utf-8")
    root = ET.fromstring(xml.split("\n", 2)[2])
    scales = [c.find("adjust-transform") for c in root.findall(".//spine/asset-clip")]
    assert sum(s is not None for s in scales) >= 5  # every 2nd of 10 clips, plus slow pushes
    report = json.loads((folder / "z_zooms_v001.json").read_text(encoding="utf-8"))
    assert report["zooms"]["style"] == "punchy" and report["zooms"]["emphasis_from"] == "loudness"
    assert all(z["reason"] for z in report["zooms"]["zooms"])
    # the 1080x1920 source fills the portrait timeline: a 1.15 punch-in upscales it
    assert report["zooms"]["warnings"]


def test_zooms_dry_run_and_job_overrides(vroot, take, capsys):
    job = vroot / "jobs" / "j.yaml"
    job.parent.mkdir()
    job.write_text(f"sources: [{take.as_posix()}]\nstyle: {{zooms: subtle}}\nzooms: {{every: 1, punch: 1.2}}\n",
                   encoding="utf-8")
    assert main(["zooms", str(job), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "zooms (subtle)" in out and "10 punch-in (every 1)" in out and "1.2 " in out
    assert not any((vroot / "output").iterdir())
    job.write_text(f"sources: [{take.as_posix()}]\nzooms: {{scale: 2}}\n", encoding="utf-8")
    assert main(["zooms", str(job), "--dry-run"]) == 1
    assert "scale" in capsys.readouterr().err


def test_subtitles_with_zooms(vroot, take, monkeypatch):
    def run(audio, p, device, on_progress=None):
        segs = [tr.Segment(6 * k + 0.5, 6 * k + 2.0, "uno 19!", [tr.Word(6 * k + 0.5, 6 * k + 1.0, "uno"),
                                                                  tr.Word(6 * k + 1.2, 6 * k + 2.0, "19!")])
                for k in range(10)]

        class Info:
            language, language_probability = "es", 0.99
        return segs, Info

    monkeypatch.setattr(tr, "_run_whisper", run)
    monkeypatch.setattr(tr, "_cuda_available", lambda: False)
    assert main(["subtitles", str(take), "--name", "s", "--captions", "off", "--zooms", "punchy"]) == 0
    folder = vroot / "output" / "s"
    report = json.loads((folder / "s_subs_v001.json").read_text(encoding="utf-8"))
    z = report["zooms"]
    assert z["emphasis_from"] == "words"
    assert any(x["kind"] == "emphasis" and "19!" in x["reason"] for x in z["zooms"])
    # splits do not move the subtitles: one cue per word (20), first at 0.5 s (+4 frames, boxed)
    cues = (folder / "s_subs_v001.srt").read_text(encoding="utf-8").strip().split("\n\n")
    assert len(cues) == 20 and cues[0].splitlines()[1].startswith("00:00:00,633")
    # and now `vedit zooms` finds the cached transcript
    assert main(["zooms", str(take), "--name", "z", "--dry-run"]) == 0


def test_rhythm_leaves_the_punch_to_a_planned_zoom_next():
    tl = cut_tl(60, 60, 30, 60)
    tl.track("V1")[3].scale = 1.15  # the plan's zoom: punch on the next long clip
    zm.apply(tl, params("punchy", emphasis="off"), {})
    assert [c.scale for c in tl.track("V1")] == [None, None, None, 1.15]  # the framing changes at the planned cut


def test_short_clip_after_a_close_set_does_not_copy_its_framing():
    # Day 101 1:07: round 20 close (plan scale 1.8, moved down onto the push-ups), then '20 rondas'
    # (1.3 s, standing close to the camera): the short clip kept x1.8 and cut his face off
    tl = cut_tl(60, 60, 60, 20)
    v1 = tl.track("V1")
    v1[2].scale, v1[2].position, v1[2].video_only = 1.8, (0.0, 750.0), True  # the set's own close framing
    zm.apply(tl, params("punchy", emphasis="off"), {})
    assert v1[3].scale is None  # wide again, not 1.8
    tl = cut_tl(60, 60, 20)
    zm.apply(tl, params("punchy", emphasis="off"), {})
    assert [c.scale for c in tl.track("V1")] == [None, 1.15, 1.15]  # after a rhythm punch it still keeps it


def test_forced_emphasis_on_the_day_number_beats_louder_words():
    db = [-25.0] * 200
    for k in range(60, 70):  # 3.0-3.5 s: a much louder word later
        db[k] = -10.0
    words, envs = words_with_levels([
        (0.5, 0.9, "Este", False), (0.9, 1.1, "es", False), (1.1, 1.3, "el", False),
        (1.3, 1.5, "día", False), (1.5, 2.0, "101,", False), (2.2, 2.6, "viendo", False),
        (3.0, 3.5, "increíble", True)], db)
    tl = cut_tl(200, media=None)
    p = params("subtle", emphasis_gap=8.0)
    zooms, _ = zm.plan(tl, p, envs, words)
    assert [z.reason.split("'")[1] for z in zooms if z.kind == "emphasis"] == ["increíble"]  # 101 said quietly
    tl = cut_tl(200)
    zooms, _ = zm.plan(tl, p, envs, words, force=[(4, "the day number of the workout intro")])
    emph = [z for z in zooms if z.kind == "emphasis"]
    assert len(emph) == 1 and "'101,'" in emph[0].reason and emph[0].keys[0][0] == 45 - 2  # lands on '101'
    zooms, _ = zm.plan(cut_tl(200), params("subtle", emphasis="off"), envs, words, force=[(4, "x")])
    assert not [z for z in zooms if z.kind == "emphasis"]  # emphasis off: nothing forced


def test_day_number_word_is_found_under_the_dia_title():
    from types import SimpleNamespace
    from vedit.cli import _day_number_word
    tl = cut_tl(150, 90)
    v1 = tl.track("V1")
    words = [TlWord(10, 20, "Este", 0.9, A, 0.3), TlWord(30, 45, "101,", 0.9, A, 1.0),
             TlWord(160, 175, "101", 0.9, A, 9.0)]  # a later '101' outside the title's segment
    title = {"text": "DÍA 101*", "clip": v1[0].name, "in_clip": 0, "seg_len": v1[0].duration}
    cut = SimpleNamespace(job=SimpleNamespace(workout=SimpleNamespace(sets=True)), tl=tl,
                          ending={"titles": [title, {"text": "Ronda 2", "clip": v1[1].name, "in_clip": 0,
                                                     "seg_len": 90}]})
    assert _day_number_word(cut, words) == [(1, "the day number of the workout intro")]
    cut.job.workout.sets = False  # not a workout video: no forced zoom
    assert _day_number_word(cut, words) == []
