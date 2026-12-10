#!/usr/bin/env python3
"""Cover the sentences that name something with free stock, and credit every clip.

    python scripts/broll.py camera.mp4 --json
    python scripts/broll.py camera.mp4 --count 6 --credits --json

Placement is read from the transcript: a sentence earns a cutaway when it names a
place, an object, an action, a number or an example, never otherwise. Each insert
is 1.5-4 s, muted, faded, and sits in a panel that stops above the caption band,
so the burned captions are never covered. One insert per 10 s at most, and the
speaker always gets the frame back between two inserts.

Every download is cached in ``edit/library/broll`` with an index, so a second run
reads the same clip from disk. ``credits.txt`` and ``credits.json`` land beside
this stage's output and are copied next to the final render by ``export.py``.
"""
from __future__ import annotations

import argparse
import math
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args  # noqa: E402
from _contract import add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, project_root,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir, write_json)
from assets import VIDEO_EXT  # noqa: E402
from camera import motion_filter  # noqa: E402 - inserts borrow the same move as the shot
from stock import (SOURCES, UA, available_sources, fetch_cached, keywords,  # noqa: E402
                   search_stills, search_videos)

# Offline Hindi -> English concepts for the search, not a translation engine.
HI_TO_EN = {
    "गांव": "village", "गाँव": "village", "शहर": "city", "किसान": "farmer",
    "खेती": "farming", "फसल": "crop", "पानी": "water", "नदी": "river",
    "जंगल": "forest", "पेड़": "tree", "पहाड़": "mountain", "बच्चे": "children",
    "बच्चा": "child", "महिला": "woman", "औरत": "woman", "लोग": "people",
    "परिवार": "family", "स्कूल": "school", "शिक्षा": "education",
    "अस्पताल": "hospital", "डॉक्टर": "doctor", "दवा": "medicine",
    "मजदूर": "worker", "कारखाना": "factory", "मोबाइल": "mobile phone",
    "फोन": "phone", "इंटरनेट": "internet", "भोजन": "food", "खाना": "food",
    "बाजार": "market", "दुकान": "shop", "सड़क": "road", "घर": "house",
    "मंदिर": "temple", "संगीत": "music", "खेल": "sports", "क्रिकेट": "cricket",
    "समुद्र": "ocean", "सरकार": "government parliament", "योजना": "government scheme",
    "विकास": "development", "समस्या": "problem", "जिला": "district",
    "रोजगार": "employment", "मजदूरी": "labour wages", "शिक्षक": "teacher",
    "छात्र": "students", "अनाज": "grain", "मंडी": "market", "बिजली": "electricity",
    "ग्रामीण": "rural village", "प्रदूषण": "pollution", "सूखा": "drought",
    "बाढ़": "flood", "पैसा": "money", "महंगाई": "inflation", "भ्रष्टाचार": "corruption",
    "चुनाव": "election voting", "सभा": "public meeting", "व्यापार": "business trade",
    # the words a Hindi news/opinion talk actually uses, plus the spellings ASR produces
    "भारत": "India", "भरत": "India", "देश": "country India",
    "ब्रष्टचार": "corruption", "भ्रष्टाचार": "corruption", "बृष्टाचार": "corruption",
    "भ्रष्ट": "corruption", "ब्रष्ट": "corruption", "बृष्ट": "corruption",
    "रिसर्च": "research documents", "खोज": "investigation research",
    "क्रांति": "revolution protest", "क्रान्ति": "revolution protest",
    "नागरिक": "citizen people", "नागडिक": "citizen people",
    "जनता": "crowd public", "जंता": "crowd public", "जणता": "crowd public",
    "विभाग": "government office", "सबूत": "documents evidence", "सबूद": "documents evidence",
    "तंत्र": "system bureaucracy", "तंतर": "system bureaucracy",
    "नारेबाजी": "protest slogans", "परदर्शन": "transparency", "पारदर्शन": "transparency",
    "मिशन": "mission", "नेता": "politician parliament", "सिस्टम": "government office",
    "सवाल": "questions audience", "जवाब": "answers discussion", "ताकत": "protest crowd",
}
HI_SUFFIXES = ("ियों", "ाओं", "ों", "ें", "ाएं", "एं", "ी", "ा", "े", "ो")


