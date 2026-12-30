"""Kenney CC0 packs: a small built-in catalogue, a downloader and a selector.

Kenney has no search API, so the catalogue lives here as data. Each pack is a
free CC0 pack from kenney.nl. The downloader asks Kenney's own download route
for the current zip link, unpacks the pack into the project's local asset
folder (`edit/library/kenney/<pack>/`), keeps the pack's own licence text
beside the files and writes `source.json` with the pack page, licence and
checksum.

Every failure is a quiet skip: no internet, a blocked or moved link, a bad zip
or a missing pack folder only logs one WARN line and returns None. No stage
fails or hangs because of an asset pack.

    python scripts/kenney.py fetch --json          # fetch the catalogue packs
    python scripts/kenney.py list --json
    python scripts/kenney.py select --kind sfx --type whoosh --json
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import add_common, log, stage  # noqa: E402
from _paths import ensure_edit, ffmpeg_bin, project_root, read_json, write_json  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")

# Small built-in catalogue. `pack_id` is Kenney's own asset id: the hex of
# "assets/<pack>" (the same value the download button on the pack page carries).
CATALOGUE = {
    "interface-sounds": {
        "kind": "sfx", "title": "Interface Sounds", "version": "1.0",
        "page": "https://kenney.nl/assets/interface-sounds",
        "pack_id": "6173736574732f696e746572666163652d736f756e6473",
        "author": "Kenney (kenney.nl)", "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "note": "100 CC0 interface sounds (ogg)",
    },
    "game-icons": {
        "kind": "icons", "title": "Game Icons", "version": "1.0",
        "page": "https://kenney.nl/assets/game-icons",
        "pack_id": "6173736574732f67616d652d69636f6e73",
        "author": "Kenney (kenney.nl)", "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "note": "CC0 game icons (PNG 1x/2x, black/white, vector SVG)",
    },
    "impact-sounds": {
        "kind": "sfx", "title": "Impact Sounds", "version": "1.0",
        "page": "https://kenney.nl/assets/impact-sounds",
        "pack_id": "6173736574732f696d706163742d736f756e6473",
        "author": "Kenney (kenney.nl)", "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "note": "130 CC0 impacts, bells, metal and glass hits (ogg)",
    },
    "ui-audio": {
        "kind": "sfx", "title": "UI Audio", "version": "1.0",
        "page": "https://kenney.nl/assets/ui-audio",
        "pack_id": "6173736574732f75692d617564696f",
        "author": "Kenney (kenney.nl)", "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "note": "52 CC0 UI clicks, switches and rollovers (ogg)",
    },
    "board-game-icons": {
        "kind": "icons", "title": "Board Game Icons", "version": "1.0",
        "page": "https://kenney.nl/assets/board-game-icons",
        "pack_id": "6173736574732f626f6172642d67616d652d69636f6e73",
        "author": "Kenney (kenney.nl)", "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "note": "CC0 board game icons (PNG 1x/2x, vector SVG)",
    },
}
MAX_ZIP_BYTES = 40 * 1024 * 1024
DOWNLOAD_TIMEOUT = 20

# Scene SFX type -> candidate file stems in a Kenney sfx pack, in order.
SFX_MAP = {
    "whoosh": ("maximize_002", "maximize"),
    "swoosh": ("minimize_002", "minimize", "rollover1"),
    "impact": ("drop_004", "bong_001", "drop", "impactGeneric_light_000", "impactMetal_light_000"),
    "pop": ("pluck_002", "pluck_001", "pluck", "switch1", "click1"),
    "click": ("click_001", "click", "click1", "switch1"),
    "riser": (),                    # no Kenney match: the synth riser stays
    "tick": ("click1", "switch1", "click_001"),
    "zoom": ("rollover1", "maximize_002", "switch2"),
    "swish": ("rollover2", "minimize_002", "rollover1"),
    "chime": ("impactBell_heavy_000", "bong_001", "pluck_001"),
    "thud": ("impactGeneric_light_000", "drop_004", "impactSoft_light_000"),
}
# Scene icon name -> candidate file stems in a Kenney icon pack.
ICON_MAP = {
    "alert": ("warning", "exclamation"),
    "check": ("checkmark",),
    "clock": (),                    # no clock in game-icons: Iconify set covers it
    "shield": ("locked", "unlocked"),
    "rupee": ("shoppingCart", "shoppingBasket"),
    "question": ("question", "information"),
}


def pack_dir(root, name: str) -> Path:
    return Path(root) / "edit" / "library" / "kenney" / name


def _log(msg: str) -> None:
    log(msg)


def installed(root, name: str) -> bool:
    d = pack_dir(root, name)
    src = d / "source.json"
    if not src.is_file():
        return False
    info = read_json(src, {}) or {}
    return bool(info.get("files"))


def installed_packs(root, kind: str | None = None) -> list:
    out = []
    for name, spec in CATALOGUE.items():
        if kind and spec["kind"] != kind:
            continue
        if installed(root, name):
            out.append({"pack": name, **{k: spec[k] for k in ("kind", "title", "license", "page")},
                        "dir": str(pack_dir(root, name))})
    return out


def _http_bytes(url: str, *, referer: str | None = None, timeout: int = DOWNLOAD_TIMEOUT,
                cap: int = MAX_ZIP_BYTES) -> bytes:
    headers = {"User-Agent": UA, "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(cap + 1)
    if len(data) > cap:
        raise ValueError(f"file is larger than {cap >> 20} MB")
    return data


def resolve_zip_url(pack: str, timeout: int = DOWNLOAD_TIMEOUT) -> str:
    """Ask Kenney's download route for the current (signed) zip URL of one pack."""
    spec = CATALOGUE[pack]
    endpoint = f"https://kenney.nl/download-link/{spec['pack_id']}"
    raw = _http_bytes(endpoint, referer=spec["page"], timeout=timeout, cap=1 << 20)
    data = json.loads(raw.decode("utf-8", "replace"))
    url = data.get("url") if isinstance(data, dict) else None
    if not url:
        raise ValueError("Kenney download route returned no url")
    return str(url)


