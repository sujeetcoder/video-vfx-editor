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


def test_hindi_word_list_check_flags_bad_tokens():
    vocab = asr.trusted_vocab({"words": [
        {"w": "चुका", "p": 0.97}, {"w": "चुका", "p": 0.95},
        {"w": "जनता", "p": 0.93}, {"w": "जनता", "p": 0.96}]})
    assert asr.is_devanagari_word("भारत")
    assert not asr.is_devanagari_word("कुچ")           # mixed script from the decoder
    assert asr.word_list_hit("चोका", vocab) == ("near", "चुका")
    assert asr.word_list_hit("जंता", vocab) == ("near", "जनता")
    assert asr.word_list_hit("भारत", vocab)[0] == "ok"
    assert asr.word_list_hit("अ", vocab)[0] == "short"


def test_low_confidence_near_miss_snaps_to_a_word_the_speaker_uses():
    result = {"words": [
        {"w": "चुका", "p": 0.97}, {"w": "चुका", "p": 0.95},
        {"w": "जनता", "p": 0.93}, {"w": "जनता", "p": 0.96},
        {"w": "चोका", "p": 0.74}, {"w": "जंता", "p": 0.79},
        {"w": "पूछा", "p": 0.87}, {"w": "तक", "p": 0.72}],
        "segments": [{"s": 0, "e": 3, "text": "चुका जनता चोका जंता पूछा तक"}]}
    fixed, changed = asr.snap_to_word_list(result)
    got = [w["w"] for w in fixed["words"]]
    assert got[4] == "चुका" and got[5] == "जनता"
    assert got[6] == "पूछा" and got[7] == "तक"          # real words stay untouched
    assert {c["from"] for c in changed} == {"चोका", "जंता"}


def test_second_pass_keeps_only_words_the_word_list_accepts(monkeypatch):
    result = {"words": [
        {"w": "एख", "s": 2.5, "e": 2.8, "p": 0.49, "low": True},
        {"w": "बन", "s": 2.9, "e": 3.2, "p": 0.9}, {"w": "बन", "s": 2.9, "e": 3.2, "p": 0.9}],
        "segments": []}
    monkeypatch.setattr(asr, "load_model", lambda *a, **k: object())
    # fresh timings are relative to the clip that starts at 2.5 - 1.4 = 1.1 s
    # a fresh decode that returns a non-word must not replace the old token
    monkeypatch.setattr(asr, "decode_span", lambda *a, **k: {
        "words": [{"w": "सिस्ठम", "s": 1.4, "e": 1.7, "p": 0.63}], "segments": []})
    healed = asr.heal_low_confidence(result, None, "hi", "tiny", {}, "", "tuned", None, 6.0)
    assert healed == [] and result["words"][0]["w"] == "एख"
    # a fresh decode that returns a clean Hindi word is taken
    monkeypatch.setattr(asr, "decode_span", lambda *a, **k: {
        "words": [{"w": "एक", "s": 1.4, "e": 1.7, "p": 0.81}], "segments": []})
    healed2 = asr.heal_low_confidence(result, None, "hi", "tiny", {}, "", "tuned", None, 6.0)
    assert healed2 and result["words"][0]["w"] == "एक"
