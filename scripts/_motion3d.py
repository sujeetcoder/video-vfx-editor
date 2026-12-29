"""3D motion graphics: one card rendered with three.js on a headless WebGL
context (local Node, no browser, no cloud), then overlaid with FFmpeg.

The renderer lives in motion3d/render.mjs. It writes RGBA PNG frames and a
marker.json next to them. When node or the packages are missing the caller
keeps the old flat ASS cards and logs one clear line.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

from _guard import heavy_step
from _paths import log

# every scene type that has its own three.js layout (old profile names map too)
CARDS_3D = ("stat-card", "phrase", "diagram", "source-card", "icon", "end-card",
            "key-claim", "stat-callout")
MAX_3D = 6
SCENE_ALIAS = {"key-claim": "phrase", "stat-callout": "stat-card", "lower-third": "phrase"}
SCENE_NAMES = ("stat-card", "phrase", "diagram", "source-card", "icon", "end-card")
DEPS = ("three", "webgl-raub", "glfw-raub", "@napi-rs/canvas")
RENDER_TIMEOUT = 600


def renderer(root, node=None):
    """Return the renderer paths when node and the local packages exist.

    The renderer and `node_modules` usually live in the skill folder, while a
    run's project folder can be anywhere. Look in the project first, then in
    the skill folder that holds these scripts.
    """
    skill = Path(__file__).resolve().parents[1]
    script = None
    for base in (Path(root), skill):
        cand = base / "motion3d" / "render.mjs"
        if cand.is_file():
            script = cand
            break
    node_bin = node or shutil.which("node")
    if not node_bin or script is None:
        return None
    for base in (Path(root), skill):
        modules = base / "node_modules"
        if all((modules / d).is_dir() for d in DEPS):
            return {"node": node_bin, "script": str(script), "modules": str(modules)}
    return None


def pick_3d(cards: list) -> tuple[list, list]:
    """Split cards into (flat ASS cards, 3D cards). Never the same card twice."""
    flat, big = [], []
    for card in cards:
        if card.get("type") in CARDS_3D and len(big) < MAX_3D:
            big.append(card)
        else:
            flat.append(card)
    return flat, big


@heavy_step("three.js")
def render_card(root, card: dict, out_dir: Path, fonts: str | None = None,
                width: int = 1920, height: int = 1080, fps: int = 30,
                face_box: str | None = None) -> dict:
    """Render one card to a PNG sequence. Returns the marker from the renderer."""
    paths = renderer(root)
    if not paths:
        raise RuntimeError("3D renderer is not available")
    duration = round(max(0.5, float(card["end"]) - float(card["start"])), 3)
    typ = str(card.get("scene") or card.get("type") or "phrase")
    scene = SCENE_ALIAS.get(typ, typ)
    if scene not in SCENE_NAMES:
        scene = "phrase"
    detail = card.get("detail") if isinstance(card.get("detail"), dict) else {}
    layout = str(card.get("placement") or "")
    if layout not in ("full", "inset"):
        layout = "full" if scene in ("stat-card", "end-card") else "inset"
    kicker = str(card.get("kicker") or detail.get("kicker") or "")
    if scene == "end-card" and not kicker:
        kicker = "धन्यवाद"
    cmd = [paths["node"], paths["script"],
           "--scene", scene, "--layout", layout,
           "--text", str(card.get("text") or detail.get("text") or ""),
           "--kicker", kicker,
           "--label", str(card.get("label") or detail.get("label") or ""),
           "--a", str(detail.get("a") or card.get("a") or ""),
           "--b", str(detail.get("b") or card.get("b") or ""),
           "--steps", "|".join(str(x) for x in (detail.get("steps") or card.get("steps") or []) if str(x).strip()),
           "--icon", str(detail.get("icon") or card.get("icon") or "question"),
           "--duration", str(duration), "--fps", str(fps),
           "--width", str(width), "--height", str(height),
           "--out", str(out_dir), "--json"]
    # full-screen cards reserve the bottom caption band (transparent), so the
    # captions burned into the picture are never hidden by a card
    if layout == "full":
        band_frac = 0.72 if width > height else 0.78
        reserve = height - int(round(height * band_frac))
        if reserve > 0:
            cmd += ["--reserve-bottom", str(reserve)]
    if face_box:
        cmd += ["--face", str(face_box)]
    # local icon set first, then Kenney; built-in shapes stay when both are missing
    icon_local = None
    if scene == "icon":
        try:
            from _icons import resolve as resolve_icon  # noqa: E402 - optional local pack
            icon_local = resolve_icon(root, str(detail.get("icon") or card.get("icon") or "question"))
        except Exception as exc:  # noqa: BLE001 - the renderer has its own shapes
            log(f"WARN icons: {exc}")
            icon_local = None
        if icon_local:
            cmd += ["--icon-svg", icon_local["path"], "--icon-set", icon_local["set"],
                    "--icon-name", icon_local["name"]]
    if fonts:
        cmd += ["--fonts", str(fonts)]
    started = time.time()
    done = subprocess.run(cmd, cwd=str(Path(paths["script"]).parent.parent),
                          capture_output=True, text=True, timeout=RENDER_TIMEOUT)
    if done.returncode != 0:
        raise RuntimeError(f"3D render failed: {(done.stderr or done.stdout)[-400:]}")
    marker = json.loads((done.stdout or "").strip().splitlines()[-1])
    marker["wall_ms"] = int((time.time() - started) * 1000)
    marker["frames_dir"] = str(out_dir)
    if icon_local:
        marker["icon_set"] = icon_local["set"]
        marker["icon_name"] = icon_local["name"]
        marker["icon_source"] = icon_local["source"]
        marker["icon_license"] = icon_local.get("license")
        marker["icon_file"] = icon_local["path"]
    return marker


def overlay_chain(three_d: list, base: str = "0:v", first_input: int = 1) -> tuple[list, str, str]:
    """FFmpeg inputs + filter graph that lays each PNG sequence on the picture.

    Each card is one extra input (`-framerate 30 -start_number 1 -i %04d.png`).
    Its timeline is shifted to the card start, and enabled only inside the
    card window, on top of the finished picture and its flat cards.
    """
    inputs, chain = [], []
    label = base
    for i, item in enumerate(three_d):
        card, frames_dir = item["card"], item["frames_dir"]
        inputs += ["-framerate", "30", "-start_number", "1", "-i", f"{frames_dir}/%04d.png"]
        start, end = float(card["start"]), float(card["end"])
        src = f"[{first_input + i}:v]"
        shifted = f"[g{i}]"
        chain.append(f"{src}format=rgba,setpts=PTS-STARTPTS+{start:.3f}/TB{shifted}")
        nxt = f"[b{i}]"
        chain.append(f"[{label}]{shifted}overlay=0:0:enable='between(t,{start:.3f},{end:.3f})'"
                     f":format=auto:shortest=0{nxt}")
        label = f"b{i}"
    return inputs, ";".join(chain), label


@heavy_step("image")
def frame_stats(png: Path, safe: dict) -> dict:
    """Prove a rendered frame is visible and inside the safe area (RGBA PNG)."""
    import cv2  # local import: only the gate needs it
    img = cv2.imread(str(png), cv2.IMREAD_UNCHANGED)
    if img is None:
        return {"ok": False, "reason": "frame unreadable"}
    if img.ndim != 3 or img.shape[2] != 4:
        return {"ok": False, "reason": "no alpha channel"}
    h, w = img.shape[:2]
    alpha = img[:, :, 3]
    mask = alpha > 8
    px = int(mask.sum())
    share = round(px / float(w * h), 4)
    visible = px >= int(w * h * 0.01)
    ys, xs = mask.nonzero()
    bbox = None
    inside = False
    if px:
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
        bbox = [x0, y0, x1, y1]
        inside = (x0 >= safe["side"] and x1 <= w - safe["side"]
                  and y0 >= safe["top"] and y1 <= h - safe["bottom"])
    return {"ok": bool(visible and inside), "alpha_px": px, "coverage": share,
            "visible": visible, "inside_safe": inside, "bbox": bbox,
            "width": w, "height": h,
            "reason": None if (visible and inside) else
            ("blank frame" if not visible else "outside the safe area")}


def frame_path(frames_dir: Path, marker: dict, which: str = "peak") -> Path | None:
    """The frame that shows the card best: the middle of the timeline."""
    frames = int(marker.get("frames") or 0)
    if not frames:
        return None
    idx = max(1, min(frames, frames // 2 if which == "peak" else frames))
    path = Path(frames_dir) / f"{idx:04d}.png"
    return path if path.is_file() else None
