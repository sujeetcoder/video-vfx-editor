"""Measure a reference video and turn the numbers into a style profile.

The profile goes into styles/profiles/<name>.json with the same keys as the
built-in profiles (so `--profile <name>` works with no code change), plus:

  styles/profiles/<name>.md        the human summary (what is measured/copied)
  styles/profiles/<name>.meta.json kind, topic, source, confidence, numbers

Only capabilities and numbers are learned. No frames, audio or text from the
reference are copied into the project.
"""
from __future__ import annotations

import json
import math
import re
import statistics
from pathlib import Path

from _contract import InvalidInput
from _paths import ffmpeg_bin, ffprobe_json, now_iso, run_cmd, sha1_file
from _profile import NAME_MAX, NAME_RE, normalize_profile_name, unique_profile_name

PROFILE_DIR = Path(__file__).resolve().parent.parent / "styles" / "profiles"
KINDS = ("documentary", "awareness", "tutorial", "reel", "other")
GRADES = ("none", "neutral", "warm", "warm-cinematic", "cool", "cool-cinematic",
          "teal-orange", "bw", "bw-beats")
TRANSITION_TYPES = ("slide", "zoom", "light-leak")
CAPTION_PRESETS = ("shorts-pop", "minimal", "bold-yellow", "accuse")
STOP_TOPIC = {"video", "final", "reel", "short", "clip", "edit", "output", "youtube", "export",
              "trimmed", "test", "ref", "reference", "mp4", "mov", "the", "and", "for",
              "with", "full", "new", "copy", "smoke"}


# --------------------------------------------------------------------------
# small helpers (pure, tested)
# --------------------------------------------------------------------------
def topic_from_name(path_or_text) -> str:
    """Measured topic guess: the words in the file name (or title), cleaned."""
    stem = Path(str(path_or_text)).stem if any(c in str(path_or_text) for c in "/\\.") else str(path_or_text)
    words = [w for w in re.findall(r"[A-Za-z\u0900-\u097F]{3,}", stem.lower()) if w not in STOP_TOPIC]
    return " ".join(dict.fromkeys(words))[:80]


def topic_tokens(text) -> set:
    return {w for w in re.findall(r"[a-z0-9\u0900-\u097F]+", str(text or "").lower())
            if len(w) >= 3 and w not in STOP_TOPIC}


def suggest_profile_name(source, kind: str = "other", topic: str | None = None) -> str:
    """A safe name suggestion from a file or link, e.g. flag-news-2026."""
    raw = str(source or "").strip().strip('"\'')
    if raw.lower().startswith(("http://", "https://")):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(raw)
        stem = (parse_qs(u.query).get("v") or [""])[0] or (Path(u.path).stem if u.path else "")
        if not stem or (len(stem) < 6 and u.netloc):
            host = (u.netloc.split(".")[-2] if "." in u.netloc else u.netloc).replace("www", "")
            stem = f"{host}-{stem}" if stem else host
        raw = stem or u.netloc or "learned"
    else:
        raw = Path(raw).stem if raw else "learned"
    words = [w for w in re.findall(r"[a-z0-9]+", raw.lower()) if w not in STOP_TOPIC]
    if not words and topic:
        words = [w for w in re.findall(r"[a-z0-9]+", str(topic).lower()) if w not in STOP_TOPIC]
    kind_clean = normalize_profile_name(kind) if kind and kind != "other" else ""
    if kind_clean and kind_clean not in words:
        words.append(kind_clean)
    base = normalize_profile_name("-".join(words))
    if len(base) < 2:
        base = normalize_profile_name((base + "-profile") if base else "learned-profile")
    base = base[:NAME_MAX].rstrip("-")
    return base if NAME_RE.match(base) else "learned-profile"


def source_block(measured: dict, learned_at: str | None = None) -> dict:
    """The learned profile's source record: input path or link, hash and learn date."""
    inp = measured.get("source_input") or measured.get("source") or measured.get("file")
    when = learned_at or measured.get("learned_at") or now_iso()
    block = {"input": str(inp) if inp is not None else None,
             "hash": measured.get("sha1"), "learned_at": when}
    if inp and str(inp).lower().startswith(("http://", "https://")):
        block["link"] = str(inp)
    elif inp is not None:
        block["path"] = str(inp)
    return block


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _r(v, n=2):
    return None if v is None else round(float(v), n)


def _median(values, default=None):
    vals = [float(v) for v in values if v is not None]
    return statistics.median(vals) if vals else default


def _pct(values, p, default=None):
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return default
    k = min(len(vals) - 1, max(0, int(round((len(vals) - 1) * p))))
    return vals[k]


# --------------------------------------------------------------------------
# camera scale match: does frame B look like a zoom of frame A?
# --------------------------------------------------------------------------
def _corr(a, b) -> float:
    import numpy as np
    a = a.astype("float32")
    b = b.astype("float32")
    a = a - a.mean()
    b = b - b.mean()
    den = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    return float((a * b).sum() / den) if den > 1e-6 else 0.0


def best_scale(before, after, s_min: float = 1.0, s_max: float = 1.32, step: float = 0.02):
    """(scale, corr_best, corr_at_1): best zoom factor of `before` that matches `after`."""
    import cv2
    h, w = before.shape[:2]
    base = _corr(before, after)
    best_s, best_c = 1.0, base
    steps = int(round((s_max - s_min) / step))
    for k in range(steps + 1):
        s = round(s_min + k * step, 3)
        if s <= 1.0001:
            continue
        big = cv2.resize(before, (max(w, int(round(w * s))), max(h, int(round(h * s)))),
                         interpolation=cv2.INTER_LINEAR)
        y0 = (big.shape[0] - h) // 2
        x0 = (big.shape[1] - w) // 2
        c = _corr(big[y0:y0 + h, x0:x0 + w], after)
        if c > best_c:
            best_s, best_c = s, c
    return best_s, best_c, base


