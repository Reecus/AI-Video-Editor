# AI Video Pre-Edit System

Python tooling that turns raw footage + a job file into an editable timeline
for the **free** DaVinci Resolve (via FCPXML/OTIO import, no scripting API).
Full plan: [docs/AI_video_preedit_roadmap.md](docs/AI_video_preedit_roadmap.md).
Resolve import findings: [docs/resolve_notes.md](docs/resolve_notes.md).
Travel vlogs (Japón 2026 series, future skill `real-life-vlog`): [docs/japon_roadmap.md](docs/japon_roadmap.md).
Talking-to-camera videos (skill `talking-vlog`): plan rules [docs/talking_vlog_template.md](docs/talking_vlog_template.md),
decisions [docs/talking_vlog_roadmap.md](docs/talking_vlog_roadmap.md).

## Layout
- Original media usually lives **outside the project** (any drive/folder). Job files and
  the CLI take files, folders or glob patterns. Every media path vedit uses is recorded in
  `cache/media_roots.txt` and becomes **read-only**, like `input/`
  (enforced by `.claude/hooks/protect_input.py` and by `vedit.project.check_writable`).
- `input/`: optional local originals, **read-only**
- `jobs/`: job.yaml files (template: `jobs/_example.yaml`) · `edit_plans/<name>/`: digests, LLM edit plans,
  revisions (JSON; schema docs/plan_schema.md). Planning workflow: skill `plan-edit`; whole chain: skill `preedit` (`/preedit jobs/<job>.yaml`); workout days from their folder, plan -> previews ->
  final: skill `daily-workout` (`/daily-workout <day folder>`); talking videos from their clips: skill `talking-vlog`
  (`/talking-vlog <file|folder>`) (.claude/skills/).
- `output/`, `cache/`, `transcripts/`: generated, git-ignored
- `src/vedit/`: Python package (`python -m vedit ...`) · `scripts/`: one-off tools
- `tests/`: pytest; `tests/media/` holds synthetic clips from `scripts/make_test_media.py`

## Environment
- Windows 10, Python 3.14, FFmpeg 9.1 (winget `Gyan.FFmpeg`), Resolve 21.1 free.
- `opentimelineio` has no working build for Python 3.14: write `.otio` as plain JSON.
- Times are integers in **frames** (never float seconds).
- Timeline export: **FCPXML 1.10**, with zooms done through `adjust-transform`
  (fixed or keyframed), overlays as ProRes 4444, and subtitles as SRT.
  OTIO is not used for the timeline. Details: docs/resolve_notes.md §8.
- Playback: timeline on the originals; DNxHR proxies from `vedit copies` attached in
  Resolve with *Proxy Media → Relink Proxy Media* (resolve_notes §10).
- Whisper mistakes are corrected in the job (`transcript_fixes`: `replace` or `at` + `text`; `drop` for words that are not speech), never in the cache.
  Automatic, in memory: word starts moved onto the voice (cached loudness; vedit.subtitles.snap_source_words), and words
  Whisper stretched over a filler or a skipped take re-transcribed alone (vedit.transcribe.repair_stretched, cache/transcribe_repair/).
  Talking jobs: `silence.word_gap` cuts fillers (wordless gaps inside sentences), `silence.sentence_gap` gives finer segments.
  `python scripts/caption_check.py <timeline.json>`: subtitle sync, fillers left in, flash clips.
