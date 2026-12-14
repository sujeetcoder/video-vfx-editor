"""Style profiles: one small data file per video type, numbers only, no code.

`styles/profiles/<type>.json` holds the cut rhythm, the push-in, the punch-in,
the caption preset and the mix levels. The pipeline reads the file and applies
it, so a new video type is a new JSON file, never new Python.
"""
from __future__ import annotations

import json
from pathlib import Path

from _contract import InvalidInput
from _paths import read_json

PROFILE_DIR = Path(__file__).resolve().parent.parent / "styles" / "profiles"
KEYS = ("name", "cut_rhythm", "shot_len", "push_in", "punch_in", "caption_preset",
        "caption_words_per_line", "colour_grade", "graphic_cards", "sfx_db", "music_db",
        "hero_broll", "bw_beats", "silence_before_line", "transition",
        "min_silence")
TYPES = ("tutorial", "documentary", "awareness", "motivational", "product", "news")
GRADES = ("none", "warm", "cool", "bw", "bw-beats")


def available_profiles(folder: Path | None = None) -> dict:
    folder = folder or PROFILE_DIR
    return {p.stem: str(p) for p in sorted(folder.glob("*.json"))}


def load_profile(name: str, folder: Path | None = None) -> dict:
    """Read one profile; a missing key is an error with the fix, never a default."""
    folder = folder or PROFILE_DIR
    path = folder / f"{name}.json"
    if not path.is_file():
        raise InvalidInput(f"profile '{name}' not found",
                           fix=f"use one of {sorted(p.stem for p in folder.glob('*.json'))}",
                           doc="styles/profiles/README.md")
    data = read_json(path, {})
    missing = [k for k in KEYS if k not in data]
    if missing:
        raise InvalidInput(f"profile {path.name} is missing {missing}",
                           fix="copy styles/profiles/tutorial.json and edit the numbers",
                           doc="styles/profiles/README.md")
    if data["colour_grade"] not in GRADES:
        raise InvalidInput(f"profile {path.name} has colour_grade '{data['colour_grade']}'",
                           fix=f"choose one of {list(GRADES)}")
    data["file"] = str(path)
    return data


def shot_seconds(profile: dict) -> float:
    """Mean shot length from the rhythm: cuts per 10 s -> seconds per cut."""
    rhythm = float(profile.get("cut_rhythm") or 0) or 2.0
    low, high = [float(x) for x in (profile.get("shot_len") or [2.0, 4.0])[:2]]
    return round(min(max(10.0 / rhythm, low), high), 3)


def motion_preset(profile: dict) -> str:
    """Map the profile's push-in range onto the camera presets the stage knows."""
    start, end = [float(x) for x in (profile.get("push_in") or [1.0, 1.0])[:2]]
    span = end - start
    if span >= 0.10:
        return "zoom-in"
    if span >= 0.03:
        return "subtle"
    return "none"


def apply_profile(plan: dict, profile: dict) -> dict:
    """Write every profile number into the plan fields the stages already read."""
    out = json.loads(json.dumps(plan))
    out["video_type"] = profile["name"]
    out["profile"] = {"name": profile["name"], "file": profile.get("file"),
                      "numbers": {k: profile[k] for k in KEYS if k != "name"}}
    cut = out.setdefault("cut", {})
    cut["rhythm"] = float(profile["cut_rhythm"])
    cut["target_shot_len"] = [float(x) for x in profile["shot_len"]]
    cut["punch"] = dict(profile["punch_in"])
    cut["min_silence"] = float(profile["min_silence"])
    out["motion"] = {"preset": motion_preset(profile),
                     "push": [float(x) for x in profile["push_in"]]}
    captions = out.setdefault("captions", {})
    captions["style"] = profile["caption_preset"]
    captions["words_per_line"] = [int(x) for x in profile["caption_words_per_line"]]
    out["grade"] = {"mode": profile["colour_grade"], "beats": float(profile["bw_beats"])}
    out["graphics"] = {"cards": list(profile["graphic_cards"])}
    audio = out.setdefault("audio", {})
    audio["sfx_db"] = float(profile["sfx_db"])
    audio["music_db"] = float(profile["music_db"])
    audio["silence_before_line"] = float(profile["silence_before_line"])
    broll = out.setdefault("broll", {})
    broll["hero"] = int(profile["hero_broll"])
    out["transition"] = {"length": 0.5, "type": profile.get("transition") or "slide"}
    return out


def profile_of(plan: dict) -> dict | None:
    """The applied profile's numbers, when a plan carries one."""
    return (plan or {}).get("profile")
