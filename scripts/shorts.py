#!/usr/bin/env python3
"""Clipping flow: long video or link -> ranked highlights -> publish-ready clips.

One command:

    forge clip "D:\\path\\video.mp4"
    forge clip "https://..." --acknowledge-rights --yes
    forge clip "video.mp4" --aspect 9:16 --count 3 --min-len 20 --max-len 60
                       --lang hi --caption-style shorts-pop --grade cool-cinematic
                       --bleep on --topic "topic words" --go

Ask phase (editing-intake style): platform/aspect, number of clips, clip length
range, caption language, caption style, optional grade (3-preview pick or skip),
bleep safe mode, optional focus topic/keywords, music bed, SFX, end card, b-roll
folder. Every answer is also a flag, so `--answers clip.json --go` repeats a run
exactly. `--yes` accepts the defaults and renders without questions.

Every clip gets its own folder: clip.mp4, captions.srt/.ass, meta.json, thumb.jpg,
sheet.jpg. Gates live in _clipgates.py and measure the real output files.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, filter_script_flag  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, ffmpeg_bin, filter_path, is_url,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir, write_json)
from audio import (bed_gain, build_chain, extras_graph, parse_loudnorm,  # noqa: E402
                   stream_ends)
from caption import (STYLES, ass_ts, build_ass, chars_per_line, chunk_words,  # noqa: E402
                     caption_font_px, load_preset, to_srt)
from _numbers import normalize_lines  # noqa: E402
from clipfind import energy_profile, find_highlights, ranked_table  # noqa: E402
from _clipgates import evaluate as evaluate_gates, format_report  # noqa: E402
from grade import LOOKS, PREVIEW_LOOKS, grade_spec, look_chain  # noqa: E402
from ingest import ingest_local, ingest_url  # noqa: E402
from probe import probe_file  # noqa: E402
from reframe import (ASPECTS, EXPR_MAX_KEYFRAMES, build_crop_expression,  # noqa: E402
                     crop_keep_ratio, keyframes_from_faces, track_faces)

FPS = 30
TARGET_LUFS = -14.0
LOUDNORM_TP = -2.0
LIMIT_TP = -1.0
MUSIC_DB = -18.0
DEFAULTS = {
    "aspect": "9:16", "count": 3, "min_len": 20.0, "max_len": 60.0,
    "lang": "hi", "caption_style": "shorts-pop", "grade": "cool-cinematic",
    "grade_look": "cool-cinematic", "bleep": "on", "topic": "",
    "music": "on", "sfx": "on", "end_card": "on", "broll": "",
}
QUESTIONS = [
    ("aspect", "Target platform / aspect (9:16, 1:1, 16:9)", "9:16"),
    ("count", "How many clips", "3"),
    ("min_len", "Minimum clip length in seconds", "20"),
    ("max_len", "Maximum clip length in seconds", "60"),
    ("lang", "Caption language (hi, hinglish, en, none)", "hi"),
    ("caption_style", "Caption style (shorts-pop, bold-yellow, minimal, accuse, none)", "shorts-pop"),
    ("grade", "Colour grade (cool-cinematic, choose, warm-cinematic, teal-orange, none)", "cool-cinematic"),
    ("bleep", "Bleep safe mode (on, off)", "on"),
    ("topic", "Focus topic / keywords, comma separated (empty = no focus)", ""),
    ("music", "Local music bed under the voice (on, off)", "on"),
    ("sfx", "SFX on hook and end card only (on, off)", "on"),
    ("end_card", "End card on the last seconds (on, off)", "on"),
    ("broll", "Local b-roll folder path to insert behind the presenter (empty = none)", ""),
]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def source_key(source: str) -> str:
    s = str(source or "").strip().strip('"\'')
    if is_url(s):
        import hashlib
        return "url-" + hashlib.sha1(s.encode("utf-8")).hexdigest()[:8]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(s).stem).strip("_")[:40] or "source"
    return stem


def wordlist_file(root: Path) -> Path:
    """Bleep word list: the clip project first, then the skill's built-in list."""
    from _bleep import wordlist_path
    skill_list = Path(__file__).resolve().parents[1] / "styles" / "wordlist" / "badwords.txt"
    for cand in (wordlist_path(root), skill_list, wordlist_path(Path.cwd())):
        if cand.is_file():
            return cand
    return wordlist_path(root)


def clip_root(args) -> Path:
    """Clip project root: --project, else VFE_PROJECT, else <cwd>/edit/clips/<key>."""
    explicit = getattr(args, "project", None) or os.environ.get("VFE_PROJECT")
    if explicit:
        return Path(explicit).expanduser().resolve()
    return (Path.cwd() / "edit" / "clips" / source_key(str(getattr(args, "source", "clip"))))


def source_duration_probe(path: Path) -> dict:
    return probe_file(path, quick=False)


def _ask(prompt: str, default: str) -> str:
    try:
        ans = input(f"  {prompt} [{default}]: ").strip()
    except EOFError:
        return default
    return ans if ans != "" else default


def _onoff(value, name: str) -> str:
    v = str(value).strip().lower()
    if v in ("on", "yes", "true", "1", "y"):
        return "on"
    if v in ("off", "no", "false", "0", "n", ""):
        return "off"
    raise InvalidInput(f"{name} must be 'on' or 'off' (got {value!r})", fix=f"pass --{name.replace('_', '-')} on|off")


