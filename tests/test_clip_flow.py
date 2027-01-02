"""Tests for the clipping flow: highlight finding, clip gates and the clip CLI."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import clipfind  # noqa: E402
import _clipgates as clipgates  # noqa: E402
import shorts  # noqa: E402


def make_words(sentences, start=0.0):
    """Build word timings: sentences is [(text, gap_after)] in words."""
    words, t = [], start
    for text, pause in sentences:
        for tok in text.split():
            dur = 0.30
            words.append({"w": tok, "s": round(t, 3), "e": round(t + dur, 3)})
            t += dur + 0.05
        t += pause
    return words


def sample_transcript(total_pause=1.2):
    words = make_words([
        ("क्या आप जानते हैं कि 90 प्रतिशत लोग यह गलती करते हैं?", 0.9),
        ("यह सबसे बड़ा सीक्रेट है जो कोई नहीं बताता।", 0.9),
        ("आज मैं आपको तीन आसान तरीके बताऊंगा।", 0.9),
        ("पहला तरीका है समय पर सोना और सुबह जल्दी उठना।", 0.9),
        ("दूसरा तरीका है रोज व्यायाम करना और पानी पीना।", 0.9),
        ("और तीसरा तरीका है सीखते रहना और मेहनत करना।", 0.9),
        ("यह बिल्कुल सच में काम करता है।", 0.9),
        ("तो अब आप भी इसे आज से शुरू करें।", total_pause),
    ])
    return {"words": words, "duration": words[-1]["e"] + 1.0}


def test_sentence_units_split_on_punctuation_and_pause():
    words = make_words([("पहला वाक्य है।", 0.2), ("दूसरा वाक्य है", 0.0),
                        ("और तीसरा हिस्सा है।", 1.0), ("नया वाक्य शुरू होता है", 0.0)])
    # the 1.0 s pause closes a unit even without punctuation; sentences 2 and 3
    # are contiguous without punctuation, so they form one unit
    units = clipfind.sentence_units(words)
    assert len(units) == 3
    assert units[0]["text"].startswith("पहला")
    assert units[0]["closed_by_punct"] is True
    assert "दूसरा" in units[1]["text"] and "तीसरा" in units[1]["text"]
    assert units[1]["closed_by_punct"] is True
    assert units[2]["text"].startswith("नया")
    for u in units:
        assert u["words"][0]["s"] == u["start"]


def test_windows_respect_length_range_and_snap_to_sentences():
    tr = sample_transcript()
    units = clipfind.sentence_units(tr["words"])
    windows = clipfind.build_sentence_windows(units, (3.0, 8.0))
    assert windows
    for w in windows:
        assert 3.0 - 0.01 <= w["dur"] <= 8.0
        assert w["in"] == units[w["i"]]["start"]
        assert w["out"] == units[w["j"]]["end"]
    # every unit start is a legal window start: no mid-sentence boundaries
    starts = {w["i"] for w in windows}
    assert 0 in starts


def test_score_prefers_hook_numbers_and_complete_end():
    tr = sample_transcript()
    units = clipfind.sentence_units(tr["words"])
    win_a = {"i": 0, "j": 1, "in": units[0]["start"], "out": units[1]["end"]}
    win_b = {"i": 2, "j": 3, "in": units[2]["start"], "out": units[3]["end"]}
    res_a = clipfind.score_highlight(win_a, units, tr["duration"], 2.6)
    res_b = clipfind.score_highlight(win_b, units, tr["duration"], 2.6)
    assert res_a["signals"]["hook"] > res_b["signals"]["hook"]
    assert res_a["signals"]["facts"] > 0
    assert res_a["detail"]["question"] is True
    assert res_a["signals"]["complete"] >= 0.8
    assert "question" in res_a["reason"] or "number" in res_a["reason"]


def test_score_dead_air_lowers_no_dead_air():
    tr = sample_transcript()
    units = clipfind.sentence_units(tr["words"])
    win = {"i": 0, "j": 0, "in": units[0]["start"], "out": units[0]["end"]}
    ok = clipfind.score_highlight(win, units, tr["duration"], 2.6)
    # add a 4 s pause inside the same window
    words = [dict(w) for w in units[0]["words"]]
    for w in words[2:]:
        w["s"] += 4.0
        w["e"] += 4.0
    units2 = [{"start": words[0]["s"], "end": words[-1]["e"], "words": words,
               "text": units[0]["text"], "closed_by_pause": True, "closed_by_punct": True}]
    win2 = {"i": 0, "j": 0, "in": units2[0]["start"], "out": units2[0]["end"]}
    bad = clipfind.score_highlight(win2, units2, tr["duration"], 2.6)
    assert bad["signals"]["no_dead_air"] < ok["signals"]["no_dead_air"]
    assert bad["detail"]["max_gap"] >= 3.9


def test_find_highlights_ranked_non_overlapping_sentence_snapped():
    tr = sample_transcript()
    payload = clipfind.find_highlights(tr, tr["duration"],
                                       {"len": [4.0, 10.0], "count": 2, "topic": "सीक्रेट"})
    assert payload["count"] == 2
    clips = payload["clips"]
    assert [c["id"] for c in clips] == [1, 2]
    assert clips[0]["score"] >= clips[1]["score"]
    a, b = sorted(clips, key=lambda c: c["start"])
    assert a["end"] <= b["start"] + 1e-6
    for c in clips:
        assert 4.0 - 0.15 <= c["duration"] <= 10.0 + 0.15
        assert c["hook_title"]
        assert c["reason"]
        assert "topic" in c["signals"]
    # the topic word is in the first ranked clip
    assert "सीक्रेट" in clips[0].get("text", "") or clips[0]["signals"]["topic"] == 1.0
    assert "not a virality prediction" in payload["note"]


def test_padded_window_never_cuts_a_word():
    tr = sample_transcript()
    words = tr["words"]
    units = clipfind.sentence_units(words)
    win = {"i": 1, "j": 2, "in": units[1]["start"], "out": units[2]["end"]}
    pad = clipfind.padded_window(win, words, tr["duration"])
    assert pad["start"] <= win["in"]
    assert pad["end"] >= win["out"]
    for w in words:
        s, e = float(w["s"]), float(w["e"])
        # no word may straddle the clip boundary
        assert not (s < pad["start"] - 1e-6 < e)
        assert not (s < pad["end"] - 1e-6 < e)
    assert pad["duration"] == pytest.approx(pad["end"] - pad["start"], abs=1e-3)


def test_short_source_returns_one_whole_span_clip_with_shortfall():
    words = make_words([("यह एक छोटा वीडियो है जिसमें सिर्फ दस सेकंड की बात है।", 0.4),
                        ("फिर भी इसमें एक पूरा विचार है और एक साफ संदेश है।", 0.4),
                        ("इसलिए इससे एक छोटा क्लिप बन सकता है।", 0.4)])
    tr = {"words": words, "duration": words[-1]["e"] + 0.5}
    payload = clipfind.find_highlights(tr, tr["duration"], {"len": [20.0, 60.0], "count": 3})
    assert payload["count"] == 1
    assert "short source" in payload["shortfall"]
    assert payload["clips"][0]["start"] == 0.0
    assert payload["clips"][0]["end"] <= tr["duration"]


def test_too_short_source_gives_no_clips_and_a_reason():
    words = make_words([("हाय।", 0.0)])
    tr = {"words": words, "duration": 3.0}
    payload = clipfind.find_highlights(tr, 3.0, {"len": [20.0, 60.0], "count": 1})
    assert payload["clips"] == []
    assert "needs at least" in payload["shortfall"]


def test_sentence_boundary_check_flags_mid_sentence_cut():
    tr = sample_transcript()
    words = tr["words"]
    units = clipfind.sentence_units(words)
    good = clipgates.sentence_boundary_check(words, units, units[0]["start"],
                                             units[1]["end"])
    assert good["ok"] is True
    # cut in the middle of the first sentence: its last word is not a unit edge
    mid = (units[0]["words"][1]["s"] + units[0]["words"][1]["e"]) / 2
    bad = clipgates.sentence_boundary_check(words, units, mid, units[1]["end"])
    assert bad["ok"] is False
    assert bad["value"]["cut_words"] or not bad["value"]["start_on_sentence"]


def test_parse_srt_and_caption_gate_off_by_request():
    cues = clipgates._parse_srt(ROOT / "tests" / "does-not-exist.srt")
    assert cues == []
    meta = {"duration": 10.0, "captions": {"enabled": False}, "bleep": {"enabled": False}}
    res = clipgates.captions_sync_gate(Path("x.mp4"), meta, [{"w": "a", "s": 0.0, "e": 1.0}])
    assert res["ok"] is True and res["value"]["off_by_request"] is True
    res = clipgates.sensitive_words_gate(Path("x.mp4"), meta, None, None, None)
    assert res["ok"] is True and res["value"]["off_by_request"] is True


def test_hook_gate_fails_without_hook_and_reports_reason(tmp_path):
    meta = {"clip": 1, "start": 0.0, "end": 10.0, "duration": 10.0,
            "platform": {"width": 1080, "height": 1920},
            "hook": {"enabled": False}}
    res = clipgates.hook_burned_check(tmp_path / "clip.mp4", meta, 30.0)
    assert res["ok"] is False
    meta["hook"] = {"enabled": True, "start": 0.05, "end": 2.6, "text": "Hook title",
                    "ass": str(tmp_path / "missing.ass")}
    res = clipgates.hook_burned_check(tmp_path / "clip.mp4", meta, 30.0)
    assert res["ok"] is False
    assert any("ASS" in i for i in res["value"]["issues"])


def test_clip_answers_coerce_and_reject():
    ans = shorts._coerce_answers(dict(shorts.DEFAULTS))
    assert ans["aspect"] == "9:16" and ans["count"] == 3
    with pytest.raises(Exception):
        shorts._coerce_answers({**shorts.DEFAULTS, "aspect": "4:3"})
    with pytest.raises(Exception):
        shorts._coerce_answers({**shorts.DEFAULTS, "min_len": 60, "max_len": 20})
    with pytest.raises(Exception):
        shorts._coerce_answers({**shorts.DEFAULTS, "caption_style": "nope"})
    off = shorts._coerce_answers({**shorts.DEFAULTS, "lang": "none"})
    assert off["caption_style"] == "none"
    assert shorts._onoff("off", "bleep") == "off"
    assert shorts._onoff("on", "bleep") == "on"


def test_resolve_answers_from_file_and_flags(tmp_path):
    import argparse
    import json
    p = tmp_path / "clip.json"
    p.write_text(json.dumps({"answers": {"count": 2, "aspect": "1:1", "min_len": 12,
                                         "max_len": 30, "bleep": "off"}}), encoding="utf-8")
    args = argparse.Namespace(answers=str(p), aspect=None, count=None, min_len=None, max_len=None,
                              lang="en", caption_style=None, grade=None, grade_look=None,
                              bleep=None, topic=None, music=None, sfx=None, end_card=None,
                              broll=None, no_ask=True)
    ans = shorts.resolve_answers(args, can_prompt=False)
    assert ans["count"] == 2 and ans["aspect"] == "1:1"
    assert ans["lang"] == "en" and ans["bleep"] == "off"
    assert ans["min_len"] == 12.0 and ans["max_len"] == 30.0


def test_source_key_stable_for_paths_and_urls():
    assert shorts.source_key("D:/x/My Video (1).mp4") == "My_Video_1"
    k = shorts.source_key("https://example.com/watch?v=abc")
    assert k.startswith("url-") and len(k) == 12
    assert k == shorts.source_key("https://example.com/watch?v=abc")


def test_hook_and_end_card_ass_are_valid_and_escape(tmp_path):
    ass = shorts.hook_ass_file("सबसे बड़ा {राज}", 0.05, 2.6, 1080, 1920, "shorts-pop", "hi", tmp_path)
    text = ass.read_text(encoding="utf-8")
    assert "[Script Info]" in text and "Dialogue:" in text
    assert "PlayResX: 1080" in text and "PlayResY: 1920" in text
    assert "{राज}" not in text
    assert "(राज)" in text
    assert "1" not in text.replace("1080", "").replace("1920", "").split("[Events]")[1].split("\n")[0]
    end = shorts.end_card_ass_file("Hook title", 8.2, 10.0, 1080, 1920, "shorts-pop", "en", tmp_path)
    et = end.read_text(encoding="utf-8")
    assert "Dialogue: 1," in et and "Dialogue: 2," in et
    assert "Watch the full video" in et
    assert "\\fad(200,220)" in et


def test_crop_plan_same_aspect_and_vertical_track(tmp_path):
    same = shorts._crop_plan([], 0.0, 10.0, 1920, 1080, "16:9", 1920, 1080)
    assert same["mode"] == "same-aspect"
    assert "crop=" not in same["chain"]
    faces = [(t / 10.0, 0.4 + 0.1 * (t % 2), 0.4, 0.2) for t in range(0, 80)]
    vert = shorts._crop_plan(faces, 0.0, 8.0, 1920, 1080, "9:16", 1080, 1920)
    assert vert["mode"] == "face-tracked"
    assert "crop=" in vert["chain"] and "scale=1080:1920" in vert["chain"]
    assert 0.0 <= vert["info"]["crop_keep"] <= 1.0
    assert vert["info"]["keyframes"] <= 40


def test_clip_words_masks_and_clamps_timeline():
    words = [{"w": "hello", "s": 9.8, "e": 10.1}, {"w": "badword", "s": 10.2, "e": 10.5},
             {"w": "bye", "s": 12.0, "e": 12.2}]
    wl = {"badword": 1}
    raw, masked = shorts._clip_words(words, 10.0, 12.5, wl)
    assert [w["w"] for w in raw] == ["hello", "badword", "bye"]
    assert raw[0]["s"] == 0.0
    assert masked[1]["w"] != "badword"
    assert len(masked[1]["w"]) == len("badword")


def test_face_geometry_check_and_crop_interpolation():
    path = [[0.0, 0.0, 0.0], [2.0, 100.0, 50.0]]
    assert clipgates._crop_at(path, 1.0) == (50.0, 25.0)
    assert clipgates._crop_at(path, -1.0) == (0.0, 0.0)
    assert clipgates._crop_at(path, 9.0) == (100.0, 50.0)
    cam_ok = {"crop": {"w": 486, "h": 864, "path": [[0.0, 700.0, 100.0]]},
              "face_boxes": [[0.0, 720.0, 180.0, 960.0, 520.0]]}
    res = clipgates.face_geometry_check(cam_ok)
    assert res["available"] is True and res["ok"] is True and res["boxes"] == 1
    cam_bad = {"crop": {"w": 486, "h": 864, "path": [[0.0, 700.0, 100.0]]},
               "face_boxes": [[0.0, 500.0, 180.0, 760.0, 520.0]]}
    res = clipgates.face_geometry_check(cam_bad)
    assert res["ok"] is False and res["outside"]
    assert clipgates.face_geometry_check({})["available"] is False
    # A face box as wide as the frame is measured at 88% round its centre: a
    # near-centre box passes, a box whose centre is off the crop fails.
    cam_huge = {"crop": {"w": 606, "h": 1080, "path": [[0.0, 684.0, 0.0]]},
                "face_boxes": [[0.0, 661.0, 111.0, 1280.0, 755.0]]}
    res = clipgates.face_geometry_check(cam_huge)
    assert res["ok"] is True and res["shrunk"] == 1
    cam_huge_off = {"crop": {"w": 606, "h": 1080, "path": [[0.0, 684.0, 0.0]]},
                    "face_boxes": [[0.0, 400.0, 111.0, 1019.0, 755.0]]}
    assert clipgates.face_geometry_check(cam_huge_off)["ok"] is False
    # 2% of the frame side is measurement slack (606 -> 12 px); more fails
    cam_near = {"crop": {"w": 606, "h": 1080, "path": [[0.0, 472.0, 0.0]]},
                "face_boxes": [[0.0, 464.0, 82.0, 928.0, 565.0]]}
    assert clipgates.face_geometry_check(cam_near)["ok"] is True
    cam_far = {"crop": {"w": 606, "h": 1080, "path": [[0.0, 472.0, 0.0]]},
               "face_boxes": [[0.0, 420.0, 82.0, 884.0, 565.0]]}
    assert clipgates.face_geometry_check(cam_far)["ok"] is False


def test_crop_plan_stores_crop_path_and_face_boxes():
    faces = [(t / 10.0, 0.38, 0.3, 0.24) for t in range(0, 80)]
    vert = shorts._crop_plan(faces, 0.0, 8.0, 1920, 1080, "9:16", 1080, 1920)
    info = vert["info"]
    assert info["crop"]["w"] > 0 and info["crop"]["h"] > 0
    assert info["crop"]["path"] and info["crop"]["src_w"] == 1920
    assert info["face_boxes"]
    geo = clipgates.face_geometry_check(info)
    assert geo["available"] is True and geo["ok"] is True


def test_hook_title_drops_leading_crumb_and_trailing_connector():
    words = make_words([("में... पास हर एक के तंत्र कैसे कर रहे है।", 0.9),
                        ("दूसरा वाक्य यहाँ है।", 0.9)])
    units = clipfind.sentence_units(words)
    # The crumb "में..." closes a sentence unit on its own; a real clip window
    # spans the next sentence too (j > i), so the title comes from that one.
    assert len(units) >= 2 and units[0]["text"] == "में..."
    win = {"i": 0, "j": 1, "in": units[0]["start"], "out": units[1]["end"]}
    title = clipfind.hook_title(units, win)
    assert not title.startswith("में")
    assert title.startswith("पास")
    assert 0 < len(title) <= 46
    words2 = make_words([("यह बात यहाँ के", 0.9), ("दूसरा वाक्य है।", 0.9)])
    units2 = clipfind.sentence_units(words2)
    win2 = {"i": 1, "j": 1, "in": units2[1]["start"], "out": units2[1]["end"]}
    t2 = clipfind.hook_title(units2, win2)
    assert not any(t2.endswith(" " + c) for c in ("के", "का", "की", "और"))
    # a title never ends on a dangling connector: trim the last word of this unit
    words3 = make_words([("पहले पास हर एक के", 0.9)])
    units3 = clipfind.sentence_units(words3)
    t3 = clipfind.hook_title(units3, {"i": 0, "j": 0, "in": 0.0, "out": 3.0})
    assert not any(t3.endswith(" " + c) for c in ("के", "का", "की", "और", "में"))


def test_gate_report_format_lists_warn_and_fail():
    report = {"counts": {"pass": 8, "warn": 1, "fail": 1}, "total": 10,
              "gates": [{"id": "clip_count", "status": "warn", "target": "count"},
                        {"id": "playable", "status": "fail", "target": "playable"}],
              "clips": [{"clip": 1, "status": "fail",
                         "gates": {"playable": {"status": "fail"}}}]}
    text = clipgates.format_report(report)
    assert "clip 01" in text and "playable:fail" in text
    assert "8 pass, 1 warn, 1 fail" in text


def test_clipfind_ranked_table_lists_rank():
    table = clipfind.ranked_table({"clips": [{"id": 1, "start": 1.0, "end": 21.0, "score": 0.7,
                                              "hook_title": "Title", "reason": "why"}]})
    assert "| 1 | 1.0-21.0s" in table and "Title" in table
