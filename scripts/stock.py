#!/usr/bin/env python3
"""Free stock search: Openverse, Wikimedia, NASA (no keys). Scores metadata, writes credits.

Never CC-BY-NC. Pixabay only if the user supplies PIXABAY_KEY.

    python scripts/stock.py "city night" --count 6 --json
    python scripts/stock.py "city night" --download 1 --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, project_root, read_json, record_stage, work_dir,  # noqa: E402
                    write_json)


KEY_NAMES = ("UNSPLASH_ACCESS_KEY", "PEXELS_API_KEY", "PIXABAY_API_KEY",
             "PIXABAY_KEY", "COVERR_API_KEY", "OPENVERSE_ACCESS_TOKEN",
             "OPENVERSE_CLIENT_ID", "OPENVERSE_CLIENT_SECRET")
_STALE_KEYS: list = []   # env vars .env replaced: reported, never printed
_PAUSED: set = set()     # sources paused for this run after a rate limit or failure
_FAILURES: list = []     # source names that failed this run (network, key, limit)
_CALLS: dict = {}        # per-source request count in this run
_MISSING_LOGGED: set = set()
PER_SOURCE_CALLS = 8     # hard cap per source per run: no retry loops
SEARCH_CACHE_TTL = 7 * 24 * 3600   # cached search answers stay fresh for 7 days
_PROVIDER_OF = {"search_coverr": "coverr", "search_pexels": "pexels", "search_pixabay": "pixabay",
                "search_nasa_videos": "nasa", "search_nasa": "nasa", "search_wikimedia_videos": "wikimedia",
                "search_wikimedia": "wikimedia", "search_wikimedia_category": "wikimedia",
                "search_unsplash": "unsplash", "search_openverse": "openverse"}


def reset_failures() -> None:
    """Start a fresh search: clears the per-run pause, call counters and failure list."""
    _PAUSED.clear()
    _FAILURES.clear()
    _CALLS.clear()


def failures() -> list:
    """Sources that failed since the last reset (used by the b-roll stage report)."""
    return list(_FAILURES)


def _missing_key(provider: str) -> None:
    env = SOURCES.get(provider, {}).get("key_env")
    if env and env not in _MISSING_LOGGED:
        _MISSING_LOGGED.add(env)
        log(f"WARN stock: {env} is not set; {provider} skipped (the b-roll stage reads it)")


def _guarded(fn, *args):
    """Call one source; a rate limit pauses it for an hour, never a retry loop."""
    label = getattr(fn, "__name__", "search")
    provider = _PROVIDER_OF.get(label, label)
    if label in _PAUSED:
        return []
    if _CALLS.get(label, 0) >= PER_SOURCE_CALLS:
        log(f"WARN stock: {label} reached its per-run limit ({PER_SOURCE_CALLS} calls): skipped")
        return []
    try:
        root = project_root()
        state = source_state(root, provider)
        if float(state.get("sleep_until", 0)) > time.time():
            _PAUSED.add(label)
            log(f"WARN stock: {provider} is paused for one hour after a rate limit: skipped")
            return []
    except Exception:  # noqa: BLE001 - a missing state file must not stop the search
        root = None
    cached, fresh = _cache_lookup(label, args)
    if fresh and cached is not None:
        log(f"stock: {label} served from cache ({len(cached)} results)")
        return cached
    _CALLS[label] = _CALLS.get(label, 0) + 1
    try:
        got = fn(*args)
        if got:
            _cache_put(label, args, got)
        return got
    except urllib.error.HTTPError as exc:
        if cached:
            log(f"stock: {label} failed ({exc.code}); using stale cache")
            return cached
        _FAILURES.append(label)
        if exc.code in (401, 429):
            _PAUSED.add(label)
            if root is not None:
                try:
                    state = source_state(root, provider)
                    state["sleep_until"] = time.time() + 3600
                    state.setdefault("sleeps", []).append(
                        {"at": int(time.time()), "seconds": 3600, "reason": f"HTTP {exc.code}"})
                    _save_source_state(root, provider, state)
                except Exception:  # noqa: BLE001
                    pass
            if exc.code == 429:
                log(f"WARN stock: {label} rate limited (HTTP 429): source paused for one hour, no retry loop")
            else:
                log(f"WARN stock: {label} said HTTP {exc.code} (bad or missing key): source paused for one hour, no retry loop")
        elif exc.code == 403:
            _PAUSED.add(label)
            log(f"WARN stock: {label} said HTTP 403 (bad or missing key): source paused for this run")
        else:
            log(f"WARN stock: {label} failed (HTTP {exc.code}): skipped")
        return []
    except Exception as exc:  # noqa: BLE001 - network down must not stop the edit
        if cached:
            log(f"stock: {label} failed ({str(exc)[:80]}); using stale cache")
            return cached
        _FAILURES.append(label)
        log(f"WARN stock: {label} failed: {str(exc)[:160]}")
        return []


def _cache_path(root: Path | None = None) -> Path:
    root = root or project_root()
    return root / "edit" / "stock-state" / "search-cache.json"


def _cache_key(label: str, args: tuple) -> str:
    return f"{label}:{json.dumps(list(args), ensure_ascii=False, sort_keys=True, default=str)}"


def _cache_lookup(label: str, args: tuple) -> tuple[list | None, bool]:
    """(results, fresh): cached search results for this call, cache first."""
    try:
        path = _cache_path()
        if not path.is_file():
            return None, False
        data = read_json(path, {}) or {}
        entry = (data.get("entries") or {}).get(_cache_key(label, args))
        if not entry or not isinstance(entry.get("data"), list):
            return None, False
        age = time.time() - float(entry.get("saved_at") or 0)
        return entry["data"], age <= SEARCH_CACHE_TTL
    except Exception:  # noqa: BLE001 - a broken cache is a cache miss
        return None, False


def _cache_put(label: str, args: tuple, results: list) -> None:
    try:
        path = _cache_path()
        data = read_json(path, {"entries": {}}) or {"entries": {}}
        data.setdefault("entries", {})[_cache_key(label, args)] = {
            "saved_at": time.time(), "data": results}
        # keep the cache small: drop entries older than 30 days
        cutoff = time.time() - 30 * 24 * 3600
        data["entries"] = {k: v for k, v in data["entries"].items()
                           if float((v or {}).get("saved_at") or 0) >= cutoff}
        write_json(path, data)
    except Exception:  # noqa: BLE001 - caching must never break a search
        pass


def _load_repo_env() -> None:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip().removeprefix("export ").strip()
        value = value.strip().strip("\"'")
        if not name:
            continue
        # The project .env is the file the user edits, so it wins over a stale
        # shell or Windows user variable left from an older key.
        if name in KEY_NAMES:
            if os.environ.get(name) and os.environ[name] != value:
                os.environ[name] = value
                _STALE_KEYS.append(name)
            else:
                os.environ[name] = value
        elif name not in os.environ:
            os.environ[name] = value

_load_repo_env()

UA = {"User-Agent": "video-vfx-editor/0.1 (local editing)"}
BAD_LICENSES = ("by-nc", "noncommercial", "by-nd")
STOPWORDS = set("""the a an and or but if then than this that these those is are was were be been
being of to in on for with at by from as it its i you he she we they my your our their there here
what which who how why when where not no yes do does did done can could should would will just
very really about into over under more most some any all one two get got make made""".split())
WORD_RE = re.compile(r"[A-Za-z\u0900-\u097F][A-Za-z\u0900-\u097F'-]{2,}")


def keywords(text: str, k: int = 6) -> str:
    """Pure-python RAKE-style keyword extraction for stock queries."""
    words = WORD_RE.findall((text or "").lower())
    freq, degree = {}, {}
    for i, word in enumerate(words):
        if word in STOPWORDS:
            continue
        freq[word] = freq.get(word, 0) + 1
        if i and words[i - 1] not in STOPWORDS:
            degree[word] = degree.get(word, 0) + 1
    scored = {w: (freq[w] + degree.get(w, 0)) * (1 + min(len(w), 12) / 24) for w in freq}
    ranked = sorted(scored, key=lambda w: (-scored[w], w))[:k]
    return " ".join(ranked)


def _get(url: str, timeout: int = 30, key: str | None = None) -> dict | list:
    """JSON with backoff: anonymous Openverse answers 401/429 under load.

    Three tries, 2 s then 4 s: enough to ride out a burst without making a
    caller wait on a host that is simply down.
    """
    headers = dict(UA)
    if key:
        headers["Authorization"] = key
    # One short retry on a 5xx or a dropped connection; a 401/429 is raised at once
    # so the caller pauses that source instead of retrying it in a loop.
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            # MediaWiki answers 200 with an error body (for example the search
            # backend is busy): raise so the caller falls back or skips cleanly
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                err = data["error"]
                msg = f"{err.get('code') or 'api-error'}: {err.get('info') or 'error'}"
                # MediaWiki answers 200 with a busy/rate error body: one retry with
                # backoff, then raise so the caller falls back to cache or skips.
                if attempt == 0:
                    log(f"WARN stock: api busy ({msg[:80]}): one retry after backoff")
                    time.sleep(2.0)
                    continue
                raise RuntimeError(msg)
            return data
        except RuntimeError:
            raise
        except urllib.error.HTTPError as exc:
            if attempt == 0 and exc.code in (502, 503, 504):
                time.sleep(2.0)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 0:
                time.sleep(1.5)
                continue
            raise


def library(root: Path) -> Path:
    """The small local clip library: one folder, one index, shared by every run."""
    return root / "edit" / "library" / "broll"


def cached_assets(root: Path) -> list:
    """Downloaded files in the local b-roll library, ready to re-score without a request."""
    lib = library(root)
    index_path = lib / "index.json"
    if not index_path.is_file():
        return []
    index = read_json(index_path, {"files": {}})
    out = []
    for url, entry in (index.get("files") or {}).items():
        name = str(entry.get("name") or "")
        path = lib / name
        if not name or not path.is_file() or path.stat().st_size <= 1024:
            continue
        provider = entry.get("provider")
        spec = SOURCES.get(str(provider or ""), {})
        kind = entry.get("kind") or ("video" if path.suffix.lower() in VIDEO_EXT else "image")
        out.append({"provider": provider, "kind": kind,
                    "title": entry.get("title") or path.stem,
                    "url": url, "path": str(path),
                    "source": entry.get("source"), "width": None, "height": None,
                    "creator": entry.get("creator"),
                    "license": entry.get("license") or spec.get("license"),
                    "license_url": entry.get("license_url") or spec.get("license_url"),
                    "url_status": entry.get("url_status"),
                    "credit_required": spec.get("credit_required", True),
                    "license_note": spec.get("license_note", ""),
                    "categories": [], "description": "", "tags": [], "category": "",
                    "orientation": "landscape", "cached": True})
    return out


def fetch_cached(asset: dict, root: Path, timeout: int = 120) -> Path | None:
    """Use the local cache first, then download and cache a missing asset."""
    url = asset.get("url")
    if not url:
        return None
    lib = library(root)
    index_path = lib / "index.json"
    index = read_json(index_path, {"files": {}}) if index_path.is_file() else {"files": {}}
    entry = (index.get("files") or {}).get(url)
    if entry and asset.get("provider") != "coverr":
        cached_path = lib / entry["name"]
        if cached_path.is_file() and cached_path.stat().st_size > 1024:
            asset["cached"] = True
            return cached_path
    # Unsplash requires a download event when its photo is used.
    if asset.get("provider") == "unsplash" and asset.get("category"):
        try:
            _provider_get(asset["category"], "unsplash", root,
                          {"Authorization": f"Client-ID {_key('unsplash')}"}, ttl=86400)
        except Exception as exc:  # noqa: BLE001 - don't abort other photo providers
            log(f"WARN Unsplash download event failed: {exc}")
    # NASA ids carry spaces; a raw urlopen refuses them
    alt = asset.get("alt_url")
    fetch_url = urllib.parse.quote(alt or url, safe=":/?=&%+~")
    if asset.get("provider") == "coverr":
        # The search result already carries a short-lived signed mp4 URL.
        # Download that file directly; never send it through the JSON helper.
        root_state = source_state(root, "coverr")
        if float(root_state.get("sleep_until", 0)) > time.time():
            log("WARN coverr is paused; skipping this download")
            return None
    cap = (60 if asset.get("kind") == "video" else 15) * 1024 * 1024
    suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if suffix not in VIDEO_EXT + (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        suffix = ".mp4" if asset.get("kind") == "video" else ".jpg"
    safe = re.sub(r"[^a-zA-Z0-9]+", "-", str(asset.get("title") or "clip"))[:40].strip("-")
    name = f"{asset.get('provider') or 'local'}-{safe or 'clip'}-{abs(hash(url)) % 10 ** 8:08d}{suffix}"
    dest = lib / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        req = urllib.request.Request(fetch_url, headers=UA)
        seen = 0
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                seen += len(chunk)
                if seen > cap:
                    raise ValueError(f"over the {cap >> 20} MB cap")
                fh.write(chunk)
        tmp.replace(dest)
    except Exception as exc:  # noqa: BLE001 - a dead URL must not stop the edit
        log(f"WARN download failed ({asset.get('provider')}): {exc}")
        tmp.unlink(missing_ok=True)
        if alt and fetch_url == urllib.parse.quote(alt, safe=":/?=&%+~"):
            # the transcode is missing or too big: try the original once
            asset["alt_url"] = None
            return fetch_cached(asset, root, timeout)
        return None
    index.setdefault("files", {})[url] = {
        "name": name, "bytes": dest.stat().st_size, "provider": asset.get("provider"),
        "title": asset.get("title"), "creator": asset.get("creator"),
        "license": asset.get("license"), "license_url": asset.get("license_url"),
        "source": asset.get("source"), "url_status": asset.get("url_status"),
        "kind": asset.get("kind"), "fetched": dest.stat().st_mtime,
    }
    write_json(index_path, index)
    asset["cached"] = False
    return dest


def search_openverse(query: str, count: int) -> list:
    """Free-only Openverse search with optional OAuth credentials."""
    token = os.environ.get("OPENVERSE_ACCESS_TOKEN")
    client_id = os.environ.get("OPENVERSE_CLIENT_ID")
    client_secret = os.environ.get("OPENVERSE_CLIENT_SECRET")
    if not token and client_id and client_secret:
        body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": client_id,
                                       "client_secret": client_secret}).encode()
        req = urllib.request.Request("https://api.openverse.org/v1/auth_tokens/token/", data=body,
                                     headers={**UA, "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=20) as response:
            token = json.loads(response.read().decode("utf-8", "replace")).get("access_token")
    url = ("https://api.openverse.org/v1/images/?"
           + urllib.parse.urlencode({"q": query, "page_size": max(count * 4, 12),
                                     "license_type": "commercial"}))
    data = _get(url, key=f"Bearer {token}" if token else None)
    out = []
    for item in data.get("results", []):
        licence = (item.get("license") or "").lower()
        if any(bad in licence for bad in BAD_LICENSES):
            continue
        if not item.get("url") or not (item.get("width") or item.get("height")):
            continue
        asset = _asset("openverse", title=item.get("title") or query, url=item.get("url"),
                       page=item.get("foreign_landing_url"), kind="image",
                       width=item.get("width"), height=item.get("height"), creator=item.get("creator"),
                       license_name=f"cc-{licence} {item.get('license_version') or ''}".strip())
        asset.update(description=item.get("description") or "", tags=item.get("tags") or [])
        out.append(asset)
        if len(out) >= count:
            break
    return out


def _wiki_category_fallback(query: str, count: int, kind: str | None = None) -> list:
    """When MediaWiki search is busy, read files straight from the topic category."""
    try:
        got = search_wikimedia_category(query, max(count, 3) * 2)
    except Exception as exc:  # noqa: BLE001 - a busy API must never fail the stage
        log(f"WARN stock: wikimedia category fallback failed: {str(exc)[:140]}")
        return []
    if kind:
        got = [a for a in got if a.get("kind") == kind]
    return got[:count]


def search_wikimedia(query: str, count: int) -> list:
    params = {"action": "query", "generator": "search", "gsrsearch": f"filetype:bitmap {query}",
              "gsrnamespace": "6", "gsrlimit": str(count), "prop": "imageinfo",
              "iiprop": "url|size|extmetadata", "iiurlwidth": "1920", "format": "json"}
    try:
        data = _get("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params))
    except Exception as exc:  # noqa: BLE001 - search backend busy: use the category listing
        log(f"WARN stock: wikimedia search busy or failed ({str(exc)[:90]}): trying topic categories")
        return _wiki_category_fallback(query, count, kind="image")
    pages = (data.get("query") or {}).get("pages") or {}
    out = []
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        license_short = ((meta.get("LicenseShortName") or {}).get("value") or "").lower()
        if any(bad in license_short.replace("_", "-") for bad in BAD_LICENSES):
            continue
        # originals can be 50 MB RAW/TIFF files; the 1920 px render is the usable still
        thumb = info.get("thumburl")
        out.append({
            "provider": "wikimedia", "title": page.get("title", query),
            "url": thumb or info.get("url"), "thumb": thumb,
            "original_url": info.get("url"), "kind": "image",
            "width": info.get("thumbwidth") or info.get("width"),
            "height": info.get("thumbheight") or info.get("height"),
            "license": license_short or "see file page",
            "creator": (meta.get("Artist") or {}).get("value"),
            "source": info.get("descriptionurl"),
            "orientation": "portrait" if (info.get("height") or 0) > (info.get("width") or 0) else "landscape",
        })
    return out or _wiki_category_fallback(query, count, kind="image")


def search_nasa(query: str, count: int) -> list:
    data = _get("https://images-api.nasa.gov/search?"
                + urllib.parse.urlencode({"q": query, "media_type": "image"}))
    out = []
    for item in (data.get("collection") or {}).get("items", [])[:count]:
        d = item.get("data", [{}])[0]
        link = (item.get("links") or [{}])[0].get("href")
        out.append({
            "provider": "nasa", "title": d.get("title", query), "url": link, "thumb": link,
            "width": None, "height": None, "license": "public-domain (NASA)",
            "creator": d.get("photographer") or d.get("center"), "source": "https://images.nasa.gov",
            "orientation": "landscape",
        })
    return out


# Every source this skill may touch, its licence and whether a credit is required.
# Keyless sources must work with no setup; keyed ones stay optional.
SOURCES = {
    "pexels": {"kind": "video+photo", "key_env": "PEXELS_API_KEY",
               "license": "Pexels License", "license_url": "https://www.pexels.com/license/",
               "credit_required": False,
               "license_note": "free for commercial use, no attribution required"},
    "pixabay": {"kind": "video+photo", "key_env": "PIXABAY_API_KEY",
                "license": "Pixabay Content License", "license_url": "https://pixabay.com/service/license-summary/",
                "credit_required": False,
                "license_note": "free for commercial use, no attribution required"},
    "coverr": {"kind": "video", "key_env": "COVERR_API_KEY",
               "license": "Coverr License", "license_url": "https://coverr.co/license",
               "credit_required": False, "license_note": "Coverr license"},
    "openverse": {"kind": "photo", "key_env": None,
                  "license": "CC (per item)", "license_url": "https://creativecommons.org/licenses/",
                  "credit_required": True,
                  "license_note": "credit the title, author and licence"},
    "wikimedia": {"kind": "video+photo", "key_env": None,
                  "license": "CC (per file)", "license_url": "https://commons.wikimedia.org/wiki/Commons:Licensing",
                  "credit_required": True,
                  "license_note": "credit the title, author and licence"},
    "nasa": {"kind": "video+photo", "key_env": None,
             "license": "Public domain (NASA)", "license_url": "https://www.nasa.gov/nasa-brand-center/images-and-media/",
             "credit_required": False,
             "license_note": "NASA media is not copyrighted; credit is courtesy only"},
    "unsplash": {"kind": "photo", "key_env": "UNSPLASH_ACCESS_KEY",
                  "license": "Unsplash License", "license_url": "https://unsplash.com/license",
                  "credit_required": False,
                  "license_note": "free to use, no attribution required (photographer credit is good form)"},
}
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".ogv", ".m4v", ".avi")


def available_sources() -> dict:
    """Which providers can run right now: keyless ones always, keyed ones when the env var is set."""
    out = {}
    for name, spec in SOURCES.items():
        key = spec.get("key_env")
        ready = True if not key else bool(os.environ.get(key) or
                  (name == "pixabay" and os.environ.get("PIXABAY_KEY")))
        out[name] = {"ready": ready, "key_env": key, "license": spec["license"],
                     "credit_required": spec["credit_required"], "kind": spec["kind"]}
    return out


def _asset(provider: str, *, title: str, url: str, page: str, kind: str,
           width=None, height=None, creator=None, duration=None, license_name=None,
           categories=None, description=None, tags=None, category=None) -> dict:
    spec = SOURCES.get(provider, {})
    return {"provider": provider, "kind": kind, "title": title or "untitled", "url": url,
            "source": page, "width": width, "height": height, "creator": creator,
            "duration": duration, "license": license_name or spec.get("license"),
            "license_url": spec.get("license_url"),
            "credit_required": spec.get("credit_required", True),
            "license_note": spec.get("license_note", ""),
            # the categories/tags an archive gives us are evidence about the picture
            "categories": [c for c in (categories or []) if c],
            "description": description or "", "tags": list(tags or []), "category": category or "",
            "orientation": ("portrait" if (height or 0) > (width or 0) else "landscape")}


def _key(name: str) -> str | None:
    env = SOURCES.get(name, {}).get("key_env")
    if name == "pixabay":
        return os.environ.get("PIXABAY_API_KEY") or os.environ.get("PIXABAY_KEY")
    return os.environ.get(env) if env else None


def source_state(root: Path, provider: str) -> dict:
    path = root / "edit" / "stock-state" / f"{provider}.json"
    return read_json(path, {"provider": provider, "window_started": 0, "requests_used": 0,
                            "sleep_until": 0, "responses": {}, "last_headers": {}})


def _save_source_state(root: Path, provider: str, state: dict) -> None:
    path = root / "edit" / "stock-state" / f"{provider}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, state)


def _provider_get(url: str, provider: str, root: Path, headers: dict | None = None,
                  ttl: int = 0, timeout: int = 30) -> dict:
    import hashlib
    import time as _time
    state = source_state(root, provider)
    now = _time.time()
    cache_key = hashlib.sha256(url.encode()).hexdigest()
    if ttl:
        cached = state.get("responses", {}).get(cache_key)
        if cached and now - float(cached.get("saved_at", 0)) < ttl:
            return cached["data"]
    if float(state.get("sleep_until", 0)) > now:
        raise RuntimeError(f"{provider} paused until {int(state['sleep_until'])}")
    limit = 50 if provider in ("unsplash", "coverr") else (100 if provider == "pixabay" else None)
    window = 3600 if provider in ("unsplash", "coverr") else (60 if provider == "pixabay" else None)
    if window and now - float(state.get("window_started", 0)) >= window:
        state["window_started"], state["requests_used"] = now, 0
    if limit and int(state.get("requests_used", 0)) >= limit:
        state["sleep_until"] = now + 3600
        _save_source_state(root, provider, state)
        raise RuntimeError(f"{provider} local request limit reached; paused one hour")
    request = urllib.request.Request(url, headers={**UA, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8", "replace"))
            hs = {k.lower(): v for k, v in response.headers.items()}
            state["requests_used"] = int(state.get("requests_used", 0)) + 1
            state["request_count"] = int(state.get("request_count", 0)) + 1
            state.setdefault("request_log", []).append({"at": int(now), "cached": False})
            if provider == "coverr":
                try:
                    state["rate_limit"] = int(hs.get("x-ratelimit-limit", state.get("rate_limit", 50)))
                    if hs.get("x-ratelimit-remaining") == "0":
                        state["sleep_until"] = now + 3600
                except (TypeError, ValueError):
                    pass
            if isinstance(body, dict) and (body.get("error") or body.get("message")):
                detail = str(body.get("error") or body.get("message")).lower()
                if "quota" in detail or "rate" in detail or "key" in detail:
                    state["sleep_until"] = now + 3600
                    _save_source_state(root, provider, state)
                    raise RuntimeError(f"{provider} auth/quota error; paused one hour")
            state["last_headers"] = {k: hs[k] for k in
                ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset") if k in hs}
            if ttl:
                state.setdefault("responses", {})[cache_key] = {"saved_at": now, "data": body}
            _save_source_state(root, provider, state)
            return body
    except urllib.error.HTTPError as exc:
        hs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        state["requests_used"] = int(state.get("requests_used", 0)) + 1
        state["request_count"] = int(state.get("request_count", 0)) + 1
        state.setdefault("request_log", []).append({"at": int(now), "status": exc.code})
        state["last_headers"] = {k: hs[k] for k in
            ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset") if k in hs}
        detail = exc.read(4096).decode("utf-8", "replace").lower()
        if exc.code in (401, 429) or "quota" in detail or "quota" in str(exc).lower():
            state["sleep_until"] = now + 3600
            state.setdefault("sleeps", []).append({"at": int(now), "seconds": 3600, "reason": f"HTTP {exc.code}"})
        _save_source_state(root, provider, state)
        raise


def search_pexels(query: str, count: int, kind: str = "video") -> list:
    key = _key("pexels")
    if not key:
        _missing_key("pexels")
        return []
    if kind == "photo":
        data = _get("https://api.pexels.com/v1/search?"
                    + urllib.parse.urlencode({"query": query, "per_page": count}), key=key)
        return [_asset("pexels", title=item.get("alt") or query, url=item.get("src", {}).get("large2x"),
                       page=item.get("url"), kind="image", width=item.get("width"),
                       height=item.get("height"), creator=item.get("photographer"),
                       description=item.get("alt") or "")
                for item in data.get("photos", []) if item.get("src")]
    data = _get("https://api.pexels.com/videos/search?"
                + urllib.parse.urlencode({"query": query, "per_page": count}), key=key)
    out = []
    for item in data.get("videos", []):
        files = [f for f in item.get("video_files") or [] if f.get("link")]
        files.sort(key=lambda f: (f.get("width") or 0) if (f.get("width") or 0) <= 1920 else 0, reverse=True)
        if not files:
            continue
        best = files[0]
        out.append(_asset("pexels", title=item.get("url", "").rstrip("/").split("/")[-1] or query,
                          url=best.get("link"), page=item.get("url"), kind="video",
                          width=best.get("width"), height=best.get("height"),
                          creator=item.get("user", {}).get("name"), duration=item.get("duration")))
    return out


def search_pixabay(query: str, count: int, kind: str = "video") -> list:
    key = _key("pixabay")
    if not key:
        _missing_key("pixabay")
        return []
    root = project_root()
    if kind == "photo":
        data = _provider_get("https://pixabay.com/api/?" + urllib.parse.urlencode(
            {"key": key, "q": query, "per_page": count, "image_type": "photo", "safesearch": "true"}),
            "pixabay", root, ttl=86400)
        return [_asset("pixabay", title=item.get("tags") or query, url=item.get("largeImageURL"),
                       page=item.get("pageURL"), kind="image", width=item.get("imageWidth"),
                       height=item.get("imageHeight"), creator=item.get("user"),
                       tags=(item.get("tags") or "").split(","))
                for item in data.get("hits", [])]
    data = _provider_get("https://pixabay.com/api/videos/?" + urllib.parse.urlencode(
        {"key": key, "q": query, "per_page": count, "safesearch": "true"}), "pixabay", root, ttl=86400)
    out = []
    for item in data.get("hits", []):
        vids = item.get("videos") or {}
        best = next((vids[k] for k in ("large", "medium", "small") if (vids.get(k) or {}).get("url")), None)
        if not best:
            continue
        asset = _asset("pixabay", title=item.get("tags") or query, url=best["url"],
                       page=item.get("pageURL"), kind="video", width=best.get("width"),
                       height=best.get("height"), creator=item.get("user"),
                       duration=item.get("duration"))
        asset["item_id"] = f"pixabay-{item.get('id')}" if item.get("id") else None
        out.append(asset)
    return out


def search_unsplash(query: str, count: int) -> list:
    key = _key("unsplash")
    if not key:
        _missing_key("unsplash")
        return []
    root = project_root()
    data = _provider_get("https://api.unsplash.com/search/photos?"
                         + urllib.parse.urlencode({"query": query, "per_page": count, "orientation": "landscape"}),
                         "unsplash", root, {"Authorization": f"Client-ID {key}"}, ttl=3600)
    out = []
    for item in data.get("results", []):
        urls = item.get("urls") or {}
        photo = _asset("unsplash", title=(item.get("alt_description") or query),
                          url=urls.get("full") or urls.get("regular"),
                          page=(item.get("links") or {}).get("html"), kind="image",
                          width=item.get("width"), height=item.get("height"),
                          creator=(item.get("user") or {}).get("name"),
                          description=item.get("description") or item.get("alt_description") or "",
                          tags=[tag.get("title", "") for tag in (item.get("tags") or [])],
                          category=(item.get("links") or {}).get("download_location"))
        photo["item_id"] = item.get("id")
        out.append(photo)
    return out


def search_coverr(query: str, count: int) -> list:
    """Coverr's documented public search route; the OpenAPI search lists no auth."""
    root = project_root()
    key = _key("coverr")
    if not key:
        _missing_key("coverr")
        return []
    url = "https://api.coverr.co/videos?" + urllib.parse.urlencode(
        {"query": query, "page": 0, "page_size": min(count, 100), "urls": "true"})
    data = _provider_get(url, "coverr", root, {"x-api-key": key}, ttl=86400)
    # The live route answers with {hits: [...]}; older docs show a bare list.
    items = data if isinstance(data, list) else (
        data.get("hits") or data.get("videos") or data.get("results") or [])
    out = []
    for item in items[:count]:
        links = item.get("urls") or {}
        video_url = links.get("mp4_download") or links.get("mp4")
        if not video_url:
            continue
        ident = item.get("id") or item.get("video_id") or ""
        asset = _asset("coverr", title=item.get("title") or query, url=video_url,
                       page=f"https://coverr.co/videos/{ident}", kind="video",
                       creator=item.get("contributor_name"), duration=item.get("duration"),
                       width=item.get("max_width"), height=item.get("max_height"),
                       description=item.get("description") or "", tags=item.get("tags") or [])
        asset["item_id"] = ident
        out.append(asset)
    return out


