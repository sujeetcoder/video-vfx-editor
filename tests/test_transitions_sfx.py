"""Phase 1: transition decisions and automatic sound placement (pure logic)."""
from __future__ import annotations

import sys
from pathlib import Path

import json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import random  # noqa: E402

from audio import pad_chain  # noqa: E402
from check import tail_verdict  # noqa: E402
from sfx import LIBRARY, density, place_plan  # noqa: E402
from transitions import (MAX_LEN, MIN_LEN, TRANSITION_POOL, build_graph, choose,  # noqa: E402
                         classify, duration_for, ensure_variety, handles, next_type)


# --- transitions ----------------------------------------------------------
def test_length_stays_inside_the_gate():
    assert duration_for(-5) == 0.29      # a topic change is always 0.29-0.30 s
    assert duration_for(0.0) == 0.29
    assert duration_for(1.0) == 0.30
    assert duration_for(99) == 0.30
    assert 0.29 <= MIN_LEN < MAX_LEN <= 0.30


def test_mixed_picker_is_seeded_balanced_and_never_repeats():
    def run(seed, n=45):
        rng = random.Random(seed)
        counts = {t: 0 for t in TRANSITION_POOL}
        seq, last = [], None
        for _ in range(n):
            t = next_type(rng, last, counts)
            seq.append(t)
            counts[t] += 1
            last = t
        return seq, counts

    seq, counts = run(42)
    assert len(set(seq)) >= 3
    assert all(a != b for a, b in zip(seq, seq[1:]))
    assert max(counts.values()) - min(counts.values()) <= 1
    assert run(42)[0] == seq
    assert run(43)[0] != seq


def test_small_silence_trim_gets_no_transition():
    d = choose(None, 0.0, None)
    assert d["used"] is False and d["length"] == 0.0
    assert "silence" in d["reason"]


def test_no_two_transitions_inside_the_gap():
    d = choose("dissolve", 0.5, since_previous=0.7)
    assert d["used"] is False and "since the last transition" in d["reason"]


def test_classify_only_returns_moving_looks():
    light = classify({"luma_delta": 40, "colour_delta": 60, "structure": 0.8}, True)
    assert light[0] == "slide"          # a light change still slides: it must be seen
    jump = classify({"luma_delta": 1, "colour_delta": 2, "structure": 0.30}, True)
    assert jump[0] == "slide"
    steady = classify({"luma_delta": 1, "colour_delta": 2, "structure": 0.97}, True)
    assert steady[0] == "zoom"          # no cross dissolve: it is too quiet to notice
    drift = classify({"luma_delta": 1, "colour_delta": 2, "structure": 0.70}, True)
    assert drift[0] == "zoom"
    assert classify({"luma_delta": 1, "colour_delta": 2, "structure": 0.99}, False) == (None, 0.0)


def test_variety_promotes_a_spaced_phrase_pause_on_steady_footage():
    segs = [(0.0, 4.0), (4.5, 10.0), (11.0, 16.0), (20.0, 26.0)]
    cuts = [
        {"index": 1, "time": 4.0, "pause": 0.5, "used": True, "type": "zoom", "length": 0.29,
         "reason": "x", "sentence_break": True, "marks": {"structure": 0.9}},
        {"index": 2, "time": 10.0, "pause": 1.0, "used": False, "type": None,"length": 0.0,
         "reason": "y", "sentence_break": False, "marks": {"structure": 0.9}},
        {"index": 3, "time": 16.0, "pause": 4.0, "used": True, "type": "zoom", "length": 0.29,
         "reason": "z", "sentence_break": True, "marks": {"structure": 0.85}},
    ]
    ensure_variety(cuts, segs)
    assert sum(1 for c in cuts if c["used"]) == 3
    promoted = next(c for c in cuts if c.get("promoted"))
    assert promoted["index"] == 2 and promoted["type"] == "zoom" and promoted["length"] >= MIN_LEN


def test_variety_never_forces_a_transition_into_a_tight_gap():
    segs = [(0.0, 4.0), (4.01, 10.0), (10.01, 16.0)]
    cuts = [{"index": 1, "time": 4.0, "pause": 0.01, "used": True, "type": "zoom", "length": 0.29,
             "reason": "x", "sentence_break": True, "marks": {}},
            {"index": 2, "time": 10.0, "pause": 0.01, "used": False, "type": None, "length": 0.0,
             "reason": "y", "sentence_break": False, "marks": {}}]
    ensure_variety(cuts, segs)
    assert sum(1 for c in cuts if c["used"]) == 1


def test_handles_need_source_on_both_sides():
    segs = [(0.0, 2.0), (2.1, 4.0), (10.0, 12.0)]
    cuts = [{"used": True, "length": 0.2}, {"used": False, "length": 0.0}]
    hs = handles(segs, cuts)
    assert hs[0] == 0.05           # only 0.1 s gap: half of it, never more
    assert hs[1] == 0.0            # no transition -> no handle
    wide = handles([(0.0, 2.0), (5.0, 7.0)], [{"used": True, "length": 0.3}])
    assert wide[0] == 0.15         # exactly half the transition, never more