- Transcription: faster-whisper on the RTX 5060 (CUDA 12 DLLs from the `nvidia-*-cu12` pip wheels,
  loaded by `vedit.transcribe`). Audio is decoded with FFmpeg, never PyAV (PyAV 19 breaks faster-whisper's decoder).
- Beats: librosa (`pip install -e .[music]`, Python 3.14 wheels exist). Audio always decoded with FFmpeg.
- Workout videos (`workout.sets: true` in the job): sets found from the picture (vedit.motion: repeating
  movement, numpy; DJI `.LRF` low-res files are read when they match), digest `set` segments the plan shows as
  `demo` (1 rep at normal speed + rest sped up) / `fast` / `glimpse`. Speed = FCPXML `timeMap` (resolve_notes §19).
  Music credits: `credits.txt` next to the music file -> `output/<name>/credits.txt`.
- Workout template (all exercise videos): [docs/workout_template.md](docs/workout_template.md), job template
  `jobs/_workout.yaml` (measured from the published Dia30-92 renders): shape, titles, Day-1 comparison b-roll,
  intro -> workout music (`music.playlist` + plan `music_changes`), asides left to the user at preview.
  Timer layer (vedit.timer, plan `timer`: white total / red rest, real time, faster in sped-up clips; a render) is off by default (`workout.timer: true`): the user films a real watch;
  `workout.timer_rest: false` = the total only, `workout.timer_position` moves it (Day 100). Plan `scale` (+ `position`)
  on a set: a fixed close framing (vary repeated rounds).
  Drop-in intro (vedit.dropin, plan `drop_in`, job `workout.drop_in`, `.[dropin]`): a jump filmed before the intro becomes
  him falling from above into the empty room (cutout PNG with Position keyframes on V3, shadow fading in on V2, empty room
  on V1); the digest lists the jumps, `vedit dropin` renders a demo of each for the user to pick (workout_template.md);
  skill `daily-workout` proposes it at planning whenever a jump is found.
  Subtitles never show under a plan title. The day number he says under the `DÍA N` title always gets an
  emphasis push-in (forced by the build). Plan `"sound": "off"` plays a speech segment picture only (a carrier
  under the b-roll of a set the detector missed). Plan title `behind` (only when the user asks: Day 102): he ducks
  under the title and a cut-out of him plays above it from then on (vedit.behind, a render: BiRefNet on the CPU +
  a clean plate of the room); with `y`, `until` and segment `join_next` (no cut: the walk-up plays).
  Music: `python scripts/music_library.py` lists usable tracks;
  a copyright note in a track's credits/creditos.txt makes the build refuse it.
- Build / timelapse videos (`timelapse.enabled`): wordless footage becomes digest `work` segments (kept whole,
  ≤ `chunk` s, with a motion/change summary from keyframes, vedit.motion, cached); plans give each a `speed` (1-100)
  or `seconds`. Long videos: `music.playlist` (all assets.music in order, crossfades on A2/A3). `assets.outro`: a
  finished clip played whole at the end with its own sound (music fades out before it). `voice_lufs`: per-source
  speech loudness target (quiet phone audio).
- Reframing (landscape footage on portrait timelines): default `blur` = picture at fit x `reframe_zoom` (2) over a frame-filling copy of
  the same clip on the track below (blur added by the user in Resolve; never render backgrounds). Optional `face`
  (OpenCV 4.x, `.[reframe]`). FCPXML position: 1% of frame height (resolve_notes §15-16).
- Status: milestones 0–2 and 4 done; 3, 5, 6 and 7 implemented (awaiting the Resolve import checks, resolve_notes §11, §13, §14); next is 8 (Studio, later) / 9 (presets).

## Rules
1. Never modify, move or delete original media: `input/` or any path in `cache/media_roots.txt`
   (or any source/asset path a job points to).
2. Write only to `output/`, `cache/`, `transcripts/`, `edit_plans/` (and code/docs/tests). One exception: `vedit deliver`
   writes NEW files into `Archivos de edición/` and `Export/` inside a footage folder (vedit.project.check_delivery);
   nothing else is written there, and nothing there is overwritten.
3. Never delete or overwrite outputs without confirmation; use version suffixes.
4. Deterministic work (silence, transcription, zooms, beats) is Python. LLM only for creative choices.
5. The LLM gets compact summaries with segment IDs, never raw media or full Whisper/ffprobe JSON.
6. Always produce a reviewable plan before building a timeline. Validate timestamps, paths, parameters.
7. Resolve quirks live inside exporters only. Add tests for media operations using `tests/media/`.
8. Ask before heavy renders, destructive actions or project changes.

## Commands
- `python -m pip install -e .[transcribe,gpu,music,reframe,dropin]`: install the `vedit` package (once)
- `python -m vedit probe <paths...|job.yaml>`: media properties (read-only)
- `python -m vedit copies <job.yaml|paths...> [--profile proxy|edit] [--dry-run]`:
  DNxHR copies -> `cache/edit_copies/<profile>/<stem>.mov`. Heavy render: dry-run first,
  ask the user, then pass `--yes`.
- `python -m vedit silence <job.yaml|paths...> [--format portrait] [--link copies] [--dry-run]`:
  silence cut -> `output/<name>/<name>_silence_vNNN.fcpxml` + `.json` report
- `python -m vedit transcribe <job.yaml|paths...> [--model] [--language es] [--show]`: Whisper words,
  cached in `cache/transcribe/`, readable copies in `transcripts/`
- Subtitle look: preset `boxed` is the default (the user's own style): one word at a time, Montserrat SemiBold on a
  50% black rounded box at 80% height, 0.13 s after the word, long words trimmed to their last 1 s. It sets the SRT
  timing too, also with `--captions off` (no layer). Other looks: word-highlight, box, clean (vedit.captions).
  `captions.max_words` > 1 (talking videos): up to N words on ONE line that fits the frame (fewer when words are long),
  never across a cut; the SRT gets the same boxes (pixel layout of the look).
- Zoom rhythm (vedit.zooms): clips under `punch_min` keep the framing before them and do not count for the
  every-Nth punch-in. Renders (preview / final MP4) zoom keyframes with sub-pixel sampling, also on the blur
  reframe's smaller main picture (whole-pixel resizing made pushes choppy).
- `python -m vedit subtitles <job.yaml|paths...> [silence options] [--captions boxed|word-highlight|box|clean|off] [--max-words N] [--dry-run]`:
  silence cut + transcript -> `output/<name>/<name>_subs_vNNN.fcpxml` + `.srt` + `_captions.mov` (V2) + `.json`.
  The caption layer is a render: dry-run first, ask the user, then pass `--yes`.
- `python -m vedit zooms <job.yaml|paths...> [silence options] [--zooms subtle|punchy] [--emphasis auto|words|loudness|off] [--dry-run]`:
  silence cut + rule-based zooms -> `output/<name>/<name>_zooms_vNNN.fcpxml` + `.json` (every zoom with its reason).
  Uses cached transcripts only (never runs Whisper). `vedit subtitles --zooms ...` applies the same zooms.
- `python -m vedit music <job.yaml|paths...> [silence options] [--music file] [--sync beat|bar|off] [--zooms ...] [--dry-run]`:
  silence cut + cuts moved onto beats + music on A2 (ducking with a cached transcript)
  -> `output/<name>/<name>_music_vNNN.fcpxml` + `.json`. `zooms`/`subtitles` take the same music options
  (`--music`, `--no-music`, `--sync`, `--music-start`, `--music-volume`) and use the job's `assets.music`.
- `python -m vedit beats <music files...>`: tempo + beat grid (cached in `cache/beats/`)
- `python -m vedit digest <job.yaml|paths...>`: segments with IDs for the LLM -> `edit_plans/<name>/<name>_digest_<hash>.md`
  (read only this .md when planning) + `.json` (frames, used by the build)
- `python -m vedit plan <plan.json> [--revise revision.json] [--rebase] [--dry-run]`: validate + review table;
  `--revise` applies a change request and writes the next plan version
- `python -m vedit build <plan.json> [zoom/music options] [--captions ...] [--yes] [--dry-run]`: plan -> timeline
  + beat sync, zooms, music, SRT (+ caption layer, a render: ask, then `--yes`) -> `output/<name>/<name>_edit_vNNN.fcpxml`.
  Only after the user approved the plan. `--preview` then renders the preview (below).
- Every timeline command also writes `<timeline>_report.md` (decisions, media, settings, Resolve steps, command)
  and stores the clip layout in its `.json`. `python -m vedit report <timeline.json> [--show]` rewrites a missing one.
- `python -m vedit preview <timeline.json> [--long-side 960] [--yes] [--dry-run]`: low-res MP4 of a written timeline
  (`<timeline>_preview.mp4`, blur shown, SRT burned in when there is no caption layer; reads proxies when they exist).
  Light render (seconds): ask, then `--yes`.
- `python -m vedit workout-job <day folder> --music <track> [--focus ...] [--dry-run]`: `jobs/dia<N>.yaml` from
  `jobs/_workout.yaml` (the folder's clips, macros pictures as `images`, the day's clips as b-roll for the after poses).
- `python -m vedit vlog-job <clips|folder> --format portrait|landscape --music <track> [--max-words 3] [--target 60s] [--dry-run]`:
  `jobs/<name>.yaml` from `jobs/_talking_vlog.yaml` (clips in creation_time order, timeline at the footage's own size).
  Plans for talking videos add `hook` (a teaser from later, played first) and `broll_wanted` (b-roll opportunities:
  approved ones without material play as placeholder cards from cache/placeholders/; deliver refuses them).
- `python scripts/stock_search.py search "<query>" [--images] [--orientation ...]` / `get <id> --job <name> --as W1 --for WxH`:
  Pixabay stock (key PIXABAY_API_KEY in the git-ignored `.env`) -> `cache/stock/<name>/` + credits.txt. Download only what the user picked.
- `python -m vedit thumbnail <plan.json>` -> `<name>_miniaturas_vNNN.png` (6 scored candidate frames);
  `--pick C<n> --text "..." [--kind youtube|cover|both]` -> `output/<name>/<name>_miniatura_vNNN.png` (1280x720 / 1080x1920 cover).
- `python -m vedit dropin <digest.json|plan.json> [--jump J2] [--plate P2] [--seconds 0.4] [--then S006] [--yes] [--dry-run]`:
  a short low-res demo of each drop-in jump (`output/<name>/<name>_entrada_J<n>_vNNN.mp4`; light render: ask, then `--yes`).
- `python -m vedit storyboard <plan.json>`: one frame per planned segment with its title -> `<plan>_storyboard.png`
  (review before building; reads DJI .LRF twins when present).
- `python -m vedit deliver <timeline.json> --to <footage folder> [--tagline ...] [--name ...] [--yes] [--dry-run]`:
  `Archivos de edición/` (FCPXML pointed at copies of the caption and timer layers, SRT, report, creditos.txt) + `Export/`
  (`<name>.mp4`: 1080x1920 H.264 High 2-pass 16 Mbps, AAC 320k, -14 LUFS, from a full-size master of the
  originals; `descripcion.txt`). A render of minutes: dry-run first, ask, then `--yes`.
  `--profile tiktok|instagram|youtube` (`<name>_<profile>.mp4`: social = 1080 short side; youtube = the camera's size
  when bigger than the timeline with its shape, up to 4K, titles/subtitles drawn at it (DJI 1728x3072 on a 1080x1920
  workout timeline), YouTube bitrates, H.264 level computed), `--post <file>` (post text + credits), `--thumbnail <png>`, `--video-only` (another platform's MP4).
- `python scripts/score_sets.py edit_plans/<name>/<name>_sets_truth.json`: score workout set detection against
  hand-marked sets (missed exercise s / rest shown s; dia95 has one). `python scripts/set_check_timeline.py <digest.json>`:
  whole source + detected-set markers as an EDL (Resolve ignores FCPXML clip markers, resolve_notes §11).
- `python scripts/make_test_media.py`: create synthetic test clips (+ Spanish TTS `speech_es.mp4` on Windows)
- `python scripts/make_reframe_test.py`: calibration timeline for reframing (resolve_notes §15)
- `python scripts/make_resolve_tests.py`: write milestone-0 FCPXML/OTIO/SRT to `output/resolve_tests/`
- `python -m pytest`: run tests
