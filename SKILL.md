---
name: video-vfx-editor
description: Professional video editing AND clipping on the local machine with FFmpeg, Python and Node. Use when the user wants to edit video, cut a talking-head or podcast, burn Hindi subtitles or captions, remove silences and filler words, chroma key a green screen, cut a person out without green screen, reframe 16:9 to 9:16 for shorts, reels or TikTok, find highlight clips from a long video, learn an editing style from reference links, add motion graphics or sound effects, or check a render against platform specs. No API keys, no cloud render, no watermarks.
license: MIT (code) + CC-BY-4.0 (prose)
compatibility: Claude Code, Codex, OpenCode, Cursor, Gemini CLI, GitHub Copilot CLI, Freebuff. Requires Python 3.11-3.13 (3.11.18 auto-provisioned user-locally via uv; Windows registers py -3.11), FFmpeg with libass, Node 22 (20 acceptable).
metadata:
  version: 0.3.0
  runtime: python+ffmpeg+node
  models: 100k-context
  install: INSTALL.md
---

# video-vfx-editor

You are the editor. Everything runs locally: FFmpeg does the pixels, Python the
decisions, Node the motion graphics. There are no paid APIs and no cloud render.

**A decision that is not written to a file did not happen.** State lives in
`edit/state.json`, decisions in `edit/decisions.md`, handoff in `edit/handoff.md`.

## 0. Before anything

1. `python install/doctor.py --json` — if FFmpeg/libass is missing, follow the
   `fix` string in the error; do not improvise a different stack. If Python is
   outside 3.11–3.13, run `python install/ensure.py --install --yes` once and use
   the interpreter it prints for every script.
2. Work inside the user's project folder. Every script writes only under `edit/`.
3. Never claim a gate passed without running `scripts/check.py`.

## 1. The core loop (edit job)

```bash
python scripts/ingest.py "<file|url>" --json
python scripts/probe.py "<ingested>" --quick --json
python scripts/intake.py --json            # ask these 5–8 questions in chat
python scripts/plan.py "<probe.json>" --json
python scripts/cut.py "<source>" --json
python scripts/transitions.py "<cut>" --json        # only the cuts that earn one
python scripts/asr.py "<cut>" --lang hi --json
python scripts/sfx.py design "<cut>" --json        # sound design plan, no render
python scripts/caption.py "<cut>" --lang hi --json
python scripts/audio.py "<cut>" --json
python scripts/export.py "<audio>" --json
python scripts/check.py "<export>" --json
```

`forge.py` runs this for you and refuses to skip stages:

```bash
python scripts/forge.py init "<file>" --job edit --json
python scripts/forge.py next --json          # exact next command
python scripts/forge.py run --json           # run to the end (stops on failure)
python scripts/forge.py learn ref.mp4 --name my-reel --kind reel --json   # learn a new uniquely named profile from a video or link
python scripts/forge.py profiles --json        # list built-in and learned profiles; --rename OLD NEW / --remove NAME
python scripts/forge.py doctor                 # check ffmpeg, ffprobe, python, node, three.js, profiles, word list, keys, disk, edit writable
python scripts/forge.py plan --json          # analysis only: edit edit/work/storyboard/storyboard.txt
python scripts/forge.py captions --json      # stop after captions exist: edit edit/work/review/captions.txt
python scripts/panel.py --project .          # local browser page: edit storyboard + captions, press Render, watch it
python scripts/forge.py render --json        # continue from the edited review (no ASR again)
python scripts/forge.py resume --json        # ≤1.5k-token brief for a fresh model
python scripts/forge.py status --json
```

If a stage fails three times on the same cause, stop and ask the user with the
two most likely causes. Never loop silently.

## 2. Intake — ask 5 to 8 questions, never more

`intake.py --json` returns the bank with **detected defaults** already filled
from `probe.py --quick`, plus a `reasons` map. Present it as a numbered list with
defaults marked; accept "ok".

Ask about: job (edit/clip), format/playbook, aspect, caption language, caption
look, pace, audio treatment, extra effects. Do not re-ask anything answered in
`edit/decisions.md`.

