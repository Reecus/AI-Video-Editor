"""Local speech transcription with word timestamps (faster-whisper).

The original audio of each source is transcribed once and cached in
cache/transcribe/, keyed by the file's content hash, audio stream, model,
language and settings. Cuts never need a re-transcribe: words are re-timed
onto the timeline afterwards (vedit.subtitles).

Audio is decoded with FFmpeg (16 kHz mono float), not with faster-whisper's
own decoder, so the audio stream can be chosen and times line up with the
silence detection: word times are seconds from the first video frame.

GPU: CTranslate2 4.x needs the CUDA 12 cuBLAS + cuDNN 9 DLLs. They come from
the `nvidia-cublas-cu12` / `nvidia-cudnn-cu12` pip wheels (pip install -e .[gpu]),
which are added to the DLL search path here. device="auto" falls back to the
CPU (int8) if the GPU cannot be used.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from vedit import cache, project
from vedit.probe import MediaInfo
from vedit.tools import ToolError, find_exe

SAMPLE_RATE = 16000
TRANSCRIBE_VERSION = 1  # bump when the cached format or decoding changes
DEFAULT_MODEL = "large-v3-turbo"


@dataclass(frozen=True)
class TranscribeParams:
    model: str = DEFAULT_MODEL
    language: str | None = None  # None = detect
    device: str = "auto"  # auto | cuda | cpu
    compute_type: str | None = None  # default: int8_float16 on cuda, int8 on cpu
    beam_size: int = 5
    vad: bool = True  # skip non-speech with Silero VAD (fewer hallucinations)
    prompt: str | None = None  # vocabulary hints: names, brands, jargon
    audio_stream: int = 0

    def cache_key(self, file_hash: str) -> str:
        """Settings that change the result. Device / compute type do not (meaningfully)."""
        s = json.dumps([TRANSCRIBE_VERSION, self.beam_size, self.vad, self.prompt], ensure_ascii=False)
        tag = hashlib.sha1(s.encode()).hexdigest()[:8]
        model = self.model.replace("/", "_").replace("\\", "_")
        return f"{file_hash}_a{self.audio_stream}_{model}_{self.language or 'auto'}_{tag}"


@dataclass
class Word:
    start: float  # seconds from the source's first video frame
    end: float
    text: str  # without the leading space Whisper adds
    prob: float = 1.0
    seg_end: bool = False  # last word of a Whisper segment (a phrase break); not cached


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


@dataclass
class Transcript:
    source: str  # path of the transcribed file
    hash: str
    language: str
    model: str
    segments: list[Segment] = field(default_factory=list)
    language_prob: float = 1.0
    device: str = ""
    seconds: float = 0.0  # how long transcription took (0 when cached)
    cached: bool = False

    @property
    def words(self) -> list[Word]:
        out = []
        for s in self.segments:
            for i, w in enumerate(s.words):
                out.append(Word(w.start, w.end, w.text, w.prob, seg_end=i == len(s.words) - 1))
        # in time order: a fix can add words inside the span of a long Whisper segment
        out.sort(key=lambda w: (w.start, w.end))
        return out

    def to_dict(self) -> dict:
        d = asdict(self)
        for s in d["segments"]:
            s["words"] = [[w["start"], w["end"], w["text"], w["prob"]] for w in s["words"]]  # compact
        d.pop("cached")
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Transcript:
        d = dict(d)
        d.pop("_v", None)
        d.pop("params", None)
        segs = [
            Segment(s["start"], s["end"], s["text"], [Word(*w) for w in s["words"]])
            for s in d.pop("segments", [])
        ]
        return cls(segments=segs, **d)


# ---------------------------------------------------------------- fixes (job.transcript_fixes)


def _norm(text: str) -> str:
    return re.sub(r"[^\w%]+", "", text.lower())


def spread_words(text: str, start: float, end: float) -> list[Word]:
    """Words of `text` spread over [start, end] in proportion to their length (a fix has no real timing)."""
    toks = text.split()
    weights = [len(t) + 1 for t in toks]
    total = sum(weights) or 1
    out, t = [], start
    for tok, wgt in zip(toks, weights):
        d = (end - start) * wgt / total
        out.append(Word(round(t, 3), round(t + d * 0.9, 3), tok, 1.0))
        t += d
    return out


def _matches_source(fix_source: str | None, path: str) -> bool:
    if fix_source is None:
        return True
    p = Path(path)
    return fix_source.lower() in (p.name.lower(), p.stem.lower())


def apply_fixes(t: Transcript, fixes: list) -> list[str]:
    """Apply job transcript fixes to `t` in place (see job.TranscriptFix). Returns notes for the log."""
    notes = []
    for f in fixes:
        if not _matches_source(f.source, t.source):
            continue
        # flatten to (segment index, word); fixes rebuild the segments from this list
        flat = [(i, w) for i, s in enumerate(t.segments) for w in s.words]
        if getattr(f, "drop", False):
            a, b = f.at if f.at is not None else (float("-inf"), float("inf"))
            gone = [w.text for _, w in flat if a <= w.start < b]
            flat = [(i, w) for i, w in flat if not a <= w.start < b]
            where = f" {a:g}-{b:g}s" if f.at is not None else ""
            notes.append(f"{Path(t.source).name}{where}: dropped {len(gone)} word(s)"
                         + (f" ('{' '.join(gone)[:60]}')" if gone else ""))
        elif f.at is not None:
            a, b = f.at
            gone = [w.text for _, w in flat if a <= w.start < b]
            new_seg = len(t.segments)
            flat = [(i, w) for i, w in flat if not a <= w.start < b]
            flat += [(new_seg, w) for w in spread_words(f.text, a, b)]
            notes.append(f"{Path(t.source).name} {a:g}-{b:g}s: '{f.text}'"
                         + (f" (replaces '{' '.join(gone)}')" if gone else " (added)"))
        else:
            want = _norm(f.replace)
            joined, starts, ends = "", [], []
            for _, w in flat:
                starts.append(len(joined))
                joined += _norm(w.text)
                ends.append(len(joined))
            hits = 0
            pos = 0
            while want and (k := joined.find(want, pos)) >= 0:
                pos = k + 1
                if k not in starts or k + len(want) not in ends:
                    continue  # not on word boundaries
                i0, i1 = starts.index(k), ends.index(k + len(want))
                seg = flat[i0][0]
                new = [(seg, w) for w in spread_words(f.text, flat[i0][1].start, flat[i1][1].end)]
                flat = flat[:i0] + new + flat[i1 + 1:]
                hits += 1
                joined, starts, ends = "", [], []  # re-index after the change
                for _, w in flat:
                    starts.append(len(joined))
                    joined += _norm(w.text)
                    ends.append(len(joined))
                pos = 0 if not new else starts[i0] + len(_norm(f.text))
            if hits:
                notes.append(f"{Path(t.source).name}: '{f.replace}' -> '{f.text}'" + (f" ({hits}x)" if hits > 1 else ""))
            elif f.source is not None:
                notes.append(f"! {Path(t.source).name}: '{f.replace}' not found, fix not applied")
        groups: dict[int, list[Word]] = {}
        for i, w in flat:
            groups.setdefault(i, []).append(w)
        segs = []
        for _, ws in groups.items():
            ws.sort(key=lambda w: w.start)
            segs.append(Segment(ws[0].start, ws[-1].end, " ".join(w.text for w in ws), ws))
        t.segments = sorted(segs, key=lambda s: s.start)
    return notes


# ---------------------------------------------------------------- audio


def decode_audio(info: MediaInfo, audio_stream: int = 0):
    """Mono 16 kHz float32 numpy array; sample 0 = the source's first video frame."""
    import numpy as np

    if not info.audio:
        return np.zeros(0, dtype=np.float32)
    if audio_stream >= len(info.audio):
        raise ValueError(f"{info.name}: audio stream {audio_stream} requested, file has {len(info.audio)}")
    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-i", info.path, "-map", f"0:a:{audio_stream}", "-vn", "-sn", "-dn",
           # first sample at t=0 (pads if the audio starts late), same time base as silencedetect
           "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", str(SAMPLE_RATE),
           "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise ToolError(f"ffmpeg could not decode the audio of {info.name}:\n"
                        f"{r.stderr.decode('utf-8', 'replace')[-2000:]}")
    audio = np.frombuffer(r.stdout, dtype=np.float32)
    # silence.detect subtracts video_start the same way.
    skip = int(round(info.video_start * SAMPLE_RATE))
    if skip > 0:
        audio = audio[skip:]
    elif skip < 0:
        audio = np.concatenate([np.zeros(-skip, dtype=np.float32), audio])
    return audio


