#!/usr/bin/env python3
"""Put the big claim text BEHIND the presenter, on the black-and-white beat.

The chroma stage already measured a clean alpha, so no new model is needed:
background -> text plate -> presenter with its alpha on top. The head and the
shoulders cut the text, which is the look; the alpha edge gets a small blur so no
green halo survives.

    python scripts/textbehind.py graded.mp4 --from-plan --json

Gate `text_behind`: a band across the silhouette must show text pixels outside the
person and none over the person, measured on the render itself.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, fonts_dir  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, filter_path,  # noqa: E402
                    project_root, read_json, record_stage, run_cmd, work_dir, write_json)

FONT = "Noto Sans Devanagari"
MAX_LINES = 3
FEATHER = 0.8        # sigma in px on the mask: 1-2 px of soft edge, no halo


def ass_time(t: float) -> str:
    t = max(0.0, float(t))
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def wrap(text: str, width: int = 26) -> list:
    """Short lines read as big text, not a paragraph."""
    words, lines, cur = text.split(), [], []
    for word in words:
        if cur and len(" ".join(cur + [word])) > width and len(lines) < MAX_LINES - 1:
            lines.append(" ".join(cur))
            cur = [word]
        else:
            cur.append(word)
    if cur:
        lines.append(" ".join(cur))
    return lines[:MAX_LINES]


def card_ass(path: Path, text: str, width: int, height: int, start: float, end: float) -> Path:
    """One big block, centred where the head will cover its middle."""
    size = max(56, int(height * 0.115))
    lines = wrap(text)
    body = r"\N".join(lines)
    header = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "YCbCr Matrix: TV.709", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        # Spacing must stay 0: a non-zero value turns off complex shaping in
        # libass and every matra then draws as a dotted circle.
        f"Style: BIG,{FONT},{size},&H00F2F2F2,&H00F2F2F2,&H00101010,&H00000000,-1,0,0,0,100,100,0,0,"
        f"1,5,3,8,60,60,{int(height * 0.17)},1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        f"Dialogue: 0,{ass_time(start)},{ass_time(end)},BIG,,0,0,0,,{{\\fad(180,180)}}{body}",
    ]
    path.write_text("\n".join(header) + "\n", encoding="utf-8", newline="\n")
    return path


STILL = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def seek_args(path: Path, ts: float) -> list:
    """A still image has no timeline: asking for a time returns nothing."""
    return [] if Path(path).suffix.lower() in STILL else ["-ss", f"{ts:.3f}"]


def rgb_frame(path: Path, ts: float, width: int = 320) -> list:
    """A small RGB frame, for the silhouette proof.

    The seek comes after the input on purpose: frame-accurate, so the mask and the
    picture are the same frame. A keyframe seek can land seconds away.
    """
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error",
           "-i", str(path), *seek_args(path, ts), "-frames:v", "1",
           "-vf", f"scale={width}:-2,format=rgb24", "-f", "rawvideo", "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    raw = proc.stdout or b""
    return [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw) - 2, 3)]


def gray_frame(path: Path, ts: float, width: int = 320) -> list:
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error",
           "-i", str(path), *seek_args(path, ts), "-frames:v", "1",
           "-vf", f"scale={width}:-2,format=gray", "-f", "rawvideo", "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    raw = proc.stdout or b""
    return list(raw)


def presenter_clear_rect(mask: Path, start: float, end: float, width: int, height: int,
                         margin_frac: float = 0.014, step: float = 0.08) -> list | None:
    """Largest clear box around the presenter silhouette over a card window.

    The union of the mask over the whole window tells where the presenter can
    be; the box is searched inside the safe area above the caption band and is
    shrunk by a margin so labels keep real clearance. No model: the chroma
    stage's mask is the source of truth.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    if not mask.is_file():
        return None
    cap = cv2.VideoCapture(str(mask))
    union = None
    t = float(start) + 0.05
    while t <= float(end) - 0.02:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
        ok, frame = cap.read()
        if ok and frame is not None:
            g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            b = (g > 200).astype(np.uint8)
            union = b if union is None else (union | b)
        t += step
    cap.release()
    if union is None:
        return None
    margin = max(10, int(round(width * margin_frac)))
    if margin > 0:
        k = 2 * margin + 1
        union = cv2.dilate(union, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    side, top, bottom = int(width * 0.06), int(height * 0.08), int(height * 0.08)
    cap_top = int(height * 0.72) - 10          # captions live below this line
    x0, y0 = side, top
    x1, y1 = width - side, min(height - bottom, cap_top)
    if x1 - x0 < 80 or y1 - y0 < 80:
        return None
    occ = union[y0:y1, x0:x1] > 0
    h, w = occ.shape
    heights = np.zeros(w, dtype=np.int32)
    best_area, best = 0, None
    for yy in range(h):
        heights = np.where(occ[yy], 0, heights + 1)
        stack = []
        for xx in range(w + 1):
            cur = int(heights[xx]) if xx < w else 0
            while stack and int(heights[stack[-1]]) >= cur:
                hh = int(heights[stack.pop()])
                left = stack[-1] + 1 if stack else 0
                ww = xx - left
                if hh * ww > best_area:
                    best_area = hh * ww
                    best = [x0 + left, y0 + yy - hh + 1, x0 + xx, y0 + yy + 1]
            stack.append(xx)
    if not best:
        return None
    if (best[2] - best[0]) < width * 0.22 or (best[3] - best[1]) < height * 0.25:
        return None
    return [int(v) for v in best]


def text_clear_proof(frames_dir: Path, mask: Path, start: float, end: float,
                     fps: int = 30, samples: int = 5, width: int = 960) -> dict:
    """Every bright label pixel of the behind card sits outside the presenter mask.

    Sampled on rendered frames across the readable hold, not one still: the
    presenter moves, and a label may only be covered late in the card window.
    Text is the near-white neutral type; coloured kickers/accents and the dark
    panel/backdrop cannot match it, so the test stays independent of the plate.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"ok": False, "reason": "cv2/numpy unavailable"}
    cap = cv2.VideoCapture(str(mask))
    dur = max(0.1, float(end) - float(start))
    times = [float(start) + dur * f for f in np.linspace(0.16, 0.84, samples)]
    text_total = inside_total = 0
    checked = 0
    per_frame = []
    for t in times:
        idx = int(round((t - float(start)) * fps)) + 1
        png = frames_dir / f"{idx:04d}.png"
        if not png.is_file():
            continue
        img = cv2.imread(str(png), cv2.IMREAD_COLOR)
        if img is None:
            continue
        h, w = img.shape[:2]
        sw = width
        sh = int(round(h * sw / max(w, 1)))
        small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
        b, g, r = small[:, :, 0].astype(np.int16), small[:, :, 1].astype(np.int16), small[:, :, 2].astype(np.int16)
        luma = (0.114 * b + 0.587 * g + 0.299 * r)
        hi = np.maximum(np.maximum(r, g), b)
        lo = np.minimum(np.minimum(r, g), b)
        is_text = (luma >= 150) & ((hi - lo) <= 46)
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
        ok, mframe = cap.read()
        if not ok or mframe is None:
            continue
        mg = cv2.cvtColor(mframe, cv2.COLOR_BGR2GRAY)
        msmall = cv2.resize(mg, (sw, sh), interpolation=cv2.INTER_AREA)
        person = msmall >= 200
        text_total += int(is_text.sum())
        inside_total += int((is_text & person).sum())
        checked += 1
        per_frame.append({"t": round(t, 2), "text_px": int(is_text.sum()),
                          "inside_px": int((is_text & person).sum())})
    cap.release()
    share = round(inside_total / max(text_total, 1), 4)
    ok = checked > 0 and text_total >= 200 and share <= 0.005
    return {"ok": ok, "frames_checked": checked, "text_px": text_total,
            "text_in_presenter_px": inside_total, "text_in_presenter_share": share,
            "frames": per_frame,
            "reason": ("all behind-card label pixels are clear of the presenter mask" if ok else
                       "behind-card text falls inside the presenter mask")}


def behind_proof(out_path: Path, card_png: Path, plain: Path, mask: Path, ts: float,
                 width: int = 480) -> dict:
    """Card visible outside the silhouette, presenter in front inside it."""
    out = rgb_frame(out_path, ts, width)
    plate = rgb_frame(card_png, 0.0, width)
    plain_px = rgb_frame(plain, ts, width)
    person = gray_frame(mask, ts, width)
    if not out or not plate or not plain_px or not person:
        return {"ok": False, "reason": "could not sample the frames"}
    cols = len(person)
    rows = len(out) // max(cols, 1)
    outside = outside_card = inside = inside_presenter = 0
    for y in range(0, rows, 2):
        for x in range(0, cols, 2):
            i = y * cols + x
            if i >= len(out) or i >= len(plate) or i >= len(plain_px) or i >= len(person):
                continue
            a, b, c = out[i], plain_px[i], plate[i]
            if person[i] >= 200:
                inside += 1
                if abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2]) <= 60:
                    inside_presenter += 1
            elif person[i] < 40:
                outside += 1
                moved = abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2]) > 45
                card_like = abs(a[0] - c[0]) + abs(a[1] - c[1]) + abs(a[2] - c[2]) <= 75
                if moved and card_like:
                    outside_card += 1
    card_share = round(outside_card / max(outside, 1), 4)
    person_share = round(inside_presenter / max(inside, 1), 4)
    ok = outside > 0 and inside > 0 and card_share >= 0.35 and person_share >= 0.65
    return {"ok": bool(ok), "outside_px": outside, "outside_card_share": card_share,
            "inside_px": inside, "inside_presenter_share": person_share,
            "reason": ("card plays behind the presenter and the presenter stays in front" if ok else
                       "the card is not clearly behind the presenter")}


def band_proof(out_path: Path, plate: Path, plain: Path, mask: Path, ts: float,
               width: int = 480) -> dict:
    """Text outside the silhouette, person inside it, and no text over the person."""
    out = rgb_frame(out_path, ts, width)
    plate_px = rgb_frame(plate, ts, width)
    plain_px = rgb_frame(plain, ts, width)
    person = gray_frame(mask, ts, width)
    if not out or not plate_px or not person:
        return {"ok": False, "reason": "could not sample the frames"}
    cols = (len(out) // max(len(person), 1)) or 1
    rows = len(person) // cols
    lo, hi = int(rows * 0.22), int(rows * 0.85)          # the band the text sits in
    visible = covered = leaked = text_px = 0
    for y in range(lo, hi):
        for x in range(0, cols):
            i = y * cols + x
            if i >= len(person) or i >= len(plate_px) or i >= len(plain_px) or i >= len(out):
                continue
            a, b, c = plate_px[i], plain_px[i], out[i]
            changed = (abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])) > 40
            if not changed:
                continue
            # only the bright core of the glyph proves anything: a dark outline
            # next to a dark hoodie cannot be told apart
            if (a[0] * 299 + a[1] * 587 + a[2] * 114) / 1000 < 140:
                continue
            text_px += 1
            drawn = (abs(c[0] - a[0]) + abs(c[1] - a[1]) + abs(c[2] - a[2])) <= 30
            # the soft edge belongs to neither side: only a clear inside or a
            # clear outside can prove where the text sits
            if person[i] >= 200:
                if drawn:
                    leaked += 1
                else:
                    covered += 1
            elif person[i] < 60 and drawn:
                visible += 1
    hidden_share = leaked / max(text_px, 1)
    ok = visible >= 60 and covered >= 30 and hidden_share <= 0.02
    return {"ok": ok, "text_px": text_px, "outside_silhouette": visible,
            "hidden_behind_person": covered, "text_over_person": leaked,
            "over_person_share": round(hidden_share, 4),
            "reason": ("text crosses the person and is cut by it" if ok else
                       "the text does not sit behind the person (check the mask and the plate)")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Big text behind the presenter")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--mask", default=None, help="person mask from chroma.py (default: work folder)")
    parser.add_argument("--bg", default=None, help="plate image (default: plan.assets.background)")
    parser.add_argument("--text", default=None)
    parser.add_argument("--start", type=float, default=None)
    parser.add_argument("--duration", type=float, default=2.6)
    parser.add_argument("--from-plan", action="store_true",
                        help="use the profile's key-claim line and the graded beat window")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("textbehind", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        work = work_dir(root, f"p-{path.stem}")
        plan_path = (state.get("artifacts") or {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        probe = ffprobe_json(path)
        duration = float((probe.get("format") or {}).get("duration") or 0) or 1.0
        stream = (probe.get("streams") or [{}])[0]
        width = int(stream.get("width") or 1920)
        height = int(stream.get("height") or 1080)

        # A content scene marked "behind" plays behind the presenter (like the
        # text-behind words): it is rendered here, before captions are burned.
        behind_card = None
        if args.from_plan and not args.text:
            try:
                from _scenes import broll_summary, fit_broll_to_cards, normalize_card, scene_plan  # noqa: E402
                inserts, requested = broll_summary(state, plan)
                asr_path = (state.get("artifacts") or {}).get("asr")
                tr = read_json(Path(asr_path), {}) if asr_path and Path(asr_path).is_file() else {}
                prof = (plan.get("profile") or {}).get("numbers") or {}
                inserts = fit_broll_to_cards(tr, duration, inserts, profile=prof, plan=plan,
                                             broll_requested=requested)
                picked = scene_plan(tr, duration, profile=prof, plan=plan,
                                    broll_inserts=inserts, broll_requested=requested)
                cands = [c for c in (picked.get("scenes") or []) if c.get("placement") == "behind"]
                if cands:
                    behind_card = normalize_card(dict(cands[0]))
            except Exception as exc:  # noqa: BLE001 - keep the text path working
                log(f"WARN textbehind: behind scene plan failed: {str(exc)[:140]}")

        if behind_card is not None:
            chroma_out = (state.get("artifacts") or {}).get("chroma")
            mask = Path(chroma_out).with_name("presenter-mask.mp4") if chroma_out else work / "presenter-mask.mp4"
            if not mask.is_file():
                # chroma is off (for example an awareness clip with no key): no
                # matte exists, so the card stays a normal full card in graphics.py
                log("textbehind: no presenter mask for a behind card; graphics renders it full")
                if not args.dry_run:
                    record_stage(root, state, "textbehind", path, effect="none")
                run.add_check("text_behind", "pass", "skipped: no presenter mask (chroma off)",
                              "behind card needs a presenter matte; graphics renders it full")
                run.ok(output=str(path), artifacts=[str(path)],
                       next_cmd=f'python scripts/caption.py "{path}" --burn')
                return 0

        if behind_card is not None and not args.dry_run:
            from _motion3d import frame_path, render_card, renderer  # noqa: E402
            if not renderer(root):
                log("textbehind: 3D renderer not available; behind card skipped")
                behind_card = None
            else:
                card = dict(behind_card)
                card["placement"] = "full"
                start = float(behind_card["start"])
                end = float(behind_card["end"])
                frames_dir = work / "motion3d-behind"
                # keep every label clear of the presenter: fit the content into
                # the largest clear box around the silhouette over the window
                keepout_rect = presenter_clear_rect(mask, start, end, width, height)
                keepout = (f"{keepout_rect[0]},{keepout_rect[1]},{keepout_rect[2]},{keepout_rect[3]}"
                           if keepout_rect else None)
                if not keepout:
                    log("WARN textbehind: no clear box around the presenter; card renders full-frame")
                marker = render_card(root, card, frames_dir, fonts=fonts_dir(root),
                                     width=width, height=height, fps=30, keepout=keepout)
                pos = frame_path(frames_dir, marker, "peak")
                card_png = Path(pos) if pos else frames_dir / "0001.png"
                out_path = Path(args.out) if args.out else work / "textbehind.mp4"
                fc = (
                    f"[1:v]format=rgba,setpts=PTS-STARTPTS+{start:.3f}/TB[plate];"
                    f"[0:v]split=2[base][psrc];"
                    f"[2:v]format=gray,gblur=sigma={FEATHER}[m];"
                    f"[psrc][m]alphamerge[fg];"
                    f"[base][plate]overlay=0:0:enable='between(t,{start:.3f},{end:.3f})':"
                    f"eof_action=pass:shortest=0[t1];"
                    f"[t1][fg]overlay=0:0:enable='between(t,{start:.3f},{end:.3f})':"
                    f"eof_action=pass:shortest=0,format=yuv420p[out]"
                )
                cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                       "-framerate", "30", "-start_number", "1", "-i", str(frames_dir / "%04d.png"),
                       "-i", str(mask), "-filter_complex", fc, "-map", "[out]", "-map", "0:a?",
                       *encoder_args(dev["encoder"], 18), "-c:a", "aac", "-t", f"{duration:.3f}",
                       "-movflags", "+faststart", str(out_path)]
                run_cmd(cmd, dry_run=False, timeout=7200)
                mid = round((start + end) / 2, 3)
                grab = work / "behind-frame.png"
                plain = work / "behind-plain.png"
                run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{mid:.3f}",
                         "-i", str(out_path), "-frames:v", "1", str(grab)], timeout=600)
                run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{mid:.3f}",
                         "-i", str(path), "-frames:v", "1", str(plain)], timeout=600)
                proof = behind_proof(out_path, card_png, plain, mask, mid)
                clear = text_clear_proof(frames_dir, mask, start, end)
                proof["text_clear"] = clear
                proof["ok"] = bool(proof.get("ok") and clear.get("ok"))
                sidecar = work / "textbehind.json"
                write_json(sidecar, {"effect": "card_behind", "text": card.get("text") or "",
                                     "behind_card": behind_card, "marker": marker,
                                     "frames_dir": str(frames_dir), "frame": str(grab),
                                     "plate": str(card_png), "mask": str(mask),
                                     "keepout": keepout, "text_clear": clear,
                                     "start": start, "end": end, "mid": mid,
                                     "proof": proof})
                record_stage(root, state, "textbehind", out_path, start=start, end=end,
                             frame=str(grab), manifest=str(sidecar))
                run.add_check("motion_behind_presenter", "pass" if proof.get("ok") else "fail", proof,
                              "the card plays behind the presenter and the presenter stays in front")
                run.add_check("motion_behind_text_clear",
                              "pass" if clear.get("ok") and keepout else "fail", clear,
                              "no behind-card label pixel falls inside the presenter mask")
                if not args.json:
                    print(f"card behind the presenter {start:.1f}-{end:.1f}s -> {out_path}")
                run.ok(output=str(out_path), artifacts=[str(out_path), str(grab), str(sidecar)],
                       next_cmd=f'python scripts/caption.py "{out_path}" --burn')
                return 0

        if args.from_plan and not args.text:
            cards = (plan.get("graphics") or {}).get("cards") or []
            if cards and "key-claim" not in cards:
                # No key-claim card in this style profile (for example tutorial): nothing to build.
                name = (plan.get("profile") or {}).get("name") or "current"
                log(f"text behind: not planned for profile '{name}' (graphic cards: {', '.join(cards)})")
                if not args.dry_run:
                    record_stage(root, state, "textbehind", path, effect="none")
                run.add_check("text_behind", "pass", "skipped: not planned",
                              "key-claim card scheduled by the profile")
                run.ok(output=str(path), artifacts=[str(path)],
                       next_cmd=f'python scripts/caption.py "{path}" --burn')
                return 0

        transcript_path = (state.get("artifacts") or {}).get("asr")
        transcript = read_json(transcript_path, {}) if transcript_path else {}
        text = args.text
        if not text and args.from_plan:
            from _motioncards import key_claim
            text = key_claim(transcript, max_chars=64)
        if text:
            try:
                from _numbers import normalize_numbers
                text = normalize_numbers(text)
            except Exception:  # noqa: BLE001 - display numbering is optional here
                pass
        if not text:
            raise InvalidInput("no card text", fix="pass --text, or --from-plan with a transcript")

        # chroma.py writes the mask next to its own output, not to this stage's folder
        chroma_out = (state.get("artifacts") or {}).get("chroma")
        mask = Path(args.mask) if args.mask else (
            Path(chroma_out).with_name("presenter-mask.mp4") if chroma_out
            else work / "presenter-mask.mp4")
        if not mask.is_file():
            if args.from_plan and not args.text and not args.dry_run:
                # chroma is off for this profile (no key): there is no matte, so
                # the key-claim card stays a normal card and graphics.py draws it
                log("textbehind: no presenter mask and chroma is off; graphics renders the card")
                record_stage(root, state, "textbehind", path, effect="none")
                run.add_check("text_behind", "pass", "skipped: no presenter mask (chroma off)",
                              "behind text needs a presenter matte; graphics renders the card")
                run.ok(output=str(path), artifacts=[str(path)],
                       next_cmd=f'python scripts/caption.py "{path}" --burn')
                return 0
            raise InvalidInput("no person mask next to the input",
                               fix="run chroma.py first: it writes presenter-mask.mp4")
        bg = args.bg or (plan.get("assets") or {}).get("background")
        if (not bg or not Path(bg).is_file()) and not args.dry_run:
            # The plate is the background the chroma stage keyed the presenter onto:
            # the supplied image if there was one, else its flat backdrop colour.
            chroma_out = (state.get("artifacts") or {}).get("chroma")
            cj = Path(chroma_out).with_name("chroma.json") if chroma_out else None
            info = read_json(cj, {}) if cj and cj.is_file() else {}
            cand = info.get("backdrop")
            if cand and Path(cand).is_file():
                bg = cand
            elif info.get("bg_color"):
                solid = work / "plate-solid.png"
                run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-f", "lavfi",
                         "-i", f"color=c={info['bg_color']}:s={width}x{height}:d=1",
                         "-frames:v", "1", str(solid)], timeout=120)
                bg = str(solid)
                log(f"plate: chroma backdrop colour {info['bg_color']} (no background image supplied)")
        if not bg or not Path(bg).is_file():
            raise InvalidInput("no plate image",
                               fix="add a background image to the project (the shoot folder background.png), "
                                   "or pass --bg IMAGE")
        bg = Path(expand_inputs([bg])[0])

        # The claim lands on the graded beat, so one frame carries B&W, big text and the caption.
        start = args.start
        if start is None:
            grade_path = Path((state.get("artifacts") or {}).get("grade") or "").with_name("grade.json")
            if args.from_plan and grade_path.is_file():
                windows = read_json(grade_path, {}).get("windows") or []
                start = float(windows[0]["start"]) + 0.2 if windows else None
            if start is None:
                start = round(duration * 0.42, 2)
        start = max(0.0, min(float(start), max(0.0, duration - 0.6)))
        end = min(duration, start + float(args.duration))

        ass = card_ass(work / "text-behind.ass", text, width, height, start, end)
        # the same card on a timeline that starts at zero: the plate frame is
        # rendered from the still, which has no 13th second to seek to
        plate_ass = card_ass(work / "plate-text.ass", text, width, height, 0.0, 2.0)
        out_path = Path(args.out) if args.out else work / "textbehind.mp4"
        fonts = fonts_dir(root)
        # [0]=graded shot, [1]=plate image (looped), [2]=mask
        fc = (
            f"[1:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1[bgv];"
            f"[bgv]subtitles={filter_path(ass)}:fontsdir={filter_path(fonts)}[plate];"
            f"[2:v]format=gray,gblur=sigma={FEATHER}[m];"
            f"[0:v][m]alphamerge[fg];"
            f"[plate][fg]overlay=shortest=1[comp];"
            f"[0:v][comp]overlay=0:0:enable='between(t,{start:.3f},{end:.3f})',format=yuv420p[out]"
        )
        cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
               "-loop", "1", "-framerate", "30", "-i", str(bg), "-i", str(mask),
               "-filter_complex", fc, "-map", "[out]", "-map", "0:a?",
               *encoder_args(dev["encoder"], 18), "-c:a", "aac", "-t", f"{duration:.3f}",
               "-movflags", "+faststart", str(out_path)]
        run_cmd(cmd, dry_run=args.dry_run, timeout=7200)

        mid = round((start + end) / 2, 2)
        grab = work / "textbehind-frame.png"
        plain = work / "plate-plain.png"
        plate_png = work / "plate-text.png"
        if not args.dry_run:
            run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{mid:.3f}",
                     "-i", str(out_path), "-frames:v", "1", str(grab)], timeout=600)
            run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(bg), "-frames:v", "1",
                     "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                            f"crop={width}:{height}", str(plain)], timeout=600)
            run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loop", "1", "-framerate", "30",
                     "-t", "1", "-i", str(bg), "-vf",
                     f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                     f"crop={width}:{height},subtitles={filter_path(plate_ass)}:fontsdir={filter_path(fonts)}",
                     "-ss", "0.5", "-frames:v", "1", str(plate_png)], timeout=600)
        proof = ({} if args.dry_run else band_proof(out_path, plate_png, plain, mask, mid))
        sidecar = work / "textbehind.json"
        write_json(sidecar, {"text": text, "start": start, "end": end, "mid": mid,
                             "mask": str(mask), "plate": str(bg), "ass": str(ass),
                             "frame": str(grab), "proof": proof})
        if not args.dry_run:
            record_stage(root, state, "textbehind", out_path, start=start, end=end,
                         frame=str(grab), manifest=str(sidecar))
        run.add_check("text_behind", "pass" if proof.get("ok") else "fail", proof,
                      "text shows outside the silhouette and is hidden behind the person")
        if not args.json:
            print(f"text behind the presenter {start:.1f}-{end:.1f}s -> {out_path}")
        run.ok(output=str(out_path), artifacts=[str(out_path), str(grab), str(sidecar)],
               next_cmd=f'python scripts/caption.py "{out_path}" --burn')
    return 0


if __name__ == "__main__":
    sys.exit(main())
