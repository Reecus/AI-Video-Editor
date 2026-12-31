"""Command line: python -m vedit <command> ...

  probe   PATH... | JOB.yaml       show media properties (never modifies media)
  copies  JOB.yaml | PATH...       DNxHR edit copies / proxies -> cache/edit_copies/
  silence JOB.yaml | PATH...       cut silences -> FCPXML timeline in output/<name>/
  transcribe JOB.yaml | PATH...    local Whisper transcripts (cached) -> transcripts/
  subtitles  JOB.yaml | PATH...    silence cut + SRT + styled caption layer (V2) -> output/<name>/
  zooms      JOB.yaml | PATH...    silence cut + rule-based zooms (punch-ins, emphasis, slow push) -> output/<name>/
  music      JOB.yaml | PATH...    silence cut + cuts moved onto the music's beats + music on A2 -> output/<name>/
  beats      MUSIC...              tempo and beat grid of music files (cached)
  digest     JOB.yaml | PATH...    transcript segments with IDs for the LLM plan -> edit_plans/<name>/
  plan       PLAN.json             check a plan and show it for review (--revise FILE: apply a change request)
  build      PLAN.json             the plan's timeline + beat sync, zooms, music, subtitles -> output/<name>/
  preview    TIMELINE.json         low-res MP4 of a written timeline, to check it before Resolve
  report     TIMELINE.json         (re)write the Markdown edit report of a timeline

Every timeline is written as .fcpxml + .json (settings, clip layout) + _report.md.

PATH can be a file, a folder (its media files, natural order) or a glob
pattern such as "D:/Footage/**/*.mp4". Media can live on any drive.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from pathlib import Path

from vedit import __version__, captions, copies, media, project
from vedit import subtitles as subs
from vedit import transcribe as tr
from vedit import zooms as zm
from vedit import beats as bt
from vedit import music as mu
from vedit import job as jobmod
from vedit import digest as dg
from vedit import plan as pl
from vedit import reframe as rf
from vedit import preview as pv
from vedit import report as rp
from vedit import silence as sil
from vedit.exporters import fcpxml
from vedit.probe import MediaInfo, probe
from vedit.timecode import fmt_hms, fps_label, frames_to_tc, parse_fps
from vedit.timeline import Clip, Timeline, Title, from_keep_ranges, timeline_from_dict, timeline_to_dict
from vedit.tools import ToolError


def _is_job(paths: list[str]) -> bool:
    return len(paths) == 1 and Path(paths[0]).suffix.lower() in {".yaml", ".yml"}


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _describe(m: MediaInfo) -> str:
    if m.kind == "video":
        a = f"{len(m.audio)}a" if m.audio else "no audio"
        bits = [fmt_hms(m.duration), f"{m.width}x{m.height}", f"{fps_label(m.frame_rate)} fps",
                f"{m.frames} fr", m.vcodec or "?", a]
        if m.rotation:
            bits.append(f"rot {m.rotation}")
        if m.timecode:
            bits.append(f"TC {m.timecode}")
    elif m.kind == "image":
        bits = [f"{m.width}x{m.height}", m.vcodec or "?"]
    else:
        a = m.audio[0]
        bits = [fmt_hms(m.duration), a.codec, f"{a.channels}ch", f"{a.sample_rate} Hz"]
    return "  ".join(bits) + f"  {_size(m.size)}"


def _print_media(title: str, infos: list[MediaInfo]) -> None:
    print(f"\n{title} ({len(infos)})")
    for m in infos:
        print(f"  {m.name}")
        print(f"      {m.path}")
        print(f"      {_describe(m)}")
        for w in m.warnings():
            print(f"      ! {w}")


# ---------------------------------------------------------------- probe


def cmd_probe(args: argparse.Namespace) -> int:
    groups: dict[str, list[Path]] = {}
    if _is_job(args.paths):
        job_path = Path(args.paths[0])
        rj = jobmod.resolve(jobmod.load_job(job_path), job_path)
        groups["sources"] = rj.sources
        groups.update({f"assets.{k}": v for k, v in rj.assets.items()})
    else:
        files, roots = media.collect(args.paths, args.kind, Path.cwd())
        project.register_media_roots(roots)
        groups["media"] = files

    result = {}
    for title, files in groups.items():
        infos = [probe(f, use_cache=not args.no_cache) for f in files]
        result[title] = infos
        if not args.json:
            _print_media(title, infos)
    if args.json:
        print(json.dumps({k: [asdict(i) for i in v] for k, v in result.items()}, indent=2, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- silence


def _job_from_args(args: argparse.Namespace) -> tuple[jobmod.Job, Path | None]:
    if _is_job(args.paths):
        job_path = Path(args.paths[0])
        job = jobmod.load_job(job_path)
        if getattr(args, "format", None):
            job.format = args.format
        if getattr(args, "name", None):
            job.name = args.name
    else:
        job_path = None
        job = jobmod.Job(
            sources=[str(media.expand(p, Path.cwd())) for p in args.paths],
            format=getattr(args, "format", None) or "landscape",
            name=getattr(args, "name", None),
        )
    if getattr(args, "fps", None):
        job.fps = args.fps
    if getattr(args, "pace", None):
        job.style.pace = args.pace
    if getattr(args, "link", None):
        job.edit_copies.link = args.link
    if getattr(args, "profile", None):
        job.edit_copies.profile = args.profile
    for key in ("threshold_db", "min_silence", "padding", "min_clip", "audio_stream"):
        if (v := getattr(args, key, None)) is not None:
            setattr(job.silence, key, v)
    return job, job_path


@dataclass
class Cut:
    """A silence cut: the job, its sources and the V1 timeline (shared by silence and subtitles)."""
    job: jobmod.Job
    job_path: Path | None
    rj: jobmod.ResolvedJob
    params: sil.SilenceParams
    fps: Fraction
    size: tuple[int, int]
    infos: list[MediaInfo]
    linked: list[MediaInfo]
    tl: Timeline
    report_sources: list[dict]
    # Plan builds only: held last frame + titles, added after beat sync and zooms (see _add_ending)
    ending: dict | None = None
    # Plan builds only: timeline frames where the next playlist track starts (plan music_changes)
    music_changes: list[int] | None = None
    # Plan builds only: the workout timer (plan `timer`): anchors (V1 clip name, frames into it) + exercise spans
    timer: dict | None = None


def _silence_cut(args: argparse.Namespace) -> Cut:
    job, job_path = _job_from_args(args)
    rj = jobmod.resolve(job, job_path)
    s = job.silence
    params = sil.SilenceParams.from_preset(
        job.style.pace, threshold_db=s.threshold_db, min_silence=s.min_silence,
        padding=s.padding, min_clip=s.min_clip, audio_stream=s.audio_stream,
    )

    infos = [probe(f, use_cache=not args.no_cache) for f in rj.sources]
    fps = parse_fps(job.fps) if job.fps else infos[0].frame_rate
    size = job.size
    print(f"job {rj.name}: {len(infos)} source(s) -> {size[0]}x{size[1]} @ {fps_label(fps)} fps")
    print(f"silence: below {params.threshold_db:g} dB for {params.min_silence:g}s+, "
          f"padding {params.padding:g}s, min clip {params.min_clip:g}s (pace {job.style.pace})")

    linked = _linked_media(infos, job.edit_copies)
    pieces, report_sources = [], []
    total_in = total_out = 0.0
    for m, link in zip(infos, linked):
        for w in m.warnings():
            print(f"  ! {m.name}: {w}")
        if m.frame_rate != fps:
            print(f"  ! {m.name}: {fps_label(m.frame_rate)} fps differs from the timeline ({fps_label(fps)} fps)")
        print(f"  analysing {m.name} ...", flush=True)
        silences = sil.detect(m, params, use_cache=not args.no_cache)
        if not m.audio:
            print(f"  ! {m.name}: no audio, kept whole")
        keeps = sil.keep_ranges(silences, m.frames, m.frame_rate, params)
        pieces.append((link, keeps))
        kept = sum(b - a for a, b in keeps) / float(m.frame_rate)
        total_in += m.duration
        total_out += kept
        removed = 100 * (1 - kept / m.duration) if m.duration else 0
        print(f"    {fmt_hms(m.duration)} -> {fmt_hms(kept)}  ({removed:.0f}% removed, {len(keeps)} pieces)")
        report_sources.append({
            "path": m.path, "hash": m.hash, "fps": m.fps, "frames": m.frames, "linked": link.path,
            "silences_s": [[round(a, 3), round(b, 3)] for a, b in silences],
            "keep_frames": keeps,
        })

    tl = from_keep_ranges(rj.name, pieces, fps, size)
    print(f"total: {fmt_hms(total_in)} -> {fmt_hms(total_out)} on the timeline, {len(tl.clips)} clips")
    return Cut(job, job_path, rj, params, fps, size, infos, linked, tl, report_sources)


def _report_head(cut: Cut) -> dict:
    return {
        "vedit": __version__,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "job_file": str(cut.job_path.resolve()) if cut.job_path else None,
        "job": cut.job.model_dump(),
        "params": asdict(cut.params),
        "command": "python -m vedit " + " ".join(_quote_arg(a) for a in sys.argv[1:]),
        "timeline": {"fps": f"{cut.fps.numerator}/{cut.fps.denominator}", "size": list(cut.size),
                     "frames": cut.tl.duration, "clips": len(cut.tl.clips)},
        "sources": cut.report_sources,
    }


def _quote_arg(a: str) -> str:
    return f'"{a}"' if (not a or any(ch in a for ch in " \t'")) else a


def _save_timeline(cut: Cut, xml_path: Path, text: str, report: dict) -> Path:
    """Write <timeline>.fcpxml, .json (report + final clip layout, for `vedit preview`) and _report.md."""
    report["layout"] = timeline_to_dict(cut.tl)
    js = xml_path.with_suffix(".json")
    project.write_new(xml_path, text)
    project.write_new(js, json.dumps(report, indent=1, ensure_ascii=False))
    project.write_new(rp.outputs_for(js)["report"], rp.to_markdown(report, js))
    return js


def cmd_silence(args: argparse.Namespace) -> int:
    cut = _silence_cut(args)
    rj, tl = cut.rj, cut.tl
    reframed = _reframe(cut, args)
    text = fcpxml.export(tl)

    if args.dry_run:
        print("dry run: nothing written")
        return 0

    out_dir = project.project_dir("output") / rj.name
    xml_path, version = project.next_version(out_dir, f"{rj.name}_silence", ".fcpxml")
    report = _report_head(cut)
    report["reframe"] = reframed
    js = _save_timeline(cut, xml_path, text, report)
    print(f"\nwrote {xml_path}")
    print(f"      {js.name} (settings + cut list), {rp.outputs_for(js)['report'].name}")
    print("Resolve: File > Import > Timeline..., keep 'Use sizing information' on, 'Use color information' off.")
    return 0


def _linked_media(infos: list[MediaInfo], ec) -> list[MediaInfo]:
    """The media the timeline points at: the originals, or their verified edit copies."""
    if ec.link == "original":
        return infos
    found, missing = [], []
    for m in infos:
        c = copies.find_copy(m, ec.profile)
        if c is None:
            missing.append(m.name)
        else:
            found.append(probe(c))
    if missing:
        raise ValueError(
            f"no '{ec.profile}' edit copies for: {', '.join(missing)}. "
            f"Make them first: python -m vedit copies <same job/paths> --profile {ec.profile}"
        )
    print(f"timeline links '{ec.profile}' copies in {copies.copies_dir(ec.profile)}")
    return found


def _confirm(question: str) -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        return False
    try:
        return input(f"{question} [y/N] ").strip().lower() in {"y", "yes", "s", "si", "sí"}
    except EOFError:  # a pipe that claims to be a terminal
        print()
        return False


def cmd_copies(args: argparse.Namespace) -> int:
    if _is_job(args.paths):
        job_path = Path(args.paths[0])
        rj = jobmod.resolve(jobmod.load_job(job_path), job_path)
        files = rj.sources + (rj.assets.get("broll", []) if not args.sources_only else [])
        profile = args.profile or rj.job.edit_copies.profile
    else:
        files, roots = media.collect(args.paths, "video", Path.cwd())
        project.register_media_roots(roots)
        profile = args.profile or "proxy"

    plans = [copies.plan(probe(f), profile) for f in files]
    todo = [p for p in plans if not p.exists]
    print(f"edit copies, profile '{profile}' -> {copies.copies_dir(profile)}")
    for p in plans:
        status = "exists" if p.exists else f"~{_size(p.est_bytes)}"
        print(f"  {p.source.name:<40} {copies.describe(p)}  {status}")
        if p.source.vfr:
            print("      ! variable frame rate source: the copy will be constant frame rate")
    if not todo:
        print("all copies exist, nothing to do")
        return 0

    need = sum(p.est_bytes for p in todo)
    free = copies.free_bytes(copies.copies_dir(profile))
    print(f"to encode: {len(todo)} file(s), ~{_size(need)} (estimate); free on disk: {_size(free)}")
    if need * 1.2 > free:
        print("error: not enough free disk space (estimate + 20% margin)", file=sys.stderr)
        return 1
    if args.dry_run:
        print("dry run: nothing encoded")
        return 0
    if not args.yes and not _confirm("Encode now?"):
        print("not encoded (confirm interactively, or pass --yes)")
        return 1

    failed: list[str] = []
    for i, p in enumerate(todo, 1):
        label = f"[{i}/{len(todo)}] {p.source.name}"
        started = time.time()

        def progress(x, label=label):
            print(f"\r  {label}  {x * 100:5.1f}%", end="", flush=True)

        try:
            info = copies.make_copy(p, on_progress=progress)
        except ToolError as e:  # one bad file does not stop a long batch
            failed.append(p.source.name)
            print(f"\r  {label}  FAILED: {str(e).splitlines()[0]}")
            continue
        took = time.time() - started
        print(f"\r  {label}  done in {took:.0f}s ({p.source.duration / max(took, 0.01):.1f}x realtime), "
              f"{_size(info.size)}  -> {Path(info.path).name}")
    print("\nResolve: keep the originals on the timeline and attach these proxies (Media Pool > Proxy Media > Relink Proxy Media) from this folder,")
    print("or export a timeline that points at the copies: vedit silence ... --link copies")
    if failed:
        print(f"\n{len(failed)} copy(ies) failed: {', '.join(failed)} (the others are done; run again to retry)")
        return 1
    return 0


# ---------------------------------------------------------------- transcribe


def _transcribe_params(job: jobmod.Job, args: argparse.Namespace) -> tr.TranscribeParams:
    t = job.transcribe
    lang = getattr(args, "language", None) or job.language
    return tr.TranscribeParams(
        model=getattr(args, "model", None) or t.model,
        language=None if lang in (None, "", "auto") else lang,
        device=getattr(args, "device", None) or t.device,
        compute_type=t.compute_type,
        beam_size=t.beam_size,
        vad=t.vad,
        prompt=t.prompt,
        audio_stream=t.audio_stream if t.audio_stream is not None else job.silence.audio_stream,
    )


def _transcribe_all(infos: list[MediaInfo], p: tr.TranscribeParams, use_cache: bool,
                    write_files: bool) -> dict[str, tr.Transcript]:
    """Transcribe each source (cached); also keep readable copies in transcripts/."""
    print(f"transcribe: model {p.model}, language {p.language or 'auto-detect'}, device {p.device}"
          + (f", audio stream {p.audio_stream}" if p.audio_stream else ""))
    out: dict[str, tr.Transcript] = {}
    for m in infos:
        if m.path in out:
            continue
        label = f"  {m.name}"

        def progress(x, label=label):
            print(f"\r{label}  {x * 100:5.1f}%", end="", flush=True)

        print(f"{label}  ...", end="", flush=True)
        t = tr.transcribe(m, p, use_cache=use_cache, on_progress=progress)
        out[m.path] = t
        n = len(t.words)
        if t.cached:
            how = "cached"
        else:
            how = f"{t.seconds:.0f}s on {t.device}, {m.duration / max(t.seconds, 0.01):.0f}x realtime"
        print(f"\r{label}  {n} words, language {t.language or '?'}  ({how})        ")
        if not n and m.audio:
            print("      ! no speech found")
        if write_files and n:
            stem = f"{Path(m.path).stem}_{m.hash[:8]}_{Path(p.model).name}"
            folder = project.project_dir("transcripts")
            js, srt = folder / f"{stem}.json", folder / f"{stem}.srt"
            if not js.exists():
                project.write_new(js, json.dumps(t.to_dict(), indent=1, ensure_ascii=False))
            if not srt.exists():
                project.write_new(srt, tr.source_srt(t))
    return out


def _fix_transcripts(transcripts: dict[str, tr.Transcript], job: jobmod.Job) -> None:
    """Apply the job's transcript_fixes and move word starts onto the voice (in memory; the cache
    keeps Whisper's own result)."""
    _snap_transcripts(transcripts, job)
    if not job.transcript_fixes:
        return
    notes = []
    for t in transcripts.values():
        notes += tr.apply_fixes(t, job.transcript_fixes)
    known = {Path(t.source).name.lower() for t in transcripts.values()} | {Path(t.source).stem.lower() for t in transcripts.values()}
    for f in job.transcript_fixes:
        if f.source and f.source.lower() not in known:
            notes.append(f"! transcript fix for '{f.source}': no such source")
    print(f"transcript fixes ({len(job.transcript_fixes)} in the job):")
    for n in notes:
        print(f"  {n}")


