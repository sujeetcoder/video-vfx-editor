# Captions

**Read this when** captions are missing, shaped wrong, overflowing, or the user
wants a different look.

## Pipeline

`asr.py` → `words.json` (`{w, s, e, p}`) → `caption.py` → `.srt` + `.ass` →
`export.py`, or `caption.py --burn` burns them with libass.

## Rules

- 2–4 words per line, **<=32 characters**, never a single orphan word.
- Lines break at punctuation when possible; `.` / `!` / `?` / `।` close a line.
- Safe zone: bottom 18 % of a 9:16 frame, 8 % of 16:9. Never put text under the
  platform UI strip.
- Devanagari needs libass + a Devanagari font (`Noto Sans Devanagari`, OFL).
  `fontsdir` is passed explicitly, so a missing system font is not fatal.
- Karaoke uses a `\k` tag with centiseconds per word inside one Dialogue line.

## Styles

| Name | Look | Use |
|---|---|---|
| `bold-pop` | uppercase, heavy outline, yellow highlight | reels/shorts |
| `clean` | sentence case, thin outline | podcasts, tutorials |
| `karaoke` | one word highlighted as spoken | music, teaching |

Colours are ASS `&HAABBGGRR`. Keep the outline >=4 at 1080p for legibility.

## Hindi / Hinglish

- Always a **multilingual** whisper model. A `.en` model cannot output Hindi.
- Default language `hi` → Devanagari output.
- `hinglish` transcribes Hindi and asks for Roman script; Whisper may still
  emit Devanagari. Convert explicitly and review before burning; do not pretend
  the conversion is automatic.
- `initial_prompt` is set per language in `asr.py`; keep it short.

## Text trust before burn

`caption.py` runs `_textclean.cleanup_result` on the words before line
breaking (repair known confusions, mixed-script tokens, glossary terms and
near misses; drop tokens that are still untrusted), THEN applies the
sensitive-word mask, then line breaking and `_numbers.normalize_lines`. The
mask is applied after cleanup so a misspelt bad word that gets repaired is
still masked, and masked tokens (`गा****`) pass through cleanup untouched.
The report is stored in the `captions.json` sidecar as `text_cleanup`.

Digits rules are unchanged: `एक` is always `1`; other number words become
digits before a counter. Counters now include `वर्ष`, `वर्षों`, `वर्सों`,
`बरस`, `बरसों`, `आदत`, `आदतें`, `आदतों`, so `चार वर्षों` reads `4 वर्षों`.

Card text goes through `sanitize_text` in `graphics.py` (known fixes, phrase
fixes, mixed-script drop; brand names and credit lines are kept as written).

## Verification

`caption.py` reports line count and over-length lines. `check.py` re-checks the
rendered file: max chars, last caption ending inside the video, that the
sidecar `.srt` exists, and the `text_trust` gate on every displayed caption
line and card text (0 non-dictionary / mixed-script words; low-confidence
dictionary words listed in the gate value).
