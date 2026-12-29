#!/usr/bin/env python3
"""Sound design: a local SFX library, automatic placement, and mixing.

    python scripts/sfx.py make whoosh --json                 # one effect
    python scripts/sfx.py design captioned.mp4 --json        # plan the whole bed
    python scripts/sfx.py suggest --at 2.4 --type whoosh --json
    python scripts/sfx.py place video.mp4 --at 2.4 --type impact --json

Every effect is synthesised with FFmpeg's own sources (aevalsrc / anoisesrc):
no samples to license, no API key, no network. `earshot` is optional and only
used when it is installed; the synth path always works alone.

Placement is measured, not random: cut joins, long pauses, the loudest word of
each sentence and frame-difference spikes. Every placement carries its reason.
"""
from __future__ import annotations

import argparse
import importlib.util
import math
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, filter_script_flag  # noqa: E402
from _contract import InvalidInput, MissingCapability, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, project_root, read_json,  # noqa: E402
                    record_stage, run_cmd, work_dir, write_json)

KINDS = ("whoosh", "riser", "impact", "click", "pop", "swoosh",
         "tick", "zoom", "swish", "chime", "thud")
LIBRARY_VERSION = 16    # bump when a recipe or the Kenney conversion changes: cached wavs rebuild
# every effect needs some body: a very short click adds too little mean energy
# under a loud voice to pass the 0.3 dB delivery-lift gate
MIN_BODY_S = 0.22
# converted Kenney wav peak (dBFS) by kind; the noisy sweeps sit lower so their
# peak stays under the voice at the gain floor; pops sit higher so a short pop
# adds at least 0.3 dB of mean energy under the voice
SFX_PEAK_DB = {"whoosh": -9.0, "swoosh": -9.0, "swish": -9.0, "zoom": -8.0,
               "pop": -4.0, "click": -4.0, "tick": -4.0, "thud": -4.0,
               "chime": -5.0, "riser": -9.0, "impact": -4.0}
# what each visual event earns: the sound matches the job of the moment
TRANSITION_SFX = {"slide": "swoosh", "slide-right": "swoosh", "slide-up": "swoosh",
                  "slide-down": "swoosh", "whip-left": "whoosh", "whip-right": "whoosh",
                  "zoom": "zoom", "dissolve": "swish", "light-leak": "chime"}
CARD_SFX = {"icon": "pop", "diagram": "tick", "source-card": "click",
            "stat-card": "pop", "phrase": "swish", "end-card": "chime",
            "lower-third": "tick", "stat-callout": "pop"}
# when the same sound would repeat back to back, the next best sound with the
# same purpose takes its place
SOUND_FAMILY = {
    "whoosh": ["whoosh", "swoosh", "swish"],
    "swoosh": ["swoosh", "swish", "whoosh"],
    "swish": ["swish", "swoosh", "whoosh"],
    "zoom": ["zoom", "whoosh", "riser"],
    "pop": ["pop", "tick", "thud"],
    "tick": ["tick", "click", "pop"],
    "click": ["click", "tick", "pop"],
    "thud": ["thud", "pop", "tick"],
    "chime": ["chime", "pop", "tick"],
    "riser": ["riser", "zoom", "whoosh"],
    "impact": ["impact", "thud"],
}
MIN_LIFT_DB = 0.30            # a delivered effect must add at least this much mean energy
# type -> (seconds, lavfi source). Envelopes use afade, never volume expressions:
# the expression form evaluates t before the first frame and logs NaN.
LIBRARY = {
    # air moving past: pink-noise body with a punchy attack. The compressor and
    # limiter cut the crest factor from ~16 dB to ~13 dB, so the whoosh keeps its
    # mean level once its peak is trimmed under the voice; a raw noise slap was
    # all peak and almost no body, so it added no audible energy under a loud line.
    "whoosh": (0.50, "anoisesrc=color=pink:duration=0.50:amplitude=1.0,"
                     "highpass=f=220,lowpass=f=7200,"
                     "afade=t=in:st=0:d=0.02:curve=tri,afade=t=out:st=0.44:d=0.06:curve=tri,"
                     "alimiter=limit=0.18:level=false"),
    # build-up: sine that climbs 180 -> 820 Hz while the level swells
    "riser": (1.00, "aevalsrc=exprs='0.42*sin(2*PI*(180+640*t)*t)':d=1.0:s=48000,"
                    "afade=t=in:st=0:d=0.85:curve=exp,afade=t=out:st=0.95:d=0.05"),
    # body thump plus a bright transient: a hard, audible key-word hit
    # (a slower body decay keeps RMS up at the same peak, so the hit reads in mean level)
    "impact": (0.75, "aevalsrc=exprs='0.95*sin(2*PI*54*t)*exp(-4.5*t)"
                     "+0.42*sin(2*PI*118*t)*exp(-16*t)"
                     "+0.38*sin(2*PI*2400*t)*exp(-70*t)':d=0.75:s=48000,"
                     "afade=t=out:st=0.58:d=0.17,aecho=0.7:0.45:16:0.16,"
                     "acompressor=threshold=0.25:ratio=6:attack=2:release=100:makeup=2.0,"
                     "alimiter=limit=0.70:level=false"),
    # a bright marker under a word, with enough decay tail for real mean lift
    "click": (0.24, "aevalsrc=exprs='0.65*sin(2*PI*2300*t)*exp(-13*t)':d=0.24:s=48000,"
                    "afade=t=out:st=0.20:d=0.04,alimiter=limit=0.65:level=false"),
    # mouth pop: brighter falling pluck with a fuller body (crest ~7 dB) so its
    # mean level is audible once its peak is trimmed under the voice
    "pop": (0.28, "aevalsrc=exprs='0.60*sin(2*PI*(760-2200*t)*t)*exp(-4.5*t)':d=0.28:s=48000,"
                   "afade=t=out:st=0.24:d=0.04,alimiter=limit=0.65:level=false"),
    # brighter, shorter air for picture transitions / cards
    "swoosh": (0.36, "anoisesrc=color=white:duration=0.36:amplitude=0.98,"
                     "highpass=f=900,lowpass=f=10000,"
                     "afade=t=in:st=0:d=0.05:curve=tri,afade=t=out:st=0:d=0.36:curve=tri,"
                     "aecho=0.7:0.35:10:0.13,volume=2.0"),
    # short bright tick for diagram / lower-third cards, with a real tail
    "tick": (0.24, "aevalsrc=exprs='0.62*sin(2*PI*1750*t)*exp(-11*t)':d=0.24:s=48000,"
                   "afade=t=out:st=0.20:d=0.04,alimiter=limit=0.65:level=false"),
    # rising sweep for zoom transitions
    "zoom": (0.42, "aevalsrc=exprs='0.55*sin(2*PI*(160+1500*t)*t)*exp(-3.2*t)"
                   "+0.25*sin(2*PI*(300+900*t)*t)':d=0.42:s=48000,"
                   "afade=t=in:st=0:d=0.03,afade=t=out:st=0.30:d=0.12,alimiter=limit=0.55:level=false"),
    # soft airy swish for dissolves and b-roll exits
    "swish": (0.34, "anoisesrc=color=pink:duration=0.34:amplitude=1.0,"
                    "highpass=f=600,lowpass=f=6500,"
                    "afade=t=in:st=0:d=0.09:curve=tri,afade=t=out:st=0.08:d=0.26:curve=tri,"
                    "volume=2.4,alimiter=limit=0.20:level=false"),
    # soft two-tone bell for closing cards / light leaks: short with a full body
    # so its mean energy is audible under a loud voice
    "chime": (0.38, "aevalsrc=exprs='0.42*sin(2*PI*1320*t)*exp(-2.3*t)"
                    "+0.32*sin(2*PI*880*t)*exp(-1.9*t)':d=0.38:s=48000,"
                    "afade=t=in:st=0:d=0.01,afade=t=out:st=0.28:d=0.10,"
                    "acompressor=threshold=0.25:ratio=4:attack=2:release=80:makeup=1.4,"
                    "alimiter=limit=0.60:level=false"),
    # low soft thud, the quieter twin of an impact
    "thud": (0.24, "aevalsrc=exprs='0.60*sin(2*PI*95*t)*exp(-9*t)"
                   "+0.22*sin(2*PI*190*t)*exp(-16*t)':d=0.24:s=48000,"
                   "afade=t=out:st=0.14:d=0.10,alimiter=limit=0.55:level=false"),
}

