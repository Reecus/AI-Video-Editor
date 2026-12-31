# Workout video template (20-minute exercise challenge)

How every exercise video is cut. Measured on 2026-12-08 from the user's published renders
(`E:/Proyectos/Ejercicio/**/Dia{30,40,50,60,70,80,90,91,92}.mov`, 1080x1920, 29.97 fps, 75-168 s) plus the
user's own rules from that day. Job template: [jobs/_workout.yaml](../jobs/_workout.yaml)
(`vedit workout-job <day folder>` fills it in). The whole workflow, plan -> previews -> final video:
skill `daily-workout` (`.claude/skills/daily-workout/SKILL.md`). Plans follow
[plan_schema.md](plan_schema.md); this file says what goes in them.

## Shape (in this order)

| # | Part | Length | How |
|---|---|---|---|
| 1 | Drop-in (optional) | ~1 s | he falls from above into the empty room and lands (plan `drop_in`, section below), when he filmed a jump before the intro; else a teaser rep, only when the footage has a good one |
| 2 | Intro | 3-8 s | "Hoy es el día N, viendo si puedo ponerme mamado haciendo 20 minutos de ejercicio al día" (+ what today is: "hoy toca pierna"). Title `DÍA N` over its first 2-3 s; the number he says gets an emphasis push-in (always: the build forces it under the `DÍA N` title, user Day 101) |
| 3 | Day-1 comparison | 2-4 s | "este soy yo en el día 1 y así me veo ahora": a Day-1 b-roll clip over his line (table below). Here or after the after-poses |
| 4 | Before poses | 4-10 s | front, double biceps, side, back (~1 s each), as filmed |
| 5 | Watch start | 1-2 s | watch close-up at 00:00, "vamos a darle" / "corre tiempo". **The music changes here** (`music_changes`) (and the timer starts, `timer.start`, when `workout.timer` is on) |
| 6 | Workout | 35-60 s | every set in recorded order, rest cut (below) |
| 7 | Totals (optional) | 2-3 s | a list title of total reps as the workout ends (days 40-60 had one) |
| 8 | Watch end | 1-3 s | watch with the final time, "terminamos a los 19 minutos 56 segundos" |
| 9 | After poses | 6-12 s | same poses as the start |
| 10 | Sign-off | 3-15 s | short reflection, "1% mejor cada día. Nos vemos en la siguiente." (selfie close-up) |
| 11 | End card | 2-3 s | `hold_end` black with the title `Continuará...` (a finale: plain black, no title) |

Target 80-110 s. Keep the chronological order (no re-ordering), except the Day-1 clip.

## Sets

- Each set: the first rep (1-2 s) at normal speed, then sped up: `show: demo` for every **new** exercise;
  repeats of an exercise `fast` (faster) or `glimpse` (about 1 s). 20 minutes of training end up as
  35-60 s, each set 2-6 s on screen.
- Rest between sets is cut. Keep the short spoken rep counts only when they add something; the title
  says the count.
- A set the detector missed: one rep of it at normal speed as b-roll of the day's clip (a moving stretch,
  not the pause at the top) over a short carrier, e.g. his spoken count after the round, with
  `"sound": "off"` and `"zoom": "none"` on the carrier: the count's own sound under the b-roll sounds odd
  (user, Day 101).
- Many identical rounds (an EMOM): every other round close (plan `scale` + `position`; push-ups: `1.8`,
  `[0, 39]`, the body is in the lower half), and the total-only timer if he asks (Days 100-101).

## Titles (Montserrat SemiBold, white, centred)

- `DÍA N` over the intro. A `*` marks a correction of what he said (`DÍA 94*`, `12 Press Plano*`).
- One title per set over its sped-up part (`part: fast` / `glimpse`): number first, the exercise as he
  names it, only the first word capitalised (not Title Case; user, 2026-12-08), as in the published videos: `15 Air squats`, `20 Elevaciones de talón`, `10 Búlgaras`, holds
  as `20s Dead hang`. Extras when they help: `(una pierna...)` / `(otra pierna...)`, `Descanso...`,
  `+ 2 Pull ups`.
- Totals list (optional): one title, one line per exercise (`60 Lagartijas` ...).
- `Continuará...` over the black `hold_end` (2-3 s).

## Subtitles

