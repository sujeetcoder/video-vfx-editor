#!/usr/bin/env python3
"""Word-level ASR with a backend picker: faster-whisper -> openai-whisper -> whisper.cpp.

Multilingual models only for Hindi (never .en). Cached by audio hash.

The audio is prepared before it reaches the model (rumble cut, level normalised),
silence is removed by the model's VAD, the decoder uses beam search with
temperature fallback, and a Hindi prompt plus the transcript's own topic words
tells it which vocabulary to expect. A project glossary (`edit/glossary.txt`)
biases the decoder and repairs the words it still gets wrong.

    python scripts/asr.py cut.mp4 --lang hi --json
    python scripts/asr.py cut.mp4 --asr cpp --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan  # noqa: E402
from _contract import InvalidInput, MissingCapability, add_common, log, stage  # noqa: E402
from _paths import (edit_dir, ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json,  # noqa: E402
                    project_root, read_json, record_stage, run_cmd, sha1_file, sha1_text,
                    which, work_dir, write_json)

MODEL_SIZES = ("tiny", "base", "small", "medium", "large-v3")
LANG_MAP = {"hi": "hi", "hinglish": "hi", "en": "en", "auto": None}
PROMPTS = {
    # A Hindi prompt in Hindi script with the punctuation the captions want: the
    # decoder copies this style, so it writes "।" and commas instead of one long
    # run of unpunctuated words.
    "hi": ("यह हिंदी भाषण है। वाक्य पूरे करें, विराम चिह्न लगाएं। संस्कृत मूल के शब्द "
           "सही वर्तनी में लिखें, जैसे भ्रष्टाचार, नागरिक, पारदर्शन, संविधान, जनता।"),
    "hinglish": "Transcribe Hindi speech in Roman Hinglish script, e.g. 'aaj hum baat karenge'.",
    "en": "English transcription, punctuation included.",
}

# Decoder settings. Neither uses streaming or the fast greedy path; `tuned` adds a
# temperature fallback ladder and keeps the best of five. It is the default because
# it won the measured comparison on the Hindi reference clip (edit/asr-bench.json).
PROFILES = {
    "baseline": {"beam_size": 5, "temperature": 0.0, "best_of": 1,
                 "condition_on_previous_text": False},
    "tuned": {"beam_size": 5, "temperature": [0.0, 0.2, 0.4, 0.6, 0.8], "best_of": 5,
              "condition_on_previous_text": False, "no_repeat_ngram_size": 3,
              "repetition_penalty": 1.1},
}
DEFAULT_PROFILE = "tuned"
LOW_CONFIDENCE = 0.60  # below this a word is flagged for the caption review step
HOLE_WORD = 3.0        # a single word this long means the decode lost the audio
HOLE_GAP = 2.5         # no word for this long inside the file means the same
WINDOW_S = 20.0        # long files are decoded in windows of this length
WINDOW_PAD = 1.0       # ...with this much overlap, trimmed at the stitch
SHORT_GAP = 0.8        # a dropped word often leaves a gap shorter than HOLE_GAP
LONG_WORD = 1.0        # a single word this slow usually hides a dropped phrase
HEAL_VERSION = 4       # bump when the healing rules change: the cache then re-decodes
SHORT_PROMPT = "ये हिंदी में बोला गया है, शब्द साफ़ हैं।"
# Pairs the decoder genuinely mixes on this kind of speech: the left form is
# never a real Hindi word in this context, so the repair is safe.
CONFUSIONS = {
    "सिर्क": "सिर्फ", "लाड़ाई": "लड़ाई", "अपसरसाही": "अवसर", "डेषों": "देशों",
    "खिलाप": "खिलाफ", "सिस्थम": "सिस्टम", "सिस्ठम": "सिस्टम", "सिश्डम": "सिस्टम",
    "सिस्डम": "सिस्टम", "सिश्ठम": "सिस्टम", "सिष्टम": "सिस्टम", "सिस्टिम": "सिस्टम",
    "भ्रुषटतंत्र": "भ्रष्ट तंत्र", "पोरे": "पूरे", "जगुरुकता": "जागरूकता",
    "सातियों": "साथियों", "क्योंकी": "क्योंकि", "पारदर्शन": "पारदर्शन",
    "वीभाग": "विभाग", "लोकतांत्रिक": "लोकतांत्रिक", "साथियो": "साथियों",
    "एख": "एक", "वीडियॉज": "वीडियोज", "वीडियوज": "वीडियोज", "कुچ": "कुछ",
    "कुंछ": "कुछ", "दिखानا": "दिखाना", "क्ยา": "क्या", "क्यا": "क्या",
}

# Common Hindi words used by the word-list check: a low-confidence or near-miss
# token is compared with this list plus the speaker's own high-confidence words.
COMMON_HI = set("""
में है हैं हूँ हूं और इस उस को का की के एक यह ये यही वह वो नहीं ना तक रह रहा रही रहे
गया गयी गई गए चुका चुकी चुके वक्त समय बात बातें बातों लोग लोगों बहुत कि से पर तो भी ही
ने आ जा कर करने करता करती करते था थी थे हो होता होती होते क्या क्यों क्योंकि जब तब अब या
मैं मुझे हम हमें आप साथियों साथियो नमस्कार जनता सिस्टम भ्रष्टाचार देश देशों भारत सरकार
पैसा पैसे काम वीडियो वीडियोज फोन मोबाइल स्क्रीन इंटरनेट अलग सिर्फ पूरे पूरा आदत आदतें
सवाल जवाब वजह मतलब जैसे वैसे कुछ सब सबसे कोई किसी कहीं यहाँ वहाँ अंदर बाहर ऊपर नीचे
आगे पीछे दिन रात साल महीने आज कल कभी हमेशा फिर फ़िर बाद पहले साथ बिना लिए दिया दी
दिए लिया ली बन बना बनी बने बनाना देखा देखो देखिए सुना सुनो बोला कहा कहते मिला मिली मिले
चलो चलिए रखा रखी रखे निकल निकला निकली लगता लगती लगते लगा लगी लगे हुआ हुई हुए जाता जाती
जाते सकता सकती सकते सके पड़ा पड़ी पड़े वाला वाली वाले वालों अपने अपनी अपना उनके उनकी उनका
हमारे हमारी हमारा आपके आपकी आपका इसके इसकी इसका उसके उसकी उसका मेरे मेरा तेरे तेरा जो कौन कहाँ कैसे कितना
कितने हर कई थोड़ा थोड़ी ज्यादा कम बड़ा बड़ी बड़े छोटा छोटी नया नई नए पुराना अच्छा अच्छी
बुरा सही गलत सच झूठ पानी खाना घर शहर गांव सड़क स्कूल अस्पताल पुलिस अदालत नेता पार्टी
चुनाव वोट युवा बच्चे बच्चों महिला महिलाओं आदमी औरत लड़का लड़की भाई बहन दोस्त परिवार समाज
मीडिया खबर अखबार टीवी चैनल कैमरा फोटो तस्वीर आवाज़ आवाज हालत स्थिति मुद्दा मुद्दे सच्चाई
जानकारी जागरूकता शिक्षा स्वास्थ्य रोजगार नौकरी व्यापार कंपनी ऑफिस दफ्तर फाइल कागज कागज़
डॉक्यूमेंट कंप्यूटर लैपटॉप सोशल चोरी रिश्वत घूस रिश्वतखोरी
""".split())
DEVA = re.compile(r"[\u0900-\u097F]")


def _core(token: str) -> str:
    return str(token or "").strip(WORD_EDGE)


def is_devanagari_word(token: str) -> bool:
    core = _core(token)
    return bool(core) and all(DEVA.match(ch) or ch in "\u200d\u093c" for ch in core)


def trusted_vocab(result: dict) -> set:
    """Words the transcript itself confirms: pure Hindi, said at least twice, heard clearly."""
    counts = {}
    for word in result.get("words") or []:
        core = _core(word.get("w", ""))
        if len(core) < 2 or not is_devanagari_word(core):
            continue
        if float(word.get("p") or 0) >= 0.85:
            counts[core] = counts.get(core, 0) + 1
    return {w for w, n in counts.items() if n >= 2}


def word_list_hit(token: str, vocab: set) -> tuple:
    """Hindi word-list check: is the token valid, and if not what is the nearest word?"""
    core = _core(token)
    if not core:
        return "ok", None
    if not is_devanagari_word(core):
        return "script", None
    if core in COMMON_HI or core in vocab:
        return "ok", None
    if len(core) == 1:
        return "short", None
    bare = skeleton(core)
    best, best_key = None, (99, 99, 99, "")
    for word in sorted(COMMON_HI | vocab):
        if len(word) < 2 or abs(len(word) - len(core)) > 2:
            continue
        dc, db = edit_distance(core, word), edit_distance(bare, skeleton(word))
        if min(dc, db) > 1:
            continue
        key = (min(dc, db), dc, db, word)
        if key < best_key:
            best, best_key = word, key
    return ("near", best) if best else ("unknown", None)

# Audio preparation: cut the room rumble under 80 Hz, then normalise the speech
# level to the broadcast target. Both are cheap and neither moves a timestamp.
ASR_FILTER = "highpass=f=80,loudnorm=I=-16:TP=-1.5:LRA=11"
VAD_PARAMS = {"threshold": 0.5, "min_silence_duration_ms": 500, "speech_pad_ms": 200}

WORD_EDGE = ".,!?;:।॥\"'()[]{}"


# --------------------------------------------------------------------------
# glossary
# --------------------------------------------------------------------------
def load_glossary(path: Path) -> dict:
    """Project words: names and terms to bias the decoder, and spellings to fix.

    Two file kinds are accepted, and a missing file is normal, not an error:

    * ``glossary.txt`` — one entry per line: ``भ्रष्टाचार`` (a term) or
      ``ब्रष्टचार => भ्रष्टाचार`` (a known wrong spelling of that term).
    * ``glossary.json`` — ``{"terms": [...], "fixes": {...}}``.

    Every term is also a correction target: after ASR a word one or two letters
    away from a term is taken as that term, because that is the error a Hindi
    decoder actually makes (ब्रष्टचार for भ्रष्टाचार).
    """
    terms, fixes = [], {}
    if path and Path(path).is_file():
        text = Path(path).read_text(encoding="utf-8-sig")
        if Path(path).suffix.lower() in (".txt", ".tsv", ".csv"):
            for raw in text.splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                split = re.split(r"\s*=>\s*|\s*=\s*|\t", line, maxsplit=1)
                if len(split) == 2 and split[0].strip() and split[1].strip():
                    # a fix is a repair, not a prompt hint: common words such as
                    # "एक" or "है" in the prompt pull the decoder off the speech
                    fixes[split[0].strip()] = split[1].strip()
                else:
                    terms.append(line)
        elif Path(path).suffix.lower() == ".json":
            data = read_json(path, {})
            terms = [str(t).strip() for t in (data.get("terms") or []) if str(t).strip()]
            fixes = {str(k).strip(): str(v).strip() for k, v in (data.get("fixes") or {}).items()
                     if str(k).strip() and str(v).strip()}
    return {"terms": terms, "fixes": fixes}


def glossary_hash(gloss: dict) -> str:
    return sha1_text(json.dumps(gloss, ensure_ascii=False, sort_keys=True))[:12]


def fix_word(word: str, fixes: dict) -> str:
    """Replace a token's core, keeping its punctuation and spacing."""
    core = str(word)
    lead = core[: len(core) - len(core.lstrip(WORD_EDGE))]
    trail = core[len(core.rstrip(WORD_EDGE)):]
    body = core.strip(WORD_EDGE)
    replacement = fixes.get(body) or fixes.get(body.lower())
    return f"{lead}{replacement}{trail}" if replacement else core


