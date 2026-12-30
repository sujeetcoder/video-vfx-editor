"""Pick the scenes that need a three.js graphic, and describe each one.

The picker reads the transcript, the b-roll that really exists (or the slots that
stayed empty), the stream length and the active profile. Every chosen scene is
traced to one transcript sentence and carries the reason it was chosen.

Scene types (each renders with its own three.js layout in motion3d/render.mjs):
    stat-card     one number, count or percentage, shown big
    phrase        a word or phrase that carries the main claim
    diagram       a simple A -> B contrast or flow of steps
    source-card   the credit of a b-roll inset on screen
    icon          a symbol scene (alert, check, clock, shield, rupee, question)
    end-card      the closing title card

Placement is chosen per scene:
    full   full-screen graphic beat; captions under it are cut in caption.py
    inset  clean panel with the presenter still visible; never in the caption band
"""
from __future__ import annotations

import re

from _numbers import normalize_card, normalize_numbers

SCENE_TYPES = ("stat-card", "phrase", "diagram", "source-card", "icon")
CARDS = SCENE_TYPES + ("end-card",)
MIN_SCENE_S = 3.0
MAX_SCENE_S = 5.0
TARGET_SCENE_S = (3.2, 4.0)
COVERAGE_MAX = 0.20
MAX_CONTENT_SCENES = 5
READABLE_HOLD_MIN = 1.8
CAPTION_BAND_LANDSCAPE = 0.72
CAPTION_BAND_PORTRAIT = 0.78

DIGIT_RE = re.compile(r"(?<![A-Za-z0-9])([0-9]+(?:\.[0-9]+)?|[०-९]+)")
COUNT_WORDS = ("दो", "तीन", "चार", "पाँच", "पांच", "छह", "छः", "सात", "आठ", "नौ", "दस",
               "सौ", "हजार", "लाख", "करोड़", "प्रतिशत", "फीसदी",
               # English and Hinglish (Roman script) counts
               "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
               "hundred", "thousand", "lakh", "lakhs", "crore", "crores", "percent", "percentage",
               "do", "teen", "char", "paanch", "panch", "chhe", "chhah", "saat", "aath", "nau",
               "das", "sau", "hazar", "hazaar", "lac", "karod", "pratishat", "feesadi", "fisadi")
COUNT_VARIANTS = {"च्यार": "चार", "पाँचो": "पाँच"}
COUNT_NOUNS = ("साल", "वर्ष", "वर्षों", "वर्सों", "बरस", "प्रतिशत", "फीसदी", "लोग", "लोगों",
               "दिन", "घंटे", "मिनट", "रुपये", "रुपए", "करोड़", "लाख", "हजार", "बार", "कदम",
               "विभाग", "नागरिक", "अकेला", "अकेले", "अकेली", "तरीके", "समस्या", "चीजें",
               # English and Hinglish counters
               "year", "years", "percent", "percentage", "people", "persons", "days", "day",
               "hours", "hour", "minutes", "minute", "rupees", "rs", "crore", "crores", "lakh",
               "lakhs", "thousand", "times", "time", "steps", "step", "departments", "citizens",
               "problems", "problem", "things", "saal", "sal", "saalon", "varsh", "log", "logon",
               "din", "ghante", "rupaye", "rupya", "paise", "baar", "kadam", "vibhag", "nagrik")
NUMBER_WORDS = ("एक", "ek", "one") + COUNT_WORDS
NUM_DIGITS = {"एक": "1", "दो": "2", "तीन": "3", "चार": "4", "पाँच": "5", "पांच": "5", "छह": "6",
              "छः": "6", "सात": "7", "आठ": "8", "नौ": "9", "दस": "10", "सौ": "100",
              "हजार": "1000", "लाख": "100000", "करोड़": "10000000",
              "ek": "1", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
              "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
              "hundred": "100", "thousand": "1000", "lakh": "100000", "lakhs": "100000",
              "crore": "10000000", "crores": "10000000", "do": "2", "teen": "3", "char": "4",
              "paanch": "5", "panch": "5", "chhe": "6", "chhah": "6", "saat": "7", "aath": "8",
              "nau": "9", "das": "10", "sau": "100", "hazar": "1000", "hazaar": "1000",
              "lac": "100000", "karod": "10000000"}
CONTRAST_WORDS = ("नहीं", "बल्कि", "लेकिन", "मगर", "जब", "तब", "पहले", "बाद", "जितना",
                  "उतना", "कम", "ज्यादा", "सिर्फ", "अलग", "बदल", "से", "तक",
                  "not", "but", "instead", "rather", "when", "then", "before", "after", "less",
                  "more", "only", "different", "change", "from", "to", "than", "however",
                  "sirf", "balki", "lekin", "magar", "jab", "tab", "pehle", "baad", "zyada",
                  "jyada", "kam", "alag", "badal", "tak")
CLAIM_WORDS = ("है", "हैं", "चाहिए", "जरूरी", "सच", "बात", "मतलब", "असली", "सबसे",
               "बड़ा", "बड़ी", "कुल", "नतीजा", "इसलिए", "सवाल", "जवाब", "सिस्टम",
               "is", "are", "must", "need", "needed", "truth", "fact", "means", "real",
               "biggest", "big", "total", "result", "therefore", "question", "answer", "system",
               "hai", "hain", "chahiye", "zaroori", "sach", "baat", "matlab", "asli", "sabse",
               "bada", "badi", "kul", "nateeja", "isliye", "sawaal", "jawaab")
ICON_KICKER = {"alert": "ध्यान दें", "check": "समाधान", "clock": "समय", "shield": "सुरक्षा",
               "rupee": "पैसा", "question": "सवाल"}
ICON_WORDS = (
    ("alert", ("भ्रष्टाचार", "खतरा", "गलत", "समस्या", "नुकसान", "डर", "संकट", "अपराध",
               "झूठ", "गिरावट", "रुक", "बंद", "आदत", "खत्म", "चेतावनी", "सावधान",
               "corruption", "danger", "wrong", "problem", "loss", "fear", "crisis", "crime",
               "lie", "decline", "stop", "habit", "warning", "caution", "bhrashtachar",
               "khatra", "galat", "samasya", "nuksan", "dar", "sankat", "apradh", "jhooth",
               "girawat", "khatam", "chetavani")),
    ("check", ("सही", "समाधान", "सफल", "बदलाव", "फायदा", "मदद", "सुरक्षित", "साफ",
               "न्याय", "जीत", "आसान", "बेहतर", "मिशन", "विजन", "लक्ष्य", "सपना", "जागरूकता",
               "right", "solution", "success", "change", "benefit", "help", "safe", "clean",
               "justice", "win", "easy", "better", "mission", "vision", "goal", "dream",
               "awareness", "sahi", "samadhan", "safal", "badlav", "fayda", "madad", "surakshit",
               "saaf", "nyay", "jeet", "aasan", "behtar", "lakshya", "sapna")),
    ("clock", ("समय", "वक्त", "साल", "देर", "जल्दी", "रोज", "घंटा", "दिन", "सदी",
               "time", "years", "year", "late", "early", "daily", "hour", "day", "century",
               "samay", "waqt", "saal", "der", "jaldi", "roz", "ghanta", "sadi")),
    ("shield", ("सिस्टम", "नियम", "कानून", "सुरक्षा", "अधिकार", "शक्ति", "सरकार",
                "देश", "जिम्मेदारी",
                "system", "rule", "law", "security", "rights", "power", "government",
                "country", "responsibility", "niyam", "kanoon", "suraksha", "adhikar", "shakti",
                "sarkar", "desh", "zimmedari")),
    ("rupee", ("पैसा", "पैसे", "रुपये", "रुपया", "खर्च", "महंगा", "कमाई", "बजट", "टैक्स",
               "money", "cash", "cost", "expensive", "income", "budget", "tax", "paisa", "paise",
               "rupaye", "rupya", "kharch", "mehnga", "kamai")),
    ("question", ("सवाल", "जवाब", "क्या", "क्यों", "question", "answer", "what", "why",
                  "sawaal", "sawal", "jawab", "kya", "kyon", "kyun")),
)
# A cause-and-effect line (क्योंकि / इसलिए / जिससे ...) or a process / steps line
# (कैसे / चरण / पहले / फिर ...) is shown as a connected diagram, not as a phrase.
CAUSE_WORDS = ("क्योंकि", "इसलिए", "इसीलिए", "जिससे", "ताकि", "वजह", "कारण", "नतीजा", "परिणाम",
               "because", "therefore", "hence", "so", "reason", "cause", "result", "consequence",
               "kyunki", "isliye", "isilie", "jisse", "taaki", "wajah", "karan", "nateeja", "parinam")
