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


def test_every_insert_covers_the_whole_frame():
    rect = broll.frame_rect(1920, 1080)
    assert rect == {"x": 0, "y": 0, "w": 1920, "h": 1080}
    chain = broll.cover_chain(1920, 1080, 30)
    # cover, then crop: no letterbox and no squeeze, ever
    assert "force_original_aspect_ratio=increase" in chain
    assert "crop=1920:1080" in chain


def test_circle_mask_has_a_soft_edge(tmp_path):
    mask = broll.circle_mask(tmp_path / "m.png", 400, soft_px=3)
    soft = broll.mask_softness(mask)
    assert mask.is_file()
    assert soft["soft"] is True and soft["edge_pixels"] >= 2
    assert soft["max_alpha"] == 255


def test_hero_move_starts_centre_and_ends_centre():
    expr = broll.hero_x_expr(1920, 1080, 2.8, ease=0.4)
    centre = (1920 - 1080) // 2
    left = int(1920 * 0.06)
    assert expr.startswith(f"if(lt(t,0.400),lerp({centre},{left},")
    assert f"lerp({left},{centre}," in expr           # and back again at the end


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


def test_a_place_name_alone_is_not_a_fit():
    # the Coast Guard ship was picked for "reach every citizen" because the title
    # held the word "India". It must fail now.
    concepts = broll.sentence_concepts("मेरा मिशन है भारत के हर नागरिक तक पहुंचाना")
    verdict = broll.fit_item({"title": "File:Indian Coast Guard.webm", "categories": []}, concepts)
    assert not verdict["ok"]
    assert "place" in verdict["matched"]
    assert verdict["place_only"]
    assert "place or number cannot support a pick" in verdict["reason"]


def test_three_content_matches_with_a_real_noun_pass():
    concepts = broll.sentence_concepts("भारत में भ्रष्टाचार के खिलाफ नारेबाजी")
    item = {"title": "Anti-corruption protest with slogans in Delhi",
            "categories": ["Corruption in India"]}
    verdict = broll.fit_item(item, concepts)
    assert verdict["ok"], verdict["reason"]
    assert {"corruption", "protest", "slogan"} <= set(verdict["matched"])
    assert verdict["has_object_action"]
    assert verdict["fit"] >= broll.MIN_FIT_SCORE


def test_a_supporting_group_alone_is_not_enough():
    # people + a place name is not evidence about the thing the sentence names
    concepts = broll.sentence_concepts("मेरा मिशन है भारत के हर नागरिक तक पहुंचाना")
    verdict = broll.fit_item({"title": "Citizens walking in India", "categories": []}, concepts)
    assert not verdict["ok"]
    assert verdict["threshold"] == broll.MIN_FIT_SCORE
    assert not verdict["has_object_action"]
    assert "object/action" in verdict["reason"]


def test_a_bare_number_and_a_talk_title_are_rejected():
    concepts = broll.sentence_concepts("मैंने 4 वर्ष रिसर्च किया")
    only_number = broll.fit_item({"title": "Report 2019 photos"}, concepts)
    assert not only_number["ok"] or only_number["nouns"]
    talk = broll.fit_item({"title": "Anti-corruption research seminar", "categories": []},
                          broll.sentence_concepts("रिसर्च और सबूत"))
    assert not talk["ok"]
    assert "talk" in talk["reason"]


def test_the_title_noun_outweighs_a_category_only_match():
    concepts = broll.sentence_concepts("भारत में भ्रष्टाचार")
    in_title = broll.fit_item({"title": "Corruption files of India"}, concepts)
    in_category = broll.fit_item({"title": "Some office", "categories": ["Corruption in India"]},
                                 concepts)
    assert in_title["fit"] > in_category["fit"]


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


def test_a_foreign_mourning_clip_cannot_explain_corruption():
    # the exact clip that landed on the corruption line: right size, wrong event
    text = "भारत में भ्रष्टाचार के खिलाफ लड़ाई सिर्फ नारेबाजी से नहीं जीती जा सकती"
    concepts = broll.sentence_concepts(text)
    navalny = {"title": "File:Crowds in Belgrade Mourn Alexey Navalny - VOA News.webm",
               "categories": ["2024 in Serbia",
                              "Demonstrations and protests after the murder of Alexey Navalny"]}
    verdict = broll.fit_item(navalny, concepts, {"duration": 46.8})
    rel = broll.relevance(navalny, verdict, text)
    assert not rel["ok"], rel["reason"]
    assert rel["reason"]


