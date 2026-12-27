"""Folder roles, camera-move math and b-roll slotting — the new surface, pinned."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import assets  # noqa: E402
import camera  # noqa: E402
from broll import build_graph, plan_inserts  # noqa: E402

PANEL = {"x": 116, "y": 88, "w": 1688, "h": 740, "band_top": 844,
         "margin": {"top": 88, "bottom": 236, "side": 116}}


@pytest.mark.parametrize("name,role", [
    ("video.mp4", "video"), ("main.mov", "video"), ("hero.webm", "video"),
    ("background.png", "background"), ("background.wav", "music"),
    ("background.mp4", "broll"), ("music.mp3", "music"), ("bgm.wav", "music"),
    ("b-roll-1.jpg", "broll"), ("cutaway_town.png", "broll"), ("logo.png", "overlay"),
    ("captions.srt", "subtitles"), ("notes.txt", None),
])
def test_role_for_names_and_kinds(name, role):
    assert assets.role_for(Path(name))[0] == role


def _write(folder: Path, name: str, size: int = 4) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def test_scan_picks_the_named_video_and_keeps_the_rest_as_broll(tmp_path, monkeypatch):
    for name in ("video.mp4", "extra.mp4", "background.png", "background.wav", "logo.png"):
        _write(tmp_path, name)
    monkeypatch.setattr(assets, "probe_asset", lambda p: {"path": str(p), "name": p.name,
                                                          "kind": assets.kind_of(p.suffix),
                                                          "bytes": 4, "duration": 10.0})
    manifest = assets.scan(tmp_path)
    roles = manifest["roles"]
    assert Path(roles["video"]).name == "video.mp4"
    assert Path(roles["background"]).name == "background.png"
    assert Path(roles["music"]).name == "background.wav"
    assert [Path(p).name for p in roles["broll"]] == ["extra.mp4"]
    assert [Path(p).name for p in roles["overlays"]] == ["logo.png"]


def test_scan_refuses_a_folder_without_video(tmp_path, monkeypatch):
    _write(tmp_path, "background.wav")
    monkeypatch.setattr(assets, "probe_asset", lambda p: {"path": str(p), "name": p.name,
                                                          "kind": "audio", "bytes": 4})
    with pytest.raises(Exception, match="no video"):
        assets.scan(tmp_path)


def test_zoom_expression_starts_and_ends_where_the_preset_says():
    assert camera.zoom_expr(1.0, 1.14, 100).split("+")[0] == "1.0000"
    expr = camera.zoom_expr(1.14, 1.0, 100)
    assert expr.startswith("1.1400+(-0.1400)")
    assert camera.zoom_expr(1.16, 1.16, 100) == "1.1600"


def test_motion_filter_targets_the_deliverable_and_crops_to_canvas():
    vf = camera.motion_filter("ken-burns", 1612, 1080, 1920, 30)
    assert "s=1080x1920" in vf
    assert "zoompan=z='1.0500+" in vf
    assert "scale=1728:3072" in vf                       # 1.6 canvas, rounded even
    assert vf.endswith("format=yuv420p")


def test_motion_filter_pans_stay_inside_the_frame():
    left = camera.motion_filter("pan-left", 900, 1080, 1920, 30)
    right = camera.motion_filter("pan-right", 900, 1080, 1920, 30)
    assert "x='(iw-iw/zoom)*(1-on/900)'" in left
    assert "x='(iw-iw/zoom)*on/900'" in right
    assert "z='1.1600'" in left                          # constant zoom while panning


def test_unknown_preset_is_rejected():
    with pytest.raises(Exception, match="unknown motion preset"):
        camera.motion_filter("wipe", 100, 1080, 1920, 30)


SEGMENTS = [
    {"s": 0.0, "e": 2.0, "text": "नमस्कार साथियों"},
    {"s": 2.0, "e": 6.0, "text": "मैं बाजार गया और 40 रुपये दिये"},
    {"s": 7.0, "e": 8.0, "text": "बाजार में 4 दुकानें"},
    {"s": 9.0, "e": 13.0, "text": "गांव का किसान खेत में"},
    {"s": 14.0, "e": 18.0, "text": "स्कूल और अस्पताल दूर"},
    {"s": 19.5, "e": 21.0, "text": "मैं चाहता हूं कि सब समझें"},
]


def test_plan_inserts_avoids_the_hook_and_the_tail():
    slots, skipped = plan_inserts(SEGMENTS, {"captions": {}}, duration=22.0, count=2)
    starts = [s["start"] for s in slots]
    assert starts and all(1.5 <= s <= 20.5 for s in starts)
    assert not any(s["text"] == "नमस्कार साथियों" for s in slots)
    assert any("hook or the last beat" in s["why"] for s in skipped)


def test_plan_inserts_clamps_length_and_respects_count():
    slots, _ = plan_inserts(SEGMENTS, {"captions": {}}, duration=22.0, count=9)
    assert 0 < len(slots) <= 3                  # the 10 s gap, not the count, is the limit
    assert all(1.5 <= s["dur"] <= 4.0 for s in slots)


def test_plan_inserts_is_empty_without_count_or_transcript():
    assert plan_inserts(SEGMENTS, {"captions": {}}, 22.0, 0) == ([], [])
    assert plan_inserts([], {"captions": {}}, 22.0, 3) == ([], [])


def test_build_graph_opens_and_closes_every_window():
    inserts = [{"start": 3.0, "dur": 2.0, "kind": "image"},
               {"start": 9.0, "dur": 1.5, "kind": "image"}]
    graph, label = build_graph(inserts, 1080, 1920, 30)
    assert label == "v2"
    assert "enable='between(t,3.000,5.000)'" in graph
    assert "enable='between(t,9.000,10.500)'" in graph
    assert graph.count("format=rgba") == 2               # alpha is what makes the fade work
    assert "[v1][o2]overlay" in graph                    # second insert stacks on the first
    assert graph.count("zoompan=z='1.0000+") == 2        # stills reuse camera.py's move, not a copy
    # every insert covers the whole frame: overlay at 0,0, no panel rect
    assert graph.count("overlay=x=0:y=0") == 2


def test_hero_circle_uses_the_mask_alpha_not_its_luma():
    # the hero mask is white everywhere with the circle only in alpha; merging
    # the raw RGBA input made an opaque square instead of a circle
    inserts = [{"start": 1.0, "dur": 3.5, "kind": "video", "layout": "hero-circle",
                "hero": {"size": 576, "mask_input": 2}}]
    graph, label = build_graph(inserts, 1280, 720, 30)
    assert "[2:v]format=rgba,alphaextract[mk1]" in graph
    assert "[th1][mk1]alphamerge[cir1]" in graph
    assert label == "v1"


def test_presenter_shot_moves_are_eased_and_clearly_visible():
    assert camera.SHOT_ZOOM_MAX >= 1.10 and camera.SHOT_ZOOM_MAX <= 1.12
    names = set(camera.SHOT_MOVES)
    assert {"push-in", "pull-out", "pan-left", "pan-right", "tilt-up", "tilt-down",
            "diagonal-drift"} <= names
    shots = camera.assign_shot_moves([0.0, 3.0, 6.0, 9.0, 12.0, 15.0, 18.0], seed=5)
    moves = [s["preset"] for s in shots]
    assert all(a != b for a, b in zip(moves, moves[1:]))
    graph, label = camera.build_shot_graph(shots, 1920, 1080, 30)
    assert label == "v" and "3-2*" in graph and "zoompan=" in graph
    eased = camera.eased_zoom_expr(1.0, 1.11, 90)
    assert eased.startswith("1.0000+(0.1100)*") and "on/90" in eased
    assert camera.eased_axis_expr("center", 90, "x") == "(iw-iw/zoom)/2"


def test_every_non_pan_move_has_real_zoom_and_pans_are_shift_based():
    for name in ("push-in", "pull-out", "tilt-up", "tilt-down",
                 "diagonal-drift", "diagonal-back"):
        spec = camera.SHOT_MOVES[name]
        assert abs(spec["zoom_end"] - spec["zoom_start"]) >= camera.SHOT_SCALE_MIN
    for name in ("pan-left", "pan-right"):
        spec = camera.SHOT_MOVES[name]
        assert abs(spec["zoom_end"] - spec["zoom_start"]) < 1e-6
        assert spec["x_dir"] != "center"


def test_camera_gate_needs_scale_on_tilt_and_shift_on_pan(tmp_path):
    import json
    import check

    def shot(i, preset, zs, ze, xdir, sd, sh):
        return {"index": i, "preset": preset, "zoom_start": zs, "zoom_end": ze,
                "x_dir": xdir, "y_dir": "center",
                "measured": {"scale_delta": sd, "shift_px": sh, "moving": True}}

    data = {"mode": "per-shot", "shots": [
        shot(1, "tilt-up", 1.0, 1.10, "center", 0.10, 40.0),
        shot(2, "pan-left", 1.06, 1.06, "rtl", 0.0, 60.0)]}
    side = tmp_path / "camera.json"
    side.write_text(json.dumps(data), encoding="utf-8")
    state = {"stages": {"camera": {"sidecar": str(side)}}}
    assert check.camera_gates(state)[0]["status"] == "pass"
    # a tilt that only shifts (no measured zoom) and a pan that only zooms fail
    data["shots"][0]["measured"]["scale_delta"] = 0.001
    data["shots"][1]["measured"]["shift_px"] = 10.0
    side.write_text(json.dumps(data), encoding="utf-8")
    gate = check.camera_gates(state)[0]
    assert gate["status"] == "fail" and gate["value"]["measured_static"] == [1, 2]
