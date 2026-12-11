"""Transcript-driven motion cards: a lower third, a stat callout and an end card.

Every card is plain ASS with a short animation, so one FFmpeg pass burns them and
no renderer, browser or cloud service is needed. Text comes from the transcript,
never from a hard-coded time.
"""
from __future__ import annotations

import re

ELIGIBLE = ("lower-third", "stat-callout", "end-card")
MIN_SECONDS, MAX_SECONDS = 1.5, 3.0
NUMBER_RE = re.compile(r"(?<![\w.])([0-9]+)(?![\w.])|([०-९]+)")


def clean(text: str) -> str:
    """One display line: no markup, no doubled spaces, no trailing comma."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text.rstrip(" ,।.!?;:")


def title_from_transcript(transcript: dict, max_chars: int = 34) -> str:
    """The opening sentence, short enough for a card."""
    segments = transcript.get("segments") or []
    text = clean(segments[0].get("text") if segments else transcript.get("text", ""))
    if not text:
        words = [str(w.get("w", "")) for w in (transcript.get("words") or [])]
        text = clean(" ".join(words))
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars].rsplit(" ", 1)[0]
    return cut or text[:max_chars]


def spoken_number(transcript: dict) -> dict | None:
    """The first number a viewer can hear, with the sentence around it."""
    for seg in transcript.get("segments") or []:
        text = str(seg.get("text") or "")
        hit = NUMBER_RE.search(text)
        if not hit:
            continue
        token = hit.group(0)
        start = float(seg.get("s", seg.get("start", 0)) or 0)
        end = float(seg.get("e", seg.get("end", start + 2)) or start + 2)
        return {"value": token, "text": clean(text), "start": start, "end": end}
    return None


def build_cards(transcript: dict, duration: float, title: str | None = None) -> list:
    """Up to three cards, each tied to a spoken moment."""
    words = transcript.get("words") or []
    segments = transcript.get("segments") or []
    title = clean(title) or title_from_transcript(transcript)
    cards = []
    if title:
        start = 0.35
        if words:
            start = max(0.2, float(words[0].get("s", 0)) + 0.25)
        end = round(min(start + 2.8, max(MIN_SECONDS, duration - 2.6)), 2)
        cards.append({"type": "lower-third", "start": round(start, 2), "end": end,
                      "text": title, "kicker": "वीडियो", "why": "the opening line is spoken"})

    number = spoken_number(transcript)
    if number and duration > 12:
        start = round(min(max(number["start"], 0.5), max(0.5, duration - 4.5)), 2)
        cards.append({"type": "stat-callout", "start": start,
                      "end": round(min(start + 2.2, duration - 0.6), 2),
                      "text": number["value"], "kicker": clean(number["text"])[:34],
                      "why": f"the speaker says {number['value']}"})

    if title and duration > 8:
        start = round(max(0.0, duration - 3.1), 2)
        end = round(min(duration - 0.25, start + 2.7), 2)
        cards.append({"type": "end-card", "start": start, "end": end,
                      "text": title, "kicker": "", "why": "closing card with the video title"})

    # keep the request: at most three, each 1.5-3 s, never overlapping
    kept = []
    for card in cards:
        length = card["end"] - card["start"]
        if length < MIN_SECONDS:
            card["end"] = round(card["start"] + MIN_SECONDS, 2)
        if card["end"] - card["start"] > MAX_SECONDS:
            card["end"] = round(card["start"] + MAX_SECONDS, 2)
        if any(card["start"] < other["end"] and other["start"] < card["end"] for other in kept):
            continue
        kept.append(card)
    return kept[:3]


def _ts(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    cs = int(round(seconds * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def cards_ass(cards: list, width: int, height: int, font: str) -> str:
    """One ASS file with every card. Backslashes are built from BS, never typed raw."""
    bs = chr(92)
    margin = int(width * 0.07)
    title_size = max(18, int(height * 0.052))
    kicker_size = max(14, int(height * 0.026))
    number_size = max(24, int(height * 0.085))
    # the lower third sits above the caption band (captions start 16 % up)
    lower_v = int(height * 0.27)
    header = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: LT,{font},{title_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H4D000000,-1,0,0,0,100,100,0,0,"
        f"1,4,2,1,{margin},{margin},{lower_v},1",
        f"Style: LK,{font},{kicker_size},&H0000D7FF,&H0000D7FF,&H00101010,&H4D000000,0,0,0,0,100,100,0,0,"
        f"1,2,1,1,{margin},{margin},{lower_v + title_size + int(title_size * 0.30)},1",
        f"Style: EC,{font},{int(height * 0.058)},&H00FFFFFF,&H00FFFFFF,&H00101010,&H4D000000,-1,0,0,0,"
        f"100,100,0,0,1,5,2,5,{margin},{margin},0,1",
        f"Style: ES,{font},{kicker_size},&H0000D7FF,&H0000D7FF,&H00101010,&H4D000000,0,0,0,0,100,100,0,0,"
        f"1,2,1,5,{margin},{margin},{int(height * 0.12)},1",
        f"Style: NUM,{font},{number_size},&H0000D7FF,&H0000D7FF,&H00101010,&H4D000000,-1,0,0,0,100,100,0,0,"
        f"1,4,2,1,{margin},{margin},{int(height * 0.42)},1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = []
    for card in cards:
        a, b = _ts(card["start"]), _ts(card["end"])
        text = str(card["text"]).replace("{", "(").replace("}", ")")
        kicker = str(card.get("kicker") or "").replace("{", "(").replace("}", ")")
        if card["type"] == "lower-third":
            slide = f"{{{bs}fad(180,220){bs}fscx{94}{bs}fscy94{bs}t(0,200,{bs}fscx100{bs}fscy100)}}"
            events.append(f"Dialogue: 1,{a},{b},LT,,0,0,0,,{slide}{text}")
            if kicker:
                k_in = f"{{{bs}fad(240,200){bs}fscx96{bs}fscy96{bs}t(0,260,{bs}fscx100{bs}fscy100)}}"
                events.append(f"Dialogue: 1,{a},{b},LK,,0,0,0,,{k_in}{kicker}")
        elif card["type"] == "stat-callout":
            pop = (f"{{{bs}fad(120,200){bs}fscx60{bs}fscy60"
                   f"{bs}t(0,220,{bs}fscx100{bs}fscy100)}}")
            events.append(f"Dialogue: 1,{a},{b},NUM,,0,0,0,,{pop}{text}")
            if kicker:
                events.append(f"Dialogue: 1,{a},{b},LK,,0,0,0,,{{{bs}fad(200,200)}}{kicker}")
        else:
            grow = f"{{{bs}fad(220,260){bs}fscx92{bs}fscy92{bs}t(0,280,{bs}fscx100{bs}fscy100)}}"
            events.append(f"Dialogue: 1,{a},{b},EC,,0,0,0,,{grow}{text}")
            if kicker:
                events.append(f"Dialogue: 1,{a},{b},ES,,0,0,0,,{{{bs}fad(280,260)}}{kicker}")
    out = "\n".join(header + events) + "\n"
    return out.replace(chr(92) * 2, chr(92))
