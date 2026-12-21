"""Caption review: a plain-text file he edits, and the rules that apply it.

The review file (edit/work/review/captions.txt) has one caption line per row:

    00:00:00,000 --> 00:00:02,100 | The report said murder and sex

Lines that start with # are comments. ASR words may overlap a little; that is
left as it came. Clear the text to drop a caption line.
Type over a word to fix it. Change a time to move or stretch the line.
The file is UTF-8, so Devanagari stays readable in Notepad.
"""
from __future__ import annotations

import re

from _contract import InvalidInput
from caption import srt_ts

TIME_RE = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})$")
ROW_RE = re.compile(r"^\s*(\S+)\s*-->\s*(\S+)\s*\|[ \t]?(.*)$")

HEADER = [
    "# Caption review file - edit the words, save, then run:",
    "#   python scripts/forge.py render --json",
    "# One caption line per row:   start --> end | text   (times: HH:MM:SS,mmm)",
    "# Fix a word: type over it.  Drop a line: clear its text after the |.",
    "# Retime a line: change its start or end time.  Keep the text on one row.",
]


def parse_ts(text: str):
    """HH:MM:SS,mmm -> seconds, or None when the text is not a time."""
    m = TIME_RE.match(str(text or "").strip())
    if not m:
        return None
    h, mi, se, ms = (int(g) for g in m.groups())
    if mi > 59 or se > 59:
        return None
    return h * 3600 + mi * 60 + se + ms / 1000.0


def safe_end(start: float, end: float, floor: float = 0.05) -> float:
    """A row must end after it starts: a zero-length ASR word gets a short span."""
    return round(float(start) + floor, 3) if float(end) <= float(start) else float(end)


def format_row(start: float, end: float, text: str) -> str:
    return f"{srt_ts(start)} --> {srt_ts(end)} | {text}".rstrip()


def build_review(lines: list) -> str:
    """Original caption lines -> the plain-text review file (UTF-8, LF)."""
    rows = [format_row(float(ln[0].get("s", 0)),
                       safe_end(float(ln[0].get("s", 0)),
                                float(ln[-1].get("e", float(ln[0].get("s", 0)) + 0.6))),
                       " ".join(str(w.get("w", "")).strip() for w in ln))
            for ln in lines]
    return "\n".join(HEADER + [""] + rows) + "\n"


def parse_review(text: str) -> list:
    """Read the edited review text. Bad rows stop with the line number."""
    rows = []
    if text.startswith("﻿"):
        text = text[1:]
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r\n")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = ROW_RE.match(line)
        if not m:
            raise InvalidInput(
                f"caption review line {no}: cannot read '{stripped[:60]}'",
                fix=f"line {no} must look like: 00:00:01,000 --> 00:00:02,500 | the caption text",
            )
        a, b = parse_ts(m.group(1)), parse_ts(m.group(2))
        if a is None or b is None:
            bad = m.group(1) if a is None else m.group(2)
            raise InvalidInput(
                f"caption review line {no}: bad time '{bad}'",
                fix=f"on line {no} write both times as HH:MM:SS,mmm, for example "
                    "00:00:01,000 --> 00:00:02,500 | text",
            )
        if b <= a:
            raise InvalidInput(
                f"caption review line {no}: end time {srt_ts(b)} is not after start time {srt_ts(a)}",
                fix=f"on line {no} make the end time later than {srt_ts(a)}",
            )
        body = (m.group(3) or "").strip()
        rows.append({"line_no": no, "s": round(a, 3), "e": round(b, 3),
                     "text": body, "drop": not body})
    return rows


def even_spread(start: float, end: float, tokens: list, line_index: int) -> list:
    """Give every word an equal slice of the line's own start..end."""
    n = len(tokens)
    step = (end - start) / n
    out = []
    for i, token in enumerate(tokens):
        ws = round(start + i * step, 3)
        we = round(end if i == n - 1 else start + (i + 1) * step, 3)
        if we <= ws:
            we = round(ws + 0.001, 3)
        out.append({"w": token, "s": ws, "e": we, "line": line_index})
    return out


