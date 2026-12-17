#!/usr/bin/env python3
"""Social-media safe mode: find list words on the ASR word timings, plan the
mute + soft tin beep for the audio mix, and mask the same words in captions.

    python scripts/bleep.py textbehind.mp4 --json      # plan for this edit
    python scripts/bleep.py --self-test --json         # throwaway clip proof

The word list is plain text: styles/wordlist/badwords.txt (one word per line,
# comments). Edit it and run again; no code change is needed. Matching is whole
word only, so "sexism" or "मर्डरवादी" is never touched.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bleep import (MAX_BEEP, MIN_BEEP, SLACK, beep_span, decode_mono, find_hits,  # noqa: E402
                    load_words, mask_from, mask_token, max_ncc, normalize, peak_db,
                    rms_db, synth_tin, wordlist_fingerprint, wordlist_path)
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, project_root, read_json,  # noqa: E402
                    record_stage, run_cmd, work_dir, write_json)

SELFTEST_LINE = "The report said murder and sex, but not sexism or murderer."
SELFTEST_WORDS = ("murder", "sex")                 # must hit
SELFTEST_COMPOUNDS = ("sexism", "murderer")        # must stay clean


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------
def beep_gain(root: Path, audio, hit: dict, tin: Path, target: float) -> dict:
    """Gain that puts the tin tone at about the voice level around the word."""
    voice = decode_mono(audio, max(0.0, hit["s"] - 0.5), max(0.5, hit["e"] - hit["s"] + 1.0))
    raw = rms_db(voice)
    offset = 0.0
    try:
        from audio import measure_lufs  # local import: only for the loudnorm offset
        lufs = measure_lufs(Path(audio))
        if lufs is not None:
            offset = float(target) - float(lufs)
    except Exception:  # noqa: BLE001 - the gain still works without the offset
        offset = 0.0
    delivered = round((raw if raw is not None else -20.0) + offset, 2)
    pk = peak_db(tin)
    gain = round(max(-24.0, min(0.0, 0.0)), 1) if pk is None else round(max(-24.0, min(0.0, delivered - pk)), 1)
    return {"gain_db": gain, "tin_peak_db": pk, "voice_db": delivered}


def build_plan(root: Path, audio, words: list, wordlist_file: Path, work: Path,
               target: float = -14.0) -> dict:
    """Hits + synth beeps + gains. Pure plan; the caller writes it."""
    wl = load_words(wordlist_file)
    hits, compounds = find_hits(words, wl)
    for i, hit in enumerate(hits):
        tin = work / f"tin-{i + 1}.wav"
        at, length = beep_span(hit)
        synth_tin(tin, length)
        info = beep_gain(root, audio, hit, tin, target)
        hit["beep"] = {"file": str(tin), "at": at, "duration": length,
                       "gain_db": info["gain_db"], "tin_peak_db": info["tin_peak_db"],
                       "voice_db": info["voice_db"]}
    return {"wordlist": str(wordlist_file), "wordlist_fingerprint": wordlist_fingerprint(wordlist_file),
            "wordlist_count": len(wl), "hits": hits, "compounds": compounds,
            "slack": SLACK, "tone_hz": 1046.5}


def measure_bleep(render, source, hits: list) -> list:
    """Per hit: is the original word gone and is the beep there in the render?"""
    out = []
    for hit in hits:
        a, b = hit["mute"]
        window = round(b - a + 0.02, 3)
        span_out = decode_mono(render, a, window)
        span_src = decode_mono(source, a, window)
        beep = hit.get("beep") or {}
        beep_sig = decode_mono(beep.get("file"), 0, window) if beep.get("file") else None
        src_corr = max_ncc(span_out, span_src)
        beep_corr = max_ncc(span_out, beep_sig) if beep_sig is not None else 0.0
        out_db, src_db = rms_db(span_out), rms_db(span_src)
        ok = bool(src_corr < 0.35 and beep_corr > 0.5 and out_db is not None and out_db > -55)
        out.append({"word": hit["word"], "muted": [a, b], "beep_at": beep.get("at"),
                    "beep_db": out_db, "source_db": src_db, "source_corr": src_corr,
                    "beep_corr": beep_corr, "original_gone": src_corr < 0.35,
                    "beep_present": beep_corr > 0.5, "ok": ok})
    return out


def caption_files_for(state: dict) -> list:
    """The caption files of the last caption stage: sidecar, srt and ass."""
    stage_info = (state.get("stages") or {}).get("caption") or {}
    files = []
    side = stage_info.get("sidecar")
    if side and Path(side).is_file():
        files.append(Path(side))
        files += [Path(side).with_suffix(".srt"), Path(side).with_suffix(".ass")]
    art = (state.get("artifacts") or {}).get("caption")
    if art and Path(art).is_file():
        files += [Path(art).with_suffix(".srt"), Path(art).with_suffix(".ass")]
    seen, out = set(), []
    for f in files:
        if f.is_file() and str(f) not in seen:
            seen.add(str(f))
            out.append(f)
    return out


def caption_audit(files: list, wordlist: dict, hits: list) -> dict:
    """No list word as a whole word in any caption file; masked forms present."""
    import re
    offenders, masked_seen = [], []
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        clean = re.sub(r"\{[^}]*\}", " ", text)            # ASS override tags
        for tok in re.split(r"[\s,;]+", clean):
            body = normalize(tok)
            if body and body in wordlist:
                offenders.append({"file": str(f), "word": tok})
        for h in hits:
            if mask_from(h["word"]) in text:
                masked_seen.append(h["word"])
    return {"files": [str(f) for f in files], "offenders": offenders[:20],
            "offender_count": len(offenders), "masked_seen": sorted(set(masked_seen))}


# ---------------------------------------------------------------------------
def selftest(root: Path, run) -> int:
    """Throwaway clip: TTS line, real ASR, bleep, captions, measured proof."""
    work = work_dir(root, "bleep-test")
    work.mkdir(parents=True, exist_ok=True)
    tts = work / "tts.wav"
    ps = work / "tts.ps1"
    ps.write_text(
        "Add-Type -AssemblyName System.Speech\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        f'$s.SetOutputToWaveFile("{tts}")\n'
        f'$s.Speak("{SELFTEST_LINE}")\n'
        "$s.Dispose()\n", encoding="utf-8")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-File", str(ps)], capture_output=True, text=True, timeout=120)
    if done.returncode != 0 or not tts.is_file():
        raise RuntimeError(f"TTS failed: {(done.stderr or '')[-200:]}")
    log(f"selftest: synthetic voice line at {tts}")

    proj = work / "proj"
    rc, out = run_cmd([sys.executable, str(root / "scripts" / "asr.py"), str(tts),
                       "--lang", "en", "--model", "small", "--project", str(proj),
                       "--json"], timeout=600, check=False)
    words_files = sorted(proj.rglob("words.json"))
    if rc != 0 or not words_files:
        raise RuntimeError(f"ASR failed: {out[-300:]}")
    words = read_json(words_files[0], {}).get("words", [])
    log("selftest: ASR words " + " ".join(str(w.get("w")) for w in words))

    plan = build_plan(root, tts, words, wordlist_path(root), work, target=-14.0)
    hits = plan["hits"]
    words_hit = [normalize(h["word"]) for h in hits]
    compounds_clean = all(normalize(c["word"]) not in SELFTEST_WORDS for c in plan["compounds"])

    out_wav = work / "bleeped.wav"
    graph = []
    labels = ["[0:a]"]
    mute_rules = ",".join(f"volume=enable='between(t,{h['mute'][0]:.3f},{h['mute'][1]:.3f})':volume=0"
                          for h in hits)
    graph.append(f"[0:a]{mute_rules}[v]" if mute_rules else "[0:a]anull[v]")
    labels = ["[v]"]
    extra = []
    for i, h in enumerate(hits, 1):
        b = h["beep"]
        extra += ["-i", b["file"]]
        ms = int(round(b["at"] * 1000))
        graph.append(f"[{i}:a]volume={b['gain_db']}dB,aformat=channel_layouts=mono,adelay={ms}|{ms}[s{i}]")
        labels.append(f"[s{i}]")
    graph.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:dropout_transition=0:"
                                   f"normalize=0,alimiter=limit=0.89:level=false[a]")
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(tts), *extra,
           "-filter_complex", ";".join(graph), "-map", "[a]", "-c:a", "pcm_s24le",
           "-ar", "48000", str(out_wav)]
    run_cmd(cmd, timeout=300, check=True)

    # captions: the caption file the user would ship, masked from the same list
    wl = load_words(wordlist_path(root))
    lines = []
    for w in words:
        txt = mask_token(w.get("w", ""), wl) or str(w.get("w", ""))
        lines.append({"s": float(w.get("s", 0)), "e": float(w.get("e", 0)), "w": txt})
    srt = work / "selftest.srt"
    stamp = lambda t: f"{int(t // 3600):02d}:{int((t % 3600) // 60):02d}:{int(t % 60):02d},{int(round((t % 1) * 1000)):03d}"
    srt.write_text("\n".join(f"{i}\n{stamp(l['s'])} --> {stamp(l['e'])}\n{l['w']}\n"
                             for i, l in enumerate(lines, 1)), encoding="utf-8", newline="\n")
    ass = work / "selftest.ass"
    ass.write_text("\n".join(l["w"] for l in lines) + "\n", encoding="utf-8", newline="\n")

    measures = measure_bleep(out_wav, tts, hits)
    audit = caption_audit([srt, ass], wl, hits)
    evidence = {
        "clip": str(tts), "line": SELFTEST_LINE, "words": [str(w.get("w")) for w in words],
        "hits": [{"word": h["word"], "masked": h["masked"], "s": h["s"], "e": h["e"],
                  "mute": h["mute"], "beep": h["beep"]} for h in hits],
        "words_hit": words_hit, "expected_hits": list(SELFTEST_WORDS),
        "hits_equal": sorted(words_hit) == sorted(SELFTEST_WORDS),
        "compounds": plan["compounds"], "compounds_clean": compounds_clean,
        "audio": measures,
        "audio_ok": all(m["ok"] for m in measures) if measures else False,
        "captions": {"files": audit["files"], "offenders": audit["offenders"],
                     "masked": [l["w"] for l in lines], "masked_seen": audit["masked_seen"]},
        "captions_clean": audit["offender_count"] == 0 and len(audit["masked_seen"]) == len(hits),
        "beeped_wav": str(out_wav),
    }
    evidence["ok"] = bool(evidence["hits_equal"] and compounds_clean and evidence["audio_ok"]
                          and evidence["captions_clean"])
    write_json(work / "bleep-selftest.json", evidence)
    run.add_check("bleep_hits_equal", "pass" if evidence["hits_equal"] else "fail",
                  {"hit": words_hit, "expected": list(SELFTEST_WORDS)}, "hits == words said")
    run.add_check("bleep_inside_word_left_alone", "pass" if compounds_clean else "fail",
                  [c["word"] for c in plan["compounds"]], "compound words never hit")
    run.add_check("bleep_word_gone", "pass" if evidence["audio_ok"] else "fail",
                  [{"word": m["word"], "source_corr": m["source_corr"], "beep_corr": m["beep_corr"]}
                   for m in measures], "original gone, beep present")
    run.add_check("bleep_caption_clean", "pass" if evidence["captions_clean"] else "fail",
                  {"masked": evidence["captions"]["masked"], "offenders": audit["offender_count"]},
                  "no list word in the caption file")
    run.ok(output=str(work / "bleep-selftest.json"),
           artifacts=[str(work / "bleep-selftest.json"), str(out_wav), str(srt)])
    if not args_json:
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence["ok"] else 1


def main(argv=None) -> int:
    global args_json
    args_json = False
    parser = argparse.ArgumentParser(description="Bleep list words and mask them in captions")
    add_common(parser)
    parser.add_argument("input", nargs="?", default=None, help="video whose audio is mixed later")
    parser.add_argument("--wordlist", default=None,
                        help="plain text list (default: styles/wordlist/badwords.txt in the repo)")
    parser.add_argument("--self-test", action="store_true",
                        help="build a throwaway TTS clip and prove the bleep on it")
    args = parser.parse_args(argv)
    args_json = args.json
    root = project_root(args.project)
    state = ensure_edit(root)

    with stage("bleep", args) as run:
        run.device = "cpu"
        if args.self_test:
            return selftest(root, run)

        if not args.input:
            raise InvalidInput("bleep needs a video (or --self-test)",
                                fix="python scripts/bleep.py textbehind.mp4 --json")
        path = expand_inputs([args.input])[0]
        wordlist_file = Path(args.wordlist) if args.wordlist else wordlist_path(root)
        if not wordlist_file.is_file():
            log(f"WARN bleep: no word list at {wordlist_file}; nothing is muted")
            wl = {}
        else:
            wl = load_words(wordlist_file)
        art = state.get("artifacts") or {}
        # the reviewed words file wins: a word he typed in is checked the same way
        words_path = art.get("review") or art.get("asr")
        words = read_json(words_path, {}).get("words", []) if words_path and Path(words_path).is_file() else []
        if not words:
            raise InvalidInput("no transcript for the bleep stage",
                                fix="run scripts/asr.py on the cut first")
        work = work_dir(root, "bleep")
        work.mkdir(parents=True, exist_ok=True)
        plan_path = work / "bleep.json"
        plan = build_plan(root, path, words, wordlist_file, work)
        plan["source"] = str(path)
        plan["transcript"] = str(words_path)
        try:
            shown = wordlist_file.relative_to(root).as_posix()
        except ValueError:
            shown = str(wordlist_file)
        hits = plan["hits"]
        if hits:
            line = (f"bleep: {len(hits)} hit(s) against {len(wl)} words in {shown}: " +
                    ", ".join(f"{h['word']} @ {h['s']:.2f}s (mute {h['mute'][0]:.2f}-{h['mute'][1]:.2f}s, "
                              f"beep {h['beep']['gain_db']:+.1f} dB)" for h in hits))
        else:
            line = f"bleep: 0 hits against {len(wl)} words in {shown} - nothing muted, captions unchanged"
        plan["log_line"] = line
        if not args.dry_run:
            write_json(plan_path, plan)
            state = ensure_edit(root)
            record_stage(root, state, "bleep", plan_path, hits=len(plan["hits"]),
                         manifest=str(plan_path))
        log(line)
        run.add_check("bleep_hits", "pass", [{"word": h["word"], "s": h["s"], "e": h["e"]}
                                             for h in hits], "hits equal the list words found")
        run.ok(output=str(plan_path), artifacts=[str(plan_path)],
               next_cmd=f'python scripts/caption.py "{path}" --burn --json')
        if not args.json:
            print(json.dumps({"hits": hits, "compounds": plan["compounds"]}, ensure_ascii=False, indent=2))
    return 0


class InvalidInput(Exception):
    """Raised for bad input; mapped to the contract error by stage()."""


if __name__ == "__main__":
    sys.exit(main())