# Two short words the decoder sometimes fuses into one token: 'आ चुका' comes
# back as 'आचुका'. KEEPING the two words apart is what the confusion pass is for.
SPLIT_WORDS = {"आचुका": ["आ", "चुका"], "आचाहता": ["आ", "चाहता"],
               "नहींहै": ["नहीं", "है"], "क्योंकि": ["क्योंकि"]}


def split_fused(result: dict) -> list:
    """Break a fused token into its words, sharing the time span between them."""
    out, changed = [], []
    for word in result.get("words") or []:
        body = str(word.get("w", "")).strip(WORD_EDGE)
        parts = SPLIT_WORDS.get(body)
        if not parts or len(parts) < 2:
            out.append(word)
            continue
        s, e = float(word["s"]), float(word["e"])
        step = (e - s) / len(parts)
        for i, piece in enumerate(parts):
            out.append({**word, "w": piece, "s": round(s + i * step, 3),
                        "e": round(s + (i + 1) * step, 3)})
        changed.append({"from": word.get("w"), "to": " ".join(parts)})
    if changed:
        result["words"] = out
        result["segments"] = rebuild_segments(result["words"])
    return changed


def fix_zero_words(result: dict) -> list:
    """A word must last some time: a zero-length word breaks review rows and burn."""
    fixed = []
    for word in result.get("words") or []:
        s, e = float(word.get("s", 0) or 0), float(word.get("e", 0) or 0)
        if e <= s:
            word["e"] = round(s + 0.05, 3)
            fixed.append(word.get("w"))
    return fixed