# --- placement policy -------------------------------------------------------
MIN_GAP = 0.6            # two effects never sit closer than this
MIN_PER_SECONDS = 10.0   # density gate: at least one effect every 10 s
MAX_PER_SECONDS = 3.0    # ...and never more than one every 3 s
EMPHASIS_EVERY = 12.0    # one word accent per 12 s: more reads as a tic
CUT_PAUSE = 0.75         # a whoosh only on a cut that also ends a phrase
GAP_ON_VOICE_DB = -3.0   # extra cut when the effect lands on a spoken word
# The old mix sat effects at -14 / -20 dB and the user could not hear them. The new
# mix starts +8 dB up and is trimmed to about 1 dB under the voice RMS.
BASE_GAIN_DB = -6.0
LOW_GAIN_DB = -11.0
BASELINE_DB = -14.0          # what the previous mix used, per level
LOW_BASELINE_DB = -20.0
MIN_RAISE_DB = 3.0           # the gate: at least 3 dB louder than the old mix
# Effect peak vs the DELIVERED voice RMS at that moment. The reference is the
# louder of the 2 s speaker level and the local effect-window level, so an accent
# under a loud syllable is trimmed against that syllable, not a quiet average;
# in a pause the 2 s floor keeps it at speaker level. The top of the band is 0 dB:
# the effect never rises above the voice RMS. The trim aims for -0.5 dB.
AUDIBLE_DB = (-5.0, 0.0)
AUDIBLE_TARGET_DB = -0.2
PAUSE_MIN = 1.2          # a pause this long earns a riser
OVERLAP_PAD = 0.15       # voice overlap tolerance for the gain rule


def earshot_available() -> bool:
    return importlib.util.find_spec("earshot") is not None or shutil.which("earshot") is not None


# --------------------------------------------------------------------------
# library
# --------------------------------------------------------------------------
def synth(path: Path, kind: str, sr: int = 48000) -> Path:
    """Render one effect from FFmpeg sources. Deterministic: same bytes every time."""
    if kind not in LIBRARY:
        raise InvalidInput(f"unknown sfx type '{kind}'", fix=f"choose one of {list(KINDS)}")
    _duration, src = LIBRARY[kind]
    path.parent.mkdir(parents=True, exist_ok=True)
    run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-f", "lavfi", "-i", src,
             "-ar", str(sr), "-ac", "1", "-c:a", "pcm_s16le", str(path)], timeout=120, check=True)
    return path


def ensure_library(work: Path, dry_run: bool = False, root: Path | None = None) -> dict:
    """Every type on disk once; cached across runs, rebuilt when the recipe changes.

    A CC0 Kenney pack is the first source (when `root` is given): the pack is
    fetched once into the project's asset folder, the matching file is trimmed
    and limiter-shaped into the wav. Offline or pack missing: the synth recipe
    builds the wav instead. Every wav records where it came from in library.json.
    """
    out = {}
    stamp = work / "library.json"
    old_data = read_json(stamp, {}) if stamp.is_file() else {}
    old = int((old_data or {}).get("version") or 0)
    rebuild = old != LIBRARY_VERSION
    picks: dict = {}
    if root is not None and not dry_run:
        try:
            from kenney import ensure_for, select_sfx  # noqa: E402 - optional local pack
            ensure_for(Path(root), "sfx")
            for kind in KINDS:
                picks[kind] = select_sfx(Path(root), kind)
        except Exception as exc:  # noqa: BLE001 - an asset source never stops sfx
            log(f"WARN sfx: Kenney pack skipped: {str(exc)[:140]}")
    prev_sources = (old_data or {}).get("sources") or {}
    sources: dict = {}
    changed = False
    for kind in KINDS:
        p = work / f"{kind}.wav"
        if (rebuild or not p.is_file()) and not dry_run:
            changed = True
            made = False
            pick = picks.get(kind)
            if pick:
                try:
                    from kenney import build_wav  # noqa: E402 - local helper
                    cap = 0.40 if kind == "impact" else min(0.8, float(LIBRARY[kind][0]))
                    if build_wav(pick, p, max_s=cap, peak_db=SFX_PEAK_DB.get(kind)):
                        import wave as _wave
                        with _wave.open(str(p), "rb") as _wf:
                            dur_s = _wf.getnframes() / float(_wf.getframerate() or 1)
                        if dur_s >= MIN_BODY_S:
                            made = True
                            sources[kind] = {"source": pick["source"], "pack": pick["pack"],
                                             "file": pick["file"], "license": pick["license"],
                                             "page": pick.get("page"), "synth": False}
                            log(f"sfx: {kind} from Kenney {pick['pack']}/{pick['file']} (CC0)")
                        else:
                            log(f"sfx: Kenney {kind} is {dur_s:.2f}s (under {MIN_BODY_S}s body), "
                                f"synth recipe used")
                except Exception as exc:  # noqa: BLE001 - fall back to the synth
                    log(f"WARN sfx: Kenney {kind} failed ({str(exc)[:100]}), synth used")
            if not made:
                synth(p, kind)
                sources[kind] = {"source": "synth", "synth": True}
        if kind not in sources:
            sources[kind] = prev_sources.get(kind) or {"source": "synth", "synth": True}
        out[kind] = p
    if changed:
        write_json(stamp, {"version": LIBRARY_VERSION, "kinds": list(KINDS), "sources": sources})
    return out


def library_sources(work: Path) -> dict:
    """Where each effect wav came from (Kenney file or synth), for the reports."""
    return (read_json(work / "library.json", {}) or {}).get("sources") or {}


