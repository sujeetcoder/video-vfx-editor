# Motion graphics

**Read this when** the user wants kinetic type, lower-thirds, animated hooks or
a 3D sting.

## Bridge

`motion.py` runs `packs/motion/render.mjs` with Node + Chrome (puppeteer),
writes PNG frames, encodes a qtrle alpha movie, and composites with FFmpeg.

Missing Node or puppeteer → `missing_capability` with
`winget install OpenJS.NodeJS.LTS` / `brew install node@22` + `npm i -g puppeteer`.
Never silently skip the effect.

## Recipes

12 JSON recipes in `packs/motion/`: kinetic hook, word pop, lower third, stat
counter, progress bar, logo sting, chapter card, ticker, quote card, arrow
callout, number countdown, end card. Each recipe declares its own text limit and
duration window.

## Timing rules

- hook motion starts within 0.3 s
- text stays on screen >=1.2 s and <=3 s
- safe zone: 8 % margins, bottom 18 % on 9:16
- ease out, 180–320 ms; never bounce more than once

## Gates

frame-diff energy > 0.5, text within the recipe limit, no overflow, motion
continuity (no frozen span > 0.5 s). `motion.py` measures energy from the
rendered file, not from the spec.

## 3D

`packs/3d/` holds a three.js logo-sting recipe, rendered through the same bridge
and composited as an alpha layer. No native 3D app required.


## Card labels and density (scene_plan in `_scenes.py`)

A card label is a complete unit, never a raw cut of a fixed word or character
count. Clauses are split on punctuation and clause connectors; leading
connectors and trailing postpositions/auxiliaries are stripped; a long clause is
trimmed only at a constituent boundary (the kept part starts after a
postposition or particle). Example: the line about "भ्रष्टाचार का सच दिखाना
और जनता को वो रास्ता देना जिससे जनता बिना विरोध पारदर्शन को ही भ्रष्टाचार खत्म
कर सके" gives steps "भ्रष्टाचार का सच दिखाना", "जनता को वो रास्ता देना",
"भ्रष्टाचार खत्म कर सके" instead of the old fragments "को वो रास्ता देना" /
"जनता बिना विरोध".

Rules enforced by `scene_plan`:

- No label starts or ends on a connector, postposition or auxiliary
  (`को, वो, का, की, के, से, में, पर, और, कि, नहीं, हो, ...`). Gate:
  `card_labels` in `check.py` (the end card is a full sentence and is skipped).
- An ASR segment that starts on a postposition is the tail of the previous
  sentence and gets no card.
- At least 3 s between two full/behind cards (a source-card inset may sit on
  its b-roll). No full/behind content card starts before 4 s, so the face opens
  the video.
- A strong main-claim phrase card stays a full-screen beat. Only a short
  diagram, icon or stat card goes behind the presenter, where the clear side
  box next to the silhouette fits it; the behind choice never falls on a long
  phrase.
- Long ASR stretches split only at punctuation, a pause, or a clause connector
  (never mid-clause at a fixed word count), so units stay complete sentences.
- Clause_units, clean_label and label_edges are tested in `tests/test_scenes.py`.