# --------------------------------------------------------------------------
# measurement from the reference video
# --------------------------------------------------------------------------
def _probe(path: Path, dry_run: bool = False) -> dict:
    info = ffprobe_json(path, dry_run=dry_run)
    if dry_run:
        return {}
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    fmt = info.get("format") or {}
    try:
        num, den = str(video.get("avg_frame_rate", "30/1")).split("/")
        fps = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    return {"duration_s": round(float(fmt.get("duration") or video.get("duration") or 0), 3),
            "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
            "fps": round(fps, 2), "has_audio": bool(audio),
            "audio_codec": (audio[0].get("codec_name") if audio else None)}


def detect_cuts(path: Path, duration: float, dry_run: bool = False) -> list:
    """Scene-change times with ffmpeg scdet (same detector as scripts/style.py)."""
    if dry_run:
        return []
    rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info", "-i", str(path),
                       "-vf", "scdet=threshold=0.4", "-an", "-f", "null", "-"], timeout=3600)
    cuts = sorted({round(float(m), 3) for m in re.findall(r"lavd?fi\.scd\.time:\s*([\d.]+)", out)})
    return [c for c in cuts if 0.2 < c < max(0.3, duration - 0.2)]


def _grab_gray(cap, t: float, size=(160, 90)):
    import cv2
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t)) * 1000.0)
    ok, frame = cap.read()
    if not ok or frame is None:
        return None
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.resize(g, size, interpolation=cv2.INTER_AREA)


def _text_lines(gray, edges) -> list:
    """Heuristic text-like lines in one sampled frame: y centre, height, words, colour."""
    import cv2
    import numpy as np
    H, W = gray.shape[:2]
    dil = cv2.dilate(edges, np.ones((3, 7), np.uint8), iterations=1)
    cnts, _ = cv2.findContours(dil, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    blobs = []
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        if h < 5 or h > 0.15 * H:
            continue
        if w < 0.025 * W or w > 0.85 * W:
            continue
        if w < 1.6 * h or w > 12 * h:
            continue
        fill = cv2.contourArea(c) / float(max(1, w * h))
        if fill < 0.12:
            continue
        blobs.append((x, y, w, h))
    if not blobs:
        return []
    blobs.sort(key=lambda b: b[1] + b[3] / 2.0)
    lines = []
    for b in blobs:
        x, y, w, h = b
        yc = y + h / 2.0
        placed = False
        for ln in lines:
            if abs(ln["yc"] - yc) <= 0.45 * max(h, ln["h"]) and 0.5 <= h / max(1, ln["h"]) <= 2.0:
                ln["boxes"].append(b)
                hs = [bb[3] for bb in ln["boxes"]]
                ln["h"] = float(statistics.median(hs))
                ln["yc"] = float(statistics.median([bb[1] + bb[3] / 2.0 for bb in ln["boxes"]]))
                placed = True
                break
        if not placed:
            lines.append({"yc": yc, "h": float(h), "boxes": [b]})
    out = []
    for ln in lines:
        xs = [bb[0] for bb in ln["boxes"]]
        xe = [bb[0] + bb[2] for bb in ln["boxes"]]
        x0, x1 = min(xs), max(xe)
        width = x1 - x0
        if width < 0.07 * W:
            continue
        xc = (x0 + x1) / 2.0 / W
        yc = ln["yc"] / H
        # text sits in the bottom half or the middle of the frame
        if yc < 0.30:
            continue
        # words: boxes separated by a gap wider than half a letter height
        boxes = sorted(ln["boxes"], key=lambda bb: bb[0])
        words = 1
        last_end = boxes[0][0] + boxes[0][2]
        for bb in boxes[1:]:
            if bb[0] - last_end > 0.45 * ln["h"]:
                words += 1
            last_end = max(last_end, bb[0] + bb[2])
        y0 = max(0, int(ln["yc"] - ln["h"]))
        y1 = min(H, int(ln["yc"] + ln["h"]))
        patch = gray[y0:y1, int(x0):int(x1)]
        out.append({"yc": yc, "xc": xc, "h_frac": ln["h"] / H, "words": words,
                    "width_frac": width / W, "bright": float(patch.mean()) if patch.size else 0.0,
                    "colour": _text_colour(gray, ln, int(x0), int(x1))})
    return out


def _text_colour(gray, ln, x0, x1) -> str:
    """White / yellow / other, from the bright pixels of the line's box."""
    import cv2
    import numpy as np
    y0 = max(0, int(ln["yc"] - ln["h"] * 0.7))
    y1 = min(gray.shape[0], int(ln["yc"] + ln["h"] * 0.7))
    try:
        patch = gray[y0:y1, max(0, x0):max(1, x1)]
    except Exception:  # noqa: BLE001
        return "unknown"
    if patch.size == 0:
        return "unknown"
    hsv = cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR)
    hsv = cv2.cvtColor(hsv, cv2.COLOR_BGR2HSV)
    bright = patch > 0.86 * float(patch.max() if patch.max() > 0 else 1)
    if bright.sum() < 5:
        return "unknown"
    s = float(hsv[..., 1][bright].mean())
    if s >= 80:
        return "yellow"
    return "white"


