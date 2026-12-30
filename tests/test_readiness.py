"""Official-use readiness: behind-card text keep-out, smooth ducking, audio defects."""
from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import audio  # noqa: E402
import check  # noqa: E402
import textbehind  # noqa: E402


def _write_mask(path: Path, w: int = 480, h: int = 270, frames: int = 30, fps: int = 30) -> None:
    import cv2
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for _ in range(frames):
        img = np.zeros((h, w, 3), dtype=np.uint8)
        # presenter silhouette on the left side
        cv2.rectangle(img, (int(w * 0.10), int(h * 0.05)), (int(w * 0.42), int(h * 0.95)),
                      (255, 255, 255), -1)
        vw.write(img)
    vw.release()


def _write_png(path: Path, w: int, h: int, text_x: int, text_w: int) -> None:
    import cv2
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:] = (40, 30, 20)
    # near-white label block (like the card's white type)
    cv2.rectangle(img, (text_x, int(h * 0.30)), (text_x + text_w, int(h * 0.45)),
                  (248, 248, 250), -1)
    cv2.imwrite(str(path), img)


def test_presenter_clear_rect_finds_the_clear_side(tmp_path):
    mask = tmp_path / "mask.mp4"
    _write_mask(mask, 960, 540, frames=30, fps=30)
    rect = textbehind.presenter_clear_rect(mask, 0.0, 1.0, 960, 540)
    assert rect is not None
    x0, y0, x1, y1 = rect
    # the presenter is on the left (until x ~0.42*width): the clear box is on the right
    assert x0 >= 960 * 0.42
    assert x1 <= 960 and (x1 - x0) >= 960 * 0.22 and (y1 - y0) >= 540 * 0.25


def test_text_clear_proof_passes_on_the_clear_side_and_fails_on_the_presenter(tmp_path):
    mask = tmp_path / "mask.mp4"
    _write_mask(mask, 960, 540, frames=30, fps=30)
    frames = tmp_path / "frames"
    frames.mkdir()
    for i in range(1, 31, 3):
        _write_png(frames / f"{i:04d}.png", 960, 540, int(960 * 0.60), 160)
    good = textbehind.text_clear_proof(frames, mask, 0.0, 1.0, fps=30)
    assert good["ok"] is True and good["text_px"] > 200 and good["text_in_presenter_px"] == 0
    # move the label block over the presenter silhouette: the gate must fail
    for i in range(1, 31, 3):
        _write_png(frames / f"{i:04d}.png", 960, 540, int(960 * 0.15), 160)
    bad = textbehind.text_clear_proof(frames, mask, 0.0, 1.0, fps=30)
    assert bad["ok"] is False and bad["text_in_presenter_px"] > 0


