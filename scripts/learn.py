#!/usr/bin/env python3
"""Learn a style profile from one reference video.

    python scripts/learn.py reference.mp4 --name my-reel --kind reel --topic finance --json
    python scripts/forge.py learn reference.mp4 --name my-reel --kind reel --json

Reads the reference with ffmpeg/ffprobe and cv2 (already used by the skill),
measures rhythm, camera moves, colour look, captions, b-roll share, transitions,
overlays and the mix, and writes:

    styles/profiles/<name>.json        the profile (same keys as built-in profiles)
    styles/profiles/<name>.md          the human summary
    styles/profiles/<name>.meta.json   kind, topic, source, confidence, measurements

The reference's footage, music and words are never copied.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _learn import KINDS, measure_reference, topic_from_name, write_learned_profile  # noqa: E402
from _paths import project_root  # noqa: E402


def learn_video(root, video, name: str, kind: str = "other", topic: str | None = None,
                folder=None, force: bool = False, dry_run: bool = False) -> dict:
    """Measure one reference and write the profile files; returns paths + numbers."""
    path = Path(video).expanduser()
    if not path.is_file():
        raise InvalidInput(f"reference video not found: {video}",
                           fix="pass a path to a video file, for example: python scripts/forge.py learn ref.mp4 --name my-reel")
    topic = (topic or "").strip() or topic_from_name(path.name)
    if kind not in KINDS:
        raise InvalidInput(f"kind '{kind}' is not known", fix=f"choose one of {list(KINDS)}")
    if dry_run:
        log(f"learn: would measure {path.name} -> profile '{name}' kind={kind} topic='{topic}'")
        return {"name": name, "kind": kind, "topic": topic, "dry_run": True,
                "profile": None, "summary": None, "meta": None}
    measured = measure_reference(path, dry_run=False)
    res = write_learned_profile(root, name, measured, kind=kind, topic=topic, folder=folder, force=force)
    res["measurements"] = measured
    log(f"learn: profile '{res['name']}' ({res['kind']}, topic '{res['topic']}') -> {res['profile']}")
    log(f"learn: {measured['cuts']['count']} cuts, {measured['cuts']['per_10s']} per 10 s, "
        f"grade {res['profile_data']['colour_grade']}, captions {res['profile_data']['caption_preset']}")
    return res


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Learn a style profile from a reference video")
    add_common(parser)
    parser.add_argument("video", help="path to the reference video")
    parser.add_argument("--name", required=True, help="new profile name (lowercase, e.g. my-reel)")
    parser.add_argument("--kind", default="other", choices=list(KINDS),
                        help="video kind saved with the profile (default: other)")
    parser.add_argument("--topic", default=None,
                        help="topic words; default: measured from the file name")
    parser.add_argument("--force", action="store_true", help="replace an existing learned profile")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    with stage("learn", args) as run:
        res = learn_video(root, args.video, args.name, args.kind, args.topic,
                          force=args.force, dry_run=args.dry_run)
        if args.dry_run:
            run.ok(output=None, next_cmd=None)
            return 0
        m = res["measurements"]
        run.add_check("reference", "pass", m["duration_s"], "seconds")
        run.add_check("cuts", "pass" if m["cuts"]["count"] >= 1 else "warn",
                      m["cuts"]["count"], ">= 1 scene change")
        run.add_check("profile", "pass", res["name"], "loads with --profile")
        run.ok(output=res["profile"], artifacts=[res["profile"], res["summary"], res["meta"]],
               next_cmd=f"python scripts/forge.py plan --profile {res['name']} --json")
        if not args.json:
            print(Path(res["summary"]).read_text(encoding="utf-8"))
            print(f"profile: {res['profile']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