def _coerce_answers(base: dict) -> dict:
    out = dict(base)
    out["aspect"] = str(out["aspect"]).strip()
    if out["aspect"] not in ASPECTS:
        raise InvalidInput(f"aspect {out['aspect']!r} is not supported", fix="choose 9:16, 1:1 or 16:9")
    try:
        out["count"] = int(out["count"])
        out["min_len"] = float(out["min_len"])
        out["max_len"] = float(out["max_len"])
    except (TypeError, ValueError):
        raise InvalidInput("count, min_len and max_len must be numbers",
                           fix="for example --count 3 --min-len 20 --max-len 60")
    if not 1 <= out["count"] <= 12:
        raise InvalidInput("count must be between 1 and 12", fix="pass --count N with 1 <= N <= 12")
    if out["min_len"] < 3.0:
        out["min_len"] = 3.0
    if out["max_len"] <= out["min_len"]:
        raise InvalidInput(f"max_len {out['max_len']} must be greater than min_len {out['min_len']}",
                           fix="for example --min-len 20 --max-len 60")
    if out["max_len"] > 180:
        out["max_len"] = 180.0
    out["lang"] = str(out["lang"]).strip().lower()
    if out["lang"] not in ("hi", "hinglish", "en", "none"):
        raise InvalidInput(f"caption language {out['lang']!r} is not supported",
                           fix="choose hi, hinglish, en or none")
    out["caption_style"] = str(out["caption_style"]).strip().lower()
    if out["caption_style"] != "none" and out["caption_style"] not in STYLES:
        raise InvalidInput(f"caption style {out['caption_style']!r} is not known",
                           fix=f"choose one of {sorted(STYLES)} or none")
    if out["lang"] == "none":
        out["caption_style"] = "none"
    out["grade"] = str(out["grade"]).strip().lower()
    if out["grade"] in ("skip", "", "off"):
        out["grade"] = "none"
    if out["grade"] not in set(LOOKS) | {"choose"}:
        raise InvalidInput(f"grade {out['grade']!r} is not a known look",
                           fix=f"choose none, choose or one of {sorted(k for k in LOOKS if k != 'none')}")
    out["grade_look"] = str(out.get("grade_look") or out["grade"]).strip().lower()
    if out["grade_look"] not in LOOKS:
        out["grade_look"] = "cool-cinematic"
    if out["grade"] != "choose" and out["grade"] not in ("none", "skip"):
        out["grade_look"] = out["grade"]
    out["bleep"] = _onoff(out["bleep"], "bleep")
    out["music"] = _onoff(out["music"], "music")
    out["sfx"] = _onoff(out["sfx"], "sfx")
    out["end_card"] = _onoff(out["end_card"], "end_card")
    out["topic"] = str(out.get("topic") or "").strip()
    broll = str(out.get("broll") or "").strip().strip('"\'')
    if broll:
        bp = Path(broll).expanduser()
        if not bp.is_dir():
            raise InvalidInput(f"b-roll folder not found: {broll}", fix="pass an existing folder or empty")
        broll = str(bp.resolve())
    out["broll"] = broll
    return out


def resolve_answers(args, can_prompt: bool) -> dict:
    """Flags and --answers override defaults; the interactive ask fills the rest."""
    base = dict(DEFAULTS)
    answers_path = getattr(args, "answers", None)
    if answers_path:
        p = Path(answers_path).expanduser()
        if not p.is_file():
            raise InvalidInput(f"answers file not found: {answers_path}",
                               fix="re-use the clip.json written by a previous run")
        data = read_json(p, {}) or {}
        base.update({k: v for k, v in (data.get("answers") if isinstance(data.get("answers"), dict) else data).items()
                     if k in DEFAULTS})
    prompt_questions = can_prompt and not getattr(args, "no_ask", False) and not answers_path
    if prompt_questions:
        print("Clip questions (Enter keeps the value in brackets):", flush=True)
        for key, text, _default in QUESTIONS:
            raw = _ask(text, str(base[key]))
            if key in ("count",):
                try:
                    base[key] = int(re.sub(r"[^0-9]", "", raw) or base[key])
                except ValueError:
                    pass
            elif key in ("min_len", "max_len"):
                try:
                    base[key] = float(re.sub(r"[^0-9.]", "", raw) or base[key])
                except ValueError:
                    pass
            else:
                base[key] = raw
    for key in ("aspect", "count", "min_len", "max_len", "lang", "caption_style", "grade",
                "grade_look", "bleep", "topic", "music", "sfx", "end_card", "broll"):
        val = getattr(args, key, None)
        if val is not None:
            base[key] = val
    return _coerce_answers(base)


# --------------------------------------------------------------------------
# source, ASR
# --------------------------------------------------------------------------
def resolve_source(args, root: Path, run) -> dict:
    raw = str(args.source).strip().strip('"\'')
    if is_url(raw):
        if not getattr(args, "acknowledge_rights", False):
            raise InvalidInput(
                "clipping from a link needs --acknowledge-rights: you must own the media or have the right to reuse it",
                fix="add --acknowledge-rights to the command", doc="references/clipping.md")
        try:
            data = ingest_url(raw, root, getattr(args, "cookies_from_browser", None),
                              int(getattr(args, "max_height", 1080) or 1080), bool(args.dry_run))
        except InvalidInput as exc:
            raise InvalidInput(f"the link could not be downloaded: {exc.detail}",
                               fix="check that the link is public and playable; for YouTube install Node.js, Deno or Bun "
                                   "(yt-dlp needs a JS runtime); for age/login walls pass --cookies-from-browser chrome; "
                                   "or download the file in a browser and pass the local path",
                               doc="references/troubleshooting.md#yt-dlp")
        path = Path(str(data.get("path") or ""))
        if not args.dry_run and not path.is_file():
            raise InvalidInput("the link download produced no file", fix="retry the link or pass a local file")
        return {"input": raw, "kind": "url", "path": path, "data": data}
    p = Path(raw).expanduser()
    if not p.is_file():
        raise InvalidInput(f"not a file: {raw}", fix="pass an existing video file or a public link")
    data = ingest_local(p.resolve(), root)
    return {"input": raw, "kind": "local", "path": Path(str(data.get("path") or p.resolve())), "data": data}