def test_a_clip_from_another_country_is_rejected():
    text = "भारत में भ्रष्टाचार के खिलाफ पारदर्शन जरूरी है"
    concepts = broll.sentence_concepts(text)
    clip = {"title": "Corruption protest with documents in Moscow", "categories": []}
    verdict = broll.fit_item(clip, concepts)
    rel = broll.relevance(clip, verdict, text)
    assert not rel["ok"]
    assert "russia" in rel["reason"] and "india" in rel["reason"]


def test_a_generic_crowd_clip_is_rejected():
    text = "जनता भ्रष्टाचार के खिलाफ खड़ी है"
    concepts = broll.sentence_concepts(text)
    clip = {"title": "People standing in a crowd", "categories": []}
    verdict = broll.fit_item(clip, concepts)
    rel = broll.relevance(clip, verdict, text)
    assert not rel["ok"]
    assert "generic" in rel["reason"]


def test_an_indian_corruption_clip_still_passes():
    text = "भारत में भ्रष्टाचार के खिलाफ पारदर्शन जरूरी है"
    concepts = broll.sentence_concepts(text)
    clip = {"title": "Transparency documents on a Delhi office desk", "categories": []}
    verdict = broll.fit_item(clip, concepts)
    rel = broll.relevance(clip, verdict, text)
    assert rel["ok"], rel["reason"]
    assert "documents" in rel["reason"] or "office" in rel["reason"]


def test_spacing_checks_every_kept_slot_in_both_directions():
    # the later sentence has more hits, so it is ranked first; the earlier good
    # sentence 15 s before it must still be kept (10 s apart rule works both ways)
    segs = [seg(20, 27, "गांव में बाजार और किसान और सड़क"),
            seg(35, 41, "स्कूल और अस्पताल और बिजली और पैसा")]
    slots, skipped = broll.plan_inserts(segs, PLAN, 70.0, 2)
    assert [s["start"] for s in slots] == [20, 35]
    assert not any("too close" in s["why"] for s in skipped)
    close = [seg(35, 41, "स्कूल और अस्पताल और बिजली और पैसा"),
             seg(40, 46, "गांव में बाजार और किसान और सड़क")]
    slots2, skipped2 = broll.plan_inserts(close, PLAN, 70.0, 2)
    assert [s["start"] for s in slots2] == [35]
    assert any("too close" in s["why"] for s in skipped2)


