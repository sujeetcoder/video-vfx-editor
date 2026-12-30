#!/usr/bin/env python3
"""Apply the profile's colour grade to the picture, once, before the text.

    python scripts/grade.py broll.mp4 --json              # uses plan.grade
    python scripts/grade.py broll.mp4 --mode cool-cinematic --json

Every look is a chain of FFmpeg's own colour filters: no extra tool, no
download, no API, safe on an 8 GB machine (one decode + one encode, video only).
The look comes from the profile's `grade` block: look name, strength 0..1, white
balance, vibrance, grain and vignette amounts (0 = off) and an optional .cube
LUT file. One encode pass (`--filter_complex_script`) carries the whole chain.

`bw-beats` is a time-based grade: the picture turns black and white only inside
short windows around the hard cuts, so the serious beats read differently from
the rest of the video. The window list comes from transitions.json, never from a
fixed time. The awareness profile keeps that look.

The stage is measured on real frames: source frames before and graded frames
after at the same times (mean saturation, mean RGB, mean luma, luma p5/p95).
The gate reads those numbers. Because the grade runs before textbehind, caption
and graphics, every word and card is drawn after the grade and stays readable.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, filter_script_flag  # noqa: E402
from _contract import add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, project_root,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir, write_json)

GRADES = ("none", "neutral", "warm", "warm-cinematic", "cool", "cool-cinematic",
          "teal-orange", "bw", "bw-beats")
# Per-look defaults (at strength 1.0). Amounts: white_balance signed (+ warm,
# - cool), vibrance 0..1, grain 0..1, vignette 0..1; 0 = off. `balance` uses the
# ffmpeg colorbalance axes (shadows s, midtones m, highlights h).
LOOKS = {
    "none": {},
    "neutral": {"wb": 0.0, "vibrance": 0.0, "grain": 0.0, "vignette": 0.0, "sat": 1.0, "contrast": 1.0},
    "warm": {"wb": 0.18, "vibrance": 0.10, "grain": 0.0, "vignette": 0.0, "sat": 1.10, "contrast": 1.03,
             "balance": {"rm": 0.05, "gm": 0.015, "bm": -0.05}},
    "warm-cinematic": {"wb": 0.22, "vibrance": 0.22, "grain": 0.06, "vignette": 0.22,
                       "sat": 1.06, "contrast": 1.06,
                       "balance": {"rs": 0.02, "bs": -0.03, "rm": 0.05, "gm": 0.015, "bm": -0.06,
                                   "rh": 0.04, "bh": -0.04}},
    "cool": {"wb": -0.14, "vibrance": 0.08, "grain": 0.0, "vignette": 0.0, "sat": 1.05, "contrast": 1.02,
             "balance": {"rm": -0.04, "bm": 0.06}},
    "cool-cinematic": {"wb": -0.20, "vibrance": 0.16, "grain": 0.05, "vignette": 0.20,
                       "sat": 1.03, "contrast": 1.06,
                       "balance": {"rs": -0.03, "bs": 0.05, "rm": -0.04, "bm": 0.06,
                                   "rh": -0.02, "bh": 0.04}},
    "teal-orange": {"wb": 0.05, "vibrance": 0.25, "grain": 0.05, "vignette": 0.18,
                    "sat": 1.08, "contrast": 1.07,
                    "balance": {"rs": -0.08, "gs": 0.04, "bs": 0.14, "rh": 0.12, "gh": 0.04,
                                "bh": -0.10}},
    "bw": {"wb": 0.0, "vibrance": 0.0, "grain": 0.03, "vignette": 0.16, "sat": 1.0,
           "contrast": 1.10, "mono": True},
    "bw-beats": {"wb": 0.0, "vibrance": 0.0, "grain": 0.0, "vignette": 0.0, "sat": 1.0,
                 "contrast": 1.10, "mono": True},
}
BALANCE_KEYS = ("rs", "gs", "bs", "rm", "gm", "bm", "rh", "gh", "bh")
# After the look and the luma compensation, the graded mean luma must stay this
# close to the source mean luma so the picture does not get muddy or washed out.
LUMA_TOLERANCE = 4.0
# the three looks shown on one frame for the user to choose from
PREVIEW_LOOKS = ("cool-cinematic", "warm-cinematic", "teal-orange")
DEFAULT_LOOK = "cool-cinematic"


def grade_spec(source: dict | None) -> dict:
    """Normalise a profile `grade` block (or plan grade) into one spec dict."""
    src = source or {}
    g = src.get("grade") if isinstance(src.get("grade"), dict) else None
    if g is None:
        g = src
    legacy = str(src.get("colour_grade") or g.get("mode") or "none")
    look = str(g.get("look") or g.get("mode") or legacy or "none").strip().lower()
    if look not in GRADES:
        look = "none"
    base = LOOKS.get(look) or {}

    def amt(key: str, default: float) -> float:
        v = g.get(key)
        if v is None:
            return float(default)
        try:
            return float(v)
        except (TypeError, ValueError):
            return float(default)

    beats_raw = src.get("bw_beats")
    if beats_raw is None:
        beats_raw = g.get("beats")
    try:
        beats = float(0.35 if beats_raw is None else beats_raw)
    except (TypeError, ValueError):
        beats = 0.35
    return {
        "mode": look, "look": look,
        "strength": max(0.0, min(1.0, amt("strength", 1.0))),
        "beats": beats,
        "white_balance": amt("white_balance", base.get("wb", 0.0)),
        "vibrance": amt("vibrance", base.get("vibrance", 0.0)),
        "grain": amt("grain", base.get("grain", 0.0)),
        "vignette": amt("vignette", base.get("vignette", 0.0)),
        "lut": str(g.get("lut")).strip() if g.get("lut") else None,
    }


def luma_compensation(before_luma: float, after_luma: float, strength: float = 1.0,
                      gain: float = 1.0, clamp: float = 0.12) -> dict:
    """eq brightness offset that matches the graded mean luma to the source.

    `gain` is the measured luma change per unit brightness (eq brightness 1.0
    adds about 255 luma units, less when the frame clips). `strength` scales
    the correction: 0 leaves the look uncompensated, 1 matches the source.
    """
    s = max(0.0, min(1.0, float(strength if strength is not None else 1.0)))
    g = max(0.25, float(gain or 1.0))
    diff = float(before_luma) - float(after_luma)
    b = max(-clamp, min(clamp, (diff / 255.0 / g) * s))
    return {"diff_luma": round(diff, 2), "brightness": round(b, 4),
            "expected_luma": round(float(after_luma) + b * 255.0 * g, 2),
            "strength": s}


def _probe_mean_luma(path: Path, times: list, chain: str) -> float | None:
    """Mean luma of a few single frames run through `chain` (no full encode)."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    from _guard import heavy
    vals = []
    vf = (chain + "," if chain else "") + "scale=160:90"
    for t in times:
        with heavy("ffmpeg"):
            proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error",
                                   "-ss", f"{max(0.0, float(t)):.3f}", "-i", str(path),
                                   "-frames:v", "1", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300)
        need = 160 * 90 * 3
        if proc.returncode != 0 or len(proc.stdout) < need:
            continue
        img = np.frombuffer(proc.stdout[:need], dtype=np.uint8).reshape(90, 160, 3)
        vals.append(float(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).mean()))
    return round(sum(vals) / len(vals), 2) if vals else None