On, boxed preset, one word per box (the job defaults). **No subtitles while a title is on screen**
(`style.subtitles_under_titles: false`, the default): the build leaves those words out of the SRT and
the caption layer.

## Asides and funny moments

He often makes a joke or a comment during the session ("pausa, porque rompí mi caja", "sudo un chingo").
Do not decide for him: keep each short aside in the plan with `role: "aside"` and list it in
`low_confidence` with the note `aside: keep or cut at preview`. He decides when he previews the edit;
cutting one later is a `remove` revision. Leave out only false starts, mumbling and long tangents
(and say so in `cut`).

## Day-1 comparison clips (b-roll assets)

Upper body or lower body, matching what the day trains. Use a plan `broll` entry with `start` /
`duration` (seconds in the asset), `fit: "fill"`, over the segment where he says "este soy yo en el día 1";
its sound is muted (his voice goes on).

| Day's focus | Asset (job `assets.broll`) | `start` | `duration` | What it shows |
|---|---|---|---|---|
| upper body / whole body | `Dia 1/Dia1-1.mp4` | 265.5 | 3-11 | arms out, double biceps (268.0), side (270.5), back (273.5) |
| upper body, front | `Dia 1/Dia1-1.mp4` | 277.0 | 2-4 | standing front, hands on hips |
| whole body, front | `Dia 2/Dia2-1.mp4` | 12.0 | 2-4 | standing front |
| legs (leg day) | `Dia 2/Dia2-1.mp4` | 237.5 | 2-4 | bending forward, legs in frame (days 60 and 70) |

`Dia 3/Dia3-3.mp4` has no posing (squatting selfie). Day-1 clips are 25 fps: fine on the 29.97 timeline.

## Music

- Two parts: a chill track for the intro (`E:/Proyectos/Musica/Lo-Fi/Hideaway/Hideaway.m4a`), then an
  energetic track from the start of the workout to the end. Job: `assets.music: [intro, workout]`,
  `music.playlist: true`; plan: `music_changes: ["<watch-start segment>"]`.
- Pick the workout track from the usable list: `python scripts/music_library.py` (`--all` shows the
  flagged ones). A track whose credits file (`credits.txt`, `creditos.txt` or `credit.txt`) has the user's
  note about a copyright problem ("tiktok tiene pedos", "no usar") is refused by the build; copies of a
  flagged song in other folders count too. No credits file = fine. Epidemic Sound tracks (`ES_` files) are
  fine: the user subscribes, but vedit cannot download from Epidemic Sound; new ones have to be saved into
  the library by hand first.
- Level: `music.volume_db: -22` under his (quiet) voice, louder in pauses (ducking); the published videos
  sit near -20 LUFS.
- Credits for the description come from the tracks' credits files (`output/<name>/credits.txt`), without
  the user's notes. The description itself follows `creditos.txt` in each day's folder: "Día N de ver si
  puedo ponerme mamey haciendo 20 minutos de ejercicio al día. ¡Se aceptan comentarios constructivos!",
  the music credit, `#ejercicioencasa #diaN #motivacion`.

## Timer (built by vedit since 2026-12-12; off by default)

**Off for now (user, 2026-12-12):** he did not like how the drawn timers look and will film a physical
watch instead. Plans get no `timer` unless the job sets `workout.timer: true`. The rest of this section
describes the layer for when it is turned back on. Day 100 (2026-12-28, an EMOM of one exercise): he asked
for the total only, "solamente el timer del ejercicio, no el del descanso": job `workout.timer_rest: false`
leaves the red line out, and `workout.timer_position: [0.17, 0.14]` put it top left over the wall: he stood
close to the camera, so top centre covered his head and eyes. Twenty identical rounds also got a framing change:
plan `scale: 1.5` + `position: [0, -12]` (head kept in when he stands) on every other round's glimpse.


Two lines of seven-segment digits (MM:SS) at the top centre, as in the published videos (measured on
Dia92.mov): white = total time since the watch started, centred at 15% of the height; dark red =
accumulated rest, at 20%. The user's rules (2026-12-12):
- rest = all the time he is not doing an exercise (talking between rounds included);
- the numbers show real recorded time, so they run as fast as the clip is sped up, and jump over cuts;
- from the watch-start segment ("corre tiempo") until just before the after poses: plan
  `"timer": {"start": "<watch start>", "end": "<after poses>"}`;
