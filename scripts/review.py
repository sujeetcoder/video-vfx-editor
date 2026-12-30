#!/usr/bin/env python3
"""Caption review before render: stop after captions exist, edit, then continue.

    python scripts/review.py --build --json    # ASR words -> edit/work/review/captions.txt
    python scripts/review.py --apply --json    # edited captions.txt -> reviewed words.json

He edits edit/work/review/captions.txt in Notepad, one caption line per row:

    00:00:00,000 --> 00:00:02,100 | The report said murder and sex

--apply reads his text, checks every row, rebuilds word-level timings (same
word count keeps the word times; a new count spreads words evenly over the
row's own span) and writes edit/work/review/words.json for bleep, caption and
graphics. It never runs ASR again.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, project_root, read_json, record_stage, work_dir,  # noqa: E402
                    write_json)
from _review import build_review, parse_review, rebuild_words, safe_end  # noqa: E402
from caption import DEFAULT_STYLE, chunk_words, line_budget, load_preset  # noqa: E402

REVIEW_NAME = "captions.txt"
ORIGINAL_NAME = "originals.json"
WORDS_NAME = "words.json"


def original_lines(lines: list) -> list:
    """The built caption lines with their word timings, for the apply step."""
    out = []
    for ln in lines:
        start = float(ln[0].get("s", 0))
        end = safe_end(start, float(ln[-1].get("e", start + 0.6)))
        out.append({"s": round(start, 3), "e": round(end, 3),
                    "words": [{"w": str(w.get("w", "")), "s": round(float(w.get("s", 0)), 3),
                               "e": safe_end(float(w.get("s", 0)), float(w.get("e", 0)))} for w in ln]})
    return out


def build(root: Path, args) -> dict:
    state = ensure_edit(root)
    art = state.get("artifacts") or {}
    asr_path = art.get("asr")
    words = read_json(Path(asr_path), {}).get("words", []) if asr_path and Path(asr_path).is_file() else []
    if not words:
        raise InvalidInput("no transcript for the caption review",
                           fix="run scripts/asr.py on the cut first")
    # Project glossary repairs known ASR misspellings before the review file is
    # written, so a cached transcript does not keep showing raw decoder typos.
    try:
        from _paths import edit_dir  # local import keeps build light
        import asr as _asr  # noqa: E402
        gloss_path = None
        for name in ("glossary.txt", "glossary.json"):
            cand = edit_dir(root) / name
            if cand.is_file():
                gloss_path = cand
                break
        gloss = _asr.load_glossary(gloss_path) if gloss_path is not None else {"terms": [], "fixes": {}}
        import _textclean as _tc  # noqa: E402 - local module
        if not gloss.get("terms") and not gloss.get("fixes"):
            gloss_path = edit_dir(root) / "glossary.txt"
            if gloss_path.is_file():
                gloss = _asr.load_glossary(gloss_path)
        review_words = [dict(w) for w in words]
        rep = _tc.cleanup_result({"words": review_words}, terms=gloss.get("terms") or [],
                                 fixes=gloss.get("fixes") or {})
        if rep.get("fixed_n") or rep.get("dropped_n"):
            words = review_words
            log(f"captions: text cleanup fixed {rep.get('fixed_n', 0)} and dropped "
                f"{rep.get('dropped_n', 0)} word(s) before the review file")
    except Exception as exc:  # noqa: BLE001 - a glossary must never stop the review
        log(f"WARN captions: glossary not applied: {exc}")
    plan_path = art.get("plan")
    plan = read_json(Path(plan_path), {}) if plan_path and Path(plan_path).is_file() else {}
    cap_cfg = plan.get("captions", {}) or {}
    style_name = cap_cfg.get("style", DEFAULT_STYLE)
    try:
        style = load_preset(style_name)
    except InvalidInput:
        style = load_preset(DEFAULT_STYLE)
    budget = line_budget(plan, style, 30, cap_cfg.get("words_per_line"))
    lines = chunk_words(words, budget["max_chars"], budget["min_words"], budget["line_words"])
    if not lines:
        raise InvalidInput("no caption lines produced", fix="check the transcript has timings")
    review_text = build_review(lines)
    work = work_dir(root, "review")
    review_path = work / REVIEW_NAME
    original_path = work / ORIGINAL_NAME
    if not args.dry_run:
        if review_path.is_file():
            old = review_path.read_text(encoding="utf-8-sig")
            if old != review_text:
                shutil.copyfile(review_path, work / "captions.prev.txt")
                log("WARN captions: the old review file had edits; saved as captions.prev.txt")
        review_path.write_text(review_text, encoding="utf-8", newline="\n")
        write_json(original_path, {"asr": str(asr_path), "lines": original_lines(lines)})
        state = ensure_edit(root)
        record_stage(root, state, "captions", review_path, lines=len(lines), asr=str(asr_path))
    log(f"captions: {len(lines)} caption line(s) -> {review_path}")
    log("captions: edit the text after the | in Notepad, save, then run: "
        "python scripts/forge.py render --json")
    return {"output": str(review_path), "artifacts": [str(review_path), str(original_path)],
            "lines": len(lines),
            "next_cmd": "python scripts/forge.py render --json"}


def apply(root: Path, args) -> dict:
    state = ensure_edit(root)
    work = work_dir(root, "review")
    review_path = work / REVIEW_NAME
    original_path = work / ORIGINAL_NAME
    if not review_path.is_file() or not original_path.is_file():
        raise InvalidInput(f"no caption review file at {review_path}",
                           fix="run: python scripts/forge.py captions --json")
    try:
        text = review_path.read_text(encoding="utf-8-sig")
    except PermissionError:
        raise InvalidInput(f"cannot read review file {review_path}: permission denied",
                           fix="close the file in other apps, or check the folder permissions")
    except OSError as exc:
        raise InvalidInput(f"cannot read review file {review_path}: {exc.strerror or exc}",
                           fix="check the file exists and the drive is connected")
    rows = parse_review(text)
    original = read_json(original_path, {}) or {}
    rebuilt = rebuild_words(rows, original.get("lines") or [])
    if not rebuilt["words"]:
        raise InvalidInput("every caption line in the review file is empty",
                           fix=f"keep at least one line's text in {review_path}")
    words_path = work / WORDS_NAME
    report = rebuilt["report"]
    for note in report["notes"]:
        log(note)
    if not args.dry_run:
        write_json(words_path, {"reviewed": True, "source": original.get("asr"),
                                "words": rebuilt["words"], "lines": rebuilt["lines"],
                                "review": report})
        state = ensure_edit(root)
        record_stage(root, state, "review", words_path, lines=report["kept"],
                     words=report["words"], edited=report["edited"],
                     dropped=report["dropped"], missing=report["missing"],
                     review=str(review_path))
    log(f"review: {report['kept']} line(s), {report['edited']} edited, {report['dropped']} dropped, "
        f"{report['words']} word(s) -> {words_path}")
    return {"output": str(words_path), "artifacts": [str(words_path)],
            "lines": report["kept"], "words": report["words"], "edited": report["edited"],
            "dropped": report["dropped"], "notes": report["notes"],
            "next_cmd": "python scripts/forge.py render --json"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Caption review: build the review file, apply edits")
    add_common(parser)
    parser.add_argument("--build", action="store_true", help="write edit/work/review/captions.txt")
    parser.add_argument("--apply", action="store_true", help="apply the edited captions.txt")
    args = parser.parse_args(argv)
    root = project_root(args.project)

    with stage("review", args) as run:
        run.device = "cpu"
        result = apply(root, args) if args.apply and not args.build else build(root, args)
        run.ok(output=result["output"], artifacts=result["artifacts"],
               next_cmd=result.get("next_cmd"))
        if not args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