def _with_brightness(chain: str, brightness: float) -> str:
    if abs(float(brightness or 0.0)) <= 0.0005:
        return chain
    b = max(-0.3, min(0.3, float(brightness)))
    return (chain + "," if chain else "") + f"eq=brightness={b:.4f}"


def match_luma(path: Path, times: list, chain: str, src_luma: float, look_luma: float,
               strength: float = 1.0, tolerance: float = 0.4) -> dict:
    """Find the eq brightness that matches the graded mean luma to the source.

    eq brightness responds non-linearly on real frames, so the offset is found
    by bracketing a few single-frame probes: the target is the source luma at
    strength 1, and slides back to the uncompensated look as strength goes to 0.
    """
    s = max(0.0, min(1.0, float(strength if strength is not None else 1.0)))
    src_l, look_l = float(src_luma), float(look_luma)
    target = look_l + s * (src_l - look_l)
    out = {"mode": "luma-match", "brightness": 0.0, "strength": s,
           "source_luma": round(src_l, 2), "uncompensated_luma": round(look_l, 2),
           "target_luma": round(target, 2), "compensated_luma": round(look_l, 2),
           "tolerance": tolerance}
    if s <= 0.0 or abs(target - look_l) <= 0.05:
        out["mode"] = "none" if s <= 0.0 else "already-matched"
        return out

    def at(b: float) -> float | None:
        return _probe_mean_luma(path, times, _with_brightness(chain, b))

    grid = [-0.12, -0.08, -0.04, 0.0, 0.04, 0.08, 0.12]
    vals = {0.0: look_l}
    for b in grid:
        if b not in vals:
            v = at(b)
            if v is not None:
                vals[b] = v
    best_b, best_v = min(vals.items(), key=lambda kv: abs(kv[1] - target))
    if abs(best_v - target) <= tolerance:
        out.update(brightness=round(best_b, 4), compensated_luma=round(best_v, 2),
                   probes=len(vals))
        return out
    # bracket the target between two measured points, then bisect
    pts = sorted(vals.items())
    bracket = None
    for (b0, v0), (b1, v1) in zip(pts, pts[1:]):
        if (v0 - target) * (v1 - target) <= 0 and abs(v1 - v0) > 0.05:
            bracket = (b0, v0, b1, v1)
            break
    if bracket:
        (b0, v0, b1, v1) = bracket
        for _ in range(5):
            mid = (b0 + b1) / 2.0
            vm = at(mid)
            if vm is None:
                break
            if abs(vm - target) < abs(best_v - target):
                best_b, best_v = mid, vm
            if abs(vm - target) <= tolerance:
                break
            if (v0 - target) * (vm - target) <= 0:
                b1, v1 = mid, vm
            else:
                b0, v0 = mid, vm
    out.update(brightness=round(best_b, 4), compensated_luma=round(best_v, 2),
               probes=len(vals) + 1)
    return out


