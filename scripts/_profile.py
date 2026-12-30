"""Style profiles: one small data file per video type, numbers only, no code.

`styles/profiles/<type>.json` holds the cut rhythm, the push-in, the punch-in,
the caption preset and the mix levels. The pipeline reads the file and applies
it, so a new video type is a new JSON file, never new Python.

Learned profiles add a `source` block, a `.md` summary and a `.meta.json`
sidecar. They are named uniquely, can be listed, renamed and removed, and are
never written over a built-in profile.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from _contract import InvalidInput
from _paths import full_path, read_json

PROFILE_DIR = Path(__file__).resolve().parent.parent / "styles" / "profiles"
KEYS = ("name", "cut_rhythm", "shot_len", "push_in", "punch_in", "caption_preset",
        "caption_words_per_line", "colour_grade", "graphic_cards", "sfx_db", "music_db",
        "hero_broll", "bw_beats", "silence_before_line", "transition", "min_silence")
# optional newer numbers: old or learned profiles keep working with a safe default
OPTIONAL_KEYS = {"graphic_max_s": 5.0, "music": False, "grade": None}
NAME_MAX = 31
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}$")
TYPES = ("tutorial", "documentary", "awareness", "motivational", "product", "news")
KINDS = ("documentary", "awareness", "tutorial", "reel", "other")
GRADES = ("none", "neutral", "warm", "warm-cinematic", "cool", "cool-cinematic",
          "teal-orange", "bw", "bw-beats")


def _folder(folder=None) -> Path:
    return Path(folder) if folder else PROFILE_DIR


def _profile_names(folder: Path) -> list:
    if not folder.is_dir():
        return []
    return sorted(p.stem for p in folder.glob("*.json") if not p.name.endswith(".meta.json"))


def available_profiles(folder: Path | None = None) -> dict:
    folder = _folder(folder)
    return {name: str(folder / f"{name}.json") for name in _profile_names(folder)}


def load_profile(name: str, folder: Path | None = None) -> dict:
    """Read one profile; a missing key is an error with the fix, never a default."""
    folder = _folder(folder)
    name = str(name or "").strip()
    path = folder / f"{name}.json"
    if not name or not path.is_file():
        names = _profile_names(folder)
        raise InvalidInput(f"profile '{name}' not found",
                           fix=f"use one of: {', '.join(names) or '(none)'}",
                           doc="styles/profiles/README.md")
    data = read_json(path, {})
    missing = [k for k in KEYS if k not in data]
    if missing:
        raise InvalidInput(f"profile {path.name} is missing {missing}",
                           fix="copy styles/profiles/tutorial.json and edit the numbers",
                           doc="styles/profiles/README.md")
    for key, default in OPTIONAL_KEYS.items():
        data.setdefault(key, default)
    if data["colour_grade"] not in GRADES:
        raise InvalidInput(f"profile {path.name} has colour_grade '{data['colour_grade']}'",
                           fix=f"choose one of {list(GRADES)}")
    g = data.get("grade")
    if isinstance(g, dict):
        look = g.get("look")
        if look is not None and str(look) not in GRADES:
            raise InvalidInput(f"profile {path.name} has grade.look '{look}'",
                               fix=f"choose one of {list(GRADES)}")
        for key in ("strength", "white_balance", "vibrance", "grain", "vignette"):
            if g.get(key) is not None and not isinstance(g.get(key), (int, float)):
                raise InvalidInput(f"profile {path.name} grade.{key} must be a number",
                                   fix="write a number: strength 0..1, amounts 0 = off")
    elif g is not None:
        raise InvalidInput(f"profile {path.name} grade must be an object or null",
                           fix='use {"look": "cool-cinematic", "strength": 0.6}')
    # a learned profile carries its source block in the JSON; older learned files
    # keep it in the .meta.json sidecar instead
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
    numbers = {k: profile[k] for k in KEYS if k != "name"}
    for key, default in OPTIONAL_KEYS.items():
        numbers[key] = profile.get(key, default)
    out["profile"] = {"name": profile["name"], "file": profile.get("file"), "numbers": numbers}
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
    if profile.get("captions") is False:
        captions["enabled"] = False
        captions["lang"] = "none"
    elif profile.get("captions") is True:
        captions["enabled"] = True
    try:
        from grade import grade_spec
        out["grade"] = grade_spec(profile)
    except Exception:  # noqa: BLE001 - keep the plan readable if the helper is missing
        g = profile.get("grade") if isinstance(profile.get("grade"), dict) else {}
        look = str(g.get("look") or profile["colour_grade"])
        out["grade"] = {"mode": look, "look": look,
                        "strength": float(g.get("strength") if g.get("strength") is not None else 1.0),
                        "beats": float(profile["bw_beats"])}
    out["graphics"] = {"cards": list(profile["graphic_cards"]),
                       "max_seconds": float(profile.get("graphic_max_s") or 5.0),
                       "enabled": profile.get("graphics") is not False}
    audio = out.setdefault("audio", {})
    audio["sfx_db"] = float(profile["sfx_db"])
    audio["music_db"] = float(profile["music_db"])
    # music on/off comes from the profile; the bed itself is generated locally
    audio["music_enabled"] = bool(profile.get("music"))
    audio["sfx_enabled"] = profile.get("sfx") is not False
    if profile.get("grade") is False or profile.get("colour_grade") == "none":
        g = out.setdefault("grade", {})
        if profile.get("grade") is False:
            g["enabled"] = False
            g["look"] = "none"
            g["mode"] = "none"
        elif profile.get("grade") is None:
            g["enabled"] = True
    audio["silence_before_line"] = float(profile["silence_before_line"])
    broll = out.setdefault("broll", {})
    broll["hero"] = int(profile["hero_broll"])
    try:
        from transitions import TRANSITION_POOL
        pool = list(TRANSITION_POOL)
    except Exception:  # noqa: BLE001 - keep the plan readable if the helper is missing
        pool = ["slide", "slide-right", "slide-up", "slide-down", "zoom",
                "dissolve", "whip-left", "whip-right", "light-leak"]
    out["transition"] = {"length": 0.30, "type": "mixed", "pool": pool,
                         "seed": None}
    return out


def profile_of(plan: dict) -> dict | None:
    """The applied profile's numbers, when a plan carries one."""
    return (plan or {}).get("profile")