def _caption_metrics(samples: list, duration: float) -> dict:
    """Caption presence, position, size, words per line, pop vs whole line (heuristic)."""
    n = len(samples)
    if not n:
        return {"present": False, "position": "unknown", "size_pct": None, "lines_median": 0,
                "words_per_line": None, "colour": "unknown", "word_by_word": None,
                "changes_per_s": None, "confidence": "unknown", "method": "no frames sampled"}
    # candidate caption rows: bucket by y centre (2% steps), centred horizontally
    counts: dict = {}
    for s in samples:
        seen = set()
        for ln in s["lines"]:
            if not (0.08 <= ln["xc"] <= 0.92):
                continue
            key = round(ln["yc"] * 50) / 50.0
            if key not in seen:
                counts[key] = counts.get(key, 0) + 1
                seen.add(key)
    if not counts:
        return {"present": False, "position": "none", "size_pct": None, "lines_median": 0,
                "words_per_line": None, "colour": "unknown", "word_by_word": None,
                "changes_per_s": 0.0, "confidence": "low", "method": "edge-text heuristic"}
    band = max(counts, key=lambda k: counts[k])
    present_frames = [s for s in samples
                      if any(abs(ln["yc"] - band) <= 0.035 and 0.08 <= ln["xc"] <= 0.92 for ln in s["lines"])]
    frac = len(present_frames) / float(n)
    if frac < 0.2:
        return {"present": False, "position": "none", "size_pct": None, "lines_median": 0,
                "words_per_line": None, "colour": "unknown", "word_by_word": None,
                "changes_per_s": 0.0, "confidence": "low",
                "method": "edge-text heuristic", "seen_fraction": round(frac, 2)}
    band_lines = [[ln for ln in s["lines"] if abs(ln["yc"] - band) <= 0.08] for s in present_frames]
    heights = [statistics.median([ln["h_frac"] for ln in group]) for group in band_lines if group]
    words = [max(ln["words"] for ln in group if abs(ln["yc"] - band) <= 0.035)
             for group in band_lines
             if any(abs(ln["yc"] - band) <= 0.035 for ln in group)]
    nlines = [len({round(ln["yc"] * 40) for ln in group}) for group in band_lines]
    colours = [ln["colour"] for group in band_lines for ln in group
               if abs(ln["yc"] - band) <= 0.035 and ln["colour"] != "unknown"]
    colour = max(set(colours), key=colours.count) if colours else "unknown"
    # changes: how often the caption band picture changes (words pop vs whole line)
    changes = 0
    prev = None
    band_key = "bottom" if band >= 0.66 else ("middle" if band >= 0.32 else "top")
    for s in samples:
        crop = s["band"].get(band_key)
        if crop is None:
            prev = None
            continue
        if prev is not None:
            d = float(abs(crop.astype("float32") - prev.astype("float32")).mean())
            if d > 9.0:
                changes += 1
        prev = crop
    cps = changes / duration if duration > 0 else 0.0
    wpl = _median(words, 2.0)
    word_by_word = bool(wpl <= 1.7 and cps >= 0.9)
    position = "bottom" if band >= 0.66 else ("middle" if band >= 0.35 else "top")
    size_pct = _clamp(_median(heights, 0.05), 0.025, 0.12)
    return {"present": True, "position": position, "band_y": round(band, 2),
            "size_pct": _r(size_pct, 3), "lines_median": int(round(_median(nlines, 1))),
            "words_per_line": _r(wpl, 1), "colour": colour,
            "word_by_word": word_by_word, "changes_per_s": _r(cps, 2),
            "seen_fraction": _r(frac, 2), "confidence": "low" if len(present_frames) < 8 else "medium",
            "method": "edge-text heuristic on sampled frames (no OCR; estimates only)"}


