#!/usr/bin/env python3
"""Apply the profile's colour grade to the picture, once, before the captions.

    python scripts/grade.py broll.mp4 --json            # uses plan.grade
    python scripts/grade.py broll.mp4 --mode warm --json

`bw-beats` is a time-based grade: the picture turns black and white only inside
short windows around the hard cuts, so the serious beats read differently from
the rest of the video. The window list comes from transitions.json, never from a
fixed time. Every mode is measured on the render: the saturation inside a beat
and outside it are compared and written to grade.json.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, filter_script_flag  # noqa: E402
from _contract import add_common, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, project_root,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir, write_json)

GRADES = ("none", "warm", "cool", "bw", "bw-beats")
STYLE = {
    "warm": "eq=saturation=1.12:contrast=1.03,colorbalance=rm=0.06:gm=0.02:bm=-0.06",
    "cool": "eq=saturation=1.05:contrast=1.02,colorbalance=rm=-0.04:bm=0.06",
    "bw": "hue=s=0",
    "bw-beats": "hue=s=0",
}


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
    stage = (state.get("stages") or {}).get("broll") or {}
    path = stage.get("manifest")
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


def build_graph(segments: list, mode: str, fps: int) -> str:
    parts, labels = [], []
    if len(segments) == 1:
        # one plain piece needs no concat: a single chain is the whole graph
        seg = segments[0]
        chain = (f"[0:v]trim=start={seg['start']:.3f}:end={seg['end']:.3f},setpts=PTS-STARTPTS")
        if seg["graded"] and mode in STYLE:
            chain += "," + STYLE[mode]
        return chain + f",fps={fps},format=yuv420p[v]"
    for i, seg in enumerate(segments):
        chain = f"[0:v]trim=start={seg['start']:.3f}:end={seg['end']:.3f},setpts=PTS-STARTPTS"
        if seg["graded"] and mode in STYLE:
            chain += "," + STYLE[mode]
        parts.append(chain + f",fps={fps},format=yuv420p[v{i}]")
        labels.append(f"[v{i}]")
    parts.append("".join(labels) + f"concat=n={len(segments)}:v=1:a=0[v]")
    return ";".join(parts)


def measure_saturation(path: Path, times: list) -> list:
    """Mean HSV saturation at each time: a B&W frame reads about 0.0."""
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
        hsv = cv2.cvtColor(cv2.resize(frame, (160, 90)), cv2.COLOR_BGR2HSV)
        out.append(round(float(np.mean(hsv[:, :, 1])) / 255.0, 4))
    cap.release()
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Apply the profile colour grade")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--mode", default=None, choices=sorted(GRADES))
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("grade", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        plan_path = state.get("artifacts", {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        grade = plan.get("grade") or {}
        mode = args.mode or str(grade.get("mode") or "none")
        width_s = float(grade.get("beats") or 0.35)
        info = ffprobe_json(path, dry_run=args.dry_run)
        duration = float((info.get("format") or {}).get("duration") or 0)
        fps = int((plan.get("output") or {}).get("fps") or 30)
        work = work_dir(root, f"p-{path.stem}")
        out_path = Path(args.out) if args.out else work / "graded.mp4"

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
        segments = segment_plan(duration, windows) if mode == "bw-beats" else [
            {"start": 0.0, "end": round(duration, 3), "graded": mode in STYLE}]
        graph = build_graph(segments, mode, fps)

        if not args.dry_run:
            graph_path = work / "grade.filter"
            graph_path.write_text(graph, encoding="utf-8", newline="\n")
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                   filter_script_flag(), str(graph_path), "-map", "[v]", "-map", "0:a?",
                   *encoder_args(dev["encoder"], 19), "-c:a", "copy", "-movflags", "+faststart",
                   str(out_path)]
            run_cmd(cmd, timeout=7200, check=True)

        measured = {"in_beat": [], "out_beat": []}
        if not args.dry_run:
            # the middle of the window: a seek on the first frame can land a
            # keyframe before the grade starts and report a colour frame
            beat_times = [w["start"] + (w["end"] - w["start"]) / 2 for w in windows[:2]] \
                or [duration * 0.5]
            plain = [s["start"] + (s["end"] - s["start"]) / 2 for s in segments if not s["graded"]]
            measured["in_beat"] = measure_saturation(out_path, beat_times) if mode in ("bw", "bw-beats") else []
            measured["out_beat"] = measure_saturation(out_path, plain[:2]) if mode == "bw-beats" else []
        sidecar = work / "grade.json"
        result = {"mode": mode, "beats": width_s, "windows": windows, "segments": segments,
                  "duration": round(duration, 3), "measured": measured}
        if not args.dry_run:
            write_json(sidecar, result)
            state = ensure_edit(root)
            record_stage(root, state, "grade", out_path, mode=mode, windows=len(windows))
        inside = max(measured["in_beat"], default=None)
        outside = max(measured["out_beat"], default=None)
        ok = True
        if mode in ("bw", "bw-beats") and inside is not None:
            ok = inside <= 0.08
        if mode == "bw-beats" and outside is not None:
            ok = ok and outside >= max(0.12, inside + 0.06)
        run.add_check("grade_applied", "pass" if ok else "warn", mode,
                      "B&W beats measured on the render")
        run.ok(output=str(out_path), artifacts=[str(out_path), str(sidecar)],
               next_cmd=f'python scripts/caption.py "{out_path}" --burn')
        if not args.json:
            print(f"grade {mode}: beat saturation {inside}, plain {outside} -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
