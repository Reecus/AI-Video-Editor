---
name: daily-workout
description: Edit one day of the workout challenge from its footage folder, in three phases - planning (job from the folder, digest, plan, the drop-in entrance when a jump was filmed (a demo of every jump), storyboard, open questions, approval), generation (timeline + low-res preview, repeated through revisions until the user is happy) and rendering (Resolve files to "Archivos de edición", the final TikTok/Instagram MP4 + post text to "Export"). Use when the user runs /daily-workout <day folder> [planear|generar|renderizar] or asks to edit, preview or export a workout day from its folder.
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
 "drop_in": {"J1": "output/dia96/dia96_entrada_J1_v001.mp4", "J2": "output/dia96/dia96_entrada_J2_v001.mp4"},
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
   run it in the background). It prints the digest .md and the plan path. It also looks for a **drop-in
   jump** (a small jump filmed before the intro, for the entrance that falls into the empty room:
   `workout.drop_in`, on by default; needs `pip install -e .[dropin]`). A `! drop-in search failed` line:
   tell the user and go on without it.
3. **Plan** (skill `plan-edit`, steps 2-4): read only the digest .md, write the plan, validate until
   "plan OK". Follow the template and these settled choices (Day 95):
   - **the drop-in, when the digest lists `## Drop-in jumps`**: the jump was filmed for it, so the plan
     always proposes it: `"drop_in": {"jump": "J<n>", "reason": "..."}` on the likeliest jump (the higher
     one; one whose P1 is a `shot` beats a `still`; a tie: the last one before the intro). Step 4 checks
     it against the others ([workout_template.md](../../../docs/workout_template.md), Drop-in intro);
   - intro, Day-1 comparison (Day-1 b-roll over "así me veía", today's after poses from the end of the
     clip over "así me veo ahora"), weight + "esto fue lo que comí ayer" with the macros pictures (`I01`,
     `I02`...: summary over the sentence, food list held ~2 s into the next segment), watch start with
     `music_changes`;
   - round 1 / every new exercise: `demo` with its own title; repeated rounds as `glimpse`es with a
     `Ronda N` title; sets in recorded order; rest cut;
   - after poses, sign-off, `Continuará...` on black. No `timer` unless the job turns it on.
   - **title behind him** (plan `titles[].behind`): never on your own, only when the user asks for it (he
     filmed himself ducking under the title on purpose; Day 102). Then: `join_next` on the intro line before
     the walk-up, the title's `y` above the lowest top of his body (look at frames of the duck), `until` the
     line he says in front of it (workout_template.md, Title behind him).
4. **Entrada (drop-in), only when the digest lists `## Drop-in jumps`.** No jumps: no drop-in, and the
   summary says "entrada normal (no se detectó salto)".
   - `python -m vedit dropin <plan .json> --yes` renders a demo of **every** jump (light: seconds, plus
     one cutout per jump; the user asked for every jump's demo at planning: no need to ask), each
     cutting to the plan's first line, the plan's jump with its own plate and fall ->
     `output/<name>/<name>_entrada_J<n>_vNNN.mp4`. Record them in the status file (`drop_in`: jump -> demo).
   - Look at a frame strip of each yourself: frames 0, the middle of the fall, the landing frame (lead +
     fall: 18 at 30 fps with the default 0.4 s), the 2 after it, the cut to the intro, 0.3 s after it
     (`ffmpeg -i <demo> -vf "select='eq(n\,0)+eq(n\,12)+...',scale=150:-1,tile=8x1" -frames:v 1 ...`).
     Look for: any part of the person in the empty room (an arm or hand at an edge); the cutout (a
     missing hand or foot, a halo, floor or equipment cut out with the body); the feet on the floor in
     the landing frame and the clip going on from the same pose (feet still in the air there = the
     contact is early: a bug, fix it or say so); a light step at the cut; the shadow popping in or a hole
     in it.
   - A bad empty room: `--jump J<n> --plate P2` (the digest lists up to 3 per jump: `shot` = video of the
     room, `still` = one frame of it, light matched). A bad jump: leave it out.
   - Put the best one in the plan (still the new, unreviewed file: edit it, `vedit plan` again). None
     good: no `drop_in`, and step 6 says why.
5. **Storyboard:** `python -m vedit storyboard <plan>` -> `<plan>_storyboard.png` (one frame per
   segment, titles drawn; with a drop-in its first tile is the landing frame). Look at it yourself (wrong
   frames, a b-roll that shows the wrong thing).
6. **Show "what it will be"**: a short summary (the entrance: which jump, its demo, why; sections with
   times and total vs target, titles, music, b-roll and pictures, what is cut and why) + the storyboard
   path.
7. **Resolve the open questions now**, all in one message (or AskUserQuestion), for example:
   **the drop-in first** (the proposed jump with its demo path, the other demos, or no entrance),
   asides (`low_confidence`: keep or cut), words Whisper got wrong (-> job `transcript_fixes`, then
   digest + `plan --rebase`), unsure sets, missing macros screenshots, the music, the tagline for the
   post ("Día N, <tagline>! de ver si puedo...": propose one from what he says that day).
8. Changes -> revision file + `vedit plan <plan> --revise <revision>` (skill `plan-edit`; another jump,
   plate or none: `{"op": "set", "field": "drop_in", "value": {"jump": "J2", "reason": "..."} | null}`),
   new storyboard, ask again. On approval set `plan_approved` (and `tagline`) in the status file.

## Phase 2: Generación (repeat until the user is happy)

1. `python -m vedit build <approved plan> --captions off --preview --yes` (a light render: the
   approval covered it). Writes `output/<name>/<name>_edit_vNNN.*` and `_preview.mp4`.
2. **Check it yourself before showing it**: frames of the preview at the risky places, as a strip:
   `ffmpeg -ss <t> -i <preview> -frames:v 1 -vf scale=120:-1 ...` for times around b-roll ends,
   picture changes, the first frame after every b-roll / title, the watch start, the end card. Look for
   one-frame flashes, a title over the wrong set, subtitles covering a picture, black frames.
   With a drop-in, also its first second as in phase 1 step 4 (empty room, fall, landing frame and the
   two after it, the cut to the intro): the build puts music and the intro's zoom on it.
   With a title behind him: every frame of the first 0.5 s after the switch the build prints (Day 102: the
   rack's handle came over the 'D' in 2 frames only), then every 10 while he talks in front of it, zoomed on
   the letters next to his head (the letters next to his head and hair, equipment behind him drawn over the
   text, dots of the title through his face, a flicker of his outline). The first build cuts him out on the CPU (minutes; the
   approval covers it).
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
   4-6 frames of `<name>.mp4` (title, captions, a picture, the end card; with a drop-in, the landing).
4. Hand over: the two folders, the Resolve import steps (File > Import > Timeline with sizing on; the
   SRT is optional since the caption layer is on the timeline; drop the subtitle clip at the
   timecode in `<name>_reporte.md`), the post text, any missing music credit. With a drop-in: V1-V3 of
   the first second hold it (empty room, shadow, cutout with Position keyframes); until
   docs/resolve_notes.md §22 is checked, ask the user to look at that second after the import. Add the
   delivery to `delivered` in the status file.

## Rules

- Writing in the footage folder is allowed only through `vedit deliver` (new files in
  `Archivos de edición/` and `Export/`). Never write, move or delete anything else there.
- Ask before heavy renders (the caption layer, the final video). Previews are light.
- Token budget: the job, the digest .md, the plan, `vedit plan` output and small frame strips. Never
  read transcripts, the digest .json or full reports.