def _same_span(a: dict, b: dict) -> bool:
    return abs(float(a.get("s", 0)) - float(b.get("s", 0))) < 0.002 and \
        abs(float(a.get("e", 0)) - float(b.get("e", 0))) < 0.002


def rebuild_words(rows: list, original_lines: list) -> dict:
    """Edited review rows -> word timings for the rest of the pipeline.

    Same word count on the same span: only the spelling changed, so every word
    keeps its own time. Different count: spread the words evenly over the row's
    start and end. New times: spread evenly over the new span.
    """
    words, out_lines, report_lines, notes = [], [], [], []
    used = set()
    for row in rows:
        orig, used_i = None, None
        for i, o in enumerate(original_lines):
            if i not in used and _same_span(o, row):
                orig, used_i = o, i
                break
        if row["drop"]:
            n = len(orig.get("words") or []) if orig else 0
            notes.append(f"review: line {row['line_no']} dropped (empty text)"
                         + (f", removed {n} word(s)" if n else ""))
            if used_i is not None:
                used.add(used_i)
            report_lines.append({"line_no": row["line_no"], "s": row["s"], "e": row["e"],
                                 "status": "dropped", "removed_words": n})
            continue
        tokens = row["text"].split()
        k = len(out_lines)
        if orig and len(orig.get("words") or []) == len(tokens):
            row_words = []
            for tok, w in zip(tokens, orig["words"]):
                ws = round(float(w.get("s", row["s"])), 3)
                row_words.append({"w": tok, "s": ws,
                                  "e": safe_end(ws, round(float(w.get("e", row["e"])), 3)),
                                  "line": k})
            before = [str(w.get("w", "")) for w in orig["words"]]
            status = "unchanged" if before == tokens else "respell"
            delta = 0
            if status == "respell":
                notes.append(f"review: line {row['line_no']} text edited, word count "
                             f"{len(tokens)} stays, word times kept: {' '.join(tokens)}")
            if used_i is not None:
                used.add(used_i)
        else:
            row_words = even_spread(row["s"], row["e"], tokens, k)
            if orig:
                delta = len(tokens) - len(orig.get("words") or [])
                status = "respread"
                notes.append(f"review: line {row['line_no']} word count "
                             f"{len(orig.get('words') or [])} -> {len(tokens)}, words spread "
                             f"evenly over {srt_ts(row['s'])}-{srt_ts(row['e'])} ({delta:+d} word(s))")
                used.add(used_i)
            else:
                delta = None
                status = "retimed"
                notes.append(f"review: line {row['line_no']} retimed to {srt_ts(row['s'])}-"
                             f"{srt_ts(row['e'])}, {len(tokens)} word(s) spread evenly")
        words.extend(row_words)
        out_lines.append({"i": k, "s": row["s"], "e": row["e"], "text": row["text"],
                          "line_no": row["line_no"], "status": status, "delta": delta})
        report_lines.append({"line_no": row["line_no"], "s": row["s"], "e": row["e"],
                             "status": status, "words": len(tokens), "delta": delta})
    missing = [{"s": float(o.get("s", 0)), "e": float(o.get("e", 0)),
                "text": " ".join(str(w.get("w", "")) for w in (o.get("words") or [])),
                "words": len(o.get("words") or [])}
               for i, o in enumerate(original_lines) if i not in used]
    for m in missing:
        notes.append(f"review: original line at {srt_ts(m['s'])} ({m['words']} word(s)) has no row "
                     f"with its time - it was removed or retimed: '{m['text']}'")
    edited = sum(1 for ln in out_lines if ln["status"] in ("respell", "respread", "retimed"))
    dropped = sum(1 for ln in report_lines if ln["status"] == "dropped")
    return {"words": words, "lines": out_lines, "missing": missing,
            "report": {"lines": report_lines, "kept": len(out_lines), "edited": edited,
                       "dropped": dropped, "missing": len(missing),
                       "words": len(words), "notes": notes}}