def drop_overlaps(result: dict) -> list:
    """Remove duplicate tokens left by the healing pass at the same spoken spot.

    A short-gap decode with a pad on both sides can add a word the main pass
    already placed, or a tail piece of it ('नमस्कार' + 'मस्कार'), at overlapping
    times. Keep one token per spot so captions and the accuracy gate see the
    words once.
    """
    out, dropped = [], []
    for word in result.get("words") or []:
        tok = str(word.get("w", "")).strip(WORD_EDGE)
        if out and tok:
            prev = out[-1]
            ptok = str(prev.get("w", "")).strip(WORD_EDGE)
            s0, e0 = float(word.get("s", 0) or 0), float(word.get("e", 0) or 0)
            ps, pe = float(prev.get("s", 0) or 0), float(prev.get("e", 0) or 0)
            over = min(e0, pe) - max(s0, ps)
            dur = e0 - s0
            if over > 0 and (tok == ptok or (dur > 0 and over / dur >= 0.8 and s0 >= ps - 0.01)):
                dropped.append({"word": word.get("w"), "kept": prev.get("w"), "s": round(s0, 2)})
                continue
        out.append(word)
    if dropped:
        result["words"] = out
        result["segments"] = rebuild_segments(out)
    return dropped


def apply_fixes(result: dict, fixes: dict) -> dict:
    """Apply the glossary to words and segment text without moving timings."""
    for word in result.get("words") or []:
        word["w"] = fix_word(word.get("w", ""), fixes)
    split_fused(result)
    if not fixes:
        return result
    for seg in result.get("segments") or []:
        text = seg.get("text") or ""
        for wrong, right in sorted(fixes.items(), key=lambda kv: -len(kv[0])):
            text = re.sub(rf"(?<![\u0900-\u097F\w]){re.escape(wrong)}(?![\u0900-\u097F\w])", right, text)
        seg["text"] = text
    return result


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance; short strings only, so the simple matrix is enough."""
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


def skeleton(word: str) -> str:
    """A word without its vowel marks: the letters a Hindi misspelling keeps.

    सिषटम and सिस्टम differ by one letter and one vowel sign; without the signs
    they are one edit apart, which is the error we are matching.
    """
    return "".join(ch for ch in word if not ("\u093e" <= ch <= "\u094d" or ch == "\u200d"))


def correct_terms(result: dict, terms: list) -> tuple[dict, list]:
    """Snap near-miss words to a glossary term.

    A decoder writes ब्रष्टचार for भ्रष्टचार and सिषटम for सिस्टम: one letter wrong,
    same word. The comparison ignores vowel signs and allows one different letter,
    so a different word next to a term is left alone.
    """
    targets = {}
    for term in terms:
        core = term.strip(WORD_EDGE)
        if len(core) >= 3:
            targets[core] = skeleton(core)
    if not targets:
        return result, []

    def snap(core: str) -> str | None:
        if not core or core in targets:
            return None
        bare = skeleton(core)
        best, best_d = None, 99
        for term, term_bare in targets.items():
            if abs(len(bare) - len(term_bare)) > 1:
                continue
            d = min(edit_distance(core, term), edit_distance(bare, term_bare))
            if d <= 1 and d < best_d:
                best, best_d = term, d
        return best

    changed = []
    for word in result.get("words") or []:
        token = word.get("w", "")
        core = token.strip(WORD_EDGE)
        hit = snap(core)
        if hit:
            word["w"] = f"{token[:len(token) - len(token.lstrip(WORD_EDGE))]}{hit}" \
                        f"{token[len(token.rstrip(WORD_EDGE)):]}"
            word["corrected"] = hit
            changed.append({"from": core, "to": hit})
    for seg in result.get("segments") or []:
        text = seg.get("text") or ""
        for token in re.findall(r"[\u0900-\u097F][\u0900-\u097F\u200d-]{2,}", text):
            hit = snap(token)
            if hit:
                text = re.sub(rf"(?<![\u0900-\u097F]){re.escape(token)}(?![\u0900-\u097F])", hit, text)
        seg["text"] = text
    return result, changed


# --------------------------------------------------------------------------
# audio preparation
# --------------------------------------------------------------------------
def speech_ratio(path: Path) -> float:
    """Share of the clip the VAD would keep, from ffmpeg's silence detector."""
    try:
        _, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-i", str(path),
                          "-af", "silencedetect=noise=-35dB:d=0.4", "-f", "null", "-"],
                         timeout=1800)
        total = float((ffprobe_json(path).get("format") or {}).get("duration") or 0)
    except Exception:  # noqa: BLE001 - a measurement must not fail the transcript
        return 0.0
    silences = sum(float(m) for m in re.findall(r"silence_duration: ([0-9.]+)", out or ""))
    if total <= 0:
        return 0.0
    return round(max(0.0, min(1.0, 1.0 - silences / total)), 3)


def extract_audio(path: Path, work: Path, dry_run: bool = False) -> Path:
    # the file name carries the filter: changing the preparation re-extracts the
    # audio instead of silently reusing the old, unfiltered wav
    wav = work / f"asr-{sha1_text(ASR_FILTER)[:6]}.wav"
    # stale wav: a re-render (a transition, a new cut) must be re-extracted,
    # otherwise the transcript belongs to the previous timeline
    fresh = (wav.is_file() and wav.stat().st_size > 1000
             and path.is_file() and wav.stat().st_mtime >= path.stat().st_mtime)
    if fresh:
        return wav
    run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
             "-vn", "-ac", "1", "-ar", "16000", "-af", ASR_FILTER,
             "-c:a", "pcm_s16le", str(wav)],
            dry_run=dry_run, timeout=3600, check=not dry_run)
    return wav


def pick_backend(requested: str, caps: dict) -> str:
    backends = caps.get("whisper_backends", {})
    if requested != "auto":
        key = {"faster": "faster", "openai": "openai", "cpp": "cpp"}[requested]
        if not backends.get(key):
            raise MissingCapability(
                f"ASR backend '{requested}' is not installed",
                fix={"faster": "python -m pip install --user faster-whisper",
                     "openai": "python -m pip install --user openai-whisper",
                     "cpp": "build whisper.cpp and put whisper-cli on PATH"}[key],
                doc="references/troubleshooting.md#asr",
            )
        return key
    for key in ("faster", "openai", "cpp"):
        if backends.get(key):
            return key
    raise MissingCapability(
        "no speech recogniser installed",
        fix="python -m pip install --user faster-whisper  (CPU int8 works; CUDA uses float16)",
        doc="references/troubleshooting.md#asr",
    )


def _pyav_compat() -> None:
    """PyAV 19 dropped av.open(metadata_errors=...); faster-whisper 1.2.x still sends it."""
    try:
        import av
    except ImportError:
        return
    if int(str(av.__version__).split(".")[0]) < 19:
        return
    original = av.open

    def open_compat(*args, **kwargs):
        kwargs.pop("metadata_errors", None)
        return original(*args, **kwargs)

    av.open = open_compat


