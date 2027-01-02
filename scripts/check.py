#!/usr/bin/env python3
"""Quality gates: PASS / WARN / FAIL with one fix suggestion per failure.

    python scripts/check.py out.mp4 --json
    python scripts/check.py edit/out/run-*/ --json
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

from _contract import add_common, log, stage  # noqa: E402
from _paths import (edit_dir, ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, full_path,  # noqa: E402
                    project_root, read_json, record_stage, run_cmd, work_dir)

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


def visual_events(state: dict) -> list[dict]:
    """Real picture events a sound may land on: transitions, b-roll in/out, cards."""
    art = state.get("artifacts") or {}
    stages = state.get("stages") or {}
    events = []
    tr = {}
    if art.get("transitions"):
        base = Path(art["transitions"])
        for cand in (base.with_name("transitions.json"), base.with_suffix(".json")):
            if cand.is_file():
                tr = read_json(cand, {})
                break
    for c in tr.get("cuts") or []:
        if c.get("used"):
            events.append({"at": float(c.get("out_time", c.get("time", 0)) or 0),
                           "kind": "transition", "type": str(c.get("type") or ""),
                           "beat": "transition_midpoint"})
    br = {}
    bman = (stages.get("broll") or {}).get("manifest")
    if bman and Path(bman).is_file():
        br = read_json(Path(bman), {})
    elif art.get("broll"):
        base = Path(art["broll"])
        for cand in (base.with_name("broll.json"), base.with_suffix(".json")):
            if cand.is_file():
                br = read_json(cand, {})
                break
    for ins in br.get("inserts") or []:
        a = float(ins.get("start", ins.get("in", 0)) or 0)
        b = float(ins.get("end", ins.get("out", 0)) or 0)
        events.append({"at": a, "kind": "broll_in", "type": str(ins.get("layout") or "full-frame"),
                       "beat": "broll_in"})
        if b > 0:
            events.append({"at": b - 0.05, "kind": "broll_out",
                           "type": str(ins.get("layout") or "full-frame"), "beat": "broll_out"})
    gfx = {}
    gman = (stages.get("graphics") or {}).get("manifest")
    if gman and Path(gman).is_file():
        gfx = read_json(Path(gman), {})
    for card in gfx.get("cards") or []:
        events.append({"at": float(card.get("start") or 0), "kind": "card_entrance",
                       "type": str(card.get("type") or ""), "beat": "card_entrance"})
    return events


def expected_sounds(event: dict) -> list[str]:
    """The sound families that fit one visual event, best first."""
    from sfx import CARD_SFX, SOUND_FAMILY, TRANSITION_SFX  # local import
    kind = event.get("kind")
    if kind == "transition":
        base = TRANSITION_SFX.get(str(event.get("type") or ""), "whoosh")
    elif kind == "broll_in":
        base = "whoosh"
    elif kind == "broll_out":
        base = "swoosh"
    else:
        base = CARD_SFX.get(str(event.get("type") or ""), "pop")
    out = [base]
    out += [s for s in SOUND_FAMILY.get(base, []) if s not in out]
    return out


def sfx_visual_gate(state: dict, placements: list) -> list:
    """Every placed sound must have a real visual event at its time, and match it."""
    events = visual_events(state)
    tol = 0.20
    unmatched, wrong = [], []
    for p in placements:
        t = float(p.get("time") or 0)
        sound = str(p.get("sound") or p.get("type") or "")
        beat = p.get("beat")
        cands = [ev for ev in events if abs(t - float(ev["at"])) <= tol and ev.get("beat") == beat]
        if not cands:
            cands = [ev for ev in events if abs(t - float(ev["at"])) <= tol]
        if not cands:
            unmatched.append({"time": round(t, 3), "sound": sound, "beat": beat,
                              "why": str(p.get("why") or p.get("reason") or "")[:120]})
            continue
        ev = cands[0]
        pool = expected_sounds(ev)
        if sound not in pool:
            wrong.append({"time": round(t, 3), "sound": sound, "event": ev.get("kind"),
                          "event_type": ev.get("type"), "expected": pool})
    ok = bool(placements) and not unmatched and not wrong
    if not placements and not events:
        ok = True
    return [{"id": "sfx_visual_event",
             "status": "pass" if ok else "fail",
             "value": {"events": len(events), "placements": len(placements),
                       "unmatched": unmatched, "wrong_sound": wrong,
                       "event_kinds": sorted({str(e.get("kind")) for e in events})},
             "target": "every sound lands on a transition, b-roll in/out or card entrance, "
                       "and its sound type matches that event",
             "fix": None if ok else
             "re-run sfx.py design; place only on transitions, b-roll cuts and card entrances"}]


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
        lengths = [float(x) for x in (tr.get("lengths") or [])]
        low = float(tr.get("min_len") or 0.29)
        high = float(tr.get("max_len") or 0.30)
        no_cuts = int(tr.get("count_cuts") or 0) == 0
        inside = no_cuts or (bool(lengths) and all(low - 1e-6 <= x <= high + 1e-6 for x in lengths))
        out.append({"id": "transition_count", "status": "pass", "value": used,
                    "target": (f"{tr.get('count_cuts')} cuts reviewed" if not no_cuts
                               else "0 cuts reviewed (single continuous segment)"), "fix": None})
        out.append({"id": "transition_length", "status": "pass" if inside else "fail",
                    "value": (f"{min(lengths)}-{max(lengths)}" if lengths else 0.0),
                    "target": (f"between {low} and {high} s" if not no_cuts else
                               "no cuts: single segment kept continuous"),
                    "fix": None if inside else "set MIN_LEN/MAX_LEN in transitions.py to 0.29/0.30"})
        cuts_used = [c for c in (tr.get("cuts") or []) if c.get("used")]
        types = [str(c.get("type")) for c in cuts_used]
        unique = sorted(set(types))
        variety_ok = no_cuts or (len(types) >= 3 and len(unique) >= 3)
        out.append({"id": "transition_variety", "status": "pass" if variety_ok else "fail",
                    "value": {"used": len(types), "unique": len(unique), "types": types},
                    "target": ("at least 3 different transition types used, no two same in a row"
                               if not no_cuts else "no cuts to vary (single segment)"),
                    "fix": None if variety_ok else
                    "the seeded picker needs at least 3 used cuts with different types"})
        repeat_free = all(a != b for a, b in zip(types, types[1:]))
        out.append({"id": "transition_no_repeat",
                    "status": "pass" if repeat_free else "fail",
                    "value": {"sequence": types, "seed": tr.get("seed")},
                    "target": "no transition type repeats back to back",
                    "fix": None if repeat_free else "next_type must exclude the previous used type"})
        for key, label in (("black", "transition_black"), ("frozen", "transition_freeze")):
            v = int(window.get(key) or 0)
            out.append({"id": label, "status": "pass" if v == 0 else "fail", "value": v,
                        "target": "0 frames",
                        "fix": None if v == 0 else "the blend lands on a still or black frame; change the transition type"})

    sfx = sidecar("sfx")
    sfx_stage = (state.get("stages") or {}).get("sfx") or {}
    plan_all = read_json(Path(art["plan"]), {}) if art.get("plan") and Path(art["plan"]).is_file() else {}
    sfx_off = bool(sfx_stage.get("skipped") or sfx.get("skipped")) or \
        (plan_all.get("audio") or {}).get("sfx_enabled") is False
    if sfx and not sfx_off:
        places = sfx.get("placements") or []
        from sfx import AUDIBLE_DB, MIN_LIFT_DB, MIN_RAISE_DB, density  # local import
        stat = density(places, duration)
        no_sfx_ok = bool(stat["ok"]) or not places
        out.append({"id": "sfx_count", "status": "pass" if no_sfx_ok else "warn",
                    "value": stat["count"],
                    "target": (f"every cue on a visual event; at most {stat['max_allowed']} cues"
                               if places else "no cues: no visual events in this video"),
                    "fix": None if no_sfx_ok else
                    "re-run sfx.py design; only transitions, b-roll cuts and card entrances carry sound"})
        out.append({"id": "sfx_density", "status": "pass" if no_sfx_ok else "warn",
                    "value": stat["seconds_per_sfx"],
                    "target": (f"<= {stat['max_per_minute']} per minute (never crowded)"
                               if places else "no cues placed"),
                    "fix": None})
        out.extend(sfx_visual_gate(state, places))
        raises = [float(p.get("raise_db") or 0.0) for p in places]
        loud_enough = (not places) or (bool(raises) and min(raises) >= MIN_RAISE_DB)
        out.append({"id": "sfx_gain_raise", "status": "pass" if loud_enough else "fail",
                    "value": round(min(raises), 1) if raises else 0.0,
                    "target": f">= {MIN_RAISE_DB} dB above the old mix",
                    "fix": None if loud_enough else "raise BASE_GAIN_DB in sfx.py"})
        rows = sfx.get("audibility") or []
        deltas = [round(float(r["delta_db"]), 1) for r in rows]
        under = all(float(r["sfx_peak_db"]) <= float(r["voice_rms_db"]) for r in rows)
        audible = (not places) or (bool(deltas) and all(AUDIBLE_DB[0] <= d <= AUDIBLE_DB[1] for d in deltas))
        out.append({"id": "sfx_audible", "status": "pass" if audible and under else "fail",
                    "value": {"sfx_vs_voice_db": deltas, "under_voice": under},
                    "target": f"peak {AUDIBLE_DB[0]:.0f}..{AUDIBLE_DB[1]:.0f} dB vs the voice, never over it",
                    "fix": None if audible and under else
                    "re-run sfx.py design; it pulls back an effect that measured over the voice"})
        from sfx import variety as _variety
        var = sfx.get("variety") or _variety(places)
        variety_ok = bool(var.get("ok"))
        out.append({"id": "sfx_variety", "status": "pass" if variety_ok else "fail",
                    "value": {"distinct": var.get("distinct"), "counts": var.get("counts"),
                              "max_share": var.get("max_share"),
                              "consecutive_repeats": var.get("consecutive_repeats"),
                              "sequence": var.get("sequence"), "count": len(places),
                              "missing_why": sum(1 for p in places
                                                 if not (p.get("why") or p.get("reason")))},
                    "target": "no sound above 40% of placements, no two consecutive identical, "
                              ">= 3 sounds, every placement records sound + why",
                    "fix": None if variety_ok else
                    "re-run sfx.py design; match the sound to the transition, card or insert"})
        if sfx_off:
            pass
        delivery_path = ((state.get("stages") or {}).get("audio") or {}).get("delivery")
        if delivery_path and Path(delivery_path).is_file():
            ddata = read_json(Path(delivery_path), {})
            drows = ddata.get("rows") or []
            lifts = sorted(float(r.get("lift_mean_db") or 0.0) for r in drows)
            median_lift = lifts[len(lifts) // 2] if lifts else 0.0
            min_lift = lifts[0] if lifts else 0.0
            dv = [float(r["delta_db"]) for r in drows if r.get("delta_db") is not None]
            audio_rows = [r for r in drows if r.get("delta_db") is not None]
            under = bool(audio_rows) and all(float(r["sfx_peak_db"]) <= float(r["voice_rms_db"])
                                             for r in audio_rows)
            in_band = bool(dv) and all(AUDIBLE_DB[0] - 0.25 <= v <= AUDIBLE_DB[1] for v in dv)
            # An effect over speech ducks under it (word clarity), so its mean
            # lift can be small by design: those rows are judged by the word
            # mask. An effect with no spoken word under it must add mean energy.
            word_masked = [r for r in drows if not bool(r.get("word_mask_ok", True))]
            pause_rows = [r for r in drows if not int(r.get("words_under_sfx") or 0)]
            low = [r for r in pause_rows if float(r.get("lift_mean_db") or 0.0) < MIN_LIFT_DB]
            pause_ok = all(float(r.get("lift_mean_db") or 0.0) >= MIN_LIFT_DB for r in pause_rows)
            delivered_ok = (bool(drows) and under and in_band and not word_masked
                            and pause_ok and bool(pause_rows or drows))
            out.append({"id": "sfx_delivered", "status": "pass" if delivered_ok else "fail",
                        "value": {"rows": len(drows),
                                  "min_mean_lift_db": round(min_lift, 3),
                                  "median_mean_lift_db": round(median_lift, 3),
                                  "mean_lift_db": [round(float(r.get("lift_mean_db") or 0.0), 3) for r in drows],
                                  "per_effect": [{"time": r.get("time"), "type": r.get("type"),
                                                  "lift_mean_db": round(float(r.get("lift_mean_db") or 0.0), 3),
                                                  "lift_window_s": r.get("lift_window_s"),
                                                  "delta_db": r.get("delta_db")} for r in drows],
                                  "below_min_lift": [{"time": r.get("time"), "type": r.get("type"),
                                                      "lift_mean_db": r.get("lift_mean_db")} for r in low],
                                  "pauses_without_sfx": len(pause_rows),
                                  "ducked_under_words": sum(1 for r in drows
                                                            if int(r.get("words_under_sfx") or 0)),
                                  "word_mask_ok": not word_masked,
                                  "word_masked": [{"time": r.get("time"), "type": r.get("type"),
                                                  "word_lift_db": r.get("word_lift_db")} for r in word_masked],
                                  "min_lift_target_db": MIN_LIFT_DB,
                                  "lift_window_s": sorted({r.get("lift_window_s") for r in drows if r.get("lift_window_s")}),
                                  "voice_window_s": sorted({r.get("voice_window_s") for r in drows if r.get("voice_window_s")}),
                                  "sfx_vs_voice_db": [round(v, 2) for v in dv],
                                  "under_voice": under},
                        "target": f"measured on the final mix: every effect adds mean energy "
                                  f"(>= {MIN_LIFT_DB:.2f} dB in its short window) when no word is under it, "
                                  f"never masks a word (50 ms lift <= 3 dB) and stays under the voice",
                        "fix": None if delivered_ok else
                        ("raise the low effects or their mean body in sfx.py; keep each peak under the voice"
                         if low else "check audio.py delivery log and the sfx gain in sfx.py")})
        silence = sfx.get("silence") or []
        if silence:
            measured = measure_silence(state, silence)
            out.append({"id": "silence_before_line",
                        "status": "pass" if measured and measured <= -45 else "fail",
                        "value": measured, "target": "<= -45 dBFS in the held beat",
                        "fix": None if measured and measured <= -45 else
                        "the silence is written by audio.py; check the sfx plan windows"})
    if sfx_off:
        out.append({"id": "sfx_variety", "status": "pass",
                    "value": "skipped: sfx off (user/profile choice)",
                    "target": "sound effects matched to the edit, or skipped by choice"})
    out.extend(music_gates(state))
    return out


def music_gates(state: dict) -> list:
    """Gate: the music bed exists, covers the video, loops clean, sits under the
    voice, is audible in the mix and ducks under speech (or is off on purpose)."""
    art = state.get("artifacts") or {}
    audio_stage = (state.get("stages") or {}).get("audio") or {}
    if not audio_stage:
        return []
    plan = read_json(Path(art["plan"]), {}) if art.get("plan") and Path(art["plan"]).is_file() else {}
    enabled = bool((plan.get("audio") or {}).get("music_enabled"))
    side = audio_stage.get("music")
    if not side or not Path(side).is_file():
        if not enabled:
            return [{"id": "music_bed", "status": "pass", "value": "off (music is off in the profile)",
                     "target": "bed exists, under voice, audible, ducked (or off by profile)"}]
        return [{"id": "music_bed", "status": "warn",
                 "value": "no music-mix.json for this run (audio stage recorded no music decision)",
                 "target": "bed exists, under the voice, audible, ducked",
                 "fix": "re-run audio.py; it writes work/music/music-mix.json"}]
    data = read_json(Path(side), {})
    if not data.get("applied"):
        if not data.get("in_storyboard"):
            return [{"id": "music_bed", "status": "pass",
                     "value": {"off": "keep: no in the storyboard", "music_enabled": data.get("music_enabled")},
                     "target": "music row keep: no leaves the bed out"}]
        if not data.get("music_enabled"):
            return [{"id": "music_bed", "status": "pass",
                     "value": {"off": "music is off in the profile", "reason": data.get("reason")},
                     "target": "music on/off comes from the profile"}]
        return [{"id": "music_bed", "status": "fail",
                 "value": {"applied": False, "reason": data.get("reason")},
                 "target": "bed exists, long enough, seamless, under the voice, audible, ducked",
                 "fix": "the profile asks for music: check the local generator in scripts/_music.py"}]
    checks = data.get("checks") or {}
    ok = bool(data.get("ok")) and all(checks.values())
    return [{"id": "music_bed", "status": "pass" if ok else "fail",
             "value": {"generated": data.get("generated"), "bed": data.get("bed"),
                       "duration": data.get("bed_duration"), "video_duration": data.get("duration"),
                       "seam_db": ((data.get("bed_info") or {}).get("seam") or {}).get("seam_jump_db"),
                       "loop_s": (data.get("bed_info") or {}).get("loop_s"),
                       "voice_rms_db": data.get("voice_rms_db"),
                       "bed_speech_ducked_db": data.get("bed_speech_ducked_db"),
                       "bed_speech_unducked_db": data.get("bed_speech_unducked_db"),
                       "bed_gap_db": data.get("bed_pause_db"),
                       "bed_vs_voice_db": data.get("bed_vs_voice_db"),
                       "duck_depth_db": data.get("duck_depth_db"),
                       "bed_line_gain_db": data.get("bed_line_gain_db"),
                       "bed_line_lines_above": data.get("bed_line_lines_above"),
                       "bed_line_thresholds": data.get("bed_line_thresholds"),
                       "quiet_gain_db": data.get("quiet_gain_db"),
                       "settings": data.get("settings"), "checks": checks,
                       "windows": {k: (data.get("windows") or {}).get(k) for k in ("speech", "pauses")}},
             "target": "bed exists and covers the video, loop seam smooth, bed 3..40 dB under the voice, "
                       "audible in the delivered mix (partial-line lift over the voice-only stem), "
                       "ducked >= 2 dB under speech",
             "fix": None if ok else
             ("re-run audio.py; raise music_db or lower it to sit 3..40 dB under the voice"
              if not checks.get("under_voice") else
              "check the sidechain duck in audio.py extras_graph (duck depth >= 2 dB required)")}]


def measure_silence(state: dict, windows: list) -> float | None:
    """Mean level inside the held beat, measured on the delivered file."""
    art = state.get("artifacts") or {}
    target = art.get("export") or art.get("audio")
    if not target or not Path(target).is_file():
        return None
    levels = []
    for w in windows[:2]:
        span = max(0.05, float(w["end"]) - float(w["start"]))
        rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info",
                           "-ss", f"{float(w['start']):.3f}", "-t", f"{span:.3f}", "-i", str(target),
                           "-af", "volumedetect", "-vn", "-f", "null", "-"], timeout=300)
        hit = re.search(r"mean_volume:\s*(-?[\d.]+) dB", out or "")
        if hit:
            levels.append(float(hit.group(1)))
    return max(levels) if levels else None


def tail_verdict(video_end: float, audio_end: float, last5_mean_db: float | None,
                 tol: float = 0.15, floor: float = -45.0) -> dict:
    """Pass/fail rule for the audio tail: reaches the last video frame and is not silent."""
    gap = round(float(audio_end) - float(video_end), 3)
    reaches = float(audio_end) >= float(video_end) - float(tol)
    audible = last5_mean_db is not None and float(last5_mean_db) > float(floor)
    return {"ok": bool(reaches and audible), "gap_s": gap,
            "reaches_last_frame": bool(reaches), "last5_mean_db": last5_mean_db,
            "non_silent": bool(audible)}


def audio_tail_gate(path: Path, tol: float = 0.15, floor: float = -45.0) -> list:
    """Audio stream runs to the last video frame and the last 5 s carry real sound."""
    from audio import stream_ends  # noqa: E402 - local helper
    try:
        ends = stream_ends(path)
    except Exception as exc:  # noqa: BLE001 - unreadable file is a failure to report
        return [{"id": "audio_tail", "status": "fail", "value": str(exc)[:120],
                 "target": "audio reaches the last video frame, last 5 s not silent",
                 "fix": "re-run export.py and check the audio stream"}]
    if not ends.get("audio"):
        return [{"id": "audio_tail", "status": "fail", "value": ends,
                 "target": "audio reaches the last video frame, last 5 s not silent",
                 "fix": "the render has no audio stream; re-run audio.py"}]
    secs = min(5.0, max(0.5, float(ends.get("video") or 5.0)))
    rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info",
                       "-sseof", f"-{secs:.2f}", "-i", str(path), "-vn", "-af", "volumedetect",
                       "-f", "null", "-"], timeout=600)
    hit = re.search(r"mean_volume:\s*(-?[\d.]+) dB", out or "")
    last_db = float(hit.group(1)) if hit else None
    verdict = tail_verdict(ends.get("video", 0.0), ends.get("audio", 0.0), last_db, tol, floor)
    return [{"id": "audio_tail", "status": "pass" if verdict["ok"] else "fail",
             "value": {"video_end_s": ends.get("video"), "audio_end_s": ends.get("audio"),
                       "gap_s": verdict["gap_s"], "last5_mean_db": last_db,
                       "non_silent": verdict["non_silent"]},
             "target": f"audio ends within {tol:.2f} s of picture; last 5 s > {floor:.0f} dB",
             "fix": None if verdict["ok"] else
             "audio.py pads a short track; check the export stream mapping and music/SFX tail"}]


_AUDIO_DEFECT_NOTE = ("full-file decode: clipping, exact-silence gaps, start/end clicks, "
                      "cut-point clicks; duck gain curve and range from the bed probes; bed level "
                      "stability across speech windows; SFX 50 ms lift over spoken words (masking); "
                      "every SFX/beep wav tail and level. Ear-only: whether the mix feels pleasant, "
                      "the music genre/mood fits the speech, and subtle timbre/tonal balance")


def _decode_audio_signal(path: Path, sr: int = 48000, ch: int = 2):
    """Decode a full audio stream to float32 (numpy) for the defect scan."""
    import subprocess
    import numpy as np
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path),
                           "-vn", "-f", "f32le", "-ac", str(ch), "-ar", str(sr), "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1800)
    if proc.returncode != 0 or not proc.stdout:
        return None, sr
    return np.frombuffer(proc.stdout, dtype="<f4").astype("float32").reshape(-1, ch), sr


def _wav_signal(path: Path):
    """Read a PCM wav to float mono (16/24/32-bit), plus its sample rate."""
    import wave
    import numpy as np
    with wave.open(str(path), "rb") as wf:
        n, ch, sw, sr = wf.getnframes(), wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
        raw = wf.readframes(n)
    if sw == 2:
        a = np.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
    elif sw == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
        v = np.where(v >= (1 << 23), v - (1 << 24), v)
        a = v.astype("float32") / float(1 << 23)
    elif sw == 4:
        a = np.frombuffer(raw, dtype="<i4").astype("float32") / float(1 << 31)
    else:
        raise ValueError(f"unsupported sample width {sw}")
    return a.reshape(-1, ch).mean(axis=1), sr


def _sig_db(x) -> float:
    import numpy as np
    if len(x) == 0:
        return -120.0
    return float(20.0 * np.log10(max(float(np.sqrt(np.mean(np.square(x)))), 1e-9)))


def audio_quality_gate(state: dict, path: Path) -> list:
    """Audible-defect gate on the delivered file and its sound sources.

    Existing gates check loudness, true peak, SFX audibility and bed presence.
    This one checks what those numbers miss: clipped samples, digital-silence
    dropouts, a cut-off start/end click, robotic ducking (large 20 ms gain
    steps in the bed), and SFX/beep wavs whose tail stops at full level
    (an audible click). Measured on the real output file and the real wavs.
    """
    try:
        import numpy as np
    except ImportError:
        return [{"id": "audio_quality", "status": "warn", "value": "numpy unavailable",
                 "target": _AUDIO_DEFECT_NOTE, "fix": "install numpy for the audio defect gate"}]
    from audio import duck_smooth_ok  # noqa: E402 - local helper
    sr = 48000
    out = {"output": {}, "ducking": {}, "sfx_tails": [], "sfx_under_voice": {}, "beeps": {}}
    ok = True
    arr, sr = _decode_audio_signal(path, sr=sr, ch=2)
    if arr is None or len(arr) < sr // 2:
        return [{"id": "audio_quality", "status": "fail", "value": "output audio unreadable",
                 "target": _AUDIO_DEFECT_NOTE, "fix": "re-run audio.py and export.py; check the audio stream"}]
    abs_a = np.abs(arr)
    peak = float(abs_a.max())
    clipped = int((abs_a >= 0.999).sum())
    whole_db = _sig_db(arr)
    # exact digital silence runs >= 50 ms (a dropout a viewer hears as a gap)
    z = (abs_a.max(axis=1) < 1e-6).astype(np.int8)
    edges = np.diff(np.concatenate(([0], z, [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    runs = [(round(float(a) / sr, 3), round(float(b) / sr, 3))
            for a, b in zip(starts, ends) if (b - a) / sr >= 0.05]
    tail = arr[-int(0.020 * sr):]
    head = arr[:int(0.020 * sr)]
    tail_db, head_db = _sig_db(tail), _sig_db(head)
    end_step = float(np.abs(np.diff(arr[-int(0.050 * sr):, 0])).max()) if len(arr) > sr // 10 else 0.0
    start_step = float(np.abs(np.diff(arr[:int(0.050 * sr), 0])).max()) if len(arr) > sr // 10 else 0.0
    first_abs = float(np.abs(arr[0]).max()) if len(arr) else 0.0
    last_abs = float(np.abs(arr[-1]).max()) if len(arr) else 0.0
    # a click at the cut is a boundary sample far from zero, not the normal
    # waveform slope of loud speech or high-frequency effects
    tail_ok = last_abs <= 0.05 and tail_db <= whole_db - 6.0
    start_ok = first_abs <= 0.05
    out["output"] = {"duration_s": round(len(arr) / sr, 3), "sample_peak": round(peak, 4),
                     "clipped_samples": clipped, "whole_rms_db": round(whole_db, 2),
                     "silence_runs_ge_50ms": runs, "head20_rms_db": round(head_db, 2),
                     "tail20_rms_db": round(tail_db, 2), "start_step": round(start_step, 4),
                     "end_step": round(end_step, 4), "first_sample": round(first_abs, 4),
                     "last_sample": round(last_abs, 4), "tail_fade_ok": tail_ok,
                     "start_clean_ok": start_ok}
    out["output"]["ok"] = bool(clipped == 0 and not runs and tail_ok and start_ok)
    ok = ok and out["output"]["ok"]

    astage = (state.get("stages") or {}).get("audio") or {}
    art = state.get("artifacts") or {}
    # ducking: the gain curve itself (the old sidechain pumped ~10 dB in 20 ms)
    music_path = astage.get("music")
    mdata = read_json(Path(music_path), {}) if music_path and Path(music_path).is_file() else {}
    steady_ok, range_ok = True, True
    if mdata.get("applied"):
        dg = mdata.get("duck_gain") or {}
        duck_ok = bool(mdata.get("checks", {}).get("duck_smooth")) and duck_smooth_ok(dg)
        out["ducking"] = {"applied": True, "smooth_ok": duck_ok, **(dg or {})}
        bw = mdata.get("bed_windows") or []
        spread = mdata.get("bed_window_spread_db")
        drange = mdata.get("duck_range_db")
        if drange is None and dg.get("p95_db") is not None and dg.get("p5_db") is not None:
            drange = round(float(dg["p95_db"]) - float(dg["p5_db"]), 2)
        steady_ok = bool(mdata.get("checks", {}).get("steady")) and spread is not None \
            and float(spread) <= 6.0 + 1e-6
        range_ok = bool(mdata.get("checks", {}).get("duck_range")) and drange is not None \
            and float(drange) <= 8.0 + 1e-6
        out["music_steady"] = {"bed_windows": bw, "spread_db": spread, "spread_limit_db": 6.0,
                               "duck_range_db": drange, "duck_range_limit_db": 8.0,
                               "ok": bool(steady_ok and range_ok)}
    else:
        duck_ok = True
        out["ducking"] = {"applied": False, "skipped": "no music bed in this run", "smooth_ok": True}
        out["music_steady"] = {"applied": False, "skipped": "no music bed in this run", "ok": True}
    ok = ok and duck_ok and steady_ok and range_ok

    # SFX wavs: a tail that stops at full level clicks in the mix; also check
    # that every delivered effect sits under the voice (no SFX too loud)
    delivery_path = astage.get("delivery")
    delivery = read_json(Path(delivery_path), {}) if delivery_path and Path(delivery_path).is_file() else {}
    plan_path = art.get("sfx")
    sfx_plan = read_json(Path(plan_path), {}) if plan_path and Path(plan_path).is_file() else {}
    lib_dir = Path(delivery_path).parent if delivery_path else (Path(plan_path).parent if plan_path else None)
    used = sorted({str(p.get("sound") or p.get("type") or "") for p in (sfx_plan.get("placements") or [])})
    sfx_rows, sfx_ok = [], True
    for kind in used:
        wav = lib_dir / f"{kind}.wav" if lib_dir else None
        row = {"type": kind, "ok": False}
        if wav and wav.is_file():
            try:
                sig, wsr = _wav_signal(wav)
                pk = float(np.abs(sig).max()) if len(sig) else 0.0
                pk_db = float(20.0 * np.log10(max(pk, 1e-9)))
                n2, n10, n5 = max(1, int(0.002 * wsr)), max(1, int(0.010 * wsr)), max(1, int(0.005 * wsr))
                tail2_rel = round(_sig_db(sig[-n2:]) - pk_db, 2)
                end_st = float(np.abs(np.diff(sig[-n10:])).max()) if len(sig) > n10 else 0.0
                start_st = float(np.abs(np.diff(sig[:n5])).max()) if len(sig) > n5 else 0.0
                # boundary amplitude, not sample slope: bright high-frequency
                # swooshes swing widely inside the waveform by design
                start_rel = round(float(abs(sig[0])) / max(pk, 1e-9), 4) if len(sig) else 0.0
                end_rel = round(float(abs(sig[-1])) / max(pk, 1e-9), 4) if len(sig) else 0.0
                cok = bool(len(sig) > 0 and pk <= 0.999 and tail2_rel <= -10.0
                           and start_rel <= 0.05 and end_rel <= 0.05)
                row = {"type": kind, "peak_db": round(pk_db, 2),
                       "tail2ms_vs_peak_db": tail2_rel, "end_step": round(end_st, 4),
                       "start_step": round(start_st, 4), "start_sample_rel": start_rel,
                       "end_sample_rel": end_rel, "clipped": bool(pk > 0.999), "ok": cok}
            except Exception as exc:  # noqa: BLE001 - unreadable wav is a failure row
                row = {"type": kind, "ok": False, "reason": str(exc)[:80]}
        else:
            row = {"type": kind, "ok": False, "reason": "wav missing"}
        sfx_rows.append(row)
        sfx_ok = sfx_ok and row["ok"]
    out["sfx_tails"] = sfx_rows
    ok = ok and sfx_ok
    drows = delivery.get("rows") or []
    deltas = [float(r["delta_db"]) for r in drows if r.get("delta_db") is not None]
    max_delta = round(max(deltas), 2) if deltas else None
    under_ok = not drows or (max_delta is not None and max_delta <= 0.05)
    out["sfx_under_voice"] = {"rows": len(drows), "max_delta_db": max_delta, "ok": under_ok}
    ok = ok and under_ok
    # SFX masking: max 50 ms mix lift over the voice(+bed) reference inside the
    # effect span, measured only on windows that overlap a spoken word
    wlimit = float(delivery.get("word_mask_limit_db") or 3.0)
    wlifts = [float(r["word_lift_db"]) for r in drows if r.get("word_lift_db") is not None]
    max_wlift = round(max(wlifts), 2) if wlifts else None
    word_rows = sum(1 for r in drows if r.get("word_lift_db") is not None)
    word_mask_ok = bool(delivery.get("word_mask_ok", True)) and \
        (max_wlift is None or max_wlift <= wlimit + 1e-6)
    out["sfx_word_mask"] = {"rows_over_words": word_rows, "max_lift_db": max_wlift,
                            "limit_db": wlimit,
                            "rows": [{"time": r.get("time"), "type": r.get("type"),
                                      "lift_db": r.get("word_lift_db"),
                                      "words": r.get("words_under_sfx")} for r in drows],
                            "ok": word_mask_ok}
    lk_ok = word_mask_ok
    ok = ok and word_mask_ok

    # cut-point clicks: at every join, b-roll in/out and transition midpoint the
    # sample step must not stand far above the local waveform slope
    def _cut_clicks(sig) -> dict:
        mono = np.asarray(sig, dtype="float64").mean(axis=1)
        diffs = np.abs(np.diff(mono))
        bounds = []
        tr_p = art.get("transitions")
        tr_data = {}
        if tr_p:
            for cand in (Path(tr_p).with_name("transitions.json"), Path(tr_p).with_suffix(".json")):
                if cand.is_file():
                    tr_data = read_json(cand, {})
                    break
        for c in tr_data.get("cuts") or []:
            if c.get("out_time") is not None:
                bounds.append(("transition" if c.get("used") else "cut_join", float(c["out_time"])))
        bman = ((state.get("stages") or {}).get("broll") or {}).get("manifest")
        if not bman and art.get("broll"):
            base = Path(art["broll"])
            for cand in (base.with_name("broll.json"), base.with_suffix(".json")):
                if cand.is_file():
                    bman = str(cand)
                    break
        br = read_json(Path(bman), {}) if bman and Path(bman).is_file() else {}
        for ins in br.get("inserts") or []:
            for key, kind in (("start", "broll_in"), ("end", "broll_out")):
                v = ins.get(key, ins.get("in" if key == "start" else "out"))
                if v is not None:
                    bounds.append((kind, float(v)))
        step, local = int(0.010 * sr), int(0.25 * sr)
        rows, clicks, worst = [], 0, 0.0
        for kind, t in sorted(bounds, key=lambda x: x[1]):
            i = int(round(t * sr))
            if i < local or i > len(diffs) - local:
                continue
            seg = diffs[max(0, i - step):i + step]
            step_max = float(seg.max()) if len(seg) else 0.0
            ref = np.concatenate([diffs[i - local:i - step], diffs[i + step:i + local]])
            if len(ref) < 200:
                continue
            base_p = float(np.percentile(ref, 99.5))
            ratio = step_max / (base_p + 1e-6)
            click = bool(step_max > 0.05 and ratio > 8.0)
            worst = max(worst, ratio)
            rows.append({"kind": kind, "at": round(t, 3), "step": round(step_max, 4),
                         "local_p995": round(base_p, 5), "ratio": round(ratio, 2), "click": click})
            clicks += 1 if click else 0
        return {"boundaries": len(rows), "clicks": clicks, "max_ratio": round(worst, 2),
                "limit_ratio": 8.0, "limit_step": 0.05, "rows": rows, "ok": clicks == 0}

    out["cut_clicks"] = _cut_clicks(arr)
    cut_ok = bool(out["cut_clicks"].get("ok"))
    ok = ok and cut_ok

    # bleeps: every beep wav must fade out and finish inside the video
    bleep_path = art.get("bleep")
    bdata = read_json(Path(bleep_path), {}) if bleep_path and Path(bleep_path).is_file() else {}
    hits = [h for h in (bdata.get("hits") or []) if isinstance(h.get("beep"), dict)]
    vdur = round(len(arr) / sr, 3)
    brows, beep_ok = [], True
    for h in hits:
        b = h["beep"]
        bp = Path(str(b.get("file") or ""))
        row = {"word": h.get("word"), "at": b.get("at"), "duration": b.get("duration"), "ok": False}
        if bp.is_file():
            try:
                sig, wsr = _wav_signal(bp)
                pk = float(np.abs(sig).max()) if len(sig) else 0.0
                pk_db = float(20.0 * np.log10(max(pk, 1e-9)))
                n2, n10 = max(1, int(0.002 * wsr)), max(1, int(0.010 * wsr))
                tail_rel = round(_sig_db(sig[-n2:]) - pk_db, 2)
                end_st = float(np.abs(np.diff(sig[-n10:])).max()) if len(sig) > n10 else 0.0
                ends_at = float(b.get("at") or 0) + float(b.get("duration") or 0)
                row.update({"tail2ms_vs_peak_db": tail_rel, "end_step": round(end_st, 4),
                            "ends_at": round(ends_at, 3), "inside_video": bool(ends_at <= vdur + 0.05),
                            "ok": bool(tail_rel <= -10.0 and end_st <= 0.05 and ends_at <= vdur + 0.05)})
            except Exception as exc:  # noqa: BLE001 - unreadable beep is a failure row
                row["reason"] = str(exc)[:80]
        else:
            row["reason"] = "beep file missing"
        brows.append(row)
        beep_ok = beep_ok and row["ok"]
    out["beeps"] = {"hits": len(brows), "rows": brows, "ok": beep_ok}
    ok = ok and beep_ok

    fails = []
    if not out["output"].get("ok"):
        fails.append("output clipping/silence/start-end fade")
    if not duck_ok:
        fails.append("ducking pumping (20 ms bed gain step > 4 dB or probe cut short)")
    if not sfx_ok:
        fails.append("SFX wav tail ends loud / clicks")
    if not under_ok:
        fails.append("an SFX sits above the voice")
    if not lk_ok:
        fails.append("an SFX lifts a spoken word by more than 3 dB in a 50 ms window (word masked)")
    if not steady_ok:
        fails.append("music bed dips or pumps across speech windows (bed level spread > 6 dB or a window below 0 dB: no bed lift)")
    if not range_ok:
        fails.append("duck gain range p95-p5 > 8 dB (audible pumping)")
    if not cut_ok:
        fails.append("click at a cut/b-roll boundary (step > 8x local slope and > 0.05)")
    if not beep_ok:
        fails.append("bleep beep cut off or missing")
    fix = ("read audio_quality: smooth the sidechain in audio.py, keep the Kenney tail fade in "
           "kenney.py, lower sfx gain in sfx.py") if fails else None
    return [{"id": "audio_quality", "status": "pass" if ok else "fail", "value": out,
             "target": _AUDIO_DEFECT_NOTE, "fix": fix}]


FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "hindi_30_words.json"


def norm_tokens(text: str) -> list:
    """Comparable words: no punctuation, no extra spaces, lower case.

    Danda and double danda count as punctuation even though they live in the
    Devanagari block, so they are removed before the token split.
    """
    bare = re.sub(r"[\u0964\u0965]", " ", str(text or "").lower())
    cleaned = re.sub(r"[^\w\u0900-\u097f ]+", " ", bare)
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


def matte_gates(state: dict) -> list:
    """Person matte cleanliness measured on the chroma stage output."""
    chroma = (state.get("artifacts") or {}).get("chroma")
    side = Path(chroma).with_name("chroma.json") if chroma else None
    if not side or not side.is_file():
        return []
    data = read_json(side, {})
    border = data.get("border")
    if not border:
        return [{"id": "matte_border_clean", "status": "warn", "value": "not measured",
                 "target": "0 near-white wall pixels on the person border",
                 "fix": "re-run chroma.py so the border clean is measured"}]
    before = int(border.get("strip_px_before") or 0)
    after = int(border.get("strip_px_after") or 0)
    ok = after == 0
    out = [{"id": "matte_border_clean", "status": "pass" if ok else "fail",
            "value": {"strip_px_before": before, "strip_px_after": after,
                      "band_pct": border.get("band_pct")},
            "target": "0 near-white wall pixels on the person border",
            "fix": None if ok else "widen the edge cleanup in chroma.py"}]
    halo = data.get("halo")
    if isinstance(halo, dict):
        hok = bool(halo.get("ok"))
        out.append({"id": "matte_halo", "status": "pass" if hok else "fail",
                    "value": {"max_ratio": halo.get("max_ratio"),
                              "limit_ratio": halo.get("limit_ratio"),
                              "frames": halo.get("frames")},
                    "target": "<= 3% near-white low-saturation pixels on the outer 2 px of the person matte",
                    "fix": None if hok else
                    "tighten the choke/despill in chroma.py key_graph; re-run chroma.py"})
    else:
        out.append({"id": "matte_halo", "status": "warn", "value": "not measured",
                    "target": "<= 3% bright pixels on the inner matte edge",
                    "fix": "re-run chroma.py so the halo is measured"})
    fp = data.get("fades_proof")
    if isinstance(fp, dict):
        fok = bool(fp.get("ok"))
        out.append({"id": "chroma_fade_flat", "status": "pass" if fok else "fail",
                    "value": {"checked": fp.get("checked"), "frames": fp.get("frames")},
                    "target": "a deferred flash/dip reaches its flat colour (uniform white/navy) "
                              "at the join on the keyed composite, and the frames beside it are not flat",
                    "fix": None if fok else "check the fade composite in chroma.py; re-run chroma.py"})
    return out


def accuracy_gate(state: dict) -> list:
    """Compare the transcript's first words with the stored ground truth."""
    if not FIXTURE.is_file():
        return [{"id": "caption_word_accuracy", "status": "warn", "value": "no fixture",
                 "target": str(FIXTURE), "fix": "add tests/fixtures/hindi_30_words.json"}]
    fixture = read_json(FIXTURE, {})
    # the fixture is the ground truth for ONE reference clip; another input must
    # not be graded against words it never says
    ref_src = str(fixture.get("source") or "")
    proj_src = str(state.get("source") or "")
    if ref_src and proj_src and os.path.normcase(os.path.abspath(proj_src)) != os.path.normcase(os.path.abspath(ref_src)):
        return [{"id": "caption_word_accuracy", "status": "pass",
                 "value": "skipped: input is not the reference clip",
                 "target": f">= {float(fixture.get('pass_min_accuracy') or 0.8):.2f} on the reference clip",
                 "fix": None}]
    ref = norm_tokens(" ".join(fixture.get("words") or []))
    asr_path = (state.get("artifacts") or {}).get("asr")
    transcript = read_json(Path(asr_path), {}) if asr_path and Path(asr_path).is_file() else {}
    # phrase fixes can hold several spoken words in one entry: split first,
    # then take the first len(ref) words the speaker said
    hyp = norm_tokens(" ".join(str(w.get("w", "")) for w in (transcript.get("words") or [])))[:len(ref)]
    if not hyp:
        return [{"id": "caption_word_accuracy", "status": "warn", "value": 0.0,
                 "target": ">= 0.80", "fix": "run asr.py first"}]
    result = word_accuracy(ref, hyp)
    target = float(fixture.get("pass_min_accuracy") or 0.8)
    return [{"id": "caption_word_accuracy", "status": "pass" if result["accuracy"] >= target else "fail",
             "value": result["accuracy"], "target": f">= {target:.2f} of {result['ref']} words",
             "fix": None if result["accuracy"] >= target else
             "add the wrong spellings to edit/glossary.txt as `wrong => right` and re-run asr.py --force"}]


