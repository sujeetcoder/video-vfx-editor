#!/usr/bin/env python3
"""Candidate clip windows + a compact 5-signal table for the agent to rank.

Honest label: this measures clip strength (hook / pace / self-containedness),
NOT virality.

    python scripts/clipfind.py --json
    python scripts/clipfind.py --rules --top 5 --json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import InvalidInput, add_common, stage  # noqa: E402
from _paths import (ensure_edit, project_root, read_json, record_stage, work_dir,  # noqa: E402
                    write_json)

HOOK_WORDS = {
    "hi": ["सबसे", "सच", "गलती", "कभी", "क्यों", "कैसे", "राज", "सीक्रेट", "पागल", "असली",
           "कभी नहीं", "ज़रूरी", "सब", "नहीं पता", "सुनो", "देखो"],
    "en": ["secret", "never", "why", "how", "biggest", "mistake", "truth", "nobody", "everyone",
           "stop", "listen", "actually", "worst", "best", "free"],
}
SENT_END = (".", "!", "?", "।")


def _sentence_bounds(transcript: dict) -> list:
    segs = transcript.get("segments") or []
    if segs:
        return [(float(s["s"]), float(s["e"]), (s.get("text") or "").strip()) for s in segs]
    words = transcript.get("words") or []
    if not words:
        return []
    out, cur = [], []
    for w in words:
        cur.append(w)
        if str(w.get("w", "")).strip().endswith(SENT_END):
            out.append((float(cur[0]["s"]), float(cur[-1]["e"]), " ".join(x["w"] for x in cur)))
            cur = []
    if cur:
        out.append((float(cur[0]["s"]), float(cur[-1]["e"]), " ".join(x["w"] for x in cur)))
    return out


def build_windows(transcript: dict, duration: float, length_range=(15, 90), stride: float = 5.0) -> list:
    sents = _sentence_bounds(transcript)
    if not sents:
        # no transcript: even windows so the flow still works
        lo, hi = length_range
        span = min(hi, max(lo, duration / 4))
        wins = []
        t = 0.0
        while t + span <= max(duration, span) and len(wins) < 40:
            wins.append({"in": round(t, 3), "out": round(t + span, 3), "text": ""})
            t += max(span / 2, stride)
        return wins
    lo, hi = length_range
    wins = []
    for start_s, _e, _t in sents:
        for end_s, _e2, _t2 in sents:
            dur = end_s - start_s
            if lo <= dur <= hi:
                wins.append({"in": round(start_s, 3), "out": round(end_s, 3),
                             "text": " ".join(s[2] for s in sents
                                              if s[0] >= start_s and s[1] <= end_s)[:1200]})
                break
    # dedupe overlapping near-duplicates, 5 s stride
    dedup = []
    for w in sorted(wins, key=lambda x: x["in"]):
        if dedup and w["in"] - dedup[-1]["in"] < stride:
            continue
        dedup.append(w)
    return dedup


def score_window(win: dict, transcript: dict, duration: float, avg_wps: float) -> dict:
    words = [w for w in (transcript.get("words") or [])
             if float(w.get("s", 0)) >= win["in"] and float(w.get("e", 0)) <= win["out"]]
    span = max(win["out"] - win["in"], 0.1)
    text = " ".join(str(w.get("w", "")) for w in words).lower()
    wps = len(words) / span
    speech = min(1.0, wps / max(avg_wps, 1.5)) if words else 0.55
    pace = min(1.0, (len(words) / span) / 3.6) if words else 0.4
    lower = text
    hooks = sum(1 for group in HOOK_WORDS.values() for h in group if h in lower)
    hook = min(1.0, 0.35 + hooks * 0.15)
    first_line = text[:120]
    self_contained = 0.9 if first_line and not first_line.startswith(("and ", "but ", "so ", "तो ", "और ")) else 0.55
    opening = win["in"] < duration * 0.25
    external = 0.8 if opening else (0.6 if span <= 45 else 0.5)
    signals = {"speech": round(speech, 2), "pace": round(pace, 2), "hook": round(hook, 2),
               "self_contained": round(self_contained, 2), "external": round(external, 2)}
    weight = {"speech": 0.28, "pace": 0.18, "hook": 0.24, "self_contained": 0.20, "external": 0.10}
    total = sum(signals[k] * weight[k] for k in signals)
    return {"score": round(total, 3), "signals": signals,
            "hook_line": _hook_line(words, HOOK_WORDS), "words": len(words)}


def _hook_line(words, hook_words) -> str:
    if not words:
        return ""
    for i, w in enumerate(words[:40]):
        token = str(w.get("w", "")).lower()
        if any(h in token for h in sum(hook_words.values(), [])):
            return " ".join(str(x.get("w", "")) for x in words[i:i + 8])
    return " ".join(str(x.get("w", "")) for x in words[:8])


def find_candidates(probe: dict, transcript: dict | None, plan: dict) -> dict:
    duration = float(probe.get("duration") or (transcript or {}).get("duration") or 0)
    length_range = tuple(plan.get("clip", {}).get("len", [15, 90]))
    windows = build_windows(transcript or {}, duration, length_range)
    words = (transcript or {}).get("words") or []
    avg_wps = (len(words) / duration) if words and duration else 3.0
    cands = []
    for i, win in enumerate(windows):
        if win["out"] - win["in"] < length_range[0]:
            continue
        scored = score_window(win, transcript or {}, duration, avg_wps)
        cands.append({"id": len(cands) + 1, **win, **scored,
                      "reason": _reason(scored),
                      "starts_clean": bool((win.get("text") or "").strip())})
    cands.sort(key=lambda c: c["score"], reverse=True)
    for i, c in enumerate(cands, 1):
        c["id"] = i
    keep = int(plan.get("clip", {}).get("count", 5))
    return {"duration": duration, "count": len(cands), "candidates": cands[: max(keep * 4, 12)],
            "note": "clip strength, not a virality prediction"}


def _reason(scored: dict) -> str:
    s = scored["signals"]
    best = max(s, key=s.get)
    label = {"speech": "dense speech", "pace": "fast pace", "hook": "strong hook line",
             "self_contained": "stands alone", "external": "strong opening position"}[best]
    return f"{label}; hook line: {scored.get('hook_line', '')[:60]}"


def candidate_table(payload: dict) -> str:
    rows = ["| id | in–out | s | score | speech | pace | hook | self | ext | hook line |",
            "|----|--------|---|-------|--------|------|------|------|-----|-----------|"]
    for c in payload.get("candidates", [])[:30]:
        rows.append(f"| {c['id']} | {c['in']:.1f}–{c['out']:.1f} | {c['out'] - c['in']:.0f} | "
                    f"{c['score']:.2f} | {c['signals']['speech']:.2f} | {c['signals']['pace']:.2f} | "
                    f"{c['signals']['hook']:.2f} | {c['signals']['self_contained']:.2f} | "
                    f"{c['signals']['external']:.2f} | {c.get('hook_line', '')[:48]} |")
    return "\n".join(rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Find clip candidates with a 5-signal score")
    add_common(parser)
    parser.add_argument("--transcript", default=None)
    parser.add_argument("--probe", default=None)
    parser.add_argument("--rules", action="store_true", help="return the rule top-N, no agent ranking")
    parser.add_argument("--top", type=int, default=5)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    art = state.get("artifacts", {})

    with stage("clipfind", args) as run:
        transcript_path = args.transcript or art.get("asr") or (work_dir(root) / "words.json")
        transcript = read_json(transcript_path, {}) if Path(transcript_path).is_file() else {}
        if not transcript:
            raise InvalidInput(
                "no transcript for clip finding",
                fix="python scripts/asr.py <source> --lang hi --json",
                doc="references/clipping.md",
            )
        probe = read_json(args.probe, {}) if args.probe else read_json(art.get("probe"), {}) or {}
        plan = read_json(art.get("plan"), {}) or {}
        payload = find_candidates(probe, transcript, plan)
        work = work_dir(root, f"p-{Path(transcript.get('path', 'clip')).stem}")
        out_path = work / "candidates.json"
        if args.rules:
            payload["candidates"] = payload["candidates"][: args.top]
        if not args.dry_run:
            write_json(out_path, payload)
            state = ensure_edit(root)
            record_stage(root, state, "clipfind", out_path, candidates=payload["count"])
        run.add_check("candidates", "pass" if payload["candidates"] else "fail",
                      len(payload["candidates"]), ">= 3")
        run.ok(output=str(out_path), artifacts=[str(out_path)],
               next_cmd="python scripts/forge.py approve 1 2 3")
        if not args.json:
            print(candidate_table(payload))
            print("\nclip strength, not a virality prediction")
    return 0


# ---------------------------------------------------------------------------
# Highlight finding for the clipping flow (forge clip)
# ---------------------------------------------------------------------------
SENTENCE_STOPS = (".", "!", "?", "।", "॥")
SENTENCE_GAP = 0.80          # a pause this long closes a sentence unit
PAD_LEAD = 0.10              # audio lead-in before the first word (never cuts a word)
PAD_TAIL = 0.25              # short tail after the last word, inside the next gap
MIN_CLIP_S = 6.0             # a source shorter than this cannot make a clip
CONJ_STARTS = ("and", "but", "so", "because", "or", "also", "then", "तो", "और", "लेकिन",
               "मगर", "क्योंकि", "इसलिए", "फिर", "या")
DANGLING_END = {"और", "तो", "लेकिन", "मगर", "के", "का", "की", "को", "में", "से", "पर", "ने",
                "and", "but", "or", "so", "of", "to", "the", "a", "an", "in", "on", "for"}
QUESTION_WORDS = ("क्या", "कैसे", "क्यों", "कब", "कहाँ", "कौन", "कितना", "कितने", "किस",
                  "what", "why", "how", "when", "where", "who", "which")
HOOK_WORDS_ALL = {
    "hi": ["सबसे", "सच", "गलती", "कभी", "क्यों", "कैसे", "राज", "सीक्रेट", "पागल", "असली",
           "ज़रूरी", "जरूरी", "सुनो", "देखो", "रुको", "धोखा", "खतरा", "पैसा", "सच्चाई", "बड़ा", "बड़ी"],
    "en": ["secret", "never", "why", "how", "biggest", "mistake", "truth", "nobody", "everyone",
           "stop", "listen", "actually", "worst", "best", "free", "huge", "wrong", "warning", "money"],
}
EMPHASIS_WORDS = {
    "hi": ["बिल्कुल", "ज़रूर", "जरूर", "सचमुच", "धमाका", "शानदार", "भयानक", "खतरनाक", "अद्भुत",
           "गजब", "जबरदस्त", "रोना", "डर", "गुस्सा", "प्यार", "नफरत", "आश्चर्य"],
    "en": ["amazing", "shocking", "unbelievable", "terrible", "horrible", "love", "hate", "crazy",
           "insane", "huge", "massive", "incredible", "dangerous", "warning", "angry", "scared"],
}
FACT_WORDS = {"percent", "percentage", "प्रतिशत", "फीसदी", "करोड़", "लाख", "हजार", "साल", "महीने",
              "million", "billion", "thousand", "hundred", "years", "year", "days", "study",
              "research", "data", "survey", "report", "₹", "$", "rs", "रुपये", "रुपए"}
DEV_DIGITS = "०१२३४५६७८९"
SCORE_WEIGHTS = {"hook": 0.22, "complete": 0.20, "facts": 0.13, "emotion": 0.12,
                 "energy": 0.13, "no_dead_air": 0.12, "topic": 0.08}
SCORE_WEIGHTS_NO_TOPIC = {"hook": 0.24, "complete": 0.22, "facts": 0.14, "emotion": 0.13,
                          "energy": 0.14, "no_dead_air": 0.13}


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def _bare(token) -> str:
    return str(token or "").strip().strip(".,!?;:\"'()[]{}।॥|-–—…").lower()


def _has_digit(token: str) -> bool:
    return any(ch.isdigit() or ch in DEV_DIGITS for ch in str(token or ""))


def sentence_units(words: list) -> list:
    """Split the cleaned word list at sentence stops and real pauses.

    A unit is one sentence: it ends on . ! ? । ॥ or at a pause of SENTENCE_GAP
    or more. Every clip boundary is a unit boundary, never inside a word.
    """
    ordered = sorted((w for w in words or [] if w.get("s") is not None and w.get("e") is not None),
                     key=lambda w: float(w.get("s")))
    units, cur = [], []
    for i, w in enumerate(ordered):
        cur.append(w)
        tok = str(w.get("w", "")).strip()
        punct = tok.endswith(SENTENCE_STOPS)
        nxt = ordered[i + 1] if i + 1 < len(ordered) else None
        gap = (float(nxt["s"]) - float(w["e"])) if nxt is not None else 0.0
        if punct or nxt is None or gap >= SENTENCE_GAP:
            text = " ".join(str(x.get("w", "")).strip() for x in cur).strip()
            if text:
                units.append({"start": round(float(cur[0]["s"]), 3),
                              "end": round(float(cur[-1]["e"]), 3),
                              "text": text, "words": list(cur),
                              "closed_by_punct": bool(punct),
                              "closed_by_pause": bool(punct or nxt is None or gap >= SENTENCE_GAP)})
            cur = []
    return units


def build_sentence_windows(units: list, length_range: tuple) -> list:
    """Every run of whole sentences whose speech length fits the range."""
    lo, hi = float(length_range[0]), float(length_range[1])
    hi_fit = max(hi - (PAD_LEAD + PAD_TAIL), lo)
    out = []
    n = len(units)
    for i in range(n):
        for j in range(i, n):
            dur = units[j]["end"] - units[i]["start"]
            if dur > hi_fit + 0.05:
                break
            if dur >= lo - 0.01:
                out.append({"i": i, "j": j, "in": units[i]["start"], "out": units[j]["end"],
                            "dur": round(dur, 3)})
    return out


def energy_profile(audio_path: Path, duration: float, hop: float = 0.5, sr: int = 8000) -> list:
    """RMS dB per hop window from a streaming mono decode (no whole-file array)."""
    try:
        import numpy as np
    except ImportError:
        return []
    import subprocess
    from _paths import ffmpeg_bin
    if not audio_path or not Path(audio_path).is_file():
        return []
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(audio_path),
           "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    frame = int(hop * sr)
    out = []
    try:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            buf = np.zeros(0, dtype="float32")
            while True:
                chunk = proc.stdout.read(frame * 2 * 50)
                if not chunk:
                    break
                buf = np.concatenate([buf, np.frombuffer(chunk, dtype="<i2").astype("float32") / 32768.0])
                while len(buf) >= frame:
                    seg = buf[:frame]
                    buf = buf[frame:]
                    rms = float(np.sqrt(np.mean(seg * seg))) if len(seg) else 0.0
                    out.append(round(20.0 * np.log10(max(rms, 1e-9)), 2))
        if len(buf) > frame // 4:
            rms = float(np.sqrt(np.mean(buf * buf)))
            out.append(round(20.0 * np.log10(max(rms, 1e-9)), 2))
    except Exception:  # noqa: BLE001 - no energy reading: the word-rate signal carries
        return []
    return out[: int(duration / hop) + 2]


def _window_energy(profile: list, hop: float, start: float, end: float):
    if not profile:
        return None
    a = max(0, int(start / hop))
    b = min(len(profile), max(a + 1, int(round(end / hop))))
    vals = [v for v in profile[a:b] if v > -80.0]
    if not vals:
        return None
    return sum(vals) / len(vals)


def score_highlight(win: dict, units: list, duration: float, avg_wps: float,
                    profile: list | None = None, hop: float = 0.5,
                    keywords: list | None = None) -> dict:
    """Score one sentence window on measured clip-strength signals (not virality)."""
    words = [w for u in units[win["i"]: win["j"] + 1] for w in u["words"]]
    start, end = float(win["in"]), float(win["out"])
    span = max(end - start, 0.1)
    tokens = [str(w.get("w", "")).strip() for w in words]
    lower = [t.lower() for t in tokens]
    text = " ".join(lower)
    first3 = [str(w.get("w", "")).strip().lower() for w in words if float(w["s"]) <= start + 3.0]
    first3_text = " ".join(first3)
    all_hooks = sum(HOOK_WORDS_ALL.values(), [])
    all_emph = sum(EMPHASIS_WORDS.values(), [])

    # --- hook: strength in the first 1-3 seconds ---
    hook_hits = sum(1 for t in first3 if any(h in t for h in all_hooks))
    question = any(ch in first3_text for ch in ("?",)) or any(q in first3_text for q in QUESTION_WORDS)
    first_has_fact = any(_has_digit(t) for t in first3) or any(b in FACT_WORDS for b in first3)
    first_excl = "!" in first3_text or "।" in ""
    conj_start = bool(lower and any(lower[0].strip(".,!?।") == c for c in CONJ_STARTS))
    hook = 0.15 + min(0.45, hook_hits * 0.22) + (0.22 if question else 0.0) \
        + (0.18 if first_has_fact else 0.0) + (0.08 if first_excl else 0.0) \
        - (0.20 if conj_start else 0.0)
    hook = _clamp(hook)

    # --- complete self-contained thought ---
    last_unit = units[win["j"]]
    first_unit = units[win["i"]]
    ends_ok = bool(last_unit.get("closed_by_pause"))
    dangling_end = bool(lower and _bare(tokens[-1]) in DANGLING_END)
    n_units = win["j"] - win["i"] + 1
    first_words_n = len(first_unit["words"])
    complete = 0.45 + (0.25 if ends_ok else 0.0) + (0.20 if n_units >= 2 else 0.0) \
        + (0.10 if first_words_n >= 3 else 0.0) - (0.35 if dangling_end else 0.0) \
        - (0.15 if conj_start else 0.0)
    complete = _clamp(complete)

    # --- numbers and specific facts ---
    digits = sum(1 for t in tokens if _has_digit(t))
    fact_hits = sum(1 for t in lower if any(f in t for f in FACT_WORDS))
    facts_n = digits + fact_hits
    facts = _clamp(facts_n * 0.30)

    # --- emotion or emphasis ---
    emph = sum(1 for t in lower if any(e in t for e in all_emph))
    excl = text.count("!") + first3_text.count("!")
    emotion = _clamp(emph * 0.22 + excl * 0.25 + (0.15 if any(ch.isupper() for ch in tokens[0]) else 0.0))

    # --- energy: audio level (fast loud speech) and word rate ---
    wps = len(words) / span
    rate = _clamp(wps / max(avg_wps * 1.15, 1.8)) if avg_wps else _clamp(wps / 3.2)
    e_db = _window_energy(profile or [], hop, start, end)
    if e_db is not None:
        level = _clamp((e_db + 42.0) / 28.0)        # -42 dB -> 0, -14 dB -> 1
        energy = 0.6 * level + 0.4 * rate
    else:
        energy = rate
    energy = _clamp(energy)

    # --- no long silence or dead air ---
    gaps = []
    for a, b in zip(words, words[1:]):
        gaps.append(max(0.0, float(b["s"]) - float(a["e"])))
    max_gap = max(gaps) if gaps else 0.0
    speech = sum(max(0.0, float(w["e"]) - float(w["s"])) for w in words)
    coverage = speech / span
    head_dead = max(0.0, (float(words[0]["s"]) - start)) if words else 9.0
    no_dead = 1.0 - _clamp((max_gap - 0.65) / 2.0) - (0.25 if coverage < 0.45 else 0.0) \
        - (0.35 if head_dead > 0.6 else 0.0)
    no_dead = _clamp(no_dead)

    # --- optional focus topic / keywords ---
    topic = None
    if keywords:
        matched = [k for k in keywords if k in text]
        topic = 1.0 if matched else 0.0

    signals = {"hook": round(hook, 2), "complete": round(complete, 2), "facts": round(facts, 2),
               "emotion": round(emotion, 2), "energy": round(energy, 2),
               "no_dead_air": round(no_dead, 2)}
    if topic is not None:
        signals["topic"] = round(topic, 2)
    weights = SCORE_WEIGHTS if topic is not None else SCORE_WEIGHTS_NO_TOPIC
    total = sum(signals[k] * weights[k] for k in weights)
    detail = {"hook_hits": hook_hits, "question": bool(question), "first_fact": bool(first_has_fact),
              "digits": digits, "fact_words": fact_hits, "emph_words": emph, "excl": excl,
              "wps": round(wps, 2), "energy_db": round(e_db, 1) if e_db is not None else None,
              "max_gap": round(max_gap, 2), "coverage": round(coverage, 2),
              "n_units": n_units, "ends_ok": ends_ok, "conj_start": conj_start,
              "dangling_end": dangling_end,
              "topic_hits": [k for k in (keywords or []) if k in text]}
    return {"score": round(total, 3), "signals": signals, "detail": detail,
            "reason": highlight_reason(signals, detail)}


def highlight_reason(signals: dict, detail: dict) -> str:
    """One line: why this window works, from the measured values only."""
    parts = []
    if detail.get("question"):
        parts.append("opens with a question")
    elif detail.get("hook_hits"):
        parts.append("hook word in the first 3 s")
    elif detail.get("first_fact"):
        parts.append("opens with a number")
    if detail.get("digits") or detail.get("fact_words"):
        n = int(detail.get("digits") or 0) + int(detail.get("fact_words") or 0)
        parts.append(f"{n} number/fact word{'s' if n != 1 else ''}")
    if detail.get("emph_words") or detail.get("excl"):
        parts.append("emphatic delivery")
    parts.append(f"{float(detail.get('wps') or 0):.1f} words/s")
    if float(signals.get("no_dead_air") or 0) >= 0.8:
        parts.append("no dead air")
    if detail.get("topic_hits"):
        parts.append(f"matches topic '{detail['topic_hits'][0]}'")
    if detail.get("ends_ok"):
        parts.append("closes on a complete sentence")
    return "; ".join(parts[:5])


TITLE_LEAD_DROP = {"में", "से", "पर", "को", "ने", "का", "की", "के", "और", "तो", "कि", "ये", "यह",
                   "वो", "वह", "भी", "ही", "इस", "उस", "एक", "in", "on", "of", "to", "the", "a", "an",
                   "and", "but", "or", "so", "that", "this", "it", "is", "was"}
TITLE_TRAIL_DROP = {"के", "का", "की", "को", "में", "से", "पर", "ने", "और", "तो", "कि", "हर",
                    "of", "to", "the", "a", "an", "in", "on", "and", "or", "but", "for", "with"}


def hook_title(units: list, win: dict, max_words: int = 6, max_chars: int = 46) -> str:
    """A short hook title in the video's language, taken from the opening sentence.

    Leading crumbs (a dangling postposition/conjunction such as "में..." left by
    a pause split) and trailing connectors are dropped so the title reads as a
    phrase, never as half a sentence.
    """
    idx = win["i"]
    toks = [str(w.get("w", "")).strip() for w in units[idx]["words"]]
    while toks and (_bare(toks[0]) in CONJ_STARTS or _bare(toks[0]) in TITLE_LEAD_DROP
                    or not _bare(toks[0])):
        toks = toks[1:]
    if len(toks) < 2 and win["j"] > idx:
        toks += [str(w.get("w", "")).strip() for w in units[idx + 1]["words"]]
    while len(toks) > 1 and _bare(toks[-1]) in TITLE_TRAIL_DROP:
        toks = toks[:-1]
    if not toks:
        toks = [str(w.get("w", "")).strip() for w in units[idx]["words"]]
    if len(toks) < 4 and win["j"] > idx:
        toks += [str(w.get("w", "")).strip() for w in units[idx + 1]["words"]]
    take = []
    for t in toks[:max_words]:
        cand = " ".join(take + [t])
        if len(cand) > max_chars and take:
            break
        take.append(t)
    title = " ".join(take).strip().rstrip(".,!?।॥;:—-")
    if not title:
        title = units[idx]["text"][:max_chars].strip()
    try:
        # same rule as the captions and the hook band: numbers read as ASCII digits
        from _numbers import normalize_numbers
        title = normalize_numbers(title)
    except Exception:  # noqa: BLE001 - normalisation must never break the title
        pass
    return title


def padded_window(win: dict, words: list, duration: float) -> dict:
    """Clip start/end with a small lead-in and tail that never cut a word."""
    ordered = sorted(words, key=lambda w: float(w["s"]))
    start_in, end_out = float(win["in"]), float(win["out"])
    prev_ends = [float(w["e"]) for w in ordered if float(w["e"]) <= start_in + 1e-6]
    next_starts = [float(w["s"]) for w in ordered if float(w["s"]) >= end_out - 1e-6]
    start = max(0.0, start_in - PAD_LEAD)
    if prev_ends:
        start = max(start, min(start_in, max(prev_ends) + 0.02))
    end = min(float(duration), end_out + PAD_TAIL)
    if next_starts:
        end = min(end, max(end_out, min(next_starts) - 0.02))
    return {"start": round(start, 3), "end": round(end, 3),
            "duration": round(end - start, 3)}


def find_highlights(transcript: dict, duration: float, cfg: dict | None = None,
                    profile: list | None = None, hop: float = 0.5) -> dict:
    """Ranked, non-overlapping, sentence-snapped clip windows.

    cfg: {len:[min,max] seconds, count:N, topic:'words', lang:'hi'}.
    Returns {clips, shortfall, note}; the score measures clip strength, never
    virality. Every clip starts and ends on a sentence boundary of the
    cleaned word-level transcript.
    """
    cfg = cfg or {}
    length_range = tuple(cfg.get("len") or (20, 60))
    count = max(1, int(cfg.get("count") or 3))
    topic = str(cfg.get("topic") or "")
    keywords = [k.strip().lower() for k in topic.replace(";", ",").split(",") if k.strip()]
    words = sorted([w for w in (transcript.get("words") or []) if w.get("w") and w.get("s") is not None],
                   key=lambda w: float(w["s"]))
    duration = float(duration or (transcript.get("duration") or 0) or (words[-1]["e"] if words else 0))
    if not words or duration <= 0:
        return {"clips": [], "shortfall": "no word-level transcript to find highlights", "note": NOTE}
    units = sentence_units(words)
    if not units:
        return {"clips": [], "shortfall": "transcript has no sentence units", "note": NOTE}
    windows = build_sentence_windows(units, length_range)
    shortfall = None
    if not windows:
        span = round(float(words[-1]["e"]) - float(words[0]["s"]), 3)
        if span >= MIN_CLIP_S:
            windows = [{"i": 0, "j": len(units) - 1, "in": units[0]["start"],
                        "out": units[-1]["end"], "dur": span}]
            shortfall = (f"the source speech is {span:.1f}s, outside the requested "
                         f"{length_range[0]:g}-{length_range[1]:g}s range (short source: "
                         f"one clip made from its whole sentence span)")
        else:
            return {"clips": [], "shortfall": f"the source has only {span:.1f}s of speech "
                    f"(needs at least {MIN_CLIP_S:.0f}s for one clip)", "note": NOTE}
    avg_wps = len(words) / max(duration, 1.0)
    scored = []
    for win in windows:
        res = score_highlight(win, units, duration, avg_wps, profile=profile, hop=hop,
                              keywords=keywords or None)
        scored.append({**win, **res, "text": " ".join(units[k]["text"] for k in range(win["i"], win["j"] + 1))})
    scored.sort(key=lambda c: (-c["score"], c["in"]))
    selected = []
    for cand in scored:
        if len(selected) >= count:
            break
        if any(not (cand["out"] <= s["in"] or cand["in"] >= s["out"]) for s in selected):
            continue
        selected.append(cand)
    clips = []
    for rank, cand in enumerate(selected, 1):
        pad = padded_window(cand, words, duration)
        clips.append({
            "id": rank, "rank": rank,
            "in": cand["in"], "out": cand["out"],
            "start": pad["start"], "end": pad["end"], "duration": pad["duration"],
            "score": cand["score"], "signals": cand["signals"], "detail": cand["detail"],
            "hook_title": hook_title(units, cand),
            "reason": cand["reason"],
            "starts_clean": True, "ends_clean": True,
            "sentence_i": cand["i"], "sentence_j": cand["j"],
            "text": cand["text"],
        })
    if len(clips) < count and not shortfall:
        shortfall = (f"{len(clips)} non-overlapping clip(s) fit the requested "
                     f"{length_range[0]:g}-{length_range[1]:g}s range in this source "
                     f"({duration:.0f}s); {count} requested")
    return {"clips": clips, "count": len(clips), "requested": count,
            "len": [float(length_range[0]), float(length_range[1])],
            "shortfall": shortfall, "note": NOTE,
            "words": len(words), "sentences": len(units), "windows_scored": len(scored)}


NOTE = "clip strength from measured transcript and audio signals, not a virality prediction"


def ranked_table(payload: dict) -> str:
    rows = ["| # | start-end | length | score | hook title | why it works |",
            "|---|---|---|---|---|---|"]
    for c in payload.get("clips", []):
        a, b = float(c.get("start", c.get("in", 0))), float(c.get("end", c.get("out", 0)))
        rows.append(f"| {c['id']} | {a:.1f}-{b:.1f}s | {b - a:.1f}s | {c['score']:.2f} | "
                    f"{c.get('hook_title', '')[:40]} | {c.get('reason', '')[:80]} |")
    return "\n".join(rows)


if __name__ == "__main__":
    sys.exit(main())