def _snap_transcripts(transcripts: dict[str, tr.Transcript], job: jobmod.Job) -> None:
    """Word starts on the voice (vedit.subtitles.snap_source_words): Whisper often starts the first word
    after a pause inside the pause; the silence cut then puts the pause (and a filler in it) back
    around the word, and its subtitle shows up early (user, 2026-12-20). Uses the cached loudness."""
    moved = 0
    for t in transcripts.values():
        ws = [w for s in t.segments for w in s.words]
        if not ws:
            continue
        info = probe(t.source)
        if info.audio:
            moved += subs.snap_source_words(ws, zm.loudness(info, job.silence.audio_stream))
    if moved:
        print(f"words: {moved} start(s) moved onto the voice (Whisper had put them in the pause before)")


def cmd_transcribe(args: argparse.Namespace) -> int:
    if _is_job(args.paths):
        job_path = Path(args.paths[0])
        job = jobmod.load_job(job_path)
        files = jobmod.resolve(job, job_path).sources
    else:
        files, roots = media.collect(args.paths, "any", Path.cwd())
        project.register_media_roots(roots)
        job = jobmod.Job(sources=[str(f) for f in files])
    p = _transcribe_params(job, args)
    infos = [probe(f, use_cache=not args.no_cache) for f in files]
    if no_audio := [m.name for m in infos if not m.audio]:
        print(f"  ! no audio, skipped: {', '.join(no_audio)}")
    found = _transcribe_all([m for m in infos if m.audio], p, use_cache=not args.no_cache, write_files=True)
    if found:
        print(f"\nreadable copies (source time): {project.project_dir('transcripts')}")
    if args.show:
        for t in found.values():
            print(f"\n{Path(t.source).name}")
            for s in t.segments:
                print(f"  [{fmt_hms(s.start)} - {fmt_hms(s.end)}] {s.text}")
    return 0


# ---------------------------------------------------------------- subtitles


def cmd_subtitles(args: argparse.Namespace) -> int:
    cut = _silence_cut(args)
    job, tl, fps, size = cut.job, cut.tl, cut.fps, cut.size
    tparams = _transcribe_params(job, args)
    print()
    transcripts = _transcribe_all(cut.infos, tparams, use_cache=not args.no_cache, write_files=not args.dry_run)
    _fix_transcripts(transcripts, job)

    # Words follow the V1 clips (which may point at edit copies) back to the original's transcript.
    words_by_source = {link.path: transcripts[m.path].words for m, link in zip(cut.infos, cut.linked)}
    words, dropped, arranged = _arrange(cut, args, words_by_source)
    extra = {"transcribe": {"params": asdict(tparams), "sources": [
        {"path": t.source, "language": t.language, "words": len(t.words), "device": t.device or None,
         "cache_key": tparams.cache_key(t.hash)} for t in transcripts.values()]}}
    return _write_timeline(cut, args, words, dropped, arranged, "subs", extra)


def _write_timeline(cut: Cut, args: argparse.Namespace, words: list | None, dropped: list, arranged: dict,
                    kind: str, extra: dict) -> int:
    """SRT + optional caption layer (when there are words) + FCPXML + JSON report -> output/<name>/."""
    job, tl, fps, size = cut.job, cut.tl, cut.fps, cut.size
    words = words or []
    if args.max_words:
        job.captions.max_words = args.max_words
    preset = args.captions or job.style.captions
    # The look sets the subtitle timing and words per cue for the SRT too, even when the caption
    # layer is off (--captions off): the job's preset, or the one asked for.
    look_name = preset if preset != "off" else job.style.captions
    overrides = job.captions.model_dump(exclude={"srt_max_chars"}, exclude_none=True)
    look = captions.CaptionStyle.from_preset(look_name, **overrides) if look_name != "off" else None
    max_words = job.captions.max_words or (1 if look and look.max_words == 1 else None)
    if words:
        # subtitles start with the voice, not inside the pause before it (user, 2026-12-20)
        envs = {}
        for m, link in zip(cut.infos, cut.linked):
            if m.audio and link.path not in envs:
                envs[link.path] = zm.loudness(m, job.silence.audio_stream, use_cache=not args.no_cache)
        words, moved = subs.snap_onsets(words, envs, fps)
        if moved:
            print(f"\nsubtitles: {moved} word start(s) moved onto the voice (Whisper put them in the pause before)")
    if look and (look.delay or look.max_word):
        words = subs.adjust_timing(words, fps, look.delay, look.max_word, tl.duration)
    hidden, title_spans = 0, []
    if tl.titles and not job.style.subtitles_under_titles:
        # a title on screen already says it: no subtitle under it (user, 2026-12-08)
        title_spans = [(t.rec_in, t.rec_in + t.duration) for t in tl.titles]
        kept = subs.outside(words, title_spans)
        hidden, words = len(words) - len(kept), kept
    srt_chars = job.captions.srt_max_chars or subs.SRT_MAX_CHARS[job.format]
    if look and not job.captions.srt_max_chars:
        # the SRT gets the caption look's boxes: measured in pixels with its font, so what fits in the
        # final caption layer is what the SRT (and the preview) shows (user, 2026-12-20)
        srt_look = captions.CaptionStyle.from_preset(
            look_name, **{**overrides, **({"max_words": max_words} if max_words else {})})
        srt_layout, srt_rules = captions.Renderer(srt_look, *size).layout, srt_look.cue_rules()
    else:
        srt_layout = subs.char_layout(srt_chars, 2)
        srt_rules = (subs.CueRules(max_words=max_words, pause_break=look.pause_break if look and max_words > 1 else None)
                     if max_words else subs.SRT_RULES)
    srt_cues = subs.clear_of(subs.build_cues(words, fps, srt_layout, srt_rules, tl.duration), title_spans)
    if not job.style.subtitles:
        srt_cues = []  # the job asks for no subtitles at all

    renderer = None
    ov_cues: list[subs.Cue] = []
    if preset != "off" and words:
        if max_words:
            overrides["max_words"] = max_words
        if max_words == 1:  # one word per cue: a highlight would just colour every word
            overrides.setdefault("highlight", "none")
        style = captions.CaptionStyle.from_preset(preset, **overrides)
        renderer = captions.Renderer(style, *size)
        ov_cues = subs.clear_of(subs.build_cues(words, fps, renderer.layout, style.cue_rules(), tl.duration),
                                title_spans)

    low = [w for w in words if w.prob < 0.5]
    if hidden:
        print(f"\nsubtitles: {hidden} word(s) under titles left unsubtitled (style.subtitles_under_titles: false)")
    print(f"\nsubtitles: {len(words)} words on the timeline -> {len(srt_cues)} SRT cues"
          + (f", {len(ov_cues)} caption-layer cues (preset {preset})" if renderer else ", caption layer off"))
    if low:
        print(f"  {len(low)} low-confidence word(s), e.g. "
              + ", ".join(f"'{w.text}' @ {fmt_hms(w.start / float(fps))}" for w in low[:5]))
    if dropped:
        print(f"  ! {len(dropped)} word(s) fall in removed material (check the silence settings):")
        for d in dropped[:8]:
            print(f"      {Path(d.source).name} {fmt_hms(d.src_start)}  '{d.text}'")
        if len(dropped) > 8:
            print(f"      ... and {len(dropped) - 8} more (see the report)")
    if not job.style.subtitles:
        print("  no SRT: the job has style.subtitles off")
    elif not words:
        print("  ! no words to subtitle" if kind == "subs" else "  no transcript: no subtitles")

    if srt_cues:
        first = srt_cues[0].start
        drop_tc = frames_to_tc(first, fps, start_hours=1)
        tl.markers.append((first, "SRT: drop subtitles here (first cue)"))
        print(f"  SRT first cue at {fmt_hms(first / float(fps))} -> in Resolve drop the subtitle clip at "
              f"{drop_tc} (timeline starting at 01:00:00:00; marker on the timeline)")

    timer = _timer_runs(cut)

    if args.dry_run:
        for c in srt_cues[:6]:
            print(f"  {fmt_hms(c.start / float(fps))}  {c.text.replace(chr(10), ' / ')}")
        for t in (t for t in tl.titles if t.behind):
            print(f"title behind him: \"{t.name or t.text}\": the pass under it and his cut-out are made by the "
                  "build (minutes on the CPU the first time)")
        print("dry run: nothing written")
        return 0

    out_dir = project.project_dir("output") / cut.rj.name
    xml_path, _ = project.next_version(out_dir, f"{cut.rj.name}_{kind}", ".fcpxml")
    base = xml_path.with_suffix("")
    srt_path = base.with_suffix(".srt")
    mov_path = base.with_name(base.name + "_captions.mov")

    overlay = None
    if renderer and ov_cues:
        est = captions.estimate_bytes(size[0], size[1], tl.duration, fps)
        print(f"\ncaption layer: {size[0]}x{size[1]} ProRes 4444, {fmt_hms(tl.duration / float(fps))}, "
              f"~{_size(est)} (estimate) -> {mov_path.name}")
        if args.yes or _confirm("Render the caption layer now?"):
            started = time.time()
            captions.render_overlay(renderer, ov_cues, tl.duration, fps, mov_path, on_progress=lambda x: print(
                f"\r  rendering  {x * 100:5.1f}%", end="", flush=True))
            overlay = probe(mov_path, use_cache=False)
            print(f"\r  rendered in {time.time() - started:.0f}s, {_size(overlay.size)}          ")
            top = max((int(t[1:]) for t in tl.tracks if t[0] == "V"), default=1)
            cap_track = f"V{top + 1}"  # above b-roll
            tl.clips.append(Clip(overlay, cap_track, 0, tl.duration, name="captions"))
        else:
            print("  caption layer NOT rendered (confirm interactively, or pass --yes); writing SRT + cut only")

    behind_report = _behind_layers(cut, args, base) if any(t.behind for t in tl.titles) else None
    timer_report = _timer_layer(cut, args, timer, base) if timer else None
    drop_report = _dropin_files(tl, base)

    text = fcpxml.export(tl)
    report = _report_head(cut)
    report.update(extra)
    report["captions"] = {"preset": preset, "look": look_name,
                          "style": asdict(renderer.style) if renderer else (asdict(look) if look else None),
                          "overlay": overlay.path if overlay else None, "srt_max_chars": srt_chars}
    report["timer"] = timer_report
    report["drop_in"] = drop_report
    report["behind"] = behind_report
    report["srt_drop_at"] = {"frame": srt_cues[0].start, "timecode": frames_to_tc(srt_cues[0].start, fps, 1)} if srt_cues else None
    report["cues"] = [{"start": c.start, "end": c.end, "text": c.text} for c in srt_cues]
    report["low_confidence"] = [{"frame": w.start, "text": w.text, "prob": w.prob} for w in low]
    report["dropped_words"] = [asdict(d) for d in dropped]
    report.update(arranged)
    if srt_cues:
        project.write_new(srt_path, subs.to_srt(srt_cues, fps))
    js = _save_timeline(cut, xml_path, text, report)
    print(f"\nwrote {xml_path}")
    mus = arranged.get("music") or {}
    credits = _write_credits(out_dir, [x["file"] for x in mus["playlist"]] if mus.get("playlist") else mus.get("file"))
    if credits:
        print(f"      {credits.name} (music credits for the video description)")
    if srt_cues:
        print(f"      {srt_path.name} (editable subtitles, timeline time)")
    if overlay:
        print(f"      {mov_path.name} (styled captions, on {cap_track})")
    print(f"      {js.name} (settings, cues, dropped words"
          + (", the plan)" if kind == "edit" else ")") + f", {rp.outputs_for(js)['report'].name}")
    print("Resolve: File > Import > Timeline... (sizing on, color off)"
          + (", then File > Import > Subtitle... the .srt" if srt_cues else ""))
    if srt_cues:
        print(f"         drag the subtitle clip so it STARTS at {frames_to_tc(srt_cues[0].start, fps, 1)} "
              "(snap to the 'SRT' marker / playhead), not at the timeline start")
    if getattr(args, "preview", False):
        return _preview(js, args.yes)
    return 0


def _behind_layers(cut: Cut, args: argparse.Namespace, base: Path) -> list[dict]:
    """Titles he passes under (plan titles[].behind, vedit.behind): find the pass under each, render the twins
    of the V1 clips under it from there (his cut-out; minutes on the CPU the first time: asks, or --yes), put
    them on the track above the titles. No pass under: the title stays in front. Returns the report part."""
    from vedit import behind as bh

    tl, fps = cut.tl, cut.fps
    use_cache = not getattr(args, "no_cache", False)
    original = {k.path: m for m, k in zip(cut.infos, cut.linked)} | {m.path: m for m in cut.infos}
    plates: dict[str, bh.Plate] = {}
    out = []
    for t in [t for t in tl.titles if t.behind]:
        name = t.name or t.text
        print(f"\ntitle behind him: \"{name}\" ({fmt_hms(t.rec_in / float(fps))}-{fmt_hms(t.rec_out / float(fps))}), "
              "looking for the pass under it ...")
        ps = bh.find_pass(tl, t)
        rep = {"title": name, "switch": ps.switch, "letters_bottom": round(ps.box[3] / tl.height, 4),
               "lowest_top": round(ps.lowest / tl.height, 4) if ps.lowest is not None else None, "twins": []}
        if ps.switch is None:
            low = (f"the top of his body gets down to {ps.lowest / tl.height:.1%} of the height"
                   if ps.lowest is not None else "nobody found under it")
            print(f"  ! he never passes fully under it ({low}; its letters end at {ps.box[3] / tl.height:.1%}): "
                  "the title stays in front of him")
            t.behind = False
            out.append(rep)
            continue
        n = sum(b - a for _, (a, b) in ps.clips)
        print(f"  under it at {fmt_hms(ps.switch / float(fps))}: in front of it from there to the title's end "
              f"({n} frames to cut out: ~{max(1, round(n * 6 / 60))} min on the CPU the first time, then cached)")
        if not (args.yes or _confirm("Make his cut-out now?")):
            print("  cut-out NOT made (confirm interactively, or pass --yes): the title stays in front of him")
            t.behind = False
            rep["switch"] = None
            out.append(rep)
            continue
        top = max([int(x[1:]) for x in tl.tracks if x[0] == "V"] + [int(x.track[1:]) for x in tl.titles])
        track = f"V{top + 1}"
        for c, on in ps.clips:
            m = original.get(c.media.path)
            if m is None:
                print(f"  ! {c.name}: its original is not a source of the plan; no cut-out on it")
                continue

            plate = plates.setdefault(m.path, bh.Plate(m, c.src_in, c.src_in + c.duration))

            started = time.time()
            mov = bh.render_twin(m, c, on, ps.box, (tl.width, tl.height), plate, use_cache=use_cache)
            dst = project.check_writable(base.with_name(f"{base.name}_delante_{len(rep['twins']) + 1}.mov"))
            if dst.exists():
                raise project.UnsafeWriteError(f"refusing to overwrite existing output: {dst}")
            try:
                os.link(mov, dst)  # same drive: a second name for the cached file (outputs are never changed)
            except OSError:
                shutil.copyfile(mov, dst)
            media = probe(dst, use_cache=False)
            tl.clips.append(bh.twin_clip(c, media, track))
            rep["twins"].append({"clip": c.name, "file": dst.name, "track": track,
                                 "from": c.rec_in + on[0], "to": c.rec_in + on[1]})
            print(f"  cut-out of {c.name} on {track}: {fmt_hms((c.rec_in + on[0]) / float(fps))}-"
                  f"{fmt_hms((c.rec_in + on[1]) / float(fps))} ({dst.name}, {_size(media.size)}, "
                  f"{time.time() - started:.0f}s)")
        out.append(rep)
    return out