def measure_reference(path, dry_run: bool = False) -> dict:
    """All measurements for one reference video, with honest confidence values."""
    import cv2
    import numpy as np
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise InvalidInput(f"reference video not found: {path}",
                           fix="pass a path to a video file: python scripts/forge.py learn <video> --name <profile>")
    info = _probe(path, dry_run=dry_run)
    if dry_run:
        return {}
    duration = float(info["duration_s"])
    if duration <= 0:
        raise InvalidInput(f"cannot read the duration of {path}",
                           fix="the file may be corrupt; pick another reference video")
    raw_cuts = detect_cuts(path, duration)
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise InvalidInput(f"cannot open {path} in the video reader",
                           fix="pick a normal mp4/mov file")
    # keep a candidate only when the upper picture (not the caption band) changes
    # and shots stay at least 0.45 s apart: word-by-word captions must not count as cuts
    cand = []
    last_cand = -10.0
    for c in raw_cuts:
        if c - last_cand >= 0.45:
            cand.append(c)
            last_cand = c
    need = {}
    for c in cand:
        need[round(max(0.0, c - 0.10), 3)] = True
        need[round(c + 0.08, 3)] = True
    targets = sorted(need)
    grabbed = {}
    if targets:
        vfps = float(info.get("fps") or 30.0) or 30.0
        idx = 0
        ti = 0
        while ti < len(targets):
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            t = idx / vfps
            if t >= targets[ti] - 0.4 / vfps:
                g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                grabbed[targets[ti]] = cv2.resize(g, (160, 90), interpolation=cv2.INTER_AREA)
                ti += 1
            idx += 1
    cuts = []
    for c in cand:
        before = grabbed.get(round(max(0.0, c - 0.10), 3))
        after = grabbed.get(round(c + 0.08, 3))
        if before is None or after is None:
            continue
        rows = max(8, int(before.shape[0] * 0.65))
        diff = float(abs(before[:rows].astype("float32") - after[:rows].astype("float32")).mean())
        if diff >= 9.0:
            cuts.append(c)
    bounds = [0.0] + cuts + [duration]
    shots = [round(bounds[i + 1] - bounds[i], 2) for i in range(len(bounds) - 1) if bounds[i + 1] > bounds[i]]
    ncuts = len(cuts)
    rhythm = round(ncuts / (duration / 10.0), 2) if duration >= 4 else round(ncuts, 2)
    rhythm = _clamp(rhythm, 0.2, 6.0)
    avg_shot = round(duration / max(1, ncuts + 1), 2)
    med_shot = round(_median(shots, avg_shot), 2)
    step = max(0.25, min(0.5, duration / 160.0))
    times = []
    t = 0.0
    while t < duration - 0.03 and len(times) < 200:
        times.append(round(t, 2))
        t += step
    cascade = None
    try:
        xml = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        if xml.is_file():
            cascade = cv2.CascadeClassifier(str(xml))
    except Exception:  # noqa: BLE001 - face estimate is optional
        cascade = None
    samples = []
    for ts in times:
        cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        H0, W0 = frame.shape[:2]
        W = 320
        H = max(64, int(round(W * H0 / max(1, W0))))
        small = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        b, g, r = [float(x) for x in cv2.mean(small)[:3]]
        faces = 0
        if cascade is not None and not cascade.empty():
            found = cascade.detectMultiScale(gray, 1.15, 3, minSize=(20, 20))
            faces = len(found)
        edges = cv2.Canny(gray, 80, 180)
        lines = _text_lines(gray, edges) if duration >= 2 else []
        band = {}
        for key, (a, bnd) in {"top": (0.0, 0.32), "middle": (0.32, 0.66), "bottom": (0.66, 1.0)}.items():
            crop = gray[int(a * H):max(int(a * H) + 4, int(bnd * H)), :]
            crop = cv2.resize(crop, (32, 4), interpolation=cv2.INTER_AREA)
            band[key] = crop
        samples.append({"t": ts, "gray": cv2.resize(gray, (96, 54), interpolation=cv2.INTER_AREA),
                        "brightness": float(gray.mean()), "contrast": float(gray.std()),
                        "saturation": float(hsv[..., 1].mean()), "warmth": r - b,
                        "faces": faces, "edge_frac": float((edges > 0).mean()),
                        "lines": lines, "band": band})
    nsamp = len(samples)
    if nsamp == 0:
        raise InvalidInput(f"no frames could be read from {path}", fix="pick another reference video")

    # colour look
    sats = [s["saturation"] for s in samples]
    bright = [s["brightness"] for s in samples]
    contrasts = [s["contrast"] for s in samples]
    warmth = [s["warmth"] for s in samples]
    sat_mean = statistics.mean(sats)
    sat_sd = statistics.pstdev(sats) if len(sats) > 1 else 0.0
    low_sat = sum(1 for v in sats if v < 26) / float(nsamp)
    if sat_mean < 24:
        grade = "bw"
    elif 0.15 <= low_sat <= 0.85 and sat_sd >= 10.0 and sat_mean >= 24:
        grade = "bw-beats"
    elif statistics.mean(warmth) > 6.0:
        grade = "warm"
    elif statistics.mean(warmth) < -6.0:
        grade = "cool"
    else:
        grade = "none"
    colour = {"grade": grade, "saturation_mean": _r(sat_mean, 1), "saturation_std": _r(sat_sd, 1),
              "low_sat_fraction": _r(low_sat, 2), "contrast_std": _r(statistics.mean(contrasts), 1),
              "brightness_mean": _r(statistics.mean(bright), 1), "warmth_rb": _r(statistics.mean(warmth), 1),
              "confidence": "low" if nsamp < 8 else "medium",
              "method": "pixel stats (saturation, contrast, red-blue balance) on sampled frames"}

    # captions
    captions = _caption_metrics(samples, duration)
    if grade == "bw-beats":
        # black-and-white window around the hard cuts: how long sat stays low near cuts
        widths = []
        for c in cuts[:20]:
            near = [s["saturation"] for s in samples if abs(s["t"] - c) <= 0.8]
            low = [i for i, v in enumerate(near) if v < 24]
            if low:
                widths.append((low[-1] - low[0] + 1) * step)
        bw_beats = _clamp(_median(widths, 0.35), 0.2, 0.8)
        colour["bw_window_s"] = _r(bw_beats, 2)
    else:
        bw_beats = 0.0

    # punch-ins at cuts and slow push-ins inside shots
    punch_scales, punch_at, light_events = [], set(), 0
    cut_frames = {}
    for c in cuts[:60]:
        before = _grab_gray(cap, c - 0.12)
        after = _grab_gray(cap, c + 0.12)
        if before is None or after is None:
            continue
        s, corr, base = best_scale(before, after)
        cut_frames[round(c, 2)] = (s, corr, base)
        if s >= 1.05 and corr >= 0.55 and (corr >= base + 0.01 or s >= 1.10):
            punch_scales.append(s)
            punch_at.add(round(c, 2))
        # brightness pulse around the cut = light leak / flash
        near = [smp["brightness"] for smp in samples if abs(smp["t"] - c) <= 0.6]
        if len(near) >= 3:
            base_b = (near[0] + near[-1]) / 2.0
            if max(near) - base_b > 24:
                light_events += 1
    pcount = len(punch_scales)
    punch = {"count": pcount,
             "strength": _r(_clamp(_median(punch_scales, 1.0), 1.04, 1.3), 3) if pcount else 1.0,
             "every_s": _r(_clamp(duration / pcount, 4.0, 30.0), 1) if pcount else 30.0,
             "cuts_checked": len(cut_frames),
             "confidence": "medium" if pcount >= 2 else "low",
             "method": "zoom match between frames 0.12 s before and after each cut"}
    push_moves, push_seen = [], 0
    for i in range(len(bounds) - 1):
        a, b_ = bounds[i], bounds[i + 1]
        if b_ - a < 1.0 or i >= 40:
            continue
        first = next((s for s in samples if s["t"] >= a + 0.05), None)
        last = next((s for s in reversed(samples) if s["t"] <= b_ - 0.05), None)
        if first is None or last is None or first is last:
            continue
        push_seen += 1
        s, corr, base = best_scale(first["gray"], last["gray"])
        if s >= 1.03 and corr >= 0.5 and corr >= base + 0.008:
            push_moves.append(s)
    push_end = _r(_clamp(_median(push_moves, 1.0), 1.0, 1.3), 2) if push_moves else 1.0
    push = {"start": 1.0, "end": max(1.0, float(push_end)), "moved_shots": len(push_moves),
            "shots_checked": push_seen,
            "confidence": "medium" if len(push_moves) >= 2 else "low",
            "method": "zoom match between first and last sampled frame of each shot"}

    # transitions (soft changes): brightness flash = light-leak, else zoom/slide guess
    trans = {"type": "light-leak" if light_events >= 2 else ("zoom" if len(punch_at) >= 2 else "slide"),
             "soft_events": int(light_events), "avg_length_s": 0.5 if light_events else None,
             "confidence": "low", "method": "brightness pulse and zoom match around scene cuts"}

    # b-roll / full-frame replacement: frames without a speaker face (estimate only)
    if cascade is not None and not cascade.empty():
        noface = [s for s in samples if s["faces"] == 0]
        share = len(noface) / float(nsamp)
        runs, run = [], 0
        for s in samples:
            if s["faces"] == 0:
                run += 1
            elif run:
                runs.append(run * step)
                run = 0
        if run:
            runs.append(run * step)
        long_runs = [r for r in runs if r >= 0.75]
        broll = {"share": _r(share, 2), "typical_len_s": _r(_median(long_runs, None), 2),
                 "run_count": len(long_runs), "face_detection": True,
                 "confidence": "low",
                 "method": "fraction and run length of sampled frames with no detected face (estimate)"}
    else:
        broll = {"share": None, "typical_len_s": None, "run_count": 0, "face_detection": False,
                 "confidence": "unknown", "method": "face detector not available"}
    broll_hero = 1 if (broll.get("share") or 0) >= 0.15 and (broll.get("share") or 0) <= 0.6 else 0

    # overlay / motion-graphic moments: abrupt full-frame jumps away from scene cuts
    overlays = 0
    for i in range(1, nsamp):
        a, b_ = samples[i - 1], samples[i]
        if abs(b_["t"] - a["t"]) > 1.0:
            continue
        d = float(np.abs(b_["gray"].astype("float32") - a["gray"].astype("float32")).mean())
        if d > 34 and not any(abs(b_["t"] - c) <= 0.35 for c in cuts):
            overlays += 1

    # audio: loudness, true peak, pauses, music/sfx density estimates
    audio = _measure_audio(path, duration, info["has_audio"])

    # warnings / confidence notes
    cap.release()
    warns = []
    if ncuts < 3:
        warns.append("few cuts in the reference: cut rhythm is low confidence")
    if ncuts >= 3 and duration < 15:
        warns.append("short reference: rhythm numbers come from few shots")
    if not captions.get("present"):
        warns.append("no captions detected: profile keeps the safe default caption look (not off)")
    if captions.get("present") and captions.get("confidence") == "low":
        warns.append("captions measured on few frames: size and words per line are estimates")
    if broll.get("share") is None:
        warns.append("b-roll share unknown: face detector not available")
    if broll.get("share") is not None:
        warns.append("b-roll share is an estimate from missing faces, not true scene classification")
    if punch["count"] == 0:
        warns.append("no punch-in zoom found: punch strength stays at 1.0 (off)")
    if push_moves == 0:
        warns.append("no slow push-in found: push stays off")
    if not info["has_audio"]:
        warns.append("reference has no audio: loudness, music and sfx density unknown")
    else:
        warns.append("music bed and sfx density are estimated from loudness floor and peaks")
    warns.append("overlays counted as abrupt full-frame changes; text or logo detection not run")
    return {
        "source": str(path), "file": path.name, "sha1": sha1_file(path)[:12],
        "duration_s": round(duration, 2), "fps": info["fps"], "width": info["width"],
        "height": info["height"], "has_audio": info["has_audio"],
        "samples": nsamp, "sample_step_s": round(step, 2),
        "cuts": {"count": ncuts, "candidates": len(raw_cuts), "per_10s": rhythm, "avg_shot_s": avg_shot,
                 "median_shot_s": med_shot, "cuts_per_min": _r(ncuts / (duration / 60.0), 1),
                 "confidence": "medium" if ncuts >= 3 else "low",
                 "method": "ffmpeg scdet scene changes"},
        "punch": punch, "push": push, "colour": colour, "captions": captions,
        "transitions": trans, "broll": {**broll, "hero": broll_hero},
        "overlays": {"moments": int(overlays), "confidence": "low",
                     "method": "abrupt full-frame changes away from scene cuts"},
        "audio": audio, "bw_window_s": _r(bw_beats, 2),
        "warnings": warns,
        "confidence": {"overall": "low" if duration < 12 or nsamp < 24 else "medium"},
    }