def test_textbehind_gates_require_text_clear_for_behind_card(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    side = work / "textbehind.json"

    def state_for(clear_ok):
        side.write_text(json.dumps({
            "effect": "card_behind", "start": 1.0, "end": 4.0,
            "keepout": [500, 40, 900, 300],
            "behind_card": {"type": "diagram", "text": "x"},
            "proof": {"ok": True, "outside_card_share": 0.9, "inside_presenter_share": 0.99,
                      "text_clear": {"ok": clear_ok, "frames_checked": 5, "text_px": 500,
                                     "text_in_presenter_px": 0 if clear_ok else 300,
                                     "text_in_presenter_share": 0.0 if clear_ok else 0.6}},
        }), encoding="utf-8")
        return {"stages": {"textbehind": {"manifest": str(side)}}}

    ok = {g["id"]: g for g in check.textbehind_gates(state_for(True))}
    assert ok["motion_behind_text_clear"]["status"] == "pass"
    assert ok["motion_behind_presenter"]["status"] == "pass"
    bad = {g["id"]: g for g in check.textbehind_gates(state_for(False))}
    assert bad["motion_behind_text_clear"]["status"] == "fail"
    assert bad["motion_behind_presenter"]["status"] == "fail"


def test_duck_smooth_rule_rejects_pumping_and_cut_probe():
    assert audio.duck_smooth_ok({
        "max_jump_db": 3.2, "jumps_over_2db": 8, "probe_silent_tail_s": 0.03,
        "internal_silence_s": 0.0}) is True
    assert audio.duck_smooth_ok({
        "max_jump_db": 11.0, "jumps_over_2db": 40, "probe_silent_tail_s": 0.0,
        "internal_silence_s": 0.0}) is False
    assert audio.duck_smooth_ok({
        "max_jump_db": 2.0, "jumps_over_2db": 2, "probe_silent_tail_s": 2.75,
        "internal_silence_s": 0.0}) is False
    assert audio.duck_smooth_ok(None) is False


def test_extras_graph_uses_smooth_sidechain_and_no_aloop():
    g = audio.extras_graph("loudnorm", [], 0.89, -6.7, music=True)
    assert "attack=300:release=1200" in g
    assert "knee=8" in g and "threshold=0.03" in g
    assert "aloop" not in g
    pad = audio.pad_chain("loudnorm", 10.0)
    assert "aresample=48000" in pad and "apad=whole_dur=10.000" in pad


def test_extras_graph_ducks_effects_under_speech():
    g = audio.extras_graph("loudnorm", [{"time": 1.0, "gain_db": -12.0}], 0.89, music=False)
    assert "asplit=2[voice][sc]" in g
    assert "[s0][scs]sidechaincompress=threshold=0.001:ratio=20:attack=2:release=80" in g
    both = audio.extras_graph("loudnorm", [{"time": 1.0, "gain_db": -12.0}], 0.89, music=True)
    assert "asplit=3[voice][sc][scs]" in both
    assert "[duck]" in both and "[sduck]" in both


def _wav(path: Path, sig: np.ndarray, sr: int = 48000) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((np.clip(sig, -1, 1) * 32767).astype("<i2").tobytes())


def _clean_tone(dur: float = 2.0, sr: int = 48000) -> np.ndarray:
    t = np.arange(int(dur * sr)) / sr
    x = 0.2 * np.sin(2 * np.pi * 220 * t)
    n = int(0.03 * sr)
    x[:n] *= np.linspace(0, 1, n)
    x[-n:] *= np.linspace(1, 0, n)
    return x


def test_audio_quality_gate_output_and_sfx_tail(tmp_path):
    sr = 48000
    good = tmp_path / "good.wav"
    _wav(good, _clean_tone(2.0, sr), sr)
    gate = check.audio_quality_gate({"artifacts": {}, "stages": {}}, good)[0]
    assert gate["status"] == "pass", gate["value"]
    # abrupt start and end = audible clicks
    bad_sig = 0.4 * np.sin(2 * np.pi * 220 * np.arange(sr) / sr)
    bad = tmp_path / "bad.wav"
    _wav(bad, bad_sig, sr)
    gate2 = check.audio_quality_gate({"artifacts": {}, "stages": {}}, bad)[0]
    assert gate2["status"] == "fail"
    assert gate2["value"]["output"]["ok"] is False
    # an SFX wav whose tail stops at full level fails the tail check
    work = tmp_path / "work"
    lib = work / "sfx"
    lib.mkdir(parents=True)
    t = np.arange(int(0.2 * sr)) / sr
    _wav(lib / "whoosh.wav", 0.35 * np.sin(2 * np.pi * 500 * t), sr)
    plan = {"placements": [{"type": "whoosh", "time": 0.5, "gain_db": -8.0, "sound": "whoosh"}]}
    (lib / "sfx-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    delivery = {"rows": [{"type": "whoosh", "delta_db": -0.2}]}
    (lib / "sfx-delivery.json").write_text(json.dumps(delivery), encoding="utf-8")
    state = {"artifacts": {"sfx": str(lib / "sfx-plan.json")},
             "stages": {"audio": {"delivery": str(lib / "sfx-delivery.json")}}}
    gate3 = check.audio_quality_gate(state, good)[0]
    assert gate3["status"] == "fail"
    row = gate3["value"]["sfx_tails"][0]
    assert row["type"] == "whoosh" and row["ok"] is False
    assert row["tail2ms_vs_peak_db"] > -10.0
