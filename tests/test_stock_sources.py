"""Background music: local generator, seamless loop, profile switch, gate."""
import json
import sys
import urllib.error
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import _music  # noqa: E402
import _profile  # noqa: E402


def test_generated_bed_covers_video_and_loops_without_a_click(tmp_path):
    out = tmp_path / "music" / "music-bed.wav"
    info = _music.generate_bed(out, 17.3, loop_s=8.0)
    assert info is not None
    assert info["generated"] is True and _no_network(info)
    assert info["duration"] >= 17.3
    assert info["duration"] == pytest.approx(24.0, abs=1e-6)
    assert info["loops"] == 3 and info["loop_s"] == 8.0
    seam = info["seam"]
    assert seam["seamless"] is True
    assert seam["seam_slope_db"] <= -60.0       # no slope break at the wrap
    assert seam["seam_jump"] <= seam["max_step"] * 1.05
    with wave.open(str(out), "rb") as wf:
        assert wf.getnchannels() == 2 and wf.getframerate() == 48000
        frames = wf.getnframes()
        data = np.frombuffer(wf.readframes(frames), dtype="<i2").astype("float64") / 32768.0
    assert frames == int(24.0 * 48000)
    assert abs(frames / 48000 - info["duration"]) < 1e-6
    # the written file is the same loop tiled: tile 0 equals tile 1 sample for sample
    stereo = data.reshape(-1, 2)
    n = 8 * 48000
    assert np.array_equal(stereo[:n], stereo[n:2 * n])
    assert np.array_equal(stereo[:n], stereo[2 * n:3 * n])
    # seam between tiles in the written file is a normal sample step, not a click
    join = abs(float(stereo[n, 0] - stereo[n - 1, 0]))
    assert join <= float(np.max(np.abs(np.diff(stereo[:n, 0])))) * 1.05
    assert np.max(np.abs(stereo)) <= 0.86 and info["seam"]["rms_db"] == pytest.approx(-20.0, abs=1.0)


def _no_network(info):
    return "no download" in info["method"] and "no API" in info["method"]


def test_generator_uses_python_only_and_handles_bad_path(tmp_path):
    # a path whose parent is a file cannot be written: quiet None, never a crash
    bad = tmp_path / "not_a_dir"
    bad.write_text("x", encoding="utf-8")
    assert _music.generate_bed(bad / "bed.wav", 8.0) is None


def test_profile_music_switch():
    tut = _profile.load_profile("tutorial")
    assert tut["music"] is True and float(tut["music_db"]) == -12.0
    aw = _profile.load_profile("awareness")
    assert aw.get("music") is False          # old profile: music defaults off
    plan = _profile.apply_profile({"audio": {}}, tut)
    assert plan["audio"]["music_enabled"] is True
    assert plan["audio"]["music_db"] == -12.0
    plan2 = _profile.apply_profile({"audio": {}}, aw)
    assert plan2["audio"]["music_enabled"] is False


def test_storyboard_music_row_and_keep_switch(tmp_path, monkeypatch):
    from _storyboard import keep_switch
    import storyboard as sb
    assert keep_switch([{"id": "music", "keep": False}], "music") is False
    assert keep_switch([{"id": "music", "keep": True}], "music") is True
    # the music row text follows the profile switch
    source = Path(sb.__file__).read_text(encoding="utf-8")
    assert "generated ambient bed (local" in source


def _state(tmp_path, sidecar: dict, enabled: bool = True):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"audio": {"music_enabled": enabled, "music_db": -20.0}}), encoding="utf-8")
    mix = tmp_path / "music-mix.json"
    mix.write_text(json.dumps(sidecar), encoding="utf-8")
    return {"artifacts": {"plan": str(plan)},
            "stages": {"audio": {"status": "done", "music": str(mix)}}}


