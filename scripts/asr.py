#!/usr/bin/env python3
"""Word-level ASR with a backend picker: faster-whisper -> openai-whisper -> whisper.cpp.

Multilingual models only for Hindi (never .en). Cached by audio hash.

The audio is prepared before it reaches the model (rumble cut, level normalised),
silence is removed by the model's VAD, the decoder uses beam search with
temperature fallback, and a Hindi prompt plus the transcript's own topic words
tells it which vocabulary to expect. A project glossary (`edit/glossary.txt`)
biases the decoder and repairs the words it still gets wrong.

    python scripts/asr.py cut.mp4 --lang hi --json
    python scripts/asr.py cut.mp4 --asr cpp --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan  # noqa: E402
from _contract import InvalidInput, MissingCapability, add_common, log, stage  # noqa: E402
from _paths import (edit_dir, ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json,  # noqa: E402
                    project_root, read_json, record_stage, run_cmd, sha1_file, sha1_text,
                    which, work_dir, write_json)

MODEL_SIZES = ("tiny", "base", "small", "medium", "large-v3")
LANG_MAP = {"hi": "hi", "hinglish": "hi", "en": "en", "auto": None}
PROMPTS = {
    # A Hindi prompt in Hindi script with the punctuation the captions want: the
    # decoder copies this style, so it writes "।" and commas instead of one long
    # run of unpunctuated words.
    "hi": ("यह हिंदी भाषण है। वाक्य पूरे करें, विराम चिह्न लगाएं। संस्कृत मूल के शब्द "
           "सही वर्तनी में लिखें, जैसे भ्रष्टाचार, नागरिक, पारदर्शन, संविधान, जनता।"),
    "hinglish": "Transcribe Hindi speech in Roman Hinglish script, e.g. 'aaj hum baat karenge'.",
    "en": "English transcription, punctuation included.",
}

# Decoder settings. Neither uses streaming or the fast greedy path; `tuned` adds a
# temperature fallback ladder and keeps the best of five. It is the default because
# it won the measured comparison on the Hindi reference clip (edit/asr-bench.json).
PROFILES = {
    "baseline": {"beam_size": 5, "temperature": 0.0, "best_of": 1,
                 "condition_on_previous_text": False},
    "tuned": {"beam_size": 5, "temperature": [0.0, 0.2, 0.4, 0.6, 0.8], "best_of": 5,
              "condition_on_previous_text": False, "no_repeat_ngram_size": 3,
              "repetition_penalty": 1.1},
}
DEFAULT_PROFILE = "tuned"
LOW_CONFIDENCE = 0.60  # below this a word is flagged for the caption review step

# Audio preparation: cut the room rumble under 80 Hz, then normalise the speech
# level to the broadcast target. Both are cheap and neither moves a timestamp.
ASR_FILTER = "highpass=f=80,loudnorm=I=-16:TP=-1.5:LRA=11"
VAD_PARAMS = {"threshold": 0.5, "min_silence_duration_ms": 500, "speech_pad_ms": 200}

WORD_EDGE = ".,!?;:।॥\"'()[]{}"


# --------------------------------------------------------------------------
# glossary
# --------------------------------------------------------------------------
def load_glossary(path: Path) -> dict:
    """Project words: names and terms to bias the decoder, and spellings to fix.

    Two file kinds are accepted, and a missing file is normal, not an error:

    * ``glossary.txt`` — one entry per line: ``भ्रष्टाचार`` (a term) or
      ``ब्रष्टचार => भ्रष्टाचार`` (a known wrong spelling of that term).
    * ``glossary.json`` — ``{"terms": [...], "fixes": {...}}``.

    Every term is also a correction target: after ASR a word one or two letters
    away from a term is taken as that term, because that is the error a Hindi
    decoder actually makes (ब्रष्टचार for भ्रष्टाचार).
    """
    terms, fixes = [], {}
    if path and Path(path).is_file():
        text = Path(path).read_text(encoding="utf-8-sig")
        if Path(path).suffix.lower() in (".txt", ".tsv", ".csv"):
            for raw in text.splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                split = re.split(r"\s*=>\s*|\s*=\s*|\t", line, maxsplit=1)
                if len(split) == 2 and split[0].strip() and split[1].strip():
                    # a fix is a repair, not a prompt hint: common words such as
                    # "एक" or "है" in the prompt pull the decoder off the speech
                    fixes[split[0].strip()] = split[1].strip()
                else:
                    terms.append(line)
        elif Path(path).suffix.lower() == ".json":
            data = read_json(path, {})
            terms = [str(t).strip() for t in (data.get("terms") or []) if str(t).strip()]
            fixes = {str(k).strip(): str(v).strip() for k, v in (data.get("fixes") or {}).items()
                     if str(k).strip() and str(v).strip()}
    return {"terms": terms, "fixes": fixes}


def glossary_hash(gloss: dict) -> str:
    return sha1_text(json.dumps(gloss, ensure_ascii=False, sort_keys=True))[:12]


def fix_word(word: str, fixes: dict) -> str:
    """Replace a token's core, keeping its punctuation and spacing."""
    core = str(word)
    lead = core[: len(core) - len(core.lstrip(WORD_EDGE))]
    trail = core[len(core.rstrip(WORD_EDGE)):]
    body = core.strip(WORD_EDGE)
    replacement = fixes.get(body) or fixes.get(body.lower())
    return f"{lead}{replacement}{trail}" if replacement else core


