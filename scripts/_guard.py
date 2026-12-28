"""Resource guard: one heavy job at a time, a crash-safe lock and a memory check.

Heavy tools are ffmpeg (decode/encode/filter), the three.js render, whisper/ASR,
music synthesis and image analysis (OpenCV). On an 8 GB machine two of them at
once can exhaust RAM. This module gives every heavy call the same process-wide
lock (one holder at a time, in a fixed order: whisper -> ffmpeg -> three.js ->
image -> music), a wait loop instead of an overlap, a memory check before the
work starts, and a log line with the stage that held the lock and for how long.

The lock file lives outside the project (`~/.vfe/locks/heavy.lock`, or the path
in VFE_HEAVY_LOCK) so two runs in two project folders share it. It records the
owner pid, its process start time, the stage and the label. A lock left by a
crashed run clears itself: the next caller checks the pid through the OS and
compares the recorded process start time with the live process, so a reused pid
does not look like a live owner. If the owner is gone the lock is broken and the
break is logged.

Environment overrides:
    VFE_HEAVY_LOCK     lock file path (tests use a temp path)
    VFE_HEAVY_WAIT     max seconds to wait for a busy lock (default 3600)
    VFE_HEAVY_STALE    seconds after which a lock is treated as abandoned (3600)
    VFE_MIN_FREE_MB    minimum free RAM before a heavy step starts (default 512)
    VFE_MEM_WAIT       max seconds to wait for free RAM (default 20)
    VFE_HEAVY_STRICT   "1" = raise when RAM stays below the floor (default: warn)
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import tempfile
import threading
import time
from pathlib import Path

# The order in which heavy tools may run. They never run together: the lock
# serialises them, so the order is a queue order, not a start line.
HEAVY_ORDER = ("whisper", "ffmpeg", "three.js", "image", "music")

_STAGE: contextvars.ContextVar[str] = contextvars.ContextVar("vfe_stage", default="")
_PROJECT: contextvars.ContextVar[str] = contextvars.ContextVar("vfe_project", default="")
_HELD = {"depth": 0, "label": "", "path": None, "started": 0.0, "waited": 0.0, "mem": None}
_PROC = threading.RLock()


def _log(msg: str) -> None:
    try:
        from _contract import log as contract_log  # lazy: _paths imports this module
        contract_log(msg)
    except Exception:  # noqa: BLE001 - logging must never break the guard
        pass


def set_stage(name: str) -> None:
    """Remember which stage is running; it is written into the lock file."""
    _STAGE.set(str(name or ""))


def set_project(project) -> None:
    """Remember the active project folder so lock events land in its work folder."""
    if not project:
        _PROJECT.set("")
        return
    try:
        p = Path(project).expanduser().resolve()
        if (p / "edit").is_dir():
            _PROJECT.set(str(p))
    except OSError:
        _PROJECT.set("")


def stage_name() -> str:
    return _STAGE.get() or ""


def project_path() -> Path | None:
    p = _PROJECT.get()
    if p:
        return Path(p)
    env = os.environ.get("VFE_PROJECT")
    if env and (Path(env) / "edit").is_dir():
        return Path(env)
    try:
        cwd = Path.cwd()
        if (cwd / "edit").is_dir():
            return cwd
    except OSError:
        pass
    return None


# --------------------------------------------------------------------------
# lock file path and event log
# --------------------------------------------------------------------------
def lock_path() -> Path:
    env = os.environ.get("VFE_HEAVY_LOCK")
    if env:
        p = Path(env).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    base = Path(os.environ.get("VFE_HOME") or (Path.home() / ".vfe")) / "locks"
    try:
        base.mkdir(parents=True, exist_ok=True)
        return base / "heavy.lock"
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "vfe-locks"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback / "heavy.lock"


def _global_log() -> Path:
    return lock_path().with_name("heavy.log")


def _event(event: dict) -> None:
    """Append one JSON line to the global log and to the project's work log."""
    event = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **event}
    line = json.dumps(event, ensure_ascii=False)
    targets = [_global_log()]
    proj = project_path()
    if proj is not None:
        try:
            work = proj / "edit" / "work"
            work.mkdir(parents=True, exist_ok=True)
            targets.append(work / "heavy-lock.jsonl")
        except OSError:
            pass
    for target in targets:
        try:
            with open(target, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


# --------------------------------------------------------------------------
# process start time (stale-lock detection by pid AND start time)
# --------------------------------------------------------------------------
def _pid_alive(pid: int) -> bool:
    try:
        from _paths import pid_alive
        return bool(pid_alive(pid))
    except Exception:  # noqa: BLE001
        if not pid or pid <= 0:
            return False
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False


def process_start_time(pid: int) -> float | None:
    """Epoch seconds when this pid started, or None when it cannot be read."""
    if not pid or pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return None
            try:
                created, exited, kernel, user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
                ok = ctypes.windll.kernel32.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(exited),
                    ctypes.byref(kernel), ctypes.byref(user))
                if not ok:
                    return None
                ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
                # FILETIME is 100 ns ticks since 1601-01-01 UTC
                return ticks / 1e7 - 11644473600.0
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return None
    try:
        stat = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
        fields = stat.rsplit(")", 1)[-1].split()
        start_ticks = float(fields[19])          # field 22 of /proc/pid/stat
        hz = os.sysconf("SC_CLK_TCK")
        boot = None
        for line in Path("/proc/stat").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("btime "):
                boot = float(line.split()[1])
                break
        if boot is None:
            return None
        return boot + start_ticks / float(hz)
    except Exception:  # noqa: BLE001 - macOS has no /proc; age is the fallback
        return None


