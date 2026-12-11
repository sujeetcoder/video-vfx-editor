#!/usr/bin/env python3
"""Quality gates: PASS / WARN / FAIL with one fix suggestion per failure.

    python scripts/check.py out.mp4 --json
    python scripts/check.py edit/out/run-*/ --json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, project_root,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir)

DEFAULT_GATES = {
    "loudness_tolerance": 1.0,
    "true_peak_max": -1.0,
    "blackdetect_min": 0.15,
    "freezedetect_min": 2.0,
    "caption_max_chars": 32,
    "hook_within": 1.5,
    "crop_keep_min": 0.55,
}


def parse_blackdetect(text: str) -> list:
    out, start = [], None
    for line in text.splitlines():
        m = re.search(r"black_start:\s*([\d.]+)", line)
        if m:
            start = float(m.group(1))
        m = re.search(r"black_end:\s*([\d.]+)\s*\|\s*black_duration:\s*([\d.]+)", line)
        if m and start is not None:
            out.append({"start": start, "end": float(m.group(1)), "duration": float(m.group(2))})
            start = None
    return out


def parse_freezedetect(text: str) -> list:
    out, start = [], None
    for line in text.splitlines():
        m = re.search(r"freeze_start:\s*([\d.]+)", line)
        if m:
            start = float(m.group(1))
        m = re.search(r"freeze_duration:\s*([\d.]+)", line)
        if m and start is not None:
            out.append({"start": start, "duration": float(m.group(1))})
            start = None
    return out


def evaluate(info: dict, loud: dict, black: list, freeze: list, caption_report: dict,
             plan: dict, sidecar: dict) -> list:
    gates = dict(DEFAULT_GATES)
    gates.update((plan.get("gates") or {}))
    checks = []

    def add(cid, ok, value, target, fix=None, warn_only=False):
        checks.append({"id": cid, "status": "pass" if ok else ("warn" if warn_only else "fail"),
                       "value": value, "target": target, "fix": None if ok else fix})

    add("duration", info.get("duration", 0) > 0, info.get("duration"), "> 0 s",
        "the render produced an empty file — read the FFmpeg log")
    out_cfg = plan.get("output") or {}
    if out_cfg.get("width"):
        add("resolution", info.get("width") == out_cfg["width"] and info.get("height") == out_cfg["height"],
            f"{info.get('width')}x{info.get('height')}", f"{out_cfg['width']}x{out_cfg['height']}",
            "re-run export.py with the planned --preset")
    if out_cfg.get("fps"):
        add("fps", abs(float(info.get("fps") or 0) - float(out_cfg["fps"])) < 0.05,
            info.get("fps"), out_cfg["fps"], "re-encode with the planned fps (export.py does this)")
    add("audio_present", bool(info.get("audio")), len(info.get("audio") or []), ">= 1 stream",
        "the source may be silent — run audio.py with a music bed or check the input")
    target = float(out_cfg.get("loudness", -14.0))
    tol = float(gates["loudness_tolerance"])
    if loud.get("integrated_lufs") is not None:
        add("loudness", abs(loud["integrated_lufs"] - target) <= tol, loud["integrated_lufs"],
            f"{target}±{tol} LUFS", f"re-run audio.py with --loudness {target}")
    if loud.get("true_peak_db") is not None:
        tp_max = float(gates["true_peak_max"])
        add("true_peak", loud["true_peak_db"] <= tp_max + 0.01, loud["true_peak_db"],
            f"<= {tp_max} dBTP", "re-run audio.py; it aims 0.8 dB under the plan ceiling for AAC")
    long_black = [b for b in black if b["duration"] > max(float(gates["blackdetect_min"]), 0.5)]
    add("black_frames", not long_black, len(long_black), "0 black runs > 0.5 s",
        "a cut landed on black; adjust the cut padding", warn_only=True)
    long_freeze = [f for f in freeze if f["duration"] > float(gates["freezedetect_min"])]
    add("freeze_frames", not long_freeze, len(long_freeze), "0 freezes",
        "a still frame was held too long; trim the shot", warn_only=True)
    if caption_report:
        add("captions", caption_report.get("max_chars", 0) <= gates["caption_max_chars"],
            caption_report.get("max_chars"), f"<= {gates['caption_max_chars']} chars",
            "reduce --max-chars in caption.py")
        add("caption_tail", caption_report.get("last_end", 0) <= info.get("duration", 0) + 0.05,
            caption_report.get("last_end"), "inside the video",
            "the last caption outlives the video; re-run caption.py on the cut")
    elif (plan.get("captions") or {}).get("enabled"):
        # Captions were planned and cannot be found: report it, never skip quietly.
        add("captions_missing", False, "no srt", "captions verifiable",
            "run caption.py on the cut so check.py has captions to measure")
    if sidecar.get("clip"):
        clip = sidecar["clip"]
        add("clip_hook", float(clip.get("hook_offset", 99)) <= float(gates["hook_within"]),
            clip.get("hook_offset"), f"<= {gates['hook_within']} s",
            "pick a window that opens on the hook line")
        add("clip_sentence_start", bool(clip.get("starts_clean", True)), clip.get("starts_clean"),
            "starts at a sentence", "snap the window to the previous sentence boundary")
        add("clip_crop", float(clip.get("crop_keep", 1.0)) >= float(gates["crop_keep_min"]),
            clip.get("crop_keep"), f">= {gates['crop_keep_min']} of the subject",
            "switch reframe --layout contain for this clip")
    style_name = (plan.get("style") or {}).get("name")
    style_path = (plan.get("style") or {}).get("profile")
    if style_name and style_path and Path(style_path).is_file() and sidecar.get("measured"):
        style = read_json(style_path, {}) or {}
        rhythm = (style.get("rhythm") or {})
        expected = rhythm.get("cut_rhythm")
        actual = sidecar["measured"].get("cut_rhythm")
        if expected and actual:
            dev = abs(float(actual) - float(expected))
            add("style_rhythm", dev <= float(rhythm.get("tolerance", 0.8)), actual,
                f"{expected}±{rhythm.get('tolerance', 0.8)} cuts/10s",
                f"style '{style_name}' expects a different cut rhythm")
    return checks


def report_gates(state: dict, duration: float) -> list:
    """Gates that come from the stage reports: transitions and sound design."""
    out = []
    art = state.get("artifacts") or {}

    def sidecar(key: str) -> dict:
        path = art.get(key)
        if not path:
            return {}
        # transitions.json / sfx-plan.json sit beside the render, named after the stage
        base = Path(path)
        for cand in (base.with_name(f"{key}.json"), base.with_name(f"{key}-plan.json"),
                     base.with_suffix(".json")):
            if cand.is_file():
                return read_json(cand, {})
        return {}

    tr = sidecar("transitions")
    if tr:
        used, longest = int(tr.get("count_used") or 0), float(tr.get("longest") or 0.0)
        window = tr.get("window") or {}
        limit = float(tr.get("max_len") or 0.4)
        out.append({"id": "transition_count", "status": "pass", "value": used,
                    "target": f"{tr.get('count_cuts')} cuts reviewed", "fix": None})
        out.append({"id": "transition_length", "status": "pass" if longest <= limit + 1e-6 else "fail",
                    "value": longest, "target": f"<= {limit} s",
                    "fix": None if longest <= limit else "shorten --max-len in transitions.py"})
        for key, label in (("black", "transition_black"), ("frozen", "transition_freeze")):
            v = int(window.get(key) or 0)
            out.append({"id": label, "status": "pass" if v == 0 else "fail", "value": v,
                        "target": "0 frames",
                        "fix": None if v == 0 else "the blend lands on a still or black frame; change the transition type"})

    sfx = sidecar("sfx")
    if sfx:
        places = sfx.get("placements") or []
        from sfx import density  # local import: keep check.py usable without the planner
        stat = density(places, duration)
        out.append({"id": "sfx_count", "status": "pass" if stat["ok"] else "warn",
                    "value": stat["count"],
                    "target": f">= {stat['min_required']} (1 per 10 s)",
                    "fix": None if stat["ok"] else "add cut or pause cues in the plan"})
        out.append({"id": "sfx_density", "status": "pass" if stat["ok"] else "warn",
                    "value": stat["seconds_per_sfx"], "target": "<= 10 s between effects",
                    "fix": None})
    return out


FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "hindi_30_words.json"


def norm_tokens(text: str) -> list:
    """Comparable words: no punctuation, no extra spaces, lower case."""
    cleaned = re.sub(r"[^\w\u0900-\u097f ]+", " ", str(text or "").lower())
    return [t for t in cleaned.split() if t]


def word_accuracy(ref: list, hyp: list) -> dict:
    """1 - word error rate against the ground truth."""
    if not ref:
        return {"accuracy": 0.0, "errors": 0, "ref": 0}
    prev = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b)))
        prev = cur
    errors = prev[-1]
    return {"accuracy": round(max(0.0, 1 - errors / len(ref)), 3), "errors": errors,
            "ref": len(ref)}


def accuracy_gate(state: dict) -> list:
    """Compare the transcript's first words with the stored ground truth."""
    if not FIXTURE.is_file():
        return [{"id": "caption_word_accuracy", "status": "warn", "value": "no fixture",
                 "target": str(FIXTURE), "fix": "add tests/fixtures/hindi_30_words.json"}]
    fixture = read_json(FIXTURE, {})
    ref = norm_tokens(" ".join(fixture.get("words") or []))
    asr_path = (state.get("artifacts") or {}).get("asr")
    transcript = read_json(Path(asr_path), {}) if asr_path and Path(asr_path).is_file() else {}
    hyp = norm_tokens(" ".join(str(w.get("w", "")) for w in (transcript.get("words") or [])[:len(ref)]))
    if not hyp:
        return [{"id": "caption_word_accuracy", "status": "warn", "value": 0.0,
                 "target": ">= 0.80", "fix": "run asr.py first"}]
    result = word_accuracy(ref, hyp)
    target = float(fixture.get("pass_min_accuracy") or 0.8)
    return [{"id": "caption_word_accuracy", "status": "pass" if result["accuracy"] >= target else "fail",
             "value": result["accuracy"], "target": f">= {target:.2f} of {result['ref']} words",
             "fix": None if result["accuracy"] >= target else
             "add the wrong spellings to edit/glossary.txt as `wrong => right` and re-run asr.py --force"}]