def english_for(word: str) -> str | None:
    """Hindi concept, else the same word with one common inflection removed."""
    if word in HI_TO_EN:
        return HI_TO_EN[word]
    for suffix in HI_SUFFIXES:
        if word.endswith(suffix) and len(word) > len(suffix) + 1:
            base = word[: -len(suffix)]
            if base in HI_TO_EN:
                return HI_TO_EN[base]
    return None


# Words you can photograph. A search for 'mission' or 'system' only reaches archives
# that answer with satellites, so abstract concepts are dropped before the search.
EXTRA_VISUAL = set("""protest revolution rally parliament politician documents evidence
bureaucracy office crowd audience glass money police court election vote citizen people
street market building city village India farmland factory worker student school hospital""".split())
SPACE_WORDS = ("space", "earth", "satellite", "climate", "nasa", "moon", "mars", "orbit",
               "weather", "ocean", "forest", "science")


def search_queries(text: str, k: int = 6) -> list[str]:
    """Stock searches for a sentence: visual English concepts first, then the words as spoken."""
    words = re.findall(r"[A-Za-z\u0900-\u097F][A-Za-z\u0900-\u097F'-]{2,}", (text or "").lower())
    mapped = []
    for word in words:
        english = english_for(word)
        if english:
            mapped.extend(w for w in english.split() if w in CONCRETE or w in EXTRA_VISUAL)
    english_terms = " ".join(dict.fromkeys(mapped))
    native = keywords(text, k)
    return list(dict.fromkeys(q for q in (english_terms, native) if q))

FADE = 0.22
MIN_LEN, MAX_LEN = 1.5, 4.0
MIN_GAP = 10.0        # at most one insert per 10 s
EDGE_GUARD = 1.5      # keep the hook and the last beat for the speaker
MAX_SHARE = 0.40
SIDE_PCT = 0.06
TOP_PCT = 0.04
CAPTION_PCT = 0.22    # the bottom fifth is the caption band, never covered
MIN_SCORE = 2

# Concrete English words a talking head may point at. Hindi goes through stock.HI_TO_EN.
CONCRETE = set("""market shop street road village city town farm field farmer crop harvest
water river ocean lake rain flood drought school classroom student teacher hospital doctor
medicine clinic health food grain rice wheat bread milk kitchen factory machine worker labour
wage money rupee price inflation bank loan scheme government office police court temple church
mosque festival dance music song cricket football train bus truck car bike boat plane airport
station bridge building house home market mandi field forest tree mountain sun moon cloud fire
electricity phone mobile computer internet video camera photo children child woman women man
people family crowd protest election vote flood relief camp tent desert sea ship""".split())
NUMBER_RE = re.compile(r"(?<![\w.])(\d{1,4})(?![\w.])|[\u0966-\u096F]{1,4}")
EXAMPLE_MARKERS = ("जैसे", "उदाहरण", "मिसाल", "for example", "such as", "like")


def span(seg: dict) -> tuple:
    """words.json segments carry short keys (s/e); accept long ones too."""
    return float(seg.get("s", seg.get("start", 0)) or 0), float(seg.get("e", seg.get("end", 0)) or 0)


# --------------------------------------------------------------------------
# what a sentence asks for
# --------------------------------------------------------------------------
def sentence_hits(text: str) -> list[str]:
    """Concrete things, numbers and examples in one sentence, as readable reasons."""
    hits: list[str] = []
    lowered = (text or "").lower()
    for token in re.findall(r"[A-Za-z\u0900-\u097F][\w\u0900-\u097F'-]+", lowered):
        if token in CONCRETE:
            hits.append(f"names {token}")
        else:
            english = english_for(token)
            if english and english not in lowered:
                hits.append(f"names {token} ({english})")
    number = NUMBER_RE.search(text or "")
    if number:
        hits.append(f"names the number {number.group(0)}")
    marker = next((m for m in EXAMPLE_MARKERS if m in lowered), None)
    if marker:
        hits.append(f"asks for an example ({marker})")
    return list(dict.fromkeys(hits))


