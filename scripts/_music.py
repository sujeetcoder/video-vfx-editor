"""Local ambient music bed: generated with Python + NumPy, no download, no API.

The bed is a soft pad made of a few low sines whose frequencies are whole
multiples of 1 / loop_s (65.375 Hz = 523 / 8 s, 98.125 Hz = 785 / 8 s, ...).
Each partial gets a slow amplitude envelope that also repeats every loop. So
sample 0 and sample N of the loop carry the same value and the same slope: the
loop tiles without a click, and the written wav is long enough for the whole
video (whole loops, never shorter than the video).

    python scripts/_music.py --duration 73.5 --out edit/work/music/music-bed.wav --json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import add_common, log, stage  # noqa: E402
from _paths import ensure_edit, project_root, write_json  # noqa: E402

LOOP_S = 8.0            # seconds per musical loop; every partial is k / LOOP_S
SR = 48000
# (frequency Hz, amplitude, LFO cycles per loop, LFO phase, pan) - all k = f * LOOP_S are integers
PARTIALS = (
    (65.375, 0.46, 1, 0.0, 0.0),     # 523 / 8  C2 (bass root)
    (98.125, 0.30, 1, 1.1, -0.25),   # 785 / 8  G2
    (130.75, 0.22, 2, 2.2, 0.20),    # 1046 / 8 C3
    (164.75, 0.16, 1, 0.6, -0.35),   # 1318 / 8 E3
    (196.25, 0.11, 2, 3.1, 0.35),    # 1570 / 8 G3
    (261.50, 0.07, 2, 4.0, 0.0),     # 2092 / 8 C4 (soft shimmer)
    (392.50, 0.035, 1, 5.0, 0.15),   # 3140 / 8 G4, very quiet air
)
TARGET_RMS_DB = -20.0


def loop_samples(loop_s: float = LOOP_S, sr: int = SR) -> dict:
    """Build one seamless stereo loop as float arrays (left, right)."""
    import numpy as np
    n = int(round(loop_s * sr))
    t = np.arange(n, dtype="float64") / sr
    left = np.zeros(n, dtype="float64")
    right = np.zeros(n, dtype="float64")
    for freq, amp, cycles, phase, pan in PARTIALS:
        k = round(freq * loop_s)
        f = k / loop_s  # snap to an exact multiple of 1/loop_s
        lfo = 0.70 + 0.30 * np.cos(2.0 * math.pi * cycles * t / loop_s + phase)
        wave_ = amp * lfo * np.sin(2.0 * math.pi * f * t + phase)
        gl = math.sqrt((1.0 - pan) / 2.0)
        gr = math.sqrt((1.0 + pan) / 2.0)
        left += wave_ * gl
        right += wave_ * gr
    # gentle -3 dB/oct tilt: add a low-passed copy of the loop (circular FFT filter,
    # keeps the loop periodic because the filter works on one exact period)
    spec = np.fft.rfft(left + right)
    freqs = np.fft.rfftfreq(n, 1.0 / sr)
    tilt = 1.0 / np.sqrt(np.maximum(freqs, 20.0) / 20.0)
    tilt[freqs < 20.0] = 0.0
    mono_lp = np.fft.irfft(spec * tilt * 0.05, n=n)
    left = left + mono_lp
    right = right + mono_lp
    # target level + headroom
    peak = max(float(np.max(np.abs(left))), float(np.max(np.abs(right))), 1e-9)
    rms = math.sqrt((float(np.mean(left ** 2)) + float(np.mean(right ** 2))) / 2.0)
    gain = min(10.0 ** (TARGET_RMS_DB / 20.0) / max(rms, 1e-9), 0.80 / peak)
    return {"left": left * gain, "right": right * gain, "n": n, "loop_s": loop_s, "sr": sr}


def loop_metrics(left, right, sr: int = SR) -> dict:
    """Seam check: the wrap step and the slope step of the loop, in dBFS."""
    import numpy as np
    jump = float(max(abs(left[0] - left[-1]), abs(right[0] - right[-1])))
    step = float(max(np.max(np.abs(np.diff(left))), np.max(np.abs(np.diff(right)))))
    slope = float(max(abs((left[1] - left[0]) - (left[0] - left[-1])),
                      abs((right[1] - right[0]) - (right[0] - right[-1]))))
    peak = float(max(np.max(np.abs(left)), np.max(np.abs(right))))
    rms = math.sqrt((float(np.mean(left ** 2)) + float(np.mean(right ** 2))) / 2.0)
    db = lambda v: round(20.0 * math.log10(max(v, 1e-12)), 2)
    # a click is a jump bigger than the natural sample step, or a slope break
    return {"seam_jump": round(jump, 7), "seam_jump_db": db(jump),
            "max_step": round(step, 7), "step_db": db(step),
            "seam_slope_jump": round(slope, 7), "seam_slope_db": db(slope),
            "peak_db": db(peak), "rms_db": db(rms),
            "seamless": bool(jump <= step * 1.05 + 1e-9 and db(slope) <= -60.0)}


def _write_wav(path: Path, left, right, sr: int = SR) -> None:
    import numpy as np
    path.parent.mkdir(parents=True, exist_ok=True)
    inter = np.empty(len(left) * 2, dtype="<i2")
    inter[0::2] = np.clip(np.round(left * 32767.0), -32768, 32767).astype("<i2")
    inter[1::2] = np.clip(np.round(right * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(inter.tobytes())


def generate_bed(bed_path: Path, duration: float, loop_s: float = LOOP_S, sr: int = SR) -> dict | None:
    """Write a local ambient bed at least `duration` seconds long. None on failure."""
    try:
        import numpy as np
    except ImportError:
        log("WARN music: numpy is missing; generated bed skipped")
        return None
    from _guard import heavy
    try:
        with heavy("music"):
            loop = loop_samples(loop_s, sr)
            left, right, n = loop["left"], loop["right"], loop["n"]
            metrics = loop_metrics(left, right, sr)
            need = max(float(duration), loop_s)
            loops = int(math.ceil((need - 1e-6) / loop_s))
            if loops < 1:
                loops = 1
            full_l = np.tile(left, loops)
            full_r = np.tile(right, loops)
            bed_path = Path(bed_path)
            bed_path.parent.mkdir(parents=True, exist_ok=True)
            loop_path = bed_path.with_name(bed_path.stem + "-loop.wav")
            _write_wav(loop_path, left, right, sr)
            _write_wav(bed_path, full_l, full_r, sr)
            # the join between two tiles must be as smooth as the loop wrap
            join_jump = float(max(abs(full_l[n] - full_l[n - 1]), abs(full_r[n] - full_r[n - 1])))
            out = {
                "bed": str(bed_path), "loop": str(loop_path), "generated": True,
                "method": "python-numpy additive periodic pad (no download, no API)",
                "sample_rate": sr, "loop_s": loop_s, "loops": loops,
                "duration": round(full_l.shape[0] / sr, 3),
                "requested_duration": round(float(duration), 3),
                "partials_hz": sorted({round(round(f * loop_s) / loop_s, 4)
                                       for f, *_ in PARTIALS}),
                "seam": metrics,
                "tile_join_jump_db": round(20.0 * math.log10(max(join_jump, 1e-12)), 2),
            }
            write_json(bed_path.with_name("music-bed.json"), out)
            log(f"music: generated {out['duration']:.2f}s bed ({loops} x {loop_s:.1f}s loop, "
                f"seam {metrics['seam_jump_db']:.1f} dBFS)")
            return out
    except Exception as exc:  # noqa: BLE001 - no music is better than a failed run
        log(f"WARN music: generated bed skipped: {str(exc)[:160]}")
        return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate a local ambient music bed")
    add_common(parser)
    parser.add_argument("--duration", type=float, default=60.0, help="seconds to cover")
    parser.add_argument("--out", default=None, help="bed wav path")
    parser.add_argument("--loop", type=float, default=LOOP_S)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    ensure_edit(root)
    out = Path(args.out) if args.out else root / "edit" / "work" / "music" / "music-bed.wav"
    with stage("music", args) as run:
        info = None if args.dry_run else generate_bed(out, args.duration, loop_s=args.loop)
        ok = bool(info and info["duration"] + 1e-6 >= args.duration and info["seam"]["seamless"])
        run.add_check("music_bed", "pass" if ok else ("fail" if info else "warn"),
                      info and {"duration": info["duration"], "loops": info["loops"],
                                "seam_db": info["seam"]["seam_jump_db"]},
                      f"local generated bed >= {args.duration:g}s, seamless loop")
        run.ok(output=str(out) if info else None,
               artifacts=[info["bed"], info["loop"]] if info else [], next_cmd=None)
        if not args.json:
            print(json.dumps(info, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
