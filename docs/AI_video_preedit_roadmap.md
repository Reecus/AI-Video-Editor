# AI Video Pre-Edit System: Context & Roadmap

## Goal

Build, step by step, an **AI-assisted pre-editing system** that outputs a
**DaVinci Resolve timeline** I can open and adjust.

Input: raw footage plus optional extra clips, images, music and sound
effects, a target format (portrait / landscape / square), and a general
prompt describing the edit. Media is given as **paths to files or
folders anywhere on disk** (other drives, camera cards, shares); it does
not have to be copied into the project.

Output: an importable, editable timeline with:

- silences removed
- small zoom effects
- good-looking subtitles
- cuts synced to a music track
- B-roll, images and music placed on their own tracks

The system automates the repetitive work. I keep creative control and
finish the edit in Resolve.

## Key decisions

- **Deterministic first, LLM second.** Silence removal, transcription,
  subtitles, zooms and beat sync are handled by Python code with fixed
  rules. The LLM is used only for creative decisions: picking moments,
  the hook, structure, B-roll placement and style choices.
- **Online LLM (Claude), local media processing.** Raw media never goes to
  the cloud. The LLM only receives a compact text summary (transcript
  segments with IDs, silence map, beat grid summary, asset list).
- **Claude Code as the assistant during development and at runtime.**
  Running the planning step inside Claude Code uses the subscription
  instead of separately billed API calls. A standalone API script is
  optional later, for unattended runs.
- **Python** is the main language.
- **The target is the free version of DaVinci Resolve.** Integration
  works through **timeline file import** (FCPXML or OTIO), not the
  scripting API. Studio-only automation is added later as one extra
  exporter module.
- **One internal timeline model, several exporters.** The edit plan
  becomes an internal timeline model, and exporters turn it into
  FCPXML/OTIO, an FFmpeg preview, SRT files, or the Studio API later.
  Resolve quirks stay inside the exporters.
- **Times are stored in frames**, not float seconds, so frame rates
  don't cause drift.
- Build in milestones. Every milestone must produce a usable result.

## DaVinci Resolve free version: constraints

- **No scripting.** The Python scripting API is Studio-only. Since free
  21.1 it has been removed from the free version entirely, and even
  before that, external processes (like this system) couldn't control
  free Resolve.
- **Timeline import works.** *File → Import → Timeline* accepts FCPXML,
  EDL, AAF and OTIO in the free version. This is the main integration
  path.
- **H.264/H.265 playback can be slow.** On Windows, free Resolve doesn't
  use the GPU to decode these formats. The system can generate
  edit-friendly copies (DNxHR) or proxies with FFmpeg.
- **No built-in auto-subtitles** (Studio-only). Whisper replaces this.
- Output is limited to UHD 60 fps, which is enough for this use case.

### What the free version can receive via timeline import

| Feature                                                        | Free (file import)                                                    | Confidence             |
|----------------------------------------------------------------|-----------------------------------------------------------------------|------------------------|
| Cuts / silence removal on the original footage                 | Yes                                                                   | High                   |
| Portrait or landscape timeline (custom resolution)             | Yes                                                                   | High                   |
| Music on an audio track, cuts on beats                         | Yes                                                                   | High                   |
| B-roll and images on upper video tracks                        | Yes                                                                   | High                   |
| Subtitles as SRT on a subtitle track (editable text)           | Yes                                                                   | High                   |
| Punch-in zooms (fixed scale per segment, e.g. 100% → 115%)     | Probably                                                              | Needs a test           |
| Smooth animated zooms (keyframes)                              | Unknown                                                               | Needs a test. Fallback: rendered zoom segments |
| Styled, animated captions                                      | Not as editable text. Use a rendered transparent caption layer on V2, plus the SRT for editing the text | Workaround |

### Why a timeline file and not just exported clips

Exporting finished clips to assemble by hand is kept as a **fallback
option only**. A timeline file is better because:

- it comes already assembled
- it points to the original footage, so any cut can be extended by
  dragging its edge
- it keeps original quality, with no re-encoding
- zooms, subtitles and music are already on the timeline

### What Studio adds later

- Creating the project, bins and timeline automatically (no manual
  import).
- Inserting Text+/Fusion titles, so animated captions stay editable text.
- Queuing the render.

This is one extra exporter module. Nothing earlier in the pipeline
changes.

## Conceptual architecture

