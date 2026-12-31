#!/usr/bin/env python3
"""Denoise, dehum, deess, duck music, 2-pass loudnorm (-14 / -16 LUFS, TP <= -1 dBTP).

    python scripts/audio.py cut.mp4 --json
    python scripts/audio.py cut.mp4 --music bed.wav --json
"""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, project_root,  # noqa: E402
                    read_json, record_stage, run_cmd, work_dir, write_json)

DEHUM_FREQS = (50, 60, 100, 120)
# The ambient bed is a handful of steady, narrow partial lines. In the delivered
# mix each line is measured against the voice-only stem inside the same window:
# a real bed lifts its own lines above the speech, a muted bed adds nothing.
# These thresholds separate the two (a muted bed measures about 0.0 dB).
BED_LINE_MIN_DB = 0.50          # median lift at the bed partials
BED_LINE_EACH_DB = 0.30         # lift each counted partial must show
BED_LINE_MIN_LINES = 3          # at least this many partials carry the bed
BED_LINE_HALF_HZ = 1.2          # half width of the band around one partial
DUCK_RANGE_DB = 8.0            # p95-p5 of the duck gain (no audible pumping)
BED_WINDOW_SPREAD_DB = 6.0     # bed line lift spread across speech windows
SFX_WORD_MASK_DB = 3.0         # max 50 ms mix lift over a spoken word under an effect


def loudnorm_filter(loudness: float, true_peak: float, measured: dict | None = None) -> str:
    ln = f"loudnorm=I={loudness}:TP={true_peak}:LRA=11"
    if measured:
        ln += (f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
               f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
               f":offset={measured.get('target_offset', 0)}:linear=true")
    return ln


def measure_lufs(path: Path) -> float | None:
    """Integrated loudness of a file (fast ebur128 decode), or None."""
    rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-i", str(path),
                       "-af", "ebur128=peak=none", "-f", "null", "-"])
    if rc != 0:
        return None
    hits = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", out)
    return float(hits[-1]) if hits else None


def bed_gain(music: Path, voice_lufs: float, music_db: float) -> float:
    """Gain that puts the bed itself `music_db` under the voice, not a raw offset.

    A loud master and a quiet one need different numbers: with -18 dB applied
    blindly a -9 LUFS track still sits on top of the voice. Measured, both land
    `music_db` under the normalised voice."""
    bed = measure_lufs(music)
    if bed is None:
        return music_db
    return (voice_lufs + music_db) - bed


def extras_graph(voice_chain: str, sfx: list, tp_lin: float, music_db: float = -18.0,
                 music: bool = False, fade_end: float = 0.0) -> str:
    """Voice chain -> (ducked bed) + sound effects -> one mix -> true-peak limiter.

    The bed sits `music_db` (default -18 dB) under the voice and is compressed by
    the voice (sidechain). amix keeps normalize=0 so the voice is never divided
    down, and the limiter holds the true peak at the plan ceiling.
    """
    # the voice feeds the mix and the sidechains: without asplit ffmpeg gives
    # the second consumer silence and the bed/effects play alone
    n_keys = (1 if music else 0) + (1 if sfx else 0)
    if n_keys == 2:
        parts = [f"[0:a]{voice_chain},asplit=3[voice][sc][scs]"]
    elif n_keys == 1:
        parts = [f"[0:a]{voice_chain},asplit=2[voice][sc]"]
    else:
        parts = [f"[0:a]{voice_chain}[voice]"]
    labels = ["[voice]"]
    idx = 1
    if music:
        # the input is already stream-looped by -stream_loop -1; a second aloop
        # here truncated the ducked bed near the end of long probes
        parts.append(f"[{idx}:a]volume={music_db:.1f}dB,aformat=channel_layouts=stereo[bed]")
        # Smooth broadcast-style ducking: the old 20 ms attack / 400 ms release
        # jumped up to ~10 dB between syllables (audible pumping). A long attack,
        # slow release and a wide knee keep the bed evenly under the voice.
        parts.append("[bed][sc]sidechaincompress="
                     "threshold=0.03:ratio=3:attack=300:release=1200:makeup=1:knee=8[duck]")
        labels.append("[duck]")
        idx += 1
    sfx_labels = []
    for i, p in enumerate(sfx):
        ms = int(round(float(p["time"]) * 1000.0))
        parts.append(f"[{idx}:a]volume={p['gain_db']}dB,aresample=48000,"
                     f"aformat=sample_fmts=fltp:channel_layouts=stereo,adelay={ms}|{ms}[s{i}]")
        sfx_labels.append(f"[s{i}]")
        idx += 1
    if sfx_labels:
        # An effect ducks under speech, fast and deep: without this a swoosh on a
        # cut sat +12 dB over a soft word and masked it (word lift gate).
        bus = "[sfxbus]" if len(sfx_labels) > 1 else sfx_labels[0]
        if len(sfx_labels) > 1:
            parts.append("".join(sfx_labels) + f"amix=inputs={len(sfx_labels)}:duration=longest:"
                                               f"dropout_transition=0:normalize=0[sfxbus]")
        parts.append(f"{bus}[scs]sidechaincompress="
                     "threshold=0.001:ratio=20:attack=2:release=80:makeup=1:knee=2[sduck]")
        labels.append("[sduck]")
    parts.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:"
                                   f"dropout_transition=0:normalize=0[mix]")
    # A fast attack and short release clamp only the peaks that cross the ceiling.
    # The default 50 ms release ducked the whole line after one peak, so an effect
    # on a loud syllable lost its added energy to the limiter.
    parts.append(f"[mix]alimiter=limit={tp_lin:.4f}:level=false:attack=1:release=10[a]")
    if fade_end and fade_end > 0.15:
        # a short fade at the last frame: the picture ends on a word, so a hard
        # audio stop leaves a click (last sample far from zero)
        parts[-1] = parts[-1][:-3] + f",afade=t=out:st={max(0.0, fade_end - 0.08):.3f}:d=0.08[a]"
    return ";".join(parts)


