#!/usr/bin/env python3
"""Numbers in captions and on-screen graphics always read as Arabic digits.

    from _numbers import normalize_numbers
    normalize_numbers("do tarah ke log")   -> "2 tarah ke log"
    normalize_numbers("एक बात, दो तरीके")   -> "1 बात, 2 तरीके"

Rules:
- Devanagari digits ०..९ become 0..9 everywhere.
- A number word becomes a digit when it is a count:
  * "ek" / "एक" is always the number one (it is never a verb);
  * every other Hindi / Hinglish / English number word becomes a digit when the
    next word is a counter/unit (tarah, type, steps, log, saal, baar, ...), so
    "do tarah ke" -> "2 tarah ke" but the imperative "mujhe do" stays a word;
  * a number word before a percent word (%, percent, प्रतिशत, फीसदी) is a digit.
"""
from __future__ import annotations

import re

DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

# Devanagari + Hinglish + English number words -> digit string
NUMBER_WORDS = {
    "ek": "1", "एक": "1",
    "do": "2", "दो": "2",
    "teen": "3", "तीन": "3",
    "char": "4", "chaar": "4", "चार": "4",
    "paanch": "5", "panch": "5", "पाँच": "5", "पांच": "5",
    "chhe": "6", "chhah": "6", "che": "6", "छह": "6", "छः": "6",
    "saat": "7", "सात": "7",
    "aath": "8", "आठ": "8",
    "nau": "9", "नौ": "9",
    "das": "10", "दस": "10",
    "gyarah": "11", "ग्यारह": "11",
    "barah": "12", "बारह": "12",
    "bees": "20", "बीस": "20",
    "pachaas": "50", "पचास": "50",
    "sau": "100", "सौ": "100",
    "hazaar": "1000", "hazar": "1000", "हजार": "1000", "हज़ार": "1000",
    "lakh": "100000", "lac": "100000", "लाख": "100000",
    "crore": "10000000", "karod": "10000000", "करोड़": "10000000",
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "eleven": "11", "twelve": "12", "twenty": "20", "fifty": "50",
    "hundred": "100", "thousand": "1000", "million": "1000000",
    "billion": "1000000000",
}

# Words that are always the number one: never a verb in these languages.
ALWAYS_WORDS = {"ek", "एक"}

# Nouns/units that turn a preceding number word into a count.
COUNTERS = {
    "tarah", "tarha", "prakar", "tarike", "tarika", "tareeke", "type", "types",
    "kind", "kinds", "way", "ways", "part", "parts", "step", "steps", "point",
    "points", "line", "lines", "reason", "reasons", "thing", "things",
    "baat", "baatein", "batein", "log", "logon", "saal", "saalon", "din",
    "dinon", "mahina", "mahine", "mahinon", "hafta", "hafte", "hafton",
    "ghanta", "ghante", "ghanton", "minute", "minutes", "minat", "second",
    "seconds", "baar", "bar", "dafa", "hissa", "hisse", "hisson", "kadam",
    "sawal", "sawaal", "cheez", "cheezein", "vajah", "wajah", "karan", "mauka",
    "mauke", "paisa", "paisa", "rupaye", "rupees", "log", "people", "person",
    "persons", "percent", "percentage", "times", "time", "baje", "bajkar",
    "तरीके", "तरीका", "तरीक़े", "तरह", "प्रकार", "बात", "बातें", "लोग", "लोगों",
    "साल", "सालों", "दिन", "दिनों", "महीना", "महीने", "महीनों", "हफ्ता",
    "हफ्ते", "हफ्तों", "घंटा", "घंटे", "घंटों", "मिनट", "सेकंड", "बार",
    "दफा", "हिस्सा", "हिस्से", "हिस्सों", "कदम", "सवाल", "चीज", "चीजें",
    "वजह", "कारण", "मौका", "मौके", "पैसे", "रुपये", "प्रतिशत", "फीसदी",
    "गुना", "बजे", "किलो", "मीटर", "किमी", "प्रतिशत",
    "वर्ष", "वर्षों", "वर्स", "वर्सों", "बरस", "बरसों", "आदत", "आदतें", "आदतों",
}
PERCENT_WORDS = {"%", "percent", "percentage", "प्रतिशत", "फीसदी", "procent"}

_EDGE = ".,!?;:\"'()[]{}।|-–—…"


def _bare(token: str) -> str:
    return token.strip(_EDGE).lower()


def _strip_dev_digits(text: str) -> str:
    return text.translate(DEV_DIGITS)


def normalize_numbers(text: str) -> str:
    """Rewrite count/number words and Devanagari digits as Arabic digits."""
    if text is None:
        return text
    raw = _strip_dev_digits(str(text))
    if not raw.strip():
        return raw
    tokens = raw.split()
    return " ".join(normalize_token(token, _bare(tokens[i + 1]) if i + 1 < len(tokens) else "")
                    for i, token in enumerate(tokens))


def normalize_token(token: str, nxt_bare: str = "") -> str:
    token = token.translate(DEV_DIGITS)
    bare = _bare(token)
    if bare in NUMBER_WORDS and (bare in ALWAYS_WORDS or nxt_bare in COUNTERS
                                 or nxt_bare in PERCENT_WORDS):
        lead = token[:len(token) - len(token.lstrip(_EDGE))]
        tail = token[len(token.rstrip(_EDGE)):]
        return lead + NUMBER_WORDS[bare] + tail
    return token


def normalize_lines(lines: list) -> list:
    """Copy caption word lines with each displayed word normalised."""
    out = []
    for line in lines:
        words = []
        for i, w in enumerate(line):
            nxt = _bare(str(line[i + 1].get("w", ""))) if i + 1 < len(line) else ""
            words.append(dict(w, w=normalize_token(str(w.get("w", "")), nxt)))
        out.append(words)
    return out


def normalize_card(card: dict) -> dict:
    """Normalise the display text of one graphics card; keep its trace sentence."""
    if not isinstance(card, dict):
        return card
    out = dict(card)
    for key in ("text", "kicker", "label", "value", "raw", "a", "b"):
        if isinstance(out.get(key), str):
            out[key] = normalize_numbers(out[key])
    if isinstance(out.get("steps"), list):
        out["steps"] = [normalize_numbers(str(s)) for s in out["steps"]]
    detail = out.get("detail")
    if isinstance(detail, dict):
        d = dict(detail)
        for key in ("text", "kicker", "label", "a", "b", "value", "raw"):
            if isinstance(d.get(key), str):
                d[key] = normalize_numbers(d[key])
        if isinstance(d.get("steps"), list):
            d["steps"] = [normalize_numbers(str(s)) for s in d["steps"]]
        out["detail"] = d
    return out