def _measure_audio(path: Path, duration: float, has_audio: bool) -> dict:
    empty = {"integrated_lufs": None, "true_peak_dbfs": None, "lra_lu": None,
             "speech_lufs": None, "floor_lufs": None, "balance_db": None,
             "music_detected": None, "sfx_transients_per_min": None,
             "pauses": 0, "median_pause_s": None,
             "confidence": "unknown", "method": "ebur128 + silencedetect"}
    if not has_audio:
        return empty
    rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info", "-i", str(path),
                       "-af", "ebur128=peak=true", "-f", "null", "-"], timeout=3600)
    moments = [float(x) for x in re.findall(r"\bM:\s*(-?[\d.]+)", out)]
    moments = [m for m in moments if m > -100.0]
    summary = out.rsplit("Summary:", 1)[-1]
    m_i = re.search(r"I:\s+(-?[\d.]+) LUFS", summary)
    m_lra = re.search(r"LRA:\s+([\d.]+) LU", summary)
    m_tp = re.search(r"Peak:\s+(-?[\d.]+) dBFS", summary)
    lufs = float(m_i.group(1)) if m_i else None
    lra = float(m_lra.group(1)) if m_lra else None
    tp = float(m_tp.group(1)) if m_tp else None
    speech = _pct(moments, 0.85, None) if moments else None
    floor = _pct(moments, 0.10, None) if moments else None
    music = None
    if speech is not None and floor is not None:
        music = bool(floor > -44.0 and (lra is None or lra < 20.0))
    balance = _r(floor - speech, 1) if (floor is not None and speech is not None) else None
    spikes = 0
    if moments and speech is not None:
        last_t = -10.0
        for i, v in enumerate(moments):
            t = i * 0.1
            if v > speech + 4.0 and t - last_t >= 0.4:
                spikes += 1
                last_t = t
    rc, sout = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info", "-i", str(path),
                        "-af", "silencedetect=noise=-35dB:d=0.25", "-f", "null", "-"], timeout=3600)
    pauses = [float(x) for x in re.findall(r"silence_duration:\s*([\d.]+)", sout)]
    return {"integrated_lufs": _r(lufs, 1), "true_peak_dbfs": _r(tp, 1), "lra_lu": _r(lra, 1),
            "speech_lufs": _r(speech, 1), "floor_lufs": _r(floor, 1), "balance_db": balance,
            "music_detected": music,
            "sfx_transients_per_min": _r(spikes / (duration / 60.0), 1) if duration > 0 else None,
            "pauses": len(pauses), "median_pause_s": _r(_median(pauses, None), 2),
            "confidence": "low" if duration < 8 else "medium",
            "method": "ebur128 integrated/true peak and momentary loudness percentiles; silencedetect"}


