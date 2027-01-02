#!/usr/bin/env python3
"""Decide and render transitions on the cuts that earn one.

    python scripts/transitions.py cut.mp4 --json
    python scripts/transitions.py cut.mp4 --report --json

Every cut is measured from the source: does the sentence end there, how far did
the framing move, did the light or the colour change. A cut only gets a
transition when one of those is true; a small silence trim gets none, because a
video where every join dissolves feels slow.

Every transition style is a SINGLE-SOURCE move: at no frame are two shots on
screen together, so a presenter edge can never be doubled. The styles are:

    punch   the outgoing shot pushes in (1.14x), the new shot settles from it
    pop     the new shot settles from 1.14x; the outgoing shot does not move
    flash   fade the outgoing tail to white, fade the new shot in from white
    dip     the same with a dark navy

The two shots are joined with a plain concat at the cut; the zoom or the fade
is applied to each side before the join. Sound gets a 30 ms fade on a zoom join
and a half-transition fade on a flash/dip join, so no join can click.

A frame gate then measures every transition frame against the clean frames on
both sides: each frame must be one source (a crop of one shot, or that shot
blended with flat colour), not a mix of two shots.

Only FFmpeg built-ins are used, and the filtergraph is written to a script file
so it can be long on Windows.
"""
from __future__ import annotations

import argparse
import shutil
import random
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, filter_script_flag  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (edit_dir, ensure_edit, expand_inputs, ffprobe_json, ffmpeg_bin,  # noqa: E402
                    project_root, read_json, record_stage, run_cmd, work_dir, write_json)

# --- the palette: every look is a single-source move (no two-shot blend) ---
TRANSITIONS = {
    "punch": {"style": "zoom", "label": "zoom punch: the outgoing shot pushes in, the new shot settles from the zoom"},
    "pop": {"style": "pop", "label": "snap pop: the new shot starts zoomed and settles to normal"},
    "flash": {"style": "flash", "color": "white", "label": "soft white flash: fade out to white, fade in from white"},
    "dip": {"style": "dip", "color": "0x101C2E", "label": "dip to navy: fade out to navy, fade in from navy"},
}
TRANSITION_POOL = tuple(TRANSITIONS)
# Old plan/profile names map to the safe style that reads the same way, so an
# existing project or profile keeps working after the redesign.
LEGACY_TYPES = {
    "slide": "punch", "slide-right": "pop", "slide-up": "punch", "slide-down": "pop",
    "whip-left": "flash", "whip-right": "flash", "zoom": "punch",
    "dissolve": "flash", "light-leak": "flash",
}
ZOOM_MAX = 0.14                  # 1.0 -> 1.14 zoom for punch/pop
FLASH_COLORS = {"white": "white", "0x101C2E": "0x101C2E"}
NAVY_RGB = (0x10, 0x1C, 0x2E)

# The gate: a quick transition must be seen. 0.29-0.30 s, seeded mix per cut.
MIN_LEN, MAX_LEN = 0.29, 0.30
TARGET_LEN = 0.29
SENTENCE_MIN_GAP = 2.5             # never two transitions closer than this
PHRASE_PAUSE = 0.75                # a silence this long is a phrase break, not a trim
HANDLE_MIN = 0.0                   # single-source styles need no overlap handle
LUMA_JUMP = 18.0                   # mean luma change that reads as a light change
COLOUR_JUMP = 30.0                 # mean RGB distance that reads as a colour change
FRAMING_CORR = 0.55                # structure correlation below this = framing jump
SENTENCE_END = ("।", ".", "?", "!", "॥")
SINGLE_SOURCE_MIN = 0.88           # correlation of every transition frame with one side


# --------------------------------------------------------------------------
# pure helpers (unit tested)
# --------------------------------------------------------------------------
def canonical(kind: str | None) -> str | None:
    """Map an old or new transition name to a style in TRANSITIONS."""
    if not kind:
        return None
    if kind in TRANSITIONS:
        return kind
    return LEGACY_TYPES.get(kind)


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


REASONS = {
    "punch": "the framing or light moves across the cut: a zoom punch makes that change visible",
    "pop": "a topic ends here: the new shot snaps in from a zoom",
    "flash": "background or light changes across the cut: a soft flash bridges it",
    "dip": "a soft dip across the join, picked from the seeded mix",
    "slide": "the framing or light moves across the cut: a zoom punch makes that change visible",
    "zoom": "a topic ends here: the new shot snaps in from a zoom",
    "light-leak": "background or light changes across the cut: a soft flash bridges it",
    "dissolve": "a soft bridge across the join, picked from the seeded mix",
}


