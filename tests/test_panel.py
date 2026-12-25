"""Phase 6: the local edit panel (scripts/panel.py) and its HTTP endpoints."""
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import panel as panel_mod  # noqa: E402
from _paths import new_state, save_state  # noqa: E402
from _review import HEADER as REVIEW_HEADER  # noqa: E402
from _review import parse_review  # noqa: E402
from _storyboard import parse_storyboard  # noqa: E402

SAMPLE = """# Storyboard - test. This is the edit plan for the render.
# One row per item:  id | start | end | keep | kind | text

[3d card]
3d-1 | 00:01:13,680 | 00:01:16,380 | yes | end-card | 3D on with three.js; set keep to no to turn it off

[motion cards]
card-1 | 00:01:13,680 | 00:01:16,380 | yes | end-card | Old card text

[b-roll]
broll-1 | 00:00:27,120 | 00:00:31,120 | yes | broll | query: crowd; asset: A (http://x); credit: C

[cuts and punch-ins]
cut-1 | 00:00:01,000 | 00:00:02,000 | yes | cut | shot 1 of 2
punch-1 | 00:00:02,000 | - | yes | punch-in | scale 1.1x

[transitions]
tr-1 | 00:00:02,000 | 00:00:02,600 | yes | slide | slide 0.6s

[caption style]
captions | - | - | yes | captions | word-by-word, 1 word, yellow

[sound]
music | - | - | yes | music | no music bed
sfx | - | - | yes | sfx | 2 effect(s) planned
"""

REVIEW = "\n".join(REVIEW_HEADER + [
    "",
    "00:00:00,000 --> 00:00:00,800 | पहली लाइन",
    "00:00:00,800 --> 00:00:02,000 | second line",
]) + "\n"


class Box:
    pass


def _project(tmp_path, sb_text=SAMPLE, review_text=REVIEW, with_review=True, with_storyboard=True):
    root = tmp_path / "proj"
    ed = root / "edit"
    ed.mkdir(parents=True)
    st = new_state(run_id="run-test", job="edit")
    st["params"] = {"profile": "test"}
    sb = ed / "work/storyboard/storyboard.txt"
    sb.parent.mkdir(parents=True)
    if with_storyboard:
        sb.write_text(sb_text, encoding="utf-8", newline="\n")
    (sb.with_name("storyboard-data.json")).write_text(json.dumps(
        {"three_d": [{"id": "3d-1"}], "transitions": [{"id": "tr-1"}]}), encoding="utf-8")
    rv = ed / "work/review/captions.txt"
    rv.parent.mkdir(parents=True)
    if with_review:
        rv.write_text(review_text, encoding="utf-8", newline="\n")
    final = ed / "out/run-test/audio-youtube.mp4"
    final.parent.mkdir(parents=True)
    final.write_bytes(bytes(range(256)) * 8)
    st["artifacts"] = {"storyboard": str(sb), "captions": str(rv), "check": str(final)}
    st["stage"] = "review"
    save_state(root, st)
    return root, sb, rv, final


