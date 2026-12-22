---
name: daily-workout
description: Edit one day of the workout challenge from its footage folder, in three phases - planning (job from the folder, digest, plan, storyboard, open questions, approval), generation (timeline + low-res preview, repeated through revisions until the user is happy) and rendering (Resolve files to "Archivos de edición", the final TikTok/Instagram MP4 + post text to "Export"). Use when the user runs /daily-workout <day folder> [planear|generar|renderizar] or asks to edit, preview or export a workout day from its folder.
---

# /daily-workout <day folder> [planear | generar | renderizar]

One workout day, from raw footage to the uploaded video. Argument: the day's folder
(e.g. `"E:/Proyectos/Ejercicio/Dias 91 a 120/Dia 96"`), optionally the phase to (re)enter.
Talk to the user in their language (this user: Spanish). Python does all frame work; you make the
creative choices. Never touch originals; every output is a new file or version.

Read first: [docs/workout_template.md](../../../docs/workout_template.md) (the shape of every workout
video) and the user's memory notes on workout videos and music. Schema: docs/plan_schema.md.

## State: where are we?

`<name>` is `dia<N>` from the folder name. The state lives in `edit_plans/<name>/<name>_status.json`
(you write it; create it in phase 1):

```json
{"folder": "E:/.../Dia 96", "job": "jobs/dia96.yaml", "plan": "dia96_plan_v003.json", "plan_approved": true,
 "preview": "output/dia96/dia96_edit_v002.json", "version_approved": null, "tagline": "hoy toca pierna",
 "delivered": []}
```

Without a phase argument: no job -> phase 1; plan not approved -> phase 1 (review); plan approved but
no approved version -> phase 2; approved version -> phase 3. Tell the user which phase you are in.
A phase argument re-enters that phase (e.g. back to `generar` after a delivery: new versions are fine).

## Phase 1: Planeación (plan + every open question)

1. **Job.** If `jobs/<name>.yaml` does not exist:
   - Music: `python scripts/music_library.py` lists usable tracks (flagged ones are refused). Propose 2-3
     energetic ones for the workout part (the intro track is fixed by the template) and let the user pick.
   - `python -m vedit workout-job "<folder>" --music "<track>" [--focus "<legs|upper body|full body>"] --dry-run`,
     then without `--dry-run`. It lists the clips and pictures it found (pictures = macros screenshots).
   An existing job is kept; edit it only for what the user asks (music, `transcript_fixes`, brief).
2. `python -m vedit probe jobs/<name>.yaml` (stop if something is missing), then
   `python -m vedit digest jobs/<name>.yaml` (transcription of new footage takes minutes on the GPU:
   run it in the background). It prints the digest .md and the plan path.
3. **Plan** (skill `plan-edit`, steps 2-4): read only the digest .md, write the plan, validate until
   "plan OK". Follow the template and these settled choices (Day 95):
   - intro, Day-1 comparison (Day-1 b-roll over "así me veía", today's after poses from the end of the
     clip over "así me veo ahora"), weight + "esto fue lo que comí ayer" with the macros pictures (`I01`,
     `I02`...: summary over the sentence, food list held ~2 s into the next segment), watch start with
     `music_changes`;
   - round 1 / every new exercise: `demo` with its own title; repeated rounds as `glimpse`es with a
     `Ronda N` title; sets in recorded order; rest cut;
   - after poses, sign-off, `Continuará...` on black. No `timer` unless the job turns it on.
4. **Storyboard:** `python -m vedit storyboard <plan>` -> `<plan>_storyboard.png` (one frame per
   segment, titles drawn). Look at it yourself (wrong frames, a b-roll that shows the wrong thing).
5. **Show "what it will be"**: a short summary (sections with times and total vs target, titles, music,
   b-roll and pictures, what is cut and why) + the storyboard path.
6. **Resolve the open questions now**, all in one message (or AskUserQuestion), for example:
   asides (`low_confidence`: keep or cut), words Whisper got wrong (-> job `transcript_fixes`, then
   digest + `plan --rebase`), unsure sets, missing macros screenshots, the music, the tagline for the
   post ("Día N, <tagline>! de ver si puedo...": propose one from what he says that day).
7. Changes -> revision file + `vedit plan <plan> --revise <revision>` (skill `plan-edit`), new storyboard,
   ask again. On approval set `plan_approved` (and `tagline`) in the status file.

## Phase 2: Generación (repeat until the user is happy)

1. `python -m vedit build <approved plan> --captions off --preview --yes` (a light render: the
   approval covered it). Writes `output/<name>/<name>_edit_vNNN.*` and `_preview.mp4`.
2. **Check it yourself before showing it**: frames of the preview at the risky places, as a strip:
   `ffmpeg -ss <t> -i <preview> -frames:v 1 -vf scale=120:-1 ...` for times around b-roll ends,
   picture changes, the first frame after every b-roll / title, the watch start, the end card. Look for
   one-frame flashes, a title over the wrong set, subtitles covering a picture, black frames.
   Fix what is clearly a bug (code or plan) before showing it; mention what you are unsure of.
3. Hand over: preview path, what changed since the last version, anything to check. Ask for feedback.
4. Feedback -> revision (skill `plan-edit`) -> next plan version -> build again (step 1). New pictures in
   the folder: add them to the job's `assets.images`, digest, `plan --rebase`, then revise.
5. When the user says the version is good: set `version_approved` (the timeline .json) in the status file.

## Phase 3: Renderización (files for Resolve + the final video)

1. Dry run first, then ask once (the final render takes minutes):
   `python -m vedit build <approved plan> --captions boxed --yes` -> a new timeline version, identical to
   the approved one plus the styled caption layer (Resolve needs it; ask: it is a ProRes render).
2. `python -m vedit deliver <that timeline .json> --to "<folder>" --tagline "<tagline>" --dry-run`, then
   with `--yes`. It writes, never overwriting (a second delivery gets `_v2`):
   - `<folder>/Archivos de edición/`: `<name>.fcpxml` (originals + its caption layer copy),
     `<name>.srt`, `<name>_subtitulos.mov`, `<name>_reporte.md`, `creditos.txt`
   - `<folder>/Export/`: `<name>.mp4` (1080x1920, H.264 High 2-pass 16 Mbps, AAC 320k, -14 LUFS) and
     `descripcion.txt`
3. Check the final file: the command prints its real size, frame rate, bitrate and loudness. Look at
   4-6 frames of `<name>.mp4` (title, captions, a picture, the end card).
4. Hand over: the two folders, the Resolve import steps (File > Import > Timeline with sizing on; the
   SRT is optional since the caption layer is on the timeline; drop the subtitle clip at the
   timecode in `<name>_reporte.md`), the post text, any missing music credit. Add the delivery to
   `delivered` in the status file.

## Rules

- Writing in the footage folder is allowed only through `vedit deliver` (new files in
  `Archivos de edición/` and `Export/`). Never write, move or delete anything else there.
- Ask before heavy renders (the caption layer, the final video). Previews are light.
- Token budget: the job, the digest .md, the plan, `vedit plan` output and small frame strips. Never
  read transcripts, the digest .json or full reports.
