"""Milestone 6: digest segments, plan schema + validation, revisions, building, CLI."""

import json
import shutil
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from vedit import digest as dg
from vedit import music as mu
from vedit import plan as pl
from vedit import transcribe as tr
from vedit.cli import main
from vedit.job import Job
from vedit.probe import AudioStream, MediaInfo
from vedit.timeline import Clip, Timeline

FPS = Fraction(30)
R = dg.SegmentRules()


def W(start, end, text, seg_end=False, prob=1.0):
    return tr.Word(start, end, text, prob, seg_end)


def video(path="D:/F/take1.mp4", frames=3000, w=1920, h=1080, h_="h1", audio=True):
    return MediaInfo(path=path, kind="video", size=1, hash=h_, duration=frames / 30, fps="30/1", frames=frames,
                     width=w, height=h, audio=[AudioStream(0, "aac", 2, 48000)] if audio else [])


def image(path="D:/F/logo.png"):
    return MediaInfo(path=path, kind="image", size=1, hash="img", width=600, height=600)


# ---------------------------------------------------------------- segmentation


def test_sentences_break_on_punctuation_pauses_and_capitalised_phrases():
    words = [W(0, .3, "Hola"), W(.3, .6, "a"), W(.6, 1, "todos."), W(1.1, 1.4, "Hoy"), W(1.4, 1.8, "vamos", True),
             W(1.9, 2.2, "Entonces"), W(2.2, 2.5, "sí", True), W(2.6, 2.9, "y"), W(4.0, 4.3, "luego")]
    groups = [" ".join(w.text for w in g) for g in dg.sentences(words, R)]
    assert groups == ["Hola a todos.", "Hoy vamos", "Entonces sí y", "luego"]


def test_long_sentence_breaks_at_a_comma_after_max_len():
    words = [W(i * 0.5, i * 0.5 + 0.4, f"w{i}" + ("," if i == 32 else "")) for i in range(40)]
    groups = dg.sentences(words, R)
    assert len(groups) == 2 and groups[0][-1].text == "w32,"


def test_adjacent_speech_segments_rejoin_into_the_silence_cut():
    # two sentences in one kept piece (a short pause between): spans meet in the middle
    words = [W(1.0, 1.5, "Uno."), W(2.0, 2.5, "Dos.")]
    segs, rescued, left = dg.segment_source(words, [(20, 90)], 120, FPS, R)
    assert [s["kind"] for s in segs] == ["speech", "speech"]
    assert segs[0]["clips"] == [(20, 52)] and segs[1]["clips"] == [(52, 90)]
    assert segs[0]["span"][1] == segs[1]["span"][0] and rescued == left == 0


def test_wordless_material_long_is_a_segment_short_is_left_out():
    words = [W(1.0, 2.0, "Hola."), W(10.0, 11.0, "Adiós.")]
    keeps = [(25, 65), (75, 78), (80, 85), (150, 260), (295, 335)]  # speech, 2 tiny noises, 3.7 s action, speech
    segs, _, left = dg.segment_source(words, keeps, 400, FPS, R)
    assert [s["kind"] for s in segs] == ["speech", "nonspeech", "speech"]
    assert segs[1]["clips"] == [(150, 260)]
    assert (75, 78) not in segs[0]["clips"] and left == 3 + 5  # cut off from the speech by removed silence


def test_short_wordless_pieces_add_up_to_a_segment():
    words = [W(1.0, 2.0, "Hola."), W(20.0, 21.0, "Adiós.")]
    keeps = [(25, 65)] + [(100 + 40 * k, 120 + 40 * k) for k in range(6)] + [(595, 640)]  # 6 x 0.67 s
    segs, _, left = dg.segment_source(words, keeps, 700, FPS, R)
    ns = [s for s in segs if s["kind"] == "nonspeech"]
    assert sum(b - a for s in ns for a, b in s["clips"]) == 120 and left == 0


def test_long_wordless_stretch_is_split():
    segs, _, _ = dg.segment_source([], [(0, 600)], 600, FPS, R)  # 20 s, no words
    assert [s["clips"] for s in segs] == [[(0, 200)], [(200, 400)], [(400, 600)]]


