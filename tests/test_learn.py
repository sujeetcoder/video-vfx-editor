"""Phase 7: learn a style profile from a reference video."""
import json
import shutil
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _learn  # noqa: E402
import _profile  # noqa: E402
from _contract import InvalidInput  # noqa: E402
from _paths import ffmpeg_bin  # noqa: E402


def _empty_measure():
    return {
        "source": "x.mp4", "file": "x.mp4", "sha1": "abc", "duration_s": 30.0, "fps": 30.0,
        "width": 1920, "height": 1080, "has_audio": False,
        "cuts": {"count": 0, "per_10s": 0.0, "avg_shot_s": 30.0, "median_shot_s": 30.0,
                 "cuts_per_min": 0.0, "confidence": "low"},
        "punch": {"count": 0, "strength": 1.0, "every_s": 30.0, "confidence": "low"},
        "push": {"start": 1.0, "end": 1.0, "moved_shots": 0, "shots_checked": 1, "confidence": "low"},
        "colour": {"grade": "none", "saturation_mean": 55.0, "contrast_std": 40.0,
                   "brightness_mean": 110.0, "warmth_rb": 1.0, "confidence": "low"},
        "captions": {"present": False, "position": "none", "size_pct": None, "lines_median": 0,
                     "words_per_line": None, "colour": "unknown", "word_by_word": None,
                     "changes_per_s": 0.0, "confidence": "low"},
        "transitions": {"type": "slide", "soft_events": 0, "avg_length_s": None, "confidence": "low"},
        "broll": {"share": 0.0, "typical_len_s": None, "run_count": 0, "hero": 0, "confidence": "low"},
        "overlays": {"moments": 0, "confidence": "low"},
        "audio": {"integrated_lufs": None, "true_peak_dbfs": None, "lra_lu": None,
                  "speech_lufs": None, "floor_lufs": None, "balance_db": None,
                  "music_detected": None, "sfx_transients_per_min": None, "pauses": 0,
                  "median_pause_s": None, "confidence": "unknown"},
        "bw_window_s": 0.0, "warnings": ["no captions detected"], "confidence": {"overall": "low"},
    }


def _rich_measure():
    m = _empty_measure()
    m.update({
        "duration_s": 45.0, "has_audio": True, "samples": 90,
        "cuts": {"count": 18, "per_10s": 4.0, "avg_shot_s": 2.37, "median_shot_s": 2.0,
                 "cuts_per_min": 24.0, "confidence": "medium"},
        "punch": {"count": 4, "strength": 1.104, "every_s": 9.3, "confidence": "medium"},
        "push": {"start": 1.0, "end": 1.125, "moved_shots": 3, "shots_checked": 5, "confidence": "medium"},
        "colour": {"grade": "bw-beats", "saturation_mean": 60.0, "saturation_std": 22.0,
                   "brightness_mean": 100.0, "warmth_rb": 0.0, "confidence": "medium",
                   "bw_window_s": 0.42},
        "captions": {"present": True, "position": "bottom", "size_pct": 0.075, "lines_median": 1,
                     "words_per_line": 1.0, "colour": "white", "word_by_word": True,
                     "changes_per_s": 2.4, "confidence": "medium"},
        "transitions": {"type": "light-leak", "soft_events": 3, "avg_length_s": 0.5, "confidence": "low"},
        "broll": {"share": 0.25, "typical_len_s": 3.0, "run_count": 3, "hero": 1, "confidence": "low"},
        "overlays": {"moments": 2, "confidence": "low"},
        "audio": {"integrated_lufs": -14.2, "true_peak_dbfs": -1.1, "lra_lu": 6.0,
                  "speech_lufs": -12.0, "floor_lufs": -30.0, "balance_db": -18.0,
                  "music_detected": True, "sfx_transients_per_min": 9.0, "pauses": 4,
                  "median_pause_s": 0.8, "confidence": "medium"},
    })
    return m


def test_topic_from_name():
    assert _learn.topic_from_name("Finance_Money_Reel_2024.mp4") == "finance money"
    assert _learn.topic_from_name("my final video edit.mp4") == ""
    assert _learn.topic_from_name("वित्त समाचार.mp4") == "वित्त समाचार"


