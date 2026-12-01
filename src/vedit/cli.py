"""Command line: python -m vedit <command> ...

  probe   PATH... | JOB.yaml       show media properties (never modifies media)
  copies  JOB.yaml | PATH...       DNxHR edit copies / proxies -> cache/edit_copies/
  silence JOB.yaml | PATH...       cut silences -> FCPXML timeline in output/<name>/
  transcribe JOB.yaml | PATH...    local Whisper transcripts (cached) -> transcripts/
  subtitles  JOB.yaml | PATH...    silence cut + SRT + styled caption layer (V2) -> output/<name>/
  zooms      JOB.yaml | PATH...    silence cut + rule-based zooms (punch-ins, emphasis, slow push) -> output/<name>/
  music      JOB.yaml | PATH...    silence cut + cuts moved onto the music's beats + music on A2 -> output/<name>/
  beats      MUSIC...              tempo and beat grid of music files (cached)

PATH can be a file, a folder (its media files, natural order) or a glob
pattern such as "D:/Footage/**/*.mp4". Media can live on any drive.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

from vedit import __version__, captions, copies, media, project
from vedit import subtitles as subs
from vedit import transcribe as tr
from vedit import zooms as zm
from vedit import beats as bt
from vedit import music as mu
from vedit import job as jobmod
from vedit import silence as sil
from vedit.exporters import fcpxml
from vedit.probe import MediaInfo, probe
from vedit.timecode import fmt_hms, fps_label, frames_to_tc, parse_fps
from vedit.timeline import Clip, Timeline, from_keep_ranges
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
        "timeline": {"fps": f"{cut.fps.numerator}/{cut.fps.denominator}", "size": list(cut.size),
                     "frames": cut.tl.duration, "clips": len(cut.tl.clips)},
        "sources": cut.report_sources,
    }


def cmd_silence(args: argparse.Namespace) -> int:
    cut = _silence_cut(args)
    rj, tl = cut.rj, cut.tl
    text = fcpxml.export(tl)

    if args.dry_run:
        print("dry run: nothing written")
        return 0

    out_dir = project.project_dir("output") / rj.name
    xml_path, version = project.next_version(out_dir, f"{rj.name}_silence", ".fcpxml")
    report = _report_head(cut)
    project.write_new(xml_path, text)
    project.write_new(xml_path.with_suffix(".json"), json.dumps(report, indent=1, ensure_ascii=False))
    print(f"\nwrote {xml_path}")
    print(f"      {xml_path.with_suffix('.json').name} (settings + cut list)")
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
    return input(f"{question} [y/N] ").strip().lower() in {"y", "yes", "s", "si", "sí"}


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

    for i, p in enumerate(todo, 1):
        label = f"[{i}/{len(todo)}] {p.source.name}"
        started = time.time()

        def progress(x, label=label):
            print(f"\r  {label}  {x * 100:5.1f}%", end="", flush=True)

        info = copies.make_copy(p, on_progress=progress)
        took = time.time() - started
        print(f"\r  {label}  done in {took:.0f}s ({p.source.duration / max(took, 0.01):.1f}x realtime), "
              f"{_size(info.size)}  -> {Path(info.path).name}")
    print("\nResolve: keep the originals on the timeline and attach these proxies (Media Pool > Proxy Media > Relink Proxy Media) from this folder,")
    print("or export a timeline that points at the copies: vedit silence ... --link copies")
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

    # Words follow the V1 clips (which may point at edit copies) back to the original's transcript.
    words_by_source = {link.path: transcripts[m.path].words for m, link in zip(cut.infos, cut.linked)}
    words, dropped, arranged = _arrange(cut, args, words_by_source)

    if args.max_words:
        job.captions.max_words = args.max_words
    max_words = job.captions.max_words  # set explicitly: both the SRT and the caption layer
    srt_chars = job.captions.srt_max_chars or subs.SRT_MAX_CHARS[job.format]
    srt_rules = subs.CueRules(max_words=max_words) if max_words else subs.SRT_RULES
    srt_cues = subs.build_cues(words, fps, subs.char_layout(srt_chars, 2), srt_rules, tl.duration)

    preset = args.captions or job.style.captions
    renderer = None
    ov_cues: list[subs.Cue] = []
    if preset != "off":
        overrides = job.captions.model_dump(exclude={"srt_max_chars"}, exclude_none=True)
        if max_words == 1:  # one word per cue: a highlight would just colour every word
            overrides.setdefault("highlight", "none")
        style = captions.CaptionStyle.from_preset(preset, **overrides)
        renderer = captions.Renderer(style, *size)
        ov_cues = subs.build_cues(words, fps, renderer.layout, style.cue_rules(), tl.duration)

    low = [w for w in words if w.prob < 0.5]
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
    if not words:
        print("  ! no words to subtitle")

    if srt_cues:
        first = srt_cues[0].start
        drop_tc = frames_to_tc(first, fps, start_hours=1)
        tl.markers.append((first, "SRT: drop subtitles here (first cue)"))
        print(f"  SRT first cue at {fmt_hms(first / float(fps))} -> in Resolve drop the subtitle clip at "
              f"{drop_tc} (timeline starting at 01:00:00:00; marker on the timeline)")

    if args.dry_run:
        for c in srt_cues[:6]:
            print(f"  {fmt_hms(c.start / float(fps))}  {c.text.replace(chr(10), ' / ')}")
        print("dry run: nothing written")
        return 0

    out_dir = project.project_dir("output") / cut.rj.name
    xml_path, _ = project.next_version(out_dir, f"{cut.rj.name}_subs", ".fcpxml")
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
            tl.clips.append(Clip(overlay, "V2", 0, tl.duration, name="captions"))
        else:
            print("  caption layer NOT rendered (confirm interactively, or pass --yes); writing SRT + cut only")

    text = fcpxml.export(tl)
    report = _report_head(cut)
    report["transcribe"] = {"params": asdict(tparams), "sources": [
        {"path": t.source, "language": t.language, "words": len(t.words), "device": t.device or None,
         "cache_key": tparams.cache_key(t.hash)} for t in transcripts.values()]}
    report["captions"] = {"preset": preset, "style": asdict(renderer.style) if renderer else None,
                          "overlay": overlay.path if overlay else None, "srt_max_chars": srt_chars}
    report["srt_drop_at"] = {"frame": srt_cues[0].start, "timecode": frames_to_tc(srt_cues[0].start, fps, 1)} if srt_cues else None
    report["cues"] = [{"start": c.start, "end": c.end, "text": c.text} for c in srt_cues]
    report["low_confidence"] = [{"frame": w.start, "text": w.text, "prob": w.prob} for w in low]
    report["dropped_words"] = [asdict(d) for d in dropped]
    report.update(arranged)
    project.write_new(srt_path, subs.to_srt(srt_cues, fps))
    project.write_new(xml_path, text)
    project.write_new(xml_path.with_suffix(".json"), json.dumps(report, indent=1, ensure_ascii=False))
    print(f"\nwrote {xml_path}")
    print(f"      {srt_path.name} (editable subtitles, timeline time)")
    if overlay:
        print(f"      {mov_path.name} (styled captions, on V2)")
    print(f"      {xml_path.with_suffix('.json').name} (settings, cues, dropped words)")
    print("Resolve: File > Import > Timeline... (sizing on, color off), then File > Import > Subtitle... the .srt")
    if srt_cues:
        print(f"         drag the subtitle clip so it STARTS at {frames_to_tc(srt_cues[0].start, fps, 1)} "
              "(snap to the 'SRT' marker / playhead), not at the timeline start")
    return 0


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
    zooms, mode = zm.plan(cut.tl, p, envs, words)
    warnings = zm.upscale_warnings(cut.tl, zooms)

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
    project.write_new(xml_path, text)
    project.write_new(xml_path.with_suffix(".json"), json.dumps(report, indent=1, ensure_ascii=False))
    print(f"\nwrote {xml_path}")
    print(f"      {xml_path.with_suffix('.json').name} (settings, cut list, every zoom with its reason)")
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
    return {link.path: found[m.path].words for m, link in zip(cut.infos, cut.linked) if m.path in found}


# ---------------------------------------------------------------- music


@dataclass
class MusicSetup:
    info: MediaInfo
    grid: bt.BeatGrid
    params: mu.MusicParams


def _music_setup(cut: Cut, args: argparse.Namespace, sync_default: str = "off",
                 required: bool = False) -> MusicSetup | None:
    """The music file, its beat grid and settings (job + CLI), or None when there is no music."""
    if getattr(args, "no_music", False):
        return None
    ms = cut.job.music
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
    overrides = ms.model_dump(exclude={"track", "start"}, exclude_none=True)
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
        extend = mu.extend_limits(tl)
        trim = mu.trim_limits(tl, words, m.params, cut.params.padding)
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

    if m:
        pl = mu.place(tl, m.info, m.grid, m.params, words)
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
    return words, dropped, reports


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
    project.write_new(xml_path, text)
    project.write_new(xml_path.with_suffix(".json"), json.dumps(report, indent=1, ensure_ascii=False))
    print(f"\nwrote {xml_path}")
    print(f"      {xml_path.with_suffix('.json').name} (settings, cut list, beat moves, music placement)")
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
    u.add_argument("--yes", action="store_true", help="render the caption layer without asking")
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
    return ap


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (jobmod.JobError, media.MediaPathError, ToolError, fcpxml.ExportError,
            project.UnsafeWriteError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