def test_untranscribed_source_uses_the_kept_pieces():
    segs, _, _ = dg.segment_source(None, [(0, 60), (90, 120)], 150, FPS, R)
    assert [s["kind"] for s in segs] == ["untranscribed"] * 2 and segs[1]["clips"] == [(90, 120)]


def test_words_removed_by_the_silence_cut_are_added_back():
    words = [W(1.0, 1.5, "fueron"), W(2.0, 2.3, "19"), W(2.8, 3.2, "minutos.")]
    keeps = [(25, 50), (80, 100)]  # '19' (60-69) was cut as silence
    segs, rescued, _ = dg.segment_source(words, keeps, 120, FPS, R)
    assert rescued == 1 and segs[0]["clips"] == [(25, 50), (58, 71), (80, 100)]  # +-2 frames pad


def test_retakes_are_flagged():
    segs = [dg.DSegment("S001", "speech", 0, (0, 1), [(0, 1)], "Hoy vamos a probar los subtítulos"),
            dg.DSegment("S002", "speech", 0, (1, 2), [(1, 2)], "Hoy vamos a probar"),
            dg.DSegment("S003", "speech", 0, (2, 3), [(2, 3)], "Muchas gracias por ver el vídeo")]
    dg.mark_retakes(segs)
    assert [s.retake_of for s in segs] == [None, "S001", None]


@pytest.mark.parametrize("v,s", [("60s", 60), ("90", 90), ("1:30", 90), ("2m", 120), ("keep all", None), (None, None)])
def test_parse_duration(v, s):
    assert dg.parse_duration(v) == s


# ---------------------------------------------------------------- a small digest


def make_digest(target=None, assets=()):
    """Source 0: S001 'Uno.' S002 'Dos.' S003 [no speech] S004 'Tres.'  Source 1: S005 'Otra toma.'"""
    a, b = video(), video("D:/F/take2.mp4", 600, h_="h2")
    words0 = [W(1.0, 1.5, "Uno."), W(3.0, 3.5, "Dos."), W(12.0, 12.6, "Tres.")]
    keeps0 = [(25, 50), (85, 110), (150, 300), (355, 385)]
    words1 = [W(1.0, 2.0, "Otra"), W(2.0, 2.5, "toma.")]
    job = Job(sources=["x"], format="portrait", target_duration=target, brief="test")
    return dg.build("t", None, job, FPS, (1080, 1920), [a, b], [keeps0, [(20, 90)]], [words0, words1],
                    {"threshold_db": -35.0, "min_silence": 0.5, "padding": 0.15, "min_clip": 0.3, "audio_stream": 0},
                    0.3, {"broll": [video("D:/F/city.mp4", 300, h_="b1", audio=True)], "images": [image()]}
                    if assets else {})


def test_digest_build_text_and_roundtrip():
    d = make_digest(assets=True)
    assert [(s.id, s.kind, s.text) for s in d.segments] == [
        ("S001", "speech", "Uno."), ("S002", "speech", "Dos."), ("S003", "nonspeech", ""),
        ("S004", "speech", "Tres."), ("S005", "speech", "Otra toma.")]
    assert [a.id for a in d.assets] == ["B01", "I01"]
    text = dg.to_text(d)
    assert f"digest {d.hash}" in text and 'S002  1@' in text and "[no speech]" in text and "B01  broll" in text
    back = dg.Digest.from_dict(json.loads(json.dumps(d.to_dict())))
    assert back.segments == d.segments and dg.content_hash(back) == d.hash


def plan_dict(d, **kw):
    base = {"digest": d.hash, "story": "test story",
            "segments": [{"id": "S004", "role": "hook", "reason": "strong"},
                         {"id": "S001", "reason": "context"}, {"id": "S002", "reason": "context"}],
            "cut": [{"ids": ["S003"], "reason": "no speech"}, {"ids": "S005", "reason": "other take"}]}
    base.update(kw)
    return base


def test_check_ok_and_timeline_positions():
    d = make_digest()
    r = pl.check(pl.Plan.model_validate(plan_dict(d)), d)
    assert r.ok, r.errors
    n4, n1 = d.tl_frames(d.segment("S004")), d.tl_frames(d.segment("S001"))
    assert [(p.id, p.rec_in) for p in r.placed] == [("S004", 0), ("S001", n4), ("S002", n4 + n1)]
    assert r.cut_ids == ["S003", "S005"]


