#!/usr/bin/env python3
"""Storyboard stage: analysis only -> edit/work/storyboard/storyboard.txt.

Runs after the transcript and audio plan exist. It searches and picks b-roll
(no picture render), builds the motion card text and the 3D card choice, and
writes a plain-text storyboard he can edit in Notepad. Nothing is burned or
rendered here. `python scripts/forge.py render --json` reads the storyboard.

    python scripts/storyboard.py --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import InvalidInput, add_common, log, stage  # noqa: E402
from _paths import (ensure_edit, ffprobe_json, project_root, read_json, record_stage,  # noqa: E402
                    work_dir, write_json)
from _storyboard import format_row, header  # noqa: E402
from _scenes import scene_plan  # noqa: E402
from _motion3d import pick_3d  # noqa: E402
from broll import analyze_picks  # noqa: E402

DIR_NAME = "storyboard"
TEXT_NAME = "storyboard.txt"
DATA_NAME = "storyboard-data.json"


def sidecar_for(artifact: str | None, name: str) -> Path | None:
    if not artifact:
        return None
    p = Path(artifact)
    for cand in (p.with_name(name), p.with_suffix(".json")):
        if cand.is_file():
            return cand
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Write the storyboard (edit plan) for approval")
    add_common(parser)
    args = parser.parse_args(argv)
    root = project_root(args.project)

    with stage("storyboard", args) as run:
        run.device = "cpu"
        state = ensure_edit(root)
        art = state.get("artifacts") or {}
        plan = read_json(art.get("plan"), {}) if art.get("plan") else {}
        if not plan:
            raise InvalidInput("no plan for the storyboard",
                               fix="run: python scripts/forge.py plan --json  (or plan.py first)")
        words_path = art.get("asr")
        transcript = read_json(words_path, {}) if words_path and Path(words_path).is_file() else {}
        if not transcript.get("words"):
            raise InvalidInput("no transcript for the storyboard",
                               fix="run scripts/asr.py on the cut first")
        trans_path = sidecar_for(art.get("transitions"), "transitions.json")
        transitions = read_json(trans_path, {}) if trans_path else {}
        duration = float(transitions.get("duration_out") or 0.0)
        if not duration and art.get("transitions") and Path(art["transitions"]).is_file():
            info = ffprobe_json(art["transitions"], dry_run=args.dry_run)
            duration = float((info.get("format") or {}).get("duration") or 0.0)
        cut_path = sidecar_for(art.get("cut"), "cut.json")
        cut = read_json(cut_path, {}) if cut_path else {}

        # ---- b-roll search and pick (assets are saved in the data file) --------
        cfg = plan.get("broll") or {}
        count = int(cfg.get("count") or 0)
        picks = analyze_picks(root, plan, transcript, duration, count,
                              topic=cfg.get("query"), dry_run=args.dry_run)
        inserts = picks.get("inserts") or []
        prof = (plan.get("profile") or {}).get("numbers") or {}
        # b-roll never plays under a full or behind card: trim/move the insert
        # window before the cards and the storyboard rows are written
        from _scenes import fit_broll_to_cards  # noqa: E402 - local helper
        inserts = fit_broll_to_cards(transcript, duration, inserts, profile=prof,
                                     plan=plan, broll_requested=count)
        # a source card needs a real source: the credit of the first b-roll pick
        source = None
        if inserts:
            first = inserts[0]
            source = (f"\u0938\u094d\u0930\u094b\u0924: {first.get('creator') or 'unknown'} / "
                      f"{first.get('provider')} \u2014 {first.get('license')}")

        # ---- scene picker: one three.js graphic per line that needs support ---
        picked = scene_plan(transcript, duration, None, profile=prof, plan=plan,
                            broll_inserts=inserts, broll_requested=count,
                            source=source)
        cards = picked["scenes"]
        for card in cards:
            log(f"scene {card['type']} [{card['placement']}] {card['start']:.2f}-{card['end']:.2f}s: "
                f"{card['reason']} | sentence: {card['sentence'][:70]}")
        _, big = pick_3d(cards)
        card_ids = [f"card-{i + 1}" for i in range(len(cards))]
        big_ids = [card_ids[cards.index(c)] for c in big]

        job_txt = " ".join(str(x) for x in [state.get("run_id"), state.get("job") or "edit"] if x)
        rows, lines = [], header(job_txt)
        data = {"schema": 2, "job": state.get("job"), "run_id": state.get("run_id"),
                "duration": round(duration, 3), "cards": [], "three_d": [], "broll": [],
                "broll_requested": count, "broll_found": len(inserts),
                "empty_broll_slots": picked["empty_broll_slots"],
                "empty_slot_required": picked["empty_slot_required"],
                "scene_log": picked["log"], "coverage_pct": picked["coverage_pct"],
                "coverage_limit_pct": picked["coverage_limit_pct"],
                "profile_limit_s": picked["profile_limit_s"],
                "cuts": [], "transitions": [], "sfx": {}, "music": None}

        # captions style (from the profile)
        cap = plan.get("captions") or {}
        wpl = cap.get("words_per_line") or []
        text = (f"style: {cap.get('style', '-')}; words per line: "
                f"{'-'.join(str(x) for x in wpl) or '-'}; position: {cap.get('position', 'bottom')}; "
                f"lang: {cap.get('lang', 'hi')}")
        rows.append(("captions", format_row("captions", None, None, True, "captions", text)))

        # 3D card on/off
        lines.append("[3d card]")
        if big_ids:
            for i, (card, cid) in enumerate(zip(big, big_ids), 1):
                rid = f"3d-{i}"
                data["three_d"].append({"id": rid, "card_id": cid})
                rows.append((rid, format_row(rid, card.get("start"), card.get("end"), True, card.get("type"),
                                             f"3D on with three.js; uses {cid} text; set keep to no to turn it off")))
                lines.append(rows[-1][1])
        else:
            lines.append("# (no 3D card in this edit)")
        lines.append("")

        # motion cards (text is editable)
        lines.append("[motion cards]")
        if cards:
            for cid, card in zip(card_ids, cards):
                data["cards"].append({**card, "id": cid,
                                      "kicker": card.get("kicker") or "",
                                      "why": card.get("why") or card.get("reason") or "",
                                      "text": card.get("text") or ""})
                rows.append((cid, format_row(cid, card.get("start"), card.get("end"), True,
                                             card.get("type") or "card", card.get("text") or "")))
                lines.append(rows[-1][1])
        else:
            lines.append("# (no motion card in this edit)")
        lines.append("")

        # b-roll slots
        lines.append("[b-roll]")
        if inserts:
            for i, ins in enumerate(inserts, 1):
                rid = f"broll-{i}"
                trace = ins.get("search_trace") or []
                query = next((t.get("query") for t in trace if t.get("query")), None) \
                    or ins.get("query") or cfg.get("query") or "-"
                asset = ins.get("title") or Path(str(ins.get("path") or "asset")).name
                where = ins.get("source") or ins.get("path") or "-"
                credit = (f"{ins.get('creator') or 'unknown'} / {ins.get('provider') or 'local'} "
                          f"({ins.get('license') or 'unknown'})")
                text = f"query: {query}; asset: {asset} ({where}); credit: {credit}"
                data["broll"].append({**ins, "id": rid, "query": query})
                rows.append((rid, format_row(rid, ins.get("start"), ins.get("end"), True, "broll", text)))
                lines.append(rows[-1][1])
        else:
            lines.append("# (no b-roll slot in this edit)")
        lines.append("")

        # cuts and punch-ins
        rhythm = cut.get("rhythm") or {}
        marks = rhythm.get("marks") or []
        punch_cfg = (plan.get("cut") or {}).get("punch") or {}
        strength = float(punch_cfg.get("strength") or 1.0)
        lines.append("[cuts and punch-ins]")
        n = 0
        if marks:
            for i, mark in enumerate(marks, 1):
                text = f"shot {i} of {len(marks)}"
                if mark.get("punch"):
                    text += f"; punch-in {strength:g}x on this shot"
                rows.append((f"cut-{i}", format_row(f"cut-{i}", mark.get("start"), mark.get("end"),
                                                     True, "cut", text)))
                lines.append(rows[-1][1])
                data["cuts"].append({"id": f"cut-{i}", "start": mark.get("start"), "end": mark.get("end")})
                if mark.get("punch"):
                    n += 1
                    rows.append((f"punch-{n}", format_row(f"punch-{n}", mark.get("start"), mark.get("end"),
                                                           True, "punch-in", f"scale {strength:g}x on the join")))
                    lines.append(rows[-1][1])
        else:
            rows.append(("cut-1", format_row("cut-1", 0.0, duration, True, "cut",
                                             f"one shot of {duration:.2f}s")))
            lines.append(rows[-1][1])
        lines.append("")

        # transitions
        lines.append("[transitions]")
        used = [c for c in (transitions.get("cuts") or []) if c.get("used")]
        for i, c in enumerate(used, 1):
            rid = f"tr-{i}"
            t0 = float(c.get("out_time") or c.get("time") or 0.0)
            length = float(c.get("length") or 0.0)
            text = f"{c.get('type') or 'transition'} {length:g}s; {c.get('reason') or ''}".strip()
            rows.append((rid, format_row(rid, t0, t0 + length, True, str(c.get("type") or "transition"), text)))
            lines.append(rows[-1][1])
            data["transitions"].append({"id": rid, "time": t0, "length": length, "type": c.get("type")})
        if not used:
            lines.append("# (no transition in this edit)")
        lines.append("")

        # sound: music and SFX plan
        lines.append("[sound]")
        audio = plan.get("audio") or {}
        music = audio.get("music")
        generated = bool(audio.get("music_enabled")) and not music
        data["music"] = music or ("generated ambient bed (local)" if generated else None)
        if music:
            mtext = f"on: {music}"
        elif generated:
            mtext = (f"on: generated ambient bed (local, Python), {float(audio.get('music_db') or -20.0):.0f} dB "
                     "under the voice, ducks with speech; set keep to no to leave it out")
        else:
            mtext = "off (profile has no music bed; set music true in the profile)"
        rows.append(("music", format_row("music", None, None, True, "music", mtext)))
        lines.append(rows[-1][1])
        sfx_path = art.get("sfx")
        sfx_data = read_json(sfx_path, {}) if sfx_path and Path(sfx_path).is_file() else {}
        n_sfx = len(sfx_data.get("placements") or [])
        data["sfx"] = {"count": n_sfx, "plan": str(sfx_path) if sfx_path else None}
        rows.append(("sfx", format_row("sfx", None, None, True, "sfx",
                                       f"{n_sfx} effect(s) planned; set keep to no to leave them out")))
        lines.append(rows[-1][1])

        work = work_dir(root, DIR_NAME)
        sb_path = work / TEXT_NAME
        data_path = work / DATA_NAME
        if not args.dry_run:
            sb_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
            write_json(data_path, data)
            state = ensure_edit(root)
            record_stage(root, state, "storyboard", sb_path, data=str(data_path),
                         rows=len(rows), broll=len(inserts), cards=len(cards), three_d=len(big_ids),
                         sfx=n_sfx, transitions=len(used))
        log(f"storyboard: {len(rows)} row(s) -> {sb_path}")
        log("storyboard: edit it in Notepad, then run: python scripts/forge.py captions --json")
        run.ok(output=str(sb_path), artifacts=[str(sb_path), str(data_path)],
               next_cmd="python scripts/forge.py captions --json")
        if not args.json:
            print(json.dumps({"storyboard": str(sb_path), "rows": len(rows)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