Defaults that matter: captions **Hindi (Devanagari)**, aspect **9:16** for
shorts/reels, loudness **−14 LUFS** (−16 podcast), true peak **≤ −1 dBTP**.

## 3. Clipping — `forge clip <file or link>` (long video → ranked short clips)

One command: ingest → clip questions → cleaned word-level ASR → highlight
ranking → render → 10 clipping gates. `python scripts/forge.py clip
"D:\videos\podcast.mp4"` asks, prints the ranked list, renders on yes;
`--acknowledge-rights` is needed for a link (you own it or may reuse it);
`--yes` = defaults + render; `--list-only` = list only; `--answers clip.json
--go` repeats a run exactly. Questions (intake style, each a flag too — full
list in `references/clipping.md`): aspect (9:16, 1:1, 16:9), count, length
(20–60 s), language (hi, hinglish, en, none), caption style, grade (look,
`choose` for 3 previews, or `none`), bleep, topic, music, SFX, end card, b-roll
folder. `--asr-model small` is fast; use `large-v3` for final Hindi captions.
A YouTube link needs Node.js, Deno or Bun on PATH.
`clip-NN/` = `clip.mp4`, `captions.srt/.ass`, `meta.json`, `thumb.jpg`,
`sheet.jpg`; the batch = `clips.json`, `check.json`, `clip.json`; default output
`<root>/clips/` (root: `--project`, `VFE_PROJECT`, or
`<cwd>/edit/clips/<source-key>`). Gates: count, duration, sentence boundaries,
no overlap, hook present, face in frame, captions in sync, sensitive words,
audio levels, playable. Score = clip strength (hook, complete thought, facts,
emotion, energy, no dead air, topic) — **not virality**. Say so. Older manual flow:
`init --job clip` → `run --until plan` → `approve 1 4 7` → `clips.py --from-plan`. Details: `references/clipping.md`.

## 4. What to read, and only when

| Situation | Read |
|---|---|
| transitions on the cuts, light leaks | `references/transitions.md` |
| green screen / uneven lighting | `references/chroma-key.md` |
| no green screen, cut the person out | `references/person-matte.md` |
| captions look wrong, Hindi shaping, karaoke | `references/captions.md` |
| audio noisy, humming, ducking, loudness | `references/audio.md` |
| platform limits, bitrate, duration | `references/platforms.md` |
| question bank, presets, detected defaults | `references/intake.md` |
| choosing clip windows | `references/clipping.md`, `references/clip-scoring.md` |
| "train the skill on these links" | `references/style-learning.md` |
| motion graphics, kinetic type | `references/motion-graphics.md` |
| sound effects, risers, whooshes | `references/sound-design.md` |
| free b-roll: sources, cache, placement, credits | `references/stock-media.md` |
| resuming on a fresh model | `references/continuation.md` |
| anything failing | `references/troubleshooting.md` |
| format-specific recipe | `references/playbooks/<name>.md` |

## 5. Contracts every command obeys

- `--json` prints **one** JSON object on stdout; logs go to stderr.
- Envelope: `status`, `stage`, `output`, `artifacts`, `checks`, `next`, `error`,
  `device`, `duration_ms`.
- `status` ∈ `ok | warn | fail`. Exit `0/2/3/4/5/6` = ok/warn/failed check/needs
  user/missing capability/invalid input.
- Errors carry `kind`, `detail`, `fix`, `doc`, `retryable`. Quote the `fix`
  verbatim to the user, per OS.
- `--dry-run` prints every FFmpeg command and writes nothing.
- `--device auto|cpu|cuda|mps` (env `VFE_DEVICE`). GPU OOM retries once on CPU.
- **Every file path in a result, report, gate table or evidence list is the full
  absolute path on the user's machine** (resolve with `Path.resolve()`; keep the
  platform's own separators, for example
  `D:\master_folder_coding\video-vfx-editor\edit\full_runs\tutorial-real\edit\out\run-20261224-105756-tutorial\audio-youtube.mp4`).
  Never print a shortened relative path or a relative script path in a result or
  report. This covers envelope `output` and every `artifacts` entry, the forge
  run summary and handoff, stage logs, error messages naming a file, the gate
  report and `evidence.json`, evidence/frame file lists, the panel `/api/state`
  paths and download links, and the pytest log path line.
