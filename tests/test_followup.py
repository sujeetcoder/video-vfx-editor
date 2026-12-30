"""Follow-up fixes: cool-cinematic default, visual-event SFX, no split screen,
ASCII digits, scene relevance, and motion/b-roll behind the presenter."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import broll  # noqa: E402
import check  # noqa: E402
import grade  # noqa: E402
import intake  # noqa: E402
import sfx  # noqa: E402
from _numbers import normalize_card  # noqa: E402
from _scenes import scene_plan, scene_relevance  # noqa: E402
from plan import build_plan  # noqa: E402
from sfx import place_plan  # noqa: E402


def _probe():
    return {"duration": 60.0, "width": 1920, "height": 1080, "fps": 30,
            "audio": {"has_voice": True, "music_bed": False}}


def test_cool_cinematic_is_default_in_plan_intake_and_grade():
    plan = build_plan(_probe(), {"job": "edit", "lang": "hi"}, "tutorial", {}, "cpu")
    assert plan["grade"]["look"] == "cool-cinematic"
    q = next(q for q in intake.QUESTIONS if q["id"] == "grade_look")
    labels = [o["label"] for o in q["options"]]
    assert labels[0] == "cool-cinematic" and q["default"] == "cool-cinematic"
    assert q["options"][0].get("recommended") is True
    assert grade.DEFAULT_LOOK == "cool-cinematic"
    assert grade.PREVIEW_LOOKS[0] == "cool-cinematic"


def test_sfx_plan_never_places_on_plain_talking_head():
    words = [{"w": f"w{i}", "s": i * 0.8, "e": i * 0.8 + 0.5} for i in range(25)]
    levels = [1.0] * 25
    levels[15] = 9.0
    assert place_plan(30.0, words, [], [], levels, segments=[{"s": 0, "e": 15}]) == []
    # every placement carries its visual event kind
    cuts = [{"index": 1, "out_time": 5.0, "used": True, "type": "slide"}]
    cards = [{"type": "stat-card", "start": 12.0, "end": 15.0}]
    inserts = [{"start": 20.0, "end": 24.0}]
    plan = place_plan(30.0, words, cuts, inserts, levels, cards=cards)
    assert plan and all(p.get("visual_event") in ("transition", "card", "broll") for p in plan)


def _state_files(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "transitions.json").write_text(json.dumps(
        {"cuts": [{"out_time": 5.0, "used": True, "type": "slide"},
                  {"out_time": 8.0, "used": False, "type": None}]}), encoding="utf-8")
    (work / "broll.json").write_text(json.dumps(
        {"inserts": [{"start": 10.0, "end": 14.0, "layout": "full-frame"}]}), encoding="utf-8")
    (work / "graphics.json").write_text(json.dumps(
        {"cards": [{"type": "end-card", "start": 20.0, "end": 23.0}]}), encoding="utf-8")
    return {"artifacts": {"transitions": str(work / "x.mp4")},
            "stages": {"broll": {"manifest": str(work / "broll.json")},
                       "graphics": {"manifest": str(work / "graphics.json")}}}


def test_sfx_visual_event_gate_pass_and_fail(tmp_path):
    state = _state_files(tmp_path)
    good = [{"time": 5.0, "sound": "swoosh", "type": "swoosh", "beat": "transition_midpoint"},
            {"time": 10.0, "sound": "whoosh", "type": "whoosh", "beat": "broll_in"},
            {"time": 13.95, "sound": "swoosh", "type": "swoosh", "beat": "broll_out"},
            {"time": 20.0, "sound": "chime", "type": "chime", "beat": "card_entrance"}]
    g = check.sfx_visual_gate(state, good)[0]
    assert g["status"] == "pass" and g["value"]["events"] == 4
    # sound in the middle of a talking-head stretch: no visual event
    bad = good + [{"time": 7.0, "sound": "pop", "type": "pop", "beat": "card_entrance"}]
    g2 = check.sfx_visual_gate(state, bad)[0]
    assert g2["status"] == "fail" and g2["value"]["unmatched"]
    # right time, wrong sound type for the event (a card chime on the b-roll whoosh)
    wrong = [{"time": 10.0, "sound": "chime", "type": "chime", "beat": "broll_in"}]
    g3 = check.sfx_visual_gate(state, wrong)[0]
    assert g3["status"] == "fail" and g3["value"]["wrong_sound"]
    # a card chime is wrong on the slide transition at 5.0
    wrong2 = [{"time": 5.0, "sound": "chime", "type": "chime", "beat": "transition_midpoint"}]
    assert check.sfx_visual_gate(state, wrong2)[0]["status"] == "fail"
    # the unused cut at 8.0 is not a visual event
    unused = [{"time": 8.0, "sound": "whoosh", "type": "whoosh", "beat": "transition_midpoint"}]
    g4 = check.sfx_visual_gate(state, unused)[0]
    assert g4["status"] == "fail" and g4["value"]["unmatched"]


def _transcript():
    return {"segments": [
        {"s": 0.0, "e": 4.0, "text": "आज हम एक नई बात शुरू करते हैं और आगे बढ़ते हैं"},
        {"s": 4.0, "e": 9.0, "text": "पहले हम कमज़ोर थे इसलिए अब हम मज़बूत हैं"},
        {"s": 9.0, "e": 14.0, "text": "हमारे पास ४ साल का अनुभव है और 120 शहरों में काम हुआ"},
        {"s": 14.0, "e": 18.0, "text": "तो आपको बता दूँ कि मेरा मिशन है हर नागरिक तक जागरूकता पहुँचाना"},
    ]}


def test_scene_plan_matches_sentence_and_uses_ascii_digits():
    picked = scene_plan(_transcript(), 18.0, title="नागरिक जागरूकता", profile={}, plan={})
    scenes = picked["scenes"]
    assert scenes
    for c in scenes:
        # the plain talking-head line gets no card
        assert not (0.0 <= float(c["start"]) < 4.0 and c["type"] not in ("end-card",))
        assert c.get("sentence") in [s["text"] for s in _transcript()["segments"]]
        # every number in any card is ASCII
        blob = json.dumps({k: c.get(k) for k in ("text", "kicker", "label", "value", "a", "b")}, ensure_ascii=False)
        blob += json.dumps(c.get("detail") or {}, ensure_ascii=False)
        assert not any("०" <= ch <= "९" for ch in blob), blob
    placements = [c.get("placement") for c in scenes]
    # full-screen content card by default; only source-card is inset; at most one behind
    assert placements.count("behind") <= 1
    for c in scenes:
        if c["type"] == "source-card":
            assert c["placement"] == "inset"
        elif c["placement"] == "inset":
            raise AssertionError(f"content card should not be inset: {c['type']}")
    stat = next((c for c in scenes if c["type"] == "stat-card"), None)
    if stat:
        assert "4" in json.dumps(stat, ensure_ascii=False) or "120" in json.dumps(stat, ensure_ascii=False)
    rel = picked["relevance"]
    assert rel["ok"] is True and all(r["ok"] for r in rel["cards"])
    assert scene_relevance(scenes)["ok"] is True


def test_diagram_rejects_empty_side_and_normalizes_digits():
    from _scenes import diagram_parts, _diagram_ok
    assert not _diagram_ok({"a": "नहीं", "b": "सिस्टम"})
    assert not _diagram_ok(diagram_parts("नहीं है"))
    assert _diagram_ok({"a": "habit", "b": "system"})
    c = normalize_card({"type": "stat-card", "text": "४ साल", "value": "१२०",
                        "detail": {"steps": ["१", "२", "३"], "label": "३ शहर"}})
    blob = json.dumps(c, ensure_ascii=False)
    assert not any("०" <= ch <= "९" for ch in blob)
    assert "4" in c["text"] and c["value"] == "120" and c["detail"]["steps"] == ["1", "2", "3"]


def test_broll_behind_presenter_graph_uses_mask():
    ins = {"kind": "video", "dur": 3.0, "start": 10.0, "layout": "behind-presenter",
           "behind": {"mask": "m.mp4", "mask_input": 2}}
    graph, label = broll.build_graph([ins], 1920, 1080, 30)
    assert label == "v1"
    assert "[2:v]trim=start=10.000:end=13.000" in graph
    assert "format=gray" in graph and "alphamerge" in graph
    assert "[bg1][cir1]overlay=0:0:shortest=1" in graph
    assert "[0:v]trim=start=10.000:end=13.000" in graph


def test_render_contract_no_split_ascii_and_behind_layout():
    src = (ROOT / "motion3d" / "render.mjs").read_text(encoding="utf-8")
    assert "RESERVE = 0" in src and "const H_V = H" in src
    assert "asciiToDigits" not in src
    assert "max_box" in src
    assert "parseCount" in src and "asciiOnly" in src
    check_src = (SCRIPTS / "check.py").read_text(encoding="utf-8")
    for gate in ("sfx_visual_event", "motion_no_split", "motion_digits", "motion_relevance",
                 "motion_behind_presenter", "motion_behind_text_clear", "motion_broll_overlap",
                 "motion_end_card_hold", "audio_quality"):
        assert f'"{gate}"' in check_src, gate
    assert "keepout" in src and "hold: true" in src
    broll_src = (SCRIPTS / "broll.py").read_text(encoding="utf-8")
    for gate in ("broll_no_split", "broll_behind_presenter"):
        assert f'"{gate}"' in broll_src, gate