def search_nasa_videos(query: str, count: int) -> list:
    """NASA's image API also indexes video; each collection points at its mp4 files."""
    data = _get("https://images-api.nasa.gov/search?"
                + urllib.parse.urlencode({"q": query, "media_type": "video"}))
    out = []
    for item in (data.get("collection") or {}).get("items", [])[: max(count, 1)]:
        meta = item.get("data", [{}])[0]
        href = item.get("href")
        if not href:
            continue
        # NASA ids and titles end up in the path with spaces; quote them or urlopen refuses
        href = urllib.parse.quote(href, safe=":/?=&%")
        try:
            # a short timeout: a slow asset endpoint must not hold the search
            files = _get(href, timeout=12)
        except Exception as exc:  # noqa: BLE001 - one collection must not stop the search
            log(f"WARN nasa collection failed: {exc}")
            continue
        links = [f for f in files if isinstance(f, str) and f.lower().endswith((".mp4", ".webm"))]
        small = [f for f in links if any(t in f.lower() for t in ("mobile", "small", "preview"))]
        pick = (small or links)
        if not pick:
            continue
        out.append(_asset("nasa", title=meta.get("title") or query, url=pick[0],
                          page=f"https://images.nasa.gov/details/{meta.get('nasa_id')}", kind="video",
                          creator=meta.get("photographer") or meta.get("center")))
    return out