def test_check_errors():
    d = make_digest(target="1s")
    p = pl.Plan.model_validate(plan_dict(d, digest="beef", segments=[
        {"id": "S004", "reason": "fine"}, {"id": "S004", "reason": "again"}, {"id": "S099", "reason": "nope"},
        {"id": "S001", "reason": "fine"}], cut=[{"ids": ["S001", "S003"], "reason": "x y"}]))
    errors = "\n".join(pl.check(p, d).errors)
    for part in ("digest beef", "S004 is used twice", "S099 does not exist", "S001 is also in segments",
                 "not accounted for", "S002", "S005", "over the target"):
        assert part in errors


def test_cut_ranges_count_as_accounted():
    d = make_digest()
    p = pl.Plan.model_validate(plan_dict(d, segments=[{"id": "S005", "reason": "only this"}],
                                         cut=[{"ids": ["S001-S004"], "reason": "the other take"}]))
    assert pl.check(p, d).ok


def test_schema_rejects_unknown_keys_and_missing_reasons():
    d = make_digest()
    with pytest.raises(Exception):
        pl.Plan.model_validate(plan_dict(d, start_time=3))
    with pytest.raises(Exception):
        pl.Plan.model_validate(plan_dict(d, segments=[{"id": "S001"}]))


def test_broll_checks():
    d = make_digest(assets=True)
    bad = [{"asset": "B09", "over": "S004", "reason": "nope"},
           {"asset": "B01", "over": "S003", "reason": "not in the plan"},
           {"asset": "B01", "over": "S004", "start": 8, "duration": 4, "reason": "past its end"},
           {"asset": "I01", "over": "S004", "offset": 30, "reason": "past the segment"}]
    errors = "\n".join(pl.check(pl.Plan.model_validate(plan_dict(d, broll=bad)), d).errors)
    assert "no asset B09" in errors and "S003 is not in the plan" in errors
    assert "runs past the end of city.mp4" in errors and "past the segment" in errors


# ---------------------------------------------------------------- revisions


def test_revision_ops():
    d = make_digest(assets=True)
    p = pl.Plan.model_validate(plan_dict(d, broll=[{"asset": "I01", "over": "S001", "reason": "logo"}]))
    rev = pl.Revision.model_validate({"ops": [
        {"op": "move", "id": "S004", "after": "S002"},
        {"op": "remove", "id": "S001", "reason": "too slow"},
        {"op": "insert", "id": "S005", "after": None, "role": "hook", "reason": "better hook"},
        {"op": "update", "id": "S002", "zoom": "punch"},
        {"op": "flag", "id": "S005", "note": "different take"},
        {"op": "set", "field": "title", "value": "New"}]})
    new, log = pl.apply_revision(p, rev)
    assert [s.id for s in new.segments] == ["S005", "S002", "S004"]
    assert new.segments[1].zoom == "punch" and new.title == "New"
    assert not new.broll  # its segment was removed
    assert pl.check(new, d).ok and len(log) == 6
    assert [s.id for s in p.segments] == ["S004", "S001", "S002"]  # the original is untouched


def test_revision_replace_and_errors():
    d = make_digest()
    p = pl.Plan.model_validate(plan_dict(d))
    new, _ = pl.apply_revision(p, pl.Revision.model_validate(
        {"ops": [{"op": "replace", "id": "S001", "by": "S005", "reason": "better take"}]}))
    assert [s.id for s in new.segments] == ["S004", "S005", "S002"] and pl.check(new, d).ok
    with pytest.raises(pl.PlanError, match="op 1 .*S003 is not in the plan"):
        pl.apply_revision(p, pl.Revision.model_validate({"ops": [{"op": "move", "id": "S003"}]}))
    with pytest.raises(Exception):
        pl.Revision.model_validate({"ops": [{"op": "explode", "id": "S001"}]})


def test_rebase_needs_the_same_segments():
    d = make_digest()
    p = pl.Plan.model_validate(plan_dict(d))
    other = dg.Digest.from_dict(d.to_dict())
    other.segments[0].clips = [(20, 50)]  # other silence settings: fine
    assert pl.rebase_problems(p, d, other) == []
    other.segments[1].text = "Dós."  # a transcript fix: fine, and reported
    assert pl.rebase_problems(p, d, other) == []
    assert "S002" in pl.rebase_text_changes(d, other)[0]
    other.segments[1].kind = "silence" if other.segments[1].kind != "silence" else "speech"
    assert "S002" in pl.rebase_problems(p, d, other)[0]


