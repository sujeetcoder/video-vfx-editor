# Clipping

**Read this when** turning a long video or a link into short clips.

## One-command flow (`forge clip`)

```bash
python scripts/forge.py clip "D:\videos\podcast.mp4"
python scripts/forge.py clip "https://youtu.be/..." --acknowledge-rights
python scripts/forge.py clip "D:\videos\podcast.mp4" --answers "D:\clips\clip.json" --go
python scripts/forge.py clip "D:\videos\podcast.mp4" --yes
```

1. **Questions** (same style as the editing intake; Enter keeps the bracket value).
   Each answer is also a flag, so a run repeats exactly with `--answers clip.json --go`.
   | Question | Flag | Default |
   |---|---|---|
   | platform / aspect (9:16, 1:1, 16:9) | `--aspect` | 9:16 |
   | number of clips (1–12) | `--count` | 3 |
   | clip length range (s) | `--min-len` `--max-len` | 20–60 |
   | caption language (hi, hinglish, en, none) | `--lang` | hi |
   | caption style (shorts-pop, bold-yellow, minimal, accuse, none) | `--caption-style` | shorts-pop |
   | colour grade: a look, `choose` (3 previews), or none | `--grade` `--grade-look` | cool-cinematic |
   | bleep safe mode | `--bleep on\|off` | on |
   | focus topic / keywords | `--topic "word, word"` | empty |
   | local music bed | `--music on\|off` | on |
   | SFX on hook title + end card only | `--sfx on\|off` | on |
   | end card on the last seconds | `--end-card on\|off` | on |
   | local b-roll folder (path) | `--broll "D:\broll"` | empty |
   `--yes` skips the questions (defaults + flags) and renders. `--list-only` prints
   the ranked list only. `--asr-model small` is the clip default (fast on CPU).
   `--out` picks the batch folder; default `<root>/clips/` where root is `--project`,
   `VFE_PROJECT`, or `<cwd>/edit/clips/<source-key>`.
2. **Source**: a local file is ingested and hashed (`ingest.py`); a link is
   downloaded with yt-dlp (`--acknowledge-rights` is required; `--cookies-from-browser`
   and `--max-height` are passed through). A YouTube link needs Node.js, Deno or
   Bun on PATH (yt-dlp uses it for the JS challenge; `ingest.py` passes the first
   one it finds). A failed link exits 6 with the yt-dlp reason and a fix; if the
   site still refuses, download the file in a browser and pass the local path.
3. **ASR**: `asr.py --model small` with the existing cleanup, glossary and timings.
4. **Highlights** (`clipfind.find_highlights`): sentence units from word-level
   timings (punctuation or a pause ≥ 0.8 s), every run of whole sentences inside
   the range, scored on hook (first 3 s), complete thought, numbers/facts,
   emotion/emphasis, energy (audio level + word rate), no dead air, topic match
   (optional). Ranked, non-overlapping, start/end padded by ≤ 0.1 s lead / 0.25 s
   tail and never cutting a word. A source shorter than the range gets one clip
   from its whole sentence span and a warning in `clips.json` (`shortfall`); a
   source under 6 s of speech exits 6 with the reason.
5. **Ranked list** is printed and saved to `clips.json`: id, start–end, length,
   score, hook title (in the video's language), one-line reason. In a terminal the
   script then asks `Render all N ranked clip(s)? [Y/n]`; `--go` or `--yes` renders
   without the prompt.
6. **Render per clip** (`shorts.render_clip`, one FFmpeg pass):
   - face-tracked 9:16 / 1:1 virtual camera (`reframe.py`, ≤ 38 keyframes);
     same-aspect output skips the crop
   - word-level animated captions (`caption.py`, preset style, no box, ASCII digits)
   - bleep: muted span + synth tin + masked caption words (`bleep.py`)
   - optional grade (`grade.py`; default look cool-cinematic when a grade is chosen)
   - local generated music bed ducked under the voice (`_music.py`, `audio.extras_graph`)
   - SFX only on real visual events: the hook title (`pop`) and the end card (`chime`)
   - readable hook title in the first ≤ 3 s (top position, same language)
   - optional end card on the last 1.8 s (clips ≥ 12 s)
   - clean start/stop at sentence level, 30 ms audio fade-in, 80 ms fade-out,
     2-pass loudnorm to −14 LUFS, −1 dBTP limiter
   - b-roll behind the presenter is not inserted in clip renders (`meta.broll`)
7. **Outputs per clip**: `clip-NN/clip.mp4`, `captions.srt`, `captions.ass`,
   `meta.json`, `thumb.jpg`, `sheet.jpg` (9 frames). Batch folder: `clips.json`,
   `check.json`, `clip.json` (the answers file for `--answers`).

## Clipping gates (`_clipgates.py`, written to `check.json`)

| Gate | Measured on |
|---|---|
| clip_count | rendered count vs request (shortfall = warn with the reason) |
| duration_range | ffprobe duration of every clip vs the range |
| sentence_boundaries | source words + sentence units: no cut word, first/last word at a unit edge |
| no_overlap | clip start/end times |
| hook_present | hook ASS dialogue, timing ≤ 1 s / ≥ 1.2 s, and a real top-band pixel change |
| face_in_frame | tracked face box vs the planned crop path (the crop the render uses) + face samples on the rendered frames. A normal-size box must lie inside the frame (2% of the frame side as slack); a face wider than 88% of the frame is measured at 88% round its centre. A face touching the rendered frame edge, a box outside the crop, or no measurable face (warn) |
| captions_in_sync | SRT cue times vs clip words, word coverage, ASS present |
| sensitive_words | bleep audio measure (original gone, beep present) + caption mask audit |
| audio_levels | −14 ± 2 LUFS, true peak ≤ −1 dBTP, no clipped samples, no cut-click samples |
| playable | H.264 + AAC, planned size/fps, duration match, file non-trivial |

Failures are real failures; a feature the user switched off on purpose (captions
none, bleep off) is reported as `off_by_request`, never as a silent skip. Gates
run on the rendered files, so `--list-only` runs no gates.

## Honesty

The score measures clip strength. It is **not** a virality prediction. Say that
in the report and the manifest note.

## Older manual flow (kept for compatibility)

1. `ingest.py <url|file> --acknowledge-rights`
2. `probe.py --quick`
3. `intake.py --preset clip`
4. `asr.py --lang hi` (word-level)
5. `plan.py --job clip` → sentence-snapped windows + `candidates.json` (five old signals)
6. Agent ranks the table, user approves (`forge.py approve 1 4 7`)
7. `clips.py --from-plan` → `clip_NN.mp4` + sidecars + manifest + review.html

`clips.py` will not render without `intake.json`, and will not render unapproved
candidates unless `--allow-unapproved`.
