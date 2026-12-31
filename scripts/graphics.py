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
from _paths import (edit_dir, ensure_edit, expand_inputs, ffmpeg_bin, ffprobe_json, filter_path,  # noqa: E402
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
    parser.add_argument("--no-graphics", action="store_true", help="skip motion cards for this run")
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
        plan_path = state.get("artifacts", {}).get("plan")
        plan = read_json(plan_path, {}) if plan_path and Path(plan_path).is_file() else {}
        if args.no_graphics or (plan.get("graphics") or {}).get("enabled") is False:
            sidecar = work / "graphics.json"
            if not args.dry_run:
                write_json(sidecar, {"disabled": True, "skipped": True,
                                     "reason": "graphics off (user/profile choice)", "cards": []})
                record_stage(root, state, "graphics", path, skipped=True, manifest=str(sidecar))
            run.add_check("motion_graphics", "pass", "skipped", "graphics off (user/profile choice)")
            run.ok(output=str(path), artifacts=[str(path), str(sidecar)],
                   next_cmd=f'python scripts/audio.py "{path}" --json')
            if not args.json:
                print("graphics skipped (off by choice)")
            return 0
        def skip_no_cards(reason: str) -> int:
            """No card fits this short clip: pass the captioned video through."""
            sidecar = work / "graphics.json"
            if not args.dry_run:
                write_json(sidecar, {"skipped": True, "reason": reason, "cards": []})
                record_stage(root, state, "graphics", path, skipped=True, manifest=str(sidecar))
            run.add_check("motion_graphics", "pass", {"skipped": True, "reason": reason},
                          "three.js scenes driven by the transcript, or skipped when none fits")
            run.ok(output=str(path), artifacts=[str(path), str(sidecar)],
                   next_cmd=f'python scripts/audio.py "{path}" --json')
            if not args.json:
                print(f"graphics skipped: {reason}")
            return 0
        vf_parts, inputs = [], []

        if args.from_transcript:
            from _motioncards import cards_ass  # noqa: E402 - small, local
            from _storyboard import load_storyboard  # noqa: E402 - local helper
            from _scenes import scene_plan, broll_summary  # noqa: E402 - scene picker
            art = state.get("artifacts") or {}
            plan = read_json(art.get("plan"), {}) if art.get("plan") else {}
            sb_rows, sb_data = load_storyboard(root, state)
            three_off = False
            picked = None
            inserts, requested = broll_summary(state, plan)
            if sb_rows is not None:
                # the approved storyboard names each scene's text, times, layout and keep flag
                meta = {c.get("id"): c for c in (sb_data.get("cards") or [])}
                cards = []
                log_rows = []
                for r in sb_rows:
                    info = meta.get(r["id"])
                    if not info or not r["keep"]:
                        continue
                    card = dict(info)
                    card.update({"type": info.get("type") or r["kind"], "start": r["start"],
                                 "end": r["end"], "text": r["text"],
                                 "kicker": info.get("kicker") or "",
                                 "why": info.get("why") or info.get("reason") or ""})
                    if not card.get("placement"):
                        card["placement"] = "inset" if card["type"] == "source-card" else "full"
                    from _numbers import normalize_card  # noqa: E402 - display digits
                    card = normalize_card(card)
                    cards.append(card)
                    log_rows.append({"type": card["type"], "start": card["start"], "end": card["end"],
                                     "placement": card["placement"], "sentence": card.get("sentence"),
                                     "reason": card.get("reason") or card.get("why"),
                                     "text": card["text"], "kicker": card["kicker"],
                                     "detail": card.get("detail") or {}, "trace": card.get("trace")})
                if not cards:
                    return skip_no_cards("no motion card in this clip (storyboard kept none)")
                td_ids = {t.get("id") for t in (sb_data.get("three_d") or [])}
                three_off = any(r["id"] in td_ids and not r["keep"] for r in sb_rows)
                picked = {"log": sb_data.get("scene_log") or log_rows,
                          "coverage_pct": sb_data.get("coverage_pct"),
                          "coverage_limit_pct": sb_data.get("coverage_limit_pct", 20.0),
                          "empty_broll_slots": sb_data.get("empty_broll_slots", 0),
                          "empty_slot_required": sb_data.get("empty_slot_required", 1),
                          "profile_limit_s": sb_data.get("profile_limit_s", 5.0),
                          "broll_requested": sb_data.get("broll_requested", requested),
                          "broll_found": sb_data.get("broll_found", len(inserts))}
            else:
                asr_path = art.get("review") or art.get("asr")
                transcript = read_json(Path(asr_path), {}) if asr_path and Path(asr_path).is_file() else {}
                if not transcript.get("words"):
                    raise InvalidInput("no transcript for the motion cards",
                                       fix="run scripts/asr.py on the cut first")
                prof = (plan.get("profile") or {}).get("numbers") or {}
                picked = scene_plan(transcript, duration, args.title, profile=prof, plan=plan,
                                    broll_inserts=inserts, broll_requested=requested)
                cards = picked["scenes"]
                try:
                    from _numbers import normalize_card
                    cards = [normalize_card(c) for c in cards]
                except Exception:  # noqa: BLE001 - display numbering is optional here
                    pass
                if not cards:
                    return skip_no_cards("no motion card in this clip (transcript named no beat)")
                for card in cards:
                    log(f"scene {card['type']} [{card['placement']}] {card['start']:.2f}-{card['end']:.2f}s: "
                        f"{card['reason']}")
            # display text: repair any known ASR misspelling and drop garbled
            # tokens before a card is rendered and before the trust gate reads it
            try:
                import _textclean as _tc  # noqa: E402 - local module
                terms, fixes = _tc.glossary_terms_from_dir(edit_dir(root))
                for card in cards:
                    for key in ("text", "kicker"):
                        if isinstance(card.get(key), str):
                            card[key] = _tc.sanitize_text(card[key], terms, fixes)
                    det = card.get("detail")
                    if isinstance(det, dict):
                        for key in ("text", "kicker", "label", "value", "raw", "a", "b"):
                            if isinstance(det.get(key), str):
                                det[key] = _tc.sanitize_text(det[key], terms, fixes)
                        if isinstance(det.get("steps"), list):
                            det["steps"] = [_tc.sanitize_text(str(s), terms, fixes) for s in det["steps"]]
            except Exception as exc:  # noqa: BLE001 - cleanup must not stop the render
                log(f"WARN motion3d: card text cleanup skipped: {exc}")
            # an end card holds to the last video frame (the storyboard runs on
            # a slightly shorter pre-transition duration, so clamp to the real one)
            for card in cards:
                if card.get("type") == "end-card":
                    card["end"] = round(max(float(card.get("end") or 0), duration), 3)
                    card["duration"] = round(float(card["end"]) - float(card.get("start") or 0), 3)
            font = ("Noto Sans Devanagari"
                    if any("\u0900" <= ch <= "\u097f" for ch in "".join(c["text"] for c in cards))
                    else "Inter")
            from _motion3d import pick_3d, render_card, renderer, overlay_chain  # noqa: E402
            from _motioncards import flat_card_boxes  # noqa: E402
            # face boxes from the caption stage: an inset card must stay clear of the face
            face_boxes = []
            try:
                cap_side = ((state.get("stages") or {}).get("caption") or {}).get("sidecar")
                if not cap_side or not Path(cap_side).is_file():
                    cap_side = art.get("captions")
                if cap_side and Path(cap_side).is_file():
                    face_boxes = read_json(Path(cap_side), {}).get("face_boxes") or []
            except Exception as exc:  # noqa: BLE001 - no face boxes: no face adjustment
                log(f"WARN motion3d: face boxes unreadable: {str(exc)[:120]}")
                face_boxes = []

            def face_box_for(card: dict) -> str | None:
                s0, e0 = float(card.get("start", 0)), float(card.get("end", 0))
                hit = [b for b in face_boxes if s0 - 2.0 <= float(b.get("t", -99)) <= e0 + 2.0]
                if not hit:
                    return None
                x0 = min(float(b["x"]) for b in hit)
                y0 = min(float(b["y"]) for b in hit)
                x1 = max(float(b["x"]) + float(b["w"]) for b in hit)
                y1 = max(float(b["y"]) + float(b["h"]) for b in hit)
                return f"{int(x0)},{int(y0)},{int(x1 - x0)},{int(y1 - y0)}"

            icon_sets = {}
            try:
                from _icons import ensure_local  # noqa: E402 - optional local packs
                icon_sets = ensure_local(root)
            except Exception as exc:  # noqa: BLE001 - icons never stop the graphics stage
                log(f"WARN icons: local sets skipped: {str(exc)[:140]}")
            # a "behind" card was already rendered and composited behind the
            # presenter by the textbehind stage (before captions): do not draw it again
            behind_entries = []
            tb_stage = (state.get("stages") or {}).get("textbehind") or {}
            tb_side = tb_stage.get("sidecar") or tb_stage.get("manifest")
            tb_data = read_json(Path(tb_side), {}) if tb_side and Path(tb_side).is_file() else {}
            behind_done = None
            if isinstance(tb_data.get("behind_card"), dict) and tb_data.get("marker"):
                bc = dict(tb_data["behind_card"])
                bc["placement"] = "behind"
                behind_done = bc
                behind_entries.append({"card": bc, "frames_dir": tb_data.get("frames_dir"),
                                       "marker": tb_data.get("marker"), "behind": True})
            render_cards = []
            for c in cards:
                if c.get("placement") == "behind":
                    if (behind_done and c.get("type") == behind_done.get("type")
                            and abs(float(c.get("start", 0)) - float(behind_done.get("start", -99))) < 0.05):
                        continue
                    c["placement"] = "full"
                    c["placement_reason"] = "full-screen beat (no presenter mask for a behind card)"
                render_cards.append(c)
            if three_off:
                # the storyboard turned the 3D card off: the card stays flat
                flat, big = list(render_cards), []
                log("graphics: 3D card is off in the storyboard - flat card only")
            else:
                flat, big = pick_3d(render_cards)
            three_d = []
            if big and not args.dry_run and renderer(root):
                frames_root = work / "motion3d"
                for i, card in enumerate(big):
                    card_dir = frames_root / f"{i + 1}-{card['type']}-{card.get('placement', 'inset')}"
                    try:
                        fb = face_box_for(card) if str(card.get("placement") or "") == "inset" else None
                        marker = render_card(root, card, card_dir, fonts=fonts_dir(root),
                                             width=width, height=height, fps=30, face_box=fb)
                        three_d.append({"card": card, "frames_dir": str(card_dir), "marker": marker})
                        log(f"motion3d: rendered {card['type']} [{card.get('placement', 'inset')}] "
                            f"in {marker.get('render_ms')} ms, {marker.get('frames')} frames")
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
            from _scenes import scene_relevance  # noqa: E402 - local helper
            relevance = scene_relevance(cards)
            all_three = behind_entries + three_d
            card_ass = work / "motion-cards.ass"
            card_ass.write_text(cards_ass(flat, width, height, font) if flat else "",
                                encoding="utf-8", newline="\n")
            manifest = work / "graphics.json"
            content_scenes = [c for c in cards if c.get("type") not in ("end-card", "lower-third")]
            coverage_s = round(sum(float(c["end"]) - float(c["start"]) for c in cards), 2)
            coverage_pct = round(coverage_s / duration * 100.0, 2) if duration else 0.0
            limit_s = float(picked.get("profile_limit_s") or 5.0)
            empty_slots = int(picked.get("empty_broll_slots") or 0)
            need_scenes = max(int(picked.get("empty_slot_required") or 1),
                              2 if empty_slots else 1)
            write_json(manifest, {
                "cards": cards, "count": len(cards), "font": font,
                "width": width, "height": height, "duration": duration,
                "ass": str(card_ass) if flat else None, "source": str(path),
                "driven_by": "asr transcript",
                "flat_cards": [c["type"] for c in flat],
                "flat_boxes": flat_card_boxes(flat, width, height),
                "relevance": relevance,
                "scenes": picked.get("log") or [],
                "content_scene_count": len(content_scenes),
                "required_scene_count": need_scenes,
                "coverage_s": coverage_s, "coverage_pct": coverage_pct,
                "coverage_limit_pct": float(picked.get("coverage_limit_pct") or 20.0),
                "profile_limit_s": limit_s,
                "empty_broll_slots": empty_slots,
                "broll_requested": int(picked.get("broll_requested") or 0),
                "broll_found": int(picked.get("broll_found") or 0),
                "cards_3d": [{"type": d["card"]["type"],
                              "scene": d["marker"].get("scene") or d["card"].get("scene") or d["card"]["type"],
                              "placement": d["card"].get("placement"),
                              "layout": d["marker"].get("layout"),
                              "start": d["card"]["start"], "end": d["card"]["end"],
                              "duration": round(float(d["card"]["end"]) - float(d["card"]["start"]), 2),
                              "text": d["card"].get("text") or "",
                              "kicker": d["card"].get("kicker") or "",
                              "sentence": d["card"].get("sentence") or "",
                              "sentence_s": d["card"].get("sentence_s"),
                              "sentence_e": d["card"].get("sentence_e"),
                              "word_range": d["card"].get("word_range"),
                              "trace": d["card"].get("trace") or {},
                              "detail": d["card"].get("detail") or {},
                              "reason": d["card"].get("reason") or d["card"].get("why") or "",
                              "marker": d["marker"].get("marker"),
                              "frames_dir": d["frames_dir"], "frames": d["marker"].get("frames"),
                              "fps": d["marker"].get("fps"),
                              "width": d["marker"].get("width"), "height": d["marker"].get("height"),
                              "engine": d["marker"].get("engine"),
                              "revision": d["marker"].get("revision"),
                              "render_ms": d["marker"].get("render_ms"),
                              "icon": d["card"].get("icon") or (d["card"].get("detail") or {}).get("icon"),
                              "icon_set": d["marker"].get("icon_set"),
                              "icon_name": d["marker"].get("icon_name"),
                              "icon_source": d["marker"].get("icon_source"),
                              "icon_license": d["marker"].get("icon_license"),
                              "icon_file": d["marker"].get("icon_file"),
                              "safe": d["marker"].get("safe"),
                              "reserve_bottom": d["marker"].get("reserve_bottom"),
                              "placement": ("behind" if d.get("behind")
                                            else d["marker"].get("placement")),
                              "layout": ("behind" if d.get("behind")
                                         else d["marker"].get("layout")),
                              "source_layout": d["marker"].get("source_layout"),
                              "first_frame": d["marker"].get("first_frame"),
                              "animation": d["marker"].get("animation"),
                              "behind_presenter": bool(d.get("behind"))} for d in all_three],
                "icon_sets": icon_sets,
                "renderer": (f"three.js {all_three[0]['marker'].get('revision')}" if all_three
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
            traced = all(bool(c.get("sentence")) and bool(c.get("trace")) for c in cards)
            run.add_check("motion_scene_count",
                          "pass" if len(content_scenes) >= need_scenes else "fail",
                          {"content": len(content_scenes), "required": need_scenes,
                           "empty_broll_slots": empty_slots},
                          ">= 2 content scenes when b-roll slots stayed empty")
            run.add_check("motion_length", "pass" if all(3.0 - 1e-6 <= d <= limit_s + 1e-6 for d in durations)
                          else "fail", durations, f"each 3-5 s and <= profile limit {limit_s:g} s")
            run.add_check("motion_coverage", "pass" if coverage_pct <= 20.0 + 1e-6 else "fail",
                          coverage_pct, "<= 20% of the video")
            run.add_check("motion_traced", "pass" if traced else "fail", len(cards),
                          "every graphic traced to a transcript sentence")
            run.add_check("motion_relevance", "pass" if relevance.get("ok") else "fail",
                          relevance, "every card type has its cue and its text comes from the sentence")
            three_d_sets = sorted({d["marker"].get("icon_set") or d["marker"].get("icon_source")
                                   for d in three_d if d["card"]["type"] == "icon"}
                                  - {None})
            run.add_check("motion_3d", "pass" if len(three_d) == len(big) else "fail",
                          [f"{d['card']['type']} {d['marker'].get('render_ms')}ms" for d in three_d]
                          or "renderer not available, flat cards only",
                          "each chosen scene rendered locally with three.js")
            run.add_check("icon_set", "pass" if (not three_d or not any(
                d["card"]["type"] == "icon" for d in three_d) or three_d_sets) else "warn",
                          three_d_sets or sorted((icon_sets or {}).get("sets") or {}) or "built-in shapes",
                          "icon layout uses a local icon set (Iconify local copy, then Kenney CC0)")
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
