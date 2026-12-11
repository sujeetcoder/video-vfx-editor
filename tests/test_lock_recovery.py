"""A lock left by a dead run must not block the next run."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from _paths import Lock, pid_alive  # noqa: E402


def dead_pid() -> int:
    """A pid that has certainly exited: start a short process and wait for it."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=60)
    return proc.pid


def test_lock_writes_pid_and_start_time(tmp_path):
    (tmp_path / "edit").mkdir()
    with Lock(tmp_path, "forge-transitions"):
        data = json.loads((tmp_path / "edit" / ".forge-transitions.lock").read_text())
        assert data["pid"] == os.getpid()
        assert data["started"]
        assert data["start_time"] > 0
    assert not (tmp_path / "edit" / ".forge-transitions.lock").exists()


def test_a_dead_owner_does_not_block_the_next_run(tmp_path):
    (tmp_path / "edit").mkdir()
    path = tmp_path / "edit" / ".forge-transitions.lock"
    path.write_text(json.dumps({"pid": dead_pid(), "started": "2026-01-01T00:00:00+00:00"}))
    # fresh mtime: only the pid check can free it
    with Lock(tmp_path, "forge-transitions"):
        assert path.exists()
    assert not path.exists()


def test_a_live_owner_still_blocks(tmp_path):
    (tmp_path / "edit").mkdir()
    path = tmp_path / "edit" / ".forge-transitions.lock"
    parent = Lock(tmp_path, "forge-transitions")
    with parent:
        try:
            with Lock(tmp_path, "forge-transitions"):
                raise AssertionError("the lock must not be broken while its owner runs")
        except Exception as exc:  # InvalidInput from _contract
            assert "locked" in str(exc)


def test_an_old_lock_without_a_pid_is_broken(tmp_path):
    (tmp_path / "edit").mkdir()
    path = tmp_path / "edit" / ".forge-transitions.lock"
    path.write_text("2026-01-01T00:00:00+00:00")
    old = time.time() - 4000
    os.utime(path, (old, old))
    with Lock(tmp_path, "forge-transitions"):
        pass
    assert not path.exists()


def test_pid_alive_reads_the_real_process():
    assert pid_alive(os.getpid())
    assert not pid_alive(dead_pid())
