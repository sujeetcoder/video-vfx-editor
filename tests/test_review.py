"""Caption review: plain-text review file, safe edits, word timing rebuild."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _bleep as b  # noqa: E402
import _review as rv  # noqa: E402
import forge  # noqa: E402
from _contract import InvalidInput  # noqa: E402
from caption import lines_from_review  # noqa: E402

WORDS = ROOT / "styles" / "wordlist" / "badwords.txt"


def lines_fixture():
    return [
        [{"w": "The", "s": 0.0, "e": 0.3}, {"w": "report", "s": 0.3, "e": 0.7},
         {"w": "said", "s": 0.7, "e": 1.0}],
        [{"w": "बात", "s": 1.0, "e": 1.3}, {"w": "और", "s": 1.3, "e": 1.6}],
        [{"w": "last", "s": 1.6, "e": 1.9}, {"w": "line", "s": 1.9, "e": 2.4}],
    ]


def originals():
    return [{"s": float(ln[0]["s"]), "e": float(ln[-1]["e"]), "words": ln} for ln in lines_fixture()]


def test_review_file_is_plain_utf8_one_row_per_line_with_readable_devanagari():
    text = rv.build_review(lines_fixture())
    assert "बात और" in text
    assert "\\u" not in text
    assert "\r" not in text
    rows = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
    assert len(rows) == 3
    assert rows[0] == "00:00:00,000 --> 00:00:01,000 | The report said"
    assert rows[1] == "00:00:01,000 --> 00:00:01,600 | बात और"


def test_comments_and_blank_lines_are_ignored_and_round_trip():
    text = rv.build_review(lines_fixture())
    rows = rv.parse_review(text)
    assert [r["text"] for r in rows] == ["The report said", "बात और", "last line"]
    assert all(not r["drop"] for r in rows)


def test_spelling_change_keeps_each_word_time():
    text = rv.build_review(lines_fixture()).replace("The report said", "A REPORT said")
    rebuilt = rv.rebuild_words(rv.parse_review(text), originals())
    l0 = [w for w in rebuilt["words"] if w["line"] == 0]
    assert [w["w"] for w in l0] == ["A", "REPORT", "said"]
    assert [(w["s"], w["e"]) for w in l0] == [(0.0, 0.3), (0.3, 0.7), (0.7, 1.0)]
    assert rebuilt["lines"][0]["status"] == "respell"
    assert any("line 7" in n and "word times kept" in n for n in rebuilt["report"]["notes"])


def test_new_word_count_spreads_words_evenly_over_the_line_span():
    text = rv.build_review(lines_fixture()).replace("The report said", "The big report now said it")
    rebuilt = rv.rebuild_words(rv.parse_review(text), originals())
    l0 = [w for w in rebuilt["words"] if w["line"] == 0]
    assert [w["w"] for w in l0] == ["The", "big", "report", "now", "said", "it"]
    assert l0[0]["s"] == 0.0 and l0[-1]["e"] == 1.0
    for a, c in zip(l0, l0[1:]):
        assert a["e"] == c["s"]
    spans = [w["e"] - w["s"] for w in l0]
    assert max(spans) - min(spans) <= 0.002
    assert rebuilt["lines"][0]["status"] == "respread"
    assert rebuilt["lines"][0]["delta"] == 3
    assert any("word count 3 -> 6" in n for n in rebuilt["report"]["notes"])


def test_empty_text_drops_the_line_and_names_it():
    text = rv.build_review(lines_fixture()).replace("| last line", "|")
    rebuild = rv.rebuild_words(rv.parse_review(text), originals())
    assert rebuild["report"]["dropped"] == 1
    assert [ln["text"] for ln in rebuild["lines"]] == ["The report said", "बात और"]
    assert any("dropped (empty text), removed 2 word(s)" in n for n in rebuild["report"]["notes"])


def test_removed_row_is_reported_not_silent():
    text = rv.build_review(lines_fixture())
    rows = [ln for ln in text.splitlines() if not ln.startswith("00:00:01,600")]
    rebuild = rv.rebuild_words(rv.parse_review("\n".join(rows)), originals())
    assert rebuild["report"]["missing"] == 1
    assert any("has no row" in n and "last line" in n for n in rebuild["report"]["notes"])


def test_retimed_line_uses_its_new_times():
    text = rv.build_review(lines_fixture()).replace(
        "00:00:01,600 --> 00:00:02,400", "00:00:01,600 --> 00:00:03,000")
    rebuilt = rv.rebuild_words(rv.parse_review(text), originals())
    l2 = [w for w in rebuilt["words"] if w["line"] == 2]
    assert [w["w"] for w in l2] == ["last", "line"]
    assert l2[0]["s"] == 1.6 and abs(l2[-1]["e"] - 3.0) < 1e-6
    assert rebuilt["lines"][2]["status"] == "retimed"


def test_bad_time_names_the_line_and_stops():
    text = rv.build_review(lines_fixture()).replace("00:00:01,000 --> 00:00:01,600", "00:00:0X,000 --> 00:00:01,600")
    with pytest.raises(InvalidInput) as err:
        rv.parse_review(text)
    assert "line 8" in err.value.detail and "bad time" in err.value.detail


def test_end_before_start_names_the_line():
    text = rv.build_review(lines_fixture()).replace("00:00:00,000 --> 00:00:01,000", "00:00:01,000 --> 00:00:00,200")
    with pytest.raises(InvalidInput) as err:
        rv.parse_review(text)
    assert "line 7" in err.value.detail and "not after" in err.value.detail


def test_slightly_overlapping_asr_lines_are_left_as_they_came():
    words = [{"w": "one", "s": 0.0, "e": 0.8}, {"w": "two", "s": 0.6, "e": 1.2}]
    text = rv.build_review([[words[0]], [words[1]]])
    rows = rv.parse_review(text)
    assert [(r["s"], r["e"]) for r in rows] == [(0.0, 0.8), (0.6, 1.2)]


def test_malformed_row_names_the_line():
    text = rv.build_review(lines_fixture()) + "this is not a caption row\n"
    with pytest.raises(InvalidInput) as err:
        rv.parse_review(text)
    assert "line 10" in err.value.detail and "cannot read" in err.value.detail


def test_forge_stage_order_and_commands_put_review_before_bleep_and_burn():
    stages = forge.EDIT_STAGES
    assert stages.index("captions") < stages.index("review") < stages.index("bleep") < stages.index("caption")
    assert stages.index("captions") > stages.index("sfx")
    assert "captions" not in forge.CLIP_STAGES
    assert forge.stage_command({"artifacts": {}}, "captions") == "python scripts/review.py --build"
    assert forge.stage_command({"artifacts": {}}, "review") == "python scripts/review.py --apply"


def test_hand_typed_list_word_is_hit_masked_and_keeps_line_breaks():
    wl = b.load_words(WORDS)
    text = rv.build_review(lines_fixture()).replace("| last line", "| last murder")
    rebuilt = rv.rebuild_words(rv.parse_review(text), originals())
    hits, _ = b.find_hits(rebuilt["words"], wl)
    assert [h["word"] for h in hits] == ["murder"]
    assert hits[0]["masked"] == "m*****"
    masked = [dict(w, w=b.mask_token(w["w"], wl) or w["w"]) for w in rebuilt["words"]]
    lines = lines_from_review(masked)
    assert len(lines) == 3
    assert lines[2][1]["w"] == "m*****"
    assert lines[2][1]["s"] == 1.9 and lines[2][1]["e"] == 2.4


def test_zero_length_word_still_builds_a_valid_review_row():
    # awareness ASR produced one healed word with s == e (66.77): the review file
    # used to come out with a row whose end equals its start, and --apply refused it.
    lines = [[{"w": "करने", "s": 66.77, "e": 66.77}],
             [{"w": "वाला", "s": 66.77, "e": 67.03}]]
    text = rv.build_review(lines)
    rows = rv.parse_review(text)
    assert len(rows) == 2
    assert rows[0]["e"] > rows[0]["s"]
    assert rows[0]["e"] == pytest.approx(66.82)
    orig = [{"s": 66.77, "e": 66.77, "words": [{"w": "करने", "s": 66.77, "e": 66.77}]}]
    out = rv.rebuild_words(rows, orig)
    assert all(w["e"] > w["s"] for w in out["words"])


def test_asr_fix_zero_words_gives_a_short_span():
    import asr
    res = {"words": [{"w": "a", "s": 1.0, "e": 1.4}, {"w": "करने", "s": 66.77, "e": 66.77}]}
    fixed = asr.fix_zero_words(res)
    assert fixed == ["करने"]
    assert res["words"][1]["e"] == pytest.approx(66.82)
    assert asr.fix_zero_words(res) == []