def test_best_scale_finds_a_zoom():
    import cv2
    import numpy as np
    img = np.zeros((90, 160), dtype="uint8")
    rng = np.random.default_rng(3)
    img[:, :] = rng.integers(0, 90, size=(90, 160), dtype="uint8")
    cv2.rectangle(img, (40, 20), (120, 70), 230, -1)
    cv2.circle(img, (80, 45), 14, 20, -1)
    big = cv2.resize(img, (int(160 * 1.12), int(90 * 1.12)), interpolation=cv2.INTER_LINEAR)
    y0 = (big.shape[0] - 90) // 2
    x0 = (big.shape[1] - 160) // 2
    zoomed = big[y0:y0 + 90, x0:x0 + 160]
    s, corr, base = _learn.best_scale(img, zoomed)
    assert 1.08 <= s <= 1.16 and corr > base and corr > 0.9
    s2, corr2, base2 = _learn.best_scale(img, img)
    assert s2 == 1.0 and corr2 == pytest.approx(base2, abs=1e-6)


def test_profile_from_a_reference_with_nothing_still_valid(tmp_path):
    """No cuts, no captions, no b-roll, no audio: a valid profile with those features off."""
    prof = _learn.build_profile("quiet-ref", _empty_measure())
    assert prof["cut_rhythm"] == 0.2 and prof["shot_len"][0] <= prof["shot_len"][1]
    assert prof["push_in"] == [1.0, 1.0] and prof["punch_in"]["strength"] == 1.0
    assert prof["caption_preset"] == "minimal" and prof["caption_words_per_line"] == [3, 4]
    assert prof["colour_grade"] == "none" and prof["hero_broll"] == 0 and prof["bw_beats"] == 0.0
    assert prof["graphic_cards"] == ["lower-third", "end-card"]
    assert prof["sfx_db"] == -14.0 and prof["music_db"] == -24.0
    res = _learn.write_learned_profile(None, "quiet-ref", _empty_measure(), kind="documentary",
                                       topic="quiet", folder=tmp_path)
    assert Path(res["profile"]).is_file() and Path(res["summary"]).is_file() and Path(res["meta"]).is_file()
    loaded = _profile.load_profile("quiet-ref", tmp_path)      # same check the pipeline runs
    for key in _profile.KEYS:
        assert key in loaded, key
    assert _profile.shot_seconds(loaded) > 0 and _profile.motion_preset(loaded) == "none"
    assert "no captions detected" in Path(res["summary"]).read_text(encoding="utf-8")


def test_profile_from_a_rich_reference(tmp_path):
    m = _rich_measure()
    prof = _learn.build_profile("rich-ref", m)
    assert prof["name"] == "rich-ref" and prof["cut_rhythm"] == 4.0
    assert prof["shot_len"][0] <= 2.5 <= prof["shot_len"][1]       # 10 / rhythm sits inside the range
    assert prof["push_in"] == [1.0, 1.12] and _profile.motion_preset(prof) == "zoom-in"
    assert prof["punch_in"] == {"strength": 1.104, "every": 9.3}
    assert prof["caption_preset"] == "accuse" and prof["caption_words_per_line"] == [1, 1]
    assert prof["colour_grade"] == "bw-beats" and prof["bw_beats"] == 0.42
    assert prof["hero_broll"] == 1 and prof["transition"] == "light-leak"
    assert prof["sfx_db"] == -10.0 and prof["music_db"] == -22.0 and prof["min_silence"] == 0.64
    res = _learn.write_learned_profile(None, "rich-ref", m, kind="reel", topic="finance money",
                                       folder=tmp_path)
    data = json.loads(Path(res["profile"]).read_text(encoding="utf-8"))
    assert data == prof
    meta = json.loads(Path(res["meta"]).read_text(encoding="utf-8"))
    assert meta["kind"] == "reel" and meta["topic"] == "finance money"
    assert meta["source"] == "x.mp4" and meta["headline"]["colour_grade"] == "bw-beats"
    md = Path(res["summary"]).read_text(encoding="utf-8")
    assert "Learned style profile: rich-ref" in md and "Not copied" in md
    assert "-14.2 LUFS" in md and "word-by-word pop" in md and "--profile rich-ref" in md


