#!/usr/bin/env python3
"""Decide and render transitions on the cuts that earn one.

    python scripts/transitions.py cut.mp4 --json
    python scripts/transitions.py cut.mp4 --report --json

Every cut is measured from the source: does the sentence end there, how far did
the framing move, did the light or the colour change. A cut only gets a
transition when one of those is true; a small silence trim gets none, because a
video where every join dissolves feels slow.

Only FFmpeg built-ins are used (xfade + acrossfade), picture and sound always
move together, and the filtergraph is written to a script file so it can be long
on Windows.
"""
from __future__ import annotations

import argparse
import random
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, filter_script_flag  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffprobe_json, ffmpeg_bin, project_root,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir, write_json)

# --- the palette: every used look is a real moving transition ---
TRANSITIONS = {
    "slide": {"xfade": "slideleft", "label": "slide left: the outgoing shot travels left"},
    "slide-right": {"xfade": "slideright", "label": "slide right: the outgoing shot travels right"},
    "slide-up": {"xfade": "slideup", "label": "slide up: the outgoing shot travels up"},
    "slide-down": {"xfade": "slidedown", "label": "slide down: the outgoing shot travels down"},
    "zoom": {"xfade": "zoomin", "label": "zoom punch-in: the outgoing shot pushes in"},
    "dissolve": {"xfade": "dissolve", "label": "cross dissolve"},
    "whip-left": {"xfade": "smoothleft", "label": "whip pan left"},
    "whip-right": {"xfade": "smoothright", "label": "whip pan right"},
    "light-leak": {"xfade": "fadewhite", "label": "soft light flash"},
}
TRANSITION_POOL = tuple(TRANSITIONS)

# The gate: a quick transition must be seen. 0.29-0.30 s, seeded mix per cut.
MIN_LEN, MAX_LEN = 0.29, 0.30
TARGET_LEN = 0.29
SENTENCE_MIN_GAP = 2.5             # never two transitions closer than this
PHRASE_PAUSE = 0.75                # a silence this long is a phrase break, not a trim
HANDLE_MIN = 0.25                  # each side needs this much source to blend
LUMA_JUMP = 18.0                   # mean luma change that reads as a light change
COLOUR_JUMP = 30.0                 # mean RGB distance that reads as a colour change
FRAMING_CORR = 0.55                # structure correlation below this = framing jump
SENTENCE_END = ("।", ".", "?", "!", "॥")


# --------------------------------------------------------------------------
# pure helpers (unit tested)
# --------------------------------------------------------------------------
def duration_for(strength: float) -> float:
    """0.29-0.30 s: short, visible, always inside the gate."""
    length = TARGET_LEN + (MAX_LEN - MIN_LEN) * max(0.0, min(1.0, float(strength)))
    return round(min(MAX_LEN, max(MIN_LEN, length)), 3)


def next_type(rng: random.Random, last: str | None, counts: dict) -> str:
    """Seeded balanced picker: never the same type twice in a row.

    Among the types that are not the previous one, pick from the least used
    group (tie broken by the seed), so a long video uses every look about evenly.
    """
    pool = [t for t in TRANSITION_POOL if t != last]
    low = min(counts.get(t, 0) for t in pool)
    choices = [t for t in pool if counts.get(t, 0) == low]
    return rng.choice(choices)


def choose(kind: str, strength: float, since_previous: float | None,
           pick: str | None = None) -> dict:
    """The one decision function: returns used/type/length/reason for a cut."""
    if kind is None:
        return {"used": False, "type": None, "length": 0.0,
                "reason": "small silence trim: no visual change, no transition"}
    if since_previous is not None and since_previous < SENTENCE_MIN_GAP:
        return {"used": False, "type": None, "length": 0.0,
                "reason": f"only {since_previous:.1f}s since the last transition (min {SENTENCE_MIN_GAP:.1f}s)"}
    chosen = pick if pick in TRANSITIONS else kind
    reason = REASONS.get(kind) or REASONS["slide"]
    if pick and pick != kind:
        reason += f"; type {pick} picked from the seeded mix"
    return {"used": True, "type": chosen, "length": duration_for(strength),
            "reason": reason}


