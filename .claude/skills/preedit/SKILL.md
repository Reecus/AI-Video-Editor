---
name: preedit
description: One-command pre-edit of a vedit job (milestone 7) - probe, silence + transcription digest, LLM edit plan, validation, user approval, build (FCPXML + SRT + report) and a low-res preview MP4. Use when the user runs /preedit jobs/<job>.yaml or asks to "pre-edit", "run the whole pipeline" or "make the timeline" for a job from start to finish.
---

# /preedit jobs/<job>.yaml

Runs the whole chain with one review stop in the middle. Python does all frame
work; you only make the plan. Argument: a job file (or a plan file
`edit_plans/<name>/<name>_plan_vNNN.json` to resume at step 5).
Never touch originals; every output is a new version.

## 1. Check the job (cheap)

- Read the job .yaml (brief, target duration, format, style, assets).
  Check memory for preferences about this job (e.g. "keep the recorded order").
- `python -m vedit probe jobs/<job>.yaml`. Stop and tell the user if a source
  or asset is missing.
- `python -m vedit copies jobs/<job>.yaml --dry-run`. If proxies are missing,
  mention it (they make Resolve playback and the preview faster) but do not
  render them unless the user says so (heavy render: then pass `--yes`).

## 2. Digest

`python -m vedit digest jobs/<job>.yaml`: silence cut + Whisper (cached) ->
`edit_plans/<name>/<name>_digest_<hash>.md`. It prints the path for the plan.
Transcription of new footage can take minutes on the GPU; run it in the background
if it is long.

## 3. Plan

Follow the `plan-edit` skill, steps 2-4: read **only the digest .md**
(+ docs/plan_schema.md if you do not know the schema), write the plan JSON
to the printed path, run `python -m vedit plan <plan>` until it says "plan OK".
Respect the brief: if it says to keep the recorded order, `segments` must be
in digest order and you only choose what to cut.

## 4. Review stop (required)

Show the user a short summary of the review table (order, durations vs target,
cuts with reasons, b-roll, low-confidence items, warnings) and ask:
approve the plan and build the timeline + low-res preview? Changes go through
a revision file (`plan-edit`, "Revising a plan"), then ask again.
**Never build before approval.**

## 5. Build + preview

`python -m vedit build <plan> --preview --yes --captions off`
- writes `output/<name>/<name>_edit_vNNN.fcpxml` + `.srt` + `.json` + `_report.md`
  and then the preview `<name>_edit_vNNN_preview.mp4` (540x960 / 960x540,
  seconds to render; the user's approval covered it).
- `--captions off` skips the caption-layer render (ProRes 4444, heavy). Only drop it
  when the user asked for the styled caption layer; then the preview shows it too.
  Without the layer the preview burns in the SRT plainly.
- Already built without a preview: `python -m vedit preview output/<name>/<name>_edit_vNNN.json --yes`.

## 6. Hand-over

Tell the user, briefly:
- the preview path (to watch first) and the timeline/SRT/report paths;
- the Resolve steps from the report's "In Resolve" section (import with sizing
  on, SRT start timecode, the blur paste for blur framing);
- anything to check: low-confidence words/segments, dropped words, warnings.
Do not read the report or the JSON back into the conversation: the build output
already printed what matters.

## Token budget

Job yaml + digest .md + plan write + `vedit plan` output. Nothing else is read.
