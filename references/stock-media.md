# Stock media and b-roll

**Read this when** a cut needs b-roll, a background, or a texture.

## Which source answers which question

| Source | Needs a key | Video | Photos | Licence this skill records |
|---|---|---|---|---|
| Pexels | `PEXELS_API_KEY` | yes | yes | Pexels License — no credit required |
| Pixabay | `PIXABAY_KEY` | yes | yes | Pixabay Content License — no credit required |
| Openverse | no | no | yes | CC per item — credit required |
| Wikimedia Commons | no | yes | yes | CC per file — credit required |
| NASA | no | yes | yes | public domain — no credit required |
| Unsplash | `UNSPLASH_ACCESS_KEY` | no | yes | Unsplash License — no credit required |

Keys are read from the environment only. With no key at all the pipeline still
runs on Openverse, Wikimedia and NASA. `python -c "import sys;sys.path.insert(0,'scripts');import stock;print(stock.available_sources())"`
prints which sources are ready.

## Order of preference

1. A file the user put in the project folder (`broll/`) — never overridden.
2. A free **video** clip that fits the sentence (`clip_fit >= 3`: the phrase or two
   of its words in the name, 3–60 s long). Long lectures and seminars are
   rejected by name and by duration.
3. A **photo** only when no clip fits. Stills get a slow push so they read as
   motion.

NASA answers almost everything with space and earth-science footage, so it is
only asked when the sentence itself mentions space, earth, climate, satellite,
weather or science.

## Cache

Every download lands in `edit/library/broll/` and is listed in
`index.json` by URL. A second run with the same sentence reads the file from
disk and makes no network call. Delete that folder to start fresh.

## Placement

`broll.py` reads the transcript, not the clock. A sentence earns a cutaway when
it names **two** concrete things — a place, an object, an action, a number or an
example. Reasons are recorded per insert, e.g. `names बाजार (market)`.

- 1.5–4 s, muted, 0.22 s fade in and out.
- At most one insert per 10 s, and the speaker always gets the frame back
  between two inserts.
- The panel stops above the caption band and inside the top and side margins, so
  burned captions are never covered.

## Credits

`credits.txt` and `credits.json` are written beside the b-roll stage output and
copied next to the final render by `export.py`. Each item carries the title, the
author, the source URL, the licence and its URL, and a `credit_required` flag
that says plainly when the licence asks for no credit. Every source URL is
fetched once and its HTTP status recorded, so a dead link fails a gate instead of
shipping silently.

Burn a small credit line over the last 3 s with `caption.py --credits` (off by
default). The 3-row block sits above the caption band (bottom of the text at 30%
of the frame height), so it never stacks on the last caption. It names the sources
and the credited items; the full list stays in `credits.txt`.

Never CC-BY-NC or CC-BY-ND. Never a frame with a visible logo, or a recognisable
person used commercially without a release.