def test_graph_uses_xfade_only_where_a_transition_is_used():
    segs = [(0.0, 1.0), (1.5, 2.5), (3.0, 4.0)]
    cuts = [{"used": True, "type": "slide", "length": 0.5},
            {"used": False, "type": None, "length": 0.0}]
    hs = [0.25, 0.0]
    graph, total, v, a, starts, joins = build_graph(segs, cuts, hs, 1920, 1080, 30)
    assert graph.count("xfade=transition=slideleft") == 1
    assert graph.count("acrossfade=") == 1
    assert graph.count("concat=") == 1
    assert v == "vx2" and a == "ax2"
    # two transitions worth of time is only removed where a blend happens
    assert round(total, 3) == round(1.5 + 1.0 + 1.0 - 0.5, 3)
    assert starts[0] is not None and starts[1] is None


# --- sound design ---------------------------------------------------------
def test_library_has_every_documented_type():
    assert {"whoosh", "riser", "impact", "click", "pop", "swoosh"} <= set(LIBRARY)
    assert set(LIBRARY) == set(__import__("sfx").KINDS)
    assert len(LIBRARY) >= 9
    for _dur, src in LIBRARY.values():
        assert src and "=" in src


def _words(n=20, step=1.0, dur=0.6):
    return [{"w": f"w{i}", "s": i * step, "e": i * step + dur} for i in range(n)]


def test_placement_lands_only_on_real_visual_events():
    words = _words(20)
    words[5]["e"] = words[5]["s"] - 0.5  # long pause before word 6
    cuts = [{"index": 1, "out_time": 4.0, "used": True, "type": "dissolve", "pause": 1.0},
            {"index": 2, "out_time": 12.0, "used": False, "type": None, "pause": 1.2}]
    levels = [1.0] * len(words)
    levels[17] = 9.0  # loudest word of its sentence
    inserts = [{"start": 22.0, "end": 26.0, "layout": "full-frame"}]
    plan = place_plan(60.0, words, cuts, inserts, levels)
    kinds = {p["type"] for p in plan}
    # a used transition and a b-roll cut get sound; pauses, quiet cuts, loud words do not
    assert {"whoosh", "swish", "swoosh"} & kinds
    assert not ({"riser", "pop", "impact", "click"} & kinds)
    assert all(p["beat"] in ("transition", "transition_midpoint", "broll_in", "broll_out", "card_entrance")
               or "transition" in str(p.get("beat")) or "broll" in str(p.get("beat")) for p in plan)
    assert all(p["reason"] and p.get("visual_event") for p in plan)
    times = [p["time"] for p in plan]
    assert times == sorted(times)
    # plain talking-head stretch (only words, no event) gets no sound at all
    assert place_plan(30.0, _words(10), [], [], levels) == []


def test_a_breath_trim_gets_no_sound():
    cuts = [{"index": 1, "out_time": 4.0, "used": False, "type": None, "pause": 0.2}]
    plan = place_plan(30.0, [], cuts, [], None)
    assert plan == []
    # no visual event means no sound effect, not even a cadence click
    assert not any(p["type"] in ("whoosh", "swoosh", "swish", "zoom", "riser", "pop", "click") for p in plan)


def test_density_gate_counts_one_per_ten_seconds():
    plan = [{"time": i * 8.0, "type": "click", "gain_db": -14.0, "overlaps_voice": False,
             "reason": "x"} for i in range(9)]
    stat = density(plan, 72.0)
    assert stat["count"] == 9 and stat["ok"] is True
    assert density([], 72.0)["ok"] is False


def test_transition_sound_under_voice_is_ducked():
    words = [{"w": "hello", "s": 4.0, "e": 4.8}]
    cuts = [{"index": 1, "out_time": 4.3, "used": True, "type": "dissolve", "pause": 1.0}]
    plan = place_plan(30.0, words, cuts, [], None)
    assert plan and plan[0]["overlaps_voice"] is True
    assert -12.0 < plan[0]["gain_db"] < -6.0   # ducked under the voice, clearly there
    assert plan[0]["raise_db"] >= 3.0          # and louder than the old mix


def test_cards_get_entrance_sound_and_loud_words_do_not():
    words = _words(20, step=1.0, dur=0.6)
    levels = [1.0] * len(words)
    levels[18] = 9.0
    cards = [{"type": "lower-third", "start": 1.0, "end": 3.0},
             {"type": "end-card", "start": 16.0, "end": 19.0}]
    plan = place_plan(20.0, words, [], [], levels, cards=cards)
    kinds = {p["type"] for p in plan}
    assert "impact" not in kinds and "pop" not in kinds   # no word emphasis sound
    card_hits = [p for p in plan if p["beat"] == "card_entrance"]
    assert len(card_hits) == 2
    assert all(p["type"] in ("tick", "thud", "click", "swish", "chime", "rise", "stamp")
               for p in card_hits)
    assert all("card" in p["reason"] and p["why"] for p in card_hits)
    assert [round(p["time"], 2) for p in card_hits] == [1.0, 16.0]
    # segments without a card or cut get no sound
    segs = [{"s": 0, "e": 5}, {"s": 5, "e": 10}, {"s": 10, "e": 15}]
    assert place_plan(20.0, words, [], [], levels, segments=segs) == []