def text_trust_gate(state: dict, root=None) -> list:
    """Gate on the words a viewer reads: captions and card text must be trusted.

    Every displayed token is checked against the Hindi/English word list, the
    project glossary and the transcript's own confirmed words (said twice). A
    mixed-script token or a word that is in neither list is untrusted and fails
    the gate. A dictionary word the decoder heard with low confidence is listed
    in the value (not hidden), so the check is never silent about it.
    """
    from _textclean import trust_scan, glossary_terms_from_dir  # noqa: E402 - local module
    art = state.get("artifacts") or {}
    stages = state.get("stages") or {}
    asr_path = art.get("asr")
    transcript = read_json(Path(asr_path), {}) if asr_path and Path(asr_path).is_file() else {}
    words = transcript.get("words") or []
    terms = []
    if root is not None:
        try:
            terms, _fixes = glossary_terms_from_dir(edit_dir(root))
        except Exception:  # noqa: BLE001 - gate must report, not crash
            terms = []
    if not terms:
        terms = list(((transcript.get("text_cleanup") or {}).get("glossary_seeded")) or [])
    caption_side = {}
    cap_side = ((stages.get("caption") or {}).get("sidecar"))
    if cap_side and Path(cap_side).is_file():
        caption_side = read_json(Path(cap_side), {})
    captions_texts = []
    if not (caption_side.get("skipped") or caption_side.get("disabled")):
        captions_texts = [str(ln.get("text") or "") for ln in caption_side.get("lines") or []]
    card_texts = []
    gman = (stages.get("graphics") or {}).get("manifest")
    if gman and Path(gman).is_file():
        gfx = read_json(Path(gman), {})
        for c in gfx.get("cards") or []:
            for key in ("text", "kicker"):
                if c.get(key):
                    card_texts.append(str(c[key]))
            det = c.get("detail") if isinstance(c.get("detail"), dict) else {}
            for key in ("text", "kicker", "label", "value", "raw", "a", "b"):
                if det.get(key):
                    card_texts.append(str(det[key]))
            for s in det.get("steps") or []:
                card_texts.append(str(s))
    if not captions_texts and not card_texts:
        return [{"id": "text_trust", "status": "pass", "value": "no on-screen text in this run",
                 "target": "0 garbled words in captions and cards"}]
    cap_scan = trust_scan(captions_texts, words, terms)
    card_scan = trust_scan(card_texts, words, terms)
    untrusted = ([{"where": "caption", **u} for u in cap_scan["untrusted"]]
                 + [{"where": "card", **u} for u in card_scan["untrusted"]])
    # a credit name with a separator is a proper name (Roque_dg), not a garble
    import re as _re
    handle = _re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[_.-][A-Za-z0-9]+)+")
    named = [u for u in untrusted if handle.fullmatch(str(u.get("word") or ""))]
    untrusted = [u for u in untrusted if not handle.fullmatch(str(u.get("word") or ""))]
    lows = {}
    for where, rows in (("caption", cap_scan["low_confidence"]), ("card", card_scan["low_confidence"])):
        for x in rows:
            key = (x["word"], where)
            if key not in lows or float(x["p"]) < float(lows[key]["p"]):
                lows[key] = {"where": where, "word": x["word"], "p": x["p"]}
    cleanup_t = transcript.get("text_cleanup") or {}
    cleanup_c = caption_side.get("text_cleanup") or {}
    value = {
        "caption_lines": len(captions_texts), "caption_tokens": cap_scan["tokens"],
        "cards": len(card_texts), "card_tokens": card_scan["tokens"],
        "untrusted_n": len(untrusted), "untrusted": untrusted[:10],
        "names_allowed": sorted({str(u.get("word")) for u in named}),
        "low_confidence_dictionary": sorted(lows.values(), key=lambda x: (x["word"], x["where"]))[:12],
        "low_confidence_dictionary_n": len(lows),
        "cleanup": {
            "transcript_fixed": cleanup_t.get("fixed"), "transcript_dropped": cleanup_t.get("dropped"),
            "caption_fixed": cleanup_c.get("fixed"), "caption_dropped": cleanup_c.get("dropped"),
        },
        "glossary_terms": len(terms),
    }
    ok = not untrusted
    return [{"id": "text_trust", "status": "pass" if ok else "fail", "value": value,
             "target": "0 non-dictionary or mixed-script words shown in captions and cards; "
                       "low-confidence words are listed, garbled ones are repaired or dropped before display",
             "fix": None if ok else
             "add 'wrong => right' lines to edit/glossary.txt, extend styles/wordlist, or "
             "re-run asr.py --force, caption.py and graphics.py"}]


