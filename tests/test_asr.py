"""ASR text repair: glossary files, fuzzy term fixing, confidence flags."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import asr  # noqa: E402


def test_a_txt_glossary_holds_terms_and_wrong_spellings(tmp_path):
    path = tmp_path / "glossary.txt"
    path.write_text("# names and terms\nभ्रष्टाचार\nब्रष्टचार => भ्रष्टाचार\n"
                    "नागरिक\nसिषटम = सिस्टम\n", encoding="utf-8")
    gloss = asr.load_glossary(path)
    assert "भ्रष्टाचार" in gloss["terms"] and "नागरिक" in gloss["terms"]
    assert gloss["fixes"]["ब्रष्टचार"] == "भ्रष्टाचार"
    assert gloss["fixes"]["सिषटम"] == "सिस्टम"
    assert "भ्रष्टाचार" in gloss["terms"]          # the right side is a term too


def test_a_missing_glossary_is_not_an_error(tmp_path):
    gloss = asr.load_glossary(tmp_path / "nope.txt")
    assert gloss == {"terms": [], "fixes": {}}


def test_one_letter_miss_becomes_the_term():
    result = {"words": [{"w": "ब्रष्टचार", "p": 0.5}, {"w": "सिषटम", "p": 0.4},
                        {"w": "और", "p": 0.9}],
              "segments": [{"s": 0, "e": 1, "text": "ब्रष्टचार और सिषटम"}]}
    fixed, changed = asr.correct_terms(result, ["भ्रष्टाचार", "सिस्टम"])
    assert [w["w"] for w in fixed["words"]][:2] == ["भ्रष्टाचार", "सिस्टम"]
    assert fixed["segments"][0]["text"].startswith("भ्रष्टाचार")
    assert {c["to"] for c in changed} == {"भ्रष्टाचार", "सिस्टम"}


def test_a_real_word_next_to_a_term_is_left_alone():
    result = {"words": [{"w": "समाज", "p": 0.8}], "segments": [{"s": 0, "e": 1, "text": "समाज"}]}
    fixed, changed = asr.correct_terms(result, ["समाचार"])
    assert fixed["words"][0]["w"] == "समाज"
    assert changed == []


def test_a_punctuation_mark_does_not_stop_the_fix():
    result = {"words": [{"w": "भ्रष्टाचार।", "p": 0.6}], "segments": []}
    fixed, _ = asr.correct_terms(result, ["भ्रष्टाचार"])
    assert fixed["words"][0]["w"] == "भ्रष्टाचार।"


def test_the_topic_prompt_uses_the_speakers_own_long_words():
    result = {"segments": [{"s": 0, "e": 1, "text": "भारत में भ्रष्टाचार बहुत है"},
                           {"s": 1, "e": 2, "text": "भ्रष्टाचार को खत्म करें"}]}
    prompt = asr.topic_prompt(result)
    assert "भ्रष्टाचार" in prompt
    assert "है" not in prompt            # too short to be a topic word


def test_expressions_are_checked_before_a_download():
    # the rule lives in broll; this pins the constants asr and broll share
    assert asr.LOW_CONFIDENCE == 0.6
    assert set(asr.PROFILES) == {"baseline", "tuned"}
    assert asr.PROFILES["tuned"]["beam_size"] == 5
    assert isinstance(asr.PROFILES["tuned"]["temperature"], list)