```text
job.yaml (sources, assets, format, style, brief)
   │
   ▼
Python CLI  (python -m vedit ...)
   ├── probe        ffprobe: duration, resolution, FPS, audio streams
   ├── silence      FFmpeg silencedetect / auto-editor
   ├── transcribe   faster-whisper / WhisperX (word timestamps), cached
   ├── beats        librosa beat detection on the music track
   ├── digest       builds the compact text summary for the LLM
   │
   ▼
Claude (via a Claude Code skill)  →  edit_plan.json (segment IDs, reasons, style choices)
   │
   ▼
validate  →  user approval  →  build internal timeline model
   │
   ▼
exporters
   ├── FCPXML / OTIO   → import into free Resolve
   ├── SRT + caption overlay (transparent video)
   ├── FFmpeg low-res preview
   ├── clips export (fallback)
   └── Resolve API (later, Studio only)
```

Deterministic vs. LLM responsibilities:

| Task                                    | Tool                                                        | LLM needed?                          |
|-----------------------------------------|-------------------------------------------------------------|--------------------------------------|
| Silence removal                         | FFmpeg `silencedetect`, or auto-editor                      | No                                   |
| Transcription + word timings            | faster-whisper / WhisperX                                   | No                                   |
| Subtitles (word-by-word, highlighted)   | Generated from the word timings                             | No                                   |
| Zooms                                   | Rules: every Nth cut, stressed words, loudness peaks        | No (an LLM can optionally pick moments) |
| Music sync                              | librosa beats, then cut points moved onto beats             | No                                   |
| Best moments, hook, structure, B-roll   | Claude                                                      | **Yes**                              |

## Job file (per-edit instructions)

Each edit is described by a job file instead of a free-form prompt. This
makes results repeatable and keeps prompts small. Full template:
`jobs/_example.yaml`.

Every media entry (sources and each asset group) is a **file, a folder or
a glob pattern**, anywhere on disk. Folders contribute their media files in
natural order (take2 before take10), not recursively; `**` in a pattern
recurses. Relative paths resolve against `media_root` when set, otherwise
against the project root. The same paths can also be passed straight to
the CLI without a job file.

```yaml
# jobs/2026-11-28_vlog.yaml
media_root: D:/Footage/2026-11-28   # optional base for relative paths
sources: [raw/]                     # folder: all its clips, in order
assets:
  broll:  [broll/]
  images: [D:/Brand/logo.png]
  music:  D:/Music/track.mp3
  sfx:    ["D:/SFX/whoosh/*.wav"]
format: portrait          # portrait | landscape | square
target_duration: 60s      # or "keep all"
language: es
style:
  pace: fast              # affects silence threshold, cut density
  zooms: subtle           # off | subtle | punchy
  captions: word-highlight
  music_sync: cuts-on-beat
brief: >
  Short for Instagram about X. Strong hook in the first 3 s, cut tangents,
  end with the call to action.
```

Fixed rules in the planning prompt:

- Use only the given segment IDs.
- Never invent timestamps.
- Give a reason for every cut.
- Respect the target duration.
- Output JSON that matches the schema exactly.
- Mark low-confidence decisions for my review.

Example edit plan (the LLM refers to segment IDs, and Python turns them
into exact frames):

```json
{
  "project": "vlog_2026-11-28",
  "target_format": "portrait_1080x1920",
  "segments": [
    {"id": "S012", "order": 1, "reason": "hook", "zoom": "punch_in"},
    {"id": "S003", "order": 2, "reason": "context"}
  ],
  "broll": [{"asset": "input/broll/city.mp4", "over": "S003"}],
  "low_confidence": ["S003"]
}
```

## Roadmap (free Resolve)

Every milestone produces a result that can be imported into free Resolve.

### 0. Setup + Resolve import test (1 day)

- Create the folder layout, `CLAUDE.md`, and `.claude/settings.json`:
  - a hook that blocks writes under `input/`
  - command permissions limited to the project's tools
- Install and check Python, FFmpeg and Git.
- Prepare 3–5 short test clips (1–3 min).
- Write hand-made **FCPXML and OTIO** test files containing:
  - 3 cuts
  - one fixed punch-in
  - one keyframed zoom
  - a music track
  - an image on V2
  - an SRT file
  - a transparent overlay clip
- Import them into my Resolve version and record what survives in
  `docs/resolve_notes.md`.