# --------------------------------------------------------------------------
# measurement
# --------------------------------------------------------------------------
def _raw(cmd: list, timeout: int = 600) -> bytes:
    from _guard import heavy
    with heavy("ffmpeg"):
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
    return proc.stdout or b""


def word_levels(video: Path, words: list, work: Path, sr: int = 16000) -> list:
    """RMS of the voice under every word (one decode, no per-word ffmpeg calls)."""
    if not words:
        return []
    try:
        import numpy as np
    except ImportError:
        return []
    wav = work / "voice.wav"
    if not wav.is_file():
        run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(video),
                 "-vn", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", str(wav)],
                timeout=1800, check=True)
    data = np.fromfile(str(wav), dtype="<i2").astype("float32") / 32768.0
    out = []
    for w in words:
        a = max(0, int(float(w.get("s", w.get("start", 0))) * sr))
        b = min(len(data), int(float(w.get("e", w.get("end", 0))) * sr))
        out.append(float(np.sqrt(np.mean(data[a:b] ** 2))) if b > a else 0.0)
    return out


def motion_peaks(video: Path, fps: int = 10, limit: int = 6, width: int = 96, height: int = 54) -> list:
    """Frame-difference spikes: big gesture or a body shift. Cheap, one decode."""
    try:
        import numpy as np
    except ImportError:
        return []
    raw = _raw([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(video),
                "-vf", f"fps={fps},scale={width}:{height},format=gray",
                "-f", "rawvideo", "-"])
    if len(raw) < width * height * 3:
        return []
    arr = np.frombuffer(raw, dtype="uint8")
    frames = arr[: len(arr) // (width * height) * width * height].reshape(-1, height, width)
    frames = frames.astype("float32")
    diff = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
    if not len(diff):
        return []
    thr = float(diff.mean() + 2.0 * diff.std())
    peaks, last = [], -99.0
    for i in np.argsort(diff)[::-1]:
        t = float(i + 1) / fps
        if diff[i] < thr or t - last < 2.0:
            continue
        peaks.append({"t": round(t, 2), "score": round(float(diff[i]), 2)})
        last = t
        if len(peaks) >= limit:
            break
    return sorted(peaks, key=lambda p: p["t"])


def sentence_groups(words: list, segments: list | None = None) -> list:
    """Split the word list into sentences.

    Punctuation wins when the recogniser wrote it. ASR word lists often have no
    punctuation at all; then the transcript's own segments define the sentences,
    so every sentence still earns its emphasis instead of the whole video being
    one long group.
    """
    marks = ("।", ".", "?", "!", "॥")
    has_punct = any(str(w.get("w", "")).strip().endswith(marks) for w in words)
    if segments and not has_punct:
        groups, seen = [], set()
        for seg in segments:
            a = float(seg.get("s", seg.get("start", 0)) or 0)
            b = float(seg.get("e", seg.get("end", a + 1)) or a + 1)
            grp = [w for w in words
                   if a - 0.05 <= float(w.get("s", w.get("start", 0)) or 0) < b + 0.05
                   and id(w) not in seen]
            if grp:
                groups.append(grp)
                seen.update(id(w) for w in grp)
        rest = [w for w in words if id(w) not in seen]
        if rest:
            groups.append(rest)
        if groups:
            return groups
    groups, cur = [], []
    for w in words:
        cur.append(w)
        if str(w.get("w", "")).strip().endswith(marks):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def beat_time(t: float) -> float:
    """Place an effect at the first millisecond that is not before its beat."""
    return math.ceil(round(float(t) * 1000.0, 6) - 1e-9) / 1000.0


def beat_ms(t: float) -> int:
    """The adelay value in ms: round up so an onset is never early."""
    return int(round(beat_time(t) * 1000.0))


def on_voice(t: float, words: list) -> dict | None:
    for w in words:
        if float(w.get("s", w.get("start", 0))) - OVERLAP_PAD <= t <= float(w.get("e", w.get("end", 0))) + OVERLAP_PAD:
            return w
    return None


def assign_sounds(items: list) -> list:
    """Give each placement the best sound for its job, never twice in a row."""
    prev = None
    for c in sorted(items, key=lambda x: float(x.get("time") or 0.0)):
        base = str(c.get("type") or "whoosh")
        pool = SOUND_FAMILY.get(base, [base])
        pick = next((k for k in pool if k != prev), base)
        c["type"] = pick
        c["sound"] = pick
        prev = pick
    return items


def variety(placements: list) -> dict:
    """Variety gate numbers: distinct sounds, top share, back-to-back repeats."""
    rows = sorted(placements or [], key=lambda p: float(p.get("time") or 0.0))
    counts: dict = {}
    for p in rows:
        name = str(p.get("sound") or p.get("type") or "?")
        counts[name] = counts.get(name, 0) + 1
    n = len(rows)
    names = [str(p.get("sound") or p.get("type") or "?") for p in rows]
    consecutive = [i for i in range(1, n) if names[i] == names[i - 1]]
    top = max(counts.values()) if counts else 0
    share = round(top / n, 3) if n else 0.0
    need = min(3, n)
    ok = n > 0 and len(counts) >= need and share <= 0.40 and not consecutive
    return {"count": n, "distinct": len(counts), "counts": counts,
            "max_share": share, "max_share_limit": 0.40,
            "consecutive_repeats": len(consecutive),
            "consecutive_at": [round(float(rows[i].get("time") or 0.0), 2) for i in consecutive],
            "sequence": names, "ok": ok}


def place_plan(duration: float, words: list, cuts: list, motion: list,
               levels: list | None = None, segments: list | None = None,
               cards: list | None = None, inserts: list | None = None) -> list:
    """Decide every placement. Pure: same input, same output, so it can be reviewed."""
    cands = []
    for cut in cuts or []:
        t = float(cut.get("out_time", cut.get("time", 0)) or 0)
        if not (0.4 < t < duration - 0.3):
            continue
        # transitions.build_graph writes out_time as the midpoint of a used
        # transition and as the join time of a hard cut: both are the beat.
        if cut.get("used"):
            tr_type = str(cut.get("type") or "")
            sfx_name = TRANSITION_SFX.get(tr_type, "whoosh")
            cands.append({"time": beat_time(t), "beat_time": t, "beat": "transition_midpoint",
                          "type": sfx_name, "prio": 100,
                          "reason": f"{sfx_name} matches the {tr_type or 'cut'} transition at cut {cut.get('index')}"})
        elif float(cut.get("pause") or 0) >= CUT_PAUSE:
            # a whoosh on every breath trim is the classic amateur tell: only
            # cuts that also end a phrase get one
            cands.append({"time": beat_time(t), "beat_time": t, "beat": "cut",
                          "type": "whoosh", "prio": 90,
                          "reason": f"hard cut {cut.get('index')} after a "
                                    f"{float(cut.get('pause') or 0):.1f}s pause"})
    for a, b in zip(words, words[1:]):
        gap = float(b.get("s", 0)) - float(a.get("e", 0))
        if gap >= PAUSE_MIN:
            at = max(float(a.get("e", 0)) + 0.10, float(b.get("s", 0)) - 1.0)
            if 0.4 < at < duration - 0.3:
                cands.append({"time": beat_time(at), "beat_time": at, "beat": "pause",
                              "type": "riser", "prio": 70,
                              "reason": f"long pause of {gap:.1f}s before the next line"})
    groups = sentence_groups(words, segments)
    level_of = {id(w): float(lv) for w, lv in zip(words, levels or [])}
    key_at = None
    if levels and len(levels) == len(words) and words:
        # one hard hit on the key word of the strongest line
        key_group = max(groups, key=lambda g: sum(level_of.get(id(w), 0.0) for w in g) / max(len(g), 1))
        # keep the hit clear of every cut and card so the mix never drops it
        blocks = [float(c.get("out_time", c.get("time", 0)) or 0) for c in (cuts or [])]
        blocks += [float(c.get("start") or 0) for c in (cards or [])]
        ranked_key = sorted(key_group, key=lambda w: level_of.get(id(w), 0.0), reverse=True)
        key_word = None
        for w in ranked_key:
            t = float(w.get("s", w.get("start", 0)) or 0)
            if 0.4 < t < duration - 0.3 and all(abs(t - b) >= MIN_GAP for b in blocks):
                key_word = w
                break
        key_at = float(key_word.get("s", key_word.get("start", 0)) or 0) if key_word else None
        if key_word is not None:
            cands.append({"time": beat_time(key_at), "beat_time": key_at, "beat": "word",
                          "type": "impact", "prio": 80,
                          "reason": f"impact on key word '{key_word.get('w')}' of the strongest line"})
        else:
            key_at = None
        for group in groups:
            # the emphasis pop keeps its own moment: never the same slot as the impact
            eligible = []
            for w in group:
                t = float(w.get("s", w.get("start", 0)) or 0)
                if 0.4 < t < duration - 0.3 and (key_at is None or abs(t - key_at) >= MIN_GAP):
                    eligible.append(w)
            if not eligible:
                continue
            loud = max(eligible, key=lambda w: level_of.get(id(w), 0.0))
            at = float(loud.get("s", loud.get("start", 0)) or 0)
            cands.append({"time": beat_time(at), "beat_time": at, "beat": "word",
                          "type": "pop", "prio": 60,
                          "reason": f"emphasis: '{loud.get('w')}' is the loudest word in its sentence"})
    # a pop or tick lands as each motion card appears; the card type picks it
    for card in cards or []:
        at = float(card.get("start") or 0)
        if 0.4 < at < duration - 0.3:
            ctype = str(card.get("type") or "motion")
            sfx_name = CARD_SFX.get(ctype, "pop")
            cands.append({"time": beat_time(at), "beat_time": at, "beat": "card_entrance",
                          "type": sfx_name, "prio": 85,
                          "reason": f"{sfx_name} on the {ctype} card entrance"})
    # b-roll inset: a whoosh as it enters, a soft swish as it leaves
    for i, ins in enumerate(inserts or [], 1):
        a = float(ins.get("start", ins.get("in", ins.get("at", 0))) or 0)
        b = float(ins.get("end", ins.get("out", 0)) or 0)
        if 0.4 < a < duration - 0.3:
            cands.append({"time": beat_time(a), "beat_time": a, "beat": "broll_in",
                          "type": "whoosh", "prio": 78,
                          "reason": f"whoosh as b-roll inset {i} enters at {a:.2f}s"})
        if b > 0 and 0.4 < b - 0.05 < duration - 0.3:
            ex = beat_time(b - 0.05)
            cands.append({"time": ex, "beat_time": b - 0.05, "beat": "broll_out",
                          "type": "swoosh", "prio": 58,
                          "reason": f"soft swoosh as b-roll inset {i} leaves at {b:.2f}s"})
    # A frame-difference peak is a visual cue only when it sits on a cut. An
    # unanchored motion whoosh has no beat to hit and is dropped.
    cut_times = [float(c.get("out_time", c.get("time", 0)) or 0) for c in (cuts or [])]
    for peak in motion or []:
        t = float(peak["t"])
        near = min(cut_times, key=lambda ct: abs(ct - t)) if cut_times else None
        if near is not None and abs(near - t) <= 0.30 and 0.4 < near < duration - 0.3:
            cands.append({"time": beat_time(near), "beat_time": near, "beat": "cut",
                          "type": "whoosh", "prio": 50,
                          "reason": f"motion cue {peak['score']} snapped to cut at {near:.2f}s"})

    # keep the strongest candidate inside MIN_GAP, then hold the density band
    cands.sort(key=lambda c: (-c["prio"], c["time"]))
    kept, times, last_emphasis_pop = [], [], -99.0
    for c in cands:
        if any(abs(c["time"] - t) < MIN_GAP for t in times):
            continue
        # spacing applies to spoken emphasis only; a card pop must never be dropped
        if c["type"] == "pop" and c.get("prio", 0) <= 60:
            if (c["time"] - last_emphasis_pop) < EMPHASIS_EVERY:
                continue
            last_emphasis_pop = c["time"]
        kept.append(c)
        times.append(c["time"])
    # Fill sparse intervals on an even, quiet cadence. When possible, place the
    # accent on a word so the existing voice duck is applied by the mix.
    need = int(-(-(duration / MIN_PER_SECONDS) // 1)) if duration else 0
    if len(kept) < need:
        for index in range(need):
            target = min(duration - 0.4, (index + 0.5) * duration / need)
            if any(abs(target - t) < MIN_GAP for t in times):
                continue
            candidates = [c for c in cands if c not in kept
                          and abs(c["time"] - target) < MIN_PER_SECONDS / 2
                          and all(abs(c["time"] - t) >= MIN_GAP for t in times)]
            if candidates:
                c = min(candidates, key=lambda item: abs(item["time"] - target))
            else:
                word = min(words, key=lambda item: abs(float(item.get("s", 0)) - target)) if words else None
                at = float(word.get("s", target)) if word else target
                if not (0.4 < at < duration - 0.3) or any(abs(at - t) < MIN_GAP for t in times):
                    at = target
                c = {"time": beat_time(at), "beat_time": at, "beat": "cadence",
                     "type": "click", "prio": 10,
                     "reason": "quiet cadence accent to maintain the one-per-10-second sound bed"}
            kept.append(c)
            times.append(c["time"])
    cap = max(1, int(duration / MAX_PER_SECONDS))
    if len(kept) > cap:
        # over the ceiling: drop the weakest, never the cuts (they carry the picture)
        kept.sort(key=lambda c: (-c["prio"], c["time"]))
        kept = kept[:cap]
    kept.sort(key=lambda c: c["time"])
    assign_sounds(kept)

    out = []
    for c in kept:
        w = on_voice(c["time"], words)
        quiet = c.get("prio", 0) <= 10
        base = LOW_GAIN_DB if quiet else BASE_GAIN_DB
        gain = base + (GAP_ON_VOICE_DB if w else 0.0)
        # the old mix also ducked an on-voice effect by GAP_ON_VOICE_DB, so the
        # baseline for a like-for-like comparison carries the same offset
        baseline = (LOW_BASELINE_DB if quiet else BASELINE_DB) + (GAP_ON_VOICE_DB if w else 0.0)
        reason = c["reason"]
        if w:
            reason += f"; ducked to {gain:.0f} dB under the word '{w.get('w')}'"
        bt = c.get("beat_time", c["time"])
        out.append({"time": round(c["time"], 3), "beat_time": round(float(bt), 6),
                    "beat": c.get("beat", "cut"),
                    "offset_ms": round((float(c["time"]) - float(bt)) * 1000.0, 1),
                    "type": c["type"], "sound": c.get("sound", c["type"]),
                    "gain_db": round(gain, 1),
                    "baseline_db": baseline, "raise_db": round(gain - baseline, 1),
                    "overlaps_voice": bool(w), "reason": reason, "why": reason})
    return out


def important_line(words: list, levels: list | None, segments: list | None = None) -> float | None:
    """Start of the sentence the speaker says loudest: the most important line."""
    groups = sentence_groups(words, segments)
    if not groups:
        return None
    level_of = {id(w): float(lv) for w, lv in zip(words, levels or [])}
    best, best_score = None, -1.0
    for group in groups:
        scores = [level_of.get(id(w)) for w in group if id(w) in level_of]
        score = (sum(scores) / len(scores)) if scores else len(group) / 10.0
        if score > best_score:
            best, best_score = group, score
    if not best:
        return None
    return round(float(best[0].get("s", best[0].get("start", 0)) or 0), 3)


def rms_at(wav: Path, t: float, window: float = 0.4, align: str = "center",
           sr: int = 16000) -> float | None:
    """Voice RMS right where an effect lands, in dBFS.

    align='center' looks around t; align='onset' starts at t, the moment the
    effect begins, because a synced effect has no audio before its beat.
    Reads the PCM frames through the wave module: np.fromfile on a .wav also
    reads the 44-byte RIFF header as audio, which made the first window look
    up to 1.7 dB louder than it is.
    """
    try:
        import wave
        import numpy as np
    except ImportError:
        return None
    if not Path(wav).is_file():
        return None
    try:
        with wave.open(str(wav), "rb") as wf:
            rate = wf.getframerate()
            channels = wf.getnchannels()
            frames = wf.getnframes()
            if wf.getsampwidth() != 2:
                return None
            start = float(t) if align == "onset" else float(t) - window / 2.0
            a = max(0, int(start * rate))
            b = min(frames, int((start + window) * rate))
            if b <= a:
                return None
            wf.setpos(a)
            raw = wf.readframes(b - a)
        data = np.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
        # RMS over every channel sample, the same measure ffmpeg astats uses for
        # the delivered mix; averaging L/R first under-read a stereo voice.
    except (OSError, wave.Error):
        return None
    rms = float(np.sqrt(np.mean(data ** 2))) if len(data) else 0.0
    return round(20 * float(np.log10(max(rms, 1e-6))), 2)


def measure_lufs(path: Path) -> float | None:
    """Integrated loudness of a file: the offset between the raw and the delivery."""
    import re as _re
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-i", str(path),
                           "-af", "ebur128=peak=true", "-f", "null", "-"],
                          capture_output=True, text=True, timeout=1800)
    tail = (proc.stderr or "").rsplit("Summary", 1)[-1]
    hit = _re.search(r"I:\s*(-?[\d.]+)\s*LUFS", tail)
    return float(hit.group(1)) if hit else None


def peak_db(wav: Path) -> float | None:
    """Peak of one effect file, measured once."""
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-i", str(wav),
                           "-af", "volumedetect", "-f", "null", "-"],
                          capture_output=True, text=True, timeout=300)
    import re as _re
    hit = _re.search(r"max_volume:\s*(-?[\d.]+) dB", proc.stderr or "")
    return float(hit.group(1)) if hit else None