# ---------------------------------------------------------------- model


def _add_cuda_dlls() -> None:
    """Make the CUDA 12 DLLs from the nvidia-* pip wheels findable (Windows)."""
    if sys.platform != "win32" or getattr(_add_cuda_dlls, "done", False):
        return
    _add_cuda_dlls.done = True
    try:
        import nvidia  # namespace package from nvidia-cublas-cu12 / nvidia-cudnn-cu12
    except ImportError:
        return
    for base in nvidia.__path__:
        for sub in ("cublas", "cudnn", "cuda_nvrtc", "cuda_runtime"):
            d = Path(base) / sub / "bin"
            if d.is_dir():
                os.add_dll_directory(str(d))
                os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")


_MODELS: dict[tuple, object] = {}


def load_model(model: str, device: str, compute_type: str | None):
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise ToolError("faster-whisper is not installed: python -m pip install -e .[transcribe]") from e
    if device == "cuda":
        _add_cuda_dlls()
    compute_type = compute_type or ("int8_float16" if device == "cuda" else "int8")
    key = (model, device, compute_type)
    if key not in _MODELS:
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        _MODELS[key] = WhisperModel(model, device=device, compute_type=compute_type,
                                    cpu_threads=max(1, (os.cpu_count() or 4) - 2))
    return _MODELS[key]