# ---------------------------------------------------------------- building


def test_build_timeline_joins_continuous_segments_and_places_broll():
    d = make_digest(assets=True)
    linked = [video(), video("D:/F/take2.mp4", 600, h_="h2")]
    assets = {"B01": video("D:/F/city.mp4", 300, h_="b1"), "I01": image()}
    p = pl.Plan.model_validate(plan_dict(
        d, segments=[{"id": "S001", "reason": "one"}, {"id": "S002", "reason": "two"}, {"id": "S004", "reason": "four", "zoom": "punch"},
                     {"id": "S005", "reason": "five", "zoom": "none"}],
        cut=[{"ids": ["S003"], "reason": "no speech"}],
        broll=[{"asset": "B01", "over": "S004", "reason": "city", "start": 1},
               {"asset": "I01", "over": "S004", "offset": 0.5, "duration": 1, "fit": "fit", "reason": "logo"}]))
    tl, placed = pl.build_timeline(p, d, linked, assets, punch=1.15)
    v1 = tl.track("V1")
    s1, s2 = d.segment("S001"), d.segment("S002")
    # S001 and S002 meet in one kept piece? no: a removed silence (50-85) lies between, so two clips
    assert [c.name for c in v1] == ["S001", "S002", "S004", "S005"]
    assert v1[0].src_in == s1.clips[0][0] and v1[1].src_in == s2.clips[0][0]
    assert v1[2].scale == 1.15 and v1[3].scale == 1.0
    assert all(a.rec_out == b.rec_in for a, b in zip(v1, v1[1:]))
    b01 = next(c for c in tl.clips if c.name == "B01 over S004")
    i01 = next(c for c in tl.clips if c.name == "I01 over S004")
    assert b01.track == "V2" and i01.track == "V3"  # overlapping b-roll stacks
    assert b01.rec_in == placed[2].rec_in and b01.src_in == 30 and b01.volume_db == -96.0
    assert b01.scale == pytest.approx(3.1605, abs=1e-3)  # landscape filling a portrait frame
    assert i01.scale is None and i01.duration == 30
    assert tl.validate() == []


def test_broll_ending_a_frame_short_is_snapped_to_the_segment_end():
    d = make_digest(assets=True)
    linked = [video(), video("D:/F/take2.mp4", 600, h_="h2")]
    assets = {"B01": video("D:/F/city.mp4", 300, h_="b1")}
    p0 = pl.Plan.model_validate(plan_dict(d, segments=[{"id": "S004", "reason": "four"}], cut=[]))
    _, placed = pl.build_timeline(p0, d, linked, assets)
    n = placed[0].rec_out - placed[0].rec_in
    for frames in (n - 1, n + 1, n - 3):
        p = pl.Plan.model_validate(plan_dict(
            d, segments=[{"id": "S004", "reason": "four"}], cut=[],
            broll=[{"asset": "B01", "over": "S004", "duration": frames / float(FPS), "reason": "poses"}]))
        tl, placed = pl.build_timeline(p, d, linked, assets)
        b = next(c for c in tl.clips if c.name == "B01 over S004")
        assert b.rec_in + b.duration == placed[0].rec_out  # no stray frame of V1 at the end


def test_build_joins_source_adjacent_segments():
    a = video()
    words = [W(1.0, 1.5, "Uno."), W(2.0, 2.5, "Dos.")]
    job = Job(sources=["x"])
    d = dg.build("t", None, job, FPS, (1920, 1080), [a], [[(20, 90)]], [words], {}, 0.3, {})
    p = pl.Plan.model_validate({"digest": d.hash, "story": "x y z", "segments": [
        {"id": "S001", "reason": "one"}, {"id": "S002", "reason": "two"}]})
    tl, _ = pl.build_timeline(p, d, [a], {})
    assert [(c.name, c.src_in, c.duration) for c in tl.track("V1")] == [("S001-S002", 20, 70)]


