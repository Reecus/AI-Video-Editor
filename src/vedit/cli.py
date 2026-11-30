"""Command line: python -m vedit <command> ...

  probe   PATH... | JOB.yaml       show media properties (never modifies media)
  copies  JOB.yaml | PATH...       DNxHR edit copies / proxies -> cache/edit_copies/
  silence JOB.yaml | PATH...       cut silences -> FCPXML timeline in output/<name>/

PATH can be a file, a folder (its media files, natural order) or a glob
pattern such as "D:/Footage/**/*.mp4". Media can live on any drive.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

from vedit import __version__, copies, media, project
from vedit import job as jobmod
from vedit import silence as sil
from vedit.exporters import fcpxml
from vedit.probe import MediaInfo, probe
from vedit.timecode import fmt_hms, fps_label, parse_fps
from vedit.timeline import from_keep_ranges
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
        if args.format:
            job.format = args.format
        if args.name:
            job.name = args.name
    else:
        job_path = None
        job = jobmod.Job(
            sources=[str(media.expand(p, Path.cwd())) for p in args.paths],
            format=args.format or "landscape",
            name=args.name,
        )
    if args.fps:
        job.fps = args.fps
    if args.pace:
        job.style.pace = args.pace
    if getattr(args, "link", None):
        job.edit_copies.link = args.link
    if getattr(args, "profile", None):
        job.edit_copies.profile = args.profile
    for key in ("threshold_db", "min_silence", "padding", "min_clip", "audio_stream"):
        if (v := getattr(args, key)) is not None:
            setattr(job.silence, key, v)
    return job, job_path


def cmd_silence(args: argparse.Namespace) -> int:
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
    text = fcpxml.export(tl)
    print(f"total: {fmt_hms(total_in)} -> {fmt_hms(total_out)} on the timeline, {len(tl.clips)} clips")

    if args.dry_run:
        print("dry run: nothing written")
        return 0

    out_dir = project.project_dir("output") / rj.name
    xml_path, version = project.next_version(out_dir, f"{rj.name}_silence", ".fcpxml")
    report = {
        "vedit": __version__,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "job_file": str(job_path.resolve()) if job_path else None,
        "job": job.model_dump(),
        "params": asdict(params),
        "timeline": {"fps": f"{fps.numerator}/{fps.denominator}", "size": list(size),
                     "frames": tl.duration, "clips": len(tl.clips)},
        "sources": report_sources,
    }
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


# ---------------------------------------------------------------- main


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
    s.set_defaults(func=cmd_silence)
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