def _cuda_available() -> bool:
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def _run_whisper(audio, p: TranscribeParams, device: str, on_progress=None) -> tuple[list[Segment], object]:
    fell_back = p.device == "auto" and device == "cpu"  # a GPU compute type would not fit the CPU
    model = load_model(p.model, device, None if fell_back else p.compute_type)
    total = len(audio) / SAMPLE_RATE
    segments_iter, info = model.transcribe(
        audio, language=p.language, beam_size=p.beam_size, word_timestamps=True,
        vad_filter=p.vad, vad_parameters={"min_silence_duration_ms": 500} if p.vad else None,
        initial_prompt=p.prompt, condition_on_previous_text=False,
    )
    out: list[Segment] = []
    for s in segments_iter:
        words = [Word(round(w.start, 3), round(w.end, 3), w.word.strip(), round(float(w.probability), 3))
                 for w in (s.words or []) if w.word.strip()]
        out.append(Segment(round(s.start, 3), round(s.end, 3), s.text.strip(), words))
        if on_progress and total:
            on_progress(min(1.0, s.end / total))
    return out, info


def transcribe(info: MediaInfo, p: TranscribeParams, use_cache: bool = True, on_progress=None) -> Transcript:
    """Transcript of one source (cached by content hash + settings)."""
    key = p.cache_key(info.hash)
    if use_cache and (hit := cache.load("transcribe", key)) and hit.get("_v") == TRANSCRIBE_VERSION:
        t = Transcript.from_dict(hit)
        t.source, t.cached = info.path, True
        repair_stretched(t, info, p, use_cache)
        return t

    if not info.audio:
        t = Transcript(info.path, info.hash, p.language or "", p.model)
    else:
        audio = decode_audio(info, p.audio_stream)
        started = time.time()
        device = p.device
        if device == "auto":
            device = "cuda" if _cuda_available() else "cpu"
        try:
            segs, winfo = _run_whisper(audio, p, device, on_progress)
        except RuntimeError as e:
            if p.device != "auto" or device != "cuda":
                raise ToolError(f"transcription failed on {device}: {e}") from e
            print(f"\n  ! GPU transcription failed ({e}); retrying on the CPU", flush=True)
            device = "cpu"
            segs, winfo = _run_whisper(audio, p, device, on_progress)
        t = Transcript(info.path, info.hash, winfo.language, p.model, segs,
                       language_prob=round(float(winfo.language_probability), 3),
                       device=device, seconds=round(time.time() - started, 1))
    cache.save("transcribe", key, {"_v": TRANSCRIBE_VERSION, "params": asdict(p), **t.to_dict()})
    if info.audio:
        repair_stretched(t, info, p, use_cache, device=t.device or None)  # the cache keeps Whisper's own result
    return t


REPAIR_VERSION = 4
# What Whisper writes for a window with no clear words in it (a filler, a breath): never speech.
_HALLUCINATIONS = {_norm(x) for x in (
    "Gracias.", "Gracias por ver.", "Gracias por ver el video.", "Gracias por ver el vídeo.", "¿Cómo?",
    "Subtítulos realizados por la comunidad de Amara.org", "Suscríbete", "Música", "Thank you.")}


def stretched(w: Word) -> bool:
    """A word far longer than its letters: Whisper stretched it over a filler ('yyy', 'eeeh') or over
    a repeated take it left out (it skips repeated phrases; user's dia_94_5: 'ejercicio' 4.7 s hid a
    whole second take of the sentence)."""
    letters = sum(c.isalnum() for c in w.text)
    return w.end - w.start > 0.12 * letters + 0.8


def _window_words(model, audio, a: float, b: float, p: TranscribeParams, language: str) -> list[list[Word]]:
    seg_iter, _ = model.transcribe(
        audio[int(a * SAMPLE_RATE):int(b * SAMPLE_RATE)], language=language or p.language,
        beam_size=p.beam_size, word_timestamps=True, vad_filter=False, initial_prompt=p.prompt,
        condition_on_previous_text=False)
    out = []
    for s in seg_iter:
        ws = [Word(round(a + w.start, 3), round(a + w.end, 3), w.word.strip(), round(float(w.probability), 3))
              for w in (s.words or []) if w.word.strip()]
        if ws:
            out.append(ws)
    return out