def look_chain(spec: dict, force_mono: bool = False, brightness: float = 0.0) -> str:
    """FFmpeg filter chain for one look. Pure: same spec, same string. "" = no grade."""
    if not spec:
        return ""
    look = str(spec.get("look") or spec.get("mode") or "none").strip().lower()
    if look not in GRADES:
        return ""
    # bw-beats is time-based: only the beat windows call it with force_mono=True
    if look == "bw-beats" and not force_mono:
        return ""
    if look == "none":
        return ""
    base = LOOKS.get(look) or {}
    try:
        strength = float(spec.get("strength", 1.0))
    except (TypeError, ValueError):
        strength = 1.0
    s = max(0.0, min(1.0, strength))
    if s <= 0.0:
        return ""
    mono = bool(base.get("mono")) or force_mono or look in ("bw", "bw-beats")
    parts = []
    lut = spec.get("lut")
    if lut and Path(str(lut)).is_file():
        safe = str(lut).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        parts.append(f"lut3d=file='{safe}'")
    wb = float(spec.get("white_balance") or 0.0) * s
    if abs(wb) * 6000.0 >= 40.0:
        kelvin = int(max(3000, min(10000, round(6500 - wb * 6000.0))))
        parts.append(f"colortemperature=temperature={kelvin}")
    bal = base.get("balance") or {}
    if bal and not mono:
        bstr = ":".join(f"{k}={float(v) * s:.3f}" for k, v in bal.items()
                        if k in BALANCE_KEYS and abs(float(v) * s) > 0.0005)
        if bstr:
            parts.append(f"colorbalance={bstr}")
    sat = 1.0 + (float(base.get("sat", 1.0)) - 1.0) * s
    contrast = 1.0 + (float(base.get("contrast", 1.0)) - 1.0) * s
    if mono:
        parts.append("hue=s=0")
    eq = []
    if abs(sat - 1.0) > 0.002 and not mono:
        eq.append(f"saturation={sat:.3f}")
    if abs(contrast - 1.0) > 0.002:
        eq.append(f"contrast={contrast:.3f}")
    if eq:
        parts.append("eq=" + ":".join(eq))
    vib = float(spec.get("vibrance") or 0.0) * s
    if vib > 0.005 and not mono:
        parts.append(f"vibrance=intensity={min(2.0, vib * 2.0):.3f}")
    grain = float(spec.get("grain") or 0.0) * s
    if grain > 0.005:
        parts.append(f"noise=alls={min(100.0, grain * 100.0):.1f}:allf=t+u")
    vig = float(spec.get("vignette") or 0.0) * s
    if vig > 0.005:
        parts.append(f"vignette=angle={min(1.2, vig * 1.0):.3f}")
    # luma compensation last: brings the graded mean luma back to the source
    if abs(float(brightness or 0.0)) > 0.0005:
        parts.append(f"eq=brightness={max(-0.3, min(0.3, float(brightness))):.4f}")
    return ",".join(parts)


