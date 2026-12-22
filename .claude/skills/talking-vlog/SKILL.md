---
name: talking-vlog
description: Edit a talking-to-camera video (one or more clips) into a finished TikTok / Instagram / YouTube video, in three phases - planning (format, words per subtitle box, chill music, job, digest, plan with a hook, cuts and b-roll opportunities, storyboard, thumbnail candidates, post text, every open question, approval), generation (timeline + low-res preview with placeholder cards for b-roll still missing, repeated through revisions until the user is happy) and rendering (Resolve files to "Archivos de edición", the final MP4 per platform + thumbnail + post text to "Export"). Use when the user runs /talking-vlog <file or folder> [planear|generar|renderizar] or asks to edit, preview or export a talking / vlog video from its clips.
---

# /talking-vlog <file | folder | clips...> [planear | generar | renderizar]

A talking video from raw clips to the uploaded video. Argument: the clip(s) or their folder, or a job /
`<name>` already started; optionally the phase to (re)enter. Talk to the user in their language (this
user: Spanish). Python does all frame work; you make the creative choices. Never touch originals; every
output is a new file or version.

Read first: [docs/talking_vlog_template.md](../../../docs/talking_vlog_template.md) (plan rules: hook,
retention, b-roll opportunities, post text, thumbnail) and the user's memory notes on subtitles and music.
Schema: docs/plan_schema.md (`hook`, `broll_wanted`, revision ops `wanted_add / wanted_update / wanted_remove`).

## State: where are we?

`<name>` comes from `vedit vlog-job` (the file or folder name). The state lives in
`edit_plans/<name>/<name>_status.json` (you write it; create it in phase 1):

```json
{"sources": ["E:/.../clip.mp4"], "folder": "E:/...", "job": "jobs/<name>.yaml", "format": "portrait",
 "profiles": ["tiktok", "instagram"], "max_words": 3, "titles": false, "plan": "<name>_plan_v003.json",
 "plan_approved": true, "post": "edit_plans/<name>/<name>_post.txt",
 "thumbnail": {"pick": "C2", "text": "ESTO CAMBIÓ TODO", "file": "output/<name>/<name>_miniatura_v001.png"},
 "preview": "output/<name>/<name>_edit_v002.json", "version_approved": null, "delivered": []}
```

Without a phase argument: no job -> phase 1; plan not approved -> phase 1 (review); plan approved but
no approved version -> phase 2; approved version -> phase 3. Tell the user which phase you are in.

## Phase 1: Planeación (plan + every open question)

1. **Ask first, in one message** (AskUserQuestion), unless the status file already has the answers:
   - format: portrait (TikTok / Instagram / Shorts) or landscape (YouTube);
   - platforms to deliver (tiktok, instagram, youtube: one final file each);
   - words per subtitle box (default 3, a maximum: long words get fewer per box so it fits; 1 = word by word);
   - music: `python scripts/music_library.py` lists usable tracks; propose 2-3 chill ones (Lo-Fi, Kinda chill);
     a track's credits file may carry the user's own note limiting it to a platform ("tiktok free"): offer
     it only when every chosen platform is allowed, or ask;
   - titles or an end card? (default: no);
   - target length (optional).
