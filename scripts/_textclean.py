"""Hindi/English text cleanup for captions and cards.

The ASR model writes what it hears. Hindi has many near-homophones and the
decoder frequently mixes scripts (परदर्ثन, ब्रष்टचर) or drops a vowel sign
(जनकारी for जानकारी, भष्टाचार for भ्रष्टाचार). This module is the one repair
pass between the decoder and the screen:

1. a project glossary of the words the video is about (terms biasing the decoder
   and repair targets for near misses);
2. a Hindi + English word list (`styles/wordlist/*.txt`) for the dictionary;
3. known wrong spellings (a general confusion table) and short phrase fixes;
4. a near-miss snap to the dictionary/glossary (one letter or one vowel sign off);
5. a drop of tokens that are still not trusted (mixed script, unknown word with
   low confidence) so a caption never prints garbage.

The same module serves asr.py (words.json), caption.py, review.py and the
text-trust gate in check.py.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

WORDLIST_DIR = Path(__file__).resolve().parent.parent / "styles" / "wordlist"
HINDI_WORDS_FILE = WORDLIST_DIR / "hindi_words.txt"
ENGLISH_WORDS_FILE = WORDLIST_DIR / "english_words.txt"

DEV = "\u0900-\u097F"
WORD_EDGE = " \t.,!?;:।॥\"'()[]{}-–—…|/\\"
DEVA_RE = re.compile(rf"[{DEV}]")
LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)
NUM_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?%?$")

# Short words that carry grammar, not meaning. A low decoder probability on one
# of these is normal and it must stay in the sentence.
FUNCTION_WORDS = set("""
मैं मुझे मुझको मुझसे हम हमें हमको हमसे तू तुम तुम्हें आप आपको आपसे आपके आपकी आपका
वह वो उस उसे उसको उससे उसमें उसके उसकी उसका यह ये यही वही उन्हें उनसे उनमें उनके उनकी उनका
इन्हें इनसे इनमें इनके इनकी इनका जो जिस जिसे जिससे जिसमें जिसके जिसकी जिसका जिन जिन्हें जिनके जिनकी
कौन किस किसे किससे किसमें किसके किसकी किसका क्या क्यों क्योंकि कैसे कहाँ कब कितना कितने कितनी
जब तब अब फिर फ़िर या और लेकिन मगर परंतु बल्कि इसलिए इसीलिए जिससे ताकि कि से पर तो भी ही ना न नहीं नही
का की के को में तक साथ बिना लिए दिए पास इसका इसकी इसके इससे इसमें उसका उसकी उसके
अपने अपनी अपना मेरे मेरी मेरा तेरे तेरी तेरा हमारे हमारी हमारा सब सबसे सभी सारे सारी सारा कोई किसी कुछ
हर है हैं हूँ हूं हो होता होती होते था थी थे रह रहा रही रहे कर करता करती करते जा जाता जाती जाते
दे देता देती देते ले लेता लेती लेते बन बनता बनती बनते लग लगता लगती लगते आ आता आती आते
""".split())

# Known decoder mistakes. The left form is never the intended word in context
# (or is a mixed-script / fused token); the right form is the repair. A repair
# may be two words ("भ्रष्ट तंत्र").
FIXES = {
    # mixed script and fused tokens seen from faster-whisper on Hindi speech
    "परदर्\u062bन": "पारदर्शन", "ब्रष்்டचर": "भ्रष्टाचार", "ब्रष्\u0b9fचर": "भ्रष्टाचार",
    "ब्रष्टचर": "भ्रष्टाचार", "क्\u0e22ा": "क्या", "कु\u0686": "कुछ", "दिखान\u0627": "दिखाना",
    "सिर्क": "सिर्फ", "सिर्क्ष": "सिर्फ", "सिर्फ़": "सिर्फ",
    "परदर्सन": "पारदर्शन", "पारदर्शन": "पारदर्शन", "परदर्शन": "पारदर्शन",
    "परदर्षन": "पारदर्शन", "पारदर्शिता": "पारदर्शिता",
    # common spelling and vowel-sign mistakes
    "क्रांटी": "क्रांति", "क्रांती": "क्रांति", "चाहिई": "चाहिए", "चाहिये": "चाहिए",
    "चाहीए": "चाहिए", "जगुरुक्त": "जागरूकता", "जगुरुकता": "जागरूकता",
    "जागरुक्त": "जागरूकता", "जागरुक": "जागरूक",
    "देखिड़": "देखिए", "देखीए": "देखिए", "देखिए": "देखिए",
    "च्यार": "चार", "च्यारों": "चारों", "वर्सों": "वर्षों", "वर्स": "वर्ष",
    "भष्टाचार": "भ्रष्टाचार", "ब्रष्टाचार": "भ्रष्टाचार", "भ्रष्टाचार": "भ्रष्टाचार",
    "बर्ष्ट": "भ्रष्ट", "बृष्ट": "भ्रष्ट", "भरष्ट": "भ्रष्ट", "अच्छार": "आचार",
    "भ्रष्टाचारों": "भ्रष्टाचार", "भ्रष्टतंत्र": "भ्रष्ट तंत्र", "भ्रष्टतंत्रों": "भ्रष्ट तंत्रों",
    "सिफलोकतांत्रिक": "सिर्फ लोकतांत्रिक", "लोकतांत्रिक": "लोकतांत्रिक",
    "द्वेशों": "देशों", "देषों": "देशों", "देशो": "देशों",
    "भारते": "भारत", "विभाँ": "विभाग", "विभागो": "विभागों",
    "जनकारी": "जानकारी", "जानकारी": "जानकारी", "जानकारियां": "जानकारियां",
    "लडाई": "लड़ाई", "लड़ाई": "लड़ाई", "लड़ाइयां": "लड़ाइयां",
    "संमिदान": "संविधान", "सम्विधान": "संविधान", "सविधान": "संविधान",
    "सविंधान": "संविधान", "संविधान": "संविधान",
    "चोका": "चुका", "चुका": "चुका", "हूं": "हूँ", "हूँ": "हूँ",
    "पूंच": "पूछा", "पूछा": "पूछा", "पुच": "पूछा",
    "जगुरुक्तां": "जागरूकता", "जगुरुक्ता": "जागरूकता", "जगुरूकतां": "जागरूकता",
    "जागरुकता": "जागरूकता", "जागरूक्ता": "जागरूकता", "जागरूकतां": "जागरूकता",
    "भर्ष्टाच्यार": "भ्रष्टाचार", "भ्रष्टाच्यार": "भ्रष्टाचार",
    "भ्रषटचर": "भ्रष्टाचार", "भ्रष्टचर": "भ्रष्टाचार",
    "साथियो": "साथियों", "साथियों": "साथियों", "नमस्कार": "नमस्कार",
    "प्यारा": "प्यारा", "जंता": "जनता", "जनता": "जनता",
    "क्योंकी": "क्योंकि", "क्योंकि": "क्योंकि", "सिस्ठम": "सिस्टम", "सिश्डम": "सिस्टम",
    "सिस्डम": "सिस्टम", "सिश्ठम": "सिस्टम", "सिष्टम": "सिस्टम", "सिस्टिम": "सिस्टम",
    "भ्रुषटतंत्र": "भ्रष्ट तंत्र", "पोरे": "पूरे", "जगुरुकता": "जागरूकता",
    "सातियों": "साथियों", "वीभाग": "विभाग", "एख": "एक", "वीडियॉज": "वीडियोज",
    "वीडियोज": "वीडियोज", "वीडियोज़": "वीडियोज", "वीडियो": "वीडियो",
    "कुंछ": "कुछ", "आदत": "आदत", "आदतें": "आदतें", "आदतों": "आदतों",
    "लड़ूंगा": "लड़ूंगा", "लड़ूँगा": "लड़ूंगा", "लड़ेंगे": "लड़ेंगे",
    "दू": "दूँ", "दूँ": "दूँ", "जगह": "जगह",
}

# Short phrase fixes: whole spoken mistakes that are two or more tokens. The
# replacement merges into the first token's slot and keeps its timing.
PHRASE_FIXES = [
    (("मुझे", "से"), ("मुझसे",)),
    (("मुझे", "रे"), ("मुझसे",)),
    (("चुका", "हूँ"), ("चुका", "है")),
    (("चुका", "हूं"), ("चुका", "है")),
    (("चुका", "हूँ।"), ("चुका", "है।")),
    (("भारते", "से"), ("भारत", "में")),
    (("बर्ष्ट", "अच्छार"), ("भ्रष्टाचार",)),
    (("बृष्ट", "अच्छार"), ("भ्रष्टाचार",)),
    (("भ्रष्ट", "अच्छार"), ("भ्रष्टाचार",)),
    (("जवाब", "में", "मेरे"), ("जवाब", "मेरे")),
    (("रास्ता", "में", "देना"), ("रास्ता", "देना")),
    (("मे", "के", "पास"), ("मेरे", "पास")),
    (("मेरे", "के", "पास"), ("मेरे", "पास")),
    (("लड़ने", "में", "लिखें"), ("लड़ने", "में")),
    (("लिखें", "क्योंकि"), ("क्योंकि",)),
    (("ख़दा", "खत्म", "जाती", "है", "नहीं"), ("खुद", "खत्म", "नहीं")),
    (("खुदा", "खत्म", "जाती", "है", "नहीं"), ("खुद", "खत्म", "नहीं")),
    (("ख़दा", "खत्म", "जाती", "है"), ("खुद", "खत्म")),
    (("देशों", "नाम", "आता", "है"), ("देशों", "का", "नाम", "आता", "है")),
    (("अवसर", "साही", "और"), ("अवसर", "और")),
    (("जब", "आ", "खुद"), ("जब", "आप", "खुद")),
    (("जीति", "जा", "सकती"), ("जीती", "जा", "सकती")),
    (("जीति", "जा", "सकता"), ("जीता", "जा", "सकता")),
    (("अ", "ये", "एक"), ("अब", "ये", "एक")),
    (("सिफलोकतांत्रिक",), ("सिर्फ", "लोकतांत्रिक")),
    (("हमें", "कि", "ऐसी"), ("हमें", "ऐसी")),
    (("ताकत", "लड़ी", "जाए"), ("ताकत", "लड़े", "जाए")),
    (("ब्रष்டचर", "के", "खत्म"), ("भ्रष्टाचार", "को", "खत्म")),
    (("भ्रष्टाचार", "के", "खत्म"), ("भ्रष्टाचार", "को", "खत्म")),
    (("भष्टाचार", "के", "खत्म"), ("भ्रष्टाचार", "को", "खत्म")),
    (("इनसे", "लड़ने", "में", "लिखें"), ("इनसे", "लड़ता", "हूँ")),
    (("आ", "खुद", "के", "और"), ("आप", "खुद", "और")),
    (("आदत", "नहीं", "रह", "गया", "है"), ("आदत", "नहीं", "रह", "गई", "है")),
    (("बता", "दू", "कि"), ("बता", "दूँ", "कि")),
    (("सिल्कृत", "तांत्रिक"), ("सिर्फ", "लोकतांत्रिक")),
    (("सिर्कृत", "तांत्रिक"), ("सिर्फ", "लोकतांत्रिक")),
    (("सिल्कृत", "तांत्रिकों"), ("सिर्फ", "लोकतांत्रिक")),
    (("देशों", "काम", "आता", "है"), ("देशों", "का", "नाम", "आता", "है")),
    (("फिर", "में", "लिखें", "नहीं"), ("फिर", "भी", "मैं", "इनसे", "लड़ता", "हूँ")),
    (("फिर", "में", "लिखें",), ("फिर", "भी", "मैं", "इनसे", "लड़ता", "हूँ")),
]


# Terms a Hindi news or social video is usually about. They are offered to the
# decoder, used as repair targets and written to edit/glossary.txt on the first
# run so the project carries its own glossary. Only terms that the transcript
# supports (or that are near a transcript word) are written to the file.
CORE_GLOSSARY = (
    "भ्रष्टाचार", "संविधान", "जनता", "नागरिक", "पारदर्शन", "लोकतंत्र",
    "लोकतांत्रिक", "जागरूकता", "जवाबदेही", "सरकार", "देश", "अधिकार",
    "चुनाव", "सत्य", "सिस्टम", "जनसंख्या", "विकास", "शिक्षा", "स्वास्थ्य",
    "रोजगार", "प्रदर्शन", "आंदोलन",
)


# Tamil/Arabic/Telugu letters the decoder sometimes mixes into Devanagari words.
# Transliterating them back gives the token the right script before repair.
CONFUSABLE_TRANSLIT = {
    "\u0bcd": "\u094d", "\u0b9f": "\u091f", "\u0bb0": "\u0930", "\u0bb7": "\u0937",
    "\u0ba9": "\u0928", "\u0bae": "\u092e", "\u0baf": "\u092f", "\u0bb5": "\u0935",
    "\u0b95": "\u0915", "\u0baa": "\u092a", "\u0b9c": "\u091c", "\u0bb8": "\u0938",
    "\u0bb2": "\u0932", "\u0b9a": "\u091a", "\u0ba4": "\u0924", "\u0ba3": "\u0923",
    "\u062b": "\u0925", "\u0686": "\u091a", "\u0627": "\u093e", "\u06a9": "\u0915",
    "\u06cc": "\u0940", "\u06c1": "\u0939", "\u0646": "\u0928", "\u0645": "\u092e",
    "\u0c4d": "\u094d", "\u0c1f": "\u091f",
}


def transliterate_confusables(text: str) -> str:
    return "".join(CONFUSABLE_TRANSLIT.get(ch, ch) for ch in str(text or ""))


def _strip_punct(token: str) -> str:
    return str(token or "").strip(WORD_EDGE)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def _script(ch: str) -> str:
    o = ord(ch)
    if 0x0900 <= o <= 0x097F:
        return "deva"
    if 0x0600 <= o <= 0x06FF:
        return "arabic"
    if 0x0B80 <= o <= 0x0BFF:
        return "tamil"
    if 0x0C00 <= o <= 0x0C7F:
        return "telugu"
    if ("A" <= ch <= "Z") or ("a" <= ch <= "z"):
        return "latin"
    if ch.isalpha():
        return "foreign"
    return "other"


def is_mixed_script(core: str) -> bool:
    """Devanagari letters mixed with another script's letters (garbled token)."""
    scripts = {_script(ch) for ch in core if LETTER_RE.match(ch) or unicodedata.category(ch).startswith("M")}
    letter_scripts = {s for s in scripts if s in ("deva", "arabic", "tamil", "telugu", "latin", "foreign")}
    return len(letter_scripts) > 1