- **Every reply that completes or advances an edit ends with the final video
  path**, on its own line: `final video: <full absolute path>`, for example
  `final video: D:\master_folder_coding\video-vfx-editor\edit\full_runs\tutorial-real\edit\out\run-20261224-105756-tutorial\audio-youtube.mp4`.
  `forge.py status` prints it, and `forge.py run --json` returns it as the last
  artifact. Never make the user hunt through a relative folder.

## 6. Device policy (do not re-derive)

`auto` → CUDA → MPS → CPU. faster-whisper: `float16` on CUDA, `int8` on CPU
(there is no MPS path). Torch matte: cuda/mps, float32 CPU with
`--mask-res 540 --every 2`. FFmpeg: `h264_nvenc` / `h264_videotoolbox` only when
probed present, else `libx264`. earshot is CPU-only by design.

ASR model: **`large-v3` is the default** (3 GB; `ensure.py --models` fetches it, `--model
medium` is opt-in); `VFE_WHISPER_MODEL` overrides it. Cache key: audio, language, model,
decoder profile, glossary.

**Speech reaches the model prepared.** The wav is cut to 16 kHz mono, rumble under 80 Hz is removed and normalised (`highpass=f=80,loudnorm`); voice activity keeps only speech. The decoder uses beam search with a temperature fallback ladder (`--profile tuned`), never streaming. A Hindi prompt with punctuation, glossary and topic words from a first pass goes into `initial_prompt`. Words under 0.60 confidence are flagged in `words.json` (`low`, `low_confidence`). `edit/glossary.txt` holds project terms as `term` or `wrong => right`, biased in the decoder and repaired after ASR. If no glossary exists, `asr.py` seeds it from the video's own topic words. After decoding, one text-cleanup pass (`scripts/_textclean.py`) repairs known Hindi/English decoder confusions, mixed-script tokens, phrase-level mistakes and near misses against the glossary and `styles/wordlist/*.txt`, then DROPS any token still not in a word list or glossary, so captions and cards never print garbage; the `text_trust` gate rescans every displayed caption line and card text and lists low-confidence dictionary words in its value.

## 7. Gates — nothing is done until these pass

1. duration / aspect / fps as planned
2. loudness −14 or −16 LUFS ±1, true peak ≤ −1 dBTP
3. `blackdetect` + `freezedetect` at cut points
4. caption safe zone, ≤32 chars/line, words per line per style (2–4, or 1 for `kinetic`)
5. contact sheet generated (`sheet.py`) and actually looked at
6. platform spec PASS/WARN/FAIL with a fix per FAIL
7. chroma: matte coverage 65–85 %, white **and** black previews, and **≤2 % of the
   wall pixels stay green** on the keyed render (a full-size frame grab is kept)
8. clip gates: hook ≤1.5 s, sentence-aligned start/end, subject inside crop
9. motion gates: frame-diff energy, no text overflow
10. style deviation report when a profile is active
11. transitions: **0.45–0.6 s** (0.5 s default), only at topic changes, a moving
    look (slide / zoom), count reported, no black and no freeze inside a blend
12. sound design: at least one effect per 10 s, every effect **3 dB or more
    louder than the old mix and still under the voice** (peak measured against
    the voice RMS at the same moment), plus the held silence before the key line
13. b-roll: every insert covers the **whole frame** (≥90 % of the pixels change,
    no bars), and at most **one hero insert** may use the circular layout
14. hero layout: the circle mask has a soft, anti-aliased edge
15. profile: the cut rhythm was applied (cuts/10s within tolerance) and the
    rhythm joins carry punch-ins; the grade was measured on the render