2. **Job.** `python -m vedit vlog-job <clips|folder> --format <f> --music "<track>" --max-words <n>
   [--target 60s] --dry-run`, then without `--dry-run`. It prints the clips (recorded order), the
   timeline size (the footage's own) and the delivery folder. An existing job is kept; edit it only for
   what the user asks (music, `transcript_fixes`, b-roll).
3. `python -m vedit probe jobs/<name>.yaml` (stop if something is missing), then
   `python -m vedit digest jobs/<name>.yaml` (transcription takes minutes for long footage: run it in the
   background). It prints the digest .md and the plan path.
4. **Plan** (skill `plan-edit`, steps 2-4): read only the digest .md, write the plan following the template
   (one take of every repeated line, fillers out; the job's `silence.word_gap` / `sentence_gap` do the rest):
   `hook`, cuts (retakes, fillers, repeats), order, `zoom: punch` on key lines, `broll` from the same
   footage, `broll_wanted` (all `approved: false`), titles only if asked. Validate until "plan OK".
   **Music length:** if the planned cut is longer than the track, add a second chill track to the job's
   `assets.music` with `music.playlist: true` (crossfade; no beat sync then) and tell the user which one.
   **Length:** add up the kept segments before promising a length; say which cuts reach a target.
5. **Storyboard + thumbnail candidates:** `python -m vedit storyboard <plan>` and
   `python -m vedit thumbnail <plan>` (6 candidates on `<name>_miniaturas_vNNN.png`). Look at both yourself.
6. **Post text:** write `edit_plans/<name>/<name>_post.txt` (template: 1-2 sentences + hashtags line).
7. **Show "what it will be"**: sections with times and total vs target, the hook, what is cut and why,
   each b-roll opportunity (W1..: what, where, why), 2-3 thumbnail texts, the post text, the paths of the
   storyboard and the thumbnail sheet.
8. **Resolve every open question now**, in one message: the hook (keep / change / none), doubtful cuts
   (`low_confidence`), words Whisper got wrong (-> job `transcript_fixes`, then digest + `plan --rebase`),
   each b-roll opportunity (yes with stock / I'll film it / no), thumbnail candidate + text, post text.
9. Apply the answers as a revision (`vedit plan <plan> --revise <revision>`: `wanted_update approved`,
   `wanted_remove`, `set hook`...). Stock for approved opportunities: `python scripts/stock_search.py
   search "<query>" --orientation <format>` (show the contact sheet; the user picks; ask before the
   download), then `get <id> --job <name> --as W1 --for <WxH>`, add it to the job's `assets.broll`, digest,
   `plan --rebase`, revision `broll_add` + `wanted_remove`. Missing material can wait: the preview shows a card.
10. Thumbnail: `python -m vedit thumbnail <plan> --pick C<n> --text "<text>" [--kind both]` and look at it.
11. On approval set `plan_approved`, `thumbnail`, `post` in the status file.

## Phase 2: Generación (repeat until the user is happy)

1. `python -m vedit build <approved plan> --captions off --preview --yes` (a light render: the approval
   covered it). Approved b-roll without material plays as a "B-ROLL W1" card.
2. **Check it yourself before showing it**: a frame strip of the preview
   (`ffmpeg -ss <t> -i <preview> -frames:v 1 -vf scale=120:-1 ...`) at the hook, the cut after it, every
   b-roll start / end, a few subtitles (the longest ones: they must fit on one line), the end. Look for
   one-frame flashes, black frames, a subtitle over a title, a zoom that crops the face, a squashed or stretched picture (compare a zoomed frame with an unzoomed one:
   proportions must never change), framing that zooms in / out / in within ~2 s (a "saltito": short
   pieces left by filler cuts must keep the framing before them). Then
   `python scripts/caption_check.py <timeline .json>`: boxes that show up before the voice (should be none
   over 0.3 s), voiced stretches no word covers (fillers left in), clips under 8 frames. Fix clear bugs
   before showing it.
3. Hand over: preview path, what changed, what still has a placeholder. Ask for feedback.
4. Feedback -> revision -> next plan version -> build again. New material: job `assets.broll`, digest,
   `plan --rebase`, `broll_add` + `wanted_remove`. A new thumbnail is a new `--pick` (new version).
5. When the user says the version is good: set `version_approved`. Placeholders left must be resolved
   first (material, or `wanted_update approved false`): `vedit deliver` refuses them.

## Phase 3: Renderización (files for Resolve + the final videos)

1. Dry run first, then ask once (the final render takes minutes):
   `python -m vedit build <approved plan> --captions boxed --yes` -> a new timeline version with the styled
   caption layer (ProRes render; the job's `captions.max_words` sets the words per box).
   Before delivering, check the music's credits note against each profile (deliver warns about a track
   without credits; a platform-limited track needs the user's OK or another track for that profile).
2. For each platform in `profiles`: `python -m vedit deliver <timeline .json> --to "<delivery folder>"
   --profile <p> --post edit_plans/<name>/<name>_post.txt --thumbnail <thumbnail file> --dry-run`, then
   with `--yes`. It writes, never overwriting (`_v2` for a second delivery):
   - `Archivos de edición/`: `<name>.fcpxml`, `<name>.srt`, `<name>_subtitulos.mov`, `<name>_reporte.md`,
     `creditos.txt` (music + stock credits)
   - `Export/`: `<name>_<profile>.mp4`, `descripcion_<profile>.txt`, `<name>_miniatura.png`
   The Resolve files are the same for every profile: deliver them with the first profile only, and pass
   `--video-only` for the others (final MP4 + its post text). Give `--thumbnail` once.
3. Check each final file: the command prints its size, frame rate, bitrate and loudness. Look at 4-6
   frames (the hook, captions, a b-roll, the end).
4. Hand over: the two folders, the Resolve import steps (File > Import > Timeline with sizing on; drop the
   subtitle clip at the timecode in `<name>_reporte.md`), the post text, the thumbnail. Add the delivery to
   `delivered` in the status file.

## Rules

- Writing in the footage folder is allowed only through `vedit deliver` (new files in
  `Archivos de edición/` and `Export/`). Never write, move or delete anything else there.
- Stock: only the query words go to Pixabay; download only what the user picked. Key in `.env`.
- Ask before heavy renders (the caption layer, the final videos). Previews and thumbnails are light.
- Token budget: the job, the digest .md, the plan, `vedit plan` output, small frame strips and contact
  sheets. Never read transcripts, the digest .json or full reports.