def has_foreign_script(core: str) -> bool:
    return any(_script(ch) in ("arabic", "tamil", "telugu", "foreign") for ch in core) or is_mixed_script(core)


@lru_cache(maxsize=4)
def _load_words(path: str) -> frozenset:
    p = Path(path)
    if not p.is_file():
        return frozenset()
    out = set()
    for raw in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            out.update(_nfc(w) for w in line.split())
    return frozenset(out)


def hindi_dictionary() -> frozenset:
    return _load_words(str(HINDI_WORDS_FILE))


def english_dictionary() -> frozenset:
    return _load_words(str(ENGLISH_WORDS_FILE))


def dictionary(lang: str = "hi") -> frozenset:
    if str(lang).lower() == "en":
        return english_dictionary()
    return hindi_dictionary() | english_dictionary()


def skeleton(word: str) -> str:
    """Word without vowel signs and nukta: the letters a Hindi misspelling keeps."""
    return "".join(ch for ch in word if not ("\u093e" <= ch <= "\u094d" or ch in ("\u093c", "\u200d", "\u200c")))


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 2:
        return 9
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _lookup_fix(core: str, fixes: dict) -> str | None:
    if core in fixes:
        return fixes[core]
    low = core.lower()
    if low in fixes:
        return fixes[low]
    stripped = core.replace("\u093c", "")
    if stripped in fixes:
        return fixes[stripped]
    return None