# --------------------------------------------------------------------------
# memory
# --------------------------------------------------------------------------
def memory_info() -> dict:
    """{'total_mb', 'avail_mb'} on this machine, or {} when it cannot be read."""
    try:
        import psutil  # optional
        vm = psutil.virtual_memory()
        return {"total_mb": round(vm.total / 1048576.0, 1), "avail_mb": round(vm.available / 1048576.0, 1)}
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return {"total_mb": round(status.ullTotalPhys / 1048576.0, 1),
                        "avail_mb": round(status.ullAvailPhys / 1048576.0, 1)}
        except Exception:  # noqa: BLE001
            return {}
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, rest = line.partition(":")
            if key == "MemTotal":
                info["total_mb"] = round(float(rest.split()[0]) / 1024.0, 1)
            elif key == "MemAvailable":
                info["avail_mb"] = round(float(rest.split()[0]) / 1024.0, 1)
        if "avail_mb" in info:
            return info
    except Exception:  # noqa: BLE001
        pass
    return {}


def memory_available_mb() -> float | None:
    return memory_info().get("avail_mb")


def _limits(wait, stale, min_mb, mem_wait):
    def num(env, default, value):
        try:
            return float(value if value is not None else (os.environ.get(env) or default))
        except (TypeError, ValueError):
            return float(default)

    return (num("VFE_HEAVY_WAIT", 3600, wait), num("VFE_HEAVY_STALE", 3600, stale),
            num("VFE_MIN_FREE_MB", 512, min_mb), num("VFE_MEM_WAIT", 20, mem_wait))


def low_memory(min_mb: float | None = None) -> tuple[bool, float | None, float]:
    """(is_low, avail_mb, floor_mb). Unknown memory is never treated as low."""
    floor = float(min_mb if min_mb is not None else (os.environ.get("VFE_MIN_FREE_MB") or 512))
    avail = memory_available_mb()
    return (avail is not None and avail < floor), avail, floor


