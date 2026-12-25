"""Robustness helpers: input checks, safe text reads and atomic writes.

Shared by ingest, probe, doctor, learn and the file parsers so bad input gives
one plain line and a fix, never a raw traceback.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from _contract import InvalidInput, mask_secrets  # noqa: F401 - re-exported
from _paths import atomic_write_text, read_json  # noqa: F401 - re-exported

MIN_SECONDS = 2.0
SHORT_WARN_SECONDS = 5.0
LONG_WARN_SECONDS = 20 * 60.0
HIGH_RES_PIXELS = 3840 * 2160
HIGH_RES_MAX_SIDE = 3840


def is_glob(text: str) -> bool:
    return any(c in str(text) for c in "*?[")


def path_notes(path) -> list:
    """Plain notes about the path: spaces and non-ASCII (Hindi) names are fine."""
    p = Path(path)
    name = p.name
    notes = []
    if " " in str(p):
        notes.append("path has spaces (quoted, handled)")
    if any(ord(ch) > 127 for ch in str(p)):
        notes.append("path has non-ASCII (Hindi) characters (UTF-8, handled)")
    return notes


def check_readable(path, what: str = "input file"):
    """Raise InvalidInput with a plain line when the file is missing or unreadable."""
    p = Path(str(path).strip().strip('"').strip("'")).expanduser().resolve()
    if not p.exists():
        raise InvalidInput(
            f"{what} not found: {p}",
            fix='check the path; put quotes around paths with spaces, for example "C:/My Videos/clip.mp4"',
        )
    if p.is_dir():
        raise InvalidInput(f"{what} is a folder: {p}",
                           fix="pass the video file itself, or a folder that holds media files")
    try:
        with open(p, "rb") as fh:
            fh.read(1)
    except PermissionError:
        raise InvalidInput(
            f"cannot read {what} (permission denied): {p}",
            fix="close the file in other apps, or copy it to a folder you can read",
        )
    except OSError as exc:
        raise InvalidInput(f"cannot read {what}: {p} ({exc.strerror or exc})",
                           fix="check the drive is connected and the file is a normal file")
    return p.resolve()


def read_text_checked(path, what: str = "file"):
    """Read UTF-8 text saved by Notepad (BOM and CRLF allowed); plain error if unreadable."""
    p = check_readable(path, what)
    try:
        return p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        raise InvalidInput(f"cannot read {what}: {p} ({exc.strerror or exc})",
                           fix="close the file in other apps and try again")


def input_checks(path, info: dict) -> dict:
    """Checks for one input probe dict.

    Returns {"fatal": InvalidInput|None, "checks": [ {id,status,value,target,fix} ],
             "warnings": [str], "notes": [str]}.
    """
    checks, warnings, notes = [], [], []
    p = Path(path).expanduser().resolve()
    notes += path_notes(p)
    streams = info.get("streams") or []
    if not streams and "has_audio" not in info:
        raise InvalidInput(f"cannot read any stream from {p}",
                           fix="the file may be corrupt or not a video; try another file",
                           doc="references/troubleshooting.md#corrupt-input")
    duration = float(info.get("duration") or 0.0)
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    vstreams = [s for s in streams if s.get("codec_type") == "video"]
    astreams = [s for s in streams if s.get("codec_type") == "audio"]
    has_video = bool(vstreams) or (width > 0 and height > 0)
    has_audio = bool(info.get("has_audio")) if "has_audio" in info else bool(astreams)
    fatal = None
    if not has_video:
        fatal = InvalidInput(f"{p} has no video stream",
                             fix="pick a video file with a picture (MP4/MOV/MKV)")
    if fatal is None and not has_audio:
        fatal = InvalidInput(
            f"{p} has no audio stream",
            fix="add speech audio, or pick a video with sound (captions, ASR and SFX need audio)",
            doc="references/troubleshooting.md#corrupt-input",
        )
        checks.append({"id": "audio_stream", "status": "fail", "value": "no audio stream",
                       "target": "1 audio stream", "fix": fatal.fix})
    else:
        checks.append({"id": "audio_stream", "status": "pass",
                       "value": f"{len(astreams) or 1} audio stream(s)" if has_audio else "unknown",
                       "target": ">= 1 audio stream", "fix": None})
    if fatal is None and duration <= 0:
        fatal = InvalidInput(f"cannot read the duration of {p}",
                             fix="the file may be corrupt; re-export it or pick another file")
    if fatal is None and duration < MIN_SECONDS:
        fatal = InvalidInput(
            f"{p} is only {duration:.1f} s long - too short to edit",
            fix=f"use a video of at least {MIN_SECONDS:.0f} s ({SHORT_WARN_SECONDS:.0f} s or more works best)",
        )
        checks.append({"id": "duration_short", "status": "fail", "value": round(duration, 2),
                       "target": f">= {MIN_SECONDS:.0f} s", "fix": fatal.fix})
    elif fatal is None:
        if duration < SHORT_WARN_SECONDS:
            msg = f"very short video ({duration:.1f} s): few cuts and cards fit"
            warnings.append(msg)
            checks.append({"id": "duration_short", "status": "warn", "value": round(duration, 2),
                           "target": f">= {SHORT_WARN_SECONDS:.0f} s for a full edit", "fix": None})
        else:
            checks.append({"id": "duration_short", "status": "pass", "value": round(duration, 2),
                           "target": f">= {SHORT_WARN_SECONDS:.0f} s", "fix": None})
    if fatal is None:
        if width and height and height >= width:
            shape = "square" if width == height else "portrait"
            warnings.append(f"{shape} video ({width}x{height}): the output follows the source shape")
            checks.append({"id": "orientation", "status": "warn", "value": f"{shape} {width}x{height}",
                           "target": "landscape with 9:16 or 16:9 deliverable", "fix": None})
        else:
            checks.append({"id": "orientation", "status": "pass",
                           "value": f"landscape {width}x{height}", "target": "informational", "fix": None})
        high = (width * height >= HIGH_RES_PIXELS * 1.02
                or max(width, height) > HIGH_RES_MAX_SIDE)
        if high:
            warnings.append(f"very high resolution ({width}x{height}): every stage will run slower")
            checks.append({"id": "resolution", "status": "warn", "value": f"{width}x{height}",
                           "target": f"<= {HIGH_RES_MAX_SIDE} px side", "fix": None})
        else:
            checks.append({"id": "resolution", "status": "pass", "value": f"{width}x{height}",
                           "target": f"<= {HIGH_RES_MAX_SIDE} px side", "fix": None})
        if duration > LONG_WARN_SECONDS:
            warnings.append(f"long video ({duration / 60:.0f} min): analysis and render take longer")
            checks.append({"id": "length", "status": "warn", "value": round(duration, 1),
                           "target": f"<= {int(LONG_WARN_SECONDS / 60)} min without a warning", "fix": None})
        else:
            checks.append({"id": "length", "status": "pass", "value": round(duration, 1),
                           "target": f"<= {int(LONG_WARN_SECONDS / 60)} min", "fix": None})
    return {"fatal": fatal, "checks": checks, "warnings": warnings, "notes": notes}


def check_folder_writable(folder, create: bool = False) -> tuple:
    """(ok, detail): can a small file be written in this folder?"""
    p = Path(folder)
    try:
        if create:
            p.mkdir(parents=True, exist_ok=True)
        if not p.is_dir():
            return False, "folder does not exist"
        probe = p / f".write-test-{os.getpid()}.tmp"
        probe.write_text("ok", encoding="utf-8", newline="\n")
        probe.unlink(missing_ok=True)
        return True, "writable"
    except PermissionError:
        return False, "permission denied"
    except OSError as exc:
        return False, str(exc.strerror or exc)


def free_disk_gb(path) -> float | None:
    try:
        p = Path(path)
        while not p.exists() and p.parent != p:
            p = p.parent
        return round(os.statvfs(p).f_bavail * os.statvfs(p).f_frsize / (1024 ** 3), 1) if hasattr(os, "statvfs") else None
    except Exception:  # noqa: BLE001 - fall back to shutil below
        return None


def disk_free_gb(path) -> float | None:
    import shutil
    try:
        p = Path(path)
        while not p.exists() and p.parent != p:
            p = p.parent
        return round(shutil.disk_usage(str(p)).free / (1024 ** 3), 1)
    except Exception:  # noqa: BLE001
        return None


def is_readonly(path) -> bool:
    try:
        mode = os.stat(path).st_mode
        return not bool(mode & stat.S_IWRITE) if os.name == "nt" else not os.access(path, os.W_OK)
    except OSError:
        return False


def safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
