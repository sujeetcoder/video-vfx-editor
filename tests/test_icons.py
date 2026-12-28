"""Local Iconify icon sets: no live API call, icon layout renders from local files."""
import json
import re
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import _icons  # noqa: E402


def test_no_live_iconify_api_anywhere():
    files = list((ROOT / "scripts").glob("*.py")) + list((ROOT / "motion3d").glob("*.mjs"))
    for f in files:
        if f.name == "_icons.py" or f.name == "test_icons.py":
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        assert "api.iconify.design" not in text, f"{f} calls the live Iconify API"
    src = (ROOT / "scripts" / "_icons.py").read_text(encoding="utf-8")
    # the docstring may say the name; no URL or request may use it
    assert not re.search(r"https?://api\.iconify\.design", src)


def test_local_sets_resolve_without_network(tmp_path, monkeypatch):
    import kenney
    monkeypatch.setattr(kenney, "ensure_for", lambda root, kind: [])  # keep the unit test offline

    def offline(*_a, **_k):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", offline)
    out = _icons.ensure_local(tmp_path)
    assert set(out["sets"]) >= {"lucide", "mdi"}
    for name, info in out["sets"].items():
        assert info["icon_count"] >= 5
        src = json.loads((_icons.local_dir(tmp_path, name) / "source.json").read_text(encoding="utf-8"))
        assert src["set"] == name and src["package"].startswith("@iconify-json/")
        assert src["set_size"] > 1000 and src["license"]
    got = _icons.resolve(tmp_path, "alert")
    assert got and got["set"] in ("lucide", "mdi")
    assert got["source"].startswith("iconify-local:@iconify-json/")
    assert Path(got["path"]).is_file() and "<svg" in Path(got["path"]).read_text(encoding="utf-8")
    index = json.loads(_icons.index_path(tmp_path).read_text(encoding="utf-8"))
    assert index["preferred"] in ("lucide", "mdi") and index["sets"]


def test_icon_layout_renders_from_local_set_only(tmp_path, monkeypatch):
    import kenney
    monkeypatch.setattr(kenney, "ensure_for", lambda root, kind: [])
    # pre-seed the local copy from the repo folder, then cut the network
    src_root = ROOT
    for name in _icons.ICON_SETS:
        dst = _icons.local_dir(tmp_path, name)
        dst.mkdir(parents=True, exist_ok=True)
        s = _icons.local_dir(src_root, name)
        if (s / "source.json").is_file():
            (dst / "source.json").write_text((s / "source.json").read_text(encoding="utf-8"), encoding="utf-8")
            for p in s.glob("*.svg"):
                (dst / p.name).write_bytes(p.read_bytes())
    calls = []

    def offline(req, *a, **k):
        calls.append(str(getattr(req, "full_url", req)))
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", offline)
    from _motion3d import render_card, renderer
    if not renderer(tmp_path):
        pytest.skip("three.js renderer is not installed here")
    got = _icons.resolve(tmp_path, "alert")
    assert got and got["set"] in ("lucide", "mdi")
    card = {"type": "icon", "scene": "icon", "placement": "inset", "icon": "alert",
            "text": "Warning", "kicker": "", "start": 0.0, "end": 2.0}
    marker = render_card(tmp_path, card, tmp_path / "frames")
    assert calls == [], "the icon render must not touch the network"
    assert marker["icon_set"] in ("lucide", "mdi")
    assert str(marker["icon_source"]).startswith("iconify-local:")
    assert marker["icon_file"] == got["path"]
    assert marker["safe"]["visible"] and marker["safe"]["inside_safe"]
    assert (tmp_path / "frames" / "0001.png").is_file()