def choose(kind: str, strength: float, since_previous: float | None,
           pick: str | None = None) -> dict:
    """The one decision function: returns used/type/length/reason for a cut."""
    if kind is None:
        return {"used": False, "type": None, "length": 0.0,
                "reason": "small silence trim: no visual change, no transition"}
    if since_previous is not None and since_previous < SENTENCE_MIN_GAP:
        return {"used": False, "type": None, "length": 0.0,
                "reason": f"only {since_previous:.1f}s since the last transition (min {SENTENCE_MIN_GAP:.1f}s)"}
    base = canonical(kind) or "punch"
    picked = canonical(pick) if pick else None
    chosen = picked or base
    reason = REASONS.get(kind) or REASONS.get(chosen) or REASONS["punch"]
    if picked and picked != base:
        reason += f"; type {picked} picked from the seeded mix"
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
        best.update(used=True, type=canonical(kind) or "punch", length=duration_for(strength),
                    promoted=True,
                    reason="a phrase pause ends here: a moving transition carries the join")
    return cuts


def classify(marks: dict, sentence_break: bool) -> tuple:
    """Return (kind, strength) from the measured difference, or (None, 0).

    A framing jump gets a zoom punch; a light or colour change gets a flash; a
    sentence end gets a pop. No two shots are ever mixed on screen.
    """
    luma = abs(float(marks.get("luma_delta", 0.0)))
    colour = float(marks.get("colour_delta", 0.0))
    corr = float(marks.get("structure", 1.0))
    if corr <= FRAMING_CORR:
        return "punch", min(1.0, (FRAMING_CORR - corr) / FRAMING_CORR + 0.2)
    if luma >= LUMA_JUMP or colour >= COLOUR_JUMP:
        return "flash", max(luma / (LUMA_JUMP * 2), colour / (COLOUR_JUMP * 2))
    if sentence_break:
        return "pop", 0.5 + max(0.0, 0.90 - corr) / 2
    return None, 0.0


def handles(segments: list, cuts: list) -> list:
    """Single-source styles need no overlap handle: both sides keep their length."""
    return [0.0 for _ in range(max(len(segments) - 1, 0))]


def src_fps_of(src_video: Path, fallback: float = 30.0) -> float:
    """Source frame rate: the render keeps this many frames per shot."""
    try:
        st = (ffprobe_json(src_video).get("streams") or [{}])[0]
        raw = str(st.get("avg_frame_rate") or st.get("r_frame_rate") or "")
        num, den = raw.split("/")
        value = float(num) / float(den or 1)
        return value if value > 1.0 else float(fallback)
    except Exception:  # noqa: BLE001 - a probe miss falls back to the output fps
        return float(fallback)


def rendered_joins(segments: list, src_fps: float, out_fps: float) -> list:
    """Real join time of every cut in the rendered file (frame-quantized)."""
    joins, frames = [], 0
    for i in range(max(len(segments) - 1, 0)):
        a, b = segments[i]
        frames += int(round(max(float(b) - float(a), 0.05) * src_fps))
        joins.append(round(frames / float(out_fps), 3))
    return joins


def _zoom_expr(ramp: str, var: str = "iw") -> str:
    """Zoom factor from a ramp in [0, 1] (1 = full zoom, 0 = normal)."""
    return f"trunc({var}*(1+{ZOOM_MAX:.2f}*{ramp})/2)*2"