def test_yellow_captions_choose_bold_yellow():
    m = _rich_measure()
    m["captions"].update({"colour": "yellow", "words_per_line": 3.0, "size_pct": 0.05})
    prof = _learn.build_profile("yellow", m)
    assert prof["caption_preset"] == "bold-yellow" and prof["caption_words_per_line"] == [3, 3]


def test_write_rules_name_kind_overwrite(tmp_path):
    ms = _empty_measure()
    for bad in ("Bad Name", "x", "a b", "UPPER!"):
        with pytest.raises(InvalidInput):
            _learn.write_learned_profile(None, bad, ms, folder=tmp_path)
    with pytest.raises(InvalidInput):
        _learn.write_learned_profile(None, "okname", ms, kind="cooking", folder=tmp_path)
    # a built-in profile is never overwritten
    (tmp_path / "tutorial.json").write_text("{}", encoding="utf-8")
    with pytest.raises(InvalidInput) as e:
        _learn.write_learned_profile(None, "tutorial", ms, folder=tmp_path, force=True)
    assert "built-in" in e.value.detail
    res = _learn.write_learned_profile(None, "mine", ms, kind="reel", folder=tmp_path)
    with pytest.raises(InvalidInput) as e2:
        _learn.write_learned_profile(None, "mine", ms, kind="reel", folder=tmp_path)
    assert "already exists" in e2.value.detail
    _learn.write_learned_profile(None, "mine", ms, kind="awareness", folder=tmp_path, force=True)
    assert _profile.load_meta("mine", tmp_path)["kind"] == "awareness"
    assert _profile.learned_profiles(tmp_path) == ["mine"]


def test_choose_profile_by_kind_and_topic(tmp_path):
    ms = _empty_measure()
    _learn.write_learned_profile(None, "money-reel", ms, kind="reel", topic="finance money", folder=tmp_path)
    a = json.loads((tmp_path / "money-reel.meta.json").read_text(encoding="utf-8"))
    a["learned_at"] = "2026-01-01T00:00:00Z"
    (tmp_path / "money-reel.meta.json").write_text(json.dumps(a), encoding="utf-8")
    _learn.write_learned_profile(None, "gym-reel", ms, kind="reel", topic="fitness gym", folder=tmp_path)
    _learn.write_learned_profile(None, "news-doc", ms, kind="documentary", topic="news", folder=tmp_path)
    assert _profile.choose_profile("reel", "money tips", folder=tmp_path) == "money-reel"
    assert _profile.choose_profile("reel", "gym workout", folder=tmp_path) == "gym-reel"
    assert _profile.choose_profile("documentary", "daily news", folder=tmp_path) == "news-doc"
    assert _profile.choose_profile("awareness", "anything", folder=tmp_path) == "tutorial"
    assert _profile.choose_profile("reel", "nothing matches", folder=tmp_path) == "gym-reel"  # newest
    assert _profile.choose_profile("auto", "money", folder=tmp_path) == "tutorial"
    assert _profile.choose_profile("reel", "money", folder=tmp_path, default="motivational") == "money-reel"
    assert _profile.choose_profile("other", "x", folder=tmp_path, default="motivational") == "motivational"


