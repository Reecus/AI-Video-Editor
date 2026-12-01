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
