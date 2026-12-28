"""Local icon sets for the icon layout: offline, no live Iconify API.

Two Iconify icon sets are installed as normal npm packages
(`@iconify-json/lucide` and `@iconify-json/mdi`). Their SVG bodies are copied
into the project's own asset folder once (`edit/library/icons/<set>/`), with a
`source.json` that records the set name, package, license and icon count. The
icon layout reads only those local SVGs.

No request goes to api.iconify.design. When the npm package is missing and npm
cannot fetch it (offline), the local sets are skipped with one warning and the
renderer keeps its built-in 3D symbols. Kenney's CC0 icon pack is the second
local fallback (scripts/kenney.py).

    python scripts/icons.py ensure --json
    python scripts/icons.py resolve alert --json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _contract import add_common, log, stage  # noqa: E402
from _paths import ensure_edit, project_root, read_json, write_json  # noqa: E402

# Local sets we install and use, in order of preference.
ICON_SETS = {
    "lucide": {"package": "@iconify-json/lucide", "license": "ISC", "title": "Lucide"},
    "mdi": {"package": "@iconify-json/mdi", "license": "Apache-2.0", "title": "Material Design Icons"},
}

# Scene icon name -> ordered (set, icon name) candidates. All names are checked
# against the installed set at extract time; the first one present wins.
ICON_MAP = {
    "alert": [("lucide", "circle-exclamation-point"), ("lucide", "circle-alert"),
              ("lucide", "triangle-alert"), ("mdi", "alert")],
    "check": [("lucide", "circle-check"), ("lucide", "circle-check-big"), ("mdi", "check-circle"),
              ("mdi", "check")],
    "clock": [("lucide", "clock"), ("mdi", "clock")],
    "shield": [("lucide", "shield-check"), ("lucide", "shield"), ("mdi", "shield-check")],
    "rupee": [("lucide", "indian-rupee"), ("mdi", "currency-inr")],
    "question": [("lucide", "circle-question-mark"), ("lucide", "message-circle-question-mark"),
                 ("mdi", "help-circle"), ("mdi", "help")],
    "idea": [("lucide", "lightbulb"), ("mdi", "lightbulb")],
}
DEFAULT_SET = "lucide"
NEEDED_EXTRA = ("triangle-alert", "alert-triangle", "shield-alert", "circle-help", "badge-alert",
                "badge-check", "lightbulb", "message-circle-question", "circle-question")


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def local_dir(root, set_name: str) -> Path:
    return Path(root) / "edit" / "library" / "icons" / set_name


def index_path(root) -> Path:
    return Path(root) / "edit" / "library" / "icons" / "index.json"


def _package_dir(root, set_name: str) -> Path | None:
    """Where the npm package lives: project first, then the skill folder."""
    pkg = ICON_SETS[set_name]["package"]
    for base in (Path(root), repo_root()):
        cand = base / "node_modules" / pkg
        if (cand / "icons.json").is_file():
            return cand
    return None


def _svg_from_icon(width: int, height: int, body: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" fill="none">{body}</svg>\n')


def _extract(root, set_name: str, pkg_dir: Path) -> dict | None:
    """Copy every icon body from the local npm package into the project folder."""
    data = read_json(pkg_dir / "icons.json", {}) or {}
    icons = data.get("icons") or {}
    if not icons:
        return None
    width = int(data.get("width") or 24)
    height = int(data.get("height") or 24)
    out_dir = local_dir(root, set_name)
    out_dir.mkdir(parents=True, exist_ok=True)
    # aliases point at another icon's body
    for alias, ref in (data.get("aliases") or {}).items():
        parent = ref.get("parent") if isinstance(ref, dict) else None
        if parent and parent in icons:
            icons = {**icons, alias: icons[parent]}
    # Copy the icons the layout asks for (scene names and their candidates).
    # The whole set stays available in the local npm package for the picker.
    wanted = set()
    for candidates in ICON_MAP.values():
        wanted.update(name for _set, name in candidates)
    wanted.update(NEEDED_EXTRA)
    wanted.update({"alert", "check", "clock", "shield", "help", "warning", "information",
                   "lightbulb", "circle-alert", "triangle-alert", "currency-inr"})
    selected = [n for n in sorted(wanted) if n in icons] or sorted(icons)[:40]
    count = 0
    for name in selected:
        icon = icons.get(name) or {}
        body = icon.get("body")
        if not body:
            continue
        w = int(icon.get("width") or width)
        h = int(icon.get("height") or height)
        (out_dir / f"{name}.svg").write_text(_svg_from_icon(w, h, body), encoding="utf-8", newline="\n")
        count += 1
    pkg_meta = read_json(pkg_dir / "package.json", {}) or {}
    info = {
        "set": set_name, "package": ICON_SETS[set_name]["package"],
        "title": ICON_SETS[set_name]["title"],
        "version": pkg_meta.get("version"),
        "license": pkg_meta.get("license") or ICON_SETS[set_name]["license"],
        "license_url": "https://iconify.design/docs/icons/icon-data.html",
        "source": f"local npm package {ICON_SETS[set_name]['package']} (offline SVG copies)",
        "icon_count": count, "set_size": len(icons), "width": width, "height": height,
        "icons": sorted(p.name for p in out_dir.glob("*.svg")),
    }
    write_json(out_dir / "source.json", info)
    return info


def _npm_install(root, set_name: str, timeout: int = 120) -> bool:
    """Fetch one Iconify set as an npm package. Quiet failure: no crash, no hang."""
    pkg = ICON_SETS[set_name]["package"]
    npm = "npm.cmd" if sys.platform == "win32" else "npm"
    try:
        done = subprocess.run([npm, "install", "--no-save", "--no-audit", "--no-fund", pkg],
                              cwd=str(repo_root()), capture_output=True, text=True, timeout=timeout)
        return done.returncode == 0
    except Exception as exc:  # noqa: BLE001 - offline or no npm: skip the set
        log(f"WARN icons: npm install {pkg} skipped: {str(exc)[:140]}")
        return False


def ensure_set(root, set_name: str, fetch: bool = True) -> dict | None:
    """Extract one set to the project folder. Uses npm only when it is missing."""
    out_dir = local_dir(root, set_name)
    src = out_dir / "source.json"
    if src.is_file() and any(out_dir.glob("*.svg")):
        info = read_json(src, {}) or {}
        if info.get("icon_count"):
            return info
    pkg_dir = _package_dir(root, set_name)
    if pkg_dir is None and fetch:
        if _npm_install(root, set_name):
            pkg_dir = _package_dir(root, set_name)
    if pkg_dir is None:
        log(f"WARN icons: {ICON_SETS[set_name]['package']} is not installed; set '{set_name}' skipped")
        return None
    try:
        return _extract(root, set_name, pkg_dir)
    except Exception as exc:  # noqa: BLE001 - a broken package must not stop the render
        log(f"WARN icons: set '{set_name}' skipped: {str(exc)[:140]}")
        return None


def ensure_local(root, fetch: bool = True) -> dict:
    """Make the local icon sets ready; returns what is available (never raises)."""
    sets = {}
    for set_name in ICON_SETS:
        info = ensure_set(root, set_name, fetch=fetch)
        if info:
            sets[set_name] = {"set": set_name, "version": info.get("version"),
                              "license": info.get("license"),
                              "icon_count": info.get("icon_count"),
                              "dir": str(local_dir(root, set_name)),
                              "source": info.get("source")}
    # CC0 Kenney icon pack: second local source, kept ready as the fallback
    kenney_pack = None
    try:
        from kenney import ensure_for as ensure_kenney
        got = ensure_kenney(root, "icons") if fetch else []
        kenney_pack = got[0] if got else None
    except Exception:  # noqa: BLE001 - an optional fallback must not stop the render
        kenney_pack = None
    out = {"sets": sets, "preferred": DEFAULT_SET if DEFAULT_SET in sets else (next(iter(sets), None)),
           "kenney": kenney_pack, "index": str(index_path(root))}
    try:
        write_json(index_path(root), out)
    except OSError:
        pass
    return out


def resolve(root, icon: str, fetch: bool = True) -> dict | None:
    """Local SVG for one scene icon: Iconify set first, then the Kenney pack."""
    name = str(icon or "question").strip().lower()
    if name not in ICON_MAP:
        name = "question"
    if fetch and not any(local_dir(root, s).is_dir() for s in ICON_SETS):
        ensure_local(root, fetch=True)  # first call: copy the local sets in place
    for set_name, icon_name in ICON_MAP[name]:
        path = local_dir(root, set_name) / f"{icon_name}.svg"
        if path.is_file():
            meta = ICON_SETS[set_name]
            return {"icon": name, "set": set_name, "name": icon_name, "path": str(path),
                    "license": meta["license"], "source": f"iconify-local:{meta['package']}"}
    # fall back to the local Iconify copy even when the mapped name changed
    for set_name in ICON_SETS:
        if not local_dir(root, set_name).is_dir():
            continue
        cand = local_dir(root, set_name) / f"{name}.svg"
        if cand.is_file():
            return {"icon": name, "set": set_name, "name": name, "path": str(cand),
                    "license": ICON_SETS[set_name]["license"],
                    "source": f"iconify-local:{ICON_SETS[set_name]['package']}"}
    # second local fallback: Kenney's CC0 icon pack (scripts/kenney.py)
    try:
        from kenney import select_icon
        got = select_icon(root, name)
    except Exception:  # noqa: BLE001 - an optional fallback must not stop the render
        got = None
    if got:
        return {"icon": name, "set": f"kenney:{got['pack']}", "name": got["file"],
                "path": got["path"], "license": got.get("license") or "CC0 1.0",
                "source": f"kenney-local:{got['pack']}"}
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Local Iconify icon sets for the icon layout")
    add_common(parser)
    parser.add_argument("command", choices=["ensure", "resolve"])
    parser.add_argument("icon", nargs="?", default="alert")
    args = parser.parse_args(argv)
    root = project_root(args.project)
    ensure_edit(root)
    with stage("icons", args) as run:
        if args.command == "ensure":
            out = ensure_local(root)
            run.add_check("icon_sets", "pass" if out.get("sets") else "warn",
                          sorted(out.get("sets", {})), "at least one local Iconify set")
            run.ok(output=out.get("index"), artifacts=[out.get("index")], next_cmd=None)
            if not args.json:
                print(json.dumps(out, ensure_ascii=False, indent=1))
            return 0
        got = resolve(root, args.icon)
        run.add_check("icon_resolve", "pass" if got else "warn", got.get("set") if got else None,
                      "icon from a local set")
        run.ok(output=got, artifacts=[got["path"]] if got else [], next_cmd=None)
        if not args.json:
            print(json.dumps(got, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