- after the last set both freeze (he stops the watch).
Exercise time comes from the digest's sets (vedit.motion), cut ones included. The build renders it as a
transparent ProRes 4444 layer on the top track (`<edit>_timer.mov`, a render: asks, or `--yes`); the
preview draws it even when the layer is not rendered (vedit.timer).

## Drop-in intro (plan `drop_in`, vedit.dropin)

His hand-made hook (Days 20, 30, 60, 90): the video opens on the empty room, he drops in from above the
frame, lands, and the clip cuts to "Hoy es el día N...". He films it as a small jump before the intro,
then a few seconds of the empty room (after the jump is best: the DJI's light is closest to the landing).

| Part | His edits (published renders) | vedit |
|---|---|---|
| Empty room | 0.17-0.33 s | 0.2 s (`LEAD`) |
| Fall | 0.17-0.27 s, linear | 0.4 s with gravity (plan `seconds`, 0.25-0.5), one Position keyframe per frame; at the end as fast as his own falls |
| Landing | 0.33-0.53 s | until he is steady (the top of his body still 3 frames), 0.2-2 s |
| Total | 0.63-1.0 s | ~1 s |

How it is made (no work in Resolve):
- `vedit digest` (job `workout.drop_in: true`, the default with `workout.sets`) looks for jumps in each
  clip before its first words: the 10 fps motion frames find the jump, the person model (u2net, Apache-2.0)
  the jump, his head the frame his feet are back on the floor (one free-fall parabola from take-off,
  then his legs braking it: the feet of the mask alone land up to 4 frames early on a low jump), and the still, empty
  stretches of the room (nothing moving, no arm at the edge) ranked by how close their light is.
- Planning (skill `daily-workout`): whenever the digest lists a jump, the plan proposes the drop-in and
  `vedit dropin <plan .json> --yes` renders a short demo of every jump, cutting to the plan's first line
  (`--plate P2` tries another empty-room shot); the best one goes in the plan, the user picks from the
  demos (or no entrance). The storyboard opens on the landing frame.
- The build: V1 the empty room (the shot when its light is within 1.5% and nothing moves in it, else a
  still of it with the light matched zone by zone), V3 the cutout PNG of the contact frame (BiRefNet MIT
  matte, gated by the person model so equipment behind him stays out) falling with Position keyframes, V2
  his shadow (ProRes 4444) fading in over the last 60% of the fall (carried on behind his body), then V1
  the clip from the contact frame. Beat sync never moves the cut where he lands.
- Models: downloaded once to `cache/models/` (`pip install -e .[dropin]`: onnxruntime).
- Day 20's falling debris and outfit change stay a Resolve effect.

## Title behind him (plan `titles[].behind`, vedit.behind; only when he asks)

Day 102 (2026-12-30): he walks up to the camera, ducks as if passing under `DÍA 102` and stands up in front of
it. **Never proposed by the planner: only when the user asks for it** (he films the gesture on purpose). Plan:
- the intro's two lines as one take: `join_next` on the first (the walk-up between them, which the silence cut
  removed, plays);
- the title `y` high enough that he really gets under it: on Day 102 the top of his back got down to 49% of the
  height, `DÍA 102` at the centre (its letters 45-55%) would have touched him, at `0.4` (35-45%) he passed under
  it with ~4% to spare;
- `until` the line he says in front of it (Day 102: behind him for all of "Viendo si puedo ponerme mamado...";
  no subtitles under it, as under every title).
The build finds the frame he is fully under the letters (the person model on the .LRF), and from there cuts him
out of the original (BiRefNet on a square crop around the title band, the bars behind him left out by a clean
plate of the room, compared with a 1-pixel shift tolerance since the rack moves when he brushes it; small holes
in his face filled) above the title until it ends. No pass under: the title stays in front (a warning). First
build: ~7 s a frame on the CPU (Day 102: 135 frames, 17 min), then cached. Check the preview frames as he comes
up, every frame of the first 0.5 s (Day 102: the handle came over the 'D' in 2 frames only): the letters next to
his head and hair, the bars.

## Not built by vedit (yet)

- One-off effects (the Day 70 flash), black-and-white talking inserts (Day 92), voice-over narration
  recorded afterwards (Days 90, 92): the user adds these in Resolve.
