# Stock media and b-roll

**Read this when** a cut needs b-roll, a background, or a texture.

## Sources

| Source | Needs a key | Video | Photos | Licence this skill records |
|---|---|---|---|---|
| Pexels | `PEXELS_API_KEY` | yes | yes | Pexels License — no credit required |
| Pixabay | `PIXABAY_KEY` | yes | yes | Pixabay Content License — no credit required |
| Openverse | no | no | yes | CC per item — credit required |
| Wikimedia Commons | no | yes | yes | CC per file — credit required |
| NASA | no | yes | yes | public domain — no credit required |
| Unsplash | `UNSPLASH_ACCESS_KEY` | no | yes | Unsplash License — no credit required |

Keys are read from the environment only. With no key at all the pipeline still
runs on Openverse, Wikimedia and NASA.

## Order of preference

1. A local file in `broll/`, which the user supplied.
2. A free video clip that passes the fit rule below, 3–240 seconds long.
3. A photo only when no clip fits. Stills get a slow push.

NASA is only searched for space, earth, climate, satellite, weather or science.

## Fit rule

The sentence is turned into grouped concepts, such as `protest` (protest, rally,
 march, demonstration) and `document` (document, file, record, evidence). Synonyms
in one group count once. Place names share one group. Archive words such as `video`,
`file`, `webm` and `public domain` do not count.

An item must match at least **three independent content concepts** and at least one
must be a meaning-carrying noun. A place, country, channel name or number is not a
meaning-carrying noun. An item whose only match is one of those is rejected. A talk,
lecture, seminar or trailer is also rejected. The filter checks the item title,
URL and archive categories before downloading. A title that contains the sentence's
own noun gets extra weight over a category-only match.

Every rejected item is recorded in `broll.json` under `rejected`, with the title,
matched concepts and reason, for example `only 1 independent content matches
(needs 3): place`. If the planned count falls short, read that list.

## More relevant files

Commons category search looks for files inside the category named for the sentence
noun, not only titles that happen to contain the word. These files carry their
category names as evidence for the fit rule. Openverse retries 401, 429 and 503
responses after 2 and 4 seconds.

## Keyless sources are permanent

No new API and no key are added for assets. Wikimedia Commons and NASA stay the
keyless fallbacks, and three more local-first sources sit beside them:

- **Wikimedia Commons** — when the MediaWiki search backend answers `busy` or
  fails, `stock.py` reads files straight from the topic category
  (`generator=categorymembers`, e.g. `Category:Waterfalls`), which does not use
  the search backend. Stills download their 1920 px render, never a multi-MB
  original. The source page URL is the credit URL.
- **NASA** — `images-api.nasa.gov` search; public domain, no key.
- **Kenney CC0 packs** — `scripts/kenney.py` holds a small built-in catalogue
  (`interface-sounds`, `game-icons`), resolves Kenney's own download link, unpacks
  into `edit/library/kenney/<pack>/`, keeps the pack's licence text beside the
  files and writes `source.json` (pack, page, licence, sha256, bytes).
  `sfx.py` converts matching sounds (trim, crest shaping to ~8.5 dB, -1 dBFS) as
  the first source and records the pack and file in `sfx-plan.json` under
  `library`; `riser` has no Kenney match and stays a synth recipe. Icons fall back
  to the Kenney white PNGs after the local Iconify set.
  `python scripts/kenney.py fetch --json | list --json | select --kind sfx --type pop --json`
- **Local Iconify icon sets** — `@iconify-json/lucide` and `@iconify-json/mdi`
  are npm dependencies. `scripts/_icons.py` copies the scene icons into
  `edit/library/icons/<set>/` with a `source.json`; the icon layout loads that
  local SVG. No request goes to `api.iconify.design`. The set name is written in
  `graphics.json` (`cards_3d[].icon_set`, `icon_sets`) and in the `icon_set`
  check. If `node_modules` is missing and npm cannot fetch, the sets are skipped
  with one warning and the renderer keeps its built-in 3D symbols.

Every fetch is a quiet skip on failure: offline, a moved link, a bad zip or a
missing folder logs one `WARN` line and the stage carries on. Proof command:

```
python scripts/assets_sources.py prove --provider wikimedia --query "waterfall" --json
python scripts/assets_sources.py prove --provider nasa --query "earth" --json
```

It does a real search, a real download into the project cache, the same fetch
again with the network disabled (must be served from the cache), a short clip
with the credit line burned on it, `credits-*.json`/`credits-*.txt` and a
`proof-*.json` with paths and hashes.

## One heavy tool at a time (8 GB machines)

`scripts/_guard.py` wraps every heavy call in one machine-wide lock
(`~/.vfe/locks/heavy.lock`, override with `VFE_HEAVY_LOCK`), so FFmpeg, the
three.js render, whisper, music synthesis and image analysis (OpenCV) never run
together; they wait in line, slower is fine. The lock records pid, process start
time, stage and label. A crashed run leaves a stale lock that the next caller
breaks by dead pid, a reused pid (start time differs) or age
(`VFE_HEAVY_STALE`). Before each heavy step free RAM is checked
(`VFE_MIN_FREE_MB`, default 512; waits up to `VFE_MEM_WAIT` seconds, then logs a
warning and continues; `VFE_HEAVY_STRICT=1` makes low RAM a hard stop). Every
acquire/release/wait/stale-break is written with the stage, label and held
seconds to `~/.vfe/locks/heavy.log` and to the project's
`edit/work/heavy-lock.jsonl`.

## Cache

Every download lands in `edit/library/broll/` and is indexed by URL. A second run
with the same sentence reads the file from disk. Delete that folder to start fresh.

## Placement

`broll.py` reads the transcript, not the clock. A sentence earns a cutaway when it
names two concrete things — a place, an object, an action, a number or an example.
Each insert lists its time in/out, source, search words and reason. Inserts are
1.5–4 seconds, muted, faded, at most one per 10 seconds, and sit above the caption
band. The speaker gets the frame back between inserts.

## Credits

`credits.txt` and `credits.json` are written beside the b-roll stage output and
copied beside the final render. Each item lists the title, author, source URL,
licence, licence URL and whether credit is required. Credit URLs are checked.

`caption.py --credits` burns a small credit line over the last 3 seconds (off by
default). The line sits above the caption band. The full list stays in `credits.txt`.

Never CC-BY-NC or CC-BY-ND. Never use a recognisable person commercially without
a release.
