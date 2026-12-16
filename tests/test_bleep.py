"""Social-media safe mode: word list, whole-word matching, masks."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _bleep as b  # noqa: E402

WORDS = ROOT / "styles" / "wordlist" / "badwords.txt"


def test_wordlist_file_is_plain_text_with_comments_and_three_scripts():
    text = WORDS.read_text(encoding="utf-8")
    assert "#" in text
    wl = b.load_words(WORDS)
    assert "बलात्कार" in wl.values() and "balatkar" in wl.values() and "rape" in wl.values()
    assert "murder" in wl.values() and "मर्डर" in wl.values()
    assert "sex" in wl
    assert all(not w.startswith("#") for w in wl.values())


def test_mask_is_first_letter_plus_asterisks_both_scripts():
    assert b.mask_from("murder") == "m*****"
    assert b.mask_from("sex") == "s**"
    assert b.mask_from("बलात्कार").startswith("ब")
    assert set(b.mask_from("बलात्कार")[1:]) == {"*"}
    wl = b.load_words(WORDS)
    assert b.mask_token("Sex,", wl) == "S**,"
    assert b.mask_token("भ्रष्टाचार", wl) is None


def test_whole_word_only_leaves_compound_words_alone():
    wl = b.load_words(WORDS)
    words = [
        {"w": "murder", "s": 1.0, "e": 1.3},
        {"w": "murderer", "s": 1.4, "e": 1.9},
        {"w": "sexism", "s": 2.0, "e": 2.4},
        {"w": "Sex,", "s": 2.5, "e": 2.8},
        {"w": "मर्डरवादी", "s": 3.0, "e": 3.5},
        {"w": "मर्डर", "s": 3.6, "e": 3.9},
        {"w": "बलात्कारी", "s": 4.0, "e": 4.4},
        {"w": "बलात्कार", "s": 4.5, "e": 5.0},
    ]
    hits, compounds = b.find_hits(words, wl)
    assert [b.normalize(h["word"]) for h in hits] == ["murder", "sex", "मर्डर", "बलात्कार"]
    assert {b.normalize(c["word"]) for c in compounds} == {"murderer", "sexism", "मर्डरवादी", "बलात्कारी"}
    assert hits[0]["mute"] == [0.95, 1.35]          # 0.05 s slack on each side
    assert hits[0]["masked"] == "m*****"


def test_fixture_transcript_has_no_list_word():
    import json
    fixture = json.loads((ROOT / "tests" / "fixtures" / "hindi_30_words.json").read_text(encoding="utf-8"))
    wl = b.load_words(WORDS)
    hits, _ = b.find_hits([{"w": w, "s": i, "e": i + 0.5} for i, w in enumerate(fixture["words"])], wl)
    assert hits == []


def test_edge_punctuation_is_kept_around_the_mask():
    wl = b.load_words(WORDS)
    assert b.mask_token("(murder)", wl) == "(m*****)"
    assert b.mask_token("मर्डर।", wl) == "म****।"