def run_asr(root: Path, src: Path, lang: str, model: str, force: bool = False) -> tuple[dict, Path]:
    work = work_dir(root, f"p-{src.stem}")
    words_path = work / "words.json"
    asr_lang = {"hi": "hi", "hinglish": "hinglish", "en": "en", "none": "auto"}[lang]
    cmd = [sys.executable, str(Path(__file__).resolve().parent / "asr.py"), str(src),
           "--lang", asr_lang, "--model", model, "--project", str(root), "--json"]
    if force:
        cmd.append("--force")
    # asr.py takes the resource-guard lock itself for its own ffmpeg and model
    # work; launching it through run_cmd would hold the same lock in this
    # parent process and deadlock the child.
    import subprocess
    log("RUN asr: " + " ".join(str(c) for c in cmd))
    try:
        proc = subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace", timeout=36000)
        rc, out = proc.returncode, proc.stdout or ""
    except subprocess.TimeoutExpired:
        rc, out = 124, "asr timed out after 36000 s"
    note = None
    if rc not in (0, 2) or not words_path.is_file():
        transcript = read_json(words_path, {}) or {} if words_path.is_file() else {}
        failed, envelope = [], {}
        for line in reversed((out or "").splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    envelope = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue
        failed = [c.get("id") for c in (envelope.get("checks") or []) if c.get("status") == "fail"]
        if (failed == ["asr_no_holes"] and transcript.get("words")):
            # A raw long video has real pauses. asr_no_holes flags every gap over
            # 2.5 s as a possible decode hole; accept the transcript only when
            # every long word gap is measured silence in the source audio.
            from clipfind import energy_profile
            prof = energy_profile(src, float(transcript.get("duration") or 0) or 1e9, hop=0.5)
            words = transcript["words"]
            loud_gaps = []
            for a, b in zip(words, words[1:]):
                gap = float(b["s"]) - float(a["e"])
                if gap <= 2.5:
                    continue
                seg = prof[int((float(a["e"]) + 0.3) / 0.5): int((float(b["s"]) - 0.3) / 0.5)]
                seg = [v for v in seg if v > -80.0]
                if seg:
                    mean_db = sum(seg) / len(seg)
                    if mean_db > -40.0:
                        loud_gaps.append({"at": round(float(a["e"]), 2),
                                          "gap_s": round(gap, 2), "mean_db": round(mean_db, 1)})
            if not loud_gaps:
                note = ("ASR no-holes check flagged real silent pauses in the raw source "
                        "(measured below -40 dB); transcript accepted for clipping")
                log("WARN asr: " + note)
                return transcript, words_path, note
            raise InvalidInput(
                f"speech recognition left {len(loud_gaps)} gap(s) with audio: {loud_gaps[:3]}",
                fix="the transcript has a hole over real speech; retry with --asr-model medium or large-v3",
                doc="references/troubleshooting.md#asr")
        tail = (out or "").strip()[-500:]
        raise InvalidInput(f"speech recognition failed (exit {rc}): {tail}",
                           fix="check the audio is speech, or retry with --asr-model medium (small is fast, medium is more accurate)",
                           doc="references/troubleshooting.md#asr")
    if rc == 2:
        note = "the ASR stage finished with warnings (transcript kept)"
        log("WARN asr: " + note)
    return read_json(words_path, {}) or {}, words_path, note


# --------------------------------------------------------------------------
# ASS builders for hook title and end card
# --------------------------------------------------------------------------
def _tokens(text: str) -> list:
    return [t for t in re.split(r"\s+", str(text or "").strip()) if t]


def hook_ass_file(text: str, start: float, end: float, width: int, height: int,
                  style_name: str, lang: str, work: Path) -> Path:
    style = dict(load_preset(style_name if style_name not in ("none", "") else "shorts-pop"))
    style["size_pct"] = 0.058
    span = max(end - start, 0.4)
    toks = [_ass_escape(t) for t in (_tokens(text)[:10] or ["Clip"])]
    toks = [t for t in toks if t] or ["Clip"]
    step = span / len(toks)
    words = [{"w": t, "s": round(start + i * step, 3), "e": round(start + (i + 1) * step, 3)}
             for i, t in enumerate(toks)]
    max_chars = max(12, min(int(style.get("max_chars") or 26), 26))
    lines = normalize_lines(chunk_words(words, max_chars=max_chars, min_words=1, max_words=3))
    path = work / "hook.ass"
    path.write_text(build_ass(lines, width, height, style, "top", lang), encoding="utf-8", newline="\n")
    return path


def _ass_escape(text: str) -> str:
    return str(text or "").replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def end_card_ass_file(title: str, start: float, end: float, width: int, height: int,
                      style_name: str, lang: str, work: Path) -> Path:
    style = dict(load_preset(style_name if style_name not in ("none", "") else "shorts-pop"))
    res_x, res_y = width, height
    font_size = max(26, int(min(height * 0.050, width * 0.085)))
    sub_size = max(20, int(font_size * 0.62))
    accent = style.get("highlight") or "&H0000D7FF"
    white = style.get("primary") or "&H00FFFFFF"
    devanagari = bool(re.search(r"[\u0900-\u097F]", str(title or ""))) or lang in ("hi", "hinglish")
    font = "Noto Sans Devanagari" if devanagari else (style.get("font") or "Inter")
    follow = ("पूरा वीडियो देखें" if devanagari else "Watch the full video")
    t0, t1 = ass_ts(max(start, 0.0)), ass_ts(end)
    text = (f"{{\\an5\\pos({res_x // 2},{int(res_y * 0.56)})\\fad(200,220)}}"
            f"{_ass_escape(title)}")
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {res_x}", f"PlayResY: {res_y}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "YCbCr Matrix: TV.709", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Card,{font},{font_size},{white},{white},&H00101010,&H99000000,-1,0,0,0,100,100,0,0,3,26,0,5,40,40,0,1",
        f"Style: CardSub,{font},{sub_size},{accent},{accent},&H00101010,&H00000000,-1,0,0,0,100,100,0,0,1,3,1,5,40,40,0,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        f"Dialogue: 1,{t0},{t1},Card,,0,0,0,,{text}",
        f"Dialogue: 2,{t0},{t1},CardSub,,0,0,0,,{{\\an5\\pos({res_x // 2},{int(res_y * 0.56 + font_size * 1.35)})\\fad(200,220)}}{_ass_escape(follow)}",
    ]
    path = work / "endcard.ass"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


# --------------------------------------------------------------------------
# render one clip
# --------------------------------------------------------------------------
def _clip_words(words: list, start: float, end: float, wl: dict | None) -> tuple[list, list]:
    raw, masked = [], []
    for w in words:
        s, e = float(w.get("s", 0.0)), float(w.get("e", 0.0))
        if e <= start + 0.02 or s >= end - 0.02:
            continue
        rr = {"w": str(w.get("w", "")).strip(), "s": round(max(0.0, s - start), 3),
              "e": round(min(end - start, e - start), 3)}
        if not rr["w"]:
            continue
        raw.append(rr)
        tok = rr["w"]
        if wl:
            try:
                from _bleep import mask_token
                tok = mask_token(tok, wl) or tok
            except Exception:  # noqa: BLE001 - masking falls back to the raw word
                pass
        masked.append({"w": tok, "s": rr["s"], "e": rr["e"]})
    return raw, masked