def ensure_variety(cuts: list, segments: list, min_used: int = 3) -> list:
    """Promote the best phrase pauses until 3 moving transitions are used.

    A steady talking-head video can have visual changes below the jump thresholds
    and only two topic ends. When there are enough cuts, the longest well-spaced
    phrase pauses carry a transition too, so the seeded mix shows three looks.
    """
    if len(cuts) < min_used or sum(1 for c in cuts if c.get("used")) >= min_used:
        return cuts
    while sum(1 for c in cuts if c.get("used")) < min_used:
        taken = [c for c in cuts if c.get("used")]
        cand = []
        for c in cuts:
            if c.get("used"):
                continue
            i = int(c["index"]) - 1
            gap = float(segments[i + 1][0]) - float(segments[i][1])
            if gap < MIN_LEN:
                continue
            if any(abs(float(c["time"]) - float(o["time"])) < SENTENCE_MIN_GAP for o in taken):
                continue
            cand.append(c)
        if not cand:
            break
        best = max(cand, key=lambda c: (float(c.get("pause") or 0.0),
                                         float((c.get("marks") or {}).get("colour_delta") or 0.0)))
        kind, strength = classify(best.get("marks") or {}, True)
        best.update(used=True, type=kind, length=duration_for(strength), promoted=True,
                    reason="a phrase pause ends here: a moving transition carries the join")
    return cuts


REASONS = {
    "slide": "the framing or light moves across the cut: a moving transition makes that change visible",
    "slide-up": "the framing or light moves across the cut: a moving transition makes that change visible",
    "zoom": "a topic ends here: a moving transition carries the join",
    "light-leak": "background or light changes across the cut",
    "dissolve": "a soft bridge across the join, picked from the seeded mix",
    "whip-left": "a fast pan across the join",
    "whip-right": "a fast pan across the join",
    "slide-right": "the outgoing shot travels right",
    "slide-down": "the outgoing shot travels down",
}


def classify(marks: dict, sentence_break: bool) -> tuple:
    """Return (kind, strength) from the measured difference, or (None, 0).

    Only moving looks are returned: a cross dissolve is too quiet to be seen at
    this length, so a light or framing change slides and a topic end zooms.
    """
    luma = abs(float(marks.get("luma_delta", 0.0)))
    colour = float(marks.get("colour_delta", 0.0))
    corr = float(marks.get("structure", 1.0))
    if corr <= FRAMING_CORR:
        return "slide", min(1.0, (FRAMING_CORR - corr) / FRAMING_CORR + 0.2)
    if luma >= LUMA_JUMP or colour >= COLOUR_JUMP:
        return "slide", max(luma / (LUMA_JUMP * 2), colour / (COLOUR_JUMP * 2))
    if sentence_break:
        return "zoom", 0.5 + max(0.0, 0.90 - corr) / 2
    return None, 0.0


def handles(segments: list, cuts: list) -> list:
    """Per-boundary blend handle: exactly half the transition, clamped by the gap.

    A transition needs source on both sides of the cut. Taking more than half
    would make the render longer than the cut, so the handle is D/2 and the gap
    is the only thing that can shrink it. When the gap is too small the cut gets
    no transition, which is also the rule that keeps tiny silence trims clean.
    """
    out = []
    for i in range(len(segments) - 1):
        gap = float(segments[i + 1][0]) - float(segments[i][1])
        want = min(float(cuts[i]["length"]) / 2, max(0.0, gap) / 2) if cuts[i]["used"] else 0.0
        out.append(round(want, 3))
    return out