def _near(core: str, candidates, max_d: int = 1) -> str | None:
    """Closest dictionary/glossary word one letter or one vowel sign away."""
    if not core or len(core) < 3:
        return None
    bare = skeleton(core)
    first = core[:1]
    best, best_key = None, (99, 99, 99, "")
    for word in candidates:
        if word == core or len(word) < 2 or abs(len(word) - len(core)) > 2:
            continue
        d = edit_distance(core, word)
        if d > max_d:
            # two edits are allowed only for a long word whose consonants are
            # identical (vowel signs only): never for a different word
            if len(core) < 5 or not word.startswith(first) or d > 2:
                continue
            wbare = skeleton(word)
            if wbare != bare:
                continue
        key = (d, len(word), 0, word)
        if key < best_key:
            best, best_key = word, key
    return best


def trusted_vocab(words: list) -> set:
    """Words the speaker's own transcript confirms: said twice, heard clearly."""
    counts: dict = {}
    for w in words or []:
        core = _strip_punct(w.get("w", ""))
        if len(core) < 2 or is_mixed_script(core):
            continue
        if float(w.get("p") or 0) >= 0.85:
            key = core.lower() if core.isascii() else core
            counts[key] = counts.get(key, 0) + 1
    return {w for w, n in counts.items() if n >= 2}