def _crop_plan(faces: list, start: float, end: float, src_w: int, src_h: int,
               aspect: str, width: int, height: int) -> dict:
    src_ratio = src_w / max(src_h, 1)
    out_ratio = ASPECTS[aspect][0] / ASPECTS[aspect][1]
    if abs(src_ratio - out_ratio) < 0.02:
        return {"mode": "same-aspect", "chain": f"fps={FPS},scale={width}:{height}:flags=lanczos,setsar=1",
                "info": {"mode": "same-aspect", "crop_keep": 1.0, "faces": 0, "keyframes": 0}}
    clip_faces = []
    for f in faces or []:
        t = float(f[0])
        if start - 0.35 <= t <= end + 0.35:
            clip_faces.append((round(min(max(t - start, 0.0), end - start), 3), f[1], f[2], f[3]))
    kfs = keyframes_from_faces(clip_faces, FPS, src_w, src_h, aspect)
    if len(kfs) > EXPR_MAX_KEYFRAMES - 2:
        step = len(kfs) / (EXPR_MAX_KEYFRAMES - 2)
        picked = [kfs[min(len(kfs) - 1, int(i * step))] for i in range(EXPR_MAX_KEYFRAMES - 2)]
        picked[-1] = kfs[-1]
        kfs = picked
    # zoom_max=1.0: use the full-height 9:16 window (607x1080 from 1920x1080)
    # instead of a 1.25x punch-in. A face that fills 95% of the crop width leaves
    # no room for the smoothed camera lag, and the head looks cramped.
    cam = build_crop_expression(kfs, src_w, src_h, width, height, 1.0)
    keep = crop_keep_ratio(kfs, src_w, src_h)
    chain = (f"fps={FPS},crop={cam['w']}:{cam['h']}:x='{cam['x']}':y='{cam['y']}',"
             f"scale={width}:{height}:flags=lanczos,setsar=1")
    # The exact crop geometry (the path ffmpeg follows) and the tracked face
    # boxes let the gate prove the face stays inside the frame without depending
    # on a second face detection pass on the render.
    from reframe import crop_positions
    path = [[round(t, 3), round(x, 1), round(y, 1)]
            for t, x, y in crop_positions(kfs, src_w, src_h, cam["crop_w"], cam["crop_h"])]
    boxes = []
    for i, (t, cx, cy, size) in enumerate(clip_faces):
        if i % 3:
            continue
        half_w = 0.5 * float(size) * src_w
        half_h = 0.52 * float(size) * src_w
        cxp, cyp = float(cx) * src_w, float(cy) * src_h
        boxes.append([round(float(t), 3), round(cxp - half_w, 1), round(cyp - half_h, 1),
                      round(cxp + half_w, 1), round(cyp + half_h, 1)])
    return {"mode": "face-tracked" if clip_faces else "centre",
            "chain": chain,
            "info": {"mode": "face-tracked" if clip_faces else "centre",
                     "crop_keep": round(keep, 3), "faces": len(clip_faces), "keyframes": len(kfs),
                     "crop": {"w": int(cam["crop_w"]), "h": int(cam["crop_h"]),
                              "src_w": src_w, "src_h": src_h, "path": path},
                     "face_boxes": boxes}}