# --------------------------------------------------------------------------
# profile names and management
# --------------------------------------------------------------------------
def normalize_profile_name(value) -> str:
    """Lowercase, a-z 0-9 dash only, no spaces, at most NAME_MAX characters."""
    raw = str(value or "").strip().lower()
    raw = re.sub(r"[^a-z0-9]+", "-", raw)
    raw = re.sub(r"-+", "-", raw).strip("-")
    if len(raw) > NAME_MAX:
        raw = raw[:NAME_MAX].rstrip("-")
    return raw


def profile_taken(name: str, folder: Path | None = None) -> bool:
    folder = _folder(folder)
    name = str(name or "")
    return any((folder / f"{name}.{ext}").exists() for ext in ("json", "meta.json", "md"))


def unique_profile_name(base: str, folder: Path | None = None) -> str:
    """A free name: base, or base-2, base-3 ... Never returns a taken name."""
    folder = _folder(folder)
    base = normalize_profile_name(base) or "learned-profile"
    if not NAME_RE.match(base):
        base = (base + "-profile")[:NAME_MAX].rstrip("-")
    if not profile_taken(base, folder):
        return base
    n = 2
    while True:
        suffix = f"-{n}"
        stem = base[:NAME_MAX - len(suffix)].rstrip("-") or "learned"
        candidate = f"{stem}{suffix}"
        if NAME_RE.match(candidate) and not profile_taken(candidate, folder):
            return candidate
        n += 1


def _safe_json(path: Path) -> dict:
    try:
        return read_json(path, {}) or {}
    except Exception:  # noqa: BLE001 - a broken sidecar must not break the list view
        return {}


def _shown_source(source):
    if (isinstance(source, str) and source
            and not source.lower().startswith(("http://", "https://"))
            and ("/" in source or "\\" in source)):
        return full_path(PROFILE_DIR.parent.parent, source)
    return source


def list_profiles(folder: Path | None = None) -> list:
    """Every profile: name, built-in or learned, source, date, plus file paths."""
    folder = Path(folder) if folder else PROFILE_DIR
    entries = []
    for name in _profile_names(folder):
        path = folder / f"{name}.json"
        meta_path = folder / f"{name}.meta.json"
        summary_path = folder / f"{name}.md"
        profile = _safe_json(path)
        meta = _safe_json(meta_path) if meta_path.is_file() else {}
        src_block = meta.get("source_block") if isinstance(meta.get("source_block"), dict) else {}
        prof_src = profile.get("source") if isinstance(profile.get("source"), dict) else {}
        learned = bool(meta_path.is_file() or isinstance(profile.get("source"), dict))
        if learned:
            source = prof_src.get("input") or src_block.get("input") or meta.get("source")
            date = prof_src.get("learned_at") or src_block.get("learned_at") or meta.get("learned_at")
            sha = prof_src.get("hash") or src_block.get("hash") or meta.get("source_sha1")
            entries.append({
                "name": name, "kind": "learned", "source": _shown_source(source), "date": date, "hash": sha,
                "video_kind": meta.get("kind"), "topic": meta.get("topic"),
                "file": str(path), "meta": str(meta_path) if meta_path.is_file() else None,
                "summary": str(summary_path) if summary_path.is_file() else None,
            })
        else:
            entries.append({
                "name": name, "kind": "built-in", "source": "built-in", "date": None, "hash": None,
                "video_kind": None, "topic": None, "file": str(path),
                "meta": None, "summary": str(summary_path) if summary_path.is_file() else None,
            })
    return [e for e in entries if e["kind"] == "built-in"] + \
           [e for e in entries if e["kind"] == "learned"]