def _replace_core(token: str, new_core: str) -> str:
    s = str(token or "")
    lead = s[: len(s) - len(s.lstrip(WORD_EDGE))]
    trail = s[len(s.rstrip(WORD_EDGE)):]
    return f"{lead}{new_core}{trail}"


def _pure_deva(core: str) -> bool:
    return bool(core) and all((0x0900 <= ord(ch) <= 0x097F) or ch in "\u200d\u200c\u093c" for ch in core)


def _pure_latin(core: str) -> bool:
    return bool(core) and core.isascii() and core.isalpha()


def _is_function(core: str) -> bool:
    return core in FUNCTION_WORDS or core.replace("\u093c", "") in FUNCTION_WORDS


def clean_words(words: list, terms: list | None = None, fixes: dict | None = None,
                lang: str = "hi") -> tuple[list, dict]:
    """Return cleaned words (same shape) and a report of every change.

    The returned list drops tokens that cannot be trusted (mixed script, still
    not in the word list or glossary and not a high-confidence name).
    """
    terms_set = {_strip_punct(_nfc(t)) for t in (terms or []) if _strip_punct(_nfc(t))}
    all_fixes = dict(FIXES)
    if fixes:
        all_fixes.update({_nfc(k): _nfc(v) for k, v in fixes.items()})
    report = {"checked": len(words or []), "fixed": [], "dropped": [], "low_confidence": []}
    src = [dict(w) for w in (words or [])]
    if not src:
        return [], report
    vocab = trusted_vocab(src)
    hi_dict = hindi_dictionary()
    en_dict = english_dictionary()

    # 1. phrase fixes on the token cores (single-word fixes are visible here so
    #    a phrase can match even if ASR wrote a garbled form of one word)
    out = _apply_phrases(src, all_fixes, report)

    # 2. token fixes, script cleanup, near-miss snap, trust decision
    kept = []
    near_pool_cache: dict = {}
    for word in out:
        token = _nfc(str(word.get("w", ""))).lstrip("-–—")
        core = _strip_punct(token)
        if not core:
            continue
        if "*" in token:
            # already masked by the sensitive-word list: leave it alone
            word["w"] = token
            kept.append(word)
            continue
        p = float(word.get("p") or 0)
        if word.pop("_phrase", False):
            word["w"] = token
            if p < 0.60:
                report["low_confidence"].append({"w": core, "p": round(p, 3)})
            kept.append(word)
            continue
        new_core = None
        why = None
        hit = _lookup_fix(core, all_fixes)
        if hit and hit != core:
            new_core, why = hit, "known confusion"
        elif core in terms_set:
            new_core = core
        elif is_mixed_script(core) or any(_script(ch) in ("arabic", "tamil", "telugu", "foreign") for ch in core):
            # a mixed-script token: transliterate the stray letters back to
            # Devanagari, then try the table and a near miss; else drop it
            fixed_script = transliterate_confusables(core)
            hit2 = _lookup_fix(fixed_script, all_fixes)
            if hit2:
                new_core, why = hit2, "mixed script repair"
            else:
                hit3 = _near(fixed_script, terms_set | hi_dict) if _pure_deva(fixed_script) else None
                if hit3 and hit3 != fixed_script:
                    new_core, why = hit3, "near miss (mixed script)"
                else:
                    report["dropped"].append({"word": token, "s": word.get("s"), "p": round(p, 3),
                                              "why": "mixed script token"})
                    continue
        elif NUM_RE.match(core) or not LETTER_RE.search(core):
            kept.append(dict(word, w=token))
            continue
        else:
            known = (core in hi_dict or core in en_dict or core in vocab
                     or core in terms_set or _is_function(core))
            if known:
                # correct a common spelling variant that is not itself in the list
                if core not in hi_dict and core not in en_dict and core not in terms_set and not _is_function(core):
                    cand = _near(core, terms_set | hi_dict)
                    if cand and cand != core:
                        new_core, why = cand, "dictionary near miss"
            else:
                pool = (terms_set | hi_dict) if _pure_deva(core) else en_dict
                key = "deva" if _pure_deva(core) else "latin"
                if key not in near_pool_cache:
                    near_pool_cache[key] = frozenset(pool)
                cand = _near(core, near_pool_cache[key])
                if cand and cand != core:
                    new_core, why = cand, "near miss"
                else:
                    report["dropped"].append({"word": token, "s": word.get("s"), "p": round(p, 3),
                                              "why": "not in the Hindi/English word list or glossary"})
                    continue
        if new_core is not None and new_core != core:
            report["fixed"].append({"from": core, "to": new_core, "why": why or "fix"})
            if " " in new_core:
                # one fused token becomes two words inside the same time slot
                parts = new_core.split()
                tail = token[len(token.rstrip(WORD_EDGE)):]
                s0, e0 = float(word.get("s") or 0), float(word.get("e") or 0)
                step = (e0 - s0) / max(len(parts), 1)
                for k, part in enumerate(parts):
                    piece = dict(word)
                    piece["w"] = part + (tail if k == len(parts) - 1 else "")
                    piece["s"] = round(s0 + k * step, 3)
                    piece["e"] = round(s0 + (k + 1) * step, 3)
                    piece["corrected"] = part
                    if p < 0.60:
                        report["low_confidence"].append({"w": part, "p": round(p, 3)})
                    kept.append(piece)
                continue
            word["w"] = _replace_core(token, new_core)
            word["corrected"] = new_core
        else:
            word["w"] = token
        if p < 0.60:
            report["low_confidence"].append({"w": _strip_punct(word["w"]), "p": round(p, 3)})
        kept.append(word)
    # 3. phrase fixes again, now on the repaired tokens (e.g. a repaired
    #    भ्रष्टाचार followed by "के खत्म" becomes "को खत्म")
    kept = _apply_phrases(kept, all_fixes, report)
    report["untrusted"] = 0
    return kept, report


