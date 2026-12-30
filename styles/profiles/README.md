# Style profiles (video type as data)

One JSON file per video type. A profile holds **numbers only** (plus the names of
an existing caption preset and the card types to use). The pipeline reads the
file and writes those numbers into `plan.json`; no Python changes are needed for
a new video type — copy `tutorial.json`, rename it, edit the numbers.

Pick one at plan time:

```
python scripts/plan.py probe.json --profile awareness --json
python scripts/forge.py run --json --profile awareness
python scripts/intake.py --set video_type=awareness --json   # same answer, from intake
```

The file names are the video types: `tutorial`, `documentary`, `awareness`,
`motivational`, `product`, `news`. Built-in profiles are never changed. A
learned profile is the same JSON shape with any unique lowercase name
(a-z, 0-9, dash; 2 to 31 characters), plus a `source` block (input path or
link, hash, learn date). `python scripts/forge.py learn ref.mp4 --kind reel`
asks for the name in a terminal (empty keeps the suggestion from the source)
or uses `--name` in `--json` mode; a taken name gets `name-2`, `name-3`, and
the old files stay untouched. Learning the same source again asks whether to
add a new profile or replace the old learned one. It writes `<name>.json`,
`<name>.md` and `<name>.meta.json`. List with `python scripts/forge.py profiles`
(`--json`), rename with `--rename OLD NEW`, remove with `--remove NAME` (both
ask yes; built-in profiles cannot be removed). With
`--profile auto --kind <kind> --topic <words>` the planner picks a learned
profile of that kind whose topic matches, else the playbook's built-in profile.

## Every field

| field | type | what it does |
|---|---|---|
| `name` | string | the profile name; must match the file name |
| `cut_rhythm` | number | target cuts per 10 s. `cut.py` splits long shots to reach it, so a higher number means more cuts |
| `shot_len` | `[min, max]` seconds | allowed shot length. `10 / cut_rhythm` is held inside this range |
| `push_in` | `[start, end]` zoom | the slow camera move on the speaker. `1.0 → 1.04` is a gentle push, `1.0 → 1.16` is strong; equal values mean no push |
| `punch_in.strength` | zoom, e.g. `1.08` | how much a rhythm cut jumps in: the second half of a split shot is scaled by this and cropped back to frame |
| `punch_in.every` | seconds | shortest gap between two punch-ins |
| `caption_preset` | name | file in `styles/captions/`: `shorts-pop`, `minimal`, `bold-yellow`, `accuse` |
| `caption_words_per_line` | `[min, max]` | words per caption line; `[1, 1]` gives one word at a time |
| `colour_grade` | `none`, `neutral`, `warm`, `warm-cinematic`, `cool`, `cool-cinematic`, `teal-orange`, `bw`, `bw-beats` | fallback grade look when no `grade` block is set. The default look is `cool-cinematic`. `bw-beats` turns the picture black and white around the hard cuts only (awareness profile) |
| `grade` | object or `null` | optional grade block: `look` (one of the names above), `strength` 0..1, `white_balance` (signed: + warm, - cool), `vibrance`, `grain`, `vignette` (0 = off) and an optional `lut` `.cube` file path. FFmpeg colour filters only; text and graphics are drawn after the grade |
| `music` | `true` or `false` | music bed on/off. When `true` and no track file is given, `audio.py` generates a soft ambient bed locally with Python (no download, no API); the bed ducks under speech. Storyboard `keep: no` leaves it out |
| `graphic_cards` | list | motion cards to allow, same names as `_motioncards.py`: `lower-third`, `stat-callout`, `key-claim`, `source-card`, `end-card` |
| `sfx_db` | dB | sound-effect gain. `-14` was the old mix; `-10` is 4 dB louder, still under the voice |
| `music_db` | dB | music bed level under the voice, before the sidechain duck. `-24` is very low, `-20` is soft, `-18` the default |
| `hero_broll` | `0` or `1` | allow one hero insert: the circular split-screen with the speaker in a moving circle over full-frame b-roll |
| `bw_beats` | seconds | length of the black-and-white window around each hard cut for `bw-beats` |
| `silence_before_line` | seconds | silence held before the most important line, followed by a low impact (SFX stage) |
| `transition` | `slide`, `zoom`, `light-leak` | transition look at a topic change; the length is fixed at 0.5 s |
| `min_silence` | seconds | shortest pause `cut.py` removes. A bigger number keeps the pauses, so the holds get longer and the cut count drops |

## Rules kept by the stages

- Transitions stay at topic changes only, and always 0.45–0.6 s.
- The hero circular layout is used at most once per video, on the biggest insert.
- Normal b-roll always fills the whole frame.
- A profile never turns on a capability the machine lacks; the stage reports what
  it skipped instead of faking it.