def heal_low_confidence(result: dict, wav: Path, lang: str, size: str, plan: dict,
                        prompt: str, profile: str, work: Path, total: float,
                        max_words: int = 24) -> list:
    """Second pass for low-confidence, wrong-script or near-miss words.

    Each suspect word gets a short re-decode of its own span, primed with the
    words around it and the Hindi prompt. A replacement is kept only when the
    new word is clean Hindi script and its confidence is at least as high.
    """
    words = result.get("words") or []
    vocab = trusted_vocab(result)
    suspects = []
    for i, word in enumerate(words):
        token = word.get("w", "")
        core = _core(token)
        if not core:
            continue
        p = float(word.get("p") or 0)
        state, near = word_list_hit(token, vocab)
        if state == "script":
            suspects.append(i)                      # mixed script: always wrong
        elif p < LOW_CONFIDENCE and state != "ok":
            suspects.append(i)                      # unsure and not a clean Hindi word
        elif state == "near" and p < 0.85 and near in vocab:
            suspects.append(i)                      # near-miss of a word this speaker uses
        elif state == "short":
            suspects.append(i)                      # stray single letter (अ, न)
    healed = []
    model = None
    for i in suspects[:max_words]:
        words = result.get("words") or []
        if i >= len(words):
            break
        word = words[i]
        old_core = _core(word.get("w", ""))
        state, _near = word_list_hit(word.get("w", ""), vocab)
        # a stray single letter is repaired together with the word after it
        span = words[i:i + 2] if state == "short" and i + 1 < len(words) else [word]
        s, e = float(span[0].get("s") or 0), float(span[-1].get("e") or 0)
        if e <= s or e - s > 3.0:
            continue
        a, b = max(0.0, s - 1.4), min(total, e + 1.4)
        if b - a < 0.4:
            continue
        before = [w.get("w", "") for w in words[max(0, i - 6):i]]
        after = [w.get("w", "") for w in words[i + len(span):i + len(span) + 4]]
        context = " ".join(before + ["..."] + after).strip()
        ctx_prompt = " ".join(p for p in (prompt, context) if p)
        try:
            if model is None:
                model = load_model(size, plan)   # load once for all suspect words
            fresh = decode_span(wav, a, b, lang, size, plan, ctx_prompt, profile, work, model=model)
        except Exception as exc:  # noqa: BLE001 - a clip decode must not fail the transcript
            log(f"low-confidence re-decode skipped at {s:.2f}s: {exc}")
            continue
        inside = [w for w in fresh.get("words") or []
                  if s - 0.25 <= (float(w.get("s") or 0) + float(w.get("e") or 0)) / 2.0 + a <= e + 0.25]
        if len(inside) != len(span):
            continue
        new_cores = [_core(w.get("w", "")) for w in inside]
        old_cores = [_core(w.get("w", "")) for w in span]
        if not all(c and is_devanagari_word(c) for c in new_cores) or new_cores == old_cores:
            continue
        # take the new words only when the Hindi word-list check accepts ALL of them
        if any(word_list_hit(c, vocab)[0] != "ok" for c in new_cores):
            continue
        old_p = float(word.get("p") or 0)
        new_p = float(inside[0].get("p") or 0)
        if new_p < old_p - 0.03 and old_p >= LOW_CONFIDENCE and state != "script":
            continue
        for target, fresh_w in zip(span, inside):
            target["w"] = fresh_w.get("w", _core(fresh_w.get("w", "")))
            target["s"] = float(fresh_w.get("s") or 0) + a
            target["e"] = float(fresh_w.get("e") or 0) + a
            target["p"] = float(fresh_w.get("p") or 0)
            target["low"] = target["p"] < LOW_CONFIDENCE
        healed.append({"at": round(s, 2), "from": " ".join(old_cores), "to": " ".join(new_cores),
                       "p_from": old_p, "p_to": new_p, "why": "low-confidence second pass"})
    if healed:
        try:
            result["segments"] = rebuild_segments(result["words"])
        except Exception:  # noqa: BLE001 - keep words even if text join fails
            pass
    return healed


def snap_to_word_list(result: dict) -> tuple:
    """Snap a near-miss token to the Hindi word list or the speaker's own vocabulary."""
    vocab = trusted_vocab(result)
    changed = []
    for word in result.get("words") or []:
        token = word.get("w", "")
        core = _core(token)
        state, hit = word_list_hit(token, vocab)
        # only a near-miss of a word this speaker clearly says (twice, p >= 0.85)
        # and only when the decoder itself was unsure of the token
        if state != "near" or not hit or hit == core or hit not in vocab:
            continue
        if float(word.get("p") or 0) >= 0.85:
            continue
        lead = token[:len(token) - len(token.lstrip(WORD_EDGE))]
        tail = token[len(token.rstrip(WORD_EDGE)):]
        word["w"] = f"{lead}{hit}{tail}"
        word["corrected"] = hit
        word["low"] = float(word.get("p") or 0) < LOW_CONFIDENCE
        changed.append({"from": core, "to": hit, "why": "Hindi word list"})
    if changed:
        for seg in result.get("segments") or []:
            text = seg.get("text") or ""
            for item in changed:
                text = re.sub(rf"(?<![\u0900-\u097F]){re.escape(item['from'])}(?![\u0900-\u097F])",
                              item["to"], text)
            seg["text"] = text
    return result, changed


def topic_prompt(result: dict, limit: int = 12) -> str:
    """The longest words this speaker actually uses: the decoder's missing context.

    A first pass tells us the subject. Feeding the most frequent long words back in
    the prompt makes the second pass expect them, which is what fixes names and
    Sanskrit-derived words. No model, no network, no guessing.
    """
    freq = {}
    for seg in result.get("segments") or []:
        for word in re.findall(r"[\u0900-\u097F][\u0900-\u097F\u200d-]{3,}", seg.get("text") or ""):
            freq[word] = freq.get(word, 0) + 1
    ranked = sorted(freq, key=lambda w: (-freq[w], -len(w), w))[:limit]
    return " ".join(ranked)


from _guard import heavy_step  # noqa: E402 - local helper


@heavy_step("whisper")
def load_model(size: str, plan: dict):
    _pyav_compat()
    try:
        from faster_whisper import WhisperModel
        return WhisperModel(size, device=plan["whisper"]["device"],
                            compute_type=plan["whisper"]["compute_type"])
    except MissingCapability:
        raise
    except Exception as exc:  # noqa: BLE001 - offline or a missing model file
        raise MissingCapability(
            f"speech model '{size}' is not available (missing on disk or cannot download): {str(exc)[:160]}",
            fix="connect once so the model downloads, or run: python install/ensure.py --install --models "
                "(VFE_MODEL_DIR can point at a local model folder)",
            doc="references/troubleshooting.md#asr",
        )


