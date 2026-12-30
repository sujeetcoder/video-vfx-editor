# Transitions

**Read this when** a cut feels hard, a scene change feels abrupt, or the user says
"add transitions" / "it jumps too much".

## The rule that matters

Most cuts do not need a transition. A video where every join dissolves feels
slow and amateur. `transitions.py` gives a transition only when something
really changed, and skips the rest:

| Signal | Measured how | Threshold |
|---|---|---|
| Phrase break | the silence the cut removed | >= 0.75 s |
| Framing jump | correlation of the two meeting frames | <= 0.55 |
| Light change | mean luma delta | >= 18 |
| Colour change | mean RGB distance | >= 30 |

A short silence trim (the common case) matches none of these and stays a hard
cut. Two transitions are never closer than 2.5 s.

## Single-source styles (no doubled edge)

Every style moves ONE shot at a time. Two shots are never on screen together,
so a slide or cross-dissolve can never show a doubled presenter edge:

| Type | What happens | How it is built |
|---|---|---|
| `punch` | outgoing shot pushes in to 1.14x, new shot settles from 1.14x | per-segment `scale=eval=frame` + centre `crop`, then concat |
| `pop` | outgoing shot stays normal, new shot settles from 1.14x | incoming segment `scale=eval=frame` + `crop`, then concat |
| `flash` | outgoing tail fades to white, new shot fades in from white | per-segment `fade=t=out/in:color=white`, then concat |
| `dip` | the same with dark navy `0x101C2E` | per-segment `fade=t=out/in:color=0x101C2E`, then concat |

The type is chosen from the signal, then the seeded picker balances the mix:

| Signal | Base type |
|---|---|
| framing jump | `punch` |
| light or colour change | `flash` |
| phrase / sentence end on a steady frame | `pop` |

The seeded picker never repeats a type back to back and uses at least 3 types
when 3 cuts are used. Old profile or plan names (`slide`, `slide-right`,
`slide-up`, `slide-down`, `zoom`, `dissolve`, `whip-left`, `whip-right`,
`light-leak`) map to these safe styles through `LEGACY_TYPES` / `canonical()`.

Length is 0.29-0.30 s (`TARGET_LEN + 0.01 * strength`, clamped, `--max-len`
0.30 s). The move is applied inside each segment, so no overlap handle is needed
and no time is removed.

## Picture and sound move together

A zoom join gets a 30 ms audio fade on each side. A flash/dip join gets a
half-transition (about 0.15 s) audio fade on each side. The joins are plain
`concat`, so picture and sound stay in sync by construction.

`build_graph` returns the join time of every cut. The transition window is
`[join - length/2, join + length/2]`. `sfx.py` places the transition sound at
`out_time` (the join): `punch -> zoom`, `pop -> pop`, `flash -> chime`,
`dip -> swish`. Legacy names still map to their old sounds.

## Build and safety

Each chunk is trimmed from the SOURCE, `setpts`, `fps`, scaled to the plan,
`sar=1`, `settb=AVTB`, `format=yuv420p`, then moved (zoom or fade), then
`sar=1` again. All segments end in one `concat` chain. The graph is written to
`edit/work/p-<cut>/transitions.filter` and read with the build's script flag
(`-/filter_complex`, detected by `_caps.filter_script_flag()`).

## Gates

- `transition_count`, `transition_length` (0.29-0.30 s), `transition_variety`,
  `transition_no_repeat` from `transitions.json`
- `transition_black` and `transition_freeze`: no black frame, no frozen frame
  inside any transition window (sampled at 25/50/75 %)
- `transition_single_source`: for every used transition, 6 frames inside the
  window are compared with the clean frame before and after the window, at 5
  centre zooms. A single-source frame matches one side with correlation >= 0.88.
  A flat frame passes only as the white midpoint of `flash` or the navy midpoint
  of `dip`. The result is stored in `transitions.json` under
  `window.single_source` and checked again by `check.py` (`transition_gates`).
  Measured on the old slide render (v3): min correlation 0.064 (fails). New
  punch/flash/dip test render: min 0.918 (passes).

## Review

`edit/work/p-<cut>/transitions.md` is a table of every cut: index, time in the
source, used yes/no, type, length and the reason, plus the single-source minimum
correlation. Read it before delivery.

## A cut with one segment

When silence removal keeps one continuous segment, there is no cut to join.
transitions.py copies the cut to `transitioned.mp4`, writes `transitions.json`
with `count_cuts: 0`, and the transition gates pass as "no cuts". The pipeline
keeps going to ASR and the rest of the edit.