def voice_reference(voice_wav: Path, source_lufs: float | None, target_lufs: float) -> float | None:
    """The voice level as DELIVERED, from the raw RMS plus the loudnorm offset.

    sfx.py runs before audio.py, so the raw file is quieter than the delivery by
    exactly the difference between its own loudness and the target.
    """
    raw = rms_at(voice_wav, 0.0)
    probe = rms_at(voice_wav, 0.0, window=1.0)
    if source_lufs is None or probe is None:
        return None
    return round(probe + (float(target_lufs) - float(source_lufs)), 2)


def quieter_slot(p: dict, lib: dict, voice_wav: Path, ref, offset, floor_gain: float):
    """A nearby moment where the voice is low enough for this effect at its floor gain.

    The floor keeps the effect at least MIN_RAISE_DB louder than the old mix, so a
    loud word may not simply push the gain down: the effect moves a little instead.
    """
    wav = lib.get(p["type"])
    peak = peak_db(Path(wav)) if wav else None
    if peak is None:
        return None
    for step in (0.3, 0.6, 0.9, 1.2, 1.6, 2.0):
        for sign in (-1, 1):
            t = round(float(p["time"]) + sign * step, 3)
            if t < 0.2:
                continue
            raw = rms_at(voice_wav, t, window=2.0)
            if raw is None:
                continue
            voice = raw + float(offset) if offset is not None else (ref if ref is not None else raw)
            for extra in (0.0, 1.0, 2.0, 3.0, 4.0):
                gain = round(min(12.0, float(floor_gain) + extra), 1)
                if round(peak + gain, 2) <= round(float(voice), 2):
                    return t, gain
    return None


