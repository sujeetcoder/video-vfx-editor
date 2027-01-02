# Clip scoring

**Read this when** ranking candidates or explaining a score.

## Highlight finder (`forge clip`, `clipfind.find_highlights`)

Sentence units come from cleaned word timings: a unit closes on `. ! ? । ॥`
or at a pause ≥ 0.8 s. Every run of whole sentences inside the requested
length range is scored; the ranked list keeps the top non-overlapping windows.

| Signal | Weight | Measured from |
|---|---|---|
| hook | 0.24 | hook words / question / number in the first 3 s, penalty for a conjunction start |
| complete | 0.22 | unit ends on punctuation or a real pause, ≥ 2 sentences, ≥ 3 words open, no dangling connector at the end |
| facts | 0.14 | digits (ASCII or Devanagari) and fact words (percent, crore, lakh, year, study, data, report, ₹ …) |
| emotion | 0.13 | emphasis words (hi + en) and exclamation marks |
| energy | 0.14 | RMS audio level of the window + words per second vs the source rate |
| no_dead_air | 0.13 | largest word gap ≤ 0.65 s, speech coverage ≥ 45 %, no silent head |
| topic | 0.08 | optional `--topic` keyword match (weight redistributed when empty) |

`score = sum(signal * weight)`, 3 decimals. Every clip stores `signals`,
`detail` and a one-line `reason` built from those measured values. A source
shorter than the requested range gets one clip from its whole sentence span
and a `shortfall` note; under 6 s of speech there is no clip and why.

## Five local signals (legacy `plan.py --job clip`)

| Signal | Weight | Measured from |
|---|---|---|
| speech | 0.28 | words per second vs the whole transcript |
| pace | 0.18 | words per second inside the window |
| hook | 0.24 | Hindi + English hook markers in the first lines |
| self_contained | 0.20 | does it open with a conjunction? |
| external | 0.10 | position in the video, duration fit |

`score = sum(signal * weight)`, rounded to 3 decimals. All five values are
stored in the sidecar; never reorder candidates without recording them.

## Agent ranking

The table is <=30 rows (~1.2k tokens): id, in–out, seconds, score, the five
signals, hook line. Rank for the user's goal, not the raw score: a cooking clip
with a strong hook can beat a higher-scored rant.

## Hard pre-filters

- under 15 s or over 90 s → drop
- opening word is a conjunction → penalise
- no speech for >60 % of the window → drop
- duplicate window (<5 s shift) → drop

## `--rules`

Deterministic top-N by score. Use it when the user says "just pick them" or no
agent ranking is available. Label the output as rule-ranked.