STEP_WORDS = ("कैसे", "क्यों", "चरण", "स्टेप", "प्रक्रिया", "पहले", "फिर", "बाद", "तरीका",
              "रास्ता", "अगर", "उसके",
              "how", "why", "step", "steps", "process", "first", "then", "after", "way", "path",
              "if", "kaise", "kyon", "charan", "prakriya", "pehle", "phir", "baad", "tarika",
              "rasta", "agar", "uske")
# A warning, single key idea or one concrete object is shown as a symbol scene.
WARNING_WORDS = ("खतरा", "सावधान", "चेतावनी", "नुकसान", "समस्या", "भ्रष्टाचार", "गलत", "झूठ",
                 "संकट", "अपराध", "गिरावट", "खत्म", "बंद",
                 "danger", "caution", "warning", "loss", "problem", "corruption", "wrong", "lie",
                 "crisis", "crime", "decline", "khatra", "sawdhani", "chetavani", "nuksan",
                 "samasya", "bhrashtachar", "galat", "jhooth", "sankat", "apradh", "girawat", "khatam")
ICON_INTENT_WORDS = WARNING_WORDS + (
    "आदत", "मिशन", "विजन", "सपना", "लक्ष्य", "सवाल", "जवाब", "सच", "मतलब", "सिस्टम",
    "ताकत", "अधिकार", "जिम्मेदारी", "कानून", "नियम", "समय", "वक्त", "पैसा", "पैसे", "रुपये",
    "रुपया", "सविधान", "जनता", "नागरिक", "देश", "सरकार", "तंत्र", "इंसान",
    "habit", "mission", "vision", "dream", "goal", "question", "answer", "truth", "means",
    "system", "power", "rights", "responsibility", "law", "rule", "time", "money", "cash",
    "constitution", "people", "citizens", "country", "government", "aadat", "sawaal", "jawab",
    "sach", "matlab", "taqat", "adhikar", "zimmedari", "kanoon", "niyam", "samay", "waqt", "paisa",
    "savindhan", "janata", "nagarik", "desh", "sarkar", "tantra", "insaan")
PUNCT = " \t\n\r।.!?,;:\"'“”‘’()[]{}—–-"

# A card label is a complete unit: it never starts or ends on these words.
BAD_EDGE = {"को", "वो", "वह", "ये", "यह", "का", "की", "के", "से", "में", "पर", "और", "कि", "जो",
            "जिससे", "ताकि", "क्योंकि", "इसलिए", "इसीलिए", "लेकिन", "मगर", "बल्कि", "परंतु",
            "जबकि", "भी", "ही", "तो", "अब", "ना", "न", "बिना", "सिर्फ", "हर", "एक", "उस", "इस",
            "उन", "इन", "जब", "तब", "फिर", "कर", "हो", "है", "हैं", "था", "थी", "थे", "गया", "गई",
            "गए", "चुका", "चुकी", "सकता", "सकती", "सकते", "जाता", "जाती", "जाते", "रहा", "रही", "नहीं", "नही",
            "रह", "जा", "दे", "ले", "बन",
            "रहे", "to", "of", "the", "a", "an", "and", "or", "but", "so", "that", "this", "it",
            "is", "are", "was", "were", "be", "for", "in", "on", "at", "by", "with", "from", "as",
            "not", "no", "do", "does", "did", "has", "have", "had", "will", "can", "could",
            "should", "would", "then", "also", "only", "now", "if", "when", "has", "as",
            "hai", "hain", "nahi", "nahin", "balki", "lekin", "magar", "kyunki", "isliye", "toh",
            "bhi", "hi", "sirf", "aur", "ya", "ki", "ka", "ke", "ko", "se", "mein", "par", "ek"}
BREAK_AFTER = {"को", "से", "में", "पर", "का", "की", "के", "ने", "तक", "लिए", "साथ", "बाद",
               "पहले", "और", "कि", "जो", "जिससे", "ताकि", "क्योंकि", "इसलिए", "लेकिन", "मगर",
               "बल्कि", "भी", "ही", "तो", "अब", "बिना"}
LEAD_STRIP = {"और", "तो", "भी", "ही", "सिर्फ", "कि", "अब", "ये", "यह", "वो", "जो", "जिससे",
              "ताकि", "क्योंकि", "इसलिए", "इसीलिए", "लेकिन", "मगर", "बल्कि", "परंतु", "जबकि",
              "फिर", "पहले", "बाद", "and", "but", "so", "that", "then", "also", "only", "now", "this", "it", "the",
              "ye", "yeh", "ek", "sirf", "hi", "bhi", "toh", "hai", "hain", "nahi", "nahin",
              "a", "an", "is", "are", "to", "of", "or"}
MIN_CARD_GAP_S = 3.0


