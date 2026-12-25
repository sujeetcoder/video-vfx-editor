"""Caption presets, animated ASS output and transcript-driven motion cards."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import caption  # noqa: E402
import check  # noqa: E402
from _motioncards import MIN_SECONDS, build_cards, cards_ass  # noqa: E402


def words(*items):
    return [{"w": w, "s": s, "e": e} for w, s, e in items]


def test_every_preset_file_loads_with_the_same_keys():
    presets = caption.available_presets()
    assert {"shorts-pop", "minimal", "bold-yellow"} <= set(presets)
    for name in presets:
        data = caption.load_preset(name)
        for key in caption.PRESET_KEYS:
            assert key in data, (name, key)
        assert data["max_chars"] <= 30
        assert data["pop_ms"] <= 200


def test_legacy_style_names_still_resolve():
    assert caption.load_preset("bold-pop")["name"] == "shorts-pop"
    assert caption.load_preset("clean")["name"] == "minimal"


def test_a_missing_preset_is_an_error_with_a_fix():
    try:
        caption.load_preset("nope")
    except Exception as exc:  # InvalidInput
        assert "not found" in str(exc)
    else:
        raise AssertionError("a missing preset must not load")


def test_three_or_four_words_and_under_thirty_chars():
    long_words = words(*[(f"शब्द{i}", i, i + 0.4) for i in range(12)])
    lines = caption.chunk_words(long_words, 30, 2, 4)
    assert lines
    for line in lines:
        assert 2 <= len(line) <= 4 or len(lines) == 1
        assert caption.line_width(line) <= 30


def test_ass_has_a_highlight_a_pop_and_no_box():
    style = caption.load_preset("shorts-pop")
    line = words(("भारत", 0.0, 0.4), ("में", 0.4, 0.8), ("भ्रष्टाचार", 0.8, 1.5))
    ass = caption.build_ass([line], 1920, 1080, style, "bottom", "hi")
    assert "Style: VBOX" not in ass
    assert not caption.ass_style_has_box(ass)
    assert chr(92) + "blur" in ass                      # soft dark halo, not a box
    assert chr(92) + "k40" in ass                     # per-word karaoke timing
    assert "fscx88" in ass and chr(92) + "t(0,150," in ass   # 0.15 s pop-in
    assert "Dialogue: 0," in ass and "Dialogue: 1," in ass
    assert "Noto Sans Devanagari" in ass


def test_every_preset_has_no_backing_box():
    for name in caption.available_presets():
        data = caption.load_preset(name)
        assert int((data.get("backing") or {}).get("padding") or 0) == 0, name
        ass = caption.build_ass([words(("शब्द", 0.0, 0.5))], 1920, 1080, data, "bottom", "hi")
        assert not caption.ass_style_has_box(ass), name
        assert "VBOX" not in ass, name


def test_caption_rect_stays_inside_the_safe_area():
    style = caption.load_preset("shorts-pop")
    line = words(("भारत", 0.0, 0.4), ("में", 0.4, 0.8))
    font = caption.caption_font_px(1920, 1080, style["size_pct"])
    rect = caption.line_rect(line, 1920, 1080, font, "bottom",
                             style["margin_bottom_pct"], style["backing"]["padding"])
    assert rect["y"] + rect["h"] <= 1080 - int(1080 * 0.08)
    assert rect["x"] >= int(1920 * 0.06)


def test_a_small_false_face_beside_a_real_face_is_dropped():
    real = {"t": 61.04, "x": 510, "y": 30, "w": 456, "h": 456}
    hand = {"t": 61.04, "x": 796, "y": 702, "w": 192, "h": 192}
    two_real = {"t": 10.0, "x": 100, "y": 100, "w": 300, "h": 300}
    two_real_b = {"t": 10.0, "x": 900, "y": 120, "w": 280, "h": 280}
    kept = caption.filter_face_boxes([real, hand, two_real, two_real_b])
    assert real in kept and two_real in kept and two_real_b in kept
    assert hand not in kept


def test_face_overlap_is_measured_in_pixels():
    band = {"x": 600, "y": 800, "w": 600, "h": 80}
    assert caption.rect_overlap(band, {"x": 610, "y": 790, "w": 100, "h": 100}) > 0
    assert caption.rect_overlap(band, {"x": 0, "y": 100, "w": 100, "h": 100}) == 0


def test_cards_come_from_the_transcript_and_keep_their_limits():
    transcript = {"words": words(("नमस्कार", 0.4, 0.9)), 
                  "segments": [{"s": 0.0, "e": 8.0, "text": "भारत में भ्रष्टाचार अब एक आदत नहीं है"},
                               {"s": 30.0, "e": 33.0, "text": "40 लाख लोगों ने यह देखा"}]}
    cards = build_cards(transcript, 73.0)
    assert 1 <= len(cards) <= 3
    for card in cards:
        assert MIN_SECONDS - 0.1 <= card["end"] - card["start"] <= 3.1
        assert card["text"]
    kinds = {c["type"] for c in cards}
    assert "lower-third" in kinds and "end-card" in kinds
    assert "stat-callout" in kinds          # the transcript says 40
    assert cards[0]["start"] > 0.0          # driven by the first spoken word


def test_no_number_means_no_stat_card():
    transcript = {"words": words(("नमस्कार", 0.4, 0.9)),
                  "segments": [{"s": 0.0, "e": 4.0, "text": "भारत में भ्रष्टाचार"}]}
    cards = build_cards(transcript, 40.0)
    assert all(c["type"] != "stat-callout" for c in cards)


def test_cards_ass_animates():
    cards = build_cards({"words": words(("नमस्कार", 0.4, 0.9)),
                         "segments": [{"s": 0.0, "e": 4.0, "text": "भारत में भ्रष्टाचार"}]}, 40.0)
    ass = cards_ass(cards, 1920, 1080, "Noto Sans Devanagari")
    assert "PlayResX: 1920" in ass
    assert "fad(" in ass and "fscx" in ass


def test_a_long_hindi_title_is_kept_whole_and_wrapped_to_two_lines():
    from _motioncards import title_from_transcript, wrap_card_lines, card_text_ass
    long_title = "भारत में भ्रष्टाचार अब सिर्फ एक आदत नहीं रह गया है और यह बदलना चाहिए"
    tr = {"words": [], "segments": [{"s": 0.0, "e": 6.0, "text": long_title + "। अगला वाक्य"}]}
    title = title_from_transcript(tr)
    assert title == long_title                     # first sentence whole, no cut at 34 chars
    lines = wrap_card_lines(title, 40, 2)
    assert len(lines) == 2 and " ".join(lines) == long_title
    body, lines2 = card_text_ass(title, 1920, 62)
    assert chr(92) + "N" in body and len(lines2) == 2
    narrow, _ = card_text_ass(title, 1080, 111)
    assert "{" + chr(92) + "fs" in narrow   # portrait shrinks the font to fit


def test_flat_end_card_has_a_panel_and_sits_above_the_caption_band():
    cards = build_cards({"words": words(("नमस्कार", 0.4, 0.9)),
                         "segments": [{"s": 0.0, "e": 4.0, "text": "भारत में भ्रष्टाचार अब एक आदत नहीं है"}]}, 40.0)
    ass = cards_ass(cards, 1920, 1080, "Noto Sans Devanagari")
    ec = next(ln for ln in ass.splitlines() if ln.startswith("Style: EC,"))
    fields = ec.split(",")
    assert fields[15] == "3"                  # BorderStyle 3: opaque box behind the text
    assert fields[18] == "2"                  # bottom-centre
    assert int(fields[21]) > int(1080 * 0.25)  # MarginV keeps it above the caption band
    assert "&H260C1220" in ec                  # soft dark panel colour


def test_word_accuracy_matches_the_fixture_math():
    assert check.norm_tokens("है। नहीं॥") == ["है", "नहीं"]
    assert check.word_accuracy(["a", "b"], ["a", "b"])["accuracy"] == 1.0
    assert check.word_accuracy(["a", "b"], ["a", "x"])["accuracy"] == 0.5
    assert check.word_accuracy([], [])["accuracy"] == 0.0


def test_the_fixture_has_thirty_words():
    import json
    data = json.loads((ROOT / "tests" / "fixtures" / "hindi_30_words.json").read_text(encoding="utf-8"))
    assert data["count"] == 30
    assert len(data["words"]) == 30