def _make_clip(path: Path, seconds: float = 4.0, with_audio: bool = True):
    import subprocess
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=15"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if with_audio:
        cmd += ["-c:a", "aac", "-shortest"]
    cmd += [str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not path.is_file():
        pytest.skip("ffmpeg cannot make the test clip: " + r.stderr[-200:])


def test_measure_reference_on_a_short_clip(tmp_path):
    clip = tmp_path / "ui_test_clip.mp4"
    _make_clip(clip, 4.0, True)
    m = _learn.measure_reference(clip)
    assert 3.0 <= m["duration_s"] <= 5.0
    assert m["samples"] >= 4 and m["has_audio"] is True
    for key in ("cuts", "punch", "push", "colour", "captions", "transitions", "broll",
                "overlays", "audio", "confidence", "warnings"):
        assert key in m, key
    assert m["colour"]["grade"] in _learn.GRADES
    assert m["colour"]["confidence"] in ("low", "medium", "high")
    assert m["audio"]["confidence"] in ("low", "medium", "unknown")
    assert m["audio"]["integrated_lufs"] is not None
    assert m["broll"]["confidence"] in ("low", "medium", "unknown")
    assert m["captions"]["confidence"] in ("low", "medium", "unknown")
    res = _learn.write_learned_profile(None, "ui-test-clip", m, kind="other", folder=tmp_path)
    loaded = _profile.load_profile("ui-test-clip", tmp_path)
    assert loaded["cut_rhythm"] > 0 and -30 <= loaded["sfx_db"] <= 0 and loaded["color" if False else "colour_grade"] in _learn.GRADES
    assert Path(res["summary"]).read_text(encoding="utf-8").count("|") > 10


def test_measure_reference_without_audio_or_cuts(tmp_path):
    clip = tmp_path / "silent_clip.mp4"
    _make_clip(clip, 3.0, False)
    m = _learn.measure_reference(clip)
    assert m["has_audio"] is False
    assert m["audio"]["confidence"] == "unknown" and m["audio"]["integrated_lufs"] is None
    assert any("no audio" in w for w in m["warnings"])
    res = _learn.write_learned_profile(None, "silent", m, kind="other", folder=tmp_path)
    loaded = _profile.load_profile("silent", tmp_path)
    assert loaded["sfx_db"] == -14.0 and loaded["music_db"] == -24.0 and loaded["min_silence"] == 0.45


def test_learn_video_dry_run_and_missing_file(tmp_path):
    from learn import learn_video
    clip = tmp_path / "finance_tips.mp4"
    clip.write_bytes(b"not a real video")
    res = learn_video(None, clip, "finance-tips", kind="reel", dry_run=True)
    assert res["dry_run"] is True and res["topic"] == "finance tips" and res["profile"] is None
    with pytest.raises(InvalidInput) as e:
        learn_video(None, tmp_path / "nope.mp4", "x-y", kind="reel")
    assert "reference video not found" in e.value.detail
    with pytest.raises(InvalidInput) as e2:
        learn_video(None, clip, "x-y", kind="cooking")
    assert "not known" in e2.value.detail


# --------------------------------------------------------------------------
# profile naming, source block and management
# --------------------------------------------------------------------------
def _fake_learn(monkeypatch, duration=30.0):
    import learn as learn_mod
    from _paths import sha1_file

    calls = []

    def fake_measure(path, dry_run=False):
        calls.append(Path(path))
        m = _empty_measure()
        m["source"] = str(path)
        m["file"] = Path(path).name
        m["sha1"] = sha1_file(path)[:12]
        m["duration_s"] = duration + len(calls)
        return m

    monkeypatch.setattr(learn_mod, "measure_reference", fake_measure)
    return learn_mod, calls


def test_suggest_profile_name_from_source_and_link():
    assert _learn.suggest_profile_name("flag_news_2026.mp4") == "flag-news-2026"
    assert _learn.suggest_profile_name("https://example.com/videos/flag_news_2026") == "flag-news-2026"
    assert _learn.suggest_profile_name("Finance_Money_Reel_2024.mp4", kind="reel") == "finance-money-2024-reel"
    long_name = _learn.suggest_profile_name("a" * 80 + ".mp4")
    assert len(long_name) <= _profile.NAME_MAX and _profile.NAME_RE.match(long_name)
    assert _profile.normalize_profile_name("  Flag News 2026! ") == "flag-news-2026"


def test_learn_gives_unique_name_and_source_block(tmp_path, monkeypatch):
    from _paths import sha1_file
    learn_mod, calls = _fake_learn(monkeypatch)
    clip = tmp_path / "flag_news_2026.mp4"
    clip.write_bytes(b"fake reference bytes")
    res = learn_mod.learn_video(None, clip, folder=tmp_path)
    assert res["name"] == "flag-news-2026" and res["renamed"] is False
    assert res["requested_name"] == "flag-news-2026" and res["same_source"] == []
    prof = json.loads(Path(res["profile"]).read_text(encoding="utf-8"))
    assert prof["name"] == "flag-news-2026"
    src = prof["source"]
    assert src["input"] == str(clip.resolve()) and src["path"] == str(clip.resolve())
    assert src["hash"] == sha1_file(clip)[:12] and src["learned_at"]
    meta = _profile.load_meta("flag-news-2026", tmp_path)
    assert meta["source_block"]["hash"] == src["hash"] and meta["source_block"]["learned_at"] == src["learned_at"]
    old_text = Path(res["profile"]).read_text(encoding="utf-8")
    # same source again, no --name: new variant, old profile untouched
    res2 = learn_mod.learn_video(None, clip, folder=tmp_path)
    assert res2["name"] == "flag-news-2026-2" and res2["renamed"] is True
    assert res2["same_source"] == ["flag-news-2026"]
    assert Path(res["profile"]).read_text(encoding="utf-8") == old_text
    # explicit name that is taken: variant reported, old untouched
    res3 = learn_mod.learn_video(None, clip, name="flag-news-2026", folder=tmp_path)
    assert res3["name"] == "flag-news-2026-3" and res3["renamed"] is True
    assert len(calls) == 3


def test_learn_name_collision_with_builtin_uses_variant_and_keeps_builtin(tmp_path, monkeypatch):
    learn_mod, _calls = _fake_learn(monkeypatch)
    builtin = tmp_path / "tutorial.json"
    builtin.write_text('{"name": "tutorial"}\n', encoding="utf-8")
    clip = tmp_path / "finance_tips.mp4"
    clip.write_bytes(b"fake reference bytes")
    res = learn_mod.learn_video(None, clip, name="Tutorial", folder=tmp_path, kind="reel")
    assert res["name"] == "tutorial-2" and res["renamed"] is True
    assert builtin.read_text(encoding="utf-8") == '{"name": "tutorial"}\n'
    res2 = learn_mod.learn_video(None, clip, name="tutorial", folder=tmp_path, kind="reel")
    assert res2["name"] == "tutorial-3"
    assert builtin.read_text(encoding="utf-8") == '{"name": "tutorial"}\n'
    # a direct write to a built-in name is refused too, even with force
    with pytest.raises(InvalidInput) as e:
        _learn.write_learned_profile(None, "tutorial", _empty_measure(), folder=tmp_path, force=True)
    assert "built-in" in e.value.detail


def test_learn_interactive_asks_name_lists_taken_names_and_empty_keeps_suggestion(tmp_path, monkeypatch):
    learn_mod, _calls = _fake_learn(monkeypatch)
    (tmp_path / "tutorial.json").write_text("{}", encoding="utf-8")
    _learn.write_learned_profile(None, "old-style", _empty_measure(), folder=tmp_path)
    clip = tmp_path / "flag_news_2026.mp4"
    clip.write_bytes(b"fake reference bytes")
    questions = []

    def ask(question):
        questions.append(question)
        return ""

    res = learn_mod.learn_video(None, clip, folder=tmp_path, ask=ask)
    assert res["name"] == "flag-news-2026"
    assert len(questions) == 1
    assert "Profile name [flag-news-2026]" in questions[0]
    assert "tutorial" in questions[0] and "old-style" in questions[0]
    # a typed human name is cleaned to lowercase dashes
    other = tmp_path / "other_reference.mp4"
    other.write_bytes(b"another reference")
    answers = iter(["My New Look!"])
    res2 = learn_mod.learn_video(None, other, folder=tmp_path, ask=lambda q: next(answers))
    assert res2["name"] == "my-new-look"


def test_learn_from_link_keeps_link_source_block(tmp_path, monkeypatch):
    learn_mod, _calls = _fake_learn(monkeypatch)
    url = "https://example.com/videos/flag_news_2026"
    downloaded = tmp_path / "downloaded.mp4"
    downloaded.write_bytes(b"downloaded reference")
    seen = []

    def fake_download(link, root, dry_run=False):
        seen.append(link)
        return {"kind": "url", "source": link, "path": str(downloaded), "dry_run": dry_run}

    monkeypatch.setattr(learn_mod, "_download_reference", fake_download)
    res = learn_mod.learn_video(None, url, folder=tmp_path)
    assert seen == [url] and res["name"] == "flag-news-2026"
    prof = json.loads(Path(res["profile"]).read_text(encoding="utf-8"))
    src = prof["source"]
    assert src["input"] == url and src["link"] == url and src["hash"]
    assert _profile.load_meta(res["name"], tmp_path)["source"] == url


def test_same_source_asks_add_or_replace_and_names_old_profile(tmp_path, monkeypatch):
    learn_mod, calls = _fake_learn(monkeypatch)
    clip = tmp_path / "flag_news_2026.mp4"
    clip.write_bytes(b"fake reference bytes")
    first = learn_mod.learn_video(None, clip, folder=tmp_path)
    old_path = Path(first["profile"])
    old_text = old_path.read_text(encoding="utf-8")
    questions = []
    answers = iter(["add", ""])

    def ask_add(question):
        questions.append(question)
        return next(answers)

    added = learn_mod.learn_video(None, clip, folder=tmp_path, ask=ask_add)
    assert any("flag-news-2026" in q and "replace" in q for q in questions)
    assert added["name"] == "flag-news-2026-2" and added["replaced"] is None
    assert old_path.read_text(encoding="utf-8") == old_text
    old_meta = _profile.load_meta("flag-news-2026", tmp_path)
    rep_questions = []

    def ask_replace(question):
        rep_questions.append(question)
        return "replace"

    replaced = learn_mod.learn_video(None, clip, folder=tmp_path, ask=ask_replace)
    assert replaced["name"] == "flag-news-2026" and replaced["replaced"] == "flag-news-2026"
    assert len(rep_questions) == 1 and "flag-news-2026" in rep_questions[0]
    assert old_path.is_file()
    new_meta = _profile.load_meta("flag-news-2026", tmp_path)
    assert new_meta["measurements"]["duration_s"] != old_meta["measurements"]["duration_s"]
    assert len(calls) == 3


def test_profiles_list_rename_and_remove_paths(tmp_path):
    (tmp_path / "tutorial.json").write_text('{"name": "tutorial"}\n', encoding="utf-8")
    _learn.write_learned_profile(None, "my-reel", _rich_measure(), kind="reel",
                                 topic="finance money", folder=tmp_path)
    entries = _profile.list_profiles(tmp_path)
    by = {e["name"]: e for e in entries}
    assert [e["name"] for e in entries] == ["tutorial", "my-reel"]
    assert by["tutorial"]["kind"] == "built-in" and by["tutorial"]["source"] == "built-in"
    assert by["my-reel"]["kind"] == "learned" and by["my-reel"]["source"] == "x.mp4"
    assert by["my-reel"]["date"] and by["my-reel"]["meta"]
    table = _profile.format_profile_table(entries)
    assert "NAME" in table and "tutorial" in table and "built-in" in table and "learned" in table and "my-reel" in table
    # rename asks yes first; no keeps the old files
    asked = []
    no = _profile.rename_learned_profile("my-reel", "renamed-reel", folder=tmp_path,
                                         ask=lambda q: asked.append(q) or "no")
    assert no["cancelled"] is True and (tmp_path / "my-reel.json").is_file()
    assert not (tmp_path / "renamed-reel.json").exists()
    assert "my-reel" in asked[0] and "renamed-reel" in asked[0]
    with pytest.raises(InvalidInput):
        _profile.rename_learned_profile("my-reel", "no-confirm", folder=tmp_path)
    # built-in rename is refused
    with pytest.raises(InvalidInput) as e_builtin:
        _profile.rename_learned_profile("tutorial", "other", folder=tmp_path, ask=lambda q: "yes")
    assert "built-in" in e_builtin.value.detail
    # rename cleans the name, updates contents and removes old files
    renamed = _profile.rename_learned_profile("my-reel", "Renamed Reel", folder=tmp_path,
                                              ask=lambda q: "yes")
    assert renamed["renamed"] is True and renamed["name"] == "renamed-reel"
    for ext in ("json", "meta.json", "md"):
        assert (tmp_path / f"renamed-reel.{ext}").is_file()
        assert not (tmp_path / f"my-reel.{ext}").exists()
    prof = json.loads((tmp_path / "renamed-reel.json").read_text(encoding="utf-8"))
    meta = _profile.load_meta("renamed-reel", tmp_path)
    md = (tmp_path / "renamed-reel.md").read_text(encoding="utf-8")
    assert prof["name"] == "renamed-reel" and meta["name"] == "renamed-reel"
    assert meta["profile_file"] == "renamed-reel.json" and "--profile renamed-reel" in md
    # rename onto a built-in is refused and leaves the built-in untouched
    with pytest.raises(InvalidInput) as e_exist:
        _profile.rename_learned_profile("renamed-reel", "tutorial", folder=tmp_path, yes=True)
    assert "already exists" in e_exist.value.detail
    assert (tmp_path / "tutorial.json").read_text(encoding="utf-8") == '{"name": "tutorial"}\n'
    # built-in remove is refused plainly, even with yes
    with pytest.raises(InvalidInput) as e_rm_builtin:
        _profile.remove_learned_profile("tutorial", folder=tmp_path, yes=True)
    assert "built-in" in e_rm_builtin.value.detail and "cannot be removed" in e_rm_builtin.value.detail
    assert (tmp_path / "tutorial.json").is_file()
    # remove asks yes; no cancels; yes deletes all three learned files
    rm_asked = []
    kept = _profile.remove_learned_profile("renamed-reel", folder=tmp_path,
                                           ask=lambda q: rm_asked.append(q) or "no")
    assert kept["cancelled"] is True and (tmp_path / "renamed-reel.json").is_file()
    assert "renamed-reel" in rm_asked[0]
    with pytest.raises(InvalidInput):
        _profile.remove_learned_profile("renamed-reel", folder=tmp_path)
    gone = _profile.remove_learned_profile("renamed-reel", folder=tmp_path, yes=True)
    assert gone["removed"] is True
    for ext in ("json", "meta.json", "md"):
        assert not (tmp_path / f"renamed-reel.{ext}").exists()
    assert [e["name"] for e in _profile.list_profiles(tmp_path)] == ["tutorial"]


def test_learned_profile_loads_in_plan_and_bad_name_lists_available(tmp_path):
    res = _learn.write_learned_profile(None, "money-reel", _rich_measure(), kind="reel",
                                       topic="finance money", folder=tmp_path)
    loaded = _profile.load_profile("money-reel", tmp_path)
    assert loaded["name"] == "money-reel" and loaded["source"]["input"] == "x.mp4"
    plan = {"cut": {}, "captions": {}, "audio": {}, "broll": {}}
    out = _profile.apply_profile(plan, loaded)
    assert out["video_type"] == "money-reel"
    assert out["profile"]["name"] == "money-reel"
    assert out["profile"]["numbers"]["cut_rhythm"] == 4.0
    assert out["captions"]["style"] == "accuse" and out["motion"]["preset"] == "zoom-in"
    with pytest.raises(InvalidInput) as e:
        _profile.load_profile("missing-style", tmp_path)
    assert "missing-style" in e.value.detail and "use one of" in (e.value.fix or "")
    assert "money-reel" in e.value.fix


def test_forge_profiles_cli_json_lists_learned_and_builtin(tmp_path, monkeypatch, capsys):
    import forge
    (tmp_path / "edit").mkdir()
    (tmp_path / "tutorial.json").write_text('{"name": "tutorial"}\n', encoding="utf-8")
    _learn.write_learned_profile(None, "cli-style", _empty_measure(), kind="reel", folder=tmp_path)
    monkeypatch.setattr(_profile, "PROFILE_DIR", tmp_path)
    rc = forge.main(["profiles", "--json", "--project", str(tmp_path)])
    assert rc == 0
    lines = [ln for ln in capsys.readouterr().out.strip().splitlines() if ln.strip().startswith("{")]
    env = json.loads(lines[-1])
    names = {e["name"]: e for e in env["output"]}
    assert "tutorial" in names and names["tutorial"]["kind"] == "built-in"
    assert "cli-style" in names and names["cli-style"]["kind"] == "learned"
    assert names["cli-style"]["source"] == "x.mp4" and names["cli-style"]["date"]