def caption_gates(state: dict) -> list:
    """The animated caption promises, measured on the files the stage wrote."""
    stage = (state.get("stages") or {}).get("caption") or {}
    side = stage.get("sidecar")
    if not side or not Path(side).is_file():
        return [{"id": "caption_sidecar", "status": "warn", "value": "missing",
                 "target": "captions.json beside the burn", "fix": "re-run caption.py"}]
    data = read_json(side, {})
    checks = []
    try:
        from caption import load_preset
        preset = load_preset(data.get("preset") or "shorts-pop")
        loaded = bool(preset.get("file"))
    except Exception:  # noqa: BLE001 - a broken preset is the failure we report
        loaded, preset = False, {}
    checks.append({"id": "caption_style_loads", "status": "pass" if loaded else "fail",
                   "value": data.get("preset"), "target": "preset file loads",
                   "fix": None if loaded else "fix styles/captions/<preset>.json"})
    checks.append({"id": "caption_safe_area", "status": "pass" if not data.get("outside_safe") else "fail",
                   "value": data.get("outside_safe"), "target": "0 lines outside the safe area",
                   "fix": None if not data.get("outside_safe") else "lower the font size or margin"})
    faces = data.get("face_boxes") or []
    overlap = int(data.get("face_overlap_px") or 0)
    checks.append({"id": "caption_face_overlap",
                   "status": "pass" if (not faces or overlap == 0) else "fail",
                   "value": overlap if faces else "no face detected",
                   "target": "0 px over a face box",
                   "fix": None if (not faces or overlap == 0) else "move the captions away from the face"})
    animated = int(data.get("animated_lines") or 0)
    pop_ms = int(data.get("pop_ms") or 999)
    moves = data.get("highlight") != data.get("primary")
    ok = animated > 0 and pop_ms <= 200 and moves
    checks.append({"id": "caption_animation", "status": "pass" if ok else "fail",
                   "value": f"{animated} lines, pop {pop_ms} ms",
                   "target": "per-word highlight + <= 200 ms pop-in",
                   "fix": None if ok else "check highlight and pop_ms in the preset file"})
    return checks


