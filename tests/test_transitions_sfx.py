"""Phase 1: transition decisions and automatic sound placement (pure logic)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from sfx import LIBRARY, density, place_plan  # noqa: E402
from transitions import (MIN_LEN, build_graph, choose, classify, duration_for,  # noqa: E402
                         handles)


# --- transitions ----------------------------------------------------------
def test_length_stays_inside_the_gate():
    assert duration_for(-5) == 0.50      # a topic change always gets 0.5 s
    assert duration_for(0.0) == 0.50
    assert duration_for(1.0) == 0.60
    assert duration_for(99) == 0.60
    assert 0.45 <= MIN_LEN < 0.60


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
    assert set(LIBRARY) == {"whoosh", "riser", "impact", "click", "pop", "swoosh"}
    for _dur, src in LIBRARY.values():
        assert src and "=" in src


def _words(n=20, step=1.0, dur=0.6):
    return [{"w": f"w{i}", "s": i * step, "e": i * step + dur} for i in range(n)]


def test_placement_covers_cuts_pauses_and_emphasis():
    words = _words(20)
    words[5]["e"] = words[5]["s"] - 0.5  # long pause before word 6
    cuts = [{"index": 1, "out_time": 4.0, "used": True, "type": "dissolve", "pause": 1.0},
            {"index": 2, "out_time": 12.0, "used": False, "type": None, "pause": 1.2}]
    levels = [1.0] * len(words)
    levels[17] = 9.0  # loudest word of its sentence
    plan = place_plan(60.0, words, cuts, [{"t": 22.0, "score": 4.0}], levels)
    kinds = {p["type"] for p in plan}
    assert "swoosh" in kinds and "whoosh" in kinds and "riser" in kinds and "pop" in kinds
    assert all(p["reason"] for p in plan)
    times = [p["time"] for p in plan]
    assert times == sorted(times)


def test_a_breath_trim_gets_no_whoosh():
    cuts = [{"index": 1, "out_time": 4.0, "used": False, "type": None, "pause": 0.2}]
    plan = place_plan(30.0, [], cuts, [], None)
    # a breath trim earns no transition sound; any cue left is a quiet cadence click
    assert not any(p["type"] in ("whoosh", "swoosh", "riser", "pop") for p in plan)
    assert all(p["type"] == "click" for p in plan)
    assert all(p["reason"] for p in plan)


def test_density_gate_counts_one_per_ten_seconds():
    plan = [{"time": i * 8.0, "type": "click", "gain_db": -14.0, "overlaps_voice": False,
             "reason": "x"} for i in range(9)]
    stat = density(plan, 72.0)
    assert stat["count"] == 9 and stat["ok"] is True
    assert density([], 72.0)["ok"] is False


def test_effects_on_a_word_are_ducked():
    words = [{"w": "hello", "s": 4.0, "e": 4.8}]
    cuts = [{"index": 1, "out_time": 4.3, "used": False, "type": None, "pause": 1.0}]
    plan = place_plan(30.0, words, cuts, [], None)
    assert plan and plan[0]["overlaps_voice"] is True
    assert plan[0]["gain_db"] < -10.0          # ducked under the voice, still audible
    assert plan[0]["raise_db"] >= 3.0          # and louder than the old mix
