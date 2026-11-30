# AI Video Pre-Edit System

Python tooling that turns raw footage + a job file into an editable timeline
for the **free** DaVinci Resolve (via FCPXML/OTIO import, no scripting API).
Full plan: [docs/AI_video_preedit_roadmap.md](docs/AI_video_preedit_roadmap.md).
Resolve import findings: [docs/resolve_notes.md](docs/resolve_notes.md).

## Layout
- `input/`: original media, **read-only** (enforced by `.claude/hooks/protect_input.py`)
- `jobs/`: job.yaml files · `edit_plans/`: LLM edit plans (JSON)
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

## Rules
1. Never modify, move or delete anything in `input/`.
2. Write only to `output/`, `cache/`, `transcripts/`, `edit_plans/` (and code/docs/tests).
3. Never delete or overwrite outputs without confirmation; use version suffixes.
4. Deterministic work (silence, transcription, zooms, beats) is Python. LLM only for creative choices.
5. The LLM gets compact summaries with segment IDs, never raw media or full Whisper/ffprobe JSON.
6. Always produce a reviewable plan before building a timeline. Validate timestamps, paths, parameters.
7. Resolve quirks live inside exporters only. Add tests for media operations using `tests/media/`.
8. Ask before heavy renders, destructive actions or project changes.

## Commands
- `python scripts/make_test_media.py`: create synthetic test clips
- `python scripts/make_resolve_tests.py`: write milestone-0 FCPXML/OTIO/SRT to `output/resolve_tests/`
- `python -m pytest`: run tests
