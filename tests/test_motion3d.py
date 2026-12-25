"""3D motion-graphics helpers: card split, overlay graph, and the gate rules."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _motion3d as m3d  # noqa: E402
import check  # noqa: E402


def test_pick_3d_keeps_lower_third_flat_and_all_scene_types_3d():
    cards = [
        {"type": "lower-third", "start": 0.2, "end": 3.0},
        {"type": "phrase", "start": 30.0, "end": 32.6},
        {"type": "stat-card", "start": 10.0, "end": 12.5},
        {"type": "diagram", "start": 14.0, "end": 17.0},
        {"type": "icon", "start": 18.0, "end": 21.0},
        {"type": "source-card", "start": 22.0, "end": 25.0},
        {"type": "end-card", "start": 70.0, "end": 72.7},
    ]
    flat, big = m3d.pick_3d(cards)
    assert [c["type"] for c in flat] == ["lower-third"]
    assert [c["type"] for c in big] == ["phrase", "stat-card", "diagram", "icon", "source-card", "end-card"]
    many = [{"type": "end-card", "start": i * 5.0, "end": i * 5.0 + 2} for i in range(m3d.MAX_3D + 2)]
    flat, big = m3d.pick_3d(many)
    assert len(big) == m3d.MAX_3D and len(flat) == 2


def test_overlay_chain_shifts_each_sequence_to_its_card_time(tmp_path):
    frames = tmp_path / "frames"
    items = [{"card": {"type": "end-card", "start": 70.5, "end": 72.7}, "frames_dir": str(frames)},]
    inputs, graph, label = m3d.overlay_chain(items)
    assert inputs[:4] == ["-framerate", "30", "-start_number", "1"]
    assert f"{frames}/%04d.png" in " ".join(inputs)
    assert "setpts=PTS-STARTPTS+70.500/TB" in graph
    assert "enable='between(t,70.500,72.700)'" in graph
    assert label == "b0" and graph.endswith("[b0]")


def test_overlay_chain_puts_cards_above_the_flat_ass_layer():
    items = [{"card": {"type": "end-card", "start": 5.0, "end": 7.0}, "frames_dir": "x"}
             for _ in range(2)]
    _, graph, label = m3d.overlay_chain(items, base="v0", first_input=1)
    assert "[v0][g0]overlay" in graph and "[b0][g1]overlay" in graph and label == "b1"


def test_motion3d_gate_skips_cleanly_without_a_renderer():
    gate = check.motion3d_gate({"cards_3d": [], "renderer": "unavailable"})
    assert gate["status"] == "warn" and "skipped" in gate["value"]


def test_motion3d_gate_fails_when_the_marker_is_missing(tmp_path):
    data = {"renderer": "three.js 162", "width": 1920, "height": 1080,
            "cards_3d": [{"type": "end-card", "scene": "end-card",
                          "marker": str(tmp_path / "missing.json"),
                          "frames_dir": str(tmp_path)}]}
    gate = check.motion3d_gate(data)
    assert gate["status"] == "fail"
    assert gate["value"]["cards"][0]["ok"] is False


def test_motion3d_gate_passes_on_a_real_frame(tmp_path):
    from PIL import Image  # part of the local stack; skipped when absent
    frames = tmp_path / "1-end-card"
    frames.mkdir()
    img = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    for y in range(300, 700):
        for x in range(500, 1300):
            img.putpixel((x, y), (12, 18, 32, 230))
    img.save(frames / "0010.png")
    marker = {"scene": "end-card", "engine": "three.js", "revision": "162",
              "frames": 20, "width": 1920, "height": 1080, "render_ms": 1200}
    (frames / "marker.json").write_text(json.dumps(marker), encoding="utf-8")
    data = {"renderer": "three.js 162", "width": 1920, "height": 1080,
            "cards_3d": [{"type": "end-card", "scene": "end-card",
                          "marker": str(frames / "marker.json"),
                          "frames_dir": str(frames)}]}
    gate = check.motion3d_gate(data)
    assert gate["status"] == "pass", gate
    assert gate["value"]["cards"][0]["visible"] and gate["value"]["cards"][0]["inside_safe"]


def test_motion3d_gate_fails_a_blank_frame(tmp_path):
    from PIL import Image
    frames = tmp_path / "1-end-card"
    frames.mkdir()
    Image.new("RGBA", (1920, 1080), (0, 0, 0, 0)).save(frames / "0010.png")
    marker = {"scene": "end-card", "engine": "three.js", "frames": 20,
              "width": 1920, "height": 1080}
    (frames / "marker.json").write_text(json.dumps(marker), encoding="utf-8")
    data = {"renderer": "three.js 162", "width": 1920, "height": 1080,
            "cards_3d": [{"type": "end-card", "scene": "end-card",
                          "marker": str(frames / "marker.json"),
                          "frames_dir": str(frames)}]}
    gate = check.motion3d_gate(data)
    assert gate["status"] == "fail"
    assert gate["value"]["cards"][0]["visible"] is False