def beat_windows(cuts: list, duration: float, width: float) -> list:
    """Window around each used cut: the moment that earns the grade."""
    out = []
    for cut in cuts or []:
        if not cut.get("used"):
            continue
        at = float(cut.get("out_time", cut.get("time", 0)) or 0)
        a, b = max(0.0, at - width / 2), min(duration, at + width / 2)
        if b - a >= 0.4:
            out.append({"start": round(a, 3), "end": round(b, 3), "at": round(at, 3)})
    return out


def insert_spans(state: dict) -> list:
    """Times a b-roll insert covers the picture: a black-and-white beat there is hidden."""
    stage_info = (state.get("stages") or {}).get("broll") or {}
    path = stage_info.get("manifest")
    if not path or not Path(path).is_file():
        art = (state.get("artifacts") or {}).get("broll")
        path = str(Path(art).with_name("broll.json")) if art else None
    if not path or not Path(path).is_file():
        return []
    try:
        manifest = read_json(path, {})
    except Exception:  # noqa: BLE001 - a missing manifest only costs the guard
        return []
    return [(float(i.get("in") or 0), float(i.get("out") or 0)) for i in manifest.get("inserts") or []]


def free_window(blocked: list, duration: float, width: float) -> dict:
    """The middle of the longest stretch with no insert, so the beat is actually seen."""
    gaps, prev = [], 0.0
    for start, end in sorted(blocked):
        if start - prev >= width:
            gaps.append((prev, start))
        prev = max(prev, end)
    if duration - prev >= width:
        gaps.append((prev, duration))
    if not gaps:
        return {"start": round(max(duration * 0.4, 0.0), 3),
                "end": round(max(duration * 0.4, 0.0) + width, 3),
                "at": round(max(duration * 0.4, 0.0), 3)}
    start, end = max(gaps, key=lambda g: g[1] - g[0])
    middle = start + (end - start) / 2 - width / 2
    middle = max(start, min(middle, end - width))
    return {"start": round(middle, 3), "end": round(middle + width, 3), "at": round(middle, 3)}


def segment_plan(duration: float, windows: list) -> list:
    """Split [0, duration] into graded and plain pieces, in order, without holes."""
    marks = sorted((w["start"], w["end"]) for w in windows)
    merged = []
    for a, b in marks:
        if merged and a <= merged[-1][1] + 0.05:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, cursor = [], 0.0
    for a, b in merged:
        if a - cursor > 0.15:
            out.append({"start": round(cursor, 3), "end": round(a, 3), "graded": False})
        out.append({"start": round(a, 3), "end": round(b, 3), "graded": True})
        cursor = b
    if duration - cursor > 0.15:
        out.append({"start": round(cursor, 3), "end": round(duration, 3), "graded": False})
    return out or [{"start": 0.0, "end": round(duration, 3), "graded": False}]


def build_graph(segments: list, fps: int) -> str:
    """Filter graph for the segments. Each graded piece carries its own `filters`."""
    def chain_for(seg: dict) -> str:
        chain = f"[0:v]trim=start={seg['start']:.3f}:end={seg['end']:.3f},setpts=PTS-STARTPTS"
        extra = seg.get("filters") or ""
        if seg.get("graded") and extra:
            chain += "," + extra
        return chain

    if len(segments) == 1:
        # one plain piece needs no concat: a single chain is the whole graph
        return chain_for(segments[0]) + f",fps={fps},format=yuv420p[v]"
    parts, labels = [], []
    for i, seg in enumerate(segments):
        parts.append(chain_for(seg) + f",fps={fps},format=yuv420p[v{i}]")
        labels.append(f"[v{i}]")
    parts.append("".join(labels) + f"concat=n={len(segments)}:v=1:a=0[v]")
    return ";".join(parts)


def measure_saturation(path: Path, times: list) -> list:
    """Mean HSV saturation at each time: a B&W frame reads about 0.0."""
    samples = measure_frames(path, times)
    return [s["sat"] for s in samples]


