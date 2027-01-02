#!/usr/bin/env python3
"""Workflow state machine: init / next / run / resume / status / handoff / approve.

A decision that is not written to a file did not happen: everything lives in
edit/state.json, edit/decisions.md and the stage artifacts.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import (FailedCheck, InvalidInput, MissingCapability, NeedsUserInput,  # noqa: E402
                       SkillError, add_common, log, stage)
from _paths import (Lock, append_decision, edit_dir, ensure_edit, full_path, is_url,  # noqa: E402
                    pid_alive, project_root, read_json, record_stage, save_state, stage_done,
                    write_json)

EDIT_STAGES = ["ingest", "probe", "intake", "plan", "cut", "transitions", "asr", "sfx",
               "storyboard", "camera", "chroma", "broll", "sources", "gradelooks", "grade", "textbehind",
               "captions", "review", "bleep", "caption", "graphics", "audio", "export", "check"]
CLIP_STAGES = ["ingest", "probe", "intake", "asr", "plan", "approve", "clips", "check"]

STAGE_SCRIPT = {
    "ingest": "ingest.py", "probe": "probe.py", "intake": "intake.py", "plan": "plan.py",
    "cut": "cut.py", "transitions": "transitions.py", "scenes": "scenes.py", "asr": "asr.py",
    "sfx": "sfx.py", "caption": "caption.py", "bleep": "bleep.py",
    "captions": "review.py", "review": "review.py", "storyboard": "storyboard.py",
    "camera": "camera.py", "chroma": "chroma.py", "broll": "broll.py", "assets": "assets.py",
    "textbehind": "textbehind.py",
    "audio": "audio.py", "export": "export.py", "check": "check.py", "clips": "clips.py",
    "clipfind": "clipfind.py", "style": "style.py", "graphics": "graphics.py",
    "grade": "grade.py",
    "gradelooks": "grade.py",
    "sources": "assets_sources.py",
}


def run_stamp(profile: str | None) -> str:
    """A run id carries the time and the video type, so two profiles never share a folder."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{profile}" if profile else stamp


def stages_for(state: dict) -> list:
    return CLIP_STAGES if state.get("job") == "clip" else EDIT_STAGES


def next_stage(state: dict) -> str | None:
    for name in stages_for(state):
        if not stage_done(state, name):
            return name
    return None