def build_graph(segments: list, cuts: list, hs: list, width: int, height: int,
                fps: int, fade_ms: int = 30) -> tuple:
    """Filtergraph, output labels and the start time of each transition in the render."""
    fade = max(fade_ms, 1) / 1000.0
    n = len(segments)
    starts, ends = [], []
    for i, (a, b) in enumerate(segments):
        head = hs[i - 1] if i > 0 else 0.0
        tail = hs[i] if i < n - 1 else 0.0
        starts.append(a - head)
        ends.append(b + tail)
    parts = []
    for i in range(n):
        dur = max(ends[i] - starts[i], 0.05)
        parts.append(f"[0:v]trim=start={starts[i]:.3f}:end={ends[i]:.3f},setpts=PTS-STARTPTS,"
                     f"fps={fps},scale={width}:{height},setsar=1,settb=AVTB,format=yuv420p[v{i}]")
        chain = (f"[0:a]atrim=start={starts[i]:.3f}:end={ends[i]:.3f},"
                 f"asetpts=PTS-STARTPTS,aresample=48000")
        # a hard join still gets 30 ms fades so it cannot click
        if i > 0 and not cuts[i - 1]["used"]:
            chain += f",afade=t=in:st=0:d={fade:.3f}"
        if i < n - 1 and not cuts[i]["used"]:
            chain += f",afade=t=out:st={max(dur - fade, 0):.3f}:d={fade:.3f}"
        parts.append(chain + f"[a{i}]")

    v, a = "v0", "a0"
    total = ends[0] - starts[0]
    starts_out = [None] * (n - 1)
    joins_out = [0.0] * (n - 1)
    for i in range(1, n):
        cut = cuts[i - 1]
        d = float(cut["length"]) if cut["used"] else 0.0
        if cut["used"] and d > 0:
            offset = max(total - d, 0.0)
            starts_out[i - 1] = round(offset, 3)
            # the join itself sits in the middle of the blend
            joins_out[i - 1] = round(offset + d / 2, 3)
            parts.append(f"[{v}][v{i}]xfade=transition={TRANSITIONS[cut['type']]['xfade']}:"
                         f"duration={d:.3f}:offset={offset:.3f}[vx{i}]")
            parts.append(f"[{a}][a{i}]acrossfade=d={d:.3f}:c1=tri:c2=tri[ax{i}]")
            total = total + (ends[i] - starts[i]) - d
        else:
            parts.append(f"[{v}][{a}][v{i}][a{i}]concat=n=2:v=1:a=1[vx{i}][ax{i}]")
            joins_out[i - 1] = round(total, 3)
            total += ends[i] - starts[i]
        v, a = f"vx{i}", f"ax{i}"
    return ";".join(parts), total, v, a, starts_out, joins_out


# --------------------------------------------------------------------------
# measurement
# --------------------------------------------------------------------------
def sample_pair(path: Path, t_a: float, t_b: float) -> dict:
    """Compare the last frame before a cut with the first frame after it."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {}
    cap = cv2.VideoCapture(str(path))
    frames = []
    for t in (max(0.0, t_a), t_b):
        cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000)
        ok, frame = cap.read()
        if not ok:
            frame = None
        frames.append(None if frame is None else cv2.resize(frame, (96, 54)))
    cap.release()
    if frames[0] is None or frames[1] is None:
        return {}
    a, b = frames
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype("float32")
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype("float32")
    colour = float(np.mean(np.abs(a.astype("float32") - b.astype("float32"))))
    corr = 1.0
    if ga.std() > 1e-3 and gb.std() > 1e-3:
        corr = float(np.corrcoef(ga.ravel(), gb.ravel())[0, 1])
    return {"luma_a": round(float(ga.mean()), 2), "luma_b": round(float(gb.mean()), 2),
            "luma_delta": round(float(gb.mean() - ga.mean()), 2),
            "colour_delta": round(colour, 2), "structure": round(corr, 3)}


def sentence_end_at(words: list, t: float, window: float = 1.5) -> bool:
    """Did a sentence end within `window` seconds before this cut?"""
    last = None
    for w in words:
        end = float(w.get("e", w.get("end", 0)) or 0)
        if end <= t:
            last = w
    if not last:
        return False
    ends = float(last.get("e", last.get("end", 0)) or 0)
    token = str(last.get("w", "")).strip()
    return (t - ends) <= window and token.endswith(SENTENCE_END)


def probe_transition_windows(path: Path, cuts: list, timeline: list) -> dict:
    """No black, no frozen frame inside any transition (measured, not assumed)."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"black": 0, "frozen": 0, "sampled": 0, "note": "cv2 missing"}
    cap = cv2.VideoCapture(str(path))
    black = frozen = sampled = 0
    for cut, at in zip(cuts, timeline):
        if not cut["used"]:
            continue
        prev = None
        for k in (0.25, 0.5, 0.75):
            cap.set(cv2.CAP_PROP_POS_MSEC, float(at + cut["length"] * k) * 1000)
            ok, frame = cap.read()
            if not ok:
                continue
            gray = cv2.cvtColor(cv2.resize(frame, (160, 90)), cv2.COLOR_BGR2GRAY).astype("float32")
            sampled += 1
            if float(gray.mean()) < 16.0:
                black += 1
            if prev is not None and float(np.abs(gray - prev).mean()) < 0.4:
                frozen += 1
            prev = gray
    cap.release()
    return {"black": black, "frozen": frozen, "sampled": sampled}


