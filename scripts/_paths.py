"""Path resolution, project layout, FFmpeg invocation and Windows traps.

All scripts resolve their project through this module so that spaces, quotes,
non-ASCII (Hindi) names, drive letters and UNC-ish paths behave identically.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from _contract import InvalidInput, MissingCapability, log

EDIT = "edit"
SCHEMA_VERSION = 1
LOCK_STALE_SECONDS = 600


# --------------------------------------------------------------------------
# roots
# --------------------------------------------------------------------------
def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def project_root(explicit=None, start=None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("VFE_PROJECT")
    if env:
        return Path(env).expanduser().resolve()
    cur = Path(start or os.getcwd()).expanduser().resolve()
    for p in [cur, *cur.parents]:
        if (p / EDIT).is_dir():
            return p
        if (p / "SKILL.md").is_file():
            return p
    return cur


def edit_dir(root) -> Path:
    return Path(root) / EDIT


def work_dir(root, key: str | None = None) -> Path:
    base = edit_dir(root) / "work"
    p = base / key if key else base
    p.mkdir(parents=True, exist_ok=True)
    return p


def out_dir(root, run_id: str) -> Path:
    p = edit_dir(root) / "out" / f"run-{run_id}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def full_path(root, rel) -> str:
    """Absolute platform path for a file or folder, resolved with Path.resolve()."""
    if rel is None:
        return ""
    s = str(rel).strip()
    if not s:
        return ""
    if s.lower().startswith(("http://", "https://")):
        return s
    p = Path(s).expanduser()
    if p.is_absolute():
        return str(p.resolve())
    base = Path(root).expanduser() if root is not None else Path.cwd()
    if not base.is_absolute():
        base = base.resolve()
    return str((base / p).resolve())


def _abs_state_values(root, state: dict) -> tuple[dict, bool]:
    """Resolve file path fields written into state.json; URLs stay as they are."""
    changed = False
    src = state.get("source")
    if isinstance(src, str) and src and not src.lower().startswith(("http://", "https://")):
        fixed = full_path(root, src)
        if fixed != src:
            state["source"] = fixed
            changed = True
    artifacts = state.get("artifacts") or {}
    for key, value in list(artifacts.items()):
        if isinstance(value, str) and value and not value.lower().startswith(("http://", "https://")):
            fixed = full_path(root, value)
            if fixed != value:
                artifacts[key] = fixed
                changed = True
    for entry in (state.get("stages") or {}).values():
        if not isinstance(entry, dict):
            continue
        for key in ("artifact", "manifest", "credits", "report", "sidecar", "source"):
            value = entry.get(key)
            if isinstance(value, str) and value and not value.lower().startswith(("http://", "https://")):
                fixed = full_path(root, value)
                if fixed != value:
                    entry[key] = fixed
                    changed = True
    return state, changed


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + sha1_text(str(time.time_ns()))[:4]


# --------------------------------------------------------------------------
# state
# --------------------------------------------------------------------------
def new_state(run_id: str | None = None, source: str | None = None, job: str = "edit") -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id or new_run_id(),
        "created": now_iso(),
        "updated": now_iso(),
        "job": job,
        "source": source,
        "stage": "init",
        "device": None,
        "stages": {},
        "artifacts": {},
        "params": {},
        "locks": {},
        "errors": [],
    }


def read_json(path, default=None):
    p = Path(path)
    if not p.is_file():
        return default
    try:
        # utf-8-sig: a Notepad BOM must not break a saved file
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise InvalidInput(
            f"{p} is not valid JSON (line {exc.lineno}): {exc.msg}",
            fix=f"delete {p.name} and re-run the stage, or restore it from git",
        )
    except UnicodeDecodeError:
        raise InvalidInput(f"{p} is not UTF-8 text",
                           fix=f"save it again as UTF-8, or delete {p.name} and re-run the stage")
    except PermissionError:
        raise InvalidInput(f"cannot read {p}: permission denied",
                           fix="close the file in other apps, or check the folder permissions")
    except OSError as exc:
        raise InvalidInput(f"cannot read {p}: {exc.strerror or exc}",
                           fix="check the drive is connected and the path is right")


def atomic_write_text(path, text: str, encoding: str = "utf-8", newline: str = "\n") -> Path:
    """Write to a temp file beside the target, then rename: no half-written file stays."""
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InvalidInput(f"cannot create folder {p.parent}: {exc.strerror or exc}",
                           fix="choose a project folder you can write to (--project PATH)")
    tmp = p.with_name(f".{p.name}.tmp-{os.getpid()}-{time.time_ns()}")
    try:
        with open(tmp, "w", encoding=encoding, newline=newline) as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, p)
    except PermissionError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise InvalidInput(f"cannot write {p}: permission denied",
                           fix="close the file in other apps (Notepad, player), or choose a folder you can write to")
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise InvalidInput(f"cannot write {p}: {exc.strerror or exc}",
                           fix="check free disk space and folder permissions, then re-run the stage")
    return p


def write_json(path, obj) -> Path:
    """Atomic UTF-8 JSON (LF): a crash never leaves a half-written plan.json or check.json."""
    text = json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    return atomic_write_text(path, text)


def ensure_edit(root, run_id: str | None = None, job: str = "edit", source: str | None = None) -> dict:
    ed = edit_dir(root)
    (ed / "work").mkdir(parents=True, exist_ok=True)
    (ed / "out").mkdir(parents=True, exist_ok=True)
    state_path = ed / "state.json"
    if state_path.is_file():
        state = read_json(state_path, {})
        if state.get("schema") != SCHEMA_VERSION:
            migrated = migrate_state(state)
            migrated, _changed = _abs_state_values(root, migrated)
            write_json(state_path, migrated)
            return migrated
        state, changed = _abs_state_values(root, state)
        if changed:
            write_json(state_path, state)
        return state
    state = new_state(run_id, source, job)
    write_json(state_path, state)
    (ed / "decisions.md").touch(exist_ok=True)
    return state


def save_state(root, state: dict) -> Path:
    state["updated"] = now_iso()
    state["schema"] = SCHEMA_VERSION
    state, _changed = _abs_state_values(root, state)
    return write_json(edit_dir(root) / "state.json", state)


def migrate_state(state: dict) -> dict:
    old = state.get("schema", 0)
    state = dict(state)
    if old < 1:
        state.setdefault("artifacts", {})
        state.setdefault("params", {})
        state.setdefault("errors", [])
        state.setdefault("locks", {})
        state.setdefault("stages", {})
    state["schema"] = SCHEMA_VERSION
    state.setdefault("job", "edit")
    log(f"migrated state.json schema {old} -> {SCHEMA_VERSION}")
    return state


def record_stage(root, state: dict, name: str, artifact=None, status: str = "done", **extra) -> dict:
    entry = {"status": status, "at": now_iso()}
    if artifact:
        artifact = full_path(root, artifact)
        entry["artifact"] = artifact
        state.setdefault("artifacts", {})[name] = artifact
    entry.update(extra)
    state.setdefault("stages", {})[name] = entry
    state["stage"] = name
    save_state(root, state)
    return state


def stage_done(state: dict, name: str) -> bool:
    entry = state.get("stages", {}).get(name, {})
    if entry.get("status") not in ("done", "warn"):
        return False
    artifact = entry.get("artifact")
    if artifact and not Path(str(artifact)).exists():
        return False          # the output is gone: the stage must run again
    return True


def append_decision(root, text: str) -> None:
    p = edit_dir(root) / "decisions.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.is_file():
        p.write_text("# Decisions (append-only)\n\n", encoding="utf-8")
    stamp = time.strftime("%Y-%m-%d %H:%M")
    with p.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(f"- {stamp} — {text.strip()}\n")


def decided_text(root) -> str:
    p = edit_dir(root) / "decisions.md"
    return p.read_text(encoding="utf-8") if p.is_file() else ""


# --------------------------------------------------------------------------
# locks
# --------------------------------------------------------------------------
def pid_alive(pid: int) -> bool:
    """True when a process with this id still runs on this machine."""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


class Lock:
    """One stage at a time; a lock left by a dead process clears itself.

    The lock file holds the pid and the start time of the owner. The next run
    reads it, asks the OS whether that pid still lives, and breaks the lock when
    the owner is gone or the age passes the stage timeout.
    """

    def __init__(self, root, name: str, stale: int | None = None):
        self.path = edit_dir(root) / f".{name}.lock"
        self.name = name
        self.stale = int(stale if stale is not None else
                         os.environ.get("VFE_LOCK_STALE") or LOCK_STALE_SECONDS)
        self.owner = {"pid": os.getpid(), "started": now_iso(), "start_time": time.time()}

    def _read_owner(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig") or "{}")
            return data if isinstance(data, dict) else {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def stale_reason(self) -> str | None:
        """Why the lock may be broken, or None when the owner still works on it."""
        owner = self._read_owner()
        pid = int(owner.get("pid") or 0)
        age = time.time() - self.path.stat().st_mtime
        if pid and pid != os.getpid() and not pid_alive(pid):
            return f"owner pid {pid} is gone"
        if not pid and age >= 2:
            return f"no live owner recorded (file is {int(age)}s old, empty or corrupt)"
        if age >= self.stale * 6:  # a stage never runs this long
            return f"{int(age)}s old, past the stage timeout"
        return None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            reason = self.stale_reason()
            if reason is None:
                age = int(time.time() - self.path.stat().st_mtime)
                raise InvalidInput(
                    f"stage '{self.name}' is locked ({age}s old)",
                    fix=f"wait, run `python scripts/forge.py unlock {self.name.removeprefix('forge-')}`,"
                        f" or delete {self.path} if the previous run died",
                    doc="references/troubleshooting.md#stale-lock",
                )
            log(f"WARN breaking stale lock {self.path.resolve()}: {reason}")
            self.path.unlink(missing_ok=True)
        atomic_write_text(self.path, json.dumps({**self.owner, "name": self.name}, indent=2) + "\n")
        return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)
        return False


# --------------------------------------------------------------------------
# ffmpeg
# --------------------------------------------------------------------------
def which(cmd: str):
    return shutil.which(cmd)


def local_bin(name: str):
    """Portable tools installed user-locally under ~/.vfe/bin."""
    exe = name + (".exe" if os.name == "nt" else "")
    p = Path.home() / ".vfe" / "bin" / exe
    return str(p) if p.is_file() else None


def ffmpeg_bin() -> str:
    p = os.environ.get("VFE_FFMPEG") or which("ffmpeg") or local_bin("ffmpeg")
    if not p:
        raise MissingCapability(
            "ffmpeg not found on PATH",
            fix="Windows: winget install Gyan.FFmpeg | macOS: brew install ffmpeg | Linux: sudo apt install ffmpeg",
            doc="references/troubleshooting.md#ffmpeg",
        )
    return p


def ffprobe_bin() -> str:
    p = os.environ.get("VFE_FFPROBE") or which("ffprobe") or local_bin("ffprobe")
    if not p:
        raise MissingCapability(
            "ffprobe not found on PATH",
            fix="install a full FFmpeg build (ffprobe ships with it): brew install ffmpeg / winget install Gyan.FFmpeg",
            doc="references/troubleshooting.md#ffmpeg",
        )
    return p


def run_cmd(cmd, dry_run: bool = False, timeout: int | None = 3600, check: bool = False,
            env: dict | None = None):
    """Run an argv list (never shell=True). Returns (returncode, output)."""
    printable = " ".join(str(c) if " " not in str(c) else f'"{c}"' for c in cmd)
    if dry_run:
        log("DRY-RUN " + printable)
        return 0, ""
    log(printable if len(printable) < 400 else printable[:397] + "...")
    from _guard import heavy  # lazy: _guard imports _paths helpers at call time
    try:
        with heavy("ffmpeg"):
            proc = subprocess.run(
                [str(c) for c in cmd],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                errors="replace",
                text=True,
                env=env,
            )
    except FileNotFoundError:
        raise MissingCapability(f"executable not found: {cmd[0]}", fix="run python install/ensure.py --check")
    except subprocess.TimeoutExpired:
        raise MissingCapability(
            f"command timed out after {timeout}s: {cmd[0]}",
            fix="retry with a shorter --limit, or raise the timeout",
            doc="references/troubleshooting.md#timeouts",
        )
    out = proc.stdout or ""
    if check and proc.returncode != 0:
        raise InvalidInput(
            f"{cmd[0]} failed ({proc.returncode}): {out.strip()[-800:]}",
            fix="read the log above; run install/doctor.py to check the build",
        )
    return proc.returncode, out


def ffmpeg(args, dry_run: bool = False, timeout: int | None = 3600):
    return run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", *args], dry_run=dry_run, timeout=timeout)


def ffprobe_json(path, dry_run: bool = False) -> dict:
    cmd = [
        ffprobe_bin(), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", "--", str(path),
    ]
    rc, out = run_cmd(cmd, dry_run=dry_run)
    if dry_run:
        return {}
    if rc != 0:
        raise InvalidInput(
            f"ffprobe cannot read {path}: {out.strip()[-400:]}",
            fix="the file may be corrupt or 0 bytes; re-export it or pick another file",
            doc="references/troubleshooting.md#corrupt-input",
        )
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        raise InvalidInput(f"ffprobe returned non-JSON for {path}", fix="check the FFmpeg build")


# --------------------------------------------------------------------------
# path escaping
# --------------------------------------------------------------------------
def ff_path(p) -> Path:
    """Absolute path, safe to hand to FFmpeg as a plain argument."""
    return Path(p).expanduser().resolve()


def filter_path(p) -> str:
    """Escape a path for use inside an FFmpeg filtergraph (subtitles=, movie=...)."""
    s = ff_path(p).as_posix()
    s = s.replace("\\", "/")
    # order matters: backslash first, then quote, then the drive colon
    s = s.replace("'", r"\'")
    if len(s) > 1 and s[1] == ":":
        s = s[0] + r"\:" + s[2:]
    return f"'{s}'"



def safe_name(name: str) -> str:
    keep = "-_. "
    cleaned = "".join(ch for ch in str(name) if ch.isalnum() or ch in keep or ord(ch) > 127)
    return cleaned.strip().replace("  ", " ") or "output"


# --------------------------------------------------------------------------
# hashing
# --------------------------------------------------------------------------
def sha1_text(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def sha1_file(path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


# --------------------------------------------------------------------------
# inputs
# --------------------------------------------------------------------------
def expand_inputs(items) -> list[Path]:
    """Accept files, folders, globs and drag-dropped quoted paths."""
    out: list[Path] = []
    for raw in items:
        if raw is None:
            continue
        s = str(raw).strip().strip('"').strip("'")
        if not s:
            continue
        p = Path(s).expanduser()
        if p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_file() and child.suffix.lower() in MEDIA_EXT:
                    out.append(child.resolve())
        elif p.is_file():
            out.append(p.resolve())
        else:
            matches = sorted(Path().glob(s)) if any(c in s for c in "*?[") else []
            out.extend(m.resolve() for m in matches if m.is_file())
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    if not uniq:
        raise InvalidInput(
            "no input media found",
            fix="pass a file path, a folder, or a glob: python scripts/probe.py \"C:/clips/*.mp4\"",
        )
    return uniq


MEDIA_EXT = {
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mts", ".m2ts",
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".opus", ".ogg",
}


def is_url(s: str) -> bool:
    return str(s).startswith(("http://", "https://"))


def next_cmd(*parts) -> str:
    rendered = []
    for part in parts:
        s = str(part)
        rendered.append(f'"{s}"' if " " in s else s)
    return " ".join(rendered)
