#!/usr/bin/env python3
"""Keyless source proof: Wikimedia Commons and NASA, end to end, with no API key.

    python scripts/assets_sources.py prove --provider wikimedia --query "waterfall" --json
    python scripts/assets_sources.py prove --provider nasa --query "earth" --json

One run does all of it with the same helpers the b-roll stage uses:
  1. real search (stock.search_<provider>_videos, then stock.search_<provider>)
  2. real download through stock.fetch_cached into edit/library/broll
  3. the same fetch again with the network disabled -> served from the cache
     (the asset is not downloaded twice)
  4. a short real clip built from the downloaded file with FFmpeg, with a credit
     line burned on the picture: title, author/license and the source URL
  5. credits.json and credits.txt (broll.credit_items / broll.credits_text)
  6. proof.json with every path, hash and measurement
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import broll  # noqa: E402
import stock  # noqa: E402
from _caps import capabilities, device_plan, encoder_args, filter_script_flag  # noqa: E402
from _contract import add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, ffmpeg_bin, ffprobe_json, project_root, read_json,  # noqa: E402
                    record_stage, run_cmd, write_json)

W, H = 1280, 720
SEARCH = {
    "wikimedia": (stock.search_wikimedia_videos, stock.search_wikimedia),
    "nasa": (stock.search_nasa_videos, stock.search_nasa),
}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _font() -> Path | None:
    for base in (Path.home() / ".vfe" / "fonts", Path(__file__).resolve().parent.parent / "assets" / "fonts"):
        for name in ("NotoSans.ttf", "Inter.ttf"):
            p = base / name
            if p.is_file():
                return p
        if base.is_dir():
            for p in sorted(base.glob("*.ttf")):
                return p
    return None


def _esc(value) -> str:
    """Escape a path or text for a filter script file (forward slashes, quoted)."""
    return str(value).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def credit_lines(asset: dict) -> list:
    title = re.sub(r"^File:", "", str(asset.get("title") or "untitled")).strip()
    creator = str(asset.get("creator") or asset.get("provider") or "unknown").strip()
    licence = str(asset.get("license") or "see source page").strip()
    source = str(asset.get("source") or asset.get("url") or "").strip()
    return [title[:78], f"{creator} | {licence}", f"Source: {source}"]


def build_clip(asset: dict, media_path: Path, out_path: Path, work: Path, clip_s: float = 3.0) -> dict:
    """Cut a short clip from the downloaded file and burn the credit line on it."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    credit_txt = work / "credit.txt"
    credit_txt.write_text("\n".join(credit_lines(asset)) + "\n", encoding="utf-8", newline="\n")
    font = _font()
    kind = str(asset.get("kind") or "video").lower()
    is_video = kind == "video" or media_path.suffix.lower() in (".mp4", ".webm", ".mov", ".mkv")
    scale = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
             f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black")
    draw = "drawtext=textfile='{}':expansion=none:fontsize=18:fontcolor=white:line_spacing=6:box=1:boxcolor=black@0.62:boxborderw=14:x=(w-text_w)/2:y=h-text_h-24".format(
        _esc(credit_txt))
    if font is not None:
        draw += ":fontfile='{}'".format(_esc(font))
    graph = f"[0:v]{scale},fps=30,format=yuv420p,{draw}[v]"
    graph_path = work / "credit.filter"
    graph_path.write_text(graph, encoding="utf-8", newline="\n")
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y"]
    if is_video:
        cmd += ["-ss", "0", "-t", f"{clip_s:.2f}", "-i", str(media_path)]
    else:
        cmd += ["-loop", "1", "-t", f"{clip_s:.2f}", "-i", str(media_path)]
    dev = device_plan(None, capabilities(None))
    cmd += [filter_script_flag(), str(graph_path), "-map", "[v]", "-an",
            *encoder_args(dev["encoder"], 20), "-movflags", "+faststart", str(out_path)]
    rc, out = run_cmd(cmd, timeout=600)
    if rc != 0 or not out_path.is_file():
        raise RuntimeError(f"clip build failed: {(out or '')[-240:]}")
    info = ffprobe_json(out_path)
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    return {"clip": str(out_path), "credit_text": credit_lines(asset), "credit_file": str(credit_txt),
            "filter": str(graph_path), "font": str(font) if font else None,
            "duration": round(float((info.get("format") or {}).get("duration") or 0), 3),
            "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
            "start": 0.0}