def render_clip(ctx: dict, clip: dict) -> dict:
    """Render one ranked clip directory: mp4, captions, meta, thumb, sheet."""
    root: Path = ctx["root"]
    out_dir: Path = ctx["out_dir"]
    src: Path = ctx["src"]
    answers: dict = ctx["answers"]
    probe: dict = ctx["probe"]
    transcript: dict = ctx["transcript"]
    wl: dict | None = ctx["wl"]
    faces: list = ctx["faces"]
    lib: dict = ctx["sfx_lib"]

    cid = int(clip["id"])
    start, end = float(clip["start"]), float(clip["end"])
    dur = round(end - start, 3)
    if dur < 0.5:
        raise InvalidInput(f"clip {cid} is too short ({dur}s)", fix="widen --min-len or use a longer source")
    aspect = answers["aspect"]
    width, height = ASPECTS[aspect]
    cdir = out_dir / f"clip-{cid:02d}"
    cdir.mkdir(parents=True, exist_ok=True)
    cwork = work_dir(root, f"clips-{ctx['key']}") / f"clip-{cid:02d}"
    cwork.mkdir(parents=True, exist_ok=True)
    mp4 = cdir / "clip.mp4"
    log(f"clip {cid}: rendering {start:.2f}-{end:.2f}s ({dur:.2f}s), {aspect} {width}x{height}")

    # ---- source audio slice (for bleep plan, loudness pass, gates)
    src_audio = cwork / "clip-source.wav"
    rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{start:.3f}",
                       "-t", f"{dur:.3f}", "-i", str(src), "-vn", "-ac", "2", "-ar", "48000",
                       "-c:a", "pcm_s16le", str(src_audio)], timeout=1800)
    if rc != 0 or not src_audio.is_file():
        raise InvalidInput(f"clip {cid}: could not read source audio: {out[-300:]}",
                           fix="check the source file has an audio stream")

    raw_words, masked_words = _clip_words(transcript.get("words") or [], start, end, wl)

    # ---- bleep plan (mutes + tins + caption mask)
    bleep_on = answers["bleep"] == "on"
    bleep_plan = {"hits": [], "wordlist_words": len(wl or {})}
    if bleep_on and wl:
        from bleep import build_plan
        bleep_plan = build_plan(root, src_audio, raw_words, ctx["wordlist"], cwork, target=TARGET_LUFS)
    hits = bleep_plan.get("hits") or []

    # ---- captions (word-level animated ASS, no box, ASCII digits)
    cap_on = answers["lang"] != "none" and answers["caption_style"] != "none"
    style_name = answers["caption_style"] if cap_on else "shorts-pop"
    style = dict(load_preset(style_name))
    lang_hi = answers["lang"] in ("hi", "hinglish")
    ass_path = cdir / "captions.ass"
    srt_path = cdir / "captions.srt"
    n_lines = 0
    if cap_on and masked_words:
        font_px = caption_font_px(width, height, float(style["size_pct"]))
        max_chars = max(12, min(int(style.get("max_chars") or 30), chars_per_line(width, font_px)))
        lines = chunk_words(masked_words, max_chars=max_chars, min_words=1,
                            max_words=int(style.get("max_words") or 4))
        lines = normalize_lines(lines)
        n_lines = len(lines)
        ass_path.write_text(build_ass(lines, width, height, style, "bottom",
                                      "hi" if lang_hi else "en"), encoding="utf-8", newline="\n")
        srt_path.write_text(to_srt(lines), encoding="utf-8", newline="\n")
    elif not cap_on:
        for p in (ass_path, srt_path):
            if p.exists():
                p.unlink()

    # ---- hook title in the first seconds (same language as the video)
    hook_info = {"enabled": False}
    hook_path = None
    if dur >= 4.0:
        h_start = 0.05
        h_end = round(min(h_start + max(1.6, min(2.6, dur * 0.14)), 3.0, dur - 0.4), 3)
        title = str(clip.get("hook_title") or "").strip() or " ".join(
            w["w"] for w in raw_words[:6])
        title = title[:60]
        if h_end - h_start >= 1.2 and title:
            hook_lang = "hi" if (lang_hi or re.search(r"[\u0900-\u097F]", title)) else "en"
            hook_path = hook_ass_file(title, h_start, h_end, width, height, style_name,
                                      hook_lang, cwork)
            hook_info = {"enabled": True, "start": h_start, "end": h_end,
                         "text": title, "ass": str(hook_path), "language": hook_lang}

    # ---- optional end card
    end_info = {"enabled": False}
    end_path = None
    if answers["end_card"] == "on" and dur >= 12.0:
        e_start = round(dur - 1.8, 3)
        title = str(clip.get("hook_title") or "").strip() or " ".join(w["w"] for w in raw_words[:5])
        if title:
            end_path = end_card_ass_file(title, e_start, dur, width, height, style_name,
                                         answers["lang"], cwork)
            end_info = {"enabled": True, "start": e_start, "end": dur, "text": title,
                        "ass": str(end_path)}
    elif answers["end_card"] == "on":
        end_info = {"enabled": False, "note": f"clip is {dur:.1f}s (< 12s): no end card"}

    # ---- grade
    grade_on = answers["grade"] != "none" and answers["grade_look"] not in ("none", "")
    look = answers["grade_look"] if grade_on else "none"
    g_chain = look_chain(grade_spec({"look": look})) if grade_on else ""

    # ---- virtual camera crop
    src_w, src_h = int(probe.get("width") or 1920), int(probe.get("height") or 1080)
    crop = _crop_plan(faces, start, end, src_w, src_h, aspect, width, height)
    v_chain = crop["chain"]
    if g_chain:
        v_chain += "," + g_chain
    if cap_on and ass_path.is_file():
        v_chain += f",subtitles={filter_path(ass_path)}"
    if hook_path and hook_path.is_file():
        v_chain += f",subtitles={filter_path(hook_path)}"
    if end_path and end_path.is_file():
        v_chain += f",subtitles={filter_path(end_path)}"
    v_chain += ",format=yuv420p"

    # ---- audio chain: clean voice, two-pass loudnorm, bleep mutes, fades
    base_chain = build_chain(denoise=True, dehum=True, deess=True, highpass=80,
                             normalize=True, loudness=TARGET_LUFS, true_peak=LOUDNORM_TP)
    rc, meas_out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info",
                            "-i", str(src_audio), "-map", "0:a:0",
                            "-af", base_chain + ":print_format=json", "-f", "null", "-"], timeout=600)
    measured = parse_loudnorm(meas_out or "")
    chain2 = build_chain(denoise=True, dehum=True, deess=True, highpass=80,
                         normalize=True, loudness=TARGET_LUFS, true_peak=LOUDNORM_TP,
                         measured=measured if measured.get("input_i") is not None else None)
    chain2 = (f"{chain2},aresample=48000,apad=whole_dur={dur:.3f},"
              f"atrim=start=0:end={dur:.3f},afade=t=in:st=0:d=0.03")
    mutes = [h for h in hits if h.get("mute")]
    if mutes:
        rules = [f"volume=enable='between(t,{float(h['mute'][0]):.3f},{float(h['mute'][1]):.3f})':volume=0"
                 for h in mutes]
        chain2 += "," + ",".join(rules)

    # ---- mix items: bleep tins + SFX only on the hook title and end card
    mix_items = []
    sfx_events = []
    for h in hits:
        beep = h.get("beep") or {}
        if beep.get("file") and beep.get("at") is not None:
            mix_items.append({"type": "tin", "time": float(beep["at"]),
                              "gain_db": float(beep.get("gain_db", 0.0)),
                              "path": str(beep["file"]), "reason": "sensitive word bleep"})
    if answers["sfx"] == "on":
        events = []
        if hook_info.get("enabled"):
            events.append({"at": round(hook_info["start"] + 0.12, 3), "sound": "pop",
                           "reason": "hook title appears"})
        if end_info.get("enabled") and end_info.get("start") is not None:
            events.append({"at": round(float(end_info["start"]) + 0.05, 3), "sound": "chime",
                           "reason": "end card appears"})
        for ev in events:
            path = lib.get(ev["sound"]) if lib else None
            if not path or not str(path).lower().endswith(".wav"):
                continue
            mix_items.append({"type": ev["sound"], "time": ev["at"], "gain_db": -9.0,
                              "path": str(path), "reason": ev["reason"]})
            sfx_events.append({"type": ev["sound"], "at": ev["at"], "reason": ev["reason"],
                               "gain_db": -9.0})

    # ---- local music bed (ducked under the voice)
    bed = None
    music_info = {"applied": False}
    music_db = MUSIC_DB
    if answers["music"] == "on":
        try:
            from _music import generate_bed
            mi = ctx.get("bed_info")
            if mi and Path(mi.get("bed", "")).is_file():
                bed = Path(mi["bed"])
            else:
                bed_path = work_dir(root, f"clips-{ctx['key']}") / "music-bed.wav"
                mi = generate_bed(bed_path, max(dur, ctx.get("max_clip_dur", dur)))
                if mi:
                    ctx["bed_info"] = mi
                    bed = Path(mi["bed"])
            if bed:
                music_db = round(bed_gain(bed, TARGET_LUFS, MUSIC_DB), 2)
                music_info = {"applied": True, "bed": str(bed), "music_db": music_db,
                              "method": (mi or {}).get("method")}
        except Exception as exc:  # noqa: BLE001 - no music is better than a failed render
            music_info = {"applied": False, "note": f"music bed skipped: {str(exc)[:120]}"}
            log(f"WARN clip {cid}: music bed skipped: {str(exc)[:160]}")

    tp_lin = min(0.99, 10 ** (LIMIT_TP / 20.0))
    extra = []
    if bed:
        extra += ["-stream_loop", "-1", "-i", str(bed)]
    for item in mix_items:
        extra += ["-i", item["path"]]
    if bed or mix_items:
        a_graph = extras_graph(chain2, mix_items, tp_lin, music_db, music=bool(bed), fade_end=dur)
    else:
        a_graph = f"[0:a]{chain2},afade=t=out:st={max(dur - 0.08, 0.0):.3f}:d=0.08[a]"
    script = cwork / "clip.filter"
    script.write_text(f"[0:v]{v_chain}[v];\n{a_graph}\n", encoding="utf-8", newline="\n")

    dev = ctx["dev"]
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y",
           "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src), *extra,
           filter_script_flag(), str(script),
           "-map", "[v]", "-map", "[a]", *encoder_args(dev["encoder"], 21), "-pix_fmt", "yuv420p",
           "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-movflags", "+faststart", "-t", f"{dur:.3f}", str(mp4)]
    rc, out = run_cmd(cmd, timeout=7200)
    if rc != 0 or not mp4.is_file():
        raise InvalidInput(f"clip {cid} render failed: {(out or '')[-600:]}",
                           fix="re-run with --list-only and one clip, or check the log above")

    # ---- thumbnail + contact sheet (9 frames)
    thumb = cdir / "thumb.jpg"
    run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{min(1.0, dur / 3):.3f}",
             "-i", str(mp4), "-frames:v", "1", "-vf", "scale=720:-2", "-q:v", "3", str(thumb)],
            timeout=300)
    sheet = cdir / "sheet.jpg"
    step = max(dur / 10.0, 0.2)
    run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(mp4),
             "-vf", f"fps=1/{step:.3f},scale=320:-2,tile=3x3", "-frames:v", "1", "-q:v", "3",
             str(sheet)], timeout=600)

    # ---- metadata json
    tb = time.gmtime
    def _tc(sec: float) -> str:
        sec = max(float(sec), 0.0)
        ms = int(round((sec - int(sec)) * 1000))
        h, rem = divmod(int(sec), 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"
    meta = {
        "schema": 1,
        "clip": cid,
        "source": {"input": ctx["source_input"], "kind": ctx["source_kind"], "path": str(src),
                   "duration_s": round(float(probe.get("duration") or 0), 3),
                   "width": src_w, "height": src_h, "fps": probe.get("fps")},
        "start": round(start, 3), "end": round(end, 3), "start_tc": _tc(start), "end_tc": _tc(end),
        "duration": dur,
        "score": clip.get("score"), "signals": clip.get("signals"),
        "hook_title": clip.get("hook_title", ""), "reason": clip.get("reason", ""),
        "platform": {"aspect": aspect, "width": width, "height": height, "fps": FPS,
                     "loudness_lufs": TARGET_LUFS, "true_peak_target": LIMIT_TP},
        "options": {k: answers[k] for k in ("aspect", "lang", "caption_style", "grade",
                                            "grade_look", "bleep", "music", "sfx", "end_card")},
        "grade": {"look": look if grade_on else "none", "applied": bool(grade_on)},
        "camera": crop["info"],
        "hook": hook_info,
        "end_card": end_info,
        "captions": {"enabled": bool(cap_on), "language": answers["lang"],
                     "style": style_name if cap_on else "none", "lines": n_lines,
                     "srt": str(srt_path) if cap_on and srt_path.is_file() else None,
                     "ass": str(ass_path) if cap_on and ass_path.is_file() else None},
        "bleep": {"enabled": bleep_on, "wordlist_words": len(wl or {}), "hits": hits,
                  "beeps": len(hits), "muted": len(mutes),
                  "root": str(root)},
        "music": music_info,
        "sfx": {"enabled": answers["sfx"] == "on", "events": sfx_events,
                "rule": "only the hook title and the end card carry an effect"},
        "broll": {"applied": False, "note": "b-roll behind the presenter is not inserted in clip renders"},
        "transcript": " ".join(w["w"] for w in raw_words)[:3000],
        "files": {"clip": str(mp4), "thumb": str(thumb), "sheet": str(sheet),
                  "srt": str(srt_path) if srt_path.is_file() else None,
                  "ass": str(ass_path) if ass_path.is_file() else None,
                  "meta": str(cdir / "meta.json")},
        "note": "clip strength from measured transcript and audio signals, not a virality prediction",
    }
    write_json(cdir / "meta.json", meta)
    log(f"clip {cid}: done -> {mp4}")
    return {"id": cid, "dir": str(cdir), "mp4": str(mp4), "meta": meta,
            "srt": str(srt_path) if srt_path.is_file() else None,
            "ass": str(ass_path) if ass_path.is_file() else None,
            "thumb": str(thumb), "sheet": str(sheet), "src_audio": str(src_audio),
            "clip_words": masked_words}


# --------------------------------------------------------------------------
# grade previews
# --------------------------------------------------------------------------
def grade_previews(src: Path, clip: dict, aspect: str, out_dir: Path) -> list:
    width, height = ASPECTS[aspect]
    prev_dir = out_dir / "grade-previews"
    prev_dir.mkdir(parents=True, exist_ok=True)
    t = float(clip["start"]) + min(1.0, float(clip["duration"]) / 2.0)
    files = []
    for look in PREVIEW_LOOKS:
        chain = (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                 f"crop={width}:{height}," + look_chain(grade_spec({"look": look})))
        p = prev_dir / f"grade-{look}.jpg"
        rc, _out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{t:.3f}",
                            "-i", str(src), "-frames:v", "1", "-vf", chain, "-q:v", "3", str(p)],
                           timeout=300)
        if rc == 0 and p.is_file():
            files.append({"look": look, "path": str(p)})
    return files