def stage_command(state: dict, name: str) -> str:
    art = state.get("artifacts", {})
    script = STAGE_SCRIPT.get(name)
    base = f"python scripts/{script}"
    src = art.get("ingest") or state.get("source") or "<source>"
    if name == "ingest":
        return f'{base} "{src}"'
    if name == "probe":
        # quick detect gives plan faces/green-screen hints; ASR runs as its own stage
        return f'{base} "{art.get("ingest", src)}" --quick --no-lang-guess'
    if name == "intake":
        return f'{base} --json'
    if name == "plan":
        params = state.get("params") or {}
        profile = params.get("profile")
        extra = f' --profile {profile}' if profile else ""
        if params.get("profile_kind"):
            extra += f' --kind {params["profile_kind"]}'
        if params.get("topic"):
            extra += f' --topic "{params["topic"]}"'
        return f'{base} "{art.get("probe", "")}"{extra}'
    if name == "cut":
        return f'{base} "{art.get("ingest", src)}"'
    if name == "transitions":
        return f'{base} "{art.get("cut", src)}"'
    if name == "asr":
        return (f'{base} "{art.get("transitions") or art.get("cut") or art.get("ingest", src)}"'
                f' --lang {state.get("params", {}).get("lang", "hi")}')
    if name == "camera":
        return f'{base} "{art.get("transitions") or art.get("cut") or art.get("ingest", src)}"'
    if name == "chroma":
        # key the presenter onto the plan's backdrop before any insert covers the shot
        target = (art.get("camera") or art.get("transitions") or art.get("cut")
                  or art.get("ingest", src))
        return f'{base} "{target}" --from-plan'
    if name == "broll":
        target = (art.get("chroma") or art.get("camera") or art.get("transitions")
                  or art.get("cut") or art.get("ingest", src))
        return f'{base} "{target}"'
    if name == "sources":
        # keyless Wikimedia + NASA proof: cached proof from the last N days is reused,
        # a busy API or slow endpoint is retried once and then skipped cleanly
        return f'{base} ensure'
    if name == "gradelooks":
        # 3 grade looks on one main-video frame, for the user to choose one
        target = (art.get("broll") or art.get("chroma") or art.get("camera")
                  or art.get("transitions") or art.get("cut") or art.get("ingest", src))
        return f'{base} previews "{target}"'
    if name == "grade":
        # the grade sits on the picture, under the captions and the graphics
        target = (art.get("broll") or art.get("chroma") or art.get("camera")
                  or art.get("transitions") or art.get("cut") or art.get("ingest", src))
        return f'{base} "{target}"'
    if name == "textbehind":
        # the big claim text sits on the graded beat, over the keyed presenter
        target = (art.get("grade") or art.get("broll") or art.get("chroma")
                  or art.get("camera") or art.get("ingest", src))
        return f'{base} "{target}" --from-plan'
    if name == "storyboard":
        # analysis only: the storyboard file he checks before the heavy render
        return base
    if name == "captions":
        # the caption review file he edits before anything is burned
        return f"{base} --build"
    if name == "review":
        # apply his edited review text and rebuild the word timings
        return f"{base} --apply"
    if name in ("sfx", "caption", "bleep"):
        # sfx plans against the newest picture; bleep plans on the ASR words;
        # caption burns into the same file and masks the list words
        target = (art.get("textbehind") or art.get("grade") or art.get("broll")
                  or art.get("camera") or art.get("transitions") or art.get("cut")
                  or art.get("ingest", src))
        if name == "sfx":
            return f'{base} design "{target}"'
        return f'{base} "{target}" --burn' if name == "caption" else f'{base} "{target}"'
    if name == "graphics":
        # motion cards ride on the captioned picture and come from the transcript
        target = (art.get("caption") or art.get("textbehind") or art.get("grade")
                  or art.get("broll") or art.get("camera") or art.get("ingest", src))
        return f'{base} "{target}" --from-transcript'
    if name == "audio":
        target = (art.get("graphics") or art.get("caption") or art.get("textbehind")
                  or art.get("transitions") or art.get("cut") or art.get("ingest", src))
        return f'{base} "{target}"'
    if name == "export":
        target = (art.get("audio") or art.get("graphics") or art.get("cut")
                  or art.get("ingest", src))
        return f'{base} "{target}"'
    if name == "clips":
        return f'{base} --from-plan'
    if name == "check":
        target = art.get("export") or art.get("clips") or art.get("cut") or art.get("ingest", src)
        return f'{base} "{target}"'
    return base


def final_output(state: dict, root=None) -> str | None:
    """The artifact a user should open: the export (or the clip batch when that is the job)."""
    art = state.get("artifacts", {})
    value = art.get("export") or art.get("clips")
    if not value:
        return None
    return full_path(root, value) if root is not None else value


def brief(state: dict, root: Path) -> str:
    done = [s for s in stages_for(state) if stage_done(state, s)]
    nxt = next_stage(state)
    art = state.get("artifacts", {})
    src = state.get("source")
    shown_src = src if isinstance(src, str) and is_url(src) else full_path(root, src)
    final = final_output(state, root)
    lines = [
        "# HANDOFF",
        "",
        f"project: {full_path(root, '.')}",
        f"run: {state.get('run_id')} | job: {state.get('job')} | stage: {state.get('stage')} | device: {state.get('device')}",
        f"source: {shown_src}",
        "",
        "## DONE",
        *(f"- {s}" for s in done),
        "",
        *( [f"## FINAL\n{final}"] if final else [] ),
        "## NOW",
        f"stage: {nxt}" if nxt else "all stages done — run check.py and report",
        f"NEXT: {stage_command(state, nxt) if nxt else 'python scripts/check.py --json'}",
        "",
        "## FILES TO READ",
        *[f"- {k}: {full_path(root, v)}" for k, v in sorted(art.items()) if k in (nxt or "", "plan", "intake", "probe")],
        "",
        "## RULES",
        f"- don't re-ask intake questions already in {full_path(root, 'edit/decisions.md')}",
        f"- don't edit plan.json by hand; re-run {full_path(root, 'scripts/plan.py')}",
        "- 3 failures on one stage -> ask the user",
        "- every path you report is the full absolute path on this machine",
    ]
    errs = state.get("errors") or []
    if errs:
        lines += ["", "## LAST ERROR", f"- {errs[-1].get('stage')}: {errs[-1].get('detail')}"]
    brief_text = "\n".join(lines)
    if len(brief_text) > 6000:
        brief_text = brief_text[:6000] + "\n…"
    return brief_text