def apply_fixes(result: dict, fixes: dict) -> dict:
    """Apply the glossary to words and segment text without moving timings."""
    if not fixes:
        return result
    for word in result.get("words") or []:
        word["w"] = fix_word(word.get("w", ""), fixes)
    for seg in result.get("segments") or []:
        text = seg.get("text") or ""
        for wrong, right in sorted(fixes.items(), key=lambda kv: -len(kv[0])):
            text = re.sub(rf"(?<![\u0900-\u097F\w]){re.escape(wrong)}(?![\u0900-\u097F\w])", right, text)
        seg["text"] = text
    return result


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance; short strings only, so the simple matrix is enough."""
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 2:
        return 9
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def skeleton(word: str) -> str:
    """A word without its vowel marks: the letters a Hindi misspelling keeps.

    सिषटम and सिस्टम differ by one letter and one vowel sign; without the signs
    they are one edit apart, which is the error we are matching.
    """
    return "".join(ch for ch in word if not ("\u093e" <= ch <= "\u094d" or ch == "\u200d"))


def correct_terms(result: dict, terms: list) -> tuple[dict, list]:
    """Snap near-miss words to a glossary term.

    A decoder writes ब्रष्टचार for भ्रष्टचार and सिषटम for सिस्टम: one letter wrong,
    same word. The comparison ignores vowel signs and allows one different letter,
    so a different word next to a term is left alone.
    """
    targets = {}
    for term in terms:
        core = term.strip(WORD_EDGE)
        if len(core) >= 3:
            targets[core] = skeleton(core)
    if not targets:
        return result, []

    def snap(core: str) -> str | None:
        if not core or core in targets:
            return None
        bare = skeleton(core)
        best, best_d = None, 99
        for term, term_bare in targets.items():
            if abs(len(bare) - len(term_bare)) > 1:
                continue
            d = min(edit_distance(core, term), edit_distance(bare, term_bare))
            if d <= 1 and d < best_d:
                best, best_d = term, d
        return best

    changed = []
    for word in result.get("words") or []:
        token = word.get("w", "")
        core = token.strip(WORD_EDGE)
        hit = snap(core)
        if hit:
            word["w"] = f"{token[:len(token) - len(token.lstrip(WORD_EDGE))]}{hit}" \
                        f"{token[len(token.rstrip(WORD_EDGE)):]}"
            word["corrected"] = hit
            changed.append({"from": core, "to": hit})
    for seg in result.get("segments") or []:
        text = seg.get("text") or ""
        for token in re.findall(r"[\u0900-\u097F][\u0900-\u097F\u200d-]{2,}", text):
            hit = snap(token)
            if hit:
                text = re.sub(rf"(?<![\u0900-\u097F]){re.escape(token)}(?![\u0900-\u097F])", hit, text)
        seg["text"] = text
    return result, changed


# --------------------------------------------------------------------------
# audio preparation
# --------------------------------------------------------------------------
def speech_ratio(path: Path) -> float:
    """Share of the clip the VAD would keep, from ffmpeg's silence detector."""
    try:
        _, out = run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-i", str(path),
                          "-af", "silencedetect=noise=-35dB:d=0.4", "-f", "null", "-"],
                         timeout=1800)
        total = float((ffprobe_json(path).get("format") or {}).get("duration") or 0)
    except Exception:  # noqa: BLE001 - a measurement must not fail the transcript
        return 0.0
    silences = sum(float(m) for m in re.findall(r"silence_duration: ([0-9.]+)", out or ""))
    if total <= 0:
        return 0.0
    return round(max(0.0, min(1.0, 1.0 - silences / total)), 3)