def search_wikimedia_videos(query: str, count: int) -> list:
    params = {"action": "query", "generator": "search", "gsrsearch": f"filetype:video {query}",
              "gsrnamespace": "6", "gsrlimit": str(count), "prop": "imageinfo|categories",
              "clshow": "!hidden", "cllimit": "20",
              "iiprop": "url|size|extmetadata|mime", "format": "json"}
    try:
        data = _get("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params))
    except Exception as exc:  # noqa: BLE001 - search backend busy: use the category listing
        log(f"WARN stock: wikimedia video search busy or failed ({str(exc)[:90]}): trying categories")
        return _wiki_category_fallback(query, count, kind="video")
    pages = (data.get("query") or {}).get("pages") or {}
    out = []
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        lic = ((meta.get("LicenseShortName") or {}).get("value") or "see file page").lower()
        if any(bad in lic.replace("_", "-") for bad in BAD_LICENSES):
            continue
        url = info.get("url")
        if not url:
            continue
        # Commons appends tracking params to the file URL; the path is what matters
        url = urllib.parse.urlsplit(url)._replace(query="").geturl()
        if not (str(info.get("mime") or "").startswith("video/") or url.lower().endswith(VIDEO_EXT)):
            continue
        asset = _asset("wikimedia", title=page.get("title", query), url=url,
                       page=info.get("descriptionurl"), kind="video", width=info.get("width"),
                       height=info.get("height"),
                       creator=re.sub(r"<[^>]+>", "", (meta.get("Artist") or {}).get("value") or "").strip()
                       or None, license_name=lic,
                       categories=[str(c.get("title") or "").replace("Category:", "")
                                   for c in page.get("categories") or []])
        # originals can be 300 MB; the 480p transcode is the same clip for a fraction
        name = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
        asset["alt_url"] = ("https://upload.wikimedia.org/wikipedia/commons/transcoded/"
                           + urllib.parse.urlsplit(url).path.split("/commons/", 1)[-1]
                           + f"/{name}.480p.vp9.webm")
        out.append(asset)
    return out


def _category_pages(title: str, count: int) -> dict:
    """Files in one Commons category (generator=categorymembers: no search backend)."""
    data = _get("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "generator": "categorymembers", "gcmtitle": title,
         "gcmtype": "file", "gcmlimit": str(max(count * 4, 12)), "prop": "imageinfo|categories",
         "clshow": "!hidden", "cllimit": "20", "iiurlwidth": "1920",
         "iiprop": "url|size|extmetadata|mime", "format": "json"}))
    return (data.get("query") or {}).get("pages") or {}