def delivered_voice_wav(path: Path, plan: dict, work: Path, target: float) -> Path | None:
    """Render the voice through the same chain audio.py will use for delivery.

    The raw RMS plus a loudness offset is not the delivered level: denoise deepens
    pauses and two-pass loudnorm changes the local level. Measuring the real chain
    keeps the SFX trim aligned with the delivered mix.
    """
    try:
        from audio import build_chain, pad_chain, parse_loudnorm, stream_ends  # noqa: E402
        tp = float((plan.get("output") or {}).get("true_peak", -1.0)) - 2.0
        hp = int((plan.get("audio") or {}).get("highpass", 80))
        base = build_chain(denoise=True, dehum=True, deess=True, highpass=hp,
                           loudness=target, true_peak=tp)
        rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info",
                           "-i", str(path), "-map", "0:a:0",
                           "-af", base + ":print_format=json", "-f", "null", "-"], timeout=3600)
        if rc != 0:
            return None
        measured = parse_loudnorm(out or "")
        chain2 = build_chain(denoise=True, dehum=True, deess=True, highpass=hp,
                             loudness=target, true_peak=tp, measured=measured or None)
        ends = stream_ends(path)
        if float(ends.get("video") or 0.0) > 0:
            chain2 = pad_chain(chain2, float(ends["video"]))
        wav = work / "voice-delivered.wav"
        run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                 "-vn", "-af", chain2, "-ar", "48000", "-c:a", "pcm_s16le", str(wav)],
                timeout=3600, check=True)
        return wav if wav.is_file() and wav.stat().st_size > 1000 else None
    except Exception as exc:  # noqa: BLE001 - keep the design path working
        log(f"WARN sfx: delivered voice reference failed: {exc}")
        return None


