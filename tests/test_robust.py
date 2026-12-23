"""Phase 8: robust errors, doctor, secrets masking, BOM/CRLF, atomic files, stock failures."""
import contextlib
import io
import json
import sys
import time
import urllib.error
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _bleep  # noqa: E402
import _contract  # noqa: E402
import _paths  # noqa: E402
import _robust  # noqa: E402
import asr  # noqa: E402
import doctor  # noqa: E402
import ingest  # noqa: E402
import panel  # noqa: E402
import probe  # noqa: E402
import stock  # noqa: E402
from _contract import (EXIT_INVALID_INPUT, EXIT_MISSING_CAP, InvalidInput,  # noqa: E402
                       MissingCapability, StageRun)
from _review import parse_review  # noqa: E402
from _storyboard import load_storyboard  # noqa: E402


# ------------------------------------------------------------------ secrets
def test_mask_secrets_hides_env_values_and_patterns(monkeypatch):
    monkeypatch.setenv("PIXABAY_API_KEY", "abcd1234secretvalue")
    msg = "failed url https://pixabay.com/api/?key=abcd1234secretvalue&q=x key=OTHERKEY99 Authorization: Bearer tok_123456789 sk-live-abcdef123456"
    out = _contract.mask_secrets(msg)
    assert "abcd1234secretvalue" not in out and "OTHERKEY99" not in out
    assert "tok_123456789" not in out and "sk-live-abcdef123456" not in out
    assert "***" in out
    assert _contract.mask_secrets({"a": ["key=SECRET1"], "n": 3}) == {"a": ["key=***"], "n": 3}


def test_log_and_error_envelope_never_show_a_key(monkeypatch, capsys):
    monkeypatch.setenv("OPENVERSE_ACCESS_TOKEN", "tok-super-secret-98765")
    _contract.log("request with tok-super-secret-98765 failed")
    err = InvalidInput("bad key tok-super-secret-98765", fix="set OPENVERSE_ACCESS_TOKEN again")
    env = err.as_dict()
    assert "tok-super-secret-98765" not in env["detail"] and "***" in env["detail"]
    captured = capsys.readouterr()
    assert "tok-super-secret-98765" not in captured.err and "***" in captured.err


def test_unexpected_error_is_plain_without_traceback(monkeypatch, capsys):
    args = type("A", (), {"json": True, "dry_run": False, "device": "auto"})()
    with pytest.raises(SystemExit) as e:
        with _contract.stage("x", args) as run:
            raise RuntimeError("boom sk-abcdef123456789")
    assert e.value.code == 3
    out = capsys.readouterr()
    env = json.loads(out.out.strip().splitlines()[-1])
    assert env["error"]["retryable"] is True and "boom" in env["error"]["detail"]
    assert "***" in env["error"]["detail"] and "sk-abcdef123456789" not in out.out
    assert "Traceback" not in out.err and "unexpected error" in out.err


# ------------------------------------------------------------------ atomic files and BOM
def test_write_json_is_atomic_lf_and_read_json_accepts_bom(tmp_path):
    p = tmp_path / "sub" / "plan.json"
    _paths.write_json(p, {"b": 1, "a": "नमस्ते"})
    raw = p.read_bytes()
    assert b"\r\n" not in raw and raw.endswith(b"\n")
    assert [x.name for x in p.parent.iterdir()] == ["plan.json"]        # no temp file left
    assert _paths.read_json(p) == {"a": "नमस्ते", "b": 1}
    bom = tmp_path / "bom.json"
    bom.write_bytes(b"\xef\xbb\xbf" + json.dumps({"ok": True}).encode("utf-8"))
    assert _paths.read_json(bom) == {"ok": True}