class HeavyLock:
    """Context manager: hold the machine-wide heavy lock and check free RAM.

    Nested calls in one process (a stage lock around a render that itself runs
    ffmpeg) re-enter without deadlocking. Other processes wait in line, with a
    log line that names the current holder and its age.
    """

    def __init__(self, label: str, *, wait: float | None = None, stale: float | None = None,
                 min_mb: float | None = None, mem_wait: float | None = None, strict: bool = False):
        self.label = str(label or "heavy")
        self.wait, self.stale, self.min_mb, self.mem_wait = _limits(wait, stale, min_mb, mem_wait)
        self.strict = strict or os.environ.get("VFE_HEAVY_STRICT") == "1"
        self.waited = 0.0
        self.mem = None

    # -- helpers ---------------------------------------------------------
    def _read_owner(self, path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
            return data if isinstance(data, dict) else {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def _stale_reason(self, owner: dict, path: Path) -> str | None:
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            return "lock file vanished"
        pid = int(owner.get("pid") or 0)
        if not pid:
            return f"no owner pid recorded (file is {int(age)}s old)" if age >= 2 else None
        if not _pid_alive(pid):
            return f"owner pid {pid} is gone"
        recorded = owner.get("start_time")
        live = process_start_time(pid)
        if recorded is not None and live is not None:
            try:
                if abs(float(recorded) - float(live)) > 2.0:
                    return f"pid {pid} was reused (start time {float(recorded):.0f} != {float(live):.0f})"
            except (TypeError, ValueError):
                pass
        if age >= self.stale:
            return f"{int(age)}s old, past the heavy-step timeout ({int(self.stale)}s)"
        return None

    def _try_create(self, path: Path) -> bool:
        owner = {"pid": os.getpid(), "start_time": process_start_time(os.getpid()),
                 "stage": stage_name(), "label": self.label,
                 "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "epoch": round(time.time(), 3)}
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        except OSError:
            return False
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(owner, fh, ensure_ascii=False, indent=1)
                fh.write("\n")
        except OSError:
            pass
        return True

    def _memory_ok(self) -> bool:
        low, avail, floor = low_memory(self.min_mb)
        self.mem = avail
        if not low:
            return True
        _log(f"heavy: low memory {avail:.0f} MB < {floor:.0f} MB before {self.label}; waiting up to {self.mem_wait:.0f}s")
        _event({"event": "memory_wait", "label": self.label, "stage": stage_name(),
                "avail_mb": avail, "floor_mb": floor})
        deadline = time.time() + self.mem_wait
        while time.time() < deadline:
            time.sleep(min(1.0, max(0.05, deadline - time.time())))
            low, avail, _floor = low_memory(self.min_mb)
            self.mem = avail
            if not low:
                _log(f"heavy: memory free again ({avail:.0f} MB); starting {self.label}")
                return True
        _log(f"WARN heavy: memory still low ({avail:.0f} MB < {floor:.0f} MB); {self.label} continues")
        _event({"event": "memory_low", "label": self.label, "stage": stage_name(),
                "avail_mb": avail, "floor_mb": floor})
        if self.strict:
            from _contract import MissingCapability
            raise MissingCapability(
                f"not enough free memory for {self.label}: {avail:.0f} MB free, {floor:.0f} MB needed",
                fix="close other apps, or lower VFE_MIN_FREE_MB, then re-run")
        return False

    # -- context manager -------------------------------------------------
    def __enter__(self) -> "HeavyLock":
        _PROC.acquire()
        if _HELD["depth"] > 0:              # nested call in the same thread
            _HELD["depth"] += 1
            return self
        path = lock_path()
        start = time.time()
        logged_wait = False
        while True:
            if self._try_create(path):
                break
            owner = self._read_owner(path)
            reason = self._stale_reason(owner, path)
            if reason:
                _log(f"WARN heavy: breaking stale lock {path}: {reason}")
                _event({"event": "stale_break", "lock": str(path), "reason": reason,
                        "owner": owner.get("pid"), "label": self.label, "stage": stage_name()})
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            age = int(time.time() - float(owner.get("epoch") or time.time()))
            if not logged_wait:
                logged_wait = True
                _log(f"heavy: waiting for {self.label}; {owner.get('label') or '?'} "
                     f"(stage {owner.get('stage') or '?'}, pid {owner.get('pid')}) holds the lock for {age}s")
                _event({"event": "wait", "label": self.label, "stage": stage_name(),
                        "holder_label": owner.get("label"), "holder_stage": owner.get("stage"),
                        "holder_pid": owner.get("pid"), "holder_age_s": age})
            waited = time.time() - start
            if waited > self.wait:
                _PROC.release()
                from _contract import SkillError
                raise SkillError(
                    f"heavy lock is busy after {int(waited)}s: {owner.get('label') or '?'} "
                    f"(stage {owner.get('stage') or '?'}, pid {owner.get('pid')}) holds it",
                    fix=f"wait for that stage to finish, or delete {path} if its process is gone")
            if age and age % 15 == 0 and int(waited) % 15 == 0:
                _log(f"heavy: still waiting for {self.label} ({int(waited)}s); holder {owner.get('label')}")
            time.sleep(0.25)
        self.waited = round(time.time() - start, 3)
        _HELD.update({"depth": 1, "label": self.label, "path": path,
                      "started": time.time(), "waited": self.waited, "mem": None})
        _log(f"heavy: {self.label} holds the lock (stage {stage_name() or '?'}, pid {os.getpid()})"
             + (f" after {self.waited:.1f}s wait" if self.waited >= 0.2 else ""))
        _event({"event": "acquire", "label": self.label, "stage": stage_name(),
                "pid": os.getpid(), "waited_s": self.waited, "order": list(HEAVY_ORDER)})
        self._memory_ok()
        _HELD["mem"] = self.mem
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if _HELD["depth"] > 1:
            _HELD["depth"] -= 1
            _PROC.release()
            return False
        held = round(time.time() - float(_HELD.get("started") or time.time()), 3)
        path = _HELD.get("path")
        if path:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass
        _log(f"heavy: {self.label} released the lock after {held:.1f}s")
        _event({"event": "release", "label": self.label, "stage": stage_name(),
                "pid": os.getpid(), "held_s": held, "waited_s": self.waited,
                "avail_mb": _HELD.get("mem")})
        _HELD.update({"depth": 0, "label": "", "path": None, "started": 0.0, "waited": 0.0, "mem": None})
        _PROC.release()
        return False


def heavy(label: str, **kwargs) -> HeavyLock:
    """Shorthand: `with heavy('ffmpeg'): ...`."""
    return HeavyLock(label, **kwargs)


def heavy_step(label: str):
    """Decorator: run the whole function while holding one heavy lock (and RAM check)."""
    import functools

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            with HeavyLock(label):
                return fn(*args, **kwargs)
        return wrapper
    return deco


@contextlib.contextmanager
def held(label: str = "inspect"):
    """Yield the current lock state (used by tests and diagnostics)."""
    yield dict(_HELD)


def lock_events(root=None, limit: int = 50) -> list:
    """Recent lock events from the project's work log (or the global log)."""
    paths = []
    if root is not None:
        paths.append(Path(root) / "edit" / "work" / "heavy-lock.jsonl")
    paths.append(_global_log())
    for p in paths:
        if p.is_file():
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
            out = []
            for line in lines:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            return out
    return []