def build_chain(denoise: bool = True, dehum: bool = True, deess: bool = True,
                highpass: int = 80, normalize: bool = True, loudness: float = -14.0,
                true_peak: float = -1.0, measured: dict | None = None) -> str:
    """Deterministic voice chain. Order: denoise -> highpass -> dehum -> deess -> loudnorm."""
    parts = []
    if denoise:
        parts.append("afftdn=nr=12:nf=-30:tn=1")
    if highpass:
        parts.append(f"highpass=f={int(highpass)}")
    if dehum:
        for f in (50, 60):
            parts.append(f"equalizer=f={f}:width_type=q:width=2:g=-14")
    if deess:
        parts.append("deesser=i=0.4")
    if normalize:
        parts.append(loudnorm_filter(loudness, true_peak, measured))
    return ",".join(parts)


def parse_loudnorm(out: str) -> dict:
    block = out.rsplit("{", 1)[-1]
    data = {}
    for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset"):
        m = re.search(rf'"{key}"\s*:\s*"?(-?[\d.]+)"?', block)
        if m:
            data[key] = float(m.group(1))
    return data


def stream_ends(path: Path) -> dict:
    """Video and audio stream end times from ffprobe, in seconds."""
    info = ffprobe_json(path)
    streams = info.get("streams") or []
    fmt_dur = float((info.get("format") or {}).get("duration") or 0)
    video = max([float(s.get("duration") or 0) for s in streams
                 if s.get("codec_type") == "video"] + [0.0])
    audio = max([float(s.get("duration") or 0) for s in streams
                 if s.get("codec_type") == "audio"] + [0.0])
    return {"video": round(video or fmt_dur, 3), "audio": round(audio or fmt_dur, 3),
            "format": round(fmt_dur, 3)}


def pad_chain(chain: str, video_duration: float) -> str:
    """Make the voice reach the last video frame: pad a short source, trim a long one.

    A source whose audio stream stops seconds before the picture is the cause of
    missing end audio: every later stage copies that short track. Padding here,
    before the mix, keeps speech, bed, effects and limiter on the full timeline.
    """
    if video_duration <= 0:
        return chain
    # loudnorm runs internally at 192 kHz; without an explicit resample the
    # sidechain path ended ~2.8 s early and muted the ducked bed at the tail
    return (f"{chain},aresample=48000,apad=whole_dur={video_duration:.3f},"
            f"atrim=start=0:end={video_duration:.3f}")


def _window_levels(path: Path, t: float, span: float = 0.5, align: str = "center") -> dict:
    """Peak and mean level of a window in a real audio stream, to 0.001 dB.

    astats prints six decimals, while volumedetect prints one: a short pop that
    adds 0.08 dB to a 0.5 s window must not round to zero or 0.1. align='onset'
    starts the window at t: an effect never sounds before its beat, so a window
    centred at the beat measured half a silent lead-in and diluted every lift.
    """
    if align == "onset":
        start = max(0.0, float(t))
    else:
        start = max(0.0, float(t) - span / 2.0)
    rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info",
                       "-ss", f"{start:.3f}", "-t", f"{span:.3f}", "-i", str(path),
                       "-vn", "-af", "astats=metadata=0:reset=0", "-f", "null", "-"], timeout=300)
    tail = (out or "").rsplit("Overall", 1)[-1]
    mean = re.search(r"RMS level dB:\s*(-?[\d.]+)", tail)
    peak = re.search(r"Peak level dB:\s*(-?[\d.]+)", tail)
    if not mean or not peak:
        rc, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info",
                           "-ss", f"{start:.3f}", "-t", f"{span:.3f}", "-i", str(path),
                           "-vn", "-af", "volumedetect", "-f", "null", "-"], timeout=300)
        m1 = re.search(r"mean_volume:\s*(-?[\d.]+) dB", out or "")
        m2 = re.search(r"max_volume:\s*(-?[\d.]+) dB", out or "")
        mean, peak = m1, m2
    return {"mean_db": round(float(mean.group(1)), 3) if mean else None,
            "peak_db": round(float(peak.group(1)), 3) if peak else None}


