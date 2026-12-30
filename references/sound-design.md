# Sound design

**Read this when** adding whooshes, risers, impacts, clicks, pops or a music bed.

## The library is local

`sfx.py` synthesises six effects with FFmpeg's own sources — `aevalsrc` and
`anoisesrc`. No sample pack, no licence, no API key, no network. Same input,
same bytes, every run.

| type | length | sound | source |
|---|---|---|---|
| `whoosh` | 0.55 s | air past the ear, peaks at 0.18 s | pink noise + envelope |
| `riser` | 1.10 s | build-up, 160 → 680 Hz while it swells | `aevalsrc` sweep |
| `impact` | 0.70 s | 62 Hz body thump plus a click, small room | `aevalsrc` + `aecho` |
| `click` | 0.06 s | tiny marker | 2.4 kHz blip |
| `pop` | 0.12 s | mouth pop, 520 Hz falling | `aevalsrc` |
| `swoosh` | 0.40 s | brighter, shorter air for a picture transition | white noise + envelope |

```bash
python scripts/sfx.py make whoosh --json        # writes edit/work/sfx/whoosh.wav
```

Envelopes use `afade`, never a `volume` expression: the expression form evaluates
`t` before the first frame and logs `Invalid value NaN for volume`.

`earshot` is optional. When it is installed, `make` uses it; when it fails, the
synth is the fallback and the log says so. The synth path must always work on its
own — that is the contract.

## Placement is measured

`python scripts/sfx.py design <video> --json` writes `edit/work/sfx/sfx-plan.json`
plus `sfx.md`. Every entry has a time, a type, a level and a reason:

| cue | how it is found | type | level |
|---|---|---|---|
| cut join with a transition | `transitions.json` | `swoosh` | −14 dB |
| cut join without one, after a pause ≥ 0.75 s | `transitions.json` | `whoosh` | −14 dB |
| long pause | gap between words ≥ 1.2 s | `riser` | −14 dB |
| emphasis | loudest word of each sentence (RMS) | `pop` | −14 dB |
| motion cue | frame-difference spike above mean + 2σ | `whoosh` | −14 dB |

Rules: two effects never sit closer than 0.8 s, at least one per 10 s (the floor
is topped up with the next emphasis word on a quiet clip), never more than one
per 8 s, one word accent per 12 s. A breath trim under 0.75 s gets nothing: a
whoosh on every cut is the classic amateur tell. An effect that lands on a spoken
word is cut another 6 dB, so the voice always wins. No effect is put on a spoken
word shorter than 0.35 s: a swell there cannot stay under the word and still be
heard. In the mix the whole effect bus is ducked by the voice
(`threshold=0.001:ratio=20:attack=2:release=80:knee=2`), so an effect drops under
speech and comes back in the pauses.

## Mixing

`audio.py` reads the plan and mixes it after the voice chain, before the export:

```
[0:a] denoise -> highpass -> dehum -> deess -> loudnorm [voice]
[1:a] volume=<bed gain, music_db under the voice>, aloop [bed];
[bed][voice] sidechaincompress=threshold=0.03:ratio=3:attack=300:release=1200:makeup=1:knee=8 [duck]
[voice][duck][s0]..[sN] amix=inputs=N:duration=first:dropout_transition=0:normalize=0
# effects: [s0]..[sN] -> amix -> sidechaincompress keyed by the voice -> [sduck]
[mix] alimiter=limit=<true peak>
```

- `normalize=0` is not optional: `amix` divides every input by 1/n by default and
  that dropped the voice ~9 dB under a hit.
- The music bed sits `music_db` under the normalised voice (profile default about
  −12 dB; older plans use −18 dB) and is compressed by the voice (sidechain), so
  it comes up in the gaps.
- The limiter holds the true peak at the plan ceiling (−1 dBTP).

## Mix checks

Measure, do not trust the filters:

```bash
ffmpeg -i out.mp4 -af ebur128=peak=true -f null -      # integrated LUFS + true peak
ffmpeg -ss 4 -t 0.4 -i out.mp4 -af lowpass=f=100,volumedetect -f null -   # effect present
```

Voice −14 LUFS integrated, true peak ≤ −1 dBTP (or −16 / podcast), effects at
least 12 dB under the voice. `check.py` re-measures the delivery, and
`sfx_count` / `sfx_density` name the count and the spacing.

The `audio_quality` gate now also measures, on the rendered mix: cut-point clicks
(step vs local slope at joins and b-roll in/out), the duck-gain range p95−p5
(≤ 8 dB), bed level spread across speech windows (≤ 6 dB, every window ≥ 0 dB),
and the max 50 ms mix lift over a spoken word under each effect (≤ 3 dB: SFX
never masks a word). An effect under speech is ducked by design, so it is judged
by the word mask; an effect with no word under it must add ≥ 0.30 dB mean lift.
`references/audio.md` lists what only a human ear can judge.
