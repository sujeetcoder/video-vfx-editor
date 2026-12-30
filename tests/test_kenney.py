"""Kenney CC0 packs: catalogue, downloader, selector; mocked failures stay quiet."""
import io
import json
import sys
import urllib.request
import wave
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import kenney  # noqa: E402
import sfx  # noqa: E402


def _zip_bytes(paths: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in paths.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_catalogue_has_sfx_and_icon_packs_with_cc0():
    kinds = {spec["kind"] for spec in kenney.CATALOGUE.values()}
    assert {"sfx", "icons"} <= kinds
    for name, spec in kenney.CATALOGUE.items():
        assert spec["license"] == "CC0 1.0" and spec["page"].startswith("https://kenney.nl/assets/")
        assert spec["pack_id"] == ("assets/" + name).encode().hex()


def test_download_fails_quietly_and_sfx_still_builds(tmp_path, monkeypatch):
    def offline(*_a, **_k):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", offline)
    assert kenney.ensure_pack(tmp_path, "interface-sounds") is None
    assert kenney.ensure_for(tmp_path, "sfx") == []
    assert kenney.select_sfx(tmp_path, "pop") is None
    work = tmp_path / "work"
    lib = sfx.ensure_library(work, root=tmp_path)       # no network: synth recipes only
    assert len(lib) == len(sfx.KINDS)
    for kind in sfx.KINDS:
        assert (work / f"{kind}.wav").is_file()
    sources = sfx.library_sources(work)
    assert all(sources[k]["source"] == "synth" for k in sfx.KINDS)
    # the design stage still works with the library on disk
    assert lib


def test_ensure_pack_extracts_and_keeps_licence_with_mocked_network(tmp_path, monkeypatch):
    calls = []

    def fake_http(url, *, referer=None, timeout=20, cap=0):
        calls.append({"url": url, "referer": referer})
        if "download-link" in url:
            return json.dumps({"url": "https://kenney.test/pack.zip"}).encode()
        return _zip_bytes({
            "License.txt": b"CC0 1.0 Universal",
            "Audio/pluck_002.ogg": b"OggS-not-real",
            "../escape.txt": b"must not land outside",
            "source_bad/../../evil.txt": b"no",
        })

    monkeypatch.setattr(kenney, "_http_bytes", fake_http)
    dest = kenney.ensure_pack(tmp_path, "interface-sounds")
    assert dest is not None and dest.is_dir()
    assert (dest / "License.txt").is_file()
    assert (dest / "Audio" / "pluck_002.ogg").is_file()
    meta = json.loads((dest / "source.json").read_text(encoding="utf-8"))
    assert meta["pack"] == "interface-sounds" and meta["license"] == "CC0 1.0"
    assert meta["page"] == CATALOGUE_PAGE and meta["license_file"] == "License.txt"
    assert not (tmp_path / "edit" / "library" / "escape.txt").exists()
    assert calls and calls[0]["referer"] == CATALOGUE_PAGE
    # second call uses the local folder: no network
    calls.clear()
    again = kenney.ensure_pack(tmp_path, "interface-sounds")
    assert again == dest and calls == []
    picked = kenney.select_sfx(tmp_path, "pop")
    assert picked and picked["pack"] == "interface-sounds" and picked["file"] == "Audio/pluck_002.ogg"
    assert picked["source"].startswith("kenney:interface-sounds:")


CATALOGUE_PAGE = kenney.CATALOGUE["interface-sounds"]["page"]


def test_select_icon_and_build_wav_from_local_pack(tmp_path):
    base = tmp_path / "edit" / "library" / "kenney" / "game-icons"
    icon = base / "PNG" / "White" / "2x" / "warning.png"
    icon.parent.mkdir(parents=True, exist_ok=True)
    icon.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    (base / "source.json").write_text(json.dumps({"pack": "game-icons", "license": "CC0 1.0",
                                                  "files": 1}), encoding="utf-8")
    got = kenney.select_icon(tmp_path, "alert")
    assert got and got["file"] == "PNG/White/2x/warning.png" and got["license"] == "CC0 1.0"
    assert kenney.select_icon(tmp_path, "clock") is None

    # a local wav stands in for a Kenney ogg: build_wav trims it and lowers the crest
    pack = tmp_path / "edit" / "library" / "kenney" / "interface-sounds"
    (pack / "Audio").mkdir(parents=True, exist_ok=True)
    (pack / "source.json").write_text(json.dumps({"pack": "interface-sounds", "license": "CC0 1.0",
                                                  "files": 1}), encoding="utf-8")
    src = pack / "Audio" / "maximize_002.wav"
    sr = 48000
    t = np.arange(int(sr * 0.06)) / sr
    sig = np.zeros(int(sr * 0.30))
    sig[sr // 10: sr // 10 + len(t)] = 0.95 * np.sin(2 * np.pi * 900 * t) * np.exp(-30 * t)
    with wave.open(str(src), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((sig * 32767 * 0.9).astype("<i2").tobytes())
    picked = kenney.select_sfx(tmp_path, "whoosh")
    assert picked and picked["file"].endswith("maximize_002.wav")
    dest = tmp_path / "out" / "whoosh.wav"
    assert kenney.build_wav(picked, dest, max_s=0.5) is True
    with wave.open(str(dest), "rb") as wf:
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype("float64") / 32768.0
        dur = wf.getnframes() / wf.getframerate()
    assert 0.05 <= dur <= 0.40
    rms = float(np.sqrt(np.mean(data ** 2)))
    peak = float(np.max(np.abs(data)))
    crest = 20 * np.log10(peak / max(rms, 1e-9))
    assert crest <= 9.0, f"crest {crest:.1f} dB should be near the 6.5 dB target"
    assert 0.45 <= peak <= 0.56, f"peak {peak:.3f} should sit near -6 dBFS"
    # the tail always fades to silence, even when the sample is shorter than max_s
    tail2 = data[-int(0.002 * sr):]
    tail_rel = 20 * np.log10(max(float(np.sqrt(np.mean(tail2 ** 2))), 1e-9) / max(peak, 1e-9))
    assert tail_rel <= -20.0, f"tail {tail_rel:.1f} dB below peak should be faded"
    assert abs(float(data[-1])) <= 0.02
    # a noisy sweep asks for a lower peak
    dest2 = tmp_path / "out" / "whoosh-low.wav"
    assert kenney.build_wav(picked, dest2, max_s=0.5, peak_db=-9.0) is True
    with wave.open(str(dest2), "rb") as wf:
        d2 = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype("float64") / 32768.0
    assert 0.33 <= float(np.max(np.abs(d2))) <= 0.38
