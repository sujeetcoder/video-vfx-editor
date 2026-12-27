#!/usr/bin/env python3
"""Animated camera move over a shot: zoom in/out, pan, tilt, Ken Burns.

    python scripts/camera.py cut.mp4 --preset ken-burns --json
    python scripts/camera.py cut.mp4 --json            # per-shot presenter motion
    python scripts/camera.py cut.mp4 --preset none --json      # pass-through

By default every shot gets a small constant move (slow push-in, pull-out or a
gentle pan drift) chosen from a seeded balanced list so the presenter never
    looks frozen: the move changes at cut and sentence boundaries and stays inside
zoom 1.0-1.12, eased, with visible shifts. An explicit --preset still runs one
move over the whole file.

The move is a ``zoompan`` on a frame already cropped to the deliverable aspect, so
the output is a finished 9:16 (or 16:9) shot that export can encode without a second
reframe. Motion is bounded: at most ``amount`` zoom, which keeps a 1080-wide source
above 900 px throughout the move.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, filter_script_flag  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, project_root,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir)

# start/end zoom, and the pan direction for x/y ("center" stays put).
PRESETS = {
    "zoom-in": {"start": 1.0, "end": 1.14, "x": "center", "y": "center"},
    # long-form default: a restrained push, used when a profile asks for a small move
    "subtle": {"start": 1.0, "end": 1.06, "x": "center", "y": "center"},
    "zoom-out": {"start": 1.14, "end": 1.0, "x": "center", "y": "center"},
    "pan-left": {"start": 1.16, "end": 1.16, "x": "rtl", "y": "center"},
    "pan-right": {"start": 1.16, "end": 1.16, "x": "ltr", "y": "center"},
    "tilt-up": {"start": 1.16, "end": 1.16, "x": "center", "y": "btt"},
    "tilt-down": {"start": 1.16, "end": 1.16, "x": "center", "y": "ttb"},
    "ken-burns": {"start": 1.05, "end": 1.16, "x": "drift", "y": "drift"},
}
# Per-shot presenter motion: visible, eased moves inside 1.0-1.12. Every move
# except a pure pan carries a real zoom (>= 0.10 planned); pans hold 1.06 zoom and
# travel about 108 px across the shot at 1920 px wide.
SHOT_MOVES = {
    "push-in": {"zoom_start": 1.0, "zoom_end": 1.11, "x_dir": "center", "y_dir": "center"},
    "pull-out": {"zoom_start": 1.11, "zoom_end": 1.0, "x_dir": "center", "y_dir": "center"},
    "pan-left": {"zoom_start": 1.06, "zoom_end": 1.06, "x_dir": "rtl", "y_dir": "center"},
    "pan-right": {"zoom_start": 1.06, "zoom_end": 1.06, "x_dir": "ltr", "y_dir": "center"},
    "tilt-up": {"zoom_start": 1.0, "zoom_end": 1.10, "x_dir": "center", "y_dir": "btt"},
    "tilt-down": {"zoom_start": 1.10, "zoom_end": 1.0, "x_dir": "center", "y_dir": "ttb"},
    "diagonal-drift": {"zoom_start": 1.0, "zoom_end": 1.11, "x_dir": "ltr_slow", "y_dir": "ttb_slow"},
    "diagonal-back": {"zoom_start": 1.11, "zoom_end": 1.0, "x_dir": "rtl_slow", "y_dir": "btt_slow"},
}
SHOT_PAN_MOVES = ("pan-left", "pan-right")
SHOT_ZOOM_MIN, SHOT_ZOOM_MAX = 1.0, 1.12
SHOT_SCALE_MIN = 0.02          # measured scale delta for every non-pan shot
SHOT_SHIFT_MIN = 30.0          # measured shift in output pixels for a pure pan
# Canvas is 1.6x the deliverable: enough oversampling that a 1.16 zoom still has
# real pixels to move, without the 4x scale zoompan would otherwise pay for.
CANVAS = 1.6


def default_preset(plan: dict) -> str:
    return str((plan.get("motion") or {}).get("preset") or "none")


def axis_expr(direction: str, frames: int, axis: str = "x") -> str:
    span = "(iw-iw/zoom)" if axis == "x" else "(ih-ih/zoom)"
    motion = {
        "center": f"{span}/2",
        "ltr": f"{span}*on/{frames}",
        "rtl": f"{span}*(1-on/{frames})",
        "ttb": f"{span}*on/{frames}",
        "btt": f"{span}*(1-on/{frames})",
        "drift": f"{span}*(0.2+0.6*on/{frames})",
    }[direction]
    return motion


def zoom_expr(start: float, end: float, frames: int) -> str:
    if abs(end - start) < 1e-6:
        return f"{start:.4f}"
    return f"{start:.4f}+({end - start:.4f})*on/{frames}"


def _ease(frames: int) -> str:
    """Smoothstep 3p^2-2p^3 in zoompan's `on` counter: zero velocity at both ends."""
    p = f"(on/{frames})"
    return f"(({p})*({p})*(3-2*({p})))"


