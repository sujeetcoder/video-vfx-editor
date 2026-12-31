"""Scene picker, three.js scene types, caption cutting and the new motion gates."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check  # noqa: E402
from _scenes import (hide_spans_from_cards, scene_plan, sentence_units,  # noqa: E402
                     fit_broll_to_cards, CAPTION_BAND_LANDSCAPE)


def _word_list(sentences):
    """sentences: [(start_sec, [(word, dur), ...])] -> words with timings."""
    words, out = [], []
    for t0, toks in sentences:
        t = t0
        for w, d in toks:
            words.append({"w": w, "s": round(t, 3), "e": round(t + d, 3)})
            t += d
        out.append((t0, t))
    return {"words": words}, out


def test_num_token_needs_count_context():
    from _scenes import _num_token
    assert _num_token("मैंने पिछले च्यार वर्सों से रिसर्च किया है") == ("चार", 2)
    assert _num_token("ब्रषट चार खत्म कर सके") == (None, 0)
    assert _num_token("भारत में 40 प्रतिशत भ्रष्टाचार है") == ("40", 3)


def test_sentence_units_split_words_without_segments():
    words = []
    t = 0.0
    for chunk, n in (("भारत में भ्रष्टाचार है।", 1.0), ("यह एक सिस्टम है।", 0.6)):
        for w in chunk.split():
            words.append({"w": w, "s": t, "e": t + 0.4})
            t += 0.45
        t += 1.0
    tr = {"words": words, "segments": [{"s": 0.0, "e": t, "text": "भारत में भ्रष्टाचार है। यह एक सिस्टम है।"}]}
    units = sentence_units(tr)
    assert len(units) == 2
    assert units[0]["text"].startswith("भारत")
    assert units[0]["word_range"] == [0, 3]
    assert units[1]["word_range"][0] == 4


def _all_types_transcript():
    seq = [
        (4.5, [("भारत", .3), ("में", .2), ("40", .35), ("प्रतिशत", .4), ("भ्रष्टाचार", .4), ("है।", .25)]),
        (12.0, [("यह", .2), ("सिर्फ", .3), ("आदत", .3), ("नहीं", .3), ("बल्कि", .3), ("सिस्टम", .35), ("है।", .25)]),
        (21.0, [("मेरा", .3), ("मिशन", .35), ("है", .2), ("भारत", .3), ("के", .15), ("हर", .2), ("नागरिक", .35), ("तक", .2), ("जागरूकता", .45), ("पहुंचाना।", .4)]),
        (30.0, [("समय", .35), ("पर", .2), ("बदलाव", .4), ("लाना", .35), ("हमारी", .35), ("जिम्मेदारी", .45), ("है।", .25)]),
        (40.0, [("यह", .2), ("वीडियो", .35), ("सिर्फ", .3), ("शुरुआत", .4), ("है।", .25)]),
        (80.0, [("अंत", .3), ("में", .2), ("यही", .3), ("सीख", .35), ("है।", .25)]),
    ]
    words, spans = _word_list(seq)
    segments = []
    i = 0
    for text, (s, e) in zip(
            ["भारत में 40 प्रतिशत भ्रष्टाचार है।", "यह सिर्फ आदत नहीं बल्कि सिस्टम है।",
             "मेरा मिशन है भारत के हर नागरिक तक जागरूकता पहुंचाना।", "समय पर बदलाव लाना हमारी जिम्मेदारी है।",
             "यह वीडियो सिर्फ शुरुआत है।", "अंत में यही सीख है।"], spans):
        n = len(text.split())
        segments.append({"s": s, "e": e, "text": text})
        i += n
    return {"words": words["words"], "segments": segments}


def test_scene_plan_uses_every_scene_type_once_and_traces_every_item():
    tr = _all_types_transcript()
    inserts = [{"start": 40.0, "dur": 3.0, "in": 40.0, "creator": "Pixabay", "provider": "pixabay",
                "license": "Pixabay Content License"}]
    picked = scene_plan(tr, 93.84, title="भारत की बात", broll_inserts=inserts, broll_requested=1,
                        plan={"profile": {"numbers": {"graphic_max_s": 5.0}}})
    scenes = picked["scenes"]
    types = [c["type"] for c in scenes]
    # every supported type has a matching line in this transcript
    assert set(types) == {"stat-card", "diagram", "icon", "phrase", "source-card", "end-card"}
    assert types[-1] == "end-card"
    assert [c["start"] for c in scenes] == sorted(c["start"] for c in scenes)
    assert len({c["sentence"] for c in scenes if c["type"] != "end-card"}) >= 4
    # content cards are full (or one behind the presenter); only source-card is inset
    assert {c["placement"] for c in scenes} == {"full", "inset", "behind"}
    behind = [c["type"] for c in scenes if c["placement"] == "behind"]
    assert len(behind) == 1 and behind[0] in ("diagram", "icon", "stat-card")
    assert [c["type"] for c in scenes if c["placement"] == "inset"] == ["source-card"]
    assert picked["content_count"] == 5
    assert picked["coverage_pct"] <= 20.0
    assert picked["relevance"]["ok"] is True
    stat = next(c for c in scenes if c["type"] == "stat-card")
    assert stat["text"] == "40"
    assert stat["detail"]["label"].startswith("भारत में 40")
    diag = next(c for c in scenes if c["type"] == "diagram")
    assert diag["detail"]["a"] and diag["detail"]["b"]
    assert all(s not in ("is not a habit", "नहीं") for s in diag["detail"]["steps"])
    for c in scenes:
        assert c["reason"] and c["sentence"] and c["trace"]["sentence"] == c["sentence"]
        assert 3.0 - 1e-6 <= c["end"] - c["start"] <= 5.0 + 1e-6
        wr = c["word_range"]
        assert wr and len(wr) == 2
        slice_text = " ".join(w["w"] for w in tr["words"][wr[0]:wr[1] + 1])
        assert c["sentence"].replace("।", "") in slice_text.replace("।", "")
        if c["type"] != "end-card":
            assert c["start"] < c["sentence_e"] + 0.3 and c["end"] > c["sentence_s"] - 0.3
    # no overlap between chosen scenes
    for a, b in zip(scenes, scenes[1:]):
        assert a["end"] <= b["start"] + 0.01


def test_scene_plan_empty_broll_slots_give_two_content_scenes_and_reason():
    tr = {"words": [{"w": "भारत", "s": 0.4, "e": 0.9}, {"w": "में", "s": 1.0, "e": 1.2},
                    {"w": "समस्या", "s": 1.3, "e": 1.7}, {"w": "है।", "s": 1.8, "e": 2.2},
                    {"w": "समय", "s": 12.0, "e": 12.4}, {"w": "पर", "s": 12.5, "e": 12.7},
                    {"w": "बदलाव", "s": 12.8, "e": 13.2}, {"w": "जरूरी", "s": 13.3, "e": 13.7},
                    {"w": "है।", "s": 13.8, "e": 14.2}],
          "segments": [{"s": 0.4, "e": 2.2, "text": "भारत में समस्या है।"},
                       {"s": 12.0, "e": 14.2, "text": "समय पर बदलाव जरूरी है।"}]}
    picked = scene_plan(tr, 60.0, broll_requested=3)
    # plain lines do not get a filler card just because a b-roll slot is empty
    assert picked["empty_broll_slots"] == 3
    assert picked["coverage_pct"] <= 20.0
    reasons = " ".join(c["reason"] for c in picked["scenes"])
    assert "slot" not in reasons and "empty" not in reasons
    assert picked["relevance"]["ok"] is True
    assert not any(c["type"] == "source-card" for c in picked["scenes"])


def test_caption_spans_cut_only_full_screen_scenes():
    cards = [
        {"type": "stat-card", "placement": "full", "start": 2.0, "end": 5.0},
        {"type": "diagram", "placement": "inset", "start": 6.0, "end": 9.0},
        {"type": "end-card", "placement": "full", "start": 70.0, "end": 73.0},
        {"type": "lower-third", "start": 10.0, "end": 12.0},  # legacy row without placement
    ]
    assert hide_spans_from_cards(cards) == [(2.0, 5.0), (70.0, 73.0), (10.0, 12.0)]


def _gate_state(tmp_path: Path):
    edit = tmp_path / "edit"
    work = edit / "work"
    work.mkdir(parents=True)
    words = [
        {"w": "भारत", "s": 2.0, "e": 2.4}, {"w": "में", "s": 2.4, "e": 2.6},
        {"w": "40", "s": 2.6, "e": 3.0}, {"w": "प्रतिशत", "s": 3.0, "e": 3.5},
        {"w": "भ्रष्टाचार", "s": 3.5, "e": 4.1}, {"w": "है।", "s": 4.1, "e": 4.5},
        {"w": "समय", "s": 10.0, "e": 10.4}, {"w": "पर", "s": 10.4, "e": 10.6},
        {"w": "बदलाव", "s": 10.6, "e": 11.1}, {"w": "जरूरी", "s": 11.1, "e": 11.6},
        {"w": "है।", "s": 11.6, "e": 12.0},
        {"w": "अंत", "s": 26.0, "e": 26.4}, {"w": "में", "s": 26.4, "e": 26.6},
        {"w": "सीख", "s": 26.6, "e": 27.0}, {"w": "है।", "s": 27.0, "e": 27.4},
    ]
    tr = {"words": words, "segments": [
        {"s": 2.0, "e": 4.5, "text": "भारत में 40 प्रतिशत भ्रष्टाचार है।"},
        {"s": 10.0, "e": 12.0, "text": "समय पर बदलाव जरूरी है।"},
        {"s": 26.0, "e": 27.4, "text": "अंत में सीख है।"}]}
    (work / "words.json").write_text(json.dumps(tr, ensure_ascii=False), encoding="utf-8")
    markers = {}

    def marker(name, scene, layout, bbox, above, hold=2.3):
        p = work / f"{name}.json"
        data = {
            "scene": scene, "layout": layout, "engine": "three.js", "revision": "162",
            "frames": 96, "fps": 30, "width": 1920, "height": 1080,
            "render_ms": 500, "marker": str(p),
            "safe": {"visible": True, "inside_safe": True, "above_caption_band": above,
                     "bbox": bbox, "caption_band_top": 778, "alpha_px": 120000,
                     "coverage": 0.06, "source": "foreground alpha at peak frame"},
            "animation": {"entrance_s": 0.30, "exit_s": 0.28, "readable_hold_s": hold},
            "first_frame": {"t": 0, "bbox": [700, 420, 1200, 650], "alpha_px": 30000,
                            "visible": True, "size_ratio": 0.5},
        }
        p.write_text(json.dumps(data), encoding="utf-8")
        markers[name] = str(p)

    marker("stat", "stat-card", "full", [400, 300, 1500, 760], False)
    marker("diagram", "diagram", "inset", [500, 180, 1400, 700], True)
    marker("end", "end-card", "full", [300, 280, 1600, 790], False)
    cards = [
        {"type": "stat-card", "scene": "stat-card", "placement": "full", "layout": "full",
         "start": 2.0, "end": 5.3, "duration": 3.3, "sentence": "भारत में 40 प्रतिशत भ्रष्टाचार है।",
         "sentence_s": 2.0, "sentence_e": 4.5, "word_range": [0, 5], "trace": {"words": [0, 5]}},
        {"type": "diagram", "scene": "diagram", "placement": "inset", "layout": "inset",
         "start": 10.0, "end": 13.2, "duration": 3.2, "sentence": "समय पर बदलाव जरूरी है।",
         "sentence_s": 10.0, "sentence_e": 12.0, "word_range": [6, 10], "trace": {"words": [6, 10]}},
        {"type": "end-card", "scene": "end-card", "placement": "full", "layout": "full",
         "start": 47.0, "end": 50.0, "duration": 3.0, "sentence": "अंत में सीख है।",
         "sentence_s": 26.0, "sentence_e": 27.4, "word_range": [11, 14], "trace": {"words": [11, 14]}},
    ]
    for c in cards:
        key = {"stat-card": "stat", "end-card": "end"}.get(c["type"], c["type"])
        c["marker"] = markers[key]
        c["frames_dir"] = str(work)
        c["safe"] = json.loads(Path(c["marker"]).read_text(encoding="utf-8"))["safe"]
        c["animation"] = json.loads(Path(c["marker"]).read_text(encoding="utf-8"))["animation"]
    manifest = work / "graphics.json"
    manifest.write_text(json.dumps({
        "cards": cards, "cards_3d": cards, "renderer": "three.js 162",
        "count": 3, "duration": 50.0, "driven_by": "asr transcript",
        "coverage_pct": 19.0, "coverage_limit_pct": 20.0,
        "profile_limit_s": 5.0, "empty_broll_slots": 2, "required_scene_count": 2,
        "content_scene_count": 2,
    }, ensure_ascii=False), encoding="utf-8")
    caption = work / "captions.json"
    cap = {"cards_cut": 2, "lines": [
        {"start": 0.5, "end": 1.9, "text": "पहले", "rect": {"x": 600, "y": 840, "w": 500, "h": 110}},
        {"start": 6.0, "end": 7.5, "text": "दूसरा", "rect": {"x": 600, "y": 840, "w": 500, "h": 110}},
        {"start": 20.0, "end": 21.5, "text": "बीच", "rect": {"x": 600, "y": 840, "w": 500, "h": 110}},
    ]}
    caption.write_text(json.dumps(cap, ensure_ascii=False), encoding="utf-8")
    state = {
        "artifacts": {"review": str(work / "words.json")},
        "stages": {
            "graphics": {"manifest": str(manifest)},
            "caption": {"sidecar": str(caption)},
        },
    }
    return state, manifest, marker, work


def test_motion_gates_pass_with_full_and_inset_proofs(tmp_path):
    state, _manifest, _marker, _work = _gate_state(tmp_path)
    gates = {g["id"]: g for g in check.motion_gates(state)}
    for gid in ("motion_scene_count", "motion_traced", "motion_length", "motion_safe",
                "motion_caption_band", "motion_caption_overlap", "motion_source_layout",
                "motion_face_clear", "motion_entrance_pop", "motion_readable_hold",
                "motion_broll_overlap", "motion_end_card_hold",
                "motion_coverage", "motion_3d"):
        assert gates[gid]["status"] == "pass", (gid, gates[gid])
    assert gates["motion_scene_count"]["value"]["content_scenes"] == 2
    assert gates["motion_length"]["value"]["profile_limit_s"] == 5.0


def test_motion_gates_fail_end_card_short_and_broll_overlap(tmp_path):
    state, manifest, _marker, work = _gate_state(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    # the end card stops before the last frame: the presenter would flash
    for c in data["cards"] + data["cards_3d"]:
        if c["type"] == "end-card":
            c["end"] = 49.2
            c["duration"] = 2.2
    manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    # a full-screen card sits on top of a b-roll insert
    bman = work / "broll.json"
    bman.write_text(json.dumps({"inserts": [
        {"start": 3.5, "end": 6.5, "layout": "full-frame"}]}), encoding="utf-8")
    state["stages"]["broll"] = {"manifest": str(bman)}
    gates = {g["id"]: g for g in check.motion_gates(state)}
    assert gates["motion_end_card_hold"]["status"] == "fail"
    assert gates["motion_broll_overlap"]["status"] == "fail"
    assert gates["motion_broll_overlap"]["value"]["overlaps"]


def test_fit_broll_to_cards_keeps_broll_clear_of_cards():
    tr = _all_types_transcript()
    plan = {"profile": {"numbers": {"graphic_max_s": 5.0}}}
    base = scene_plan(tr, 93.84, title="भारत की बात", plan=plan)
    full = [c for c in base["scenes"]
            if c["type"] != "source-card" and c.get("placement") != "inset"
            and c["type"] != "end-card"]
    assert full
    target = full[0]
    # a 4 s insert centred on the card: it must be trimmed or moved off it
    ins = {"start": round((target["start"] + target["end"]) / 2 - 2.0, 2),
           "end": round((target["start"] + target["end"]) / 2 + 2.0, 2),
           "dur": 4.0, "layout": "full-frame"}
    fitted = fit_broll_to_cards(tr, 93.84, [ins], profile=plan["profile"], plan=plan,
                                broll_requested=1)
    for i in fitted:
        i["start"] = float(i.get("start", i.get("in", 0)))
        i["end"] = float(i.get("end", i.get("out", 0)))
        assert i["end"] - i["start"] >= 1.5 - 1e-6
    picked = scene_plan(tr, 93.84, title="भारत की बात", plan=plan,
                        broll_inserts=fitted, broll_requested=1)
    cards = [c for c in picked["scenes"]
             if c["type"] != "source-card" and c.get("placement") != "inset"]
    for i in fitted:
        for c in cards:
            ov = min(float(i["end"]), float(c["end"])) - max(float(i["start"]), float(c["start"]))
            assert ov <= 0.02, (i, c["type"], c["start"], c["end"], ov)


def test_motion_gates_fail_untraced_long_band_and_short_hold(tmp_path):
    state, manifest, marker, work = _gate_state(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    # inset panel dips into the caption band
    marker("diagram", "diagram", "inset", [500, 180, 1400, 900], False)
    # a full-screen scene with a caption still under it
    cap = json.loads((work / "captions.json").read_text(encoding="utf-8"))
    cap["lines"].append({"start": 3.0, "end": 3.6, "text": "गलत", "rect": {"x": 600, "y": 840, "w": 500, "h": 110}})
    (work / "captions.json").write_text(json.dumps(cap, ensure_ascii=False), encoding="utf-8")
    # untraced sentence, too long, short hold
    data["cards"][0]["sentence"] = "यह वाक्य ट्रांसक्रिप्ट में नहीं है।"
    data["cards_3d"][0]["sentence"] = "यह वाक्य ट्रांसक्रिप्ट में नहीं है।"
    data["cards"][1]["end"] = 12.0 + 6.0
    data["cards"][1]["duration"] = 6.0
    data["cards_3d"][1]["end"] = 18.0
    m = json.loads(Path(data["cards_3d"][1]["marker"]).read_text(encoding="utf-8"))
    m["animation"]["readable_hold_s"] = 0.5
    Path(data["cards_3d"][1]["marker"]).write_text(json.dumps(m), encoding="utf-8")
    manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    gates = {g["id"]: g for g in check.motion_gates(state)}
    assert gates["motion_traced"]["status"] == "fail"
    assert gates["motion_length"]["status"] == "fail"
    assert gates["motion_caption_band"]["status"] == "fail"
    assert gates["motion_caption_overlap"]["status"] == "fail"
    assert gates["motion_readable_hold"]["status"] == "fail"


def test_motion_gates_fail_face_hit_source_rule_overlap_and_missing_pop(tmp_path):
    state, manifest, marker, work = _gate_state(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    # a face box under the inset diagram
    cap = json.loads((work / "captions.json").read_text(encoding="utf-8"))
    cap["face_boxes"] = [{"t": 11.0, "x": 520, "y": 200, "w": 500, "h": 400}]
    (work / "captions.json").write_text(json.dumps(cap, ensure_ascii=False), encoding="utf-8")
    # old entrance with a first frame at full size
    m = json.loads(Path(data["cards_3d"][1]["marker"]).read_text(encoding="utf-8"))
    m["animation"]["entrance_s"] = 0.5
    m["first_frame"]["size_ratio"] = 0.98
    Path(data["cards_3d"][1]["marker"]).write_text(json.dumps(m), encoding="utf-8")
    # source card with the yellow rule crossing the credit plane
    src_marker = work / "source.json"
    Path(src_marker).write_text(json.dumps({
        "scene": "source-card", "layout": "inset", "engine": "three.js", "frames": 30,
        "width": 1920, "height": 1080,
        "animation": {"entrance_s": 0.30, "exit_s": 0.28, "readable_hold_s": 2.3},
        "first_frame": {"bbox": [700, 420, 1200, 650], "alpha_px": 20000, "visible": True, "size_ratio": 0.5},
        "source_layout": {"ok": False, "rule": {"x0": -1.5, "x1": 1.5, "y0": 0.30, "y1": 0.40},
                          "credit": {"x0": -2.0, "x1": 2.0, "y0": 0.10, "y1": 0.60}},
        "safe": {"visible": True, "inside_safe": True, "above_caption_band": True,
                 "bbox": [500, 180, 1400, 700], "caption_band_top": 778}}, ensure_ascii=False), encoding="utf-8")
    data["cards_3d"].append({
        "type": "source-card", "scene": "source-card", "layout": "inset", "placement": "inset",
        "start": 40.0, "end": 43.0, "duration": 3.0, "sentence": "",
        "marker": str(src_marker), "frames_dir": str(work),
        "safe": {"visible": True, "inside_safe": True, "above_caption_band": True,
                 "bbox": [500, 180, 1400, 700], "caption_band_top": 778},
        "animation": {"entrance_s": 0.30, "exit_s": 0.28, "readable_hold_s": 2.3},
        "first_frame": {"bbox": [700, 420, 1200, 650], "alpha_px": 20000, "visible": True, "size_ratio": 0.5}})
    manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    gates = {g["id"]: g for g in check.motion_gates(state)}
    assert gates["motion_face_clear"]["status"] == "fail"
    assert gates["motion_source_layout"]["status"] == "fail"
    assert gates["motion_entrance_pop"]["status"] == "fail"


def test_source_card_sits_on_its_b_roll():
    words = [
        {"w": "भारत", "s": 0.4, "e": 0.8}, {"w": "में", "s": 0.8, "e": 1.0},
        {"w": "40", "s": 1.0, "e": 1.4}, {"w": "प्रतिशत", "s": 1.4, "e": 1.8},
        {"w": "भ्रष्टाचार", "s": 1.8, "e": 2.2}, {"w": "है।", "s": 2.2, "e": 2.5},
        {"w": "यह", "s": 20.0, "e": 20.2}, {"w": "सिस्टम", "s": 20.2, "e": 20.6},
        {"w": "है।", "s": 20.6, "e": 21.0},
        {"w": "आखिर", "s": 39.6, "e": 39.9}, {"w": "में", "s": 39.9, "e": 40.1},
        {"w": "बदलाव", "s": 40.1, "e": 40.5}, {"w": "जरूरी", "s": 40.5, "e": 40.9},
        {"w": "है।", "s": 40.9, "e": 41.2},
    ]
    tr = {"words": words, "segments": [
        {"s": 0.4, "e": 2.5, "text": "भारत में 40 प्रतिशत भ्रष्टाचार है।"},
        {"s": 20.0, "e": 21.0, "text": "यह सिस्टम है।"},
        {"s": 39.6, "e": 41.2, "text": "आखिर में बदलाव जरूरी है।"}]}
    inserts = [{"start": 39.52, "dur": 4.0, "in": 39.52, "creator": "X", "provider": "P",
                "license": "L"}]
    picked = scene_plan(tr, 60.0, broll_inserts=inserts, broll_requested=1,
                        plan={"profile": {"numbers": {"graphic_max_s": 5.0}}})
    cards = [c for c in picked["scenes"] if c["type"] == "source-card"]
    assert cards, picked["scenes"]
    c = cards[0]
    assert c["start"] >= 39.52 and c["end"] <= 43.52
    # the kicker already says "स्रोत": the body must not repeat the prefix
    assert c["detail"]["kicker"] == "स्रोत"
    assert c["detail"]["text"] == "X / P — L"
    assert "स्रोत" not in c["detail"]["text"]


def test_single_segment_transition_report_has_no_cuts(tmp_path):
    from transitions import single_segment_report
    rep = single_segment_report(tmp_path / "cut.mp4", tmp_path / "out.mp4",
                                {"segments": [[3.1, 12.0]], "duration": 8.9},
                                {"fps": 30, "width": 1080, "height": 1920})
    assert rep["count_cuts"] == 0 and rep["count_used"] == 0
    assert rep["cuts"] == [] and rep["types"] == []
    assert rep["size"] == [1080, 1920] and rep["fps"] == 30
    assert rep["window"]["single_source"]["ok"] is True
    assert "single segment" in rep["note"]


def test_diagram_has_three_to_five_meaningful_steps():
    from _scenes import diagram_parts
    for text in (
        "पहले भ्रष्टाचार था लेकिन अब पारदर्शिता है।",
        "नहीं इसलिए हमें कैसी क्रांति चाहिए सविधान और जनता की ताकत।",
        "यह एक टेस्ट है।",
    ):
        parts = diagram_parts(text)
        assert 3 <= len(parts["steps"]) <= 5
        assert all(isinstance(s, str) and s.strip() for s in parts["steps"])
        assert parts["a"] and parts["b"]


def test_english_and_hinglish_cue_words_trigger_cards():
    from _scenes import _num_token, icon_for, diagram_parts, line_cues, _diagram_ok

    # English count words and counters
    assert _num_token("India has two years of data") == ("two", 2)
    assert _num_token("This is 40 percent corruption") == ("40", 3)
    assert _num_token("there are three problems") == ("three", 2)
    assert _num_token("Teen saal mein badlav aaya")[0].lower() == "teen"
    assert _num_token("the system works") == (None, 0)
    # English and Hinglish icons
    assert icon_for("Corruption is not a habit but a system") == "alert"
    assert icon_for("The solution is clean laws") == "check"
    assert icon_for("Sirf system badalna hai") == "shield"
    # English intent cues
    cues = line_cues(["because", "corruption", "system", "warning"])
    assert cues["cause"] >= 1 and cues["icon"] >= 2
    parts = diagram_parts("It is not a habit but a system")
    assert _diagram_ok(parts)
    assert "system" in parts["b"].lower() or "system" in parts["steps"][-1].lower()

    # full picker: English-only transcript triggers cards, mixed Hinglish too
    def pick(sentences):
        words, spans = _word_list([(t0, [(w, 0.3) for w in text.split()])
                                   for t0, text in sentences])
        tr = {"words": words["words"], "segments": [
            {"s": t0, "e": e, "text": text}
            for (t0, text), (_a, e) in zip(sentences, spans)]}
        return scene_plan(tr, 60.0, plan={"profile": {"numbers": {"graphic_max_s": 5.0}}})

    picked_en = pick([(4.5, "India has 40 percent corruption as a big problem."),
                      (13.0, "It is not a habit but a system."),
                      (22.0, "Two years of change is the real solution.")])
    types_en = [c["type"] for c in picked_en["scenes"]]
    assert any(t != "phrase" for t in types_en), types_en
    assert any(c["detail"].get("value") == "40" for c in picked_en["scenes"]), picked_en["scenes"]

    picked_mix = pick([(4.5, "Ye sirf ek problem nahi hai balki system hai."),
                       (14.0, "Teen saal mein change chahiye because people matter.")])
    icons = [c for c in picked_mix["scenes"] if c["type"] in ("icon", "diagram")]
    assert icons, [(c["type"], c["sentence"]) for c in picked_mix["scenes"]]


def test_chooser_picks_diagram_for_process_line_and_icon_for_warning_line():
    # a cause-and-effect line picks diagram; a single warning line picks icon
    def pick(sentences):
        words, spans = _word_list([(t0, [(w, 0.3) for w in text.split()])
                                   for t0, text in sentences])
        tr = {"words": words["words"], "segments": [
            {"s": t0, "e": e, "text": text}
            for (t0, text), (_a, e) in zip(sentences, spans)]}
        return scene_plan(tr, 60.0, plan={"profile": {"numbers": {"graphic_max_s": 5.0}}})

    # cause-and-effect line -> diagram
    cause = "पहले समस्या थी क्योंकि सिस्टम धीमा था।"
    picked = pick([(4.5, cause), (13.0, "ये बात है।"), (22.0, "वो बात है।")])
    diagrams = [c for c in picked["scenes"] if c["type"] == "diagram"]
    assert diagrams, [(c["type"], c["sentence"]) for c in picked["scenes"]]
    assert diagrams[0]["sentence"] == cause.rstrip("।")
    assert 3 <= len(diagrams[0]["detail"]["steps"]) <= 5
    assert "cause-and-effect" in diagrams[0]["reason"]

    # single warning line -> icon (alert)
    warning = "भारत में भ्रष्टाचार एक बड़ा खतरा है।"
    claim = "मेरा मिशन है भारत के हर नागरिक तक जागरूकता पहुंचाना यही मेरा असली सवाल और जवाब है।"
    picked = pick([(4.5, warning), (14.0, claim), (30.0, "ये बात है।")])
    icons = [c for c in picked["scenes"] if c["type"] == "icon"]
    assert icons, [(c["type"], c["sentence"]) for c in picked["scenes"]]
    assert icons[0]["sentence"] == warning.rstrip("।")
    assert icons[0]["detail"]["icon"] == "alert"
    assert "warning" in icons[0]["reason"]
    assert icons[0]["trace"]["sentence"] == icons[0]["sentence"]