**Done when:** we know which format to use (FCPXML or OTIO) and which
zoom and caption methods work.

### 1. Probe + silence removal → timeline file (2–3 days)

- `python -m vedit probe <paths|job>`: duration, resolution, FPS, format,
  size, audio streams, rotation, timecode, VFR warning. Never modifies
  media. Cached by content hash.
- `python -m vedit silence <job|paths>`: detects silences (FFmpeg
  `silencedetect`), builds the timeline model and exports FCPXML 1.10 to
  `output/<name>/<name>_silence_vNNN.fcpxml`, plus a JSON report with the
  settings and cut list. `--dry-run` only reports.
- Settings: threshold, minimum silence length, padding (to keep
  dramatic pauses), minimum clip length, audio stream. Presets by
  `style.pace` (relaxed / normal / fast), overridable in the job or CLI.
- Media paths outside the project are supported for sources and all
  asset groups, and are protected as read-only originals
  (`cache/media_roots.txt` + hook).

**Done when:** a raw take imports into free Resolve with silences cut,
pointing to the original footage. Uses no AI credits.

**Status: done (2026-11-30).** Verified in Resolve with real DJI footage
(4K HEVC, 29.97 drop-frame timecode, path outside the project).
Not yet tested: phone portrait footage (rotation) and long takes.
Details: docs/resolve_notes.md §9.

### 2. Edit-friendly copies (1 day, optional)

- Optional automatic DNxHR copies or proxies with FFmpeg, so free
  Resolve plays smoothly.
- The timeline can link to the original footage or to the copies.

**Status: done (2026-11-30).** Verified in Resolve with the dia93 proxies.
`python -m vedit copies <job|paths> --profile proxy|edit`:
- `proxy`: DNxHR LB 8-bit, short side ≤ 1080. Attach in Resolve with
  Media Pool → *Proxy Media → Relink Proxy Media…* (standard workflow);
  renders still use the originals.
- `edit`: full resolution, DNxHR SQ (8-bit sources) or HQX (10-bit).
- Copies keep the original file name and start timecode, are constant
  frame rate (fixes phone VFR), keep all audio as PCM, and are verified
  (frames, fps, timecode) before being kept. Stored in
  `cache/edit_copies/<profile>/`, reused across jobs.
- Shows a size estimate and free space, and asks before encoding.
- `vedit silence --link copies` (or `edit_copies.link` in the job) makes
  the timeline point at the copies; it never renders them itself.
Details: docs/resolve_notes.md §10.

### 3. Transcription + subtitles (2–4 days)

Starting point (2026-11-30):
- Hardware: Ryzen 7 5700X (16 threads), 32 GB RAM, **RTX 5060 8 GB**
  (Blackwell, driver 610.62). Enough for faster-whisper `large-v3` /
  `large-v3-turbo` on the GPU (int8_float16).
- Risks to check first: faster-whisper/CTranslate2 wheels for **Python
  3.14** and CUDA support for Blackwell (RTX 50xx). Fallbacks: a Python
  3.12/3.13 venv for the transcriber, CPU int8, or whisper.cpp.
- Main language: Spanish (dia93 is Spanish speech, good first test).
- What already exists to build on: the silence step's keep ranges (JSON
  report) map source frames to timeline frames; the FCPXML exporter
  supports upper tracks (V2 caption layer) and the 01:00:00:00 timeline
  start quirk is documented (§8 of resolve_notes) for SRT timing.
- Transcribe the **original audio** (cached by file hash), then re-time
  words through the keep ranges, so a re-cut never needs a re-transcribe.

- Local Whisper transcription with word timestamps, saved as JSON and
  SRT.
- Cached by file hash, so nothing is transcribed twice.
- Subtitles are re-timed to match the cut timeline.
- Output:
  - an SRT on the subtitle track (editable text)
  - a rendered transparent caption-style layer on V2 (word highlight,
    from presets)

**Done when:** subtitles are in sync after cuts, in both forms.

