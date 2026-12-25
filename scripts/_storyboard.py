"""Storyboard: the edit plan as plain UTF-8 text he edits before the render.

One row per item, fields separated by " | ":

    id | start | end | keep | kind | text

keep is yes or no. start/end are HH:MM:SS,mmm (or seconds); "-" means the
whole video. text is the editable part: a motion card's on-screen words, or
the query / asset / credit for a b-roll row. Lines starting with # are
comments; [section] lines are headings. The picked assets and card types live
in storyboard-data.json beside it, so render never searches stock again.
"""
from __future__ import annotations

import re
from pathlib import Path

from _contract import InvalidInput
from _paths import read_json

ROW_FORMAT = "id | start | end | keep | kind | text"
EXAMPLE = "card-1 | 00:00:00,600 | 00:00:03,400 | yes | lower-third | Your title here"
CARD_KINDS = ("lower-third", "stat-callout", "end-card", "key-claim", "source-card",
              "stat-card", "phrase", "diagram", "icon")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})$")


def parse_time(text):
    """'-' -> (True, None); HH:MM:SS,mmm or seconds -> (True, seconds); else (False, None)."""
    t = str(text if text is not None else "").strip()
    if t in ("", "-"):
        return True, None
    m = _TIME_RE.match(t)
    if m:
        h, mi, se, ms = (int(g) for g in m.groups())
        if mi > 59 or se > 59:
            return False, None
        return True, h * 3600 + mi * 60 + se + ms / 1000.0
    try:
        return True, float(t)
    except ValueError:
        return False, None


def format_time(seconds) -> str:
    if seconds is None:
        return "-"
    return _ts(seconds)


def _ts(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    ms = int(round((seconds - int(seconds)) * 1000))
    whole = int(seconds)
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_row(row_id: str, start, end, keep: bool, kind: str, text: str) -> str:
    return (f"{row_id} | {format_time(start)} | {format_time(end)} | "
            f"{'yes' if keep else 'no'} | {kind} | {str(text).strip()}")


def header(job: str = "") -> list:
    title = f"# Storyboard{(' - ' + job) if job else ''}. This is the edit plan for the render."
    return [
        title,
        "# Edit it in Notepad, save, then run:  python scripts/forge.py render --json",
        "# One row per item:  " + ROW_FORMAT,
        "#   keep: yes = use this item    keep: no = leave it out (b-roll, motion card, 3D, sfx, music)",
        "#   The text after the last | is editable: a motion card's on-screen words.",
        "#   Times are HH:MM:SS,mmm (or seconds); '-' means the whole video.",
        "# Example:  " + EXAMPLE,
        "",
    ]


def parse_storyboard(text: str) -> list:
    """Read the edited storyboard. A bad row stops with its line and row name."""
    rows, seen = [], set()
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r\n")
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or (stripped.startswith("[") and stripped.endswith("]")):
            continue
        parts = line.split("|", 5)
        if len(parts) < 6:
            raise InvalidInput(
                f"storyboard line {no}: cannot read '{stripped[:70]}'",
                fix=f"line {no} must have 6 fields: {ROW_FORMAT}   for example: {EXAMPLE}",
            )
        rid, start_s, end_s, keep_s, kind_s, text_s = (p.strip() for p in parts)
        if not _ID_RE.match(rid):
            raise InvalidInput(
                f"storyboard line {no}: row id '{rid[:24]}' is not a simple name",
                fix=f"on line {no} write a short id with letters, digits, '-' or '_' (for example broll-1)",
            )
        if rid in seen:
            raise InvalidInput(f"storyboard line {no}: row id '{rid}' is used twice",
                               fix=f"give line {no} its own id, for example '{rid}-2'")
        ok_s, start = parse_time(start_s)
        if not ok_s:
            raise InvalidInput(
                f"storyboard line {no} (row {rid}): bad start time '{start_s}'",
                fix=f"on line {no} write the start as HH:MM:SS,mmm (like 00:00:01,200) or seconds, or -",
            )
        ok_e, end = parse_time(end_s)
        if not ok_e:
            raise InvalidInput(
                f"storyboard line {no} (row {rid}): bad end time '{end_s}'",
                fix=f"on line {no} write the end as HH:MM:SS,mmm (like 00:00:04,000) or seconds, or -",
            )
        if start is not None and end is not None and end <= start:
            raise InvalidInput(
                f"storyboard line {no} (row {rid}): end time {end_s} is not after start time {start_s}",
                fix=f"on line {no} make the end time later than the start time",
            )
        keep = keep_s.strip().lower()
        if keep not in ("yes", "no"):
            raise InvalidInput(
                f"storyboard line {no} (row {rid}): keep must be yes or no, got '{keep_s}'",
                fix=f"on line {no} write yes to keep row {rid}, or no to leave it out",
            )
        kind = kind_s.strip()
        if not kind:
            raise InvalidInput(f"storyboard line {no} (row {rid}): the kind field is empty",
                               fix=f"on line {no} write the item kind, for example broll or lower-third")
        text_out = text_s.strip()
        if kind in CARD_KINDS and keep == "yes" and not text_out:
            raise InvalidInput(
                f"storyboard line {no} (row {rid}): the motion card text is empty",
                fix=f"on line {no} write the on-screen words after the last |, or set keep to no",
            )
        seen.add(rid)
        rows.append({"line_no": no, "id": rid, "start": start, "end": end,
                     "keep": keep == "yes", "kind": kind, "text": text_out})
    return rows


def rows_by_id(rows: list) -> dict:
    return {r["id"]: r for r in rows}


def keep_switch(rows, row_id: str, default: bool = True) -> bool:
    """keep flag of one row (sfx, music); default when the row is absent."""
    for r in rows or []:
        if r.get("id") == row_id:
            return bool(r.get("keep"))
    return default


def load_storyboard(root, state: dict, required: bool = False):
    """(rows, data) for the run's storyboard; (None, {}) when the run has none."""
    art = (state or {}).get("artifacts") or {}
    path = art.get("storyboard")
    if not path or not Path(path).is_file():
        if required:
            where = f" at {path}" if path else ""
            raise InvalidInput(f"no storyboard file{where}",
                               fix="run: python scripts/forge.py plan --json  (then edit the storyboard)")
        return None, {}
    p = Path(path)
    data_path = p.with_name("storyboard-data.json")
    if not data_path.is_file():
        raise InvalidInput(f"storyboard data file is missing beside {p}",
                           fix="run: python scripts/forge.py plan --json  (rebuilds the storyboard)")
    try:
        text = p.read_text(encoding="utf-8-sig")
    except PermissionError:
        raise InvalidInput(f"cannot read storyboard file {p}: permission denied",
                           fix="close the file in other apps, or check the folder permissions")
    except OSError as exc:
        raise InvalidInput(f"cannot read storyboard file {p}: {exc.strerror or exc}",
                           fix="check the file exists and the drive is connected")
    rows = parse_storyboard(text)
    data = read_json(data_path, {}) or {}
    return rows, data