def test_corrupt_json_gives_plain_error(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text('{"cut": {"rhythm": 2.0,\n  "oops": ', encoding="utf-8")
    with pytest.raises(InvalidInput) as e:
        _paths.read_json(p)
    assert "not valid JSON (line" in e.value.detail and e.value.fix
    assert e.value.exit_code == EXIT_INVALID_INPUT


def test_write_permission_error_is_plain(monkeypatch, tmp_path):
    def deny(*a, **k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(_paths.os, "replace", deny)
    with pytest.raises(InvalidInput) as e:
        _paths.write_json(tmp_path / "state.json", {"a": 1})
    assert "permission denied" in e.value.detail.lower() or "cannot write" in e.value.detail.lower()
    assert list(tmp_path.iterdir()) == []                              # temp file cleaned up


def test_stage_done_false_when_output_is_missing(tmp_path):
    art = tmp_path / "cut.mp4"
    art.write_bytes(b"x")
    state = {"stages": {"cut": {"status": "done", "artifact": str(art)}},
             "artifacts": {"cut": str(art)}}
    assert _paths.stage_done(state, "cut") is True
    art.unlink()
    assert _paths.stage_done(state, "cut") is False                    # resume runs it again
    assert _paths.stage_done(state, "asr") is False


# ------------------------------------------------------------------ locks
def test_corrupt_or_empty_lock_from_dead_run_does_not_block(tmp_path):
    (tmp_path / "edit").mkdir()
    path = tmp_path / "edit" / ".forge-cut.lock"
    path.write_text("not json at all", encoding="utf-8")
    old = time.time() - 5
    import os
    os.utime(path, (old, old))
    with _paths.Lock(tmp_path, "forge-cut"):
        assert path.exists()
    assert not path.exists()
    path.write_text("", encoding="utf-8")
    os.utime(path, (old, old))
    with _paths.Lock(tmp_path, "forge-cut"):
        pass
    assert not path.exists()


def test_live_lock_still_blocks(tmp_path):
    (tmp_path / "edit").mkdir()
    with _paths.Lock(tmp_path, "forge-cut"):
        with pytest.raises(InvalidInput) as e:
            with _paths.Lock(tmp_path, "forge-cut"):
                pass
        assert "locked" in e.value.detail and "unlock" in (e.value.fix or "")


# ------------------------------------------------------------------ input checks
def _info(duration=30.0, w=1920, h=1080, audio=True, video=True):
    streams = []
    if video:
        streams.append({"codec_type": "video"})
    if audio:
        streams.append({"codec_type": "audio"})
    return {"duration": duration, "width": w, "height": h, "has_audio": audio, "streams": streams}


def test_input_checks_no_audio_fails_with_clear_line():
    res = _robust.input_checks("clip.mp4", _info(audio=False))
    assert res["fatal"] is not None and isinstance(res["fatal"], InvalidInput)
    assert "no audio stream" in res["fatal"].detail and "sound" in res["fatal"].fix
    assert res["fatal"].exit_code == EXIT_INVALID_INPUT
    chk = {c["id"]: c for c in res["checks"]}
    assert chk["audio_stream"]["status"] == "fail" and chk["audio_stream"]["fix"]


def test_input_checks_short_portrait_highres_long():
    short = _robust.input_checks("a.mp4", _info(duration=1.2))
    assert short["fatal"] is not None and "too short" in short["fatal"].detail
    small = _robust.input_checks("a.mp4", _info(duration=3.0))
    assert small["fatal"] is None
    assert {c["id"]: c["status"] for c in small["checks"]}["duration_short"] == "warn"
    portrait = _robust.input_checks("a.mp4", _info(w=1080, h=1920))
    assert portrait["fatal"] is None
    assert any("portrait" in w for w in portrait["warnings"])
    square = _robust.input_checks("a.mp4", _info(w=1080, h=1080))
    assert any("square" in w for w in square["warnings"])
    big = _robust.input_checks("a.mp4", _info(w=7680, h=4320))
    assert big["fatal"] is None and {c["id"]: c["status"] for c in big["checks"]}["resolution"] == "warn"
    longv = _robust.input_checks("a.mp4", _info(duration=3600.0))
    assert longv["fatal"] is None and {c["id"]: c["status"] for c in longv["checks"]}["length"] == "warn"
    ok = _robust.input_checks("a.mp4", _info())
    assert ok["fatal"] is None and all(c["status"] == "pass" for c in ok["checks"])
    assert not ok["warnings"]


def test_input_checks_hindi_and_space_path_notes():
    res = _robust.input_checks("C:/मेरा वीडियो/my test clip.mp4", _info())
    assert res["fatal"] is None
    assert any("spaces" in n for n in res["notes"])
    assert any("non-ASCII" in n for n in res["notes"])


def test_check_readable_missing_file_and_folder(tmp_path):
    with pytest.raises(InvalidInput) as e:
        _robust.check_readable(tmp_path / "missing.mp4", "input file")
    assert "not found" in e.value.detail and "quotes" in e.value.fix
    with pytest.raises(InvalidInput) as e2:
        _robust.check_readable(tmp_path, "input file")
    assert "is a folder" in e2.value.detail
    ok = tmp_path / "ok.mp4"
    ok.write_bytes(b"x")
    assert _robust.check_readable(ok).name == "ok.mp4"


# ------------------------------------------------------------------ tiny synthetic clips
def _ffmpeg():
    try:
        from _paths import ffmpeg_bin
        return ffmpeg_bin()
    except Exception:  # noqa: BLE001
        pytest.skip("ffmpeg not available")


def _make_clip(path: Path, seconds: float, with_audio: bool, size="320x240"):
    import subprocess
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate=15"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"]
    if with_audio:
        cmd += ["-c:a", "aac", "-shortest"]
    cmd += [str(p)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not p.is_file():
        pytest.skip("ffmpeg cannot make the test clip: " + r.stderr[-160:])


def _project(tmp_path):
    root = tmp_path / "proj"
    (root / "edit").mkdir(parents=True)
    return root


def test_ingest_synthetic_no_audio_and_short_clips(tmp_path):
    root = _project(tmp_path)
    silent = tmp_path / "no_audio.mp4"
    _make_clip(silent, 3.0, False)
    with pytest.raises(InvalidInput) as e:
        ingest.ingest_local(silent, root)
    assert "no audio stream" in e.value.detail and e.value.fix
    short = tmp_path / "short.mp4"
    _make_clip(short, 1.0, True)
    with pytest.raises(InvalidInput) as e2:
        ingest.ingest_local(short, root)
    assert "too short" in e2.value.detail
    ok = tmp_path / "fine.mp4"
    _make_clip(ok, 3.0, True)
    data = ingest.ingest_local(ok, root)
    assert data["duration"] > 2.5 and any("very short" in w for w in data["warnings"])
    assert ingest.ingest_local(ok, root)["cached"] is False      # cached ingest reads the json again


def test_ingest_hindi_space_name_and_missing_file_cli(tmp_path, capsys):
    root = _project(tmp_path)
    clip = tmp_path / "मेरा वीडियो test clip.mp4"
    _make_clip(clip, 3.0, True)
    data = ingest.ingest_local(clip, root)
    assert data["path"].endswith("test clip.mp4") and data["duration"] > 2.5
    with pytest.raises(SystemExit) as e:
        ingest.main([str(tmp_path / "nope.mp4"), "--json", "--project", str(root)])
    assert e.value.code == EXIT_INVALID_INPUT
    env = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "not found" in env["error"]["detail"] and "quotes" in env["error"]["fix"]
    assert "Traceback" not in capsys.readouterr().err


def test_probe_handles_silent_clip_and_hindi_name(tmp_path):
    clip = tmp_path / "बिना आवाज़ clip.mp4"
    _make_clip(clip, 0.2, False)
    info = probe.probe_file(clip, quick=False, lang_guess=False)
    assert info["has_audio"] is False and info["duration"] > 0
    pre = _robust.input_checks(clip, info)
    assert pre["fatal"] is not None
    assert "no audio stream" in pre["fatal"].detail or "too short" in pre["fatal"].detail


# ------------------------------------------------------------------ BOM / CRLF user files
SB_BOM = ("\ufeff# storyboard\r\n"
          "[motion cards]\r\n"
          "card-1 | 00:00:01,000 | 00:00:02,500 | yes | lower-third | Title text\r\n"
          "[b-roll]\r\n"
          "broll-1 | 00:00:03,000 | 00:00:05,000 | no | broll | query: x\r\n").encode("utf-8")


def test_storyboard_file_with_bom_and_crlf(tmp_path):
    root = tmp_path / "p"
    (root / "edit" / "work" / "sb").mkdir(parents=True)
    sb = root / "edit" / "work" / "sb" / "storyboard.txt"
    sb.write_bytes(SB_BOM)
    (sb.parent / "storyboard-data.json").write_text("{}", encoding="utf-8")
    state = {"artifacts": {"storyboard": str(sb)}}
    rows, _data = load_storyboard(root, state, required=True)
    assert [r["id"] for r in rows] == ["card-1", "broll-1"]
    assert rows[0]["text"] == "Title text" and rows[1]["keep"] is False
    state2 = {"artifacts": {"storyboard": str(tmp_path / "gone.txt")}}
    with pytest.raises(InvalidInput) as e:
        load_storyboard(root, state2, required=True)
    assert "no storyboard file" in e.value.detail and "plan" in e.value.fix


def test_review_and_wordlist_files_with_bom_and_crlf(tmp_path):
    text = ("\ufeff# Caption review file\r\n\r\n"
            "00:00:00,000 --> 00:00:01,200 | first line\r\n"
            "00:00:01,200 --> 00:00:02,500 | second line\r\n")
    rows = parse_review(text)
    assert [r["text"] for r in rows] == ["first line", "second line"]
    wl = tmp_path / "badwords.txt"
    wl.write_bytes("\ufeff# list\r\nmurder\r\nबकवास  # comment\r\n\r\n".encode("utf-8"))
    words = _bleep.load_words(wl)
    assert len(words) == 2 and any("murder" == k or "murder" in k for k in words)
    assert _bleep.load_words(tmp_path / "missing.txt") == {}


# ------------------------------------------------------------------ stock failures
def _http_err(code=429):
    return urllib.error.HTTPError("http://x", code, "err", {}, None)


def test_stock_missing_key_says_which_key_and_stage(monkeypatch, capsys):
    for name in ("PIXABAY_API_KEY", "PIXABAY_KEY", "PEXELS_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    stock._MISSING_LOGGED.clear()
    assert stock.search_pixabay("protest", 2) == []
    assert stock.search_pexels("protest", 2) == []
    err = capsys.readouterr().err
    assert "PIXABAY_API_KEY is not set" in err and "b-roll stage" in err
    assert "PEXELS_API_KEY is not set" in err and "pexels skipped" in err


def test_stock_rate_limit_pauses_source_without_retry_loop(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(stock, "project_root", lambda: tmp_path)
    calls = {"n": 0, "names": []}

    def make(name):
        def fn(query, count):
            calls["n"] += 1
            calls["names"].append(name)
            raise _http_err(429)
        fn.__name__ = name
        return fn

    for name in ("search_coverr", "search_pexels", "search_pixabay",
                 "search_nasa_videos", "search_wikimedia_videos"):
        monkeypatch.setattr(stock, name, make(name))
    stock.reset_failures()
    assert stock.search_videos("protest", 2) == []
    first = capsys.readouterr().err
    assert "rate limited (HTTP 429)" in first and "no retry loop" in first
    assert calls["n"] == 5                       # each source tried once, no retry
    assert stock.search_videos("protest again", 2) == []
    assert calls["n"] == 5                       # paused sources are skipped
    assert stock.failures() and len(stock.failures()) == 5
    stock.reset_failures()
    assert stock.failures() == []


def test_stock_get_does_not_retry_a_429(monkeypatch):
    calls = {"n": 0}

    def boom(req, timeout=0):
        calls["n"] += 1
        raise _http_err(429)

    monkeypatch.setattr(stock.urllib.request, "urlopen", boom)
    with pytest.raises(urllib.error.HTTPError):
        stock._get("http://example.test/x")
    assert calls["n"] == 1


def test_panel_masks_keys_in_job_tail_and_error(tmp_path, monkeypatch):
    root = _project(tmp_path)
    _paths.save_state(root, _paths.new_state(run_id="r1", job="edit"))
    monkeypatch.setenv("PIXABAY_API_KEY", "panel-secret-12345")
    p = panel.Panel(root)
    p._tail.append("GET https://pixabay.com/api/?key=panel-secret-12345&q=x")
    p.job.update({"status": "failed", "running": False,
                  "error": {"detail": "bad key panel-secret-12345", "fix": None}})
    snap = p.snapshot()
    text = json.dumps(snap, ensure_ascii=False)
    assert "panel-secret-12345" not in text and "***" in snap["job"]["tail"][0]


# ------------------------------------------------------------------ ASR model missing
def test_asr_missing_model_is_missing_capability(monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    plan = {"whisper": {"device": "cpu", "compute_type": "int8"}}
    with pytest.raises(MissingCapability) as e:
        asr.load_model("small", plan)
    assert "speech model 'small' is not available" in e.value.detail
    assert "ensure.py --install --models" in e.value.fix
    assert e.value.exit_code == EXIT_MISSING_CAP


# ------------------------------------------------------------------ doctor
def test_doctor_report_table_and_no_key_values(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.setenv("PIXABAY_API_KEY", "doctor-secret-value-999")
    checks = doctor.collect(root)
    ids = {c["id"] for c in checks}
    for want in ("ffmpeg", "ffprobe", "python", "node", "three_js", "profiles", "wordlist",
                 "api_keys", "disk_free", "edit_writable"):
        assert want in ids, want
    for c in checks:
        assert c["status"] in ("pass", "warn", "fail")
        if c["status"] != "pass":
            assert c.get("fix"), c["id"]
    table = doctor.format_table(checks)
    assert "doctor-secret-value-999" not in table and "PIXABAY_API_KEY" in table
    assert any(line.startswith(("PASS", "WARN", "FAIL")) for line in table.splitlines())
    st = {c["id"]: c["status"] for c in checks}
    assert st["profiles"] == "pass" and st["wordlist"] == "pass" and st["edit_writable"] == "pass"
    assert st["ffmpeg"] == "pass" and st["ffprobe"] == "pass" and st["python"] == "pass"
    assert st["disk_free"] in ("pass", "warn")
    fixes = [c for c in checks if c["status"] != "pass"]
    for c in fixes:
        assert f"fix: {c['fix']}" in table


def test_doctor_cli_json_and_plain(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.setenv("PEXELS_API_KEY", "cli-secret-abc123")
    try:
        code = doctor.main(["--json", "--project", str(root)]) or 0
    except SystemExit as e:  # warn exits with 2, fail with 3
        code = e.code or 0
    assert code in (0, 2)
    out = capsys.readouterr()
    env = json.loads(out.out.strip().splitlines()[-1])
    assert env["stage"] == "doctor" and env["status"] in ("ok", "warn", "fail")
    assert env["output"]["summary"]["fail"] == 0
    assert len(env["checks"]) >= 10
    assert "cli-secret-abc123" not in out.out and "cli-secret-abc123" not in out.err


def test_doctor_flags_missing_wordlist_and_unwritable_edit(tmp_path, monkeypatch):
    root = _project(tmp_path)
    monkeypatch.setattr(doctor, "ROOT", tmp_path / "fake-root")
    checks = doctor.collect(root)
    st = {c["id"]: c for c in checks}
    assert st["wordlist"]["status"] == "fail" and "badwords.txt" in st["wordlist"]["fix"]
    assert st["profiles"]["status"] == "fail" and st["profiles"]["fix"]
    ok, detail = _robust.check_folder_writable(tmp_path / "no" / "such" / "dir")
    assert ok is False and "does not exist" in detail


# ------------------------------------------------------------------ textbehind skip
def test_textbehind_skips_when_profile_has_no_key_claim(tmp_path, capsys):
    import textbehind
    root = _project(tmp_path)
    clip = tmp_path / "graded.mp4"
    _make_clip(clip, 2.5, True)
    plan = {"profile": {"name": "tutorial", "numbers": {"graphic_cards": ["lower-third", "end-card"]}},
            "graphics": {"cards": ["lower-third", "end-card"]}, "assets": {"background": None}}
    plan_path = root / "edit" / "work" / "plan.json"
    _paths.write_json(plan_path, plan)
    _paths.save_state(root, _paths.new_state(run_id="r1", job="edit"))
    state = _paths.ensure_edit(root)
    state["artifacts"]["plan"] = str(plan_path)
    _paths.save_state(root, state)
    rc = textbehind.main([str(clip), "--from-plan", "--json", "--project", str(root)])
    assert rc == 0
    env = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert env["status"] == "ok"
    assert any(c["id"] == "text_behind" and c["status"] == "pass" and "skipped" in str(c["value"])
               for c in env["checks"])
    st = _paths.read_json(root / "edit" / "state.json")
    assert st["stages"]["textbehind"]["effect"] == "none"
    assert "manifest" not in st["stages"]["textbehind"]      # gate reports "not planned"


def test_asr_drop_overlaps_removes_duplicate_healed_words():
    r = {"words": [{"w": "वक्त", "s": 7.36, "e": 7.6}, {"w": "आ", "s": 7.6, "e": 7.88},
                   {"w": "आ", "s": 7.6, "e": 7.9}, {"w": "चुका", "s": 7.9, "e": 8.22},
                   {"w": "नमस्कार", "s": 8.82, "e": 9.32}, {"w": "मस्कार", "s": 9.09, "e": 9.31},
                   {"w": "साथियों", "s": 9.31, "e": 9.83}], "segments": []}
    dropped = asr.drop_overlaps(r)
    assert [d["word"] for d in dropped] == ["आ", "मस्कार"]
    assert [w["w"] for w in r["words"]] == ["वक्त", "आ", "चुका", "नमस्कार", "साथियों"]
    assert asr.CONFUSIONS.get("एख") == "एक"


def test_motion3d_renderer_found_for_project_outside_skill(tmp_path):
    import _motion3d
    paths = _motion3d.renderer(tmp_path)
    assert paths and Path(paths["script"]).resolve() == (SCRIPTS.parent / "motion3d" / "render.mjs").resolve()
    assert Path(paths["modules"]).is_dir()


def test_panel_edits_mark_later_stages_for_rerender(tmp_path):
    root = _project(tmp_path)
    work = root / "edit" / "work"
    (work / "review").mkdir(parents=True)
    (work / "sb").mkdir(parents=True)
    sb = work / "sb" / "storyboard.txt"
    sb.write_text("[motion cards]\ncard-1 | 00:00:01,000 | 00:00:02,500 | yes | lower-third | Title\n"
                  "[b-roll]\nbroll-1 | 00:00:03,000 | 00:00:05,000 | yes | broll | query: x\n",
                  encoding="utf-8", newline="\n")
    _paths.write_json(work / "sb" / "storyboard-data.json", {})
    rv = work / "review" / "captions.txt"
    rv.write_text("00:00:00,000 --> 00:00:01,200 | पहली पंक्ति\n00:00:01,200 --> 00:00:02,500 | दूसरी पंक्ति\n",
                  encoding="utf-8", newline="\n")
    state = _paths.ensure_edit(root)
    state["stages"] = {k: {"status": "done"} for k in
                       ("asr", "storyboard", "broll", "grade", "captions", "review",
                        "bleep", "caption", "graphics", "audio", "export", "check")}
    state["artifacts"] = {"asr": "a.json", "storyboard": str(sb), "captions": str(rv),
                          "broll": "b.mp4", "grade": "g.mp4", "review": "w.json",
                          "caption": "c.mp4", "export": "e.mp4", "check": "k.json"}
    _paths.save_state(root, state)
    p = panel.Panel(root)
    panel.apply_caption_updates(p, [{"index": 1, "text": "बदली हुई पंक्ति"}])
    st = _paths.read_json(root / "edit" / "state.json")
    assert "captions" in st["stages"] and "asr" in st["stages"]
    for k in ("review", "bleep", "caption", "graphics", "audio", "export", "check"):
        assert k not in st["stages"] and k not in st["artifacts"], k
    assert "बदली हुई पंक्ति" in rv.read_text(encoding="utf-8")
    panel.apply_storyboard_updates(p, {"broll-1": {"keep": "no"}})
    st = _paths.read_json(root / "edit" / "state.json")
    assert "asr" in st["stages"] and "storyboard" in st["stages"]
    assert "broll" not in st["stages"] and "grade" not in st["stages"]
    assert "storyboard" in st["artifacts"]
