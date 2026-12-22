"""Transcription: cache, audio decoding, and (if installed) real Whisper on the TTS clip."""

import importlib.util
import sys

import pytest

from vedit import transcribe as tr
from vedit.probe import probe

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))


def test_cache_key_changes_with_settings():
    a = tr.TranscribeParams(language="es")
    assert a.cache_key("h") != tr.TranscribeParams(language="en").cache_key("h")
    assert a.cache_key("h") != tr.TranscribeParams(language="es", prompt="Resolve").cache_key("h")
    assert a.cache_key("h") == tr.TranscribeParams(language="es", device="cpu").cache_key("h")
    assert "/" not in tr.TranscribeParams(model="org/model").cache_key("h")


def test_roundtrip_and_phrase_ends():
    t = tr.Transcript("x.mp4", "h", "es", "m", [
        tr.Segment(0, 1, "a b", [tr.Word(0, 0.5, "a", 0.9), tr.Word(0.5, 1, "b", 0.8)]),
        tr.Segment(1, 2, "c", [tr.Word(1, 2, "c")]),
    ])
    back = tr.Transcript.from_dict(t.to_dict())
    assert [(w.text, w.seg_end) for w in back.words] == [("a", False), ("b", True), ("c", True)]
    assert "00:00:01,000 --> 00:00:02,000\nc" in tr.source_srt(back)


def test_transcribe_uses_cache(vroot, media_dir, monkeypatch):
    info = probe(media_dir / "clip_A_portrait.mp4")
    p = tr.TranscribeParams(language="es")
    fake = tr.Transcript(info.path, info.hash, "es", p.model, [tr.Segment(0, 1, "hola", [tr.Word(0, 1, "hola")])])
    tr.cache.save("transcribe", p.cache_key(info.hash), {"_v": tr.TRANSCRIBE_VERSION, **fake.to_dict()})
    monkeypatch.setattr(tr, "_run_whisper", lambda *a, **k: pytest.fail("should come from the cache"))
    t = tr.transcribe(info, p)
    assert t.cached and [w.text for w in t.words] == ["hola"]


def test_decode_audio_is_aligned_16k_mono(media_dir):
    pytest.importorskip("numpy")
    info = probe(media_dir / "clip_A_portrait.mp4")
    audio = tr.decode_audio(info)
    assert abs(len(audio) / tr.SAMPLE_RATE - info.duration) < 0.1
    # tone on 0-4 s, off 4-6 s
    on, off = audio[16000:48000], audio[4 * 16000 + 4000:6 * 16000 - 4000]
    assert abs(on).mean() > 0.05 and abs(off).mean() < 0.001


@pytest.mark.skipif(importlib.util.find_spec("faster_whisper") is None, reason="faster-whisper not installed")
def test_real_whisper_on_tts_speech(vroot, media_dir):
    clip = media_dir / "speech_es.mp4"
    if not clip.exists():
        pytest.skip("speech_es.mp4 missing: python scripts/make_test_media.py (Windows)")
    from make_test_media import SPEECH_WORDS

    info = probe(clip)
    t = tr.transcribe(info, tr.TranscribeParams(model="tiny", language="es", device="cpu"))
    text = " ".join(w.text.lower() for w in t.words)
    assert sum(w in text for w in SPEECH_WORDS) >= 4, text
    first = t.words[0]
    assert 0.5 < first.start < 1.6  # speech starts after 1 s of silence
    assert all(a.start <= b.start for a, b in zip(t.words, t.words[1:]))


def test_stretched_word_is_re_transcribed_and_split(vroot, monkeypatch):
    """'ejercicio' stretched over 4.7 s hid a second take: it is re-transcribed alone, the take it hid
    becomes its own phrase (a new segment for the digest), and the repair is cached."""
    import numpy as np
    from types import SimpleNamespace

    seg = tr.Segment(32.5, 42.0, "solo hice ejercicio tres veces", [
        tr.Word(35.6, 36.0, "solo"), tr.Word(36.0, 36.2, "hice"), tr.Word(36.2, 40.96, "ejercicio"),
        tr.Word(40.96, 41.5, "tres"), tr.Word(41.5, 42.0, "veces")])
    assert tr.stretched(seg.words[2]) and not tr.stretched(seg.words[3])
    calls = []

    def window(model, audio, a, b, p, language):
        calls.append((a, b))
        return [[tr.Word(36.2, 36.7, "ejercicio.", 0.9)],
                [tr.Word(36.76, 37.4, "Y", 0.8), tr.Word(37.4, 38.0, "lamentablemente", 0.9),
                 tr.Word(40.3, 40.96, "ejercicio", 0.9)]]

    monkeypatch.setattr(tr, "_window_words", window)
    monkeypatch.setattr(tr, "decode_audio", lambda info, s=0: np.zeros(16000 * 50, np.float32))
    monkeypatch.setattr(tr, "load_model", lambda *a: object())
    info = SimpleNamespace(hash="h1", name="x.mp4", path="x.mp4", audio=[1])
    p = tr.TranscribeParams(language="es", device="cpu")

    t = tr.Transcript("x.mp4", "h1", "es", "m", [seg])
    assert tr.repair_stretched(t, info, p) == 1 and calls == [(36.1, 41.06)]
    assert [s.text for s in t.segments] == ["solo hice ejercicio.", "Y lamentablemente ejercicio tres veces"]
    assert [w.seg_end for w in t.words][2] is True  # a phrase break after the first take
    # cached: applied again without running Whisper
    t2 = tr.Transcript("x.mp4", "h1", "es", "m", [tr.Segment(seg.start, seg.end, seg.text, list(seg.words))])
    assert tr.repair_stretched(t2, info, p, run=False) == 1 and len(calls) == 1


def test_stretched_filler_hallucination_and_missing_word(vroot, monkeypatch):
    import numpy as np
    from types import SimpleNamespace

    answers = {"y": [[tr.Word(1.2, 1.6, "Gracias.", 0.9)]],  # Whisper's hallucination on a filler
               "sé": [[tr.Word(5.6, 6.0, "Déjenlo", 0.8), tr.Word(6.0, 6.5, "aquí", 0.8)]]}  # 'sé' not in it
    words = [tr.Word(1.0, 2.2, "y"), tr.Word(4.0, 4.4, "No"), tr.Word(5.0, 8.7, "sé")]
    pending = iter(["y", "sé"])
    monkeypatch.setattr(tr, "_window_words", lambda *a: answers[next(pending)])
    monkeypatch.setattr(tr, "decode_audio", lambda info, s=0: np.zeros(16000 * 20, np.float32))
    monkeypatch.setattr(tr, "load_model", lambda *a: object())
    info = SimpleNamespace(hash="h2", name="x.mp4", path="x.mp4", audio=[1])
    t = tr.Transcript("x.mp4", "h2", "es", "m", [tr.Segment(1.0, 8.7, "y No sé", words)])
    assert tr.repair_stretched(t, info, tr.TranscribeParams(device="cpu")) == 1
    got = [(w.text, w.start, w.end) for w in t.words]
    assert got[0] == ("y", 1.0, 2.2)  # a hallucination: kept (snap_source_words puts it on its voice)
    assert got[2] == ("sé", 5.0, 5.45) and [g[0] for g in got[3:]] == ["Déjenlo", "aquí"]
