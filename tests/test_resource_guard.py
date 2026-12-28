"""Resource guard: one heavy job at a time, crash-safe lock, memory check, log."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import _guard  # noqa: E402

CHILD = r"""
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import _guard
label = sys.argv[2]
hold = float(sys.argv[3])
events = sys.argv[4]
_guard.set_stage("test-stage")
with _guard.heavy(label):
    with open(events, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"label": label, "pid": os.getpid(), "start": time.time()}) + "\n")
    time.sleep(hold)
    with open(events, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"label": label, "pid": os.getpid(), "end": time.time()}) + "\n")
"""


@pytest.fixture
def guard_env(tmp_path, monkeypatch):
    lock = tmp_path / "heavy.lock"
    monkeypatch.setenv("VFE_HEAVY_LOCK", str(lock))
    monkeypatch.setenv("VFE_MIN_FREE_MB", "1")
    monkeypatch.setenv("VFE_MEM_WAIT", "0")
    monkeypatch.delenv("VFE_HEAVY_STRICT", raising=False)
    return lock


def _spawn(label: str, hold: float, events: Path, scripts: Path):
    return subprocess.Popen([sys.executable, "-c", CHILD, str(scripts), label, str(hold), str(events)])


def test_two_heavy_stages_never_overlap(tmp_path, guard_env):
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    events = tmp_path / "events.jsonl"
    procs = [_spawn("ffmpeg", 0.6, events, scripts), _spawn("three.js", 0.4, events, scripts)]
    for p in procs:
        assert p.wait(timeout=60) == 0
    rows = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines() if line.strip()]
    starts = [r for r in rows if "start" in r]
    ends = [r for r in rows if "end" in r]
    assert len(starts) == 2 and len(ends) == 2
    spans = {}
    for r in starts:
        spans[r["pid"]] = [r["start"], None]
    for r in ends:
        spans[r["pid"]][1] = r["end"]
    a, b = sorted(spans.values(), key=lambda s: s[0])
    # the second job only starts after the first one has released the lock
    assert b[0] >= a[1] - 0.02, f"jobs overlapped: {a} vs {b}"
    assert b[0] - a[1] < 3.0, "the waiter started late without reason"
    assert not guard_env.exists(), "lock file must be gone after both jobs"


def test_stale_lock_of_dead_pid_is_broken(guard_env, tmp_path, monkeypatch):
    guard_env.write_text(json.dumps({"pid": 999999, "start_time": 1.0, "stage": "old",
                                     "label": "ffmpeg", "epoch": time.time()}), encoding="utf-8")
    guard_env.touch()
    _guard.set_stage("test-stale")
    with _guard.heavy("ffmpeg", wait=1.0):
        owner = json.loads(guard_env.read_text(encoding="utf-8"))
        assert owner["pid"] == os.getpid()
    events = _guard.lock_events()
    stale = [e for e in events if e.get("event") == "stale_break"]
    assert stale and "gone" in str(stale[-1].get("reason"))
    assert not guard_env.exists()


def test_reused_pid_is_broken_by_start_time(guard_env):
    # a live pid (this test process) with a start time that does not match the OS
    real = _guard.process_start_time(os.getpid())
    assert real is not None
    guard_env.write_text(json.dumps({"pid": os.getpid(), "start_time": real - 500.0,
                                     "stage": "old", "label": "whisper", "epoch": time.time()}),
                         encoding="utf-8")
    with _guard.heavy("image", wait=1.0) as lock:
        assert lock.waited < 0.5, "a reused pid must be stale at once"
    events = _guard.lock_events()
    assert any(e.get("event") == "stale_break" and "reused" in str(e.get("reason")) for e in events)


def test_live_lock_waits_then_runs_after_release(guard_env, tmp_path):
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    events = tmp_path / "events.jsonl"
    holder = _spawn("ffmpeg", 1.0, events, scripts)
    deadline = time.time() + 10
    while not guard_env.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert guard_env.exists(), "holder did not take the lock"
    # while the holder is alive the lock is not stale: a short wait must give up
    from _contract import SkillError
    with pytest.raises(SkillError):
        with _guard.heavy("three.js", wait=0.25):
            pass
    # a patient waiter gets the lock only after the holder releases it
    lock = _guard.heavy("three.js", wait=20.0)
    with lock:
        assert lock.waited >= 0.3
        holder.wait(timeout=30)
        starts = [json.loads(x) for x in events.read_text(encoding="utf-8").splitlines()
                  if x.strip() and json.loads(x).get("label") == "ffmpeg"]
        assert starts and starts[-1].get("end") is not None
    assert not guard_env.exists()


def test_nested_heavy_calls_are_reentrant(guard_env):
    with _guard.heavy("ffmpeg"):
        with _guard.heavy("image"):
            assert guard_env.exists()
        assert guard_env.exists()   # still held by the outer call
    assert not guard_env.exists()


def test_memory_check_reads_ram_and_warns_when_low(guard_env, monkeypatch):
    info = _guard.memory_info()
    assert info.get("total_mb", 0) > 0 and info.get("avail_mb", 0) > 0
    low, avail, floor = _guard.low_memory(10 ** 9)
    assert low is True and avail and floor == 10 ** 9
    with _guard.heavy("music", min_mb=10 ** 9, mem_wait=0) as lock:
        assert lock.mem is not None
    events = _guard.lock_events()
    assert any(e.get("event") == "memory_low" and e.get("label") == "music" for e in events)


def test_event_log_names_stage_and_duration(guard_env):
    _guard.set_stage("unit-stage")
    with _guard.heavy("ffmpeg", wait=5.0):
        time.sleep(0.05)
    events = [e for e in _guard.lock_events() if e.get("label") == "ffmpeg"]
    acquire = [e for e in events if e.get("event") == "acquire"]
    release = [e for e in events if e.get("event") == "release"]
    assert acquire and release
    assert acquire[-1].get("stage") == "unit-stage"
    assert release[-1].get("stage") == "unit-stage"
    assert float(release[-1].get("held_s") or 0) >= 0.04