def test_extend_limits_stop_before_cut_speech():
    a = video()
    tl = Timeline("t", FPS, 1920, 1080, [Clip(a, "V1", 0, 30, src_in=0), Clip(a, "V1", 30, 30, src_in=300)])
    assert mu.extend_limits(tl)[0] == 270
    words = {a.path: [W(0.2, 0.5, "dentro"), W(2.0, 2.5, "cortada")]}
    assert mu.extend_limits(tl, words, 0.06)[0] == 28  # 2.0 s - 0.06 s = frame 58, clip ends at 30


# ---------------------------------------------------------------- CLI end to end


@pytest.fixture
def fake_whisper(monkeypatch):
    """One sentence per 4 s tone of clip A ('frase N.')."""
    def run(audio, p, device, on_progress=None):
        segs = []
        for k in range(10):
            t0 = 6 * k + 0.5
            words = [tr.Word(t0, t0 + 0.8, "frase"), tr.Word(t0 + 0.9, t0 + 1.6, f"{k + 1}.")]
            segs.append(tr.Segment(t0, t0 + 1.6, f"frase {k + 1}.", words))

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


def test_cli_digest_plan_revise_build(vroot, take, fake_whisper, capsys):
    job = vroot / "jobs" / "t.yaml"
    job.parent.mkdir()
    job.write_text(f"name: t\nsources: ['{take.as_posix()}']\nformat: portrait\ntarget_duration: 20s\n"
                   "language: es\nbrief: test\nstyle: {zooms: subtle}\n", encoding="utf-8")
    assert main(["digest", str(job)]) == 0
    folder = vroot / "edit_plans" / "t"
    js = next(folder.glob("t_digest_*.json"))
    d = dg.Digest.from_dict(json.loads(js.read_text(encoding="utf-8")))
    assert [s.text for s in d.segments if s.kind == "speech"][:2] == ["frase 1.", "frase 2."]
    assert "frase 3." in (folder / js.with_suffix(".md").name).read_text(encoding="utf-8")
    assert "t_plan_v001.json" in capsys.readouterr().out

    ids = [s.id for s in d.segments if s.kind == "speech"]  # the tone clip also has wordless stretches
    rest = [s.id for s in d.segments if s.id not in ids[:3]]
    plan = {"digest": d.hash, "story": "three, then one", "segments": [
        {"id": ids[2], "role": "hook", "reason": "the third first"}, {"id": ids[0], "reason": "then the first"}],
        "cut": [{"ids": [f"{ids[1]}"], "reason": "dull"}, {"ids": rest, "reason": "too long"}]}
    pfile = folder / "t_plan_v001.json"
    pfile.write_text(json.dumps(plan), encoding="utf-8")
    assert main(["plan", str(pfile)]) == 0
    assert "plan OK" in capsys.readouterr().out

    rev = folder / "t_revision_v001.json"
    rev.write_text(json.dumps({"ops": [{"op": "insert", "id": ids[1], "after": ids[0], "reason": "needed after all"}]}),
                   encoding="utf-8")
    assert main(["plan", str(pfile), "--revise", str(rev)]) == 0
    p2 = folder / "t_plan_v002.json"
    assert json.loads(p2.read_text(encoding="utf-8"))["revised_from"] == "t_plan_v001.json"
    assert main(["plan", str(pfile), "--revise", str(rev)]) == 1  # already applied
    capsys.readouterr()

    assert main(["build", str(p2), "--captions", "off", "--preview", "--yes"]) == 0  # the /preedit call
    out = vroot / "output" / "t"
    assert (out / "t_edit_v001_preview.mp4").stat().st_size > 0
    md = (out / "t_edit_v001_report.md").read_text(encoding="utf-8")
    assert "## Plan" in md and "t_plan_v002.json" in md
    srt = (out / "t_edit_v001.srt").read_text(encoding="utf-8")
    assert [c.splitlines()[2] for c in srt.strip().split("\n\n")] == ["frase", "3.", "frase", "1.", "frase", "2."]  # boxed: word by word
    root = ET.fromstring((out / "t_edit_v001.fcpxml").read_text(encoding="utf-8").split("\n", 2)[2])
    names = [c.get("name") for c in root.find(".//spine").iter("asset-clip") if c.get("lane") is None]
    assert names == [ids[2], f"{ids[0]}", ids[1]]
    report = json.loads((out / "t_edit_v001.json").read_text(encoding="utf-8"))
    assert report["plan"]["digest"] == d.hash and report["dropped_words"] == []


