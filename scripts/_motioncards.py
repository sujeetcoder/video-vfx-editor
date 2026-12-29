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


def title_from_transcript(transcript: dict, max_chars: int = 72) -> str:
    """The whole opening sentence: the card wraps it to two lines and shrinks to fit."""
    segments = transcript.get("segments") or []
    raw = re.sub(r"\s+", " ", str(segments[0].get("text") if segments else transcript.get("text", ""))).strip()
    # stop at the first sentence end so the title is a complete thought, not a cut phrase
    first = re.split(r"[।।.!?]+", raw)[0] if raw else ""
    text = clean(first) or clean(raw)
    if not text:
        words = [str(w.get("w", "")) for w in (transcript.get("words") or [])]
        text = clean(" ".join(words))
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars].rsplit(" ", 1)[0]
    return cut or text[:max_chars]


def wrap_card_lines(text: str, max_chars: int = 40, max_lines: int = 2) -> list:
    """Wrap a card title into at most two lines at word boundaries."""
    words = str(text or "").split()
    lines, cur = [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if cur and len(trial) > max_chars and len(lines) < max_lines - 1:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines[:max_lines]


def card_text_ass(text: str, width: int, base_font: int, max_chars: int = 40) -> tuple:
    """Two-line ASS text, shrunk when a line would run past the safe card width."""
    bs = chr(92)
    text = str(text or "")
    # two balanced lines: no 40-character first line and a two-word second line
    want = min(max_chars, (len(text) + 1) // 2 + 8)
    lines = wrap_card_lines(text, max(want, 12), 2)
    longest = max((len(x) for x in lines), default=1)
    fit = int(width * 0.90 / max(longest * 0.50, 1))
    size = max(18, min(int(base_font), fit))
    body = (bs + "N").join(str(x).replace("{", "(").replace("}", ")") for x in lines)
    if size < int(base_font):
        body = f"{{{bs}fs{size}}}{body}"
    return body, lines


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


def key_claim(transcript: dict, max_chars: int = 60) -> str:
    """The sentence that carries the point: the longest one the speaker says."""
    segments = transcript.get("segments") or []
    best = ""
    for seg in segments:
        text = clean(seg.get("text") or "")
        if len(text) > len(best):
            best = text
    if not best:
        best = clean(" ".join(str(w.get("w", "")) for w in (transcript.get("words") or [])))
    if len(best) > max_chars:
        best = best[:max_chars].rsplit(" ", 1)[0]
    return best


def build_cards(transcript: dict, duration: float, title: str | None = None,
                kinds: list | None = None, source: str | None = None) -> list:
    """Up to three cards, each tied to a spoken moment, filtered by the profile."""
    allowed = list(kinds) if kinds else ["lower-third", "stat-callout", "end-card"]
    words = transcript.get("words") or []
    segments = transcript.get("segments") or []
    title = clean(title) or title_from_transcript(transcript)
    cards = []
    if title and "lower-third" in allowed:
        start = 0.35
        if words:
            start = max(0.2, float(words[0].get("s", 0)) + 0.25)
        end = round(min(start + 2.8, max(MIN_SECONDS, duration - 2.6)), 2)
        cards.append({"type": "lower-third", "start": round(start, 2), "end": end,
                      "text": title, "kicker": "वीडियो", "why": "the opening line is spoken"})

    number = spoken_number(transcript)
    if number and duration > 12 and "stat-callout" in allowed:
        start = round(min(max(number["start"], 0.5), max(0.5, duration - 4.5)), 2)
        cards.append({"type": "stat-callout", "start": start,
                      "end": round(min(start + 2.2, duration - 0.6), 2),
                      "text": number["value"], "kicker": clean(number["text"])[:34],
                      "why": f"the speaker says {number['value']}"})

    if "key-claim" in allowed and duration > 14:
        claim = key_claim(transcript)
        if claim:
            start = round(max(0.5, duration * 0.42), 2)
            cards.append({"type": "key-claim", "start": start,
                          "end": round(min(duration - 1.2, start + 2.6), 2),
                          "text": claim, "kicker": "",
                          "why": "the longest sentence: the key claim, held on screen"})

    if "source-card" in allowed and source and duration > 12:
        start = round(max(0.5, duration * 0.62), 2)
        cards.append({"type": "source-card", "start": start,
                      "end": round(min(duration - 0.8, start + 2.0), 2),
                      "text": source, "kicker": "",
                      "why": "the credit of the b-roll on screen is a source"})

    if title and duration > 8 and "end-card" in allowed:
        # full 3.0 s so the 3D hold leaves enough time to read the Hindi title
        start = round(max(0.0, duration - 3.25), 2)
        end = round(min(duration - 0.25, start + 3.0), 2)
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


# Approximate screen box (fractions of W,H) of each flat ASS card style; used
# by the caption-overlap gate when a card fell back to the flat renderer.
FLAT_BOX_FRAC = {
    "lower-third": (0.06, 0.70, 0.64, 0.94),
    "stat-callout": (0.26, 0.28, 0.74, 0.64),
    "key-claim": (0.08, 0.34, 0.92, 0.72),
    "source-card": (0.08, 0.36, 0.92, 0.72),
    "end-card": (0.12, 0.20, 0.88, 0.74),
    "phrase": (0.10, 0.32, 0.90, 0.70),
}


def flat_card_boxes(cards: list, width: int, height: int) -> list:
    """Card boxes for the flat ASS cards, with their time windows."""
    out = []
    for card in cards:
        fx = FLAT_BOX_FRAC.get(str(card.get("type")), (0.10, 0.30, 0.90, 0.72))
        out.append({"type": card.get("type"), "start": round(float(card.get("start", 0)), 3),
                    "end": round(float(card.get("end", 0)), 3), "source": "ass-estimate",
                    "box": [int(fx[0] * width), int(fx[1] * height),
                            int(fx[2] * width), int(fx[3] * height)]})
    return out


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
        f"Style: EC,{font},{int(height * 0.058)},&H00FFFFFF,&H00FFFFFF,&H00101010,&H260C1220,-1,0,0,0,"
        f"100,100,0,0,3,18,0,2,{margin},{margin},{int(height * 0.32)},1",
        f"Style: ES,{font},{kicker_size},&H0000D7FF,&H0000D7FF,&H00101010,&H4D000000,0,0,0,0,100,100,0,0,"
        f"1,2,1,5,{margin},{margin},{int(height * 0.12)},1",
        f"Style: NUM,{font},{number_size},&H0000D7FF,&H0000D7FF,&H00101010,&H4D000000,-1,0,0,0,100,100,0,0,"
        f"1,4,2,1,{margin},{margin},{int(height * 0.42)},1",
        f"Style: KC,{font},{int(height * 0.14)},&H00FFFFFF,&H00FFFFFF,&H00101010,&H73000000,-1,0,0,0,"
        f"100,100,0,0,4,16,0,5,{margin},{margin},0,1",
        f"Style: SC,{font},{int(height * 0.030)},&H00E0E0E0,&H00E0E0E0,&H00101010,&H66000000,0,0,0,0,"
        f"100,100,0,0,4,10,0,1,{margin},{margin},{int(height * 0.10)},1",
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
            ttext, _tl = card_text_ass(text, width, title_size, max_chars=38)
            events.append(f"Dialogue: 1,{a},{b},LT,,0,0,0,,{slide}{ttext}")
            if kicker:
                k_in = f"{{{bs}fad(240,200){bs}fscx96{bs}fscy96{bs}t(0,260,{bs}fscx100{bs}fscy100)}}"
                events.append(f"Dialogue: 1,{a},{b},LK,,0,0,0,,{k_in}{kicker}")
        elif card["type"] == "stat-callout":
            pop = (f"{{{bs}fad(120,200){bs}fscx60{bs}fscy60"
                   f"{bs}t(0,220,{bs}fscx100{bs}fscy100)}}")
            events.append(f"Dialogue: 1,{a},{b},NUM,,0,0,0,,{pop}{text}")
            if kicker:
                events.append(f"Dialogue: 1,{a},{b},LK,,0,0,0,,{{{bs}fad(200,200)}}{kicker}")
        elif card["type"] in ("key-claim", "source-card"):
            style = "KC" if card["type"] == "key-claim" else "SC"
            grow = (f"{{{bs}fad(160,240){bs}fscx76{bs}fscy76"
                    f"{bs}t(0,240,{bs}fscx100{bs}fscy100)}}")
            events.append(f"Dialogue: 1,{a},{b},{style},,0,0,0,,{grow}{text}")
        else:
            grow = f"{{{bs}fad(220,260){bs}fscx92{bs}fscy92{bs}t(0,280,{bs}fscx100{bs}fscy100)}}"
            etext, _el = card_text_ass(text, width, int(height * 0.058), max_chars=40)
            events.append(f"Dialogue: 1,{a},{b},EC,,0,0,0,,{grow}{etext}")
            if kicker:
                events.append(f"Dialogue: 1,{a},{b},ES,,0,0,0,,{{{bs}fad(280,260)}}{kicker}")
    out = "\n".join(header + events) + "\n"
    return out.replace(chr(92) * 2, chr(92))