def extract_audio(path: Path, work: Path, dry_run: bool = False) -> Path:
    # the file name carries the filter: changing the preparation re-extracts the
    # audio instead of silently reusing the old, unfiltered wav
    wav = work / f"asr-{sha1_text(ASR_FILTER)[:6]}.wav"
    # stale wav: a re-render (a transition, a new cut) must be re-extracted,
    # otherwise the transcript belongs to the previous timeline
    fresh = (wav.is_file() and wav.stat().st_size > 1000
             and path.is_file() and wav.stat().st_mtime >= path.stat().st_mtime)
    if fresh:
        return wav
    run_cmd([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path),
             "-vn", "-ac", "1", "-ar", "16000", "-af", ASR_FILTER,
             "-c:a", "pcm_s16le", str(wav)],
            dry_run=dry_run, timeout=3600, check=not dry_run)
    return wav


def pick_backend(requested: str, caps: dict) -> str:
    backends = caps.get("whisper_backends", {})
    if requested != "auto":
        key = {"faster": "faster", "openai": "openai", "cpp": "cpp"}[requested]
        if not backends.get(key):
            raise MissingCapability(
                f"ASR backend '{requested}' is not installed",
                fix={"faster": "python -m pip install --user faster-whisper",
                     "openai": "python -m pip install --user openai-whisper",
                     "cpp": "build whisper.cpp and put whisper-cli on PATH"}[key],
                doc="references/troubleshooting.md#asr",
            )
        return key
    for key in ("faster", "openai", "cpp"):
        if backends.get(key):
            return key
    raise MissingCapability(
        "no speech recogniser installed",
        fix="python -m pip install --user faster-whisper  (CPU int8 works; CUDA uses float16)",
        doc="references/troubleshooting.md#asr",
    )


def _pyav_compat() -> None:
    """PyAV 19 dropped av.open(metadata_errors=...); faster-whisper 1.2.x still sends it."""
    try:
        import av
    except ImportError:
        return
    if int(str(av.__version__).split(".")[0]) < 19:
        return
    original = av.open

    def open_compat(*args, **kwargs):
        kwargs.pop("metadata_errors", None)
        return original(*args, **kwargs)

    av.open = open_compat


def topic_prompt(result: dict, limit: int = 12) -> str:
    """The longest words this speaker actually uses: the decoder's missing context.

    A first pass tells us the subject. Feeding the most frequent long words back in
    the prompt makes the second pass expect them, which is what fixes names and
    Sanskrit-derived words. No model, no network, no guessing.
    """
    freq = {}
    for seg in result.get("segments") or []:
        for word in re.findall(r"[\u0900-\u097F][\u0900-\u097F\u200d-]{3,}", seg.get("text") or ""):
            freq[word] = freq.get(word, 0) + 1
    ranked = sorted(freq, key=lambda w: (-freq[w], -len(w), w))[:limit]
    return " ".join(ranked)


def run_faster(wav: Path, lang: str, size: str, plan: dict, prompt: str = "",
               profile: str = DEFAULT_PROFILE) -> dict:
    _pyav_compat()
    from faster_whisper import WhisperModel

    model = WhisperModel(size, device=plan["whisper"]["device"], compute_type=plan["whisper"]["compute_type"])
    settings = PROFILES.get(profile, PROFILES[DEFAULT_PROFILE])
    segments, info = model.transcribe(
        str(wav),
        language=LANG_MAP.get(lang),
        word_timestamps=True,
        vad_filter=True,
        vad_parameters=VAD_PARAMS,
        initial_prompt=" ".join(p for p in (PROMPTS.get(lang), prompt) if p),
        **settings,
    )
    words, segs = [], []
    for seg in segments:
        segs.append({"s": round(seg.start, 3), "e": round(seg.end, 3), "text": seg.text.strip()})
        for w in seg.words or []:
            p = round(float(getattr(w, "probability", 0.0) or 0.0), 3)
            words.append({"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3),
                          "p": p, "low": p < LOW_CONFIDENCE})
    return {"language": getattr(info, "language", lang), "words": words, "segments": segs}


