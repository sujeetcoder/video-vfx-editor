#!/usr/bin/env python3
"""Learn a style profile from one reference video file or link.

    python scripts/learn.py reference.mp4 --name my-reel --kind reel --topic finance --json
    python scripts/forge.py learn reference.mp4 --kind reel
    python scripts/forge.py learn "https://youtu.be/xyz" --name my-reel --json
    python scripts/forge.py profiles --json

Reads the reference with ffmpeg/ffprobe and cv2 (already used by the skill),
measures rhythm, camera moves, colour look, captions, b-roll share, transitions,
overlays and the mix, and writes a new profile with a unique name:

    styles/profiles/<name>.json        the profile (same keys as built-in profiles)
    styles/profiles/<name>.md          the human summary
    styles/profiles/<name>.meta.json   kind, topic, source, confidence, measurements

The reference's footage, music and words are never copied. An existing profile
file is never overwritten; a taken name gets a unique variant (name-2, name-3).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _learn import (KINDS, measure_reference, suggest_profile_name, topic_from_name,  # noqa: E402
                    write_learned_profile)
from _paths import is_url, project_root, sha1_file  # noqa: E402
from _profile import (NAME_RE, find_profiles_by_source, format_profile_table,  # noqa: E402
                      list_profiles, normalize_profile_name, unique_profile_name)


def _interactive(args) -> bool:
    """Ask questions only in a real terminal and outside --json mode."""
    return not bool(getattr(args, "json", False)) and sys.stdin.isatty() and sys.stdout.isatty()


def _download_reference(url: str, root, dry_run: bool = False) -> dict:
    """Download a link with the existing ingest URL cache; monkeypatch point for tests."""
    from ingest import ingest_url
    return ingest_url(url, root or project_root(None), cookies=None, max_height=720, dry_run=dry_run)


def _resolve_reference(root, video, dry_run: bool = False):
    """(source_input, local_path, info) for a file path or a link."""
    raw = str(video or "").strip().strip("\"'")
    if is_url(raw):
        if dry_run:
            return raw, None, None
        info = _download_reference(raw, root, dry_run=False)
        path = Path(str(info.get("path") or ""))
        if not path.is_file():
            raise InvalidInput(f"could not download reference link: {raw}",
                               fix="check the link, or pass a local video file instead")
        return raw, path, info
    path = Path(raw).expanduser()
    if not path.is_file():
        raise InvalidInput(f"reference video not found: {path.resolve()}",
                           fix="pass a path to a video file or a link, for example: python scripts/forge.py learn ref.mp4")
    return str(path.resolve()), path.resolve(), None


def _source_label(source_input: str, path: Path | None) -> str:
    if path is not None:
        return path.name
    try:
        return Path(urlparse(str(source_input)).path).stem or str(source_input)
    except Exception:  # noqa: BLE001 - a strange link still gives a suggestion
        return str(source_input)


def _ask_profile_name(suggestion: str, existing: list, ask) -> str:
    """Ask for the name; empty answer keeps the suggestion; show taken names."""
    shown = ", ".join(existing) if existing else "(none)"
    for _ in range(3):
        answer = ask(f"Profile name [{suggestion}] (already used: {shown}): ")
        if answer is None or not str(answer).strip():
            return suggestion
        candidate = normalize_profile_name(answer)
        if NAME_RE.match(candidate):
            return candidate
        log(f"WARN learn: '{answer}' is not a valid name; use lowercase letters, digits and '-' "
            f"(2 to {31} characters)")
    raise InvalidInput("no valid profile name was given",
                       fix="use lowercase letters, digits and '-', 2 to 31 characters")


def learn_video(root, video, name: str | None = None, kind: str = "other", topic: str | None = None,
                folder=None, force: bool = False, dry_run: bool = False, ask=None) -> dict:
    """Measure one reference and write a new uniquely named profile.

    In an interactive run (`ask` is given), the user picks the name and is asked
    what to do when the same source was learned before. Without `ask` (for
    example --json or a script), `name` is used when given, else the suggestion;
    a taken name gets a unique variant. Existing profiles are never overwritten.
    """
    source_input, path, _info = _resolve_reference(root, video, dry_run=dry_run)
    if kind not in KINDS:
        raise InvalidInput(f"kind '{kind}' is not known", fix=f"choose one of {list(KINDS)}")
    label = _source_label(source_input, path)
    topic = (topic or "").strip() or topic_from_name(label)
    suggestion = suggest_profile_name(source_input, kind=kind, topic=topic)
    folder_path = Path(folder) if folder else Path(__file__).resolve().parent.parent / "styles" / "profiles"
    existing_before = [e["name"] for e in list_profiles(folder_path)]
    if path is not None and path.is_file():
        actual_sha = sha1_file(path)[:12]
    else:
        actual_sha = None
    if dry_run:
        chosen = normalize_profile_name(name) if name is not None and str(name).strip() else suggestion
        if not NAME_RE.match(chosen):
            raise InvalidInput(f"profile name '{name}' is not a simple name",
                               fix="use lowercase letters, digits and '-', 2 to 31 characters (for example my-reel)")
        saved = unique_profile_name(chosen, folder_path)
        log(f"learn: would measure {label} -> profile '{saved}' kind={kind} topic='{topic}'")
        return {"name": saved, "requested_name": chosen, "suggestion": suggestion,
                "renamed": saved != chosen, "replaced": None, "same_source": [],
                "kind": kind, "topic": topic, "dry_run": True,
                "profile": None, "summary": None, "meta": None, "source": source_input}

    matches = find_profiles_by_source(source_input, actual_sha, folder=folder_path)
    duplicate_names = [m["name"] for m in matches]
    replace_old = None
    if ask is not None and matches:
        old = matches[0]
        when = f" on {old.get('date')}" if old.get("date") else ""
        question = (f"This source was already learned as profile '{old['name']}'{when}.\n"
                    f"Add a new profile or replace '{old['name']}'? Type 'add' (default) or 'replace': ")
        answer = str(ask(question) or "").strip().lower()
        if answer in ("r", "replace", "1", "old", "yes", "y"):
            replace_old = old
        else:
            log(f"learn: same source already learned as '{old['name']}'; adding a new profile")
    elif matches:
        log(f"WARN learn: same source already learned as {', '.join(duplicate_names)}; "
            f"keeping the old profile and saving a new one")

    if replace_old is not None:
        chosen = replace_old["name"]
        saved = chosen
    else:
        if ask is not None:
            base = suggestion
            if name is not None and str(name).strip():
                given = normalize_profile_name(name)
                if NAME_RE.match(given):
                    base = given
            chosen = _ask_profile_name(base, existing_before, ask)
        else:
            if name is not None and str(name).strip():
                chosen = normalize_profile_name(name)
                if not NAME_RE.match(chosen):
                    raise InvalidInput(f"profile name '{name}' is not a simple name",
                                       fix="use lowercase letters, digits and '-', 2 to 31 characters (for example my-reel)")
            else:
                chosen = suggestion
        saved = unique_profile_name(chosen, folder_path)

    if replace_old is not None:
        log(f"learn: replacing learned profile '{saved}' from the same source")
    elif saved != chosen:
        log(f"learn: profile name '{chosen}' is taken; saving as '{saved}'")

    measured = measure_reference(path, dry_run=False)
    measured = dict(measured)
    measured["source_input"] = source_input
    if actual_sha:
        measured["sha1"] = actual_sha
    if not measured.get("file"):
        measured["file"] = path.name if path is not None else label
    res = write_learned_profile(root, saved, measured, kind=kind, topic=topic,
                                folder=folder_path, force=bool(replace_old))
    res["measurements"] = measured
    res["requested_name"] = chosen
    res["suggestion"] = suggestion
    res["renamed"] = bool(replace_old is None and saved != chosen)
    res["replaced"] = replace_old["name"] if replace_old is not None else None
    res["same_source"] = duplicate_names
    res["names_before"] = existing_before
    res["source"] = (res.get("profile_data") or {}).get("source")
    log(f"learn: profile '{res['name']}' ({res['kind']}, topic '{res['topic']}') -> {res['profile']}")
    log(f"learn: {measured['cuts']['count']} cuts, {measured['cuts']['per_10s']} per 10 s, "
        f"grade {res['profile_data']['colour_grade']}, captions {res['profile_data']['caption_preset']}")
    return res


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Learn a style profile from a reference video or link")
    add_common(parser)
    parser.add_argument("video", nargs="?", help="path to a reference video or a link")
    parser.add_argument("--name", default=None,
                        help="profile name (lowercase, e.g. my-reel); asked in a terminal, "
                             "else suggested from the source")
    parser.add_argument("--kind", default="other", choices=list(KINDS),
                        help="video kind saved with the profile (default: other)")
    parser.add_argument("--topic", default=None,
                        help="topic words; default: measured from the file name")
    parser.add_argument("--list", action="store_true", help="list every profile and exit")
    parser.add_argument("--force", action="store_true",
                        help="accepted for old scripts; existing profiles are never overwritten")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    with stage("learn", args) as run:
        if args.list:
            entries = list_profiles()
            run.ok(output=entries, next_cmd=None)
            if not args.json:
                print(format_profile_table(entries))
            return 0
        if not args.video:
            raise InvalidInput("reference video or link is required",
                               fix="pass a video file or link, or use: python scripts/forge.py profiles --json")
        ask = (lambda q: input(q)) if _interactive(args) else None
        res = learn_video(root, args.video, args.name, args.kind, args.topic,
                          force=args.force, dry_run=args.dry_run, ask=ask)
        if args.dry_run:
            run.ok(output=None, next_cmd=None)
            if not args.json:
                print(f"would save profile as: {res['name']}")
            return 0
        m = res["measurements"]
        checks = [
            {"id": "reference", "status": "pass", "value": m["duration_s"], "target": "seconds"},
            {"id": "cuts", "status": "pass" if m["cuts"]["count"] >= 1 else "warn",
             "value": m["cuts"]["count"], "target": ">= 1 scene change"},
            {"id": "profile", "status": "pass", "value": res["name"], "target": "loads with --profile"},
        ]
        if res.get("renamed"):
            checks.append({"id": "name_saved", "status": "pass", "value": res["name"],
                           "target": f"'{res.get('requested_name')}' was taken; saved a unique variant"})
        if res.get("replaced"):
            checks.append({"id": "replaced", "status": "pass", "value": res["name"],
                           "target": "same source profile replaced after confirmation"})
        run.ok(output=res["profile"], artifacts=[res["profile"], res["summary"], res["meta"]],
               next_cmd=f"python scripts/forge.py plan --profile {res['name']} --json",
               checks=checks)
        if not args.json:
            print(Path(res["summary"]).read_text(encoding="utf-8"))
            if res.get("replaced"):
                print(f"replaced profile: {res['name']}")
            elif res.get("renamed"):
                print(f"profile name '{res.get('requested_name')}' is taken; saved as: {res['name']}")
            print(f"profile saved as: {res['name']}")
            print(f"profile: {res['profile']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