def _safe_extract(blob: bytes, dest: Path) -> int:
    """Unpack a zip into dest, refusing paths outside it. Returns the file count."""
    dest.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            pure = Path(name)
            if pure.is_absolute() or ".." in pure.parts:
                continue
            target = dest / pure
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as fh:
                shutil.copyfileobj(src, fh)
            count += 1
    return count


def ensure_pack(root, name: str, *, timeout: int = DOWNLOAD_TIMEOUT, force: bool = False) -> Path | None:
    """Install one catalogue pack into the project folder. None on any failure."""
    if name not in CATALOGUE:
        _log(f"WARN kenney: '{name}' is not in the catalogue")
        return None
    root = Path(root)
    dest = pack_dir(root, name)
    if not force and installed(root, name):
        return dest
    spec = CATALOGUE[name]
    tmp = dest.with_name(dest.name + f".tmp-{os.getpid()}")
    try:
        zip_url = resolve_zip_url(name, timeout=timeout)
        blob = _http_bytes(zip_url, referer=spec["page"], timeout=max(timeout, 45))
        if not blob.startswith(b"PK"):
            raise ValueError("download is not a zip file")
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        files = _safe_extract(blob, tmp)
        if files <= 0:
            raise ValueError("zip has no files")
        # Keep the pack's own licence file beside the assets; if the zip has
        # none, write a short one with the source URL so the credit travels.
        lic_name = next((p.name for p in tmp.iterdir()
                         if p.is_file() and "license" in p.name.lower() or
                         (p.is_file() and "licence" in p.name.lower())), None)
        if lic_name is None:
            (tmp / "LICENSE-KENNEY.txt").write_text(
                f"{spec['title']} by {spec['author']}\nLicence: {spec['license']}\n"
                f"Licence text: {spec['license_url']}\nSource: {spec['page']}\n", encoding="utf-8")
        write_json(tmp / "source.json", {
            "pack": name, "title": spec["title"], "kind": spec["kind"],
            "page": spec["page"], "download_route": f"https://kenney.nl/download-link/{spec['pack_id']}",
            "author": spec["author"], "license": spec["license"],
            "license_url": spec["license_url"], "license_file": lic_name or "LICENSE-KENNEY.txt",
            "sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob),
            "files": files, "fetched": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        tmp.replace(dest)
        _log(f"kenney: {name} packed {files} files into {dest}")
        return dest
    except Exception as exc:  # noqa: BLE001 - an asset source must never stop a run
        _log(f"WARN kenney: {name} skipped: {str(exc)[:160]}")
        shutil.rmtree(tmp, ignore_errors=True)
        return None


def ensure_for(root, kind: str) -> list:
    """Fetch the catalogue packs of one kind (sfx or icons); quiet skip on failure."""
    done = []
    for name, spec in CATALOGUE.items():
        if spec["kind"] != kind:
            continue
        if installed(root, name):
            done.append(name)
            continue
        if ensure_pack(root, name):
            done.append(name)
    return done


def _matches(stem: str, keyword: str) -> bool:
    return stem.lower() == keyword.lower() or stem.lower().startswith(keyword.lower())


def select_sfx(root, kind: str) -> dict | None:
    """Pick a local Kenney file for one SFX type, or None (the synth still runs)."""
    words = SFX_MAP.get(kind) or ()
    if not words:
        return None
    for name, spec in CATALOGUE.items():
        if spec["kind"] != "sfx" or not installed(root, name):
            continue
        base = pack_dir(root, name)
        files = sorted(p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in
                       (".ogg", ".wav", ".mp3", ".flac"))
        for word in words:
            hit = next((p for p in files if _matches(p.stem, word)), None)
            if hit:
                info = read_json(base / "source.json", {}) or {}
                return {"kind": kind, "pack": name, "file": str(hit.relative_to(base)).replace("\\", "/"),
                        "path": str(hit), "license": info.get("license") or spec["license"],
                        "page": spec["page"], "author": spec["author"],
                        "source": f"kenney:{name}:{hit.name}"}
    return None


def select_icon(root, name: str) -> dict | None:
    """Pick a local Kenney PNG icon for one scene icon name, or None."""
    words = ICON_MAP.get(str(name or "").lower()) or ()
    if not words:
        return None
    for pack, spec in CATALOGUE.items():
        if spec["kind"] != "icons" or not installed(root, pack):
            continue
        base = pack_dir(root, pack)
        files = sorted(p for p in base.rglob("*.png") if p.is_file()
                       and "white" in str(p.parent).lower() and "2x" in str(p.parent).lower())
        if not files:
            files = sorted(p for p in base.rglob("*.png") if p.is_file())
        for word in words:
            hit = next((p for p in files if _matches(p.stem, word)), None)
            if hit:
                info = read_json(base / "source.json", {}) or {}
                return {"icon": name, "pack": pack,
                        "file": str(hit.relative_to(base)).replace("\\", "/"), "path": str(hit),
                        "license": info.get("license") or spec["license"],
                        "page": spec["page"], "author": spec["author"],
                        "source": f"kenney:{pack}:{hit.name}"}
    return None


# --------------------------------------------------------------------------
# Kenney sound -> project wav: trim, give it a mean body, keep it short
# --------------------------------------------------------------------------
TARGET_CREST_DB = 5.0
# Peak of a converted Kenney wav. The synth wavs sit a few dB below full scale
# (limiter at 0.18-0.70); a -1 dBFS peak would push the effect over the voice at
# the gain floor. -6 dBFS leaves the trim loop room to land the peak under the
# voice while it stays >= 3 dB above the old mix baseline. A noisy sweep
# (whoosh) can pass that peak_db lower so its peak stays under quiet syllables.
TARGET_PEAK_DB = -6.0


def _decode_mono(path: Path) -> "object":
    """Decode any audio file to mono 48 kHz float samples (numpy array) or None."""
    try:
        import numpy as np
    except Exception:  # noqa: BLE001 - numpy missing: the synth path is used
        return None
    from _guard import heavy
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path),
           "-ac", "1", "-ar", "48000", "-f", "f32le", "-"]
    try:
        with heavy("ffmpeg"):
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
        if proc.returncode != 0 or not proc.stdout:
            return None
        return np.frombuffer(proc.stdout, dtype="<f4").astype("float64")
    except Exception:  # noqa: BLE001
        return None