# --------------------------------------------------------------------------
# measurements -> profile (same keys as the built-in profiles)
# --------------------------------------------------------------------------
def build_profile(name: str, m: dict, learned_at: str | None = None) -> dict:
    """Write every key the pipeline reads, with safe defaults when a feature is absent."""
    learned_at = learned_at or m.get("learned_at") or now_iso()
    m["learned_at"] = learned_at
    cuts = m.get("cuts") or {}
    rhythm = _clamp(float(cuts.get("per_10s") or 0.2), 0.2, 6.0)
    avg = float(cuts.get("avg_shot_s") or 4.0)
    low = _clamp(avg * 0.65, 0.6, 6.0)
    high = _clamp(avg * 1.35, low + 0.5, 12.0)
    # 10 / rhythm = the mean shot the pipeline will aim for; keep it inside [low, high]
    mean = 10.0 / rhythm
    low, high = min(low, mean), max(high, mean)
    low, high = _r(low, 2), _r(high, 2)

    push = m.get("push") or {}
    push_end = _clamp(float(push.get("end") or 1.0), 1.0, 1.3)
    if push_end < 1.02:
        push_end = 1.0

    punch = m.get("punch") or {}
    p_strength = float(punch.get("strength") or 1.0)
    if p_strength < 1.02 or not punch.get("count"):
        p_strength = 1.0
    p_every = _clamp(float(punch.get("every_s") or 30.0), 4.0, 60.0)

    colour = m.get("colour") or {}
    grade = colour.get("grade") if colour.get("grade") in GRADES else "none"

    cap = m.get("captions") or {}
    if cap.get("present"):
        wpl = _clamp(float(cap.get("words_per_line") or 2.0), 1.0, 6.0)
        wmin, wmax = max(1, int(math.floor(wpl))), max(1, int(math.ceil(wpl)))
        if wmax - wmin > 1:
            wmax = wmin + 1
        colour_name = cap.get("colour")
        size_pct = float(cap.get("size_pct") or 0.05)
        if colour_name == "yellow":
            preset = "bold-yellow"
        elif wpl <= 1.6:
            preset = "accuse" if size_pct >= 0.06 else "shorts-pop"
        elif wpl <= 2.5:
            preset = "shorts-pop"
        else:
            preset = "minimal"
    else:
        preset, wmin, wmax = "minimal", 3, 4

    trans = m.get("transitions") or {}
    tr_type = trans.get("type") if trans.get("type") in TRANSITION_TYPES else "slide"

    broll = m.get("broll") or {}
    hero = 1 if broll.get("hero") else 0

    audio = m.get("audio") or {}
    spikes = audio.get("sfx_transients_per_min")
    if spikes is None:
        sfx_db = -14.0
    elif spikes >= 8:
        sfx_db = -10.0
    elif spikes >= 3:
        sfx_db = -14.0
    else:
        sfx_db = -16.0
    music_db = -22.0 if audio.get("music_detected") else -24.0
    pause = audio.get("median_pause_s")
    min_silence = _clamp(float(pause) * 0.8, 0.3, 1.2) if pause is not None else 0.45

    bw_beats = 0.0
    if grade == "bw-beats":
        bw_beats = _clamp(float(colour.get("bw_window_s") or m.get("bw_window_s") or 0.35), 0.2, 0.8)

    profile = {
        "name": name,
        "cut_rhythm": _r(rhythm, 2),
        "shot_len": [low, high],
        "push_in": [1.0, _r(push_end, 2)],
        "punch_in": {"strength": _r(p_strength, 3), "every": _r(p_every, 1)},
        "caption_preset": preset,
        "caption_words_per_line": [wmin, wmax],
        "colour_grade": grade,
        "graphic_cards": ["lower-third", "end-card"],
        "sfx_db": sfx_db,
        "music_db": music_db,
        "hero_broll": hero,
        "bw_beats": _r(bw_beats, 2),
        "silence_before_line": 0.0,
        "transition": tr_type,
        "min_silence": _r(min_silence, 2),
        "graphic_max_s": 5.0,
        "source": source_block(m, learned_at),
    }
    return profile