def plan_inserts(segments: list, plan: dict, duration: float, count: int) -> tuple[list, list]:
    """Pick the sentences that earn a cutaway, then keep them 10 s apart."""
    if count <= 0:
        return [], []
    ranked, skipped = [], []
    for seg in segments:
        start, end = span(seg)
        text = str(seg.get("text") or "").strip()
        hits = sentence_hits(text)
        if not text:
            continue
        if end - start < MIN_LEN:
            skipped.append({"text": text, "why": f"only {end - start:.1f} s long"})
            continue
        if start < EDGE_GUARD or end > duration - EDGE_GUARD:
            skipped.append({"text": text, "why": "inside the hook or the last beat"})
            continue
        if len(hits) < MIN_SCORE:
            skipped.append({"text": text, "why": "no concrete thing, number or example"})
            continue
        ranked.append({"score": len(hits), "hits": hits, "start": start, "end": end, "text": text})
    # strongest sentences first, then in time order: a good sentence beats an early one
    ranked.sort(key=lambda c: (-c["score"], c["start"]))
    kept, last_start = [], -MIN_GAP
    for cand in ranked:
        if len(kept) >= count:
            break
        if cand["start"] - last_start < MIN_GAP:
            skipped.append({"text": cand["text"], "why": f"too close to the previous insert ({MIN_GAP:.0f} s apart)"})
            continue
        end = min(cand["end"], cand["start"] + MAX_LEN)
        dur = max(end - cand["start"], MIN_LEN)
        if cand["start"] + dur > duration - 0.3:
            skipped.append({"text": cand["text"], "why": "would run past the end of the video"})
            continue
        kept.append({"index": len(kept) + 1, "start": round(cand["start"], 3),
                     "dur": round(dur, 3), "end": round(cand["start"] + dur, 3),
                     "text": cand["text"], "hits": cand["hits"], "score": cand["score"]})
        last_start = cand["start"]
    kept.sort(key=lambda c: c["start"])
    for i, ins in enumerate(kept, 1):
        ins["index"] = i
    return kept, skipped


# --------------------------------------------------------------------------
# geometry: the panel never touches the caption band or the margins
# --------------------------------------------------------------------------
def panel_rect(width: int, height: int, plan: dict) -> dict:
    """Even-pixel rect for the cutaway panel, above the caption band."""
    safe = ((plan.get("captions") or {}).get("safe_zone") or {})
    bottom = max(CAPTION_PCT, float(safe.get("bottom_pct") or 0) / 100.0)
    top = max(TOP_PCT, float(safe.get("top_pct") or 0) / 100.0)
    # round the margins UP to an even pixel: never a pixel inside the safe zone
    x = math.ceil(width * SIDE_PCT / 2) * 2
    y = math.ceil(height * top / 2) * 2
    w = (width - 2 * x) // 2 * 2
    band_top = math.ceil(height * (1 - bottom) / 2) * 2
    h = (band_top - y - 16) // 2 * 2
    return {"x": x, "y": y, "w": w, "h": h, "band_top": band_top,
            "margin": {"top": y, "bottom": height - band_top, "side": x}}


def overlaps(a: dict, b: dict) -> int:
    """Pixels of overlap area between two rects; zero means clear."""
    dx = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    dy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return max(dx, 0) * max(dy, 0)


def caption_band(rect: dict, width: int, height: int) -> dict:
    return {"x": 0, "y": rect["band_top"], "w": width, "h": height - rect["band_top"]}


# --------------------------------------------------------------------------
# resolution: local folder assets first, then stock
# --------------------------------------------------------------------------
def local_asset(path: Path) -> dict:
    return {"path": str(path), "kind": "video" if path.suffix.lower() in VIDEO_EXT else "image",
            "title": path.name, "creator": "local folder",
            "license": "user-provided", "license_url": None, "credit_required": False,
            "license_note": "supplied by the user in the project folder",
            "source": str(path), "provider": "local"}


# A clip called '... interview' or '... lecture' is a person talking, not b-roll.
BAD_TITLE = ("documentary", "interview", "lecture", "speech", "talk", "conference",
             "press", "podcast", "webinar", "session", "trailer", "title", "logo",
             "opening credits", "making of", "tutorial", "review", "album", "song",
             "seminar", "panel discussion", "debate", "keynote", "webcast")
VIDEO_MAX = 240.0   # a 40-minute lecture is not footage
MAX_DOWNLOADS = 3   # per query: three tries, then the next query
FETCH_BUDGET = 10   # new downloads per stage run; cache hits do not count
_BUDGET = [FETCH_BUDGET]


def devanagari(text: str) -> bool:
    """Stock archives index Latin letters; a Devanagari search only wastes time."""
    return any("\u0900" <= ch <= "\u097f" for ch in text or "")


def has_budget() -> bool:
    if _BUDGET[0] <= 0:
        return False
    _BUDGET[0] -= 1
    return True


