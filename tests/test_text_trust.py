"""Text trust (Hindi cleanup + gate), single-source transition gate, mix checks."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _textclean as tc  # noqa: E402
from _numbers import normalize_numbers  # noqa: E402


def _words(tokens, p=0.9, step=0.4):
    return [{"w": w, "s": round(i * step, 3), "e": round(i * step + step * 0.8, 3), "p": p}
            for i, w in enumerate(tokens)]


def test_word_lists_load():
    hi = tc.hindi_dictionary()
    en = tc.english_dictionary()
    assert {"भ्रष्टाचार", "संविधान", "जनता", "जागरूकता", "सिर्फ", "नमस्कार"} <= hi
    assert {"follower", "video", "research"} <= en


def test_known_asr_garbles_are_repaired():
    words = _words(["ऐसी", "क्रांटी", "चाहिई", "सविधान", "जगुरुक्त", "भष्टाचार", "संमिदान",
                    "द्वेशों", "विभाँ", "पूंच", "देखिड़"])
    res = {"words": words}
    rep = tc.cleanup_result(res, terms=["भ्रष्टाचार", "संविधान"])
    text = res["text"]
    for bad in ("क्रांटी", "चाहिई", "सविधान", "जगुरुक्त", "भष्टाचार", "संमिदान", "द्वेशों", "विभाँ", "पूंच", "देखिड़"):
        assert bad not in text
    for good in ("क्रांति", "चाहिए", "संविधान", "जागरूकता", "भ्रष्टाचार", "देशों", "विभाग", "पूछा", "देखिए"):
        assert good in text
    assert rep["fixed_n"] > 0 and rep["dropped_n"] == 0


def test_second_decode_variant_garbles_are_repaired():
    words = _words(["नागरिक", "तक", "जगुरुक्तां", "भर्ष्टाच्यार", "का", "सच", "दिखाना",
                    "सिल्कृत", "तांत्रिक", "देशों", "काम", "आता", "है", "भ्रषटचर"]) 
    res = {"words": words}
    tc.cleanup_result(res, terms=["जागरूकता", "भ्रष्टाचार"])
    t = res["text"]
    assert "जागरूकता" in t and "भ्रष्टाचार" in t
    for bad in ("जगुरुक्तां", "भर्ष्टाच्यार", "सिल्कृत", "काम", "भ्रषटचर"):
        assert bad not in t
    assert "तांत्रिक" not in t.split()
    assert "सिर्फ लोकतांत्रिक" in t
    assert "देशों का नाम आता है" in t


def test_mixed_script_token_is_repaired_or_dropped():
    # Tamil virama + letter inside a Devanagari word (real decoder output)
    res = {"words": _words(["भ्रष्टाचार", "और", "ब्रष்்டचर", "देशों"])}
    tc.cleanup_result(res, terms=["भ्रष्टाचार"])
    assert "ब्रष்்டचर" not in res["text"]
    assert res["text"].count("भ्रष्टाचार") >= 2
    # a mixed token with a table entry is repaired (Thai letter in a Hindi word)
    res1 = {"words": _words(["देश", "का", "क्\u0e22ा", "हाल"])}
    tc.cleanup_result(res1)
    assert "क्या" in res1["text"] and "देश का क्या हाल" == res1["text"]
    # nonsense mixed token with no repair is dropped, the sentence stays readable
    res2 = {"words": _words(["देश", "का", "क\u0e01\u0e01", "हाल"])}
    tc.cleanup_result(res2)
    assert "देश का हाल" == res2["text"]


def test_phrase_fix_and_unknown_word_dropped():
    res = {"words": _words(["मुझे", "से", "कुछ", "लोगों", "ने", "सवाल", "पूछा", "नेतातांत्रिक", "देशों"])}
    tc.cleanup_result(res)
    assert "मुझसे" in res["text"]
    assert "मुझे से" not in res["text"]
    assert "नेतातांत्रिक" not in res["text"]
    assert "देशों" in res["text"]


def test_low_confidence_function_word_is_kept_and_reported():
    words = _words(["यह", "सिर्फ", "ही", "बात"], p=0.9)
    words[2]["p"] = 0.25
    res = {"words": words}
    rep = tc.cleanup_result(res)
    assert "ही" in res["text"]
    assert any(x["w"] == "ही" for x in rep["low_confidence"])


def test_masked_word_is_untouched():
    res = {"words": _words(["यह", "गा****", "बात", "है"])}
    tc.cleanup_result(res)
    assert "गा****" in res["text"]


def test_sanitize_text_fixes_card_text_and_keeps_credit():
    assert tc.sanitize_text("ऐसी क्रांटी चाहिई सविधान") == "ऐसी क्रांति चाहिए संविधान"
    assert tc.sanitize_text("भारत के हर नागरिक तक जगुरुक्त") == "भारत के हर नागरिक तक जागरूकता"
    credit = "स्रोत: StartupStockPhotos / pixabay — Pixabay Content License"
    assert tc.sanitize_text(credit) == credit


def test_trust_scan_flags_untrusted_and_lists_low_confidence():
    words = _words(["भारत", "में", "भ्रष्टाचार", "ही", "है"], p=0.9)
    words[3]["p"] = 0.31
    scan = tc.trust_scan(["भारत में भ्रष्टाचार ही है"], words, terms=["भ्रष्टाचार"])
    assert scan["ok"] is True
    assert [x["word"] for x in scan["low_confidence"]] == ["ही"]
    bad = tc.trust_scan(["ऐसी क्रांटी चाहिई ब्रष்்டचर"], words, terms=["भ्रष्टाचार"])
    assert bad["ok"] is False
    assert {x["word"] for x in bad["untrusted"]} >= {"क्रांटी", "चाहिई", "ब्रष்்டचर"}


def test_glossary_seed_carries_topic_terms():
    words = _words(["भारत", "में", "भष्टाचार", "और", "संमिदान", "देशों", "में", "भ्रष्टाचार"])
    terms = tc.seed_glossary_terms(words)
    assert "भ्रष्टाचार" in terms and "संविधान" in terms


def test_numbers_keep_new_counters():
    assert normalize_numbers("पिछले चार वर्षों से") == "पिछले 4 वर्षों से"
    assert "1 आदत" in normalize_numbers("अब सिर्फ एक आदत नहीं")


def test_transition_single_source_gate(tmp_path):
    from transitions import transition_gates
    good = {"count_used": 2, "types": ["punch", "flash"],
            "window": {"single_source": {"ok": True, "checked": 12, "min_score": 0.97,
                                         "threshold": 0.88, "frames": []}}}
    p = tmp_path / "transitions.json"
    p.write_text(json.dumps(good), encoding="utf-8")
    state = {"artifacts": {"transitions": str(tmp_path / "transitioned.mp4")},
             "stages": {"transitions": {"sidecar": str(p)}}}
    gate = transition_gates(state)
    assert gate[0]["id"] == "transition_single_source" and gate[0]["status"] == "pass"
    bad = {"count_used": 2, "types": ["punch", "flash"],
           "window": {"single_source": {"ok": False, "checked": 12, "min_score": 0.21,
                                        "threshold": 0.88,
                                        "frames": [{"cut": 1, "ok": False, "score": 0.21}]}}}
    p.write_text(json.dumps(bad), encoding="utf-8")
    gate = transition_gates(state)
    assert gate[0]["status"] == "fail"
    missing = {"count_used": 1, "window": {"black": 0}}
    p.write_text(json.dumps(missing), encoding="utf-8")
    assert transition_gates(state)[0]["status"] == "fail"


def test_sfx_word_lift_detects_masking_and_ignores_pauses():
    import numpy as np
    from audio import sfx_word_lift
    sr = 48000
    t = np.arange(sr * 2) / sr
    ref = 0.2 * np.sin(2 * np.pi * 220 * t)
    out = ref.copy()
    # add an effect 0.6..1.0 s: +6 dB in that span
    a, b = int(0.6 * sr), int(1.0 * sr)
    out[a:b] = ref[a:b] + (ref[a:b] * 2.0)
    words = [(0.7, 0.9)]
    row = sfx_word_lift(ref, out, sr, 0.6, 0.4, words)
    assert row["word_windows"] > 0 and row["word_lift_db"] > 5.0 and row["word_mask_ok"] is False
    # same effect, but the word is outside the effect span: no spoken window
    row2 = sfx_word_lift(ref, out, sr, 0.6, 0.4, [(1.5, 1.7)])
    assert row2["word_lift_db"] is None and row2["word_mask_ok"] is True