def build_meta(name: str, kind: str, topic: str, m: dict, profile: dict) -> dict:
    kind = kind if kind in KINDS else "other"
    cuts = m.get("cuts") or {}
    learned_at = m.get("learned_at") or now_iso()
    return {
        "name": name, "kind": kind, "topic": (topic or "").strip()[:120],
        "learned_at": learned_at, "source": m.get("source_input") or m.get("source"),
        "source_file": m.get("file"),
        "source_sha1": m.get("sha1"), "source_block": source_block(m, learned_at),
        "duration_s": m.get("duration_s"),
        "profile_file": f"{name}.json", "summary_file": f"{name}.md",
        "confidence": m.get("confidence") or {},
        "headline": {
            "cut_rhythm": profile["cut_rhythm"], "cuts_per_min": (cuts or {}).get("cuts_per_min"),
            "median_shot_s": (cuts or {}).get("median_shot_s"),
            "colour_grade": profile["colour_grade"],
            "caption_preset": profile["caption_preset"],
            "broll_share": (m.get("broll") or {}).get("share"),
            "music_detected": (m.get("audio") or {}).get("music_detected"),
            "integrated_lufs": (m.get("audio") or {}).get("integrated_lufs"),
        },
        "measurements": m,
    }


def _yn(v):
    return "yes" if v else ("no" if v is False else "unknown")