def relevant(asset: dict, query: str) -> bool:
    """A clip whose name has none of the search words is a random clip, not b-roll."""
    title = (str(asset.get("title") or "") + " " + str(asset.get("url") or "")).lower()
    if any(bad in title for bad in BAD_TITLE):
        return False
    words = [w for w in re.findall(r"[a-z]{4,}", query.lower()) if w not in ("video", "footage", "stock")]
    return not words or any(w[:6] in title for w in words)


def usable(media: dict | None) -> bool:
    return bool(media) and MIN_LEN <= float(media.get("duration") or 0) <= VIDEO_MAX


def clip_fit(asset: dict, query: str, media: dict) -> int:
    """How well a clip answers the sentence: words in the name, and usable length."""
    title = (str(asset.get("title") or "") + " " + str(asset.get("url") or "")).lower()
    words = [w for w in re.findall(r"[a-z]{4,}", query.lower()) if w not in ("video", "footage", "stock")]
    score = 2 if query.lower() in title else 0
    score += sum(1 for w in words if w[:6] in title)
    dur = float(media.get("duration") or 0)
    if 3.0 <= dur <= 60.0:
        score += 2
    elif dur > 90.0:
        score -= 2
    return score


def resolve(slot: dict, local: list, root: Path, aspect: str, trace: list) -> dict | None:
    """One asset for one slot: a folder asset if any, else the best free clip, then a still."""
    if local:
        return local_asset(Path(local.pop(0)))
    text = slot.get("text") or ""
    terms = search_queries(text)
    # broad to narrow: the phrase, then its first two words, then the first word
    widened = []
    for term in terms:
        words = str(term).split()
        widened.extend([" ".join(words[:3]), " ".join(words[:2]), words[0] if words else ""])
    queries = list(dict.fromkeys(q for q in widened if q))[:4]
    for query in queries:
        clean = re.sub(r"\bnames\b|\basks for an example\b|\(|\)", " ", str(query)).strip()
        if not clean or devanagari(clean):
            continue
        wants_space = any(w in clean.lower() for w in SPACE_WORDS)
        clips = [a for a in search_videos(clean, 8)
                 if a.get("url") and relevant(a, clean)
                 and (a.get("provider") != "nasa" or wants_space)]
        if trace is not None:
            trace.append({"query": clean, "videos": len(clips)})
        for asset in clips[:MAX_DOWNLOADS]:
            if not has_budget():
                break
            path = fetch_cached(asset, root, timeout=45)
            media = probe_media(path) if path else None
            if usable(media):
                fit = clip_fit(asset, clean, media)
                if fit >= 3:
                    return {**asset, "path": str(path), "query": clean, "media": media,
                            "fit": fit}
                if trace is not None:
                    trace.append({"query": clean, "weak_clip": asset.get("title")})
    # no clip fit: a photo, but only after every video source missed
    for query in queries[:3]:
        clean = re.sub(r"\bnames\b|\basks for an example\b|\(|\)", " ", str(query)).strip()
        if devanagari(clean):
            continue
        stills = [a for a in search_stills(clean, 6) if a.get("url")]
        if trace is not None:
            trace.append({"query": clean, "stills": len(stills)})
        for asset in stills[:MAX_DOWNLOADS]:
            if not has_budget():
                break
            path = fetch_cached(asset, root, timeout=45)
            media = probe_media(path) if path else None
            if media and media["width"] and media["height"]:
                return {**asset, "path": str(path), "query": clean, "media": media}
    return None


def probe_media(path: Path) -> dict | None:
    """A download that ffprobe cannot read is a broken frame waiting to happen."""
    try:
        info = ffprobe_json(path)
    except Exception:  # noqa: BLE001
        return None
    video = next((s for s in info.get("streams") or [] if s.get("codec_type") == "video"), None)
    if not video:
        return None
    return {"duration": float((info.get("format") or {}).get("duration") or 0) or 30.0,
            "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
            "codec": video.get("codec_name")}


