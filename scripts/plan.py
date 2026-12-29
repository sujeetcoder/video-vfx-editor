#!/usr/bin/env python3
"""Compile intake + probe + playbook + style into plan.json (and candidates for clip jobs).

    python scripts/plan.py edit/work/p-xxx/probe.json --json
    python scripts/plan.py video.mp4 --job clip --json     # stops for approval
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (append_decision, ensure_edit, expand_inputs, project_root,  # noqa: E402
                    read_json, record_stage, work_dir, write_json)

PLAYBOOKS = {
    "reel": {"aspect": "9:16", "max_duration": 60, "shot_len": [1.2, 3.5], "caption": "bold-pop",
             "energy": "tight", "loudness": -14.0, "fps": 30, "layout": "fill"},
    "youtube": {"aspect": "16:9", "max_duration": 1800, "shot_len": [3.0, 8.0], "caption": "clean",
                "energy": "natural", "loudness": -14.0, "fps": 30, "layout": "fill"},
    "podcast": {"aspect": "16:9", "max_duration": 7200, "shot_len": [4.0, 12.0], "caption": "clean",
                "energy": "natural", "loudness": -16.0, "fps": 30, "layout": "split"},
    "tutorial": {"aspect": "16:9", "max_duration": 1200, "shot_len": [4.0, 10.0], "caption": "clean",
                 "energy": "natural", "loudness": -16.0, "fps": 30, "layout": "fill"},
    "ad": {"aspect": "9:16", "max_duration": 45, "shot_len": [0.8, 2.5], "caption": "bold-pop",
           "energy": "tight", "loudness": -14.0, "fps": 30, "layout": "fill"},
    "wedding": {"aspect": "16:9", "max_duration": 300, "shot_len": [2.5, 6.0], "caption": "none",
                "energy": "cinematic", "loudness": -16.0, "fps": 24, "layout": "fill"},
    "vlog": {"aspect": "9:16", "max_duration": 180, "shot_len": [2.0, 5.0], "caption": "bold-pop",
             "energy": "natural", "loudness": -14.0, "fps": 30, "layout": "fill"},
    "music": {"aspect": "9:16", "max_duration": 180, "shot_len": [0.6, 2.0], "caption": "none",
              "energy": "tight", "loudness": -14.0, "fps": 30, "layout": "fill"},
    "presenter": {"aspect": "9:16", "max_duration": 120, "shot_len": [2.0, 5.0], "caption": "bold-pop",
                  "energy": "natural", "loudness": -14.0, "fps": 30, "layout": "fill"},
    "clip-podcast": {"aspect": "9:16", "max_duration": 90, "shot_len": [2.0, 6.0], "caption": "bold-pop",
                     "energy": "tight", "loudness": -14.0, "fps": 30, "layout": "split",
                     "clip_len": [15, 90], "clip_count": 5},
    "clip-stream": {"aspect": "9:16", "max_duration": 60, "shot_len": [1.5, 4.0], "caption": "bold-pop",
                    "energy": "tight", "loudness": -14.0, "fps": 30, "layout": "fill",
                    "clip_len": [15, 60], "clip_count": 6},
    "clip-lecture": {"aspect": "9:16", "max_duration": 90, "shot_len": [3.0, 8.0], "caption": "clean",
                     "energy": "natural", "loudness": -14.0, "fps": 30, "layout": "fill",
                     "clip_len": [20, 90], "clip_count": 4},
}

# Motion a playbook earns: short-form gets a live camera, long-form talks stay still.
MOTION_BY_PLAYBOOK = {
    "reel": "ken-burns", "ad": "zoom-in", "vlog": "ken-burns", "presenter": "ken-burns",
    "music": "ken-burns", "wedding": "ken-burns", "clip-stream": "zoom-in",
}
# Long-form earns fewer, spaced inserts rather than none: 3 is a starting point, not a ceiling.
BROLL_BY_PLAYBOOK = {"reel": 2, "ad": 2, "vlog": 2, "presenter": 2, "youtube": 3, "tutorial": 3}
# When nobody names a video type, the playbook is the closest answer.
PLAYBOOK_PROFILE = {"reel": "motivational", "ad": "product", "vlog": "motivational",
                    "presenter": "awareness", "youtube": "tutorial", "tutorial": "tutorial",
                    "podcast": "documentary", "wedding": "documentary", "music": "product",
                    "clip-stream": "motivational", "clip-podcast": "documentary",
                    "clip-lecture": "tutorial"}
# The video kind a playbook implies, for `--profile auto` + learned profiles.
PLAYBOOK_KIND = {"reel": "reel", "ad": "reel", "vlog": "reel", "music": "reel",
                 "presenter": "awareness", "youtube": "tutorial", "tutorial": "tutorial",
                 "podcast": "documentary", "wedding": "documentary",
                 "clip-stream": "reel", "clip-podcast": "documentary", "clip-lecture": "tutorial"}


def key_hint(probe: dict) -> str:
    return Path(probe.get("path") or "plan").stem

ASPECT_SIZE = {
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
}


def auto_playbook(probe: dict, answers: dict) -> str:
    if answers.get("job") == "clip":
        dur = float(probe.get("duration") or 0)
        return "clip-lecture" if dur > 2700 else "clip-podcast"
    if answers.get("playbook") and answers["playbook"] != "auto":
        return answers["playbook"]
    dur = float(probe.get("duration") or 0)
    if dur <= 90:
        return "reel"
    if dur <= 900:
        return "tutorial" if (probe.get("quick") or {}).get("faces") == 0 else "presenter"
    return "podcast"


def load_style(root, name: str | None) -> dict | None:
    if not name:
        return None
    path = Path(root) / "styles" / name / "style.json"
    if not path.is_file():
        raise InvalidInput(f"style profile '{name}' not found",
                           fix=f"train it first: python scripts/style.py learn <refs> --name {name}",
                           doc="references/style-learning.md")
    return read_json(path, {})


def apply_style(plan: dict, style: dict) -> dict:
    """Clamp plan fields inside the learned tolerances and record what moved."""
    out = json.loads(json.dumps(plan))
    dev = {}
    audio = style.get("audio", {})
    captions = style.get("captions", {})
    rhythm = style.get("rhythm", {})
    if audio.get("loudness") is not None:
        dev["loudness"] = out["output"]["loudness"]
        out["output"]["loudness"] = round(float(audio["loudness"]), 1)
    if captions.get("style"):
        out["captions"]["style"] = captions["style"]
    if captions.get("position"):
        out["captions"]["position"] = captions["position"]
    if rhythm.get("median_shot") and rhythm.get("cut_rhythm"):
        target = float(rhythm["median_shot"])
        out["cut"]["target_shot_len"] = round(target, 2)
    out["style"] = {"name": style.get("name"), "clamped": dev}
    return out


def build_plan(probe: dict, answers: dict, playbook: str, caps: dict, device: str) -> dict:
    pb = PLAYBOOKS.get(playbook)
    if pb is None:
        raise InvalidInput(f"unknown playbook '{playbook}'", fix=f"choose from {sorted(PLAYBOOKS)}")
    aspect = answers.get("aspect") or pb["aspect"]
    width, height = ASPECT_SIZE.get(aspect, ASPECT_SIZE[pb["aspect"]])
    lang = str(answers.get("lang", "hi") or "hi")
    captions_off = lang.strip().lower() in ("none", "off", "no") \
        or str(answers.get("captions", "")).strip().lower() in ("off", "none", "no", "false", "0")
    if captions_off:
        lang = "none"
    duration = float(probe.get("duration") or 0)
    target_dur = min(duration, float(pb["max_duration"])) if duration else float(pb["max_duration"])
    effects = answers.get("effects", "auto")
    caption_style = answers.get("caption_style") if answers.get("caption_style") not in (None, "none") \
        else pb["caption"]
    broll_answer = str(answers.get("broll") or "auto")
    broll_count = 0 if broll_answer == "none" else (
        int(broll_answer) if broll_answer.isdigit() else BROLL_BY_PLAYBOOK.get(playbook, 0))
    quick = probe.get("quick") or {}
    features = {
        "chroma": effects == "chroma" or (effects == "auto" and bool(quick.get("green_screen"))),
        "person_matte": effects == "matte",
        "lower_third": effects == "lower-third",
        "progress_bar": playbook in ("reel", "youtube") and duration > 60,
    }
    plan = {
        "schema": 1,
        "job": answers.get("job", "edit"),
        "playbook": playbook,
        "source": probe.get("path"),
        "source_duration": duration,
        "source_aspect": probe.get("aspect"),
        "source_width": probe.get("width"),
        "source_height": probe.get("height"),
        "output": {
            "aspect": aspect,
            "width": width,
            "height": height,
            "fps": int(pb["fps"]),
            "container": "mp4",
            "loudness": float(pb["loudness"]),
            "true_peak": -1.0,
            "duration_limit": float(pb["max_duration"]),
            "target_duration": round(target_dur, 2),
            "encoder": device_plan("auto", caps)["encoder"],
        },
        "captions": {
            "enabled": lang != "none",
            "lang": lang,
            "style": caption_style,
            "position": "middle" if caption_style == "kinetic" else "bottom",
            "max_chars": 32,
            "words_per_line": [1, 1] if caption_style == "kinetic" else [2, 4],
            "karaoke": answers.get("caption_style") == "karaoke",
            "safe_zone": {"bottom_pct": 18 if aspect == "9:16" else 8, "top_pct": 8},
        },
        "audio": {
            "chain": answers.get("audio", "clean"),
            "denoise": answers.get("audio") in ("clean", "music-bed"),
            "dehum": True,
            "highpass": 80,
            "music_bed": answers.get("audio") == "music-bed",
            "music_enabled": answers.get("audio") == "music-bed",
            "sfx_enabled": True,
            "duck_db": 1.5,
        },
        "grade": {"enabled": True, "look": "warm-cinematic", "mode": "warm-cinematic", "strength": 1.0},
        "graphics": {"enabled": True},
        "cut": {
            "enabled": True,
            "remove_silence": answers.get("energy", "tight") == "tight",
            "min_silence": 0.45 if answers.get("energy", "tight") == "tight" else 0.7,
            "pad": 0.12,
            "remove_fillers": answers.get("energy", "tight") == "tight",
            "filler_words": ["matlab", "yaani", "toh", "umm", "aaa", "matlab ki", "like", "you know"],
            "target_shot_len": pb["shot_len"],
            "fade_ms": 30,
        },
        "motion": {"preset": answers.get("motion") or MOTION_BY_PLAYBOOK.get(playbook, "none")},
        "broll": {"count": broll_count, "query": answers.get("broll_query") or None},
        "assets": {"background": None, "broll": []},
        "effects": features,
        "layout": pb["layout"],
        "gates": {
            "loudness_tolerance": 1.0,
            "true_peak_max": -1.0,
            "blackdetect_min": 0.15,
            "freezedetect_min": 2.0,
            "caption_max_chars": 32,
            "hook_within": 1.5,
            "crop_keep_min": 0.55,
        },
        "device": device,
        "clip": {
            "count": pb.get("clip_count", 5),
            "len": pb.get("clip_len", [15, 90]),
        } if answers.get("job") == "clip" else None,
    }
    return plan


def apply_option_overrides(plan: dict, answers: dict) -> dict:
    """Explicit answers/flags override the profile: on/off for every feature."""
    out = json.loads(json.dumps(plan))
    off_words = ("off", "no", "false", "0", "none", "skip", "disabled")

    def is_off(value) -> bool:
        return str(value).strip().lower() in off_words

    def is_on(value) -> bool:
        return str(value).strip().lower() in ("on", "yes", "true", "1", "profile", "choose")

    cap = out.setdefault("captions", {})
    if "captions" in answers and is_off(answers["captions"]):
        cap["enabled"], cap["lang"] = False, "none"
    elif "captions" in answers and is_on(answers["captions"]):
        cap["enabled"] = True
        if cap.get("lang") in (None, "none"):
            cap["lang"] = str(answers.get("caption_lang") or "hi")
    lang = str(answers.get("lang") or "").strip().lower()
    if lang in ("hi", "hinglish", "en"):
        cap["lang"], cap["enabled"] = lang, True
    elif lang in ("none", "off", "no"):
        cap["lang"], cap["enabled"] = "none", False

    grade = out.setdefault("grade", {"enabled": True, "look": "warm-cinematic",
                                       "mode": "warm-cinematic", "strength": 1.0})
    gv = str(answers.get("grade") or "").strip().lower()
    if gv in ("skip", "off", "no", "false", "0", "none"):
        grade["enabled"] = False
        grade["look"] = grade["mode"] = "none"
    elif gv in ("on", "yes", "true", "1", "profile", "choose", "pick"):
        grade["enabled"] = True
        if grade.get("look") in (None, "none"):
            grade["look"] = grade["mode"] = "warm-cinematic"
    look = str(answers.get("grade_look") or answers.get("look") or "").strip().lower()
    if look in ("off", "skip", "none"):
        grade["enabled"] = False
        grade["look"] = grade["mode"] = "none"
    elif look and look != "auto":
        grade["enabled"] = True
        grade["look"] = grade["mode"] = look

    audio = out.setdefault("audio", {})
    if "music" in answers:
        audio["music_enabled"] = not is_off(answers["music"])
    mv = str(answers.get("music") or "").strip().lower()
    if mv == "soft":
        audio["music_enabled"] = True
        answers = {**answers, "music_db": answers.get("music_db", -16)}
    if answers.get("music_db") not in (None, ""):
        try:
            audio["music_db"] = float(answers["music_db"])
        except (TypeError, ValueError):
            pass
    if "sfx" in answers:
        audio["sfx_enabled"] = not is_off(answers["sfx"])
    gfx = out.setdefault("graphics", {})
    if "graphics" in answers:
        gfx["enabled"] = not is_off(answers["graphics"])
    return out


def load_assets(root) -> dict:
    path = work_dir(root, "assets") / "assets.json"
    return read_json(path, {}) if path.is_file() else {}


def apply_assets(plan: dict, assets: dict) -> dict:
    """A scanned shoot folder supplies the bed, the backdrop, the inserts and the subs."""
    roles = (assets or {}).get("roles") or {}
    if roles.get("music"):
        plan["audio"].update({"music": roles["music"], "music_bed": True})
    if roles.get("background"):
        plan["assets"]["background"] = roles["background"]
        if plan["output"]["aspect"] != plan.get("source_aspect"):
            plan["layout"] = "backdrop"  # padded frame gets the supplied art, not black
    if roles.get("broll"):
        plan["assets"]["broll"] = list(roles["broll"])
    return plan


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build plan.json from intake + probe + playbook")
    add_common(parser)
    parser.add_argument("input", help="probe.json or media file")
    parser.add_argument("--job", default=None, choices=["edit", "clip"])
    parser.add_argument("--preset", default=None)
    parser.add_argument("--style", default=None, help="style profile name from styles/")
    parser.add_argument("--profile", default=None,
                        help="video type from styles/profiles: tutorial, documentary, awareness, or a learned name; auto picks by kind + topic")
    parser.add_argument("--kind", default=None,
                        choices=["documentary", "awareness", "tutorial", "reel", "other"],
                        help="video kind for --profile auto (default: from the playbook)")
    parser.add_argument("--topic", default=None, help="topic words for --profile auto")
    parser.add_argument("--set", action="append", default=[])
    parser.add_argument("--no-captions", action="store_true", help="render no captions")
    parser.add_argument("--lang", default=None, choices=["hi", "hinglish", "en", "none"])
    parser.add_argument("--no-grade", action="store_true", help="skip colour grading")
    parser.add_argument("--look", default=None, help="grade look to apply (or 'none')")
    parser.add_argument("--no-music", action="store_true", help="no music bed")
    parser.add_argument("--music-db", default=None, help="music bed level in dB (e.g. -12)")
    parser.add_argument("--no-sfx", action="store_true", help="no sound effects")
    parser.add_argument("--no-graphics", action="store_true", help="no motion graphics cards")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    device = device_plan(args.device, caps)["resolved"]

    with stage("plan", args) as run:
        run.device = device
        src = Path(str(args.input).strip('"\''))
        probe = {}
        if src.is_file() and src.suffix.lower() == ".json":
            probe = read_json(src, {})
        else:
            files = expand_inputs([args.input])
            from probe import probe_file

            probe = probe_file(files[0], quick=False, dry_run=args.dry_run)

        intake_path = work_dir(root) / "intake.json"
        answers = {}
        if intake_path.is_file():
            answers = read_json(intake_path, {}).get("answers", {})
        if args.preset:
            from intake import PRESETS

            answers.update(PRESETS[args.preset])
        for pair in args.set:
            if "=" in pair:
                k, v = pair.split("=", 1)
                answers[k] = v
        if args.job:
            answers["job"] = args.job
        if args.no_captions:
            answers["captions"] = "off"
        if args.lang:
            answers["lang"] = args.lang
        if args.no_grade:
            answers["grade"] = "off"
        if args.look:
            answers["grade_look"] = args.look
        if args.no_music:
            answers["music"] = "off"
        if args.music_db is not None:
            answers["music_db"] = args.music_db
        if args.no_sfx:
            answers["sfx"] = "off"
        if args.no_graphics:
            answers["graphics"] = "off"
        answers.setdefault("job", state.get("job", "edit"))
        answers.setdefault("lang", state.get("params", {}).get("lang", "hi"))
        answers.setdefault("energy", "tight")
        answers.setdefault("audio", "clean")
        answers.setdefault("effects", "auto")
        answers.setdefault("aspect", "9:16")
        answers.setdefault("broll", "auto")

        playbook = auto_playbook(probe, answers)
        plan = build_plan(probe, answers, playbook, caps, device)
        plan = apply_assets(plan, load_assets(root))
        if args.style:
            plan = apply_style(plan, load_style(root, args.style))

        # The video type comes from --profile, from intake (video_type), or from the
        # playbook when nobody answered. The profile writes its numbers into the plan.
        from _profile import apply_profile, choose_profile, load_profile

        profile_name = args.profile or str(answers.get("video_type") or "auto")
        profile_why = "named on the command line or in intake"
        if profile_name in ("", "auto", "none"):
            kind = args.kind or PLAYBOOK_KIND.get(playbook, "other")
            topic = args.topic or str(answers.get("topic") or "") or Path(probe.get("path") or key_hint(probe)).stem
            default = PLAYBOOK_PROFILE.get(playbook, "tutorial")
            profile_name = choose_profile(kind, topic, default=default)
            profile_why = (f"auto: kind '{kind}', topic '{topic}' -> built-in default '{default}'"
                           if profile_name == default else
                           f"auto: kind '{kind}', topic '{topic}' -> learned profile '{profile_name}'")
        log(f"profile choice: {profile_why}")
        plan = apply_profile(plan, load_profile(profile_name))
        plan = apply_option_overrides(plan, answers)
        log(f"profile {profile_name}: {plan['cut']['rhythm']} cuts/10s, shot "
            f"{plan['cut']['target_shot_len']}, captions {plan['captions']['style']}, "
            f"grade {plan['grade']['mode']}")

        key = Path(probe.get("path") or "plan").stem
        work = work_dir(root, f"p-{key}")
        plan_path = work / "plan.json"

        if plan["job"] == "clip":
            from clipfind import find_candidates, candidate_table

            transcript = None
            words_path = work / "words.json"
            if words_path.is_file():
                transcript = read_json(words_path, {})
            cands = find_candidates(probe, transcript, plan)
            write_json(work / "candidates.json", cands)
            plan["candidates"] = cands["candidates"]
            plan["candidates_path"] = str(work / "candidates.json")
            plan["approved"] = []
            if not args.dry_run:
                write_json(plan_path, plan)
                state = ensure_edit(root)
                state["job"] = "clip"
                state.setdefault("params", {}).update({"job": "clip", "playbook": playbook})
                record_stage(root, state, "plan", plan_path, job="clip", candidates=len(plan["candidates"]))
                append_decision(root, f"plan clip playbook={playbook} candidates={len(plan['candidates'])}")
            run.ok(output=str(plan_path), artifacts=[str(plan_path), str(work / "candidates.json")],
                   next_cmd="python scripts/forge.py approve 1 2 3",
                   checks=[{"id": "candidates", "status": "pass" if plan["candidates"] else "fail",
                            "value": len(plan["candidates"]), "target": ">= 3"}])
            if not args.json:
                print(candidate_table(cands))
                print("\nApprove some: python scripts/forge.py approve 1 4 7")
            return 0

        if not args.dry_run:
            write_json(plan_path, plan)
            state = ensure_edit(root)
            state["job"] = plan["job"]
            state.setdefault("params", {}).update({"job": plan["job"], "playbook": playbook,
                                                   "video_type": profile_name})
            record_stage(root, state, "plan", plan_path, playbook=playbook,
                         video_type=profile_name)
            append_decision(root, f"plan edit playbook={playbook} video_type={profile_name} "
                                  f"aspect={plan['output']['aspect']} "
                                  f"lang={plan['captions']['lang']}")
        run.ok(output=str(plan_path), artifacts=[str(plan_path)],
               next_cmd=f'python scripts/cut.py "{probe.get("path")}"')
        if not args.json:
            print(json.dumps(plan, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