def build_summary(name: str, profile: dict, meta: dict) -> str:
    m = meta["measurements"]
    cuts = m.get("cuts") or {}
    cap = m.get("captions") or {}
    col = m.get("colour") or {}
    au = m.get("audio") or {}
    br = m.get("broll") or {}
    punch = m.get("punch") or {}
    push = m.get("push") or {}
    tr = m.get("transitions") or {}
    ov = m.get("overlays") or {}
    L = []
    L += [f"# Learned style profile: {name}", ""]
    L += [f"Kind: **{meta['kind']}**   Topic: **{meta['topic'] or 'unknown'}**   "
          f"Source: `{meta.get('source') or m.get('file')}` ({m.get('duration_s')} s, "
          f"{m.get('width')}x{m.get('height')}, {m.get('fps')} fps, "
          f"audio: {_yn(m.get('has_audio'))})   Learned: {meta.get('learned_at')}   "
          f"Hash: `{m.get('sha1')}`", ""]
    L += ["Only numbers and capabilities are learned from the reference. No frames, audio, music or text are copied.", ""]
    L += ["## What the reference does (measured)", "",
          "| measure | value | confidence | how |", "|---|---|---|---|"]
    L.append(f"| cut rhythm | {cuts.get('count')} cuts in {m.get('duration_s')} s = "
             f"{cuts.get('cuts_per_min')} cuts/min, {cuts.get('per_10s')} per 10 s "
             f"({cuts.get('candidates', cuts.get('count'))} scene candidates, caption pops removed) | "
             f"{cuts.get('confidence')} | ffmpeg scene changes + frame check |")
    L.append(f"| shot length | average {cuts.get('avg_shot_s')} s, median {cuts.get('median_shot_s')} s | "
             f"{cuts.get('confidence')} | scene changes |")
    L.append(f"| push-in / zoom | {push.get('moved_shots')} of {push.get('shots_checked')} shots zoomed, "
             f"end scale {push.get('end')} | {push.get('confidence')} | frame match first vs last of shot |")
    L.append(f"| punch-ins | {punch.get('count')} zoom jumps of {punch.get('cuts_checked')} cuts checked, "
             f"strength {punch.get('strength')}x, about every {punch.get('every_s')} s | {punch.get('confidence')} | frame match across cuts |")
    L.append(f"| colour look | grade {col.get('grade')} (saturation {col.get('saturation_mean')}, "
             f"contrast {col.get('contrast_std')}, brightness {col.get('brightness_mean')}, "
             f"warmth R-B {col.get('warmth_rb')}) | {col.get('confidence')} | pixel stats |")
    if cap.get("present"):
        L.append(f"| captions | present, {cap.get('position')}, text height {cap.get('size_pct')} of frame, "
                 f"{cap.get('lines_median')} line(s), {cap.get('words_per_line')} words/line, colour "
                 f"{cap.get('colour')}, {'word-by-word pop' if cap.get('word_by_word') else 'whole line'}, "
                 f"{cap.get('changes_per_s')} changes/s | {cap.get('confidence')} | edge-text heuristic, no OCR |")
    else:
        L.append(f"| captions | none detected | {cap.get('confidence')} | edge-text heuristic, no OCR |")
    L.append(f"| transitions | {tr.get('type')} (guess), soft events {tr.get('soft_events')} | "
             f"{tr.get('confidence')} | brightness pulse and zoom around cuts |")
    L.append(f"| b-roll / full frame | share {br.get('share')}, typical run {br.get('typical_len_s')} s, "
             f"{br.get('run_count')} runs | {br.get('confidence')} | frames with no detected face (estimate) |")
    L.append(f"| overlays / graphics | {ov.get('moments')} abrupt full-frame moments | {ov.get('confidence')} | frame jumps away from cuts |")
    if m.get("has_audio"):
        L.append(f"| loudness | {au.get('integrated_lufs')} LUFS integrated, true peak {au.get('true_peak_dbfs')} dBFS, "
                 f"range {au.get('lra_lu')} LU | {au.get('confidence')} | ffmpeg ebur128 |")
        L.append(f"| speech vs music | speech about {au.get('speech_lufs')} LUFS, floor {au.get('floor_lufs')} LUFS, "
                 f"balance {au.get('balance_db')} dB, continuous bed: {_yn(au.get('music_detected'))} | "
                 f"{au.get('confidence')} | momentary loudness percentiles (estimate) |")
        L.append(f"| sfx / pauses | about {au.get('sfx_transients_per_min')} loud peaks per minute, "
                 f"{au.get('pauses')} pauses, median pause {au.get('median_pause_s')} s | {au.get('confidence')} | loudness peaks, silencedetect |")
    else:
        L.append("| loudness / mix | no audio in the reference: unknown | unknown | - |")
    L += ["", "## What the tool will copy from it (the profile numbers)", "",
          "| profile key | value |", "|---|---|"]
    for k in ("cut_rhythm", "shot_len", "push_in", "punch_in", "caption_preset", "caption_words_per_line",
              "colour_grade", "graphic_cards", "sfx_db", "music_db", "hero_broll", "bw_beats",
              "silence_before_line", "transition", "min_silence", "graphic_max_s"):
        L.append(f"| `{k}` | `{json.dumps(profile[k], ensure_ascii=False)}` |")
    L += ["", "Use it with no code change:", "",
          "```", f"python scripts/forge.py plan --profile {name} --json",
          f"python scripts/forge.py plan --profile auto --kind {meta['kind']} --topic \"{meta['topic']}\" --json",
          "```", ""]
    L += ["## Not copied", "- The reference's footage, frames, music, sound effects and words.",
          "- A content match: the tool copies rhythm, look and mix numbers only.", ""]
    if m.get("warnings"):
        L += ["## Low confidence / unknown (not guessed)", ""] + [f"- {w}" for w in m["warnings"]] + [""]
    return "\n".join(L)


# --------------------------------------------------------------------------
# write + validate
# --------------------------------------------------------------------------
def profiles_folder(folder=None) -> Path:
    return Path(folder) if folder else PROFILE_DIR


def write_learned_profile(root, name: str, m: dict, kind: str = "other", topic: str = "",
                          folder=None, force: bool = False) -> dict:
    """Write <name>.json + <name>.md + <name>.meta.json; validate with load_profile."""
    from _profile import load_meta, load_profile

    name = str(name or "").strip().lower()
    if not NAME_RE.match(name):
        raise InvalidInput(f"profile name '{name}' is not a simple name",
                           fix="use lowercase letters, digits and '-', 2 to 31 characters (for example my-reel)")
    if kind not in KINDS:
        raise InvalidInput(f"kind '{kind}' is not known", fix=f"choose one of {list(KINDS)}")
    folder = profiles_folder(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    meta_path = folder / f"{name}.meta.json"
    is_learned = meta_path.is_file()
    if path.is_file() and not is_learned:
        raise InvalidInput(f"profile '{name}' is a built-in profile",
                           fix="pick another name; built-in profiles are not overwritten")
    if path.is_file() and not force:
        raise InvalidInput(f"profile '{name}' already exists",
                           fix=f"pick another name, or add --force to replace the learned profile '{name}'")
    profile = build_profile(name, m)
    meta = build_meta(name, kind, topic, m, profile)
    summary = build_summary(name, profile, meta)
    for target, obj in ((path, profile), (meta_path, meta)):
        target.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + chr(10),
                          encoding='utf-8', newline=chr(10))
    (folder / f"{name}.md").write_text(summary, encoding="utf-8", newline="\n")
    data = load_profile(name, folder)          # same check the pipeline runs
    load_meta(name, folder)
    return {"name": name, "kind": kind, "topic": meta["topic"], "profile": str(path),
            "summary": str(folder / f"{name}.md"), "meta": str(meta_path),
            "profile_data": data, "confidence": m.get("confidence") or {},
            "warnings": m.get("warnings") or []}