def _apply_phrases(words: list, all_fixes: dict, report: dict) -> list:
    """Merge spoken mistakes that span several tokens (and single fused tokens")."""
    src = [dict(w) for w in words]
    cores = [_strip_punct(_nfc(w.get("w", ""))) for w in src]
    pre = []
    for c in cores:
        hit = _lookup_fix(c, all_fixes)
        pre.append(hit if hit and " " not in hit else c)
    out = []
    i = 0
    while i < len(src):
        matched = None
        for wrong, right in PHRASE_FIXES:
            n = len(wrong)
            if i + n > len(src) or n == 1:
                continue
            seg_raw = tuple(cores[i:i + n])
            if seg_raw == tuple(wrong) or tuple(pre[i:i + n]) == tuple(wrong):
                matched = (n, right)
                break
        if matched:
            n, right = matched
            first, last = src[i], src[i + n - 1]
            merged = dict(first)
            last_tok = str(last.get("w", ""))
            tail = last_tok[len(last_tok.rstrip(WORD_EDGE)):]
            merged["w"] = " ".join(right) + tail
            merged["s"] = first.get("s")
            merged["e"] = last.get("e")
            merged["p"] = min(float(src[k].get("p") or 0) for k in range(i, i + n))
            merged["low"] = bool(merged["p"] < 0.60)
            merged["fixed"] = " ".join(right)
            merged["_phrase"] = True
            report["fixed"].append({"from": " ".join(cores[i:i + n]), "to": " ".join(right),
                                    "why": "phrase fix"})
            out.append(merged)
            i += n
            continue
        out.append(src[i])
        i += 1
    return out