def search_wikimedia_category(topic: str, count: int, max_categories: int = 2) -> list:
    """Files that live in the category named after the topic, not just its words.

    A free-text search answers with titles that mention the word; a category answers
    with files that *are* the thing (Category:Waterfalls). This also works when the
    CirrusSearch backend is busy, because generator=categorymembers does not use it:
    the category names are tried directly first, then Cirrus is asked for categories.
    """
    topic = str(topic or "").strip()
    if not topic:
        return []
    cap = topic[:1].upper() + topic[1:]
    titles = []
    for base in (cap, topic, cap + "s", topic + "s"):
        title = "Category:" + base.replace(" ", "_")
        if title not in titles:
            titles.append(title)
    out = []

    def take(title: str) -> None:
        for page in _category_pages(title, count).values():
            info = (page.get("imageinfo") or [{}])[0]
            meta = info.get("extmetadata") or {}
            lic = ((meta.get("LicenseShortName") or {}).get("value") or "see file page").lower()
            if any(bad in lic.replace("_", "-") for bad in BAD_LICENSES):
                continue
            url = urllib.parse.urlsplit(info.get("url") or "")._replace(query="").geturl()
            mime = str(info.get("mime") or "")
            if not url:
                continue
            kind = "video" if (mime.startswith("video/") or url.lower().endswith(VIDEO_EXT)) else                    ("image" if mime.startswith("image/") or url.lower().endswith(
                       (".jpg", ".jpeg", ".png", ".webp")) else None)
            if not kind:
                continue
            thumb = urllib.parse.urlsplit(info.get("thumburl") or "")._replace(query="").geturl()                 if kind == "image" else None
            if kind == "image":
                # scans and documents are in categories too: keep real pictures
                if mime in ("image/tiff", "image/gif") or (info.get("width") or 0) < 640:
                    continue
                url = thumb or url
            asset = _asset("wikimedia", title=page.get("title", topic), url=url,
                           page=info.get("descriptionurl"), kind=kind,
                           width=info.get("thumbwidth") or info.get("width"),
                           height=info.get("thumbheight") or info.get("height"),
                           creator=re.sub(r"<[^>]+>", "",
                                         (meta.get("Artist") or {}).get("value") or "").strip() or None,
                           license_name=lic,
                           categories=[title.replace("Category:", "")]
                           + [str(c.get("title") or "").replace("Category:", "")
                              for c in page.get("categories") or []])
            if kind == "video":
                name = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
                if "/commons/" in urllib.parse.urlsplit(url).path:
                    asset["alt_url"] = ("https://upload.wikimedia.org/wikipedia/commons/transcoded/"
                                        + urllib.parse.urlsplit(url).path.split("/commons/", 1)[-1]
                                        + f"/{name}.480p.vp9.webm")
            out.append(asset)
            if len(out) >= count:
                return

    for title in titles:
        if len(out) >= count:
            break
        try:
            take(title)
        except Exception as exc:  # noqa: BLE001 - a missing category is normal
            log(f"WARN stock: wikimedia category {title} skipped: {str(exc)[:100]}")
    if len(out) >= count:
        return out[:count]
    # last resort: ask the search backend which categories exist for the topic
    try:
        cats = _get("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": topic, "srnamespace": "14",
             "srlimit": str(max_categories), "format": "json"}))
        found = [str(h.get("title")) for h in ((cats.get("query") or {}).get("search") or [])
                 if str(h.get("title") or "").startswith("Category:")]
    except Exception as exc:  # noqa: BLE001 - busy backend: keep what the direct titles gave
        log(f"WARN stock: wikimedia category lookup skipped: {str(exc)[:100]}")
        found = []
    seen = set(titles)
    for title in [t for t in found if t not in seen][:max_categories]:
        if len(out) >= count:
            break
        try:
            take(title)
        except Exception:  # noqa: BLE001
            continue
    return out[:count]


