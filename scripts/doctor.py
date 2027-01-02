#!/usr/bin/env python3
"""Doctor: one PASS/WARN/FAIL table with a plain fix line for anything missing.

    python scripts/doctor.py
    python scripts/doctor.py --json
    python scripts/forge.py doctor

Checks: ffmpeg, ffprobe, python version, node, the three.js renderer files, the
style profiles folder, the word list file, API keys (present/missing only, the
value is never printed), free disk space and whether edit/ is writable.
"""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import add_common, stage  # noqa: E402
from _paths import edit_dir, project_root  # noqa: E402
from _robust import check_folder_writable, disk_free_gb  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIX = {
    "ffmpeg": "run: python install/ensure.py --install --yes (Windows: portable FFmpeg) | macOS: brew install ffmpeg | Linux: sudo apt install ffmpeg",
    "ffprobe": "install a full FFmpeg build (ffprobe ships with it): brew install ffmpeg / winget install Gyan.FFmpeg",
    "python": "install Python 3.11 or newer: python install/ensure.py --install --yes",
    "node": "install Node 20+ (needed for the 3D card only): python install/ensure.py --install --yes | brew install node@22",
    "three": "in the repo folder run: npm install   (enables the 3D card; flat cards work without it)",
    "profiles": "restore styles/profiles (git checkout -- styles/profiles): the built-in profiles are missing",
    "wordlist": "restore styles/wordlist/badwords.txt (one word per line), or pass --wordlist FILE to bleep.py",
    "disk": "free disk space on this drive (delete old renders in edit/out or move files away)",
    "edit": "check that this folder is not read-only and your user can write to it, or use a project folder you own",
}


def _run_ver(cmd: list, timeout: int = 15) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out = (r.stdout or r.stderr or "").strip().splitlines()
        return out[0][:60] if out else ""
    except Exception:  # noqa: BLE001 - a version probe must never fail the doctor
        return ""