def eased_zoom_expr(start: float, end: float, frames: int) -> str:
    if abs(end - start) < 1e-6:
        return f"{start:.4f}"
    return f"{start:.4f}+({end - start:.4f})*{_ease(frames)}"


def eased_axis_expr(direction: str, frames: int, axis: str = "x") -> str:
    span = "(iw-iw/zoom)" if axis == "x" else "(ih-ih/zoom)"
    e = _ease(frames)
    motion = {
        "center": f"{span}/2",
        "ltr": f"{span}*{e}",
        "rtl": f"{span}*(1-{e})",
        "ttb": f"{span}*{e}",
        "btt": f"{span}*(1-{e})",
        "drift": f"{span}*(0.2+0.6*{e})",
        "ltr_slow": f"{span}*(0.15+0.35*{e})",
        "rtl_slow": f"{span}*(0.85-0.35*{e})",
        "ttb_slow": f"{span}*(0.15+0.35*{e})",
        "btt_slow": f"{span}*(0.85-0.35*{e})",
    }[direction]
    return motion


def _spec_filter(spec: dict, frames: int, width: int, height: int, fps: int,
                 ease: bool = False) -> str:
    canvas_w, canvas_h = int(width * CANVAS) // 2 * 2, int(height * CANVAS) // 2 * 2
    frames = max(frames, 2)
    if ease:
        z = eased_zoom_expr(spec["start"], spec["end"], frames)
        x = eased_axis_expr(spec["x"], frames, "x")
        y = eased_axis_expr(spec["y"], frames, "y")
    else:
        z = zoom_expr(spec["start"], spec["end"], frames)
        x = axis_expr(spec["x"], frames, "x")
        y = axis_expr(spec["y"], frames, "y")
    # fps BEFORE zoompan: zoompan emits one frame per input frame, so a 25 fps
    # source would otherwise arrive at 30 fps by re-timing and lose 1/6 of its length.
    return (f"scale={canvas_w}:{canvas_h}:force_original_aspect_ratio=increase,"
            f"crop={canvas_w}:{canvas_h},setsar=1,fps={fps},"
            f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={width}x{height}:fps={fps},"
            f"format=yuv420p")


def motion_filter(preset: str, frames: int, width: int, height: int, fps: int,
                  amount: float | None = None) -> str:
    """The complete -vf for one move; pure so tests can pin the math."""
    if preset not in PRESETS:
        raise InvalidInput(f"unknown motion preset '{preset}'", fix=f"choose from {sorted(PRESETS)}")
    spec = dict(PRESETS[preset])
    if amount:
        cap = float(amount)
        spec["start"] = min(spec["start"], cap)
        spec["end"] = min(spec["end"], cap)
    return _spec_filter(spec, frames, width, height, fps)