def sanitize_text(text: str, terms: list | None = None, fixes: dict | None = None) -> str:
    """Fix known wrong words in an already-built display string; drop garbage."""
    terms_set = {_strip_punct(_nfc(t)) for t in (terms or []) if _strip_punct(_nfc(t))}
    all_fixes = dict(FIXES)
    if fixes:
        all_fixes.update({_nfc(k): _nfc(v) for k, v in fixes.items()})
    tokens = [t for t in re.split(r"\s+", str(text or "")) if t]
    if not tokens:
        return ""
    changed = True
    while changed:
        changed = False
        cores = [_strip_punct(_nfc(t)) for t in tokens]
        for i in range(len(tokens)):
            for wrong, right in PHRASE_FIXES:
                n = len(wrong)
                if i + n <= len(tokens) and tuple(cores[i:i + n]) == tuple(wrong):
                    tail = tokens[i + n - 1][len(tokens[i + n - 1].rstrip(WORD_EDGE)):]
                    tokens[i:i + n] = [" ".join(right) + tail]
                    changed = True
                    break
            if changed:
                break
    out = []
    hi_dict = hindi_dictionary()
    en_dict = english_dictionary()
    for token in tokens:
        core = _strip_punct(_nfc(token))
        if not core:
            # a standalone dash or slash (credit lines): keep it
            out.append(_nfc(token))
            continue
        if "*" in token or NUM_RE.match(core) or not LETTER_RE.search(core):
            out.append(_nfc(token))
            continue
        hit = _lookup_fix(core, all_fixes)
        if hit:
            out.append(_replace_core(_nfc(token), hit))
            continue
        if has_foreign_script(core):
            out.append(_replace_core(_nfc(token), ""))
            continue
        if _pure_deva(core) and core not in hi_dict and core not in terms_set and not _is_function(core):
            cand = _near(core, terms_set | hi_dict)
            if cand and cand != core:
                out.append(_replace_core(_nfc(token), cand))
                continue
            if len(core) >= 3:
                # a proper name or a cleaned transcript word: keep it
                out.append(_nfc(token))
                continue
            continue
        if _pure_latin(core) and core.lower() not in en_dict and len(core) < 2:
            continue
        out.append(_nfc(token))
    return re.sub(r"\s+", " ", " ".join(out)).strip()