def test_cli_build_refuses_invalid_plan(vroot, take, fake_whisper, capsys):
    assert main(["digest", str(take), "--name", "t", "--language", "es"]) == 0
    js = next((vroot / "edit_plans" / "t").glob("t_digest_*.json"))
    h = js.stem.rsplit("_", 1)[-1]
    pfile = js.parent / "t_plan_v001.json"
    pfile.write_text(json.dumps({"digest": h, "story": "incomplete", "segments": [{"id": "S001", "reason": "only"}]}),
                     encoding="utf-8")
    assert main(["build", str(pfile)]) == 1
    out = capsys.readouterr().out
    assert "not accounted for" in out and "not built" in out
    assert not (vroot / "output" / "t").exists()


def test_hook_teaser_plays_first_and_again_in_place():
    d = make_digest(assets=True)
    linked = [video(), video("D:/F/take2.mp4", 600, h_="h2")]
    assets = {"B01": video("D:/F/city.mp4", 300, h_="b1"), "I01": image()}
    p = pl.Plan.model_validate(plan_dict(
        d, segments=[{"id": "S001", "reason": "one"}, {"id": "S002", "reason": "two"}, {"id": "S004", "reason": "four"}],
        cut=[{"ids": ["S003"], "reason": "no speech"}, {"ids": ["S005"], "reason": "only as the hook"}],
        hook={"ids": ["S005", "S004"], "reason": "the punchline first"},
        broll=[{"asset": "B01", "over": "S004", "reason": "city"}]))
    r = pl.check(p, d)
    assert r.ok, r.errors
    n5, n4 = d.tl_frames(d.segment("S005")), d.tl_frames(d.segment("S004"))
    assert [(x.id, x.show, x.rec_in) for x in r.placed[:3]] == [("S005", "teaser", 0), ("S004", "teaser", n5),
                                                                 ("S001", None, n5 + n4)]
    tl, placed = pl.build_timeline(p, d, linked, assets, punch=1.15)
    v1 = tl.track("V1")
    assert [c.name for c in v1][:2] == ["hook_S005", "hook_S004"] and v1[0].scale == 1.15
    assert v1[0].media.path == "D:/F/take2.mp4"
    b01 = next(c for c in tl.clips if c.name == "B01 over S004")
    assert b01.rec_in == placed[-1].rec_in  # the b-roll goes over S004 in its own place, not the teaser
    assert tl.validate() == []
    assert r.frames == sum(c.duration for c in v1)


def test_hook_errors_and_revision():
    d = make_digest()
    p = pl.Plan.model_validate(plan_dict(d, hook={"ids": ["S003"], "reason": "silent"}))
    assert any("a hook is a spoken line" in e for e in pl.check(p, d).errors)
    p = pl.Plan.model_validate(plan_dict(d, hook={"ids": ["S004"], "reason": "first"}))
    assert any("plays twice in a row" in w for w in pl.check(p, d).warnings)
    rev = pl.Revision.model_validate({"base": "x", "request": "hook", "ops": [
        {"op": "set", "field": "hook", "value": {"ids": ["S002"], "reason": "funny line first"}}]})
    q, log = pl.apply_revision(pl.Plan.model_validate(plan_dict(d)), rev)
    assert q.hook.ids == ["S002"] and pl.check(q, d).ok
    rev = pl.Revision.model_validate({"base": "x", "request": "no hook", "ops": [
        {"op": "set", "field": "hook", "value": None}]})
    assert pl.apply_revision(q, rev)[0].hook is None


