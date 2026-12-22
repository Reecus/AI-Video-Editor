# Talking-to-camera template (skill `talking-vlog`)

The shape of every talking video: one person speaking to the camera, one or more clips, for TikTok,
Instagram or YouTube. The job comes from `jobs/_talking_vlog.yaml` (`vedit vlog-job`); the plan follows
these rules. Decisions: [talking_vlog_roadmap.md](talking_vlog_roadmap.md) §0 (2026-12-20).

## What the video is

What is said, cut tight, plus pictures where they help. No titles or end card unless the user asked for
them in phase 1 (status `titles`). Chill music under the voice (the job's track, ducked).

## Plan rules (viewer retention)

1. **Hook** (`hook`): pick the strongest line of the video (a result, a surprising claim, a question
   the video answers) and play it first: 1-3 speech segments, under ~6 s. Keep it in its place too
   (`segments`) unless hearing it twice feels redundant (then `cut` it: it plays only as the hook).
   Propose it in phase 1 as a decision for the user; no hook is fine when nothing works as one.
2. **Start fast**: after the hook, go straight to the point. Cut greetings that delay it ("hola a todos,
   bienvenidos..." can stay if it is short, cut it if it is long).
3. **No retakes, fillers or repeats**: `~Sxxx` in the digest = a retake: keep the better take. Cut false
   starts, "eh / este / o sea" segments, sentences that say again what was just said, and asides that
   lose the thread (flag doubtful ones in `low_confidence`). The user records several takes of a line:
   keep exactly one, also when the digest does not flag it (similar words a few segments apart).
   Fillers ("eeh", "yyy") inside sentences are cut before the plan: Whisper writes no word for them, so the
   job's `silence.word_gap` cuts wordless gaps, and `silence.sentence_gap` gives finer segments so each take
   is its own segment. Whisper also skips repeated takes and stretches a word over them: vedit re-transcribes
   stretched words alone (cache/transcribe_repair/), so hidden takes show up in the digest (user, 2026-12-20).
4. **Something new on screen every few seconds**: the build's punchy zooms do most of it (emphasis zooms,
   a punch-in every 2nd cut, slow pushes, a held punch-in creeps in after 6 s). The plan adds b-roll where a
   picture helps the words, and `zoom: "punch"` on lines that land a point.
5. **Recorded order** unless a move clearly helps (the hook is the usual one). Explain any move.
6. **Length**: the job's `target_duration` when there is one (+10% at most); otherwise keep what is worth
   keeping. Shorter is better for TikTok / Instagram (30-90 s); YouTube can be longer.

## B-roll opportunities (`broll_wanted`)

Mark every place where a picture would help, **even with no material**: something he names (an app, a
place, a product, a food), explains (a process, a before / after), or a long stretch of face only.
Each: `id` W1.., `over`, `offset`, `seconds` (1.5-4 s usually), `show` (what it shows, in Spanish, for the
user), `why`, `query` (stock search words in English). All start `approved: false`.

The user decides each one in phase 1: yes (`wanted_update approved true`: a placeholder card plays in
the preview until material arrives), "I'll film it", or no (`wanted_remove`). Material:
- stock: `python scripts/stock_search.py search "<query>" --orientation <format>` -> contact sheet;
  the user picks; `... get <id> --job <name> --as W1 --for <WxH>` -> `cache/stock/<name>/`;
- the user's own clips: a `broll/` folder next to the footage (the job lists it).
Then: the file in the job's `assets.broll`, `vedit digest`, `vedit plan --rebase`, and a revision with
`broll_add` (its `Bnn`, same over / offset / duration) + `wanted_remove`.
Clips from later in the same footage (a cutaway) are also b-roll: no new material needed.

## Subtitles, music, look

- Boxed subtitles, **up to** `captions.max_words` words per box (default 3), cut at pauses and at every cut
  of the edit; none under a title. Each box is one line measured in pixels with the caption font: when long
  words would not fit the frame, the box takes fewer words (user, 2026-12-20). The SRT gets the same boxes.
- Zooms (job `zooms`): emphasis zooms ease in / out over 0.3 s (`emphasis_style: push`), not cut in; a clip
  shorter than 1.5 s keeps the framing before it (no in / out / in within a second), and the rhythm leaves
  the punch-in to a zoom the plan put on the next clip (user, dia_94_5 2026-12-20).
- Sync: word starts are moved onto the voice (the cached loudness): Whisper often starts the first word after
  a pause inside the pause, so its box showed up before the voice (user, 2026-12-20).
- Music: one chill track (`Lo-Fi`, `Kinda chill`...), -24 dB under the voice, up in pauses. Tracks with a
  copyright note in their credits are refused. Credits go to the post text. When the cut is longer than the
  track, a second chill track follows it (`music.playlist: true`, crossfade). A user note like "tiktok free"
  limits a track to that platform: check it against the delivery profiles (dia_94_5 2026-12-20).
- Renders keep every picture's proportions: what overflows the frame is cropped, never squashed (user,
  dia_94_5 2026-12-20). Zoomed pushes are sampled sub-pixel (smooth), also on the blur reframe's main picture.
- Footage of the other shape (landscape on portrait): `blur` reframe (user's look).

## Post text and thumbnail

- Post text (`edit_plans/<name>/<name>_post.txt`): 1-2 short sentences that make people watch (not a
  summary of everything), then 3-5 hashtags on the last line. Spanish, the user's voice. `vedit deliver
  --post` adds the music and stock credits before the hashtags.
- Thumbnail: `vedit thumbnail <plan>` -> 6 candidate frames (sharp, face, eyes open); propose 2-3 texts of
  3-5 words (the hook's promise, not the video's title). `--pick C<n> --text "..."`: youtube 1280x720
  (landscape timelines) or cover 1080x1920 (portrait), `--kind both` for both.

## Delivery

`vedit deliver --profile tiktok|instagram|youtube`: tiktok / instagram at 1080 on the short side; youtube at
the timeline's own size (the footage's, up to 4K) and YouTube's bitrates. The timeline is the footage's
own resolution (`vlog-job`), never above it.