def motion_gates(state: dict) -> list:
    """Motion graphics: at most three, 1.5-3 s each, driven by the transcript."""
    stage = (state.get("stages") or {}).get("graphics") or {}
    manifest = stage.get("manifest")
    if not manifest or not Path(manifest).is_file():
        return [{"id": "motion_graphics", "status": "warn", "value": "none",
                 "target": "1 to 3 cards", "fix": "run graphics.py --from-transcript"}]
    data = read_json(Path(manifest), {})
    cards = data.get("cards") or []
    durations = [round(float(c["end"]) - float(c["start"]), 2) for c in cards]
    inside = all(1.4 <= d <= 3.1 for d in durations)
    return [{"id": "motion_graphics", "status": "pass" if 1 <= len(cards) <= 3 else "fail",
             "value": len(cards), "target": "1 to 3 cards",
             "fix": None if 1 <= len(cards) <= 3 else "the transcript named too many beats"},
            {"id": "motion_length", "status": "pass" if inside else "fail", "value": durations,
             "target": "each 1.5-3 s", "fix": None if inside else "clamp the card length"},
            {"id": "motion_from_transcript", "status": "pass" if data.get("driven_by") else "warn",
             "value": data.get("driven_by") or "fixed times", "target": "asr transcript"}]


def find_broll(state: dict) -> tuple[Path | None, Path | None]:
    """The b-roll manifest and its credits file, wherever the stage put them."""
    stage = (state.get("stages") or {}).get("broll") or {}
    manifest = Path(stage["manifest"]) if stage.get("manifest") else None
    credits = Path(stage["credits"]) if stage.get("credits") else None
    art = (state.get("artifacts") or {}).get("broll")
    if manifest is None and art:
        guess = Path(art).parent / "broll.json"
        manifest = guess if guess.is_file() else None
    if credits is None and manifest and (manifest.parent / "credits.json").is_file():
        credits = manifest.parent / "credits.json"
    return (manifest if manifest and manifest.is_file() else None,
            credits if credits and credits.is_file() else None)