def measure_frames(path: Path, times: list) -> list:
    """Mean saturation, RGB, luma and luma percentiles at each time."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []
    cap = cv2.VideoCapture(str(path))
    out = []
    for t in times:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t)) * 1000)
        ok, frame = cap.read()
        if not ok:
            continue
        small = cv2.resize(frame, (160, 90))
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        b, g, r = small.reshape(-1, 3).mean(axis=0)
        out.append({"t": round(float(t), 3),
                    "sat": round(float(np.mean(hsv[:, :, 1])) / 255.0, 4),
                    "luma": round(float(gray.mean()), 2),
                    "p5": round(float(np.percentile(gray, 5)), 2),
                    "p95": round(float(np.percentile(gray, 95)), 2),
                    "rgb": [round(float(r), 2), round(float(g), 2), round(float(b), 2)]})
    cap.release()
    return out


def summarize(samples: list) -> dict:
    """Average of the per-time frame measurements."""
    if not samples:
        return {}
    n = float(len(samples))
    return {
        "samples": len(samples),
        "sat": round(sum(s["sat"] for s in samples) / n, 4),
        "luma": round(sum(s["luma"] for s in samples) / n, 2),
        "p5": round(min(s["p5"] for s in samples), 2),
        "p95": round(max(s["p95"] for s in samples), 2),
        "rgb": [round(sum(s["rgb"][i] for s in samples) / n, 2) for i in range(3)],
    }


def grade_delta(before: dict, after: dict) -> dict:
    """Before/after change of the graded look, in the units of the measurements."""
    if not before or not after:
        return {}
    return {
        "saturation_delta": round(after["sat"] - before["sat"], 4),
        "luma_delta": round(after["luma"] - before["luma"], 2),
        "rgb_delta": [round(after["rgb"][i] - before["rgb"][i], 2) for i in range(3)],
    }


def grade_pass(spec: dict, measured: dict, chain: str) -> tuple[bool, list]:
    """Gate: the look changed the measured frames, and frames stay readable."""
    mode = str(spec.get("look") or spec.get("mode") or "none")
    reasons = []
    before = measured.get("before") or {}
    after = measured.get("after") or {}
    delta = measured.get("delta") or {}
    if mode == "bw-beats":
        inside = max(measured.get("in_beat") or [1.0])
        outside = max(measured.get("out_beat") or [1.0])
        ok = inside <= 0.08 and (not measured.get("out_beat") or outside >= inside + 0.06)
        if not ok:
            reasons.append(f"beat sat {inside} / plain {outside}: beats must be B&W, plain colour")
    elif mode == "bw":
        inside = max(measured.get("in_beat") or measured.get("after", {}).get("sat") and [measured["after"]["sat"]] or [1.0])
        ok = inside <= 0.08
        if not ok:
            reasons.append(f"graded saturation {inside} is not B&W")
    elif not chain:
        # no look, strength 0 or neutral: nothing is expected to change
        ok = True
    else:
        look = str(spec.get("look") or spec.get("mode") or "")
        sat_d = abs(float(delta.get("saturation_delta") or 0.0))
        luma_d = abs(float(delta.get("luma_delta") or 0.0))
        rgb_d = max(abs(float(v)) for v in (delta.get("rgb_delta") or [0.0]))
        if look == "bw":
            # a B&W look is proven by zero saturation; luma compensation can leave
            # rgb deltas large but the picture must read monochrome
            changed = bool(after) and float(after.get("sat") or 0.0) <= 0.08
        else:
            changed = bool(after) and (sat_d >= 0.006 or rgb_d >= 1.2)
        if not changed:
            ok = False
            reasons.append(f"measured colour change too small: sat {sat_d}, rgb {rgb_d}")
        elif luma_d > LUMA_TOLERANCE:
            # luma compensation failed: the picture is darker or brighter than the source
            ok = False
            reasons.append(f"graded mean luma moved {delta.get('luma_delta')} "
                           f"(limit {LUMA_TOLERANCE})")
        else:
            ok = True
    readable = True
    if after:
        lit = (float(after.get("p5") or 0.0) >= 6.0 and float(after.get("p95") or 255.0) <= 250.0
               and 20.0 <= float(after.get("luma") or 0.0) <= 235.0)
        readable = lit
        if not lit:
            reasons.append(f"graded frame luma out of range: mean {after.get('luma')}, "
                           f"p5 {after.get('p5')}, p95 {after.get('p95')}")
    if not readable:
        reasons.append("graded frames lost readable contrast")
    return bool(ok and readable), reasons[:1]


def render_previews(root, state, run, args, path, plan) -> int:
    """3 grade looks on one main-video frame, as 3 full-path preview images."""
    import shutil
    work = work_dir(root, f"p-{path.stem}")
    out_dir = work_dir(root, "grade_previews")
    info = ffprobe_json(path, dry_run=args.dry_run)
    duration = float((info.get("format") or {}).get("duration") or 0)
    t = max(0.0, round(duration * 0.4, 3)) if duration > 0 else 0.0
    plan_grade = plan.get("grade") or {}
    enabled = bool(plan_grade.get("enabled", True))
    chosen = str(plan_grade.get("look") or plan_grade.get("mode") or DEFAULT_LOOK).lower()
    if not enabled:
        meta = {"enabled": False, "skipped": True, "reason": "grade off (user/profile choice)",
                "source": str(path), "looks": [], "chosen": "none"}
        meta_path = out_dir / "previews.json"
        if not args.dry_run:
            out_dir.mkdir(parents=True, exist_ok=True)
            write_json(meta_path, meta)
            record_stage(root, state, "gradelooks", meta_path, skipped=True, chosen="none")
        run.add_check("grade_previews", "pass", "skipped", "grade off (user/profile choice)")
        run.ok(output=str(meta_path), artifacts=[str(meta_path)],
               next_cmd=f'python scripts/grade.py "{path}"')
        return 0
    looks = list(PREVIEW_LOOKS)
    if chosen in GRADES and chosen not in ("none",) and chosen not in looks:
        looks[-1] = chosen
    strength = float(plan_grade.get("strength") if plan_grade.get("strength") is not None else 0.65)
    rows = []
    for look in looks:
        spec = grade_spec({"look": look, "mode": look, "strength": strength})
        chain = look_chain(spec)
        preview = out_dir / f"preview-{look}.jpg"
        chain_used = chain or "null"
        if not args.dry_run:
            out_dir.mkdir(parents=True, exist_ok=True)
            run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{t:.3f}",
                     "-i", str(path), "-frames:v", "1", "-vf", chain_used, "-q:v", "2",
                     str(preview)], timeout=600, check=True)
        rows.append({"look": look, "preview": str(preview.resolve()),
                     "chosen": look == chosen, "chain": chain_used})
    meta = {"enabled": True, "source": str(path), "frame_t": t, "strength": strength,
            "looks": rows, "chosen": chosen if chosen in looks else looks[0],
            "skipped": False}
    meta_path = out_dir / "previews.json"
    if not args.dry_run:
        write_json(meta_path, meta)
        record_stage(root, state, "gradelooks", meta_path, chosen=meta["chosen"],
                     previews=[r["preview"] for r in rows])
    run.add_check("grade_previews", "pass", {"count": len(rows), "chosen": meta["chosen"],
                                           "frame_t": t}, "3 looks on one frame")
    run.ok(output=str(meta_path), artifacts=[str(meta_path)] + [r["preview"] for r in rows],
           next_cmd=f'python scripts/grade.py "{path}"')
    if not args.json:
        for r in rows:
            print(f"{r['look']}{'  (chosen)' if r['chosen'] else ''} -> {r['preview']}")
    return 0


def main(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    previews_mode = bool(raw) and raw[0] == "previews"
    if previews_mode:
        raw = raw[1:]
    parser = argparse.ArgumentParser(description="Apply the profile colour grade")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--mode", default=None, choices=sorted(GRADES))
    parser.add_argument("--look", default=None, choices=sorted(GRADES))
    parser.add_argument("--no-grade", action="store_true", help="skip colour grading")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(raw)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("gradelooks" if previews_mode else "grade", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        plan_path = state.get("artifacts", {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        if previews_mode:
            return render_previews(root, state, run, args, path, plan)
        spec = grade_spec(plan.get("grade") or {})
        enabled = bool((plan.get("grade") or {}).get("enabled", True))
        if args.no_grade:
            enabled = False
        override = args.mode or args.look
        if override:
            enabled = True
            spec = grade_spec({**spec, "look": override, "mode": override})
        mode = spec["look"]
        width_s = float(spec.get("beats") or 0.35)
        info = ffprobe_json(path, dry_run=args.dry_run)
        duration = float((info.get("format") or {}).get("duration") or 0)
        fps = int((plan.get("output") or {}).get("fps") or 30)
        work = work_dir(root, f"p-{path.stem}")
        out_path = Path(args.out) if args.out else work / "graded.mp4"
        sidecar = work / "grade.json"
        if not enabled:
            result = {"mode": "none", "look": "none", "enabled": False, "skipped": True,
                      "reason": "grade off (user/profile choice)",
                      "source": str(path), "output": str(path)}
            if not args.dry_run:
                write_json(sidecar, result)
                record_stage(root, state, "grade", path, mode="none", skipped=True,
                             sidecar=str(sidecar))
            run.add_check("grade_applied", "pass", "skipped", "grade off (user/profile choice)")
            run.ok(output=str(path), artifacts=[str(path), str(sidecar)],
                   next_cmd=f'python scripts/textbehind.py "{path}" --json')
            if not args.json:
                print("grade skipped (off by choice)")
            return 0

        full_chain = look_chain(spec)

        cuts = []
        art = state.get("artifacts") or {}
        for cand in (Path(art.get("transitions") or "").with_name("transitions.json"),
                     work_dir(root, "p-cut") / "transitions.json",
                     work / "transitions.json"):
            if str(cand) != "." and cand.is_file():
                cuts = read_json(cand, {}).get("cuts") or []
                break

        windows = beat_windows(cuts, duration, width_s) if mode == "bw-beats" else []
        if mode == "bw-beats":
            # An insert over the beat would hide it: keep the grade where the
            # speaker is on screen, and fall back to the longest free stretch.
            blocked = insert_spans(state)
            windows = [w for w in windows
                       if not any(s < w["end"] and e > w["start"] for s, e in blocked)]
            if not windows:
                windows = [free_window(blocked, duration, max(width_s, 2.0))]
        look_times = ([w["start"] + (w["end"] - w["start"]) / 2 for w in windows[:2]]
                      if mode == "bw-beats" else
                      [duration * f for f in (0.2, 0.5, 0.8)] if duration > 0 else [0.0])
        # Compensate the look's luma shift on probe frames before the one full
        # encode: match the graded mean luma to the source mean luma.
        compensation = {"mode": "none", "brightness": 0.0, "strength": spec.get("strength")}
        if full_chain and mode != "bw-beats" and not args.dry_run and look_times:
            src_luma = summarize(measure_frames(path, look_times)).get("luma")
            probe_luma = _probe_mean_luma(path, look_times, full_chain)
            if src_luma is not None and probe_luma is not None:
                c = match_luma(path, look_times, full_chain, src_luma, probe_luma,
                               spec.get("strength") or 1.0)
                full_chain = look_chain(spec, brightness=c["brightness"])
                compensation = {**c, "mode": c["mode"], "tolerance": LUMA_TOLERANCE}
                log(f"grade: luma match brightness {c['brightness']:+.4f} "
                    f"(source {src_luma:.1f}, look {probe_luma:.1f}, target {c['target_luma']:.1f}, "
                    f"matched {c['compensated_luma']:.1f})")
            else:
                compensation = {"mode": "none", "brightness": 0.0, "source_luma": src_luma,
                                "uncompensated_luma": probe_luma, "reason": "probe unavailable"}
        beat_chain = look_chain(spec, force_mono=True) if mode == "bw-beats" else full_chain
        if mode == "bw-beats":
            segments = segment_plan(duration, windows)
            for seg in segments:
                seg["filters"] = beat_chain if seg["graded"] else ""
        else:
            segments = [{"start": 0.0, "end": round(duration, 3), "graded": bool(full_chain),
                         "filters": full_chain}]
        def encode_and_measure(seg_list: list, chain_text: str) -> dict:
            graph_text = build_graph(seg_list, fps)
            if not args.dry_run:
                graph_path = work / "grade.filter"
                graph_path.write_text(graph_text, encoding="utf-8", newline="\n")
                cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                       filter_script_flag(), str(graph_path), "-map", "[v]", "-map", "0:a?",
                       *encoder_args(dev["encoder"], 19), "-c:a", "copy", "-movflags", "+faststart",
                       str(out_path)]
                run_cmd(cmd, timeout=7200, check=True)
            m = {"in_beat": [], "out_beat": []}
            if not args.dry_run:
                # the middle of the window: a seek on the first frame can land a
                # keyframe before the grade starts and report a colour frame
                beat_times = [w["start"] + (w["end"] - w["start"]) / 2
                              for w in windows[:2]] or [duration * 0.5]
                plain = [s["start"] + (s["end"] - s["start"]) / 2
                         for s in seg_list if not s["graded"]]
                before_samples = measure_frames(path, look_times)
                after_samples = measure_frames(out_path, look_times)
                before, after = summarize(before_samples), summarize(after_samples)
                m["before"], m["after"] = before, after
                m["delta"] = grade_delta(before, after)
                if mode in ("bw", "bw-beats"):
                    m["in_beat"] = measure_saturation(out_path, beat_times)
                if mode == "bw-beats":
                    m["out_beat"] = measure_saturation(out_path, plain[:2])
            return m

        chain_used = beat_chain if mode == "bw-beats" else full_chain
        measured = encode_and_measure(segments, chain_used)
        # Probe frames are close but a full encode can land off: when the measured
        # mean luma is outside tolerance, correct brightness and encode again (up to
        # three encodes total). After two passes the real encode slope is measured.
        passes = [{"brightness": float(compensation.get("brightness") or 0.0),
                   "luma_delta": float((measured.get("delta") or {}).get("luma_delta") or 0.0)}]
        probe_slope = None
        b_probe = float(compensation.get("brightness") or 0.0)
        if abs(b_probe) > 1e-4 and compensation.get("uncompensated_luma") is not None \
                and compensation.get("compensated_luma") is not None:
            dv = float(compensation["compensated_luma"]) - float(compensation["uncompensated_luma"])
            if abs(dv) > 0.05:
                probe_slope = dv / b_probe
        while (not args.dry_run and full_chain and mode != "bw-beats"
               and len(passes) < 3 and abs(passes[-1]["luma_delta"]) > LUMA_TOLERANCE):
            cur = passes[-1]
            if len(passes) >= 2 and abs(cur["brightness"] - passes[-2]["brightness"]) > 1e-4:
                slope = ((cur["luma_delta"] - passes[-2]["luma_delta"])
                         / (cur["brightness"] - passes[-2]["brightness"]))
            else:
                slope = max(float(probe_slope or 0.0), 300.0)
            if slope <= 1.0:
                slope = 300.0
            new_b = max(-0.25, min(0.25, cur["brightness"] - cur["luma_delta"] / slope))
            if abs(new_b - cur["brightness"]) < 1e-4:
                break
            full_chain = look_chain(spec, brightness=new_b)
            chain_used = full_chain
            segments = [{"start": 0.0, "end": round(duration, 3), "graded": bool(full_chain),
                         "filters": full_chain}]
            log(f"grade: luma pass {len(passes) + 1} brightness {new_b:+.4f} "
                f"(last delta {cur['luma_delta']:+.2f}, slope {slope:.0f})")
            measured = encode_and_measure(segments, chain_used)
            passes.append({"brightness": round(new_b, 5),
                           "luma_delta": float((measured.get("delta") or {}).get("luma_delta") or 0.0)})
        if len(passes) > 1:
            compensation = {**compensation, "mode": "luma-match-2pass",
                            "brightness": round(passes[-1]["brightness"], 4),
                            "passes": passes}
        ok, reasons = grade_pass(spec, measured, chain_used)
        sidecar = work / "grade.json"
        result = {"mode": mode, "look": mode, "strength": spec.get("strength"),
                  "spec": spec, "chain": chain_used, "beats": width_s,
                  "compensation": compensation,
                  "windows": windows, "segments": segments,
                  "duration": round(duration, 3), "measured": measured,
                  "applied": bool(chain_used), "ok": bool(ok), "reasons": reasons,
                  "readable": "text and graphics are drawn in later stages, after this grade",
                  "source": str(path), "output": str(out_path)}
        if not args.dry_run:
            write_json(sidecar, result)
            state = ensure_edit(root)
            record_stage(root, state, "grade", out_path, mode=mode, windows=len(windows),
                         sidecar=str(sidecar))
        run.add_check("grade_applied", "pass" if ok else "warn",
                      {"mode": mode, "strength": spec.get("strength"),
                       "chain": chain_used or "none",
                       "compensation": compensation,
                       "delta": measured.get("delta") or {},
                       "before": measured.get("before") or {},
                       "after": measured.get("after") or {},
                       "in_beat": measured.get("in_beat"), "out_beat": measured.get("out_beat")},
                      "measured on the render: the look changes the frames, the graded mean luma "
                      "matches the source and contrast stays readable")
        run.ok(output=str(out_path), artifacts=[str(out_path), str(sidecar)],
               next_cmd=f'python scripts/textbehind.py "{out_path}" --json')
        if not args.json:
            print(f"grade {mode}: delta {measured.get('delta')} -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