16. b-roll relevance: every insert logs the sentence it sits on, the clip title
    and why it passed; a generic word (people, crowd, city, protest) alone, a clip
    from another country, or a clip about an event the sentence never names fails
    the pick. No clip that clears the bar means **no b-roll**, never a wrong one
17. b-roll uniqueness: one clip is used once per video; a second sentence with no
    unique clip keeps the speaker on screen
18. text behind the presenter: the big claim line sits on the graded beat, under
    the person's alpha, and a band across the silhouette proves the text shows
    outside the body and is hidden behind it (a full-size frame is kept)

19. 3D motion graphics: cards are rendered locally with three.js
    (`motion3d/render.mjs`), proved by `marker.json` (visible RGBA inside the safe
    area), and laid over the picture; no renderer means old flat cards still run.
    Full cards cover the frame (captions cut inside); inset panels stay compact
    (<= 40% width, 48% height, 25% area), never half split (`motion_no_split`).
    One content card and one b-roll may play behind the presenter via the chroma
    mask (`motion_behind_presenter`, `broll_behind_presenter`, `broll_no_split`).
    Cards need a real cue and sentence match (`motion_relevance`); digits are
    ASCII 0-9 (`motion_digits`). Card labels are complete clauses (`card_labels`);
    full cards keep 3 s apart, none before 4 s; matte choked 3 px (`matte_halo`, <= 3 %).

20. social-media safe mode: the word list (`styles/wordlist/badwords.txt`, plain
    text the user edits) is matched whole-word only on the ASR timings; each hit
    is muted for its span plus 0.05 s slack with a soft tin beep at voice level,
    the same word is masked in the caption file and on screen, and no list word
    stays in any caption file. No hit means nothing is muted and the gates pass

`check.py` returns FAIL + a fix; **do not** report success when a gate fails.

## 8. Style learning

Trigger: *"train skill video-vfx-editor on these links"* (3–5 references).

```bash
python scripts/style.py learn a.mp4 b.mp4 c.mp4 --name <name> --json
python scripts/style.py apply --name <name> --json
python scripts/style.py compare out.mp4 --name <name> --json
```

Measure, never describe. Confidence tiers: <10 samples low, 10–15 medium, 15+
high — print the tier next to every number. Ask at most 3 questions afterwards
(font, music level, reels-only). Never copy the reference music or re-upload
reference files.

## 9. Chroma and person matte

```bash
python scripts/chroma.py green.mp4 --bg bg.jpg --json      # sample→key→sweep→despill→QC
python scripts/matte.py person.mp4 --bg studio.jpg --preview --json
python scripts/textbehind.py person.mp4 --mask mask.mov --text "TITLE" --json
```

`chroma.py` samples the real border colour (k-means), sweeps similarity × blend
for 65–85 % coverage, despills after the key, and writes white + black previews.
Never hand-tune a default without looking at the previews.

## 10. Reframe + virtual camera

```bash
python scripts/reframe.py 16x9.mp4 --aspect 9:16 --json
```

Face tracking every 3rd frame at 360p, 5-frame median, 40 px/frame clamp,
scene-cut reset, `contain + blur` fallback when no face or the subject would
leave the crop. Keyframes land in `virtual-camera.json`. Zoom ≤1.25×, 180–320 ms.

## 11. Shoot folders, camera motion, b-roll

```bash
python scripts/forge.py init "C:/clips/shoot" --job edit   # folder: roles are classified first
python scripts/camera.py cut.mp4 --preset pan-right --json  # zoom-in|zoom-out|pan-*|tilt-*|ken-burns|none
python scripts/broll.py camera.mp4 --count 2 --json         # inserts from the spoken topic
python scripts/broll.py camera.mp4 --count 6 --query "india protest" --json
python scripts/caption.py broll.mp4 --burn --credits --json  # burn a credit line (off by default)
```

A **folder** is a shoot: `assets.py` classifies `video.mp4`, `background.png`,
`background.wav`, `b-roll/`, `logo.png`, `*.srt` into roles (name decides intent,
extension decides use) and `plan` folds them in — backdrop layout, ducked music
bed, local inserts. Nothing is dropped silently; unknown files are listed.