def decode(model, path: Path, lang: str, prompt: str, settings: dict,
           use_prompts: bool = True) -> dict:
    """One decode call, serialised with the other heavy tools."""
    return _decode_work(model, path, lang, prompt, settings, use_prompts)


@heavy_step("whisper")
def _decode_work(model, path: Path, lang: str, prompt: str, settings: dict,
                 use_prompts: bool = True) -> dict:
    """One decode call: segments and words of one audio file.

    ``use_prompts`` is off for the hole repair: a prompt on a stretch the decoder
    is unsure about comes back as an echo of the prompt itself, which is worse
    than the missing words it replaces.
    """
    segments, info = model.transcribe(
        str(path),
        language=LANG_MAP.get(lang),
        word_timestamps=True,
        vad_filter=True,
        vad_parameters=VAD_PARAMS,
        initial_prompt=" ".join(p for p in (PROMPTS.get(lang), prompt) if p) if use_prompts else None,
        **settings,
    )
    words, segs = [], []
    for seg in segments:
        segs.append({"s": round(seg.start, 3), "e": round(seg.end, 3), "text": seg.text.strip()})
        for w in seg.words or []:
            p = round(float(getattr(w, "probability", 0.0) or 0.0), 3)
            words.append({"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3),
                          "p": p, "low": p < LOW_CONFIDENCE})
    return {"language": getattr(info, "language", lang), "words": words, "segments": segs}


def run_faster(wav: Path, lang: str, size: str, plan: dict, prompt: str = "",
               profile: str = DEFAULT_PROFILE) -> dict:
    model = load_model(size, plan)
    settings = PROFILES.get(profile, PROFILES[DEFAULT_PROFILE])
    return decode(model, wav, lang, prompt, settings)


def wav_seconds(wav: Path) -> float:
    import wave

    with wave.open(str(wav)) as f:
        return float(f.getnframes()) / float(f.getframerate() or 16000)


def run_faster_windows(wav: Path, lang: str, size: str, plan: dict, prompt: str = "",
                       profile: str = DEFAULT_PROFILE, work: Path | None = None,
                       window: float = 0.0, pad: float = 0.0) -> dict:
    """Decode a long file in overlapping windows and stitch the words by time.

    One whole-file decode silently dropped 20 s and 15 s on the test clip, while
    the same seconds decoded as their own clip came back complete. Windows keep
    the decoder honest, and the asr_no_holes gate then has something to hold.
    """
    window = float(window or WINDOW_S)
    pad = float(pad or WINDOW_PAD)
    total = wav_seconds(wav)
    settings = PROFILES.get(profile, PROFILES[DEFAULT_PROFILE])
    model = load_model(size, plan)
    out_dir = Path(work) if work else wav.parent
    words, segs, start = [], [], 0.0
    while start < total - 0.05:
        end = min(total, start + window)
        clip = out_dir / f"win-{int(start * 1000)}.wav"
        run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{start:.3f}",
                 "-t", f"{end - start:.3f}", "-i", str(wav), "-ac", "1",
                 "-c:a", "pcm_s16le", str(clip)], timeout=600, check=True)
        part = decode(model, clip, lang, prompt, settings)
        for w in part["words"]:
            s = float(w["s"]) + start
            if start > 0 and s < start + pad / 2:
                continue  # already covered by the previous window
            words.append({**w, "s": round(s, 3), "e": round(float(w["e"]) + start, 3)})
        for seg in part["segments"]:
            segs.append({"s": round(float(seg["s"]) + start, 3),
                         "e": round(float(seg["e"]) + start, 3), "text": seg["text"]})
        clip.unlink(missing_ok=True)
        if end >= total - 1e-6:
            break
        start = end - pad
    words.sort(key=lambda w: w["s"])
    return {"language": LANG_MAP.get(lang) or lang, "words": words, "segments": segs}


def coverage(result: dict) -> dict:
    """How much speech the transcript accounts for, and how many holes it has.

    A hole is a word that claims more than HOLE_WORD seconds (the decoder lost
    the audio under it) or a gap of more than HOLE_GAP between two words. This
    is the measurement that caught the topic pass dropping 20 s of speech while
    returning a plausible-looking prompt echo.
    """
    words = result.get("words") or []
    covered, holes, prev = 0.0, 0, 0.0
    for w in words:
        s, e = float(w.get("s", 0.0)), float(w.get("e", 0.0))
        if e - s > HOLE_WORD:
            holes += 1
        else:
            covered += max(0.0, e - s)
        if s - prev > HOLE_GAP:
            holes += 1
        prev = max(prev, e)
    return {"covered": round(covered, 2), "holes": holes, "words": len(words)}


def better(first: dict, second: dict) -> tuple:
    """Pick the transcript with fewer holes, then more covered speech."""
    a, b = coverage(first), coverage(second)
    if b["holes"] < a["holes"] or (b["holes"] == a["holes"] and b["covered"] > a["covered"] + 0.5):
        return second, "topic", b
    return first, "first", a


def rebuild_segments(words: list, gap: float = 0.6, max_s: float = 8.0) -> list:
    """Group words into segments by speech gaps, so text and prompts stay in step.

    A speaker who never pauses would otherwise become one 70 s 'sentence', which
    hides every topic change from the b-roll and card stages. Long runs are cut at
    a short pause, or at ``max_s`` when there is none.
    """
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
             "text": " ".join(g[0]["w"] if i == 0 else " " + str(w["w"]) for i, w in enumerate(g)).strip()}
            for g in pieces]


def holes_in(words: list, total: float) -> list:
    """Spans of audio the transcript did not cover: long words and long gaps."""
    spans, prev = [], 0.0
    for w in words:
        s, e = float(w["s"]), float(w["e"])
        if e - s > HOLE_WORD:
            spans.append([s, e])
        elif s - prev > HOLE_GAP:
            spans.append([prev, s])
        prev = max(prev, e)
    if total and total - prev > HOLE_GAP:
        spans.append([prev, total])
    return spans


def speech_in(wav: Path, a: float, b: float) -> bool:
    """True when a span carries speech energy, so a short gap is worth decoding."""
    if b - a <= 0.05:
        return False
    rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-ss", f"{a:.3f}",
                       "-t", f"{b - a:.3f}", "-i", str(wav), "-af", "volumedetect",
                       "-f", "null", "-"], timeout=180)
    found = re.search(r"mean_volume: (-?[\d.]+) dB", out or "")
    return bool(found) and float(found.group(1)) > -42.0


def short_gaps(words: list, total: float, gap: float = SHORT_GAP,
               longest: float = HOLE_GAP) -> list:
    """Gaps too short for holes_in but long enough to hide a word or three."""
    spans, prev = [], 0.0
    for w in words:
        s = float(w["s"])
        if gap <= s - prev < longest:
            spans.append([prev, s])
        prev = max(prev, float(w["e"]))
    return spans