def repair_stretched(t: Transcript, info: MediaInfo, p: TranscribeParams, use_cache: bool = True,
                     run: bool = True, device: str | None = None) -> int:
    """Re-transcribe each stretched word alone (a few seconds of audio, cached in cache/transcribe_repair/)
    and put the result in its place: the words Whisper left out (a repeated take: its own phrase, so the
    digest gives it its own segment and flags the retake) or the same word with its real timing (the
    filler around it becomes a gap: job silence.word_gap cuts it). `run=False`: cached repairs only.
    Returns how many words were replaced."""
    if not t.segments:
        return 0
    key = f"{p.cache_key(info.hash)}_r{REPAIR_VERSION}"
    hit = cache.load("transcribe_repair", key) if use_cache else None
    if hit is not None:
        fixes = hit["fixes"]
    else:
        targets = [w for s in t.segments for w in s.words if stretched(w)]
        fixes = []
        if targets:
            if not run:
                return 0
            audio = decode_audio(info, p.audio_stream)
            dev = device or p.device
            if dev == "auto":
                dev = "cuda" if _cuda_available() else "cpu"
            model = load_model(p.model, dev, None if dev == "cpu" else p.compute_type)
            for w in targets:
                a, b = max(0.0, w.start - 0.1), w.end + 0.1
                groups = _window_words(model, audio, a, b, p, t.language)
                groups = [[x for x in g if a - 0.05 <= x.start <= b] for g in groups]
                groups = [g for g in groups if g]
                ws = [x for g in groups for x in g]
                letters = sum(c.isalnum() for c in w.text)
                short = Word(w.start, round(min(w.end, w.start + 0.1 * letters + 0.25), 3), w.text, w.prob)
                if (not ws or sum(x.prob for x in ws) / len(ws) < 0.45
                        or _norm(" ".join(x.text for x in ws)) in _HALLUCINATIONS):
                    # only a filler / pause around the word: keep it; vedit.subtitles.snap_source_words
                    # puts it on its voice (which can be at either end of the span) at its own length
                    continue
                if _norm(w.text) not in {_norm(x.text) for x in ws} or (ws[0].start - w.start > 0.3 and len(ws) >= 3):
                    # the word itself is before what Whisper had left out (a take it skipped): keep the
                    # word, then the rest as its own phrase
                    short.end = round(min(short.end, ws[0].start), 3)
                    if short.end > short.start:
                        groups = [[short]] + groups
                fixes.append({"word": [w.start, w.end, w.text],
                              "groups": [[[x.start, x.end, x.text, x.prob] for x in g] for g in groups]})
        cache.save("transcribe_repair", key, {"_v": REPAIR_VERSION, "file": info.name, "fixes": fixes})
    done = 0
    for f in fixes:
        s0, e0, text = f["word"]
        for si, s in enumerate(t.segments):
            i = next((k for k, w in enumerate(s.words) if (w.start, w.end, w.text) == (s0, e0, text)), None)
            if i is None:
                continue
            groups = [[Word(*x) for x in g] for g in f["groups"]]
            groups[0] = s.words[:i] + groups[0]
            groups[-1] = groups[-1] + s.words[i + 1:]
            t.segments[si:si + 1] = [Segment(g[0].start, g[-1].end, " ".join(w.text for w in g), g) for g in groups]
            done += 1
            break
    return done


def cached(info: MediaInfo, p: TranscribeParams) -> Transcript | None:
    """A transcript from the cache only, never running Whisper.

    Exact settings first; otherwise the newest transcript of the same file and
    audio stream (e.g. made with another model or an explicit language).
    """
    folder = project.project_dir("cache") / "transcribe"
    exact = folder / f"{p.cache_key(info.hash)}.json"
    candidates = [exact] if exact.exists() else []
    candidates += sorted(folder.glob(f"{info.hash}_a{p.audio_stream}_*.json"),
                         key=lambda f: f.stat().st_mtime, reverse=True)
    for f in candidates:
        hit = cache.load("transcribe", f.stem)
        if hit and hit.get("_v") == TRANSCRIBE_VERSION:
            t = Transcript.from_dict(hit)
            t.source, t.cached = info.path, True
            params = TranscribeParams(**{**asdict(p), **{k: v for k, v in (hit.get("params") or {}).items()
                                                        if k in asdict(p)}})
            repair_stretched(t, info, params, run=False)  # cached repairs only: never runs Whisper
            return t
    return None


# ---------------------------------------------------------------- source-time files


def srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def source_srt(t: Transcript) -> str:
    """Segment-level SRT in source time (for reading / searching the raw take)."""
    blocks = [f"{i}\n{srt_time(s.start)} --> {srt_time(s.end)}\n{s.text}\n"
              for i, s in enumerate((s for s in t.segments if s.text), 1)]
    return "\n".join(blocks)