**Motion** is on by default for short-form playbooks (`ken-burns`), still for
long-form; `--set motion=none|zoom-in|pan-left` overrides.

**B-roll is transcript-led and credited.** A sentence earns a cutaway only when it
names two concrete things (a place, object, action, number or example); the reason
for every insert is in `broll.json`. A folder asset wins, then a free **video**
clip (Pexels and Pixabay when a key is set, otherwise Wikimedia and NASA), and a
photo only when no clip fits. Inserts are 1.5–4 s, muted, faded, at most one per
10 s, and they sit in a panel that stops above the caption band — so burned
captions are never covered and the speaker gets the frame back between inserts.
Downloads are cached in `edit/library/broll`, so a second run makes no network
call. `credits.txt` + `credits.json` are written beside the output and copied next
to the final render; each item carries title, author, URL, licence and whether a
credit is required. `caption.py --credits` burns a small credit line over the last
3 s (default off). Never a non-commercial licence. Hindi topics need an English
hint (`--set broll_query="baiga tribe village india"`) when the offline vocabulary
misses the topic. Full rules, presets and the measured map of the reference
reels: `references/assets-and-motion.md`, `references/stock-media.md`.

**Long form is first class.** `youtube` / `tutorial` / `podcast` render 16:9@30
with `motion=none`, bottom captions, 3 spaced inserts (0 for `podcast`), no
backdrop unless the source aspect differs, and `--fit contain` still available
for a talking head that must not be cropped. Nothing in the folder path assumes
vertical, and `broll`/`camera` are skipped as `none` without shrinking the video.

## 11b. Style profiles (video type as data)

`styles/profiles/<type>.json` holds the numbers for one video type:
`cut_rhythm`, `shot_len`, `push_in`, `punch_in`, `caption_preset`, `grade`,
`caption_words_per_line`, `colour_grade`, `graphic_cards`, `sfx_db`, `music`,
`music_db`, `hero_broll`, `bw_beats`, `silence_before_line`, `transition`, `min_silence`.
See `styles/profiles/README.md` for every field.

```bash
python scripts/plan.py probe.json --profile awareness --json
python scripts/forge.py run --json --profile awareness     # unattended: the key holds the type
python scripts/intake.py --set video_type=awareness --json # the intake answer
```

Ask the video type in the question flow (tutorial, documentary, awareness,
motivational, product, news). One value may be overridden with `--set`.
The profile is not a label: it changes the shot splitting and punch-ins in
`cut.py`, the push-in in `camera.py`, the caption preset, the `grade` stage, the
cards in `graphics.py` and the mix levels in `sfx.py` / `audio.py`.

## 12. Transitions and sound design

Both run on the finished cut, before captions and audio, and both write a
reviewable report next to the render.

```bash
python scripts/transitions.py cut.mp4 --json      # decide + render
python scripts/transitions.py cut.mp4 --no-render --json   # plan only
python scripts/sfx.py make whoosh --json          # one local effect
python scripts/sfx.py design captioned.mp4 --json # placement plan + reasons
python scripts/audio.py captioned.mp4 --json      # mixes the plan, keeps the gates
```

**A cut earns a transition** only for a phrase break (the removed silence is
0.75 s or longer), a big framing jump or a light/colour change. Small silence
trims get none, and two transitions never sit closer than 2.5 s. The type comes
from what changed and then balanced by the seeded picker: `punch` (outgoing
zooms in, new shot settles), `pop` (new shot settles from a zoom), `flash`
(fade to white, fade in from white), `dip` (the same with navy). Every style
moves ONE shot at a time and never blends two shots, so a presenter edge can
never double; old names (`slide`, `zoom`, `dissolve`, `light-leak`, `whip-*`)
map to these safe styles. 0.29–0.30 s, picture and sound together.
`transitions.json` lists every cut with index, time, type, length and why; its
`window.single_source` frame check (correlation of every transition frame with
one clean side, min 0.88) is a gate in both `transitions.py` and `check.py`.

