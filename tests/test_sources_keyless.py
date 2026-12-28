"""Keyless sources: Wikimedia Commons and NASA always ready; offline = clean skip."""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import broll  # noqa: E402
import stock  # noqa: E402


def _offline(monkeypatch):
    def boom(*_a, **_k):
        raise urllib.error.URLError("network is down")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr(stock.time, "sleep", lambda *_a, **_k: None)
    stock.reset_failures()
    stock._PAUSED.clear()
    stock._CALLS.clear()


def test_wikimedia_and_nasa_need_no_key(monkeypatch):
    monkeypatch.delenv("PIXABAY_API_KEY", raising=False)
    monkeypatch.delenv("COVERR_API_KEY", raising=False)
    monkeypatch.delenv("UNSPLASH_ACCESS_KEY", raising=False)
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    avail = stock.available_sources()
    assert avail["wikimedia"]["ready"] is True and avail["nasa"]["ready"] is True
    assert avail["wikimedia"]["key_env"] is None and avail["nasa"]["key_env"] is None
    assert stock.SOURCES["wikimedia"]["credit_required"] is True


def test_offline_search_skips_clean_without_raising(monkeypatch, tmp_path):
    _offline(monkeypatch)
    for fn in (stock.search_wikimedia, stock.search_nasa,
               stock.search_wikimedia_videos, stock.search_nasa_videos):
        assert stock._guarded(fn, "waterfall", 2) == []
    assert stock.failures(), "the failure is recorded, not hidden"
    assert stock.search_videos("waterfall", 2) == []
    # the b-roll resolver must simply find nothing, never raise
    trace = []
    slot = {"text": "a crowded street market with cars", "start": 1.0, "end": 4.0, "hits": []}
    assert broll.resolve(slot, [], tmp_path, "9:16", trace) is None


def test_offline_download_returns_none_and_logs(monkeypatch, tmp_path):
    _offline(monkeypatch)
    asset = {"provider": "wikimedia", "kind": "video", "title": "File:Test.webm",
             "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Test.webm",
             "source": "https://commons.wikimedia.org/wiki/File:Test.webm",
             "license": "cc by-sa 4.0", "creator": "x"}
    assert stock.fetch_cached(asset, tmp_path) is None
    assert not list((tmp_path / "edit" / "library" / "broll").glob("*.webm")) \
        if (tmp_path / "edit" / "library" / "broll").is_dir() else True


def test_wikimedia_and_nasa_parse_offline_payloads(monkeypatch, tmp_path):
    """Parsers turn a real API shape into a usable asset with its credit URL."""
    wiki = {"query": {"pages": {"1": {
        "title": "File:Waterfall.webm",
        "imageinfo": [{"url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Waterfall.webm?download=1",
                       "descriptionurl": "https://commons.wikimedia.org/wiki/File:Waterfall.webm",
                       "mime": "video/webm", "width": 1920, "height": 1080,
                       "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
                                       "Artist": {"value": "<a href='#'>Jane Doe</a>"}}}],
        "categories": [{"title": "Category:Waterfalls"}]}}}}
    nasa = {"collection": {"items": [{
        "data": [{"title": "Earth from space", "nasa_id": "earth-1", "center": "NASA"}],
        "links": [{"href": "https://images-assets.nasa.gov/image/earth-1/earth-1~medium.jpg"}],
        "href": "https://images-api.nasa.gov/asset/earth-1"}]}}
    seen = []

    def fake_get(url, timeout=30, key=None):
        seen.append(url)
        if "images-api.nasa.gov/asset" in url:
            return ["https://images-assets.nasa.gov/video/earth-1/earth-1~mobile.mp4",
                    "https://images-assets.nasa.gov/video/earth-1/earth-1~orig.mp4"]
        if "images-api.nasa.gov/search" in url:
            return nasa
        return wiki

    monkeypatch.setattr(stock, "_get", fake_get)
    vids = stock.search_wikimedia_videos("waterfall", 2)
    assert vids and vids[0]["url"] == "https://upload.wikimedia.org/wikipedia/commons/a/ab/Waterfall.webm"
    assert vids[0]["source"] == "https://commons.wikimedia.org/wiki/File:Waterfall.webm"
    assert vids[0]["creator"] == "Jane Doe" and "cc by-sa" in vids[0]["license"]
    assert vids[0]["alt_url"].endswith("/Waterfall.webm.480p.vp9.webm")
    stills = stock.search_wikimedia("waterfall", 2)
    assert stills and stills[0]["source"].endswith("File:Waterfall.webm")
    nv = stock.search_nasa_videos("earth", 2)
    assert nv and nv[0]["kind"] == "video" and nv[0]["url"].endswith("earth-1~mobile.mp4")
    assert nv[0]["source"] == "https://images.nasa.gov/details/earth-1"
    assert nv[0]["license"].lower().startswith("public domain") and "nasa" in nv[0]["license"].lower()
    ni = stock.search_nasa("earth", 2)
    assert ni and ni[0]["url"].startswith("https://images-assets.nasa.gov/")
    assert known_credit(vids[0]) and known_credit(ni[0])

    # credit items carry the source URL for the credit line and credits.txt
    items = broll.credit_items([{"provider": "wikimedia", "title": vids[0]["title"],
                                 "creator": vids[0]["creator"], "source": vids[0]["source"],
                                 "license": vids[0]["license"], "license_url": None,
                                 "credit_required": True, "start": 0.0, "query": "waterfall"}])
    text = broll.credits_text(items, "clip.mp4")
    assert "https://commons.wikimedia.org/wiki/File:Waterfall.webm" in text
    assert "Source:" in text or "source" in text.lower()


def known_credit(asset: dict) -> bool:
    return bool(asset.get("source")) and str(asset["source"]).startswith("https://")