def run_openai(wav: Path, lang: str, size: str, work: Path) -> dict:
    cli = which("whisper") or "whisper"
    model = "small" if size == "small" else size
    cmd = [cli, str(wav), "--model", model, "--output_format", "json",
           "--output_dir", str(work), "--word_timestamps", "True", "--temperature", "0",
           "--beam_size", "5", "--fp16", "False"]
    if LANG_MAP.get(lang):
        cmd += ["--language", LANG_MAP[lang]]
    rc, out = run_cmd(cmd, timeout=14400)
    if rc != 0:
        raise InvalidInput(f"openai-whisper failed: {out[-500:]}", fix="try --asr faster")
    js = work / f"{wav.stem}.json"
    payload = read_json(js, {})
    words, segs = [], []
    for seg in payload.get("segments", []):
        segs.append({"s": seg.get("start"), "e": seg.get("end"), "text": (seg.get("text") or "").strip()})
        for w in seg.get("words", []) or []:
            words.append({"w": w.get("word", "").strip(), "s": w.get("start"), "e": w.get("end"),
                          "p": 0.0, "low": False})
    return {"language": payload.get("language", lang), "words": words, "segments": segs}


def run_cpp(wav: Path, lang: str, size: str) -> dict:
    cli = which("whisper-cli") or which("main")
    model = os.environ.get("VFE_WHISPER_CPP_MODEL")
    if not model:
        raise MissingCapability(
            "whisper.cpp model not configured",
            fix="export VFE_WHISPER_CPP_MODEL=/path/ggml-small.bin (multilingual, not .en)",
            doc="references/troubleshooting.md#asr",
        )
    prefix = str(wav.with_suffix(""))
    cmd = [cli, "-m", model, "-f", str(wav), "-oj", "-ml", "1", "-of", prefix, "-t", "4"]
    if LANG_MAP.get(lang):
        cmd += ["-l", LANG_MAP[lang]]
    rc, out = run_cmd(cmd, timeout=14400)
    if rc != 0:
        raise InvalidInput(f"whisper.cpp failed: {out[-400:]}", fix="check VFE_WHISPER_CPP_MODEL")
    payload = read_json(Path(prefix + ".json"), {})
    words = []
    for item in payload.get("transcription", []):
        offs = item.get("offsets", {})
        words.append({"w": (item.get("text") or "").strip(),
                      "s": offs.get("from", 0) / 1000.0, "e": offs.get("to", 0) / 1000.0,
                      "p": 0.0, "low": False})
    return {"language": lang, "words": words, "segments": []}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Word-level transcription")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--lang", default="hi", choices=["hi", "hinglish", "en", "auto"])
    parser.add_argument("--asr", default="auto", choices=["auto", "faster", "openai", "cpp"])
    # large-v3 is the best Hindi-capable model that runs on CPU int8; `--model medium`
    # is the fast opt-in and was the old default.
    parser.add_argument("--model", default=os.environ.get("VFE_WHISPER_MODEL", "large-v3"),
                        choices=MODEL_SIZES)
    parser.add_argument("--profile", default=DEFAULT_PROFILE, choices=sorted(PROFILES),
                        help="decoder settings; both use beam search, never streaming")
    parser.add_argument("--glossary", default=None,
                        help="edit/glossary.txt (one term or 'wrong => right' per line)")
    parser.add_argument("--topic-pass", dest="topic_pass", action="store_true", default=True,
                        help="second pass with the transcript's own topic words in the prompt")
    parser.add_argument("--no-topic-pass", dest="topic_pass", action="store_false")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    plan = device_plan(args.device, caps)

    with stage("asr", args) as run:
        run.device = plan["resolved"]
        path = expand_inputs([args.input])[0]
        work = work_dir(root, f"p-{path.stem}")
        out_path = work / "words.json"
        wav = work / f"asr-{sha1_text(ASR_FILTER)[:6]}.wav"
        gloss_path = Path(args.glossary) if args.glossary else None
        if gloss_path is None:
            for name in ("glossary.txt", "glossary.json"):
                if (edit_dir(root) / name).is_file():
                    gloss_path = edit_dir(root) / name
                    break
        glossary = load_glossary(gloss_path)
        gloss_hash = glossary_hash(glossary)
        if not args.dry_run:
            wav = extract_audio(path, work, dry_run=False)
        digest = sha1_file(wav)[:12] if wav.is_file() else "dry"
        if out_path.is_file() and not args.force and not args.dry_run:
            cached = read_json(out_path, {})
            # model, profile and glossary are part of the key: any of them changing
            # must re-transcribe, or the captions keep the old mistakes
            if (cached.get("audio_hash") == digest and cached.get("lang") == args.lang
                    and cached.get("model") == args.model
                    and cached.get("profile", DEFAULT_PROFILE) == args.profile
                    and cached.get("glossary") == gloss_hash):
                log("using cached transcript")
                record_stage(root, state, "asr", out_path,
                             words=len(cached.get("words") or []), backend=cached.get("backend", "cache"))
                run.ok(output=str(out_path), artifacts=[str(out_path)],
                       next_cmd="python scripts/caption.py <cut.mp4>")
                return 0

        if args.dry_run:
            run.ok(output=str(out_path), artifacts=[], next_cmd="python scripts/caption.py <cut.mp4>")
            return 0

        backend = pick_backend(args.asr, caps)
        log(f"asr backend={backend} model={args.model} profile={args.profile} "
            f"device={plan['whisper']['device']}")
        prompt = " ".join(glossary["terms"])
        try:
            if backend == "faster":
                result = run_faster(wav, args.lang, args.model, plan, prompt, args.profile)
                if args.topic_pass:
                    topic = topic_prompt(result)
                    if topic:
                        log(f"second pass with topic words: {topic}")
                        result = run_faster(wav, args.lang, args.model, plan,
                                           " ".join(p for p in (prompt, topic) if p), args.profile)
                        result["topic_prompt"] = topic
            elif backend == "openai":
                result = run_openai(wav, args.lang, args.model, work)
            else:
                result = run_cpp(wav, args.lang, args.model)
        except MissingCapability:
            raise
        except Exception as exc:  # noqa: BLE001 - GPU OOM must fall back once
            if plan["resolved"] != "cpu":
                log(f"GPU ASR failed ({exc}); retrying once on CPU")
                plan = device_plan("cpu", caps)
                result = run_faster(wav, args.lang, args.model, plan, prompt, args.profile)
            else:
                raise

        apply_fixes(result, glossary["fixes"])
        # Snap only to content terms. A fix value such as "मुझे" is one letter from
        # "में", so using fix values as targets rewrites half the sentence.
        result, snapped = correct_terms(result, glossary["terms"])
        low = [{"w": w["w"], "p": w["p"]} for w in result["words"] if w.get("low")]
        result.update({"audio_hash": digest, "lang": args.lang, "backend": backend,
                       "model": args.model, "profile": args.profile,
                       "device": plan["resolved"], "glossary": gloss_hash,
                       "glossary_terms": len(glossary["terms"]),
                       "corrections": snapped[:40], "low_confidence": low,
                       "speech_ratio": speech_ratio(wav),
                       "text": " ".join(s["text"] for s in result.get("segments", [])).strip()})
        if not result["words"]:
            raise InvalidInput(
                "transcript has no words (silent audio?)",
                fix="check the audio track; run scripts/probe.py --loudness on the source",
                doc="references/troubleshooting.md#asr",
            )
        write_json(out_path, result)
        state = ensure_edit(root)
        state["device"] = plan["resolved"]
        record_stage(root, state, "asr", out_path, words=len(result["words"]), backend=backend,
                     model=args.model, profile=args.profile)
        run.add_check("transcript", "pass" if len(result["words"]) > 10 else "warn",
                      len(result["words"]), "> 10 words")
        run.add_check("asr_speech_only", "pass" if result["speech_ratio"] >= 0.3 else "warn",
                      result["speech_ratio"], ">= 0.30 of the timeline is speech")
        run.add_check("asr_low_confidence", "warn" if len(low) > len(result["words"]) * 0.3 else "pass",
                      len(low), "words below the confidence threshold")
        if glossary["terms"]:
            run.add_check("glossary_terms", "pass", len(glossary["terms"]), "terms offered to the decoder")
        run.ok(output=str(out_path), artifacts=[str(out_path), str(gloss_path)] if gloss_path else
               [str(out_path)],
               next_cmd=f'python scripts/caption.py "{path}" --lang {args.lang}')
        if not args.json:
            print(f"{len(result['words'])} words ({backend}, {args.model}, {plan['resolved']}) "
                  f"-> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
