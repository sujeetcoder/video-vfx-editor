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
