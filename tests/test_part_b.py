"""Part B: SFX variety, digit numbers, optional features, background camera follow."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check  # noqa: E402
from _numbers import normalize_card, normalize_lines, normalize_numbers  # noqa: E402
from intake import QUESTIONS  # noqa: E402
from plan import apply_option_overrides, build_plan  # noqa: E402
from sfx import place_plan, variety  # noqa: E402


# --- item 9: numbers always Arabic digits ---------------------------------
def test_numbers_hindi_and_hinglish_counts_become_digits():
    assert normalize_numbers("do tarah ke log") == "2 tarah ke log"
    assert normalize_numbers("ek baat, teen steps") == "1 baat, 3 steps"
    assert normalize_numbers("एक बात, दो तरीके और तीन कदम") == "1 बात, 2 तरीके और 3 कदम"
    assert normalize_numbers("चार लोग, पाँच मिनट") == "4 लोग, 5 मिनट"
    assert normalize_numbers("१०० रुपये और २ किलो") == "100 रुपये और 2 किलो"


def test_numbers_keep_verbs_and_non_counts():
    assert normalize_numbers("mujhe do") == "mujhe do"          # imperative, not two
    assert normalize_numbers("do this now") == "do this now"    # English verb
    assert normalize_numbers("one of them") == "one of them"
    assert normalize_numbers("three steps forward") == "3 steps forward"
    assert normalize_numbers("ek hi baat") == "1 hi baat"


def test_numbers_caption_lines_and_card_text():
    lines = [[{"w": "do", "s": 0.0, "e": 0.2}, {"w": "तरीके", "s": 0.2, "e": 0.5}],
             [{"w": "१०", "s": 0.5, "e": 0.8}]]
    out = normalize_lines(lines)
    assert [w["w"] for w in out[0]] == ["2", "तरीके"]
    assert out[1][0]["w"] == "10"
    assert lines[0][0]["w"] == "do"          # input untouched
    card = {"text": "do tarah ke raste", "kicker": "एक बात", "sentence": "ek line",
            "detail": {"label": "तीन steps", "steps": ["ek", "do kadam"]}}
    norm = normalize_card(card)
    assert norm["text"] == "2 tarah ke raste"
    assert norm["kicker"] == "1 बात"
    assert norm["sentence"] == "ek line"     # transcript trace stays untouched
    assert norm["detail"]["label"] == "3 steps"
    assert norm["detail"]["steps"] == ["1", "2 kadam"]


# --- item 8: SFX matching and variety -------------------------------------
def _cuts():
    return [
        {"index": 1, "out_time": 4.0, "used": True, "type": "slide", "pause": 0.2},
        {"index": 2, "out_time": 8.0, "used": True, "type": "slide-right", "pause": 0.2},
        {"index": 3, "out_time": 12.0, "used": True, "type": "whip-left", "pause": 0.2},
        {"index": 4, "out_time": 16.0, "used": True, "type": "zoom", "pause": 0.2},
        {"index": 5, "out_time": 20.0, "used": True, "type": "dissolve", "pause": 0.2},
    ]


def test_sfx_type_matches_transition_card_and_broll():
    cards = [{"type": "source-card", "start": 6.0, "end": 9.0},
             {"type": "diagram", "start": 14.0, "end": 17.0},
             {"type": "end-card", "start": 26.0, "end": 29.0}]
    inserts = [{"start": 10.5, "end": 13.0}]
    plan = place_plan(32.0, [], _cuts(), [], None, cards=cards, inserts=inserts)
    by_beat = {}
    for p in plan:
        by_beat.setdefault(p["beat"], []).append(p)
    tr = by_beat.get("transition_midpoint") or []
    assert len(tr) == 5
    for p in tr:
        assert p["sound"] == p["type"]
        assert "matches the" in p["why"]
    # every placement records the sound and why
    assert all(p.get("sound") and p.get("why") for p in plan)
    # b-roll: entrance whoosh-like and soft exit swish-like exist
    assert any(p["beat"] == "broll_in" for p in plan)
    assert any(p["beat"] == "broll_out" for p in plan)
    # cards get a non-impact sound matched to the card type
    card_sounds = {p["sound"] for p in plan if p["beat"] == "card_entrance"}
    assert card_sounds <= {"pop", "tick", "thud", "click", "swish", "chime"}
    # no sound repeated back to back, and variety gate numbers pass
    seq = [p["sound"] for p in sorted(plan, key=lambda p: p["time"])]
    assert all(a != b for a, b in zip(seq, seq[1:]))
    v = variety(plan)
    assert v["ok"] is True
    assert v["distinct"] >= 3
    assert v["max_share"] <= 0.40
    assert v["consecutive_repeats"] == 0


def test_variety_gate_fails_on_repeat_and_dominance():
    same = [{"time": float(i * 3), "type": "whoosh", "sound": "whoosh"} for i in range(1, 6)]
    v = variety(same)
    assert v["ok"] is False and v["consecutive_repeats"] == 4 and v["max_share"] == 1.0
    dominant = [{"time": 0.0, "type": "pop", "sound": "pop"},
                {"time": 3.0, "type": "pop", "sound": "pop"},
                {"time": 6.0, "type": "pop", "sound": "pop"},
                {"time": 9.0, "type": "whoosh", "sound": "whoosh"},
                {"time": 12.0, "type": "click", "sound": "click"}]
    v2 = variety(dominant)
    assert v2["ok"] is False and v2["max_share"] == 0.6


def test_sfx_variety_report_gate_passes_and_fails(tmp_path):
    duration = 30.0
    good = {"placements": [
        {"time": 2.0, "sound": "whoosh", "why": "x"},
        {"time": 6.0, "sound": "pop", "why": "x"},
        {"time": 10.0, "sound": "tick", "why": "x"},
        {"time": 14.0, "sound": "whoosh", "why": "x"},
        {"time": 18.0, "sound": "impact", "why": "x"}]}
    bad = {"placements": [{"time": float(i * 3), "sound": "whoosh", "why": "x"} for i in range(1, 5)]}

    def gate_for(data):
        p = tmp_path / "sfx-plan.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        state = {"artifacts": {"sfx": str(p)}, "stages": {"sfx": {"artifact": str(p)}}}
        return next(g for g in check.report_gates(state, duration) if g["id"] == "sfx_variety")

    assert gate_for(good)["status"] == "pass"
    assert gate_for(bad)["status"] == "fail"


def test_sfx_off_gate_skips_cleanly(tmp_path):
    p = tmp_path / "sfx-plan.json"
    p.write_text(json.dumps({"skipped": True, "placements": []}), encoding="utf-8")
    state = {"artifacts": {"sfx": str(p)},
             "stages": {"sfx": {"artifact": str(p), "skipped": True}}}
    gates = check.report_gates(state, 30.0)
    vg = next(g for g in gates if g["id"] == "sfx_variety")
    assert vg["status"] == "pass" and "skipped" in str(vg["value"])
    sync = check.sfx_sync_gates(state)[0]
    assert sync["status"] == "pass" and "skipped" in str(sync["value"])


# --- items 10-12: options and clean skips ---------------------------------
def _probe():
    return {"path": "clip.mp4", "duration": 60.0, "aspect": 16 / 9, "width": 1920,
            "height": 1080, "quick": {"green_screen": False}}


def _caps():
    return {"ffmpeg": {"filters": {"despill": True}}, "encoder": "libx264"}


def test_build_plan_disables_captions_graphics_and_audio_by_answer():
    plan = build_plan(_probe(), {"job": "edit", "lang": "none", "effects": "none"}, "tutorial",
                      _caps(), "cpu")
    assert plan["captions"]["enabled"] is False and plan["captions"]["lang"] == "none"
    over = apply_option_overrides(plan, {"grade": "skip", "music": "off", "sfx": "off",
                                         "graphics": "off"})
    assert over["grade"]["enabled"] is False and over["grade"]["look"] == "none"
    assert over["audio"]["music_enabled"] is False
    assert over["audio"]["sfx_enabled"] is False
    assert over["graphics"]["enabled"] is False


def test_option_overrides_set_look_language_music_level_and_on_again():
    plan = build_plan(_probe(), {"job": "edit", "lang": "hi"}, "tutorial", _caps(), "cpu")
    over = apply_option_overrides(plan, {"grade_look": "teal-orange", "music": "on",
                                         "music_db": "-16", "sfx": "on", "graphics": "on",
                                         "captions": "on", "lang": "hinglish"})
    assert over["grade"]["enabled"] is True and over["grade"]["look"] == "teal-orange"
    assert over["audio"]["music_enabled"] is True and over["audio"]["music_db"] == -16.0
    assert over["audio"]["sfx_enabled"] is True and over["graphics"]["enabled"] is True
    assert over["captions"]["enabled"] is True and over["captions"]["lang"] == "hinglish"


def test_start_questions_offer_new_options():
    ids = {q["id"] for q in QUESTIONS}
    assert {"grade", "grade_look", "music", "music_db", "sfx", "graphics", "lang"} <= ids
    lang_opts = {o["label"] for q in QUESTIONS if q["id"] == "lang" for o in q["options"]}
    assert "none" in lang_opts
    grade_opts = {o["label"] for q in QUESTIONS if q["id"] == "grade" for o in q["options"]}
    assert {"profile", "choose", "skip"} <= grade_opts


def test_captions_and_grade_off_skip_gates_cleanly(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"captions": {"enabled": False, "lang": "none"},
                                "grade": {"enabled": False, "look": "none"},
                                "graphics": {"enabled": False}}), encoding="utf-8")
    state = {"artifacts": {"plan": str(plan)},
             "stages": {"caption": {"skipped": True}, "grade": {"skipped": True},
                        "graphics": {"skipped": True}, "sfx": {"skipped": True}}}
    cg = check.caption_gates(state)
    assert cg[0]["status"] == "pass" and "skipped" in str(cg[0]["value"])
    mg = check.motion_gates(state)
    assert mg[0]["status"] == "pass" and "skipped" in str(mg[0]["value"])
    pg = check.profile_gates(state, {"profile": {"name": "tutorial", "numbers": {}},
                                     "grade": {"enabled": False, "look": "none"}})
    ids = {g["id"]: g for g in pg}
    assert ids["grade_applied"]["status"] == "pass"
    assert ids["grade_previews"]["status"] == "pass"
    assert "skipped" in str(ids["grade_previews"]["value"])


# --- item 13: background follows presenter camera -------------------------
def _bg_state(tmp_path, plan_shots, bg_shots, mode="follow-presenter", chroma=True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cam_side = tmp_path / "camera.json"
    cam_side.write_text(json.dumps({"mode": "per-shot", "shots": plan_shots}), encoding="utf-8")
    analysis = tmp_path / "chroma.json"
    analysis.write_text(json.dumps({"background_motion": {
        "mode": mode, "shots": bg_shots, "overscan": 1.6}}), encoding="utf-8")
    return {"artifacts": {"camera": str(tmp_path / "camera.mp4")},
            "stages": {"camera": {"sidecar": str(cam_side)},
                       "chroma": {"artifact": str(tmp_path / "chroma.mp4"),
                                  "analysis": str(analysis)}}}


def test_background_camera_follow_gate_matches_and_detects_mismatch(tmp_path):
    shots = [{"index": 1, "start": 0.0, "end": 4.0, "preset": "push-in",
              "zoom_start": 1.0, "zoom_end": 1.08, "x_dir": "center", "y_dir": "center"},
             {"index": 2, "start": 4.0, "end": 8.0, "preset": "pan-right",
              "zoom_start": 1.05, "zoom_end": 1.05, "x_dir": "right", "y_dir": "center"}]
    same = [dict(s) for s in shots]
    g = check.background_camera_gate(_bg_state(tmp_path / "a", shots, same))[0]
    assert g["status"] == "pass" and g["value"]["matched_shots"] == 2
    moved = [dict(s) for s in shots]
    moved[1]["x_dir"] = "left"
    g2 = check.background_camera_gate(_bg_state(tmp_path / "b", shots, moved))[0]
    assert g2["status"] == "fail" and g2["value"]["differences"]
    g3 = check.background_camera_gate(_bg_state(tmp_path / "c", shots, [], mode="static-camera"))[0]
    assert g3["status"] == "pass" and g3["value"]["mode"] == "static-camera"


def test_background_camera_follow_gate_skips_without_replacement():
    g = check.background_camera_gate({"stages": {"chroma": {"effect": "none"}}})[0]
    assert g["status"] == "pass" and "skipped" in str(g["value"])