def splice_words(result: dict, wav: Path, a: float, b: float, part: dict) -> int:
    """Put a freshly decoded span back into the transcript, in time order."""
    fresh = [{**w, "s": round(float(w["s"]) + a, 3), "e": round(float(w["e"]) + a, 3)}
             for w in part.get("words") or []]
    if not fresh:
        return 0
    keep = [w for w in result["words"]
            if not (float(w["s"]) >= a - 0.3 and float(w["e"]) <= b + 0.3)]
    result["words"] = sorted(keep + fresh, key=lambda w: float(w["s"]))
    return len(fresh)


def decode_span(wav: Path, a: float, b: float, lang: str, size: str, plan: dict,
                prompt: str, profile: str, work: Path, model=None) -> dict:
    """Decode one short span, primed with the vocabulary the speaker actually uses."""
    from _paths import run_cmd as _run_cmd  # keep the helper list in one place
    clip = Path(work) / f"span-{int(a * 1000)}.wav"
    _run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{a:.3f}",
              "-t", f"{b - a:.3f}", "-i", str(wav), "-ac", "1", "-c:a", "pcm_s16le",
              str(clip)], timeout=600, check=True)
    model = model or load_model(size, plan)
    settings = PROFILES.get(profile, PROFILES[DEFAULT_PROFILE])
    try:
        return decode(model, clip, lang, prompt, settings)
    finally:
        clip.unlink(missing_ok=True)


def heal_small_gaps(result: dict, wav: Path, lang: str, size: str, plan: dict,
                    prompt: str, profile: str, work: Path, total: float) -> list:
    """Recover words in short gaps and at the very start of the file.

    holes_in only looks at gaps of 2.5 s or more, so a dropped greeting between two
    words is invisible to it. Each candidate gap is energy-checked first, then
    decoded on its own with a short Hindi prompt and the speaker's own words.
    """
    healed = []
    spans = short_gaps(result["words"], total)
    first = float(result["words"][0]["s"]) if result.get("words") else 0.0
    if first > 0.5:
        spans.insert(0, [0.0, min(first, 4.0)])
    for a, b in spans:
        if b - a < 0.25 or not speech_in(wav, a, b):
            continue
        part = decode_span(wav, max(0.0, a - 0.15), min(total, b + 0.15), lang, size, plan,
                           " ".join(p for p in (SHORT_PROMPT, prompt) if p), profile, work)
        added = splice_words(result, wav, max(0.0, a - 0.15), min(total, b + 0.15), part)
        if added:
            healed.append({"s": round(a, 2), "e": round(b, 2), "words": added})
            log(f"recovered {added} words at {a:.2f}-{b:.2f}s (short gap)")
    if healed:
        result["segments"] = rebuild_segments(result["words"])
    return healed


def heal_long_words(result: dict, wav: Path, lang: str, size: str, plan: dict,
                    prompt: str, profile: str, work: Path, total: float,
                    longest: float = LONG_WORD) -> list:
    """Re-decode a word that took far too long to say: it usually hides a lost phrase.

    The speaker says 'वक्त आ चुका नमस्कार साथियों', and one pass hears a single
    1.4 s 'चाहता'. The span is small enough to decode on its own with the
    vocabulary prompt, and it comes back as the words that were actually said.
    """
    healed = []
    suspects = [w for w in result.get("words") or []
                if float(w["e"]) - float(w["s"]) >= longest]
    for word in suspects:
        s, e = float(word["s"]), float(word["e"])
        # A word alone is too little context: decode a few seconds around it and
        # keep only what lands inside the slow word's own time range.
        a, b = max(0.0, s - 2.5), min(total, e + 2.5)
        if b - a < 0.8:
            continue
        part = decode_span(wav, a, b, lang, size, plan,
                           " ".join(p for p in (SHORT_PROMPT, prompt) if p), profile, work)
        fresh = [{**w, "s": round(float(w["s"]) + a, 3), "e": round(float(w["e"]) + a, 3)}
                 for w in part.get("words") or []]
        inside = [w for w in fresh if s - 0.30 <= (w["s"] + w["e"]) / 2 <= e + 0.30]
        if len(inside) <= 1:
            continue
        keep = [w for w in result["words"]
                if not (abs(float(w["s"]) - s) < 1e-6 and abs(float(w["e"]) - e) < 1e-6)]
        result["words"] = sorted(keep + inside, key=lambda w: float(w["s"]))
        healed.append({"s": round(s, 2), "e": round(e, 2), "words": len(inside),
                       "was": word.get("w")})
        log(f"split a {e - s:.2f}s word '{word.get('w')}' into {len(inside)} words at {s:.2f}s")
    if healed:
        result["segments"] = rebuild_segments(result["words"])
    return healed


def heal_holes(result: dict, wav: Path, lang: str, size: str, plan: dict, prompt: str,
               profile: str, work: Path, total: float, rounds: int = 2) -> list:
    """Decode each hole on its own and splice the missing words back in.

    A long file can lose a stretch of speech in one pass; the same stretch as a
    small clip comes back complete, so each hole gets its own decode. Returns the
    spans that were healed.
    """
    healed = []
    for _ in range(rounds):
        spans = holes_in(result["words"], total)
        if not spans:
            break
        model = load_model(size, plan)
        settings = PROFILES.get(profile, PROFILES[DEFAULT_PROFILE])
        for a, b in spans:
            a, b = max(0.0, a - 0.25), min(total, b + 0.25)
            if b - a < 0.6:
                continue
            clip = Path(work) / f"heal-{int(a * 1000)}.wav"
            run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{a:.3f}",
                     "-t", f"{b - a:.3f}", "-i", str(wav), "-ac", "1", "-c:a", "pcm_s16le",
                     str(clip)], timeout=600, check=True)
            part = decode(model, clip, lang, "", settings, use_prompts=False)
            clip.unlink(missing_ok=True)
            fresh = [{**w, "s": round(float(w["s"]) + a, 3), "e": round(float(w["e"]) + a, 3)}
                     for w in part["words"]]
            if not fresh:
                continue
            keep = [w for w in result["words"]
                    if not (float(w["s"]) >= a - 0.3 and float(w["e"]) <= b + 0.3)]
            result["words"] = sorted(keep + fresh, key=lambda w: w["s"])
            healed.append({"s": round(a, 2), "e": round(b, 2), "words": len(fresh)})
            log(f"healed {a:.1f}-{b:.1f}s with {len(fresh)} words")
    if healed:
        result["segments"] = rebuild_segments(result["words"])
    return healed


