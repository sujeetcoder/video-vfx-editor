#!/usr/bin/env python3
"""Local edit panel: storyboard + captions in the browser, then Render.

    python scripts/panel.py --project .            # opens http://127.0.0.1:<free port>/
    python scripts/panel.py --project . --no-browser

Local only, bound to 127.0.0.1, no login, Python stdlib only. The page edits
the same files as the command line (edit/work/storyboard/storyboard.txt and
edit/work/review/captions.txt), validates with the same parsers, and the
Render button runs the same `forge.py render` command in the background.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import InvalidInput, SkillError, add_common, log, mask_secrets  # noqa: E402
from _robust import read_text_checked  # noqa: E402
from _paths import ensure_edit, full_path, project_root, save_state  # noqa: E402
from _review import format_row as rv_format_row  # noqa: E402
from _review import parse_review  # noqa: E402
from _storyboard import (CARD_KINDS, format_row as sb_format_row,  # noqa: E402
                         format_time as sb_time, load_storyboard, parse_storyboard)
from caption import srt_ts  # noqa: E402
from _profile import list_profiles  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
HTML_PATH = Path(__file__).resolve().parent / "_panel.html"
STAGE_RE = re.compile(r"^\[vfe\] RUN (\w+):")
KEEP_IDS = ("sfx", "music")


class Busy(Exception):
    """A job is already running."""


def _error_payload(exc) -> dict:
    return {"detail": getattr(exc, "detail", str(exc)), "fix": getattr(exc, "fix", None)}


# --------------------------------------------------------------------------
# file edits: the same parsers as `forge render` decide what is valid
# --------------------------------------------------------------------------
def _row_line_indexes(lines: list) -> list:
    """Physical line index of every data row, in file order."""
    out = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s or s.startswith("#") or (s.startswith("[") and s.endswith("]")):
            continue
        out.append(i)
    return out


def _invalidate_from(panel: "Panel", from_stage: str) -> list:
    """Mark stages from `from_stage` on as pending so `forge render` picks the edit up.

    A saved storyboard edit must reach the picture, and a saved caption edit must be
    burned again even when an older final video already exists.
    """
    from forge import EDIT_STAGES  # noqa: E402 - local helper, one stage order
    state = panel.state()
    if state.get("job") == "clip" or from_stage not in EDIT_STAGES:
        return []
    cleared = []
    for name in EDIT_STAGES[EDIT_STAGES.index(from_stage):]:
        if name in (state.get("stages") or {}):
            state["stages"].pop(name, None)
            cleared.append(name)
        if name in (state.get("artifacts") or {}):
            state["artifacts"].pop(name, None)
    if cleared:
        save_state(panel.root, state)
        log(f"panel: marked {len(cleared)} stage(s) from '{from_stage}' for re-render")
    return cleared


def apply_storyboard_updates(panel: "Panel", updates: dict) -> dict:
    state = panel.state()
    art = state.get("artifacts") or {}
    raw = art.get("storyboard")
    path = Path(full_path(panel.root, raw)) if raw else None
    if not path or not path.is_file():
        raise InvalidInput("no storyboard file yet",
                           fix="run: python scripts/forge.py plan --json  (or finish the analysis first)")
    text = read_text_checked(path, "storyboard file")
    rows = parse_storyboard(text)          # same rules as the render
    by_id = {r["id"]: r for r in rows}
    for rid in updates:
        if rid not in by_id:
            raise InvalidInput(f"storyboard row '{rid}' is not in the file",
                               fix="reload the page; the storyboard may have changed")
    lines = text.splitlines()
    idxs = _row_line_indexes(lines)
    out_lines = list(lines)
    for i, r in enumerate(rows):
        up = updates.get(r["id"])
        if not up:
            continue
        keep_raw = str(up.get("keep", "yes" if r["keep"] else "no")).strip()
        start_raw = str(up.get("start", sb_time(r["start"]))).strip() or "-"
        end_raw = str(up.get("end", sb_time(r["end"]))).strip() or "-"
        text_raw = str(up.get("text", r["text"])).strip()
        out_lines[idxs[i]] = f"{r['id']} | {start_raw} | {end_raw} | {keep_raw} | {r['kind']} | {text_raw}"
    candidate = "\n".join(out_lines) + "\n"
    parsed = parse_storyboard(candidate)   # bad time / bad keep / empty card stop here, with the line
    di = 0
    for i in idxs:
        r = parsed[di]
        di += 1
        if r["id"] in updates:
            out_lines[i] = sb_format_row(r["id"], r["start"], r["end"], r["keep"], r["kind"], r["text"])
    final_text = "\n".join(out_lines) + "\n"
    parse_storyboard(final_text)
    path.write_text(final_text, encoding="utf-8", newline="\n")
    _invalidate_from(panel, "broll")      # b-roll, cards, mix and picture read the storyboard
    return {"rows": storyboard_rows(panel)["rows"], "text": final_text}


def storyboard_rows(panel: "Panel") -> dict:
    state = panel.state()
    art = state.get("artifacts") or {}
    raw = art.get("storyboard")
    path = Path(full_path(panel.root, raw)) if raw else None
    out = {"path": str(path) if path else None, "exists": False, "rows": [], "error": None}
    if not path or not path.is_file():
        return out
    out["exists"] = True
    try:
        rows = parse_storyboard(read_text_checked(path, "storyboard file"))
        data = panel.storyboard_data()
    except SkillError as exc:
        out["error"] = _error_payload(exc)
        return out
    three_ids = {t.get("id") for t in (data.get("three_d") or [])}
    tr_ids = {t.get("id") for t in (data.get("transitions") or [])}
    for r in rows:
        kind = r["kind"]
        can_text = kind in CARD_KINDS
        can_time = kind in CARD_KINDS
        can_keep = (kind == "broll" or kind in CARD_KINDS or r["id"] in three_ids
                    or r["id"] in KEEP_IDS)
        if r["id"] == "captions":
            group = "Caption style"
        elif r["id"] in three_ids:
            group = "3D card"
        elif kind in CARD_KINDS:
            group = "Motion cards"
        elif kind == "broll":
            group = "B-roll"
        elif kind in ("cut", "punch-in"):
            group = "Cuts and punch-ins"
        elif r["id"] in tr_ids:
            group = "Transitions"
        elif r["id"] in KEEP_IDS:
            group = "Sound"
        else:
            group = "Other"
        out["rows"].append({**r, "start": sb_time(r["start"]), "end": sb_time(r["end"]),
                            "group": group, "can_keep": can_keep, "can_text": can_text,
                            "can_time": can_time})
    return out


def apply_caption_updates(panel: "Panel", updates: list) -> dict:
    state = panel.state()
    art = state.get("artifacts") or {}
    raw = art.get("captions")
    path = Path(full_path(panel.root, raw)) if raw else None
    if not path or not path.is_file():
        raise InvalidInput("no caption review file yet",
                           fix="press Make captions first (python scripts/forge.py captions --json)")
    text = read_text_checked(path, "caption review file")
    rows = parse_review(text)              # same rules as `forge render`
    lines = text.splitlines()
    idxs = _row_line_indexes(lines)
    if len(idxs) != len(rows):
        raise InvalidInput("caption review file rows do not line up",
                           fix="re-run: python scripts/forge.py captions --json")
    ups = {}
    for up in updates or []:
        try:
            i = int(up.get("index"))
        except (TypeError, ValueError):
            raise InvalidInput("caption update has no row index", fix="reload the page and try again")
        if i < 0 or i >= len(rows):
            raise InvalidInput(f"caption row {i} is not in the review file",
                               fix=f"reload the page; the file has {len(rows)} rows")
        ups[i] = up
    out_lines = list(lines)
    for i, up in ups.items():
        r = rows[i]
        start_raw = str(up.get("start", srt_ts(r["s"]))).strip()
        end_raw = str(up.get("end", srt_ts(r["e"]))).strip()
        body = str(up.get("text", r["text"])).strip()
        out_lines[idxs[i]] = f"{start_raw} --> {end_raw} | {body}".rstrip()
    candidate = "\n".join(out_lines) + "\n"
    parsed = parse_review(candidate)       # bad time / end before start stop here, with the line
    for i in ups:
        r = parsed[i]
        out_lines[idxs[i]] = rv_format_row(r["s"], r["e"], r["text"])
    final_text = "\n".join(out_lines) + "\n"
    parse_review(final_text)
    path.write_text(final_text, encoding="utf-8", newline="\n")
    _invalidate_from(panel, "review")     # apply the edit, burn, mix, export, check again
    return {"rows": caption_rows(panel)["rows"], "text": final_text}


def caption_rows(panel: "Panel") -> dict:
    state = panel.state()
    art = state.get("artifacts") or {}
    raw = art.get("captions")
    path = Path(full_path(panel.root, raw)) if raw else None
    out = {"path": str(path) if path else None, "exists": False, "rows": [], "error": None}
    if not path or not path.is_file():
        return out
    out["exists"] = True
    try:
        rows = parse_review(read_text_checked(path, "caption review file"))
    except SkillError as exc:
        out["error"] = _error_payload(exc)
        return out
    for i, r in enumerate(rows):
        out["rows"].append({"index": i, "line_no": r["line_no"], "start": srt_ts(r["s"]),
                            "end": srt_ts(r["e"]), "text": r["text"], "drop": r["drop"]})
    return out


# --------------------------------------------------------------------------
# the panel and its single background job
# --------------------------------------------------------------------------
class Panel:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._tail: deque = deque(maxlen=80)
        self.job = {"running": False, "kind": None, "status": "idle", "stage": None,
                    "started": None, "ended": None, "exit_code": None, "failed_gates": [],
                    "warn_gates": [], "final_video": None, "error": None}

    def state(self) -> dict:
        return ensure_edit(self.root)

    def storyboard_data(self) -> dict:
        art = self.state().get("artifacts") or {}
        path = art.get("storyboard")
        if not path:
            return {}
        data_path = Path(path).with_name("storyboard-data.json")
        if not data_path.is_file():
            return {}
        try:
            return json.loads(data_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - a broken sidecar only hides card types
            return {}

    def final_video(self):
        art = self.state().get("artifacts") or {}
        for key in ("check", "export"):
            p = art.get(key)
            if p:
                full = full_path(self.root, p)
                if Path(full).is_file():
                    return full
        return None

    def validate_ready(self) -> None:
        """Same checks the render needs: storyboard present and every row valid."""
        if self.job.get("running"):
            raise Busy("a render is already running")
        load_storyboard(self.root, self.state(), required=True)
        art = self.state().get("artifacts") or {}
        if art.get("captions") and Path(art["captions"]).is_file():
            parse_review(Path(art["captions"]).read_text(encoding="utf-8-sig"))

    def start_job(self, kind: str) -> dict:
        with self._lock:
            if self.job.get("running"):
                raise Busy("a render is already running")
            cmd = ["render" if kind == "render" else "captions"]
            argv = [sys.executable, str(REPO / "scripts" / "forge.py"), *cmd,
                    "--project", str(self.root), "--json"]
            self._tail.clear()
            self.job = {"running": True, "kind": kind, "status": "running", "stage": None,
                        "started": time.time(), "ended": None, "exit_code": None,
                        "failed_gates": [], "warn_gates": [], "final_video": None, "error": None}
            t = threading.Thread(target=self._run, args=(argv,), daemon=True)
            t.start()
        return {"ok": True, "kind": kind}

    def _run(self, argv: list) -> None:
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        payload = {}
        rc = -1
        try:
            proc = subprocess.Popen(argv, cwd=str(REPO), stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                    errors="replace", bufsize=1, env=env)
            for raw in proc.stdout:
                line = raw.rstrip("\r\n")
                self._tail.append(line)
                m = STAGE_RE.match(line)
                if m:
                    with self._lock:
                        self.job["stage"] = m.group(1)
                s = line.strip()
                if s.startswith("{") and '"status"' in s:
                    try:
                        payload = json.loads(s)
                    except json.JSONDecodeError:
                        pass
                if len(self._tail) > 80:
                    self._tail = deque(list(self._tail)[-80:], maxlen=80)
            rc = proc.wait()
        except Exception as exc:  # noqa: BLE001 - a broken launch is shown on the page
            payload = {"status": "fail", "error": {"detail": str(exc), "fix": "run the command in a terminal"}}
        final = self.final_video()
        gates = {}
        if final:
            gates_path = Path(final).with_name("check.json")
            if gates_path.is_file():
                try:
                    gates = json.loads(gates_path.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    gates = {}
        checks = gates.get("checks") or []
        failed = [{"id": g.get("id"), "status": g.get("status"), "value": _short(g.get("value")),
                   "target": g.get("target"), "fix": g.get("fix")}
                  for g in checks if g.get("status") == "fail"]
        warns = [{"id": g.get("id"), "status": g.get("status"), "value": _short(g.get("value")),
                  "target": g.get("target")} for g in checks if g.get("status") == "warn"]
        status = "ok" if rc == 0 else "failed"
        err = None
        if rc != 0:
            e = payload.get("error") if isinstance(payload, dict) else None
            err = {"detail": (e or {}).get("detail") or f"forge exited with code {rc}",
                   "fix": (e or {}).get("fix")}
        elif isinstance(payload, dict) and payload.get("status") == "fail":
            e = payload.get("error") or {}
            status, err = "failed", {"detail": e.get("detail") or "render failed", "fix": e.get("fix")}
        with self._lock:
            self.job.update({"running": False, "status": status, "exit_code": rc,
                             "ended": time.time(), "failed_gates": failed, "warn_gates": warns,
                             "final_video": final if status == "ok" else None, "error": err})

    def snapshot(self, base_url: str | None = None) -> dict:
        state = self.state()
        params = state.get("params") or {}
        with self._lock:
            job = dict(self.job)
            if job.get("error"):
                job["error"] = mask_secrets(job["error"])
            job["tail"] = [mask_secrets(ln) for ln in list(self._tail)[-25:]]
            if job.get("running") and job.get("started"):
                job["elapsed_s"] = round(time.time() - float(job["started"]), 1)
        final = self.final_video()
        base = (base_url or "").rstrip("/")
        return {
            "project": full_path(self.root, "."), "run_id": state.get("run_id"),
            "job_type": state.get("job"),
            "profile": params.get("profile"), "profiles": list_profiles(),
            "stage": state.get("stage"),
            "storyboard": storyboard_rows(self),
            "captions": caption_rows(self),
            "final_video": {"path": final, "exists": bool(final),
                            "url": f"{base}/media/final" if final else None},
            "job": job,
        }


def _short(value, limit: int = 160) -> str:
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return s if len(s) <= limit else s[:limit - 1] + "…"


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "VFE-Panel/1.0"
    panel: Panel = None  # set by make_server

    def log_message(self, fmt, *args):  # keep the console quiet
        log(f"panel: {self.address_string()} {fmt % args}")

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj: dict):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _err(self, code: int, exc):
        self._json(code, {"error": _error_payload(exc)})

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        if n > 2_000_000:
            raise InvalidInput("request body is too big", fix="save fewer rows at once")
        raw = self.rfile.read(n)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidInput(f"request body is not valid JSON: {exc}", fix="reload the page and try again")
        if not isinstance(obj, dict):
            raise InvalidInput("request body must be a JSON object", fix="reload the page and try again")
        return obj

    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        try:
            if url.path in ("/", "/index.html"):
                html = HTML_PATH.read_bytes()
                self._send(200, html, "text/html; charset=utf-8")
            elif url.path == "/api/state":
                host = self.headers.get("Host") or f"127.0.0.1:{self.server.server_port}"
                self._json(200, self.panel.snapshot(base_url=f"http://{host}"))
            elif url.path == "/media/final":
                self._media(url)
            elif url.path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            else:
                self._json(404, {"error": {"detail": f"no page at {url.path}", "fix": None}})
        except InvalidInput as exc:
            self._err(400, exc)
        except Exception as exc:  # noqa: BLE001
            self._err(500, exc)

    def do_POST(self):  # noqa: N802
        self._write_route()

    def do_PUT(self):  # noqa: N802
        self._write_route()

    def _write_route(self):
        url = urlparse(self.path)
        try:
            if url.path == "/api/storyboard":
                body = self._body()
                updates = body.get("updates")
                if not isinstance(updates, dict) or not updates:
                    raise InvalidInput("no storyboard changes in the request",
                                       fix="change a keep or text field first, then press Save")
                res = apply_storyboard_updates(self.panel, updates)
                res["ok"] = True
                self._json(200, res)
            elif url.path == "/api/captions":
                body = self._body()
                updates = body.get("updates")
                if not isinstance(updates, list) or not updates:
                    raise InvalidInput("no caption changes in the request",
                                       fix="change a caption text or time first, then press Save")
                res = apply_caption_updates(self.panel, updates)
                res["ok"] = True
                self._json(200, res)
            elif url.path == "/api/captions/make":
                self.panel.start_job("captions")
                self._json(200, {"ok": True, "kind": "captions"})
            elif url.path == "/api/render":
                self.panel.validate_ready()
                self.panel.start_job("render")
                self._json(200, {"ok": True, "kind": "render"})
            else:
                self._json(404, {"error": {"detail": f"no endpoint at {url.path}", "fix": None}})
        except Busy as exc:
            self._json(409, {"error": {"detail": str(exc),
                                       "fix": "wait for the running job to finish; the button unlocks by itself"}})
        except SkillError as exc:
            self._err(400, exc)
        except InvalidInput as exc:
            self._err(400, exc)
        except Exception as exc:  # noqa: BLE001
            self._err(500, exc)

    def _media(self, url):
        final = self.panel.final_video()
        if not final or not Path(final).is_file():
            raise InvalidInput("no rendered video yet",
                               fix="press Render final video first, or run: python scripts/forge.py render --json")
        path = Path(final)
        size = path.stat().st_size
        download = "download" in parse_qs(url.query)
        disp = "attachment" if download else "inline"
        headers = {"Content-Disposition": f'{disp}; filename="{path.name}"',
                   "Accept-Ranges": "bytes"}
        mime = "video/mp4" if path.suffix.lower() == ".mp4" else "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            try:
                start = int(a) if a else 0
                end = int(b) if b else size - 1
            except ValueError:
                start, end = 0, size - 1
            start = max(0, min(start, size - 1))
            end = max(start, min(end, size - 1))
            code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = fh.read(min(1 << 16, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


def make_server(root, port: int = 0):
    """(server, panel) on 127.0.0.1; port 0 picks a free port."""
    panel = Panel(Path(root).expanduser().resolve())

    class Bound(Handler):
        pass

    Bound.panel = panel
    server = ThreadingHTTPServer(("127.0.0.1", int(port)), Bound)
    server.daemon_threads = True
    return server, panel


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Local edit panel: storyboard, captions, Render button")
    add_common(parser)
    parser.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: a free port)")
    parser.add_argument("--no-browser", action="store_true", help="do not open the default browser")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    server, _panel = make_server(root, args.port)
    host, port = server.server_address[:2]
    url = f"http://{host}:{port}/"
    if args.json:
        print(json.dumps({"status": "ok", "stage": "panel", "url": url, "project": str(root)}), flush=True)
    else:
        print(f"edit panel: {url}", flush=True)
        print(f"project:    {root}", flush=True)
        print("press Ctrl+C to stop the panel", flush=True)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - a headless machine still gets the URL
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
