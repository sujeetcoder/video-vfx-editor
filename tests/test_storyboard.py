"""Storyboard: plain-text edit plan, safe parsing, stage order."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _storyboard as sb  # noqa: E402
import forge  # noqa: E402
from _contract import InvalidInput  # noqa: E402

SAMPLE = """# Storyboard - example header
# card-1 | 00:00:00,600 | 00:00:03,400 | yes | lower-third | Your title here

[captions]
captions | - | - | yes | captions | style: accuse; lang: hi

[3d card]
3d-1 | 00:00:13,367 | 00:00:16,067 | yes | end-card | 3D on; uses card-2 text

[motion cards]
card-1 | 00:00:00,600 | 00:00:03,400 | yes | lower-third | भारत में भ्रष्टाचार
card-2 | 00:00:13,367 | 00:00:16,067 | yes | end-card | The end title

[b-roll]
broll-1 | 00:00:23,328 | 00:00:27,328 | yes | broll | query: office; asset: desk.mp4; credit: A / pixabay (Pixabay)

[sound]
music | - | - | yes | music | off (profile has no music bed)
sfx | - | - | yes | sfx | 9 effect(s) planned
"""


def test_rows_round_trip_with_times_keep_kind_and_readable_text():
    rows = sb.parse_storyboard(SAMPLE)
    by = sb.rows_by_id(rows)
    assert by["card-1"]["text"] == "भारत में भ्रष्टाचार"
    assert by["card-1"]["start"] == 0.6 and by["card-1"]["end"] == 3.4
    assert by["card-1"]["keep"] is True and by["card-1"]["kind"] == "lower-third"
    assert by["captions"]["start"] is None and by["captions"]["end"] is None
    assert by["3d-1"]["keep"] is True
    assert by["sfx"]["kind"] == "sfx"
    line = sb.format_row("broll-1", 23.328, 27.328, False, "broll", "query: x")
    assert line == "broll-1 | 00:00:23,328 | 00:00:27,328 | no | broll | query: x"
    again = sb.parse_storyboard(line)
    assert again[0]["keep"] is False and again[0]["end"] == 27.328


def test_seconds_are_accepted_and_comments_headings_are_ignored():
    text = "# c\n[section]\ncard-1 | 0.6 | 3.4 | YES | lower-third | Hello\n\n"
    rows = sb.parse_storyboard(text)
    assert len(rows) == 1
    assert rows[0]["start"] == 0.6 and rows[0]["end"] == 3.4 and rows[0]["keep"] is True


def test_bad_time_names_line_row_and_what_to_write():
    text = SAMPLE.replace("00:00:00,600 -->", "x").replace(
        "card-1 | 00:00:00,600 | 00:00:03,400", "card-1 | 00:00:0X,600 | 00:00:03,400")
    with pytest.raises(InvalidInput) as err:
        sb.parse_storyboard(text)
    msg = err.value.detail
    assert "line 11" in msg and "card-1" in msg and "bad start time" in msg
    assert "HH:MM:SS,mmm" in (err.value.fix or "")


def test_bad_keep_and_end_before_start_are_rejected():
    text = SAMPLE.replace("broll-1 | 00:00:23,328 | 00:00:27,328 | yes", "broll-1 | 00:00:23,328 | 00:00:27,328 | maybe")
    with pytest.raises(InvalidInput) as err:
        sb.parse_storyboard(text)
    assert "broll-1" in err.value.detail and "keep must be yes or no" in err.value.detail
    bad_end = SAMPLE.replace("card-1 | 00:00:00,600 | 00:00:03,400", "card-1 | 00:00:03,400 | 00:00:00,600")
    with pytest.raises(InvalidInput) as err2:
        sb.parse_storyboard(bad_end)
    assert "card-1" in err2.value.detail and "not after" in err2.value.detail


def test_missing_field_and_empty_card_text_and_duplicate_id_are_rejected():
    with pytest.raises(InvalidInput) as err:
        sb.parse_storyboard("card-1 | 0.6 | 3.4 | yes\n")
    assert "line 1" in err.value.detail and "6 fields" in (err.value.fix or "")
    with pytest.raises(InvalidInput) as err2:
        sb.parse_storyboard("card-1 | 0.6 | 3.4 | yes | lower-third |   \n")
    assert "motion card text is empty" in err2.value.detail
    dup = "card-1 | 0.6 | 3.4 | yes | lower-third | one\ncard-1 | 0.6 | 3.4 | yes | lower-third | two\n"
    with pytest.raises(InvalidInput) as err3:
        sb.parse_storyboard(dup)
    assert "line 2" in err3.value.detail and "used twice" in err3.value.detail


def test_load_storyboard_reports_missing_file_and_reads_data(tmp_path):
    state = {"artifacts": {}}
    assert sb.load_storyboard(tmp_path, state) == (None, {})
    with pytest.raises(InvalidInput) as err:
        sb.load_storyboard(tmp_path, state, required=True)
    assert "no storyboard file" in err.value.detail and "forge.py plan" in (err.value.fix or "")
    work = tmp_path / "edit" / "work" / "storyboard"
    work.mkdir(parents=True)
    (work / "storyboard.txt").write_text(SAMPLE, encoding="utf-8", newline="\n")
    (work / "storyboard-data.json").write_text(json.dumps({"cards": [{"id": "card-1"}]}), encoding="utf-8")
    state["artifacts"]["storyboard"] = str(work / "storyboard.txt")
    rows, data = sb.load_storyboard(tmp_path, state, required=True)
    assert len(rows) == 7 and data["cards"][0]["id"] == "card-1"


def test_stage_order_runs_analysis_then_storyboard_then_render_stages():
    st = forge.EDIT_STAGES
    assert st.index("asr") < st.index("sfx") < st.index("storyboard")
    assert st.index("storyboard") < st.index("camera") < st.index("chroma") < st.index("broll")
    assert st.index("broll") < st.index("captions") < st.index("review") < st.index("bleep")
    assert st.index("bleep") < st.index("caption") < st.index("graphics") < st.index("audio")
    assert forge.stage_command({"artifacts": {}}, "storyboard") == "python scripts/storyboard.py"
    assert forge.STAGE_SCRIPT["storyboard"] == "storyboard.py"


def test_keep_switch_reads_sfx_and_music_rows():
    rows = sb.parse_storyboard(SAMPLE)
    assert sb.keep_switch(rows, "sfx") is True and sb.keep_switch(rows, "music") is True
    edited = SAMPLE.replace("sfx | - | - | yes", "sfx | - | - | no").replace(
        "music | - | - | yes", "music | - | - | no")
    rows2 = sb.parse_storyboard(edited)
    assert sb.keep_switch(rows2, "sfx") is False and sb.keep_switch(rows2, "music") is False
    assert sb.keep_switch(rows2, "missing") is True