def run_openai(wav: Path, lang: str, size: str, work: Path) -> dict:
    cli = which("whisper") or "whisper"
    model = "small" if size == "small" else size
    cmd = [cli, str(wav), "--model", model, "--output_format", "json",
           "--output_dir", str(work), "--word_timestamps", "True", "--temperature", "0",
           "--beam_size", "5", "--fp16", "False"]
    if LANG_MAP.get(lang):
        cmd += ["--language", LANG_MAP[lang]]
    rc, out = run_cmd(cmd, timeout=14400)
    if rc != 0:
        raise InvalidInput(f"openai-whisper failed: {out[-500:]}", fix="try --asr faster")
    js = work / f"{wav.stem}.json"
    payload = read_json(js, {})
    words, segs = [], []
    for seg in payload.get("segments", []):
        segs.append({"s": seg.get("start"), "e": seg.get("end"), "text": (seg.get("text") or "").strip()})
        for w in seg.get("words", []) or []:
            words.append({"w": w.get("word", "").strip(), "s": w.get("start"), "e": w.get("end"),
                          "p": 0.0, "low": False})
    return {"language": payload.get("language", lang), "words": words, "segments": segs}


def run_cpp(wav: Path, lang: str, size: str) -> dict:
    cli = which("whisper-cli") or which("main")
    model = os.environ.get("VFE_WHISPER_CPP_MODEL")
    if not model:
        raise MissingCapability(
            "whisper.cpp model not configured",
            fix="export VFE_WHISPER_CPP_MODEL=/path/ggml-small.bin (multilingual, not .en)",
            doc="references/troubleshooting.md#asr",
        )
    prefix = str(wav.with_suffix(""))
    cmd = [cli, "-m", model, "-f", str(wav), "-oj", "-ml", "1", "-of", prefix, "-t", "4"]
    if LANG_MAP.get(lang):
        cmd += ["-l", LANG_MAP[lang]]
    rc, out = run_cmd(cmd, timeout=14400)
    if rc != 0:
        raise InvalidInput(f"whisper.cpp failed: {out[-400:]}", fix="check VFE_WHISPER_CPP_MODEL")
    payload = read_json(Path(prefix + ".json"), {})
    words = []
    for item in payload.get("transcription", []):
        offs = item.get("offsets", {})
        words.append({"w": (item.get("text") or "").strip(),
                      "s": offs.get("from", 0) / 1000.0, "e": offs.get("to", 0) / 1000.0,
                      "p": 0.0, "low": False})
    return {"language": lang, "words": words, "segments": []}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Word-level transcription")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--lang", default="hi", choices=["hi", "hinglish", "en", "auto"])
    parser.add_argument("--asr", default="auto", choices=["auto", "faster", "openai", "cpp"])
    # large-v3 is the best Hindi-capable model that runs on CPU int8; `--model medium`
    # is the fast opt-in and was the old default.
    parser.add_argument("--model", default=os.environ.get("VFE_WHISPER_MODEL", "large-v3"),
                        choices=MODEL_SIZES)
    parser.add_argument("--profile", default=DEFAULT_PROFILE, choices=sorted(PROFILES),
                        help="decoder settings; both use beam search, never streaming")
    parser.add_argument("--glossary", default=None,
                        help="edit/glossary.txt (one term or 'wrong => right' per line)")
    parser.add_argument("--topic-pass", dest="topic_pass", action="store_true", default=True,
                        help="second pass with the transcript's own topic words in the prompt")
    parser.add_argument("--no-topic-pass", dest="topic_pass", action="store_false")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    plan = device_plan(args.device, caps)

    with stage("asr", args) as run:
        run.device = plan["resolved"]
        path = expand_inputs([args.input])[0]
        work = work_dir(root, f"p-{path.stem}")
        out_path = work / "words.json"
        wav = work / f"asr-{sha1_text(ASR_FILTER)[:6]}.wav"
        gloss_path = Path(args.glossary) if args.glossary else None
        if gloss_path is None:
            for name in ("glossary.txt", "glossary.json"):
                if (edit_dir(root) / name).is_file():
                    gloss_path = edit_dir(root) / name
                    break
        glossary = load_glossary(gloss_path)
        gloss_hash = glossary_hash(glossary)
        # an auto-seeded glossary is a repair list, not a prompt hint: offering
        # 16 topic words in initial_prompt changed a good decode into a worse one
        auto_gloss = False
        if gloss_path is not None and Path(gloss_path).is_file():
            try:
                auto_gloss = "auto-seeded" in Path(gloss_path).read_text(encoding="utf-8")[:400]
            except OSError:
                auto_gloss = False
        if not args.dry_run:
            wav = extract_audio(path, work, dry_run=False)
        digest = sha1_file(wav)[:12] if wav.is_file() else "dry"
        if out_path.is_file() and not args.force and not args.dry_run:
            cached = read_json(out_path, {})
            # model, profile and glossary are part of the key: any of them changing
            # must re-transcribe, or the captions keep the old mistakes
            if (cached.get("audio_hash") == digest and cached.get("lang") == args.lang
                    and cached.get("model") == args.model
                    and cached.get("profile", DEFAULT_PROFILE) == args.profile
                    and cached.get("glossary") == gloss_hash
                    and cached.get("heal_version") == HEAL_VERSION):
                log("using cached transcript")
                if fix_zero_words(cached):
                    write_json(out_path, cached)
                record_stage(root, state, "asr", out_path,
                             words=len(cached.get("words") or []), backend=cached.get("backend", "cache"))
                run.ok(output=str(out_path), artifacts=[str(out_path)],
                       next_cmd="python scripts/caption.py <cut.mp4>")
                return 0

        if args.dry_run:
            run.ok(output=str(out_path), artifacts=[], next_cmd="python scripts/caption.py <cut.mp4>")
            return 0

        backend = pick_backend(args.asr, caps)
        log(f"asr backend={backend} model={args.model} profile={args.profile} "
            f"device={plan['whisper']['device']}")
        prompt = "" if auto_gloss else " ".join(glossary["terms"])
        try:
            if backend == "faster":
                long_file = wav_seconds(wav) > WINDOW_S * 1.5
                if long_file:
                    # a whole-file decode can drop a stretch of speech; windows cannot
                    result = run_faster_windows(wav, args.lang, args.model, plan, prompt,
                                                args.profile, work=work)
                    topic = topic_prompt(result)
                    if topic:
                        log(f"topic words for the record: {topic}")
                        result["topic_prompt"] = topic
                else:
                    result = run_faster(wav, args.lang, args.model, plan, prompt, args.profile)
                    if args.topic_pass:
                        topic = topic_prompt(result)
                        if topic:
                            log(f"second pass with topic words: {topic}")
                            second = run_faster(wav, args.lang, args.model, plan,
                                                " ".join(p for p in (prompt, topic) if p),
                                                args.profile)
                            result, chosen, cov = better(result, second)
                            result["topic_prompt"] = topic
                            log(f"kept the {chosen} pass: {cov}")
            elif backend == "openai":
                result = run_openai(wav, args.lang, args.model, work)
            else:
                result = run_cpp(wav, args.lang, args.model)
        except MissingCapability:
            raise
        except Exception as exc:  # noqa: BLE001 - GPU OOM must fall back once
            if plan["resolved"] != "cpu":
                log(f"GPU ASR failed ({exc}); retrying once on CPU")
                plan = device_plan("cpu", caps)
                result = run_faster(wav, args.lang, args.model, plan, prompt, args.profile)
            else:
                raise

        if backend == "faster":
            total_s = wav_seconds(wav)
            healed = heal_holes(result, wav, args.lang, args.model, plan, prompt,
                                args.profile, work, total_s)
            if healed:
                result["healed"] = healed
            # Second pass vocabulary: the speaker's own frequent words plus the
            # glossary, used to recover the short gaps and the opening line.
            vocab = " ".join(p for p in (prompt, result.get("topic_prompt")
                                        or topic_prompt(result)) if p)
            small = heal_small_gaps(result, wav, args.lang, args.model, plan, vocab,
                                    args.profile, work, total_s)
            if small:
                result.setdefault("healed", []).extend(small)
            slow = heal_long_words(result, wav, args.lang, args.model, plan, vocab,
                                   args.profile, work, total_s)
            if slow:
                result.setdefault("healed", []).extend(slow)
            # Second pass: low-confidence words, wrong script and near-misses get
            # a short re-decode primed with the words around them.
            low_conf = heal_low_confidence(result, wav, args.lang, args.model, plan, vocab,
                                           args.profile, work, total_s)
            if low_conf:
                result.setdefault("healed", []).extend(low_conf)
        if backend == "faster":
            dropped = drop_overlaps(result)
            if dropped:
                result["dropped_dupes"] = dropped
                log(f"dropped {len(dropped)} duplicate overlapping word(s) after healing")
        # The one text repair pass between the decoder and the screen:
        # glossary + word list + known confusions + phrase fixes + near-miss
        # snap; a token that still cannot be trusted is dropped, never printed.
        import _textclean as _tc  # noqa: E402 - local module
        seeded = []
        if not glossary["terms"] and args.lang in ("hi", "hinglish", "auto"):
            # no glossary yet: write the video's own topic terms to edit/glossary.txt
            # so the project carries its glossary and the next run has a cache key
            seeded = _tc.seed_glossary_terms(result.get("words") or [])
            if seeded:
                gfile = edit_dir(root) / "glossary.txt"
                lines = ["# Project glossary (auto-seeded by asr.py from this video's topic words).",
                         "# One term per line, or 'wrong => right' to fix a spelling.",
                         "# Terms are offered to the decoder and used as repair targets."]
                lines += seeded
                gfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
                glossary = load_glossary(gfile)
                gloss_hash = glossary_hash(glossary)
                gloss_path = gfile
                log(f"glossary: wrote {len(seeded)} topic term(s) to {gfile}")
        report = _tc.cleanup_result(result, terms=glossary["terms"],
                                    fixes=glossary["fixes"] or {}, lang=args.lang)
        snapped = (report.get("fixed") or [])[:40]
        zero = fix_zero_words(result)
        if zero:
            log(f"gave a short span to {len(zero)} zero-length word(s)")
        scan = _tc.trust_scan([s.get("text", "") for s in result.get("segments") or []],
                              result["words"], glossary["terms"])
        result["text_cleanup"] = {
            "checked": report.get("checked", 0), "fixed": report.get("fixed_n", 0),
            "dropped": report.get("dropped_n", 0),
            "low_confidence": report.get("low_confidence_n", 0),
            "fixed_list": report.get("fixed") or [],
            "dropped_list": report.get("dropped") or [],
            "low_confidence_list": report.get("low_confidence") or [],
            "glossary_seeded": seeded, "untrusted": scan.get("untrusted") or [],
            "ok": bool(scan.get("ok")),
        }
        low = [{"w": w["w"], "p": w["p"]} for w in result["words"] if w.get("low")]
        result.update({"heal_version": HEAL_VERSION,
                       "audio_hash": digest, "lang": args.lang, "backend": backend,
                       "model": args.model, "profile": args.profile,
                       "device": plan["resolved"], "glossary": gloss_hash,
                       "glossary_terms": len(glossary["terms"]),
                       "corrections": snapped[:40], "low_confidence": low,
                       "speech_ratio": speech_ratio(wav),
                       "text": " ".join(s["text"] for s in result.get("segments", [])).strip()})
        if not result["words"]:
            raise InvalidInput(
                "no speech found in the audio (the speech recogniser returned no words)",
                fix="check the video has speech audio and it is not muted; "
                    "run python scripts/probe.py <video> --loudness --json to see the level",
                doc="references/troubleshooting.md#asr",
            )
        write_json(out_path, result)
        state = ensure_edit(root)
        state["device"] = plan["resolved"]
        record_stage(root, state, "asr", out_path, words=len(result["words"]), backend=backend,
                     model=args.model, profile=args.profile)
        cov = coverage(result)
        run.add_check("transcript", "pass" if len(result["words"]) > 10 else "warn",
                      len(result["words"]), "> 10 words")
        run.add_check("asr_no_holes", "pass" if cov["holes"] == 0 else "fail",
                      {"holes": cov["holes"], "covered_s": cov["covered"]},
                      "0 gaps over 2.5 s and 0 words over 3 s")
        run.add_check("asr_speech_only", "pass" if result["speech_ratio"] >= 0.3 else "warn",
                      result["speech_ratio"], ">= 0.30 of the timeline is speech")
        run.add_check("asr_low_confidence", "warn" if len(low) > len(result["words"]) * 0.3 else "pass",
                      len(low), "words below the confidence threshold")
        if glossary["terms"]:
            run.add_check("glossary_terms", "pass", len(glossary["terms"]),
                          "terms in the project glossary (repair targets; user terms also bias the decoder)")
        run.add_check("asr_text_cleanup", "pass" if result["text_cleanup"]["ok"] else "fail",
                      {"fixed": result["text_cleanup"]["fixed"],
                       "dropped": result["text_cleanup"]["dropped"],
                       "untrusted": len(result["text_cleanup"]["untrusted"])},
                      "0 garbled or non-dictionary words left in the transcript")
        run.ok(output=str(out_path), artifacts=[str(out_path), str(gloss_path)] if gloss_path else
               [str(out_path)],
               next_cmd=f'python scripts/caption.py "{path}" --lang {args.lang}')
        if not args.json:
            print(f"{len(result['words'])} words ({backend}, {args.model}, {plan['resolved']}) "
                  f"-> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