def clean(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text.rstrip(" ,।.!?;:")


def norm(text: str) -> str:
    return " ".join(tok.lower().strip(PUNCT) for tok in re.split(r"\s+", str(text or ""))
                    if tok.strip(PUNCT))


def _num_token(text: str) -> tuple[str | None, int]:
    """(token, score): digits beat count words; 'एक' is a weak last resort.

    A bare 'चार' inside 'भ्रष्ट चार' is not the number four: a count word
    needs a counter next to it (साल, वर्षों, प्रतिशत, लोग, ...).
    """
    hit = DIGIT_RE.search(text)
    if hit:
        # Devanagari digits always become ASCII digits (१, २ -> 1, 2)
        return normalize_numbers(hit.group(1)), 3
    tokens = [t.strip(PUNCT) for t in re.split(r"\s+", str(text or "")) if t.strip(PUNCT)]
    for i, tok in enumerate(tokens):
        base = tok.lower() if tok.isascii() else tok
        word = COUNT_VARIANTS.get(base, base)
        if word not in COUNT_WORDS:
            continue
        nxt = tokens[i + 1].lower() if i + 1 < len(tokens) else ""
        prev = tokens[i - 1].lower() if i > 0 else ""
        if (word in ("प्रतिशत", "फीसदी", "सौ", "हजार", "लाख", "करोड़")
                or word in ("percent", "percentage", "hundred", "thousand", "lakh", "lakhs",
                            "crore", "crores")
                or nxt in COUNT_NOUNS or prev in COUNT_NOUNS):
            return word, 2
    for tok in tokens:
        low = tok.lower() if tok.isascii() else tok
        if low in ("एक", "ek", "one"):
            return low, 1
    return None, 0


def sentence_units(transcript: dict) -> list[dict]:
    """One unit per ASR segment, or per sentence from words when segments are absent."""
    segments = transcript.get("segments") or []
    words = transcript.get("words") or []
    units = []
    if not words and segments:
        for si, seg in enumerate(segments):
            s = float(seg.get("s", seg.get("start", 0)) or 0)
            e = float(seg.get("e", seg.get("end", s + 0.5)) or s + 0.5)
            text = clean(seg.get("text") or "")
            if not text or e <= s:
                continue
            units.append({"index": len(units), "segment": si, "start": round(s, 3), "end": round(e, 3),
                          "text": text, "word_range": None})
        return units
    # words: split on punctuation, a comma after a few words, a pause longer
    # than 0.65 s, or a long unpunctuated stretch (max 14 words / 6 s)
    cur, cur_idx, last_end = [], [], None

    def flush():
        nonlocal cur, cur_idx
        if cur:
            u = _unit_from_words(words, cur_idx, len(units))
            if u:
                units.append(u)
        cur, cur_idx = [], []

    for i, w in enumerate(words):
        s = float(w.get("s", w.get("start", 0)) or 0)
        e = float(w.get("e", w.get("end", s + 0.35)) or s + 0.35)
        if cur and s - float(last_end) > 0.65:
            flush()
        cur.append(w)
        cur_idx.append(i)
        last_end = e
        tok = str(w.get("w", "")).strip()
        hard = bool(re.search(r"[।?!]+$", tok)) or (tok.endswith(".") and not re.match(r"^\d+\.$", tok))
        soft = tok.endswith(",") and len(cur) >= 4
        first_s = float(words[cur_idx[0]].get("s", words[cur_idx[0]].get("start", s)) or s)
        long_unit = len(cur) >= 22 or (e - first_s) >= 9.0
        if cur and (hard and len(cur) >= 2):
            flush()
        elif cur and soft:
            flush()
        elif cur and long_unit:
            # never cut mid-clause: prefer a clause connector, drop it from the
            # next unit so the next unit starts on a content word
            conn = ("और", "जिससे", "जिसमें", "जिसका", "जिसकी", "जिसके", "कि", "लेकिन",
                    "मगर", "बल्कि", "परंतु", "जबकि", "क्योंकि", "इसलिए", "इसीलिए", "ताकि",
                    "but", "and", "because", "so", "however", "instead", "lekin", "balki",
                    "magar", "kyunki", "isliye", "aur", "that")
            cut = None
            for j in range(len(cur) - 3, 2, -1):
                if str(cur[j].get("w", "")).strip().lower() in conn:
                    cut = j
                    break
            if cut is not None:
                keep, keep_idx = cur[:cut], cur_idx[:cut]
                cur, cur_idx = cur[cut + 1:], cur_idx[cut + 1:]
                if keep:
                    u = _unit_from_words(words, keep_idx, len(units))
                    if u:
                        units.append(u)
            else:
                flush()
    flush()
    cleaned = [u for u in units if u and u["text"]]
    merged = []
    for u in cleaned:
        if (merged and len(u["text"].split()) < 4 and u.get("word_range")
                and merged[-1].get("word_range")
                and u["word_range"][0] == merged[-1]["word_range"][1] + 1
                and u["start"] - merged[-1]["end"] <= 0.9
                and not re.search(r"[।.!?]$", merged[-1]["text"])
                and len(merged[-1]["text"].split()) + len(u["text"].split()) <= 20):
            lo, hi = merged[-1]["word_range"][0], u["word_range"][1]
            nu = _unit_from_words(words, list(range(lo, hi + 1)), len(merged) - 1)
            if nu:
                merged[-1] = nu
                continue
        nu = dict(u)
        nu["index"] = len(merged)
        merged.append(nu)
    return merged


def _unit_from_words(words: list, idx: list[int], n: int) -> dict | None:
    if not idx:
        return None
    s = float(words[idx[0]].get("s", words[idx[0]].get("start", 0)) or 0)
    e = float(words[idx[-1]].get("e", words[idx[-1]].get("end", s + 0.4)) or s + 0.4)
    text = clean(" ".join(str(words[i].get("w", "")) for i in idx))
    if not text or e <= s:
        return None
    return {"index": n, "segment": idx[0], "start": round(s, 3), "end": round(e, 3),
            "text": text, "word_range": [idx[0], idx[-1]]}


def split_clauses(text: str) -> list[str]:
    parts = re.split(r"[।.!?;,]+\s*|\s+(?:लेकिन|मगर|बल्कि|नहीं|परंतु|जबकि|और)\s+", clean(text))
    out = []
    for p in parts:
        p = clean(p)
        if not p:
            continue
        # English and Hinglish conjunctions split inside one sentence too
        sub = re.split(r"\s+(?:but|and|because|so|however|instead|lekin|balki|magar|kyunki|isliye|aur)\s+",
                       p, flags=re.I)
        out.extend(clean(x) for x in sub if clean(x))
    return [p for p in out if len(p.split()) >= 1]


def _toks(text: str) -> list[str]:
    return [t.strip(PUNCT) for t in re.split(r"\s+", clean(str(text or ""))) if t.strip(PUNCT)]


def _strip_leads(toks: list[str]) -> list[str]:
    while toks and toks[0].lower() in LEAD_STRIP:
        toks = toks[1:]
    return toks


def _strip_tails(toks: list[str]) -> list[str]:
    while toks and toks[-1].lower() in BAD_EDGE:
        toks = toks[:-1]
    return toks


def clause_units(text: str) -> list[str]:
    """Clauses of a sentence, split on punctuation and clause connectors."""
    raw = clean(text)
    raw = re.sub(r"[।.!?;]+", " | ", raw)
    pat = (r"\s*\|\s*|,\s*|\s+(?:लेकिन|मगर|बल्कि|परंतु|जबकि|क्योंकि|इसलिए|इसीलिए|जिससे|ताकि|और|कि)\s+"
           r"|\s+(?:but|and|because|so|however|instead|lekin|balki|magar|kyunki|isliye|aur|that)\s+")
    out = []
    for chunk in re.split(pat, raw, flags=re.I):
        toks = _strip_tails(_strip_leads(_toks(chunk)))
        if len(toks) >= 2:
            out.append(" ".join(toks))
    return out


def clean_label(text: str, max_words: int = 5) -> str:
    """A complete label <= max_words words, never cut mid-phrase."""
    toks = _strip_tails(_strip_leads(_toks(text)))
    latin = bool(re.search(r"[A-Za-z]", str(text or ""))) and not re.search(r"[ऀ-ॿ]", str(text or ""))
    if len(toks) > max_words and latin:
        toks = _strip_tails(_strip_leads(toks[:max_words]))
    elif len(toks) > max_words:
        start = max(0, len(toks) - max_words)
        picked = None
        for i in range(start, len(toks)):
            if toks[i].lower() not in BAD_EDGE and (i == 0 or toks[i - 1].lower() in BREAK_AFTER):
                picked = i
                break
        if picked is None:
            for i in range(start, len(toks)):
                if toks[i].lower() not in BAD_EDGE:
                    picked = i
                    break
        if picked is not None:
            toks = toks[picked:]
        toks = _strip_leads(_strip_tails(toks))
    return clean(" ".join(toks))


def label_edges(text: str) -> list[str]:
    """Bad boundary words of a label: leading or trailing connector/postposition."""
    toks = _toks(text)
    bad = []
    if toks and toks[0].lower() in BAD_EDGE:
        bad.append(f"starts with '{toks[0]}'")
    if toks and toks[-1].lower() in BAD_EDGE:
        bad.append(f"ends with '{toks[-1]}'")
    return bad


def card_label_check(cards: list) -> dict:
    """Gate: no card label starts or ends on a connector or postposition."""
    bad, checked = [], 0
    for c in cards or []:
        typ = str(c.get("type") or "")
        if typ == "end-card":
            continue  # the end card is a full sentence, not a label
        det = c.get("detail") if isinstance(c.get("detail"), dict) else {}
        pieces = [c.get("text"), c.get("kicker"), det.get("text"), det.get("label"),
                  det.get("kicker"), det.get("value"), det.get("a"), det.get("b")]
        pieces += list(det.get("steps") or [])
        seen = set()
        for piece in pieces:
            txt = str(piece or "").strip()
            if not txt or txt in seen:
                continue
            seen.add(txt)
            toks = _toks(txt)
            if not toks:
                continue
            checked += 1
            for e in label_edges(txt):
                bad.append({"type": typ, "label": txt[:60], "problem": e})
    return {"ok": not bad, "labels_checked": checked, "bad_n": len(bad), "bad": bad[:12]}


def diagram_parts(text: str) -> dict:
    """A -> B labels for a contrast or flow line, always complete units."""
    raw = clean(text)
    a = b = ""
    m = re.search(r"\bnot\b(.+?)\bbut\b(.+)$", raw, flags=re.I)
    if m:
        a, b = clean(m.group(1)), clean(m.group(2))
    if not a:
        m = re.search(r"\bnahi[n]?\b(.+?)\bbalki\b(.+)$", raw, flags=re.I)
        if m:
            a, b = clean(m.group(1)), clean(m.group(2))
    if not a:
        core = re.sub(r"^(?:नहीं|नही|not)\s+", "", raw, flags=re.I)
        m = re.search(r"(.+?)\s+(?:इसलिए|इसीलिए|क्योंकि|जिससे|ताकि|isliye|kyunki|because|therefore)\s+(.+)$",
                      core, flags=re.I)
        if m:
            a, b = clean(m.group(1)), clean(m.group(2))
    for sep in ("बल्कि", "लेकिन", "मगर", "परंतु", "जबकि"):
        if not a and sep in raw:
            a, b = raw.split(sep, 1)
            break
    if not a and "नहीं" in raw:
        left, right = raw.split("नहीं", 1)
        a = left
        b = clean(re.sub(r"^(?:तो|भी|ही|है|था|थी|हैं|हो|रहा|रही|रह|गया|गई|गए|चुका|चुकी|सकता|सकती|जा|जाता|जाती)\s+",
                         "", right.strip(" ,")))
        b = clean(re.sub(r"^(?:तो|भी|ही|है|था|थी|हैं|हो|रहा|रही|रह|गया|गई|गए|चुका|चुकी)\s+", "", b))
    clauses = clause_units(raw)
    if not a and len(clauses) >= 2:
        a, b = clauses[0], clauses[-1]
    if not a or not b:
        if len(clauses) >= 2:
            a, b = clauses[0], clauses[-1]
        else:
            a, b = raw, ""
    latin = bool(re.search(r"[A-Za-z]", raw)) and not re.search(r"[\u0900-\u097f]", raw)
    max_w = 6 if latin else 5
    a, b = clean_label(a, max_w), clean_label(b, max_w)
    if not a:
        a = clean_label(clauses[0], max_w) if clauses else raw
    if not b or norm(a) == norm(b):
        b = "next" if latin else "आगे" if norm(a) != norm("आगे") else "बदलाव"
    mid_word = "change" if latin else "बदलाव"

    def _core(text: str) -> str:
        toks = [t.strip(PUNCT) for t in re.split(r"\s+", str(text or "")) if t.strip(PUNCT)]
        return norm(" ".join(t for t in toks if t.lower() not in AUX_WORDS))

    step_units = [clean_label(c, 7 if latin else 6) for c in clauses]
    step_units = [c for c in step_units if c and len(c.split()) >= 1
                  and not _aux_only(c) and not label_edges(c)]
    if 3 <= len(step_units) <= 5:
        steps = step_units
    elif len(step_units) == 2:
        steps = [step_units[0], mid_word, step_units[1]]
    else:
        steps = [a, mid_word, b]
    seen = set()
    uniq = []
    for st in steps:
        k = _core(st)
        if k and k not in seen:
            uniq.append(st)
            seen.add(k)
    if len(uniq) < 3:
        uniq = [a, mid_word, b]
    return {"a": a, "b": b, "steps": uniq[:5]}


AUX_WORDS = {"है", "हैं", "था", "थी", "थे", "हो", "होता", "होती", "होते", "रह", "रहा", "रही",
             "गया", "गई", "गए", "चुका", "चुकी", "सकता", "सकती", "सकते", "जा", "जाता", "जाती",
             "जाते", "कर", "करता", "करती", "करते", "आगे", "बदलाव", "नहीं", "नही", "और", "कि",
             "में", "तक", "से", "का", "की", "के", "को", "पर", "ये", "यह", "वो", "जो", "भी",
             "ही", "तो", "अब", "जाए", "लिए", "हमें", "आपको", "मुझे"}


def _aux_only(text: str) -> bool:
    toks = [t.strip(PUNCT).lower() for t in re.split(r"\s+", str(text or "")) if t.strip(PUNCT)]
    return not any(t not in AUX_WORDS for t in toks)


def _diagram_ok(parts: dict) -> bool:
    """A -> B is useful only when both sides carry meaning (not 'है' or 'जा सकती')."""
    aux = AUX_WORDS | {
           "is", "are", "was", "were", "be", "been", "being", "will", "can", "could", "should",
           "is", "are", "was", "were", "be", "been", "being", "will", "can", "could", "should",
           "would", "to", "of", "the", "a", "an", "and", "or", "it", "that", "this", "its", "in",
           "on", "for", "at", "by", "with", "as", "from", "not", "no", "do", "does", "did", "has",
           "have", "had", "but", "so", "then", "forward", "change"}
    counts = {}
    for key in ("a", "b"):
        toks = [t.strip(PUNCT) for t in re.split(r"\s+", str(parts.get(key) or "")) if t.strip(PUNCT)]
        content = [t for t in toks if t.lower() not in aux]
        if not content or len("".join(content)) < 3:
            return False
        # one strong word ("habit", "system", "आदत") is enough; a bare "नहीं" is not
        if len(content) == 1 and len(content[0]) < 3:
            return False
        # a lone verb stem ("खत्म", "बंद") is not a side of a contrast
        if len(content) == 1 and content[0].lower() in ("खत्म", "समाप्त", "शुरू", "बंद", "ख़त्म"):
            return False
        counts[key] = len(content)
    # a contrast needs weight on both sides: a full phrase next to one word is a cut
    if min(counts["a"], counts["b"]) == 1 and max(counts["a"], counts["b"]) >= 2:
        a_tok = str(parts.get("a") or "").split()
        b_tok = str(parts.get("b") or "").split()
        one = a_tok if counts["a"] == 1 else b_tok
        # allow a single-word side only when it is one noun (आदत, सिस्टम)
        if len(one) > 1:
            return False
    return True


def _claim_score(unit: dict) -> float:
    """Pick the main claim among transcript sentences; garbled long tokens score less."""
    tokens = [t.strip(PUNCT) for t in re.split(r"\s+", unit.get("text") or "") if t.strip(PUNCT)]
    if not tokens:
        return 0.0
    claim = sum(1 for t in tokens if t.lower() in CLAIM_WORDS)
    contrast = sum(1 for t in tokens if t.lower() in CONTRAST_WORDS)
    strong = sum(1 for t in tokens if t.lower() in (
        "मेरा", "मैं", "हमें", "भारत", "आपको", "जनता", "मिशन", "सच", "सिस्टम", "सविधान", "देश",
        "india", "corruption", "system", "people", "nation", "constitution", "mission", "truth",
        "main", "we", "you", "mera", "bharat", "janata", "desh", "sach"))
    garble = sum(1 for t in tokens if len(t) >= 11 or any(0x0E00 <= ord(c) <= 0x0E7F for c in t)
                 or any(0x0600 <= ord(c) <= 0x06FF for c in t))
    score = min(len(tokens), 14) + 2.0 * claim + 1.5 * contrast + 2.0 * strong - 3.0 * garble
    if not tokens[-1].endswith(("।", ".", "?", "!")):
        score -= 0.5
    return score


def icon_for(text: str) -> str:
    t = str(text or "").lower()
    for name, keys in ICON_WORDS:
        if any(k.lower() in t for k in keys):
            return name
    if "?" in t:
        return "question"
    return "question"


def line_cues(tokens: list[str]) -> dict:
    """Intent counts per line: cause, process steps and single-symbol ideas."""
    low = [str(t).lower() for t in tokens]
    return {"cause": sum(1 for t in low if t in CAUSE_WORDS),
            "steps": sum(1 for t in low if t in STEP_WORDS),
            "icon": sum(1 for t in low if t in ICON_INTENT_WORDS),
            "warning": sum(1 for t in low if t in WARNING_WORDS)}


def phrase_text(text: str, max_chars: int = 72) -> str:
    """Display text of a sentence, cut on a word boundary, never mid-phrase.

    A cut never leaves a connector, postposition or auxiliary at the end.
    """
    raw = clean(text)
    toks = _strip_tails(_strip_leads(_toks(raw)))
    full = clean(" ".join(toks))
    if len(full) <= max_chars:
        return full or raw
    cut = raw[:max_chars].rsplit(" ", 1)[0]
    out = _strip_tails(_strip_leads(_toks(cut)))
    return clean(" ".join(out)) or raw[:max_chars]


def source_line(ins: dict) -> str:
    creator = str(ins.get("creator") or "unknown").strip()
    provider = str(ins.get("provider") or "local").strip()
    lic = str(ins.get("license") or "unknown").strip()
    return clean(f"स्रोत: {creator} / {provider} — {lic}")


def _overlaps(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _profile_limit(profile: dict | None, plan: dict | None) -> float:
    limit = None
    if profile:
        limit = profile.get("graphic_max_s")
    if limit is None and plan:
        prof = plan.get("profile") or {}
        nums = prof.get("numbers") if isinstance(prof.get("numbers"), dict) else prof
        limit = (nums or {}).get("graphic_max_s") if isinstance(nums, dict) else None
        if limit is None:
            limit = (plan.get("graphics") or {}).get("max_seconds")
        if limit is None:
            limit = (plan.get("profile") or {}).get("graphic_max_s")
    try:
        return max(MIN_SCENE_S, min(MAX_SCENE_S, float(limit if limit is not None else 5.0)))
    except (TypeError, ValueError):
        return 5.0


def scene_plan(transcript: dict, duration: float, title: str | None = None,
               profile: dict | None = None, plan: dict | None = None,
               broll_inserts: list | None = None, broll_requested: int = 0,
               source: str | None = None) -> dict:
    """Pick at most one graphic per sentence, logged with reason and sentence."""
    from _motioncards import title_from_transcript

    units = sentence_units(transcript)
    inserts = [i for i in (broll_inserts or []) if isinstance(i, dict)]
    duration = float(duration or 0.0)
    limit = _profile_limit(profile, plan)
    requested = int(broll_requested or 0)
    empty_slots = max(0, requested - len(inserts)) if requested else (0 if inserts else 0)
    budget = COVERAGE_MAX * duration if duration > 0 else 0.0
    title_text = clean(title) or title_from_transcript(transcript)
    end_dur = 3.0
    has_end = bool(title_text) and duration > 8.0
    end_end = round(duration, 2) if has_end else None
    end_start = round(max(0.0, duration - 3.25), 2) if has_end else None
    if has_end:
        end_start = round(min(end_start, max(0.0, end_end - end_dur)), 2)

    # the cleanest line that carries the claim becomes the main claim
    longest = max(units, key=_claim_score, default=None)
    cands = []
    for u in units:
        text = u["text"]
        tokens = [t.strip(PUNCT) for t in re.split(r"\s+", text) if t.strip(PUNCT)]
        # an ASR segment that starts on a postposition is the tail of the
        # previous sentence ("के खिलाफ लड़ाई ..."): no card from a broken line
        if tokens and tokens[0].lower() in ("का", "की", "के", "को", "से", "में", "पर", "तक"):
            continue
        num, num_score = _num_token(text)
        contrast = sum(1 for t in tokens if t.lower() in CONTRAST_WORDS)
        claim_hits = sum(1 for t in tokens if t.lower() in CLAIM_WORDS)
        covered = any(_overlaps(u["start"], u["end"], float(ins.get("start") or 0),
                                float(ins.get("in", ins.get("start", 0)) or 0) + float(ins.get("dur") or 0)) > 0.2
                      for ins in inserts)
        if inserts and not covered:
            # an insert with the same sentence text still counts as b-roll for this sentence
            sn = norm(text)
            for ins in inserts:
                ins_text = norm(ins.get("sentence") or ins.get("text") or "")
                if ins_text and (ins_text in sn or sn in ins_text):
                    covered = True
                    break
        presenter_only = (not covered) and (not inserts or _presenter_gap(u, inserts) >= 6.0
                                            or (u["end"] - u["start"]) >= 4.0)
        empty_here = (empty_slots > 0 and not covered)
        is_claim = bool(longest and u["index"] == longest["index"])
        base = {
            "start": round(max(0.2, u["start"] + 0.05), 2),
            "sentence": text, "sentence_s": u["start"], "sentence_e": u["end"],
            "word_range": u.get("word_range"), "unit": u["index"],
            "covered": covered, "presenter_only": presenter_only,
        }
        looks = []
        if _garbled(text):
            # a garbled ASR line gets no card: the content would not match the speech
            continue
        cues = line_cues(tokens)
        # number / count / percentage -> stat card. A written digit or percent is
        # a strong stat; a count word (चार साल) is weaker and must not push a
        # process or warning line out of the card budget.
        if num and num_score >= 2:
            value = NUM_DIGITS.get(num, normalize_numbers(num))
            looks.append(("stat-card", (130 if num_score >= 3 else 106) + (8 if empty_here else 0),
                          f"number/count '{value}' in the sentence; a big stat card makes it land",
                          {"value": value, "raw": num, "kicker": "आँकड़ा",
                           "label": normalize_numbers(phrase_text(text, 56))}))
        elif num and num_score == 1 and (contrast >= 2 or is_claim or
                                         any(t.lower() in ("अकेला", "अकेले", "अकेली", "सिर्फ", "only", "just", "sirf")
                                             for t in tokens)):
            looks.append(("stat-card", 84 + (8 if empty_here else 0),
                          "the sentence counts one; a big stat card makes the count land",
                          {"value": "1", "raw": num, "kicker": "एक बात",
                           "label": normalize_numbers(phrase_text(text, 56))}))
        # contrast / cause / process -> diagram, only with a clear cue and real parts
        flow_words = sum(1 for t in tokens if t.lower() in (
            "नहीं", "बल्कि", "लेकिन", "मगर", "परंतु", "जबकि", "not", "but", "instead", "rather",
            "lekin", "balki"))
        cause_link = bool(re.search(r"इसलिए|इसीलिए|क्योंकि|जिससे|ताकि|isliye|kyunki|because|therefore",
                                    text, re.I))
        flow = (flow_words >= 2 or (cues["cause"] >= 1 and cause_link)
                or (cues["steps"] >= 2 and contrast >= 1))
        if flow:
            parts = diagram_parts(text)
            if _diagram_ok(parts):
                why = ("cause-and-effect line names steps; a connected diagram shows them"
                       if cues["cause"] else
                       ("process/steps line names steps; a connected diagram shows them"
                        if cues["steps"] else
                        "contrast/flow in the line can be shown as connected steps"))
                looks.append(("diagram",
                              112 + (14 if cues["cause"] else 0) + (8 if cues["steps"] else 0)
                              + (8 if is_claim else 0),
                              why,
                              {"a": normalize_numbers(parts["a"]), "b": normalize_numbers(parts["b"]),
                               "steps": [normalize_numbers(x) for x in parts["steps"]],
                               "kicker": "फ़र्क़"}))
        # phrase only for the strongest claim line: not every talking-head sentence
        strong_claim = is_claim and len(tokens) >= 5 and claim_hits >= 1
        if strong_claim or (claim_hits >= 2 and len(tokens) >= 6):
            why = ("main claim line: the sentence carries the point"
                   if strong_claim else "the line states the point with claim words")
            looks.append(("phrase", 142 if strong_claim else 100, why,
                          {"kicker": "मुख्य बात" if strong_claim else "", "emphasis": True}))
        # a symbol scene only when the sentence names one concrete idea
        if cues["icon"] >= 1:
            icon = icon_for(text)
            what = "warning" if cues["warning"] else "key idea"
            looks.append(("icon", 92 + 14 + (8 if cues["warning"] else 0),
                          f"{what} line names one concrete idea; a symbol scene shows it",
                          {"icon": icon, "kicker": ICON_KICKER.get(icon, "सवाल"),
                           "emphasis": True}))
        for typ, prio, why, detail in looks:
            cands.append({**base, "type": typ, "priority": prio, "reason": why, "detail": detail})

    # source card: credit for a b-roll that really exists, tied to the line it sits on
    source_text = clean(source) if source else (source_line(inserts[0]) if inserts else "")
    if source_text and inserts and units:
        ins = inserts[0]
        s0 = float(ins.get("start") or 0)
        d0 = float(ins.get("dur") or 0)
        target = max(units, key=lambda u: _overlaps(u["start"], u["end"], s0, s0 + max(d0, 0.1)))
        # Sit on the b-roll that the credit belongs to: start with the insert and
        # never run past its end, so the source is never shown over nothing.
        src_start = max(0.2, s0 + 0.05)
        src_room = s0 + max(d0, 0.1) - src_start
        if src_room < MIN_SCENE_S:
            src_start = max(0.2, s0)
            src_room = s0 + max(d0, 0.1) - src_start
        cands.append({
            "start": round(min(src_start, duration - 3.3) if d0 <= 0 else src_start, 2),
            "max_dur": round(src_room, 3) if d0 > 0 else None,
            "broll_start": round(s0, 3), "broll_end": round(s0 + max(d0, 0.1), 3),
            "sentence": target["text"], "sentence_s": target["start"], "sentence_e": target["end"],
            "word_range": target.get("word_range"), "unit": target["index"],
            "type": "source-card", "priority": 128,
            "reason": "b-roll on screen: show its credit so the source is clear",
            "detail": {"kicker": "स्रोत", "text": re.sub(r"^स्रोत:\s*", "", source_text), "credit": True},
            "covered": True, "presenter_only": False,
        })

    # select: one look per sentence, distinct scene types when possible, inside the 20% cap
    chosen, used_units, used_types = [], set(), set()
    remaining_seconds = budget - ((end_end - end_start) if has_end else 0.0)
    selected_total = 0.0
    for cand in sorted(cands, key=lambda c: (-c["priority"], c["start"])):
        if len(chosen) >= MAX_CONTENT_SCENES:
            break
        if cand["unit"] in used_units or cand["type"] in used_types:
            continue
        if cand["type"] != "source-card" and float(cand["start"]) < 4.0:
            continue
        dur = cand["sentence_e"] - cand["sentence_s"]
        want = min(limit, max(MIN_SCENE_S, min(3.35, dur + 0.22)))
        if cand.get("max_dur") is not None:
            want = min(want, float(cand["max_dur"]))
        start = cand["start"]
        last_ok = (duration - (end_end - end_start + 0.35) if has_end else duration - 0.35)
        room = remaining_seconds - selected_total
        if want > room + 1e-6:
            rounded = int((room + 1e-6) * 100) / 100.0
            want = min(limit, rounded) if rounded >= MIN_SCENE_S - 1e-6 else 0.0
            if want <= 0:
                continue
        end = start + want
        if end > last_ok:
            end = last_ok
            start = max(0.2, end - want)
        dur_out = round(min(limit, end - start), 2)
        if dur_out < MIN_SCENE_S - 1e-6:
            continue
        start = round(start, 2)
        end = round(start + dur_out, 2)
        if any(start < c["end"] - 0.05 and c["start"] < end - 0.05 for c in chosen):
            continue
        # two full/behind cards need breathing room: the viewer must read one
        # card, see the presenter again, then get the next. A card that would
        # sit too close is moved later inside its own sentence when it still fits.
        if cand["type"] != "source-card":
            clash = [c for c in chosen if c.get("type") != "source-card" and
                     min(end, c["end"]) + MIN_CARD_GAP_S > max(start, c["start"])]
            if clash:
                start = round(max(c["end"] for c in clash) + MIN_CARD_GAP_S, 2)
                end = round(start + dur_out, 2)
                if end > last_ok or start > cand["sentence_e"] + 0.5:
                    continue
                if any(start < c["end"] - 0.05 and c["start"] < end - 0.05 for c in chosen):
                    continue
            else:
                start = round(start, 2)
                end = round(start + dur_out, 2)
        disp = (cand["detail"].get("text") or cand["detail"].get("value") or
                phrase_text(cand["sentence"], 72 if cand["type"] == "phrase" else 64))
        if cand["type"] == "diagram":
            disp = f"{cand['detail'].get('a') or ''} → {cand['detail'].get('b') or ''}".strip(" →")
        item = {
            "type": cand["type"], "scene": cand["type"],
            "start": start, "end": end, "duration": dur_out,
            "priority": cand["priority"],
            "text": normalize_numbers(str(disp or "")),
            "kicker": normalize_numbers(cand["detail"].get("kicker") or ""),
            "placement": "inset" if cand["type"] == "source-card" else "full",
            "placement_reason": "", "sentence": cand["sentence"],
            "sentence_s": cand["sentence_s"], "sentence_e": cand["sentence_e"],
            "word_range": cand["word_range"], "reason": cand["reason"],
            "why": cand["reason"], "detail": dict(cand["detail"]),
            "trace": {"words": cand["word_range"], "sentence": cand["sentence"],
                      "start": cand["sentence_s"], "end": cand["sentence_e"]},
            "broll_covered": bool(cand.get("covered")),
        }
        item["placement_reason"] = ("compact credit card in a corner; the presenter stays clear"
                                    if item["placement"] == "inset" else
                                    "full-screen beat covers the whole frame; captions are cut inside it")
        chosen.append(item)
        used_units.add(cand["unit"])
        used_types.add(cand["type"])
        selected_total += dur_out

    # one strong content beat goes BEHIND the presenter (same idea as text-behind words);
    # only where the line suits it, never every card
    behind_cands = [c for c in chosen if c["type"] in SCENE_TYPES
                    and c["type"] != "source-card" and (c.get("priority") or 0) >= 90]
    if behind_cands:
        # a short diagram/symbol fits the clear side box next to the presenter;
        # a full-sentence phrase does not, so it stays a full-screen claim beat
        fits = ("diagram", "icon", "stat-card")
        c = max(behind_cands, key=lambda s: (s["type"] in fits, (s.get("priority") or 0),
                                              -float(s["start"])))
        c["placement"] = "behind"
        c["placement_reason"] = ("rendered behind the presenter with the chroma mask; "
                                 "the presenter stays in front of the graphic")

    # closing title card, traced to the last spoken sentence
    if has_end and title_text and units:
        span = end_end - end_start
        total = selected_total + span
        if total <= budget + 1e-6 and not any(end_start < c["end"] and c["start"] < end_end for c in chosen):
            last = units[-1]
            chosen.append({
                "type": "end-card", "scene": "end-card",
                "start": round(end_start, 2), "end": round(end_end, 2),
                "duration": round(span, 2), "text": title_text, "kicker": "धन्यवाद",
                "placement": "full",
                "placement_reason": "full-screen closing title card; captions under it are cut",
                "sentence": last["text"], "sentence_s": last["start"], "sentence_e": last["end"],
                "word_range": last.get("word_range"),
                "reason": "closing card with the video title",
                "why": "closing card with the video title", "detail": {},
                "trace": {"words": last.get("word_range"), "sentence": last["text"],
                          "start": last["start"], "end": last["end"]},
                "broll_covered": False,
            })

    chosen = [normalize_card(c) for c in chosen]
    chosen.sort(key=lambda c: c["start"])
    content = [c for c in chosen if c["type"] in SCENE_TYPES]
    coverage = round(sum(c["end"] - c["start"] for c in chosen), 2)
    log = [{"type": c["type"], "start": c["start"], "end": c["end"],
            "placement": c["placement"], "sentence": c["sentence"],
            "reason": c["reason"], "text": c["text"], "kicker": c["kicker"],
            "detail": c["detail"], "trace": c["trace"]}
           for c in chosen]
    return {
        "scenes": chosen, "log": log, "content_count": len(content),
        "coverage_s": coverage,
        "coverage_pct": round(coverage / duration * 100.0, 2) if duration else 0.0,
        "coverage_limit_pct": round(COVERAGE_MAX * 100.0, 1),
        "duration": round(duration, 3), "profile_limit_s": limit,
        "broll_requested": requested, "broll_found": len(inserts),
        "empty_broll_slots": int(empty_slots or (1 if requested and not inserts else 0)),
        "empty_slot_required": 2 if (empty_slots or (requested and not inserts)) else 1,
        "source": source_text or None,
        "relevance": scene_relevance(chosen),
    }


def fit_broll_to_cards(transcript: dict, duration: float, inserts: list,
                       profile: dict | None = None, plan: dict | None = None,
                       title: str | None = None, broll_requested: int = 0) -> list:
    """Keep each b-roll window clear of full/behind motion cards.

    A full card hides a b-roll inset completely and a behind card layers over
    it, so an insert that runs under a card wastes screen time and makes its
    whoosh land on the wrong picture. Pure function: trim the tail before the
    card or start after it. An insert shorter than the b-roll minimum (1.5 s)
    is dropped. The credit source-card may sit on its b-roll, so it is ignored.
    """
    rows = [dict(i) for i in (inserts or []) if isinstance(i, dict)]
    if not rows:
        return []
    min_len = 1.5
    for _ in range(3):
        picked = scene_plan(transcript, duration, title, profile=profile, plan=plan,
                            broll_inserts=rows, broll_requested=broll_requested or len(rows))
        cards = [c for c in (picked.get("scenes") or [])
                 if c.get("placement") != "inset" and c.get("type") != "source-card"]
        changed = False
        fitted = []
        for ins in rows:
            d = dict(ins)
            s = float(d.get("start", d.get("in", 0)) or 0)
            e = s + float(d.get("dur") or (float(d.get("end", 0) or 0) - s))
            for c in cards:
                cs, ce = float(c["start"]), float(c["end"])
                if ce <= s + 0.02 or cs >= e - 0.02:
                    continue
                if e > ce + 0.01 and s <= cs + 0.02:
                    e = min(e, cs - 0.05)          # ends under the card: trim the tail
                elif s < cs:
                    e = min(e, cs - 0.05)          # starts before, ends under: trim
                else:
                    s = max(s, ce + 0.06)          # starts under the card: move after
            s = max(0.0, round(s, 3))
            e = min(float(duration or e), round(e, 3))
            dur = round(e - s, 3)
            if dur < min_len - 1e-6:
                changed = True
                continue
            if abs(s - float(ins.get("start", ins.get("in", 0)) or 0)) > 0.001 or \
                    abs(dur - float(ins.get("dur") or 0)) > 0.001:
                changed = True
            d.update({"start": s, "in": s, "end": e, "out": e, "dur": dur})
            fitted.append(d)
        rows = fitted
        if not changed or not rows:
            break
    return rows


def _garbled(text: str) -> bool:
    """A line the recogniser mangled: a card built from it would not match the speech."""
    toks = [t.strip(PUNCT) for t in re.split(r"\s+", str(text or "")) if t.strip(PUNCT)]
    if not toks:
        return True
    bad = 0
    try:
        from _textclean import has_foreign_script  # noqa: E402 - local helper
    except Exception:  # noqa: BLE001 - helper is optional
        has_foreign_script = lambda _t: False  # noqa: E731
    for t in toks:
        if len(t) >= 14 or not re.search(r"[A-Za-z\u0900-\u097f]", t) or has_foreign_script(t):
            bad += 1
    return bad / len(toks) > 0.30


def scene_relevance(cards: list) -> dict:
    """Gate: every card's content must come from the sentence and fit its type."""
    rows = []
    for c in cards or []:
        typ = str(c.get("type") or "")
        raw = str(c.get("sentence") or "")
        sent = norm(raw)
        detail = c.get("detail") if isinstance(c.get("detail"), dict) else {}
        pieces = [str(c.get("text") or ""), str(c.get("kicker") or ""),
                  str(detail.get("text") or ""), str(detail.get("label") or "")]
        pieces += [str(x) for x in (detail.get("steps") or [])]
        disp = norm(" ".join(pieces))
        toks = [t for t in re.split(r"\s+", disp) if len(t) >= 2]
        sent_toks = [t for t in re.split(r"\s+", sent) if len(t) >= 2]

        def matches(tok: str) -> bool:
            if tok in sent_toks:
                return True
            if len(tok) < 4:
                return False
            return any(len(s) >= 4 and (s.startswith(tok[:4]) or tok.startswith(s[:4]))
                       for s in sent_toks)

        hit = sum(1 for t in toks if matches(t))
        share = round(hit / max(len(toks), 1), 3) if toks else 0.0
        if typ == "end-card":
            ok, why = True, "closing title card built from the opening line"
        elif typ == "source-card":
            ok = bool(sent) and bool(str(detail.get("text") or c.get("text") or ""))
            why = "credit matches the b-roll on screen"
        elif typ in ("stat-card", "stat-callout"):
            num, _score = _num_token(raw)
            ok = bool(num) and share >= 0.5
            why = f"number '{num}' and label come from the sentence" if num else "no number in the sentence"
        elif typ == "diagram":
            cue = sum(1 for t in sent_toks if t in ("नहीं", "बल्कि", "लेकिन", "मगर", "not", "but", "instead", "lekin", "balki"))
            ok = (cue >= 1 or any(t in sent_toks for t in ("इसलिए", "क्योंकि", "जिससे", "isliye", "kyunki"))) \
                and share >= 0.4 and len(toks) >= 4
            why = "diagram labels use the sentence's own words and a contrast or cause cue"
        elif typ == "icon":
            name = str(detail.get("icon") or "")
            keys = next((ks for n, ks in ICON_WORDS if n == name), ())
            ok = any(k.lower() in raw.lower() for k in keys) and share >= 0.25
            why = f"icon '{name}' matches a word in the sentence"
        elif typ in ("phrase", "key-claim"):
            ok = share >= 0.5 and len(toks) >= 3 and bool(sent)
            why = "phrase text is taken from the sentence"
        else:
            ok, why = True, "card type has no strict cue"
        edge_bad = []
        if typ != "end-card":
            for piece in pieces:
                if str(piece or "").strip():
                    for e in label_edges(piece):
                        edge_bad.append(f"{piece[:40]}: {e}")
        rows.append({"type": typ, "sentence": raw[:70], "text": str(c.get("text") or "")[:48],
                     "text_match": share, "ok": bool(ok) and not edge_bad, "why": why,
                     "label_edges_ok": not edge_bad, "label_edges_bad": edge_bad})
    return {"ok": bool(rows) and all(r["ok"] for r in rows), "cards": rows}


def _presenter_gap(unit: dict, inserts: list) -> float:
    """Seconds from this sentence to the nearest b-roll insert (large when none)."""
    if not inserts:
        return 999.0
    best = 999.0
    for ins in inserts:
        s0 = float(ins.get("start") or 0)
        d0 = float(ins.get("dur") or 0)
        e0 = s0 + max(d0, 0.1)
        if _overlaps(unit["start"], unit["end"], s0, e0) > 0.0:
            return 0.0
        best = min(best, abs(unit["start"] - e0), abs(s0 - unit["end"]))
    return best


def caption_band_top(height: int, width: int | None = None) -> int:
    frac = CAPTION_BAND_LANDSCAPE if (width is None or width >= height) else CAPTION_BAND_PORTRAIT
    return int(round(height * frac))


def hide_spans_from_cards(cards: list) -> list[tuple[float, float]]:
    """Span list where captions must be cut: full-screen scenes only.

    Legacy cards without a placement keep the old rule (hide captions under cards).
    """
    spans = []
    for c in cards or []:
        placement = c.get("placement")
        legacy = placement is None and c.get("type") in (
            "lower-third", "stat-callout", "source-card", "key-claim", "end-card")
        if placement == "full" or legacy:
            spans.append((float(c["start"]), float(c["end"])))
    return spans


def caption_hide_spans(root, state: dict, transcript: dict, duration: float, plan: dict) -> list[tuple[float, float]]:
    """Work out full-screen spans for caption.py, storyboard first then the picker."""
    from _storyboard import load_storyboard
    rows, data = load_storyboard(root, state)
    if rows is not None and data:
        meta = {c.get("id"): c for c in (data.get("cards") or [])}
        cards = []
        for r in rows:
            if not r.get("keep"):
                continue
            info = meta.get(r["id"]) or {}
            placement = info.get("placement")
            if placement is None and r.get("kind") in ("stat-card", "phrase", "diagram", "source-card", "icon"):
                placement = "inset"
            cards.append({"type": info.get("type") or r.get("kind"), "start": r["start"],
                          "end": r["end"], "placement": placement})
        return hide_spans_from_cards(cards)
    inserts, requested = broll_summary(state, plan)
    picked = scene_plan(transcript, duration, plan=plan, broll_inserts=inserts,
                        broll_requested=requested)
    return hide_spans_from_cards(picked["scenes"])


def broll_summary(state: dict, plan: dict) -> tuple[list, int]:
    """(inserts, requested) from the broll artifact/manifest and the plan."""
    art = (state.get("artifacts") or {}).get("broll")
    inserts = []
    if art:
        from _paths import read_json
        from pathlib import Path
        base = Path(art)
        cands = [base] if base.is_file() and base.suffix.lower() == ".json" else []
        if base.is_dir():
            cands.append(base / "broll.json")
        cands += [base.with_name("broll.json"), base.with_suffix(".json")]
        for cand in cands:
            if cand.is_file():
                inserts = read_json(cand, {}).get("inserts") or []
                break
    requested = int(((plan.get("broll") or {}).get("count")) or 0)
    return inserts, requested