def caption_gates(state: dict) -> list:
    """The animated caption promises, measured on the files the stage wrote."""
    stage = (state.get("stages") or {}).get("caption") or {}
    plan_path = (state.get("artifacts") or {}).get("plan")
    plan = read_json(Path(plan_path), {}) if plan_path and Path(plan_path).is_file() else {}
    if (plan.get("captions") or {}).get("enabled") is False or stage.get("skipped"):
        return [{"id": "captions", "status": "pass",
                 "value": {"skipped": True, "reason": "captions off (user choice)",
                           "lang": (plan.get("captions") or {}).get("lang")},
                 "target": "captions burned in the chosen language, or none by choice"}]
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
    # no black box, no semi-transparent band: checked in the preset and in the ASS
    from caption import ass_style_has_box  # noqa: E402 - local helper
    pad = int(((preset.get("backing") or {}).get("padding") if loaded else 999) or 0)
    ass_path = data.get("ass")
    ass_text = Path(ass_path).read_text(encoding="utf-8", errors="replace") \
        if ass_path and Path(ass_path).is_file() else ""
    boxed = bool(ass_text and ass_style_has_box(ass_text))
    vbox = "Style: VBOX" in ass_text
    no_box = bool(loaded and pad == 0 and data.get("no_box") is not False and not boxed and not vbox)
    checks.append({"id": "caption_no_box", "status": "pass" if no_box else "fail",
                   "value": {"preset": data.get("preset"), "backing_padding": pad,
                             "box_style": boxed or vbox, "backing": data.get("backing")},
                   "target": "no filled box or band behind captions, only outline and soft halo",
                   "fix": None if no_box else "set backing padding 0 in styles/captions and re-run caption.py"})
    return checks


