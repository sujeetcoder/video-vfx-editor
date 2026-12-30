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
from stock import (SOURCES, UA, available_sources, cached_assets, fetch_cached, keywords,  # noqa: E402
                   search_stills, search_videos, search_wikimedia_category)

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
    "सविधान": "constitution nation", "संविधान": "constitution nation",
    "जागरूकता": "awareness", "जग्रुकता": "awareness", "जागरुकता": "awareness",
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

# Words that show the same picture, grouped. One group counts as one match, so a
# title cannot win by repeating a synonym three times.
CONCEPT_GROUPS = {
    "protest": ("protest", "protests", "protester", "protesters", "rally", "rallying",
                "march", "marches", "demonstration", "demonstrations", "dharna", "morcha",
                "strike", "strikes", "agitation"),
    "slogan": ("slogan", "slogans", "placard", "placards", "banner", "banners",
               "poster", "posters", "chant", "chants"),
    "corruption": ("corruption", "corrupt", "bribe", "bribery", "bribes", "scam", "scams",
                   "graft", "fraud", "kickback", "kickbacks"),
    "citizen": ("citizen", "citizens", "people", "public", "crowd", "crowds", "voter",
                "voters", "resident", "residents", "person", "persons", "pedestrian",
                "pedestrians", "man", "woman", "men", "women"),
    "question": ("question", "questions", "asking", "asks", "asked", "interview",
                 "press conference", "hand raised", "public meeting", "town hall"),
    "office": ("office", "offices", "department", "departments", "ministry", "bureau",
               "bureaucracy", "official", "officials", "secretariat", "paperwork", "clerk"),
    "document": ("document", "documents", "file", "files", "paper", "papers", "record",
                 "records", "evidence", "report", "reports", "receipt", "receipts", "ledger"),
    "money": ("money", "cash", "rupee", "rupees", "currency", "banknote", "payment",
              "payments", "wallet"),
    "court": ("court", "courts", "judge", "judges", "law", "legal", "justice", "hearing",
              "verdict"),
    "election": ("election", "elections", "vote", "votes", "voting", "ballot", "ballots",
                 "poll", "polls", "queue"),
    "parliament": ("parliament", "politician", "politicians", "assembly", "minister",
                   "ministers", "leader", "leaders", "legislature", "debate"),
    "police": ("police", "policeman", "policemen", "officer", "officers", "constable",
               "security", "crpf", "barricade", "barricades"),
    "research": ("research", "study", "investigation", "investigate", "journalist",
                 "journalism", "reporter", "reporters", "press", "media", "news", "camera",
                 "microphone", "interview"),
    "school": ("school", "schools", "classroom", "classrooms", "student", "students",
               "teacher", "teachers"),
    "hospital": ("hospital", "hospitals", "doctor", "doctors", "clinic", "medicine",
                 "patient", "patients", "ambulance"),
    "market": ("market", "markets", "shop", "shops", "vendor", "vendors", "stall", "stalls",
               "mandi", "bazaar"),
    "village": ("village", "villages", "rural", "hamlet", "farmland"),
    "farm": ("farm", "farms", "farmer", "farmers", "field", "fields", "crop", "crops",
             "harvest", "tractor", "wheat", "paddy"),
    "road": ("road", "roads", "highway", "highways", "street", "streets", "traffic",
             "pothole", "potholes"),
    "water": ("water", "river", "lake", "well", "handpump", "pipeline", "tap", "flood"),
    "building": ("building", "buildings", "tower", "towers", "construction", "site",
                 "scaffolding"),
    "nation": ("constitution", "national", "nation", "national flag", "flag rally", "republic",
               "patriotism", "sovereign"),
}

# A place name is not evidence about the picture: the Coast Guard ship matched
# "India" and nothing else.
PLACE = ("india", "indian", "bharat", "delhi", "mumbai", "kolkata", "chennai", "bengaluru",
         "gujarat", "mehsana", "uttarakhand", "kerala", "punjab", "bihar", "rajasthan",
         "maharashtra", "bengal", "pakistan", "nepal", "china", "america", "american",
         "russia", "asia", "africa", "europe", "country", "state", "city", "district")
# Archive boilerplate: matching it says nothing about what is in the picture.
GENERIC = ("video", "videos", "footage", "stock", "clip", "clips", "file", "webm", "ogv",
           "mp4", "mov", "wikipedia", "wikimedia", "commons", "openverse", "pexels",
           "pixabay", "nasa", "public", "domain", "licence", "license", "original",
           "version", "untitled", "media", "category", "categories")
CONCEPT_INDEX = {word: cid for cid, words in CONCEPT_GROUPS.items() for word in words}
# "Transparency" is never in a photo: open files, a meeting, a crowd or a court is.
THEME_PROXY = {
    "transparency": ("document", "office", "citizen", "court", "question"),
    "accountability": ("document", "office", "question", "court"),
    "democracy": ("election", "parliament", "citizen", "court"),
    "freedom": ("citizen", "protest", "election"),
    "justice": ("court", "document", "police"),
    "development": ("road", "building", "farm", "water"),
}
# Weighted semantic fit: objects/actions carry the meaning; people/groups add
# supporting evidence; places and numbers cannot carry a pick.
MIN_FIT_SCORE = 1.5
OBJECT_ACTION_CONCEPTS = {"corruption", "protest", "slogan", "office", "document", "money",
                          "court", "election", "parliament", "police", "research", "school",
                          "hospital", "market", "village", "farm", "road", "water", "building",
                          "question", "nation"}
GROUP_CONCEPTS = {"citizen", "audience"}
ABSTRACT_CONCEPTS = {"mission", "system", "development", "problem", "strength"}

# A clip from another country cannot illustrate an Indian sentence. This small
# gazetteer turns 'Belgrade' into 'serbia' so a foreign clip is caught before keying.
COUNTRY = {
    "india": "india", "indian": "india", "bharat": "india", "delhi": "india",
    "mumbai": "india", "kolkata": "india", "chennai": "india", "bengaluru": "india",
    "bangalore": "india", "hyderabad": "india", "ahmedabad": "india", "patna": "india",
    "lucknow": "india", "jaipur": "india", "bhopal": "india", "mehsana": "india",
    "gujarat": "india", "bihar": "india", "rajasthan": "india", "kerala": "india",
    "punjab": "india", "uttarakhand": "india", "maharashtra": "india", "bengal": "india",
    "serbia": "serbia", "belgrade": "serbia", "russia": "russia", "moscow": "russia",
    "scotland": "uk", "edinburgh": "uk", "european union": "eu", "european-union": "eu",
    "ukraine": "ukraine", "kyiv": "ukraine", "america": "usa", "american": "usa",
    "usa": "usa", "washington": "usa", "york": "usa", "china": "china",
    "beijing": "china", "pakistan": "pakistan", "islamabad": "pakistan",
    "nepal": "nepal", "kathmandu": "nepal", "bangladesh": "bangladesh",
    "dhaka": "bangladesh", "britain": "uk", "london": "uk", "england": "uk",
    "france": "france", "paris": "france", "germany": "germany", "berlin": "germany",
    "israel": "israel", "gaza": "gaza", "turkey": "turkey", "iran": "iran",
    "iraq": "iraq", "syria": "syria", "japan": "japan", "tokyo": "japan",
    "brazil": "brazil", "mexico": "mexico", "canada": "canada", "australia": "australia",
    "africa": "africa", "kenya": "kenya", "egypt": "egypt", "nigeria": "nigeria",
}
# A funeral or a war zone is a specific event, not a mood: it may only be used
# when the sentence itself names that event.
EVENT_WORDS = ("mourn", "mourns", "mourning", "funeral", "memorial", "candle", "grave",
               "cemetery", "wreath", "coffin", "vigil", "condolence", "killed", "victim",
               "massacre", "war", "battle", "riot", "shooting", "attack", "blast",
               "explosion", "earthquake", "tsunami", "hurricane", "wildfire")
# Words that describe any crowd anywhere. They may support a pick, never carry it.
GENERIC_EVIDENCE = {"citizen", "audience", "question", "protest", "slogan", "place"}


