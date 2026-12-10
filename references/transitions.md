# Transitions

**Read this when** a cut feels hard, a scene change feels abrupt, or the user says
"add transitions" / "it jumps too much".

## The rule that matters

Most cuts do not need a transition. A video where every join dissolves feels
slow and amateur. `transitions.py` gives a transition only when something really
changed, and skips the rest:

| Signal | Measured how | Threshold |
|---|---|---|
| Phrase break | the silence the cut removed | ≥ 0.75 s |
| Framing jump | correlation of the two meeting frames | ≤ 0.55 |
| Light change | mean luma delta | ≥ 18 |
| Colour change | mean RGB distance | ≥ 30 |

A short silence trim (the common case) matches none of these and stays a hard
cut. Two transitions are never closer than 2.5 s.

## Which type, and why

The type is chosen from the signal, never at random:

| Signal | Type | FFmpeg |
|---|---|---|
| light or colour change | `light-leak` (soft white flash) | `xfade=fadewhite` |
| framing jump | `slide` | `xfade=slideleft` |
| phrase on a steady frame | `dissolve` | `xfade=dissolve` |
| phrase on a drifting frame | `zoom` | `xfade=zoomin` |

Length is 0.2 s for a small change and up to 0.4 s for a big one
(`0.2 + 0.2 × strength`, clamped). 0.2–0.4 s is the gate: longer reads as a
scene change, shorter reads as a glitch.

## Picture and sound move together

A visual blend without an audio blend clicks. Every used transition also gets
`acrossfade` with the same duration, and every hard join keeps the 30 ms audio
fades from `cut.py`. Because both sides lose exactly the transition length, the
video and audio stay in sync.

A blend needs source on both sides of the cut: half the length before, half
after. If the gap is smaller than 0.4 s the cut cannot hold a 0.2 s blend and it
is dropped, with that reason in the report.

## Build and safety

`xfade` needs matching timebase, size and pixel format, so every chunk is
trimmed, `setpts`, `fps`, scaled to the plan and `settb=AVTB` first. The graph is
written to `edit/work/p-<cut>/transitions.filter` and read with
`-/filter_complex` (FFmpeg 8 dropped `-filter_complex_script`; `_caps.filter_script_flag()`
detects which one this build has).

## Gates

- `transition_count` and `longest` are in `transitions.json` and repeated by `check.py`
- longest ≤ `--max-len` (0.4 s by default)
- no black frame and no frozen frame inside any blend (sampled at 25/50/75 %)

## Review

`edit/work/p-<cut>/transitions.md` is a table of every cut: index, time in the
source, used yes/no, type, length and the reason. Read it before delivery — the
reason column is the point.