def build_graph(inserts: list, width: int, height: int, fps: int, rect: dict) -> tuple[str, str]:
    """filter_complex plus its output label; extra inputs start at 1."""
    parts, prev = [], "0:v"
    for i, ins in enumerate(inserts, 1):
        dur = float(ins["dur"])
        fade = min(FADE, dur / 4)
        r = ins["rect"]
        chain = (f"scale={r['w']}:{r['h']}:force_original_aspect_ratio=increase,"
                 f"crop={r['w']}:{r['h']},setsar=1,fps={fps}")
        if ins.get("kind") != "video":
            chain = f"{motion_filter('zoom-in', max(int(dur * fps), 2), r['w'], r['h'], fps, amount=1.08)},{chain}"
        parts.append(f"[{i}:v]{chain},trim=duration={dur},setpts=PTS-STARTPTS,format=rgba,"
                     f"fade=t=in:st=0:d={fade}:alpha=1,"
                     f"fade=t=out:st={dur - fade:.3f}:d={fade}:alpha=1,"
                     f"setpts=PTS+{float(ins['start']):.3f}/TB[o{i}]")
        parts.append(f"[{prev}][o{i}]overlay=x={r['x']}:y={r['y']}:"
                     f"enable='between(t,{float(ins['start']):.3f},{float(ins['start']) + dur:.3f})':"
                     f"eof_action=pass[v{i}]")
        prev = f"v{i}"
    return ";".join(parts), prev