def audibility(placements: list, lib: dict, voice_wav: Path,
               voice_ref: float | None = None, offset: float | None = None) -> list:
    """For each effect: its peak against the voice at the same moment.

    The rule the user asked for: louder than the old mix, but still under the voice.
    The voice level is read over a 2 s window so a gap between words still refers
    to the speaker's level, and it is shifted by the loudnorm offset to the level
    the viewer will hear.
    """
    cache: dict = {}
    out = []
    for p in placements:
        wav = lib.get(p["type"])
        if not wav or not Path(wav).is_file():
            continue
        if p["type"] not in cache:
            cache[p["type"]] = peak_db(Path(wav))
            try:
                import wave
                with wave.open(str(wav), "rb") as wf:
                    cache[("dur", p["type"])] = wf.getnframes() / float(wf.getframerate() or 48000)
            except Exception:  # noqa: BLE001 - fall back to the recipe duration
                cache[("dur", p["type"])] = float((LIBRARY.get(p["type"]) or (0.5, ""))[0] or 0.5)
        peak = cache[p["type"]]
        t = float(p["time"])
        raw = rms_at(voice_wav, t, window=2.0)
        # the real wav length, not the synth recipe: a converted Kenney blip is
        # shorter, and audio.py measures delivery over max(0.25, min(0.5, length))
        eff_dur = float(cache[("dur", p["type"])])
        local_span = round(max(0.25, min(0.5, eff_dur)), 2)
        local = rms_at(voice_wav, t, window=local_span, align="onset")
        if peak is None or raw is None:
            continue
        if offset is not None:
            voice = round(raw + float(offset), 2)
            local_db = round(local + float(offset), 2) if local is not None else None
        elif voice_ref is not None:
            voice = round(voice_ref, 2)
            local_db = local
        else:
            voice = raw
            local_db = local
        if local_db is not None:
            voice = max(voice, local_db)
        sfx_peak = round(peak + float(p["gain_db"]), 2)
        out.append({"time": p["time"], "type": p["type"], "gain_db": p["gain_db"],
                    "raise_db": p.get("raise_db"), "sfx_peak_db": sfx_peak,
                    "voice_rms_db": voice, "delta_db": round(sfx_peak - voice, 2),
                    "under_voice": sfx_peak <= voice,
                    "audible": AUDIBLE_DB[0] <= sfx_peak - voice <= AUDIBLE_DB[1]})
    return out