# --------------------------------------------------------------------------
# main flow
# --------------------------------------------------------------------------
def run(args) -> int:
    src_key = source_key(args.source)
    root = clip_root(args)
    can_prompt = bool(sys.stdin.isatty()) and not args.yes and not args.json
    out_dir = Path(args.out).expanduser().resolve() if getattr(args, "out", None) else (root / "clips")

    with stage("clip", args) as run_ctx:
        ensure_edit(root, job="clip", source=str(args.source))
        answers = resolve_answers(args, can_prompt)
        for key, text, default in QUESTIONS:
            log(f"answer {key}: {answers.get(key)!r} (default {default})")
        out_dir.mkdir(parents=True, exist_ok=True)
        clip_json = out_dir / "clip.json"
        write_json(clip_json, {"schema": 1, "source": str(args.source), "answers": answers,
                               "created": time.strftime("%Y-%m-%dT%H:%M:%S")})

        src_info = resolve_source(args, root, run_ctx)
        src: Path = src_info["path"]
        state = ensure_edit(root, job="clip", source=str(args.source))
        record_stage(root, state, "ingest", str(src) if src.is_file() else None,
                     source=str(args.source), kind=src_info["kind"])
        if args.dry_run:
            run_ctx.ok(output=str(clip_json), artifacts=[str(clip_json)],
                       next_cmd=f'forge clip "{src_info["input"]}" --answers "{clip_json}" --go')
            return 0

        probe = source_duration_probe(src)
        duration = float(probe.get("duration") or 0)
        if not probe.get("has_audio"):
            raise InvalidInput("the source has no audio track; clipping needs speech to find highlights",
                               fix="use a video with speech audio")
        if duration < 6.0:
            raise InvalidInput(f"the source is only {duration:.1f}s long; one clip needs at least 6s of speech",
                               fix="use a longer video (the clip length range is "
                                   f"{answers['min_len']:g}-{answers['max_len']:g}s)")
        log(f"source: {src} ({duration:.1f}s, {probe.get('width')}x{probe.get('height')}, "
            f"{probe.get('fps')} fps)")

        transcript, words_path, asr_note = run_asr(root, src, answers["lang"], args.asr_model,
                                                   force=bool(getattr(args, "force", False)))
        if asr_note:
            run_ctx.warn(f"ASR: {asr_note}; review the captions in the clips")
        words = transcript.get("words") or []
        if not words:
            raise InvalidInput("speech recognition returned no words; cannot find highlights",
                               fix="check the audio is speech, or retry with --asr-model small")
        record_stage(root, state, "asr", str(words_path), words=len(words))
        profile = energy_profile(src, duration, hop=0.5)
        payload = find_highlights(transcript, duration, {
            "len": [answers["min_len"], answers["max_len"]], "count": answers["count"],
            "topic": answers["topic"], "lang": answers["lang"]}, profile=profile, hop=0.5)
        clips = payload.get("clips") or []
        if not clips:
            raise InvalidInput(payload.get("shortfall") or "no highlight window fits the requested range",
                               fix="widen --min-len/--max-len, lower --count, or use a longer source",
                               doc="references/clipping.md")
        if payload.get("shortfall"):
            run_ctx.warn(payload["shortfall"])

        manifest = {
            "schema": 1, "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "source": {"input": src_info["input"], "kind": src_info["kind"], "path": str(src),
                       "duration_s": round(duration, 3), "width": probe.get("width"),
                       "height": probe.get("height"), "fps": probe.get("fps")},
            "answers": answers, "transcript": str(words_path),
            "requested": answers["count"], "len": [answers["min_len"], answers["max_len"]],
            "ranked": clips, "shortfall": payload.get("shortfall"),
            "words": payload.get("words"), "sentences": payload.get("sentences"),
            "windows_scored": payload.get("windows_scored"),
            "note": payload.get("note"),
        }
        write_json(out_dir / "clips.json", manifest)
        record_stage(root, state, "clipfind", str(out_dir / "clips.json"), clips=len(clips))

        if not args.json:
            print("\nRanked clips (highest score first):", flush=True)
            print(ranked_table(payload), flush=True)
            for c in clips:
                print(f"  {c['id']}. {c['start']:.2f}-{c['end']:.2f}s ({c['duration']:.1f}s) "
                      f"score {c['score']:.2f} | {c['hook_title']}", flush=True)
            if payload.get("shortfall"):
                print(f"  NOTE: {payload['shortfall']}", flush=True)

        # grade choice: optional 3-preview pick or skip (editing intake flow)
        if answers["grade"] == "choose":
            previews = grade_previews(src, clips[0], answers["aspect"], out_dir) if can_prompt else []
            if can_prompt:
                print("\nGrade previews (view them, then pick):", flush=True)
                for i, p in enumerate(previews, 1):
                    print(f"  {i}. {p['look']}: {p['path']}", flush=True)
                ans = _ask("Pick grade look (number or name, 'skip' = no grade, Enter = cool-cinematic)",
                           "cool-cinematic").strip().lower()
                if ans in ("skip", "none", "0"):
                    answers["grade"] = "none"
                    answers["grade_look"] = "none"
                else:
                    pick = None
                    if ans.isdigit() and 1 <= int(ans) <= len(previews):
                        pick = previews[int(ans) - 1]["look"]
                    elif ans in PREVIEW_LOOKS:
                        pick = ans
                    answers["grade_look"] = pick or "cool-cinematic"
                    answers["grade"] = answers["grade_look"]
            else:
                answers["grade"] = "cool-cinematic"
                answers["grade_look"] = "cool-cinematic"
                run_ctx.warn("grade=choose without an interactive pick: using cool-cinematic")
            write_json(clip_json, {"schema": 1, "source": str(args.source), "answers": answers,
                                   "created": manifest["created"]})
            manifest["answers"] = answers

        repeat_cmd = f'forge clip "{src_info["input"]}" --answers "{clip_json}" --go'
        if getattr(args, "list_only", False):
            run_ctx.ok(output=str(out_dir / "clips.json"),
                       artifacts=[str(out_dir / "clips.json"), str(clip_json)],
                       next_cmd=repeat_cmd)
            return 0
        if not getattr(args, "go", False) and not args.yes:
            go = can_prompt
            if can_prompt:
                try:
                    ans = input(f"\nRender all {len(clips)} ranked clip(s)? [Y/n]: ").strip().lower()
                except EOFError:
                    ans = "n"
                go = not ans.startswith("n")
            if not go:
                if not args.json:
                    print("Not rendered. Ranked list saved. To render the full set:\n  " + repeat_cmd,
                          flush=True)
                run_ctx.ok(output=str(out_dir / "clips.json"),
                           artifacts=[str(out_dir / "clips.json"), str(clip_json)],
                           next_cmd=repeat_cmd)
                return 0

        # ---- render every ranked clip
        caps = capabilities(root)
        dev = device_plan(args.device, caps)
        run_ctx.device = dev["resolved"]
        wl = None
        wordlist = wordlist_file(root)
        if answers["bleep"] == "on":
            from _bleep import load_words
            wl = load_words(wordlist) or {}
            if not wl:
                run_ctx.warn("bleep is on but the word list is empty; add words to styles/wordlist/badwords.txt")
            log(f"bleep: {len(wl)} wordlist entries from {wordlist}")
        faces = []
        src_ratio = int(probe.get("width") or 0) / max(int(probe.get("height") or 1), 1)
        out_ratio = ASPECTS[answers["aspect"]][0] / ASPECTS[answers["aspect"]][1]
        if abs(src_ratio - out_ratio) >= 0.02:
            faces = track_faces(src, float(probe.get("fps") or 30.0))
            log(f"face track: {len(faces)} samples over {duration:.1f}s")
            write_json(work_dir(root, f"p-{src.stem}") / "faces.json",
                       {"faces": [list(f) for f in faces], "fps": probe.get("fps")})
        sfx_lib = {}
        if answers["sfx"] == "on":
            from sfx import ensure_library
            # root=None keeps the library purely local (synth recipes, no download)
            sfx_lib = ensure_library(work_dir(root, "sfx"), root=None) or {}

        ctx = {"root": root, "out_dir": out_dir, "src": src, "answers": answers, "probe": probe,
               "transcript": transcript, "wl": wl, "wordlist": wordlist, "faces": faces,
               "sfx_lib": sfx_lib,
               "dev": dev, "key": src_key, "source_input": src_info["input"],
               "source_kind": src_info["kind"],
               "max_clip_dur": max(float(c["duration"]) for c in clips)}
        rendered_all, rendered_manifest = [], []
        for clip in clips:
            res = render_clip(ctx, clip)
            rendered_all.append(res)
            rendered_manifest.append({
                "id": res["id"], "dir": res["dir"], "clip": res["mp4"],
                "meta": str(Path(res["dir"]) / "meta.json"), "thumb": res["thumb"],
                "sheet": res["sheet"], "srt": res["srt"], "ass": res["ass"],
                "start": clip["start"], "end": clip["end"], "duration": clip["duration"],
                "score": clip["score"], "hook_title": clip["hook_title"],
                "reason": clip["reason"]})
            run_ctx.add_check(f"clip_{res['id']}_rendered", "pass",
                              {"clip": res["mp4"], "duration": clip["duration"]}, "clip rendered")

        # ---- clipping gates on the real files
        gate_report = evaluate_gates({"requested": answers["count"], "shortfall": payload.get("shortfall")},
                                     rendered_all, words, answers, {"path": str(src)})
        gate_report.update({
            "source": {"input": src_info["input"], "kind": src_info["kind"], "path": str(src)},
            "answers": answers, "created": time.strftime("%Y-%m-%dT%H:%M:%S")})
        check_json = out_dir / "check.json"
        write_json(check_json, gate_report)
        for g in gate_report["gates"]:
            run_ctx.add_check(g["id"], g["status"], g["value"], g["target"])

        manifest.update({
            "rendered": rendered_manifest,
            "outputs": {"clips_dir": str(out_dir), "clips_json": str(out_dir / "clips.json"),
                        "check": str(check_json), "answers": str(clip_json)},
            "gate_summary": gate_report["counts"],
        })
        write_json(out_dir / "clips.json", manifest)
        record_stage(root, state, "check", str(check_json),
                     status=gate_report["status"], counts=gate_report["counts"],
                     out=str(out_dir), clips=[r["mp4"] for r in rendered_all])

        if not args.json:
            print("\nClipping gates:", flush=True)
            print(format_report(gate_report), flush=True)
            print("\nOutputs:", flush=True)
            print(f"  folder: {out_dir}", flush=True)
            for r in rendered_manifest:
                print(f"  clip {r['id']:02d}: {r['clip']}", flush=True)
                for key in ("srt", "ass", "meta", "thumb", "sheet"):
                    if r.get(key):
                        print(f"    {key}: {r[key]}", flush=True)
            print(f"  manifest: {out_dir / 'clips.json'}", flush=True)
            print(f"  gates:    {check_json}", flush=True)
        run_ctx.ok(output=str(out_dir / "clips.json"), artifacts=[str(check_json), str(out_dir / "clips.json")]
                   + [r["mp4"] for r in rendered_all],
                   next_cmd="view the clip thumbnails/sheets, then report the gate summary")
    return 0