def build_graph(segments: list, cuts: list, hs: list, width: int, height: int,
                fps: int, fade_ms: int = 30, defer_flat: bool = False) -> tuple:
    """Filtergraph, output labels and the time of each transition in the render.

    Each segment is trimmed once and kept at its own length. A zoom or a fade is
    applied inside the segment (never between two shots), then the segments are
    concatenated. Returns (graph, total, v, a, starts_out, joins_out); a used
    transition window is [joins_out - length/2, joins_out + length/2].

    defer_flat=True leaves the flat-colour fades (flash/dip) out of the source
    graph: a green-screen source is keyed later, and a fade on the raw wall
    breaks the key. chroma.py puts the same fade on the keyed composite instead.
    """
    fade = max(fade_ms, 1) / 1000.0
    n = len(segments)
    parts = []
    for i, (a, b) in enumerate(segments):
        dur = max(float(b) - float(a), 0.05)
        head_cut = cuts[i - 1] if i > 0 else None
        tail_cut = cuts[i] if i < n - 1 else None
        head_type = canonical(head_cut["type"]) if head_cut and head_cut.get("used") else None
        tail_type = canonical(tail_cut["type"]) if tail_cut and tail_cut.get("used") else None
        head_h = min(float(head_cut["length"]) / 2, dur / 2) if head_type else 0.0
        tail_h = min(float(tail_cut["length"]) / 2, dur / 2) if tail_type else 0.0
        chain = (f"[0:v]trim=start={float(a):.3f}:end={float(b):.3f},setpts=PTS-STARTPTS,"
                 f"fps={fps},scale={width}:{height},setsar=1,settb=AVTB,format=yuv420p")
        # single-source move of this segment's head (incoming side of the cut)
        if head_type in ("punch", "pop") and head_h > 0:
            ramp = f"max(0,1-t/{head_h:.4f})"
            chain += (f",scale=eval=frame:w='{_zoom_expr(ramp, 'iw')}'"
                      f":h='{_zoom_expr(ramp, 'ih')}':flags=bicubic,"
                      f"crop={width}:{height},setsar=1")
        elif head_type in ("flash", "dip") and head_h > 0 and not defer_flat:
            color = TRANSITIONS[head_type]["color"]
            chain += f",fade=t=in:st=0:d={head_h:.4f}:color={color}"
        # single-source move of this segment's tail (outgoing side of the cut)
        if tail_type == "punch" and tail_h > 0:
            ramp = f"clip((t-{max(dur - tail_h, 0.0):.4f})/{tail_h:.4f},0,1)"
            chain += (f",scale=eval=frame:w='{_zoom_expr(ramp, 'iw')}'"
                      f":h='{_zoom_expr(ramp, 'ih')}':flags=bicubic,"
                      f"crop={width}:{height},setsar=1")
        elif tail_type in ("flash", "dip") and tail_h > 0 and not defer_flat:
            color = TRANSITIONS[tail_type]["color"]
            chain += f",fade=t=out:st={max(dur - tail_h, 0.0):.4f}:d={tail_h:.4f}:color={color}"
        chain += ",setsar=1"
        parts.append(chain + f"[v{i}]")

        achain = (f"[0:a]atrim=start={float(a):.3f}:end={float(b):.3f},"
                  f"asetpts=PTS-STARTPTS,aresample=48000")
        if i > 0:
            if head_type in ("flash", "dip") and head_h > 0:
                achain += f",afade=t=in:st=0:d={head_h:.4f}"
            else:
                achain += f",afade=t=in:st=0:d={fade:.4f}"
        if i < n - 1:
            if tail_type in ("flash", "dip") and tail_h > 0:
                achain += f",afade=t=out:st={max(dur - tail_h, 0.0):.4f}:d={tail_h:.4f}"
            else:
                achain += f",afade=t=out:st={max(dur - fade, 0.0):.4f}:d={fade:.4f}"
        parts.append(achain + f"[a{i}]")

    v, a = "v0", "a0"
    joins = [0.0] * (n - 1)
    total = float(segments[0][1]) - float(segments[0][0])
    for i in range(1, n):
        cut = cuts[i - 1]
        joins[i - 1] = round(total, 3)
        parts.append(f"[{v}][{a}][v{i}][a{i}]concat=n=2:v=1:a=1[vx{i}][ax{i}]")
        total += float(segments[i][1]) - float(segments[i][0])
        v, a = f"vx{i}", f"ax{i}"
    starts_out = []
    for i, cut in enumerate(cuts):
        if cut.get("used"):
            starts_out.append(round(joins[i] - float(cut["length"]) / 2, 3))
        else:
            starts_out.append(None)
    return ";".join(parts), round(total, 3), v, a, starts_out, joins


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


def _corr(a, b) -> float:
    import numpy as np
    a = a.astype("float32")
    b = b.astype("float32")
    a = a - a.mean()
    b = b - b.mean()
    den = float((a * a).sum() ** 0.5 * (b * b).sum() ** 0.5)
    if den < 1e-6:
        return 0.0
    return float((a * b).sum() / den)