def format_profile_table(entries: list) -> str:
    """Small plain table for the terminal."""
    if not entries:
        return "(no profiles)"
    rows = [("NAME", "KIND", "SOURCE", "DATE")]
    for e in entries:
        rows.append((str(e.get("name") or "-"), str(e.get("kind") or "-"),
                     str(e.get("source") or "-"), str(e.get("date") or "-")))
    widths = [min(max(len(r[i]) for r in rows), 46) for i in range(4)]
    lines = []
    for n, row in enumerate(rows):
        cells = []
        for i, cell in enumerate(row):
            text = cell if len(cell) <= widths[i] else cell[:widths[i] - 1] + "…"
            cells.append(text.ljust(widths[i]))
        lines.append("  ".join(cells).rstrip())
        if n == 0:
            lines.append("  ".join("-" * w for w in widths))
    return "\n".join(lines)


def _norm_source(value) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    if s.lower().startswith(("http://", "https://")):
        return s.rstrip("/").casefold()
    try:
        return str(Path(s).expanduser().resolve()).casefold()
    except OSError:
        return s.casefold()


def _same_hash(a, b) -> bool:
    a, b = str(a or "").strip().lower(), str(b or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    return len(short) >= 8 and long.startswith(short)


def find_profiles_by_source(source=None, sha1: str | None = None,
                            folder: Path | None = None) -> list:
    """Learned profiles that came from the same file (hash) or the same path/link."""
    want = _norm_source(source)
    found = []
    for entry in list_profiles(folder):
        if entry["kind"] != "learned":
            continue
        if sha1 and _same_hash(entry.get("hash"), sha1):
            found.append(entry)
        elif want and _norm_source(entry.get("source")) == want:
            found.append(entry)
    return found


def _confirm_action(question: str, ask=None, yes: bool = False):
    """(true, answer) when confirmed; (false, answer) when the user answered no."""
    if yes:
        return True, "yes"
    if ask is None:
        raise InvalidInput("confirmation is required before changing profile files",
                           fix="run it in a terminal to answer yes, or add --yes")
    answer = str(ask(question) or "").strip().lower()
    return answer in ("y", "yes"), answer


def _write_json(path: Path, obj: dict) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def rename_learned_profile(old: str, new: str, folder: Path | None = None,
                           ask=None, yes: bool = False) -> dict:
    """Rename a learned profile after a yes; built-ins cannot be renamed."""
    folder = _folder(folder)
    old = str(old or "").strip()
    entries = {e["name"]: e for e in list_profiles(folder)}
    record = entries.get(old)
    if record is None:
        raise InvalidInput(f"profile '{old}' not found",
                           fix=f"use one of: {', '.join(entries) or '(none)'}")
    if record["kind"] == "built-in":
        raise InvalidInput(f"profile '{old}' is a built-in profile and cannot be renamed",
                           fix="built-in profiles stay as they are; rename only a learned profile")
    new_clean = normalize_profile_name(new)
    if not NAME_RE.match(new_clean):
        raise InvalidInput(f"profile name '{new}' is not a simple name",
                           fix="use lowercase letters, digits and '-', 2 to 31 characters (for example my-reel)")
    if new_clean == old:
        return {"renamed": False, "unchanged": True, "old": old, "name": old}
    if profile_taken(new_clean, folder):
        raise InvalidInput(f"profile '{new_clean}' already exists",
                           fix=f"pick another name; use one of: {', '.join(entries) or '(none)'}")
    question = (f"Rename learned profile '{old}' to '{new_clean}'? "
                f"This removes the old files and writes new ones. Type yes to continue: ")
    confirmed, answer = _confirm_action(question, ask=ask, yes=yes)
    if not confirmed:
        return {"renamed": False, "cancelled": True, "old": old, "new": new_clean, "answer": answer}
    old_profile = folder / f"{old}.json"
    old_meta = folder / f"{old}.meta.json"
    old_summary = folder / f"{old}.md"
    new_profile = folder / f"{new_clean}.json"
    new_meta = folder / f"{new_clean}.meta.json"
    new_summary = folder / f"{new_clean}.md"
    prof = _safe_json(old_profile)
    prof["name"] = new_clean
    _write_json(new_profile, prof)
    removed = []
    if old_meta.is_file():
        meta = _safe_json(old_meta)
        meta["name"] = new_clean
        meta["profile_file"] = new_profile.name
        meta["summary_file"] = new_summary.name
        _write_json(new_meta, meta)
    if old_summary.is_file():
        text = old_summary.read_text(encoding="utf-8")
        text = text.replace(f"# Learned style profile: {old}", f"# Learned style profile: {new_clean}")
        text = text.replace(f"--profile {old}", f"--profile {new_clean}")
        new_summary.write_text(text, encoding="utf-8", newline="\n")
    for path in (old_profile, old_meta, old_summary):
        if path.is_file():
            path.unlink()
            removed.append(str(path))
    return {"renamed": True, "old": old, "name": new_clean, "files": removed,
            "profile": str(new_profile),
            "meta": str(new_meta) if new_meta.is_file() else None,
            "summary": str(new_summary) if new_summary.is_file() else None}


def remove_learned_profile(name: str, folder: Path | None = None,
                           ask=None, yes: bool = False) -> dict:
    """Remove a learned profile after a yes; built-in profiles are never removed."""
    folder = _folder(folder)
    name = str(name or "").strip()
    entries = {e["name"]: e for e in list_profiles(folder)}
    record = entries.get(name)
    if record is None:
        raise InvalidInput(f"profile '{name}' not found",
                           fix=f"use one of: {', '.join(entries) or '(none)'}")
    if record["kind"] == "built-in":
        raise InvalidInput(f"profile '{name}' is a built-in profile and cannot be removed",
                           fix="built-in profiles stay; only learned profiles can be removed")
    question = (f"Remove learned profile '{name}'? This deletes {name}.json, "
                f"{name}.meta.json and {name}.md. Type yes to continue: ")
    confirmed, answer = _confirm_action(question, ask=ask, yes=yes)
    if not confirmed:
        return {"removed": False, "cancelled": True, "name": name, "answer": answer}
    deleted = []
    for path in (folder / f"{name}.json", folder / f"{name}.meta.json", folder / f"{name}.md"):
        if path.is_file():
            path.unlink()
            deleted.append(str(path))
    return {"removed": True, "name": name, "files": deleted}


# --------------------------------------------------------------------------
# learned profiles: kind + topic saved beside the profile; `auto` picks by them
# --------------------------------------------------------------------------
def meta_path(name: str, folder: Path | None = None) -> Path:
    folder = _folder(folder)
    return folder / f"{name}.meta.json"


def load_meta(name: str, folder: Path | None = None) -> dict:
    """Kind/topic/measurements saved by scripts/learn.py; {} for a built-in profile."""
    path = meta_path(name, folder)
    return read_json(path, {}) if path.is_file() else {}


def learned_profiles(folder: Path | None = None) -> list:
    folder = _folder(folder)
    return sorted(p.stem[:-5] for p in folder.glob("*.meta.json"))


def _topic_words(text) -> set:
    stem = re.split(r"[\\/]", str(text or ""))[-1]
    words = re.findall(r"[a-z0-9\u0900-\u097F]+", stem.lower())
    stop = {"the", "and", "for", "with", "video", "final", "reel", "clip", "edit", "short",
            "output", "export", "trimmed", "smoke", "ref", "reference"}
    return {w for w in words if len(w) >= 3 and w not in stop}


def choose_profile(kind: str | None = None, topic: str | None = None,
                   folder: Path | None = None, default: str = "tutorial") -> str:
    """Pick a learned profile by kind and topic; the built-in default when none fits."""
    kind = str(kind or "").strip().lower()
    if not kind or kind in ("auto", "none"):
        return default
    want = _topic_words(topic)
    best, best_key = None, None
    for name in learned_profiles(folder):
        meta = load_meta(name, folder)
        if (meta.get("kind") or "other") != kind:
            continue
        got = _topic_words(meta.get("topic") or "") | _topic_words(name)
        score = len(want & got) if want else 0
        key = (score, str(meta.get("learned_at") or ""))
        if best_key is None or key > best_key:
            best, best_key = name, key
    return best or default