**Sound design** uses local effects (`whoosh, swoosh, swish, zoom, click, pop,
tick, chime, ...`); a CC0 Kenney pack is the first source, `sfx.py` synth is the
fallback. A sound lands only on a real visual event: a used transition, a b-roll
in/out, or a card entrance. Plain talking-head stretches get nothing. The
`sfx_visual_event` gate checks the time and the sound type against the picture.
Every placement carries time, type, level and reason in the sfx plan. On-voice
effects are ducked; density is capped at one per 8 s; a breath trim gets nothing.
The mix keeps `amix normalize=0`, so the voice is not divided down, and ends in a
true-peak limiter.

**Music bed.** With profile `music: true` and no track file, `audio.py` builds a
soft ambient pad in Python (`scripts/_music.py`): an 8 s loop tiled to cover the
video (no click), `music_db` under the voice with the sidechain duck.
`audio/music-mix.json` and the `music_bed` gate prove it exists, loops clean, sits
3–40 dB under the voice, adds level in pauses and ducks ≥ 2 dB; `keep: no` drops it.

**Colour grade.** `grade.py` applies the profile look in one FFmpeg pass, built-in
filters only (`colortemperature`, `colorbalance`, `eq`/`hue`, `vibrance`, `noise`,
`vignette`, optional `lut3d`); default look `cool-cinematic` (also `warm-cinematic`,
`teal-orange`, `warm`, `cool`, `bw`, `bw-beats`). It runs before text, captions and
graphics; `grade.json` proves the change.

**Resource guard.** One lock (`scripts/_guard.py`) for all heavy calls: free-RAM check,
stale-lock recovery by pid and start time, stage and hold-time log; see `references/stock-media.md`.

## 13. Keeping the skill current

Trigger: *"update the video-vfx-editor skill"* — or whenever the user says the
repo has changed on GitHub. Update the installed folder in place; never edit it
by hand, never clone a second copy over an existing link.

```bash
python install/update.py --check --json    # read-only; warn = update available
python install/update.py --apply --json    # update in place, then run doctor
python install/update.py --apply --agent all --global --json   # and re-link agents
```

- A git checkout is fast-forwarded (`git fetch` + `git merge --ff-only`); a plain
  copy from paste/tarball is refreshed with the branch tarball.
- `edit/`, `.git`, models, node_modules and `~/.vfe` are never touched. Files
  deleted upstream come back as `leftover` in the log — report, do not delete.
- A dirty checkout is refused: ask the user to commit or stash first.
- `--check` exits **2** when a newer commit exists; that is information, not an
  error. In a plain copy it compares the declared version, so it sees releases,
  while `--apply` always fetches the real head.
- After updating, restart the agent session — instructions load at startup — and
  quote `doctor`'s FAIL/WARN list rather than claiming the update "worked".

## 13b. Optional features (intake, profile key, or flag)

Captions `lang=hi|hinglish|en|none` `--no-captions`; grade `grade=profile|choose|skip` `grade_look` `--no-grade --look` (`choose` runs `grade.py previews`: 3 looks on one frame); music `music=on|soft|off` `music_db` `--no-music --music-db`; sfx `sfx=on|off` `--no-sfx`; graphics `graphics=on|off` `--no-graphics`. Disabled features skip with gates recorded `skipped`; numbers show as digits (2 tarah, 1 baat); SFX match the event and never repeat twice in a row; replaced backgrounds follow the presenter camera.

## 14. House rules

- Ask the user only for: a wrong repo/owner, a licence decision, or permission
  for a system-level install. Everything else: decide, write it down, continue.
- No paid APIs, no cloud render, no telemetry, no accounts, no watermarks.
- No silent fallbacks: warn, error with a fix, or ask.
- Keep `edit/` out of version control; never commit media, models, node_modules.
- Finish a turn with: what was produced, which gates ran (with numbers), what
  was not tested, and the exact next command. Every file path in that reply is
  the full absolute path on the user's machine, never shortened.
- Keep the skill itself current with `install/update.py`; this is the only
  supported way to change the installed code.