def test_zero_broll_inserts_warns_but_does_not_fail_full_frame(tmp_path, monkeypatch):
    import check
    gates = check.broll_gates(tmp_path / "chroma.mp4",
                              {"inserts": [], "requested": 1, "share": 0.0,
                               "width": 1920, "height": 1080, "frame": {"w": 1920, "h": 1080}},
                              {"items": []}, 60.0)
    by = {g["id"]: g for g in gates}
    assert by["broll_count"]["status"] == "warn"
    assert "broll_full_frame" not in by
    assert not [g for g in gates if g["status"] == "fail"]
    monkeypatch.setattr(check, "run_cmd", lambda *a, **k: (0, ""))
    ins = {"rect": {"x": 0, "y": 0, "w": 1920, "h": 1080},
           "coverage": {"changed": 0.5, "edge_luma": 30.0, "content_fraction": 0.8, "edge_flatness": 0.4},
           "in": 5.0, "dur": 4.0, "title": "x", "license": "l", "license_url": "u",
           "source_url": "https://x", "url_status": 200, "provider": "pixabay"}
    gates2 = check.broll_gates(tmp_path / "chroma.mp4",
                               {"inserts": [ins], "requested": 1, "share": 0.1,
                                "width": 1920, "height": 1080, "frame": {"w": 1920, "h": 1080}},
                               {"items": [ins]}, 60.0)
    by2 = {g["id"]: g for g in gates2}
    assert by2["broll_full_frame"]["status"] == "fail"
    dark_full = dict(ins, coverage={"changed": 0.55, "edge_luma": 18.0,
                                    "content_fraction": 1.0, "edge_flatness": 0.0})
    gates3 = check.broll_gates(tmp_path / "chroma.mp4",
                               {"inserts": [dark_full], "requested": 1, "share": 0.1,
                                "width": 1920, "height": 1080, "frame": {"w": 1920, "h": 1080}},
                               {"items": [dark_full]}, 60.0)
    by3 = {g["id"]: g for g in gates3}
    assert by3["broll_full_frame"]["status"] == "pass"
    assert by3["broll_frame_change"]["status"] == "warn"
    # behind-presenter insert: the gate reads the signal outside the presenter mask
    behind = dict(ins, layout="behind-presenter",
                  coverage={"changed": 0.86, "changed_signal": 0.96,
                            "signal_region": "outside_presenter", "presenter_share": 0.34,
                            "edge_luma": 30.0, "content_fraction": 0.9, "edge_flatness": 0.4})
    gates4 = check.broll_gates(tmp_path / "chroma.mp4",
                               {"inserts": [behind], "requested": 1, "share": 0.1,
                                "width": 1920, "height": 1080, "frame": {"w": 1920, "h": 1080}},
                               {"items": [behind]}, 60.0)
    by4 = {g["id"]: g for g in gates4}
    assert by4["broll_frame_change"]["status"] == "pass"
    assert by4["broll_frame_change"]["value"]["regions"] == ["outside_presenter"]
    weak = dict(behind, coverage=dict(behind["coverage"], changed_signal=0.80))
    gates5 = check.broll_gates(tmp_path / "chroma.mp4",
                               {"inserts": [weak], "requested": 1, "share": 0.1,
                                "width": 1920, "height": 1080, "frame": {"w": 1920, "h": 1080}},
                               {"items": [weak]}, 60.0)
    assert {g["id"]: g for g in gates5}["broll_frame_change"]["status"] == "warn"
    # a bright, full-content clip passes even when a plain wall matches the source
    plain_wall = dict(behind, coverage=dict(behind["coverage"], changed_signal=0.87,
                                            content_fraction=1.0, edge_luma=108.0))
    gates6 = check.broll_gates(tmp_path / "chroma.mp4",
                               {"inserts": [plain_wall], "requested": 1, "share": 0.1,
                                "width": 1920, "height": 1080, "frame": {"w": 1920, "h": 1080}},
                               {"items": [plain_wall]}, 60.0)
    assert {g["id"]: g for g in gates6}["broll_frame_change"]["status"] == "pass"


def test_stock_source_limit_and_429_hour_pause(tmp_path, monkeypatch):
    import json
    import time
    import urllib.error
    import stock
    monkeypatch.setattr(stock, "project_root", lambda: tmp_path)
    stock.reset_failures()
    calls = []

    def flaky(*_args):
        calls.append(1)
        raise urllib.error.HTTPError("https://x", 429, "rate", {}, None)

    flaky.__name__ = "search_wikimedia_videos"
    for _ in range(stock.PER_SOURCE_CALLS + 2):
        stock._guarded(flaky, "q", 3)
    assert len(calls) == 1  # paused after the first 429, no retry loop
    state = json.loads((tmp_path / "edit" / "stock-state" / "wikimedia.json").read_text(encoding="utf-8"))
    assert state["sleep_until"] > time.time() + 3000
    assert state["sleeps"][-1]["reason"] == "HTTP 429"
    stock.reset_failures()
    ok_calls = []

    def fine(*_args):
        ok_calls.append(1)
        return []

    fine.__name__ = "search_coverr"
    for _ in range(stock.PER_SOURCE_CALLS + 2):
        stock._guarded(fine, "q", 3)
    assert len(ok_calls) == stock.PER_SOURCE_CALLS


def test_frame_content_measures_real_bars():
    import numpy as np
    rng = np.random.default_rng(7)
    full = rng.integers(0, 255, (360, 640, 3), dtype=np.uint8)
    seen = broll.frame_content(full)
    assert seen["content_fraction"] == 1.0
    let = full.copy()
    let[:60, :] = 0
    let[-60:, :] = 0
    bars = broll.frame_content(let)
    assert bars["content_fraction"] < 0.90
    assert bars["bars_px"]["top"] >= 50 and bars["bars_px"]["bottom"] >= 50
    assert bars["edge_flatness"] > 0.3


