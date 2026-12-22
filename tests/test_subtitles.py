"""Word re-timing through the cut, cue building and SRT output."""

from fractions import Fraction

from vedit import subtitles as S
from vedit.probe import MediaInfo
from vedit.timeline import Clip, Timeline
from vedit.transcribe import Word

FPS = Fraction(30)


def media(path="a.mp4", fps="30/1", frames=3000):
    return MediaInfo(path=path, kind="video", size=1, hash="h", duration=frames / 30, fps=fps, frames=frames,
                     width=1080, height=1920)


def tl_of(*clips):
    tl = Timeline("t", FPS, 1080, 1920)
    rec = 0
    for m, a, b in clips:
        tl.clips.append(Clip(m, "V1", rec, b - a, src_in=a))
        rec += b - a
    return tl


def test_retime_maps_words_through_cuts_and_reports_dropped():
    m = media()
    # keep source 0-2 s and 4-6 s (frames 0-60, 120-180)
    tl = tl_of((m, 0, 60), (m, 120, 180))
    words = [Word(0.5, 0.9, "uno"), Word(2.5, 3.0, "cortada"), Word(4.2, 4.6, "dos"), Word(1.7, 2.2, "borde")]
    out, dropped = S.retime(tl, {m.path: words})
    assert [(w.text, w.start, w.end) for w in out] == [("uno", 15, 27), ("borde", 51, 60), ("dos", 66, 78)]
    assert [d.text for d in dropped] == ["cortada"]


def test_retime_word_across_a_jump_cut_is_clipped_to_its_clip():
    m = media()
    tl = tl_of((m, 0, 60), (m, 120, 180))
    # midpoint 1.95 s is inside clip 1 -> clipped at the cut (frame 60)
    out, _ = S.retime(tl, {m.path: [Word(1.7, 2.2, "x")]})
    assert (out[0].start, out[0].end) == (51, 60)


def test_retime_reordered_clips_and_other_frame_rate():
    m = media(fps="60/1", frames=6000)  # 60 fps source on a 30 fps timeline
    tl = tl_of((m, 240, 360), (m, 0, 120))  # tl durations here are "frames" of the timeline
    out, _ = S.retime(tl, {m.path: [Word(0.5, 1.0, "b"), Word(4.5, 5.0, "a")]})
    # clip 1 = source 4 s..8 s at rec 0; clip 2 = source 0..4 s at rec 120
    assert [(w.text, w.start) for w in out] == [("a", 15), ("b", 135)]


def test_overlapping_words_are_made_sequential():
    m = media()
    tl = tl_of((m, 0, 300))
    out, _ = S.retime(tl, {m.path: [Word(1.0, 1.5, "a"), Word(1.4, 2.0, "b")]})
    assert out[0].end <= out[1].start


def test_wrap_balances_two_lines_and_rejects_too_many():
    assert S.wrap([3, 3, 3], 1, 20, 2) == [[0, 1, 2]]
    assert S.wrap([5, 5, 5, 5], 1, 15, 2) == [[0, 1], [2, 3]]
    assert S.wrap([5] * 10, 1, 11, 2) is None
    assert S.wrap([50], 1, 10, 1) == [[0]]  # an over-long word still gets a line


def tw(start, end, text, **kw):
    return S.TlWord(start, end, text, 1.0, kw.pop("source", "a"), kw.pop("src", float(start / FPS)), **kw)


def test_cues_break_on_sentences_gaps_and_size():
    words = [tw(0, 10, "Hola."), tw(12, 20, "Esto"), tw(21, 30, "es"), tw(60, 70, "otra"), tw(71, 80, "cosa")]
    cues = S.build_cues(words, FPS, S.char_layout(42, 2), S.SRT_RULES, timeline_end=200)
    assert [c.text for c in cues] == ["Hola.", "Esto es", "otra cosa"]
    # linger 0.25 s (8 frames) and min duration 0.6 s (18 frames), never past the next cue
    assert (cues[0].start, cues[0].end) == (0, 12)
    assert (cues[1].start, cues[1].end) == (12, 38)
    assert cues[2].end == 88

    long = [tw(i * 10, i * 10 + 9, "palabra") for i in range(12)]
    cues = S.build_cues(long, FPS, S.char_layout(20, 2), S.SRT_RULES)
    assert all(len(line) <= 20 for c in cues for line in c.text.split("\n"))
    assert sum(len(c.words) for c in cues) == 12


def test_cues_break_at_phrase_end_and_source_change():
    words = [tw(0, 10, "una"), tw(10, 20, "frase", seg_end=True), tw(20, 30, "nueva")]
    rules = S.CueRules(comma_break_chars=5)
    assert len(S.build_cues(words, FPS, S.char_layout(42, 2), rules)) == 2
    words = [tw(0, 10, "a"), tw(10, 20, "b", source="other")]
    assert len(S.build_cues(words, FPS, S.char_layout(42, 2))) == 2