def shot_boundaries(duration: float, cuts: list | None = None, words: list | None = None,
                    fallback: float = 4.5) -> list:
    """Shot start times: cut joins (output timeline) plus sentence starts.

    Every boundary is at least 0.9 s from the previous one so a shot is never a
    flash; cut joins are kept first, then sentence starts that fit.
    """
    dur = float(duration or 0.0)
    if dur <= 0.2:
        return [0.0, max(dur, 0.2)]
    cuts = [float(t) for t in (cuts or []) if 0.6 < float(t) < dur - 0.6]
    marks = ("।", ".", "?", "!", "॥")
    sentence = []
    for a, b in zip(words or [], (words or [])[1:]):
        if str(a.get("w", "")).strip().endswith(marks):
            t = float(b.get("s", b.get("start", 0)) or 0)
            if 0.6 < t < dur - 0.6:
                sentence.append(t)
    bounds = [0.0]
    for t in sorted(cuts):
        if t - bounds[-1] >= 0.9:
            bounds.append(round(t, 3))
    for t in sorted(sentence):
        if all(abs(t - x) >= 0.9 for x in bounds):
            bounds.append(round(t, 3))
    if len(bounds) == 1:
        # no cut or sentence data: split evenly at a readable shot length
        step = max(2.0, float(fallback or 4.5))
        t = step
        while t < dur - 0.8:
            bounds.append(round(t, 3))
            t += step
    return sorted(set(bounds + [round(dur, 3)]))


def assign_shot_moves(bounds: list, seed: int = 7) -> list:
    """Balanced seeded move per shot; never the same look twice in a row."""
    rng = random.Random(int(seed))
    pool = list(SHOT_MOVES)
    counts = {name: 0 for name in pool}
    shots, last = [], None
    for i in range(max(0, len(bounds) - 1)):
        a, b = float(bounds[i]), float(bounds[i + 1])
        if b - a < 0.05:
            continue
        choices = [m for m in pool if m != last]
        low = min(counts[m] for m in choices)
        choices = [m for m in choices if counts[m] == low]
        name = rng.choice(choices)
        counts[name] += 1
        last = name
        spec = SHOT_MOVES[name]
        shots.append({"index": len(shots) + 1, "start": round(a, 3), "end": round(b, 3),
                      "preset": name, **spec})
    return shots