def _dropin_files(tl: Timeline, base: Path) -> dict | None:
    """Copy the drop-in's files (cutout, shadow, plate still) from cache/dropin/ next to this timeline version
    (`<edit>_dropin_<what>.<ext>`) and point the clips at the copies. Returns the report section."""
    from vedit import dropin as di
    clips = {c.name: c for c in tl.clips if c.name in di.NAMES}
    if not clips:
        return None
    files = {}
    for name, what in ((di.CUTOUT, "cutout"), (di.SHADOW, "shadow"), (di.PLATE, "plate")):
        c = clips.get(name)
        if c is None or (name == di.PLATE and c.media.kind != "image"):
            continue
        src = Path(c.media.path)
        dst = project.check_writable(base.with_name(f"{base.name}_dropin_{what}{src.suffix}"))
        if dst.exists():
            raise project.UnsafeWriteError(f"refusing to overwrite existing output: {dst}")
        shutil.copyfile(src, dst)
        c.media = probe(dst, use_cache=False)
        files[what] = dst.name
    land, cut_ = clips[di.LANDING], clips[di.CUTOUT]
    plate = clips[di.PLATE]
    fps = tl.fps
    return {"source": land.media.path, "contact_frame": land.src_in,
            "plate": files.get("plate") or {"source": plate.media.path, "frame": plate.src_in},
            "lead_frames": clips[di.SHADOW].rec_in - plate.rec_in, "fall_frames": clips[di.SHADOW].duration,
            "landing_frames": land.duration, "start_y_px": cut_.position_keys[0][1][1], "files": files,
            "seconds": round((land.rec_out - plate.rec_in) / float(fps), 2)}


def _timer_runs(cut: Cut) -> dict | None:
    """The workout timer's values over its range of the final timeline (plan `timer`), or None."""
    from vedit import timer as tm

    if not cut.timer:
        return None
    tl, fps = cut.tl, cut.fps
    v1 = {c.name: c for c in tl.track("V1")}

    def frame(anchor) -> int | None:
        c = v1.get(anchor[0]) if anchor else None
        return None if c is None else c.rec_in + anchor[1]

    start = frame(cut.timer["start"])
    end = frame(cut.timer["end"]) if cut.timer["end"] else max((c.rec_out for c in v1.values()), default=0)
    if start is None or end is None or end <= start:
        print("  ! timer: its segments are not on the timeline; no timer")
        return None
    source_of = {m.path: i for i, m in enumerate(cut.infos)} | {m.path: i for i, m in enumerate(cut.linked)}
    rs = tm.runs(tl, start, end, tm.Clock(cut.infos), source_of, cut.timer["sets"])
    if not rs:
        print("  ! timer: no source footage in its range; no timer")
        return None
    print(f"timer: {fmt_hms(start / float(fps))}-{fmt_hms(end / float(fps))}, ends at {rs[-1].total} total, "
          f"{rs[-1].rest} rest ({len(rs)} changes)")
    return {"start": start, "end": end, "runs": rs}


def _timer_layer(cut: Cut, args: argparse.Namespace, timer: dict, base: Path) -> dict:
    """Render the timer layer (a render: asks, or --yes) and put it on the top track. Returns the report part."""
    from vedit import timer as tm

    tl, fps = cut.tl, cut.fps
    start, end, rs = timer["start"], timer["end"], timer["runs"]
    (tx, ty), w = cut.job.workout.timer_position, cut.job.workout
    style = tm.TimerStyle(show_rest=w.timer_rest, total_x=tx, total_y=ty, rest_y=ty + 0.05)
    out = {"start": start, "end": end, "style": asdict(style), "overlay": None,
           "runs": [[r.a, r.b, r.total, r.rest] for r in rs]}
    mov = base.with_name(base.name + "_timer.mov")
    n = end - start
    est = captions.estimate_bytes(*cut.size, n, fps) // 4  # a few small digits: far less than captions
    print(f"\ntimer layer: {cut.size[0]}x{cut.size[1]} ProRes 4444, {fmt_hms(n / float(fps))}, ~{_size(est)} "
          f"(estimate) -> {mov.name}")
    if not (args.yes or _confirm("Render the timer layer now?")):
        print("  timer layer NOT rendered (confirm interactively, or pass --yes); the preview still draws it")
        return out
    started = time.time()
    r = tm.Renderer(style, *cut.size)
    shifted = [tm.Run(x.a - start, x.b - start, x.total, x.rest) for x in rs]
    captions.encode_layer(tm.frames(r, shifted, 0), n, fps, mov, on_progress=lambda x: print(
        f"\r  rendering  {x * 100:5.1f}%", end="", flush=True), what="timer layer")
    info = probe(mov, use_cache=False)
    print(f"\r  rendered in {time.time() - started:.0f}s, {_size(info.size)}          ")
    top = max((int(t[1:]) for t in tl.tracks if t[0] == "V"), default=1)
    tl.clips.append(Clip(info, f"V{top + 1}", start, n, name="timer"))
    print(f"      {mov.name} (timer, on V{top + 1})")
    out["overlay"] = info.path
    return out