**Status: implemented (2026-11-30), waiting for the Resolve import check**
(docs/resolve_notes.md §11).
- `python -m vedit transcribe <job|paths>`: faster-whisper `large-v3-turbo`
  on the GPU (int8_float16), CPU fallback. Works on Python 3.14 (ctranslate2
  4.9.1 wheels); the CUDA 12 cuBLAS/cuDNN DLLs come from the `nvidia-*-cu12`
  pip wheels (system CUDA is 13.3). Audio is decoded with FFmpeg (PyAV 19
  breaks faster-whisper's own decoder). dia93: ~47x realtime once loaded.
  Cached in `cache/transcribe/` (hash + model + language + settings);
  readable source-time JSON/SRT in `transcripts/`.
- `python -m vedit subtitles <job|paths>`: the same silence cut, words
  re-timed through the V1 clips of the timeline model (so re-ordered plans
  work later), then:
  - `<name>_subs_vNNN.srt`: timeline-relative, phrase-based cues
  - `<name>_subs_vNNN_captions.mov`: ProRes 4444 caption layer on V2, word
    highlight, presets `word-highlight` / `box` / `clean` (job `captions:`
    overrides). Rendered at ~2x realtime, ~22 Mbps. Asks before rendering.
  - the FCPXML with V1 cuts + V2 caption layer, and a JSON report with the
    cues, low-confidence words, and **words that fell into removed silences**
    (dia93: "19" in "fueron 19 minutos"; a hint to raise padding).
- Not yet: Whisper segment IDs for the LLM digest (milestone 6), a pop/scale
  animation on the active word (milestone 9).

### 4. Zooms (2–3 days)

- Rule-based zoom placement: every Nth cut, stressed words, loudness
  peaks.
- Presets: `subtle`, `punchy`.
- Uses whichever method passed the milestone 0 test: fixed-scale
  punch-ins, keyframes, or rendered zoom segments.

**Status: done (2026-12-01).** Verified in Resolve with dia93 (punchy and
subtle); user result: "I really liked it" (docs/resolve_notes.md §12).
- `python -m vedit zooms <job|paths>` (silence cut + zooms) and
  `vedit subtitles --zooms subtle|punchy` (same zooms, with subtitles).
  Job: `style.zooms` picks the preset, a `zooms:` section overrides it.
- Three rules on the V1 clips, at most one per clip, in this order:
  1. **Emphasis:** stressed words (peak level ≥ N dB above the words within
     ±10 s, bonus for "!" and numbers, filler words skipped), or loudness
     peaks when no transcript is cached. The zoom lands 2 frames before the
     word and holds to the phrase end (max `hold`). Style `cut` splits the
     clip (hard punch-in on the continuous shot, then back); `push` ramps
     with keyframes. At most one per clip, `emphasis_gap` apart.
  2. **Every Nth cut:** fixed punch-in, so jump cuts alternate framing.
  3. **Slow push** on long clips with no other zoom.
- Presets: `subtle` (push 1.08, every 3rd cut 1.08, slow push 1.04 on 6 s+)
  and `punchy` (cut 1.3, every 2nd cut 1.15, slow push 1.08 on 4 s+).
- Loudness: 50 ms RMS envelope from FFmpeg `astats` (no numpy), cached in
  `cache/loudness/`. `vedit zooms` only reads cached transcripts, so it
  never starts Whisper. Splits keep source frames contiguous: subtitles and
  drag-to-extend handles are unaffected. Existing zooms on a clip are kept
  (for LLM plans later). Warns when a zoom enlarges a source past its own
  pixels (e.g. 1080p footage on a 1080p timeline).
- dia93 (word-based, punchy): 'fueron' (19 minutos), 'pude', 'tengo', '100'.
  The loudness-only fallback picks nearly the same moments.

### 5. Music: beats + sync (2–4 days)

- Beat detection with librosa.
- Cut points moved onto the nearest beat (within a tolerance), music
  placed on A2.
- Optional automatic music volume reduction under speech
  (ducking hints).

**Status: implemented (2026-12-01), waiting for the Resolve import check**
(docs/resolve_notes.md §13).
- `python -m vedit beats <music>`: tempo + beat grid (cached in `cache/beats/`).
  `python -m vedit music <job|paths> [--music file] [--sync beat|bar|off]`:
  silence cut + cuts on beats + music track (+ zooms if asked). `zooms` and
  `subtitles` take the same music options and use the job's `assets.music`.
  Job: `style.music_sync` (off | cuts-on-beat | cuts-on-bar), `music:` section.
- Beats: librosa (1.0.1, numba 0.68 has Python 3.14 wheels; `pip install -e .[music]`;
  first run ~20 s of numba JIT). Steady tracks get a constant-tempo grid fitted
  through the detected beats (beat numbers counted gap by gap, so long tracks
  don't drift) and extended over the whole file, then shifted onto the attacks
  (backtracked onsets; the tracker is ~20 ms late). Bars: 4/4 phase with the
  strongest onsets, an estimate (`bar_confidence`). Test tracks come out exact:
  120.01 / 100.00 BPM, bars on the accents.
- Sync: each V1 cut moves to the nearest beat it can reach: later by up to
  0.4 s, extending the outgoing clip into removed material (never reusing
  source frames), or earlier by up to 0.1 s, trimming its tail but never
  closer than 0.06 s to its last word (no transcript: only into the silence
  padding). Everything after a moved cut ripples (all tracks, markers). Words
  are re-timed after the sync, then zooms run, then the music is placed.
- Music on the first free audio track from A2, from `music.start` (s,
  first-beat, first-bar), cut at the end of the V1 edit, -18 dB under speech.
  Ducking (with a transcript): up to -8 dB in pauses of 1.5 s+, 0.3 s ramps;
  1.5 s fade-out when the track is cut short. Written as `adjust-volume`
  keyframes; a fixed level when nothing varies.
- dia93 + 100 BPM test track: 8/11 cuts on a beat (moves of -2..+6 frames,
  edit +0.24 s). Misses: the two tiny breath clips at 20 s (milestone 1
  backlog) and one cut with no room.

### 6. LLM planning (3–5 days)

- The `digest` command builds the compact summary: transcript segments
  with IDs, silence map, beats, asset list.
- A Claude Code skill turns `job.yaml` + summary into `edit_plan.json`.
- A strict validator (pydantic) checks segment IDs, source limits,
  paths and target duration.
- Plan revisions are requested as diffs, not full rewrites.

**Done when:** the plan is useful for the story, valid and auditable.

**Status: implemented (2026-12-01), waiting for the Resolve import check**
(docs/resolve_notes.md §14). Schema and rules: docs/plan_schema.md. Skill:
`.claude/skills/plan-edit/SKILL.md` (digest -> plan -> check -> approval -> build).
- `python -m vedit digest <job>`: silence cut + transcripts (cached) ->
  `edit_plans/<name>/<name>_digest_<hash>.md` (what the LLM reads, ~500
  tokens for dia93) + `.json` (exact frames, the contract with the build).
  Written once per content hash.
- Segments: one per sentence (punctuation, pauses >= 0.8 s, a Whisper phrase
  break before a capital, length limits). Neighbouring sentences split the
  pause in the middle, so adjacent segments in order give the silence cut.
  Wordless kept material of 1.5 s+ is its own segment ("no speech", max 8 s);
  short wordless pieces cut off from speech by a removed silence (breaths,
  clicks) are grouped, or left out when under 1.5 s in total (milestone 1
  backlog). Words the silence cut removed are added back to their segment
  (milestone 3 backlog: dia93 keeps "19" and "Un"). Flags: `~S004` = likely
  retake of S004 (word overlap), `?n` = unclear words. Sources without a
  transcript give one segment per kept piece.
- Plan (`<name>_plan_vNNN.json`, pydantic, unknown keys rejected): segments in
  playing order with role, reason and optional zoom (punch | push | none);
  `cut` with reasons (ranges allowed); b-roll (`B01`/`I01` over a segment,
  offset/duration/start in s, fill or fit); low-confidence notes.
- `python -m vedit plan <plan>`: checks digest hash, IDs, duplicates, **every
  segment used or cut with a reason**, b-roll limits, target duration (error
  over +10%, warning under -25%), retakes used twice; prints the review table.
- Revisions: `<name>_revision_vNNN.json` with operations (remove, insert,
  move, replace, update, broll_add/remove, flag/unflag, set);
  `vedit plan <plan> --revise <file>` writes the next plan version (never
  applied twice). `--rebase` moves a plan onto a newer digest when its
  segments are unchanged (e.g. new silence settings, added assets).
- `python -m vedit build <plan>`: V1 from the plan (source-adjacent segments
  joined into one clip, named `S003-S004`), b-roll on V2+ (stacked when they
  overlap; landscape b-roll scaled to fill a portrait frame; b-roll sound
  muted at -96 dB), then the usual beat sync, zooms (plan zooms kept, rules
  fill the rest), music and subtitles/caption layer (on the top track) ->
  `output/<name>/<name>_edit_vNNN.fcpxml` + `.srt` + `.json` (with the plan).
  Beat sync never extends a clip into a word it does not play (with a plan,
  cut material can be speech).
- Reframing (added 2026-12-01, resolve_notes §15-16): footage of another
  shape than the timeline (landscape on portrait for TikTok/Instagram).
  Default `style.reframe: blur`: the picture (Resolve's fit x
  `style.reframe_zoom`, default 2, after the user's first look) over a
  copy of the same clip on the track below, scaled to fill, sound off; the
  blur is added in Resolve once and pasted to all background clips (FCPXML
  cannot carry it; the user does not want rendered backgrounds). Other modes
  (`--reframe` on every timeline command): `face` fills the frame and follows the face (OpenCV 4.x Haar cascades on 2 fps / 480 px grey
  frames (`pip install -e .[reframe]`; 5.x dropped the cascades), cached in
  `cache/faces/`; outliers by size/position dropped, a take needs a face in
  20% of its samples (else centre crop), a clip needs 3 detections to get its
  own framing); `center` is a plain centre crop, `fit` leaves the bars.
  `face` was tried on dia93 and rejected: the camera moves within shots and a
  9:16 crop of 16:9 cannot hold the face (would need position keyframes).
  FCPXML position unit confirmed: 1% of the frame height, not scaled by zoom.
- dia93 (`jobs/dia93.yaml`, target 30 s): 19 segments; plan v001 (10 used,
  25 s) -> revision (drop a redundant line) -> rebase -> revision (test
  b-roll + logo) -> `dia93_edit_v003.fcpxml`, 24.4 s, 5/7 cuts on a beat.

### 7. One-command run + preview (2–4 days)

- `/preedit jobs/<job>.yaml` skill: probe → silence → transcribe →
  digest → plan → validate → **user approval** → build → export.
- Low-res FFmpeg preview (`output/<job>/preview.mp4`) to check the
  result before opening Resolve.
- Report (`edit_report.md`) with decisions, assets and settings, so the
  run can be reproduced.

**Done when:** one job file produces an importable timeline, subtitles,
preview and report, with my review step in the middle.

**Status: implemented (2026-12-01).**
- Skill `.claude/skills/preedit/SKILL.md` (`/preedit jobs/<job>.yaml`): probe ->
  copies check (dry run) -> `digest` -> plan (plan-edit rules) -> `vedit plan`
  -> **review stop** -> `build --preview --yes --captions off` -> hand-over.
  No separate `vedit run` command: `digest` already chains probe, silence and
  transcription, and the plan needs the LLM and the user in between.
- Every timeline command writes `<timeline>_report.md` (vedit.report) from its
  JSON: plan segments/cuts/b-roll with reasons, zooms, beat sync, framing,
  subtitles, media + hashes, all settings, the Resolve steps (SRT timecode,
  blur paste) and the exact command. `vedit report <json>` for older ones.
- The JSON now holds the final clip layout (`layout`), so the preview is built
  from the same data as the FCPXML: `vedit preview <json>` (vedit.preview).
  Pass 1 renders each stretch of V1 with the V0 under it (fit x frame_scale x
  zoom, keyframed zooms as per-frame scale expressions, position, background
  blurred), pass 2 joins them and adds V2+ (b-roll, logo, caption layer) and
  audio (V1 sound, music with its volume keyframes, muted clips silent). With
  no caption layer the SRT is burned in plainly. Proxies are used when they
  exist. dia93 (24 s, 4K sources via proxies, 540x960): 5 s.
- `build --preview` renders it right after the timeline (asks, or `--yes`).

### 8. Studio exporter (later, once Studio is purchased)

- Resolve API: create the project and timeline, import media into bins,
  insert Text+ titles for editable animated captions, queue renders.
- Never overwrites existing projects.

### 9. Presets and creative extras (ongoing)

- Dynamic subtitles, highlighted words, emphasis zooms, SFX, titles,
  graphics, approved music.
- Scene and camera detection, multimodal frame analysis.
- Reusable preset library (`assets/effects`, `assets/sound_effects`,
  `assets/subtitles`, `assets/graphics`). The system picks from presets
  instead of inventing each effect.
- MCP server only if the tools need to be used from outside Claude Code.

## Folder layout

```text
AI-Video-Editor/
├── input/          # optional local originals; read-only (most footage lives elsewhere)
├── jobs/           # job.yaml files
├── cache/          # probe/transcript/beat results keyed by file hash
├── transcripts/
├── edit_plans/
├── output/         # timelines, SRT, overlays, previews, reports (per job)
├── assets/         # presets, effects, music, graphics
├── src/vedit/      # Python package (CLI + modules + exporters)
├── tests/
├── docs/           # architecture, plan schema, resolve_notes
├── .claude/        # settings.json (hooks, permissions), skills/
└── CLAUDE.md
```

## Keeping Claude credit use low

1. Python does the heavy work. Claude never reads raw media, full ffprobe
   output or full Whisper JSON.
2. Compact summary in, plan out. Claude refers to segment IDs (e.g.
   `S012 [00:41.2–00:47.9] "text…"`), and Python turns them into exact
   frames.
3. One planning call per video. Re-plan only when asked, as a diff.
4. Run planning inside Claude Code (subscription). If an API script is
   added later, use Sonnet or Haiku and prompt caching for the fixed
   rules and schema.
5. Short `CLAUDE.md`, details in `docs/`. Skills (loaded only when used)
   instead of an always-on MCP server.
6. Cache every stage so re-runs don't repeat work.
7. During development, use Claude to write the Python, not to run the
   pipeline repeatedly in chat.

## Safety rules (for CLAUDE.md)

1. Never modify originals, in `input/` or wherever a job points.
   Enforced by a hook (`input/` + `cache/media_roots.txt`) and by vedit's
   own write guard, not only written down.
2. Write only to `output/`, `cache/`, `transcripts/`, `edit_plans/`.
3. Never delete or overwrite without confirmation. Use version suffixes.
4. Never overwrite Resolve projects (Studio milestone).
5. Always produce a reviewable plan before building.
6. Validate timestamps, paths and parameters.
7. Keep tools modular and reusable.
8. Document functions and decisions.
9. Add tests for media operations, using the short test clips.
10. Ask for approval before destructive actions, heavy renders or
    project changes.
11. Limit the agent's commands and permissions.
12. Keep logs and outputs for reproducibility.

## Tools and references

- Claude Code: https://code.claude.com/docs/en/overview
- Python: https://www.python.org/
- FFmpeg: https://ffmpeg.org/
- faster-whisper: https://github.com/SYSTRAN/faster-whisper
- whisper.cpp: https://github.com/ggml-org/whisper.cpp
- auto-editor: https://github.com/WyattBlue/auto-editor
- librosa: https://librosa.org/
- OpenTimelineIO: https://opentimeline.io/
- DaVinci Resolve: https://www.blackmagicdesign.com/products/davinciresolve
- MakeMyClip Editor (worth evaluating): https://github.com/MakeMyClip/editor
- davinci-resolve-mcp-free (FCPXML-based approach for free Resolve):
  https://github.com/emircbngl/davinci-resolve-mcp-free
- MCP: https://modelcontextprotocol.io/
- Ollama / LM Studio (possible future local LLM): https://ollama.com/ ·
  https://lmstudio.ai/

## Open questions

- ~~Exact DaVinci Resolve version~~: 21.1 free.
- ~~CPU, GPU/VRAM, RAM~~: Ryzen 7 5700X, 32 GB, RTX 5060 8 GB (see milestone 3).
- Claude plan: Pro/Max subscription or API key.
- Typical footage (talking-head, vlog, gameplay, interviews) and
  languages (Spanish only?). Known so far: DJI 4K talking/exercise clips
  in Spanish.
- Backlog from milestone 3: speech cut by the silence step is only reported
  (dropped words) by `silence`/`subtitles`; plans (milestone 6) add those
  words back.
- Backlog from milestone 5: cuts are only moved, never chosen for the
  music; no automatic music choice or looping.
- Backlog from milestone 6: segments are whole sentences (no trimming inside
  a sentence); b-roll content is unknown to the LLM (file name and length
  only; multimodal frame analysis is milestone 9); SFX not placeable yet.
- Backlog from milestone 1: tiny clips left by breaths/clicks between two
  pauses (merge near silences); untested phone rotation and long takes.

## Minimum viable product

One recording + job file → probe → silence removal → transcription → LLM
picks segments → validated plan → timeline file (FCPXML/OTIO) + SRT +
caption layer + preview → import into **free** DaVinci Resolve →
I review and finish the edit.
