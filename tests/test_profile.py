"""Style profiles: data files that change the edit, and the code that reads them."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import cut  # noqa: E402
from _profile import (KEYS, apply_profile, available_profiles, load_profile,  # noqa: E402
                      motion_preset, shot_seconds)
from _motioncards import build_cards  # noqa: E402
from transitions import MAX_LEN, MIN_LEN, duration_for  # noqa: E402
from camera import (SHOT_ZOOM_MAX, SHOT_ZOOM_MIN, assign_shot_moves,  # noqa: E402
                    build_shot_graph, shot_boundaries)

TYPES = {"tutorial", "documentary", "awareness", "motivational", "product", "news"}


def test_every_video_type_has_a_profile_with_every_key():
    assert TYPES <= set(available_profiles())
    for name in TYPES:
        data = load_profile(name)
        for key in KEYS:
            assert key in data, (name, key)
        assert 0 < data["cut_rhythm"] <= 6
        assert data["shot_len"][0] <= data["shot_len"][1]
        assert data["colour_grade"] in ("none", "neutral", "warm", "warm-cinematic", "cool",
                                        "cool-cinematic", "teal-orange", "bw", "bw-beats")


def test_a_profile_is_numbers_only(monkeypatch, tmp_path):
    src = Path("styles/profiles/tutorial.json").read_text(encoding="utf-8")
    data = json.loads(src)
    for key, value in data.items():
        assert isinstance(value, (int, float, str, list, dict)), key
    # a new type is one new file, no code
    for key in ("name", "cut_rhythm"):
        data[key] = "x" if key == "name" else 3.0
    (tmp_path / "x.json").write_text(json.dumps(data), encoding="utf-8")
    assert "x" in available_profiles(tmp_path)


def test_rhythm_and_push_reach_the_plan():
    plan = {"cut": {}, "captions": {}, "audio": {}, "broll": {}}
    out = apply_profile(plan, load_profile("awareness"))
    assert out["video_type"] == "awareness"
    assert out["cut"]["rhythm"] == 1.2
    assert out["motion"]["preset"] == "zoom-in"      # a 16 % push is a real move
    assert out["captions"]["style"] == "accuse"
    assert out["captions"]["words_per_line"] == [1, 1]
    assert out["broll"]["hero"] == 1
    assert out["grade"]["mode"] == "bw-beats"
    assert out["audio"]["silence_before_line"] == 0.5
    slow = apply_profile(plan, load_profile("tutorial"))
    assert slow["motion"]["preset"] == "subtle" and motion_preset(load_profile("product")) == "zoom-in"


def test_the_rhythm_changes_the_number_of_cuts():
    segments = [(0.0, 20.0)]
    fast, fast_marks = cut.fit_rhythm(segments, shot_seconds(load_profile("product")), {"strength": 1.08, "every": 4.0})
    slow, slow_marks = cut.fit_rhythm(segments, shot_seconds(load_profile("documentary")), None)
    assert len(fast) > len(slow) > 1
    assert len(fast_marks) >= 1                       # rhythm joins carry a punch-in
    assert slow_marks == [] or len(slow_marks) <= len(fast_marks)


def test_rhythm_merges_dense_short_shots_and_keeps_sentence_breaks():
    segs = [(0.0, 2.2), (2.35, 4.4), (4.55, 6.6), (9.0, 11.0), (11.1, 13.0)]
    out, _ = cut.fit_rhythm(segs, 4.5, None)
    assert len(out) < len(segs)                     # short shots joined instead of more cuts
    assert (0.0, 4.4) in out                        # 0.15 s pause restored inside one shot
    assert any(b <= 9.0 for _a, b in out)           # 2.4 s pause stays a cut
    dur = sum(b - a for a, b in out)
    assert abs((len(out) - 1) / dur * 10 - 10 / 4.5) < 0.8


def test_a_punch_zoom_is_written_into_the_graph():
    graph = cut.build_filtergraph([(0.0, 2.0), (2.0, 4.0)], has_audio=False, fps=30,
                                  size=(1920, 1080), punch=[1], punch_strength=1.08)
    assert "scale=2072:1166" in graph                 # 1.08 x, even pixels
    assert "crop=1920:1080" in graph


def test_transition_length_is_always_seen():
    for strength in (-1, 0, 0.2, 0.5, 1, 5):
        assert MIN_LEN <= duration_for(strength) <= MAX_LEN


def test_per_shot_moves_cover_cuts_and_stay_in_range():
    words = [{"w": "पहला", "s": 0.5, "e": 1.0}, {"w": "वाक्य।", "s": 1.0, "e": 1.5},
             {"w": "दूसरा", "s": 6.0, "e": 6.5}]
    bounds = shot_boundaries(20.0, cuts=[5.0, 11.0], words=words)
    assert bounds[0] == 0.0 and bounds[-1] == 20.0
    assert 5.0 in bounds and 11.0 in bounds and 6.0 in bounds
    shots = assign_shot_moves(bounds, seed=3)
    assert len(shots) >= 4
    moves = [s["preset"] for s in shots]
    assert all(a != b for a, b in zip(moves, moves[1:]))
    assert len(set(moves)) >= 3
    for s in shots:
        assert SHOT_ZOOM_MIN <= s["zoom_start"] <= SHOT_ZOOM_MAX
        assert SHOT_ZOOM_MIN <= s["zoom_end"] <= SHOT_ZOOM_MAX
    graph, label = build_shot_graph(shots, 1920, 1080, 30)
    assert label == "v" and "zoompan" in graph and f"concat=n={len(shots)}" in graph


def test_profile_cards_filter_the_motion_graphics():
    transcript = {"words": [{"w": "w", "s": 0.2, "e": 0.8}],
                  "segments": [{"s": 0.0, "e": 4.0, "text": "भारत में भ्रष्टाचार एक आदत है"},
                               {"s": 20.0, "e": 24.0, "text": "यह सबसे लंबा वाक्य है जो दावा कहता है"}]}
    only_claim = build_cards(transcript, 60.0, kinds=["key-claim", "end-card"])
    assert {c["type"] for c in only_claim} <= {"key-claim", "end-card"}
    assert any(c["type"] == "key-claim" for c in only_claim)
    with_source = build_cards(transcript, 60.0, kinds=["source-card"], source="स्रोत: Pixabay")
    assert with_source and with_source[0]["type"] == "source-card"
