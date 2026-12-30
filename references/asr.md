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

If the project has no glossary yet, `asr.py` seeds `edit/glossary.txt` from the
video itself after decoding: the core topic terms that the transcript uses or
nearly uses (भ्रष्टाचार, संविधान, जनता, नागरिक, पारदर्शन, ...) plus the speaker's
repeated long Devanagari words (up to 24). The seeded file carries an
`auto-seeded` header: its terms are repair targets and word-list support, but
they are NOT added to `initial_prompt` (offering 16 topic words in the prompt
made a re-decode worse: words went missing and others changed). A glossary you
write yourself has no such header and is offered to the decoder as before. The
seeded hash is stored in `words.json` (`glossary`) so the next run hits the
cache. A user glossary is never overwritten.

## Text cleanup (the pass between the decoder and the screen)

`scripts/_textclean.py` is the one repair pass used by `asr.py`, `caption.py`,
`review.py`, `graphics.py` and the trust gate. Order:

1. **Phrase fixes** for short spoken mistakes that span tokens
   (`मुझे से -> मुझसे`, `चुका हूँ -> चुका है`, `ख़दा खत्म जाती है नहीं -> खुद खत्म नहीं`).
2. **Known confusions** (`FIXES`): real decoder errors (`क्रांटी -> क्रांति`,
   `चाहिई -> चाहिए`, `जगुरुक्त -> जागरूकता`, `भष्टाचार -> भ्रष्टाचार`,
   `संमिदान -> संविधान`, `पूंच -> पूछा`, `जनकारी -> जानकारी`, ...).
3. **Mixed-script repair**: a token mixing Devanagari with Tamil/Arabic/Thai
   letters is transliterated back (`CONFUSABLE_TRANSLIT`) and repaired; if no
   repair is found it is dropped.
4. **Word list + glossary check**: `styles/wordlist/hindi_words.txt` and
   `styles/wordlist/english_words.txt` plus the project glossary plus the
   speaker's own confirmed words (said twice at p >= 0.85).
5. **Near-miss snap**: one edit away (or two edits with identical consonants on
   a long word, or one consonant off with the same skeleton) snaps to the
   glossary/word list.
6. **Trust decision**: a token that is still not in either list and not a
   confirmed word is DROPPED from the transcript, so it never reaches a caption
   or card. Low-confidence words (p < 0.60) that are valid dictionary/grammar
   words are kept and listed in `text_cleanup.low_confidence_list`.

Masked tokens (`गा****`) and numeric tokens are never changed by cleanup, and
the sensitive-word mask still runs after it. `words.json` stores
`text_cleanup`: `checked`, `fixed`, `dropped`, `low_confidence`, the full
`fixed_list`, `dropped_list`, `low_confidence_list`, `glossary_seeded` and
`untrusted` (the independent trust scan of the final segments, must be empty).

## Gates

- `asr_text_cleanup` (asr.py stage check): 0 untrusted tokens left in the
transcript.
- `text_trust` (`check.py`): scans the actual displayed caption lines and card
texts against the word lists, glossary and confirmed transcript words. Any
non-dictionary or mixed-script token fails the gate. Low-confidence dictionary
words are listed in the value (`low_confidence_dictionary`), not hidden.
- `caption_word_accuracy` and `asr_low_confidence` work as before.

To fix a flagged word: add `wrong => right` to `edit/glossary.txt`, add the
valid word to `styles/wordlist/hindi_words.txt` (or English), then re-run
`asr.py --force`, `caption.py` and `graphics.py`.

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
glossary hash all match. The seeded glossary changes the hash on the run that
creates it, so the next run matches; any later edit to `glossary.txt` or the
word list (run with `--force`) re-transcribes. Anything else re-transcribes,
which is what you want when you are fixing a transcript.
