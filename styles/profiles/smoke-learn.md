# Learned style profile: smoke-learn

Kind: **awareness**   Topic: **finance awareness**   Source: `finance_reel.mp4` (48.07 s, 1920x1080, 30.0 fps, audio: yes)

Only numbers and capabilities are learned from the reference. No frames, audio, music or text are copied.

## What the reference does (measured)

| measure | value | confidence | how |
|---|---|---|---|
| cut rhythm | 9 cuts in 48.07 s = 11.2 cuts/min, 1.87 per 10 s (535 scene candidates, caption pops removed) | medium | ffmpeg scene changes + frame check |
| shot length | average 4.81 s, median 3.06 s | medium | scene changes |
| push-in / zoom | 0 of 8 shots zoomed, end scale 1.0 | low | frame match first vs last of shot |
| punch-ins | 0 zoom jumps of 9 cuts checked, strength 1.0x, about every 30.0 s | low | frame match across cuts |
| colour look | grade cool (saturation 110.0, contrast 50.5, brightness 95.0, warmth R-B -15.1) | medium | pixel stats |
| captions | present, bottom, text height 0.056 of frame, 1 line(s), 1.0 words/line, colour white, word-by-word pop, 1.66 changes/s | medium | edge-text heuristic, no OCR |
| transitions | light-leak (guess), soft events 2 | low | brightness pulse and zoom around cuts |
| b-roll / full frame | share 0.01, typical run None s, 0 runs | low | frames with no detected face (estimate) |
| overlays / graphics | 0 abrupt full-frame moments | low | frame jumps away from cuts |
| loudness | -14.5 LUFS integrated, true peak -1.6 dBFS, range 2.7 LU | medium | ffmpeg ebur128 |
| speech vs music | speech about -12.5 LUFS, floor -25.6 LUFS, balance -13.1 dB, continuous bed: yes | medium | momentary loudness percentiles (estimate) |
| sfx / pauses | about 1.2 loud peaks per minute, 10 pauses, median pause 0.43 s | medium | loudness peaks, silencedetect |

## What the tool will copy from it (the profile numbers)

| profile key | value |
|---|---|
| `cut_rhythm` | `1.87` |
| `shot_len` | `[3.13, 6.49]` |
| `push_in` | `[1.0, 1.0]` |
| `punch_in` | `{"strength": 1.0, "every": 30.0}` |
| `caption_preset` | `"shorts-pop"` |
| `caption_words_per_line` | `[1, 1]` |
| `colour_grade` | `"cool-cinematic"` |
| `graphic_cards` | `["lower-third", "end-card"]` |
| `sfx_db` | `-16.0` |
| `music_db` | `-22.0` |
| `hero_broll` | `0` |
| `bw_beats` | `0.0` |
| `silence_before_line` | `0.0` |
| `transition` | `"light-leak"` |
| `min_silence` | `0.34` |

Use it with no code change:

```
python scripts/forge.py plan --profile smoke-learn --json
python scripts/forge.py plan --profile auto --kind awareness --topic "finance awareness" --json
```

## Not copied
- The reference's footage, frames, music, sound effects and words.
- A content match: the tool copies rhythm, look and mix numbers only.

## Low confidence / unknown (not guessed)

- b-roll share is an estimate from missing faces, not true scene classification
- no punch-in zoom found: punch strength stays at 1.0 (off)
- music bed and sfx density are estimated from loudness floor and peaks
- overlays counted as abrupt full-frame changes; text or logo detection not run