def search_videos(query: str, count: int) -> list:
    """Search each available source independently; don't hide later providers."""
    out = []
    for fn in (search_coverr, search_pexels, search_pixabay, search_nasa_videos, search_wikimedia_videos):
        out.extend(_guarded(fn, query, count))
    return out


def search_stills(query: str, count: int) -> list:
    """Photos only when no clip fits; include every keyed and keyless still source."""
    out = []
    for fn, args in ((search_unsplash, (query, count)), (search_pexels, (query, count, "photo")),
                     (search_pixabay, (query, count, "photo")), (search_openverse, (query, count))):
        if len(out) >= count:
            break
        out.extend(_guarded(fn, *args))
    return out


def score(asset: dict, want: str = "9:16") -> dict:
    w, h = asset.get("width") or 0, asset.get("height") or 0
    notes = []
    s = 0.5
    if w and h:
        if min(w, h) >= 1080:
            s += 0.2
        else:
            notes.append("low resolution")
        want_portrait = want in ("9:16", "4:5")
        if (h > w) == want_portrait:
            s += 0.15
        else:
            notes.append("orientation differs from the deliverable (crop will lose pixels)")
    else:
        notes.append("unknown dimensions")
    if not any(bad in (asset.get("license") or "").lower() for bad in BAD_LICENSES):
        s += 0.1
    else:
        s -= 0.6
        notes.append("licence not usable")
    if not asset.get("creator"):
        notes.append("credit unknown")
    asset["score"] = round(min(s, 1.0), 2)
    asset["notes"] = notes
    return asset