def test_frame_check_reads_the_clip_itself(tmp_path):
    import cv2
    import numpy as np
    clip = tmp_path / "still.avi"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (160, 90))
    rng = np.random.default_rng(3)
    frame = rng.integers(40, 200, (90, 160, 3), dtype=np.uint8)
    for _ in range(20):
        writer.write(frame)
    writer.release()
    seen = broll.frame_check(clip, "भारत में भ्रष्टाचार", {})
    assert seen["ok"] and seen["pass"] is False
    assert "move" in seen["reason"] or "blank" in seen["reason"]


def test_frame_check_accepts_a_dark_full_frame_clip(tmp_path):
    import cv2
    import numpy as np
    clip = tmp_path / "nightsky.avi"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (160, 90))
    rng = np.random.default_rng(11)
    for i in range(20):
        noise = rng.integers(8, 42, (90, 160, 3), dtype=np.uint8)
        frame = noise.copy()
        frame[10:30, (i * 6) % 120:(i * 6) % 120 + 30] = (210, 200, 190)
        writer.write(frame)
    writer.release()
    seen = broll.frame_check(clip, "भारत में भ्रष्टाचार", {})
    assert seen["ok"] and seen["pass"] is True, seen
    assert seen["content_fraction"] >= 0.90
    assert seen["brightness"] < 45
    assert seen["frame_change"] >= 0.0


def test_frame_check_rejects_a_clip_with_dark_borders(tmp_path):
    import cv2
    import numpy as np
    clip = tmp_path / "letterbox.avi"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (160, 90))
    rng = np.random.default_rng(5)
    for i in range(20):
        frame = np.zeros((90, 160, 3), np.uint8)
        pic = rng.integers(60, 220, (54, 160, 3), dtype=np.uint8)
        pic[10:40, (i * 6) % 120:(i * 6) % 120 + 30] = (230, 210, 190)
        frame[18:72, :] = pic
        writer.write(frame)
    writer.release()
    seen = broll.frame_check(clip, "भारत में भ्रष्टाचार", {})
    assert seen["ok"] and seen["pass"] is False
    assert "letterbox" in seen["reason"] or "content" in seen["reason"]
    assert seen["content_fraction"] < 0.90


def test_frame_check_rejects_a_dark_bordered_still_image(tmp_path):
    import cv2
    import numpy as np
    clip = tmp_path / "dark.jpg"
    rng = np.random.default_rng(9)
    im = np.zeros((90, 160, 3), np.uint8)
    im[20:70, :] = rng.integers(40, 200, (50, 160, 3), dtype=np.uint8)
    cv2.imwrite(str(clip), im)
    seen = broll.frame_check(clip, "भारत में भ्रष्टाचार", {})
    assert seen["ok"] and seen["still"] and seen["pass"] is False
    assert "letterbox" in seen["reason"] or "content" in seen["reason"]


def test_frame_check_accepts_a_dark_still_image_with_detail(tmp_path):
    import cv2
    import numpy as np
    clip = tmp_path / "night.jpg"
    rng = np.random.default_rng(13)
    im = rng.integers(8, 42, (90, 160, 3), dtype=np.uint8)
    im[30:60, 40:100] = (200, 190, 180)
    cv2.imwrite(str(clip), im)
    seen = broll.frame_check(clip, "भारत में भ्रष्टाचार", {})
    assert seen["ok"] and seen["still"] and seen["pass"] is True, seen
    assert seen["content_fraction"] >= 0.90


def test_frame_check_accepts_a_moving_busy_clip(tmp_path):
    import cv2
    import numpy as np
    clip = tmp_path / "moving.avi"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (160, 90))
    rng = np.random.default_rng(17)
    for i in range(20):
        frame = rng.integers(40, 220, (90, 160, 3), dtype=np.uint8)
        frame[10:80, (i * 6) % 120:(i * 6) % 120 + 30] = (230, 210, 190)
        writer.write(frame)
    writer.release()
    seen = broll.frame_check(clip, "video phone screen", {"video": ("video",)})
    assert seen["ok"] and seen["pass"] is True, seen
    assert seen["content_fraction"] >= 0.90
