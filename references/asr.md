# Speech recognition (Hindi first)

**Read this when** the captions are timed right but the words are wrong, or before
you trust a transcript of a non-English talk.

## What happens to the audio first

`asr.py` cuts the speech track to 16 kHz mono and filters it:

```
highpass=f=80,loudnorm=I=-16:TP=-1.5:LRA=11
```

The high-pass removes room rumble, handling noise and the low hum that a Hindi
decoder hears as extra consonants. `loudnorm` brings quiet and loud passages to the
same level, so the decoder does not lose the ends of sentences. The wav file name
carries the filter (`asr-8594c5.wav`), so a change to the preparation re-extracts
the audio instead of silently reusing the old file.

Silence is removed before decoding by the model's voice activity detector
(`vad_filter`, 0.5 threshold, 500 ms minimum silence, 200 ms padding). The share of
the timeline the detector keeps is recorded as `speech_ratio` and reported as the
`asr_speech_only` check.

## Model and decoder settings

| profile | model | settings |
|---|---|---|
| `baseline` | any | `beam_size=5`, `temperature=0.0`, `best_of=1` |
| `tuned` (default) | `large-v3` | `beam_size=5`, `temperature=[0, .2, .4, .6, .8]`, `best_of=5`, `no_repeat_ngram_size=3`, `repetition_penalty=1.1` |

Neither profile streams and neither uses the greedy fast path. `condition_on_previous_text`
is off in both: with it on, Hindi at a small model loops on one token, and the same
clip once produced a 113-character "word".

`large-v3` is the largest model that runs on CPU int8 at a usable speed (about
4 minutes per pass for 73 s of speech on 8 cores). `--model medium` is the fast
opt-in; `VFE_WHISPER_MODEL` sets the default for a machine.

## Context: prompt, then topic words

The `initial_prompt` is three things joined:

1. a Hindi sentence about the style we want — full sentences, punctuation, and the
   Sanskrit-derived spellings (भ्रष्टाचार, नागरिक, पारदर्शन, संविधान, जनता);
2. every term from the project glossary, so the decoder expects those words;
3. the speaker's own topic words: the first pass runs, the longest frequent
   Devanagari words are collected (`topic_prompt`), and the second pass runs with
   them in the prompt. The second pass is the one that is kept.

`--no-topic-pass` skips step 3 when time matters more than accuracy.

## Glossary

`edit/glossary.txt` is filled by the user, one entry per line:

```
भ्रष्टाचार
ब्रष्टचार => भ्रष्टाचार
नागरिक
```

A bare line is a term: it goes into the prompt and becomes a repair target. A
`wrong => right` line is a spelling the decoder has produced before; it is replaced
directly. After ASR every word is compared with the terms ignoring vowel signs and
allowing one different letter, so `ब्रष्टचार` becomes `भ्रष्टाचार` and `सिषटम`
becomes `सिस्टम`, while a different word next to a term (`समाज` against `समाचार`)
is left alone. Repairs are listed in `words.json` under `corrections`.

`glossary.json` with `{"terms": [...], "fixes": {...}}` is still accepted.

## Confidence

Every word in `words.json` carries `p` (the decoder's probability) and `low`
(`p < 0.60`). The stage also writes `low_confidence`, a list of `{w, p}` for the
caption review step, and reports `asr_low_confidence` as a check. A caption pass
can put those words on screen for a human to confirm.

## What was measured

Same clip, same prepared audio, large-v3 and the same glossary, 30 words checked against the
speaker's intended text.

| run | model | profile | prompt | glossary | words right |
|---|---|---|---|---|---|
| before | medium | temperature 0 | no | no | 12 / 30 |
| large-v3 | large-v3 | baseline | glossary | Hindi prompt | 16 / 30 |
| large-v3 | large-v3 | tuned | glossary + topic words | Hindi prompt | 17 / 30 |

Scoring counts a word only when the exact spelling appears in the transcript;
trailing punctuation is trimmed first. The reference list was written from the known speech and topic. This runner cannot
play back the source audio, so these figures are transcript-against-reference
counts, not an independent ear check. The 30-word list and detailed errors are in
`edit/tmp/asr_ref.py` and `edit/tmp/ref_after2.json`.

## Caching

`words.json` is reused only when the audio hash, language, model, profile and
glossary hash all match. Anything else re-transcribes, which is what you want when
you are fixing a transcript.