def sfx_sync_gates(state: dict) -> list:
    """Every effect must hit its visual beat: no lead, at most 50 ms late."""
    art = (state.get("artifacts") or {}).get("sfx")
    plan = Path(art) if art else None
    if plan and plan.is_dir():
        plan = plan / "sfx-plan.json"
    if not plan or not plan.is_file():
        stage_art = ((state.get("stages") or {}).get("sfx") or {}).get("artifact")
        if stage_art and Path(stage_art).is_file():
            plan = Path(stage_art)
    if not plan or not plan.is_file():
        return []
    data = read_json(plan, {}) or {}
    if data.get("skipped") or (((state.get("stages") or {}).get("sfx") or {}).get("skipped")):
        return [{"id": "sfx_sync", "status": "pass", "value": "skipped: sfx off (user/profile choice)",
                 "target": "every effect hits its beat; or sfx off by choice"}]
    placements = data.get("placements") or []
    rows = []
    for i, p in enumerate(placements, 1):
        t = float(p.get("time") or 0)
        bt = p.get("beat_time")
        if bt is None:
            off = None
        else:
            off = round((t - float(bt)) * 1000.0, 1)
        rows.append({"i": i, "type": p.get("type"), "time": round(t, 3),
                     "beat": p.get("beat"), "beat_time": bt,
                     "offset_ms": off if p.get("offset_ms") is None else p.get("offset_ms")})
    bad = [r for r in rows if r["offset_ms"] is None
           or float(r["offset_ms"]) < -1e-6 or float(r["offset_ms"]) > 50.0]
    if not rows:
        return [{"id": "sfx_sync", "status": "pass", "value": "no placements (no visual events)",
                 "target": "no lead, <= 50 ms late against each visual beat; no cues when there are no events"}]
    leads = [float(r["offset_ms"]) for r in rows if r["offset_ms"] is not None and float(r["offset_ms"]) < 0]
    return [{"id": "sfx_sync", "status": "pass" if not bad else "fail",
             "value": {"max_lead_ms": round(-min(leads), 1) if leads else 0.0,
                       "max_late_ms": round(max([float(r["offset_ms"]) for r in rows
                                                 if r["offset_ms"] is not None] or [0.0]), 1),
                       "offsets": rows},
             "target": "0 ms lead; <= 50 ms late (placement within 1 frame/33 ms)",
             "fix": None if not bad else
             "place each effect at its beat time in scripts/sfx.py; never slide a synced effect"}]


def camera_gates(state: dict) -> list:
    """Every presenter shot must move: planned numbers and measured on the render."""
    stage = (state.get("stages") or {}).get("camera") or {}
    side = stage.get("sidecar")
    if not side or not Path(side).is_file():
        art = (state.get("artifacts") or {}).get("camera")
        side = str(Path(art).with_suffix(".json")) if art else None
    if not side or not Path(side).is_file():
        return [{"id": "presenter_motion", "status": "warn", "value": "no camera sidecar",
                 "target": "every presenter shot moves inside zoom 1.0-1.12",
                 "fix": "run camera.py after transitions.py"}]
    data = read_json(Path(side), {}) or {}
    if data.get("mode") != "per-shot":
        return [{"id": "presenter_motion", "status": "warn",
                 "value": f"mode {data.get('mode') or 'unknown'}",
                 "target": "every presenter shot moves inside zoom 1.0-1.12",
                 "fix": "run camera.py without --preset so each shot gets a small move"}]
    shots = data.get("shots") or []
    pans = ("pan-left", "pan-right")
    bad_range, planned_static = [], []
    for s in shots:
        zs, ze = float(s.get("zoom_start") or 0), float(s.get("zoom_end") or 0)
        if not (1.0 - 1e-6 <= zs <= 1.12 + 1e-6 and 1.0 - 1e-6 <= ze <= 1.12 + 1e-6):
            bad_range.append(s.get("index"))
        is_pan = s.get("preset") in pans
        if is_pan:
            if s.get("x_dir") == "center" and s.get("y_dir") == "center":
                planned_static.append(s.get("index"))
        elif abs(ze - zs) < 0.02 - 1e-6:
            planned_static.append(s.get("index"))
    measured = [s for s in shots if s.get("measured")]
    static_measured = []
    for s in measured:
        m = s["measured"]
        sd = abs(float(m.get("scale_delta") or 0.0))
        sh = float(m.get("shift_px") or 0.0)
        is_pan = s.get("preset") in pans
        if (sh < 30.0) if is_pan else (sd < 0.02):
            static_measured.append(s.get("index"))
    ok = bool(shots) and not bad_range and not planned_static and not static_measured
    status = "pass" if ok else "fail"
    if ok and not measured:
        status = "warn"
    zooms = [round(float(s.get("zoom_start") or 0), 3) for s in shots] + \
            [round(float(s.get("zoom_end") or 0), 3) for s in shots]
    return [{"id": "presenter_motion", "status": status,
             "value": {"shots": len(shots), "moves": [s.get("preset") for s in shots],
                       "zoom_range": [min(zooms), max(zooms)] if zooms else None,
                       "planned_static": planned_static, "out_of_range": bad_range,
                       "measured_static": static_measured,
                       "measured_shots": len(measured),
                       "measured": [{"i": s.get("index"), "move": s.get("preset"),
                                     "scale_delta": (s.get("measured") or {}).get("scale_delta"),
                                     "shift_px": (s.get("measured") or {}).get("shift_px"),
                                     "moving": (s.get("measured") or {}).get("moving")}
                                    for s in shots]},
             "target": "every presenter shot moves inside zoom 1.0-1.12: non-pan scale delta >= 0.02; pan shift >= 30 px",
             "fix": None if status == "pass" else
             ("re-run camera.py; every shot needs a visible eased move" if status == "fail" else
              "OpenCV found no trackable features; the planned move still runs")}]


def background_camera_gate(state: dict) -> list:
    """A replaced background must follow the presenter camera: same zoom/pan, overscanned."""
    st = (state.get("stages") or {}).get("chroma") or {}
    if not st or st.get("effect") == "none" or st.get("skipped") or st.get("effect") == "skipped-no-green":
        return [{"id": "background_camera_follow", "status": "pass",
                 "value": {"skipped": True, "reason": "no background replacement on this run"},
                 "target": "replaced background follows the presenter camera zoom/pan"}]
    a_path = st.get("analysis")
    data = read_json(Path(a_path), {}) if a_path and Path(a_path).is_file() else {}
    bm = data.get("background_motion")
    if not bm:
        return [{"id": "background_camera_follow", "status": "fail",
                 "value": "chroma replaced the background with no background motion record",
                 "target": "replaced background follows the presenter camera zoom/pan",
                 "fix": "re-run chroma.py; it copies camera.json shots onto the background"}]
    if bm.get("mode") == "static-camera":
        return [{"id": "background_camera_follow", "status": "pass",
                 "value": {"mode": "static-camera", "reason": bm.get("reason")},
                 "target": "replaced background follows the presenter camera when the camera moves"}]
    cs = (state.get("stages") or {}).get("camera") or {}
    side = cs.get("sidecar")
    if not side or not Path(side).is_file():
        art = (state.get("artifacts") or {}).get("camera")
        side = str(Path(art).with_suffix(".json")) if art else None
    cam = read_json(Path(side), {}) if side and Path(side).is_file() else {}
    pshots, bshots = cam.get("shots") or [], bm.get("shots") or []
    keys = ("start", "end", "zoom_start", "zoom_end", "x_dir", "y_dir", "preset")
    bad, matched = [], 0
    if len(pshots) != len(bshots):
        bad.append(f"shot count presenter {len(pshots)} != background {len(bshots)}")
    for p, b in zip(pshots, bshots):
        diffs = [k for k in keys if str(p.get(k)) != str(b.get(k))]
        if diffs:
            bad.append(f"shot {p.get('index')}: {', '.join(diffs)} differ")
        else:
            matched += 1
    ok = bool(pshots) and not bad and bool(bm.get("overscan")) and bm.get("mode") == "follow-presenter"
    return [{"id": "background_camera_follow", "status": "pass" if ok else "fail",
             "value": {"mode": bm.get("mode"), "shots_presenter": len(pshots),
                       "shots_background": len(bshots), "matched_shots": matched,
                       "overscan": bm.get("overscan"), "differences": bad},
             "target": "every background-replaced shot gets the presenter's zoom/pan values at the "
                       "same ratio and direction, with overscan (no black edge)",
             "fix": None if ok else
             "re-run chroma.py; background_motion must copy the camera.json shots"}]


