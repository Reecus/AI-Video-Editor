"""Workout template (2026-12-08): music copyright notes, credits file names, intro -> workout music change,
no subtitles under titles."""

from fractions import Fraction
from pathlib import Path

import pytest

from vedit import music as mu
from vedit import plan as pl
from vedit import subtitles as subs
from vedit.cli import credits_text
from vedit.probe import AudioStream, MediaInfo
from vedit.timeline import Clip, Timeline

from test_plan import make_digest, plan_dict
from test_timelapse import fake_whisper  # noqa: F401 (fixture)

FPS = Fraction(30)


def song(path, duration):
    return MediaInfo(path=str(path), kind="audio", size=1, hash=str(path), duration=duration,
                     audio=[AudioStream(0, "pcm_s16le", 2, 48000)])


def edit(frames):
    tl = Timeline("t", FPS, 1080, 1920)
    v = MediaInfo(path="D:/F/w.mp4", kind="video", size=1, hash="v", duration=frames / 30, fps="30/1",
                  frames=frames, width=1080, height=1920, audio=[AudioStream(0, "aac", 2, 48000)])
    tl.clips.append(Clip(v, "V1", 0, frames))
    return tl


# ---------------------------------------------------------------- copyright notes and credits


def _track(root, folder, credits=None, name="song.mp3", fname="credits.txt"):
    d = root / folder
    d.mkdir(parents=True)
    (d / name).write_bytes(b"x")
    if credits is not None:
        (d / fname).write_text(credits, encoding="utf-8")
    return d / name


def test_track_status_from_the_users_notes(tmp_path):
    ok = _track(tmp_path, "a")
    lic = _track(tmp_path, "b", "Music: Blue Eyes by Peyruis\nLicense: CC BY 3.0\n")
    bad = _track(tmp_path, "c", "Music by X from Pixabay\n\ntiene pedos youtube... recomendable no usar\n")
    tik = _track(tmp_path, "d", "Royalty Free Music.\n\nTiktok tiene pedos\n", fname="creditos.txt")
    free = _track(tmp_path, "e", "tiktok free", fname="creditos.txt")
    es = _track(tmp_path, "f", "https://www.epidemicsound.com/music/tracks/123/", fname="credit.txt")
    ncs = _track(tmp_path, "g", "Song: Phoenix [NCS Release]\nMusic provided by NoCopyrightSounds\n")
    assert mu.track_status(ncs).status == "credited"  # the licence's name is not a note about a problem
    assert mu.track_status(ok).status == "ok"
    assert mu.track_status(lic).status == "credited"
    st = mu.track_status(bad)
    assert st.status == "flagged" and "recomendable no usar" in st.notes[0]
    assert mu.track_status(tik).status == "flagged"
    assert mu.track_status(free).status == "credited"
    assert mu.track_status(es).epidemic and mu.track_status(es).status == "credited"


def test_library_flags_copies_of_a_flagged_song(tmp_path):
    _track(tmp_path, "Top/4. Spaceship", "Spaceship by Lesion X\n\nTiene pedos con Tiktok", name="spaceship.mp3")
    copy = _track(tmp_path, "Synthwave/Spaceship", "Spaceship by Lesion X\nCC BY 3.0", name="spaceship.mp3")
    lib = {t.file: t for t in mu.library(tmp_path)}
    assert lib[str(copy)].status == "flagged" and "same file as" in lib[str(copy)].notes[0]


def test_credits_text_reads_every_spelling_and_drops_the_users_notes(tmp_path):
    t = _track(tmp_path, "a", "Music produced by Danya Vodovoz.\nRoyalty Free Music.\n\nTiktok tiene pedos\n",
               fname="creditos.txt")
    text = credits_text(t)
    assert "Danya Vodovoz" in text and "pedos" not in text.lower()
    assert credits_text(_track(tmp_path, "b", "tiktok free", fname="creditos.txt")) is None  # only a note


# ---------------------------------------------------------------- music change


def test_playlist_change_hands_over_at_the_given_frame():
    tl = edit(30 * 80)
    intro, workout = song("D:/M/lofi.m4a", 138.0), song("D:/M/energy.mp3", 150.0)
    p = mu.MusicParams(volume_db=-22, gap_db=-12, fade_out=2)
    out = mu.place_playlist(tl, [intro, workout], p, None, crossfade=2.0, end=30 * 80, changes=[30 * 20])
    a, b = sorted((c for c in tl.clips if c.role == "music"), key=lambda c: c.rec_in)
    assert a.media.path == intro.path and b.media.path == workout.path
    assert a.rec_in == 0 and a.rec_out == 30 * 21  # cut 1 s after the change (2 s crossfade centred on it)
    assert b.rec_in == 30 * 19 and b.rec_out == 30 * 80
    assert b.src_in == 0  # the workout track starts from its beginning
    assert not any(out[0].warnings) and not tl.validate()


def test_playlist_change_errors_and_short_tracks():
    tl = edit(30 * 80)
    p = mu.MusicParams()
    with pytest.raises(ValueError, match="need 3 tracks"):
        mu.place_playlist(tl, [song("a", 60), song("b", 60)], p, None, 2.0, 30 * 80, changes=[300, 900])
    out = mu.place_playlist(edit(30 * 80), [song("a", 10), song("b", 100)], p, None, 2.0, 30 * 80, changes=[600])
    assert "shorter than its part" in out[0].warnings[0]


