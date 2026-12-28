"""JSON envelope, exit codes and error objects for every video-vfx-editor script.

Contract (BUILD-PROMPT 4.1 / 4.2): every script accepts ``--json`` and prints
exactly one JSON object on stdout. Human logs go to stderr only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path

_SECRET_ENV_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.I)
_MASK_PATTERNS = (
    (re.compile(r"(?i)((?:api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|key)=)[^&\s\"']+"), r"\1***"),
    (re.compile(r"(?i)(authorization:\s*(?:bearer|client-id|token)\s+)[^\s\"']+"), r"\1***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}"), r"\1***"),
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{8,}\b"), "***"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "***"),
)


def mask_secrets(value):
    """Hide API keys and tokens: env values and key-like patterns become ***."""
    if isinstance(value, dict):
        return {k: mask_secrets(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_secrets(v) for v in value]
    if not isinstance(value, str) or not value:
        return value
    out = value
    for name, val in list(os.environ.items()):
        if _SECRET_ENV_RE.search(name) and val and len(val) >= 6 and not name.startswith("VFE_"):
            if val in out:
                out = out.replace(val, "***")
            try:
                from urllib.parse import quote
                enc = quote(val, safe="")
                if enc != val and enc in out:
                    out = out.replace(enc, "***")
            except Exception:  # noqa: BLE001 - masking must never fail
                pass
    for rx, repl in _MASK_PATTERNS:
        out = rx.sub(repl, out)
    return out

EXIT_OK = 0
EXIT_WARN = 2
EXIT_FAILED_CHECK = 3
EXIT_NEEDS_INPUT = 4
EXIT_MISSING_CAP = 5
EXIT_INVALID_INPUT = 6

TROUBLESHOOTING = "references/troubleshooting.md"


class SkillError(Exception):
    """Base class for every error that reaches the user."""

    kind = "internal_error"
    exit_code = EXIT_FAILED_CHECK
    retryable = False
    doc = TROUBLESHOOTING

    def __init__(self, detail, fix=None, doc=None, retryable=None):
        super().__init__(detail)
        self.detail = str(detail)
        self.fix = fix
        if doc is not None:
            self.doc = doc
        if retryable is not None:
            self.retryable = retryable

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "detail": mask_secrets(self.detail),
            "fix": mask_secrets(self.fix),
            "doc": self.doc,
            "retryable": self.retryable,
        }


class MissingCapability(SkillError):
    kind = "missing_capability"
    exit_code = EXIT_MISSING_CAP


class InvalidInput(SkillError):
    kind = "invalid_input"
    exit_code = EXIT_INVALID_INPUT


class FailedCheck(SkillError):
    kind = "failed_check"
    exit_code = EXIT_FAILED_CHECK


class NeedsUserInput(SkillError):
    kind = "needs_user_input"
    exit_code = EXIT_NEEDS_INPUT


def log(msg: str) -> None:
    """Human-readable log line, always on stderr."""
    print(f"[vfe] {mask_secrets(msg)}", file=sys.stderr, flush=True)


def add_common(parser: argparse.ArgumentParser, device: bool = True) -> None:
    parser.add_argument("--json", action="store_true", help="emit one JSON object on stdout")
    parser.add_argument("--dry-run", action="store_true", help="print commands, render nothing")
    parser.add_argument("--project", default=None, help="project root (default: auto-detect)")
    if device:
        parser.add_argument(
            "--device",
            default=os.environ.get("VFE_DEVICE", "auto"),
            choices=["auto", "cpu", "cuda", "mps"],
            help="compute device policy (default: auto)",
        )


def _stringify(value):
    if isinstance(value, dict):
        return {k: _stringify(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_stringify(v) for v in value]
    return value


_PATH_KEYS = {
    "path", "file", "meta", "summary", "profile", "output", "artifact", "artifacts",
    "source", "source_file", "source_path", "frame", "frames", "profile_file",
    "summary_file", "files", "dir", "folder", "manifest", "credits", "log", "report",
    "storyboard", "captions", "final", "final_video",
}
_REL_TOP_DIRS = {"edit", "scripts", "styles", "tests", "assets", "references", "packs",
                 "install", "evals", "motion3d", "node_modules", ".claude-plugin"}
_OPAQUE_KEYS = {"fix", "fixes", "detail", "target", "next", "doc", "error", "title",
                "message", "summary_text", "text"}


def _looks_like_path(value: str) -> bool:
    s = str(value or "").strip()
    if not s or s.startswith(("<", "http://", "https://", "data:")):
        return False
    if re.match(r"^[A-Za-z]:[\\/]", s) or s.startswith(("\\\\", "/")):
        return True
    if any(c in s for c in "/\\"):
        parts = re.split(r"[\\/]", s)
        if parts[0].lower() in _REL_TOP_DIRS:
            return True
        name = parts[-1]
        if " " not in name and re.search(r"\.[A-Za-z0-9]{1,6}$", name):
            return True
    return False


def _abs_path_field(root, value, key: str = ""):
    from _paths import full_path
    if isinstance(value, str):
        if not value:
            return value
        if key == "source" and not _looks_like_path(value):
            return value
        return full_path(root, value)
    if isinstance(value, list):
        return [_abs_path_field(root, v, key) for v in value]
    if isinstance(value, dict):
        return _abs_output(root, value)
    if isinstance(value, Path):
        return full_path(root, value)
    return value


def _abs_output(root, value):
    from _paths import full_path
    if isinstance(value, str):
        return full_path(root, value) if _looks_like_path(value) else value
    if isinstance(value, list):
        return [_abs_output(root, v) for v in value]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in _PATH_KEYS:
                out[k] = _abs_path_field(root, v, k)
            elif k in _OPAQUE_KEYS:
                out[k] = v
            else:
                out[k] = _abs_output(root, v)
        return out
    if isinstance(value, Path):
        return full_path(root, value)
    return value


class StageRun:
    """Context manager that owns the envelope and the process exit code."""

    def __init__(self, stage_name: str, args=None):
        self.stage_name = stage_name
        self.args = args
        self.json_mode = bool(getattr(args, "json", False))
        self.dry_run = bool(getattr(args, "dry_run", False))
        pref = getattr(args, "device", None) or os.environ.get("VFE_DEVICE", "auto")
        self.device = "auto" if pref == "auto" else pref
        self.status = "ok"
        self.output = None
        self.artifacts = []
        self.checks = []
        self.next_cmd = None
        self.error = None
        self.quiet = False
        self._started = time.time()
        self._explicit = False

    # --- checks -----------------------------------------------------
    def add_check(self, cid: str, status: str, value=None, target=None) -> None:
        if status not in ("pass", "warn", "fail"):
            raise ValueError(f"bad check status {status!r}")
        self.checks.append(
            {"id": cid, "status": status, "value": value, "target": target}
        )
        if status == "fail":
            self.status = "fail"
        elif status == "warn" and self.status == "ok":
            self.status = "warn"

    # --- results ----------------------------------------------------
    def ok(self, output=None, artifacts=None, next_cmd=None, checks=None) -> "StageRun":
        self.output = output
        if artifacts is not None:
            self.artifacts = list(artifacts)
        if next_cmd is not None:
            self.next_cmd = next_cmd
        if checks:
            for c in checks:
                self.add_check(c["id"], c["status"], c.get("value"), c.get("target"))
        self._explicit = True
        return self

    def warn(self, msg: str) -> None:
        log("WARN " + msg)
        if self.status == "ok":
            self.status = "warn"

    def fail(self, error: SkillError):
        self.error = error
        self.status = "fail" if error.kind != "needs_user_input" else "needs_user_input"
        self._explicit = True
        return self

    @property
    def exit_code(self) -> int:
        if self.error is not None:
            return self.error.exit_code
        if self.status == "warn":
            return EXIT_WARN
        if self.status == "fail":
            return EXIT_FAILED_CHECK
        return EXIT_OK

    def _root_for_paths(self) -> Path:
        try:
            from _paths import project_root
            return Path(project_root(getattr(self.args, "project", None)))
        except Exception:  # noqa: BLE001 - an envelope must still print
            return Path.cwd().resolve()

    def envelope(self) -> dict:
        from _paths import full_path
        root = self._root_for_paths()
        err = self.error.as_dict() if self.error else None
        if err is None and self.status == "fail" and self.checks:
            bad = [c for c in self.checks if c["status"] == "fail"]
            if bad:
                err = {
                    "kind": "failed_check",
                    "detail": f"{bad[0]['id']} failed (value={bad[0]['value']!r}, target={bad[0]['target']!r})",
                    "fix": f"run python scripts/check.py <file> --json and read {TROUBLESHOOTING}",
                    "doc": TROUBLESHOOTING,
                    "retryable": True,
                }
        artifacts = [full_path(root, a) if isinstance(a, (str, Path)) and str(a) else a
                     for a in self.artifacts]
        return _stringify(
            {
                "status": self.status,
                "stage": self.stage_name,
                "output": _abs_output(root, self.output),
                "artifacts": artifacts,
                "checks": self.checks,
                "next": self.next_cmd,
                "error": err,
                "device": self.device,
                "duration_ms": int((time.time() - self._started) * 1000),
            }
        )

    def _print(self) -> None:
        env = self.envelope()
        if self.json_mode:
            sys.stdout.write(json.dumps(env, ensure_ascii=False) + "\n")
        else:
            head = f"{env['status'].upper()} {env['stage']}"
            if env["output"]:
                head += f" -> {env['output']}"
            print(head)
            for c in env["checks"]:
                print(f"  {c['status'].upper():4} {c['id']}: {c['value']} (target {c['target']})")
            if env["error"]:
                print(f"  error: {env['error']['detail']}")
                if env["error"].get("fix"):
                    print(f"  fix:   {env['error']['fix']}")
            if env["next"]:
                print(f"  next:  {env['next']}")
        sys.stdout.flush()

    def __enter__(self) -> "StageRun":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is not None:
            if isinstance(exc, SkillError):
                self.error = exc
                self.status = "fail" if exc.kind != "needs_user_input" else "needs_user_input"
            elif isinstance(exc, (KeyboardInterrupt, SystemExit)):
                return False
            else:
                detail = mask_secrets(f"unexpected error: {exc_type.__name__}: {exc}")
                if os.environ.get("VFE_DEBUG") == "1":
                    log("".join(traceback.format_exception(exc_type, exc, tb)))
                else:
                    log(f"ERROR {detail} (set VFE_DEBUG=1 to see the traceback)")
                self.error = SkillError(
                    detail,
                    fix="re-run the same command; if it fails again set VFE_DEBUG=1 and read the stderr log",
                    retryable=True,
                )
                self.status = "fail"
        if not self.quiet:
            self._print()
        # Swallow the exception (the envelope carries it) but keep the exit code honest.
        if self.exit_code:
            raise SystemExit(self.exit_code)
        return True


def stage(name: str, args=None) -> StageRun:
    try:
        from _guard import set_project, set_stage
        set_stage(name)
        set_project(getattr(args, "project", None))
    except Exception:  # noqa: BLE001 - the guard must never stop a stage
        pass
    return StageRun(name, args)


def need(value, message: str, fix: str | None = None):
    """Raise InvalidInput when a required value is missing."""
    if value is None or value == "":
        raise InvalidInput(message, fix=fix)
    return value