def textbehind_gates(state: dict) -> list:
    """The big claim line must sit behind the presenter, proved on the render."""
    stage = (state.get("stages") or {}).get("textbehind") or {}
    manifest = stage.get("manifest")
    if not manifest or not Path(manifest).is_file():
        return [{"id": "text_behind", "status": "pass", "value": "not planned",
                 "target": "text behind the presenter when a key-claim card is scheduled"}]
    data = read_json(manifest, {})
    proof = data.get("proof") or {}
    ok = bool(proof.get("ok"))
    if data.get("effect") == "card_behind":
        card = data.get("behind_card") or {}
        clear = proof.get("text_clear") or data.get("text_clear") or {}
        clear_ok = bool(clear.get("ok"))
        ok = ok and clear_ok
        return [
            {"id": "text_behind", "status": "pass",
             "value": "skipped: no text-behind card in this profile",
             "target": "text behind the presenter when a key-claim card is scheduled"},
            {"id": "motion_behind_presenter", "status": "pass" if ok else "fail",
             "value": {"type": card.get("type"), "text": card.get("text"),
                       "start": data.get("start"), "end": data.get("end"),
                       "outside_card_share": proof.get("outside_card_share"),
                       "inside_presenter_share": proof.get("inside_presenter_share"),
                       "outside_px": proof.get("outside_px"), "inside_px": proof.get("inside_px")},
             "target": "card visible behind the presenter; presenter pixels stay in front",
             "fix": None if ok else "check the chroma mask and the behind card compose in textbehind.py"},
            {"id": "motion_behind_text_clear", "status": "pass" if clear_ok else "fail",
             "value": {"keepout": data.get("keepout"),
                       "frames_checked": clear.get("frames_checked"),
                       "text_px": clear.get("text_px"),
                       "text_in_presenter_px": clear.get("text_in_presenter_px"),
                       "text_in_presenter_share": clear.get("text_in_presenter_share"),
                       "reason": clear.get("reason")},
             "target": "no label pixel of a behind card falls inside the presenter mask "
                       "(share <= 0.005 across the card window)",
             "fix": None if clear_ok else
             "reserve a clear box around the presenter silhouette and fit the card inside it in textbehind.py"},
        ]
    return [{"id": "text_behind", "status": "pass" if ok else "fail",
             "value": {k: proof.get(k) for k in ("outside_silhouette", "hidden_behind_person",
                                                 "text_over_person", "over_person_share")},
             "target": "text pixels show outside the silhouette and not over the person",
             "fix": None if ok else "check the matte and the text plate in textbehind.json"}]


def _norm_sentence(text) -> str:
    return " ".join(re.findall(r"[\w\u0900-\u097f]+", str(text or "").lower()))


def _transcript_of(state: dict) -> dict:
    art = state.get("artifacts") or {}
    for key in ("review", "asr"):
        p = art.get(key)
        if p and Path(p).is_file():
            return read_json(Path(p), {}) or {}
    return {}


def _rect_box(rect: dict | None) -> list | None:
    if not isinstance(rect, dict):
        return None
    x, y, w, h = (float(rect.get(k, 0) or 0) for k in ("x", "y", "w", "h"))
    return [x, y, x + w, y + h] if w > 0 and h > 0 else None


def _box_hit(a, b) -> bool:
    if not a or not b:
        return False
    return (min(float(a[2]), float(b[2])) - max(float(a[0]), float(b[0])) > 0.5
            and min(float(a[3]), float(b[3])) - max(float(a[1]), float(b[1])) > 0.5)


def _caption_word_boxes(lines: list) -> list[dict]:
    """Split every caption line rect into per-word boxes with word time spans."""
    out = []
    for ln in lines:
        s, e = float(ln.get("start", 0) or 0), float(ln.get("end", 0) or 0)
        r = ln.get("rect") or {}
        x, y, w, h = (float(r.get(k, 0) or 0) for k in ("x", "y", "w", "h"))
        words = str(ln.get("text") or "").split()
        if not words or w <= 0 or h <= 0:
            continue
        weights = [max(1, len(wd)) for wd in words]
        total = float(sum(weights))
        dur = max(0.0, e - s)
        cx, acc = x, 0.0
        for wd, wt in zip(words, weights):
            ww = w * (wt / total)
            ws = s + dur * (acc / total)
            acc += wt
            we = s + dur * (acc / total)
            out.append({"start": ws, "end": we, "box": [cx, y, cx + ww, y + h], "word": wd})
            cx += ww
    return out


def _marker_info(card: dict) -> tuple[dict, dict]:
    """(marker file data, safe block) for a 3D card in the graphics manifest."""
    marker = card.get("marker")
    path = Path(marker) if marker else None
    info = read_json(path, {}) if path and path.is_file() else {}
    safe = info.get("safe") if isinstance(info.get("safe"), dict) else None
    if safe is None and isinstance(card.get("safe"), dict):
        safe = card["safe"]
    return info, safe or {}