def build_wav(selection: dict, dest: Path, max_s: float = 0.5,
              peak_db: float | None = None) -> bool:
    """Convert one Kenney sound to a short, body-rich mono wav for the mix.

    Kenney UI sounds are sharp transients (crest 15-25 dB): at the voice-peak
    trim their mean level would be too low to add audible energy. This trims
    silence, caps the length, soft-limits the peaks to a ~8.5 dB crest (like the
    synth effects) and normalises to a -6 dBFS peak (the synth peak range).
    """
    try:
        import numpy as np
    except Exception:  # noqa: BLE001
        return False
    x = _decode_mono(Path(selection["path"]))
    if x is None or len(x) < 64:
        return False
    sr = 48000
    # trim leading/trailing silence (below -50 dBFS)
    above = np.where(np.abs(x) > 0.003)[0]
    if len(above):
        x = x[max(0, above[0] - 48): min(len(x), above[-1] + 240)]
    # cap the length so a long UI sound cannot dilute its own short window
    limit_n = int(round(max(0.08, float(max_s)) * sr))
    if len(x) > limit_n:
        x = x[:limit_n]
        fade = min(len(x), int(0.02 * sr))
        x[-fade:] *= np.linspace(1.0, 0.0, fade)
    if len(x) < 64:
        return False
    fade_in = min(len(x), int(0.002 * sr))
    x[:fade_in] *= np.linspace(0.0, 1.0, fade_in)
    # always fade the tail, even when the sample is shorter than the cap: a
    # Kenney sample can end at full level (maximize_002), which clicks in the mix
    fade_out = min(len(x), int(0.010 * sr))
    x[-fade_out:] *= np.linspace(1.0, 0.0, fade_out)
    rms = float(np.sqrt(np.mean(x ** 2)))
    if rms <= 1e-6:
        return False
    crest = 20.0 * np.log10(max(float(np.max(np.abs(x))), 1e-9) / rms)
    if crest > TARGET_CREST_DB:
        # soft limiter: tanh drive at the target crest keeps the body, shaves peaks
        drive = rms * (10.0 ** (TARGET_CREST_DB / 20.0))
        x = drive * np.tanh(x / drive)
        x[:fade_in] *= np.linspace(0.0, 1.0, fade_in)
        x[-fade_out:] *= np.linspace(1.0, 0.0, fade_out)
    # final safety ceiling and peak normalisation to TARGET_PEAK_DB
    rms2 = float(np.sqrt(np.mean(x ** 2)))
    ceil = rms2 * (10.0 ** ((TARGET_CREST_DB + 0.4) / 20.0))
    x = np.clip(x, -ceil, ceil)
    x[-fade_out:] *= np.linspace(1.0, 0.0, fade_out)
    peak = float(np.max(np.abs(x)))
    if peak <= 1e-9:
        return False
    target = TARGET_PEAK_DB if peak_db is None else float(peak_db)
    x = x * (10.0 ** (target / 20.0) / peak)
    dest.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(np.round(x * 32767.0), -32768, 32767).astype("<i2")
    try:
        with wave.open(str(dest), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        return True
    except OSError:
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Kenney CC0 pack downloader and selector")
    add_common(parser)
    parser.add_argument("command", choices=["fetch", "list", "select"])
    parser.add_argument("pack", nargs="?", default=None)
    parser.add_argument("--kind", choices=["sfx", "icons"], default="sfx")
    parser.add_argument("--type", default="whoosh", help="sfx type or icon name for select")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    ensure_edit(root)
    with stage("kenney", args) as run:
        if args.command == "fetch":
            names = [args.pack] if args.pack else list(CATALOGUE)
            done, skipped = [], []
            for name in names:
                p = ensure_pack(root, name, force=args.force)
                (done if p else skipped).append(name)
            run.add_check("kenney_packs", "pass" if done else "warn",
                          {"installed": done, "skipped": skipped},
                          "catalogue packs in edit/library/kenney (offline skip is ok)")
            run.ok(output=str(root / "edit" / "library" / "kenney"),
                   artifacts=[str(pack_dir(root, n)) for n in done], next_cmd=None)
            if not args.json:
                print(json.dumps({"installed": done, "skipped": skipped}))
            return 0
        if args.command == "list":
            out = {"catalogue": CATALOGUE, "installed": installed_packs(root)}
            run.ok(output=out, artifacts=[], next_cmd=None)
            if not args.json:
                print(json.dumps(out, ensure_ascii=False, indent=1))
            return 0
        got = select_sfx(root, args.type) if args.kind == "sfx" else select_icon(root, args.type)
        run.add_check("kenney_select", "pass" if got else "warn", got.get("source") if got else None,
                      "a local Kenney file matched (synth stays as fallback)")
        run.ok(output=got, artifacts=[got["path"]] if got else [], next_cmd=None)
        if not args.json:
            print(json.dumps(got, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
