"""Social-media safe mode: bleep sensitive words in the audio and mask them in
captions. The word list is a plain text file the user edits:

    styles/wordlist/badwords.txt      (one word per line, # comments)

Matching is WHOLE WORD only: a token is normalised (NFC, lower case, punctuation
removed) and compared with the list. A word that merely contains a list word,
like "sexism" or "मर्डरवादी", is never touched.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import unicodedata
from pathlib import Path

from _paths import ffmpeg_bin

WORDLIST_REL = Path("styles") / "wordlist" / "badwords.txt"
SLACK = 0.05           # seconds muted before and after the word
TIN_HZ = 1046.5        # a soft "tin" tone: C6 plus a faint fifth
TIN_FIFTH = 1568.0
TIN_PEAK_DB = -6.0     # aevalsrc amplitudes peak about 3.5 dB under this
MIN_BEEP, MAX_BEEP = 0.14, 0.60


def wordlist_path(root) -> Path:
    return Path(root) / WORDLIST_REL


def load_words(path) -> dict:
    """Read the plain text list: returns {normalised word: original spelling}."""
    words = {}
    p = Path(path)
    if not p.is_file():
        return words
    try:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return words
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key = normalize(line)
        if key:
            words.setdefault(key, line)
    return words


def wordlist_fingerprint(path) -> str:
    p = Path(path)
    return hashlib.sha1(p.read_bytes()).hexdigest()[:12] if p.is_file() else ""


DANDA = "।॥"        # danda and double danda: sentence stops, not letters
PUNCT = " 	.,!?;:'\"()[]{}<>-—–…/\|_~`@#$%^&*+=" + DANDA


def normalize(token) -> str:
    """Letters and marks only, NFC, lower case: 'Sex,' -> 'sex', 'मर्डर।' -> 'मर्डर'."""
    s = unicodedata.normalize("NFC", str(token or "")).lower()
    s = "".join(ch for ch in s if ch not in DANDA)
    return "".join(ch for ch in s if unicodedata.category(ch)[0] in ("L", "M"))


def hit_word(token, words: dict) -> str | None:
    """The list word when the token IS a list word, else None (whole word only)."""
    key = normalize(token)
    return words.get(key) if key else None


def tokens(text: str) -> list:
    """Split a caption line into raw word tokens for whole-word checks."""
    return [t for t in re.split(r"\s+", str(text or "")) if t]


def mask_from(word: str, list_word: str = "") -> str:
    """First letter plus asterisks: 'murder' -> 'm*****', 'बलात्कार' -> 'ब*******'."""
    s = unicodedata.normalize("NFC", str(word or "")).strip()
    if not s:
        return s
    # first letter: base character plus the vowel signs that belong to it
    keep = 1
    while keep < len(s) and unicodedata.category(s[keep])[0] == "M" and unicodedata.category(s[keep - 1])[0] != "L":
        keep += 1
    # keep every combining mark that follows the first letter (Devanagari matras)
    while keep < len(s) and unicodedata.category(s[keep])[0] == "M":
        keep += 1
    head, rest = s[:keep], s[keep:]
    letters = sum(1 for ch in rest if unicodedata.category(ch)[0] in ("L", "M", "N"))
    return head + "*" * max(2, letters)


def mask_token(token: str, words: dict) -> str | None:
    """Masked form when the token is a list word, else None. Keeps punctuation."""
    core = str(token or "")
    lead = core[: len(core) - len(core.lstrip(PUNCT))]
    trail = core[len(core.rstrip(PUNCT)):]
    body = core.strip(PUNCT)
    if not hit_word(body, words):
        return None
    return f"{lead}{mask_from(body)}{trail}"


def find_hits(words: list, wordlist: dict) -> tuple[list, list]:
    """Hits on word-level ASR timings, plus words that merely CONTAIN a list word.

    hits: [{index, word, list_word, masked, s, e, mute: [a, b]}]
    compounds: [{word, contains}] left alone on purpose (whole-word rule).
    """
    hits, compounds = [], []
    keys = sorted(wordlist, key=len, reverse=True)
    for i, w in enumerate(words or []):
        raw = str(w.get("w", ""))
        body = normalize(raw)
        if not body:
            continue
        listed = wordlist.get(body)
        if listed:
            s, e = float(w.get("s", 0) or 0), float(w.get("e", 0) or 0)
            hits.append({"index": i, "word": raw, "list_word": listed,
                         "masked": mask_from(raw), "s": round(s, 3), "e": round(e, 3),
                         "mute": [round(max(0.0, s - SLACK), 3), round(e + SLACK, 3)]})
            continue
        inside = next((k for k in keys if len(k) >= 3 and k in body), None)
        if inside:
            compounds.append({"index": i, "word": raw, "contains": wordlist[inside]})
    return hits, compounds


def beep_span(hit: dict) -> tuple[float, float]:
    """Beep start and length: it fills the muted span, capped at MAX_BEEP."""
    a, b = float(hit["mute"][0]), float(hit["mute"][1])
    length = min(MAX_BEEP, max(MIN_BEEP, b - a))
    return a, round(length, 3)


def synth_tin(path: Path, seconds: float, sr: int = 48000) -> Path:
    """A soft 'tin' tone: two quiet sine partials with a smooth envelope."""
    d = round(max(0.08, float(seconds)), 3)
    attack, release = min(0.015, d / 4), min(0.05, d / 3)
    src = (f"aevalsrc=exprs='0.42*sin(2*PI*{TIN_HZ}*t)+0.16*sin(2*PI*{TIN_FIFTH}*t)':d={d}:s={sr},"
           f"afade=t=in:st=0:d={attack:.3f}:curve=tri,"
           f"afade=t=out:st={max(0.0, d - release):.3f}:d={release:.3f}:curve=tri")
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-f", "lavfi", "-i", src,
                    "-ar", str(sr), "-ac", "1", "-c:a", "pcm_s16le", str(path)],
                   capture_output=True, timeout=120, check=True)
    return path


def peak_db(path) -> float | None:
    """Peak of a wav file in dBFS (volumedetect)."""
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-i", str(path),
                           "-af", "volumedetect", "-f", "null", "-"],
                          capture_output=True, text=True, timeout=120)
    m = re.search(r"max_volume:\s*(-?[\d.]+) dB", proc.stderr or "")
    return float(m.group(1)) if m else None


def decode_mono(path, start: float | None = None, length: float | None = None,
                sr: int = 16000):
    """Decode a time window to mono float32 (numpy). None when empty."""
    import numpy as np
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{max(0.0, float(start)):.3f}"]
    if length is not None:
        cmd += ["-t", f"{max(0.01, float(length)):.3f}"]
    cmd += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=900)
    raw = proc.stdout or b""
    if len(raw) < 2:
        return None
    return np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype("float32") / 32768.0


def rms_db(samples) -> float | None:
    import numpy as np
    if samples is None or len(samples) == 0:
        return None
    v = float(np.sqrt(np.mean(samples.astype("float64") ** 2)))
    return round(20 * np.log10(max(v, 1e-9)), 2)


def max_ncc(a, b, sr: int = 16000, lag: float = 0.06) -> float:
    """Largest normalised cross-correlation over a small lag (codec delay safe)."""
    import numpy as np
    if a is None or b is None:
        return 0.0
    n = min(len(a), len(b))
    if n < int(0.04 * sr):
        return 0.0
    a, b = a[:n], b[:n]
    span = int(lag * sr)
    best = 0.0
    for shift in range(-span, span + 1, 8):
        if shift >= 0:
            x, y = a[shift:], b[: n - shift]
        else:
            x, y = a[: n + shift], b[-shift:]
        if len(x) < 64:
            continue
        denom = float(np.linalg.norm(x) * np.linalg.norm(y))
        if denom <= 0:
            continue
        best = max(best, abs(float(np.dot(x, y)) / denom))
    return round(best, 3)