def broll_gates(path: Path, manifest: dict, credits: dict, duration: float) -> list:
    """Every rule the b-roll stage promises, measured on the files it wrote."""
    checks = []
    inserts = manifest.get("inserts") or []
    panel = manifest.get("panel") or {}

    def add(cid, ok, value, target, fix=None, warn_only=False):
        checks.append({"id": cid, "status": "pass" if ok else ("warn" if warn_only else "fail"),
                       "value": value, "target": target, "fix": None if ok else fix})

    share = float(manifest.get("share") or 0.0)
    add("broll_count", "pass" if inserts else "warn", len(inserts),
        f"{manifest.get('requested', 0)} requested",
        "no sentence named a concrete thing, or no source matched — widen --query")
    add("broll_share", share <= 0.40, round(share * 100, 1), "<= 40% of the video",
        "lower the b-roll count or the insert length")
    # the panel must stay clear of the caption band and inside the side margins
    band_top = int(panel.get("band_top") or 0)
    width = int(manifest.get("width") or panel.get("x", 0) + panel.get("w", 0) + panel.get("x", 0))
    inside = all(int(i["rect"]["y"]) >= 0 and int(i["rect"]["y"]) + int(i["rect"]["h"]) <= band_top
                 for i in inserts if i.get("rect"))
    overlap = sum(int(i.get("caption_overlap_px") or 0) for i in inserts)
    add("broll_caption_overlap", overlap == 0 and inside, overlap,
        "0 px over the caption band", "keep the panel above the caption band")
    add("broll_safe_area", inside, f"panel ends at y={band_top}",
        "inside the top/bottom margins", "recompute the panel rect from the plan safe zone")
    # credits: one item per insert, a licence each, and a URL that answers
    items = credits.get("items") or []
    paired = len(items) == len(inserts)
    licensed = all(i.get("license") and i.get("license_url") for i in items)
    linked = all(str(i.get("source_url") or "").startswith("http") or i.get("provider") == "local"
                 for i in items)
    # 403/429 only means the host blocks bots; the page itself still answers
    live = all(int(i.get("url_status") or 0) in (200, 206, 403, 429) or i.get("provider") == "local"
               for i in items)
    add("broll_credit_entries", paired and licensed and linked, len(items),
        "one licensed, linked entry per insert", "re-run broll.py; it writes credits.json")
    add("broll_credit_urls", live,
        sum(1 for i in items if int(i.get("url_status") or 0) in (200, 206, 403, 429)),
        "every credit URL answers", "a dead source URL means a dead credit: pick another clip")
    # no black or broken frame at a join
    bad = 0
    for ins in inserts:
        start = max(0.0, float(ins.get("in") or 0) - 0.1)
        span_len = float(ins.get("dur") or 0) + 0.2
        rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info",
                           "-ss", f"{start:.3f}", "-t", f"{span_len:.3f}", "-i", str(path),
                           "-vf", "blackdetect=d=0.05:pix_th=0.10", "-an", "-f", "null", "-"],
                          timeout=600)
        runs = [b for b in parse_blackdetect(out) if b["duration"] > 0.05]
        bad += len(runs)
    add("broll_joins", bad == 0, bad, "0 black frames at an insert",
        "a downloaded clip may be broken; delete it from edit/library/broll and re-run")
    return checks


def find_captions(path: Path, state: dict) -> Path | None:
    """The SRT sits beside the file caption.py captioned, not the render."""
    candidates = [path.with_suffix(".srt")]
    candidates += [Path(a).with_suffix(".srt") for a in (state.get("artifacts") or {}).values()]
    return next((c for c in candidates if c.is_file()), None)