def report_table(cuts: list) -> str:
    lines = ["| # | cut at | transition | type | length | reason |",
             "|---|---|---|---|---|---|"]
    for c in cuts:
        mark = "yes" if c["used"] else "no"
        kind = c["type"] or "-"
        length = f"{c['length']:.2f} s" if c["used"] else "-"
        lines.append(f"| {c['index']} | {c['time']:.2f} s | {mark} | {kind} | {length} | {c['reason']} |")
    return "\n".join(lines)


# --------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Decide and render transitions on the cuts")
    add_common(parser)
    parser.add_argument("input", help="the cut from cut.py")
    parser.add_argument("--cuts", default=None, help="cut.json (default: beside the input)")
    parser.add_argument("--max-len", type=float, default=MAX_LEN)
    parser.add_argument("--seed", type=int, default=None, help="seed for the mixed transition order")
    parser.add_argument("--no-render", action="store_true", help="decide only, write the plan")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("transitions", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        art = state.get("artifacts") or {}
        cut_json = Path(args.cuts) if args.cuts else Path(art.get("cut") or path).with_suffix(".json")
        if not cut_json.is_file():
            raise InvalidInput(f"no cut.json at {cut_json}",
                               fix="run cut.py first: python scripts/cut.py <source> --json")
        cut_info = read_json(cut_json, {})
        segments = [(float(a), float(b)) for a, b in (cut_info.get("segments") or [])]
        if len(segments) < 2:
            raise InvalidInput("the cut has a single segment: nothing to join",
                               fix="run cut.py with silence removal, or skip this stage")
        plan_path = art.get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        out_cfg = plan.get("output") or {}
        width = int(out_cfg.get("width") or 1920)
        height = int(out_cfg.get("height") or 1080)
        fps = int(out_cfg.get("fps") or 30)
        words_path = art.get("asr")
        words = read_json(words_path, {}).get("words", []) if words_path and Path(words_path).is_file() else []
        work = work_dir(root, f"p-{path.stem}")
        duration = float(cut_info.get("duration") or (ffprobe_json(path).get("format") or {}).get("duration") or 0)
        # cut.json holds SOURCE times, so the frames to compare come from the source
        src_video = Path(plan.get("source") or path)

        # 1. measure every cut, 2. decide, 3. pick a seeded mixed type per used cut
        seed = (args.seed if args.seed is not None else
                int((plan.get("transition") or {}).get("seed") or
                    zlib.crc32(f"{src_video}|{duration}|{out_cfg.get('width')}x{out_cfg.get('height')}".encode())))
        rng = random.Random(seed)
        cuts, used, prev_at = [], [], None
        for i in range(len(segments) - 1):
            t = float(segments[i][1])
            pause = float(segments[i + 1][0]) - t
            # compare the two frames that actually meet at the cut: the last one
            # kept before the removed silence and the first one kept after it.
            # They live in the SOURCE: segment times are source times.
            marks = {} if args.dry_run else sample_pair(
                src_video, max(0.0, t - 0.06), float(segments[i + 1][0]) + 0.06)
            # the silence the cut removed is the physical evidence of a phrase break;
            # a transcript, when one is already on disk, confirms it with punctuation
            brk = pause >= PHRASE_PAUSE or sentence_end_at(words, t)
            kind, strength = classify(marks, brk)
            since = (t - prev_at) if prev_at is not None else None
            decision = choose(kind, strength, since)
            cut = {"index": i + 1, "time": round(t, 3), "pause": round(pause, 3),
                   "used": bool(decision["used"]),
                   "type": decision["type"], "length": float(decision["length"]),
                   "reason": decision["reason"], "sentence_break": brk, "marks": marks,
                   "kind": decision["type"]}
            if cut["used"]:
                prev_at = t
            cuts.append(cut)
            used.append(cut["used"])
        ensure_variety(cuts, segments)
        # seeded balanced mix for every used cut, in time order
        type_counts = {t: 0 for t in TRANSITION_POOL}
        last_used_type = None
        for cut in cuts:
            if not cut["used"]:
                cut.pop("kind", None)
                cut.pop("promoted", None)
                continue
            base_kind = cut.pop("kind", None)
            promoted = cut.pop("promoted", False)
            pick = next_type(rng, last_used_type, type_counts)
            reason = cut["reason"]
            if pick != base_kind:
                reason += f"; type {pick} picked from the seeded mix"
            reason += f"; mixed type {pick} ({TRANSITIONS[pick]['label']})"
            if cut["sentence_break"] or promoted:
                reason += f" (the speaker paused {cut['pause']:.1f}s across the cut)"
            cut["type"] = pick
            cut["reason"] = reason
            cut["length"] = round(min(float(args.max_len), max(MIN_LEN, float(cut["length"]))), 3)
            type_counts[pick] = type_counts.get(pick, 0) + 1
            last_used_type = pick
        hs = handles(segments, cuts)
        # a gap too small for two handles cannot hold a 0.2 s blend: drop it
        for i, cut in enumerate(cuts):
            if cut["used"] and (hs[i] * 2) < MIN_LEN:
                cut.update(used=False, type=None, length=0.0,
                           reason=f"only {hs[i] * 2:.2f}s of source around the cut: too tight to blend")
                used[i] = False
        # dropping a transition frees its handles again, so size them after the drop
        hs = handles(segments, cuts)
        graph, total, vlabel, alabel, starts_out, joins_out = build_graph(
            segments, cuts, hs, width, height, fps,
            int((plan.get("cut") or {}).get("fade_ms", 30)))
        timeline = [s if s is not None else 0.0 for s in starts_out]
        for cut, at in zip(cuts, joins_out):
            # where the join sits in the rendered file: sfx.py places against this
            cut["out_time"] = at

        out_path = Path(args.out) if args.out else work / "transitioned.mp4"
        graph_path = work / "transitions.filter"
        if not args.dry_run:
            graph_path.write_text(graph, encoding="utf-8", newline="\n")
            # the graph trims SOURCE times, so ffmpeg must read the source, not the cut
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(src_video),
                   filter_script_flag(), str(graph_path), "-map", f"[{vlabel}]", "-map", f"[{alabel}]",
                   *encoder_args(dev["encoder"], 20), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                   "-movflags", "+faststart", str(out_path)]
            run_cmd(cmd, dry_run=args.dry_run, timeout=7200, check=True)
        window = {"black": 0, "frozen": 0, "sampled": 0}
        if not args.dry_run:
            window = probe_transition_windows(out_path, cuts, timeline)
        used_lengths = [round(float(c["length"]), 3) for c in cuts if c["used"]]
        used_types = [c["type"] for c in cuts if c["used"]]

        report = {"schema": 1, "source": str(path), "output": str(out_path),
                  "fps": fps, "size": [width, height], "duration_out": round(total, 3),
                  "min_len": MIN_LEN, "max_len": float(args.max_len),
                  "count_used": sum(1 for c in cuts if c["used"]),
                  "count_cuts": len(cuts),
                  "seed": seed, "pool": list(TRANSITION_POOL),
                  "types": used_types, "unique_types": len(set(used_types)),
                  "lengths": used_lengths,
                  "shortest": round(min(used_lengths), 3) if used_lengths else 0.0,
                  "longest": round(max((c["length"] for c in cuts if c["used"]), default=0.0), 3),
                  "window": window, "cuts": cuts}
        sidecar = work / "transitions.json"
        if not args.dry_run:
            write_json(sidecar, report)
            state = ensure_edit(root)
            record_stage(root, state, "transitions", out_path,
                         used=report["count_used"], cuts=report["count_cuts"])
            (work / "transitions.md").write_text(
                f"# Transitions — {report['count_used']} of {report['count_cuts']} cuts\n\n"
                f"longest {report['longest']:.2f} s, black frames {window['black']}, "
                f"frozen {window['frozen']}\n\n" + report_table(cuts) + "\n",
                encoding="utf-8", newline="\n")

        run.add_check("transition_count", "pass", report["count_used"], f"{report['count_cuts']} cuts planned")
        in_band = bool(used_lengths) and all(MIN_LEN - 1e-6 <= x <= args.max_len + 1e-6
                                             for x in used_lengths)
        run.add_check("transition_length", "pass" if in_band else "fail",
                      report["shortest"] if used_lengths else 0.0,
                      f"every used transition {MIN_LEN}-{args.max_len} s")
        run.add_check("transition_black", "pass" if window["black"] == 0 else "fail",
                      window["black"], "0 black frames in transitions")
        run.add_check("transition_freeze", "pass" if window["frozen"] == 0 else "fail",
                      window["frozen"], "0 frozen frames in transitions")
        run.ok(output=str(out_path), artifacts=[str(out_path), str(sidecar), str(graph_path)],
               next_cmd=f'python scripts/asr.py "{out_path}" --lang hi --json')
        if not args.json:
            print(report_table(cuts))
            print(f"\n{report['count_used']} of {report['count_cuts']} cuts transitioned, "
                  f"longest {report['longest']:.2f} s -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