def _run_text(cmd: list, timeout: int = 30) -> str:
    """Full stdout + stderr of a probe command (the filter list is many lines)."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "") + (r.stderr or "")
    except Exception:  # noqa: BLE001 - a probe must never fail the doctor
        return ""


def _three_files(root: Path) -> tuple:
    script = ROOT / "motion3d" / "render.mjs"
    three = None
    for cand in (ROOT / "node_modules" / "three" / "package.json",
                 ROOT / "motion3d" / "node_modules" / "three" / "package.json",
                 root / "node_modules" / "three" / "package.json"):
        if cand.is_file():
            three = cand
            break
    ok = script.is_file() and three is not None
    detail = []
    detail.append("motion3d/render.mjs " + ("ok" if script.is_file() else "missing"))
    detail.append("three.js " + ("ok" if three is not None else "missing"))
    return ok, "; ".join(detail)


def _api_keys() -> tuple:
    try:
        from stock import KEY_NAMES
    except Exception:  # noqa: BLE001
        KEY_NAMES = ("UNSPLASH_ACCESS_KEY", "PEXELS_API_KEY", "PIXABAY_API_KEY", "PIXABAY_KEY",
                     "COVERR_API_KEY", "OPENVERSE_ACCESS_TOKEN", "OPENVERSE_CLIENT_ID",
                     "OPENVERSE_CLIENT_SECRET")
    present = [n for n in KEY_NAMES if os.environ.get(n)]
    return present, [n for n in KEY_NAMES if n not in present]


def collect(root) -> list:
    """All doctor checks as {id, status, value, target, fix}; never prints key values."""
    root = Path(root)
    checks = []

    def add(cid, status, value, target, fix=None):
        checks.append({"id": cid, "status": status, "value": value, "target": target,
                       "fix": None if status == "pass" else fix})

    ff = shutil.which("ffmpeg") or os.environ.get("VFE_FFMPEG")
    if ff and not Path(str(ff)).is_file() and not shutil.which("ffmpeg"):
        ff = shutil.which("ffmpeg") or os.environ.get("VFE_FFMPEG")
    if ff:
        ver = _run_ver([ff, "-version"]).split(" version ")[-1][:24] or "present"
        add("ffmpeg", "pass", ver, "on PATH")
    else:
        add("ffmpeg", "fail", "missing", "on PATH", FIX["ffmpeg"])
    fp = shutil.which("ffprobe") or os.environ.get("VFE_FFPROBE")
    add("ffprobe", "pass" if fp else "fail", (Path(fp).name if fp else "missing"),
        "on PATH", FIX["ffprobe"])
    py = platform.python_version()
    py_ok = sys.version_info >= (3, 11)
    py_warn = (3, 10) <= sys.version_info < (3, 11)
    add("python", "pass" if py_ok else ("warn" if py_warn else "fail"), py,
        "3.11 or newer", FIX["python"])
    node = shutil.which("node")
    if node:
        ver = _run_ver([node, "--version"]) or "present"
        add("node", "pass", ver, ">= 20", FIX["node"])
    else:
        add("node", "warn", "missing", ">= 20 (for the 3D card)", FIX["node"])
    three_ok, three_detail = _three_files(root)
    if three_ok and node:
        add("three_js", "pass", three_detail, "renderer script + three.js package")
    else:
        add("three_js", "warn", three_detail, "renderer script + three.js package",
            FIX["three"] if not three_ok else FIX["node"])
    # style profiles folder (under the skill root, not the project)
    from _profile import TYPES, load_profile
    PROFILE_DIR = ROOT / "styles" / "profiles"
    builtin = list(TYPES)
    missing, broken = [], []
    for name in builtin:
        if not (PROFILE_DIR / f"{name}.json").is_file():
            missing.append(name)
            continue
        try:
            load_profile(name, PROFILE_DIR)
        except Exception:  # noqa: BLE001
            broken.append(name)
    extra = sorted(p.stem for p in PROFILE_DIR.glob("*.json")
                   if not p.name.endswith(".meta.json")) if PROFILE_DIR.is_dir() else []
    if not PROFILE_DIR.is_dir() or missing or broken:
        add("profiles", "fail",
            f"missing: {missing or 'none'} broken: {broken or 'none'}" if PROFILE_DIR.is_dir()
            else "folder missing",
            f"{len(builtin)} built-in profiles in styles/profiles", FIX["profiles"])
    else:
        add("profiles", "pass", f"{len(extra)} profile(s): {', '.join(extra[:8])}",
            "styles/profiles readable")
    # word list
    wl_candidates = [root / "styles" / "wordlist" / "badwords.txt",
                     ROOT / "styles" / "wordlist" / "badwords.txt"]
    wl = next((p for p in wl_candidates if p.is_file()), None)
    words = 0
    if wl is not None:
        try:
            from _bleep import load_words
            words = len(load_words(wl))
        except Exception:  # noqa: BLE001
            words = 0
    if wl is not None and words > 0:
        add("wordlist", "pass", f"{words} word(s) in {wl.name}", "readable word list")
    else:
        add("wordlist", "fail", "missing" if wl is None else "empty or unreadable",
            "styles/wordlist/badwords.txt", FIX["wordlist"])
    # API keys: present/missing only
    present, missing_keys = _api_keys()
    if present:
        add("api_keys", "pass", f"present: {', '.join(present)} (values hidden)",
            "optional stock keys")
    else:
        add("api_keys", "pass",
            "none set; keyless stock sources work (Openverse, Wikimedia, NASA)",
            "optional stock keys")
    # disk space
    free = disk_free_gb(edit_dir(root) if edit_dir(root).exists() else root)
    if free is None:
        add("disk_free", "warn", "unknown", ">= 2 GB free", FIX["disk"])
    elif free >= 2.0:
        add("disk_free", "pass", f"{free} GB free", ">= 2 GB free")
    elif free >= 0.5:
        add("disk_free", "warn", f"{free} GB free", ">= 2 GB free", FIX["disk"])
    else:
        add("disk_free", "fail", f"{free} GB free", ">= 2 GB free", FIX["disk"])
    # edit folder writable
    ed = edit_dir(root)
    ok, detail = check_folder_writable(ed, create=not ed.exists())
    if ok:
        add("edit_writable", "pass", f"{ed} writable", "project edit/ folder writable")
    else:
        add("edit_writable", "fail", f"{ed}: {detail}", "project edit/ folder writable", FIX["edit"])
    # clipping flow: modules import, caption presets and the FFmpeg filters it needs
    try:
        import clipfind  # noqa: F401 - import check
        import _clipgates  # noqa: F401 - import check
        import shorts  # noqa: F401 - import check
        from caption import STYLES
        need_styles = ("shorts-pop", "bold-yellow")
        missing_styles = [s for s in need_styles if s not in STYLES]
        add("clip_flow", "pass" if not missing_styles else "fail",
            f"forge clip ready; caption styles: {', '.join(sorted(STYLES)[:5])}"
            if not missing_styles else f"missing caption style(s): {missing_styles}",
            "clip finder, clip pipeline and clip gates import; caption presets present",
            FIX["python"])
    except Exception as exc:  # noqa: BLE001 - a broken import is a doctor failure
        add("clip_flow", "fail", str(exc)[:60], "clip pipeline modules import", FIX["python"])
    ff_bin = ff or shutil.which("ffmpeg")
    if ff_bin:
        filters = _run_text([str(ff_bin), "-hide_banner", "-filters"], timeout=30)
        need = ("subtitles", "loudnorm", "crop", "overlay", "sidechaincompress", "chromakey")
        missing_filters = [n for n in need if n not in filters]
        if missing_filters:
            add("clip_filters", "fail", f"missing: {', '.join(missing_filters)}"
                if filters else "filter list unreadable",
                "FFmpeg filters for clipping: " + ", ".join(need), FIX["ffmpeg"])
        else:
            add("clip_filters", "pass", "subtitles, loudnorm, crop, overlay, sidechaincompress, chromakey",
                "FFmpeg filters for clipping present")
    return checks


def format_table(checks: list) -> str:
    lines = []
    for c in checks:
        mark = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}.get(c["status"], str(c["status"]).upper())
        lines.append(f"{mark:4} {c['id']:<14} {str(c['value'])[:54]:<56} {c['target']}")
        if c.get("fix"):
            lines.append(f"     fix: {c['fix']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Check tools, files, keys, disk and write access")
    add_common(parser)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    with stage("doctor", args) as run:
        checks = collect(root)
        for c in checks:
            run.add_check(c["id"], c["status"], c["value"], c["target"])
        fails = [c for c in checks if c["status"] == "fail"]
        warns = [c for c in checks if c["status"] == "warn"]
        run.quiet = False
        if not args.json:
            print(f"video-vfx-editor doctor - project {root}")
            print("-" * 92)
            print(format_table(checks))
            print("-" * 92)
            print(f"{len(checks)} checks: {len(checks) - len(fails) - len(warns)} PASS, "
                  f"{len(warns)} WARN, {len(fails)} FAIL")
            run.quiet = True          # the table above is the whole report
        else:
            # checks list already carries id/status/value/target; fixes go in output
            run.output = {"fixes": {c["id"]: c["fix"] for c in checks if c.get("fix")},
                          "summary": {"pass": len(checks) - len(fails) - len(warns),
                                      "warn": len(warns), "fail": len(fails)}}
        run.next_cmd = "python scripts/forge.py resume --json"
        if fails:
            first = fails[0]
            from _contract import FailedCheck
            run.fail(FailedCheck(f"{first['id']} failed: {first['value']}",
                                 fix=first.get("fix") or "read the doctor table"))
        elif warns:
            run.status = "warn"
    return 0


if __name__ == "__main__":
    sys.exit(main())
