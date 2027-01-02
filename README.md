# video-vfx-editor

One agent skill that does **professional video editing and clipping** end to
end, on your own machine. Point your agent at a video and get either one
polished edit or 3–10 ready-to-post vertical clips — with measured quality
gates, Hindi captions by default, and no keys, no cloud render, no watermarks.

Works with Claude Code, Codex, OpenCode, Cursor, Gemini CLI, GitHub Copilot CLI
and Freebuff. Built for 100k+ context models.

## One-command start

```bash
python install/setup.py --agent all --install --yes
python install/doctor.py
```

On a machine whose default Python is outside 3.11–3.13 (or without FFmpeg/Node),
that command provisions everything user-locally: CPython **3.11.18** via uv
(on Windows into `C:\Python\uv`, registered with the `py` launcher as
`py -3.11`, and the venv is made with `py -3.11 -m venv venv`), a portable
SHA-256-verified FFmpeg, portable Node 22, faster-whisper, rembg and puppeteer.
No admin rights, no PATH edits.

Then tell your agent:

> Edit ./raw/podcast.mp4 — Hindi captions, 9:16, tight cut.
> Or: Clip this 1-hour podcast into 5 vertical shorts.

The agent asks 5–8 pre-filled questions and runs the pipeline.

## Updating an installed copy

When the repo changes, tell your agent to update the skill, or run it yourself:

```bash
python install/update.py --check --json    # read-only; exit 2 = newer commit
python install/update.py --apply --json    # update in place, then doctor
```

A git checkout is fast-forwarded; a pasted/tarball copy is re-downloaded and its
changed files replaced, with `edit/` work left alone. Add `--agent all --global`
to re-link the agent folders, then restart the agent so it reloads `SKILL.md`.

## What it actually does

- **Cut**: removes silences and Hindi/English fillers, lossless-first, 30 ms fades
- **Captions**: word-level ASR → SRT + ASS, Devanagari shaping, 2–4 words/line, karaoke
- **Video types as data**: `styles/profiles/*.json` (tutorial, documentary, awareness,
  motivational, product, news) drive cut rhythm, punch-ins, captions, grade, cards and mix
- **Full-frame b-roll** with one optional hero insert: the speaker in a moving circle
  over full-frame b-roll, smoothstep eased in and out
- **Audio**: RNNoise/afftdn denoise, dehum, deess, ducking, 2-pass loudnorm (−14/−16 LUFS)
- **Chroma**: samples the real green, sweeps similarity × blend, despills, white/black QC
- **Matte**: person cutout without green screen (rembg / BiRefNet / RVM / SAM2)
- **Reframe**: 16:9 → 9:16 with face-tracked virtual camera and crop-loss guard
- **Clips (`forge clip <file|link>`)**: one command: questions → cleaned word ASR **→ sentence-snapped ranked highlights (hook, complete thought, facts, emotion, energy, no dead air, topic) → per-clip render (face-tracked reframe, animated captions, bleep + mask, optional grade, music bed, SFX on hook/end card, hook title, end card) → 10 clip gates; each clip gets its own folder with mp4, captions, meta.json, thumb and sheet. The older 5-signal manual flow (`init --job clip`, `approve`, `clips.py`) still works.
- **Style**: learns 12+ facets from 3–5 references, then enforces tolerance
- **Motion/SFX**: HyperFrames bridge (Node) and earshot, both gated
- **Gates**: loudness, black/freeze, caption overflow, platform specs, contact sheets

## Stock media keys (optional)

Stock sources can use these optional keys:

- **Coverr** — set `COVERR_API_KEY`. Get a free demo key at [coverr.co](https://coverr.co/) under Profile → API. The demo limit is 50 requests per hour.
- **Unsplash** — set `UNSPLASH_ACCESS_KEY`. Create a demo app at [developer.unsplash.com](https://developer.unsplash.com/). The demo limit is 50 requests per hour.
- **Pixabay** — set `PIXABAY_API_KEY`. Get a key at [pixabay.com/api/docs](https://pixabay.com/api/docs/). The limit is 100 requests per 60 seconds.
- **Pexels** — `PEXELS_API_KEY` is optional. Pexels currently issues no new keys, so leave it empty unless you already have one.

Copy `.env.example` to `.env`, then fill only the keys you have. Do not commit `.env`. A missing key does not stop stock search. The skill uses keyless sources such as Wikimedia Commons, Openverse and NASA instead. Stock needs are met from the local cache first. The skill sleeps a source for one hour after a limit or authentication error, so nobody gets blocked.

## Requirements

Python 3.11–3.13 (CPython 3.11.18 is provisioned user-locally when yours is
older/newer), FFmpeg with libass, Node 20+ (22 preferred). GPU optional:
CUDA and Apple MPS are used when present, CPU otherwise.

## Layout

```
SKILL.md          the agent-facing core loop
INSTALL.md        install instructions written for an agent
scripts/          one script per stage, every one speaks --json
motion3d/         local three.js renderer for 3D motion graphics (Node)
references/       deep notes + 11 playbooks
install/          check-first installer, doctor, updater, paste file
evals/            task suite and recovery tests
tests/            pytest for pure logic and golden filtergraphs
```

## 3D motion graphics

Cards are drawn in 3D with three.js on a local headless WebGL context
(`webgl-raub` + `glfw-raub`, an invisible window) and composited with FFmpeg.
Install the Node packages once with `npm ci` (Node 22+). Rerun the 3 s test
scene alone; it exits non-zero if a frame is missing, has no alpha or is blank:

```
npm run test-scene
```

The command is `node motion3d/test_scene.mjs [outdir]`; the frames and
`marker.json` land in `edit/work/motion3d/test`. Without the packages the
graphics stage logs one line and keeps the old flat ASS cards.

## Learn a style profile from a reference video or link

Point the tool at any reference video or link (a reel, a download, a tutorial)
and get a new uniquely named profile the pipeline uses with `--profile <name>`
and no code change:

```
python scripts/forge.py learn ref.mp4 --kind reel --topic finance   # interactive: asks the name
python scripts/forge.py learn ref.mp4 --name my-reel --kind reel --json
python scripts/forge.py learn "https://youtu.be/xyz" --name my-reel --json
python scripts/forge.py plan --profile my-reel --json
python scripts/forge.py profiles              # list built-in and learned profiles
python scripts/forge.py profiles --rename my-reel new-reel
python scripts/forge.py profiles --remove new-reel
```

In a terminal the learn command asks for the name and lists the names already
used; an empty answer keeps the suggested name (for example `flag-news-2026`).
With `--json` or no terminal, `--name` is used when given, else the suggestion.
Names are lowercase with a-z, 0-9 and dashes only (2 to 31 characters). A taken
name gets a unique variant (`name-2`, `name-3`); a built-in profile is never
overwritten. If the same source was learned before, an interactive run asks
whether to add a new profile or replace the old learned one, and names it. The
profile keeps a `source` block with the input path or link, hash and learn date.
Rename and remove ask for a yes first; built-in profiles cannot be removed.
Machine-readable list: `python scripts/forge.py profiles --json`.

It measures the reference locally (ffmpeg, ffprobe, cv2) and writes three files:
- `styles/profiles/<name>.json` - the profile, same keys as the built-in ones
  (`cut_rhythm`, `shot_len`, `push_in`, `punch_in`, `caption_preset`,
  `caption_words_per_line`, `colour_grade`, `graphic_cards`, `sfx_db`,
  `music_db`, `hero_broll`, `bw_beats`, `silence_before_line`, `transition`,
  `min_silence`), plus the `source` block.
- `styles/profiles/<name>.md` - the human summary: what was measured, how, the
  confidence, and what the tool copies from it.
- `styles/profiles/<name>.meta.json` - kind (`documentary`, `awareness`,
  `tutorial`, `reel`, `other`), topic, source, confidence and the raw numbers.

What is measured: cut rhythm (cuts per minute and average/median shot from
scene changes), punch-in zoom jumps and slow push-ins (frame zoom match),
colour look (grade, saturation, contrast, brightness, warmth), captions
(presence, position, size, line count, words per line, word-by-word vs whole
line, colour), transitions, b-roll share and typical length (face-absence
estimate), overlay moments, and the mix (integrated loudness, true peak,
loudness range, pauses, speech/music balance and peak density estimates).
Every measure carries its own confidence. Unknown or unreliable values are
marked low/unknown in the summary and the profile uses a safe default (for
example: no cuts -> `cut_rhythm` 0.2, no captions -> `minimal` preset, no
punch-in -> strength 1.0). Only capabilities and numbers are learned; the
reference's footage, music and words are never copied.

When the run asks for `--profile auto`, the planner picks a learned profile
with the same kind and matching topic first, and falls back to the playbook's
built-in profile when none fits. Existing profiles are never overwritten; a
taken name gets a unique variant. Use `forge.py profiles` to list, rename or
remove learned profiles.

## Storyboard approval before render

The run can stop before the heavy render and write the edit plan as a plain
UTF-8 storyboard he edits in Notepad:

```
python scripts/forge.py plan --json        # analysis only: cuts, transcript, b-roll pick, cards, SFX, style
python scripts/forge.py captions --json    # optional: the caption review file (Phase 4)
python scripts/forge.py render --json      # render from the approved storyboard
```

The storyboard is `edit/work/storyboard/storyboard.txt` (picked assets and
card types are saved in `storyboard-data.json` beside it). One row per item:

```
id | start | end | keep | kind | text
```

Rows are grouped under `[3d card]`, `[motion cards]`, `[b-roll]`,
`[cuts and punch-ins]`, `[transitions]` and `[sound]`, with a short example at
the top. `keep: no` removes a b-roll pick, a motion card, the 3D card, the SFX
or the music bed. The text after the last `|` is the on-screen words of a
motion card. Times are `HH:MM:SS,mmm` or seconds; `-` means the whole video.
`render` reads the storyboard before anything else: a bad row stops with its
line and row name. It uses the saved b-roll assets (no stock search again) and
the saved word timings (no ASR again). With nothing edited the storyboard
renders the same edit as before.

## Edit panel and the Render button

One local page shows the storyboard and the caption review file, and has a
Render button:

```
python scripts/panel.py --project .          # opens http://127.0.0.1:<free port>/ in the browser
python scripts/panel.py --project . --no-browser
```

Local only: the server listens on 127.0.0.1 on a free port, stdlib
`http.server`, no login, no cloud. The page shows the storyboard rows with
keep switches (b-roll, motion cards, 3D, SFX, music) and editable card text
and times; Save writes the same `edit/work/storyboard/storyboard.txt` the
render reads. It shows the caption lines from `edit/work/review/captions.txt`
(start, end, text); Save writes that same file. If the review file is missing,
a Make captions button runs the captions step. Render final video saves
unsaved edits first, then runs the same `forge.py render` command in the
background; the page shows the running step, the last log lines, the result,
failed gates, and a player with a download link for the final mp4. Only one
job runs at a time: while it runs the button is disabled. Bad edits get the
same error text as the command line (same parsers as Phase 4 and 5) and no
render starts. Closing the page does not stop a running render.

## Caption review before render

The run can stop after the captions exist, so the text can be fixed by hand
before anything is burned or rendered:

```
python scripts/forge.py captions --json    # run up to the caption review file, then stop
python scripts/forge.py render --json      # continue from the edited review to the final video
```

The review file is plain UTF-8 text he edits in Notepad:
`edit/work/review/captions.txt`. One caption line per row, times in
`HH:MM:SS,mmm`:

```
00:00:00,000 --> 00:00:00,520 | MACHINE
```

Type over a word to fix it, change a time to retime the line, or clear the
text after the `|` to drop the line. Lines that start with `#` are comments.
Devanagari stays readable. A bad or malformed time stops `render` with the
line number and the fix; a changed word count spreads the words evenly over
that line's own start and end (a spelling fix keeps the word times), and every
change or dropped line is listed in the run output. `render` rebuilds
`edit/work/review/words.json` and continues without running ASR again; the
bleep stage checks these edited words too, so a word typed in by hand is
masked and beeped the same way.

## Social-media safe mode (bleep + caption mask)

The word list is plain text: **`styles/wordlist/badwords.txt`**. One word per
line; a line that starts with `#` is a comment. It ships with Hindi
(Devanagari), Roman Hindi and English words. Add a word on its own line or
delete a line, then run the edit again: no code change is needed.

The `bleep` stage matches whole words only on the word-level ASR timings, so a
word that merely contains a list word (`sexism`, `मर्डरवादी`) is never touched.
Each hit is muted for the word's own span plus 0.05 s on each side in the audio
mix, with a soft tin tone at about the voice level in the same place. The same
word is masked in the burned caption as first letter plus asterisks
(`m*****`, `ब*******`); caption timing and animation stay as they were.
`python scripts/bleep.py --self-test --json` builds a throwaway TTS clip and
proves the whole chain on it. The hits and the word list path are printed in
the run report (`bleep_hits`, `bleep_inside_word`, `bleep_caption`,
`bleep_muted`).

## Robustness, doctor and recovery

Check the machine before an edit (also `python scripts/forge.py doctor --json`):

```
python scripts/forge.py doctor
```

It prints a PASS/WARN/FAIL table for ffmpeg, ffprobe, python (>= 3.11), node,
the three.js renderer files, the style profiles folder, the b-roll word list
(`styles/wordlist/badwords.txt`), the optional stock API keys (names only, never
the values), free disk space and whether `edit/` is writable. Each WARN or FAIL
row has one plain `fix:` line. Exit 0 all pass, 2 warnings only, 3 a FAIL.
`install/doctor.py --json` stays the installer check.

What the tool now does on bad input or a bad day:
- Missing/unreadable input, a folder where a file is expected, or a path with
  spaces or Hindi characters: checked before work starts; a missing file exits 6
  with `input file not found: ...` (quote the path) instead of a traceback.
- No audio stream or a clip under 2 seconds: ingest exits 6 with one line and a
  fix. Short (2-5 s), portrait/square, very high resolution or long (> 20 min)
  clips only WARN; the edit still runs.
- No speech found by ASR: exits 6 with `no speech found in the audio ...`.
- ASR model missing or offline: exits 5 with `speech model '<size>' is not
  available ...` and the `install/ensure.py --install --models` fix.
- Stock search: a missing key logs `WARN stock: PIXABAY_API_KEY is not set;
  pixabay skipped (the b-roll stage reads it)` once. A rate limit (HTTP 429) or
  auth error pauses that source for the run with no retry loop; a network error
  logs once. If no b-roll asset comes back the b-roll stage writes
  `WARN b-roll search failed ... continuing with no b-roll`, records
  `stock_failed` in its manifest and marks `stock_search` and `broll_full_frame`
  as WARN (not FAIL) so graphics and the rest of the render continue. The run
  report shows it.
- Crashes: an unexpected exception prints one plain `unexpected error: Type: msg`
  line (no traceback unless `VFE_DEBUG=1`) and exits 3.
- Secrets: API key env values (anything named `*KEY*`, `*TOKEN*`, `*SECRET*`,
  `*PASSWORD*`, `*CREDENTIAL*`) and key-like patterns (`key=...`,
  `Bearer ...`, `sk-...`, `AIza...`) become `***` in logs, JSON errors, state
  errors, panel job tail/error and doctor output.
- Resume: run the same command again (or `python scripts/forge.py run`). Stages
  already `done`/`warn` whose output file still exists are skipped, so ASR and
  the stock search are not repeated. A stage marked done whose output was
  deleted is run again with a WARN line. Stage files (`plan.json`, `check.json`,
  `state.json`, storyboard data, ...) are written to a temp file and renamed,
  so a crash never leaves half a JSON file.
- Locks: a leftover lock whose owner process is dead, or an empty/corrupt lock
  older than 2 seconds, is broken automatically; a live owner still blocks with
  a plain message.
- Notepad files: the word list, storyboard, storyboard data, caption review and
  panel pages accept UTF-8 with BOM and CRLF line endings. A missing word list
  is a WARN (nothing is muted); a missing storyboard/review file says which
  command creates it.
- Corrupt `plan.json`/state JSON: exits 6 with `... is not valid JSON (line N)`
  and tells you to delete it and re-run the stage.

## Optional features and switches

Every finishing feature can be turned on or off, and set in three places:
start-of-run intake questions, profile keys (`styles/profiles/*.json`) and
`scripts/plan.py` flags. A disabled feature skips quietly and its gates record
`skipped` instead of failing.

| Feature | Intake answer | Profile key | plan.py flag |
|---|---|---|---|
| Captions | `lang=hi\|hinglish\|en\|none`, `caption_style=none` | `captions` (bool), `caption_preset` | `--no-captions`, `--lang` |
| Colour grade | `grade=profile\|choose\|skip`, `grade_look=<look>` | `grade` (object or `false`), `colour_grade` | `--no-grade`, `--look` |
| Music bed | `music=on\|soft\|off`, `music_db=-12\|-16\|-20` | `music` (bool), `music_db` | `--no-music`, `--music-db` |
| Sound effects | `sfx=on\|off` | `sfx` (bool) | `--no-sfx` |
| Motion graphics | `graphics=on\|off` | `graphics` (bool), `graphic_cards` | `--no-graphics` |

Stage scripts also accept their own switches (`caption.py --no-captions`,
`grade.py --no-grade --look <look>`, `audio.py --no-music --music-db <dB> --no-sfx`,
sfx.py `--no-sfx`, `graphics.py --no-graphics`).

Colour grade previews: with `grade=choose` run
`python scripts/grade.py previews <video> --json`. That takes one frame of the main
video and writes three preview images — `preview-cool-cinematic.jpg`,
`preview-warm-cinematic.jpg` and `preview-teal-orange.jpg` — into
`edit/work/grade_previews/` with full absolute paths in `previews.json`. Show the
three paths to the user and set the chosen look with `grade_look=<look>` (or
`plan.py --look <look>`); only that look is applied. The forge stage `gradelooks`
runs this automatically before `grade`; a `--no-grade`/`grade=skip` run records the
previews and grade gates as `skipped`.

Colour grade default: every profile, plan, intake answer and stage fallback uses
`cool-cinematic` (cool, clean, slightly crisp) unless the user picks another look
or turns grading off (`grade=skip`, `--no-grade`, or `look: none`).

Sound design: each placement names its `sound` and `why`. A sound only lands on a
real visual event: a used transition (punch → zoom, pop → pop, flash → chime,
dip → swish; old names map too: slide → swoosh, whip → whoosh, dissolve → swish,
light-leak → chime), a b-roll inset in (whoosh) or out (swoosh),
or a motion card entrance (pop/tick/click/chime). Plain talking-head stretches get
no sound. The `sfx_visual_event` gate checks every placement against those events
and the sound type, and the `sfx_variety` gate requires at least three sounds, no
sound over 40% of placements, and no identical sound twice in a row. Captions and
graphics normalise counts to Arabic digits (`do tarah ke` → `2 tarah ke`, `एक` →
`1`, `१०` → `10`), and the three.js renderer always draws ASCII digits (the
`motion_digits` gate fails any Devanagari digit left in card text or the count-up).

Graphics layout: a full-screen card covers the whole frame and `caption.py` cuts
the caption lines inside its span; an inset card is a compact panel (at most 40%
width, 48% height, 25% area) placed above the caption band and clear of the face,
so the presenter side is never a half split screen. One strong content card per
video can sit behind the presenter (the chroma mask keeps the presenter in front,
captions stay on top), and one b-roll insert can use the same behind-presenter
layout. The `motion_no_split`, `motion_behind_presenter` and `broll_no_split`
gates check this. A card is placed only when the line has its cue (number,
contrast/cause, symbol word, main claim, credit, closing title) and its text comes
from that sentence; `motion_relevance` checks every card.

Background follows the presenter: when chroma replaces the background and the
camera stage moves the presenter per shot, `chroma.py` applies the same per-shot
zoom/pan values to the background clip with 1.6x overscan, so no black edge appears.
The `background_camera_follow` gate compares presenter and background shot values.

## Full paths in results

Every file path the skill prints or writes is the **full absolute path on the
user's machine**. Resolve relative paths against the project root (or the repo
root) with `Path.resolve()` and keep the platform's separators; never hand-build
them. For example, the final video is reported as:

`D:\master_folder_coding\video-vfx-editor\edit\full_runs\tutorial-real\edit\out\run-20261224-105756-tutorial\audio-youtube.mp4`

not as a shortened relative path. This rule covers the `output` and every
`artifacts` entry in a stage's JSON envelope, the forge run summary and handoff,
stage logs, error messages that name a file, the gate report and `evidence.json`,
evidence and frame file lists, the pytest log path line, and the panel
`/api/state` paths and download links. The shared helper is `full_path(root, rel)`
in `scripts/_paths.py`; the docs in `SKILL.md` tell the agent to keep every path
in its final result or report absolute too.

## Honesty notes

- Clip scores measure hook, pace and self-containedness — **not virality**.
- Style learning measures what it can see; unmeasured facets are labelled.
- URL ingest requires `--acknowledge-rights` and never touches playlists.

MIT (code) + CC-BY-4.0 (prose). See `LICENSE`.