def gazetteer(text: str) -> set[str]:
    """Countries named in a string, through city and country names."""
    low = (text or "").lower()
    return {country for name, country in COUNTRY.items()
            if re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", low)}


def relevance(asset: dict, verdict: dict, text: str) -> dict:
    """Second check after the fit score: does the clip show this sentence's own idea?

    Three hard rules, each with the sentence and the clip title in the reason:
    a generic word alone may not carry a pick, the clip may not come from another
    country than the sentence, and it may not show an event the sentence never names.
    """
    hay = " ".join(str(value or "") for value in (
        asset.get("title"), asset.get("description"), asset.get("category"),
        *(asset.get("tags") or []), *(asset.get("categories") or []))).lower()
    hard = {cid for cid in (verdict.get("matched") or [])
            if cid != "place" and not str(cid).startswith("number:")}
    title_hits = {row.get("match") for row in (verdict.get("breakdown") or []) if row.get("title")}
    # Hindi place names reach the gazetteer through the offline concept map.
    spoken = " ".join(mapped for mapped in
                      (english_for(token) or "" for token in
                       re.findall(r"[\u0900-\u097F]+", text or "")) if mapped)
    sent, clip = gazetteer(text) | gazetteer(spoken), gazetteer(hay)
    out = {"ok": True, "reason": "", "matched": sorted(hard),
           "sentence_countries": sorted(sent), "clip_countries": sorted(clip)}
    if not hard or hard <= GENERIC_EVIDENCE:
        out.update(ok=False, reason="only a generic word matched ("
                   + (", ".join(sorted(hard)) or "nothing") + "); people, crowd, city or protest "
                   "cannot carry a pick")
        return out
    if sent and clip and not (sent & clip):
        out.update(ok=False, reason="the clip is about " + "/".join(sorted(clip))
                   + ", the sentence is about " + "/".join(sorted(sent)))
        return out
    events = [w for w in EVENT_WORDS
              if re.search(r"(?<![a-z])" + w + r"", hay) and not re.search(r"(?<![a-z])" + w, text or "", re.I)]
    if events:
        out.update(ok=False, reason="the clip shows a " + events[0]
                   + " event the sentence never names")
        return out
    if not (hard & title_hits):
        out.update(ok=False, reason="the sentence object/action is only in the tags, not in the clip title")
        return out
    out["reason"] = ("title names " + ", ".join(sorted(hard & title_hits))
                     + " (sentence: " + (text or "")[:70] + ")")
    return out


def sentence_concepts(text: str) -> dict:
    """Grouped meanings of a sentence: {concept: the words that would prove it}.

    Hindi goes through the offline map, numbers count as their own concept, and all
    place names share one group so a country name can never look like three matches.
    """
    out: dict[str, set[str]] = {}
    for token in re.findall(r"[A-Za-z\u0900-\u097F][A-Za-z\u0900-\u097F'-]{2,}",
                            (text or "").lower()):
        english = english_for(token)
        spoken = [token] if token in CONCRETE else []
        words = [w.lower() for w in spoken + (english.split() if english else [])]
        for word in words:
            if word in GENERIC:
                continue
            if word in PLACE:
                out.setdefault("place", set()).update(PLACE)
                continue
            cid = CONCEPT_INDEX.get(word, word)
            if len(word) < 3:
                continue
            out.setdefault(cid, set()).update(CONCEPT_GROUPS.get(cid, (word,)))
    # An abstract theme has no picture of its own: a photo that shows the scene
    # that carries the theme still proves the sentence.
    for theme, proxies in THEME_PROXY.items():
        if theme in out:
            for cid in proxies:
                out.setdefault(cid, set()).update(CONCEPT_GROUPS.get(cid, (cid,)))
    for number in NUMBER_RE.finditer(text or ""):
        out[f"number:{number.group(0)}"] = {number.group(0)}
    return out


def item_matches(asset: dict, concepts: dict) -> tuple[list, list]:
    """Match evidence across title, description, tags and categories."""
    matched, nouns = [], []
    hay = " ".join(str(value or "") for value in (
        asset.get("title"), asset.get("description"), asset.get("category"),
        asset.get("url"), *(asset.get("tags") or []), *(asset.get("categories") or []))).lower()
    for cid, synonyms in concepts.items():
        if any(re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", hay) for word in synonyms):
            matched.append(cid)
            if cid != "place" and not cid.startswith("number:"):
                nouns.append(cid)
    return matched, nouns


def fit_item(asset: dict, concepts: dict, media: dict | None = None) -> dict:
    """Score sentence evidence; require a concrete object/action, never place-only."""
    title = str(asset.get("title") or "").lower()
    matched, _ = item_matches(asset, concepts)
    breakdown = []
    for cid in matched:
        if cid == "place" or cid.startswith("number:"):
            weight = 0.05
        elif cid in OBJECT_ACTION_CONCEPTS:
            weight = 1.0
        elif cid in GROUP_CONCEPTS:
            weight = 0.6
        else:
            weight = 0.35
        terms = concepts.get(cid, ())
        title_hit = any(term in title for term in terms)
        if title_hit and cid in OBJECT_ACTION_CONCEPTS:
            weight += 0.2
        breakdown.append({"match": cid, "weight": weight, "title": title_hit})
    score = round(sum(item["weight"] for item in breakdown), 2)
    has_object_action = any(item["match"] in OBJECT_ACTION_CONCEPTS for item in breakdown)
    place_only = bool(breakdown) and all(item["match"] == "place" or item["match"].startswith("number:")
                                         for item in breakdown)
    dur = float((media or {}).get("duration") or 0)
    if 3.0 <= dur <= 60.0:
        score += 0.1
    elif dur > 90.0:
        score -= 0.2
    score = round(score, 2)
    bad = bad_title(title)
    reason = "score threshold met" if score >= MIN_FIT_SCORE else f"score {score:.2f} below {MIN_FIT_SCORE:.2f}"
    if bad:
        reason = "a talk, lecture or trailer title, not footage"
    elif place_only or not has_object_action:
        reason = "no sentence object/action match; place or number cannot support a pick"
    ok = (score >= MIN_FIT_SCORE and has_object_action and not place_only and not bad)
    return {"ok": ok, "fit": score, "score": score, "matched": matched,
            "breakdown": breakdown, "has_object_action": has_object_action,
            "place_only": place_only, "threshold": MIN_FIT_SCORE, "reason": reason}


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
    kept = []
    for cand in ranked:
        if len(kept) >= count:
            break
        # ranked by score, not by time: compare with every kept slot, both directions,
        # so a good earlier sentence is not dropped because a later one ranked first
        if any(abs(cand["start"] - k["start"]) < MIN_GAP for k in kept):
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
    kept.sort(key=lambda c: c["start"])
    for i, ins in enumerate(kept, 1):
        ins["index"] = i
    return kept, skipped


# --------------------------------------------------------------------------
# geometry: every insert fills the frame; the hero insert also gets a circle
# --------------------------------------------------------------------------
def frame_rect(width: int, height: int) -> dict:
    """The b-roll always covers the whole deliverable frame: cover crop, no bars."""
    return {"x": 0, "y": 0, "w": int(width), "h": int(height)}


def cover_chain(width: int, height: int, fps: int) -> str:
    """Scale to cover the frame, then crop the overflow: no letterbox, no squeeze."""
    return (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={fps}")


def circle_mask(path: Path, size: int, soft_px: int = 3) -> Path:
    """An anti-aliased white circle with alpha: drawn large, then reduced."""
    from PIL import Image, ImageDraw

    big = int(size) * 4
    img = Image.new("L", (big, big), 0)
    pad = max(int(soft_px) * 4, 2)
    ImageDraw.Draw(img).ellipse([pad, pad, big - pad, big - pad], fill=255)
    img = img.resize((int(size), int(size)), Image.LANCZOS)
    white = Image.new("L", (int(size), int(size)), 255)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.merge("RGBA", (white, white, white, img)).save(path)
    return path


def mask_softness(path: Path) -> dict:
    """How many soft alpha steps the circle edge has: 0 means a jagged cutout."""
    from PIL import Image
    import numpy as np

    alpha = np.asarray(Image.open(path).convert("RGBA"))[:, :, 3]
    row = alpha[alpha.shape[0] // 2]
    steps = int(((row > 12) & (row < 243)).sum())
    return {"edge_pixels": steps, "soft": steps >= 2, "min_alpha": int(row.min()),
            "max_alpha": int(row.max())}


def hero_x_expr(width: int, size: int, dur: float, ease: float = 0.4) -> str:
    """Centre -> left over `ease` seconds with smoothstep, then back at the end."""
    xc = (int(width) - int(size)) // 2
    xl = int(int(width) * 0.06)
    p1 = f"min(t/{ease:.3f},1)"
    p2 = f"min(max(t-({dur - ease:.3f}),0)/{ease:.3f},1)"
    s1 = f"({p1}*{p1}*(3-2*{p1}))"
    s2 = f"({p2}*{p2}*(3-2*{p2}))"
    return (f"if(lt(t,{ease:.3f}),lerp({xc},{xl},{s1}),"
            f"if(lt(t,{dur - ease:.3f}),{xl},lerp({xl},{xc},{s2})))")


CONTENT_MIN = 0.90       # at least 90% of the frame must be real picture, never bars
FLAT_STD = 4.0           # a bar row/column has almost no brightness variation
FLAT_TOL = 8.0           # and stays the same brightness as the outer edge row


def frame_content(frame) -> dict:
    """Measure the real picture area of one frame.

    A letterbox or pillarbox bar is a flat band of rows (top/bottom) or columns
    (left/right): low variation across the whole line and the same brightness as
    the outer edge. The content fraction is the area left after those bands.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"content_fraction": None, "edge_flatness": None, "bars_px": {}}
    if frame is None or getattr(frame, "size", 0) == 0:
        return {"content_fraction": None, "edge_flatness": None, "bars_px": {}}
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
    h, w = gray.shape[:2]
    rows_std, rows_mean = gray.std(axis=1), gray.mean(axis=1)
    cols_std, cols_mean = gray.std(axis=0), gray.mean(axis=0)

    def band(stds, means):
        ref = float(means[0])
        n = 0
        for s, m in zip(stds, means):
            if float(s) <= FLAT_STD and abs(float(m) - ref) <= FLAT_TOL:
                n += 1
            else:
                break
        return n

    top = band(rows_std, rows_mean)
    bottom = band(rows_std[::-1], rows_mean[::-1])
    left = band(cols_std, cols_mean)
    right = band(cols_std[::-1], cols_mean[::-1])
    if top + bottom > h:
        bottom = max(0, h - top)
    if left + right > w:
        right = max(0, w - left)
    ch, cw = max(0, h - top - bottom), max(0, w - left - right)
    content = round(float(ch * cw) / float(max(1, h * w)), 4)
    outer_r = max(1, int(round(h * 0.10)))
    outer_c = max(1, int(round(w * 0.10)))

    def flat_share(stds, n):
        seg = stds[:n]
        return float((seg <= FLAT_STD).mean()) if len(seg) else 0.0

    flat = float(np.mean([flat_share(rows_std, outer_r), flat_share(rows_std[::-1], outer_r),
                          flat_share(cols_std, outer_c), flat_share(cols_std[::-1], outer_c)]))
    return {"content_fraction": content, "edge_flatness": round(flat, 4),
            "bars_px": {"top": int(top), "bottom": int(bottom), "left": int(left), "right": int(right)}}


def frame_layout(path: Path, samples: int = 5) -> dict:
    """Sample several frames of a clip or still: content fraction, edge flatness, frame change."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"frames": 0, "content_fraction": None, "edge_flatness": None,
                "bars_px": {}, "frame_change": None}
    p = str(path)
    still = p.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".bmp"))
    frames = []
    if still:
        im = cv2.imread(p)
        if im is not None:
            frames.append(im)
    else:
        cap = cv2.VideoCapture(p)
        if cap.isOpened():
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            dur = total / fps if total and fps else float((probe_media(Path(p)) or {}).get("duration") or 3.0)
            for frac in [0.08, 0.29, 0.50, 0.71, 0.92][:samples]:
                cap.set(cv2.CAP_PROP_POS_MSEC, float(dur * frac * 1000.0))
                ok, im = cap.read()
                if ok and im is not None:
                    frames.append(im)
            cap.release()
    per = [frame_content(f) for f in frames]
    good = [x for x in per if x.get("content_fraction") is not None]
    change = 0.0
    if len(frames) > 1:
        small = [cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (320, 180)).astype("float32") for f in (frames[0], frames[-1])]
        change = float((np.abs(small[0] - small[1]) > 10).mean())
    if not good:
        return {"frames": 0, "content_fraction": None, "edge_flatness": None,
                "bars_px": {}, "frame_change": round(change, 4)}
    worst = min(good, key=lambda x: x["content_fraction"])
    return {"frames": len(good), "content_fraction": worst["content_fraction"],
            "edge_flatness": round(max(float(x["edge_flatness"]) for x in good), 4),
            "bars_px": worst["bars_px"], "frame_change": round(change, 4)}