def test_broll_wanted_checks_revisions_and_placeholders(vroot):
    from vedit import placeholder as ph
    d = make_digest()
    want = {"id": "W1", "over": "S004", "seconds": 1.0, "show": "la app en el móvil", "why": "he names it",
            "query": "phone app closeup"}
    p = pl.Plan.model_validate(plan_dict(d, broll_wanted=[want]))
    r = pl.check(p, d)
    assert r.ok, r.errors
    assert not any("W1" in w for w in r.warnings)
    bad = pl.Plan.model_validate(plan_dict(d, broll_wanted=[dict(want, over="S005"), dict(want, id="X")]))
    errors = "\n".join(pl.check(bad, d).errors)
    assert "S005 is not in the plan's segments" in errors and "ids are W1, W2" in errors
    assert pl.with_placeholders(p) is p  # nothing approved: no cards
    rev = pl.Revision.model_validate({"base": "x", "request": "yes to W1", "ops": [
        {"op": "wanted_update", "id": "W1", "approved": True},
        {"op": "wanted_add", "id": "W2", "over": "S001", "seconds": 0.6, "show": "logo", "why": "brand"}]})
    q, log = pl.apply_revision(p, rev)
    assert q.broll_wanted[0].approved and len(q.broll_wanted) == 2
    assert any("placeholder card" in w for w in pl.check(q, d).warnings)
    full = pl.with_placeholders(q)
    assert [(b.asset, b.over, b.duration) for b in full.broll] == [("W1", "S004", 1.0)]
    card = ph.render_card("t", "W1", "la app en el móvil", (540, 960))
    assert card.exists() and ph.is_placeholder(card) and not ph.is_placeholder(vroot / "output" / "x.png")
    assert ph.render_card("t", "W1", "la app en el móvil", (540, 960)) == card  # reused
    gone, _ = pl.apply_revision(q, pl.Revision.model_validate({"base": "x", "ops": [
        {"op": "remove", "id": "S004", "reason": "too long"}]}))
    assert [w.id for w in gone.broll_wanted] == ["W2"]  # its opportunity goes with the segment


def test_word_gaps_cut_fillers_inside_a_sentence():
    from vedit.transcribe import Word
    rate = Fraction(30)
    rules = dg.SegmentRules(word_gap=0.35)
    # words at 1.0-1.5 and 2.5-3.0 s: a 1 s wordless (voiced: 'eeh') gap the silence cut kept
    ws = [Word(1.0, 1.5, "hola"), Word(2.5, 3.0, "amigos")]
    clips = dg.trim_word_gaps([(0, 150)], ws, rate, rules)
    assert clips == [(21, 48), (72, 99)]  # edge 0.3 s before / after, 0.1 s kept next to each word
    assert dg.trim_word_gaps([(0, 150)], [Word(1.0, 1.5, "a"), Word(1.7, 2.0, "b")], rate, rules) == [(21, 69)]


def test_trim_start_and_end_shorten_a_speech_segment():
    d = make_digest()
    s4 = d.segment("S004")
    (a, b), = s4.clips  # one kept piece
    p = pl.Plan.model_validate(plan_dict(d, segments=[
        {"id": "S004", "reason": "strong", "trim_start": 0.5, "trim_end": 0.2},
        {"id": "S001", "reason": "context"}, {"id": "S002", "reason": "context"}]))
    r = pl.check(p, d)
    assert r.ok, r.errors
    n = (b - a) - 15 - 6  # 0.5 s and 0.2 s at 30 fps
    assert r.placed[0].rec_out == n and r.placed[1].rec_in == n
    linked = [video(), video("D:/F/take2.mp4", 600, h_="h2")]
    tl, placed = pl.build_timeline(p, d, linked, {})
    v1 = tl.track("V1")
    assert v1[0].src_in == a + 15 and v1[0].duration == n and v1[1].rec_in == n
    assert [x.rec_in for x in placed] == [x.rec_in for x in r.placed]


def test_trim_error_when_nothing_is_left():
    d = make_digest()
    p = pl.Plan.model_validate(plan_dict(d, segments=[{"id": "S004", "reason": "strong", "trim_start": 9.0},
                                                      {"id": "S001", "reason": "ctx"}, {"id": "S002", "reason": "ctx"}]))
    assert any("leave nothing" in e for e in pl.check(p, d).errors)


def test_revision_update_sets_and_clears_a_trim():
    d = make_digest()
    p = pl.Plan.model_validate(plan_dict(d))
    rev = pl.Revision.model_validate({"request": "stumble", "ops": [{"op": "update", "id": "S001", "trim_start": 0.4}]})
    p2, _ = pl.apply_revision(p, rev)
    assert next(s for s in p2.segments if s.id == "S001").trim_start == 0.4
    rev = pl.Revision.model_validate({"request": "undo", "ops": [{"op": "update", "id": "S001", "trim_start": "none"}]})
    p3, _ = pl.apply_revision(p2, rev)
    assert next(s for s in p3.segments if s.id == "S001").trim_start is None