def test_audio_tail_pad_and_verdict():
    chain = pad_chain("loudnorm=I=-14", 12.5)
    assert "apad=whole_dur=12.500" in chain and "atrim=start=0:end=12.500" in chain
    assert tail_verdict(10.0, 10.0, -20.0)["ok"] is True
    assert tail_verdict(10.0, 8.0, -20.0)["ok"] is False
    assert tail_verdict(10.0, 10.0, -60.0)["ok"] is False


def test_sfx_effects_are_beat_locked_with_no_lead():
    words = [{"w": "एक", "s": 2.0, "e": 2.4}, {"w": "दो", "s": 2.5, "e": 2.9}]
    cuts = [{"index": 1, "out_time": 5.1234, "used": True, "type": "slide"}]
    cards = [{"type": "end-card", "start": 9.71, "end": 12.7}]
    plan = place_plan(14.0, words, cuts, [], [1.0, 9.0], cards=cards)
    assert plan and all(p.get("beat_time") is not None for p in plan)
    assert all(0.0 <= p["offset_ms"] <= 1.0 for p in plan)
    trans = next(p for p in plan if p["beat"] == "transition_midpoint")
    assert trans["type"] in ("swoosh", "swish", "whoosh")   # slide transition family
    assert trans["time"] == 5.124 and trans["beat_time"] == 5.1234
    card_hit = next(p for p in plan if p["beat"] == "card_entrance")
    assert card_hit["time"] == 9.71 and card_hit["beat_time"] == 9.71


def test_sfx_sync_gate_fails_on_lead_and_late_effects(tmp_path):
    import check
    plan = tmp_path / "sfx-plan.json"
    ok_rows = [{"time": 5.0, "type": "pop", "beat": "card_entrance", "beat_time": 5.0,
                "offset_ms": 0.0}]
    plan.write_text(json.dumps({"placements": ok_rows}), encoding="utf-8")
    state = {"artifacts": {"sfx": str(plan)}}
    gate = check.sfx_sync_gates(state)[0]
    assert gate["status"] == "pass" and gate["value"]["max_lead_ms"] == 0.0
    early = [{"time": 4.7, "type": "pop", "beat": "card_entrance", "beat_time": 5.0,
              "offset_ms": -300.0}]
    plan.write_text(json.dumps({"placements": early}), encoding="utf-8")
    gate = check.sfx_sync_gates(state)[0]
    assert gate["status"] == "fail" and gate["value"]["max_lead_ms"] == 300.0
    late = [{"time": 5.08, "type": "pop", "beat": "card_entrance", "beat_time": 5.0,
             "offset_ms": 80.0}]
    plan.write_text(json.dumps({"placements": late}), encoding="utf-8")
    assert check.sfx_sync_gates(state)[0]["status"] == "fail"


def test_sfx_delivered_gate_fails_when_one_effect_adds_little(tmp_path):
    import check
    placements = [
        {"time": 1.0, "type": "pop", "gain_db": -8.0, "raise_db": 6.0, "baseline_db": -14.0},
        {"time": 5.0, "type": "whoosh", "gain_db": -9.0, "raise_db": 5.0, "baseline_db": -14.0},
    ]
    audibility = [
        {"time": 1.0, "type": "pop", "delta_db": -0.4, "sfx_peak_db": -15.4, "voice_rms_db": -15.0},
        {"time": 5.0, "type": "whoosh", "delta_db": -0.4, "sfx_peak_db": -15.4, "voice_rms_db": -15.0},
    ]
    plan = tmp_path / "sfx-plan.json"
    plan.write_text(json.dumps({"placements": placements, "audibility": audibility}), encoding="utf-8")
    delivery = tmp_path / "delivery.json"

    def gate_for(whoosh_lift):
        rows = [
            {"time": 1.0, "type": "pop", "lift_mean_db": 0.35, "lift_window_s": 0.25,
             "delta_db": -0.4, "sfx_peak_db": -15.4, "voice_rms_db": -15.0},
            {"time": 5.0, "type": "whoosh", "lift_mean_db": whoosh_lift, "lift_window_s": 0.5,
             "delta_db": -0.4, "sfx_peak_db": -15.4, "voice_rms_db": -15.0},
        ]
        delivery.write_text(json.dumps({"rows": rows}), encoding="utf-8")
        state = {"artifacts": {"sfx": str(plan)},
                 "stages": {"audio": {"delivery": str(delivery)}}}
        return next(g for g in check.report_gates(state, 30.0) if g["id"] == "sfx_delivered")

    low = gate_for(0.10)
    assert low["status"] == "fail"
    assert low["value"]["min_mean_lift_db"] == 0.1
    assert [r["time"] for r in low["value"]["below_min_lift"]] == [5.0]
    thin = gate_for(0.22)
    assert thin["status"] == "fail"                      # the old 0.12 floor would pass this
    ok = gate_for(0.34)
    assert ok["status"] == "pass" and ok["value"]["min_mean_lift_db"] == 0.34