def search(query: str, count: int, provider: str = "auto") -> list:
    providers = ([provider] if provider != "auto"
                 else ["openverse", "wikimedia", "unsplash", "nasa"])
    results = []
    for name in providers:
        fn = {"openverse": search_openverse, "wikimedia": search_wikimedia,
              "nasa": search_nasa, "unsplash": search_unsplash}[name]
        results.extend(_guarded(fn, query, count))
        if len(results) >= count * 2:
            break
    if os.environ.get("PIXABAY_KEY") and provider in ("auto", "pixabay"):
        results.extend(_pixabay(query, count))
    return results


def _pixabay(query: str, count: int) -> list:
    key = os.environ["PIXABAY_KEY"]
    data = _get("https://pixabay.com/api/?"
                + urllib.parse.urlencode({"key": key, "q": query, "per_page": count, "image_type": "photo"}))
    return [{"provider": "pixabay", "title": item.get("tags", query), "url": item.get("largeImageURL"),
             "thumb": item.get("previewURL"), "width": item.get("imageWidth"),
             "height": item.get("imageHeight"), "license": "pixabay-content-license",
             "creator": item.get("user"), "source": item.get("pageURL"),
             "orientation": "portrait" if (item.get("imageHeight") or 0) > (item.get("imageWidth") or 0)
             else "landscape"} for item in data.get("hits", [])]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Free stock search with credits")
    add_common(parser)
    parser.add_argument("query", nargs="?", default=None)
    parser.add_argument("--from-transcript", default=None,
                        help="derive keywords from a words.json transcript")
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--provider", default="auto", choices=["auto", "openverse", "wikimedia", "nasa", "pixabay"])
    parser.add_argument("--aspect", default="9:16")
    parser.add_argument("--download", default=None, help="asset number(s) to download, e.g. 1,3")
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)

    with stage("stock", args) as run:
        query = args.query
        if args.from_transcript:
            transcript = read_json(args.from_transcript, {})
            text = transcript.get("text") or " ".join(
                str(w.get("w", "")) for w in transcript.get("words", []))
            query = query or keywords(text)
            log(f"keywords from transcript: {query}")
        if not query:
            raise InvalidInput("no search query",
                               fix='pass a query or --from-transcript edit/work/.../words.json')
        args.query = query
        assets = [score(a, args.aspect) for a in search(query, args.count, args.provider)]
        assets.sort(key=lambda a: a["score"], reverse=True)
        work = work_dir(root, "stock")
        index = work / "stock.json"
        credits = work / "credits.json"
        write_json(index, {"query": args.query, "assets": assets})
        write_json(credits, {"query": args.query,
                             "assets": [{"title": a["title"], "creator": a["creator"],
                                         "license": a["license"], "source": a["source"]}
                                        for a in assets]})
        downloaded = []
        if args.download:
            picks = [int(x) for x in args.download.split(",") if x.strip().isdigit()]
            out_dir = Path(args.out_dir) if args.out_dir else work / "downloads"
            out_dir.mkdir(parents=True, exist_ok=True)
            for i in picks:
                if not 1 <= i <= len(assets):
                    continue
                asset = assets[i - 1]
                if not asset.get("url"):
                    continue
                dest = out_dir / f"stock_{i:02d}{Path(urllib.parse.urlparse(asset['url']).path).suffix or '.jpg'}"
                try:
                    req = urllib.request.Request(asset["url"], headers=UA)
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        dest.write_bytes(resp.read())
                    downloaded.append(str(dest))
                    asset["local"] = str(dest)
                except Exception as exc:  # noqa: BLE001
                    log(f"WARN download failed for {i}: {exc}")
            write_json(index, {"query": args.query, "assets": assets})
        run.add_check("results", "pass" if assets else "warn", len(assets), ">= 1")
        bad_licences = sum(1 for a in assets if any("licence not usable" in n for n in a["notes"]))
        run.add_check("licences", "pass" if bad_licences == 0 else "warn", bad_licences,
                      "0 non-commercial")
        if not args.dry_run:
            state = ensure_edit(root)
            record_stage(root, state, "stock", index, count=len(assets))
        run.ok(output=str(index), artifacts=[str(index), str(credits), *downloaded],
               next_cmd="review the thumbnails, then insert an approved asset")
        if not args.json:
            for i, a in enumerate(assets, 1):
                print(f"{i}. [{a['score']:.2f}] {a['provider']:<10} {a['title'][:50]} "
                      f"({a['license']}, {a['creator']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