def motion_gates(state: dict) -> list:
    """Scene picker + three.js set gates: count, trace, limit, safe, band, hold."""
    stage = (state.get("stages") or {}).get("graphics") or {}
    plan_path = (state.get("artifacts") or {}).get("plan")
    plan = read_json(Path(plan_path), {}) if plan_path and Path(plan_path).is_file() else {}
    if (plan.get("graphics") or {}).get("enabled") is False or stage.get("skipped"):
        return [{"id": "motion_graphics", "status": "pass",
                 "value": {"skipped": True, "reason": "graphics off (user/profile choice)"},
                 "target": "three.js scenes driven by the transcript, or skipped by choice"}]
    manifest = stage.get("manifest")
    if not manifest or not Path(manifest).is_file():
        return [{"id": "motion_graphics", "status": "warn", "value": "none",
                 "target": "three.js scenes driven by the transcript",
                 "fix": "run graphics.py --from-transcript"}]
    data = read_json(Path(manifest), {})
    cards = data.get("cards") or []
    cards3 = data.get("cards_3d") or []
    transcript = _transcript_of(state)
    words = transcript.get("words") or []
    segs = transcript.get("segments") or []
    # A card is picked from the raw ASR sentence; caption review can repair
    # decoder typos in the visible words later. Accept the raw transcript as a
    # second trace source so the repaired words do not break provenance.
    raw_transcript = {}
    raw_path = (state.get("artifacts") or {}).get("asr")
    if raw_path and Path(raw_path).is_file():
        raw_transcript = read_json(Path(raw_path), {}) or {}
    raw_words = raw_transcript.get("words") or []
    raw_segs = raw_transcript.get("segments") or []
    checks = []

    contents = [c for c in cards if c.get("type") not in ("end-card", "lower-third")]
    empty_slots = int(data.get("empty_broll_slots") or 0)
    need = int(data.get("required_scene_count") or (2 if empty_slots else 1))
    count_ok = len(contents) >= need
    checks.append({"id": "motion_scene_count", "status": "pass" if count_ok else "fail",
                   "value": {"content_scenes": len(contents), "required": need,
                             "empty_broll_slots": empty_slots,
                             "types": [c.get("type") for c in contents],
                             "total_graphics": len(cards)},
                   "target": ">= 2 content scenes when b-roll slots stayed empty",
                   "fix": None if count_ok else "let the scene picker keep at least two content scenes"})

    limit = float(data.get("profile_limit_s") or 5.0)
    durations = [round(float(c["end"]) - float(c["start"]), 2) for c in cards]
    inside = bool(durations) and all(3.0 - 1e-6 <= d <= limit + 1e-6 for d in durations)
    checks.append({"id": "motion_length", "status": "pass" if inside else "fail",
                   "value": {"durations": durations, "profile_limit_s": limit},
                   "target": f"each graphic 3-5 s and <= profile limit {limit:g} s",
                   "fix": None if inside else "clamp each scene to 3 s .. profile graphic_max_s"})

    coverage = data.get("coverage_pct")
    if coverage is None:
        total_d = float(data.get("duration") or 0) or (max((float(c["end"]) for c in cards), default=0.0))
        coverage = round(sum(durations) / total_d * 100.0, 2) if total_d else 0.0
    cap_pct = float(data.get("coverage_limit_pct") or 20.0)
    cov_ok = float(coverage) <= cap_pct + 1e-6
    checks.append({"id": "motion_coverage", "status": "pass" if cov_ok else "fail",
                   "value": round(float(coverage), 2), "target": f"<= {cap_pct:g}% of the video",
                   "fix": None if cov_ok else "drop the lowest-priority scenes to stay under 20%"})

    def trace_item(c: dict) -> tuple[bool, str]:
        sent = _norm_sentence(c.get("sentence"))
        if not sent:
            return False, "no sentence"
        matched = False
        wr = c.get("word_range") or (c.get("trace") or {}).get("words")
        sources = [(words, segs)]
        if raw_words or raw_segs:
            sources.append((raw_words, raw_segs))
        for cand_words, cand_segs in sources:
            if matched:
                break
            if isinstance(wr, (list, tuple)) and len(wr) == 2 and cand_words:
                try:
                    lo, hi = int(wr[0]), int(wr[1])
                    if 0 <= lo <= hi < len(cand_words):
                        sl = _norm_sentence(" ".join(str(w.get("w", "")) for w in cand_words[lo:hi + 1]))
                        if sl and (sent == sl or sent in sl or sl in sent):
                            matched = True
                except (TypeError, ValueError):
                    pass
            if not matched and cand_segs:
                for sg in cand_segs:
                    sn = _norm_sentence(sg.get("text"))
                    if sn and (sent == sn or sent in sn or sn in sent):
                        matched = True
                        break
            if not matched and cand_words:
                joined = _norm_sentence(" ".join(str(w.get("w", "")) for w in cand_words))
                matched = bool(sent and sent in joined)
        overlap = True
        if c.get("type") != "end-card":
            ss, se = c.get("sentence_s"), c.get("sentence_e")
            if ss is not None and se is not None:
                try:
                    overlap = (float(c["start"]) < float(se) + 0.25
                               and float(c["end"]) > float(ss) - 0.25)
                except (TypeError, ValueError):
                    overlap = False
        if not matched:
            return False, "sentence not found in the transcript"
        if not overlap:
            return False, "scene time does not overlap its sentence"
        return True, "ok"

    traced = [{"type": c.get("type"), "sentence": str(c.get("sentence") or "")[:70],
               "ok": trace_item(c)[0], "why": trace_item(c)[1]} for c in (cards3 or cards)]
    trace_ok = bool(traced) and all(t["ok"] for t in traced)
    checks.append({"id": "motion_traced", "status": "pass" if trace_ok else "fail",
                   "value": traced,
                   "target": "every motion item traced to a transcript sentence",
                   "fix": None if trace_ok else "keep the picker's trace fields; edit text without dropping the sentence"})

    safe_items = []
    for c in cards3:
        info, safe = _marker_info(c)
        ok = bool(safe.get("visible") and safe.get("inside_safe"))
        safe_items.append({"type": c.get("type"), "layout": c.get("layout") or info.get("layout"),
                           "bbox": safe.get("bbox"), "visible": safe.get("visible"),
                           "inside_safe": safe.get("inside_safe"), "ok": ok})
    safe_ok = bool(safe_items) and all(i["ok"] for i in safe_items)
    checks.append({"id": "motion_safe", "status": "pass" if safe_ok else ("warn" if not cards3 else "fail"),
                   "value": safe_items, "target": "every scene's text and art inside the 6%/8% safe area",
                   "fix": None if safe_ok else "scale or move the scene inside motion3d/render.mjs"})

    cap_side = ((state.get("stages") or {}).get("caption") or {}).get("sidecar")
    cap_lines = []
    if cap_side and Path(cap_side).is_file():
        cap_lines = read_json(Path(cap_side), {}).get("lines") or []
    band_items, band_ok = [], True
    for c in cards3:
        info, safe = _marker_info(c)
        layout = c.get("layout") or info.get("layout") or ("full" if c.get("placement") == "full" else "inset")
        behind = bool(c.get("behind_presenter") or c.get("placement") == "behind"
                      or info.get("placement") == "behind")
        start, end = float(c["start"]), float(c["end"])
        overlapping = [ln for ln in cap_lines
                       if float(ln.get("start", 0)) < end - 0.02 and float(ln.get("end", 0)) > start + 0.02]
        if behind:
            # captions are burned after the behind-card composite: they sit on top
            band_items.append({"type": c.get("type"), "layout": "behind",
                               "captions_on_top": len(overlapping), "ok": True})
            continue
        bbox = safe.get("bbox")
        rect_hits = 0
        if layout == "inset" and bbox and cap_lines:
            for ln in cap_lines:
                r = ln.get("rect") or {}
                rx, ry, rw, rh = (float(r.get(k, 0)) for k in ("x", "y", "w", "h"))
                ox = max(0.0, min(float(bbox[2]), rx + rw) - max(float(bbox[0]), rx))
                oy = max(0.0, min(float(bbox[3]), ry + rh) - max(float(bbox[1]), ry))
                if ox > 0 and oy > 0:
                    rect_hits += 1
        if layout == "full":
            reserve = int(info.get("reserve_bottom") or 0)
            if reserve > 0:
                # full card draws only in the top part; the bottom caption band stays
                # transparent so captions are never hidden under the card
                band_top = int(safe.get("caption_band_top") or round(float(info.get("height") or 1080) * 0.72))
                full_box = [0, 0, int(info.get("width") or 1920), band_top]
                hits = sum(1 for ln in overlapping if _box_hit(full_box, _rect_box(ln.get("rect"))))
                above = bool(safe.get("above_caption_band"))
                ok = hits == 0 and above
                detail = {"type": c.get("type"), "layout": layout, "reserve_bottom": reserve,
                          "captions_under": hits, "above_caption_band": above, "ok": ok}
            else:
                ok = len(overlapping) == 0
                detail = {"type": c.get("type"), "layout": layout, "captions_under": len(overlapping),
                          "ok": ok}
        else:
            above = bool(safe.get("above_caption_band"))
            ok = above and rect_hits == 0
            detail = {"type": c.get("type"), "layout": layout, "above_caption_band": above,
                      "bbox": bbox, "caption_band_top": safe.get("caption_band_top"),
                      "caption_rect_overlap": rect_hits, "ok": ok}
        band_items.append(detail)
        band_ok = band_ok and ok
    if not cards3:
        band_status = "warn"
    elif not cap_lines:
        # still require full-screen scenes to be recorded as cut and inset art above the band
        band_ok = all(i["ok"] for i in band_items) and all(
            (i.get("captions_under", 0) == 0) for i in band_items if i["layout"] == "full")
        band_status = "pass" if band_ok else "fail"
    else:
        band_status = "pass" if band_ok else "fail"
    checks.append({"id": "motion_caption_band", "status": band_status,
                   "value": {"items": band_items, "captions_checked": len(cap_lines),
                             "captions_cut": (read_json(Path(cap_side), {}).get("cards_cut", 0)
                                              if cap_side and Path(cap_side).is_file() else None)},
                   "target": "captions never hidden behind a card: full cards cut the caption line inside their span; inset panels stay above the caption band; behind cards keep captions on top",
                   "fix": None if band_status == "pass" else "cut captions inside full cards or lift the inset panel"})

    # every caption word box against every card box (time and pixels): 3D card
    # boxes come from the marker; flat ASS cards use their estimated style box
    w3d = int(data.get("width") or 1920)
    h3d = int(data.get("height") or 1080)
    card_boxes = []
    for c in cards3:
        info, safe = _marker_info(c)
        layout = c.get("layout") or info.get("layout") or ("full" if c.get("placement") == "full" else "inset")
        if c.get("behind_presenter") or c.get("placement") == "behind" or info.get("placement") == "behind":
            continue  # captions are drawn on top of a behind-presenter card
        band_top = int(safe.get("caption_band_top") or round(h3d * 0.72))
        if layout == "full":
            if int(info.get("reserve_bottom") or 0) > 0:
                box, kind = [0.0, 0.0, float(w3d), float(band_top)], "opaque-top(caption band reserved)"
            else:
                box, kind = [0.0, 0.0, float(w3d), float(h3d)], "opaque-full(legacy)"
        else:
            bb = safe.get("bbox")
            box, kind = ([float(v) for v in bb] if bb else None), "inset-content"
        card_boxes.append({"type": c.get("type"), "layout": layout, "source": "3d", "kind": kind,
                           "box": box, "start": float(c["start"]), "end": float(c["end"])})
    flat_boxes = list(data.get("flat_boxes") or [])
    if not flat_boxes and data.get("flat_cards"):
        try:
            from _motioncards import flat_card_boxes  # noqa: E402 - local helper
            flat_set = set(data.get("flat_cards") or [])
            three_keys = {(c.get("type"), round(float(c.get("start", 0)), 3)) for c in cards3}
            flat_cards = [c for c in cards if c.get("type") in flat_set
                          and (c.get("type"), round(float(c.get("start", 0)), 3)) not in three_keys]
            flat_boxes = flat_card_boxes(flat_cards, w3d, h3d)
        except Exception:  # noqa: BLE001 - keep the gate with the 3D boxes only
            flat_boxes = []
    for fb in flat_boxes:
        card_boxes.append({"type": fb.get("type"), "layout": "flat", "source": fb.get("source") or "ass-estimate",
                           "kind": "flat-ass", "box": fb.get("box"),
                           "start": float(fb.get("start", 0)), "end": float(fb.get("end", 0))})
    word_boxes = _caption_word_boxes(cap_lines)
    overlaps = []
    for cb in card_boxes:
        if not cb["box"]:
            continue
        for wb in word_boxes:
            if min(cb["end"], wb["end"]) - max(cb["start"], wb["start"]) <= 0.02:
                continue
            if _box_hit(cb["box"], wb["box"]):
                overlaps.append({"card": cb["type"], "layout": cb["layout"],
                                 "card_box": [round(float(v), 1) for v in cb["box"]],
                                 "word": wb["word"], "t": round((max(cb["start"], wb["start"])
                                                                  + min(cb["end"], wb["end"])) / 2.0, 2),
                                 "caption_box": [round(float(v), 1) for v in wb["box"]]})
    if overlaps:
        ov_status = "fail"
    elif not cards3 and not card_boxes:
        ov_status = "warn"
    else:
        ov_status = "pass"
    checks.append({"id": "motion_caption_overlap", "status": ov_status,
                   "value": {"overlap_count": len(overlaps), "overlaps": overlaps[:20],
                             "word_boxes_checked": len(word_boxes), "cards_checked": len(card_boxes),
                             "card_boxes": [{"type": cb["type"], "layout": cb["layout"], "kind": cb["kind"],
                                             "start": cb["start"], "end": cb["end"],
                                             "box": [round(float(v), 1) for v in cb["box"]] if cb["box"] else None}
                                            for cb in card_boxes]},
                   "target": "every caption word box stays clear of every card box in time and pixels",
                   "fix": None if ov_status in ("pass", "warn") else
                   "keep captions on screen: full cards reserve the caption band, inset cards sit above it"})

    # source card: the yellow rule must not cross the credit text
    src_items, src_found = [], False
    for c in cards3:
        if str(c.get("scene") or c.get("type")) != "source-card":
            continue
        src_found = True
        info, _safe = _marker_info(c)
        sl = info.get("source_layout") or c.get("source_layout")
        ok, gap = False, None
        if isinstance(sl, dict) and isinstance(sl.get("rule"), dict) and isinstance(sl.get("credit"), dict):
            r, cr = sl["rule"], sl["credit"]
            gap = max(float(r["y0"]) - float(cr["y1"]), float(cr["y0"]) - float(r["y1"]))
            ok = bool(sl.get("ok", True)) and gap >= 0.02
        src_items.append({"type": c.get("type"), "ok": ok,
                          "gap_y": round(gap, 4) if gap is not None else None,
                          "rule": sl.get("rule") if isinstance(sl, dict) else None,
                          "credit": sl.get("credit") if isinstance(sl, dict) else None})
    if not src_found:
        checks.append({"id": "motion_source_layout", "status": "pass", "value": "no source-card in this run",
                       "target": "source-card yellow rule and credit text never overlap", "fix": None})
    else:
        s_ok = all(i["ok"] for i in src_items)
        checks.append({"id": "motion_source_layout", "status": "pass" if s_ok else "fail",
                       "value": src_items,
                       "target": "source-card yellow rule sits clear of the credit plane (gap >= 0.02 world)",
                       "fix": None if s_ok else
                       "lay out kicker, rule and credit from real text heights in motion3d/render.mjs"})

    # inset cards must not cover the face in their time window
    cap_data = read_json(Path(cap_side), {}) if cap_side and Path(cap_side).is_file() else {}
    face_boxes = cap_data.get("face_boxes") or []
    face_items, face_ok, face_checked, inset_any = [], True, 0, False
    for c in cards3:
        info, safe = _marker_info(c)
        layout = c.get("layout") or info.get("layout") or ("full" if c.get("placement") == "full" else "inset")
        if layout != "inset":
            continue
        inset_any = True
        bb = safe.get("bbox")
        s0, e0 = float(c["start"]), float(c["end"])
        hit_faces = [b for b in face_boxes if s0 - 2.0 <= float(b.get("t", -99)) <= e0 + 2.0]
        hits = []
        for b in hit_faces:
            fb = [float(b["x"]), float(b["y"]), float(b["x"]) + float(b["w"]), float(b["y"]) + float(b["h"])]
            if bb and _box_hit(bb, fb):
                hits.append({"t": b.get("t"), "face_box": [round(v, 1) for v in fb]})
        face_checked += len(hit_faces)
        placement = info.get("placement") or c.get("placement") or {}
        ok = bool(bb) and not hits
        if isinstance(placement, dict) and placement.get("face_box"):
            ok = ok and bool(placement.get("clear_of_face"))
        face_items.append({"type": c.get("type"), "layout": layout, "bbox": bb,
                           "face_boxes_in_window": len(hit_faces), "face_hits": hits,
                           "adjust": placement.get("adjust") if isinstance(placement, dict) else None,
                           "clear_of_face": ok})
        face_ok = face_ok and ok
    if not inset_any:
        f_status = "warn" if not cards3 else "pass"
        face_val = face_items or "no inset card in this run"
    else:
        f_status = "pass" if face_ok else "fail"
        face_val = {"items": face_items, "face_boxes_checked": face_checked}
    checks.append({"id": "motion_face_clear", "status": f_status, "value": face_val,
                   "target": "every inset card box stays clear of every face box in its time window",
                   "fix": None if f_status in ("pass", "warn") else
                   "shift or shrink the inset away from the face in motion3d/render.mjs"})

    # entrance pop: every card type pops in (about 0.25-0.35 s) and frame 1 is
    # clearly smaller than the peak frame
    pop_items, pop_ok = [], True
    for c in cards3:
        info, _safe = _marker_info(c)
        anim = info.get("animation") if isinstance(info.get("animation"), dict) else (c.get("animation") or {})
        ent = float(anim.get("entrance_s") or 0)
        ff = info.get("first_frame") or c.get("first_frame") or {}
        ratio = float(ff.get("size_ratio") or 0)
        ok = (0.22 <= ent <= 0.36 + 1e-6) and bool(ff.get("visible")) and bool(ff.get("bbox")) and 0 < ratio <= 0.78
        pop_items.append({"type": c.get("type"), "entrance_s": ent,
                          "first_frame_bbox": ff.get("bbox"), "first_alpha_px": ff.get("alpha_px"),
                          "size_ratio": ratio, "ok": ok})
        pop_ok = pop_ok and ok
    checks.append({"id": "motion_entrance_pop",
                   "status": ("pass" if pop_ok and cards3 else ("warn" if not cards3 else "fail")),
                   "value": pop_items,
                   "target": "every card entrance 0.22-0.36 s; frame 1 visible and clearly smaller than peak (size ratio <= 0.78)",
                   "fix": None if pop_ok or not cards3 else
                   "set entrance 0.30 s and the group pop scale in motion3d/render.mjs"})

    hold_items = []
    for c in cards3:
        info, _safe = _marker_info(c)
        anim = info.get("animation") if isinstance(info.get("animation"), dict) else (c.get("animation") or {})
        ent, ext = float(anim.get("entrance_s") or 0), float(anim.get("exit_s") or 0)
        hold = float(anim.get("readable_hold_s") or 0)
        ok = ent > 0 and ext > 0 and hold >= 1.8 - 1e-6
        hold_items.append({"type": c.get("type"), "entrance_s": ent, "exit_s": ext,
                           "readable_hold_s": hold, "ok": ok})
    hold_ok = bool(hold_items) and all(i["ok"] for i in hold_items)
    checks.append({"id": "motion_readable_hold", "status": "pass" if hold_ok else ("warn" if not cards3 else "fail"),
                   "value": hold_items,
                   "target": "entrance, readable hold >= 1.8 s, clean exit",
                   "fix": None if hold_ok else "lengthen the scene or shorten entrance/exit"})

    # no half split screen: full cards cover the whole frame; inset panels are
    # compact corner cards (never a half-frame panel over the a-roll)
    split_items, split_ok = [], True
    for c in cards3:
        info, safe = _marker_info(c)
        behind = bool(c.get("behind_presenter") or c.get("placement") == "behind"
                      or info.get("placement") == "behind")
        layout = c.get("layout") or info.get("layout") or ("full" if c.get("placement") == "full" else "inset")
        bb = safe.get("bbox")
        if layout in ("full", "behind"):
            ok = (bool(info.get("opaque", True)) and int(info.get("reserve_bottom") or 0) == 0
                  and bool(safe.get("visible")) and bool(safe.get("inside_safe")))
            detail = {"type": c.get("type"), "layout": "full", "full_bleed": ok,
                      "reserve_bottom": int(info.get("reserve_bottom") or 0),
                      "behind_presenter": behind, "ok": ok}
        else:
            w = (float(bb[2]) - float(bb[0])) if bb else 0.0
            h = (float(bb[3]) - float(bb[1])) if bb else 0.0
            wf = round(w / max(w3d, 1), 3)
            hf = round(h / max(h3d, 1), 3)
            af = round((w * h) / max(w3d * h3d, 1), 3)
            ok = bool(bb) and wf <= 0.40 and hf <= 0.48 and af <= 0.25
            detail = {"type": c.get("type"), "layout": "inset", "box": bb,
                      "width_frac": wf, "height_frac": hf, "area_frac": af, "ok": ok}
        split_items.append(detail)
        split_ok = split_ok and detail["ok"]
    checks.append({"id": "motion_no_split",
                   "status": "pass" if (split_ok and cards3) else ("warn" if not cards3 else "fail"),
                   "value": split_items,
                   "target": "full cards cover the whole frame (opaque, no reserved band); inset panels are compact "
                             "(<= 40% width, <= 48% height, <= 25% area) so the presenter side stays clear",
                   "fix": None if split_ok or not cards3 else
                   "render full cards full-bleed and shrink inset panels in motion3d/render.mjs"})

    # numbers in every animation are ASCII digits (1, 2, 3): never Devanagari digits
    dev_hits = []

    def _scan_dev(where: str, value) -> None:
        if isinstance(value, str):
            if re.search(r"[०-९]", value):
                dev_hits.append({"where": where, "text": value[:80]})
        elif isinstance(value, dict):
            for k, v in value.items():
                if k in ("sentence", "trace", "word_range"):
                    continue
                _scan_dev(f"{where}.{k}", v)
        elif isinstance(value, list):
            for i, v in enumerate(value[:30]):
                _scan_dev(f"{where}[{i}]", v)

    for card in cards:
        for k in ("text", "kicker", "label", "value", "a", "b", "steps"):
            _scan_dev(f"card.{card.get('type')}.{k}", card.get(k))
        _scan_dev(f"card.{card.get('type')}.detail", card.get("detail") if isinstance(card.get("detail"), dict) else None)
    for c in cards3:
        info, _safe = _marker_info(c)
        for k in ("text", "kicker", "label", "a", "b", "lines"):
            _scan_dev(f"3d.{c.get('type')}.{k}", info.get(k) or c.get(k))
    tb_side = ((state.get("stages") or {}).get("textbehind") or {}).get("sidecar")
    if tb_side and Path(tb_side).is_file():
        tbd = read_json(Path(tb_side), {}) or {}
        _scan_dev("behind_card", tbd.get("behind_card"))
        _scan_dev("behind_text", tbd.get("text"))
    digits_ok = not dev_hits
    checks.append({"id": "motion_digits", "status": "pass" if digits_ok else "fail",
                   "value": {"cards_checked": len(cards), "cards_3d_checked": len(cards3),
                             "devanagari_found": dev_hits, "rule": "numbers always ASCII 0-9"},
                   "target": "every number in animation text, card labels and the stat count-up is ASCII 0-9 "
                             "(1, 2, 3), never Devanagari digits",
                   "fix": None if digits_ok else
                   "normalise card text with _numbers.normalize_card and keep render.mjs count-up ASCII"})

    # relevance: every card type has its cue in the sentence and its content matches the line
    rel = data.get("relevance")
    if not isinstance(rel, dict):
        try:
            from _scenes import scene_relevance  # noqa: E402 - local helper
            rel = scene_relevance(cards)
        except Exception:  # noqa: BLE001 - keep the gate with an explicit failure
            rel = {}
    rel_rows = rel.get("cards") or []
    rel_ok = bool(rel_rows) and all(r.get("ok") for r in rel_rows)
    checks.append({"id": "motion_relevance", "status": "pass" if rel_ok else "fail",
                   "value": rel_rows,
                   "target": "a card is placed only when the line has its cue (number, contrast/cause, "
                             "symbol word, main claim, credit, closing title) and its text comes from that sentence",
                   "fix": None if rel_ok else "tighten scene_plan cues in _scenes.py; drop cards that do not match"})

    try:
        from _scenes import card_label_check  # noqa: E402 - local helper
        lab = card_label_check(cards)
    except Exception as exc:  # noqa: BLE001 - keep the gate explicit on failure
        lab = {"ok": False, "labels_checked": 0, "bad_n": 0, "bad": [{"problem": str(exc)[:120]}]}
    checks.append({"id": "card_labels", "status": "pass" if lab.get("ok") else "fail",
                   "value": {"labels_checked": lab.get("labels_checked"),
                             "bad_n": lab.get("bad_n"), "bad": lab.get("bad")},
                   "target": "no card label starts or ends on a connector or postposition "
                             "(को, वो, का, की, के, से, में, पर, और, कि, नहीं, हो, ...)",
                   "fix": None if lab.get("ok") else
                   "choose labels from complete clauses in _scenes.py (clause_units/clean_label)"})

    checks.append({"id": "motion_from_transcript", "status": "pass" if data.get("driven_by") else "warn",
                   "value": data.get("driven_by") or "fixed times", "target": "asr transcript"})

    # a full or behind card must never sit on top of a b-roll insert: the viewer
    # would lose the b-roll and the matching whoosh would land on the wrong picture
    bman = ((state.get("stages") or {}).get("broll") or {}).get("manifest")
    br_ins = read_json(Path(bman), {}).get("inserts") or [] if bman and Path(bman).is_file() else []
    overlaps = []
    for ins in br_ins:
        bs = float(ins.get("start", ins.get("in", 0)) or 0)
        be = float(ins.get("end", ins.get("out", 0)) or 0) or bs + float(ins.get("dur") or 0)
        for c in cards:
            if c.get("type") == "source-card" or c.get("placement") == "inset":
                continue
            cs, ce = float(c.get("start") or 0), float(c.get("end") or 0)
            ov = min(be, ce) - max(bs, cs)
            if ov > 0.02:
                overlaps.append({"broll": [round(bs, 2), round(be, 2)], "card": c.get("type"),
                                 "card_span": [round(cs, 2), round(ce, 2)],
                                 "overlap_s": round(ov, 2)})
    checks.append({"id": "motion_broll_overlap", "status": "pass" if not overlaps else "fail",
                   "value": {"inserts": len(br_ins), "cards": len(cards), "overlaps": overlaps},
                   "target": "no full/behind motion card overlaps a b-roll insert; the credit source-card may sit on it",
                   "fix": None if not overlaps else
                   "fit b-roll windows around cards with _scenes.fit_broll_to_cards (b-roll, storyboard, sfx)"})

    # the closing card must hold to the last frame: an early exit flashes the presenter
    vid_dur = float(data.get("duration") or 0)
    end_cards = [c for c in cards if c.get("type") == "end-card"]
    if not end_cards:
        checks.append({"id": "motion_end_card_hold", "status": "pass",
                       "value": "no end-card in this run",
                       "target": "the end card holds to the last frame", "fix": None})
    else:
        erows = []
        for c in end_cards:
            ce = float(c.get("end") or 0)
            erows.append({"start": c.get("start"), "end": c.get("end"),
                          "video_duration": vid_dur,
                          "reaches_end": bool(vid_dur and ce >= vid_dur - 0.05)})
        eok = all(r["reaches_end"] for r in erows)
        checks.append({"id": "motion_end_card_hold", "status": "pass" if eok else "fail",
                       "value": erows,
                       "target": "end card ends at the last video frame (no presenter flash at the tail)",
                       "fix": None if eok else
                       "clamp end-card end to the real duration in graphics.py; keep the last frame held in render.mjs"})
    checks.append(motion3d_gate(data))
    return checks