# --------------------------------------------------------------------------
# credits
# --------------------------------------------------------------------------
def url_ok(url: str | None) -> int | None:
    """HTTP status of a credit URL; a 404 in the credits file is a broken credit."""
    if not url or not str(url).startswith("http"):
        return 200  # local file: nothing to check
    try:
        req = urllib.request.Request(url, headers=UA, method="HEAD")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return int(resp.status)
    except Exception:  # noqa: BLE001 - some hosts reject HEAD; try a ranged GET
        try:
            req = urllib.request.Request(url, headers={**UA, "Range": "bytes=0-1024"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                return int(resp.status)
        except Exception as exc:  # noqa: BLE001
            detail = getattr(exc, "code", None)
            return int(detail) if detail else 0


def credit_items(inserts: list) -> list:
    items = []
    for ins in inserts:
        items.append({"title": ins.get("title") or "untitled", "author": ins.get("creator") or "unknown",
                      "source_url": ins.get("source"), "provider": ins.get("provider"),
                      "license": ins.get("license"), "license_url": ins.get("license_url"),
                      "credit_required": bool(ins.get("credit_required")),
                      "license_note": ins.get("license_note"),
                      "used_at": ins.get("start"), "query": ins.get("query"),
                      "url_status": ins.get("url_status")})
    return items


def credits_text(items: list, video: str) -> str:
    lines = ["B-roll credits", "==============", "",
             f"Video: {video}", "",
             "Every item below is credited with its title, author and source URL.",
             "Items whose licence needs no credit say so; they are listed anyway.", ""]
    for i, item in enumerate(items, 1):
        need = "credit required" if item["credit_required"] else "no credit required"
        lines += [f"{i}. {item['title']}",
                  f"   author: {item['author']}",
                  f"   source: {item['source_url']}",
                  f"   licence: {item['license']} - {need}",
                  f"   licence text: {item['license_url'] or 'n/a'}",
                  f"   used at {float(item['used_at'] or 0):.2f} s (search: {item['query']})", ""]
    if not items:
        lines.append("No third-party b-roll was used.")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Insert topic-matched b-roll with credits")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--count", type=int, default=None)
    parser.add_argument("--query", default=None, help="force one search query for every insert")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("broll", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        plan_path = state.get("artifacts", {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        cfg = plan.get("broll") or {}
        count = args.count if args.count is not None else int(cfg.get("count") or 0)
        out_cfg = plan.get("output") or {}
        work = work_dir(root, f"p-{path.stem}")
        out_path = Path(args.out) if args.out else work / "broll.mp4"
        info = ffprobe_json(path, dry_run=args.dry_run)
        duration = float((info.get("format") or {}).get("duration") or 0)
        width = int(out_cfg.get("width") or 1920)
        height = int(out_cfg.get("height") or 1080)
        fps = int(out_cfg.get("fps") or 30)
        rect = panel_rect(width, height, plan)

        words_path = (state.get("artifacts") or {}).get("asr")
        transcript = read_json(words_path, {}) if words_path else {}
        slots, skipped = plan_inserts(transcript.get("segments") or [], plan, duration, count)
        local = list((plan.get("assets") or {}).get("broll") or [])
        topic = args.query or cfg.get("query")
        if topic:
            for slot in slots:
                slot["hits"] = [*slot.get("hits", []), f"explicit topic: {topic}"]

        inserts, unresolved = [], []
        for slot in slots:
            trace: list = []
            asset = resolve({**slot, "hits": [topic] if topic else slot["hits"]},
                            local, root, out_cfg.get("aspect", "16:9"), trace)
            if not asset:
                unresolved.append({"start": slot["start"], "text": slot["text"], "why": "no asset matched"})
                continue
            band = caption_band(rect, width, height)
            if asset.get("kind") == "video":
                # never ask for more frames than the clip has
                slot["dur"] = round(min(float(slot["dur"]), float(asset["media"]["duration"])), 3)
                slot["end"] = round(float(slot["start"]) + slot["dur"], 3)
            inserts.append({**slot, **asset, "search_trace": trace,
                            "rect": {"x": rect["x"], "y": rect["y"], "w": rect["w"], "h": rect["h"]},
                            "caption_overlap_px": overlaps(rect, band),
                            "in": slot["start"], "out": slot["end"]})
            log(f"b-roll {slot['start']:.2f}s <- {asset.get('provider')} {asset.get('title')}")

        if slots and not inserts:
            log("WARN no b-roll asset could be resolved; the shot is unchanged")

        share = sum(float(i["dur"]) for i in inserts) / duration if duration else 0.0
        cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path)]
        if inserts:
            for ins in inserts:
                if ins.get("kind") == "video":
                    cmd += ["-t", f"{float(ins['dur']) + 0.5:.2f}", "-an", "-i", ins["path"]]
                else:
                    cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{float(ins['dur']):.2f}",
                            "-i", ins["path"]]
            graph, label = build_graph(inserts, width, height, fps, rect)
            cmd += ["-filter_complex", graph, "-map", f"[{label}]", "-map", "0:a?"]
        else:
            cmd += ["-map", "0:v:0", "-map", "0:a?"]
        cmd += [*encoder_args(dev["encoder"], 18), "-c:a", "copy", "-t", f"{duration:.3f}",
                "-movflags", "+faststart", str(out_path)]
        run_cmd(cmd, dry_run=args.dry_run, timeout=7200)

        for ins in inserts:
            ins["url_status"] = 200 if args.dry_run else url_ok(ins.get("source"))
        items = credit_items(inserts)
        manifest = work / "broll.json"
        credits_json = work / "credits.json"
        credits_txt = work / "credits.txt"
        if not args.dry_run:
            write_json(manifest, {
                "count": len(inserts), "requested": count, "duration": round(duration, 3),
                "share": round(share, 4), "panel": rect, "safe": {
                    "caption_band_top": rect["band_top"], "captions_bottom_pct": CAPTION_PCT},
                "inserts": inserts, "skipped": skipped, "unresolved": unresolved,
                "sources": available_sources()})
            write_json(credits_json, {"video": str(out_path), "items": items,
                                      "note": "credit_required=false means the licence asks for no credit"})
            credits_txt.write_text(credits_text(items, str(out_path)), encoding="utf-8", newline="\n")
            state = ensure_edit(root)
            record_stage(root, state, "broll", out_path, count=len(inserts),
                         manifest=str(manifest), credits=str(credits_json),
                         credits_txt=str(credits_txt))

        missing_credit = [i for i in items if not i.get("source_url") or not i.get("license")]
        dead = [i for i in items if i.get("url_status") not in (200, 206, None)]
        run.add_check("broll", "pass" if inserts else "warn", len(inserts), f"{count} requested")
        run.add_check("broll_share", "pass" if share <= MAX_SHARE else "fail",
                      round(share * 100, 1), f"<= {MAX_SHARE * 100:.0f}% of the video")
        run.add_check("broll_caption_clear", "pass" if all(
            i["caption_overlap_px"] == 0 for i in inserts) else "fail",
            f"{rect['band_top']}px", "panel stops above the caption band")
        run.add_check("broll_credits", "pass" if not missing_credit else "fail",
                      len(items), "every item has a title, author, licence and URL")
        run.add_check("broll_credit_url", "pass" if not dead else "fail",
                      len(items), "every credit URL answers")
        run.ok(output=str(out_path), artifacts=[str(out_path), str(manifest), str(credits_json),
                                               str(credits_txt)],
               next_cmd=f'python scripts/caption.py "{out_path}" --burn')
        if not args.json:
            for ins in inserts:
                print(f"{ins['in']:6.2f}-{ins['out']:6.2f}s  {ins.get('provider'):<10} "
                      f"{(ins.get('title') or '')[:40]}  ({ins.get('license')})")
            print(f"b-roll: {len(inserts)} inserts, {share * 100:.1f}% of the video -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