def build_shot_graph(shots: list, width: int, height: int, fps: int) -> tuple[str, str]:
    """One zoompan branch per shot, trimmed to its time range, then concat."""
    n = len(shots)
    if not n:
        raise InvalidInput("no shots to move")
    parts = [f"[0:v]split={n}" + "".join(f"[src{i}]" for i in range(n))]
    for i, sh in enumerate(shots):
        a, b = float(sh["start"]), float(sh["end"])
        frames = max(int(round((b - a) * fps)), 2)
        spec = {"start": float(sh["zoom_start"]), "end": float(sh["zoom_end"]),
                "x": sh["x_dir"], "y": sh["y_dir"]}
        vf = _spec_filter(spec, frames, width, height, fps, ease=True)
        parts.append(f"[src{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS,{vf}[m{i}]")
    parts.append("".join(f"[m{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]")
    return ";".join(parts), "v"


def measure_move(path: Path, samples: int = 8) -> dict:
    """Median per-step scale and translation of the frame content (cv2, best effort)."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"scale": None, "shift_px": None}
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if total < samples + 1:
        cap.release()
        return {"scale": None, "shift_px": None}
    frames = []
    for idx in np.linspace(0, total - 2, samples).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
        ok, frame = cap.read()
        if not ok:
            continue
        frames.append(cv2.cvtColor(cv2.resize(frame, (320, 568)), cv2.COLOR_BGR2GRAY))
    cap.release()
    orb = cv2.ORB_create(1000)
    scales, shifts = [], []
    for a, b in zip(frames, frames[1:]):
        ka, da = orb.detectAndCompute(a, None)
        kb, db = orb.detectAndCompute(b, None)
        if da is None or db is None:
            continue
        matches = cv2.BFMatcher(cv2.NORM_HAMMING).match(da, db)
        if len(matches) < 12:
            continue
        pa = np.float32([ka[m.queryIdx].pt for m in matches])
        pb = np.float32([kb[m.trainIdx].pt for m in matches])
        mat, _ = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC)
        if mat is None:
            continue
        scales.append(float((mat[0, 0] ** 2 + mat[1, 0] ** 2) ** 0.5))
        shifts.append(float((mat[0, 2] ** 2 + mat[1, 2] ** 2) ** 0.5))
    if not scales:
        return {"scale": None, "shift_px": None}
    return {"scale": round(float(np.median(scales)), 5), "shift_px": round(float(np.median(shifts)), 2)}


def measure_shots(path: Path, shots: list, samples: int = 6, source: Path | str | None = None) -> list:
    """Measure each shot on the render: did the frame content really move?

    Scale is measured against the source frame at the same time. A moving
    presenter in the middle of the frame corrupts adjacent-frame feature matches,
    so a real zoom of 0.10 can measure as 0.00. Matching each rendered frame to
    its own source frame gives a stable zoom ratio; shift still comes from the
    rendered frames themselves for the pure pan presets.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return shots
    cap = cv2.VideoCapture(str(path))
    src_cap = cv2.VideoCapture(str(source)) if source and Path(source).is_file() else None
    out_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0) or 1920
    out_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0) or 1080
    orb = cv2.ORB_create(2000)
    orb_src = cv2.ORB_create(2000)
    for sh in shots:
        span = float(sh["end"]) - float(sh["start"])
        # Sample the clean middle 60%: skip transition wipes and hard-cut flashes
        # at the shot edges so the measured move is the camera move itself.
        margin = max(0.05, span * 0.2)
        a = float(sh["start"]) + margin
        b = max(float(sh["end"]) - margin, a + 0.1)
        frames, times = [], []
        rw, rh = 320, max(2, int(round(320 * out_h / max(out_w, 1))))
        sx, sy = out_w / float(rw), out_h / float(rh)
        for t in np.linspace(a, b, max(samples, 3)):
            cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000)
            ok, frame = cap.read()
            if ok:
                frames.append(cv2.cvtColor(cv2.resize(frame, (rw, rh)), cv2.COLOR_BGR2GRAY))
                times.append(float(t))
        scales, shifts, shifts_x, shifts_y = [], [], [], []
        for fa, fb in zip(frames, frames[1:]):
            ka, da = orb.detectAndCompute(fa, None)
            kb, db = orb.detectAndCompute(fb, None)
            if da is None or db is None:
                continue
            matches = cv2.BFMatcher(cv2.NORM_HAMMING).match(da, db)
            if len(matches) < 10:
                continue
            pa = np.float32([ka[m.queryIdx].pt for m in matches])
            pb = np.float32([kb[m.trainIdx].pt for m in matches])
            mat, _ = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC)
            if mat is None:
                continue
            scales.append(float((mat[0, 0] ** 2 + mat[1, 0] ** 2) ** 0.5))
            # Translation of the frame centre, not the (0,0) origin: a pure zoom
            # at centre must report ~0 shift, while a pan/tilt reports its travel.
            cx, cy = rw / 2.0, rh / 2.0
            px = mat[0, 0] * cx + mat[0, 1] * cy + mat[0, 2] - cx
            py = mat[1, 0] * cx + mat[1, 1] * cy + mat[1, 2] - cy
            dx, dy = float(px) * sx, float(py) * sy
            shifts_x.append(dx)
            shifts_y.append(dy)
            shifts.append(float((dx ** 2 + dy ** 2) ** 0.5))
        src_scales = []
        if src_cap is not None:
            sw, sh_ = 480, max(2, int(round(480 * out_h / max(out_w, 1))))
            for t in times:
                cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000)
                ok_o, fo = cap.read()
                src_cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000)
                ok_s, fs = src_cap.read()
                if not ok_o or not ok_s:
                    continue
                go = cv2.cvtColor(cv2.resize(fo, (sw, sh_)), cv2.COLOR_BGR2GRAY)
                gs = cv2.cvtColor(cv2.resize(fs, (sw, sh_)), cv2.COLOR_BGR2GRAY)
                ko, do = orb_src.detectAndCompute(go, None)
                ks, ds = orb_src.detectAndCompute(gs, None)
                if do is None or ds is None:
                    continue
                matches = cv2.BFMatcher(cv2.NORM_HAMMING).match(ds, do)
                if len(matches) < 10:
                    continue
                ps = np.float32([ks[m.queryIdx].pt for m in matches])
                po = np.float32([ko[m.trainIdx].pt for m in matches])
                mat, _ = cv2.estimateAffinePartial2D(ps, po, method=cv2.RANSAC,
                                                     ransacReprojThreshold=2.0,
                                                     maxIters=3000, confidence=0.999)
                if mat is None:
                    continue
                sv = float((mat[0, 0] ** 2 + mat[1, 0] ** 2) ** 0.5)
                if 0.8 <= sv <= 1.25:
                    src_scales.append(sv)
        if scales:
            # per-step scale change is small; drop a bad match before summing
            good = [v for v in scales if 0.88 <= v <= 1.12]
            scale_total = float(np.prod(good)) if good else float(np.prod(scales))
            shift_total = float(np.sum(shifts))
            # shifts are already in output pixels (resize factors applied above)
            if len(src_scales) >= 2:
                first = float(np.median(src_scales[:2]))
                last = float(np.median(src_scales[-2:]))
                scale_total = last / first if first else scale_total
            scale_delta = abs(scale_total - 1.0)
            if sh.get("preset") in SHOT_PAN_MOVES:
                moving = shift_total >= SHOT_SHIFT_MIN
            else:
                moving = scale_delta >= SHOT_SCALE_MIN
            sh["measured"] = {"scale_total": round(scale_total, 5),
                              "scale_delta": round(scale_delta, 5),
                              "shift_px": round(shift_total, 2),
                              "shift_x_px": round(float(np.sum(shifts_x)), 2),
                              "shift_y_px": round(float(np.sum(shifts_y)), 2),
                              "moving": bool(moving),
                              "pairs": len(scales), "good_pairs": len(good)}
        else:
            sh["measured"] = None
    cap.release()
    if src_cap is not None:
        src_cap.release()
    return shots


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Animate a camera move over the shot")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--preset", default=None, choices=sorted(PRESETS) + ["none"])
    parser.add_argument("--amount", type=float, default=None, help="cap on zoom, e.g. 1.1")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("camera", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        art = state.get("artifacts", {}) or {}
        plan_path = art.get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        out_cfg = plan.get("output") or {}
        width = int(out_cfg.get("width") or 1080)
        height = int(out_cfg.get("height") or 1920)
        fps = int(out_cfg.get("fps") or 30)
        plan_preset = default_preset(plan)
        per_shot = args.preset is None and plan_preset != "none"
        preset = args.preset or plan_preset or "none"
        push = (plan.get("motion") or {}).get("push") or []
        if not per_shot and push and len(push) == 2 and not args.preset and preset != "none":
            # the profile names the exact push-in; run those numbers, not a lookalike
            PRESETS["profile-push"] = {"start": float(push[0]), "end": float(push[1]),
                                       "x": "center", "y": "center"}
            preset = "profile-push"
        work = work_dir(root, f"p-{path.stem}")
        out_path = Path(args.out) if args.out else work / "camera.mp4"
        sidecar = out_path.with_suffix(".json")

        info = ffprobe_json(path, dry_run=args.dry_run)
        duration = float((info.get("format") or {}).get("duration") or 0)
        frames = max(int(round(duration * fps)), 2)
        seed = zlib.crc32(f"{plan.get('source') or path}|{duration:.3f}|{width}x{height}".encode())
        shots: list = []
        measured: dict = {}

        if per_shot:
            # cut joins in the rendered timeline live in transitions.json; words
            # give sentence starts. The moves switch at those boundaries.
            tr = {}
            tr_art = art.get("transitions")
            if tr_art:
                for cand in (Path(tr_art).with_name("transitions.json"),
                             Path(tr_art).with_suffix(".json")):
                    if cand.is_file():
                        tr = read_json(cand, {}) or {}
                        break
            cuts = [float(c.get("out_time")) for c in (tr.get("cuts") or [])
                    if c.get("out_time") is not None]
            words_path = art.get("review") or art.get("asr")
            words = (read_json(words_path, {}) or {}).get("words", []) \
                if words_path and Path(words_path).is_file() else []
            fallback = float(((plan.get("profile") or {}).get("numbers") or {}).get("shot_len", [4.5])[0])
            bounds = shot_boundaries(duration, cuts=cuts, words=words, fallback=fallback)
            shots = assign_shot_moves(bounds, seed)
            graph, label = build_shot_graph(shots, width, height, fps)
            graph_path = work / "camera.filter"
            if not args.dry_run:
                work.mkdir(parents=True, exist_ok=True)
                graph_path.write_text(graph, encoding="utf-8", newline="\n")
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                   filter_script_flag(), str(graph_path), "-map", f"[{label}]", "-map", "0:a?",
                   *encoder_args(dev["encoder"], 18), "-c:a", "copy",
                   "-movflags", "+faststart", str(out_path)]
            run_cmd(cmd, dry_run=args.dry_run, timeout=7200, check=not args.dry_run)
            if not args.dry_run:
                shots = measure_shots(out_path, shots, source=path)
                measured = measure_move(out_path)
                for s in shots:
                    m = s.get("measured") or {}
                    log(f"camera shot {s['index']} {s['preset']} "
                        f"[{s['start']:.2f}-{s['end']:.2f}s] "
                        f"scale_delta={m.get('scale_delta')} shift_px={m.get('shift_px')}")
            measured_rows = [s for s in shots if s.get("measured")]
            static = [s["index"] for s in measured_rows if not s["measured"].get("moving")]
            planned_ok = all(
                SHOT_ZOOM_MIN - 1e-6 <= float(s["zoom_start"]) <= SHOT_ZOOM_MAX + 1e-6
                and SHOT_ZOOM_MIN - 1e-6 <= float(s["zoom_end"]) <= SHOT_ZOOM_MAX + 1e-6
                and ((s.get("preset") in SHOT_PAN_MOVES and (s["x_dir"] != "center" or s["y_dir"] != "center"))
                     if s.get("preset") in SHOT_PAN_MOVES else
                     abs(float(s["zoom_end"]) - float(s["zoom_start"])) >= SHOT_SCALE_MIN - 1e-6)
                for s in shots)
            check = "pass" if planned_ok and not static else "fail"
            if planned_ok and not static and not measured_rows:
                check = "warn"
            run.add_check("motion", check,
                          f"per-shot {len(shots)} shots, static measured {static}",
                          f"every shot moves inside zoom 1.0-{SHOT_ZOOM_MAX:.2f}; "
                          f"non-pan scale delta >= {SHOT_SCALE_MIN:.2f}; pan shift >= {SHOT_SHIFT_MIN:.0f} px")
        elif preset == "none":
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                   "-map", "0:v:0", "-map", "0:a?", "-c", "copy", str(out_path)]
            run_cmd(cmd, dry_run=args.dry_run, timeout=3600)
            run.add_check("motion", "pass", "none", "static by plan")
        else:
            vf = motion_filter(preset, frames, width, height, fps, args.amount)
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                   "-map", "0:v:0", "-map", "0:a?", "-vf", vf,
                   *encoder_args(dev["encoder"], 18), "-c:a", "copy",
                   "-movflags", "+faststart", str(out_path)]
            run_cmd(cmd, dry_run=args.dry_run, timeout=7200)
            measured = {} if args.dry_run else measure_move(out_path)
            check = "pass" if measured.get("scale") else "warn"
            run.add_check("motion", check, f"{preset} x{measured.get('scale')}",
                          f"{preset} with scale moving away from 1.0")

        if not args.dry_run:
            sidecar.write_text(json.dumps({
                "preset": "per-shot" if per_shot else preset,
                "mode": "per-shot" if per_shot else ("none" if preset == "none" else "single"),
                "amount": args.amount, "measured": measured, "shots": shots,
                "seed": seed if per_shot else None, "frames": frames,
                "zoom_range": [SHOT_ZOOM_MIN, SHOT_ZOOM_MAX] if per_shot else None,
            }, indent=2), encoding="utf-8")
            state = ensure_edit(root)
            record_stage(root, state, "camera", out_path,
                         preset="per-shot" if per_shot else preset, sidecar=str(sidecar))
        run.ok(output=str(out_path), artifacts=[str(out_path), str(sidecar)],
               next_cmd=f'python scripts/broll.py "{out_path}"')
        if not args.json:
            if per_shot:
                print(f"camera per-shot {len(shots)} shots {width}x{height}@{fps} -> {out_path}")
            else:
                print(f"camera {preset} {width}x{height}@{fps} -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