def density(placements: list, duration: float) -> dict:
    n = len(placements)
    per_min = round(n / (duration / 60.0), 2) if duration else 0.0
    need = (duration / MIN_PER_SECONDS) if duration else 0
    return {"count": n, "per_minute": per_min,
            "seconds_per_sfx": round(duration / n, 2) if n else None,
            "min_required": int(-(-need // 1)) if duration else 0,
            "ok": n >= need}


def plan_table(placements: list) -> str:
    lines = ["| # | time | beat | offset | type | level | reason |",
             "|---|---|---|---|---|---|---|"]
    for i, p in enumerate(placements, 1):
        beat = p.get("beat", "cut")
        off = p.get("offset_ms")
        off_txt = f"{off:+.1f} ms" if isinstance(off, (int, float)) else "-"
        lines.append(f"| {i} | {p['time']:.3f} s | {beat} | {off_txt} | {p['type']} | "
                     f"{p['gain_db']:.1f} dB | {p['reason']} |")
    return "\n".join(lines)


def suggest(at: float, kind: str) -> dict:
    return {"at": round(at, 3), "type": kind, "gain_db": -18.0, "fade_ms": 20,
            "reason": {"whoosh": "covers a cut", "swoosh": "sits under a transition",
                       "click": "accent on a word", "pop": "emphasis on a word",
                       "impact": "lands a hard cut", "riser": "builds into the hook"}[kind]}


# --------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Design, make and place sound effects")
    add_common(parser)
    parser.add_argument("command", choices=["suggest", "make", "design", "place"])
    parser.add_argument("target", nargs="?", default=None, help="type for make / video for design+place")
    parser.add_argument("--at", default=None, help="seconds, comma-separated")
    parser.add_argument("--type", default=None, choices=KINDS)
    parser.add_argument("--gain", type=float, default=-18.0)
    parser.add_argument("--synth", action="store_true", help="force the FFmpeg synth (no earshot)")
    parser.add_argument("--no-sfx", action="store_true", help="skip the sound effects for this run")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("sfx", args) as run:
        run.device = "cpu"  # the synth is CPU by design
        work = work_dir(root, "sfx")

        if args.command == "suggest":
            kind = args.type or "whoosh"
            times = [float(x) for x in (args.at or "0").split(",") if x.strip()]
            items = [suggest(t, kind) for t in times]
            out_path = work / "suggestions.json"
            if not args.dry_run:
                write_json(out_path, {"sfx": items})
            run.ok(output=str(out_path), artifacts=[str(out_path)],
                   next_cmd="python scripts/sfx.py design <video> --json")
            if not args.json:
                for it in items:
                    print(f"{it['at']}s {it['type']} {it['gain_db']}dB — {it['reason']}")
            return 0

        if args.command == "make":
            kind = args.type or (args.target if args.target in KINDS else "whoosh")
            out = Path(args.out) if args.out else work / f"{kind}.wav"
            if earshot_available() and not args.synth:
                rc, txt = run_cmd([sys.executable, "-m", "earshot", "make", kind, "-o", str(out)],
                                  dry_run=args.dry_run, timeout=600)
                if rc != 0:
                    log("earshot failed; falling back to the FFmpeg synth")
                    synth(out, kind)
            else:
                synth(out, kind)
            run.ok(output=str(out), artifacts=[str(out)],
                   next_cmd=f"python scripts/sfx.py design <video> --json")
            if not args.json:
                print(f"{kind} -> {out}")
            return 0

        if not args.target:
            raise InvalidInput("design/place needs a video",
                               fix="python scripts/sfx.py design captioned.mp4 --json")
        path = expand_inputs([args.target])[0]
        art = state.get("artifacts") or {}
        # the transitions stage writes transitions.json beside its render
        info = {}
        if art.get("transitions"):
            base = Path(art["transitions"])
            for cand in (base.with_name("transitions.json"), base.with_suffix(".json")):
                if cand.is_file():
                    info = read_json(cand, {})
                    break
        words_path = art.get("asr")
        transcript = read_json(words_path, {}) if words_path and Path(words_path).is_file() else {}
        words = transcript.get("words", [])
        segments = transcript.get("segments") or []
        if not words:
            w2 = work_dir(root, f"p-{path.stem}") / "words.json"
            if w2.is_file():
                transcript = read_json(w2, {}) or {}
                words = transcript.get("words", [])
                segments = transcript.get("segments") or []
        if not words:
            raise InvalidInput("no transcript for the sfx planner",
                               fix=f'python scripts/asr.py "{path}" --lang hi --json')
        duration = float(info.get("duration_out") or words[-1].get("e", 0) or 0)

        if args.command == "design":
            levels = [] if args.dry_run else word_levels(path, words, work)
            peaks = [] if args.dry_run else motion_peaks(path)
            plan = read_json((state.get("artifacts") or {}).get("plan"), {}) or {}
            if args.no_sfx or (plan.get("audio") or {}).get("sfx_enabled") is False:
                skip_path = work / "sfx-plan.json"
                if not args.dry_run:
                    write_json(skip_path, {"schema": 1, "skipped": True,
                                           "reason": "sfx off (user/profile choice)",
                                           "placements": [], "audibility": [], "silence": []})
                    record_stage(root, state, "sfx", skip_path, skipped=True, count=0)
                run.add_check("sfx_variety", "pass", "skipped", "sfx off (user/profile choice)")
                run.ok(output=str(skip_path), artifacts=[str(skip_path)],
                       next_cmd=f'python scripts/audio.py "{path}" --no-sfx --json')
                return 0
            # the cards the graphics stage will show: a pop lands on each one
            cards = []
            try:
                from _motioncards import build_cards
                kinds = list((plan.get("graphics") or {}).get("cards") or [])
                cards = build_cards(transcript, duration, kinds=kinds or None)
            except Exception as exc:  # noqa: BLE001 - cards are an optional accent
                log(f"WARN sfx: card plan not built: {exc}")
            inserts = []
            try:
                bstage = (state.get("stages") or {}).get("broll") or {}
                bman = bstage.get("manifest")
                if not bman and (state.get("artifacts") or {}).get("broll"):
                    cand = Path((state.get("artifacts") or {})["broll"]).with_name("broll.json")
                    bman = str(cand) if cand.is_file() else None
                if bman and Path(bman).is_file():
                    inserts = read_json(Path(bman), {}).get("inserts") or []
                if not inserts:
                    # sfx runs before broll: use the same pure insert-slot planner
                    import broll as _broll  # noqa: E402 - local helper
                    bcount = int((plan.get("broll") or {}).get("count") or 0)
                    if bcount > 0:
                        slots, _skipped = _broll.plan_inserts(
                            transcript.get("segments") or [], plan, duration, bcount)
                        inserts = [{"start": s.get("start"), "end": s.get("end")}
                                   for s in slots if s.get("start") is not None]
            except Exception as exc:  # noqa: BLE001 - inserts are an optional accent
                log(f"WARN sfx: b-roll inserts unreadable: {str(exc)[:120]}")
            placements = place_plan(duration, words, info.get("cuts") or [], peaks, levels,
                                    segments=segments, cards=cards, inserts=inserts)
            # the mix reads these wavs; a plan without them is a silent plan
            lib = {} if args.dry_run else ensure_library(work, root=root)
            src_map = {} if args.dry_run else library_sources(work)

            # profile: a beat of silence before the most important line, then a low hit
            silence = []
            hold = float((plan.get("audio") or {}).get("silence_before_line") or 0.0)
            if hold > 0:
                at = important_line(words, levels, segments)
                if at and at - hold > 0.5:
                    silence = [{"start": round(at - hold, 3), "end": round(at, 3), "before": at,
                                "why": "the profile holds a beat of silence before the key line"}]
                    if not any(abs(float(p["time"]) - at) < MIN_GAP for p in placements):
                        placements.append({"time": beat_time(at), "beat_time": round(at, 6),
                                           "beat": "key_line", "offset_ms": round((beat_time(at) - at) * 1000, 1),
                                           "type": "impact", "gain_db": BASE_GAIN_DB,
                                           "baseline_db": BASELINE_DB,
                                           "raise_db": round(BASE_GAIN_DB - BASELINE_DB, 1),
                                           "overlaps_voice": True,
                                           "reason": "low impact as the key line starts, after the silence"})
                        placements.sort(key=lambda p: p["time"])
            stat = density(placements, duration)
            missing = sorted({p["type"] for p in placements} - set(lib))
            raw_voice = work / "voice.wav"
            target = float((plan.get("output") or {}).get("loudness", -14.0))
            src_lufs = None if args.dry_run else measure_lufs(path)
            delivered = None if args.dry_run else delivered_voice_wav(path, plan, work, target)
            if delivered is not None:
                voice_wav = delivered
                ref = rms_at(voice_wav, 0.0, window=1.0)
                offset = 0.0
            else:
                voice_wav = raw_voice
                ref = None if args.dry_run else voice_reference(raw_voice, src_lufs, target)
                offset = None if (args.dry_run or src_lufs is None) else round(target - float(src_lufs), 2)
            aud = [] if args.dry_run else audibility(placements, lib, voice_wav, ref, offset)
            # trim each effect into the audible band: up if it is buried, down if it
            # reaches the voice. Three passes are enough; the band is 13.5 dB wide.
            for _ in range(4):
                # Pull anything above the voice or below the target up to the
                # target; accents already near the voice stay where they are.
                moves = [r for r in aud
                         if r["delta_db"] > AUDIBLE_DB[1]
                         or r["delta_db"] < AUDIBLE_TARGET_DB - 0.25]
                if not moves:
                    break
                for row in moves:
                    p = next((q for q in placements
                              if abs(float(q["time"]) - float(row["time"])) < 1e-6), None)
                    if p is None:
                        continue
                    floor = float(p.get("baseline_db") or BASELINE_DB) + MIN_RAISE_DB
                    want = AUDIBLE_TARGET_DB
                    gain = float(p["gain_db"]) + (want - float(row["delta_db"]))
                    if gain >= floor:
                        p["gain_db"] = round(max(-24.0, min(12.0, gain)), 1)
                    elif p.get("beat"):
                        # A synced effect never leaves its visual beat. Clamp to
                        # the old-mix floor instead of sliding early/late.
                        p["gain_db"] = round(max(-24.0, min(12.0, floor)), 1)
                        log(f"clamped {p['type']} at beat {p['time']:.3f}s to {p['gain_db']:.1f} dB "
                            f"(voice {row['voice_rms_db']:.1f} dB)")
                    else:
                        # legacy unsynced placement: slide to a quieter moment
                        moved = quieter_slot(p, lib, voice_wav, ref, offset, floor)
                        if moved:
                            p["time"], p["gain_db"] = moved
                            p["offset_ms"] = round((float(p["time"]) - float(p.get("beat_time", p["time"]))) * 1000.0, 1)
                            log(f"moved {p['type']} to {moved[0]:.2f}s: the voice was too loud at "
                                f"{row['time']:.2f}s for {MIN_RAISE_DB:.0f} dB above the old mix")
                        else:
                            p["gain_db"] = round(max(-24.0, min(12.0, max(gain, floor))), 1)
                aud = audibility(placements, lib, voice_wav, ref, offset)
            placements.sort(key=lambda p: p["time"])
            assign_sounds(placements)
            for p in placements:
                p["raise_db"] = round(float(p["gain_db"]) - float(p.get("baseline_db") or BASELINE_DB), 1)
                if "beat_time" in p:
                    p["offset_ms"] = round((float(p["time"]) - float(p["beat_time"])) * 1000.0, 1)
                p.setdefault("sound", p["type"])
                p.setdefault("why", p.get("reason"))
                p["library"] = src_map.get(p["type"])
            var = variety(placements)
            out_path = work / "sfx-plan.json"
            if not args.dry_run:
                write_json(out_path, {"schema": 1, "duration": round(duration, 3),
                                      "min_gap": MIN_GAP, "density": stat,
                                      "variety": var,
                                      "baseline": {"base": BASELINE_DB, "loud": BASE_GAIN_DB},
                                      "motion_peaks": peaks, "placements": placements,
                                      "audibility": aud, "voice_ref_db": ref,
                                      "source_lufs": src_lufs, "target_lufs": target,
                                      "silence": silence, "library": library_sources(work)})
                state = ensure_edit(root)
                record_stage(root, state, "sfx", out_path, count=stat["count"])
                (work / "sfx.md").write_text(
                    f"# Sound design — {stat['count']} effects over {duration:.1f}s "
                    f"({stat['per_minute']}/min)\n\n" + plan_table(placements) + "\n",
                    encoding="utf-8", newline="\n")
            run.add_check("sfx_variety", "pass" if var["ok"] else "fail",
                          {"distinct": var["distinct"], "max_share": var["max_share"],
                           "consecutive_repeats": var["consecutive_repeats"],
                           "counts": var["counts"], "sequence": var["sequence"]},
                          f">= {min(3, var['count'])} sounds, top share <= 40%, no two in a row identical")
            run.add_check("sfx_density", "pass" if stat["ok"] else "warn",
                          stat["count"], f">= {stat['min_required']} (1 per {MIN_PER_SECONDS:.0f}s)")
            run.add_check("sfx_library", "fail" if missing else "pass",
                          len(lib), "effect wavs on disk" if not missing
                          else f"missing: {', '.join(missing)}")
            run.add_check("sfx_on_voice", "pass",
                          sum(1 for p in placements if p["overlaps_voice"]), "ducked under the voice")
            for p in placements:
                p["raise_db"] = round(float(p["gain_db"]) - float(p.get("baseline_db") or BASELINE_DB), 1)
            raises = [float(p.get("raise_db") or 0.0) for p in placements]
            run.add_check("sfx_gain_raise", "pass" if raises and min(raises) >= MIN_RAISE_DB else "fail",
                          round(min(raises), 1) if raises else None,
                          f">= {MIN_RAISE_DB} dB above the old mix")
            deltas = [float(a["delta_db"]) for a in aud]
            under = all(float(a["sfx_peak_db"]) <= float(a["voice_rms_db"]) for a in aud)
            audible = bool(deltas) and all(AUDIBLE_DB[0] <= d <= AUDIBLE_DB[1] for d in deltas)
            run.add_check("sfx_audible", "pass" if audible and under else "fail",
                          {"delta_db": [round(d, 1) for d in deltas], "under_voice": under},
                          f"peak {AUDIBLE_DB[0]:.0f}..{AUDIBLE_DB[1]:.0f} dB against the voice, never above it")
            sync_rows = [{"i": i, "type": p["type"], "time": p["time"],
                          "beat": p.get("beat"), "beat_time": p.get("beat_time"),
                          "offset_ms": p.get("offset_ms")}
                         for i, p in enumerate(placements, 1)]
            sync_ok = bool(sync_rows) and all(
                r["offset_ms"] is not None and r["offset_ms"] >= 0.0 and r["offset_ms"] <= 50.0
                for r in sync_rows)
            run.add_check("sfx_sync", "pass" if sync_ok else "fail",
                          {"max_lead_ms": max([-float(r["offset_ms"]) for r in sync_rows
                                               if r["offset_ms"] is not None] or [0.0]),
                           "max_late_ms": max([float(r["offset_ms"]) for r in sync_rows
                                               if r["offset_ms"] is not None] or [0.0]),
                           "offsets": sync_rows},
                          "no effect before its beat, <= 50 ms late")
            if silence:
                run.add_check("silence_planned", "pass", len(silence), "silence before the key line")
            run.ok(output=str(out_path), artifacts=[str(out_path)],
                   next_cmd=f'python scripts/audio.py "{path}" --no-sfx --json')
            if not args.json:
                print(plan_table(placements))
                print(f"\n{stat['count']} effects, {stat['per_minute']}/min, "
                      f"1 every {stat['seconds_per_sfx']}s -> {out_path}")
            return 0

        # place: mix the plan (or --at) straight into a video copy
        keep = ensure_library(work, args.dry_run, root=root)
        if args.at:
            times = [float(x) for x in args.at.split(",") if x.strip()]
            kind = args.type or "impact"
            plan = [{"time": t, "type": kind, "gain_db": args.gain} for t in times]
        else:
            plan = read_json(work / "sfx-plan.json", {}).get("placements") or []
            if not plan:
                raise InvalidInput("no sfx plan to place",
                                   fix=f'python scripts/sfx.py design "{path}" --json')
        if not plan:
            raise InvalidInput("the plan is empty", fix="python scripts/sfx.py design <video>")
        out_path = Path(args.out) if args.out else work / f"{path.stem}-sfx.mp4"
        cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path)]
        for p in plan:
            cmd += ["-i", str(keep[p["type"]])]
        parts, labels = [], ["[0:a]"]
        for i, p in enumerate(plan, 1):
            delay = beat_ms(float(p["time"]))
            parts.append(f"[{i}:a]volume={p['gain_db']}dB,adelay={delay}|{delay}[s{i}]")
            labels.append(f"[s{i}]")
        parts.append("".join(labels) + f"amix=inputs={len(plan) + 1}:duration=first:"
                                       f"dropout_transition=0:normalize=0[a]")
        graph_path = work / "sfx-place.filter"
        if not args.dry_run:
            graph_path.write_text(";".join(parts), encoding="utf-8", newline="\n")
        cmd += [filter_script_flag(), str(graph_path), "-map", "0:v?", "-map", "[a]",
                *encoder_args(dev["encoder"], 20), "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", "-shortest", str(out_path)]
        run_cmd(cmd, dry_run=args.dry_run, timeout=3600, check=not args.dry_run)
        if not args.dry_run:
            write_json(work / "sfx.json", {"count": len(plan), "placements": plan})
            state = ensure_edit(root)
            record_stage(root, state, "sfx", out_path, count=len(plan))
        run.add_check("sfx_placed", "pass" if plan else "warn", len(plan), ">= 1")
        run.ok(output=str(out_path), artifacts=[str(out_path)],
               next_cmd=f'python scripts/check.py "{out_path}"')
        if not args.json:
            print(f"{len(plan)} effects placed -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