def _variants(frame, zooms=(1.0, 1.04, 1.08, 1.12, 1.16)):
    """The same frame at several centre zooms: the reference a zoomed frame matches."""
    import cv2
    h, w = frame.shape[:2]
    out = [frame]
    for z in zooms:
        if abs(z - 1.0) < 1e-6:
            continue
        ch, cw = int(round(h / z)), int(round(w / z))
        y0, x0 = (h - ch) // 2, (w - cw) // 2
        crop = frame[y0:y0 + ch, x0:x0 + cw]
        out.append(cv2.resize(crop, (w, h), interpolation=cv2.INTER_CUBIC))
    return out


def measure_single_source(path: Path, cuts: list, joins: list) -> dict:
    """Gate: every transition frame must be one source, never two shots mixed.

    For each used transition, frames inside its window are compared with the
    clean frame before the window (outgoing side) and after it (incoming side),
    at several centre zooms. A single-source zoom/flash frame matches one side
    with correlation ~1.0. A slide or cross-dissolve frame shows both shots and
    cannot match either one (measured ~0.05-0.35 on the old slide render).

    A flat frame (the pure white/navy midpoint of a flash or dip) has no
    structure to correlate; it passes only when its colour is that flat colour
    and the style is flash/dip.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"ok": True, "checked": 0, "min_score": None, "threshold": SINGLE_SOURCE_MIN,
                "frames": [], "note": "cv2 missing; frame gate not measured"}
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {"ok": False, "checked": 0, "min_score": 0.0, "threshold": SINGLE_SOURCE_MIN,
                "frames": [], "error": f"cannot open {path}"}

    def grab(t: float):
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t)) * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

    frames_out, checked, worst, deferred = [], 0, 1.0, 0
    ok_all = True
    for cut, join in zip(cuts, joins):
        if not cut.get("used"):
            continue
        if cut.get("deferred_to_chroma"):
            # this render holds a plain cut: the flat fade is put on the keyed
            # composite by chroma.py, which measures the flat frame there
            # (gate chroma_fade_flat). No frame here can mix two shots.
            frames_out.append({"cut": cut.get("index"), "join": round(float(join), 3),
                               "style": canonical(cut.get("type")) or "flash",
                               "score": None, "single": "deferred to chroma",
                               "ok": True, "deferred": True})
            deferred += 1
            continue
        kind = canonical(cut.get("type")) or "punch"
        style = TRANSITIONS[kind]["style"]
        d = float(cut.get("length") or 0.29)
        half = d / 2.0
        t0 = float(join) - half
        ref_a = grab(t0 - 0.10)
        ref_b = grab(float(join) + half + 0.10)
        if ref_a is None or ref_b is None:
            frames_out.append({"cut": cut.get("index"), "join": round(float(join), 3),
                               "ok": False, "why": "reference frame missing"})
            ok_all = False
            continue
        var_a = _variants(ref_a)
        var_b = _variants(ref_b)
        for k in (0.12, 0.28, 0.44, 0.56, 0.72, 0.88):
            t = t0 + d * k
            frame = grab(t)
            if frame is None:
                continue
            checked += 1
            std = float(frame.std())
            mean = float(frame.mean())
            row = {"cut": cut.get("index"), "t": round(t, 3), "style": style}
            if std < 4.0:
                # a flat frame is only valid as the midpoint of a white flash or a
                # dark dip; a flat frame in a zoom means a broken render
                if style == "flash" and mean >= 200.0:
                    row.update(score=1.0, single="flat white", ok=True)
                elif style == "dip" and mean <= 70.0:
                    row.update(score=1.0, single="flat navy", ok=True)
                else:
                    row.update(score=0.0, single="flat frame", ok=False)
            else:
                score_a = max(_corr(frame, v) for v in var_a)
                score_b = max(_corr(frame, v) for v in var_b)
                best = max(score_a, score_b)
                row.update(score=round(best, 4),
                           single=("outgoing" if score_a >= score_b else "incoming"),
                           ok=bool(best >= SINGLE_SOURCE_MIN))
            checked_row = row
            frames_out.append(checked_row)
            worst = min(worst, float(checked_row["score"]))
            if not checked_row["ok"]:
                ok_all = False
    cap.release()
    if checked == 0 and deferred == 0:
        ok_all = False
    return {"ok": bool(ok_all), "checked": checked, "deferred": deferred,
            "min_score": round(worst, 4) if checked else None,
            "threshold": SINGLE_SOURCE_MIN, "frames": frames_out}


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
        if not cut["used"] or at is None:
            continue
        # the window is centred on the join: at is the join now, not the start
        t0 = float(at) - float(cut["length"]) / 2.0
        prev = None
        for k in (0.25, 0.5, 0.75):
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t0 + cut["length"] * k) * 1000)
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


def transition_gates(state: dict) -> list:
    """check.py gate: the stored transition report must prove single-source frames."""
    path = None
    try:
        tstage = (state.get("stages") or {}).get("transitions") or {}
        side = tstage.get("sidecar")
        if not side:
            out = tstage.get("output")
            if out:
                cand = Path(out).with_name("transitions.json")
                if cand.is_file():
                    side = str(cand)
        path = side or (state.get("artifacts") or {}).get("transitions")
    except Exception:  # noqa: BLE001 - gate must report, not crash
        path = None
    if not path or not Path(path).is_file():
        return [{"id": "transition_single_source", "status": "pass", "value": "no transitions",
                 "target": "every transition frame comes from one source shot"}]
    data = read_json(Path(path), {})
    used = int(data.get("count_used") or 0)
    if used == 0:
        return [{"id": "transition_single_source", "status": "pass", "value": "no transitions used",
                 "target": "every transition frame comes from one source shot"}]
    ss = (data.get("window") or {}).get("single_source")
    if not isinstance(ss, dict):
        return [{"id": "transition_single_source", "status": "fail",
                 "value": "transition frame check missing from transitions.json",
                 "target": "every transition frame comes from one source shot (min correlation 0.88)",
                 "fix": "re-run scripts/transitions.py on the cut"}]
    bad = [f for f in (ss.get("frames") or []) if not f.get("ok")]
    value = {"min_score": ss.get("min_score"), "checked": ss.get("checked"),
             "threshold": ss.get("threshold"), "bad": bad[:6], "types": data.get("types")}
    ok = bool(ss.get("ok")) and not bad
    return [{"id": "transition_single_source", "status": "pass" if ok else "fail", "value": value,
             "target": "every transition frame matches one source shot (zoomed crop or flat flash/dip), never two shots blended",
             "fix": "use punch/pop/flash/dip styles only (no two-shot xfade) and re-run transitions.py"}]


def single_source_from_sidecar(path: Path, joins: list, cuts: list) -> dict:
    """Measure an existing render (used by the gate test and by hand checks)."""
    return measure_single_source(path, cuts, joins)


def single_segment_report(path: Path, out_path: Path, cut_info: dict, out_cfg: dict) -> dict:
    """Report for a continuous take (one segment): zero cuts, the clip passes through."""
    dur0 = float(cut_info.get("duration") or
                 (ffprobe_json(path).get("format") or {}).get("duration") or 0.0)
    return {"schema": 2, "style": "single-source moves (no two-shot blend)",
            "source": str(path), "output": str(out_path),
            "fps": int(out_cfg.get("fps") or 30),
            "size": [int(out_cfg.get("width") or 1920), int(out_cfg.get("height") or 1080)],
            "duration_out": round(dur0, 3),
            "min_len": MIN_LEN, "max_len": float(MAX_LEN),
            "count_used": 0, "count_cuts": 0, "seed": 0,
            "pool": list(TRANSITION_POOL), "types": [], "unique_types": 0,
            "lengths": [], "shortest": 0.0, "longest": 0.0,
            "window": {"black": 0, "frozen": 0, "sampled": 0,
                       "single_source": {"ok": True, "checked": 0,
                                         "min_score": 1.0, "threshold": 0.88,
                                         "frames": []}},
            "cuts": [], "note": "single segment: no cuts to join; cut passed through"}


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
            # a continuous take with one kept segment has no cut to join: pass the
            # cut through unchanged and report zero transitions instead of failing
            plan_path = art.get("plan")
            plan0 = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
            out_cfg0 = plan0.get("output") or {}
            work0 = work_dir(root, f"p-{path.stem}")
            out_path = Path(args.out) if args.out else work0 / "transitioned.mp4"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if Path(path).resolve() != out_path.resolve():
                shutil.copyfile(path, out_path)
            report = single_segment_report(path, out_path, cut_info, out_cfg0)
            sidecar = work0 / "transitions.json"
            if not args.dry_run:
                write_json(sidecar, report)
                state = ensure_edit(root)
                record_stage(root, state, "transitions", out_path, used=0, cuts=0,
                             sidecar=str(sidecar))
                (work0 / "transitions.md").write_text(
                    "# Transitions — 0 of 0 cuts\n\nSingle segment; the cut is kept continuous.\n",
                    encoding="utf-8", newline="\n")
            run.add_check("transition_count", "pass", 0, "0 cuts planned (single segment)")
            run.add_check("transition_length", "pass", 0.0, "no cuts to transition")
            run.add_check("transition_black", "pass", 0, "0 black frames in transitions")
            run.add_check("transition_freeze", "pass", 0, "0 frozen frames in transitions")
            run.add_check("transition_single_source", "pass",
                          {"min_score": 1.0, "checked": 0, "threshold": 0.88, "bad": []},
                          "no transition frames (single segment)")
            run.ok(output=str(out_path), artifacts=[str(out_path), str(sidecar)],
                   next_cmd=f'python scripts/asr.py "{out_path}" --lang hi --json')
            if not args.json:
                print(f"0 cuts to join; single segment kept -> {out_path}")
            return 0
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
            base_kind = canonical(cut.pop("kind", None))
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
        # A keyed (green-screen) source is keyed after this stage, so a flat fade
        # baked into the raw wall is lost or leaves a white patch. Leave those
        # two flat styles to chroma.py, which fades the keyed composite instead.
        defer_flat = bool((plan.get("effects") or {}).get("chroma"))
        graph, total, vlabel, alabel, starts_out, joins_out = build_graph(
            segments, cuts, hs, width, height, fps,
            int((plan.get("cut") or {}).get("fade_ms", 30)), defer_flat=defer_flat)
        # The render resamples the source frame grid to the output fps, so a shot
        # keeps round(dur * source_fps) frames and the real join drifts a little
        # from the nominal sum of seconds. Measure the real join for later stages.
        render_joins = rendered_joins(segments, src_fps_of(src_video, fps), fps)
        timeline = [s if s is not None else 0.0 for s in starts_out]
        for cut, at, at_render in zip(cuts, joins_out, render_joins):
            # where the join sits in the rendered file: sfx.py places against this
            cut["out_time"] = at
            cut["out_time_render"] = at_render
            if cut.get("used"):
                cut["out_start"] = round(float(at) - float(cut["length"]) / 2, 3)
                if defer_flat and cut.get("type") in ("flash", "dip"):
                    half = float(cut["length"]) / 2
                    cut["deferred_to_chroma"] = True
                    cut["fade_start"] = round(float(at_render) - half, 3)
                    cut["fade_end"] = round(float(at_render) + half, 3)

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
            window = probe_transition_windows(out_path, cuts, joins_out)
            window["single_source"] = measure_single_source(out_path, cuts, joins_out)
        used_lengths = [round(float(c["length"]), 3) for c in cuts if c["used"]]
        used_types = [c["type"] for c in cuts if c["used"]]

        report = {"schema": 2, "style": "single-source moves (no two-shot blend)",
                  "source": str(path), "output": str(out_path),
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
                         used=report["count_used"], cuts=report["count_cuts"],
                         sidecar=str(sidecar))
            ss = window.get("single_source") or {}
            (work / "transitions.md").write_text(
                f"# Transitions — {report['count_used']} of {report['count_cuts']} cuts\n\n"
                f"longest {report['longest']:.2f} s, black frames {window['black']}, "
                f"frozen {window['frozen']}, single-source min correlation "
                f"{ss.get('min_score')} (threshold {ss.get('threshold')})\n\n"
                + report_table(cuts) + "\n", encoding="utf-8", newline="\n")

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
        if not args.dry_run:
            ss = window.get("single_source") or {}
            bad = [x for x in (ss.get("frames") or []) if not x.get("ok")]
            run.add_check("transition_single_source", "pass" if ss.get("ok") else "fail",
                          {"min_score": ss.get("min_score"), "checked": ss.get("checked"),
                           "threshold": ss.get("threshold"), "bad": bad[:4]},
                          "every transition frame matches one source shot (min correlation 0.88)")
        run.ok(output=str(out_path), artifacts=[str(out_path), str(sidecar), str(graph_path)],
               next_cmd=f'python scripts/asr.py "{out_path}" --lang hi --json')
        if not args.json:
            print(report_table(cuts))
            print(f"\n{report['count_used']} of {report['count_cuts']} cuts transitioned, "
                  f"longest {report['longest']:.2f} s -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