KIND_MAP = {"missing_capability": MissingCapability, "invalid_input": InvalidInput,
            "needs_user_input": NeedsUserInput, "failed_check": FailedCheck}


def disabled_stage(root: Path, state: dict, name: str) -> dict | None:
    """A feature the user switched off skips quietly and passes its input on."""
    art = state.get("artifacts") or {}
    plan_path = art.get("plan")
    if not plan_path or not Path(plan_path).is_file():
        return None
    plan = read_json(plan_path, {}) or {}
    picture = (art.get("textbehind") or art.get("grade") or art.get("broll")
               or art.get("chroma") or art.get("camera") or art.get("transitions")
               or art.get("cut") or art.get("ingest"))
    if name == "sfx" and (plan.get("audio") or {}).get("sfx_enabled") is False:
        return {"reason": "sfx off (user/profile choice)", "artifact": None}
    if name == "graphics" and (plan.get("graphics") or {}).get("enabled") is False:
        return {"reason": "graphics off (user/profile choice)",
                "artifact": art.get("caption") or picture}
    if name in ("gradelooks", "grade") and (plan.get("grade") or {}).get("enabled") is False:
        return {"reason": "grade off (user/profile choice)",
                "artifact": (art.get("broll") or art.get("chroma") or art.get("camera")
                             or art.get("transitions") or art.get("cut") or art.get("ingest"))}
    if name in ("captions", "review", "caption", "bleep") \
            and (plan.get("captions") or {}).get("enabled") is False:
        if name in ("captions", "review"):
            return {"reason": "captions off (user choice)", "artifact": art.get("asr") or art.get("review")}
        if name == "bleep":
            return {"reason": "captions off (user choice)", "artifact": None}
        return {"reason": "captions off (user choice)", "artifact": picture}
    return None