def rebuild_segments(words: list, gap: float = 0.6, max_s: float = 8.0) -> list:
    """Group cleaned words into segments by speech gaps and short pauses."""
    segs, cur = [], []
    for w in words:
        if cur and float(w["s"]) - float(cur[-1]["e"]) > gap:
            segs.append(cur)
            cur = []
        cur.append(w)
    if cur:
        segs.append(cur)
    pieces = []
    for group in segs:
        chunk = []
        for w in group:
            if chunk:
                pause = float(w["s"]) - float(chunk[-1]["e"])
                span = float(w["e"]) - float(chunk[0]["s"])
                if pause > 0.30 or span > max_s:
                    pieces.append(chunk)
                    chunk = []
            chunk.append(w)
        if chunk:
            pieces.append(chunk)
    return [{"s": round(float(g[0]["s"]), 3), "e": round(float(g[-1]["e"]), 3),
             "text": " ".join(str(w.get("w", "")) for w in g if str(w.get("w", ""))).strip()}
            for g in pieces]


def cleanup_result(result: dict, terms: list | None = None, fixes: dict | None = None,
                   lang: str = "hi") -> dict:
    """Clean a transcript dict in place: words, segments and the report."""
    cleaned, report = clean_words(result.get("words") or [], terms=terms, fixes=fixes, lang=lang)
    result["words"] = cleaned
    result["segments"] = rebuild_segments(cleaned)
    result["text"] = " ".join(s["text"] for s in result["segments"]).strip()
    report["fixed_n"] = len(report["fixed"])
    report["dropped_n"] = len(report["dropped"])
    report["low_confidence_n"] = len(report["low_confidence"])
    return report