# --------------------------------------------------------------------------
# argparse
# --------------------------------------------------------------------------
def add_clip_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("source", help="local video file path or public video link")
    parser.add_argument("--aspect", default=None, choices=sorted(ASPECTS), help="target platform aspect")
    parser.add_argument("--count", type=int, default=None, help="number of clips wanted (1-12)")
    parser.add_argument("--min-len", dest="min_len", type=float, default=None, help="shortest clip in seconds (default 20)")
    parser.add_argument("--max-len", dest="max_len", type=float, default=None, help="longest clip in seconds (default 60)")
    parser.add_argument("--lang", default=None, choices=["hi", "hinglish", "en", "none"],
                        help="caption language, or none for no captions")
    parser.add_argument("--caption-style", dest="caption_style", default=None, help="caption style preset or none")
    parser.add_argument("--grade", default=None, help="colour grade look, 'choose' for 3 previews, or none")
    parser.add_argument("--grade-look", dest="grade_look", default=None, help="look used when --grade choose is non-interactive")
    parser.add_argument("--bleep", default=None, choices=["on", "off"], help="sensitive-word bleep + caption mask")
    parser.add_argument("--topic", default=None, help="optional focus topic / keywords, comma separated")
    parser.add_argument("--music", default=None, choices=["on", "off"], help="local generated music bed under the voice")
    parser.add_argument("--sfx", default=None, choices=["on", "off"], help="SFX on hook title and end card only")
    parser.add_argument("--end-card", dest="end_card", default=None, choices=["on", "off"], help="end card on the last seconds")
    parser.add_argument("--broll", default=None, help="local b-roll folder path (empty = none)")
    parser.add_argument("--answers", default=None, help="clip.json from a previous run: repeat it exactly")
    parser.add_argument("--asr-model", dest="asr_model", default="small",
                        choices=["tiny", "base", "small", "medium", "large-v3"],
                        help="ASR model for clipping (default small: fast on CPU)")
    parser.add_argument("--out", default=None, help="output folder for the clip set (default <root>/clips)")
    parser.add_argument("--list-only", action="store_true", help="print the ranked list, render nothing")
    parser.add_argument("--go", action="store_true", help="render the ranked set without the confirm prompt")
    parser.add_argument("--yes", action="store_true", help="accept the defaults and render, no questions")
    parser.add_argument("--no-ask", dest="no_ask", action="store_true", help="do not ask questions; use flags and defaults")
    parser.add_argument("--force", action="store_true", help="re-run ASR and rebuild cached work")
    parser.add_argument("--acknowledge-rights", dest="acknowledge_rights", action="store_true",
                        help="required for a link: you own the media or may reuse it")
    parser.add_argument("--cookies-from-browser", dest="cookies_from_browser", default=None,
                        choices=["chrome", "firefox", "edge", "safari", "brave"])
    parser.add_argument("--max-height", dest="max_height", type=int, default=1080)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="forge clip", description="Clip a long video or link into short clips")
    add_common(parser)
    add_clip_args(parser)
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - script entry mirrors _contract envelope
        from _contract import SkillError
        if isinstance(exc, SkillError):
            print(json.dumps(exc.as_dict(), ensure_ascii=False))
            sys.exit(exc.exit_code)
        raise