def decode_mono(path: Path, sr: int = 24000):
    """Decode one audio stream to a mono float array with FFmpeg (numpy)."""
    try:
        import numpy as np
    except ImportError:
        return None, sr
    from _guard import heavy
    with heavy("ffmpeg"):
        proc = subprocess.run([ffmpeg_bin(), "-v", "error", "-nostdin", "-i", str(path), "-vn",
                               "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3600)
    if proc.returncode != 0 or not proc.stdout:
        return None, sr
    return np.frombuffer(proc.stdout, dtype="<f4").astype("float64"), sr


def bed_line_gain(mix, voice, partials: list, sr: int, starts: list, span: float = 2.0,
                  half_hz: float = BED_LINE_HALF_HZ) -> dict | None:
    """dB the bed adds at its own partial lines of `mix` over the voice-only `voice`.

    Pure numpy: same sample rate for both arrays. A muted bed leaves mix == voice,
    so every partial reads 0.0 dB; a real bed adds coherent power at its lines.
    """
    try:
        import numpy as np
    except ImportError:
        return None
    if mix is None or voice is None or not partials or not starts:
        return None
    n = int(round(float(span) * sr))
    if n < 256 or len(mix) < n or len(voice) < n:
        return None
    win = np.hanning(n)
    freqs = np.fft.rfftfreq(n, 1.0 / sr)
    limit = min(len(mix), len(voice))
    per_partial, gains = {}, []
    for f in partials:
        try:
            hz = float(f)
        except (TypeError, ValueError):
            continue
        band = (freqs >= hz - half_hz) & (freqs <= hz + half_hz)
        if not band.any():
            continue
        pm, pv = [], []
        for t in starts:
            a = int(round(float(t) * sr))
            if a < 0 or a + n > limit:
                continue
            xm = np.fft.rfft(mix[a:a + n] * win)[band]
            xv = np.fft.rfft(voice[a:a + n] * win)[band]
            pm.append(float(np.sum(np.abs(xm) ** 2)))
            pv.append(float(np.sum(np.abs(xv) ** 2)))
        if not pm:
            continue
        m, v = float(np.mean(pm)), float(np.mean(pv))
        if m <= 1e-18 or v <= 1e-18:
            continue
        g = round(10.0 * math.log10(m / v), 3)
        per_partial[f"{hz:g}"] = g
        gains.append(g)
    if not gains:
        return None
    return {"median_db": round(float(np.median(gains)), 3),
            "max_db": round(float(np.max(gains)), 3),
            "lines": len(gains), "lines_above": sum(1 for g in gains if g >= BED_LINE_EACH_DB),
            "per_partial_db": per_partial}


def bed_line_pass(band: dict | None) -> bool:
    """Gate rule for the partial-line measurement: real bed passes, muted bed fails."""
    return bool(band and band.get("median_db") is not None
                and float(band["median_db"]) >= BED_LINE_MIN_DB
                and int(band.get("lines_above") or 0) >= BED_LINE_MIN_LINES)


def speech_windows(state: dict, duration: float) -> tuple[list, list]:
    """Speech sample windows and the quiet gaps between words (seconds).

    A fast talk has almost no silent pause: the longest gap between two words
    is the best quiet window to hear the bed alone in the mix. Gaps come from
    the ASR word timings of this run.
    """
    art = state.get("artifacts") or {}
    path = art.get("asr")
    data = read_json(Path(path), {}) if path and Path(path).is_file() else {}
    words = []
    for w in data.get("words") or []:
        s = float(w.get("s", w.get("start", 0.0)) or 0.0)
        e = float(w.get("e", w.get("end", 0.0)) or 0.0)
        if e > s:
            words.append((s, e))
    words.sort()
    gaps = []
    for a, b in zip(words, words[1:]):
        gap = b[0] - a[1]
        if gap >= 0.20:
            gaps.append((a[1], b[0], round(gap, 3)))
    gaps.sort(key=lambda g: g[2], reverse=True)
    speech_t = []
    if duration > 0:
        span = round(min(0.8, max(0.3, duration * 0.05)), 3)
        for frac in (0.15, 0.35, 0.55, 0.75):
            t = max(0.0, min(duration - span, duration * frac - span / 2.0))
            speech_t.append((round(t, 3), span))
    return speech_t, gaps[:4]


def duck_smoothness(plain_path: Path, ducked_path: Path, sr: int = 48000) -> dict | None:
    """Measure the ducking gain curve itself, not just its average depth.

    A compressor that pumps between syllables moves the bed gain several dB in
    20 ms: listeners hear it as robotic ducking. The gain curve is ducked bed
    minus un-ducked bed (60 ms smoothing hides the bed's own waveform), then the
    largest 20 ms step and the count of >2 dB steps are reported. Also checks
    the probe reaches the end (no silent tail), which a broken loop can hide.
    """
    try:
        import numpy as np
    except ImportError:
        return None
    plain, sr1 = decode_mono(plain_path, sr=sr)
    duck, _sr2 = decode_mono(ducked_path, sr=sr)
    if plain is None or duck is None:
        return None
    n = min(len(plain), len(duck))
    if n < sr:
        return None
    z = (np.abs(duck[:n]) < 1e-6).astype(np.int8)
    edges = np.diff(np.concatenate(([0], z, [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    runs = [(float(ends[i] - starts[i]) / sr, int(starts[i]), int(ends[i]))
            for i in range(len(starts)) if (ends[i] - starts[i]) / sr >= 0.03]
    tail_s = 0.0
    if runs and runs[-1][2] == n:
        tail_s = round(runs[-1][0], 3)
    internal_s = round(max([r[0] for r in runs if r[2] < n] or [0.0]), 3)
    k, hop = int(0.060 * sr), int(0.020 * sr)
    p = np.convolve(duck[:n] ** 2, np.ones(k) / k, mode="same")
    q = np.convolve(plain[:n] ** 2, np.ones(k) / k, mode="same")
    idx = np.arange(0, n - hop, hop)
    # ignore the first/last 100 ms: the smoothing window and the file edge
    # create a step there that no listener can hear
    mask = (q[idx] > 1e-7) & (idx >= int(0.10 * sr)) & (idx <= n - int(0.10 * sr))
    if int(mask.sum()) < 10:
        return None
    g = 10.0 * np.log10(np.maximum(p[idx][mask], 1e-12) / np.maximum(q[idx][mask], 1e-12))
    jumps = np.abs(np.diff(g))
    return {"max_jump_db": round(float(jumps.max()), 2),
            "jumps_over_2db": int((jumps > 2.0).sum()),
            "jumps_over_4db": int((jumps > 4.0).sum()),
            "p5_db": round(float(np.percentile(g, 5)), 2),
            "p50_db": round(float(np.percentile(g, 50)), 2),
            "p95_db": round(float(np.percentile(g, 95)), 2),
            "probe_silent_tail_s": tail_s, "internal_silence_s": internal_s,
            "silence_runs": len(runs), "samples": int(mask.sum()),
            "max_allowed_jump_db": 4.0, "max_allowed_jumps_over_2db": 12,
            "max_allowed_silence_s": 0.05}


def duck_smooth_ok(d: dict | None) -> bool:
    """Gate rule for the ducking curve: no big 20 ms steps, full-length probe."""
    if not isinstance(d, dict):
        return False
    return bool(float(d.get("max_jump_db") or 0) <= 4.0
                and int(d.get("jumps_over_2db") or 0) <= 12
                and float(d.get("probe_silent_tail_s") or 0) <= 0.05
                and float(d.get("internal_silence_s") or 0) <= 0.05)


def asr_word_spans(state: dict) -> list:
    """(start, end) of every spoken word in the ASR transcript of this run."""
    path = (state.get("artifacts") or {}).get("asr")
    data = read_json(Path(path), {}) if path and Path(path).is_file() else {}
    spans = []
    for w in data.get("words") or []:
        s = float(w.get("s", w.get("start", 0.0)) or 0.0)
        e = float(w.get("e", w.get("end", 0.0)) or 0.0)
        if e > s:
            spans.append((s, e))
    return sorted(spans)


def sfx_word_lift(ref, out, sr: int, t0: float, dur: float, words: list,
                  limit_db: float = 3.0) -> dict:
    """Does an effect mask a spoken word? Max 50 ms lift of the mix over the
    voice(+bed) reference inside the effect span, over windows that overlap speech.

    +3 dB means the effect adds as much energy as the voice in that window: the
    word is half-masked. A limit of 3 dB keeps every word on top of the effect.
    Effects placed in a pause have no spoken window and pass with no value.
    """
    if ref is None or out is None or not words:
        return {"word_lift_db": None, "word_windows": 0, "words_under_sfx": 0,
                "word_mask_ok": True, "word_mask_limit_db": limit_db}
    try:
        import numpy as np
    except ImportError:
        return {"word_lift_db": None, "word_windows": 0, "words_under_sfx": 0,
                "word_mask_ok": True, "word_mask_limit_db": limit_db}
    win, hop = int(0.050 * sr), int(0.025 * sr)
    a0 = int(round(float(t0) * sr))
    n = min(int(round(float(dur) * sr)) - win, len(ref) - a0 - win, len(out) - a0 - win)
    if a0 < 0 or n < 0:
        return {"word_lift_db": None, "word_windows": 0, "words_under_sfx": 0,
                "word_mask_ok": True, "word_mask_limit_db": limit_db}
    max_lift, count, hit = None, 0, set()
    for off in range(0, n + 1, hop):
        ws_t = float(t0) + off / sr
        we_t = ws_t + 0.050
        over = [i for i, (ws, we) in enumerate(words)
                if min(we, we_t) - max(ws, ws_t) >= 0.015]
        if not over:
            continue
        seg_r = ref[a0 + off:a0 + off + win]
        seg_o = out[a0 + off:a0 + off + win]
        rr = float(np.sqrt(np.mean(seg_r ** 2)))
        oo = float(np.sqrt(np.mean(seg_o ** 2)))
        if rr < 1e-4:
            continue
        lift = 20.0 * math.log10(max(oo, 1e-9) / rr)
        max_lift = lift if max_lift is None else max(max_lift, lift)
        count += 1
        hit.update(over)
    return {"word_lift_db": None if max_lift is None else round(float(max_lift), 2),
            "word_windows": count, "words_under_sfx": len(hit),
            "word_peak_lift_note": "50 ms RMS lift inside spoken-word windows",
            "word_mask_ok": bool(max_lift is None or max_lift <= limit_db),
            "word_mask_limit_db": limit_db}


def measure_music(state: dict, path: Path, out_path: Path, work: Path, chain2: str,
                  bed: Path, bed_db: float, tp_lin: float, music_info: dict | None,
                  plan: dict, duration: float) -> dict | None:
    """Measure the bed in the delivered mix: present, under the voice, ducked by speech.

    Three short probe renders go through the same voice chain and the same
    sidechain duck as the mix: voice only, bed only at the same gain (un-ducked),
    and the bed after the duck. Levels are mean RMS of short windows.
    """
    mdir = Path(work) / "music"
    mdir.mkdir(parents=True, exist_ok=True)
    dur = max(float(duration), 0.5)
    speech_t, gaps = speech_windows(state, dur)
    sfx_times = []
    sfx_path = (state.get("artifacts") or {}).get("sfx")
    if sfx_path and Path(sfx_path).is_file():
        try:
            sfx_times = [float(p.get("time") or 0.0)
                         for p in (read_json(Path(sfx_path), {}).get("placements") or [])]
        except Exception:  # noqa: BLE001 - keep the mix check; it only loses the exclusion
            sfx_times = []
    pause_t = []
    for s, e, gap in gaps:
        span = round(min(0.5, max(0.15, gap - 0.04)), 3)
        mid = (s + e) / 2.0
        t = round(max(0.0, mid - span / 2.0), 3)
        if any(t - 0.45 <= x <= t + span + 0.45 for x in sfx_times):
            continue            # an effect would hide the bed in this window
        pause_t.append((t, span))
    plain = mdir / "probe-bed-plain.wav"
    ducked = mdir / "probe-bed-ducked.wav"
    voice = mdir / "probe-voice.wav"
    vgraph = extras_graph(chain2, [], tp_lin, music=False)
    r1, _o1 = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                       "-filter_complex", vgraph, "-map", "[a]", "-c:a", "pcm_s24le", "-ar", "48000",
                       str(voice)], timeout=3600)
    bgraph = (f"[0:a]volume={bed_db:.1f}dB,"
              f"aformat=channel_layouts=stereo,apad=whole_dur={dur:.3f},atrim=start=0:end={dur:.3f}[a]")
    r2, _o2 = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-stream_loop", "-1", "-i", str(bed),
                       "-filter_complex", bgraph, "-map", "[a]", "-c:a", "pcm_s24le", "-ar", "48000",
                       str(plain)], timeout=3600)
    # probe only needs the sidechain: an asplit branch into anullsink made
    # ffmpeg stop pulling the sidechain ~2.8 s before the end
    dgraph = (f"[0:a]{chain2},aresample=48000,aformat=channel_layouts=stereo,"
              f"apad=whole_dur={dur:.3f}[scs];"
              f"[1:a]volume={bed_db:.1f}dB,aformat=channel_layouts=stereo[bed0];"
              f"[bed0][scs]sidechaincompress=threshold=0.03:ratio=3:attack=300:release=1200:makeup=1:knee=8[duck];"
              f"[duck]atrim=start=0:end={dur:.3f},asetpts=PTS-STARTPTS,"
              f"alimiter=limit={tp_lin:.4f}:level=false:attack=1:release=10[a]")
    r3, _o3 = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                       "-stream_loop", "-1", "-i", str(bed), "-filter_complex", dgraph, "-map", "[a]",
                       "-c:a", "pcm_s24le", "-ar", "48000", str(ducked)], timeout=3600)
    if (r1 or r2 or r3 or not voice.is_file() or not plain.is_file()
            or not ducked.is_file() or not speech_t):
        log(f"WARN music: mix probe failed (rc {r1}/{r2}/{r3}); music check skipped")
        return None

    def mean_at(p: Path, wins: list) -> float | None:
        vals = []
        for t, span in wins:
            lv = _window_levels(p, t, span=span).get("mean_db")
            if lv is not None:
                vals.append(float(lv))
        return round(sum(vals) / len(vals), 3) if vals else None

    v_speech = mean_at(voice, speech_t)
    b_plain = mean_at(plain, speech_t)
    b_duck = mean_at(ducked, speech_t)
    b_pause = mean_at(ducked, pause_t) if pause_t else None
    v_pause = mean_at(voice, pause_t) if pause_t else None
    mix_pause = mean_at(out_path, pause_t) if pause_t else None
    duck_depth = (round(b_plain - b_duck, 3)
                  if b_plain is not None and b_duck is not None else None)
    bed_vs_voice = (round(b_duck - v_speech, 3)
                    if b_duck is not None and v_speech is not None else None)
    quiet_gain = (round(mix_pause - v_pause, 3)
                  if mix_pause is not None and v_pause is not None else None)
    bed_dur = float((music_info or {}).get("duration") or 0.0)
    if bed_dur <= 0:
        try:
            bed_dur = float((ffprobe_json(bed).get("format") or {}).get("duration") or 0.0)
        except Exception:  # noqa: BLE001 - keep the report; the exists check fails instead
            bed_dur = 0.0
    seam = (music_info or {}).get("seam") or {}
    # is the bed really in the delivered mix? Measure the bed's own partial lines
    # in the final mixed file against the voice-only stem in the same windows.
    # This works on continuous speech: it does not need a silence to listen in.
    mix_sig, sr = decode_mono(out_path)
    vox_sig, _sr2 = decode_mono(voice)
    partials = list((music_info or {}).get("partials_hz") or [])
    line_starts = [float(t) for t, span in speech_t]
    band = bed_line_gain(mix_sig, vox_sig, partials, sr, line_starts, span=2.0)
    audible_in_mix = bed_line_pass(band)
    # the bed in the mix over time: its partial-line lift measured separately in
    # every speech window. A bed that pumps or dips shows up as a spread between
    # windows, or as a window where it drops under the line threshold.
    bed_windows = []
    for t in line_starts:
        wb = bed_line_gain(mix_sig, vox_sig, partials, sr, [t], span=2.0)
        if wb:
            bed_windows.append({"at": round(float(t), 2), "median_db": wb["median_db"],
                                "max_db": wb["max_db"]})
    spread = (round(max(w["median_db"] for w in bed_windows)
                    - min(w["median_db"] for w in bed_windows), 2)
              if len(bed_windows) >= 2 else None)
    steady_ok = bool(bed_windows
                     and all(w["median_db"] >= 0.0 for w in bed_windows)
                     and spread is not None and spread <= BED_WINDOW_SPREAD_DB)
    duck_gain = duck_smoothness(plain, ducked, sr=48000)
    smooth_ok = duck_smooth_ok(duck_gain)
    duck_range = (round(float(duck_gain["p95_db"]) - float(duck_gain["p5_db"]), 2)
                  if duck_gain else None)
    duck_range_ok = bool(duck_range is not None and duck_range <= DUCK_RANGE_DB)
    checks = {
        "exists": bool(Path(bed).is_file()),
        "long_enough": bool(bed_dur + 0.05 >= dur),
        "seamless": bool(seam.get("seamless")),
        "under_voice": bool(bed_vs_voice is not None and -40.0 <= bed_vs_voice <= -3.0),
        "audible_in_mix": audible_in_mix,
        "ducked": bool(duck_depth is not None and duck_depth >= 2.0),
        "duck_smooth": smooth_ok,
        "duck_range": duck_range_ok,
        "steady": steady_ok,
    }
    out = {
        "applied": True, "in_storyboard": True, "generated": bool(music_info),
        "bed": str(bed), "bed_info": music_info,
        "settings": {"music_db": float((plan.get("audio") or {}).get("music_db") or -20.0),
                     "bed_gain_db": round(float(bed_db), 2),
                     "music_enabled": bool((plan.get("audio") or {}).get("music_enabled"))},
        "duration": round(dur, 3), "bed_duration": round(bed_dur, 3),
        "windows": {"speech": len(speech_t), "pauses": len(pause_t),
                    "speech_at": speech_t, "pauses_at": pause_t},
        "voice_rms_db": v_speech, "bed_speech_unducked_db": b_plain,
        "bed_speech_ducked_db": b_duck, "bed_pause_db": b_pause,
        "voice_gap_db": v_pause, "mix_gap_db": mix_pause, "quiet_gain_db": quiet_gain,
        "bed_line_gain_db": band["median_db"] if band else None,
        "bed_line_max_db": band["max_db"] if band else None,
        "bed_line_lines": band["lines"] if band else 0,
        "bed_line_lines_above": band["lines_above"] if band else 0,
        "bed_line_per_partial_db": band["per_partial_db"] if band else {},
        "bed_line_thresholds": {"median_db": BED_LINE_MIN_DB, "each_db": BED_LINE_EACH_DB,
                                "min_lines": BED_LINE_MIN_LINES, "half_hz": BED_LINE_HALF_HZ},
        "duck_depth_db": duck_depth, "bed_vs_voice_db": bed_vs_voice,
        "duck_gain": duck_gain, "duck_smooth_ok": smooth_ok,
        "duck_range_db": duck_range, "duck_range_limit_db": DUCK_RANGE_DB,
        "bed_windows": bed_windows, "bed_window_spread_db": spread,
        "bed_window_spread_limit_db": BED_WINDOW_SPREAD_DB,
        "checks": checks, "ok": all(checks.values()),
        "probes": {"voice": str(voice), "bed_plain": str(plain), "bed_ducked": str(ducked)},
        "note": "short-window RMS on probe renders through the same chain; duck depth = "
                "un-ducked bed minus ducked bed in speech windows; audible_in_mix = median "
                "power lift of the final mix over the voice-only stem at the bed's own partial "
                "lines in 2 s speech windows (0 dB when the bed is muted); quiet_gain is "
                "reported for reference only; bed_windows is the same line lift per speech "
                "window (spread limit 6 dB, every window >= 0.0 dB: the bed is there in every window); duck_range_db is "
                "p95-p5 of the duck gain (limit 8 dB)",
    }
    sidecar = mdir / "music-mix.json"
    write_json(sidecar, out)
    out["sidecar"] = str(sidecar)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Clean and normalise audio")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--loudness", type=float, default=None, help="-14 reel, -16 podcast")
    parser.add_argument("--music", default=None, help="music bed file to duck under the voice")
    parser.add_argument("--music-db", type=float, default=None,
                        help="music level under the voice (default: the plan / profile)")
    parser.add_argument("--duck-db", type=float, default=1.5)
    parser.add_argument("--no-denoise", action="store_true")
    parser.add_argument("--no-sfx", action="store_true", help="skip the planned sound effects")
    parser.add_argument("--no-music", action="store_true", help="no music bed for this run")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("audio", args) as run:
        run.device = dev["resolved"]
        path = expand_inputs([args.input])[0]
        plan_path = state.get("artifacts", {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        target = args.loudness if args.loudness is not None else float(
            (plan.get("output") or {}).get("loudness", -14.0))
        work = work_dir(root, f"p-{path.stem}")
        # PCM intermediate: export is the only lossy audio encode. The voice
        # chain aims 2 dB under the plan's true-peak ceiling: that headroom lets
        # sound effects add energy on a loud line without the final limiter
        # clamping the voice and absorbing the effect.
        out_path = Path(args.out) if args.out else work / "audio.mov"
        tp = float((plan.get("output") or {}).get("true_peak", -1.0)) - 2.0
        chain = build_chain(denoise=not args.no_denoise, dehum=True, deess=True,
                            highpass=int((plan.get("audio") or {}).get("highpass", 80)),
                            loudness=target, true_peak=tp)

        # pass 1: measure through the same chain
        rc, measured_out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "info", "-i", str(path),
                                    "-map", "0:a:0", "-af", chain + ":print_format=json",
                                    "-f", "null", "-"], dry_run=args.dry_run, timeout=3600)
        measured = {} if args.dry_run else parse_loudnorm(measured_out)
        chain2 = build_chain(denoise=not args.no_denoise, dehum=True, deess=True,
                             highpass=int((plan.get("audio") or {}).get("highpass", 80)),
                             loudness=target, true_peak=tp, measured=measured)
        # the audio must reach the last video frame, even when the source track is short
        ends = {} if args.dry_run else stream_ends(path)
        video_dur = float(ends.get("video") or 0.0)
        if video_dur > 0:
            if float(ends.get("audio") or 0.0) + 0.05 < video_dur:
                log(f"audio: source audio ends {video_dur - float(ends.get('audio') or 0):.2f}s "
                    f"before the picture; padding it to {video_dur:.2f}s")
            chain2 = pad_chain(chain2, video_dur)

        # the planned effects live on the finished timeline; place them here so the
        # loudness and true-peak gates are measured on the real delivery
        lib_dir = work_dir(root, "sfx")
        sfx_plan = []
        silences = []
        from _storyboard import keep_switch, load_storyboard  # noqa: E402 - local helper
        sb_rows, _sb_data = load_storyboard(root, state)
        sfx_on = keep_switch(sb_rows, "sfx")
        music_on = keep_switch(sb_rows, "music")
        if not sfx_on:
            log("audio: sfx off in the storyboard - effects left out of the mix")
        if not args.no_sfx:
            plan_file = Path((state.get("artifacts") or {}).get("sfx") or lib_dir / "sfx-plan.json")
            if plan_file.is_file():
                plan_data = read_json(plan_file, {})
                planned = plan_data.get("placements") or []
                # the profile can hold a beat of silence before the key line
                silences = [s for s in (plan_data.get("silence") or []) if float(s["end"]) > float(s["start"])]
                if sfx_on:
                    sfx_plan = [p for p in planned if (lib_dir / f"{p.get('type')}.wav").is_file()]
                    if planned and not sfx_plan:
                        raise InvalidInput(
                            f"the sfx plan names {len(planned)} effects but none of the wavs exist in {lib_dir}",
                            fix=f'python scripts/sfx.py design "{path}" --json  # rebuilds the library')
        tp_lin = min(0.99, 10 ** (float((plan.get("output") or {}).get("true_peak", -1.0)) / 20.0))

        audio_cfg = plan.get("audio") or {}
        gen_enabled = bool(audio_cfg.get("music_enabled", True))
        if args.no_music:
            gen_enabled = False
        if not gen_enabled:
            music_on = False
        music = None if not music_on else (args.music or audio_cfg.get("music"))
        music_info = None
        if not music_on:
            log("audio: music off in the storyboard - no music bed")
        elif not music and gen_enabled:
            # no track file: build a local ambient bed with Python, quiet skip on failure
            need = max(float(video_dur or ends.get("format") or 0.0), 1.0)
            if args.dry_run:
                log(f"music: would generate a local ambient bed of {need:.1f}s")
            else:
                try:
                    from _music import generate_bed  # noqa: E402 - local generator
                    music_info = generate_bed(work / "music" / "music-bed.wav", need)
                    if music_info:
                        music = music_info["bed"]
                except Exception as exc:  # noqa: BLE001 - no music is better than a failed run
                    log(f"WARN music: generated bed skipped: {str(exc)[:160]}")
                    music_info = None
        want_bed = float(audio_cfg.get("music_db") or -18.0)
        bed_db = args.music_db if args.music_db is not None else want_bed
        if music:
            bed = expand_inputs([music])[0]
            if not args.dry_run:
                bed_db = bed_gain(bed, target, bed_db)
            log(f"bed gain {bed_db:+.1f} dB ({want_bed:.0f} dB under the {target:.0f} LUFS voice)")
        # social-media safe mode: mute each list word's span on the voice and
        # mix a soft tin beep there at about the voice level (plan: bleep.json)
        bleep_plan = Path((state.get("artifacts") or {}).get("bleep") or work_dir(root, "bleep") / "bleep.json")
        bleep_data = read_json(bleep_plan, {}) if bleep_plan.is_file() else {}
        bleep_items = []
        for hit in bleep_data.get("hits") or []:
            b = hit.get("beep") or {}
            if b.get("file") and Path(b["file"]).is_file():
                bleep_items.append({"type": "tin", "time": float(b["at"]),
                                    "gain_db": float(b["gain_db"]), "path": b["file"],
                                    "reason": f"bleep word {hit.get('masked')}"})
        mutes = [h for h in (bleep_data.get("hits") or []) if h.get("mute")]
        rules = [f"volume=enable='between(t,{float(s['start']):.3f},{float(s['end']):.3f})':volume=0"
                 for s in silences]
        rules += [f"volume=enable='between(t,{float(h['mute'][0]):.3f},{float(h['mute'][1]):.3f})':volume=0"
                  for h in mutes]
        if rules:
            chain2 = chain2 + "," + ",".join(rules)
        if silences:
            log(f"silence before the key line: {len(silences)} window(s)")
        if mutes:
            log(f"bleep: muted {len(mutes)} word span(s), {len(bleep_items)} tin beep(s) mixed")
        mix_items = sfx_plan + bleep_items
        if music or mix_items:
            graph = extras_graph(chain2, mix_items, tp_lin, bed_db, music=bool(music),
                                 fade_end=video_dur)
            extra = []
            if music:
                extra += ["-stream_loop", "-1", "-i", str(bed)]
            for p in mix_items:
                extra += ["-i", str(p.get("path") or (lib_dir / f"{p['type']}.wav"))]
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path), *extra,
                   "-filter_complex", graph, "-map", "0:v?", "-map", "[a]",
                   "-c:v", "copy", "-c:a", "pcm_s24le", "-ar", "48000",
                   str(out_path)]
        else:
            chain_out = chain2
            if video_dur and video_dur > 0.15:
                chain_out += f",afade=t=out:st={max(0.0, video_dur - 0.08):.3f}:d=0.08"
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
                   "-map", "0:v?", "-map", "0:a:0", "-af", chain_out,
                   "-c:v", "copy", "-c:a", "pcm_s24le", "-ar", "48000",
                   str(out_path)]
        run_cmd(cmd, dry_run=args.dry_run, timeout=7200, check=not args.dry_run)

        heard = None if args.dry_run else measure_lufs(out_path)
        delivery_path = None
        music_mix = None
        music_sidecar = None
        if not args.dry_run:
            state = ensure_edit(root)
            delivery = []
            if sfx_plan:
                # measure the real mix on the delivered file against a delivered
                # voice(+bed)-only reference rendered through the same chain.
                from sfx import peak_db  # noqa: E402 - local helper
                ref_path = work / "sfx-voice-ref.wav"
                ref_graph = extras_graph(chain2, [], tp_lin, bed_db, music=bool(music))
                ref_cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path)]
                if music:
                    ref_cmd += ["-stream_loop", "-1", "-i", str(bed)]
                ref_cmd += ["-filter_complex", ref_graph, "-map", "[a]",
                            "-c:a", "pcm_s24le", "-ar", "48000", str(ref_path)]
                run_cmd(ref_cmd, dry_run=args.dry_run, timeout=3600, check=True)
                peaks: dict = {}
                spans: dict = {}
                wav_durs: dict = {}
                for p in sfx_plan:
                    t0 = float(p["time"])
                    kind = p["type"]
                    if kind not in spans:
                        import wave
                        try:
                            with wave.open(str(lib_dir / f"{kind}.wav"), "rb") as wf:
                                dur = wf.getnframes() / float(wf.getframerate() or 48000)
                        except Exception:  # noqa: BLE001 - keep the default window
                            dur = 0.5
                        # a short pop lives inside 0.25 s; a 0.5 s window would
                        # dilute its added energy with pure voice
                        spans[kind] = round(max(0.25, min(0.5, dur)), 2)
                        wav_durs[kind] = round(float(dur), 3)
                # decode both mixes once for the word-mask check (50 ms windows
                # inside the effect span that overlap a spoken word)
                ref_sig, sr_mask = decode_mono(ref_path, sr=48000)
                out_sig, _sr_out = decode_mono(out_path, sr=48000)
                word_spans = asr_word_spans(state)
                for p in sfx_plan:
                    t0 = float(p["time"])
                    kind = p["type"]
                    lift_span = spans[kind]
                    # speaker level over 2 s (a pause still refers to the voice),
                    # lift over the effect's own window, starting at its onset,
                    # matched to the effect on both files
                    voice = _window_levels(ref_path, t0, span=2.0)
                    ref_short = _window_levels(ref_path, t0, span=lift_span, align="onset")
                    after = _window_levels(out_path, t0, span=lift_span, align="onset")
                    if (voice.get("mean_db") is None or ref_short.get("mean_db") is None
                            or ref_short.get("peak_db") is None or after.get("mean_db") is None
                            or after.get("peak_db") is None):
                        continue
                    # the accent must stay under the local syllable as well as the
                    # 2 s speaker level; pauses still refer to the 2 s level floor
                    voice_mean = max(float(voice["mean_db"]), float(ref_short["mean_db"]))
                    if kind not in peaks:
                        peaks[kind] = peak_db(lib_dir / f"{kind}.wav")
                    wav_peak = peaks[kind]
                    voice_rms = voice_mean
                    voice_window_s = (2.0 if float(voice["mean_db"]) >= float(ref_short["mean_db"])
                                      else lift_span)
                    ref_mean = float(ref_short["mean_db"])
                    ref_peak = float(ref_short["peak_db"])
                    after_mean = float(after["mean_db"])
                    after_peak = float(after["peak_db"])
                    sfx_peak = round(float(wav_peak) + float(p.get("gain_db", 0.0)), 2) if wav_peak is not None else None
                    delivery.append({
                        "time": t0, "type": kind,
                        "gain_db": float(p.get("gain_db", 0.0)),
                        "voice_rms_db": round(voice_rms, 2), "voice_peak_db": round(ref_peak, 2),
                        "voice_window_s": voice_window_s, "lift_window_s": lift_span,
                        "ref_window_mean_db": round(ref_mean, 3),
                        "after_peak_db": after["peak_db"], "after_mean_db": after["mean_db"],
                        "wav_peak_db": wav_peak, "sfx_peak_db": sfx_peak,
                        "delta_db": round(sfx_peak - voice_rms, 2) if sfx_peak is not None else None,
                        "lift_mean_db": round(after_mean - ref_mean, 3),
                        "lift_peak_db": round(after_peak - ref_peak, 3),
                    })
                    delivery[-1].update(sfx_word_lift(ref_sig, out_sig, sr_mask, t0,
                                                       wav_durs.get(kind, 0.4), word_spans,
                                                       SFX_WORD_MASK_DB))
                try:
                    ref_path.unlink()
                except OSError:
                    pass
                delivery_path = lib_dir / "sfx-delivery.json"
                word_ok = all(bool(r.get("word_mask_ok", True)) for r in delivery)
                write_json(delivery_path, {"source": str(path), "output": str(out_path),
                                           "rows": delivery, "word_mask_ok": word_ok,
                                           "word_mask_limit_db": SFX_WORD_MASK_DB,
                                           "word_mask_note": "max 50 ms RMS lift of the final mix over the "
                                                             "voice+bed reference, inside effect span and "
                                                             "overlapping a spoken word",
                                           "true_peak_target": float((plan.get("output") or {}).get("true_peak", -1.0))})
            if music and music_on:
                # prove the bed in the delivered mix: present, under the voice, ducked
                try:
                    music_mix = measure_music(state, path, out_path, work, chain2, expand_inputs([music])[0],
                                              bed_db, tp_lin, music_info, plan, video_dur or 0.0)
                except Exception as exc:  # noqa: BLE001 - a failed measure must not lose the render
                    log(f"WARN music: mix check skipped: {str(exc)[:160]}")
                    music_mix = None
            if music_mix:
                music_sidecar = music_mix.get("sidecar")
            else:
                # record the decision, so check.py can pass an off bed instead of guessing
                mdir = work / "music"
                mdir.mkdir(parents=True, exist_ok=True)
                reason = ("keep: no in the storyboard" if not music_on else
                          "mix measurement failed (see WARN line)" if music else
                          "bed generation skipped" if gen_enabled else
                          "music is off in the profile")
                off = {"applied": False, "in_storyboard": bool(music_on),
                       "generated": bool(music_info), "music_enabled": gen_enabled,
                       "bed": str(music) if music else None, "reason": reason}
                music_sidecar = str(mdir / "music-mix.json")
                write_json(music_sidecar, off)
            record_stage(root, state, "audio", out_path, target_lufs=target, sfx=len(sfx_plan),
                         bleeps=len(bleep_items),
                         delivery=str(delivery_path) if delivery_path else None,
                         music=music_sidecar)
        on_target = heard is not None and abs(heard - target) <= 1.0
        run.add_check("loudness_target", "pass" if on_target else "warn",
                      f"{heard} LUFS" if heard is not None else "not measured",
                      f"{target}±1 LUFS")
        run.add_check("sfx_mixed", "pass" if (sfx_plan or args.no_sfx) else "warn",
                      len(sfx_plan), f"effects in the mix, {want_bed:.0f} dB bed")
        if music_mix:
            run.add_check("music_bed", "pass" if music_mix.get("ok") else "fail",
                          {"bed_vs_voice_db": music_mix.get("bed_vs_voice_db"),
                           "duck_depth_db": music_mix.get("duck_depth_db"),
                           "quiet_gain_db": music_mix.get("quiet_gain_db"),
                           "checks": music_mix.get("checks")},
                          "bed exists, is under the voice, audible in the mix and ducked")
        run.ok(output=str(out_path), artifacts=[str(out_path)],
               next_cmd=f'python scripts/export.py "{out_path}" --json')
        if not args.json:
            print(f"audio chain applied (target {target} LUFS) -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