def _http(base, method, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return r.status, dict(r.headers), raw
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, dict(e.headers), raw


def _json(base, method, path, body=None):
    code, _h, raw = _http(base, method, path, body)
    return code, json.loads(raw.decode("utf-8"))


@pytest.fixture
def srv(tmp_path):
    root, sb, rv, final = _project(tmp_path)
    server, panel = panel_mod.make_server(root, 0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    box = Box()
    box.base = f"http://127.0.0.1:{server.server_address[1]}"
    box.root, box.sb, box.rv, box.final = root, sb, rv, final
    box.panel, box.server = panel, server
    yield box
    server.shutdown()
    server.server_close()


def test_panel_page_and_state(srv):
    code, headers, raw = _http(srv.base, "GET", "/")
    html = raw.decode("utf-8")
    assert code == 200 and headers["Content-Type"].startswith("text/html")
    for text in ("Render final video", "Save storyboard", "Save captions", "Make captions"):
        assert text in html
    code, st = _json(srv.base, "GET", "/api/state")
    assert code == 200 and st["storyboard"]["exists"] and st["captions"]["exists"]
    assert isinstance(st["profiles"], list) and any(p["name"] == "tutorial" for p in st["profiles"])
    assert all("kind" in p and "source" in p and "date" in p for p in st["profiles"])
    rows = {r["id"]: r for r in st["storyboard"]["rows"]}
    for rid in ("broll-1", "card-1", "3d-1", "sfx", "music"):
        assert rows[rid]["can_keep"] is True
    assert rows["cut-1"]["can_keep"] is False and rows["tr-1"]["can_keep"] is False
    assert rows["card-1"]["can_text"] is True and rows["broll-1"]["can_text"] is False
    assert rows["broll-1"]["group"] == "B-roll" and rows["card-1"]["group"] == "Motion cards"
    assert rows["3d-1"]["group"] == "3D card" and rows["sfx"]["group"] == "Sound"
    assert len(st["captions"]["rows"]) == 2
    assert st["captions"]["rows"][0]["start"] == "00:00:00,000"
    assert st["final_video"]["exists"] is True and st["job"]["running"] is False


def test_storyboard_save_writes_same_file(srv):
    before = srv.sb.read_text(encoding="utf-8")
    code, res = _json(srv.base, "PUT", "/api/storyboard", {"updates": {
        "card-1": {"text": "NEW CARD TEXT", "keep": "no"},
        "card-1b": {"keep": "yes"},
    }})
    assert code == 400 and "not in the file" in res["error"]["detail"]
    assert srv.sb.read_text(encoding="utf-8") == before
    code, res = _json(srv.base, "PUT", "/api/storyboard", {"updates": {
        "card-1": {"text": "NEW CARD TEXT", "start": "00:01:14,000"},
        "broll-1": {"keep": "no"},
    }})
    assert code == 200 and res["ok"] is True
    text = srv.sb.read_text(encoding="utf-8")
    rows = {r["id"]: r for r in parse_storyboard(text)}
    assert rows["card-1"]["text"] == "NEW CARD TEXT"
    assert rows["card-1"]["start"] == 74.0 and rows["card-1"]["keep"] is True
    assert rows["broll-1"]["keep"] is False
    assert "[b-roll]" in text and text.startswith("# Storyboard")   # comments and sections stay
    saved = {r["id"]: r for r in res["rows"]}
    assert saved["card-1"]["text"] == "NEW CARD TEXT" and saved["broll-1"]["keep"] is False


@pytest.mark.parametrize("updates,needle", [
    ({"card-1": {"start": "soon"}}, "bad start time"),
    ({"card-1": {"end": "00:00:01,000"}}, "not after start time"),
    ({"broll-1": {"keep": "maybe"}}, "keep must be yes or no"),
    ({"card-1": {"text": ""}}, "motion card text is empty"),
])
def test_storyboard_bad_edit_shows_error_and_keeps_file(srv, updates, needle):
    before = srv.sb.read_text(encoding="utf-8")
    code, res = _json(srv.base, "PUT", "/api/storyboard", {"updates": updates})
    assert code == 400
    err = res["error"]
    assert needle in err["detail"] and "storyboard line" in err["detail"]
    assert list(updates)[0] in err["detail"]
    assert err["fix"]
    assert srv.sb.read_text(encoding="utf-8") == before


def test_captions_save_writes_same_file(srv):
    code, res = _json(srv.base, "POST", "/api/captions", {"updates": [
        {"index": 0, "text": "PANEL LINE", "start": "00:00:00,000", "end": "00:00:01,500"},
    ]})
    assert code == 200 and res["ok"] is True
    rows = parse_review(srv.rv.read_text(encoding="utf-8"))
    assert rows[0]["text"] == "PANEL LINE" and rows[0]["e"] == 1.5
    assert rows[1]["text"] == "second line"
    assert srv.rv.read_text(encoding="utf-8").startswith("# Caption review file")


@pytest.mark.parametrize("upd,needle", [
    ({"index": 0, "start": "12"}, "bad time"),
    ({"index": 1, "end": "00:00:00,100"}, "not after start time"),
    ({"index": 9, "text": "x"}, "not in the review file"),
])
def test_captions_bad_edit_shows_error_and_keeps_file(srv, upd, needle):
    before = srv.rv.read_text(encoding="utf-8")
    code, res = _json(srv.base, "POST", "/api/captions", {"updates": [upd]})
    assert code == 400
    err = res["error"]
    assert needle in err["detail"] and err["fix"]
    assert srv.rv.read_text(encoding="utf-8") == before


def test_missing_captions_shows_make_button_and_endpoint(tmp_path):
    root, _sb, rv, _final = _project(tmp_path, with_review=False)
    server, panel = panel_mod.make_server(root, 0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        code, st = _json(base, "GET", "/api/state")
        assert code == 200 and st["captions"]["exists"] is False
        code, res = _json(base, "POST", "/api/captions", {"updates": [{"index": 0, "text": "x"}]})
        assert code == 400 and "no caption review file" in res["error"]["detail"]
        calls = []
        panel.start_job = lambda kind: calls.append(kind) or {"ok": True}
        code, res = _json(base, "POST", "/api/captions/make", {})
        assert code == 200 and calls == ["captions"]
    finally:
        server.shutdown()
        server.server_close()


def test_render_blocked_while_running_and_on_bad_storyboard(srv):
    srv.panel.job.update({"running": True, "kind": "render", "status": "running"})
    code, res = _json(srv.base, "POST", "/api/render", {})
    assert code == 409 and "already running" in res["error"]["detail"]
    srv.panel.job.update({"running": False, "kind": None, "status": "idle"})
    bad = SAMPLE.replace("yes | end-card | Old card text", "yes | end-card | Old card text").replace(
        "card-1 | 00:01:13,680 | 00:01:16,380", "card-1 | 00:01:XX,680 | 00:01:16,380")
    srv.sb.write_text(bad, encoding="utf-8", newline="\n")
    code, res = _json(srv.base, "POST", "/api/render", {})
    assert code == 400
    assert "storyboard line" in res["error"]["detail"] and "card-1" in res["error"]["detail"]
    assert srv.panel.job["running"] is False and srv.panel.job["status"] == "idle"
    srv.sb.write_text(SAMPLE.replace("Old card text", ""), encoding="utf-8", newline="\n")
    code, res = _json(srv.base, "POST", "/api/render", {})
    assert code == 400 and "motion card text is empty" in res["error"]["detail"]
    assert srv.panel.job["running"] is False


def test_missing_storyboard_stops_render(tmp_path):
    root, _sb, _rv, _final = _project(tmp_path, with_storyboard=False)
    server, panel = panel_mod.make_server(root, 0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        code, st = _json(base, "GET", "/api/state")
        assert code == 200 and st["storyboard"]["exists"] is False
        code, res = _json(base, "POST", "/api/render", {})
        assert code == 400 and "no storyboard file" in res["error"]["detail"]
        code, res = _json(base, "PUT", "/api/storyboard", {"updates": {"card-1": {"keep": "no"}}})
        assert code == 400 and "no storyboard file" in res["error"]["detail"]
        assert panel.job["running"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_media_serves_final_video_with_range_and_download(srv):
    code, headers, raw = _http(srv.base, "GET", "/media/final")
    assert code == 200 and headers["Content-Type"] == "video/mp4"
    assert raw == srv.final.read_bytes()
    req = urllib.request.Request(srv.base + "/media/final", headers={"Range": "bytes=0-9"})
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.status == 206 and r.read() == srv.final.read_bytes()[:10]
        assert r.headers["Content-Range"] == f"bytes 0-9/{srv.final.stat().st_size}"
    code, headers, _raw = _http(srv.base, "GET", "/media/final?download=1")
    assert code == 200 and headers["Content-Disposition"].startswith("attachment;")
    srv.final.unlink()
    code, res = _json(srv.base, "GET", "/media/final")
    assert code == 400 and "no rendered video yet" in res["error"]["detail"]


def test_job_runner_tracks_stage_gates_and_errors(srv):
    pedestal = {"checks": [
        {"id": "g1", "status": "pass", "value": 1},
        {"id": "g2", "status": "fail", "value": "bad thing", "target": 1, "fix": "do better"},
        {"id": "g3", "status": "warn", "value": "flat cards"},
    ]}
    Path(srv.final).with_name("check.json").write_text(json.dumps(pedestal), encoding="utf-8")
    script_ok = ("import json,sys\n"
                 "print('[vfe] RUN camera: x', flush=True)\n"
                 "print('[vfe] RUN export: y', flush=True)\n"
                 "print(json.dumps({'status': 'ok', 'stage': 'forge'}))\n")
    srv.panel.job.update({"running": True, "kind": "render", "status": "running", "stage": None})
    srv.panel._run([sys.executable, "-c", script_ok])
    j = srv.panel.job
    assert j["running"] is False and j["status"] == "ok" and j["stage"] == "export"
    assert [g["id"] for g in j["failed_gates"]] == ["g2"]
    assert j["failed_gates"][0]["value"] == "bad thing" and j["failed_gates"][0]["fix"] == "do better"
    assert [g["id"] for g in j["warn_gates"]] == ["g3"]
    assert j["final_video"] == str(srv.final)
    assert any("RUN camera" in ln for ln in srv.panel._tail)

    script_bad = ("import json,sys\n"
                  "print(json.dumps({'status': 'fail', 'error': {'detail': 'boom', 'fix': 'fix it'}}))\n"
                  "sys.exit(3)\n")
    srv.panel.job.update({"running": True, "kind": "render", "status": "running", "stage": None})
    srv.panel._run([sys.executable, "-c", script_bad])
    j = srv.panel.job
    assert j["running"] is False and j["status"] == "failed" and j["exit_code"] == 3
    assert j["error"] == {"detail": "boom", "fix": "fix it"} and j["final_video"] is None


def test_panel_page_has_every_error_box_the_script_writes_to():
    # renderRender() called showError("joberr", ...) but the page had no #joberr div,
    # so the first state load threw and neither the storyboard nor caption table drew.
    import re
    root = Path(__file__).resolve().parents[1]
    html = (root / "scripts" / "_panel.html").read_text(encoding="utf-8")
    for box in re.findall(r'showError\("([a-z-]+)"', html):
        assert f'id="{box}"' in html, f"panel writes to #{box} but the page has no such element"
    assert 'id="joberr"' in html