def do_run(state: dict, root: Path, args):
    """Run stages until done/until/approval/failure. Returns (state, failure|None)."""
    failure = None
    seq = stages_for(state)
    if args.until and args.until not in seq:
        raise SkillError(
            f"stage '{args.until}' is not part of a {state.get('job', 'edit')} job",
            fix=f"choose one of: {', '.join(seq)}",
        )
    stuck_name, stuck_n = None, 0
    while True:
        name = next_stage(state)
        if name is None:
            break
        entry = (state.get("stages") or {}).get(name) or {}
        if entry.get("status") in ("done", "warn"):
            # marked done but its output file is missing (deleted or half-written): run it again
            log(f"WARN stage '{name}' is marked done but its output is missing "
                f"({entry.get('artifact')}); running it again")
            state["stages"].pop(name, None)
            (state.get("artifacts") or {}).pop(name, None)
            save_state(root, state)
        # a stage that exits 0 without recording itself would loop forever
        stuck_n = stuck_n + 1 if name == stuck_name else 1
        stuck_name = name
        if stuck_n > 3:
            detail = f"stage '{name}' exited ok but did not record itself (ran {stuck_n} times)"
            failure = {"stage": name, "kind": "stage_not_recorded", "detail": detail}
            state.setdefault("errors", []).append({"stage": name, "detail": detail})
            save_state(root, state)
            break
        seq = stages_for(state)
        if args.until and name != args.until and seq.index(name) > seq.index(args.until):
            break
        skipped = disabled_stage(root, state, name)
        if skipped is not None:
            record_stage(root, state, name, skipped.get("artifact"),
                         skipped=True, reason=skipped["reason"])
            log(f"SKIP {name}: {skipped['reason']}")
            state = read_json(edit_dir(root) / "state.json", state)
            continue
        argv = [sys.executable, str(Path(__file__).parent / STAGE_SCRIPT[name])]
        rest = stage_command(state, name)
        parts = rest.split(" ", 2)
        after = parts[2] if len(parts) > 2 else ""
        argv += _split_args(after)
        if args.dry_run:
            argv.append("--dry-run")
        argv += ["--json", "--project", str(root)]
        if args.device:
            argv += ["--device", args.device]
        log(f"RUN {name}: {' '.join(argv)}")
        try:
            with Lock(root, f"forge-{name}"):
                proc = subprocess.run(argv, text=True, capture_output=True)
        except SkillError as exc:
            state.setdefault("errors", []).append({"stage": name, "detail": exc.detail})
            save_state(root, state)
            raise
        payload = _parse_json(proc.stdout)
        if proc.returncode not in (0, 2):
            from _contract import mask_secrets  # noqa: E402 - local helper
            err = (payload or {}).get("error") or {
                "kind": "internal_error", "detail": (proc.stderr or "")[-500:]}
            err = {**err, "detail": mask_secrets(err.get("detail")),
                   "fix": mask_secrets(err.get("fix"))}
            failure = {"stage": name, **err}
            state = read_json(edit_dir(root) / "state.json", state)
            # a stage that recorded itself and then failed its own check must not stay
            # "done": the next run would skip it and build on a half-good output
            stages = state.get("stages") or {}
            if name in stages:
                stages.pop(name, None)
                (state.get("artifacts") or {}).pop(name, None)
            state.setdefault("errors", []).append({"stage": name, "detail": err.get("detail")})
            save_state(root, state)
            break
        state = read_json(edit_dir(root) / "state.json", state)
        if name == "intake" and not (edit_dir(root) / "work" / "intake.json").is_file():
            # nothing to run on yet: hand the question bank to the user
            state.setdefault("errors", []).append(
                {"stage": "intake", "detail": "no answers yet; ask the user the 8 questions"})
            save_state(root, state)
            break
        if name == "approve" and not state.get("params", {}).get("approved"):
            break
    return state, failure


def _interactive_ask(args):
    """Ask in a real terminal and outside --json; None means use the safe default."""
    if bool(getattr(args, "json", False)):
        return None
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    return lambda question: input(question)


