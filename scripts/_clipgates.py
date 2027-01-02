#!/usr/bin/env python3
"""Clipping gates: evidence checks on rendered short clips.

Every gate measures the real output file or the real transcript/plan. A check
that cannot run is a warning or a failure, never a silent pass; a feature the
user turned off on purpose (captions none, bleep off, music off, grade none) is
reported as off_by_request.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from _paths import ffmpeg_bin, ffprobe_json

GATE_IDS = ("clip_count", "duration_range", "sentence_boundaries", "no_overlap",
            "hook_present", "face_in_frame", "captions_in_sync", "sensitive_words",
            "audio_levels", "playable")
TARGETS = {
    "clip_count": "rendered clips match the requested count",
    "duration_range": "every clip inside the requested length range",
    "sentence_boundaries": "every clip starts and ends on a sentence boundary of the transcript",
    "no_overlap": "no two clips share source time",
    "hook_present": "hook title text is in the clip and burned into the first seconds",
    "face_in_frame": "the presenter face stays fully inside the reframed frame",
    "captions_in_sync": "caption cues match clip word timings and word count",
    "sensitive_words": "no list word audible or visible in the clip",
    "audio_levels": "loudness within +-2 LU of target, true peak <= -1 dBTP, no clipped samples or cut click",
    "playable": "output probes as H.264 + AAC, correct size/fps, duration matches the plan",
}
_SEVERITY = {"pass": 0, "warn": 1, "fail": 2}


def _worst(statuses) -> str:
    out = "pass"
    for s in statuses:
        if _SEVERITY.get(s, 0) > _SEVERITY[out]:
            out = s
    return out


def _aspect_value(aspect: str) -> float:
    try:
        a, b = str(aspect).split(":")
        return float(a) / float(b)
    except Exception:  # noqa: BLE001 - bad aspect string is caught by the plan gate
        return 0.0


def _decode_pcm(path: Path, sr: int = 48000, ch: int = 2):
    """Whole-file float decode of the delivered channels (no downmix).

    A stereo-to-mono -ac 1 downmix adds +3 dB on correlated channels and showed
    40 false 'clipped' samples on a clip whose real stereo peak was 0.80.
    """
    try:
        import numpy as np
    except ImportError:
        return None, sr
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path),
                           "-vn", "-f", "f32le", "-ac", str(ch), "-ar", str(sr), "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1800)
    if proc.returncode != 0 or not proc.stdout:
        return None, sr
    return np.frombuffer(proc.stdout, dtype="<f4").astype("float32").reshape(-1, ch), sr


def _true_peak_db(path: Path) -> float | None:
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-i", str(path),
                           "-af", "ebur128=peak=true", "-f", "null", "-"],
                          capture_output=True, text=True, errors="replace", timeout=1800)
    tail = (proc.stderr or "").rsplit("Summary", 1)[-1]
    m = re.search(r"Peak:\s*(-?[\d.]+)\s*dBFS", tail)
    return float(m.group(1)) if m else None


def _frame_raw(path: Path, t: float, w: int, h: int):
    """One frame at time t as an (h, w, 3) uint8 BGR array (via rawvideo pipe)."""
    try:
        import numpy as np
    except ImportError:
        return None
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error",
                           "-ss", f"{max(float(t), 0.0):.3f}", "-i", str(path), "-frames:v", "1",
                           "-vf", f"scale={w}:{h}:flags=bilinear,format=bgr24",
                           "-f", "rawvideo", "-"], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=300)
    if proc.returncode != 0 or len(proc.stdout) < w * h * 3:
        return None
    return np.frombuffer(proc.stdout[: w * h * 3], dtype=np.uint8).reshape(h, w, 3)


def _detect_face_bgr(cv2, cascade, bgr) -> dict | None:
    if bgr is None or not hasattr(bgr, "shape"):
        return None
    h0, w0 = bgr.shape[:2]
    small = cv2.resize(bgr, (360, max(1, int(360 * h0 / max(w0, 1)))))
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    found = cascade.detectMultiScale(gray, 1.15, 5, minSize=(30, 30))
    if len(found) == 0:
        return None
    x, y, w, h = max(found, key=lambda r: r[2] * r[3])
    sw, sh = small.shape[1], small.shape[0]
    return {"x0": x / sw, "y0": y / sh, "x1": (x + w) / sw, "y1": (y + h) / sh,
            "cx": (x + w / 2) / sw, "cy": (y + h / 2) / sh, "size": w / sw}


def _parse_srt(path: Path) -> list:
    """[(start, end, text)] from an SRT file, tolerant of CRLF and blank tails."""
    if not path or not Path(path).is_file():
        return []
    text = Path(path).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    cues = []
    ts = r"(\d+):(\d+):(\d+)[,.](\d+)"
    for block in re.split(r"\n\s*\n", text.strip()):
        m = re.search(rf"{ts}\s*-->\s*{ts}", block)
        if not m:
            continue
        sh, sm, ss, sms, eh, em, es, ems = m.groups()
        a = int(sh) * 3600 + int(sm) * 60 + int(ss) + int(sms) / 1000.0
        b = int(eh) * 3600 + int(em) * 60 + int(es) + int(ems) / 1000.0
        body = " ".join(line.strip() for line in block[m.end():].strip().split("\n")
                        if line.strip() and not line.strip().isdigit())
        if body:
            cues.append((round(a, 3), round(b, 3), body))
    return cues


# --------------------------------------------------------------------------
# individual clip gates
# --------------------------------------------------------------------------
def sentence_boundary_check(words: list, units: list, start: float, end: float) -> dict:
    """The clip cuts no word and its first/last word sit at sentence-unit edges."""
    unit_pos = {}
    for ui, u in enumerate(units):
        for k, w in enumerate(u["words"]):
            unit_pos[id(w)] = (ui, k, len(u["words"]))
    cut = [w["w"] for w in words
           if (float(w["s"]) < start - 0.02 and float(w["e"]) > start + 0.02)
           or (float(w["s"]) < end - 0.02 and float(w["e"]) > end + 0.02)]
    inside = [w for w in words if start - 0.02 <= float(w["s"]) and float(w["e"]) <= end + 0.02]
    if not inside:
        return {"ok": False, "value": {"reason": "no transcript words inside the clip window",
                                       "cut_words": cut}}
    first, last = inside[0], inside[-1]
    pu, pk, pn = unit_pos.get(id(first), (-1, 0, 1))
    lu, lk, ln = unit_pos.get(id(last), (-1, 0, 1))
    start_ok = pk == 0
    end_ok = lk == ln - 1
    return {"ok": bool(start_ok and end_ok and not cut),
            "value": {"start_on_sentence": start_ok, "end_on_sentence": end_ok,
                      "first_word": first["w"], "last_word": last["w"],
                      "first_word_unit_pos": pk, "last_word_unit_pos": lk,
                      "last_word_unit_len": ln, "cut_words": cut[:5],
                      "words_inside": len(inside),
                      "speech_s": round(float(last["e"]) - float(first["s"]), 3)}}


def hook_burned_check(mp4: Path, meta: dict, fps: float) -> dict:
    """Hook text in meta + ASS dialogue + a real pixel change in the top band."""
    hook = (meta.get("hook") or {})
    issues = []
    if not hook.get("enabled"):
        return {"ok": False, "value": {"reason": "hook title not enabled for this clip"}}
    h_start, h_end = float(hook.get("start", 9)), float(hook.get("end", 0))
    if not (0.0 <= h_start <= 1.0):
        issues.append(f"hook starts at {h_start:.2f}s (must be <= 1.0s)")
    if h_end - h_start < 1.2:
        issues.append(f"hook shows only {h_end - h_start:.2f}s (must be >= 1.2s)")
    if h_end > 4.0:
        issues.append(f"hook ends at {h_end:.2f}s (must end by 4.0s)")
    if not str(hook.get("text") or "").strip():
        issues.append("hook title text is empty")
    ass = Path(hook.get("ass") or "")
    ass_ok = ass.is_file() and "Dialogue:" in ass.read_text(encoding="utf-8", errors="replace")
    if not ass_ok:
        issues.append("hook ASS file missing or empty")
    dur = float(meta.get("duration") or 0)
    t_in = min(max(h_start + (h_end - h_start) * 0.45, 0.1), max(dur - 0.1, 0.1))
    t_out = min(h_end + 0.45, dur - 0.05)
    diff, band = None, None
    if t_out > h_end + 0.08:
        try:
            import numpy as np
            w, h = 216, 384 if int(meta.get("platform", {}).get("height", 0)) >= int(
                meta.get("platform", {}).get("width", 1)) else 216
            if int(meta.get("platform", {}).get("height", 0)) >= int(meta.get("platform", {}).get("width", 1)):
                w, h = 216, 384
            else:
                w, h = 384, 216
            a = _frame_raw(mp4, t_in, w, h)
            b = _frame_raw(mp4, t_out, w, h)
            if a is not None and b is not None:
                top = max(int(h * 0.45), 1)
                band = round(float(np.abs(a[:top].astype("float32") - b[:top].astype("float32")).mean()), 3)
                diff = band
                if diff < 1.2:
                    issues.append(f"top band changed only {diff} (hook text not visible)")
        except Exception as exc:  # noqa: BLE001 - report, never hide
            issues.append(f"hook pixel check failed: {str(exc)[:80]}")
    return {"ok": not issues, "value": {"start": h_start, "end": h_end, "text": hook.get("text"),
                                        "ass_ok": ass_ok, "top_band_diff": diff,
                                        "frames": [t_in, t_out], "issues": issues}}


def _crop_at(path: list, t: float) -> tuple:
    """Crop x,y the ffmpeg expression uses at time t (linear between keyframes)."""
    if not path:
        return 0.0, 0.0
    if t <= path[0][0]:
        return float(path[0][1]), float(path[0][2])
    for a, b in zip(path, path[1:]):
        if t <= b[0]:
            span = max(float(b[0]) - float(a[0]), 1e-3)
            f = (float(t) - float(a[0])) / span
            return (float(a[1]) + (float(b[1]) - float(a[1])) * f,
                    float(a[2]) + (float(b[2]) - float(a[2])) * f)
    return float(path[-1][1]), float(path[-1][2])


FACE_MAX_FRAC = 0.44   # a face box is measured at most at 88% of the frame, round its centre


def face_geometry_check(camera: dict) -> dict:
    """Pure geometry: every tracked face box lies inside the planned crop rectangle.

    A face that is wider (or taller) than 88% of the frame cannot fit fully in it:
    such a box is measured at 88% round its centre, so the check asks that the
    face centre stays near the middle of the frame. A normal-size box must lie
    fully inside the crop (2% of the frame side as measurement slack, at least
    2 px: a face box is an estimate from a Haar detection, not a pixel-exact edge).
    """
    crop = (camera or {}).get("crop") or {}
    boxes = (camera or {}).get("face_boxes") or []
    cw, chh = float(crop.get("w") or 0), float(crop.get("h") or 0)
    path = crop.get("path") or []
    if not (cw and chh and path and boxes):
        return {"available": False, "ok": None, "boxes": 0, "outside": []}
    outside, shrunk = [], 0
    tol_x, tol_y = max(2.0, 0.02 * cw), max(2.0, 0.02 * chh)
    for t, x0, y0, x1, y1 in boxes:
        x, y = _crop_at(path, float(t))
        cx, cy = (float(x0) + float(x1)) / 2.0, (float(y0) + float(y1)) / 2.0
        hw, hh = (float(x1) - float(x0)) / 2.0, (float(y1) - float(y0)) / 2.0
        ehw, ehh = min(hw, FACE_MAX_FRAC * cw), min(hh, FACE_MAX_FRAC * chh)
        if ehw < hw - 0.01 or ehh < hh - 0.01:
            shrunk += 1
        if not (cx - ehw >= x - tol_x and cx + ehw <= x + cw + tol_x
                and cy - ehh >= y - tol_y and cy + ehh <= y + chh + tol_y):
            outside.append({"t": round(float(t), 2),
                            "face_box": [round(x0), round(y0), round(x1), round(y1)],
                            "crop": [round(x), round(y), round(x + cw), round(y + chh)]})
    return {"available": True, "ok": not outside, "boxes": len(boxes), "outside": outside[:8],
            "crop_size": [int(cw), int(chh)], "shrunk": shrunk}


def face_in_frame_gate(mp4: Path, src: Path, meta: dict, fps: float, samples: int = 14) -> dict:
    """The face stays inside the reframed picture: planned crop geometry + real frames."""
    plat = meta.get("platform") or {}
    src_info = meta.get("source") or {}
    src_ratio = float(src_info.get("width") or 0) / max(float(src_info.get("height") or 1), 1.0)
    out_ratio = float(plat.get("width") or 0) / max(float(plat.get("height") or 1), 1.0)
    if abs(src_ratio - out_ratio) < 0.02:
        return {"ok": True, "value": {"reframe": False,
                                      "note": "output aspect equals source aspect: no crop"}}
    geo = face_geometry_check(meta.get("camera") or {})
    try:
        import cv2
    except Exception:  # noqa: BLE001 - missing OpenCV is a warning, not a pass
        if geo["available"]:
            return {"ok": geo["ok"], "value": {"reframe": True, "geometry": geo,
                                             "note": "OpenCV unavailable: geometry check only"}}
        return {"ok": None, "value": {"reason": "OpenCV unavailable; face-in-frame not measured"}}
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    start, end = float(meta["start"]), float(meta["end"])
    dur = max(end - start, 0.1)
    src_cap = cv2.VideoCapture(str(src))
    out_cap = cv2.VideoCapture(str(mp4))
    src_faces, inside, missing, edge, times = 0, 0, 0, [], []
    try:
        for k in range(samples):
            t = start + (k + 0.5) * dur / samples
            src_cap.set(cv2.CAP_PROP_POS_FRAMES, max(int(round(t * fps)), 0))
            ok, frame = src_cap.read()
            f_src = _detect_face_bgr(cv2, cascade, frame if ok else None)
            if not f_src:
                continue
            src_faces += 1
            out_cap.set(cv2.CAP_PROP_POS_FRAMES, max(int(round((t - start) * fps)), 0))
            ok2, frame2 = out_cap.read()
            f_out = _detect_face_bgr(cv2, cascade, frame2 if ok2 else None)
            times.append(round(t - start, 2))
            if not f_out:
                missing += 1
                continue
            inside_ok = (f_out["x0"] > 0.01 and f_out["x1"] < 0.99
                         and f_out["y0"] > 0.01 and f_out["y1"] < 0.99)
            if inside_ok:
                inside += 1
            else:
                edge.append(round(t - start, 2))
    finally:
        src_cap.release()
        out_cap.release()
    if src_faces == 0:
        if geo["available"] and geo["boxes"]:
            return {"ok": geo["ok"], "value": {"reframe": True, "geometry": geo,
                                             "note": "no source face in the pixel samples; geometry check used"}}
        return {"ok": None, "value": {"reason": "no face detected in source samples; "
                                                "camera uses the planned keyframes",
                                      "samples": samples}}
    if geo["available"]:
        # Geometry is exact (the same numbers ffmpeg uses). A Haar miss on the
        # render (eyes closed, head tilt) is reported, not failed, when the face
        # box is proven inside the crop; a face that touches the frame edge or a
        # face box outside the crop still fails.
        ok = bool(geo["ok"]) and not edge
        return {"ok": ok, "value": {"reframe": True, "geometry": geo, "source_faces": src_faces,
                                    "inside": inside, "detector_misses": missing,
                                    "edge_times": edge[:8], "samples": samples}}
    ok = inside == src_faces and not edge and missing == 0
    return {"ok": ok, "value": {"reframe": True, "source_faces": src_faces,
                                "inside": inside, "missing": missing, "edge_times": edge[:8],
                                "samples": samples}}


def captions_sync_gate(mp4: Path, meta: dict, clip_words: list) -> dict:
    """SRT cues cover the clip words in time and count, ASS exists, off by request noted."""
    cap = meta.get("captions") or {}
    if not cap.get("enabled"):
        return {"ok": True, "value": {"off_by_request": True, "reason": "captions disabled by request"}}
    srt = Path(cap.get("srt") or "")
    ass = Path(cap.get("ass") or "")
    issues = []
    cues = _parse_srt(srt)
    if not cues:
        issues.append("captions SRT missing or has no cues")
    dur = float(meta.get("duration") or 0)
    if cues:
        for a, b, _txt in cues:
            if a < -0.02 or b > dur + 0.1 or b <= a:
                issues.append(f"cue time outside clip: {a}-{b} (clip {dur:.2f}s)")
                break
        first_word_s = min((float(w["s"]) for w in clip_words), default=0.0)
        last_word_e = max((float(w["e"]) for w in clip_words), default=dur)
        if abs(cues[0][0] - first_word_s) > 0.45:
            issues.append(f"first cue starts {cues[0][0]:.2f}s, first word {first_word_s:.2f}s")
        if abs(cues[-1][1] - last_word_e) > 0.65:
            issues.append(f"last cue ends {cues[-1][1]:.2f}s, last word {last_word_e:.2f}s")
        cue_words = sum(len(c[2].split()) for c in cues)
        if clip_words and cue_words < max(1, int(0.8 * len(clip_words))):
            issues.append(f"captions cover {cue_words} of {len(clip_words)} words")
    if not (ass.is_file() and "Dialogue:" in ass.read_text(encoding="utf-8", errors="replace")):
        issues.append("caption ASS file missing or empty")
    return {"ok": not issues, "value": {"cues": len(cues), "clip_words": len(clip_words),
                                        "ass_ok": ass.is_file(), "issues": issues[:6]}}


def sensitive_words_gate(mp4: Path, meta: dict, src_audio: Path | None, srt: Path | None,
                         ass: Path | None) -> dict:
    """Bleep hits verified in the real audio and masked in the caption files."""
    bl = meta.get("bleep") or {}
    if not bl.get("enabled"):
        return {"ok": True, "value": {"off_by_request": True, "reason": "bleep safe mode off by request"}}
    hits = bl.get("hits") or []
    if not hits:
        return {"ok": True, "value": {"hits": 0, "wordlist_words": bl.get("wordlist_words"),
                                      "note": "no list word found in the clip transcript"}}
    if not bl.get("wordlist_words"):
        return {"ok": False, "value": {"hits": len(hits), "reason": "word list is empty"}}
    issues = []
    measures = []
    if src_audio and Path(src_audio).is_file():
        try:
            from bleep import measure_bleep
            measures = measure_bleep(mp4, src_audio, hits)
            for m in measures:
                if not m.get("ok"):
                    issues.append(f"'{m.get('word')}' audible={not m.get('original_gone')} "
                                  f"beep={m.get('beep_present')}")
        except Exception as exc:  # noqa: BLE001 - report, never hide
            issues.append(f"bleep audio measure failed: {str(exc)[:90]}")
    else:
        issues.append("clip source audio missing for bleep measure")
    try:
        from _bleep import load_words, wordlist_path
        from bleep import caption_audit
        root = Path(bl.get("root") or ".")
        wl = load_words(wordlist_path(root)) if (root / "edit").is_dir() else bl.get("wordlist") or {}
        files = [Path(p) for p in (srt, ass) if p and Path(p).is_file()]
        audit = caption_audit(files, wl, hits) if wl and files else {"offenders": [], "masked": []}
        if audit.get("offenders"):
            issues.append(f"unmasked list word in captions: {audit['offenders'][:3]}")
        masked = set(audit.get("masked_seen") or [])
        if files and len(masked) < len({h.get("word") for h in hits}):
            # a hit word may be split across caption lines; report only when the
            # masked form is missing from the cue text altogether
            text = "\n".join(Path(p).read_text(encoding="utf-8", errors="replace") for p in files)
            missing = [h.get("word") for h in hits
                       if h.get("word") not in masked and str(h.get("word")) in text.lower()]
            if missing:
                issues.append(f"caption still shows list word: {missing[:4]}")
    except Exception as exc:  # noqa: BLE001 - report, never hide
        issues.append(f"caption audit failed: {str(exc)[:90]}")
    return {"ok": not issues, "value": {"hits": len(hits), "measures": measures,
                                        "issues": issues[:6]}}


def audio_levels_gate(mp4: Path, target: float) -> dict:
    """Loudness, true peak, clipped samples and cut-click samples on the real file."""
    issues = []
    try:
        lufs = _measure_lufs(mp4)
    except Exception as exc:  # noqa: BLE001
        lufs = None
        issues.append(f"loudness measure failed: {str(exc)[:60]}")
    tp = _true_peak_db(mp4)
    arr, sr = _decode_pcm(mp4)
    first = last = clipped = peak = None
    if arr is None or len(arr) < sr // 2:
        issues.append("audio decode failed or shorter than 0.5 s")
    else:
        import numpy as np
        a = np.abs(arr)
        peak = float(a.max())
        clipped = int((a >= 0.999).sum())
        first = float(a[0].max())
        last = float(a[-1].max())
    if lufs is None or abs(lufs - target) > 2.0:
        issues.append(f"loudness {lufs} LUFS is outside {target:.1f} +- 2 LU")
    if tp is None or tp > -1.0 + 1e-6:
        issues.append(f"true peak {tp} dBTP above -1.0 dBTP")
    if clipped:
        issues.append(f"{clipped} clipped samples")
    if first is not None and first > 0.05:
        issues.append(f"start sample {first:.3f} (cut click risk)")
    if last is not None and last > 0.05:
        issues.append(f"end sample {last:.3f} (cut click risk)")
    return {"ok": not issues, "value": {"loudness_lufs": lufs, "target_lufs": target,
                                        "true_peak_dbtp": tp, "sample_peak": round(peak, 4) if peak is not None else None,
                                        "clipped_samples": clipped, "first_sample": round(first, 4) if first is not None else None,
                                        "last_sample": round(last, 4) if last is not None else None,
                                        "issues": issues[:6]}}


def _measure_lufs(path: Path) -> float | None:
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-i", str(path),
                           "-af", "ebur128=peak=none", "-f", "null", "-"],
                          capture_output=True, text=True, errors="replace", timeout=1800)
    hits = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", proc.stderr or "")
    return float(hits[-1]) if hits else None


def playable_gate(mp4: Path, meta: dict, want_fps: float = 30.0) -> dict:
    issues = []
    if not mp4.is_file() or mp4.stat().st_size < 20_000:
        return {"ok": False, "value": {"reason": "file missing or too small", "path": str(mp4)}}
    try:
        info = ffprobe_json(mp4)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "value": {"reason": f"ffprobe failed: {str(exc)[:100]}"}}
    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    plat = meta.get("platform") or {}
    dur = float((info.get("format") or {}).get("duration") or v.get("duration") or 0)
    want_dur = float(meta.get("duration") or 0)
    fps_out = None
    try:
        num, den = (v.get("avg_frame_rate") or "0/1").split("/")
        fps_out = float(num) / max(float(den), 1.0)
    except Exception:  # noqa: BLE001
        pass
    if v.get("codec_name") != "h264":
        issues.append(f"video codec {v.get('codec_name')} is not h264")
    if a.get("codec_name") != "aac":
        issues.append(f"audio codec {a.get('codec_name')} is not aac")
    if int(v.get("width") or 0) != int(plat.get("width") or 0) or int(v.get("height") or 0) != int(plat.get("height") or 0):
        issues.append(f"size {v.get('width')}x{v.get('height')} != {plat.get('width')}x{plat.get('height')}")
    if abs(dur - want_dur) > 0.25:
        issues.append(f"duration {dur:.2f}s != planned {want_dur:.2f}s")
    if fps_out is None or abs(fps_out - want_fps) > 0.15:
        issues.append(f"fps {fps_out} != {want_fps}")
    if not a:
        issues.append("no audio stream")
    return {"ok": not issues, "value": {"video": f"{v.get('codec_name')} {v.get('width')}x{v.get('height')}",
                                        "fps": round(fps_out, 3) if fps_out else None,
                                        "audio": a.get("codec_name"), "duration_s": round(dur, 3),
                                        "bytes": mp4.stat().st_size, "issues": issues[:6]}}


# --------------------------------------------------------------------------
# full report
# --------------------------------------------------------------------------
def evaluate(payload: dict, rendered: list, words: list, answers: dict, source: dict) -> dict:
    """Run every clipping gate over the rendered clips and the ranked plan.

    rendered item: {"id", "mp4", "meta", "srt", "ass", "src_audio", "clip_words"}
    words: cleaned source words (the same list the highlight finder used).
    """
    from clipfind import sentence_units
    src_words = sorted([w for w in words if w.get("w") and w.get("s") is not None],
                       key=lambda w: float(w["s"]))
    units = sentence_units(src_words)
    requested = int(payload.get("requested") or answers.get("count") or len(rendered))
    shortfall = payload.get("shortfall")
    clips_report = []
    gate_values = {g: [] for g in GATE_IDS}
    gate_status = {g: [] for g in GATE_IDS}
    fps = 30.0

    # --- clip count
    if len(rendered) == requested:
        gate_status["clip_count"].append("pass")
        gate_values["clip_count"].append({"rendered": len(rendered), "requested": requested})
    elif shortfall:
        gate_status["clip_count"].append("warn")
        gate_values["clip_count"].append({"rendered": len(rendered), "requested": requested,
                                          "shortfall": shortfall})
    else:
        gate_status["clip_count"].append("fail")
        gate_values["clip_count"].append({"rendered": len(rendered), "requested": requested,
                                          "reason": "rendered clips do not match the request"})

    # --- no overlap (batch level)
    src_sorted = sorted(rendered, key=lambda r: float(r["meta"]["start"]))
    overlaps = []
    for a, b in zip(src_sorted, src_sorted[1:]):
        if float(a["meta"]["end"]) > float(b["meta"]["start"]) + 0.002:
            overlaps.append([a["meta"]["clip"], b["meta"]["clip"]])
    gate_status["no_overlap"].append("fail" if overlaps else "pass")
    gate_values["no_overlap"].append({"overlaps": overlaps, "clips": len(rendered)})

    lo = float(answers.get("min_len") or 20)
    hi = float(answers.get("max_len") or 60)
    for r in rendered:
        meta = r["meta"]
        cid = meta["clip"]
        mp4 = Path(r["mp4"])
        gates = {}

        dur = float(meta.get("duration") or 0)
        d_status = "pass" if (lo - 0.15 <= dur <= hi + 0.15) else ("warn" if shortfall else "fail")
        gates["duration_range"] = {"status": d_status,
                                   "value": {"duration_s": round(dur, 3), "range": [lo, hi],
                                             "shortfall": shortfall if d_status == "warn" else None}}

        sb = sentence_boundary_check(src_words, units, float(meta["start"]), float(meta["end"]))
        gates["sentence_boundaries"] = {"status": "pass" if sb["ok"] else "fail", "value": sb["value"]}

        hb = hook_burned_check(mp4, meta, fps)
        gates["hook_present"] = {"status": "pass" if hb["ok"] else "fail", "value": hb["value"]}

        fg = face_in_frame_gate(mp4, Path(source["path"]), meta, fps)
        gates["face_in_frame"] = {"status": "pass" if fg["ok"] is True else ("fail" if fg["ok"] is False else "warn"),
                                  "value": fg["value"]}

        cg = captions_sync_gate(mp4, meta, r.get("clip_words") or [])
        gates["captions_in_sync"] = {"status": "pass" if cg["ok"] else "fail", "value": cg["value"]}

        sg = sensitive_words_gate(mp4, meta, r.get("src_audio"), r.get("srt"), r.get("ass"))
        gates["sensitive_words"] = {"status": "pass" if sg["ok"] else "fail", "value": sg["value"]}

        ag = audio_levels_gate(mp4, -14.0)
        gates["audio_levels"] = {"status": "pass" if ag["ok"] else "fail", "value": ag["value"]}

        pg = playable_gate(mp4, meta, fps)
        gates["playable"] = {"status": "pass" if pg["ok"] else "fail", "value": pg["value"]}

        clips_report.append({"clip": cid, "mp4": str(mp4), "status": _worst(g["status"] for g in gates.values()),
                             "gates": gates})
        for gid in GATE_IDS:
            if gid in gates:
                gate_status[gid].append(gates[gid]["status"])
                gate_values[gid].append({"clip": cid, **gates[gid]["value"]})

    gate_list = []
    counts = {"pass": 0, "warn": 0, "fail": 0}
    for gid in GATE_IDS:
        st = _worst(gate_status[gid]) if gate_status[gid] else "fail"
        counts[st] += 1
        gate_list.append({"id": gid, "status": st, "target": TARGETS[gid],
                          "value": gate_values[gid] if len(gate_values[gid]) > 1 else (
                              gate_values[gid][0] if gate_values[gid] else {"reason": "no value measured"})})
    status = "fail" if counts["fail"] else ("warn" if counts["warn"] else "pass")
    return {"ok": counts["fail"] == 0, "status": status, "counts": counts, "total": len(GATE_IDS),
            "gates": gate_list, "clips": clips_report, "rendered": len(rendered),
            "requested": requested, "shortfall": shortfall,
            "note": "clip strength from measured transcript and audio signals, not a virality prediction"}


def format_report(report: dict) -> str:
    lines = []
    for c in report.get("clips", []):
        bad = [f"{gid}:{g['status']}" for gid, g in c["gates"].items() if g["status"] != "pass"]
        lines.append(f"clip {c['clip']:02d}  {c['status']:<4}  " + (", ".join(bad) if bad else "all gates pass"))
    for g in report.get("gates", []):
        lines.append(f"  [{g['status']:<4}] {g['id']}: {g['target']}")
    c = report.get("counts", {})
    lines.append(f"{report.get('total', 0)} gates: {c.get('pass', 0)} pass, "
                 f"{c.get('warn', 0)} warn, {c.get('fail', 0)} fail")
    return "\n".join(lines)
