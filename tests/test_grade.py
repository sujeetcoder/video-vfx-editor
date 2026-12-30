"""Colour grade: ffmpeg-only filter builder, profile switch, measured gate."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import _profile  # noqa: E402
import grade  # noqa: E402


def test_builder_uses_only_ffmpeg_colour_filters():
    spec = grade.grade_spec({"grade": {"look": "warm-cinematic", "strength": 0.65,
                                       "white_balance": 0.22, "vibrance": 0.25,
                                       "grain": 0.06, "vignette": 0.22}})
    chain = grade.look_chain(spec)
    assert spec["look"] == "warm-cinematic" and spec["strength"] == 0.65
    for part in ("colortemperature=temperature=", "colorbalance=", "eq=", "vibrance=intensity=",
                 "noise=alls=", "vignette=angle="):
        assert part in chain, part
    allowed = ("colortemperature", "colorbalance", "eq", "vibrance", "noise", "vignette", "hue",
               "lut3d")
    assert all(tok.split("=")[0] in allowed for tok in chain.split(","))
    # strength 0 and look none mean no grade at all
    assert grade.look_chain({**spec, "strength": 0.0}) == ""
    assert grade.look_chain(grade.grade_spec({"colour_grade": "none"})) == ""
    assert grade.look_chain(grade.grade_spec({"grade": {"look": "neutral"}})) in ("", "eq=saturation=1.000")


def test_each_look_has_a_chain_and_zero_amounts_turn_off():
    for look in ("warm", "warm-cinematic", "cool", "cool-cinematic", "teal-orange", "bw"):
        spec = grade.grade_spec({"grade": {"look": look}})
        chain = grade.look_chain(spec)
        assert chain, look
    # every amount at 0 turns the optional filters off
    bare = grade.grade_spec({"grade": {"look": "warm-cinematic", "white_balance": 0.0,
                                       "vibrance": 0.0, "grain": 0.0, "vignette": 0.0}})
    chain = grade.look_chain(bare)
    assert "colortemperature" not in chain and "vibrance" not in chain
    assert "noise" not in chain and "vignette" not in chain
    teal = grade.look_chain(grade.grade_spec({"grade": {"look": "teal-orange"}}))
    assert "bs=" in teal and "rh=" in teal and "colorbalance" in teal
    bw = grade.look_chain(grade.grade_spec({"grade": {"look": "bw"}}))
    assert "hue=s=0" in bw and "vibrance" not in bw


def test_bw_beats_is_time_based_and_awareness_style_is_intact():
    aw = _profile.load_profile("awareness")
    plan = _profile.apply_profile({"audio": {}}, aw)
    assert plan["grade"]["mode"] == "bw-beats" and plan["grade"]["look"] == "bw-beats"
    spec = plan["grade"]
    assert grade.look_chain(spec) == ""                  # nothing outside the beats
    beat = grade.look_chain(spec, force_mono=True)
    assert "hue=s=0" in beat
    segs = grade.segment_plan(10.0, [{"start": 2.0, "end": 2.5}, {"start": 6.0, "end": 6.6}])
    for seg in segs:
        seg["filters"] = beat if seg["graded"] else ""
    graph = grade.build_graph(segs, 30)
    assert graph.count("hue=s=0") == 2 and "concat=n=5" in graph and "fps=30" in graph
    single = grade.build_graph([{"start": 0.0, "end": 5.0, "graded": True, "filters": "hue=s=0"}], 30)
    assert "concat" not in single and "hue=s=0" in single and single.endswith("format=yuv420p[v]")


def test_lut_file_is_optional_and_used_when_present(tmp_path):
    cube = tmp_path / "look.cube"
    cube.write_text("TITLE test\nLUT_3D_SIZE 2\n", encoding="utf-8")
    spec = grade.grade_spec({"grade": {"look": "warm", "lut": str(cube)}})
    assert "lut3d=file=" in grade.look_chain(spec)
    missing = grade.grade_spec({"grade": {"look": "warm", "lut": str(tmp_path / "gone.cube")}})
    assert "lut3d" not in grade.look_chain(missing)


def _solid_clip(tmp_path, name, hex_color):
    import subprocess
    out = tmp_path / name
    subprocess.run([grade.ffmpeg_bin(), "-y", "-v", "error", "-f", "lavfi", "-i",
                    f"color=c={hex_color}:s=320x180:d=0.6:r=10", "-pix_fmt", "yuv420p", str(out)],
                   check=True, capture_output=True)
    return out


def test_luma_compensation_matches_bright_and_dark_frames(tmp_path):
    spec = grade.grade_spec({"grade": {"look": "warm-cinematic", "strength": 0.65,
                                       "white_balance": 0.22, "vibrance": 0.25,
                                       "grain": 0.06, "vignette": 0.22}})
    chain = grade.look_chain(spec)
    times = [0.1, 0.3, 0.5]
    for name, col in (("bright.mp4", "0xC8B49A"), ("dark.mp4", "0x3A2E26")):
        clip = _solid_clip(tmp_path, name, col)
        src = grade._probe_mean_luma(clip, times, "")
        look = grade._probe_mean_luma(clip, times, chain)
        comp = grade.match_luma(clip, times, chain, src, look, 0.65)
        assert comp["mode"] == "luma-match" and comp["brightness"] != 0.0
        after = grade._probe_mean_luma(clip, times, grade.look_chain(spec, brightness=comp["brightness"]))
        assert abs(after - src) <= grade.LUMA_TOLERANCE
        # strength scales the correction: half strength lands near the look again
        half = grade.match_luma(clip, times, chain, src, look, 0.5)
        assert abs(half["brightness"]) < abs(comp["brightness"])


def test_grade_gate_rejects_luma_shift_above_tolerance():
    spec = grade.grade_spec({"grade": {"look": "warm-cinematic", "strength": 0.65}})
    chain = grade.look_chain(spec)
    moved = _measured({"saturation_delta": 0.08, "luma_delta": -9.4, "rgb_delta": [3.0, -12.0, -27.0]})
    ok, reasons = grade.grade_pass(spec, moved, chain)
    assert not ok and "luma" in reasons[0]
    matched = _measured({"saturation_delta": 0.08, "luma_delta": -0.4, "rgb_delta": [3.0, -12.0, -27.0]})
    ok2, _ = grade.grade_pass(spec, matched, chain)
    assert ok2


def test_tutorial_profile_selects_a_grade_and_music():
    tut = _profile.load_profile("tutorial")
    plan = _profile.apply_profile({"audio": {}}, tut)
    g = plan["grade"]
    assert g["look"] == "cool-cinematic" and 0 < g["strength"] <= 1
    assert g["grain"] > 0 and g["vignette"] > 0 and g["vibrance"] > 0
    assert "colortemperature" in grade.look_chain(g)
    assert grade.DEFAULT_LOOK == "cool-cinematic"
    assert grade.PREVIEW_LOOKS[0] == "cool-cinematic"


def _measured(delta, after=None, in_beat=None, out_beat=None):
    return {"before": {"sat": 0.30, "luma": 100.0, "p5": 20.0, "p95": 220.0, "rgb": [100, 100, 100]},
            "after": after or {"sat": 0.36, "luma": 101.0, "p5": 18.0, "p95": 222.0,
                               "rgb": [105, 100, 94]},
            "delta": delta, "in_beat": in_beat or [], "out_beat": out_beat or []}


def test_grade_gate_needs_a_measured_change_and_readable_frames():
    spec = grade.grade_spec({"grade": {"look": "warm-cinematic", "strength": 0.65}})
    chain = grade.look_chain(spec)
    ok, reasons = grade.grade_pass(spec, _measured({"saturation_delta": 0.06, "luma_delta": 1.0,
                                                    "rgb_delta": [5.0, 0.0, -6.0]}), chain)
    assert ok and not reasons
    # no measured change: fail
    flat = grade.grade_spec({"grade": {"look": "cool", "strength": 1.0}})
    ok2, reasons2 = grade.grade_pass(flat, _measured({"saturation_delta": 0.0, "luma_delta": 0.1,
                                                      "rgb_delta": [0.1, 0.0, 0.1]}),
                                     grade.look_chain(flat))
    assert not ok2 and reasons2
    # crushed black or blown white: fail readability
    dark = _measured({"saturation_delta": 0.06, "luma_delta": 1.0, "rgb_delta": [5.0, 0.0, -6.0]},
                     after={"sat": 0.36, "luma": 8.0, "p5": 1.0, "p95": 60.0, "rgb": [8, 8, 8]})
    ok3, reasons3 = grade.grade_pass(spec, dark, chain)
    assert not ok3 and reasons3
    # B&W beats: beat must read 0 saturation, outside must keep colour
    bwb = grade.grade_spec({"bw_beats": 0.35, "colour_grade": "bw-beats"})
    ok4, _ = grade.grade_pass(bwb, _measured({}, in_beat=[0.02], out_beat=[0.40]),
                              grade.look_chain(bwb, force_mono=True))
    assert ok4
    ok5, _ = grade.grade_pass(bwb, _measured({}, in_beat=[0.30], out_beat=[0.40]),
                              grade.look_chain(bwb, force_mono=True))
    assert not ok5
