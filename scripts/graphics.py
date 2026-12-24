#!/usr/bin/env python3
"""Lower-third, logo, progress bar and chapter card with libass + bundled fonts.

    python scripts/graphics.py input.mp4 --lower-third "Sujeet / Editor" --json
    python scripts/graphics.py input.mp4 --progress-bar --logo logo.png --json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _caps import capabilities, device_plan, encoder_args, fonts_dir  # noqa: E402
from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, filter_path,  # noqa: E402
                    project_root, read_json, record_stage, run_cmd, work_dir, write_json)


def lower_third_ass(name: str, role: str, width: int, height: int, start: float, end: float) -> str:
    font_size = max(int(min(width, height) * 0.030), 24)
    margin = int(width * 0.06)
    margin_v = int(height * 0.22)
    parts = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: LT,Inter,{font_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,1,"
        f"{margin},{margin},{margin_v},1",
        f"Style: LR,Inter,{int(font_size * 0.7)},&H00D8D8D8,&H00D8D8D8,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,2,1,1,"
        f"{margin},{margin},{margin_v - font_size},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    ts = lambda s: f"{int(s // 3600)}:{int((s % 3600) // 60):02d}:{s % 60:05.2f}"
    parts.append(f"Dialogue: 0,{ts(start)},{ts(end)},LT,,0,0,0,,{{\\fad(250,250)}}{name}")
    if role:
        parts.append(f"Dialogue: 0,{ts(start)},{ts(end)},LR,,0,0,0,,{{\\fad(250,250)}}{role}")
    return "\n".join(parts) + "\n"


def progress_filter(duration: float) -> str:
    """drawbox rejects an unbounded t expression, so the width is clamped."""
    return (f"drawbox=x=0:y=ih-8:w='iw*min(t/{max(duration, 1):.3f},1)':h=8:"
            "color=0xFF3B30@0.9:t=fill")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Add lower-third, logo, progress bar or a chapter card")
    add_common(parser)
    parser.add_argument("input")
    parser.add_argument("--lower-third", default=None, help='"Name / Role"')
    parser.add_argument("--logo", default=None)
    parser.add_argument("--logo-pos", default="top-right", choices=["top-left", "top-right", "bottom-left", "bottom-right"])
    parser.add_argument("--progress-bar", action="store_true")
    parser.add_argument("--chapter-card", default=None)
    parser.add_argument("--from-transcript", action="store_true",
                        help="build the motion cards from the ASR transcript (lower third, stat, end card)")
    parser.add_argument("--title", default=None, help="title text for the cards (default: opening line)")
    parser.add_argument("--start", type=float, default=0.8)
    parser.add_argument("--duration-on-screen", type=float, default=4.0)
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    state = ensure_edit(root)
    caps = capabilities(root)
    dev = device_plan(args.device, caps)

    with stage("graphics", args) as run:
        run.device = dev["resolved"]
        if not caps["ffmpeg"]["has_libass"]:
            raise InvalidInput("this FFmpeg has no libass (subtitles filter)",
                               fix="install a full FFmpeg build: brew install ffmpeg-full / winget Gyan.FFmpeg",
                               doc="references/troubleshooting.md#libass")
        path = expand_inputs([args.input])[0]
        probe = ffprobe_json(path)
        duration = float((probe.get("format") or {}).get("duration") or 0)
        streams = probe.get("streams") or [{}]
        width = int(streams[0].get("width") or 1080)
        height = int(streams[0].get("height") or 1920)
        work = work_dir(root, f"p-{path.stem}")
        vf_parts, inputs = [], []

        if args.from_transcript:
            from _motioncards import build_cards, cards_ass  # noqa: E402 - small, local
            from _storyboard import load_storyboard  # noqa: E402 - local helper
            art = state.get("artifacts") or {}
            sb_rows, sb_data = load_storyboard(root, state)
            three_off = False
            if sb_rows is not None:
                # the approved storyboard names each card's text, times and keep flag
                meta = {c.get("id"): c for c in (sb_data.get("cards") or [])}
                cards = []
                for r in sb_rows:
                    info = meta.get(r["id"])
                    if not info or not r["keep"]:
                        continue
                    cards.append({"type": info.get("type") or r["kind"], "start": r["start"],
                                  "end": r["end"], "text": r["text"],
                                  "kicker": info.get("kicker") or "", "why": info.get("why") or ""})
                if not cards:
                    raise InvalidInput("the storyboard removed every motion card",
                                       fix="keep at least one card row (keep: yes) in the storyboard")
                td_ids = {t.get("id") for t in (sb_data.get("three_d") or [])}
                three_off = any(r["id"] in td_ids and not r["keep"] for r in sb_rows)
            else:
                asr_path = art.get("review") or art.get("asr")
                transcript = read_json(Path(asr_path), {}) if asr_path and Path(asr_path).is_file() else {}
                if not transcript.get("words"):
                    raise InvalidInput("no transcript for the motion cards",
                                       fix="run scripts/asr.py on the cut first")
                plan = read_json((state.get("artifacts") or {}).get("plan"), {}) or {}
                kinds = list((plan.get("graphics") or {}).get("cards") or []) or None
                if kinds and (state.get("artifacts") or {}).get("textbehind"):
                    # the key claim is already a big text plate behind the presenter
                    kinds = [k for k in kinds if k != "key-claim"] or None
                # a source card needs a real source: the credit of the b-roll on screen
                source = None
                broll_art = (state.get("artifacts") or {}).get("broll")
                broll_json = Path(broll_art).with_name("broll.json") if broll_art else None
                if broll_json and broll_json.is_file():
                    first = (read_json(broll_json, {}).get("inserts") or [None])[0]
                    if first:
                        source = (f"\u0938\u094d\u0930\u094b\u0924: {first.get('creator') or 'unknown'} / "
                                  f"{first.get('provider')} \u2014 {first.get('license')}")
                cards = build_cards(transcript, duration, args.title, kinds=kinds, source=source)
                if not cards:
                    raise InvalidInput("the transcript named no beat for a card",
                                       fix="pass --title, or skip --from-transcript")
            font = ("Noto Sans Devanagari"
                    if any("\u0900" <= ch <= "\u097f" for ch in "".join(c["text"] for c in cards))
                    else "Inter")
            from _motion3d import pick_3d, render_card, renderer, overlay_chain  # noqa: E402
            if three_off:
                # the storyboard turned the 3D card off: the card stays flat
                flat, big = list(cards), []
                log("graphics: 3D card is off in the storyboard - flat card only")
            else:
                flat, big = pick_3d(cards)
            three_d = []
            if big and not args.dry_run and renderer(root):
                frames_root = work / "motion3d"
                for i, card in enumerate(big):
                    card_dir = frames_root / f"{i + 1}-{card['type']}"
                    try:
                        marker = render_card(root, card, card_dir, fonts=fonts_dir(root),
                                             width=width, height=height, fps=30)
                        three_d.append({"card": card, "frames_dir": str(card_dir), "marker": marker})
                        log(f"motion3d: rendered {card['type']} in {marker.get('render_ms')} ms, "
                            f"{marker.get('frames')} frames")
                    except Exception as exc:  # noqa: BLE001 - a failed render keeps the flat card
                        log(f"WARN motion3d: {card['type']} fell back to a flat card: {exc}")
                        flat.append(card)
                flat.sort(key=lambda c: c["start"])
            elif big:
                # no node, no renderer script or no local packages: the run keeps going
                log("motion3d: renderer not available (node, motion3d/render.mjs or node_modules "
                    "missing) - skipped, flat cards only")
                flat = list(cards)
                big = []
            card_ass = work / "motion-cards.ass"
            card_ass.write_text(cards_ass(flat, width, height, font) if flat else "",
                                encoding="utf-8", newline="\n")
            manifest = work / "graphics.json"
            write_json(manifest, {
                "cards": cards, "count": len(cards), "font": font,
                "width": width, "height": height, "duration": duration,
                "ass": str(card_ass) if flat else None, "source": str(path),
                "driven_by": "asr transcript",
                "flat_cards": [c["type"] for c in flat],
                "cards_3d": [{"type": d["card"]["type"], "scene": d["card"]["type"],
                              "start": d["card"]["start"], "end": d["card"]["end"],
                              "marker": d["marker"].get("marker"),
                              "frames_dir": d["frames_dir"], "frames": d["marker"].get("frames"),
                              "fps": d["marker"].get("fps"),
                              "width": d["marker"].get("width"), "height": d["marker"].get("height"),
                              "engine": d["marker"].get("engine"),
                              "revision": d["marker"].get("revision"),
                              "render_ms": d["marker"].get("render_ms")} for d in three_d],
                "renderer": (f"three.js {three_d[0]['marker'].get('revision')}" if three_d
                             else "unavailable"),
                "three_d_off": bool(sb_rows is not None and three_off),
            })
            out_path = Path(args.out) if args.out else work / "graphics.mp4"
            subs = f"subtitles={filter_path(card_ass)}:fontsdir={filter_path(fonts_dir(root))}"
            cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path)]
            if three_d:
                inputs, graph, label = overlay_chain(three_d, base=("v0" if flat else "0:v"))
                parts = ([f"[0:v]{subs}[v0]"] if flat else []) + [graph]
                cmd += inputs + ["-filter_complex", ";".join(parts), "-map", f"[{label}]", "-map", "0:a?",
                                 *encoder_args(dev["encoder"], 20), "-c:a", "copy",
                                 "-movflags", "+faststart", str(out_path)]
            else:
                cmd += ["-vf", subs, *encoder_args(dev["encoder"], 20),
                        "-c:a", "copy", "-movflags", "+faststart", str(out_path)]
            run_cmd(cmd, dry_run=args.dry_run, timeout=7200, check=not args.dry_run)
            if not args.dry_run:
                record_stage(root, state, "graphics", out_path, cards=len(cards),
                             manifest=str(manifest))
            durations = [round(c["end"] - c["start"], 2) for c in cards]
            run.add_check("motion_cards", "pass" if 1 <= len(cards) <= 3 else "fail", len(cards),
                          "1 to 3 cards")
            run.add_check("motion_length", "pass" if all(1.4 <= d <= 3.1 for d in durations)
                          else "fail", durations, "each 1.5-3 s")
            run.add_check("motion_3d", "pass" if three_d else "warn",
                          [f"{d['card']['type']} {d['marker'].get('render_ms')}ms" for d in three_d]
                          or "renderer not available, flat cards only",
                          "each 3D card rendered locally with three.js")
            run.ok(output=str(out_path), artifacts=[str(out_path), str(card_ass), str(manifest)],
                   next_cmd=f'python scripts/audio.py "{out_path}" --json')
            if not args.json:
                print(f"motion cards: {[(c['type'], c['start']) for c in cards]} "
                      f"3D: {[d['card']['type'] for d in three_d]} -> {out_path}")
            return 0

        if args.lower_third:
            name, _, role = args.lower_third.partition("/")
            ass = work / "lower-third.ass"
            ass.write_text(lower_third_ass(name.strip(), role.strip(), width, height,
                                           args.start, args.start + args.duration_on_screen),
                           encoding="utf-8", newline="\n")
            vf_parts.append(f"subtitles={filter_path(ass)}:fontsdir={filter_path(fonts_dir(root))}")

        if args.chapter_card:
            ass = work / "chapter.ass"
            ass.write_text(lower_third_ass(args.chapter_card, "", width, height, 0.0, 1.6),
                           encoding="utf-8", newline="\n")
            vf_parts.append(f"subtitles={filter_path(ass)}:fontsdir={filter_path(fonts_dir(root))}")

        if args.progress_bar:
            vf_parts.append(progress_filter(duration))

        logo = None
        if args.logo:
            logo = expand_inputs([args.logo])[0]
            inputs += ["-i", str(logo)]

        if not vf_parts and not logo:
            raise InvalidInput("nothing to draw",
                               fix="pass --lower-third, --logo, --progress-bar or --chapter-card")

        out_path = Path(args.out) if args.out else work / "graphics.mp4"
        vf = ",".join(vf_parts) or "null"
        cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(path), *inputs]
        if logo is not None:
            pos = {"top-left": "24:24", "top-right": "W-w-24:24",
                   "bottom-left": "24:H-h-24", "bottom-right": "W-w-24:H-h-24"}[args.logo_pos]
            fc = (f"[0:v]{vf}[base];[1:v]scale=-1:{max(height // 8, 48)}[lg];"
                  f"[base][lg]overlay={pos}[out]")
            cmd += ["-filter_complex", fc, "-map", "[out]", "-map", "0:a?"]
        else:
            cmd += ["-vf", vf]
        cmd += [*encoder_args(dev["encoder"], 20), "-c:a", "copy",
                "-movflags", "+faststart", str(out_path)]
        run_cmd(cmd, dry_run=args.dry_run, timeout=7200, check=not args.dry_run)

        sidecar = work / "graphics.json"
        write_json(sidecar, {"lower_third": args.lower_third, "logo": args.logo,
                             "progress_bar": args.progress_bar, "chapter_card": args.chapter_card})
        if not args.dry_run:
            state = ensure_edit(root)
            record_stage(root, state, "graphics", out_path)
        run.add_check("graphics", "pass", len(vf_parts), ">= 1 element")
        run.ok(output=str(out_path), artifacts=[str(out_path)], next_cmd="python scripts/check.py <out>")
        if not args.json:
            print(f"graphics: {', '.join(vf_parts)} -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
