import argparse
import re
from pathlib import Path

from _contract import StageRun
from _paths import full_path


def test_full_path_resolves_relative_and_keeps_absolute(tmp_path):
    rel = "edit/out/run-1/audio-youtube.mp4"
    assert full_path(tmp_path, rel) == str((tmp_path / rel).resolve())
    abs_in = tmp_path / "my folder" / "clip.mp4"
    assert full_path(tmp_path, str(abs_in)) == str(abs_in.resolve())
    url = "https://cdn.example.com/a/video.mp4"
    assert full_path(tmp_path, url) == url
    assert full_path(tmp_path, "") == ""


def test_stage_envelope_output_and_artifacts_are_absolute(tmp_path):
    args = argparse.Namespace(json=True, dry_run=False, device="auto", project=str(tmp_path))
    run = StageRun("check", args)
    run.ok(output="edit/out/run-1/audio-youtube.mp4",
           artifacts=["edit/out/run-1/audio-youtube.mp4", "edit/work/check/check.json"])
    env = run.envelope()
    root = tmp_path.resolve()
    assert Path(env["output"]).is_absolute()
    assert env["output"] == str(root / "edit/out/run-1/audio-youtube.mp4")
    assert len(env["artifacts"]) == 2
    for item in env["artifacts"]:
        assert Path(item).is_absolute()
        assert item.startswith(str(root))

    nested = StageRun("plan", args)
    nested.ok(output={"storyboard": "edit/work/storyboard/storyboard.txt"})
    assert Path(nested.envelope()["output"]["storyboard"]).is_absolute()


def test_gate_report_lines_use_full_path(tmp_path):
    import check
    report = {
        "path": "edit/out/run-1/audio-youtube.mp4",
        "checks": [
            {"id": "a", "status": "pass"},
            {"id": "b", "status": "pass"},
            {"id": "c", "status": "warn"},
            {"id": "d", "status": "fail"},
        ],
    }
    expected = str((tmp_path / "edit/out/run-1/audio-youtube.mp4").resolve())
    assert check.gate_report_lines([report], tmp_path) == [
        f"{expected}: 2 pass / 1 warn / 1 fail"
    ]


def test_skill_md_has_no_relative_run_path_examples():
    root = Path(__file__).resolve().parents[1]
    text = (root / "SKILL.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) < 400
    for lineno, line in enumerate(text.splitlines(), 1):
        assert not re.search(r"(?<![\w\\])edit/(?:full_runs|out)/", line), \
            f"SKILL.md:{lineno} shows a bare relative run path: {line}"
        for m in re.finditer(r"edit[\\/](?:full_runs|out)[\\/]", line, re.I):
            assert re.search(r"[A-Za-z]:\\", line[:m.start()]), \
                f"SKILL.md:{lineno} shows a relative run path: {line}"