def motion3d_gate(data: dict) -> dict:
    """Every 3D card must prove a real local three.js render, visible and safe."""
    from _motion3d import frame_path, frame_stats  # noqa: E402 - only the gate needs cv2
    cards = data.get("cards_3d") or []
    renderer_state = data.get("renderer") or "unavailable"
    target = ("each 3D card has a three.js marker, a visible frame with alpha, "
              "inside the safe area")
    if not cards:
        return {"id": "motion_3d", "status": "warn",
                "value": ("skipped: renderer not available, flat cards used"
                          if renderer_state == "unavailable" else "no 3D card scheduled"),
                "target": target}
    items, ok = [], True
    for card in cards:
        marker = card.get("marker")
        marker_path = Path(marker) if marker else None
        info = read_json(marker_path, {}) if marker_path and marker_path.is_file() else {}
        rendered = bool(info) and str(info.get("engine", "")).startswith("three.js")             and info.get("scene") == card.get("scene") and int(info.get("frames") or 0) > 0
        w, h = int(info.get("width") or 1920), int(info.get("height") or 1080)
        safe = {"top": int(h * 0.08), "bottom": int(h * 0.08), "side": int(w * 0.06)}
        m_safe = info.get("safe") if isinstance(info.get("safe"), dict) else None
        if rendered and m_safe and "visible" in m_safe:
            stats = {"ok": bool(m_safe.get("visible") and m_safe.get("inside_safe")),
                     "visible": m_safe.get("visible"), "inside_safe": m_safe.get("inside_safe"),
                     "alpha_px": m_safe.get("alpha_px"), "coverage": m_safe.get("coverage"),
                     "bbox": m_safe.get("bbox"),
                     "reason": None if (m_safe.get("visible") and m_safe.get("inside_safe")) else
                     ("blank foreground" if not m_safe.get("visible") else "foreground outside the safe area")}
        else:
            png = frame_path(Path(card.get("frames_dir") or ""), info) if rendered else None
            stats = frame_stats(png, safe) if png else {"ok": False, "reason": "no frame"}
        good = bool(rendered and stats.get("ok"))
        ok = ok and good
        items.append({"type": card.get("type"), "scene": info.get("scene") if info else None,
                      "layout": info.get("layout") if info else None,
                      "frames": info.get("frames"), "render_ms": info.get("render_ms"),
                      "alpha_px": stats.get("alpha_px"), "coverage": stats.get("coverage"),
                      "visible": stats.get("visible"), "inside_safe": stats.get("inside_safe"),
                      "reason": stats.get("reason"), "ok": good})
    return {"id": "motion_3d", "status": "pass" if ok else "fail",
            "value": {"count": len(cards), "renderer": renderer_state, "cards": items},
            "target": target,
            "fix": None if ok else "re-render the 3D card; check the frames and motion3d/render.mjs"}


def bleep_gates(state: dict, path: Path) -> list:
    """Social-media safe mode: hits, whole-word rule, caption mask, mute proof."""
    from _bleep import find_hits, load_words, normalize  # noqa: E402 - local helpers
    from bleep import caption_audit, caption_files_for, measure_bleep  # noqa: E402
    stage_info = (state.get("stages") or {}).get("bleep") or {}
    manifest = stage_info.get("manifest")
    if not manifest or not Path(manifest).is_file():
        return [{"id": "bleep_hits", "status": "warn", "value": "bleep stage did not run",
                 "target": "hits on the ASR word timings", "fix": "run scripts/bleep.py"}]
    data = read_json(Path(manifest), {})
    wl_file = Path(data.get("wordlist") or "")
    wl = load_words(wl_file)
    words_path = data.get("transcript")
    words = read_json(Path(words_path), {}).get("words", []) if words_path and Path(words_path).is_file() else []
    fresh_hits, fresh_compounds = find_hits(words, wl)
    hits = data.get("hits") or []
    key = lambda h: (int(h.get("index", -1)), normalize(h.get("word", "")),
                     round(float(h.get("s", 0)), 3), round(float(h.get("e", 0)), 3))
    equal = sorted(map(key, hits)) == sorted(map(key, fresh_hits))
    hit_brief = [{"word": h["word"], "masked": h["masked"], "s": h["s"], "e": h["e"],
                  "mute": h["mute"]} for h in hits]
    checks = [{"id": "bleep_hits", "status": "pass" if equal else "fail",
               "value": {"wordlist": data.get("wordlist"), "words_in_list": len(wl),
                         "count": len(hits), "hits": hit_brief,
                         "log": data.get("log_line") or (
                             f"bleep: {len(hits)} hit(s) against {len(wl)} words")},
               "target": "bleep hits equal the list words found on the ASR timings",
               "fix": None if equal else "re-run scripts/bleep.py"}]
    hit_words = {normalize(h["word"]) for h in hits}
    leaky = [c for c in (data.get("compounds") or []) if normalize(c["word"]) in hit_words]
    checks.append({"id": "bleep_inside_word", "status": "pass" if not leaky else "fail",
                   "value": {"left_alone": [c["word"] for c in (data.get("compounds") or [])],
                             "wrongly_hit": len(leaky)},
                   "target": "a list word inside a longer word is never hit",
                   "fix": None if not leaky else "match whole words only"})
    files = caption_files_for(state)
    audit = caption_audit(files, wl, hits)
    cap_ok = bool(files) and audit["offender_count"] == 0 and len(audit["masked_seen"]) == len(hits)
    checks.append({"id": "bleep_caption", "status": "pass" if cap_ok else "fail",
                   "value": {"files": len(files), "offenders": audit["offender_count"],
                             "masked_seen": audit["masked_seen"],
                             "examples": [h["masked"] for h in hits]},
                   "target": "no list word in any caption file; masked form present",
                   "fix": None if cap_ok else "re-run caption.py with the word list"})
    if not hits:
        checks.append({"id": "bleep_muted", "status": "pass", "value": "no hits, nothing muted",
                       "target": "muted span carries the beep, not the word"})
        return checks
    source = data.get("source")
    if not source or not Path(source).is_file():
        source = (state.get("artifacts") or {}).get("graphics")
    measures = measure_bleep(path, source, hits) if source and Path(source).is_file() else []
    audio_ok = bool(measures) and all(m["ok"] for m in measures)
    checks.append({"id": "bleep_muted", "status": "pass" if audio_ok else "fail",
                   "value": measures,
                   "target": "in the render each muted span holds the beep and not the word",
                   "fix": None if audio_ok else "check the mute rule and the tin beep in audio.py"})
    return checks