def test_cues_break_across_a_cut_or_a_jump():
    # a hook from minute 5, then the start of the video: one box each, even with 3 words per box
    rules = S.CueRules(max_words=3, comma_break_chars=12)
    words = [tw(0, 10, "sesiones", src=300.0), tw(10, 20, "ejercicio", src=300.4), tw(20, 30, "Hace", src=25.6)]
    assert [c.text for c in S.build_cues(words, FPS, S.char_layout(42, 2), rules)] == ["sesiones ejercicio", "Hace"]
    # a silence cut that left out 2 s of the original between two words breaks too
    words = [tw(0, 10, "yo", src=10.0), tw(10, 20, "me", src=10.4), tw(20, 30, "siento", src=13.0)]
    assert [c.text for c in S.build_cues(words, FPS, S.char_layout(42, 2), rules)] == ["yo me", "siento"]


def test_srt_format():
    cues = [S.Cue(0, 45, [tw(0, 45, "¿Qué")], [[0]]), S.Cue(3600 * 30 + 15, 3600 * 30 + 30, [tw(0, 1, "tal?")], [[0]])]
    assert S.to_srt(cues, FPS) == (
        "1\n00:00:00,000 --> 00:00:01,500\n¿Qué\n\n"
        "2\n01:00:00,500 --> 01:00:01,000\ntal?\n"
    )
    # 29.97: frame 1 = 33.37 ms
    c = S.Cue(1, 2, [tw(1, 2, "x")], [[0]])
    assert "00:00:00,033 --> 00:00:00,067" in S.to_srt([c], Fraction(30000, 1001))


def test_frames_to_tc():
    from vedit.timecode import frames_to_tc
    assert frames_to_tc(254, Fraction(30000, 1001), start_hours=1) == "01:00:08:14"
    assert frames_to_tc(30 * 61 + 5, FPS) == "00:01:01:05"


def test_snap_onsets_moves_early_starts_onto_the_voice():
    from types import SimpleNamespace
    # 50 ms windows: noise -55 dB, a word whose voice starts 0.3 s after Whisper's start, at -18 dB
    db = [-55.0] * 200
    for k in list(range(26, 40)) + list(range(60, 80)) + list(range(100, 120)):
        db[k] = -18.0
    env = SimpleNamespace(db=db, step=0.05)
    words = [S.TlWord(30, 60, "pero", 1.0, "a", 1.0),  # Whisper: 1.0 s, the voice starts at 1.3 s
             S.TlWord(90, 110, "bueno", 1.0, "a", 3.0),  # already on the voice
             S.TlWord(150, 160, "ya", 1.0, "a", 5.0)]  # voice at 5.0 s
    out, moved = S.snap_onsets(words, {"a": env}, FPS)
    assert moved == 1 and out[0].start == 39 and out[0].end == 60  # +0.3 s = 9 frames
    assert out[1] == words[1] and out[2] == words[2]
    # a stretched word moves onto its voice, but keeps at least 0.12 s
    late = [S.TlWord(30, 45, "y", 1.0, "a", 1.0)]  # 0.5 s word, its voice from 60% of it (1.3 s)
    out, _ = S.snap_onsets(late + words[1:], {"a": env}, FPS)
    assert out[0].start == 39 and out[0].end == 45
    far = [S.TlWord(30, 40, "y", 1.0, "a", 0.5)]  # voice 0.8 s later: past the word, not moved
    assert S.snap_onsets(far, {"a": env}, FPS)[0][0].start == 30
    # the fading tail of the word before (-35 dB) then quiet, then this word's voice at 7.5 s
    tail = list(db)
    for k in range(140, 144):
        tail[k] = -35.0
    for k in range(150, 160):
        tail[k] = -18.0
    de = [S.TlWord(210, 240, "de", 1.0, "a", 7.0)]
    assert S.snap_onsets(de + words, {"a": SimpleNamespace(db=tail, step=0.05)}, FPS)[0][0].start == 225


def test_snap_source_words_puts_a_stretched_word_on_its_voice():
    from types import SimpleNamespace
    from vedit.transcribe import Word
    db = [-55.0] * 120
    for k in list(range(10, 20)) + list(range(29, 38)) + list(range(60, 70)):
        db[k] = -18.0
    env = SimpleNamespace(db=db, step=0.05)
    # 'mi' stretched over 1.5 s: Whisper starts it at 0.0, its voice is at 1.45 s, then a pause
    ws = [Word(0.5, 0.9, "hola"), Word(0.0 + 1.0, 2.5, "mi"), Word(3.0, 3.5, "objetivo")]
    assert S.snap_source_words(ws, env) >= 1
    assert ws[1].start == 1.45 and ws[1].end == round(1.45 + 0.55, 3)