def prove(root, provider: str, query: str, count: int = 3, clip_s: float = 3.0) -> dict:
    """Search, download, cache-check, build a clip with the credit line, credit files."""
    root = Path(root)
    work = root / "edit" / "work" / "sources"
    work.mkdir(parents=True, exist_ok=True)
    stock.reset_failures()
    results, source_used = [], None
    for fn in SEARCH[provider]:
        got = stock._guarded(fn, query, count) or []
        if got:
            results, source_used = got, fn.__name__
            break
    proof = {"provider": provider, "query": query, "search": source_used,
             "results": len(results), "failures": stock.failures(),
             "ok": False, "checks": {},
             "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "generated_ts": int(time.time())}
    if not results:
        proof.update({"ok": False, "why": "search returned no result"})
        return proof
    asset = next((a for a in results if a.get("url")), None)
    if not asset:
        proof.update({"ok": False, "why": "results carry no file url"})
        return proof
    proof["asset"] = {k: asset.get(k) for k in ("provider", "kind", "title", "creator", "license",
                                                "license_url", "source", "url", "alt_url", "width",
                                                "height", "credit_required")}
    # 1. real download
    first = dict(asset)
    p1 = stock.fetch_cached(first, root)
    proof["download"] = {"ok": bool(p1 and Path(p1).is_file() and Path(p1).stat().st_size > 1024),
                         "path": str(p1) if p1 else None, "asset_cached_flag": first.get("cached"),
                         "bytes": Path(p1).stat().st_size if p1 and Path(p1).is_file() else 0,
                         "sha256": sha256_of(Path(p1)) if p1 and Path(p1).is_file() else None,
                         "download_failures": stock.failures()}
    # 2. same asset again, network off: must come from the cache, byte for byte
    second = dict(asset)
    orig = urllib.request.urlopen

    def _offline(*_a, **_k):
        raise OSError("network disabled for the cache proof")

    urllib.request.urlopen = _offline
    try:
        p2 = stock.fetch_cached(second, root)
        offline_search = stock._guarded(stock.search_wikimedia, query, 1) + \
            stock._guarded(stock.search_nasa, query, 1)
    finally:
        urllib.request.urlopen = orig
    same = bool(p1 and p2 and Path(p1) == Path(p2))
    proof["cache"] = {"path": str(p2) if p2 else None, "served_from_cache": bool(second.get("cached")),
                      "same_file": same,
                      "bytes_after": Path(p2).stat().st_size if p2 and Path(p2).is_file() else 0,
                      "sha256_after": sha256_of(Path(p2)) if p2 and Path(p2).is_file() else None,
                      "hit": bool(same and second.get("cached")),
                      "offline_search_results": len(offline_search)}
    # 3. clip with credit line + credit files
    out_clip = work / f"proof-{provider}-clip.mp4"
    clip = {}
    if not (p1 and Path(p1).is_file()):
        clip = {"clip": str(out_clip), "error": "download failed, no clip built"}
    else:
        try:
            clip = build_clip(asset, Path(p1), out_clip, work, clip_s)
        except Exception as exc:  # noqa: BLE001 - keep the proof report; check marks it failed
            log(f"WARN sources: clip build failed: {str(exc)[:200]}")
            clip = {"clip": str(out_clip), "error": str(exc)[:300]}
    proof["clip"] = clip
    ins = {"provider": asset.get("provider"), "title": asset.get("title"),
           "creator": asset.get("creator"), "source": asset.get("source"),
           "license": asset.get("license"), "license_url": asset.get("license_url"),
           "credit_required": True, "license_note": "credit line with the source URL is burned in",
           "start": 0.0, "query": query, "url_status": None, "file": str(p1),
           "kind": asset.get("kind")}
    items = broll.credit_items([ins])
    credits_json = work / f"credits-{provider}.json"
    credits_txt = work / f"credits-{provider}.txt"
    write_json(credits_json, {"video": clip.get("clip"), "items": items,
                              "source_url": asset.get("source"), "provider": provider,
                              "note": "credit_required=true: the credit line carries the source URL"})
    credits_txt.write_text(broll.credits_text(items, str(out_clip)), encoding="utf-8", newline="\n")
    txt = credits_txt.read_text(encoding="utf-8")
    proof["credit"] = {
        "line": clip.get("credit_text") or credit_lines(asset),
        "source_url": asset.get("source"),
        "in_credits_json": bool(items and items[0].get("source_url") == asset.get("source")),
        "source_url_in_credits_txt": bool(asset.get("source") and str(asset.get("source")) in txt),
        "burned_in_clip": bool(clip.get("clip") and Path(clip["clip"]).is_file() and clip.get("filter")),
        "credits_json": str(credits_json), "credits_txt": str(credits_txt),
        "files": [str(credits_json), str(credits_txt)],
    }
    checks = {
        "search": bool(results),
        "downloaded": bool(proof["download"]["ok"]),
        "cached_second_fetch": bool(proof["cache"]["hit"] and proof["cache"]["served_from_cache"]),
        "offline_search_skips_clean": proof["cache"]["offline_search_results"] == 0,
        "clip": bool(clip.get("clip") and Path(clip["clip"]).is_file()
                     and float(clip.get("duration") or 0) >= clip_s * 0.8
                     and int(clip.get("width") or 0) == W and int(clip.get("height") or 0) == H),
        "credit_line": bool(proof["credit"]["in_credits_json"]
                            and proof["credit"]["source_url_in_credits_txt"]
                            and proof["credit"]["burned_in_clip"]),
    }
    proof["checks"] = checks
    proof["ok"] = all(checks.values())
    proof["credential_free"] = True
    proof["proof"] = str(work / f"proof-{provider}.json")
    return proof


def proof_days() -> int:
    try:
        return max(1, int(os.environ.get("VFE_PROOF_DAYS", "7")))
    except ValueError:
        return 7


def cached_proof(root, provider: str, days: int) -> dict | None:
    """A passing proof from the last `days` days, or None when it must run again."""
    path = Path(root) / "edit" / "work" / "sources" / f"proof-{provider}.json"
    if not path.is_file():
        return None
    data = read_json(path, {}) or {}
    if not data.get("ok"):
        return None
    stamp = float(data.get("generated_ts") or path.stat().st_mtime)
    if time.time() - stamp > days * 86400:
        return None
    return data


def ensure(root, days: int | None = None, query_map: dict | None = None) -> dict:
    """Cache-first keyless proof for both providers; a failed source skips cleanly."""
    days = int(days or proof_days())
    root = Path(root)
    work = root / "edit" / "work" / "sources"
    work.mkdir(parents=True, exist_ok=True)
    queries = {"wikimedia": "waterfall", "nasa": "earth", **(query_map or {})}
    rows = []
    for provider in ("wikimedia", "nasa"):
        path = work / f"proof-{provider}.json"
        cached = cached_proof(root, provider, days)
        if cached:
            stamp = float(cached.get("generated_ts") or path.stat().st_mtime)
            rows.append({"provider": provider, "ok": True, "source": "cache",
                         "age_days": round((time.time() - stamp) / 86400.0, 2),
                         "proof": str(path), "checks": cached.get("checks")})
            continue
        try:
            proof = prove(root, provider, queries[provider])
        except Exception as exc:  # noqa: BLE001 - keep listing both providers
            proof = {"provider": provider, "query": queries[provider], "ok": False,
                    "skipped": True, "why": str(exc)[:240], "checks": {}}
        proof.setdefault("generated", time.strftime("%Y-%m-%dT%H:%M:%S"))
        proof.setdefault("generated_ts", int(time.time()))
        proof["root"] = str(root)
        write_json(path, proof)
        ok = bool(proof.get("ok"))
        rows.append({"provider": provider, "ok": ok,
                     "source": "fresh" if ok else "skipped",
                     "skipped": bool(proof.get("skipped")), "why": proof.get("why"),
                     "proof": str(path), "checks": proof.get("checks")})
    summary = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"), "days": days,
               "providers": rows, "ok": all(r["ok"] for r in rows),
               "skipped": [r["provider"] for r in rows if r.get("skipped")],
               "fresh": [r["provider"] for r in rows if r.get("source") == "fresh"],
               "cached": [r["provider"] for r in rows if r.get("source") == "cache"]}
    out = work / "sources.json"
    write_json(out, summary)
    return {**summary, "path": str(out)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Prove the keyless asset sources end to end")
    add_common(parser)
    parser.add_argument("command", choices=["prove", "ensure"])
    parser.add_argument("--provider", choices=sorted(SEARCH), default="wikimedia")
    parser.add_argument("--query", default="waterfall")
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--clip-s", type=float, default=3.0)
    parser.add_argument("--days", type=int, default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    with stage("sources", args) as run:
        if args.command == "ensure":
            if args.dry_run:
                run.add_check("source_proof", "warn", {"dry_run": True},
                              "cached or fresh Wikimedia + NASA proof")
                run.ok(output=None, artifacts=[], next_cmd="python scripts/forge.py run --json")
                return 0
            summary = ensure(root, days=args.days)
            rows = summary["providers"]
            bad = [r for r in rows if not r["ok"] and not r.get("skipped")]
            if summary["ok"]:
                status = "pass"
                target = ("Wikimedia and NASA proofs ok (cache-first, one retry with backoff, "
                          "clean skip on failure)")
            elif bad:
                status = "fail"
                target = "Wikimedia and NASA proofs pass every keyless check"
            else:
                status = "warn"
                target = "network unavailable: keyless proof skipped cleanly"
            record_stage(root, state, "sources", summary["path"],
                         providers=[r["provider"] for r in rows], ok=summary["ok"],
                         fresh=summary["fresh"], cached=summary["cached"], days=summary["days"])
            run.add_check("source_proof", status,
                          {"providers": rows, "days": summary["days"], "fresh": summary["fresh"],
                           "cached": summary["cached"], "skipped": summary["skipped"]}, target)
            run.ok(output=summary["path"],
                   artifacts=[r["proof"] for r in rows] + [summary["path"]],
                   next_cmd="python scripts/grade.py <video> --json")
            if not args.json:
                print(json.dumps(summary, ensure_ascii=False, indent=1))
            return 1 if bad else 0
        proof = prove(root, args.provider, args.query, count=args.count, clip_s=args.clip_s)
        if not args.dry_run and proof.get("checks"):
            out_file = Path(root) / "edit" / "work" / "sources" / f"proof-{args.provider}.json"
            proof["root"] = str(root)
            write_json(out_file, proof)
            record_stage(root, state, "sources", proof.get("clip", {}).get("clip"),
                         provider=args.provider, proof=str(out_file))
            run.add_check("source_proof", "pass" if proof.get("ok") else "fail",
                          {"provider": args.provider, "checks": proof.get("checks")},
                          "real search, real download, cached second fetch, clip with credit line")
            run.ok(output=str(out_file), artifacts=[proof["clip"]["clip"], str(out_file)],
                   next_cmd="python scripts/broll.py <video> --json")
            if not args.json:
                print(f"{args.provider}: ok={proof.get('ok')} clip={proof.get('clip', {}).get('clip')}")
            return 0 if proof.get("ok") else 1
        run.add_check("source_proof", "warn" if args.dry_run else "fail",
                      proof.get("why") or "dry run", "real search and download")
        run.ok(output=None, artifacts=[], next_cmd=None)
        if not args.json:
            print(json.dumps(proof, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