def test_broll_scale_and_position_line_a_shot_up():
    d = make_digest(assets=True)
    linked = [video(), video("D:/F/take2.mp4", 600, h_="h2")]
    assets = {"B01": video("D:/F/city.mp4", 300, h_="b1"), "I01": image()}
    p = pl.Plan.model_validate(plan_dict(d, broll=[
        {"asset": "B01", "over": "S004", "reason": "day 1 lined up", "scale": 1.92, "position": [14.5, -1.5]}]))
    tl, _ = pl.build_timeline(p, d, linked, assets)
    c = next(c for c in tl.clips if c.name == "B01 over S004")
    assert c.frame_scale == 1.92 and c.scale == pytest.approx(3.1605, abs=1e-3)  # fill kept, scale on top
    assert c.position == pytest.approx((0.145 * 1080, -0.015 * 1920))
    assert tl.validate() == []


def test_sound_off_plays_a_speech_segment_picture_only():
    # Day 101: the spoken counts '6', '7', '8' only carry a b-roll of each round; their own sound was odd
    from vedit import subtitles as subs
    d = make_digest()
    p = pl.Plan.model_validate(plan_dict(d, segments=[
        {"id": "S004", "role": "hook", "reason": "strong"},
        {"id": "S001", "reason": "carrier", "zoom": "none", "sound": "off"}, {"id": "S002", "reason": "context"}]))
    r = pl.check(p, d)
    assert r.ok, r.errors
    assert pl.describe_zoom(r.placed[1].zoom) == "no zoom, muted" and pl.describe_zoom(r.placed[2].zoom) == ""
    linked = [video(), video("D:/F/take2.mp4", 600, h_="h2")]
    tl, _ = pl.build_timeline(p, d, linked, {})
    muted = next(c for c in tl.track("V1") if c.name.startswith("S001"))
    spoken = next(c for c in tl.track("V1") if c.name.startswith("S002"))
    assert muted.video_only and muted.volume_db == -96.0 and not spoken.video_only
    words = {"D:/F/take1.mp4": [tr.Word(1.0, 1.5, "Uno."), tr.Word(3.0, 3.5, "Dos."), tr.Word(12.0, 12.6, "Tres.")]}
    tl_words, dropped = subs.retime(tl, words)
    assert [w.text for w in tl_words] == ["Tres.", "Dos."] and dropped == []  # no subtitle, not "removed" either
    rev = pl.Revision.model_validate({"request": "sound back", "ops": [{"op": "update", "id": "S001", "sound": "on"}]})
    p2, log = pl.apply_revision(p, rev)
    assert next(s for s in p2.segments if s.id == "S001").sound is None and "sound on" in log[-1]
    with pytest.raises(Exception):
        pl.PlanSegment.model_validate({"id": "S001", "reason": "x", "sound": "loud"})


def test_consecutive_push_segments_are_one_continuous_push_across_the_cuts():
    d = make_digest()
    segs = [{"id": "S004", "reason": "line a", "zoom": "push"}, {"id": "S001", "reason": "line b", "zoom": "push"},
            {"id": "S002", "reason": "line c", "zoom": "push"}]
    tl, _ = pl.build_timeline(pl.Plan.model_validate(plan_dict(d, segments=segs)), d, [video(), video()], {})
    v1 = tl.track("V1")
    assert len(v1) == 3 and v1[0].scale_keys[0] == (0, 1.0)
    for x, y in zip(v1, v1[1:]):  # each clip starts a little past where the one before ended
        assert y.scale_keys[0][1] > x.scale_keys[-1][1] - 1e-9
        assert y.scale_keys[0][1] - x.scale_keys[-1][1] < 0.01
    assert v1[-1].scale_keys[-1][1] == pytest.approx(1.06)  # under PUSH_RUN s in all: one push
    alone = pl.build_timeline(pl.Plan.model_validate(plan_dict(d, segments=[
        {"id": "S004", "reason": "line a", "zoom": "push"}, {"id": "S001", "reason": "line b"},
        {"id": "S002", "reason": "line c", "zoom": "push"}])), d, [video(), video()], {})[0].track("V1")
    assert alone[0].scale_keys == [(0, 1.0), (alone[0].duration - 1, 1.06)]  # a lone push keeps its own ramp
    assert alone[-1].scale_keys[0] == (0, 1.0)
