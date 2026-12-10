"""b-roll placement, geometry and credits, without the network."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import broll  # noqa: E402

PLAN = {"captions": {"safe_zone": {"bottom_pct": 8, "top_pct": 8}},
        "output": {"width": 1920, "height": 1080, "aspect": "16:9"}}


def seg(s, e, text):
    return {"s": s, "e": e, "text": text}


def test_panel_stops_above_the_caption_band():
    rect = broll.panel_rect(1920, 1080, PLAN)
    band = broll.caption_band(rect, 1920, 1080)
    assert band["y"] == rect["band_top"]
    assert rect["y"] + rect["h"] <= rect["band_top"]
    assert broll.overlaps(rect, band) == 0
    # inside the side and top margins too
    assert rect["x"] >= 1920 * 0.06 - 1
    assert rect["y"] >= 1080 * 0.04 - 1


def test_panel_overlap_is_measured_in_pixels():
    a = {"x": 0, "y": 0, "w": 100, "h": 50}
    assert broll.overlaps(a, {"x": 90, "y": 40, "w": 100, "h": 50}) == 100
    assert broll.overlaps(a, {"x": 200, "y": 0, "w": 10, "h": 10}) == 0


def test_a_sentence_that_names_a_thing_earns_broll():
    hits = broll.sentence_hits("मैं बाजार गया और 40 रुपये दिये")
    assert any("market" in h for h in hits)
    assert any("40" in h for h in hits)
    assert broll.sentence_hits("मुझे लगा कि यह सही है") == []


def test_search_queries_drop_abstract_words():
    # 'mission' is not something you can photograph
    queries = broll.search_queries("मेरा मिशन है भारत के हर नागरिक तक पहुंचना")
    assert queries
    assert all("mission" not in q for q in queries)


def test_inserts_are_one_per_ten_seconds_and_inside_the_sentence():
    segs = [seg(2, 6, "गांव में बाजार और किसान"),
            seg(8, 12, "सड़क और पानी की समस्या"),
            seg(14, 18, "स्कूल और अस्पताल बहुत दूर"),
            seg(40, 44, "बिजली और पैसा दोनों कम")]
    slots, skipped = broll.plan_inserts(segs, PLAN, 60.0, 6)
    assert len(slots) == 3          # 8, 14 and 40 are too close to the one before
    starts = [s["start"] for s in slots]
    assert starts == sorted(starts)
    for a, b in zip(slots, slots[1:]):
        assert b["start"] - a["end"] >= 0.0
    for s in slots:
        assert 1.5 <= s["dur"] <= 4.0
        assert s["end"] <= 60.0
    assert skipped and all("why" in s for s in skipped)


def test_an_abstract_talk_gets_no_broll():
    segs = [seg(2, 8, "मुझे लगा कि यह सही बात है"),
            seg(10, 16, "मैं चाहता हूं कि सब समझें")]
    slots, skipped = broll.plan_inserts(segs, PLAN, 60.0, 6)
    assert slots == []
    assert skipped


def test_count_zero_means_off():
    segs = [seg(2, 8, "गांव में बाजार और किसान")]
    assert broll.plan_inserts(segs, PLAN, 60.0, 0) == ([], [])


def test_clip_fit_prefers_a_short_clip_named_after_the_query():
    media = {"duration": 8.0, "width": 1920, "height": 1080}
    good = broll.clip_fit({"title": "village market street"}, "village market", media)
    weak = broll.clip_fit({"title": "artemis mission"}, "village market", media)
    long_clip = broll.clip_fit({"title": "village market lecture"},
                               "village market", {**media, "duration": 900.0})
    assert good >= 3 > weak
    assert long_clip < good


def test_a_talking_head_title_is_not_footage():
    assert not broll.relevant({"title": "Anti-Corruption Evidence seminar"}, "corruption")
    assert broll.relevant({"title": "Anti-corruption rally 1492"}, "corruption")


def test_credits_say_when_no_credit_is_needed():
    items = broll.credit_items([
        {"title": "Rally", "creator": "A. Person", "source": "https://example.org/a",
         "provider": "wikimedia", "license": "cc by 4.0", "license_url": "https://cc.org",
         "credit_required": True, "start": 10.0, "query": "corruption"},
        {"title": "Street", "creator": "B. Person", "source": "https://example.org/b",
         "provider": "nasa", "license": "public domain (NASA)", "license_url": "https://nasa.gov",
         "credit_required": False, "start": 20.0, "query": "India"},
    ])
    text = broll.credits_text(items, "out.mp4")
    assert "credit required" in text
    assert "no credit required" in text
    assert "https://example.org/a" in text
    assert all(i["author"] for i in items)