def _split_args(text: str) -> list:
    import shlex

    try:
        parts = shlex.split(text, posix=False) if os.name == "nt" else shlex.split(text)
    except ValueError:
        parts = text.split()
    # Windows shlex keeps the surrounding quotes; strip them so paths stay valid
    return [p[1:-1] if len(p) > 1 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def _parse_json(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return {}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Common flags are valid before OR after the subcommand.
    pre = argparse.ArgumentParser(add_help=False)
    add_common(pre)
    common, rest = pre.parse_known_args(argv)

    parser = argparse.ArgumentParser(description="video-vfx-editor workflow state machine")
    sub = parser.add_subparsers(dest="cmd")

    p_init = sub.add_parser("init")
    p_init.add_argument("source")
    p_init.add_argument("--job", default="edit", choices=["edit", "clip"])
    p_init.add_argument("--preset", default=None)
    p_init.add_argument("--profile", default=None,
                        help="video type from styles/profiles (tutorial, awareness, ...)")

    sub.add_parser("next")
    p_run = sub.add_parser("run")
    p_run.add_argument("--until", default=None)
    p_run.add_argument("--yes", action="store_true")
    p_run.add_argument("--profile", default=None,
                       help="video type from styles/profiles, applied by the plan stage")
    p_plan = sub.add_parser("plan", help="run the analysis, write the storyboard, then stop for approval")
    p_plan.add_argument("--profile", default=None, help="video type from styles/profiles, or auto")
    p_plan.add_argument("--kind", default=None,
                        help="video kind for --profile auto (documentary, awareness, tutorial, reel, other)")
    p_plan.add_argument("--topic", default=None, help="topic words for --profile auto")
    p_learn = sub.add_parser("learn", help="learn a style profile from a reference video or link")
    p_learn.add_argument("video", nargs="?", help="path to a reference video or a link")
    p_learn.add_argument("--name", default=None,
                         help="profile name (lowercase, e.g. my-reel); asked in a terminal, "
                              "else suggested from the source")
    p_learn.add_argument("--kind", default="other",
                         choices=["documentary", "awareness", "tutorial", "reel", "other"],
                         help="video kind saved with the profile (default: other)")
    p_learn.add_argument("--topic", default=None, help="topic words; default: measured from the file name")
    p_learn.add_argument("--list", action="store_true", help="list every profile and exit")
    p_learn.add_argument("--force", action="store_true",
                         help="accepted for old scripts; existing profiles are never overwritten")
    p_profiles = sub.add_parser("profiles", help="list, rename or remove style profiles")
    p_profiles.add_argument("--list", action="store_true", help="list every profile (default)")
    prof_action = p_profiles.add_mutually_exclusive_group()
    prof_action.add_argument("--rename", nargs=2, metavar=("OLD", "NEW"), default=None,
                             help="rename a learned profile (asks for yes first)")
    prof_action.add_argument("--remove", metavar="NAME", default=None,
                             help="remove a learned profile (asks for yes first)")
    p_profiles.add_argument("--yes", action="store_true",
                            help="answer yes to the confirmation prompt (for scripts)")
    p_caps = sub.add_parser("captions", help="run up to the caption review file, then stop")
    p_caps.add_argument("--profile", default=None, help="video type from styles/profiles")
    sub.add_parser("render", help="continue from the reviewed captions to the final video")
    sub.add_parser("resume")
    sub.add_parser("status")
    sub.add_parser("handoff")
    p_unlock = sub.add_parser("unlock", help="clear a stage lock left by a dead run")
    p_unlock.add_argument("job", nargs="?", default=None,
                          help="stage name such as transitions, or leave out to clear every forge lock")
    p_unlock.add_argument("--force", action="store_true",
                          help="break the lock even when its owner still runs")
    sub.add_parser("doctor", help="check tools, profiles, word list, keys, disk and write access")
    p_appr = sub.add_parser("approve")
    p_appr.add_argument("ids", nargs="*", help="candidate ids, e.g. 1 4 7")
    p_appr.add_argument("--all", action="store_true")
    p_clip = sub.add_parser("clip", help="clip a long video or link into ranked, publish-ready short clips")
    from shorts import add_clip_args  # noqa: E402 - local import keeps forge startup light
    add_clip_args(p_clip)

    args = parser.parse_args(rest)
    for key, value in vars(common).items():
        setattr(args, key, value)
    if args.cmd == "clip":
        from shorts import run as run_clip  # noqa: E402 - clip flow has its own root and stage
        return run_clip(args)
    root = project_root(args.project)

    with stage("forge", args) as run:
        state = ensure_edit(root, job=getattr(args, "job", "edit"), source=getattr(args, "source", None))
        cmd = args.cmd or "status"

        if cmd == "init":
            state["job"] = args.job
            shown_source = args.source if is_url(args.source) else full_path(root, args.source)
            state["source"] = shown_source
            state["params"]["preset"] = args.preset
            state["params"]["profile"] = getattr(args, "profile", None)
            state["stages"] = {}
            state["artifacts"] = {"ingest": shown_source}
            state["run_id"] = run_stamp(args.profile)
            state["errors"] = []
            save_state(root, state)
            append_decision(root, f"init job={args.job} source={shown_source} preset={args.preset or '-'}")
            run.ok(output=str(edit_dir(root) / "state.json"),
                   artifacts=[str(edit_dir(root) / "state.json")],
                   next_cmd=stage_command(state, "ingest"))

        elif cmd == "next":
            nxt = next_stage(state)
            cmd_line = stage_command(state, nxt) if nxt else None
            run.ok(output=nxt, next_cmd=cmd_line)
            if not args.json:
                print(f"next stage: {nxt or 'done'}")
                if cmd_line:
                    print(cmd_line)

        elif cmd == "run":
            profile_arg = getattr(args, "profile", None)
            if profile_arg and profile_arg != (state.get("params") or {}).get("profile"):
                # A new video type is a new run with its own output folder, so the
                # previous profile's render is never overwritten.
                state.setdefault("params", {})["profile"] = profile_arg
                state["run_id"] = run_stamp(profile_arg)
                state["stages"] = {}
                state["errors"] = []
                state["stage"] = "ingest"
                save_state(root, state)
            final, failure = do_run(state, root, args)
            nxt = next_stage(final)
            rendered = final_output(final, root)
            run.ok(output=str(edit_dir(root) / "state.json"),
                   artifacts=[rendered] if rendered else [],
                   next_cmd=stage_command(final, nxt) if nxt else None)
            if failure:
                exc_cls = KIND_MAP.get(failure.get("kind", ""), SkillError)
                run.fail(exc_cls(f"{failure.get('stage')}: {failure.get('detail')}",
                                 fix=failure.get("fix"), doc=failure.get("doc")))

        elif cmd == "status":
            done = [s for s in stages_for(state) if stage_done(state, s)]
            run.device = state.get("device") or run.device
            final = final_output(state, root)
            run.ok(output=f"{len(done)}/{len(stages_for(state))} stages",
                   artifacts=[str(edit_dir(root) / "state.json")] + ([final] if final else []),
                   next_cmd=stage_command(state, next_stage(state)) if next_stage(state) else None)
            if not args.json:
                print(f"run {state.get('run_id')} job={state.get('job')} stage={state.get('stage')}")
                print(f"final video: {final or '(not rendered yet)'}")
                for s in stages_for(state):
                    mark = "x" if stage_done(state, s) else " "
                    print(f"  [{mark}] {s}")

        elif cmd == "plan":
            profile_arg = getattr(args, "profile", None)
            if profile_arg and (profile_arg != (state.get("params") or {}).get("profile")
                                or getattr(args, "kind", None) or getattr(args, "topic", None)):
                state.setdefault("params", {})["profile"] = profile_arg
                if getattr(args, "kind", None):
                    state["params"]["profile_kind"] = args.kind
                if getattr(args, "topic", None):
                    state["params"]["topic"] = args.topic
                state["run_id"] = run_stamp(profile_arg)
                state["stages"] = {}
                state["errors"] = []
                state["stage"] = "ingest"
                save_state(root, state)
            step = argparse.Namespace(until="storyboard", dry_run=getattr(args, "dry_run", False),
                                      device=getattr(args, "device", None))
            final, failure = do_run(state, root, step)
            sb_path = (final.get("artifacts") or {}).get("storyboard")
            sb_path = full_path(root, sb_path) if sb_path else sb_path
            run.ok(output=sb_path or str(edit_dir(root) / "state.json"),
                   artifacts=[sb_path] if sb_path else [],
                   next_cmd="python scripts/forge.py captions --json")
            if not args.json:
                print(f"storyboard: {sb_path}")
                print("edit it in Notepad, save, then run: python scripts/forge.py captions --json")
            if failure:
                exc_cls = KIND_MAP.get(failure.get("kind", ""), SkillError)
                run.fail(exc_cls(f"{failure.get('stage')}: {failure.get('detail')}",
                                 fix=failure.get("fix"), doc=failure.get("doc")))

        elif cmd == "doctor":
            from doctor import collect, format_table  # noqa: E402 - local helper
            checks = collect(root)
            for c in checks:
                run.add_check(c["id"], c["status"], c["value"], c["target"])
            fails = [c for c in checks if c["status"] == "fail"]
            warns = [c for c in checks if c["status"] == "warn"]
            if not args.json:
                print(f"video-vfx-editor doctor - project {full_path(root, '.')}")
                print("-" * 92)
                print(format_table(checks))
                print("-" * 92)
                print(f"{len(checks)} checks: {len(checks) - len(fails) - len(warns)} PASS, "
                      f"{len(warns)} WARN, {len(fails)} FAIL")
                run.quiet = True      # the table above is the whole report
            run.ok(output={"summary": {"pass": len(checks) - len(fails) - len(warns),
                                         "warn": len(warns), "fail": len(fails)},
                           "fixes": {c["id"]: c["fix"] for c in checks if c.get("fix")}},
                   next_cmd="python scripts/forge.py resume --json")
            if fails:
                first = fails[0]
                run.fail(FailedCheck(f"{first['id']} failed: {first['value']}",
                                     fix=first.get("fix") or "read the doctor table"))
            elif warns:
                run.status = "warn"

        elif cmd == "learn":
            from learn import learn_video  # noqa: E402 - local helper
            from _profile import format_profile_table, list_profiles  # noqa: E402
            if getattr(args, "list", False):
                entries = list_profiles()
                run.ok(output=entries, next_cmd=None)
                if not args.json:
                    print(format_profile_table(entries))
            elif not getattr(args, "video", None):
                raise InvalidInput("reference video or link is required",
                                   fix="pass a video file or link, or run: python scripts/forge.py profiles --json")
            else:
                ask = _interactive_ask(args)
                res = learn_video(root, args.video, args.name, args.kind, args.topic,
                                  force=getattr(args, "force", False),
                                  dry_run=getattr(args, "dry_run", False), ask=ask)
                if args.dry_run:
                    run.ok(output=None, next_cmd=None)
                    if not args.json:
                        print(f"would save profile as: {res['name']}")
                else:
                    checks = [{"id": "profile", "status": "pass", "value": res["name"],
                               "target": "loads with --profile"}]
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
                        print(f"profile: {full_path(root, res['profile'])}")

        elif cmd == "profiles":
            from _profile import (format_profile_table, list_profiles,  # noqa: E402
                                  remove_learned_profile, rename_learned_profile)
            if getattr(args, "rename", None):
                old, new = args.rename
                covered = rename_learned_profile(old, new, ask=_interactive_ask(args),
                                                 yes=bool(getattr(args, "yes", False)))
                run.ok(output=covered, next_cmd=None)
                if not args.json:
                    if covered.get("renamed"):
                        print(f"renamed profile: {old} -> {covered['name']}")
                    elif covered.get("cancelled"):
                        print(f"rename cancelled: {old} stays as it is")
                    else:
                        print(f"profile '{old}' already has the name '{covered['name']}'")
            elif getattr(args, "remove", None):
                removed = remove_learned_profile(args.remove, ask=_interactive_ask(args),
                                                 yes=bool(getattr(args, "yes", False)))
                run.ok(output=removed, next_cmd=None)
                if not args.json:
                    if removed.get("removed"):
                        print(f"removed profile: {removed['name']}")
                    elif removed.get("cancelled"):
                        print(f"remove cancelled: profile '{removed['name']}' stays")
            else:
                entries = list_profiles()
                run.ok(output=entries, next_cmd=None)
                if not args.json:
                    print(format_profile_table(entries))

        elif cmd == "captions":
            profile_arg = getattr(args, "profile", None)
            if profile_arg and profile_arg != (state.get("params") or {}).get("profile"):
                state.setdefault("params", {})["profile"] = profile_arg
                state["run_id"] = run_stamp(profile_arg)
                state["stages"] = {}
                state["errors"] = []
                state["stage"] = "ingest"
                save_state(root, state)
            step = argparse.Namespace(until="captions", dry_run=getattr(args, "dry_run", False),
                                      device=getattr(args, "device", None))
            final, failure = do_run(state, root, step)
            review_path = (final.get("artifacts") or {}).get("captions")
            review_path = full_path(root, review_path) if review_path else review_path
            run.ok(output=review_path or str(edit_dir(root) / "state.json"),
                   artifacts=[review_path] if review_path else [],
                   next_cmd="python scripts/forge.py render --json")
            if not args.json:
                print(f"caption review file: {review_path}")
                print("edit it in Notepad, save, then run: python scripts/forge.py render --json")
            if failure:
                exc_cls = KIND_MAP.get(failure.get("kind", ""), SkillError)
                run.fail(exc_cls(f"{failure.get('stage')}: {failure.get('detail')}",
                                 fix=failure.get("fix"), doc=failure.get("doc")))

        elif cmd == "render":
            from _storyboard import load_storyboard  # noqa: E402 - local helper
            sb_path = (state.get("artifacts") or {}).get("storyboard")
            if not sb_path or not Path(full_path(root, sb_path)).is_file():
                raise InvalidInput("no storyboard yet",
                                   fix="run: python scripts/forge.py plan --json, check the storyboard, then render")
            load_storyboard(root, state, required=True)  # a bad row stops before any render
            step = argparse.Namespace(until=None, dry_run=getattr(args, "dry_run", False),
                                      device=getattr(args, "device", None))
            final, failure = do_run(state, root, step)
            rendered = final_output(final, root)
            nxt = next_stage(final)
            run.ok(output=str(edit_dir(root) / "state.json"),
                   artifacts=[rendered] if rendered else [],
                   next_cmd=stage_command(final, nxt) if nxt else None)
            if failure:
                exc_cls = KIND_MAP.get(failure.get("kind", ""), SkillError)
                run.fail(exc_cls(f"{failure.get('stage')}: {failure.get('detail')}",
                                 fix=failure.get("fix"), doc=failure.get("doc")))

        elif cmd in ("resume", "handoff"):
            text = brief(state, root)
            path = edit_dir(root) / "handoff.md"
            path.write_text(text, encoding="utf-8", newline="\n")
            run.device = state.get("device") or run.device
            run.ok(output=str(path), artifacts=[str(path)],
                   next_cmd=stage_command(state, next_stage(state)) if next_stage(state) else None)
            if not args.json:
                print(text)

        elif cmd == "unlock":
            locks = sorted((edit_dir(root)).glob(".*.lock"))
            want = (args.job or "").removeprefix("forge-")
            targets = [p for p in locks
                       if not want or p.stem.strip(".").removeprefix("forge-") == want]
            cleared, kept = [], []
            for path in targets:
                owner = {}
                try:
                    owner = json.loads(path.read_text(encoding="utf-8") or "{}")
                except (OSError, json.JSONDecodeError):
                    owner = {}
                pid = int(owner.get("pid") or 0)
                if pid and pid != os.getpid() and pid_alive(pid) and not args.force:
                    kept.append({"lock": path.name, "pid": pid, "reason": "owner still runs"})
                    continue
                path.unlink(missing_ok=True)
                cleared.append({"lock": path.name, "pid": pid or None})
                append_decision(root, f"unlocked {path.name} by hand (pid {pid or 'unknown'})")
            if not targets:
                log(f"no lock matches '{args.job or 'any'}'")
            run.ok(output={"cleared": cleared, "kept": kept},
                   artifacts=[str(edit_dir(root))],
                   next_cmd=stage_command(state, next_stage(state)) if next_stage(state) else None)
            if not args.json:
                for item in cleared:
                    print(f"cleared {item['lock']}")
                for item in kept:
                    print(f"kept {item['lock']}: {item['reason']}")
                if not targets:
                    print("no locks to clear")

        elif cmd == "approve":
            plan_path = Path(full_path(root, state.get("artifacts", {}).get("plan", "")))
            plan = read_json(plan_path, {}) if plan_path.is_file() else {}
            cands = plan.get("candidates") or []
            if not cands:
                raise SkillError("no candidate clips to approve; run plan.py on a clip job first",
                                 fix="python scripts/plan.py <video> --job clip")
            ids = [int(i) for i in args.ids if str(i).isdigit()]
            if args.all:
                ids = [c["id"] for c in cands]
            approved = [c for c in cands if c["id"] in ids]
            if not approved:
                raise SkillError("no candidate ids matched", fix=f"valid ids: {[c['id'] for c in cands]}")
            plan["approved"] = [c["id"] for c in approved]
            write_json(plan_path, plan)
            state.setdefault("params", {})["approved"] = plan["approved"]
            record_stage(root, state, "approve", plan_path, approved=plan["approved"])
            append_decision(root, f"approved clips: {plan['approved']}")
            run.ok(output=str(plan_path), artifacts=[str(plan_path)],
                   next_cmd="python scripts/clips.py --from-plan")
    return 0


if __name__ == "__main__":
    sys.exit(main())