def credits_text(music_file: str | Path) -> str | None:
    """Music credits for a video description, from a `credits.txt` next to the music file.

    HTML links (as stock sites give them) become plain text with the address after it.
    """
    import html
    import re
    src = mu.credits_file(music_file)
    if src is None:
        return None
    # the user's own notes ("tiktok free", "tiene pedos con youtube") are not for the description
    raw = "\n".join(line for line in src.read_text(encoding="utf-8-sig").splitlines()
                    if not (mu.ISSUE_RE.search(line) or mu.NOTE_RE.match(line))).strip()
    if not raw:
        return None
    links = re.findall(r'<a\s+[^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw, flags=re.S | re.I)
    plain = html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()
    lines = [f"Music: {Path(music_file).name}", plain]
    lines += [f"{html.unescape(text).strip()}: {html.unescape(url)}" for url, text in links]
    return "\n".join(lines) + "\n"


def _write_credits(out_dir: Path, music_file: str | list[str] | None) -> Path | None:
    """output/<name>/credits.txt for the music used (never overwritten: credits_v002.txt when it differs).
    A playlist (list of files) gets one block per track that has a credits.txt."""
    if not music_file:
        return None
    files = list(dict.fromkeys(music_file if isinstance(music_file, list) else [music_file]))
    texts = [t for f in files if (t := credits_text(f))]
    missing = [Path(f).name for f in files if mu.credits_file(f) is None]
    if missing:
        print(f"  ! no credits file next to {', '.join(missing)}: add the music credit to the description yourself"
              " (if the licence asks for one)")
    if not texts:
        return None
    text = "\n".join(texts)
    path = out_dir / "credits.txt"
    n = 1
    while path.exists():
        if path.read_text(encoding="utf-8") == text:
            return path
        n += 1
        path = out_dir / f"credits_v{n:03d}.txt"
    project.write_new(path, text)
    return path


# ---------------------------------------------------------------- zooms


def _zoom_style(job: jobmod.Job, args: argparse.Namespace, default: str = "off") -> str:
    style = getattr(args, "zooms", None)
    if style is None:
        style = job.style.zooms if job.style.zooms != "off" else default
    if style not in ("off", *zm.STYLES):
        raise ValueError(f"unknown zoom style {style!r} (use off, {', '.join(zm.STYLES)})")
    return style


def _apply_zooms(cut: Cut, style: str, words: list | None, args: argparse.Namespace) -> dict:
    """Rule-based zooms on the cut's V1 clips (in place). Returns the report section."""
    overrides = cut.job.zooms.model_dump(exclude_none=True)
    if getattr(args, "emphasis", None):
        overrides["emphasis"] = args.emphasis
    p = zm.ZoomParams.from_preset(style, **overrides)
    envs: dict[str, zm.Envelope] = {}
    if p.emphasis != "off":
        stream = cut.job.silence.audio_stream
        for m, link in zip(cut.infos, cut.linked):
            if m.audio and link.path not in envs:
                envs[link.path] = zm.loudness(m, stream, use_cache=not args.no_cache)
    zooms, mode = zm.plan(cut.tl, p, envs, words, force=_day_number_word(cut, words))
    rmode = _reframe_mode(cut.job, args)
    warnings = zm.upscale_warnings(cut.tl, zooms, fill=rmode in ("face", "center"),
                                   base=_reframe_zoom(cut.job, args) if rmode == "blur" else 1.0)

    counts = {k: sum(z.kind == k for z in zooms) for k in ("emphasis", "punch", "push")}
    print(f"\nzooms ({style}): {counts['emphasis']} emphasis ({p.emphasis_style}, from {mode}), "
          f"{counts['punch']} punch-in (every {p.every}), {counts['push']} slow push -> {len(cut.tl.track('V1'))} clips on V1")
    for z in zooms[:12] if not args.dry_run else zooms:
        look = f"{z.scale:g}" if z.scale else " -> ".join(f"{v:g}" for _, v in z.keys)
        print(f"  {fmt_hms(z.rec_in / float(cut.fps))}  {z.kind:<8} {look:<16} {z.reason}")
    if len(zooms) > 12 and not args.dry_run:
        print(f"  ... and {len(zooms) - 12} more (see the report)")
    for w in warnings:
        print(f"  ! {w}")
    return zm.report(zooms, p, style, mode, warnings)


def _day_number_word(cut: Cut, words: list | None) -> list[tuple[int, str]]:
    """Workout videos: the day number he says under the plan's "DÍA N" title always gets the emphasis
    push ("Este es el día 101": user, Day 101, for every daily-workout video). [(index into words, why)]"""
    if not (cut.job.workout.sets and cut.ending and words):
        return []
    import re
    for t in cut.ending.get("titles", []):
        m = re.match(r"\s*D[IÍ]A\s+(\d+)", t["text"], re.IGNORECASE)
        clip = next((c for c in cut.tl.track("V1") if c.name == t["clip"]), None) if m else None
        if clip is None:
            continue
        seg_in = clip.rec_in + t["in_clip"]
        seg_out = seg_in + t["seg_len"]
        for i, w in enumerate(words):
            if seg_in <= w.start < seg_out and "".join(ch for ch in w.text if ch.isdigit()) == m.group(1):
                return [(i, "the day number of the workout intro")]
        print(f"  ! zooms: '{m.group(1)}' not said under the title {t['text']!r}: no day-number zoom")
        return []
    return []


def cmd_zooms(args: argparse.Namespace) -> int:
    cut = _silence_cut(args)
    style = _zoom_style(cut.job, args, default="subtle")

    _, _, arranged = _arrange(cut, args, _cached_words(cut, args), zoom_default=style)
    text = fcpxml.export(cut.tl)
    if args.dry_run:
        print("dry run: nothing written")
        return 0

    out_dir = project.project_dir("output") / cut.rj.name
    xml_path, _ = project.next_version(out_dir, f"{cut.rj.name}_zooms", ".fcpxml")
    report = _report_head(cut)
    report.update(arranged)
    js = _save_timeline(cut, xml_path, text, report)
    print(f"\nwrote {xml_path}")
    print(f"      {js.name} (settings, cut list, every zoom with its reason), {rp.outputs_for(js)['report'].name}")
    print("Resolve: File > Import > Timeline..., keep 'Use sizing information' on (zooms are sizing), 'Use color information' off.")
    return 0


def _cached_words(cut: Cut, args: argparse.Namespace) -> dict[str, list] | None:
    """Words of each V1 media from cached transcripts only (never runs Whisper)."""
    if getattr(args, "no_words", False):
        return None
    tparams = _transcribe_params(cut.job, args)
    found = {m.path: t for m in cut.infos if m.audio and (t := tr.cached(m, tparams))}
    if not found:
        print("words: no cached transcript (run 'vedit transcribe' first: word-based emphasis, "
              "speech-safe beat sync and ducking)")
        return None
    print(f"words: cached transcripts for {len(found)}/{len(cut.infos)} source(s)")
    _fix_transcripts(found, cut.job)
    return {link.path: found[m.path].words for m, link in zip(cut.infos, cut.linked) if m.path in found}


# ---------------------------------------------------------------- music


@dataclass
class MusicSetup:
    info: MediaInfo
    grid: bt.BeatGrid | None
    params: mu.MusicParams
    playlist: list[MediaInfo] | None = None  # job music.playlist: every track of assets.music, in order


def _music_setup(cut: Cut, args: argparse.Namespace, sync_default: str = "off",
                 required: bool = False) -> MusicSetup | None:
    """The music file, its beat grid and settings (job + CLI), or None when there is no music."""
    if getattr(args, "no_music", False):
        return None
    ms = cut.job.music
    if ms.playlist and not getattr(args, "music", None):
        tracks = cut.rj.assets.get("music", [])
        if not tracks:
            raise ValueError("music.playlist is on, but the job has no assets.music")
        if getattr(args, "sync", None) not in (None, "off"):
            raise ValueError("beat sync does not work with a music playlist (music.playlist: false, or --sync off)")
        overrides = ms.model_dump(exclude={"track", "start", "playlist", "crossfade", "allow_flagged"}, exclude_none=True)
        if getattr(args, "music_volume", None) is not None:
            overrides["volume_db"] = args.music_volume
        for t in tracks:
            _check_track(t, ms.allow_flagged)
        infos = [probe(t, use_cache=not args.no_cache) for t in tracks]
        total = sum(i.duration for i in infos)
        print(f"\nmusic: playlist of {len(infos)} tracks, {fmt_hms(total)}, crossfade {ms.crossfade:g}s")
        return MusicSetup(infos[0], None, mu.MusicParams(sync="off", **overrides), infos)
    if getattr(args, "music", None):
        files, roots = media.collect([args.music], "audio", Path.cwd())
        project.register_media_roots(roots)
        path = files[0]
    else:
        tracks = cut.rj.assets.get("music", [])
        if ms.track >= len(tracks):
            if required or tracks:
                raise ValueError("no music: pass --music <file>, or list it under assets.music in the job"
                                 + (f" (music.track {ms.track}, the job has {len(tracks)})" if tracks else ""))
            return None
        path = tracks[ms.track]
    _check_track(path, ms.allow_flagged)

    sync = getattr(args, "sync", None)
    if sync is None:
        sync = mu.SYNC_STYLE[cut.job.style.music_sync]
        if sync == "off":
            sync = sync_default
    start = getattr(args, "music_start", None)
    if start is None:
        start = ms.start
    if isinstance(start, str) and start not in ("first-beat", "first-bar"):
        start = float(start)
    overrides = ms.model_dump(exclude={"track", "start", "playlist", "crossfade", "allow_flagged"}, exclude_none=True)
    if getattr(args, "music_volume", None) is not None:
        overrides["volume_db"] = args.music_volume
    params = mu.MusicParams(sync=sync, start=start if start is not None else 0.0, **overrides)

    info = probe(path, use_cache=not args.no_cache)
    print(f"\nmusic: {info.name} ({fmt_hms(info.duration)}) analysing beats ...", end="", flush=True)
    grid = bt.analyse(info, use_cache=not args.no_cache)
    print(f"\rmusic: {info.name}  {grid.tempo:.1f} BPM"
          f"{'' if grid.steady else ' (tempo not steady: detected beats used)'}, "
          f"{len(grid.beats)} beats, bar accent x{grid.bar_confidence:g}          ")
    if sync == "bar" and grid.bar_confidence < 1.3:
        print("  ! bar starts are a weak guess for this track (no clear accent); 'beat' sync may be safer")
    return MusicSetup(info, grid, params)


def _check_track(path: str | Path, allow: bool) -> None:
    """Refuse a music track the user flagged (a copyright note in its credits file), unless allowed."""
    st = mu.track_status(path)
    if st.status != "flagged":
        return
    msg = f"{Path(path).name}: your note in {Path(st.credits).name}: " + " / ".join(st.notes)
    if not allow:
        raise ValueError(f"music flagged as a copyright risk ({msg}); pick another track, "
                         "or set music.allow_flagged: true in the job")
    print(f"  ! {msg} (used anyway: music.allow_flagged)")


def _arrange(cut: Cut, args: argparse.Namespace, words_by_source: dict[str, list] | None, *,
             zoom_default: str = "off", sync_default: str = "off", music_required: bool = False):
    """Everything after the silence cut, in order: beat sync, zooms, music track.

    Returns (timeline words, dropped words, report sections). Words are
    re-timed after the beat sync, since cuts move.
    """
    tl, fps = cut.tl, cut.fps
    words, dropped = subs.retime(tl, words_by_source) if words_by_source is not None else (None, [])
    reports: dict = {}
    m = _music_setup(cut, args, sync_default, music_required)

    moves = None
    if m and m.params.sync != "off":
        start_s = mu.start_seconds(m.grid, m.params)
        beats = mu.beat_frames(m.grid, start_s, fps, bars=m.params.sync == "bar")
        extend = mu.extend_limits(tl, words_by_source, m.params.speech_margin)
        trim = mu.trim_limits(tl, words, m.params, cut.params.padding)
        from vedit import dropin as di
        for i, c in enumerate(tl.track("V1")):
            if c.name == di.PLATE:  # the cut where he lands matches the cutout above: it never moves
                extend[i] = trim[i] = 0
            elif c.name == di.LANDING:  # the landing: a beat may lengthen it, not cut it short
                trim[i] = min(trim[i], 2)
        before = tl.duration
        moves = mu.sync_cuts(tl, beats, extend, trim, m.params)
        hits = sum(mv.on_beat for mv in moves)
        print(f"beat sync ({m.params.sync}): {hits}/{len(moves)} cuts on a {m.params.sync}, "
              f"timeline {fmt_hms(before / float(fps))} -> {fmt_hms(tl.duration / float(fps))}"
              + ("" if words is not None else " (no transcript: trims limited to the silence padding)"))
        shown = moves if args.dry_run else moves[:10]
        for mv in shown:
            what = f"{mv.delta:+d} fr" if mv.on_beat else mv.note
            print(f"  {fmt_hms(mv.after / float(fps))}  {what:<16} after {mv.clip}")
        if len(moves) > len(shown):
            print(f"  ... and {len(moves) - len(shown)} more (see the report)")
        if words_by_source is not None:
            words, dropped = subs.retime(tl, words_by_source)

    zoom_style = _zoom_style(cut.job, args, zoom_default)
    reports["zooms"] = _apply_zooms(cut, zoom_style, words, args) if zoom_style != "off" else None
    if cut.ending:
        reports["ending"] = _add_ending(cut, args, words)

    music_end = None
    outro = next((c for c in tl.track("V1") if c.name == "outro"), None)
    if m and outro is not None:
        o = cut.job.outro
        music_end = max(1, outro.rec_in - round(o.silence * fps))
        from dataclasses import replace
        m.params = replace(m.params, fade_out=o.music_fade)
        print(f"outro: {outro.media.name} at {fmt_hms(outro.rec_in / float(fps))} with its own sound "
              f"({o.volume_db:+g} dB); the music fades out over {o.music_fade:g}s and stops {o.silence:g}s before it")
    if cut.music_changes and not (m and m.playlist):
        raise ValueError("the plan has music_changes, but the job's music is not a playlist "
                         "(music.playlist: true, with one assets.music track per part)")
    if m and m.playlist:
        placed_ = mu.place_playlist(tl, m.playlist, m.params, words, cut.job.music.crossfade, music_end,
                                    changes=cut.music_changes or None)
        for f in cut.music_changes or []:
            print(f"music change at {fmt_hms(f / float(fps))}")
        for x in placed_:
            print(f"music on {x.track}: {Path(x.file).stem}  {fmt_hms(x.frames / float(fps))}")
            for w in x.warnings:
                print(f"  ! {w}")
        print(f"music level: {m.params.volume_db:g} dB under speech, {m.params.gap_db:g} dB elsewhere "
              f"(ducking needs a transcript: {'yes' if words is not None else 'none, fixed level'})")
        reports["music"] = {"playlist": [asdict(x) for x in placed_], "params": asdict(m.params),
                            "crossfade": cut.job.music.crossfade,
                            "end_frame": music_end}
    elif m:
        pl = mu.place(tl, m.info, m.grid, m.params, words, end=music_end)
        if pl.keys:
            duck = f"{pl.keys} volume keyframes (up to {m.params.gap_db:g} dB in pauses, fade out)"
        else:
            duck = "fixed level"
        print(f"music on {pl.track}: {m.params.volume_db:g} dB under speech, {duck}, "
              f"from {pl.start_s:g}s of the track")
        if m.params.ducking and words is None:
            print("  (no transcript: no ducking, the music stays at one level)")
        for w in pl.warnings:
            print(f"  ! {w}")
        reports["music"] = mu.report(m.grid, m.params, pl, moves, fps)
    else:
        reports["music"] = None
    reports["reframe"] = _reframe(cut, args)
    return words, dropped, reports


def _still(c: Clip, cut: Cut, dry_run: bool) -> MediaInfo:
    """The last frame of clip `c` as a PNG in output/<name>/stills/ (made once, never overwritten)."""
    frame = c.src_in + c.src_frames(cut.fps) - 1
    path = project.project_dir("output") / cut.rj.name / "stills" / f"{Path(c.media.path).stem}_f{frame}.png"
    if dry_run and not path.exists():
        return MediaInfo(str(path), "image", 0, "", width=c.media.width, height=c.media.height)
    if not path.exists():
        project.check_writable(path).parent.mkdir(parents=True, exist_ok=True)
        rate = c.media.frame_rate or cut.fps
        from vedit.tools import ffmpeg_stderr
        ffmpeg_stderr(["-nostdin", "-ss", f"{float(Fraction(frame) / rate):.6f}", "-i", c.media.path,
                       "-frames:v", "1", "-update", "1", str(project.check_writable(path))])
    return probe(path, use_cache=False)


# Titles span this share of the frame width (user, 2026-12-01): 70% in portrait, 40% in landscape.
TITLE_WIDTH = {"portrait": 0.70, "square": 0.60, "landscape": 0.40}
TITLE_MAX = 0.25  # font size at most 25% of the short side (short texts would get huge)
# A title whose font would get smaller than this share of its span (TITLE_WIDTH of the frame) goes onto
# more lines instead (user, 2026-12-15: "15 Goblet squats" / "(+6 kg)", not one tiny line). 0.115 of the
# 70% span = 87 px on a 1080-wide portrait frame ("15 Goblet squats" fits on one line at 90 px).
TITLE_MIN = 0.115


def _splits(words: list[str], n: int):
    """Every way to put `words`, in order, on `n` non-empty lines."""
    from itertools import combinations
    for cuts in combinations(range(1, len(words)), n - 1):
        edges = (0, *cuts, len(words))
        yield [" ".join(words[a:b]) for a, b in zip(edges, edges[1:])]


def _title_layout(text: str, width: int, height: int, fmt: str) -> tuple[str, float]:
    """(text with line breaks, font size in px on this timeline): the widest line spans TITLE_WIDTH of the
    frame, on as few lines as keep the size at least TITLE_MIN, earlier lines as full as possible. Lines break
    between words, never inside brackets, and before a bracket when there is a choice. Line breaks written in the plan are kept."""
    from PIL import ImageFont

    font = ImageFont.truetype(str(pv.title_font(Title(text, "V2", 0, 1))), 100)

    span = TITLE_WIDTH.get(fmt, 0.6) * width

    def size(lines: list[str]) -> float:
        widest = max(max(1, font.getbbox(x)[2] - font.getbbox(x)[0]) for x in lines)
        return min(100 * span / widest, TITLE_MAX * min(width, height))

    if "\n" in text:
        lines = [x.strip() for x in text.split("\n") if x.strip()]
        return "\n".join(lines), round(size(lines), 1)
    words = text.split()
    for n in range(1, len(words) + 1):
        ok = [c for c in _splits(words, n)
              if all(x.count("(") == x.count(")") for x in c) and size(c) >= TITLE_MIN * span]
        if ok:
            # like ordinary text wrapping: earlier lines as full as the minimum size allows
            best = max(ok, key=lambda c: (sum(x.startswith("(") for x in c[1:]), [len(x.split()) for x in c]))
            return "\n".join(best), round(size(best), 1)
    return "\n".join(words), round(size(words), 1)  # even one word per line is too wide: as large as fits


SUB_SCALE = 0.45  # a title's second line (plan titles[].sub): font size as a share of the title's
SUB_GAP = 0.15    # space between the title's last line and it, as a share of the title's font size


def _sub_layout(text: str, title: Title, width: int, height: int, fmt: str) -> tuple[str, float, float]:
    """(text, font size, y) of a title's smaller second line, set just under the title (which does not move):
    SUB_SCALE of its size, at most TITLE_WIDTH of the frame wide; y = its centre below the frame centre
    (share of the height)."""
    from PIL import ImageFont

    font = ImageFont.truetype(str(pv.title_font(title)), 100)
    lines = [x.strip() for x in text.split("\n") if x.strip()]
    widest = max(max(1, font.getbbox(x)[2] - font.getbbox(x)[0]) for x in lines)
    size = min(title.size * SUB_SCALE, 100 * TITLE_WIDTH.get(fmt, 0.6) * width / widest)
    n = title.text.count("\n") + 1  # the title's block: n lines of about its font size, centred
    below = title.size * (0.5 * n + SUB_GAP) + size * 0.5 * len(lines)
    return "\n".join(lines), round(size, 1), round(title.y + below / height, 4)


def _norm_word(x: str) -> str:
    return "".join(ch for ch in x.lower() if ch.isalnum() or ch == "%")


def _add_ending(cut: Cut, args: argparse.Namespace, words: list | None = None) -> dict:
    """The plan's hold after the last segment (black, or a still of the last frame on V1) and its
    titles (Basic Titles above the picture). A title with on_word starts when that word's subtitle shows."""
    tl, fps, e = cut.tl, cut.fps, cut.ending
    out: dict = {"hold_frames": 0, "hold": e.get("hold_mode", "black"), "still": None, "titles": []}
    v1 = tl.track("V1")
    end_of_plan = tl.duration
    look = cut.job.style.captions
    delay = 0
    if look in captions.PRESETS:
        delay = round(captions.CaptionStyle.from_preset(
            look, **cut.job.captions.model_dump(exclude={"srt_max_chars"}, exclude_none=True)).delay * fps)
    if e["hold"] > 0 and v1 and e.get("hold_mode", "black") == "black":
        tl.min_duration = end_of_plan + e["hold"]
        out["hold_frames"] = e["hold"]
        print(f"end: {fmt_hms(e['hold'] / float(fps))} of black after the last segment")
    elif e["hold"] > 0 and v1:
        last = v1[-1]
        still = _still(last, cut, args.dry_run)
        scale = last.scale_keys[-1][1] if last.scale_keys else last.scale
        tl.clips.append(Clip(still, "V1", last.rec_out, e["hold"], 0, f"{last.name} hold", scale=scale,
                             frame_scale=last.frame_scale, position=last.position))
        out.update(hold_frames=e["hold"], still=still.path)
        print(f"end: last frame of {last.name} held {fmt_hms(e['hold'] / float(fps))} ({Path(still.path).name})")
    top = max((int(t[1:]) for t in tl.tracks if t[0] == "V"), default=1)
    placed: list[tuple[int, int, str]] = []
    for t in e["titles"]:
        clip = next((c for c in tl.track("V1") if c.name == t["clip"]), None)
        if clip is None:
            print(f"  ! title {t['text']!r}: clip {t['clip']} not found, title left out")
            continue
        seg_in = clip.rec_in + t["in_clip"]
        start = seg_in + t["offset"]
        if t.get("on_word"):
            seg_end = min(seg_in + t["seg_len"], end_of_plan)
            hit = next((w for w in (words or []) if seg_in <= w.start < seg_end
                        and _norm_word(w.text) == _norm_word(t["on_word"])), None)
            if hit is None:
                print(f"  ! title {t['text']!r}: word {t['on_word']!r} not found on the timeline; starts with the segment")
            else:
                start = hit.start + delay + t["offset"]
        if t["duration"]:
            end = start + t["duration"]
        elif t["last"]:
            end = tl.duration
        else:
            end = min(seg_in + t["seg_len"], end_of_plan)
        end = min(end, tl.duration)
        if end - start < 1:
            print(f"  ! title {t['text']!r}: no room after beat sync, left out")
            continue
        placed.append((start, end, t["text"], t.get("sub"), t.get("sub_offset", 0), t.get("y"), t.get("behind", False)))
    placed.sort(key=lambda x: x[:3])
    for i, (start, end, text, sub, sub_offset, y, behind) in enumerate(placed):
        nxt = next((x[0] for x in placed[i + 1:] if x[0] > start), None)
        if nxt is not None and end > nxt:  # titles share one track: one ends where the next starts
            print(f"  title {text!r} shortened by {fmt_hms((end - nxt) / float(fps))} to end where the next title starts")
            end = nxt
        shown, size = _title_layout(text, tl.width, tl.height, cut.job.format)
        title = Title(shown, f"V{top + 1}", start, end - start, name=text, size=size,
                      y=round(y - 0.5, 4) if y is not None else 0.0, behind=bool(behind))
        tl.titles.append(title)
        out["titles"].append({"text": text, "track": title.track, "rec_in": start, "rec_out": end,
                              **({"y": y} if y is not None else {}), **({"behind": True} if behind else {})})
        print(f"title on {title.track}: \"{text}\" {fmt_hms(start / float(fps))}-{fmt_hms(end / float(fps))}"
              + (f", at {y:.0%} of the height" if y is not None else "")
              + (", he passes under it (cut-out of him above it from then on)" if behind else ""))
        if sub:
            s_in = start + sub_offset
            if end - s_in < 1:
                print(f"  ! sub {sub!r} under {text!r}: no room after the title was shortened, left out")
                continue
            s_shown, s_size, y = _sub_layout(sub, title, tl.width, tl.height, cut.job.format)
            line = Title(s_shown, f"V{top + 2}", s_in, end - s_in, name=sub, size=s_size, y=y)
            tl.titles.append(line)
            out["titles"].append({"text": sub, "track": line.track, "rec_in": s_in, "rec_out": end})
            print(f"title on {line.track}: \"{sub}\" (under \"{text}\") "
                  f"{fmt_hms(s_in / float(fps))}-{fmt_hms(end / float(fps))}")
    return out


def _reframe_mode(job: jobmod.Job, args: argparse.Namespace) -> str:
    return getattr(args, "reframe", None) or job.style.reframe


def _reframe_zoom(job: jobmod.Job, args: argparse.Namespace) -> float:
    z = getattr(args, "reframe_zoom", None)
    return job.style.reframe_zoom if z is None else z


def _backgrounds(cut: Cut, zoom: float) -> dict:
    """Blur mode: a frame-filling copy of each mismatched clip below it (nothing rendered)."""
    n = rf.add_backgrounds(cut.tl, zoom)
    used = max((c.frame_scale or 1.0 for c in cut.tl.track("V1")), default=1.0)
    size = "whole picture (fit)" if used <= 1.0 else f"picture at {used:g}x the fit"
    print(f"reframe (blur): {size} over a copy of itself that fills the frame, {n} background clips "
          "below the main track. In Resolve: add Gaussian Blur to one background clip, then paste it to the "
          "others (resolve_notes §16)")
    return {"mode": "blur", "zoom": used, "background_clips": n}


def _reframe(cut: Cut, args: argparse.Namespace) -> dict | None:
    """Footage of another shape than the timeline (in place). Returns the report section."""
    tl = cut.tl
    odd = {c.media.path: c.media for c in tl.track("V1") if rf.mismatched(c.media, tl.width, tl.height)}
    if not odd:
        return None
    mode = _reframe_mode(cut.job, args)
    first = next(iter(odd.values()))
    if mode == "fit":
        print(f"reframe: fit ({rf.describe(first, tl.width, tl.height).split(':')[0]}, Resolve adds bars)")
        return {"mode": "fit"}
    if mode == "blur":
        zoom = _reframe_zoom(cut.job, args)
        if zoom < 1.0:
            raise ValueError(f"--reframe-zoom {zoom:g}: use 1 (whole picture) or more")
        return _backgrounds(cut, zoom)
    faces = {}
    if mode == "face":
        for m in odd.values():
            label = f"  faces in {m.name}"
            faces[m.path] = rf.detect_faces(m, use_cache=not args.no_cache, on_progress=lambda x, label=label: print(
                f"\r{label}  {x * 100:5.1f}%", end="", flush=True))
            print(f"\r{label}: found in {len(faces[m.path])} of {int(m.duration * rf.SAMPLE_FPS)} samples        ")
    rep = rf.apply(tl, mode, faces)
    how = {}
    for f in rep.clips:
        how[f.source] = how.get(f.source, 0) + 1
    print(f"reframe ({mode}): {rf.describe(first, tl.width, tl.height)}; {len(rep.clips)} clips framed ("
          + ", ".join(f"{n} {k}" for k, n in how.items()) + ")")
    for n in rep.notes:
        print(f"  {n}")
    return {"mode": mode, "clips": [asdict(f) for f in rep.clips], "notes": rep.notes}


def cmd_music(args: argparse.Namespace) -> int:
    cut = _silence_cut(args)
    _, _, arranged = _arrange(cut, args, _cached_words(cut, args), sync_default="beat", music_required=True)
    text = fcpxml.export(cut.tl)
    if args.dry_run:
        print("dry run: nothing written")
        return 0
    out_dir = project.project_dir("output") / cut.rj.name
    xml_path, _ = project.next_version(out_dir, f"{cut.rj.name}_music", ".fcpxml")
    report = _report_head(cut)
    report.update(arranged)
    js = _save_timeline(cut, xml_path, text, report)
    print(f"\nwrote {xml_path}")
    print(f"      {js.name} (settings, cut list, beat moves, music placement), {rp.outputs_for(js)['report'].name}")
    print("Resolve: File > Import > Timeline..., keep 'Use sizing information' on, 'Use color information' off.")
    return 0


def cmd_beats(args: argparse.Namespace) -> int:
    files, roots = media.collect(args.paths, "audio", Path.cwd())
    project.register_media_roots(roots)
    for f in files:
        info = probe(f, use_cache=not args.no_cache)
        print(f"{info.name}  analysing ...", end="", flush=True)
        g = bt.analyse(info, use_cache=not args.no_cache)
        print(f"\r{info.name}  {fmt_hms(g.duration)}  {g.tempo:.2f} BPM  "
              f"{'steady grid' if g.steady else 'tempo not steady'}  {len(g.beats)} beats  "
              f"bar accent x{g.bar_confidence:g}")
        print("  beats: " + " ".join(f"{t:.2f}" for t in g.beats[:12]) + (" ..." if len(g.beats) > 12 else ""))
        print("  bars:  " + " ".join(f"{t:.2f}" for t in g.downbeats[:8]) + (" ..." if len(g.downbeats) > 8 else ""))
    return 0


# ---------------------------------------------------------------- LLM planning (milestone 6)


def cmd_digest(args: argparse.Namespace) -> int:
    cut = _silence_cut(args)
    tparams = _transcribe_params(cut.job, args)
    print()
    with_audio = [m for m in cut.infos if m.audio]
    transcripts = _transcribe_all(with_audio, tparams, use_cache=not args.no_cache, write_files=not args.dry_run)
    _fix_transcripts(transcripts, cut.job)
    words = [transcripts[m.path].words if m.path in transcripts else None for m in cut.infos]
    keeps = [[tuple(k) for k in s["keep_frames"]] for s in cut.report_sources]

    assets = {g: [probe(f, use_cache=not args.no_cache) for f in cut.rj.assets.get(g, [])] for g in ("broll", "images")}
    music = None
    if (tracks := cut.rj.assets.get("music")) and not args.no_music:
        info = probe(tracks[min(cut.job.music.track, len(tracks) - 1)], use_cache=not args.no_cache)
        print(f"music: {info.name} analysing beats ...", end="", flush=True)
        g = bt.analyse(info, use_cache=not args.no_cache)
        print(f"\rmusic: {info.name}  {g.tempo:.1f} BPM          ")
        music = {"name": info.name, "duration": round(info.duration, 2), "tempo": g.tempo}

    job_file = str(cut.job_path.resolve()) if cut.job_path else None
    sets, workout = None, None
    timelapse, activity = None, None
    if cut.job.timelapse.enabled:
        timelapse = cut.job.timelapse.model_dump(exclude={"enabled"})
        activity = _activity(cut, args)
    elif cut.job.workout.sets:
        sets = _find_sets(cut, words, args)
        workout = cut.job.workout.model_dump(exclude={"sets", "min_set"})
    jumps = _find_jumps(cut, words, args) if cut.job.workout.sets and cut.job.workout.drop_in else None
    outro = None
    if outros := cut.rj.assets.get("outro"):
        om = probe(outros[0], use_cache=not args.no_cache)
        outro = {"name": om.name, "path": om.path, "hash": om.hash, "duration": round(om.duration, 3),
                 "frames": om.frames, "fps": f"{om.frame_rate.numerator}/{om.frame_rate.denominator}"}
    d = dg.build(cut.rj.name, job_file, cut.job, cut.fps, cut.size, cut.infos, keeps, words,
                 asdict(cut.params), cut.params.min_clip, assets, music, language=tparams.language,
                 rules=dg.SegmentRules.from_job(cut.job),
                 sets=sets, workout=workout, timelapse=timelapse, activity=activity, outro=outro, jumps=jumps)
    text = dg.to_text(d)
    kinds = {k: sum(s.kind == k for s in d.segments) for k in ("speech", "nonspeech", "untranscribed", "set", "work")}
    retakes = sum(1 for s in d.segments if s.retake_of)
    print(f"\ndigest {d.hash}: {len(d.segments)} segments ({kinds['speech']} speech, "
          + (f"{kinds['set']} exercise sets, " if kinds["set"] else "")
          + (f"{kinds['work']} work (timelapse), " if kinds["work"] else "") + f"{kinds['nonspeech']} no speech, "
          f"{kinds['untranscribed']} not transcribed), {retakes} possible retake(s), "
          f"{len(d.assets)} asset(s), ~{len(text) // 4} tokens")
    if args.dry_run or args.show:
        print("\n" + text)
    if args.dry_run:
        print("dry run: nothing written")
        return 0
    js, md, new = dg.save(d)
    plan_path, _ = project.next_version(dg.folder(d.name), f"{d.name}_plan", ".json")
    print(f"{'wrote' if new else 'same content as'} {md}")
    print(f"      {js.name} (exact frames: the build uses these)")
    print(f"next: write the plan to {plan_path} (schema: docs/plan_schema.md), "
          f"then python -m vedit plan {plan_path.relative_to(project.root()).as_posix()}")
    return 0


def _activity(cut: Cut, args: argparse.Namespace) -> list:
    """Per source: (start s, end s) -> (motion, change) from its keyframes (vedit.motion, cached)."""
    from vedit import motion as mo
    print("\ntimelapse: reading how much moves in each source (keyframes, cached)")
    out = []
    for m in cut.infos:
        print(f"\r  {m.name} ...          ", end="", flush=True)
        kf = mo.keyframes(m, use_cache=not args.no_cache)
        out.append(lambda a, b, kf=kf: mo.activity(kf, a, b))
    print("\r  done" + " " * 30)
    return out


def _find_sets(cut: Cut, words: list, args: argparse.Namespace) -> list[list]:
    """Exercise sets (vedit.motion) in the wordless stretches of every source."""
    from vedit import motion as mo
    rules = dg.SegmentRules()
    out = []
    print("\nworkout: looking for exercise sets in the stretches without speech")
    for m, ws in zip(cut.infos, words):
        rate = m.frame_rate or cut.fps
        spoken = [(int(g[0].start * rate), int(g[-1].end * rate) + 1) for g in dg.sentences(ws, rules)] if ws else []
        stretches = mo.wordless_stretches(spoken, m.frames or 0, round(cut.job.workout.min_set * rate),
                                          round(rules.edge * rate))
        if not stretches:
            out.append([])
            continue
        label = f"  {m.name}"
        fr = mo.frames(m, use_cache=not args.no_cache, on_progress=lambda x, label=label: print(
            f"\r{label}  reading motion {x * 100:5.1f}%", end="", flush=True))
        found = [s for st in stretches for s in mo.find_sets(fr, st, rate)]
        print(f"\r{label}: {len(found)} set(s)" + "".join(
            f"\n    {fmt_hms(s.a / float(rate))}-{fmt_hms(s.b / float(rate))}  ~{s.reps} reps of {s.period:g}s"
            for s in found) + " " * 20)
        out.append(found)
    return out


def _find_jumps(cut: Cut, words: list, args: argparse.Namespace) -> list[dict]:
    """Drop-in jumps (vedit.dropin) in the stretch of every source before he first speaks."""
    from vedit import dropin as di
    rules = dg.SegmentRules()
    found: list = []
    print("\ndrop-in: looking for a jump before the first words of each clip (and the empty room)")
    for si, (m, ws) in enumerate(zip(cut.infos, words)):
        rate = m.frame_rate or cut.fps
        sentences = dg.sentences(ws, rules) if ws else []
        first = int(sentences[0][0].start * rate) - round(rules.edge * rate) if sentences else (m.frames or 0)
        end = min(first, round(di.SEARCH * rate), m.frames or 0)
        if end < round(1.5 * rate):
            continue
        try:
            found += di.find_jumps(m, (0, end), si, use_cache=not args.no_cache)
        except RuntimeError as e:  # a model that cannot load, a decode error: the digest goes on without it
            print(f"  ! {m.name}: drop-in search failed ({e})")
    di.number(found)
    if not found:
        print("  no jump found")
    for j in found:
        print(f"  {j.id}: {cut.infos[j.source].name} @{fmt_hms(j.contact / float(cut.infos[j.source].frame_rate or cut.fps))}")
    return [di.jump_to_dict(j) for j in found]


def _plan_and_digest(path: Path) -> tuple[pl.Plan, dg.Digest]:
    p = pl.load_plan(path)
    return p, dg.load(pl.plan_name(path), p.digest)


def _review(path: Path, p: pl.Plan, d: dg.Digest, r: pl.Check) -> None:
    """The plan as a table for the user's review."""
    fps = d.frame_rate
    sec = lambda f: f / float(fps)  # noqa: E731
    print(f"\nplan {path.name} (digest {p.digest})" + (f": {p.title}" if p.title else ""))
    print(f"story: {p.story}")
    flagged = {x.id: x.note for x in p.low_confidence}
    if p.drop_in and r.drop_in_frames:
        lead, fall, landing = r.drop_in_frames
        j = d.jump(p.drop_in.jump)
        src = d.sources[j.source]
        plate = j.plate(p.drop_in.plate)
        how = "its shot" if plate.matches else f"a still, light x{max(plate.gain, key=lambda g: abs(g - 1)):.2f}"
        print(f"\ndrop-in {j.id}: {sec(lead):.1f}s empty room ({plate.id}, {how}) + {sec(fall):.2f}s fall "
              f"(gravity) + {sec(landing):.2f}s landing from {src.name} @{fmt_hms(j.contact / float(parse_fps(src.fps)))}"
              f" = {sec(lead + fall + landing):.1f}s first: {p.drop_in.reason}")
    print(f"\n {'#':>2}  {'time':>7}  {'dur':>5}  id    {'role':<9} {'zoom':<8} text")
    for i, pc in enumerate(r.placed, 1):
        seg = d.segment(pc.id)
        if seg.kind == "set":
            text = f"[set ~{seg.reps} reps: {pl.describe_show(pc)}]"
        elif seg.kind == "work":
            text = f"[work {d.sources[seg.source].name}: {pl.describe_show(pc)}]"
        else:
            text = seg.text if seg.kind == "speech" else f"[{'no speech' if seg.kind == 'nonspeech' else 'not transcribed'}]"
        if pc.show == pl.TEASER:
            text = "[hook] " + text
        if len(text) > 60:
            text = text[:57] + "..."
        mark = " ?" if pc.id in flagged else ""
        print(f" {i:>2}  {fmt_hms(sec(pc.rec_in)):>7}  {sec(pc.rec_out - pc.rec_in):4.1f}s  {pc.id}  "
              f"{pc.role[:9]:<9} {pl.describe_zoom(pc.zoom):<8} {text}{mark}")
        print(f"{'':>34}why: {pc.reason}")
    if p.cut:
        print("\ncut:")
        for c in p.cut:
            ids = pl.expand_ids(c.ids, d)
            print(f"  {pl._ranges(ids, d):<16} {c.reason}")
    if p.broll:
        by_id = {pc.id: pc for pc in r.placed if pc.show != pl.TEASER}
        print("\nb-roll:")
        for b in p.broll:
            a = d.asset(b.asset)
            at = by_id.get(b.over)
            when = f"@{fmt_hms(sec(at.rec_in) + b.offset)}" if at else ""
            print(f"  {b.asset} {a.name if a else '?'} over {b.over} {when} ({b.fit}): {b.reason}")
    if p.music_changes:
        at_id = {pc.id: pc for pc in r.placed if pc.show != pl.TEASER}
        print("\nmusic: the next track of assets.music starts at "
              + ", ".join(f"{sid} (@{fmt_hms(sec(at_id[sid].rec_in))})" if sid in at_id else sid
                          for sid in p.music_changes))
    if p.timer:
        at_id = {pc.id: pc for pc in r.placed if pc.show != pl.TEASER}
        where = lambda sid: f"{sid} (@{fmt_hms(sec(at_id[sid].rec_in))})" if sid in at_id else sid  # noqa: E731
        print(f"\ntimer (total white, rest red): from {where(p.timer.start)} until "
              + (where(p.timer.end) if p.timer.end else "the end"))
    if p.titles:
        by_id = {pc.id: pc for pc in r.placed if pc.show != pl.TEASER}
        print("\ntitles:")
        for t in p.titles:
            at = by_id.get(t.over)
            when = f"@{fmt_hms(sec(at.rec_in) + t.offset)}" if at else ""
            long = f"{t.duration:g}s" if t.duration else "to the segment end" + (
                " + hold" if p.hold_end and p.segments[-1].id == t.over else "")
            if t.on_word:
                when = f"on '{t.on_word}'" + (f" +{t.offset:g}s" if t.offset else "")
            if t.part:
                when = f"on its {t.part} part" + (f" +{t.offset:g}s" if t.offset else "")
                long = f"{t.duration:g}s" if t.duration else f"to the end of the {t.part} part"
            if t.until:
                long = f"until the end of {t.until}" + (" + hold" if p.hold_end and p.segments[-1].id == t.until else "")
            extra = (f", at {t.y:.0%} of the height" if t.y is not None else "") + (
                ", he passes under it and stands in front (cut-out above it)" if t.behind else "")
            print(f"  \"{t.text}\" ({t.size}) over {t.over} {when}, {long}{extra}: {t.reason}")
            if t.sub:
                print(f"     + under it \"{t.sub}\" from +{t.sub_offset:g}s to the title's end")
    if p.hold_end:
        what = "of black" if p.hold == "black" else "holding the last frame"
        print(f"\nend: {p.hold_end:g}s {what} after the last segment")
    if p.broll_wanted:
        by_id = {pc.id: pc for pc in r.placed if pc.show != pl.TEASER}
        print("\nb-roll opportunities (no material yet):")
        for w in p.broll_wanted:
            at = by_id.get(w.over)
            when = f"@{fmt_hms(sec(at.rec_in) + w.offset)}" if at else ""
            state = "approved, placeholder" if w.approved else "proposed"
            print(f"  {w.id} over {w.over} {when} {w.seconds:g}s [{state}]: {w.show}")
            print(f"{'':>6}why: {w.why}" + (f"   stock: \"{w.query}\"" if w.query else ""))
    if p.hook:
        print(f"\nhook: {', '.join(p.hook.ids)} first ({p.hook.zoom}): {p.hook.reason}")
    if flagged:
        print("\nlow confidence (please check):")
        for sid, note in flagged.items():
            print(f"  {sid}: {note}")
    if p.notes:
        print(f"\nnotes: {p.notes}")
    if r.outro_frames:
        print(f"\noutro: {d.outro['name']} {sec(r.outro_frames):.1f}s after the last segment, with its own sound")
    target = f" (target {d.target_duration:g}s)" if d.target_duration else ""
    print(f"\ntotal {fmt_hms(sec(r.frames))}{target}, {len(r.placed)} segments used, {len(r.cut_ids)} cut, "
          "before beat sync")
    for w in r.warnings:
        print(f"  ! {w}")
    for e in r.errors:
        print(f"  ERROR {e}")
    print("plan OK: build with python -m vedit build " + _rel(path) if r.ok else
          f"plan has {len(r.errors)} error(s): fix them (or write a revision) before building")


def _rel(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(project.root()).as_posix()
    except ValueError:
        return str(path)


def cmd_plan(args: argparse.Namespace) -> int:
    path = Path(args.plan)
    p, d = _plan_and_digest(path)
    if args.rebase:
        return _rebase(path, p, d, args)
    if args.revise:
        rev_path = Path(args.revise)
        rev = pl.load_revision(rev_path)
        for other in sorted(path.parent.glob(f"{pl.plan_name(path)}_plan_v*.json")):
            prev = json.loads(other.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and prev.get("revised_from") == path.name and prev.get("revision") == rev_path.name:
                print(f"{rev_path.name} was already applied to {path.name}: see {other.name}")
                return 1
        new, log = pl.apply_revision(p, rev)
        new.revised_from, new.revision = path.name, rev_path.name
        r = pl.check(new, d)
        print(f"revision {rev_path.name} on {path.name}" + (f": {rev.request}" if rev.request else ""))
        for line in log:
            print(f"  {line}")
        if not r.ok:
            _review(path, new, d, r)
            print("revision NOT saved: the revised plan has errors")
            return 1
        out, _ = project.next_version(path.parent, f"{pl.plan_name(path)}_plan", ".json")
        if not args.dry_run:
            project.write_new(out, json.dumps(new.model_dump(exclude_none=True), indent=1, ensure_ascii=False))
        _review(out, new, d, r)
        print(("dry run: not written " if args.dry_run else "wrote ") + str(out))
        return 0
    r = pl.check(p, d)
    _review(path, p, d, r)
    return 0 if r.ok else 1


def _rebase(path: Path, p: pl.Plan, d: dg.Digest, args: argparse.Namespace) -> int:
    """Move a plan onto a newer digest of the same job when its segments are unchanged."""
    folder = path.parent
    name = pl.plan_name(path)
    if args.rebase == "latest":
        found = sorted(folder.glob(f"{name}_digest_*.json"), key=lambda f: f.stat().st_mtime)
        if not found:
            raise ValueError(f"no digest in {folder}")
        h = found[-1].stem.rsplit("_", 1)[-1]
    else:
        h = args.rebase
    if h == p.digest:
        print(f"{path.name} already uses digest {h}")
        return 0
    new_d = dg.load(name, h)
    problems = pl.rebase_problems(p, d, new_d)
    if problems:
        print(f"cannot move {path.name} from digest {p.digest} to {h} (segments differ): re-plan instead")
        for x in problems[:12]:
            print(f"  {x}")
        return 1
    for x in pl.rebase_text_changes(d, new_d):
        print(f"  text: {x}")
    new = p.model_copy(deep=True)
    new.digest, new.revised_from, new.revision = h, path.name, f"rebase {p.digest} -> {h}"
    r = pl.check(new, new_d)
    out, _ = project.next_version(folder, f"{name}_plan", ".json")
    if r.ok and not args.dry_run:
        project.write_new(out, json.dumps(new.model_dump(exclude_none=True), indent=1, ensure_ascii=False))
    _review(out, new, new_d, r)
    if not r.ok:
        print("NOT saved: the plan has errors on the new digest")
        return 1
    print(("dry run: not written " if args.dry_run else "wrote ") + str(out))
    return 0


def _plan_cut(args: argparse.Namespace, p: pl.Plan, d: dg.Digest) -> tuple[Cut, list[pl.Placed]]:
    """The plan's timeline (V1 + b-roll) as a Cut, so beat sync, zooms, music and subtitles apply as usual."""
    if d.job_file and Path(d.job_file).exists():
        job_path = Path(d.job_file)
        job = jobmod.load_job(job_path)
    else:
        job_path = None
        job = jobmod.Job(sources=[s.path for s in d.sources], format=d.format, name=d.name)
    if args.link:
        job.edit_copies.link = args.link
    if args.profile:
        job.edit_copies.profile = args.profile
    rj = jobmod.resolve(job, job_path)
    rj.name = d.name
    infos = []
    for s in d.sources:
        m = probe(Path(s.path), use_cache=not args.no_cache)
        if m.hash != s.hash:
            raise ValueError(f"{s.name} changed since the digest was made: run 'vedit digest' again and re-plan")
        infos.append(m)
    assets = {}
    for a in d.assets:
        m = probe(Path(a.path), use_cache=not args.no_cache)
        if m.hash != a.hash:
            raise ValueError(f"asset {a.id} {a.name} changed since the digest was made")
        assets[a.id] = m
    if any(w.approved for w in p.broll_wanted):  # approved b-roll without material: placeholder cards
        from vedit import placeholder as ph
        size = tuple(d.size)
        for w in p.broll_wanted:
            if w.approved:
                assets[w.id] = probe(ph.render_card(d.name, w.id, w.show, size))
        p = pl.with_placeholders(p)
        print(f"b-roll placeholders: {', '.join(w.id for w in p.broll_wanted if w.approved)} "
              "(cards until the material is in; deliver refuses them)")
    linked = _linked_media(infos, job.edit_copies)
    zstyle = _zoom_style(job, args, "off")
    zp = zm.ZoomParams.from_preset(zstyle if zstyle != "off" else "subtle")
    outro = None
    if d.outro:
        outro = probe(Path(d.outro["path"]), use_cache=not args.no_cache)
        if outro.hash != d.outro["hash"]:
            raise ValueError(f"outro {outro.name} changed since the digest was made")
    voice = _voice_gains(p, d, infos, job)
    drop = None
    if p.drop_in:
        from vedit import dropin as di
        drop = di.prepare(d, p.drop_in, infos, linked, use_cache=not args.no_cache)
    tl, placed = pl.build_timeline(p, d, linked, assets, punch=zp.punch,
                                   push_to=zp.push_to if zp.push_to > 1 else 1.06, voice_db=voice,
                                   outro=outro, outro_db=job.outro.volume_db, drop_in=drop)
    params = sil.SilenceParams(**d.silence)
    report_sources = [{"path": m.path, "hash": m.hash, "fps": m.fps, "frames": m.frames, "linked": k.path}
                      for m, k in zip(infos, linked)]
    ending = None
    if p.titles or p.hold_end:
        pre = {x.id: x for x in placed if x.show != pl.TEASER}
        titles = []
        for t in p.titles:
            x = pre[t.over]
            if t.part:  # a part of an exercise set: its own V1 clip
                clip = next(c for c in tl.track("V1") if c.name == f"{t.over}_{t.part}")
                in_clip, seg_len = 0, clip.duration
            else:
                clip = next(c for c in tl.track("V1") if c.rec_in <= x.rec_in < c.rec_out)
                end = pre[t.until].rec_out if t.until else x.rec_out  # until: to the end of that later segment
                in_clip, seg_len = x.rec_in - clip.rec_in, end - x.rec_in
            last = (t.until or t.over) == p.segments[-1].id and not d.outro
            titles.append({"text": t.text, "clip": clip.name, "in_clip": in_clip,
                           "seg_len": seg_len, "offset": round(t.offset * d.frame_rate),
                           "duration": round(t.duration * d.frame_rate) if t.duration else None,
                           "last": last, "on_word": t.on_word,
                           "sub": t.sub, "sub_offset": round(t.sub_offset * d.frame_rate),
                           "y": t.y, "behind": bool(t.behind),
                           })
        ending = {"hold": round(p.hold_end * d.frame_rate), "hold_mode": p.hold, "titles": titles}
    changes = [next(x.rec_in for x in placed if x.id == sid and x.show != pl.TEASER)
               for sid in p.music_changes] or None
    timer = None
    if p.timer and job.workout.timer:
        def anchor(sid: str) -> tuple[str, int]:
            x = next(x for x in placed if x.id == sid and x.show != pl.TEASER)
            clip = next(c for c in tl.track("V1") if c.rec_in <= x.rec_in < c.rec_out)
            return clip.name, x.rec_in - clip.rec_in
        timer = {"start": anchor(p.timer.start), "end": anchor(p.timer.end) if p.timer.end else None,
                 "sets": [(s.source, *s.span) for s in d.segments if s.kind == "set"]}
    print(f"plan: {len(p.segments)} segments -> {len(tl.track('V1'))} clips on V1"
          + (f", {len(p.broll)} b-roll" if p.broll else "") + f", {fmt_hms(tl.duration / float(d.frame_rate))}")
    return Cut(job, job_path, rj, params, d.frame_rate, tuple(d.size), infos, linked, tl, report_sources, ending,
               changes, timer), placed


VOICE_MAX_DB = 30.0  # Resolve's clip volume limit


def _loudness(path: str, ranges: list[tuple[float, float]]) -> float | None:
    """Integrated loudness (LUFS) of these seconds of a file's first audio stream, or None (silence / error)."""
    import re
    import subprocess

    from vedit.tools import find_exe
    sel = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in ranges)
    r = subprocess.run([find_exe("ffmpeg"), "-nostdin", "-v", "info", "-i", path, "-vn", "-map", "0:a:0",
                        "-af", f"aselect='{sel}',asetpts=N/SR/TB,ebur128=framelog=quiet", "-f", "null", "-"],
                       capture_output=True, text=True)
    hits = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", r.stderr)
    if not hits or hits[-1] == "-inf":
        return None
    v = float(hits[-1])
    return v if v > -70 else None


def _voice_gains(p: pl.Plan, d: dg.Digest, infos: list[MediaInfo], job: jobmod.Job) -> dict[int, float]:
    """Gain (dB) on the sound of each source's spoken clips: job.voice_db, plus what brings the speech the
    plan uses in that source to job.voice_lufs (when set)."""
    if not job.voice_lufs and not job.voice_db:
        return {}
    by_src: dict[int, list[tuple[float, float]]] = {}
    for s in p.segments:
        seg = d.segment(s.id)
        if seg.kind not in ("speech", "nonspeech"):
            continue
        rate = infos[seg.source].frame_rate or d.frame_rate
        by_src.setdefault(seg.source, []).extend((float(a / rate), float(b / rate)) for a, b in seg.clips)
    out = {}
    if by_src and job.voice_lufs is not None:
        print(f"\nvoice: bringing the speech of each source to {job.voice_lufs:g} LUFS"
              + (f" ({job.voice_db:+g} dB on top)" if job.voice_db else ""))
    for si, ranges in sorted(by_src.items()):
        gain = job.voice_db
        if job.voice_lufs is not None:
            lufs = _loudness(infos[si].path, ranges)
            if lufs is None:
                print(f"  ! {infos[si].name}: no measurable speech, {gain:+g} dB")
            else:
                gain += job.voice_lufs - lufs
                print(f"  {infos[si].name}: {lufs:.1f} LUFS -> {min(gain, VOICE_MAX_DB):+.1f} dB")
        out[si] = round(min(gain, VOICE_MAX_DB), 1)
    return out


def cmd_build(args: argparse.Namespace) -> int:
    path = Path(args.plan)
    p, d = _plan_and_digest(path)
    r = pl.check(p, d)
    if not r.ok:
        _review(path, p, d, r)
        print("not built: the plan has errors")
        return 1
    for w in r.warnings:
        print(f"  ! {w}")
    cut, placed = _plan_cut(args, p, d)
    words_by_source = _cached_words(cut, args)
    words, dropped, arranged = _arrange(cut, args, words_by_source)
    # only words inside the segments the plan uses count as lost
    spans = [(cut.linked[d.segment(x.id).source].path, d.segment(x.id).span,
              cut.linked[d.segment(x.id).source].frame_rate or d.frame_rate) for x in p.segments]
    dropped = [w for w in dropped if any(w.source == src and a <= w.src_start * rate < b for src, (a, b), rate in spans)]
    extra = {"plan": {"file": str(path.resolve()), "digest": p.digest, "title": p.title, "story": p.story,
                      "segments": [asdict(x) for x in placed],
                      "cut": [{"ids": pl.expand_ids(c.ids, d), "reason": c.reason} for c in p.cut],
                      "broll": [b.model_dump() for b in p.broll],
                      "titles": [t.model_dump() for t in p.titles], "hold_end": p.hold_end,
                      "music_changes": p.music_changes,
                      "timer": p.timer.model_dump() if p.timer else None,
                      "drop_in": p.drop_in.model_dump() if p.drop_in else None,
                      "low_confidence": [x.model_dump() for x in p.low_confidence]}}
    return _write_timeline(cut, args, words, dropped, arranged, "edit", extra)


# ---------------------------------------------------------------- preview + report


def _load_report(path: Path) -> dict:
    path = Path(path).with_suffix(".json")
    if not path.exists():
        raise ValueError(f"no timeline report {path} (give the .json written next to the .fcpxml)")
    return json.loads(path.read_text(encoding="utf-8"))


def _load_timeline(js: Path) -> tuple[dict, Timeline, dict[str, MediaInfo]]:
    """(report, timeline, media by path) of a written timeline; refuses media changed since."""
    r = _load_report(js)
    lay = r.get("layout")
    if not lay:
        raise ValueError(f"{js.name} has no clip layout (written before milestone 7): write the timeline again")
    media = {}
    for c in lay["clips"]:
        if c["media"] not in media:
            m = probe(Path(c["media"]))
            if m.hash != c["hash"]:
                raise ValueError(f"{m.name} changed since the timeline was written")
            media[c["media"]] = m
    return r, timeline_from_dict(lay, media), media


def _preview(js: Path, yes: bool, long_side: int = pv.LONG_SIDE, dry_run: bool = False) -> int:
    js = Path(js).with_suffix(".json")
    r, tl, media = _load_timeline(js)
    files = rp.outputs_for(js)
    out = files["preview"]
    if out.exists():
        print(f"preview exists: {out} (not overwritten)")
        return 1
    has_layer = any(c.name == "captions" for c in tl.clips)
    srt = files["subtitles"] if not has_layer and files["subtitles"].exists() else None
    w, h = pv.preview_size(tl, long_side)
    ps = pv.pieces(tl)
    proxied = sum(1 for m in media.values() if pv.play_path(m) != m.path)
    print(f"\npreview: {w}x{h}, {fmt_hms(tl.duration / float(tl.fps))}, {len(ps)} pieces, "
          f"{len(media)} media ({proxied} read from proxies)"
          + (", SRT burned in (no caption layer)" if srt else "") + f" -> {out.name}")
    if dry_run:
        print("dry run: nothing rendered")
        return 0
    if not (yes or _confirm("Render the low-res preview now?")):
        print("preview NOT rendered (confirm interactively, or pass --yes)")
        return 0
    started = time.time()
    cues = [(c["start"], c["end"], c["text"]) for c in r.get("cues", [])] if srt else None
    timer = r.get("timer") if not any(c.name == "timer" for c in tl.clips) else None  # not rendered: draw it
    pv.render(tl, out, srt=srt, srt_style=(r.get("captions") or {}).get("style"), cues=cues, timer=timer,
              long_side=long_side,
              on_progress=lambda stage, x: print(
        f"\r  {stage:7s} {x * 100:5.1f}%", end="", flush=True))
    print(f"\r  rendered in {time.time() - started:.0f}s, {_size(out.stat().st_size)}          ")
    print(f"wrote {out}")
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    return _preview(Path(args.timeline), args.yes, args.long_side, args.dry_run)


def cmd_dropin(args: argparse.Namespace) -> int:
    """A short low-res demo of each drop-in jump of a digest (or of a plan's digest): the user picks one."""
    from vedit import dropin as di
    path = Path(args.file)
    data = json.loads(path.read_text(encoding="utf-8"))
    d = dg.load(pl.plan_name(path), data["digest"]) if "story" in data else dg.Digest.from_dict(data)
    then = args.then
    if not then and "story" in data:  # a plan: the demo cuts to its first line, as the build will
        then = next((x["id"] for x in data["segments"] if getattr(d.segment(x["id"]), "kind", "") == "speech"), None)
    picked = data.get("drop_in") if "story" in data else None
    if then and (d.segment(then) is None or not d.segment(then).clips):
        raise ValueError(f"--then {then}: not a segment of digest {d.hash}")
    if not d.jumps:
        print(f"digest {d.hash} has no drop-in jump (none found before he first speaks; job workout.drop_in)")
        return 1
    want = [x.strip() for x in args.jump.split(",")] if args.jump else [j["id"] for j in d.jumps]
    infos, linked = [], []
    for s_ in d.sources:
        m = probe(Path(s_.path), use_cache=not args.no_cache)
        if m.hash != s_.hash:
            raise ValueError(f"{s_.name} changed since the digest was made: run 'vedit digest' again")
        infos.append(m)
    out_dir = project.project_dir("output") / d.name
    fps = d.frame_rate
    for jid in want:
        j = d.jump(jid)
        if j is None:
            raise ValueError(f"{jid} is not a jump of digest {d.hash} ({', '.join(x['id'] for x in d.jumps)})")
        pid, seconds, mine = _demo_choice(picked, jid, args.plate, args.seconds)
        plate = j.plate(pid)
        m = infos[j.source]
        rate = m.frame_rate or fps
        nxt = d.segment(then) if then else min(
            (x for x in d.segments if x.source == j.source and x.kind == "speech" and x.clips
             and x.clips[0][0] >= j.settle), key=lambda x: x.clips[0][0], default=None)
        after = f"then {nxt.id} \"{nxt.text[:40]}...\"" if nxt else "then 1 s more of the clip"
        out, _ = project.next_version(out_dir, f"{d.name}_entrada_{jid}", ".mp4")
        print(f"\n{jid}{' (in the plan)' if mine else ''}: contact {fmt_hms(j.contact / float(rate))} in {m.name}, "
              f"plate {plate.id}, fall {seconds:g}s, {after} -> {out.name}")
        if args.dry_run:
            continue
        if not (args.yes or _confirm(f"Render the demo of {jid} (light: a few seconds, plus the cutout once)?")):
            print("  not rendered (confirm, or pass --yes)")
            continue
        pdi = pl.PlanDropIn(jump=jid, reason="demo", seconds=seconds, plate=plate.id)
        drop = di.prepare(d, pdi, infos, infos, use_cache=not args.no_cache)
        tl = Timeline(f"{d.name}_entrada_{jid}", fps, d.size[0], d.size[1])
        rec = di.place(tl, drop)
        if nxt:  # the cut to "Hoy es el día..." as the build makes it
            nm = infos[nxt.source]
            a = nxt.clips[0][0]
            n = min(round(2.5 * fps), round(Fraction(nxt.clips[0][1] - a) * fps / (nm.frame_rate or fps)))
            tl.clips.append(Clip(nm, "V1", rec, n, src_in=a, name=nxt.id))
        else:
            land = next(c for c in tl.clips if c.name == di.LANDING)
            land.duration += round(fps)
        project.check_writable(out).parent.mkdir(parents=True, exist_ok=True)
        pv.render(tl, out, long_side=args.long_side, on_progress=lambda stage, x: print(
            f"\r  rendering {stage:7s} {x * 100:5.1f}%", end="", flush=True))
        print(f"\r  wrote {out}" + " " * 20)
    if not args.dry_run and picked:
        print(f"\nthe plan uses {picked['jump']}; another one (or none): a revision "
              "{\"op\": \"set\", \"field\": \"drop_in\", \"value\": {...} | null} (docs/plan_schema.md)")
    elif not args.dry_run:
        print("\npick one for the plan: \"drop_in\": {\"jump\": \"J1\", \"reason\": \"...\"} (docs/plan_schema.md)")
    return 0


def _demo_choice(picked: dict | None, jid: str, plate: str | None, seconds: float | None
                 ) -> tuple[str | None, float, bool]:
    """(plate, fall seconds, is the plan's jump) for the demo of `jid`: the options given, else the
    plan's own plate and fall for the jump it uses, else the jump's best plate and the default fall."""
    mine = bool(picked) and picked.get("jump") == jid
    own = picked if mine else {}
    return (plate or own.get("plate"),
            seconds if seconds is not None else own.get("seconds") or pl.PlanDropIn.model_fields["seconds"].default,
            mine)


def cmd_storyboard(args: argparse.Namespace) -> int:
    from vedit import storyboard as sb

    path = Path(args.plan)
    p, d = _plan_and_digest(path)
    out = path.with_name(path.stem + "_storyboard.png")
    if out.exists():
        print(f"storyboard exists: {out} (not overwritten)")
        return 0
    started = time.time()
    sb.render(p, d, out)
    print(f"wrote {out} ({len(p.segments)} tiles, {time.time() - started:.0f}s)")
    return 0


def cmd_thumbnail(args: argparse.Namespace) -> int:
    """Candidate frames for the thumbnail (contact sheet), or the final thumbnail from a picked one."""
    from vedit import thumbnail as th

    path = Path(args.plan)
    p, d = _plan_and_digest(path)
    # <name>_miniaturas_v003.png/.json for plan v003 (not "<name>_plan_v003_...json": plans are globbed by that)
    tag = path.stem.rsplit("_plan_", 1)[-1] if "_plan_" in path.stem else path.stem
    sheet = path.with_name(f"{d.name}_miniaturas_{tag}.png")
    listing = sheet.with_suffix(".json")
    if not args.pick:
        if sheet.exists():
            print(f"candidates exist: {sheet} (not overwritten)")
            return 0
        started = time.time()
        cands = th.candidates(p, d, args.n, on_progress=lambda x: print(f"\r  scoring {x * 100:5.1f}%", end="",
                                                                       flush=True))
        print()
        if not cands:
            raise ValueError("no speech segment to take a frame from")
        th.contact_sheet(cands, sheet)
        project.write_new(listing, json.dumps(th.to_json(cands), indent=1, ensure_ascii=False))
        for c in cands:
            print(f"  C{c.n}  {c.id} @{fmt_hms(c.seconds)} {Path(c.path).name}  score {c.score:.2f}"
                  + ("  face" if c.face else "") + ("  eyes" if c.eyes else "") + f"  \"{c.text[:50]}\"")
        print(f"wrote {sheet} ({time.time() - started:.0f}s)\nnext: vedit thumbnail {path.as_posix()} "
              "--pick C<n> --text \"...\"")
        return 0
    if not args.text:
        raise ValueError("--pick needs --text (the thumbnail's words)")
    if not listing.exists():
        raise ValueError(f"no candidates yet: run 'vedit thumbnail {path}' first")
    cands = json.loads(listing.read_text(encoding="utf-8"))
    n = int(args.pick.upper().lstrip("C"))
    c = next((x for x in cands if x["n"] == n), None)
    if c is None:
        raise ValueError(f"no candidate C{n} (there are {len(cands)})")
    kinds = [args.kind] if args.kind else ["cover" if d.size[1] > d.size[0] else "youtube"]
    if args.kind == "both":
        kinds = ["youtube", "cover"]
    folder = project.project_dir("output") / d.name
    for kind in kinds:
        stem = f"{d.name}_miniatura" + ("" if kind == "youtube" else "_portada")
        out, _ = project.next_version(folder, stem, ".png")
        face = tuple(c["face"]) if c.get("face") else None
        made = th.compose(c["path"], c["seconds"], args.text, kind, out, face)
        print(f"wrote {made} ({th.SIZES[kind][0]}x{th.SIZES[kind][1]}, {made.stat().st_size / 1e6:.1f} MB)")
    return 0


def cmd_workout_job(args: argparse.Namespace) -> int:
    from vedit import workout_job as wj

    folder = Path(args.folder)
    if not folder.is_dir():
        raise ValueError(f"not a folder: {folder}")
    music = Path(args.music)
    if not music.is_file():
        raise ValueError(f"music file not found: {music}")
    _check_track(str(music), False)  # a copyright note in its credits file: refused
    clips, pics = wj.day_files(folder)
    name, text = wj.job_text(folder, music, args.focus)
    print(f"{name}: {len(clips)} clip(s), {len(pics)} picture(s), workout track {music.name}")
    for c in clips:
        print(f"  clip    {c.name}")
    for p in pics:
        print(f"  picture {p.name}")
    if args.dry_run:
        print("\n" + text)
        return 0
    path = wj.write_job(folder, music, args.focus)
    print(f"wrote {path}\nnext: python -m vedit digest {path.relative_to(project.root()).as_posix()}")
    return 0


def cmd_vlog_job(args: argparse.Namespace) -> int:
    from vedit import vlog_job as vj
    from vedit.probe import probe

    music = Path(args.music).resolve()
    if not music.is_file():
        raise ValueError(f"music file not found: {music}")
    _check_track(str(music), False)  # a copyright note in its credits file: refused
    files = vj.clips(args.sources)
    infos = [probe(f) for f in files]
    sizes = [(i.width, i.height) for i in infos if i.width and i.height]
    if not sizes:
        raise ValueError("no clip with a picture size")
    size = vj.native_size(sizes, args.format)
    name = args.name or vj.job_name(files, args.sources)
    text = vj.job_text(files, name, args.format, size, music, args.max_words, args.target)
    total = sum(i.duration for i in infos)
    print(f"{name}: {len(files)} clip(s), {fmt_hms(total)}, {args.format} {size[0]}x{size[1]}, "
          f"{args.max_words} word(s) per caption, music {music.name}")
    for f, i in zip(files, infos):
        print(f"  clip {f.name}  {i.width}x{i.height} {i.fps} fps  {fmt_hms(i.duration)}")
    print(f"  delivery folder: {vj.delivery_folder(files)}")
    if args.dry_run:
        print("\n" + text)
        return 0
    path = vj.write_job(name, text)
    print(f"wrote {path}\nnext: python -m vedit digest {path.relative_to(project.root()).as_posix()}")
    return 0


def cmd_deliver(args: argparse.Namespace) -> int:
    """Resolve files to '<folder>/Archivos de edición', the final video + post text to '<folder>/Export'."""
    import shutil

    from vedit import deliver as dl

    js = Path(args.timeline).with_suffix(".json")
    r, tl, media = _load_timeline(js)
    from vedit import placeholder as ph
    cards = sorted({c.name.split(" ")[0] for c in tl.clips if ph.is_placeholder(c.media.path)})
    if cards:
        raise ValueError(f"the timeline still has b-roll placeholder cards ({', '.join(cards)}): add the material "
                         "(broll_add + wanted_remove) or drop them (wanted_update approved false), then build again")
    files = rp.outputs_for(js)
    folder = Path(args.to).resolve()
    if not folder.is_dir():
        raise ValueError(f"not a folder: {folder}")
    project.register_media_roots([Path(m) for m in media])  # the footage's folder is a media folder
    edit_dir, export_dir = folder / dl.EDIT_DIR, folder / dl.EXPORT_DIR
    project.check_delivery(edit_dir)
    project.check_delivery(export_dir)
    job = r.get("job") or {}
    name = args.name or job.get("name") or js.stem.split("_")[0]
    day = dl.day_number(name) or dl.day_number(folder.name)
    has_layer = any(c.name == "captions" for c in tl.clips)
    has_timer = any(c.name == "timer" for c in tl.clips)  # the rendered timer layer (job workout.timer)
    mus = r.get("music") or {}
    tracks = [x["file"] for x in mus["playlist"]] if mus.get("playlist") else ([mus["file"]] if mus.get("file") else [])
    credits, missing = dl.music_credits(tracks, credits_text)
    stock = dl.stock_credits(sorted({c.media.path for c in tl.clips}), project.project_dir("cache") / "stock")
    credits = "\n\n".join(x for x in (credits, stock) if x)
    post = Path(args.post).read_text(encoding="utf-8") if args.post else None
    thumb = Path(args.thumbnail) if args.thumbnail else None
    if thumb is not None and not thumb.is_file():
        raise ValueError(f"thumbnail not found: {thumb}")
    # youtube: at the camera's size when it is bigger than the timeline (titles and subtitles drawn at it)
    master_size = dl.footage_size(tl) if args.profile == "youtube" else (tl.width, tl.height)
    bigger = master_size != (tl.width, tl.height)
    f = dl.final_for(args.profile, *master_size, float(tl.fps))
    suffix = f"_{args.profile}" if args.profile else ""

    plan: list[tuple[str, Path | None, Path]] = []  # (what, source or None = made here, destination)
    plan.append(("timeline", files["timeline"], dl.free_path(edit_dir, f"{name}.fcpxml")))
    if files["subtitles"].exists():
        plan.append(("subtitles", files["subtitles"], dl.free_path(edit_dir, f"{name}.srt")))
    if has_layer:
        plan.append(("caption layer", files["captions"], dl.free_path(edit_dir, f"{name}_subtitulos.mov")))
    if has_timer:
        plan.append(("timer layer", files["timer"], dl.free_path(edit_dir, f"{name}_timer.mov")))
    from vedit import dropin as di
    moved = {"caption layer": files["captions"], "timer layer": files["timer"]}  # media the FCPXML is repointed for
    for clip_name, what, label in ((di.CUTOUT, "drop-in cutout", "entrada_recorte"),
                                   (di.SHADOW, "drop-in shadow", "entrada_sombra"),
                                   (di.PLATE, "drop-in plate", "entrada_fondo")):
        c = next((c for c in tl.clips if c.name == clip_name), None)
        if c is None or (clip_name == di.PLATE and c.media.kind != "image"):
            continue  # the plate as a shot of the footage: the original, like the other clips
        src = Path(c.media.path)
        plan.append((what, src, dl.free_path(edit_dir, f"{name}_{label}{src.suffix}")))
        moved[what] = src
    from vedit import behind as bh
    for k, c in enumerate((c for c in tl.clips if c.name.startswith(bh.PREFIX + " ")), 1):
        src = Path(c.media.path)  # his cut-out in front of a title
        what = f"cut-out {k}"
        plan.append((what, src, dl.free_path(edit_dir, f"{name}_delante_{k}{src.suffix}")))
        moved[what] = src
    if files["report"].exists():
        plan.append(("report", files["report"], dl.free_path(edit_dir, f"{name}_reporte.md")))
    if credits:
        plan.append(("music credits", None, dl.free_path(edit_dir, "creditos.txt")))
    if args.video_only:  # another platform's final: the Resolve files were delivered with the first one
        plan = []
    final = dl.free_path(export_dir, f"{name}{suffix}.mp4")
    plan.append(("final video", None, final))
    if post is not None or day is not None:
        plan.append(("post text", None, dl.free_path(export_dir, f"descripcion{suffix}.txt")))
    if thumb is not None:
        plan.append(("thumbnail", thumb, dl.free_path(export_dir, f"{name}_miniatura{thumb.suffix.lower()}")))

    secs = tl.duration / float(tl.fps)
    print(f"deliver {js.name} ({fmt_hms(secs)}, {tl.width}x{tl.height} {fps_label(tl.fps)} fps) -> {folder}")
    for what, src, dst in plan:
        print(f"  {what:14s} {dst.parent.name}/{dst.name}" + (f"   <- {src.name}" if src else ""))
    out_size = f.size or master_size
    print(f"  final video: {out_size[0]}x{out_size[1]}" + (f" ({args.profile})" if args.profile else "")
          + (" = the footage's size, above the timeline's" if bigger else "")
          + f", H.264 High {f.level}, 2 passes, {f.video_kbps / 1000:g} Mbps (max {f.max_kbps / 1000:g}), "
          f"AAC {f.audio_kbps} kbps, {f.lufs:g} LUFS; ~{_size(int(secs * (f.video_kbps + f.audio_kbps) * 125))}; "
          + ("subtitles from the caption layer" if has_layer and not bigger else "subtitles drawn in the job's look"
             + (" at that size" if bigger else "")))
    if missing:
        print(f"  ! no music credit for {', '.join(missing)}: add it to descripcion.txt yourself")
    if not has_layer and job.get("style", {}).get("subtitles", True):
        print("  ! no caption layer in this timeline: Resolve gets the .srt only "
              "(build with --captions boxed --yes for the styled layer)")
    if args.dry_run:
        print("dry run: nothing written")
        return 0
    if not (args.yes or _confirm("Render the final video (full size, a few minutes) and write these files?")):
        print("nothing delivered (confirm interactively, or pass --yes)")
        return 0
    started = time.time()
    edit_dir.mkdir(exist_ok=True)
    export_dir.mkdir(exist_ok=True)
    for what, src, dst in plan:
        if src is None:
            continue
        dst = project.check_delivery(dst)
        repoint = [(w, d) for w, _, d in plan if w in moved]
        if what == "timeline" and repoint:
            text = src.read_text(encoding="utf-8")
            for w, layer_dst in repoint:  # a rendered layer / drop-in file pointed at its copy next to the FCPXML
                text = dl.fcpxml_with_layer(text, moved[w], layer_dst)
            with open(dst, "x", encoding="utf-8", newline="") as fh:
                fh.write(text)
        else:
            shutil.copyfile(src, dst)
        print(f"  wrote {dst.parent.name}/{dst.name}")
    if credits and not args.video_only:
        dst = project.check_delivery(next(d for w, _, d in plan if w == "music credits"))
        dst.write_text(credits + "\n", encoding="utf-8")
        print(f"  wrote {dst.parent.name}/{dst.name}")

    work = project.check_writable(project.project_dir("cache") / "deliver" / name)
    if work.exists():
        shutil.rmtree(work)  # leftovers of an interrupted delivery (ours, under cache/)
    work.mkdir(parents=True)
    master = work / "master.mkv"
    mtl = tl
    if bigger:  # the rendered layers are made at the timeline size: draw them again at the master's
        drop = {"captions"} | ({"timer"} if r.get("timer") else set())
        mtl = replace(tl, clips=[c for c in tl.clips if c.name not in drop])
    srt = files["subtitles"] if (bigger or not has_layer) and files["subtitles"].exists() else None
    cues = [(c["start"], c["end"], c["text"]) for c in r.get("cues", [])] if srt else None
    timer = r.get("timer") if not any(c.name == "timer" for c in mtl.clips) else None
    pv.render(mtl, master, srt=srt, srt_style=(r.get("captions") or {}).get("style"), cues=cues, timer=timer,
              quality=pv.MASTER, size=master_size if bigger else None, on_progress=lambda stage, x: print(
                  f"\r  master  {stage:7s} {x * 100:5.1f}%", end="", flush=True))
    print(f"\r  master rendered ({_size(master.stat().st_size)}, {time.time() - started:.0f}s)          ")
    dl.encode_final(master, final, tl.fps.numerator, tl.fps.denominator, f,
                    on_stage=lambda s: print(f"  final   {s}", flush=True))
    shutil.rmtree(work, ignore_errors=True)
    if post is not None or day is not None:
        dst = project.check_delivery(next(d for w, _, d in plan if w == "post text"))
        text = dl.post_text(post, credits) if post is not None else dl.description(day, args.tagline, credits)
        dst.write_text(text, encoding="utf-8")
        print(f"  wrote {dst.parent.name}/{dst.name}")
    chk = dl.check_final(final)
    v, a = chk["video"], chk["audio"]
    print(f"\nwrote {final}")
    print(f"  {v['width']}x{v['height']} {v['codec_name']} {v.get('profile', '')} {v['r_frame_rate']} fps, "
          f"{chk['kbps'] / 1000:.1f} Mbps overall, {a.get('codec_name', 'no audio')} {a.get('sample_rate', '')} Hz, "
          f"{chk['lufs']:.1f} LUFS (peak {chk['true_peak']:.1f} dBTP), {fmt_hms(chk['duration'])}, "
          f"{_size(chk['size'])}, done in {time.time() - started:.0f}s")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    js = Path(args.timeline).with_suffix(".json")
    r = _load_report(js)
    md = rp.outputs_for(js)["report"]
    text = rp.to_markdown(r, js)
    if args.show:
        print(text)
        return 0
    if md.exists():
        print(f"{md} exists (not overwritten; --show prints a fresh one)")
        return 1
    project.write_new(md, text)
    print(f"wrote {md}")
    return 0


# ---------------------------------------------------------------- main


def _add_cut_args(s: argparse.ArgumentParser) -> None:
    s.add_argument("paths", nargs="+", help="one job .yaml, or source video files/folders/patterns")
    s.add_argument("--format", choices=sorted(jobmod.FORMATS), help="timeline format (default: job's, or landscape)")
    s.add_argument("--name", help="output name (default: job name / first file)")
    s.add_argument("--fps", help="timeline frame rate (default: first source)")
    s.add_argument("--pace", choices=sorted(sil.PRESETS), help="silence preset")
    s.add_argument("--threshold", dest="threshold_db", type=float, help="silence level in dB, e.g. -35")
    s.add_argument("--min-silence", type=float, help="shortest silence to cut (s)")
    s.add_argument("--padding", type=float, help="audio kept around speech (s)")
    s.add_argument("--min-clip", type=float, help="drop kept pieces shorter than this (s)")
    s.add_argument("--audio-stream", type=int, help="audio stream to analyse (0 = first)")
    s.add_argument("--link", choices=["original", "copies"], help="timeline points at originals (default) or edit copies")
    s.add_argument("--profile", choices=copies.PROFILES, help="which edit copies to link (default: job's, or proxy)")
    s.add_argument("--reframe", choices=rf.MODES,
                   help="footage of another shape than the timeline: blur (whole picture over a frame-filling copy "
                        "to blur in Resolve), face (fill, follow the face), center, fit (bars). Default: job's style.reframe (blur)")
    s.add_argument("--reframe-zoom", type=float, help="blur: main picture size, 1 = whole picture (default: "
                                                       "job's style.reframe_zoom, 2)")
    s.add_argument("--yes", action="store_true", help="render the caption layer without asking")
    s.add_argument("--dry-run", action="store_true", help="analyse and report, write nothing")
    s.add_argument("--no-cache", action="store_true")


def _add_transcribe_args(s: argparse.ArgumentParser) -> None:
    s.add_argument("--model", help="Whisper model (default: job's, or large-v3-turbo)")
    s.add_argument("--language", help="spoken language, e.g. es, en, or 'auto' (default: job's language)")
    s.add_argument("--device", choices=["auto", "cuda", "cpu"], help="default: auto (GPU if it works)")


def _add_zoom_args(s: argparse.ArgumentParser) -> None:
    s.add_argument("--zooms", choices=["off", *zm.STYLES], help="zoom preset (default: job's style.zooms)")
    s.add_argument("--emphasis", choices=["auto", "words", "loudness", "off"],
                   help="where emphasis zooms come from (default: preset's, auto = words if transcribed)")


def _add_music_args(s: argparse.ArgumentParser) -> None:
    s.add_argument("--music", help="music file (default: the job's assets.music)")
    s.add_argument("--no-music", action="store_true", help="ignore the job's music")
    s.add_argument("--sync", choices=mu.SYNC_MODES, help="move cuts onto beats or bar starts (default: job's style.music_sync)")
    s.add_argument("--music-start", help="seconds into the track, first-beat or first-bar (default: job's, or 0)")
    s.add_argument("--music-volume", type=float, help="music level under speech in dB (default -18)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vedit", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("probe", help="show media properties")
    p.add_argument("paths", nargs="+", help="files, folders, glob patterns, or one job .yaml")
    p.add_argument("--kind", choices=sorted(media.KIND_EXT), default="any", help="file types to pick from folders")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--no-cache", action="store_true")
    p.set_defaults(func=cmd_probe)

    c = sub.add_parser("copies", help="DNxHR edit copies / proxies for smooth playback")
    c.add_argument("paths", nargs="+", help="one job .yaml (sources + b-roll), or video files/folders/patterns")
    c.add_argument("--profile", choices=copies.PROFILES, help="proxy (small, default) or edit (full quality)")
    c.add_argument("--sources-only", action="store_true", help="with a job: skip b-roll")
    c.add_argument("--yes", action="store_true", help="encode without asking")
    c.add_argument("--dry-run", action="store_true", help="show the plan and size estimate only")
    c.set_defaults(func=cmd_copies)

    s = sub.add_parser("silence", help="cut silences -> FCPXML timeline")
    _add_cut_args(s)
    s.set_defaults(func=cmd_silence)

    t = sub.add_parser("transcribe", help="local Whisper transcription with word timings (cached)")
    t.add_argument("paths", nargs="+", help="one job .yaml (its sources), or media files/folders/patterns")
    _add_transcribe_args(t)
    t.add_argument("--show", action="store_true", help="print the transcript")
    t.add_argument("--no-cache", action="store_true", help="transcribe again even if cached")
    t.set_defaults(func=cmd_transcribe)

    u = sub.add_parser("subtitles", help="silence cut + SRT + styled caption layer -> FCPXML")
    _add_cut_args(u)
    _add_transcribe_args(u)
    u.add_argument("--captions", help=f"caption layer preset: {', '.join(captions.CAPTION_PRESETS)}, off "
                                      "(default: job's style.captions)")
    u.add_argument("--max-words", type=int, help="most words per caption, SRT and caption layer (1 = word by word)")
    _add_zoom_args(u)
    _add_music_args(u)
    u.set_defaults(func=cmd_subtitles)

    z = sub.add_parser("zooms", help="silence cut + rule-based zooms -> FCPXML")
    _add_cut_args(z)
    _add_zoom_args(z)
    z.add_argument("--language", help="transcript language to look up in the cache (default: job's)")
    z.add_argument("--model", help="transcript model to look up in the cache (default: job's)")
    z.add_argument("--no-words", action="store_true", help="ignore transcripts; emphasis from loudness only")
    _add_music_args(z)
    z.set_defaults(func=cmd_zooms)

    m = sub.add_parser("music", help="silence cut + cuts on the music's beats + music track -> FCPXML")
    _add_cut_args(m)
    _add_music_args(m)
    _add_zoom_args(m)
    m.add_argument("--language", help="transcript language to look up in the cache (default: job's)")
    m.add_argument("--model", help="transcript model to look up in the cache (default: job's)")
    m.add_argument("--no-words", action="store_true",
                   help="ignore transcripts (no speech protection beyond the padding, no ducking)")
    m.set_defaults(func=cmd_music)

    b = sub.add_parser("beats", help="tempo and beat grid of music files (cached)")
    b.add_argument("paths", nargs="+", help="music files/folders/patterns")
    b.add_argument("--no-cache", action="store_true")
    b.set_defaults(func=cmd_beats)

    g = sub.add_parser("digest", help="segments with IDs + assets: the compact summary the LLM plans from")
    _add_cut_args(g)
    _add_transcribe_args(g)
    g.add_argument("--no-music", action="store_true", help="leave the job's music out of the digest")
    g.add_argument("--show", action="store_true", help="print the digest text")
    g.set_defaults(func=cmd_digest)

    q = sub.add_parser("plan", help="validate an edit plan and show it for review")
    q.add_argument("plan", help="edit_plans/<name>/<name>_plan_vNNN.json")
    q.add_argument("--revise", help="a revision file (list of operations): writes the next plan version")
    q.add_argument("--rebase", nargs="?", const="latest", metavar="HASH",
                   help="move the plan onto a newer digest (default: the newest) if its segments are unchanged")
    q.add_argument("--dry-run", action="store_true", help="with --revise / --rebase: show the result, write nothing")
    q.set_defaults(func=cmd_plan)

    e = sub.add_parser("build", help="timeline from a checked plan (+ beat sync, zooms, music, subtitles) -> FCPXML")
    e.add_argument("plan", help="edit_plans/<name>/<name>_plan_vNNN.json")
    e.add_argument("--link", choices=["original", "copies"], help="timeline points at originals (default) or edit copies")
    e.add_argument("--profile", choices=copies.PROFILES, help="which edit copies to link")
    e.add_argument("--reframe", choices=rf.MODES, help="see 'vedit silence --help'")
    e.add_argument("--reframe-zoom", type=float, help="blur: main picture size, 1 = whole picture (default 2)")
    e.add_argument("--dry-run", action="store_true", help="build and report, write nothing")
    e.add_argument("--no-cache", action="store_true")
    e.add_argument("--language", help="transcript language to look up in the cache (default: job's)")
    e.add_argument("--model", help="transcript model to look up in the cache (default: job's)")
    e.add_argument("--no-words", action="store_true", help="ignore transcripts (no subtitles)")
    e.add_argument("--captions", help=f"caption layer preset: {', '.join(captions.CAPTION_PRESETS)}, off "
                                      "(default: job's style.captions)")
    e.add_argument("--max-words", type=int, help="most words per caption (1 = word by word)")
    e.add_argument("--yes", action="store_true", help="render the caption layer (and --preview) without asking")
    e.add_argument("--preview", action="store_true", help="then render the low-res preview MP4 (asks first)")
    _add_zoom_args(e)
    _add_music_args(e)
    e.set_defaults(func=cmd_build)

    v = sub.add_parser("preview", help="low-res MP4 of a written timeline (check it before Resolve)")
    v.add_argument("timeline", help="output/<name>/<name>_<kind>_vNNN.json (or its .fcpxml)")
    v.add_argument("--long-side", type=int, default=pv.LONG_SIDE,
                   help=f"preview size: long side in px (default {pv.LONG_SIDE})")
    v.add_argument("--yes", action="store_true", help="render without asking")
    v.add_argument("--dry-run", action="store_true", help="show what would be rendered")
    v.set_defaults(func=cmd_preview)

    tn = sub.add_parser("thumbnail", help="thumbnail: candidate frames from a plan, then the final with --pick")
    tn.add_argument("plan", help="edit_plans/<name>/<name>_plan_vNNN.json")
    tn.add_argument("--n", type=int, default=6, help="how many candidates (default 6)")
    tn.add_argument("--pick", help="the chosen candidate, e.g. C3: makes the final thumbnail")
    tn.add_argument("--text", help="the thumbnail's words (3-5 words work best)")
    tn.add_argument("--kind", choices=["youtube", "cover", "both"],
                    help="youtube 1280x720 / cover 1080x1920 (default: by the timeline's orientation)")
    tn.set_defaults(func=cmd_thumbnail)

    dz = sub.add_parser("dropin", help="a short demo of each drop-in jump of a digest (workout intros), to pick one")
    dz.add_argument("file", help="edit_plans/<name>/<name>_digest_<hash>.json (or a plan of it)")
    dz.add_argument("--jump", help="only these jumps, e.g. J2 or J1,J3 (default: all)")
    dz.add_argument("--plate", help="the empty-room shot to use, e.g. P2 (default: the plan's for its jump, "
                    "else each jump's best)")
    dz.add_argument("--seconds", type=float, help="the fall, 0.25-0.5 s (default: the plan's, else 0.4)")
    dz.add_argument("--then", help="the line the demo cuts to, e.g. S006 (default: a plan's first line, "
                                   "else the next line after the jump)")
    dz.add_argument("--long-side", type=int, default=pv.LONG_SIDE, help="demo size (long side px)")
    dz.add_argument("--no-cache", action="store_true", help="cut him out again (ignore cache/dropin/)")
    dz.add_argument("--yes", action="store_true", help="render without asking (a light render)")
    dz.add_argument("--dry-run", action="store_true", help="say what would be rendered, write nothing")
    dz.set_defaults(func=cmd_dropin)

    y = sub.add_parser("storyboard", help="a plan as a picture: one frame per segment (review before building)")
    y.add_argument("plan", help="edit_plans/<name>/<name>_plan_vNNN.json")
    y.set_defaults(func=cmd_storyboard)

    j = sub.add_parser("workout-job", help="a workout job (jobs/dia<N>.yaml) from a day's folder")
    j.add_argument("folder", help="the day's footage folder, e.g. 'E:/Ejercicio/Dia 96'")
    j.add_argument("--music", required=True, help="the workout track (pick it with scripts/music_library.py)")
    j.add_argument("--focus", help="today's focus for the brief: upper body | legs | full body (...)")
    j.add_argument("--dry-run", action="store_true", help="print the job, write nothing")
    j.set_defaults(func=cmd_workout_job)

    vj = sub.add_parser("vlog-job", help="a talking-to-camera job (jobs/<name>.yaml) from its clips")
    vj.add_argument("sources", nargs="+", help="clip files, folders or glob patterns")
    vj.add_argument("--format", required=True, choices=["portrait", "landscape", "square"])
    vj.add_argument("--music", required=True, help="a chill track (pick it with scripts/music_library.py)")
    vj.add_argument("--max-words", type=int, default=3, help="words per caption box (default 3; 1 = word by word)")
    vj.add_argument("--target", help="target duration, e.g. 60s (default: none)")
    vj.add_argument("--name", help="job name (default: from the file or folder name)")
    vj.add_argument("--dry-run", action="store_true", help="print the job, write nothing")
    vj.set_defaults(func=cmd_vlog_job)

    o = sub.add_parser("deliver", help="Resolve files + the final TikTok/Instagram video into the footage folder")
    o.add_argument("timeline", help="the approved output/<name>/<name>_edit_vNNN.json (or its .fcpxml)")
    o.add_argument("--to", required=True, help="the footage folder: writes 'Archivos de edición/' and 'Export/' there")
    o.add_argument("--name", help="file names (default: the job name, e.g. dia95 -> dia95.mp4)")
    o.add_argument("--tagline", help="words after 'Día N, ' in descripcion.txt, e.g. 'después de Japón'")
    o.add_argument("--profile", choices=["tiktok", "instagram", "youtube"],
                   help="final video for this platform (<name>_<profile>.mp4); default: the TikTok/Instagram final")
    o.add_argument("--post", help="the post text (description + hashtags) for descripcion.txt; credits are added")
    o.add_argument("--thumbnail", help="the thumbnail PNG/JPG to copy to Export/<name>_miniatura.png")
    o.add_argument("--video-only", action="store_true",
                   help="only the final video + post text (another platform; the Resolve files are already there)")
    o.add_argument("--yes", action="store_true", help="render the final video without asking")
    o.add_argument("--dry-run", action="store_true", help="show what would be written")
    o.set_defaults(func=cmd_deliver)

    w = sub.add_parser("report", help="(re)write the Markdown edit report of a timeline")
    w.add_argument("timeline", help="output/<name>/<name>_<kind>_vNNN.json (or its .fcpxml)")
    w.add_argument("--show", action="store_true", help="print it instead of writing")
    w.set_defaults(func=cmd_report)
    return ap


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (jobmod.JobError, media.MediaPathError, ToolError, fcpxml.ExportError,
            project.UnsafeWriteError, pl.PlanError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