def test_music_gate_passes_and_fails(tmp_path):
    from check import music_gates
    good = {"applied": True, "in_storyboard": True, "generated": True,
            "bed": str(tmp_path / "bed.wav"), "duration": 73.0, "bed_duration": 80.0,
            "bed_info": {"seam": {"seam_jump_db": -54.2}, "loop_s": 8.0},
            "voice_rms_db": -18.0, "bed_speech_unducked_db": -38.0,
            "bed_speech_ducked_db": -41.0, "bed_pause_db": -38.5,
            "bed_vs_voice_db": -23.0, "duck_depth_db": 3.0, "quiet_gain_db": 0.02,
            "bed_line_gain_db": 1.4, "bed_line_lines_above": 5,
            "checks": {"exists": True, "long_enough": True, "seamless": True, "under_voice": True,
                       "audible_in_mix": True, "ducked": True},
            "ok": True, "settings": {"music_db": -20.0, "bed_gain_db": -2.0, "music_enabled": True}}
    gate = music_gates(_state(tmp_path, good))[0]
    assert gate["status"] == "pass" and gate["value"]["duck_depth_db"] == 3.0

    # keep: no in the storyboard leaves the bed out; the gate passes as off
    off = {"applied": False, "in_storyboard": False, "generated": False, "music_enabled": True,
           "reason": "keep: no in the storyboard"}
    gate_off = music_gates(_state(tmp_path, off))[0]
    assert gate_off["status"] == "pass" and "keep: no" in json.dumps(gate_off["value"])

    # profile music off: pass as off
    off2 = dict(off, in_storyboard=True, music_enabled=False, reason="music is off in the profile")
    assert music_gates(_state(tmp_path, off2, enabled=False))[0]["status"] == "pass"

    # enabled but generation failed: fail
    missing = dict(off, in_storyboard=True, music_enabled=True, reason="bed generation skipped")
    assert music_gates(_state(tmp_path, missing))[0]["status"] == "fail"

    # audible bed but no ducking: fail
    bad = dict(good, duck_depth_db=0.4, ok=False,
               checks={**good["checks"], "ducked": False})
    gate_bad = music_gates(_state(tmp_path, bad))[0]
    assert gate_bad["status"] == "fail"

    # bed not shown in the mix (a muted bed): fail even when duck depth is fine
    muted = dict(good, ok=False, checks={**good["checks"], "audible_in_mix": False})
    gate_muted = music_gates(_state(tmp_path, muted))[0]
    assert gate_muted["status"] == "fail"


def test_music_partial_line_gate_passes_real_bed_and_fails_muted_bed():
    """Dense speech has no pause: the bed is proven by its own lines in the mix."""
    import numpy as np
    import audio

    sr = 24000
    t = np.arange(int(sr * 4.0)) / sr
    partials = [65.375, 98.125, 130.75, 164.75, 196.25, 261.5, 392.5]
    # speech-like voice: low tones plus a broadband noise floor (real speech has one;
    # the bed lines are measured above that floor)
    rng = np.random.default_rng(7)
    voice = (0.14 * np.sin(2 * np.pi * 120.0 * t) + 0.05 * np.sin(2 * np.pi * 300.0 * t + 0.3)
             + 0.02 * np.sin(2 * np.pi * 700.0 * t) + 0.015 * np.sin(2 * np.pi * 1400.0 * t)
             + rng.normal(0.0, 0.005, len(t)))
    # a quiet pad of steady partials, about 16 dB under the voice
    bed = np.zeros_like(t)
    for i, f in enumerate(partials):
        bed += 0.007 * np.sin(2 * np.pi * f * t + 0.4 * i)
    starts = [0.4, 1.9]

    muted = audio.bed_line_gain(voice, voice, partials, sr, starts, span=2.0)
    assert muted["median_db"] == 0.0 and not audio.bed_line_pass(muted)

    real = audio.bed_line_gain(voice + bed, voice, partials, sr, starts, span=2.0)
    assert real["median_db"] >= audio.BED_LINE_MIN_DB
    assert real["lines_above"] >= audio.BED_LINE_MIN_LINES
    assert audio.bed_line_pass(real)

    # a bed buried 54 dB under the real bed (effectively silent) fails the same rule
    faint = audio.bed_line_gain(voice + bed * 0.002, voice, partials, sr, starts, span=2.0)
    assert not audio.bed_line_pass(faint)