def seed_glossary_terms(words: list, limit: int = 24) -> list:
    """Terms the video is about: core topic words seen (or nearly seen) plus the
    speaker's own repeated long words. Written to edit/glossary.txt by asr.py."""
    cores = [_strip_punct(_nfc(w.get("w", ""))) for w in (words or [])]
    joined = set(cores)
    out = []
    for term in CORE_GLOSSARY:
        tbare = skeleton(term)
        seen = any(c == term or (len(c) >= 4 and (edit_distance(c, term) <= 2
                                                  or edit_distance(skeleton(c), tbare) <= 1))
                   for c in joined)
        if seen:
            out.append(term)
    counts: dict = {}
    for w in words or []:
        core = _strip_punct(_nfc(w.get("w", "")))
        if len(core) >= 4 and _pure_deva(core) and core not in FUNCTION_WORDS and not is_mixed_script(core):
            counts[core] = counts.get(core, 0) + 1
    for word, n in sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0])):
        if n >= 2 and word not in out and len(out) < limit:
            out.append(word)
    return out[:limit]


def trust_scan(texts: list, transcript_words: list | None = None, terms: list | None = None) -> dict:
    """Independent check of the words a viewer reads in captions and cards."""
    terms_set = {_strip_punct(_nfc(t)) for t in (terms or []) if _strip_punct(_nfc(t))}
    hi_dict = hindi_dictionary()
    en_dict = english_dictionary()
    prob: dict = {}
    vocab: set = set()
    for w in transcript_words or []:
        core = _strip_punct(_nfc(w.get("w", "")))
        if not core:
            continue
        key = core.lower() if core.isascii() else core
        p = float(w.get("p") or 0)
        prob[key] = min(p, prob.get(key, 1.0)) if key in prob else p
        if p >= 0.85:
            vocab.add(key)
    untrusted, low_conf, tokens_n = [], [], 0
    for text in texts or []:
        for token in re.split(r"\s+", str(text or "")):
            core = _strip_punct(_nfc(token))
            if not core or "*" in token or NUM_RE.match(core) or not LETTER_RE.search(core):
                continue
            tokens_n += 1
            key = core.lower() if core.isascii() else core
            p = prob.get(key)
            if has_foreign_script(core):
                untrusted.append({"word": core, "why": "mixed script"})
                continue
            if _pure_latin(core):
                if core.lower() in en_dict or core in terms_set or key in vocab:
                    if p is not None and p < 0.60:
                        low_conf.append({"word": core, "p": round(p, 3)})
                    continue
                if p is None:
                    # a brand or credit name written by the pipeline, not ASR
                    continue
                untrusted.append({"word": core, "why": "not in the English word list", "p": p})
                continue
            if core in hi_dict or core in terms_set or _is_function(core) or key in vocab:
                if p is not None and p < 0.60:
                    low_conf.append({"word": core, "p": round(p, 3)})
                continue
            untrusted.append({"word": core, "why": "not in the Hindi word list or glossary",
                              "p": None if p is None else round(p, 3)})
    return {"tokens": tokens_n, "untrusted": untrusted, "low_confidence": low_conf,
            "ok": not untrusted}


def glossary_terms_from_dir(edit_path) -> tuple[list, dict]:
    """Read the project glossary (same format as asr.load_glossary)."""
    from pathlib import Path as _P
    terms, fixes = [], {}
    base = _P(edit_path)
    for name in ("glossary.txt", "glossary.json"):
        p = base / name
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        if p.suffix.lower() == ".json":
            import json
            data = json.loads(text or "{}")
            terms = [str(t).strip() for t in (data.get("terms") or []) if str(t).strip()]
            fixes = {str(k).strip(): str(v).strip() for k, v in (data.get("fixes") or {}).items()
                     if str(k).strip() and str(v).strip()}
        else:
            for raw in text.splitlines():
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                split = re.split(r"\s*=>\s*|\s*=\s*|\t", line, maxsplit=1)
                if len(split) == 2 and split[0].strip() and split[1].strip():
                    fixes[split[0].strip()] = split[1].strip()
                else:
                    terms.append(line)
        break
    return terms, fixes