def test_plan_checks_music_changes():
    d = make_digest()
    good = pl.Plan.model_validate(plan_dict(d, music_changes=["S001"]))
    assert pl.check(good, d).ok
    for changes, msg in ((["S004"], "already starts"), (["S003"], "not in the plan"),
                         (["S002", "S001"], "playing order")):
        r = pl.check(pl.Plan.model_validate(plan_dict(d, music_changes=changes)), d)
        assert any(msg in e for e in r.errors), r.errors


# ---------------------------------------------------------------- subtitles under titles


def test_words_under_a_title_are_not_subtitled():
    words = [subs.TlWord(s, s + 10, t, 1.0, "x", 0.0) for s, t in ((0, "Hoy"), (12, "es"), (40, "quince"),
                                                                     (60, "lagartijas"), (90, "listo"))]
    kept = subs.outside(words, [(35, 75)])
    assert [w.text for w in kept] == ["Hoy", "es", "listo"]
    cues = [subs.Cue(0, 30, []), subs.Cue(30, 45, []), subs.Cue(40, 50, []), subs.Cue(80, 90, [])]
    assert [(c.start, c.end) for c in subs.clear_of(cues, [(35, 75)])] == [(0, 30), (30, 35), (80, 90)]


def test_revision_sets_music_changes():
    d = make_digest()
    p = pl.Plan.model_validate(plan_dict(d, music_changes=["S001"]))
    rev = pl.Revision.model_validate({"base": "x", "request": "change later",
                                      "ops": [{"op": "set", "field": "music_changes", "value": ["S002"]}]})
    new, log = pl.apply_revision(p, rev)
    assert new.music_changes == ["S002"] and pl.check(new, d).ok
    with pytest.raises(Exception):
        pl.Revision.model_validate({"base": "x", "request": "r",
                                    "ops": [{"op": "set", "field": "music_changes", "value": "S002"}]})


# ---------------------------------------------------------------- end to end


def test_cli_build_music_change_no_subtitles_under_title(vroot, media_dir, tmp_path_factory, fake_whisper, capsys):
    import json
    import shutil

    from vedit import digest as dg
    from vedit.cli import main

    ext = tmp_path_factory.mktemp("ext") / "Dia"
    (ext / "intro").mkdir(parents=True)
    (ext / "work").mkdir()
    shutil.copy(media_dir / "clip_A_portrait.mp4", ext / "a.mp4")
    shutil.copy(media_dir / "clip_A_portrait.mp4", ext / "b.mp4")
    shutil.copy(media_dir / "music_100bpm_long.wav", ext / "intro" / "lofi.wav")
    shutil.copy(media_dir / "music_120bpm.wav", ext / "work" / "energy.wav")
    (ext / "intro" / "creditos.txt").write_text("tiktok free", encoding="utf-8")
    job = vroot / "jobs" / "w.yaml"
    job.parent.mkdir()
    body = (f"name: w\nmedia_root: '{ext.as_posix()}'\nsources: [a.mp4, b.mp4]\n"
            "assets: {music: [intro/lofi.wav, work/energy.wav]}\n"
            "format: portrait\nfps: 30\nlanguage: es\nbrief: workout\n"
            "style: {zooms: 'off', music_sync: 'off'}\n"
            "music: {playlist: true, crossfade: 2, volume_db: -22}\n")
    job.write_text(body, encoding="utf-8")
    assert main(["digest", str(job)]) == 0
    folder = vroot / "edit_plans" / "w"
    d = dg.Digest.from_dict(json.loads(next(folder.glob("w_digest_*.json")).read_text(encoding="utf-8")))
    speech = [s for s in d.segments if s.kind == "speech"]
    assert len(speech) == 2
    rest = [s.id for s in d.segments if s.kind != "speech"]
    plan = {"digest": d.hash, "story": "intro then workout",
            "segments": [{"id": s.id, "reason": "kept"} for s in speech],
            "cut": [{"ids": rest, "reason": "no speech"}] if rest else [],
            "titles": [{"text": "Ronda 1", "over": speech[1].id, "duration": 60, "reason": "runs into the next title"},
                       {"text": "15 Air squats", "over": speech[1].id, "offset": 0.5, "reason": "the set"}],
            "music_changes": [speech[1].id]}
    pfile = folder / "w_plan_v001.json"
    pfile.write_text(json.dumps(plan), encoding="utf-8")
    assert main(["plan", str(pfile)]) == 0
    assert "the next track of assets.music starts at" in capsys.readouterr().out
    assert main(["build", str(pfile), "--captions", "off"]) == 0
    printed = capsys.readouterr().out
    assert "under titles left unsubtitled" in printed and "music change at" in printed
    out = vroot / "output" / "w"
    report = json.loads((out / "w_edit_v001.json").read_text(encoding="utf-8"))
    first, title = report["ending"]["titles"]
    assert first["text"] == "Ronda 1" and first["rec_out"] == title["rec_in"]  # shortened, no overlap on the track
    assert "shortened by" in printed
    assert all(c["end"] <= title["rec_in"] or c["start"] >= title["rec_out"] for c in report["cues"])
    assert len(report["cues"]) >= 1  # the first clip's words are still subtitled
    a, b = report["music"]["playlist"]
    assert Path(a["file"]).name == "lofi.wav" and Path(b["file"]).name == "energy.wav"

    # a copyright note next to the workout track: the build refuses it
    (ext / "work" / "credits.txt").write_text("Music by X\n\nTiktok tiene pedos\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["build", str(pfile), "--captions", "off"]) != 0
    r = capsys.readouterr()
    assert "copyright risk" in r.out + r.err
    assert not (out / "w_edit_v002.fcpxml").exists()
