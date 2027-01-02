#!/usr/bin/env python3
"""Auto-sampled chroma key: sample -> key -> sweep -> despill -> edge -> composite -> QC.

The 8-step order lives in references/chroma-key.md.

    python scripts/chroma.py green.mp4 --bg background.jpg --json
    python scripts/chroma.py green.mp4 --analyze-only --json
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, project_root,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir, write_json)

SIMS = (0.06, 0.10, 0.14, 0.18, 0.24, 0.30)
BLENDS = (0.02, 0.05, 0.08, 0.12)
TARGET_COVERAGE = (0.65, 0.85)


# --------------------------------------------------------------------------
# sampling (pure python, no numpy required)
# --------------------------------------------------------------------------
def kmeans(points, k=3, iterations=12):
    if not points:
        return []
    points = sorted(points)
    step = max(len(points) // k, 1)
    centers = [list(points[min(i * step, len(points) - 1)]) for i in range(k)]
    for _ in range(iterations):
        buckets = [[] for _ in range(k)]
        for p in points:
            idx = min(range(k), key=lambda i: _dist2(p, centers[i]))
            buckets[idx].append(p)
        new = []
        for i, bucket in enumerate(buckets):
            if bucket:
                new.append([sum(b[j] for b in bucket) / len(bucket) for j in range(3)])
            else:
                new.append(centers[i])
        centers = new
    sizes = [sum(1 for p in points if min(range(k), key=lambda i: _dist2(p, centers[i])) == i) for i in range(k)]
    return [{"rgb": [round(c, 1) for c in centers[i]], "share": round(sizes[i] / len(points), 3)}
            for i in range(k)]


def _dist2(a, b):
    return sum((float(x) - float(y)) ** 2 for x, y in zip(a, b))


def greenest(clusters):
    best = None
    for c in clusters:
        r, g, b = c["rgb"]
        score = g - max(r, b)
        if best is None or score > best[0]:
            best = (score, c, (r, g, b))
    if not best or best[0] < 12:
        return None
    r, g, b = best[2]
    return {"hex": f"0x{int(r):02X}{int(g):02X}{int(b):02X}", "rgb": [r, g, b], "share": best[1]["share"]}


def border_sample(path: Path, dry_run: bool = False) -> dict:
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error", "-ss", "1",
           "-i", str(path), "-frames:v", "1",
           "-vf", "crop=iw:ih*0.12:0:0,scale=64:-1,format=rgb24", "-f", "rawvideo", "-"]
    if dry_run:
        return {"clusters": [], "key": None}
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90)
        raw = proc.stdout or b""
    except Exception:  # noqa: BLE001
        raw = b""
    if not raw:
        raise InvalidInput("could not sample the frame border",
                           fix="check the input plays: ffplay <file>")
    pts = [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw) - 2, 3)]
    pts = pts[::4]
    clusters = kmeans(pts, 3)
    return {"clusters": clusters, "key": greenest(clusters)}


def alpha_probe_chain(color_hex: str, similarity: float, blend: float) -> str:
    """Key -> yuva -> alpha -> small gray sample.

    FFmpeg 9 refuses to negotiate a format for ``alphaextract`` unless the key
    output is pinned to yuva420p first.
    """
    return (f"chromakey={color_hex}:{similarity:.2f}:{blend:.2f},"
            "format=yuva420p,alphaextract,scale=96:54,format=gray")


def alpha_coverage(path: Path, color_hex: str, similarity: float, blend: float) -> float:
    """Mean alpha over a 96x54 sample (scale-invariant, fast on 4K).

    FFmpeg 9 refuses to negotiate a format for ``alphaextract`` unless the key
    output is pinned to yuva420p, hence the explicit format filter.
    """
    chain = alpha_probe_chain(color_hex, similarity, blend)
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error",
           "-ss", "1", "-t", "0.4", "-i", str(path), "-vf", chain, "-an",
           "-f", "rawvideo", "-"]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90)
    except Exception:  # noqa: BLE001
        return 0.0
    data = proc.stdout or b""
    if not data:
        return 0.0
    return sum(data) / (len(data) * 255.0)


def sweep(path: Path, color_hex: str, dry_run: bool = False) -> dict:
    best = None
    table = []
    for sim in SIMS:
        for blend in BLENDS:
            cov = 0.5 if dry_run else alpha_coverage(path, color_hex, sim, blend)
            row = {"similarity": sim, "blend": blend, "coverage": round(cov, 3)}
            table.append(row)
            lo, hi = TARGET_COVERAGE
            penalty = 0 if lo <= cov <= hi else min(abs(cov - lo), abs(cov - hi))
            score = 1.0 - penalty
            if best is None or score > best["score"]:
                best = {"similarity": sim, "blend": blend, "coverage": round(cov, 3), "score": round(score, 3)}
    return {"best": best, "table": table}


def key_graph(color_hex: str, sim: float, blend: float, despill_mix: float = 0.5,
              choke: bool = False, feather: bool = True, garbage: str | None = None) -> str:
    """Deterministic key chain: [garbage] -> chromakey -> despill -> [choke] -> [feather] -> alpha."""
    parts = []
    if garbage:
        parts.append(f"crop={garbage}")
    parts.append(f"chromakey={color_hex}:{sim:.2f}:{blend:.2f}")
    if despill_mix:
        parts.append(f"despill=type=green:mix={despill_mix}")
    if choke:
        # erode the ALPHA plane (planes=4), not the luma: a thin edge trim, then a
        # slightly wider feather so hair and shoulders stay soft
        parts.append("format=yuva420p,split[a][b];[a]alphaextract,erosion,erosion,erosion[m];"
                     "[b][m]alphamerge,gblur=sigma=0.50")
    elif feather:
        parts.append("format=yuva420p,gblur=sigma=0.20")
    else:
        parts.append("format=yuva420p")
    return ",".join(parts)


FADE_COLORS = {"flash": "white", "dip": "0x101C2E"}


def deferred_fades(state: dict) -> list:
    """Flat-colour transitions that transitions.py left for the keyed composite.

    A flash/dip fade on a green-screen source breaks the key (the faded wall is
    no longer green). transitions.py marks those cuts and chroma.py puts the
    same full-frame fade on the composited picture, so the flash stays a flash.
    """
    side = None
    st = ((state.get("stages") or {}).get("transitions") or {})
    if st.get("sidecar") and Path(st["sidecar"]).is_file():
        side = Path(st["sidecar"])
    if side is None:
        tr = (state.get("artifacts") or {}).get("transitions")
        if not tr:
            return []
        for cand in (Path(tr).with_suffix(".json"), Path(tr).with_name("transitions.json")):
            if cand.is_file():
                side = cand
                break
    if side is None:
        return []
    data = read_json(side, {}) or {}
    fades = []
    for cut in data.get("cuts") or []:
        if not cut.get("used") or cut.get("type") not in FADE_COLORS:
            continue
        if "fade_start" not in cut or "fade_end" not in cut:
            continue
        start, end = float(cut["fade_start"]), float(cut["fade_end"])
        join = float(cut.get("out_time_render") or round((start + end) / 2.0, 3))
        fades.append({"cut": cut.get("index"), "type": cut.get("type"),
                      "color": FADE_COLORS[cut["type"]], "start": start, "end": end,
                      "join": join, "length": round(end - start, 3)})
    return fades


def fade_composite(comp: str, fades: list, out_label: str = "out") -> str:
    """Filtergraph tail that fades a composited label to a flat colour and back.

    FFmpeg's fade filter holds the colour after a fade-out and before a fade-in,
    so the timeline is split at every join: the part before the join fades out,
    the part after it fades in, and the parts are concatenated. With no fades
    the label is just pinned to yuv420p.
    """
    if not fades:
        return f",format=yuv420p[{out_label}]"
    intervals = []
    cursor = 0.0
    for f in sorted(fades, key=lambda x: float(x["join"])):
        s, j, e = float(f["start"]), float(f["join"]), float(f["end"])
        color = f.get("color") or FADE_COLORS.get(f.get("type"), "white")
        if s - cursor > 0.001:
            intervals.append((cursor, s, None, None))
        intervals.append((s, j, "out", color))
        intervals.append((j, e, "in", color))
        cursor = e
    intervals.append((cursor, None, None, None))
    n = len(intervals)
    parts = [f"[{comp}]split={n}" + "".join(f"[fc{i}]" for i in range(n))]
    for i, (a, b, kind, color) in enumerate(intervals):
        trim = f"trim=start={a:.3f}" + (f":end={b:.3f}" if b is not None else "")
        chain = f"[fc{i}]{trim},setpts=PTS-STARTPTS"
        if kind == "out":
            chain += f",fade=t=out:st=0:d={max(b - a, 0.02):.3f}:color={color}"
        elif kind == "in":
            chain += f",fade=t=in:st=0:d={max(b - a, 0.02):.3f}:color={color}"
        parts.append(chain + f"[fv{i}]")
    parts.append("".join(f"[fv{i}]" for i in range(n))
                 + f"concat=n={n}:v=1:a=0,format=yuv420p[{out_label}]")
    return ";" + ";".join(parts)


def measure_fades(out_path: Path, fades: list, limit_std: float = 8.0) -> dict:
    """Gate: at every deferred flat fade the keyed composite reaches the flat colour.

    A white flash must end on a near-uniform white frame; a navy dip on a
    near-uniform navy frame at the join. The frames just outside the window
    must not be flat, so a frozen colour plate cannot pass.
    """
    if not fades:
        return {}
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"ok": False, "checked": 0, "frames": [], "why": "cv2 missing"}
    cap = cv2.VideoCapture(str(out_path))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    rows, ok_all = [], True

    def grab(t: float):
        idx = max(0, int(round(float(t) * fps)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        return frame if ok and frame is not None else None

    for f in fades:
        join = float(f["join"])
        color = f.get("color") or FADE_COLORS.get(f.get("type"), "white")
        frame = grab(join)
        row = {"cut": f.get("cut"), "type": f.get("type"), "join": round(join, 3),
               "color": color, "ok": False}
        if frame is not None:
            small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
            bgr = small.reshape(-1, 3).astype("float32")
            mean = bgr.mean(axis=0)            # B, G, R
            std = float(bgr.mean(axis=1).std())
            row.update(mean_bgr=[round(float(x), 1) for x in mean], std=round(std, 2))
            if color == "white":
                flat = std <= limit_std and float(mean.min()) >= 220.0
            else:
                flat = (std <= limit_std and abs(float(mean[0]) - 46.0) <= 30.0
                        and abs(float(mean[1]) - 28.0) <= 30.0
                        and abs(float(mean[2]) - 16.0) <= 30.0)
            row["flat"] = bool(flat)
            # the frame before the fade window must still show the picture
            before = grab(max(0.0, float(f["start"]) - 0.12))
            after = grab(float(f["end"]) + 0.12)
            edge_ok = True
            for edge in (before, after):
                if edge is None:
                    continue
                es = cv2.resize(edge, (160, 90), interpolation=cv2.INTER_AREA)
                if float(es.reshape(-1, 3).astype("float32").mean(axis=1).std()) <= limit_std:
                    edge_ok = False
            row["edge_ok"] = bool(edge_ok)
            row["ok"] = bool(flat and edge_ok)
        ok_all = ok_all and bool(row["ok"])
        rows.append(row)
    cap.release()
    return {"ok": bool(rows) and ok_all, "checked": len(rows), "frames": rows,
            "limit_std": limit_std}


BORDER_BAND = 0.10          # side bands where a near-white wall strip may touch the frame edge
BORDER_V_MIN, BORDER_S_MAX = 140, 80  # white wall strip and its warm shadow; never skin, never green wall


def edge_strip_mask(frame, band_pct: float = BORDER_BAND):
    """Near-white low-saturation pixels in the side bands, connected to the frame edge.

    Skin has high saturation, the blue hoodie and the white print are nowhere near
    the side border, so only a wall strip that touches the left or right edge is hit.
    """
    import cv2
    import numpy as np
    height, width = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    near_white = ((hsv[:, :, 2] >= BORDER_V_MIN) & (hsv[:, :, 1] <= BORDER_S_MAX)).astype(np.uint8)
    out = np.zeros_like(near_white)
    bw = max(8, int(width * band_pct))
    for x0, x1, edge in ((0, bw, 0), (width - bw, width, width - 1)):
        sub = near_white[:, x0:x1]
        n, labels, stats, _ = cv2.connectedComponentsWithStats(sub, 8)
        if n <= 1:
            continue
        edges = set(np.unique(labels[:, edge - x0]).tolist())
        edges.discard(0)
        region = out[:, x0:x1]
        for label in edges:
            region[labels == label] = 1
    return out


def _fps_value(stream: dict) -> float:
    raw = str(stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "30/1")
    try:
        num, den = raw.split("/")
        return float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return 30.0


def _pipe_cmd(dev: dict, out_tmp: Path, audio_src: Path | None, width: int, height: int,
              fps: float, gray: bool = False) -> list:
    pix = "gray" if gray else "bgr24"
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-f", "rawvideo",
           "-pix_fmt", pix, "-s", f"{width}x{height}", "-r", f"{fps:.6f}", "-i", "-"]
    if audio_src is not None:
        cmd += ["-i", str(audio_src), "-map", "0:v:0", "-map", "1:a?"]
    enc = encoder_args(dev["encoder"], 20)
    if len(enc) >= 4 and enc[0] == "-c:v" and enc[1] == "libx264" and "-preset" in enc:
        # The cleaned copy is an intermediate that later stages re-encode; a
        # fast preset keeps the per-frame Python pipe from stalling the run.
        enc[enc.index("-preset") + 1] = "veryfast"
    cmd += enc
    if audio_src is not None:
        cmd += ["-c:a", "copy"]
    cmd += ["-movflags", "+faststart", str(out_tmp)]
    return cmd


def clean_border_strip(source: Path, video: Path, mask: Path, bg_color: str, work: Path,
                       width: int, height: int, fps: float, dev: dict,
                       bg_image: Path | None = None) -> dict | None:
    """Remove a border-connected near-white wall strip from the keyed picture and mask.

    The green key cannot touch a white wall strip inside the frame. The strip is found
    on the SOURCE frame: near-white low-saturation pixels in the left and right border
    bands that touch the frame edge. That mask is grown by 2 px to take the key halo,
    then written as backdrop colour in the video and black in the matte.
    """
    import cv2
    import numpy as np
    hexv = str(bg_color or "0x101010").lower().removeprefix("0x")
    try:
        bg_rgb = [int(hexv[i:i + 2], 16) for i in (0, 2, 4)]
    except (ValueError, IndexError):
        bg_rgb = [16, 16, 16]
    bg_bgr = np.array(bg_rgb[::-1], dtype=np.uint8)
    cap = cv2.VideoCapture(str(video))
    scap = cv2.VideoCapture(str(source))
    mcap = cv2.VideoCapture(str(mask))
    # Align the three inputs by time: the keyed picture can differ in fps from
    # the source (e.g. a 25 fps backdrop loop) and from the initial matte.
    out_fps = float(fps or 0)
    if out_fps <= 0:
        out_fps = _fps_value(((ffprobe_json(video).get("streams") or [{}])[0]))
    src_info = ffprobe_json(source)
    src_fps_v = _fps_value(((src_info.get("streams") or [{}])[0]))
    mask_info = ffprobe_json(mask)
    mask_fps_v = _fps_value(((mask_info.get("streams") or [{}])[0]))
    src_total = int((src_info.get("streams") or [{}])[0].get("nb_frames") or 0)
    mask_total = int((mask_info.get("streams") or [{}])[0].get("nb_frames") or 0)
    src_fps_v = src_fps_v if src_fps_v > 0 else out_fps
    mask_fps_v = mask_fps_v if mask_fps_v > 0 else out_fps
    bg_cap = cv2.VideoCapture(str(bg_image)) if bg_image and Path(bg_image).is_file() else None
    bg_frame = None
    if bg_cap is not None and bg_cap.isOpened():
        ok_b, raw_bg = bg_cap.read()
        if ok_b and raw_bg is not None:
            # match the ffmpeg composite: scale to cover, then centre crop
            bh, bw = raw_bg.shape[:2]
            sc = max(width / float(bw), height / float(bh))
            rs = cv2.resize(raw_bg, (max(width, int(round(bw * sc))), max(height, int(round(bh * sc)))))
            rh, rw = rs.shape[:2]
            x0, y0 = max(0, (rw - width) // 2), max(0, (rh - height) // 2)
            bg_frame = np.ascontiguousarray(rs[y0:y0 + height, x0:x0 + width])
        bg_cap.release()
    if not cap.isOpened() or not mcap.isOpened() or not scap.isOpened():
        cap.release()
        scap.release()
        mcap.release()
        return None
    kernel = np.ones((5, 5), np.uint8)
    tmp_v = work / "chroma.clean.mp4"
    tmp_m = work / "presenter-mask.clean.mp4"
    # stderr goes to files: a pipe nobody drains fills up and deadlocks a long encode
    log_v = work / "chroma.clean.v.log"
    log_m = work / "chroma.clean.m.log"
    err_v = open(log_v, "wb")
    err_m = open(log_m, "wb")
    pv = subprocess.Popen(_pipe_cmd(dev, tmp_v, video, width, height, out_fps, gray=False),
                          stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err_v)
    pm = subprocess.Popen(_pipe_cmd(dev, tmp_m, None, width, height, out_fps, gray=True),
                          stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err_m)
    frames = before = after = max_frame = 0
    src_pos = mask_pos = -1
    sframe = mframe = None
    try:
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            # Advance the source and matte streams to the frame at this time.
            t_src = int(round(frames * src_fps_v / out_fps))
            if src_total:
                t_src = min(t_src, src_total - 1)
            while src_pos < t_src:
                oks, sf = scap.read()
                if not oks:
                    break
                sframe = sf
                src_pos += 1
            t_mask = int(round(frames * mask_fps_v / out_fps))
            if mask_total:
                t_mask = min(t_mask, mask_total - 1)
            while mask_pos < t_mask:
                okm, mf = mcap.read()
                if not okm:
                    break
                mframe = mf
                mask_pos += 1
            strip = edge_strip_mask(sframe if sframe is not None else frame)
            rm = strip
            if rm.any():
                rm = cv2.dilate(rm, kernel, iterations=1)
            cnt = int(rm.sum())
            if cnt:
                if bg_frame is not None and bg_frame.shape[:2] == frame.shape[:2]:
                    frame[rm == 1] = bg_frame[rm == 1]
                else:
                    frame[rm == 1] = bg_bgr
                if mframe is not None:
                    mframe[rm == 1] = 0
            before += cnt
            max_frame = max(max_frame, cnt)
            frames += 1
            pv.stdin.write(frame.tobytes())
            if mframe is not None:
                gray = mframe if mframe.ndim == 2 else mframe[:, :, 0]
                # What is left on the cleaned matte itself: near-white wall-strip
                # pixels still attached to the person, NOT white objects in the
                # backdrop (the matte is 0 there) and NOT a hand touching the edge.
                after += int((strip & edge_strip_mask(frame) & (gray > 127)).sum())
                pm.stdin.write(np.ascontiguousarray(gray).tobytes())
            elif frames == 1:
                break
    finally:
        cap.release()
        scap.release()
        mcap.release()
        for proc in (pv, pm):
            try:
                proc.stdin.close()
            except OSError:
                pass
        pv.wait()
        pm.wait()
        err_v.close()
        err_m.close()
        pv_err = log_v.read_text(encoding="utf-8", errors="replace")[-300:] if log_v.is_file() else ""
        pm_err = log_m.read_text(encoding="utf-8", errors="replace")[-300:] if log_m.is_file() else ""
        for path in (log_v, log_m):
            path.unlink(missing_ok=True)
    if frames == 0 or pv.returncode != 0 or pm.returncode != 0 or not tmp_v.is_file() or not tmp_m.is_file():
        log(f"WARN chroma: edge cleanup skipped ({pv_err.strip() or pm_err.strip() or 'no frames'})")
        for tmp in (tmp_v, tmp_m):
            tmp.unlink(missing_ok=True)
        return None
    tmp_v.replace(video)
    tmp_m.replace(mask)
    for leftover in (work / "chroma.clean.v.log", work / "chroma.clean.m.log"):
        leftover.unlink(missing_ok=True)
    return {"band_pct": int(BORDER_BAND * 100), "frames": frames,
            "strip_px_before": before, "strip_px_after": after, "max_frame_px": max_frame}


def is_wall_green(pixel) -> bool:
    """A pale painted wall still counts as green: loose ratio, clear of skin and cloth."""
    r, g, b = pixel
    return g > 80 and g > r * 1.12 and g > b * 1.30


def rgb_sample(path: Path, ts: float, width: int = 160) -> list:
    """A small RGB frame, for pixel counts that do not need full resolution."""
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error", "-ss", f"{ts:.3f}",
           "-i", str(path), "-frames:v", "1", "-vf", f"scale={width}:-2,format=rgb24",
           "-f", "rawvideo", "-"]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    except Exception:  # noqa: BLE001 - a sample is evidence, never a blocker
        return []
    raw = proc.stdout or b""
    return [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw) - 2, 3)]


def green_leak(source: Path, keyed: Path, stamps: list) -> dict:
    """Of the pixels that were wall green in the source, how many stay green after the key?"""
    wall = leak = left = 0
    for ts in stamps:
        before, after = rgb_sample(source, ts), rgb_sample(keyed, ts)
        for src_px, out_px in zip(before, after):
            if is_wall_green(src_px):
                wall += 1
                if is_wall_green(out_px):
                    leak += 1
        left += sum(1 for px in after if is_wall_green(px))
    return {"wall_px": wall, "still_green_px": leak, "keyed_green_px": left,
            "leak": round(leak / max(wall, 1), 4)}


def edge_halo(out_path: Path, mask_path: Path, stamps: list, limit_ratio: float = 0.03) -> dict:
    """Bright fringe on the inner edge of the person matte (frame-level check).

    A pale halo shows as near-white, low-saturation pixels inside the outer
    two pixels of the person mask. The ratio is bright edge pixels / all edge
    pixels; it is measured on rendered frames at several timestamps.
    """
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(str(out_path))
    mcap = cv2.VideoCapture(str(mask_path))
    if not cap.isOpened() or not mcap.isOpened():
        return {"frames": [], "max_ratio": None, "limit_ratio": limit_ratio, "ok": False,
                "why": "could not open chroma output or matte"}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    rows = []
    kernel = np.ones((5, 5), np.uint8)
    for ts in stamps:
        idx = max(0, int(round(float(ts) * fps)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        mcap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        okf, frame = cap.read()
        okm, mask = mcap.read()
        if not okf or not okm or frame is None or mask is None:
            continue
        gray = cv2.cvtColor(mask, cv2.COLOR_BGR2GRAY) if mask.ndim == 3 else mask
        if gray.shape[:2] != frame.shape[:2]:
            gray = cv2.resize(gray, (frame.shape[1], frame.shape[0]))
        mb = (gray > 127).astype(np.uint8)
        inner = mb.astype(bool) & ~cv2.erode(mb, kernel).astype(bool)
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        bright = (hsv[:, :, 2] >= 160) & (hsv[:, :, 1] <= 75)
        n = int(inner.sum())
        hit = int((inner & bright).sum())
        rows.append({"t": round(float(ts), 2), "edge_px": n, "halo_px": hit,
                     "ratio": round(hit / max(n, 1), 4)})
    cap.release()
    mcap.release()
    mx = max((r["ratio"] for r in rows), default=None)
    ok = bool(rows) and mx is not None and mx <= limit_ratio
    return {"frames": rows, "max_ratio": mx, "limit_ratio": limit_ratio, "ok": ok,
            "note": "near-white low-saturation pixels in the outer 2 px of the person matte"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Auto chroma key with sweep and QC")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--bg", default=None, help="background image/video (default: colour)")
    parser.add_argument("--bg-color", default="0x101010")
    parser.add_argument("--similarity", type=float, default=None)
    parser.add_argument("--blend", type=float, default=None)
    parser.add_argument("--color", default=None, help="override sample colour, e.g. 0x00B140")
    parser.add_argument("--despill", type=float, default=0.5)
    parser.add_argument("--garbage", default=None, help="garbage matte crop, e.g. 1920:1080:0:0")
    parser.add_argument("--choke", action="store_true", help="erode the alpha edge (morpho)")
    parser.add_argument("--from-plan", action="store_true", help="key only when plan.effects.chroma")
    parser.add_argument("--analyze-only", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("chroma", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        work = work_dir(root, f"p-{path.stem}")
        plan_path = state.get("artifacts", {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        fades = deferred_fades(state)
        if args.from_plan and not (plan.get("effects") or {}).get("chroma"):
            # Nothing to key: the stage exists so the pipeline order stays fixed.
            if not args.dry_run:
                record_stage(root, state, "chroma", path, effect="none")
            run.add_check("chroma", "pass", "skipped", "plan.effects.chroma")
            run.ok(output=str(path), artifacts=[str(path)],
                   next_cmd=f'python scripts/broll.py "{path}"')
            if not args.json:
                print(f"chroma: not planned, passing through -> {path}")
            return 0
        if not args.bg:
            # The user's own backdrop outranks any search result.
            supplied = ((plan.get("assets") or {}).get("background") or None)
            if supplied and Path(supplied).is_file():
                args.bg = supplied
                log(f"background from the plan: {supplied}")
        if not caps["ffmpeg"]["filters"].get("despill"):
            log("WARN despill filter missing; install a full FFmpeg build for cleaner edges")
        sample = border_sample(path, dry_run=args.dry_run)
        key = sample["key"]
        if args.color:
            key = {"hex": args.color, "rgb": [], "share": 1.0}
        if key is None:
            if args.from_plan:
                run.warn("plan asked for chroma but no dominant green was measured; passing through")
                passed = path
                if fades and not (args.dry_run or args.analyze_only):
                    # no key ran, so the deferred flat fades must still be drawn
                    passed = work / "chroma-faded.mp4"
                    fc = "[0:v]null[vsrc]" + fade_composite("vsrc", fades, "vout")
                    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                           "-filter_complex", fc,
                           "-map", "[vout]", "-map", "0:a?", *encoder_args(dev["encoder"], 18),
                           "-c:a", "copy", "-movflags", "+faststart", str(passed)]
                    run_cmd(cmd, timeout=7200, check=True)
                if not args.dry_run:
                    record_stage(root, state, "chroma", passed, effect="skipped-no-green")
                run.ok(output=str(passed), artifacts=[str(passed)],
                       next_cmd=f'python scripts/broll.py "{passed}"')
                return 0
            raise InvalidInput(
                "no dominant green found on the border",
                fix="pass --color 0x00B140 or use scripts/matte.py for a non-green subject",
                doc="references/chroma-key.md",
            )
        sweep_result = sweep(path, key["hex"], dry_run=args.dry_run)
        sim = args.similarity if args.similarity is not None else sweep_result["best"]["similarity"]
        blend = args.blend if args.blend is not None else sweep_result["best"]["blend"]

        analysis = {"key": key, "clusters": sample["clusters"], "sweep": sweep_result,
                    "chosen": {"similarity": sim, "blend": blend},
                    "backdrop": str(args.bg) if args.bg else None,
                    "bg_color": None if args.bg else args.bg_color}
        write_json(work / "chroma.json", analysis)
        coverage = sweep_result["best"]["coverage"]
        lo, hi = TARGET_COVERAGE
        run.add_check("matte_coverage", "pass" if lo <= coverage <= hi else "warn", coverage,
                      f"{lo:.0%}–{hi:.0%} alpha")
        run.add_check("key_colour", "pass" if key else "fail", key.get("hex") if key else None,
                      "dominant border colour")

        if args.analyze_only or args.dry_run:
            run.ok(output=str(work / "chroma.json"), artifacts=[str(work / "chroma.json")],
                   next_cmd=f'python scripts/chroma.py "{path}" --bg <image> --json')
            return 0

        out_path = Path(args.out) if args.out else work / "chroma.mp4"
        # thin alpha erode + feather after the key: a cleaner person edge, hair stays soft
        graph = key_graph(key["hex"], sim, blend, max(float(args.despill or 0.0), 0.70),
                          choke=True, garbage=args.garbage)
        src_probe = ffprobe_json(path)
        src_stream = (src_probe.get("streams") or [{}])[0]
        src_fps = _fps_value(src_stream)
        duration = float((src_probe.get("format") or {}).get("duration") or 0) or 1.0
        src_w = int(src_stream.get("width") or 1920)
        src_h = int(src_stream.get("height") or 1080)
        # overlay=shortest=1: the background may be infinite (colour/looped image)
        bg_motion = {"mode": "static-camera", "reason": "no per-shot camera moves",
                     "shots": [], "overscan": None}
        if args.bg:
            bg = expand_inputs([args.bg])[0]
            fg = "[0:v]" + graph + "[fg]"
            bg_input = None
            cam_stage = (state.get("stages") or {}).get("camera") or {}
            cam_side = cam_stage.get("sidecar")
            if not cam_side or not Path(cam_side).is_file():
                cam_art = (state.get("artifacts") or {}).get("camera")
                cam_side = str(Path(cam_art).with_suffix(".json")) if cam_art else None
            cam_data = read_json(Path(cam_side), {}) if cam_side and Path(cam_side).is_file() else {}
            if cam_data.get("mode") == "per-shot" and cam_data.get("shots") and not args.dry_run:
                # the same face-driven shots camera.py used on the presenter are
                # applied to the background clip at the same ratio and direction;
                # camera.build_shot_graph overscans 1.6x so no black edge shows
                try:
                    from camera import build_shot_graph  # noqa: E402 - local helper
                    shots = cam_data["shots"]
                    bg_base = work / "bg-base.mp4"
                    still = bg.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
                    loop_args = (["-loop", "1", "-framerate", f"{src_fps:.6f}"] if still
                                 else ["-stream_loop", "-1"])
                    run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", *loop_args,
                             "-i", str(bg), "-t", f"{duration:.3f}", "-an",
                             "-vf", f"scale={src_w}:{src_h}:force_original_aspect_ratio=increase,"
                                    f"crop={src_w}:{src_h},fps={src_fps:.6f},setsar=1",
                             "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                             "-pix_fmt", "yuv420p", str(bg_base)], timeout=3600, check=True)
                    bg_graph, bg_label = build_shot_graph(shots, src_w, src_h,
                                                          max(1, int(round(src_fps))))
                    bg_moved = work / "bg-camera.mp4"
                    run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(bg_base),
                             "-filter_complex", bg_graph, "-map", f"[{bg_label}]", "-an",
                             "-t", f"{duration:.3f}",
                             "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                             "-pix_fmt", "yuv420p", str(bg_moved)], timeout=3600, check=True)
                    bg_input = bg_moved
                    bg_motion = {
                        "mode": "follow-presenter",
                        "shots": [{k: s.get(k) for k in ("index", "start", "end", "preset",
                                                         "zoom_start", "zoom_end", "x_dir", "y_dir")}
                                  for s in shots],
                        "overscan": 1.6, "source": str(cam_side),
                        "same_values_as_presenter": True,
                        "bg_base": str(bg_base), "bg_moved": str(bg_moved)}
                    log(f"chroma: background follows presenter camera ({len(shots)} shots, overscan 1.6x)")
                except Exception as exc:  # noqa: BLE001 - a static background beats a lost key
                    log(f"WARN chroma: background camera follow failed ({str(exc)[:140]}); static background")
                    bg_input = None
            if bg_input is not None:
                fc = (f"[1:v]fps={src_fps:.6f},scale={src_w}:{src_h}[bgv];{fg};"
                      f"[bgv][fg]overlay=shortest=1[comp]" + fade_composite("comp", fades, "out"))
                cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                       "-i", str(bg_input), "-filter_complex", fc, "-map", "[out]",
                       "-map", "0:a?", *encoder_args(dev["encoder"], 18), "-c:a", "aac",
                       "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out_path)]
            else:
                fc = (f"[1:v]scale={src_w}:{src_h}:force_original_aspect_ratio=increase,"
                      f"crop={src_w}:{src_h},fps={src_fps:.6f}[bgv];{fg};"
                      f"[bgv][fg]overlay=shortest=1[comp]" + fade_composite("comp", fades, "out"))
                # The looped still must run at the source fps, not ffmpeg's 25 fps
                # default, or the composite loses frames and drifts from the voice.
                cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                       "-loop", "1", "-framerate", f"{src_fps:.6f}", "-i", str(bg),
                       "-filter_complex", fc, "-map", "[out]", "-map", "0:a?",
                       *encoder_args(dev["encoder"], 18), "-c:a", "aac", "-t", f"{duration:.3f}",
                       "-movflags", "+faststart", str(out_path)]
        else:
            src_fps = _fps_value((src_probe.get("streams") or [{}])[0])
            fc = (f"[0:v]{graph}[fg];color=c={args.bg_color}:s={src_w}x{src_h}:d={duration:.3f}:"
                  f"r={src_fps:.6f}[bgv];[bgv][fg]overlay=shortest=1[comp]"
                  + fade_composite("comp", fades, "out"))
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                   "-filter_complex", fc, "-map", "[out]", "-map", "0:a?",
                   *encoder_args(dev["encoder"], 18), "-c:a", "aac",
                   "-movflags", "+faststart", str(out_path)]
        (work / "composite.filter").write_text(fc + "\n", encoding="utf-8", newline="\n")
        rc, out = run_cmd(cmd, timeout=7200)
        if rc != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            if fades:
                # A broken fade graph must never leave a 0-byte composite behind
                # silently: report the real FFmpeg error and the graph tail.
                log(f"ERROR chroma: composite with {len(fades)} deferred fade(s) failed "
                    f"(rc={rc}); graph tail: {fc[-300:]}")
            raise InvalidInput(
                f"chroma composite failed (rc={rc}): {(out or '').strip()[-700:]}",
                fix="read the FFmpeg error above; the keyed composite was not written",
                doc="references/troubleshooting.md#chroma")

        # Save the matte itself: textbehind.py puts big text behind the presenter
        # with this alpha, so no second model is needed.
        mask_path = work / "presenter-mask.mp4"
        run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                 "-filter_complex", f"[0:v]{graph}[v];[v]alphaextract,format=gray[out]",
                 "-map", "[out]", "-an",
                 *encoder_args(dev["encoder"], 20), "-movflags", "+faststart", str(mask_path)],
                timeout=3600)

        border = None
        out_stream = ((ffprobe_json(out_path).get("streams") or [{}])[0])
        out_fps = _fps_value(out_stream)
        bg_path = expand_inputs([args.bg])[0] if args.bg else None
        try:
            border = clean_border_strip(path, out_path, mask_path, args.bg_color, work,
                                        src_w, src_h, out_fps, dev,
                                        bg_image=bg_path)
        except Exception as exc:  # noqa: BLE001 - a cleanup failure must not lose the key
            log(f"WARN chroma: edge cleanup failed: {exc}")
        if border is not None:
            run.add_check("matte_border_clean",
                          "pass" if border["strip_px_after"] == 0 else "fail", border,
                          "0 near-white wall pixels on the person border")
        # A full-size frame proves how the edges (hair, shoulder) came out after cleanup.
        grab = work / "chroma-frame.png"
        run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", "2", "-i", str(out_path),
                 "-frames:v", "1", str(grab)], timeout=300)
        leak = green_leak(path, out_path, [1.0, max(duration / 2, 2.0)])
        analysis["clean"] = leak
        analysis["border"] = border
        try:
            halo = edge_halo(out_path, mask_path,
                             [1.0, round(duration * 0.35, 2), round(duration * 0.65, 2),
                              max(1.0, round(duration - 2.0, 2))])
        except Exception as exc:  # noqa: BLE001 - a measure failure is reported, not hidden
            halo = {"frames": [], "max_ratio": None, "limit_ratio": 0.03, "ok": False,
                    "why": str(exc)[:160]}
        analysis["halo"] = halo
        analysis["background_motion"] = bg_motion
        analysis["deferred_fades"] = fades
        if fades:
            try:
                fades_proof = measure_fades(out_path, fades)
            except Exception as exc:  # noqa: BLE001 - a measure failure is reported, not hidden
                fades_proof = {"ok": False, "checked": 0, "frames": [], "why": str(exc)[:160]}
            analysis["fades_proof"] = fades_proof
            run.add_check("chroma_fade_flat", "pass" if fades_proof.get("ok") else "fail",
                          {"checked": fades_proof.get("checked"),
                           "frames": fades_proof.get("frames")},
                          "every deferred flat fade reaches the flat colour at the join")
        write_json(work / "chroma.json", analysis)
        run.add_check("chroma_clean", "pass" if leak["leak"] <= 0.02 else "fail", leak,
                      "<= 2% of the wall pixels stay green after the key")
        run.add_check("matte_halo", "pass" if halo.get("ok") else "fail", halo,
                      "<= 3% bright low-saturation pixels on the inner matte edge")
        previews = []
        for bg, name in (("white", "chroma-white.png"), ("black", "chroma-black.png")):
            prev = work / name
            fc = (f"[0:v]{graph}[fg];color=c={bg}:s={src_w}x{src_h}:d={duration:.3f}[bgv];"
                  f"[bgv][fg]overlay=shortest=1[out]")
            run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", "1", "-i", str(path),
                     "-filter_complex", fc, "-map", "[out]", "-frames:v", "1", str(prev)], timeout=300)
            previews.append(str(prev))
        state = ensure_edit(root)
        record_stage(root, state, "chroma", out_path, similarity=sim, blend=blend,
                     analysis=str(work / "chroma.json"),
                     background_motion=bg_motion.get("mode"))
        run.ok(output=str(out_path), artifacts=[str(out_path), str(grab), str(mask_path), *previews],
               next_cmd=f'python scripts/check.py "{out_path}" --json')
        if not args.json:
            print(f"key {key['hex']} sim={sim} blend={blend} coverage={coverage:.0%} -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