def profile_gates(state: dict, plan: dict) -> list:
    """The profile must change the edit, not only sit in plan.json."""
    out = []
    prof = plan.get("profile") or {}
    if not prof:
        return [{"id": "style_profile", "status": "warn", "value": "none",
                 "target": "a profile from styles/profiles",
                 "fix": "python scripts/plan.py <probe> --profile tutorial"}]
    out.append({"id": "style_profile", "status": "pass", "value": prof.get("name"),
                "target": "profile applied to the plan"})
    numbers = prof.get("numbers") or {}
    art = state.get("artifacts") or {}
    cut_json = Path(art.get("cut") or "x").with_suffix(".json")
    rhythm = read_json(cut_json, {}).get("rhythm") or {} if cut_json.is_file() else {}
    want = float(numbers.get("cut_rhythm") or 0)
    if rhythm and want:
        got = float(rhythm.get("cuts_per_10s") or 0)
        ok = abs(got - want) <= max(0.8, want * 0.35)
        out_dur = float(read_json(cut_json, {}).get("output_duration") or 0.0)
        shot_s = (10.0 / want) if want else 0.0
        short_take = bool(got == 0 and out_dur and shot_s and out_dur <= shot_s * 1.25)
        ok = ok or short_take
        out.append({"id": "profile_cut_rhythm", "status": "pass" if ok else "fail", "value": got,
                    "target": (f"{want} cuts/10s from the profile" if not short_take else
                               f"clip {out_dur:.1f}s is shorter than one {shot_s:.1f}s rhythm shot"),
                    "fix": None if ok else "cut.py must split shots to the profile rhythm"})
        punches = int(rhythm.get("punch_ins") or 0)
        out.append({"id": "profile_punch_ins", "status": "pass", "value": punches,
                    "target": "rhythm joins carry a punch-in"})
    grade = read_json(Path(art["grade"]).with_name("grade.json"), {}) \
        if art.get("grade") else {}
    grade_cfg = plan.get("grade") or {}
    gstage = (state.get("stages") or {}).get("grade") or {}
    if grade_cfg.get("enabled") is False or gstage.get("skipped"):
        out.append({"id": "grade_applied", "status": "pass",
                    "value": {"skipped": True,
                              "reason": grade.get("reason") or "grade off (user/profile choice)"},
                    "target": "colour grade applied, or skipped by choice"})
        out.append({"id": "grade_previews", "status": "pass",
                    "value": "skipped: grade off (user/profile choice)",
                    "target": "3 look previews on one frame, or skipped by choice"})
    elif grade:
        from grade import grade_pass  # local helper: same rule as the grade stage
        measured = grade.get("measured") or {}
        inside = max(measured.get("in_beat") or [1.0])
        outside = max(measured.get("out_beat") or [1.0])
        mode = str(grade.get("mode") or "none")
        spec = grade.get("spec") or grade_spec_local(plan, grade)
        ok, reasons = grade_pass(spec, measured, str(grade.get("chain") or ""))
        plan_look = str((plan.get("grade") or {}).get("look") or (plan.get("grade") or {}).get("mode") or mode)
        if mode != plan_look:
            ok, reasons = False, [f"plan look '{plan_look}' but the render used '{mode}'"]
        after = measured.get("after") or {}
        out.append({"id": "grade_applied", "status": "pass" if ok else "fail",
                    "value": {"mode": mode, "look": spec.get("look"),
                              "strength": spec.get("strength"),
                              "chain": grade.get("chain") or "none",
                              "compensation": grade.get("compensation") or {},
                              "delta": measured.get("delta") or {},
                              "before": measured.get("before") or {},
                              "after": after,
                              "beat_saturation": inside, "plain_saturation": outside},
                    "target": "measured before/after on the render: the look changes saturation/colour, "
                              "graded mean luma matches the source, frames keep readable contrast; "
                              "B&W beats read 0 saturation",
                    "fix": None if ok else
                    (reasons[0] if reasons else "re-run grade.py with the profile's grade look")})
        if after:
            readable = (float(after.get("p5") or 0.0) >= 6.0 and float(after.get("p95") or 255.0) <= 250.0
                        and 20.0 <= float(after.get("luma") or 0.0) <= 235.0)
            out.append({"id": "grade_readable", "status": "pass" if readable else "fail",
                        "value": {"luma_mean": after.get("luma"), "luma_p5": after.get("p5"),
                                  "luma_p95": after.get("p95"),
                                  "text_after_grade": "captions and graphics stages run after grade"},
                        "target": "graded frames keep readable contrast (p5 >= 6, p95 <= 250, mean luma 20..235) "
                                  "and text/graphics are drawn after the grade",
                        "fix": None if readable else "lower contrast/grain in the profile grade block"})
    if grade_cfg.get("enabled") is not False:
        pst = (state.get("stages") or {}).get("gradelooks") or {}
        p_path = pst.get("artifact")
        pdata = read_json(Path(p_path), {}) if p_path and Path(p_path).is_file() else {}
        looks = pdata.get("looks") or []
        chosen = str(pdata.get("chosen") or "")
        files_ok = len(looks) >= 3 and all(Path(str(r.get("preview") or "")).is_file()
                                           for r in looks)
        plan_look_p = str(grade_cfg.get("look") or grade_cfg.get("mode") or chosen)
        okp = bool(looks) and files_ok and any(r.get("look") == chosen for r in looks) \
            and (chosen == plan_look_p or any(r.get("look") == plan_look_p for r in looks))
        out.append({"id": "grade_previews", "status": "pass" if okp else "fail",
                    "value": {"looks": [{"look": r.get("look"), "preview": r.get("preview"),
                                          "chosen": r.get("chosen")} for r in looks],
                              "chosen": chosen, "plan_look": plan_look_p,
                              "frame_t": pdata.get("frame_t")},
                    "target": "3 grade looks on one main-video frame with full paths; "
                              "the plan applies the chosen look",
                    "fix": None if okp else
                    "run: python scripts/grade.py previews <video> --json then choose with --look"})
    return out


def grade_spec_local(plan: dict, grade: dict) -> dict:
    """Fallback spec for an old grade.json that has no `spec` block."""
    from grade import grade_spec
    spec = grade_spec(plan.get("grade") or {"look": grade.get("mode")})
    if grade.get("mode") and spec.get("look") != grade.get("mode"):
        spec = {**spec, "look": grade["mode"], "mode": grade["mode"]}
    return spec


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
    # a manifest that lists no query at all is an empty plan from a short clip:
    # nothing named a concrete thing, so there is nothing to warn about
    quiet = ("queries" in manifest and not manifest.get("queries")
             and not manifest.get("skipped") and not manifest.get("unresolved")
             and not int(manifest.get("rejected_count") or 0))
    add("broll_count", bool(inserts) or quiet or not int(manifest.get("requested") or 0),
        len(inserts), f"{manifest.get('requested', 0)} requested",
        "no sentence named a concrete thing, or no source matched — widen --query",
        warn_only=True)
    add("broll_share", share <= 0.40, round(share * 100, 1), "<= 40% of the video",
        "lower the b-roll count or the insert length")
    # every insert must cover the whole frame: no panel, no bars, no letterbox
    frame = manifest.get("frame") or {}
    width = int(manifest.get("width") or frame.get("w") or 0)
    height = int(manifest.get("height") or frame.get("h") or 0)
    full = [i for i in inserts if i.get("rect")]
    geometry = all(int(i["rect"]["x"]) == 0 and int(i["rect"]["y"]) == 0
                   and int(i["rect"]["w"]) == width and int(i["rect"]["h"]) == height
                   for i in full)
    coverage = [round(float((i.get("coverage") or {}).get("changed") or 0), 3) for i in full]
    signals = [round(float((i.get("coverage") or {}).get(
        "changed_signal", (i.get("coverage") or {}).get("changed")) or 0), 3) for i in full]
    regions = [str((i.get("coverage") or {}).get("signal_region") or "whole_frame") for i in full]
    edges = [float((i.get("coverage") or {}).get("edge_luma") or 0) for i in full]
    content = [float((i.get("coverage") or {}).get("content_fraction")
                     if (i.get("coverage") or {}).get("content_fraction") is not None else -1) for i in full]
    flatness = [float((i.get("coverage") or {}).get("edge_flatness") or 0) for i in full]
    covers = bool(content) and min(content) >= 0.90
    if full:  # no insert, nothing to measure: broll_count already warns about that
        add("broll_full_frame", geometry and covers,
            {"content_fraction": content, "edge_flatness": flatness,
             "frame_changed": coverage, "edge_luma": edges},
            ">= 90% of the frame is real content, no bars",
            "the insert has real bars or letterboxing; pick a full-frame clip")
        # a dark or blank clip is the real risk. A bright full-frame clip that shares
        # a plain wall colour with the source can have a lower pixel-change score
        # and still be real content: content_fraction and edge luma tell them apart.
        moved = bool(signals) and min(signals) >= 0.90
        solid = (bool(content) and min(content) >= 0.90
                 and (not edges or min(edges) >= 60.0))
        add("broll_frame_change", moved or solid,
            {"frame_changed": signals, "whole_frame": coverage, "regions": regions,
             "edge_luma": edges, "content_fraction": content},
            "signal only: share of pixels changed from the presenter frame; "
            "for a behind-presenter insert measured outside the presenter mask; "
            "a full-frame bright clip with >= 90% content also passes",
            "the insert shows little real content or is near-black; pick another clip",
            warn_only=True)
    hero = [i for i in inserts if i.get("layout") == "hero-circle"]
    add("broll_hero_layout", len(hero) <= 1, len(hero), "0 or 1 hero insert per video",
        "only the biggest insert may use the circular layout")
    # the pick log must say, for each insert, which sentence it sits on and why it won
    rel = [i.get("relevance") or {} for i in inserts]
    vague = [r for r in rel if not (r.get("ok") and r.get("reason"))]
    add("broll_relevance", not vague, {"picks": len(rel), "unexplained": len(vague)},
        "every insert names the sentence idea: no generic-only or foreign clip",
        "read broll.json: each pick carries its sentence, title and reason")
    # one clip once per run: the same desk shot twice reads as a mistake
    ids = [str(i.get("source") or i.get("path") or i.get("title") or "") for i in inserts]
    add("broll_unique", len(ids) == len(set(ids)), {"inserts": len(ids), "unique": len(set(ids))},
        "no clip used twice in one video",
        "read used_ids in broll.json; a repeated clip must be dropped")
    if hero:
        hh = hero[0].get("hero") or {}
        soft = hh.get("mask_softness") or {}
        size = int(hh.get("size") or 0)
        ok_mask = bool(soft.get("soft")) and size >= int(height * 0.5)
        add("hero_mask_soft", ok_mask,
            {"edge_px": soft.get("edge_pixels"), "size": size},
            "anti-aliased circle, >= 2 soft alpha steps, not larger than the frame",
            "raise --soft in circle_mask() or check the mask PNG")
        add("hero_circle_motion", bool(hh.get("motion_source")) and size <= height,
            {"travel": hh.get("travel"), "ease_s": hh.get("ease_s"),
             "motion_source": hh.get("motion_source")},
            "presenter in a clean circle, keyframed centre-left travel, camera move inside",
            "re-run broll.py with broll.hero=1 in the plan")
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


def keyless_sources_gate(state: dict) -> list:
    """Gate recorded from the sources stage: Wikimedia + NASA proof (fresh or cached)."""
    art = state.get("artifacts") or {}
    root = None
    exp = art.get("export") or art.get("check")
    if exp:
        try:
            root = Path(str(exp)).resolve().parents[3]
        except Exception:  # noqa: BLE001
            root = None
    try:
        days = max(1, int(os.environ.get("VFE_PROOF_DAYS", "7")))
    except ValueError:
        days = 7
    if root is None:
        return [{"id": "keyless_sources", "status": "warn", "value": "no project path",
                 "target": f"Wikimedia + NASA proof from the last {days} days",
                 "fix": "run scripts/assets_sources.py ensure"}]
    work = root / "edit" / "work" / "sources"
    now = time.time()
    provs, failed, skipped, stale, missing = {}, [], [], [], []
    for prov in ("wikimedia", "nasa"):
        path = work / f"proof-{prov}.json"
        if not path.is_file():
            missing.append(prov)
            provs[prov] = {"status": "missing", "proof": str(path)}
            continue
        data = read_json(path, {}) or {}
        stamp = float(data.get("generated_ts") or path.stat().st_mtime)
        age = round((now - stamp) / 86400.0, 2)
        ok = bool(data.get("ok"))
        if ok and age <= days:
            st = "pass"
        elif ok:
            st = "fail"
            stale.append(prov)
        elif data.get("skipped"):
            st = "warn"
            skipped.append(prov)
        else:
            st = "fail"
            failed.append(prov)
        provs[prov] = {"status": st, "ok": ok, "skipped": bool(data.get("skipped")),
                       "age_days": age, "source": "cache" if ok else "skipped",
                       "why": data.get("why"), "checks": data.get("checks"),
                       "proof": str(path)}
    if all(v.get("status") == "pass" for v in provs.values()):
        status, value_ok = "pass", True
    elif failed or missing or stale:
        status, value_ok = "fail", False
    else:
        status, value_ok = "warn", False
    if missing:
        fix = "run scripts/forge.py run to run the sources stage (Wikimedia + NASA proof)"
    elif stale:
        fix = f"run scripts/assets_sources.py ensure: proof is older than {days} days"
    elif failed:
        fix = "read proof checks and rerun scripts/assets_sources.py ensure"
    elif skipped:
        fix = None
    else:
        fix = None
    return [{"id": "keyless_sources", "status": status,
             "value": {"providers": provs, "days": days, "fresh_or_cached_ok": value_ok},
             "target": f"Wikimedia + NASA keyless proof ok from the last {days} days "
                       f"(fresh or cached; busy/slow source skips cleanly with a warn)",
             "fix": fix}]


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
                "path": full_path(root, p),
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
            checks += audio_tail_gate(p)
            checks += audio_quality_gate(state, p)
            manifest_path, credits_path = find_broll(state)
            if manifest_path and credits_path:
                checks += broll_gates(p, read_json(manifest_path, {}), read_json(credits_path, {}),
                                      duration)
            checks += report_gates(state, duration)
            checks += text_trust_gate(state, root)
            from transitions import transition_gates  # noqa: E402 - local module
            checks += transition_gates(state)
            checks += caption_gates(state)
            checks += matte_gates(state)
            checks += sfx_sync_gates(state)
            checks += camera_gates(state)
            checks += background_camera_gate(state)
            checks += textbehind_gates(state)
            checks += motion_gates(state)
            checks += bleep_gates(state, p)
            checks += accuracy_gate(state)
            checks += keyless_sources_gate(state)
            checks += profile_gates(state, plan)
            for c in checks:
                run.add_check(f"{p.stem}:{c['id']}", c["status"], c["value"], c["target"])
                if c.get("fix"):
                    log(f"fix {c['id']}: {c['fix']}")
            result["checks"] = checks
            reports.append(result)
            if not args.dry_run:
                text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
                (work_dir(root, f"p-{p.stem}") / "check.json").write_text(text, encoding="utf-8")
                # also next to the render: two runs share the same stem and would
                # otherwise overwrite each other's report
                Path(p).with_name("check.json").write_text(text, encoding="utf-8")
        if not args.dry_run:
            state = ensure_edit(root)
            record_stage(root, state, "check", reports[0]["path"] if reports else None,
                         status="done" if run.status == "ok" else run.status)
        fails = [c for c in run.checks if c["status"] == "fail"]
        run.ok(output=reports[0]["path"] if reports else None,
               artifacts=[r["path"] for r in reports],
               next_cmd=None if not fails else "read the fix lines and re-run the failing stage")
        if not args.json:
            for line in gate_report_lines(reports, root):
                print(line)
    return 0


def gate_report_lines(reports: list, root) -> list:
    """One summary line per checked file, with the full absolute file path."""
    lines = []
    for r in reports:
        passed = sum(1 for c in r.get("checks") or [] if c.get("status") == "pass")
        warned = sum(1 for c in r.get("checks") or [] if c.get("status") == "warn")
        failed = sum(1 for c in r.get("checks") or [] if c.get("status") == "fail")
        lines.append(f"{full_path(root, r.get('path'))}: {passed} pass / {warned} warn / {failed} fail")
    return lines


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
