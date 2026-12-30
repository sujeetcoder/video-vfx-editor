# Audio

**Read this when** the voice is noisy, humming, quiet, or the music fights it.

## Chain order (one pass)

`afftdn` (or `arnndn`) -> `highpass=f=80` -> dehum EQs (50/60 Hz, q=2, -14 dB) ->
`deesser` -> `loudnorm`.

Denoise before EQ, EQ before loudness. Never normalise first: you would amplify
the noise you are about to remove.

## Loudness

- Reels/Shorts/TikTok: **-14 LUFS**, true peak **<= -1 dBTP**
- Podcast/YouTube long form: **-16 LUFS**
- Two-pass `loudnorm`: measure (`print_format=json`), then apply with
  `measured_I/TP/LRA/thresh` and `linear=true`.
- Single-pass `loudnorm` is acceptable for clips (speed) but `check.py` measures
  the result and fails outside +-1 LU.

## Ducking

Smooth broadcast-style sidechain on the voice:

```
sidechaincompress=threshold=0.03:ratio=3:attack=300:release=1200:makeup=1:knee=8
```

The bed gain is computed from the measured bed loudness so the bed sits
`music_db` under the normalised voice (profile default about -12 dB, plan
`audio.music_db`). About 10 dB of duck depth in speech is normal; more than that
sounds pumpy.

## SFX levels

Each effect is placed by `sfx.py` at a visual event, with a per-kind peak
under the local voice. No effect is allowed above the voice, and none may lift
a spoken word by more than 3 dB in a 50 ms window (see below).

In the mix every effect bus has a fast sidechain on the voice
(`threshold=0.001:ratio=20:attack=2:release=80:knee=2`): an effect comes back
in a pause and drops under any spoken word. No cue is placed on a word shorter
than 0.35 s: a little word ("तो", "का") has too little energy, so a swell there
would half-mask it. The rule applies to transition, card and b-roll sounds.

## What `check.py` measures (`audio_quality` gate)

Measured on the **rendered** file and the real probe wavs, not on settings:

| Item | Measured | Pass rule |
|---|---|---|
| Clipping / silence / start / end | full-file decode: peak, clipped samples, exact digital-silence runs >= 50 ms, head/tail fades | 0 clipped, 0 silence runs, clean head/tail |
| Cut-point clicks | at every join, b-roll in/out and transition midpoint: max sample step in +-10 ms vs the 99.5th percentile local slope in +-250 ms | step <= 0.05 and ratio <= 8 |
| Duck pumping (shape) | 60 ms-smoothed gain curve ducked vs un-ducked bed: max 20 ms jump, >2 dB steps, silent tail (the probe pads the voice to the full duration before the duck, so a short audio stream cannot fake a silent tail) | max jump <= 4 dB, <= 12 steps > 2 dB, no silent tail |
| Duck range | p95 - p5 of the duck gain curve | <= 8 dB |
| Bed stability over time | partial-line lift of the final mix over the voice-only stem inside 2 s speech windows, one per window | every window >= 0 dB, spread <= 6 dB |
| Bed under voice and audible | bed RMS vs voice RMS; median partial-line lift in the final mix | -40..-3 dB; median >= 0.5 dB, >= 3 partials |
| SFX masks a word | max 50 ms RMS lift of the final mix over the voice(+bed) reference inside the effect span, only on windows overlapping a spoken word | <= 3 dB (0 dB = no effect energy; +3 dB = effect adds as much as the voice) |
| SFX delivered under speech | `sfx_delivered` in `check.py`: effect under speech is ducked by design (judged by the word mask); an effect with no word under it must add mean energy in its short window | no word masked, pauses >= 0.30 dB mean lift, peak under voice |
| SFX/beep tails and levels | each wav tail last 2 ms vs peak, boundary sample, effect peak vs voice | tail <= -10 dB, boundary <= 5 %, effect peak <= voice |

The values land in `check.json` under `audio_quality` (`cut_clicks`,
`music_steady`, `sfx_word_mask`, `sfx_under_voice`, `ducking`, `output`).
`music-mix.json` stores `bed_windows`, `duck_range_db`; `sfx-delivery.json`
stores per-effect `word_lift_db`, `words_under_sfx`, `word_mask_ok`.

## What only a human ear can confirm

The gates measure levels, clicks, pumping, masking and dropouts. They cannot
judge taste. A person must still listen for:

- whether the music mood and genre fit the speech;
- whether the sound-effect style suits the video (a chime where a swish feels
  better);
- tone and timbre (voice warmth, harshness, room tone, denoise artifacts);
- whether the edit rhythm feels good (a cut that is technically clean can still
  feel rushed or slow).