def frame_coverage(path: Path, start: float, dur: float, width: int, height: int,
                   mask_path: Path | None = None) -> dict:
    """Measure the shot: real content fraction, edge flatness and frame change.

    For a behind-presenter insert the presenter silhouette is intentionally the
    same as the presenter frame (the clip plays behind it), so whole-frame change
    understates motion. When `mask_path` is given the signal is measured on the
    pixels outside the presenter mask (white in the chroma mask).
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"changed": None, "changed_signal": None, "signal_region": "whole_frame",
                "presenter_share": None, "edge_luma": None, "content_fraction": None,
                "edge_flatness": None, "bars_px": {}}
    cap = cv2.VideoCapture(str(path))
    mcap = cv2.VideoCapture(str(mask_path)) if mask_path and Path(mask_path).is_file() else None
    small_h = int(240 * height / max(width, 1))
    diffs, masks = [], []
    for t in (max(0.0, start - 0.25), start + dur * 0.5):
        cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000)
        ok, frame = cap.read()
        diffs.append(cv2.resize(frame, (240, small_h)) if ok else None)
        if mcap is not None:
            mcap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000)
            mok, mframe = mcap.read()
            if mok and mframe is not None:
                mg = cv2.cvtColor(mframe, cv2.COLOR_BGR2GRAY)
                masks.append(cv2.resize(mg, (240, small_h), interpolation=cv2.INTER_AREA))
            else:
                masks.append(None)
    layouts = []
    for frac in (0.2, 0.5, 0.8):
        cap.set(cv2.CAP_PROP_POS_MSEC, float(start + dur * frac) * 1000)
        ok, frame = cap.read()
        if ok and frame is not None:
            m = frame_content(frame)
            if m.get("content_fraction") is not None:
                layouts.append(m)
    cap.release()
    if mcap is not None:
        mcap.release()
    changed = changed_signal = edge = None
    signal_region, presenter_share = "whole_frame", 0.0
    if diffs and all(f is not None for f in diffs):
        a, b = diffs[0].astype("float32"), diffs[1].astype("float32")
        diff = np.abs(a - b).mean(axis=2)
        changed = round(float((diff > 10).mean()), 4)
        changed_signal = changed
        if len(masks) == 2 and all(m is not None for m in masks):
            clear = (masks[0] < 40) & (masks[1] < 40)
            presenter_share = round(float((~clear).mean()), 4)
            changed_signal = round(float((diff[clear] > 10).mean()), 4) if clear.any() else 0.0
            signal_region = "outside_presenter"
        gray = b.mean(axis=2)
        ring = max(1, gray.shape[0] // 40)
        edge = float(np.mean([gray[:ring].mean(), gray[-ring:].mean(),
                              gray[:, :ring].mean(), gray[:, -ring:].mean()]))
    extra = {"changed": changed, "changed_signal": changed_signal,
             "signal_region": signal_region, "presenter_share": presenter_share,
             "edge_luma": None if edge is None else round(edge, 2)}
    if not layouts:
        return {**extra, "content_fraction": None, "edge_flatness": None, "bars_px": {}}
    worst = min(layouts, key=lambda x: x["content_fraction"])
    return {**extra, "content_fraction": worst["content_fraction"],
            "edge_flatness": round(max(float(x["edge_flatness"]) for x in layouts), 4),
            "bars_px": worst["bars_px"], "layout_frames": len(layouts)}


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
# Some words only mean a talk when the clip is not clearly real footage: a protest
# clip tagged 'speech, megaphone, rally, crowd' is footage, not a lecture.
BAD_TITLE = ("documentary", "interview", "lecture", "conference",
             "podcast", "webinar", "trailer", "logo",
             "opening credits", "making of", "tutorial", "album", "song",
             "seminar", "panel discussion", "debate", "keynote", "webcast")
SOFT_BAD_TITLE = ("speech", "talk", "press", "session", "review", "title")
FOOTAGE_TITLE = ("protest", "rally", "demonstration", "march", "crowd", "megaphone",
                 "placard", "banner", "street", "outdoor", "footage", "nature", "timelapse")


def bad_title(title: str) -> bool:
    """True when a stock title names a talk, trailer or graphic instead of footage."""
    text = str(title or "").lower()
    if any(bad in text for bad in BAD_TITLE):
        return True
    if not any(bad in text for bad in SOFT_BAD_TITLE):
        return False
    return not any(good in text for good in FOOTAGE_TITLE)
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


def usable(media: dict | None) -> bool:
    return bool(media) and MIN_LEN <= float(media.get("duration") or 0) <= VIDEO_MAX


def archive_queries(concepts: dict, text: str) -> list[str]:
    """Create up to three concrete English searches from sentence meaning."""
    nouns = [cid for cid in concepts if cid not in {"place", "mission", "system", "development", "problem", "strength"}
             and not cid.startswith("number:")]
    tokens = set(re.findall(r"[a-z]+", (text or "").lower()))
    mapped = {word.lower() for token in re.findall(r"[ऀ-ॿ]+", text or "")
              for word in (english_for(token) or "").split()}
    subjects = set(nouns) | tokens | mapped
    phrase_groups = [
        ({"corruption", "department", "government", "bureaucracy", "office", "system"},
         ["corruption protest crowd", "government office queue", "official reviewing documents"]),
        ({"citizen", "people", "public", "crowd", "audience"},
         ["citizens walking city street", "people protest public square", "community meeting raising hands"]),
        ({"document", "evidence", "research", "truth", "record", "investigation"},
         ["government office filing documents", "official reviewing paper records", "journalist investigating corruption"]),
        ({"question", "answer", "discussion", "meeting"},
         ["person asking question public meeting", "audience raising hands meeting", "speaker answering audience"]),
        ({"video", "phone", "mobile", "internet", "follower"},
         ["man recording video on phone", "people watching phone video", "creator speaking to camera"]),
        ({"road", "street", "walk", "alone"},
         ["man walking alone street", "people walking city road", "pedestrians crossing urban street"]),
        ({"nation", "constitution"},
         ["Indian national flag rally", "India republic day parade crowd", "Indian citizens flag procession"]),
    ]
    hit_groups = [phrases for group, phrases in phrase_groups if subjects & group]
    queries = []
    # take one phrase from each matching meaning group first, so a later meaning
    # (for example nation/constitution) is not hidden by the first group
    for i in range(3):
        for phrases in hit_groups:
            if i < len(phrases):
                queries.append(phrases[i])
    if not queries:
        visual = [cid for cid in nouns if cid not in ABSTRACT_CONCEPTS]
        if visual:
            subject = visual[0].replace("_", " ")
            queries.extend([f"{subject} people working", f"{subject} city street", f"{subject} public office"])
    return list(dict.fromkeys(queries))[:4]


SCREEN_WORDS = ("वीडियो", "फ़ोन", "फोन", "मोबाइल", "स्क्रीन", "कंप्यूटर", "इंटरनेट",
                "सिस्टम", "सोशल", "कैमरा", "video", "phone", "mobile", "screen", "computer",
                "internet", "system", "social", "camera")
SCREEN_CONCEPTS = {"phone", "mobile", "internet", "computer", "screen", "camera", "video",
                   "system", "media", "social", "device", "app"}


from _guard import heavy_step  # noqa: E402 - local helper


@heavy_step("image")
def frame_features(path: Path, samples: int = 4) -> dict:
    """Read a few frames of the downloaded clip: light, contrast, motion, faces, bright screens."""
    import cv2
    import numpy as np
    try:
        still = str(path).lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
        frames = []
        if still:
            frame = cv2.imread(str(path))
            if frame is not None:
                h, w = frame.shape[:2]
                if w > 640:
                    frame = cv2.resize(frame, (640, int(h * 640 / w)))
                frames.append(frame)
        else:
            cap = cv2.VideoCapture(str(path))
            if not cap.isOpened():
                return {"ok": False, "reason": "the clip opens but no frame can be decoded"}
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            dur = total / fps if total and fps else float((probe_media(path) or {}).get("duration") or 3.0)
            stamps = [max(0.05, dur * f) for f in (0.12, 0.34, 0.56, 0.78)][:samples]
            for ts in stamps:
                cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                h, w = frame.shape[:2]
                if w > 640:
                    frame = cv2.resize(frame, (640, int(h * 640 / w)))
                frames.append(frame)
            cap.release()
        if not frames:
            return {"ok": False, "reason": "no frame could be read from the downloaded clip"}
        small = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
        means = [float(g.mean()) for g in small]
        bright = float(means and sum(means) / len(means))
        p5 = float(np.percentile(small[0], 5))
        p95 = float(np.percentile(small[0], 95))
        contrast = p95 - p5
        motion = float(np.mean([np.mean(cv2.absdiff(a, b)) for a, b in zip(small, small[1:])])) if len(small) > 1 else 0.0
        # share of near-black pixels: on a dark keyed background these pixels do
        # not change, so the full-frame gate reads them as bars
        dark_share = float(np.mean([float((g < 26).mean()) for g in small]))
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        faces = 0
        screens = 0
        for f, g in zip(frames, small):
            if cascade.empty():
                break
            found = cascade.detectMultiScale(g, scaleFactor=1.15, minNeighbors=6, minSize=(28, 28))
            faces = max(faces, len(found) if found is not None else 0)
            hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
            mask = (((hsv[:, :, 2] >= 190) & (hsv[:, :, 1] <= 85)) | ((hsv[:, :, 2] <= 55))).astype(np.uint8) * 255
            cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            area = f.shape[0] * f.shape[1]
            for c in cnts:
                a = cv2.contourArea(c)
                if a < area * 0.02:
                    continue
                x, y, w, h = cv2.boundingRect(c)
                if w > 0 and h > 0 and (w / h) > 1.15 and (w / h) < 2.6 and a / float(w * h) > 0.72:
                    screens += 1
        return {"ok": True, "frames": len(frames), "brightness": round(bright, 1),
                "contrast": round(contrast, 1), "motion": round(motion, 2),
                "dark_share": round(dark_share, 3), "still": still,
                "faces": int(faces), "screens": int(screens)}
    except Exception as exc:  # noqa: BLE001 - a frame probe must not break the pick
        return {"ok": True, "frames": 0, "note": f"frame probe skipped: {exc}"}


@heavy_step("image")
def frame_check(path: Path, text: str, concepts: dict) -> dict:
    """Drop a clip whose own frames do not match the sentence, or that has real bars."""
    feat = frame_features(path)
    if not feat.get("ok"):
        return {**feat, "pass": False}
    if not feat.get("frames"):
        return {**feat, "pass": True, "reason": "frame probe skipped"}
    geo = frame_layout(path)
    for key in ("content_fraction", "edge_flatness", "bars_px", "frame_change"):
        feat[key] = geo.get(key)
    bright = float(feat.get("brightness") or 0)
    contrast = float(feat.get("contrast") or 0)
    motion = float(feat.get("motion") or 0)
    if bright < 18 or bright > 245 or contrast < 22:
        return {**feat, "pass": False,
                "reason": f"frames are blank or flat (brightness {bright:.0f}, contrast {contrast:.0f})"}
    content = feat.get("content_fraction")
    flat = float(feat.get("edge_flatness") or 0)
    change = float(feat.get("frame_change") or 0)
    if content is None:
        return {**feat, "pass": False,
                "reason": "frame layout could not be measured (content fraction missing)"}
    if float(content) < CONTENT_MIN:
        return {**feat, "pass": False,
                "reason": (f"letterbox or bars: content fraction {float(content):.2f} is below "
                           f"{CONTENT_MIN:.2f} (edge flatness {flat:.2f}, frame change {change:.2f})")}
    if not feat.get("still") and motion < 0.8:
        return {**feat, "pass": False,
                "reason": f"frames do not move ({motion:.2f} mean difference): a still image in a video wrapper"}
    low = str(text or "").lower()
    wants_screen = bool(set(concepts) & SCREEN_CONCEPTS) or any(w in low for w in SCREEN_WORDS)
    if wants_screen and not feat.get("still") and feat.get("faces", 0) == 0 and feat.get("screens", 0) == 0 and motion < 2.5:
        return {**feat, "pass": False,
                "reason": "sentence names a screen, phone or video, but the frames show no face, no screen and little motion"}
    return {**feat, "pass": True,
            "reason": (f"frames show picture, motion and subject (content {float(content):.2f}, "
                       f"edge flatness {flat:.2f}, frame change {change:.2f})")}


def resolve(slot: dict, local: list, root: Path, aspect: str, trace: list,
            rejections: list | None = None, exclude: set | None = None) -> dict | None:
    """One asset for one slot: a folder asset if any, else the best free clip, then a still.

    The fit rule runs before a download: an item whose own name cannot prove three
    content matches is rejected for free, and the reason is kept for the report.
    """
    if local:
        return local_asset(Path(local.pop(0)))
    text = slot.get("text") or ""
    concepts = sentence_concepts(text)
    if not concepts:
        if trace is not None:
            trace.append({"why": "the sentence names nothing a camera can show"})
        return None
    queries = archive_queries(concepts, text)
    if trace is not None:
        trace.extend({"query": query, "source": "video+category+stills"} for query in queries)

    def reject(asset: dict, verdict: dict, stage: str) -> None:
        if rejections is None:
            return
        seen = verdict.get("frame_check") or {}
        rejections.append({"title": asset.get("title"), "provider": asset.get("provider"),
                           "kind": asset.get("kind"), "at": stage,
                           "matched": verdict.get("matched"), "score": verdict.get("score", verdict.get("fit")),
                           "breakdown": verdict.get("breakdown", []),
                           "content_fraction": seen.get("content_fraction"),
                           "edge_flatness": seen.get("edge_flatness"),
                           "frame_change": seen.get("frame_change"),
                           "frame_check": seen or None,
                           "reason": verdict.get("reason")})

    # cache first: re-score clips already downloaded to this project's library
    if trace is not None:
        trace.append({"query": "local library cache", "source": "cache", "cached": len(cached_assets(root))})
    cached = [a for a in cached_assets(root)
              if "https://" in str(a.get("url") or "") and a.get("kind") == "video"]
    cached.sort(key=lambda a: fit_item(a, concepts, None)["fit"], reverse=True)
    for asset in cached:
        asset_id = str(asset.get("source") or asset.get("path") or asset.get("title") or "")
        if exclude and asset_id in exclude:
            continue
        verdict = fit_item(asset, concepts, None)
        if not verdict["ok"]:
            reject(asset, verdict, "title")
            continue
        rel = relevance(asset, verdict, text)
        if not rel["ok"]:
            reject(asset, {**verdict, "reason": rel["reason"]}, "relevance")
            continue
        path = Path(str(asset.get("path") or ""))
        media = probe_media(path) if path.is_file() else None
        if not usable(media):
            continue
        verdict = fit_item(asset, concepts, media)
        seen = frame_check(path, text, concepts)
        if seen.get("pass"):
            return {**asset, "path": str(path), "query": "cache", "media": media,
                    "fit": verdict["fit"], "score": verdict["score"],
                    "score_breakdown": verdict["breakdown"], "matched": verdict["matched"],
                    "required": verdict["threshold"], "reason": verdict["reason"],
                    "reason_why": "names " + ", ".join(verdict["matched"]),
                    "frame_check": seen, "relevance": rel}
        reject(asset, {**verdict, "reason": seen.get("reason"), "frame_check": seen}, "frames")
    for query in queries:
        wants_space = any(w in query.lower() for w in SPACE_WORDS)
        found = [a for a in search_videos(query, 8)
                 if a.get("url") and (a.get("provider") != "nasa" or wants_space)]
        # the best fit first: a weak but passing clip must not win over a strong one
        found.sort(key=lambda a: fit_item(a, concepts, None)["fit"], reverse=True)
        if trace is not None:
            trace.append({"query": query, "videos": len(found)})
        # the archive's own category for the topic: files that are the thing
        if has_budget() and len(found) < 3:
            try:
                found += [a for a in search_wikimedia_category(query, 4) if a.get("kind") == "video"]
                if trace is not None:
                    trace.append({"query": query, "category_videos": len(found)})
            except Exception as exc:  # noqa: BLE001 - a category lookup must not stop the edit
                log(f"WARN category search failed: {exc}")
        for asset in found:
            asset_id = str(asset.get("source") or asset.get("path") or asset.get("title") or "")
            if exclude and asset_id in exclude:
                continue
            verdict = fit_item(asset, concepts, None)
            if not verdict["ok"]:
                reject(asset, verdict, "title")
                continue
            rel = relevance(asset, verdict, text)
            if not rel["ok"]:
                reject(asset, {**verdict, "reason": rel["reason"]}, "relevance")
                continue
            if not has_budget():
                break
            path = fetch_cached(asset, root, timeout=45)
            media = probe_media(path) if path else None
            if not usable(media):
                if media:
                    reject(asset, {"reason": f"{media.get('duration', 0):.0f} s long, outside 3-240 s",
                                   "fit": verdict["fit"], "matched": verdict["matched"]}, "length")
                continue
            verdict = fit_item(asset, concepts, media)
            if verdict["ok"]:
                # the title matched; now look at the clip's own frames before accepting it
                seen = frame_check(path, text, concepts)
                if seen.get("pass"):
                    return {**asset, "path": str(path), "query": query, "media": media,
                            "fit": verdict["fit"], "score": verdict["score"],
                            "score_breakdown": verdict["breakdown"], "matched": verdict["matched"],
                            "required": verdict["threshold"], "reason": verdict["reason"],
                            "reason_why": "names " + ", ".join(verdict["matched"]),
                            "frame_check": seen, "relevance": rel}
                reject(asset, {**verdict, "reason": seen.get("reason"), "frame_check": seen}, "frames")
            else:
                reject(asset, verdict, "fit")
    # no clip fit: a photo, but only after every video source missed
    for query in queries[:4]:
        found = [a for a in search_stills(query, 6) if a.get("url")]
        if has_budget() and len(found) < 3:
            try:
                found += [a for a in search_wikimedia_category(query, 6) if a.get("kind") == "image"]
            except Exception as exc:  # noqa: BLE001
                log(f"WARN category search failed: {exc}")
        if trace is not None:
            trace.append({"query": query, "stills": len(found)})
        for asset in found:
            verdict = fit_item(asset, concepts, None)
            if not verdict["ok"]:
                reject(asset, verdict, "still")
                continue
            rel = relevance(asset, verdict, text)
            if not rel["ok"]:
                reject(asset, {**verdict, "reason": rel["reason"]}, "still:relevance")
                continue
            if not has_budget():
                break
            path = fetch_cached(asset, root, timeout=45)
            media = probe_media(path) if path else None
            if media and media["width"] and media["height"]:
                seen = frame_check(path, text, concepts)
                if not seen.get("pass"):
                    reject(asset, {**verdict, "reason": seen.get("reason"), "frame_check": seen}, "frames")
                    continue
                return {**asset, "path": str(path), "query": query, "media": media,
                        "fit": verdict["fit"], "score": verdict["score"],
                        "score_breakdown": verdict["breakdown"], "matched": verdict["matched"],
                        "required": verdict["threshold"], "reason": verdict["reason"],
                        "reason_why": "names " + ", ".join(verdict["matched"]),
                        "frame_check": seen, "relevance": rel}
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


def build_graph(inserts: list, width: int, height: int, fps: int) -> tuple[str, str]:
    """filter_complex plus its output label.

    A normal insert covers the whole frame. The hero insert puts the speaker in a
    circular mask that travels from centre to the left and back, over full-frame
    b-roll; the EASE is real easing (smoothstep), not a linear slide.
    """
    parts, prev = [], "0:v"
    for i, ins in enumerate(inserts, 1):
        dur = float(ins["dur"])
        start = float(ins["start"])
        fade = min(FADE, dur / 4)
        base = cover_chain(width, height, fps)
        if ins.get("kind") != "video":
            base = (f"{motion_filter('zoom-in', max(int(dur * fps), 2), width, height, fps, amount=1.08)},"
                    f"setsar=1")
        if ins.get("layout") == "behind-presenter":
            # b-roll plays BEHIND the keyed presenter: the full-frame clip is the
            # background and the presenter (from the chroma mask) stays in front
            mask_idx = int(ins["behind"]["mask_input"])
            parts.append(f"[{i}:v]{base},trim=duration={dur},setpts=PTS-STARTPTS[bg{i}]")
            parts.append(f"[0:v]trim=start={start:.3f}:end={start + dur:.3f},setpts=PTS-STARTPTS,"
                         f"fps={fps}[fg{i}]")
            parts.append(f"[{mask_idx}:v]trim=start={start:.3f}:end={start + dur:.3f},"
                         f"setpts=PTS-STARTPTS,format=gray,scale={width}:{height}[mk{i}]")
            parts.append(f"[fg{i}][mk{i}]alphamerge[cir{i}]")
            parts.append(f"[bg{i}][cir{i}]overlay=0:0:shortest=1[eof{i}]")
            parts.append(f"[eof{i}]fade=t=in:st=0:d={fade}:alpha=1,"
                         f"fade=t=out:st={dur - fade:.3f}:d={fade}:alpha=1,"
                         f"setpts=PTS+{start:.3f}/TB[o{i}]")
        elif ins.get("layout") == "hero-circle":
            size = int(ins["hero"]["size"])
            mask_idx = int(ins["hero"]["mask_input"])
            yc = int((height - size) / 2)
            parts.append(f"[{i}:v]{base},trim=duration={dur},setpts=PTS-STARTPTS[bg{i}]")
            parts.append(f"[0:v]trim=start={start:.3f}:end={start + dur:.3f},setpts=PTS-STARTPTS,"
                         f"scale={size}:{size}:force_original_aspect_ratio=increase,"
                         f"crop={size}:{size},setsar=1,fps={fps},format=rgba[th{i}]")
            # alphamerge reads the mask's LUMA, not its alpha: extract alpha first
            # (the mask is white everywhere with the circle only in alpha, so
            # merging the raw RGBA input gave an opaque square, not a circle)
            parts.append(f"[{mask_idx}:v]format=rgba,alphaextract[mk{i}]")
            parts.append(f"[th{i}][mk{i}]alphamerge[cir{i}]")
            expr = hero_x_expr(width, size, dur)
            parts.append(f"[bg{i}][cir{i}]overlay=x='{expr}':y={yc}:shortest=1[eof{i}]")
            parts.append(f"[eof{i}]fade=t=in:st=0:d={fade}:alpha=1,"
                         f"fade=t=out:st={dur - fade:.3f}:d={fade}:alpha=1,"
                         f"setpts=PTS+{start:.3f}/TB[o{i}]")
        else:
            parts.append(f"[{i}:v]{base},trim=duration={dur},setpts=PTS-STARTPTS,format=rgba,"
                         f"fade=t=in:st=0:d={fade}:alpha=1,"
                         f"fade=t=out:st={dur - fade:.3f}:d={fade}:alpha=1,"
                         f"setpts=PTS+{start:.3f}/TB[o{i}]")
        parts.append(f"[{prev}][o{i}]overlay=x=0:y=0:"
                     f"enable='between(t,{start:.3f},{start + dur:.3f})':"
                     f"eof_action=pass[v{i}]")
        prev = f"v{i}"
    return ";".join(parts), prev


# --------------------------------------------------------------------------
# credits
# --------------------------------------------------------------------------
# Some stock sites answer 403 to a bot; that is not a dead credit page.
BLOCKED = (403, 429, 500, 503)
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")


def url_ok(url: str | None) -> int | None:
    """HTTP status of a credit URL; a 404 in the credits file is a broken credit."""
    if not url or not str(url).startswith("http"):
        return 200  # local file: nothing to check
    for headers in ({**UA}, {"User-Agent": BROWSER_UA, "Accept": "text/html"}):
        try:
            req = urllib.request.Request(url, headers=headers, method="HEAD")
            with urllib.request.urlopen(req, timeout=15) as resp:
                return int(resp.status)
        except Exception as exc:  # noqa: BLE001 - some hosts reject HEAD; try a ranged GET
            code = getattr(exc, "code", None)
            try:
                req = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-1024"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return int(resp.status)
            except Exception as exc2:  # noqa: BLE001
                code = getattr(exc2, "code", None) or code
            if code and int(code) not in BLOCKED:
                return int(code)
            last = int(code) if code else 0
    return int(locals().get("last") or 0)


def unsplash_check() -> dict:
    """One live Unsplash request: proves the key works and records the photo id.

    Cached for a day: one request per project, so the hourly quota stays free
    for the pictures the video actually needs.
    """
    import time as _time
    from _paths import project_root, read_json, write_json
    cache = project_root() / "edit" / "credits" / "unsplash-check.json"
    try:
        saved = read_json(cache, {})
        if saved and _time.time() - float(saved.get("checked_at") or 0) < 86400:
            return saved
    except Exception:  # noqa: BLE001 - a broken cache is just a missing cache
        pass
    try:
        from stock import search_unsplash
        hits = search_unsplash("protest", 1)
        if not hits:
            return {"provider": "unsplash", "status": 0, "photo_id": None,
                    "note": "no result or the key was rejected; see the stage log"}
        first = hits[0]
        out = {"provider": "unsplash", "status": 200, "photo_id": first.get("item_id"),
               "page": first.get("source"), "creator": first.get("creator"),
               "license": first.get("license"), "checked_at": _time.time()}
        try:
            write_json(cache, out)
        except Exception:  # noqa: BLE001
            pass
        return out
    except Exception as exc:  # noqa: BLE001 - a dead key must not stop the edit
        return {"provider": "unsplash", "status": None, "photo_id": None,
                "note": str(exc)[:200]}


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


def credits_text(items: list, video: str, check: dict | None = None) -> str:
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
    if check:
        # the live key check: a real photo id, so a 401 can never be hidden
        lines += ["", "Stock key check", "---------------",
                  f"{str(check.get('provider', 'unsplash')).title()}: photo "
                  f"{check.get('photo_id') or '-'} answered HTTP {check.get('status')}"
                  + (f" ({check.get('creator')})" if check.get("creator") else ""),
                  f"page: {check.get('page') or 'n/a'}"]
        if check.get("note"):
            lines.append(f"note: {check['note']}")
    return "\n".join(lines) + "\n"


def analyze_picks(root: Path, plan: dict, transcript: dict, duration: float, count: int,
                  topic: str | None = None, dry_run: bool = False,
                  exclude_ids: set | None = None, exclude_spans: list | None = None) -> dict:
    """Search and pick the b-roll slots only. No video is written here."""
    out_cfg = plan.get("output") or {}
    rect = frame_rect(int(out_cfg.get("width") or 1920), int(out_cfg.get("height") or 1080))
    slots, skipped = plan_inserts(transcript.get("segments") or [], plan, duration, count)
    local = list((plan.get("assets") or {}).get("broll") or [])
    if topic:
        for slot in slots:
            slot["hits"] = [*slot.get("hits", []), f"explicit topic: {topic}"]
    inserts, unresolved, rejected = [], [], []
    queries_used = []
    used_ids: set = set(exclude_ids or set())
    for slot in slots:
        if exclude_spans and any(float(slot["start"]) < float(e) and float(s) < float(slot["end"])
                                 for s, e in exclude_spans):
            skipped.append({"text": slot.get("text"), "why": "slot already covered by a saved pick"})
            continue
        trace: list = []
        asset = resolve({**slot, "hits": [topic] if topic else slot["hits"]},
                        local, root, out_cfg.get("aspect", "16:9"), trace, rejected,
                        exclude=used_ids)
        queries_used.extend(item["query"] for item in trace if item.get("query"))
        if not asset:
            unresolved.append({"start": slot["start"], "text": slot["text"], "why": "no asset matched",
                               "queries": [item["query"] for item in trace if item.get("query")]})
            continue
        asset_id = str(asset.get("source") or asset.get("path") or asset.get("title") or "")
        if asset_id in used_ids:
            unresolved.append({"start": slot["start"], "text": slot["text"],
                               "why": "the only match is a clip this video already uses",
                               "clip": asset.get("title")})
            log(f"skip duplicate clip at {slot['start']:.2f}s: {asset.get('title')}")
            continue
        used_ids.add(asset_id)
        if asset.get("kind") == "video":
            slot["dur"] = round(min(float(slot["dur"]), float(asset["media"]["duration"])), 3)
            slot["end"] = round(float(slot["start"]) + slot["dur"], 3)
        inserts.append({**slot, **asset, "search_trace": trace,
                        "rect": dict(rect), "layout": "full-frame",
                        "in": slot["start"], "out": slot["end"]})
        log(f"b-roll {slot['start']:.2f}s <- {asset.get('provider')} {asset.get('title')}")
    return {"inserts": inserts, "unresolved": unresolved, "rejected": rejected,
            "queries": queries_used, "slots": slots, "skipped": skipped, "requested": count}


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
        # Every insert fills the frame: cover crop to the deliverable size.
        rect = frame_rect(width, height)
        hero_wanted = int(cfg.get("hero") or 0)

        words_path = (state.get("artifacts") or {}).get("asr")
        transcript = read_json(words_path, {}) if words_path else {}
        topic = args.query or cfg.get("query")
        # Approved storyboard: use the picks it saved, never search stock again.
        from _storyboard import load_storyboard  # noqa: E402 - local helper
        sb_rows, sb_data = load_storyboard(root, state)
        stock_failed = False
        if sb_rows is not None:
            kept = [r["id"] for r in sb_rows if r["kind"] == "broll" and r["keep"]]
            saved = {item.get("id"): item for item in (sb_data.get("broll") or [])}
            inserts = [dict(saved[i]) for i in kept if i in saved]
            unresolved, rejected, queries_used, slots, skipped = [], [], [], [], []
            count = int(sb_data.get("broll_requested") or count or len(inserts))
            # a saved pick still has to pass the frame check: an older storyboard
            # can name a dark, blank or static clip that fails the full-frame gate
            checked = []
            for ins in inserts:
                clip = Path(str(ins.get("path") or ""))
                if clip.is_file():
                    spoken = str(ins.get("text") or "")
                    seen = frame_check(clip, spoken, sentence_concepts(spoken))
                    if not seen.get("pass"):
                        rejected.append({"title": ins.get("title"), "provider": ins.get("provider"),
                                         "kind": ins.get("kind"), "at": "frames",
                                         "matched": ins.get("matched"), "score": ins.get("score"),
                                         "breakdown": [], "content_fraction": seen.get("content_fraction"),
                                         "edge_flatness": seen.get("edge_flatness"),
                                         "frame_change": seen.get("frame_change"),
                                         "frame_check": seen, "reason": seen.get("reason")})
                        log(f"WARN saved b-roll pick rejected: {seen.get('reason')} ({ins.get('title')})")
                        continue
                    ins["frame_check"] = seen
                checked.append(ins)
            inserts = checked
            log(f"broll: {len(inserts)} saved pick(s) from the storyboard")
            if kept and not inserts:
                # every saved pick failed its frame check: search for a clip that passes
                import stock as _stock  # noqa: E402 - local helper
                from _robust import mask_secrets  # noqa: E402 - local helper
                _stock.reset_failures()
                try:
                    picks = analyze_picks(root, plan, transcript, duration, count, topic=topic,
                                          dry_run=args.dry_run)
                except Exception as exc:  # noqa: BLE001 - stock outage must not stop the edit
                    log(f"WARN b-roll search failed: {mask_secrets(str(exc))[:160]}; "
                        "continuing with no b-roll (graphics and the rest still run)")
                    picks = {"inserts": [], "unresolved": [], "rejected": [], "queries": [],
                             "slots": [], "skipped": [], "requested": count}
                    stock_failed = True
                inserts = picks["inserts"]
                unresolved = picks["unresolved"]
                rejected = [*rejected, *picks["rejected"]]
                queries_used, slots, skipped = picks["queries"], picks["slots"], picks["skipped"]
                if slots and not inserts and _stock.failures() and not args.dry_run:
                    stock_failed = True
            if inserts and len(inserts) < count:
                # saved picks cover only part of the storyboard: search the free slots
                import stock as _stock  # noqa: E402 - local helper
                from _robust import mask_secrets  # noqa: E402 - local helper
                _stock.reset_failures()
                have_ids = {str(i.get("source") or i.get("path") or i.get("title") or "") for i in inserts}
                have_spans = [(float(i.get("start") or i.get("in") or 0),
                               float(i.get("end") or i.get("out") or 0)) for i in inserts]
                try:
                    extra = analyze_picks(root, plan, transcript, duration, count, topic=topic,
                                          dry_run=args.dry_run, exclude_ids=have_ids,
                                          exclude_spans=have_spans)
                except Exception as exc:  # noqa: BLE001 - stock outage must not stop the edit
                    log(f"WARN b-roll search failed: {mask_secrets(str(exc))[:160]}; "
                        "continuing with the saved picks")
                    extra = None
                if extra:
                    for cand in extra["inserts"]:
                        cid = str(cand.get("source") or cand.get("path") or cand.get("title") or "")
                        cs, ce = float(cand.get("start") or cand.get("in") or 0), float(cand.get("end") or cand.get("out") or 0)
                        if cid in have_ids or any(cs < e and s < ce for s, e in have_spans):
                            continue
                        inserts.append(cand)
                        have_ids.add(cid)
                        have_spans.append((cs, ce))
                    unresolved.extend(extra["unresolved"])
                    rejected.extend(extra["rejected"])
                    queries_used.extend(extra["queries"])
                    skipped.extend(extra["skipped"])
                    if extra["slots"] and not extra["inserts"] and _stock.failures() and not args.dry_run:
                        stock_failed = True
        else:
            import stock as _stock  # noqa: E402 - local helper
            from _robust import mask_secrets  # noqa: E402 - local helper
            _stock.reset_failures()
            try:
                picks = analyze_picks(root, plan, transcript, duration, count, topic=topic,
                                      dry_run=args.dry_run)
            except Exception as exc:  # noqa: BLE001 - stock outage must not stop the edit
                log(f"WARN b-roll search failed: {mask_secrets(str(exc))[:160]}; "
                    "continuing with no b-roll (graphics and the rest still run)")
                picks = {"inserts": [], "unresolved": [], "rejected": [], "queries": [],
                         "slots": [], "skipped": [], "requested": count}
                stock_failed = True
            inserts, unresolved, rejected = picks["inserts"], picks["unresolved"], picks["rejected"]
            queries_used, slots, skipped = picks["queries"], picks["slots"], picks["skipped"]
            if slots and not inserts and _stock.failures() and not args.dry_run:
                stock_failed = True
            if stock_failed:
                log("WARN stock search failed (network, key or rate limit): no b-roll this run; "
                    "graphics and the rest of the edit continue")
            elif slots and not inserts:
                log("WARN no b-roll asset could be resolved; the shot is unchanged")

        # b-roll never sits under a full/behind motion card: use the same pure
        # fit the storyboard and sfx stages apply so the times always agree
        if inserts:
            try:
                from _scenes import fit_broll_to_cards  # noqa: E402 - local helper
                inserts = fit_broll_to_cards(transcript, duration, inserts,
                                             profile=(plan.get("profile") or {}).get("numbers") or {},
                                             plan=plan, broll_requested=count)
            except Exception as exc:  # noqa: BLE001 - keep the render path alive
                log(f"WARN b-roll fit skipped: {str(exc)[:120]}")
        share = sum(float(i["dur"]) for i in inserts) / duration if duration else 0.0
        used_ids = {str(i.get("source") or i.get("path") or i.get("title") or "") for i in inserts}
        # One line per pick: the sentence it sits on, the clip title, why it passed.
        picks = [{"at": round(float(i["start"]), 2), "sentence": i.get("text"),
                  "title": i.get("title"), "provider": i.get("provider"),
                  "matched": i.get("matched"), "fit": i.get("fit"),
                  "why": (i.get("relevance") or {}).get("reason")} for i in inserts]
        for pick in picks:
            log(f"pick {pick['at']:.2f}s '{pick['title']}' <- '{pick['sentence']}' ({pick['why']})")

        # One hero insert per video, and only the biggest one: the circular layout
        # is the exception, never the rule.
        hero_used = 0
        if hero_wanted and inserts:
            hero = max(inserts, key=lambda i: (float(i["dur"]), float(i.get("score") or 0)))
            size = int(height * 0.80) // 2 * 2
            mask = circle_mask(work / "hero-mask.png", size)
            soft = mask_softness(mask)
            hero["layout"] = "hero-circle"
            hero["hero"] = {"size": size, "mask": str(mask), "mask_input": None,
                            "mask_softness": soft, "ease_s": 0.4, "travel": "centre -> left",
                            "motion_source": "camera output: slow per-shot move continues inside the circle"}
            hero_used = 1
            log(f"hero insert at {hero['start']:.2f}s: circle {size}px, "
                f"soft edge {soft['edge_pixels']} px")

        # Where a b-roll inset suits it, play it BEHIND the keyed presenter
        # (same idea as text-behind words): the presenter stays in front.
        behind_used = 0
        mask_path = None
        chroma_art = (state.get("artifacts") or {}).get("chroma")
        if chroma_art:
            cand_mask = Path(chroma_art).with_name("presenter-mask.mp4")
            if cand_mask.is_file():
                mask_path = cand_mask
        if inserts and mask_path is not None:
            pool = [i for i in inserts if i.get("layout") != "hero-circle"]
            if pool:
                ins = max(pool, key=lambda i: (float(i.get("score") or 0), float(i.get("dur") or 0)))
                ins["layout"] = "behind-presenter"
                ins["behind"] = {"mask": str(mask_path), "mask_input": None, "mask_source": "chroma presenter mask",
                                 "why": "b-roll plays behind the presenter; the presenter stays in front"}
                behind_used = 1
                log(f"behind-presenter b-roll at {float(ins['start']):.2f}s: presenter stays in front")

        cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path)]
        if inserts:
            for n, ins in enumerate(inserts, 1):
                if ins.get("kind") == "video":
                    cmd += ["-t", f"{float(ins['dur']) + 0.5:.2f}", "-an", "-i", ins["path"]]
                else:
                    cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{float(ins['dur']):.2f}",
                            "-i", ins["path"]]
            mask_at = 1 + len(inserts)
            for ins in inserts:
                if ins.get("layout") == "behind-presenter":
                    cmd += ["-i", ins["behind"]["mask"]]
                    ins["behind"]["mask_input"] = mask_at
                    mask_at += 1
                elif ins.get("layout") == "hero-circle":
                    cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{float(ins['dur']):.2f}",
                            "-i", ins["hero"]["mask"]]
                    ins["hero"]["mask_input"] = mask_at
                    mask_at += 1
            graph, label = build_graph(inserts, width, height, fps)
            cmd += ["-filter_complex", graph, "-map", f"[{label}]", "-map", "0:a?"]
        else:
            cmd += ["-map", "0:v:0", "-map", "0:a?"]
        cmd += [*encoder_args(dev["encoder"], 18), "-c:a", "copy", "-t", f"{duration:.3f}",
                "-movflags", "+faststart", str(out_path)]
        run_cmd(cmd, dry_run=args.dry_run, timeout=7200)

        for ins in inserts:
            ins["url_status"] = 200 if args.dry_run else url_ok(ins.get("source"))
            bmask = None
            if ins.get("layout") == "behind-presenter" and (ins.get("behind") or {}).get("mask"):
                bmask = Path(ins["behind"]["mask"])
            ins["coverage"] = ({} if args.dry_run else
                               frame_coverage(out_path, float(ins["start"]), float(ins["dur"]),
                                              width, height, mask_path=bmask))
        frame_reports = []
        for ins in inserts:
            fc, cov = ins.get("frame_check") or {}, ins.get("coverage") or {}
            frame_reports.append({"status": "insert", "title": ins.get("title"),
                                  "at": round(float(ins.get("start") or 0), 2),
                                  "content_fraction": cov.get("content_fraction", fc.get("content_fraction")),
                                  "edge_flatness": cov.get("edge_flatness", fc.get("edge_flatness")),
                                  "frame_change": cov.get("changed"),
                                  "frame_change_signal": cov.get("changed_signal"),
                                  "signal_region": cov.get("signal_region"),
                                  "presenter_share": cov.get("presenter_share"),
                                  "frame_change_clip": fc.get("frame_change")})
        for r in rejected:
            if r.get("content_fraction") is not None or r.get("frame_check"):
                frame_reports.append({"status": "rejected", "title": r.get("title"), "at": r.get("at"),
                                      "content_fraction": r.get("content_fraction"),
                                      "edge_flatness": r.get("edge_flatness"),
                                      "frame_change": r.get("frame_change"),
                                      "reason": r.get("reason")})
        items = credit_items(inserts)
        stock = {} if args.dry_run else unsplash_check()
        manifest = work / "broll.json"
        credits_json = work / "credits.json"
        credits_txt = work / "credits.txt"
        if not args.dry_run:
            write_json(manifest, {
                "count": len(inserts), "requested": count, "duration": round(duration, 3),
                "run_queries": list(dict.fromkeys(queries_used)),
                "fit_threshold": MIN_FIT_SCORE,
                "rejected_candidates": rejected, "frame_reports": frame_reports,
                "width": width, "height": height, "frame": rect,
                "hero_count": hero_used,
                "behind_count": behind_used,
                "layouts": sorted({str(i.get("layout") or "") for i in inserts}),
                "share": round(share, 4),
                "inserts": inserts, "skipped": skipped, "unresolved": unresolved,
                "picks": picks, "used_ids": sorted(used_ids),
                "queries": list(dict.fromkeys(queries_used)),
                "run_queries": list(dict.fromkeys(queries_used)),
                "rejected": rejected, "rejected_count": len(rejected),
                "stock_failed": stock_failed,
                "sources": available_sources()})
            write_json(credits_json, {"video": str(out_path), "items": items, "stock_check": stock,
                                      "note": "credit_required=false means the licence asks for no credit"})
            credits_txt.write_text(credits_text(items, str(out_path), stock),
                                   encoding="utf-8", newline="\n")
            state = ensure_edit(root)
            record_stage(root, state, "broll", out_path, count=len(inserts),
                         manifest=str(manifest), credits=str(credits_json),
                         credits_txt=str(credits_txt))

        missing_credit = [i for i in items if not i.get("source_url") or not i.get("license")]
        dead = [i for i in items if i.get("url_status") not in (200, 206, None)
                and int(i.get("url_status") or 0) not in BLOCKED]
        run.add_check("broll", "pass" if inserts else "warn", len(inserts), f"{count} requested")
        if stock_failed:
            run.add_check("stock_search", "warn", "failed: no b-roll, continuing",
                          "stock sources reachable (b-roll is optional)")
        run.add_check("broll_share", "pass" if share <= MAX_SHARE else "fail",
                      round(share * 100, 1), f"<= {MAX_SHARE * 100:.0f}% of the video")
        fills = [i for i in inserts if (i.get("coverage") or {}).get("content_fraction") is not None]
        full = bool(inserts) and all(float(i["coverage"]["content_fraction"]) >= CONTENT_MIN
                                     and i["rect"]["w"] == width and i["rect"]["h"] == height for i in fills)
        if not inserts:
            # nothing was placed (storyboard said no, or the sources did not match):
            # there is no frame to measure, and the broll gate above already warns
            run.add_check("broll_full_frame", "warn",
                          "skipped: stock search failed, no b-roll" if stock_failed
                          else "skipped: no insert placed",
                          "every insert covers >= 90% of the frame, no bars")
        else:
            run.add_check("broll_full_frame", "pass" if (fills and full) else "fail",
                          [{"content_fraction": i["coverage"].get("content_fraction"),
                            "edge_flatness": i["coverage"].get("edge_flatness"),
                            "frame_changed": i["coverage"].get("changed")} for i in fills],
                          "every insert covers >= 90% of the frame with real content, no bars")
            changed_vals = [float(i["coverage"].get("changed_signal", i["coverage"].get("changed")))
                            for i in fills
                            if i["coverage"].get("changed_signal", i["coverage"].get("changed")) is not None]
            run.add_check("broll_frame_change",
                          "pass" if changed_vals and min(changed_vals) >= 0.90 else "warn",
                          [{"signal": i["coverage"].get("changed_signal", i["coverage"].get("changed")),
                            "whole_frame": i["coverage"].get("changed"),
                            "region": i["coverage"].get("signal_region", "whole_frame")}
                           for i in fills],
                          "signal only: share of pixels changed from the presenter frame; "
                          "for a behind-presenter insert measured outside the presenter mask")
        run.add_check("broll_hero_layout", "pass" if hero_used <= 1 else "fail", hero_used,
                      "0 or 1 hero insert per video")
        layouts = sorted({str(i.get("layout") or "full-frame") for i in inserts})
        bad_layout = [x for x in layouts if x in ("inset", "split", "half", "panel", "split-screen")]
        run.add_check("broll_no_split", "pass" if not bad_layout else "fail",
                      {"layouts": layouts, "forbidden": bad_layout},
                      "b-roll is full-frame or behind the presenter, never a half split screen")
        behinds = [i for i in inserts if i.get("layout") == "behind-presenter"]
        run.add_check("broll_behind_presenter", "pass" if behind_used <= 1 else "fail",
                      {"count": behind_used, "inserts": len(behinds),
                       "mask_inputs": [bool((i.get("behind") or {}).get("mask_input")) for i in behinds],
                       "skipped": None if mask_path is not None else "no presenter mask"},
                      "at most one b-roll insert plays behind the presenter, using the chroma mask")
        run.add_check("broll_credits", "pass" if not missing_credit else "fail",
                      len(items), "every item has a title, author, licence and URL")
        run.add_check("broll_credit_url", "pass" if not dead else "fail",
                      len(items), "every credit URL answers")
        weak = [i for i in inserts if float(i.get("score") or 0) < MIN_FIT_SCORE
                or not any(m in OBJECT_ACTION_CONCEPTS for m in i.get("matched", []))]
        run.add_check("broll_fit", "pass" if inserts and not weak else "warn",
                      f"{len(inserts) - len(weak)}/{len(inserts)}" if inserts else 0,
                      f"score >= {MIN_FIT_SCORE:.1f} plus an object/action match; no place-only pick")
        vague = [p for p in picks if not p["why"]]
        run.add_check("broll_relevance", "pass" if len(vague) == 0 else "fail", len(picks),
                      "every pick names the sentence idea, no generic or foreign clip")
        ids = [str(i.get("source") or i.get("path") or i.get("title") or "") for i in inserts]
        run.add_check("broll_unique", "pass" if len(ids) == len(set(ids)) else "fail",
                      {"inserts": len(ids), "unique": len(set(ids))},
                      "no clip used twice in one video")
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
