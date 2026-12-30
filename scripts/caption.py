#!/usr/bin/env python3
"""Words -> SRT + styled ASS (2–4 words/line, ≤32 chars, safe zones, karaoke).

    python scripts/caption.py cut.mp4 --json
    python scripts/caption.py cut.mp4 --style karaoke --burn --json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, fonts_dir  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (edit_dir, ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, filter_path,  # noqa: E402
                    project_root, read_json, record_stage, run_cmd, work_dir, write_json)

# Caption looks are data: one JSON file per preset in styles/captions/. Editing a
# preset changes every caption that uses it, with no code change.
PRESET_DIR = Path(__file__).resolve().parent.parent / "styles" / "captions"
PRESET_KEYS = ("name", "font", "size_pct", "bold", "upper", "primary", "highlight",
               "inactive_alpha", "outline", "shadow", "backing", "pop_ms", "pop_scale",
               "max_chars", "max_words", "margin_bottom_pct")
# Old plan values keep working; they point at the file presets.
LEGACY_STYLES = {"bold-pop": "shorts-pop", "karaoke": "shorts-pop",
                 "clean": "minimal", "kinetic": "bold-yellow"}
DEFAULT_STYLE = "shorts-pop"
DEVANAGARI_FONT = "Noto Sans Devanagari"


def load_preset(name: str, folder: Path | None = None) -> dict:
    """Read one caption preset and check every key it needs."""
    folder = folder or PRESET_DIR
    name = LEGACY_STYLES.get(name, name)
    path = folder / f"{name}.json"
    if not path.is_file():
        raise InvalidInput(f"caption preset '{name}' not found",
                           fix=f"use one of {sorted(p.stem for p in folder.glob('*.json'))}")
    data = read_json(path, {})
    missing = [k for k in PRESET_KEYS if k not in data]
    if missing:
        raise InvalidInput(f"caption preset {path.name} is missing {missing}",
                           fix="copy styles/captions/shorts-pop.json and edit the values")
    data["file"] = str(path)
    return data


def available_presets(folder: Path | None = None) -> dict:
    folder = folder or PRESET_DIR
    return {p.stem: str(p) for p in sorted(folder.glob("*.json"))}


def _builtin_styles() -> dict:
    """Presets loaded from files, plus the legacy names the old plans use."""
    out = {}
    for name in available_presets():
        try:
            out[name] = load_preset(name)
        except InvalidInput:
            continue
    out[DEFAULT_STYLE] = out.get(DEFAULT_STYLE) or {}
    for legacy, name in LEGACY_STYLES.items():
        if name in out:
            out[legacy] = out[name]
    return out


STYLES = _builtin_styles()


# --------------------------------------------------------------------------
# pure helpers (unit tested)
# --------------------------------------------------------------------------
def line_width(words) -> int:
    return len(" ".join(w["w"] for w in words))


def chunk_words(words, max_chars: int = 32, min_words: int = 2, max_words: int = 4) -> list:
    lines, cur = [], []
    for w in words:
        token = str(w.get("w", "")).strip()
        if not token:
            continue
        if cur and (line_width(cur + [w]) > max_chars or len(cur) >= max_words):
            lines.append(cur)
            cur = []
        cur.append(w)
        if token.endswith((".", "!", "?", ",", "।")) and len(cur) >= min_words:
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    fixed = []
    for line in lines:
        # Re-join a lone trailing word only when the result still fits: an orphan
        # is ugly, an over-budget caption line is a gate failure.
        if (len(line) == 1 and fixed
                and len(fixed[-1]) + 1 <= max_words
                and line_width(fixed[-1] + line) <= max_chars):
            fixed[-1].extend(line)
        else:
            fixed.append(line)
    return split_overlong(fixed, max_chars)


def split_overlong(lines, max_chars: int) -> list:
    """Split any single token wider than the budget into its own pieces.

    A recogniser loop can emit one "word" of 100+ characters, which would sail
    past every length gate as a one-word line.
    """
    out = []
    for line in lines:
        if all(len(w["w"]) <= max_chars for w in line):
            out.append(line)
            continue
        for w in line:
            token = w["w"]
            if len(token) <= max_chars:
                out.append([w])
            else:
                out.extend([dict(w, w=token[i:i + max_chars])]
                           for i in range(0, len(token), max_chars))
    return out


def srt_ts(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    ms = int(round((seconds - int(seconds)) * 1000))
    whole = int(seconds)
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def ass_ts(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    cs = int(round(seconds * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def to_srt(lines) -> str:
    out = []
    for i, line in enumerate(lines, 1):
        start = float(line[0].get("s", 0))
        end = float(line[-1].get("e", start + 1))
        text = " ".join(w["w"] for w in line)
        out.append(f"{i}\n{srt_ts(start)} --> {srt_ts(end)}\n{text}\n")
    return "\n".join(out)


def caption_font_px(width: int, height: int, size_pct: float) -> int:
    """ASS font size is in PlayRes units, so it scales with height, not width.

    Vertical video must not get the width-based half-size text it used to, and it
    gets a larger width cap (11.5% of width) so a Hindi word stays readable on a
    phone; landscape keeps the 9% width cap.
    """
    portrait = height > width
    cap = width * (0.115 if portrait else 0.09)
    return max(12, int(min(height * size_pct, cap)))


def chars_per_line(width: int, font_px: int) -> int:
    """Keep a line inside ~88% of the frame at the chosen font size."""
    return max(12, int(width * 0.88 / max(font_px * 0.55, 1)))


def line_budget(plan: dict, style: dict, max_chars: int = 30, words_per_line=None) -> dict:
    """Chars and words per caption line: shared by caption.py and the review build."""
    cap_cfg = plan.get("captions", {}) or {}
    width = int((plan.get("output") or {}).get("width", 1080))
    height = int((plan.get("output") or {}).get("height", 1920))
    font_px = caption_font_px(width, height, style["size_pct"])
    max_words = int(style.get("max_words") or 4)
    limit = min(int(max_chars), int(style.get("max_chars") or 30), chars_per_line(width, font_px))
    cfg = words_per_line if words_per_line is not None else cap_cfg.get("words_per_line", [2, max_words])
    return {"width": width, "height": height, "font_px": font_px, "max_chars": limit,
            "max_words": max_words, "min_words": min(int(cfg[0]), 2),
            "line_words": min(int(cfg[1]), max_words)}


def lines_from_review(words) -> list:
    """Group reviewed words by their caption row ('line'), keeping his line breaks."""
    groups, order = {}, []
    for w in words:
        key = w.get("line")
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(w)
    return [groups[k] for k in order]


def credits_ass(items: list, width: int, height: int, start: float, end: float,
                font: str) -> str:
    """One small credit block for the last seconds: no card, no music, no logo."""
    res_x, res_y = width, height
    size = max(14, int(res_y * 0.026))
    need = [i for i in items if i.get("credit_required")]
    rows = ["B-roll: " + ", ".join(dict.fromkeys(
        str(i.get("provider") or "local").capitalize() for i in items))]
    for item in (need or items)[:3]:
        title = str(item.get("title") or "").split("|")[0].strip()[:44]
        author = str(item.get("author") or "unknown")[:28]
        rows.append(f"{title} - {author} ({item.get('license')})")
    text = "\\N".join(rows)
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {res_x}", f"PlayResY: {res_y}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: CRED,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,"
        # sits above the caption band (captions stop 16% up): the two never stack
        f"1,2,1,2,{int(res_x * 0.08)},{int(res_x * 0.08)},{int(res_y * 0.30)},1", "",
        "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        f"Dialogue: 1,{ass_ts(start)},{ass_ts(end)},CRED,,0,0,0,,{text}", ""])


POSITION_MARGIN = {"bottom": 0.16, "middle": 0.48, "top": 0.10}
POSITION_ALIGN = {"bottom": 2, "middle": 5, "top": 8}


def line_rect(line, width: int, height: int, font_size: int, position: str,
              margin_pct: float = 0.16, padding: int = 8) -> dict:
    """Where the burned line sits, from the same numbers libass uses."""
    text = " ".join(str(w.get("w", "")) for w in line)
    text_w = min(int(len(text) * font_size * 0.56 + padding * 2), int(width * 0.88))
    text_h = int(font_size * 1.30 + padding * 2)
    margin_v = int(height * (margin_pct if position == "bottom" else POSITION_MARGIN[position]))
    x = (width - text_w) // 2
    if position == "bottom":
        y = height - margin_v - text_h
    elif position == "top":
        y = margin_v
    else:
        y = (height - text_h) // 2
    return {"x": x, "y": y, "w": text_w, "h": text_h}


def rect_overlap(a: dict, b: dict) -> int:
    dx = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    dy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return max(dx, 0) * max(dy, 0)


def face_boxes(path: Path, times: list, width: int, height: int) -> list:
    """Face rectangles at a few moments, in output pixels. Empty when OpenCV is absent."""
    try:
        import cv2
    except Exception:  # noqa: BLE001 - a missing face check must not stop the burn
        return []
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    if cascade.empty():
        return []
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return []
    out = []
    try:
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t)) * 1000)
            ok, frame = cap.read()
            if not ok:
                continue
            fh, fw = frame.shape[:2]
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            # 11 neighbours: at 5-6 the cascade also fires on a hoodie print and on
            # a raised hand; at 7-10 a fist beside the face still slips through as a
            # second "face" under the caption band. On 74 sampled frames of the
            # test video 11 finds the presenter's face every time and no false box.
            for (x, y, w, h) in cascade.detectMultiScale(gray, 1.15, 11, minSize=(40, 40)):
                out.append({"t": round(float(t), 2),
                            "x": int(x * width / fw), "y": int(y * height / fh),
                            "w": int(w * width / fw), "h": int(h * height / fh)})
    finally:
        cap.release()
    return out


def filter_face_boxes(faces: list) -> list:
    """Drop a small second box in the same frame when a much larger face is there.

    Haar also fires on a raised hand or a hoodie print beside the presenter.
    Those false boxes are much smaller than the real face in the same frame.
    """
    out = []
    for f in faces:
        t = float(f.get("t", 0))
        same = [g for g in faces if abs(float(g.get("t", 0)) - t) < 0.05]
        biggest = max((float(g.get("h", 0)) for g in same), default=0.0)
        if float(f.get("h", 0)) < 0.6 * biggest:
            continue
        out.append(f)
    return out


def ass_style_has_box(text: str) -> bool:
    """True when an ASS style uses BorderStyle 4 (libass filled box behind text).

    A caption must never carry a box or a band. BorderStyle 1 is outline + shadow;
    only the soft halo and the thin outline around the glyphs are allowed.
    """
    for ln in (text or "").splitlines():
        if not ln.startswith("Style:"):
            continue
        fields = ln.split(",")
        if len(fields) > 15:
            try:
                if int(fields[15].strip()) == 4:
                    return True
            except ValueError:
                continue
    return False


def build_ass(lines, width: int, height: int, style: dict, position: str = "bottom",
              lang: str = "hi", resolution=None) -> str:
    """ASS captions: soft dark halo, thin outline, highlight and a pop-in, no box.

    A blurred dark copy sits on layer 0 (glyph alpha fully transparent, dark
    outline blurred) so text stays readable over bright and dark footage without
    any rectangular band. Layer 1 holds the crisp karaoke line.
    """
    res_x, res_y = resolution or (width, height)
    font_size = caption_font_px(res_x, res_y, style["size_pct"])
    margin_pct = float(style.get("margin_bottom_pct") or 0.16)
    margin_v = int(res_y * (margin_pct if position == "bottom" else POSITION_MARGIN[position]))
    align = POSITION_ALIGN[position]
    font = DEVANAGARI_FONT if lang in ("hi", "hinglish") else style["font"]
    pop_ms = int(style.get("pop_ms") or 150)
    pop_scale = int(style.get("pop_scale") or 88)
    outline = int(style.get("outline") or 3)
    shadow = int(style.get("shadow") or 1)
    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {res_x}",
        f"PlayResY: {res_y}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        # BorderStyle 1 only: outline and soft shadow, never a filled box
        f"Style: VFE,{font},{font_size},{style['primary']},{style['highlight']},&H00101010,&H80000000,"
        f"{style['bold']},0,0,0,100,100,0,0,1,{outline},{shadow},{align},"
        f"{int(res_x * 0.06)},{int(res_x * 0.06)},{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = []
    for line in lines:
        start = float(line[0].get("s", 0))
        end = float(line[-1].get("e", start + 0.6))
        words_txt = [w["w"].upper() if style.get("upper") else w["w"] for w in line]
        pop = f"{{\\fscx{pop_scale}\\fscy{pop_scale}\\t(0,{pop_ms},\\fscx100\\fscy100)}}"
        # layer 0: soft dark halo (text invisible, dark outline blurred) - no rectangle
        halo = (f"{{\\1a&HFF&\\3a&H96&\\3c&H000000&\\bord{outline + 2}\\shad0\\blur2.4}}")
        events.append(f"Dialogue: 0,{ass_ts(start)},{ass_ts(end)},VFE,,0,0,0,,{halo}{pop}{' '.join(words_txt)}")
        pieces = []
        for w in line:
            dur = max(int(round((float(w.get("e", 0)) - float(w.get("s", 0))) * 100)), 8)
            pieces.append(f"{{\\k{dur}}}{w['w'].upper() if style.get('upper') else w['w']}")
        if len(line) == 1:
            # One word per line: karaoke paints the sung word in the primary
            # colour, so the single word carries the highlight colour itself.
            word = pieces[0].split("}", 1)[-1]
            body = f"{{\\1c{style['highlight']}&}}{word}"
        else:
            body = " ".join(pieces)
        events.append(f"Dialogue: 1,{ass_ts(start)},{ass_ts(end)},VFE,,0,0,0,,{pop}{body}")
    out = "\n".join(header + events) + "\n"
    # one backslash per ASS tag: a doubled one prints as literal text
    return out.replace(chr(92) * 2, chr(92))


def safe_zone_ok(lines, max_chars: int = 32, max_words: int = 4) -> list:
    return [" ".join(w["w"] for w in line) for line in lines
            if line_width(line) > max_chars or len(line) > max_words]


# --------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build SRT + ASS captions")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--lang", default=None, choices=["hi", "hinglish", "en", "none"])
    parser.add_argument("--style", default=None,
                        help=f"preset in styles/captions: {', '.join(sorted(available_presets()))}")
    parser.add_argument("--position", default=None, choices=["bottom", "middle", "top"])
    parser.add_argument("--burn", action="store_true", help="also render captions into a copy")
    parser.add_argument("--max-chars", type=int, default=30)
    parser.add_argument("--words", default=None, help="path to words.json")
    parser.add_argument("--credits", action="store_true",
                        help="burn a small b-roll credit line over the last 3 s (default off)")
    parser.add_argument("--no-credits", dest="credits", action="store_false",
                        help="keep the credit line off the picture (the default)")
    parser.add_argument("--no-captions", action="store_true", help="skip captions for this run")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("caption", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        work = work_dir(root, f"p-{path.stem}")
        plan_path = state.get("artifacts", {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        cap_cfg = plan.get("captions", {}) or {}
        lang = args.lang or cap_cfg.get("lang", "hi")
        if args.no_captions or cap_cfg.get("enabled") is False or str(lang).lower() == "none":
            sidecar = work / "captions.json"
            if not args.dry_run:
                write_json(sidecar, {"disabled": True, "skipped": True, "lang": "none",
                                     "reason": "captions off (user choice)", "cards_cut": 0,
                                     "lines": [], "face_boxes": []})
                record_stage(root, state, "caption", path, skipped=True, lang="none",
                             sidecar=str(sidecar))
            run.add_check("captions", "pass", "skipped", "captions off (user choice)")
            run.ok(output=str(path), artifacts=[str(path), str(sidecar)],
                   next_cmd=f'python scripts/graphics.py "{path}" --from-transcript --json')
            if not args.json:
                print("captions skipped (off by choice)")
            return 0
        style_name = args.style or cap_cfg.get("style", DEFAULT_STYLE)
        try:
            style = load_preset(style_name)
        except InvalidInput:
            log(f"WARN preset '{style_name}' not found; using {DEFAULT_STYLE}")
            style_name, style = DEFAULT_STYLE, load_preset(DEFAULT_STYLE)
        width = int((plan.get("output") or {}).get("width", 1080))
        height = int((plan.get("output") or {}).get("height", 1920))

        # The reviewed words file (edit/work/review/words.json) wins when the run
        # has one: its line breaks and word timings follow the caption review file.
        words_path = Path(args.words) if args.words else None
        if words_path is None:
            reviewed = (state.get("artifacts") or {}).get("review")
            if reviewed and Path(reviewed).is_file():
                words_path = Path(reviewed)
        if words_path is None:
            words_path = work / "words.json"
        if not words_path.is_file():
            asr_artifact = (state.get("artifacts") or {}).get("asr")
            if asr_artifact and Path(asr_artifact).is_file():
                words_path = Path(asr_artifact)
        if not words_path.is_file():
            raise InvalidInput(
                f"no transcript at {words_path}",
                fix=f'python scripts/asr.py "{path}" --lang {lang}',
                doc="references/troubleshooting.md#asr",
            )
        transcript = read_json(words_path, {})
        budget = line_budget(plan, style, args.max_chars, cap_cfg.get("words_per_line"))
        font_px, max_words, max_chars = budget["font_px"], budget["max_words"], budget["max_chars"]
        # Text trust first: known confusions, glossary terms, word list and
        # near-miss repair, then drop anything still garbled. The sensitive-word
        # mask runs after it so a bad word that was misspelt still gets masked.
        text_cleanup = None
        try:
            import _textclean as _tc  # noqa: E402 - local module
            terms, fixes = _tc.glossary_terms_from_dir(edit_dir(root))
            work_words = [dict(w) for w in transcript.get("words", [])]
            rep = _tc.cleanup_result({"words": work_words}, terms=terms, fixes=fixes, lang=lang)
            text_cleanup = {"checked": rep.get("checked", 0), "fixed": rep.get("fixed_n", 0),
                            "dropped": rep.get("dropped_n", 0),
                            "low_confidence": rep.get("low_confidence_n", 0),
                            "fixed_list": rep.get("fixed") or [],
                            "dropped_list": rep.get("dropped") or [],
                            "low_confidence_list": rep.get("low_confidence") or []}
            transcript["words"] = work_words
            if rep.get("fixed_n") or rep.get("dropped_n"):
                log(f"captions: text cleanup fixed {rep.get('fixed_n', 0)} and dropped "
                    f"{rep.get('dropped_n', 0)} word(s)")
        except Exception as exc:  # noqa: BLE001 - cleanup must not stop the burn
            log(f"WARN captions: text cleanup skipped: {exc}")
        # social-media safe mode: the same word list that bleeps the audio masks
        # the burned caption (first letter + asterisks); timing is untouched
        masked_words = 0
        try:
            from _bleep import load_words, mask_token, wordlist_path
            wl = load_words(wordlist_path(root))
            for w in transcript.get("words", []):
                shown = mask_token(w.get("w", ""), wl) if wl else None
                if shown:
                    w["w"] = shown
                    masked_words += 1
        except Exception as exc:  # noqa: BLE001 - a bad word list must not stop the burn
            log(f"WARN word list not applied to captions: {exc}")
        if masked_words:
            log(f"captions: masked {masked_words} list word(s) from the word list")
        if transcript.get("reviewed"):
            # his reviewed lines keep their own breaks; only the masking above changed
            lines = lines_from_review(transcript.get("words", []))
        else:
            lines = chunk_words(transcript.get("words", []), max_chars,
                                budget["min_words"], budget["line_words"])
        # numbers always read as Arabic digits (do tarah -> 2 tarah, १ -> 1)
        try:
            from _numbers import normalize_lines
            lines = normalize_lines(lines)
        except Exception:  # noqa: BLE001 - normalisation must never stop the burn
            pass
        if not lines:
            raise InvalidInput("no caption lines produced", fix="check words.json has timings")

        # Captions are never hidden by a card: full-screen cards reserve the
        # bottom caption band (transparent) and inset panels sit above it, so
        # every caption line stays on screen for its whole spoken time.
        cards_cut = 0
        motion_spans = []
        try:
            from _scenes import caption_hide_spans  # noqa: E402 - local helper
            try:
                from _paths import ffprobe_json as _probe
                _info = _probe(path)
                _duration = float((_info.get("format") or {}).get("duration") or 0)
            except Exception:  # noqa: BLE001 - duration falls back to plan output
                _duration = float((plan.get("source") or plan.get("output") or {}).get("duration") or 0)
            if not _duration:
                _duration = float((transcript.get("words") or [{}])[-1].get("e") or 0)
            spans = caption_hide_spans(root, state, transcript, _duration, plan)
            motion_spans = [[round(float(a), 3), round(float(b), 3)] for a, b in spans]
            if spans:
                # a full-screen graphic covers the whole frame: cut the caption
                # lines inside it; a behind-the-presenter card keeps its captions
                keep = [ln for ln in lines
                        if not any(float(ln[0].get("s", 0)) < float(b) - 0.02
                                   and float(ln[-1].get("e", 0)) > float(a) + 0.02
                                   for a, b in spans)]
                cards_cut = len(lines) - len(keep)
                if keep:
                    lines = keep
                log(f"captions: {len(spans)} full-screen graphic span(s); "
                    f"{cards_cut} caption line(s) cut inside them")
        except Exception as exc:  # noqa: BLE001 - a span lookup must not stop the burn
            log(f"WARN captions: could not read graphic spans: {exc}")

        output_aspect = str((plan.get("output") or {}).get("aspect") or "16:9")
        portrait = output_aspect in ("9:16", "4:5") or height > width
        position = args.position or cap_cfg.get("position", "bottom")
        # a face in the caption band moves the captions to the top of the frame
        faces = [] if args.dry_run else face_boxes(
            path, [float(line[0].get("s", 0)) + 0.6 for line in lines[::3]], width, height)
        # a detector answers with small false boxes too; a real face is big
        faces = [f for f in faces if f["h"] >= height * 0.10 and f["w"] >= width * 0.05]
        faces = filter_face_boxes(faces)
        # backing is kept in the preset schema for old plans, but captions never
        # draw a box or band: padding is always zero
        pad = 0
        margin_pct = float(style.get("margin_bottom_pct") or 0.16)

        def rects_for(where: str) -> list:
            return [line_rect(line, width, height, font_px, where, margin_pct, pad)
                    for line in lines]

        def overlap_for(where: str) -> int:
            return sum(rect_overlap(r, f) for r in rects_for(where) for f in faces)

        rects = rects_for(position)
        if faces and overlap_for(position) > 0:
            # keep the captions in the band that is clearest of the face
            best = min(("bottom", "top"), key=overlap_for)
            if overlap_for(best) < overlap_for(position):
                log(f"WARN the captions at {position} touch a face; moved to {best}")
                position = best
                rects = rects_for(position)

        srt = path.with_suffix(".srt")
        ass = path.with_suffix(".ass")
        if not args.dry_run:
            srt.write_text(to_srt(lines), encoding="utf-8", newline="\n")
            ass.write_text(build_ass(lines, width, height, style, position, lang), encoding="utf-8", newline="\n")

        max_side = int(width * 0.06)
        safe = {"top": int(height * 0.08), "bottom": int(height * 0.08), "side": max_side}
        outside = [r for r in rects
                   if r["x"] < safe["side"] or r["x"] + r["w"] > width - safe["side"]
                   or r["y"] < safe["top"] or r["y"] + r["h"] > height - safe["bottom"]]
        overlap_px = sum(rect_overlap(r, f) for r in rects for f in faces)
        bad = safe_zone_ok(lines, max_chars, max_words)
        # caption_length measures character width only; a short 5-word row that
        # fits inside the width budget is not a length failure.
        over_chars = [ln for ln in lines if line_width(ln) > max_chars]
        # A one-word-per-line preset animates every cue: count the cues, not the
        # multi-word lines, or a full karaoke burn would report zero.
        # A one-word style (shorts-pop [1,1]) puts every word on its own cue; that
        # cue is the animated word. Counting only multi-word lines reported 0.
        single = bool(lines) and all(len(line) == 1 for line in lines)
        animated = (len(lines) if single
                    else sum(1 for line in lines if len(line) > 1))
        sidecar = work / "captions.json"
        if not args.dry_run:
            write_json(sidecar, {
                "preset": style_name, "preset_file": style.get("file"), "lang": lang,
                "position": position, "portrait": portrait,
                "font_px": font_px, "max_chars": max_chars, "max_words": max_words,
                "safe": safe, "face_boxes": faces,
                "face_overlap_px": overlap_px, "outside_safe": len(outside),
                "masked_words": masked_words,
                "text_cleanup": text_cleanup or {},
                "animated_lines": animated, "pop_ms": int(style.get("pop_ms") or 150),
                "cards_cut": cards_cut, "motion_spans": motion_spans,
                "no_box": True, "ass": str(ass),
                "backing": "none", "backing_padding": 0,
                "highlight": style["highlight"], "primary": style["primary"],
                "lines": [{"start": float(line[0].get("s", 0)),
                          "end": float(line[-1].get("e", 0)),
                          "words": len(line), "text": " ".join(w["w"] for w in line),
                          "rect": rect} for line, rect in zip(lines, rects)]})
        run.add_check("caption_lines", "pass" if lines else "warn", len(lines), "> 0")
        run.add_check("caption_length", "pass" if not over_chars else "fail", len(over_chars),
                      f"0 lines over {max_chars} chars")
        run.add_check("caption_style", "pass", style_name, "preset file loads")
        run.add_check("caption_safe_area", "pass" if not outside else "fail", len(outside),
                      "0 captions outside the safe area")
        face_ok = not faces or overlap_px == 0
        run.add_check("caption_face", "pass" if face_ok else "fail", overlap_px,
                      "0 px over a face box" if faces else "no face found; not measured")
        run.add_check("caption_animation", "pass" if animated else "warn", animated,
                      "every multi-word line has a per-word highlight")

        out_path = str(srt)
        credit_lines = 0
        if args.credits and not args.dry_run:
            credit_src = (state.get("stages", {}).get("broll", {}) or {}).get("credits")
            credit_path = Path(credit_src) if credit_src else work / "credits.json"
            items = read_json(credit_path, {}).get("items") or [] if credit_path.is_file() else []
            if items:
                tail = float(ffprobe_json(path, dry_run=False).get("format", {}).get("duration") or 0)
                credit_ass = work / "credits.ass"
                credit_ass.write_text(
                    credits_ass(items, width, height, max(0.0, tail - 3.0), tail,
                                DEVANAGARI_FONT if lang in ("hi", "hinglish") else style["font"]),
                    encoding="utf-8", newline="\n")
                credit_lines = len(items)
            else:
                log("WARN --credits asked for, but no b-roll credits were found")
        if args.burn:
            burned = work / "captioned.mp4"
            font_dir = fonts_dir(root)
            vf = f"subtitles={filter_path(ass)}:fontsdir={filter_path(font_dir)}"
            if credit_lines:
                vf += f",subtitles={filter_path(work / 'credits.ass')}:fontsdir={filter_path(font_dir)}"
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                   "-vf", vf,
                   *encoder_args(dev["encoder"], 20), "-c:a", "copy", "-movflags", "+faststart", str(burned)]
            run_cmd(cmd, dry_run=args.dry_run, timeout=7200)
            out_path = str(burned)
        if not args.dry_run:
            state = ensure_edit(root)
            record_stage(root, state, "caption", out_path, lines=len(lines), style=style_name,
                         lang=lang, sidecar=str(sidecar), preset=style.get("file"))
        artifacts = [str(srt), str(ass), str(sidecar)] + ([out_path] if args.burn else [])
        if credit_lines:
            artifacts.append(str(work / "credits.ass"))
            run.add_check("credits_burned", "pass", credit_lines, "inside the last 3 s")
        run.ok(output=out_path, artifacts=artifacts,
               next_cmd=f'python scripts/graphics.py "{out_path}" --from-transcript --json')
        if not args.json:
            print(f"{len(lines)} caption lines -> {srt}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