def caption_report(srt: Path) -> dict:
    """Measure the captions in one pass: widest line, count, last cue end."""
    if not srt.is_file():
        return {}
    lines, last_end = [], 0.0
    for ln in srt.read_text(encoding="utf-8", errors="replace").splitlines():
        if "-->" in ln:
            stamp = ln.split("-->")[1].strip().split()[0].replace(",", ".")
            try:
                h, m, s = stamp.split(":")
                last_end = max(last_end, int(h) * 3600 + int(m) * 60 + float(s))
            except ValueError:
                pass
        elif ln and not ln.strip().isdigit():
            lines.append(ln)
    return {"max_chars": max((len(ln) for ln in lines), default=0), "lines": len(lines),
            "last_end": round(last_end, 3)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run quality gates on rendered files")
    add_common(parser)
    parser.add_argument("inputs", nargs="+")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)

    with stage("check", args) as run:
        paths = expand_inputs(args.inputs)
        plan_path = state.get("artifacts", {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        reports = []
        for p in paths:
            info = ffprobe_json(p, dry_run=args.dry_run)
            if args.dry_run:
                continue
            duration = float((info.get("format") or {}).get("duration") or 0)
            streams = info.get("streams") or []
            video = next((s for s in streams if s.get("codec_type") == "video"), {})
            rc, loud_out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info", "-i", str(p),
                                    "-af", "ebur128=peak=true", "-f", "null", "-"], timeout=3600)
            summary = loud_out.rsplit("Summary:", 1)[-1]
            integrated = re.search(r"I:\s+(-?[\d.]+) LUFS", summary)
            peak = re.search(r"Peak:\s+(-?[\d.]+) dBFS", summary)
            rc, black_out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info", "-i", str(p),
                                     "-vf", "blackdetect=d=0.1:pix_th=0.10", "-an", "-f", "null", "-"],
                                    timeout=3600)
            rc, freeze_out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info", "-i", str(p),
                                      "-vf", "freezedetect=n=-60dB:d=1.0", "-an", "-f", "null", "-"],
                                     timeout=3600)
            sidecar_path = p.with_suffix(".json")
            sidecar = read_json(sidecar_path, {}) if sidecar_path.is_file() else {}
            result = {
                "path": str(p),
                "duration": round(duration, 3),
                "width": int(video.get("width") or 0),
                "height": int(video.get("height") or 0),
                "fps": round(_fps(video.get("avg_frame_rate")), 3),
                "audio": [s for s in streams if s.get("codec_type") == "audio"],
                "loudness": {"integrated_lufs": float(integrated.group(1)) if integrated else None,
                             "true_peak_db": float(peak.group(1)) if peak else None},
                "black": parse_blackdetect(black_out),
                "freeze": parse_freezedetect(freeze_out),
                "caption_report": caption_report(srt) if (srt := find_captions(p, state)) else {},
                "sidecar": sidecar,
            }
            checks = evaluate(result, result["loudness"], result["black"], result["freeze"],
                              result["caption_report"], plan, sidecar)
            manifest_path, credits_path = find_broll(state)
            if manifest_path and credits_path:
                checks += broll_gates(p, read_json(manifest_path, {}), read_json(credits_path, {}),
                                      duration)
            checks += report_gates(state, duration)
            checks += caption_gates(state)
            checks += motion_gates(state)
            checks += accuracy_gate(state)
            for c in checks:
                run.add_check(f"{p.stem}:{c['id']}", c["status"], c["value"], c["target"])
                if c.get("fix"):
                    log(f"fix {c['id']}: {c['fix']}")
            result["checks"] = checks
            reports.append(result)
            if not args.dry_run:
                report_path = work_dir(root, f"p-{p.stem}") / "check.json"
                report_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                                       encoding="utf-8")
        if not args.dry_run:
            state = ensure_edit(root)
            record_stage(root, state, "check", reports[0]["path"] if reports else None,
                         status="done" if run.status == "ok" else run.status)
        fails = [c for c in run.checks if c["status"] == "fail"]
        run.ok(output=reports[0]["path"] if reports else None,
               artifacts=[r["path"] for r in reports],
               next_cmd=None if not fails else "read the fix lines and re-run the failing stage")
        if not args.json:
            for r in reports:
                print(f"{Path(r['path']).name}: {sum(1 for c in r['checks'] if c['status'] == 'pass')} pass / "
                      f"{sum(1 for c in r['checks'] if c['status'] == 'warn')} warn / "
                      f"{sum(1 for c in r['checks'] if c['status'] == 'fail')} fail")
    return 0


def _fps(value) -> float:
    try:
        if "/" in str(value):
            a, b = str(value).split("/", 1)
            return float(a) / float(b) if float(b) else 0.0
        return float(value or 0)
    except (ValueError, ZeroDivisionError):
        return 0.0


if __name__ == "__main__":
    sys.exit(main())
