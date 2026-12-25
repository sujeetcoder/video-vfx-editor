#!/usr/bin/env node
// Local three.js motion-graphics renderer. Headless WebGL (webgl-raub +
// glfw-raub), Skia-shaped text (@napi-rs/canvas), RGBA PNG frames + marker.json.
// No browser, no cloud, no extra downloads.
//
//   node motion3d/render.mjs --scene stat-card --layout full --text "40%" \
//        --kicker "आँकड़ा" --a "" --b "" --icon "" --duration 3.6 \
//        --width 1920 --height 1080 --out edit/work/3d/stat --json
//
// Scene types (each has its own layout, layers, motion and camera path):
//   stat-card, phrase, diagram, source-card, icon, end-card
// Layouts: full (opaque backdrop, captions under it get cut) and inset
// (transparent around a clean panel above the caption band).

import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..");

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (!a.startsWith("--")) continue;
    const key = a.slice(2);
    const next = argv[i + 1];
    if (next === undefined || next.startsWith("--")) out[key] = true;
    else { out[key] = next; i += 1; }
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
const W = Number(args.width || 1920);
const H = Number(args.height || 1080);
const FPS = Number(args.fps || 30);
const DUR = Math.max(0.5, Number(args.duration || 3.0));
const SCENE = String(args.scene || "phrase");
const LAYOUT = String(args.layout || "inset") === "full" ? "full" : "inset";
const FULL = LAYOUT === "full";
const TEXT = String(args.text || "यह एक टेस्ट है");
const KICKER = String(args.kicker || "");
const A_TEXT = String(args.a || "पहले");
const B_TEXT = String(args.b || "बाद में");
const ICON = String(args.icon || "question").toLowerCase();
const LABEL = String(args.label || "");
const ACCENT = String(args.accent || "#FFB020");
const ACCENT2 = String(args.accent2 || "#5AC8FA");
const FONT = String(args.font || "Noto Sans Devanagari");
const OUT = path.resolve(String(args.out || path.join(repo, "edit", "work", "motion3d", SCENE)));
const FONTS_DIR = String(args.fonts || path.join(process.env.USERPROFILE || process.env.HOME || "", ".vfe", "fonts"));
const JSON_OUT = Boolean(args.json);
const LANDSCAPE = W > H;
const PK = LANDSCAPE ? 1.0 : 0.46;
const CAPTION_BAND_FRAC = LANDSCAPE ? 0.72 : 0.78;

// ---- canvas + text ---------------------------------------------------------
const { createCanvas, GlobalFonts } = require("@napi-rs/canvas");
for (const dir of [FONTS_DIR, path.join(repo, "assets", "fonts")]) {
  if (!fs.existsSync(dir)) continue;
  for (const f of fs.readdirSync(dir)) {
    if (/\.(ttf|otf)$/i.test(f)) GlobalFonts.registerFromPath(path.join(dir, f));
  }
}
const family = GlobalFonts.has(FONT) ? FONT
  : (GlobalFonts.has("Noto Sans Devanagari") ? "Noto Sans Devanagari" : "Arial");
const PX = 300;                       // world units per 300 texture pixels
const measure = createCanvas(64, 64).getContext("2d");

function layoutAt(ctx, text, px, maxW) {
  ctx.font = `bold ${px}px "${family}"`;
  const words = String(text).split(/\s+/).filter(Boolean);
  const lines = [];
  let line = "";
  for (const w of words) {
    const tryLine = line ? `${line} ${w}` : w;
    if (line && ctx.measureText(tryLine).width > maxW) { lines.push(line); line = w; }
    else line = tryLine;
  }
  if (line) lines.push(line);
  return lines;
}

function fitText(text, startPx, { maxW = 1320, maxLines = 2, minPx = 42, maxChars = 0 } = {}) {
  let shown = String(text || "").trim() || " ";
  if (maxChars && shown.length > maxChars) shown = shown.slice(0, maxChars).trim();
  const total = shown.split(/\s+/).filter(Boolean).length;
  for (let px = startPx; px >= minPx; px -= 4) {
    const ls = layoutAt(measure, shown, px, maxW);
    measure.font = `bold ${px}px "${family}"`;
    const fitsWidth = ls.every((l) => measure.measureText(l).width <= maxW);
    const kept = ls.join(" ").split(/\s+/).filter(Boolean).length;
    if (ls.length > 0 && ls.length <= maxLines && fitsWidth && kept === total) return { lines: ls, px, text: shown };
  }
  const ls = layoutAt(measure, shown, minPx, maxW).slice(0, maxLines);
  return { lines: ls, px: minPx, text: shown };
}

function dataTexture(canvas) {
  const tw = canvas.width, th = canvas.height;
  const src = canvas.getContext("2d").getImageData(0, 0, tw, th).data;
  const pixels = new Uint8Array(tw * th * 4);
  for (let y = 0; y < th; y += 1) {     // DataTexture ignores flipY: flip rows here
    pixels.set(src.subarray((th - 1 - y) * tw * 4, (th - y) * tw * 4), y * tw * 4);
  }
  const tex = new THREE.DataTexture(pixels, tw, th, THREE.RGBAFormat);
  tex.flipY = false;
  tex.wrapS = THREE.ClampToEdgeWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  tex.magFilter = THREE.LinearFilter;
  tex.minFilter = THREE.LinearFilter;
  tex.generateMipmaps = false;
  tex.needsUpdate = true;
  return tex;
}

// textured multi-line text block: kicker (amber caps) + body (white, soft shadow)
function makeTextTex({
  text, kicker = "", tw = 1500, px = 104, minPx = 44, maxLines = 2, maxW = 0,
  padX = 70, padTop = 56, kickerPx = 42, color = "#F7F8FB", kickerColor = ACCENT,
  align = "left", maxChars = 0, weight = "bold", letterSpacing = 0,
} = {}) {
  const width = maxW || (tw - padX * 2);
  const fit = fitText(text, px, { maxW: width, maxLines, minPx, maxChars });
  const lines = fit.lines, bodyPx = fit.px;
  const kPx = kicker ? kickerPx : 0;
  const kH = kicker ? kPx + 22 : 0;
  const lineH = Math.round(bodyPx * 1.34);
  const th = Math.round(padTop * 2 + kH + Math.max(1, lines.length) * lineH);
  const canvas = createCanvas(tw, th);
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, tw, th);
  ctx.textBaseline = "middle";
  ctx.textAlign = align;
  const ax = align === "center" ? tw / 2 : padX;
  if (kicker) {
    ctx.font = `bold ${kPx}px "${family}"`;
    ctx.fillStyle = kickerColor;
    ctx.fillText(kicker, ax, padTop + kPx * 0.5);
  }
  ctx.font = `bold ${bodyPx}px "${family}"`;
  ctx.fillStyle = color;
  ctx.shadowColor = "rgba(0,0,0,0.55)";
  ctx.shadowBlur = 14;
  ctx.shadowOffsetY = 7;
  lines.forEach((ln, i) => {
    ctx.fillText(ln, ax, padTop + kH + lineH * i + lineH * 0.5);
  });
  ctx.shadowColor = "transparent";
  return { tex: dataTexture(canvas), w: tw / PX, h: th / PX, tw, th, px: bodyPx, lines, text: fit.text };
}

function makeGlyphTex(glyph, px, color = ACCENT, tw = 320, th = 320) {
  const canvas = createCanvas(tw, th);
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, tw, th);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = `bold ${px}px "${family}"`;
  ctx.fillStyle = color;
  ctx.fillText(glyph, tw / 2, th / 2);
  return { tex: dataTexture(canvas), w: tw / PX, h: th / PX };
}

// ---- headless WebGL + three ------------------------------------------------
const webgl = require("webgl-raub");
const glfw = require("glfw-raub");
const THREE = require("three");
const { Document } = glfw;
Document.setWebgl(webgl);
const doc = new Document({
  width: W, height: H, vsync: false, title: "vfe-motion3d",
  ignoreQuit: true, decorated: false, resizable: false, autoIconify: false,
});
doc.hide();
const gl = doc.getContext("webgl");

const renderer = new THREE.WebGLRenderer({
  canvas: doc, context: gl, alpha: true, antialias: true, premultipliedAlpha: true,
});
renderer.setPixelRatio(1);
renderer.setSize(W, H, false);
renderer.setClearColor(0x000000, 0);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.LinearSRGBColorSpace;

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(32, W / H, 0.1, 100);
const CAM_FAR = 8.9;
const CAM_NEAR = 7.25;

const key = new THREE.DirectionalLight(0xffffff, 2.2);
key.position.set(-3.2, 4.2, 6.0);
key.castShadow = true;
key.shadow.mapSize.set(1024, 1024);
key.shadow.radius = 5;
key.shadow.bias = -0.0008;
const sc = key.shadow.camera;
sc.left = -6; sc.right = 6; sc.top = 5; sc.bottom = -5; sc.near = 0.5; sc.far = 22;
scene.add(key);
const rim = new THREE.DirectionalLight(new THREE.Color(ACCENT), 1.5);
rim.position.set(4.5, 1.8, -2.0);
scene.add(rim);
const fill = new THREE.DirectionalLight(new THREE.Color(ACCENT2), 0.75);
fill.position.set(-4.0, -1.2, 3.0);
scene.add(fill);
scene.add(new THREE.AmbientLight(0xffffff, 0.55));

// full-screen opaque backdrop (child of the camera so it always fills the frame)
function makeBackdropTex() {
  const canvas = createCanvas(512, 512);
  const ctx = canvas.getContext("2d");
  const g = ctx.createLinearGradient(0, 0, 512, 512);
  g.addColorStop(0, "#0a1022");
  g.addColorStop(0.52, "#111b36");
  g.addColorStop(1, "#070b16");
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 512, 512);
  const glow = ctx.createRadialGradient(410, 80, 10, 410, 80, 330);
  glow.addColorStop(0, "rgba(255,176,32,0.28)");
  glow.addColorStop(0.45, "rgba(255,176,32,0.06)");
  glow.addColorStop(1, "rgba(255,176,32,0)");
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, 512, 512);
  const glow2 = ctx.createRadialGradient(80, 460, 10, 80, 460, 360);
  glow2.addColorStop(0, "rgba(90,200,250,0.24)");
  glow2.addColorStop(0.5, "rgba(90,200,250,0.05)");
  glow2.addColorStop(1, "rgba(90,200,250,0)");
  ctx.fillStyle = glow2;
  ctx.fillRect(0, 0, 512, 512);
  ctx.strokeStyle = "rgba(255,255,255,0.035)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 512; i += 40) {
    ctx.beginPath(); ctx.moveTo(i, 0); ctx.lineTo(i, 512); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, i); ctx.lineTo(512, i); ctx.stroke();
  }
  const vg = ctx.createRadialGradient(256, 256, 180, 256, 256, 380);
  vg.addColorStop(0, "rgba(0,0,0,0)");
  vg.addColorStop(1, "rgba(0,0,0,0.45)");
  ctx.fillStyle = vg;
  ctx.fillRect(0, 0, 512, 512);
  const tex = dataTexture(canvas);
  return tex;
}
const backdropMat = new THREE.MeshBasicMaterial({
  map: makeBackdropTex(), transparent: false, depthTest: false, depthWrite: false, toneMapped: false,
});
const backdrop = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), backdropMat);
backdrop.position.set(0, 0, -5);
backdrop.renderOrder = -100;
const bgH = 2 * 5 * Math.tan((32 * Math.PI / 180) / 2) * 1.06;
backdrop.scale.set(bgH * (W / H), bgH, 1);
backdrop.visible = FULL;
scene.add(camera);
camera.add(backdrop);

// shadow catcher: soft drop shadow under the floating layers
const catcher = new THREE.Mesh(
  new THREE.PlaneGeometry(16, 10),
  new THREE.ShadowMaterial({ opacity: 0.28, transparent: true }),
);
catcher.position.set(0.2, -0.35, -1.2);
catcher.receiveShadow = true;
scene.add(catcher);

// ---- shared geometry helpers ----------------------------------------------
function roundedRectShape(w, h, r) {
  const s = new THREE.Shape();
  const x = -w / 2, y = -h / 2;
  const rr = Math.min(r, w / 2, h / 2);
  s.moveTo(x + rr, y);
  s.lineTo(x + w - rr, y); s.quadraticCurveTo(x + w, y, x + w, y + rr);
  s.lineTo(x + w, y + h - rr); s.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
  s.lineTo(x + rr, y + h); s.quadraticCurveTo(x, y + h, x, y + h - rr);
  s.lineTo(x, y + rr); s.quadraticCurveTo(x, y, x + rr, y);
  return s;
}

function slabMesh(w, h, d = 0.16, color = 0x0c1220, { rough = 0.36, metal = 0.28, opacity = 0.9, r = 0.18 } = {}) {
  const geo = new THREE.ExtrudeGeometry(roundedRectShape(w, h, r), {
    depth: d, bevelEnabled: true, bevelThickness: 0.03, bevelSize: 0.03, bevelSegments: 3, curveSegments: 10,
  });
  geo.translate(0, 0, -d / 2);
  const mat = new THREE.MeshStandardMaterial({
    color, roughness: rough, metalness: metal, transparent: true, opacity,
  });
  mat.userData.baseOpacity = opacity;
  const mesh = new THREE.Mesh(geo, mat);
  mesh.castShadow = true; mesh.receiveShadow = true;
  return mesh;
}

function glowMat(color, opacity = 1, intensity = 1.2) {
  const mat = new THREE.MeshStandardMaterial({
    color: new THREE.Color(color), emissive: new THREE.Color(color), emissiveIntensity: intensity,
    roughness: 0.3, metalness: 0.15, transparent: true, opacity,
  });
  mat.userData.baseOpacity = opacity;
  return mat;
}

function addTextPlane(group, info, { x = 0, y = 0, z = 0.1, order = 5 } = {}) {
  const mat = new THREE.MeshBasicMaterial({
    map: info.tex, transparent: true, depthWrite: false, toneMapped: false, opacity: 1,
  });
  mat.userData.baseOpacity = 1;
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(info.w, info.h), mat);
  mesh.position.set(x, y, z);
  mesh.renderOrder = order;
  group.add(mesh);
  return mesh;
}

function addGlowBox(group, w, h, d, color, opacity = 1, intensity = 1.2) {
  const mat = glowMat(color, opacity, intensity);
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
  mesh.castShadow = true;
  group.add(mesh);
  return mesh;
}

function addRing(group, radius, tube, color, x, y, z, opacity = 1) {
  const mat = glowMat(color, opacity, 0.9);
  const mesh = new THREE.Mesh(new THREE.TorusGeometry(radius, tube, 12, 64), mat);
  mesh.position.set(x, y, z);
  group.add(mesh);
  return mesh;
}

function addParticles(group, count, spreadX, spreadY, { zBase = -0.25, seed = 20261224, geoSize = 0.05 } = {}) {
  let s = seed >>> 0;
  const rand = () => { s = (1664525 * s + 1013904223) >>> 0; return s / 4294967296; };
  const mats = [
    new THREE.MeshBasicMaterial({ color: new THREE.Color(ACCENT), transparent: true, opacity: 0.8, toneMapped: false }),
    new THREE.MeshBasicMaterial({ color: 0xdff2ff, transparent: true, opacity: 0.7, toneMapped: false }),
  ];
  mats.forEach((m) => { m.userData.baseOpacity = m.opacity; });
  const geo = new THREE.IcosahedronGeometry(geoSize, 0);
  const out = [];
  for (let i = 0; i < count; i += 1) {
    const mat = mats[i % 2];
    const m = new THREE.Mesh(geo, mat);
    const bx = (rand() - 0.5) * spreadX;
    const by = (rand() - 0.5) * spreadY;
    const bz = zBase + rand() * 0.55;
    const baseScale = 0.55 + rand() * 0.9;
    m.position.set(bx, by, bz);
    m.scale.setScalar(baseScale);
    group.add(m);
    out.push({ mesh: m, bx, by, bz, baseScale, phase: rand() * Math.PI * 2, speed: 0.5 + rand() * 0.7 });
  }
  return out;
}

function addSweep(group, width, height, z = 0.2) {
  const mat = new THREE.MeshBasicMaterial({
    color: 0xfff4dc, transparent: true, opacity: 0, depthWrite: false,
    blending: THREE.AdditiveBlending, side: THREE.DoubleSide, toneMapped: false,
  });
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(0.42, height * 1.55), mat);
  mesh.position.set(0, 0, z);
  mesh.rotation.z = -0.32;
  group.add(mesh);
  return { mesh, mat, width };
}

function fadeGroup(group, k) {
  group.traverse((obj) => {
    if (!obj.isMesh || !obj.material) return;
    const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
    for (const m of mats) {
      if (m.userData.noFade) continue;
      if (m.userData.baseOpacity === undefined) m.userData.baseOpacity = m.opacity;
      m.transparent = true;
      m.opacity = m.userData.baseOpacity * k;
    }
  });
}

const clamp01 = (v) => Math.min(1, Math.max(0, v));
const easeInOutSine = (p) => 0.5 - 0.5 * Math.cos(Math.PI * clamp01(p));
const easeOutCubic = (p) => 1 - Math.pow(1 - clamp01(p), 3);
const easeInOutCubic = (p) => { const x = clamp01(p); return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2; };
function easeOutBack(p, s = 1.25) { const t = clamp01(p) - 1; return 1 + (s + 1) * t * t * t + s * t * t; }

function entranceState(t, entrance, exit) {
  const e = easeOutBack(clamp01(t / entrance), 1.12);
  const er = easeOutCubic(clamp01(t / (entrance + 0.14)));
  const out = clamp01((DUR - t) / exit);
  const eo = easeInOutSine(out);
  const fade = Math.min(clamp01(t / 0.20), eo);
  return { e, er, out, eo, fade };
}

const LAYOUT_CFG = {
  full: { baseY: LANDSCAPE ? 0.0 : 0.0 },
  inset: { baseY: LANDSCAPE ? 0.50 : 0.55 },
};

// ---- scene 1: phrase (word/phrase emphasis) --------------------------------
function buildPhrase() {
  const g = new THREE.Group();
  const fit = makeTextTex({ text: TEXT, kicker: KICKER, tw: 1440, px: 126, maxW: 1280, maxLines: 2, minPx: 58 });
  const planeW = fit.w;
  const planeH = fit.h;
  const panelW = planeW + 0.5, panelH = planeH + 0.42;

  const back = slabMesh(panelW, panelH, 0.10, 0x0c1426, { opacity: 0.62, rough: 0.5, metal: 0.1, r: 0.22 });
  g.add(back);
  const edge = addGlowBox(g, 0.11, panelH * 0.86, 0.08, ACCENT, 0.95, 1.5);
  edge.position.set(-panelW / 2 + 0.02, 0.02, 0.16);

  const title = addTextPlane(g, fit, { x: 0, y: 0, z: 0.22, order: 6 });

  // oversized quote glyphs in depth: 3D punctuation around the type
  const q1 = makeGlyphTex("“", 280, ACCENT);
  const q2 = makeGlyphTex("”", 280, ACCENT2);
  const quote1 = addTextPlane(g, q1, { x: -planeW / 2 - 0.32, y: planeH / 2 + 0.18, z: 0.34, order: 4 });
  const quote2 = addTextPlane(g, q2, { x: planeW / 2 + 0.32, y: -planeH / 2 - 0.28, z: 0.30, order: 4 });
  quote1.material.userData.baseOpacity = 0.9;
  quote2.material.userData.baseOpacity = 0.75;

  // layered accent plates behind the words
  const plateMats = [glowMat(ACCENT, 0.20, 0.6), glowMat(ACCENT2, 0.18, 0.6)];
  const plates = [];
  [[-0.35, 0.30, -0.35, 0.55, 0], [0.42, -0.38, -0.48, -0.42, 1]].forEach(([x, y, z, rot, mi], i) => {
    const p = new THREE.Mesh(new THREE.BoxGeometry(1.45, 0.11, 0.06), plateMats[mi]);
    p.position.set(x, y, z); p.rotation.z = rot;
    g.add(p);
    plates.push({ mesh: p, x, y, z, mi });
  });

  // underline bars that draw in from the left, one after the other
  const under1 = addGlowBox(g, planeW * 0.44, 0.075, 0.08, ACCENT, 1, 1.6);
  const under2 = addGlowBox(g, planeW * 0.24, 0.06, 0.07, ACCENT2, 1, 1.5);
  const underY = -planeH / 2 - 0.10;
  under1.position.set(-planeW * 0.27, underY, 0.26);
  under2.position.set(planeW * 0.20, underY, 0.25);

  const r1 = addRing(g, 0.62, 0.026, ACCENT, panelW * 0.44, panelH * 0.38, -0.5, 0.9);
  const r2 = addRing(g, 0.34, 0.018, ACCENT2, -panelW * 0.45, -panelH * 0.40, -0.62, 0.85);
  const particles = addParticles(g, 18, panelW + 1.0, panelH + 0.8, { seed: 101, zBase: -0.2 });
  const sweep = addSweep(g, panelW, panelH, 0.32);
  return {
    group: g, layers: ["soft back panel", "big title plane", "accent edge bar", "3D quote glyphs",
      "2 accent plates", "2 underline draw bars", "2 accent rings", "18 drifting particles",
      "light sweep", "shadow catcher"],
    cameraMode: "orbit", cameraMove: `push ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.66 rad orbit`,
    entrance: 0.48, exit: 0.28, scale: (FULL ? 1.04 : 0.56) * PK, rise: 0.75,
    tiltX: 0.30, tiltY: -0.34, sweepSpeed: 0.86,
    update(t, s, fade) {
      g.position.set(0.34 * (1 - s.er), LAYOUT_CFG[LAYOUT].baseY - 0.75 * (1 - s.e) + 0.014 * Math.sin(t * 1.6) - 0.04 * (1 - s.eo), -0.35 * (1 - s.er));
      g.rotation.set(0.30 * (1 - s.er), -0.34 * (1 - s.er) + 0.024 * Math.sin(t * 0.9), 0.015 * Math.sin(t * 0.7));
      g.scale.setScalar(this.scale * (0.84 + 0.16 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      // underline bars draw one after the other
      const u1 = easeOutCubic(clamp01((t - 0.24) / 0.42));
      const u2 = easeOutCubic(clamp01((t - 0.42) / 0.38));
      under1.scale.x = Math.max(0.001, u1);
      under1.position.x = -panelW * 0.44 + (planeW * 0.44) * 0.5 * u1 + 0.11 * u1;
      under2.scale.x = Math.max(0.001, u2);
      under2.position.x = planeW * 0.08 + (planeW * 0.24) * 0.5 * u2;
      title.position.y = 0.02 * Math.sin(t * 1.25);
      // quote glyphs swing in with overshoot in depth
      const qp = easeOutBack(clamp01((t - 0.12) / 0.55), 1.4);
      quote1.scale.setScalar(Math.max(0.001, qp));
      quote1.rotation.z = 0.10 + 0.35 * (1 - clamp01((t - 0.1) / 0.7));
      quote1.position.z = 0.34 + 0.06 * Math.sin(t * 1.1);
      quote2.scale.setScalar(Math.max(0.001, easeOutBack(clamp01((t - 0.28) / 0.55), 1.3)));
      quote2.rotation.z = -0.10 - 0.30 * (1 - clamp01((t - 0.25) / 0.7));
      plates.forEach((p, i) => {
        const pp = easeOutCubic(clamp01((t - 0.20 - i * 0.12) / 0.48));
        p.mesh.position.x = p.x + (i === 0 ? -0.55 : 0.55) * (1 - pp);
        p.mesh.position.y = p.y + 0.03 * Math.sin(t * 1.0 + i);
        p.mesh.scale.setScalar(Math.max(0.001, 0.7 + 0.3 * pp));
        plateMats[p.mi].opacity = plateMats[p.mi].userData.baseOpacity * fade;
      });
      [r1, r2].forEach((r, i) => {
        const rp = easeOutBack(clamp01((t - 0.10 - i * 0.10) / 0.62), 1.1);
        r.scale.setScalar(Math.max(0.001, rp));
        r.rotation.z = (i === 0 ? 0.65 : -0.9) * t + 0.6;
        r.rotation.x = 0.35 * Math.sin(t * 0.6 + i * 1.4);
        r.material.emissiveIntensity = 0.75 + 0.35 * Math.sin(t * 1.4 + i * 2);
      });
      particles.forEach((pt) => {
        const pp = easeOutCubic(clamp01((t - 0.14 - pt.phase * 0.08) / 0.55));
        pt.mesh.position.set(pt.bx + 0.06 * Math.sin(t * pt.speed + pt.phase),
          pt.by + 0.07 * Math.cos(t * pt.speed * 0.8 + pt.phase),
          pt.bz + 0.10 * Math.sin(t * 0.6 + pt.phase * 1.3));
        pt.mesh.rotation.set(t * 0.5 + pt.phase, t * 0.7 + pt.phase, 0);
        pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp * (0.82 + 0.18 * Math.sin(t * 1.8 + pt.phase))));
      });
      const sw = clamp01((t - 0.42) / this.sweepSpeed);
      if (sw > 0 && sw < 1) {
        sweep.mesh.position.x = -(panelW / 2 + 0.55) + (panelW + 1.1) * easeInOutSine(sw);
        sweep.mat.opacity = Math.sin(Math.PI * sw) * 0.30 * fade;
      } else sweep.mat.opacity = 0;
    },
  };
}

// ---- scene 2: stat-card (number / count) -----------------------------------
function buildStat() {
  const g = new THREE.Group();
  const numFit = makeTextTex({ text: TEXT, tw: 1200, px: 400, minPx: 180, maxW: 1040, maxLines: 1, padX: 80, padTop: 26, align: "center" });
  const kFit = KICKER ? makeTextTex({ text: KICKER, tw: 1200, px: 64, minPx: 40, maxW: 1000, maxLines: 1, padX: 60, padTop: 24, align: "center", kickerColor: ACCENT }) : null;
  const labFit = makeTextTex({ text: LABEL || TEXT, tw: 1300, px: 76, minPx: 44, maxW: 1120, maxLines: 2, padX: 70, padTop: 26, align: "center", color: "#DCE7F8" });

  const panelW = 4.25, panelH = 2.72;
  const panel = slabMesh(panelW, panelH, 0.18, 0x0b1325, { opacity: 0.88, rough: 0.32, metal: 0.35, r: 0.26 });
  g.add(panel);
  const inset = new THREE.Mesh(
    new THREE.PlaneGeometry(panelW - 0.22, panelH - 0.22),
    new THREE.MeshStandardMaterial({ color: 0x13213c, roughness: 0.55, metalness: 0.15, transparent: true, opacity: 0.55 }),
  );
  inset.material.userData.baseOpacity = 0.55;
  inset.position.z = 0.105;
  g.add(inset);

  const numPlane = addTextPlane(g, numFit, { x: 0, y: 0.22, z: 0.23, order: 7 });
  let kPlane = null;
  if (kFit) kPlane = addTextPlane(g, { ...kFit, h: kFit.h * 0.8 }, { x: 0, y: 0.98, z: 0.22, order: 6 });
  const labPlane = addTextPlane(g, labFit, { x: 0, y: -0.82, z: 0.22, order: 6 });

  // 5 growth bars behind the panel, staggered in depth
  const barCols = [ACCENT2, ACCENT2, ACCENT, ACCENT, ACCENT];
  const barHeights = [0.75, 1.15, 0.95, 1.55, 1.95];
  const bars = [];
  barHeights.forEach((h, i) => {
    const mat = glowMat(barCols[i], 0.9, 1.0);
    const m = new THREE.Mesh(new THREE.BoxGeometry(0.34, h, 0.26), mat);
    const x = -2.25 + i * 1.10;
    m.position.set(x, -1.35 + h / 2, -0.52);
    m.castShadow = true;
    g.add(m);
    bars.push({ mesh: m, x, h, mat });
  });

  const dashes = [];
  for (let i = 0; i < 3; i += 1) {
    const d = addGlowBox(g, 0.38, 0.055, 0.05, i === 1 ? ACCENT2 : ACCENT, 0.9, 1.3);
    d.position.set(-panelW / 2 - 0.25 - i * 0.10, panelH / 2 - 0.28 - i * 0.20, 0.1 - i * 0.15);
    d.rotation.z = 0.35;
    dashes.push(d);
  }
  const r1 = addRing(g, 0.86, 0.032, ACCENT, panelW * 0.34, panelH * 0.20, -0.75, 0.7);
  const particles = addParticles(g, 16, panelW + 1.1, panelH + 0.9, { seed: 202, zBase: -0.15 });
  const sweep = addSweep(g, panelW, panelH, 0.32);
  return {
    group: g, layers: ["number panel", "inset face", "big number plane", "kicker plane",
      "context label plane", "5 staggered 3D bars", "3 accent dashes", "accent ring",
      "16 drifting particles", "light sweep", "shadow catcher"],
    cameraMode: "push-low", cameraMove: `low push ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.38 rad orbit`,
    entrance: 0.50, exit: 0.26, scale: (FULL ? 0.98 : 0.58) * PK, rise: 0.70,
    update(t, s, fade) {
      g.position.set(0.0, LAYOUT_CFG[LAYOUT].baseY - 0.70 * (1 - s.e) + 0.012 * Math.sin(t * 1.5) - 0.05 * (1 - s.eo), -0.30 * (1 - s.er));
      g.rotation.set(0.26 * (1 - s.er), -0.26 * (1 - s.er) + 0.028 * Math.sin(t * 0.85), 0.012 * Math.sin(t * 0.6));
      g.scale.setScalar(this.scale * (0.82 + 0.18 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      // the number owns the beat: pops from small with an overshoot, then breathes
      const np = easeOutBack(clamp01((t - 0.10) / 0.46), 1.6);
      numPlane.scale.setScalar(Math.max(0.001, 0.35 + 0.65 * np));
      numPlane.rotation.y = 0.55 * (1 - clamp01((t - 0.08) / 0.62)) + 0.05 * Math.sin(t * 1.1);
      numPlane.position.y = 0.22 + 0.025 * Math.sin(t * 1.3);
      if (kPlane) { kPlane.position.y = 0.98 + 0.02 * Math.sin(t * 1.1 + 0.7); kPlane.scale.setScalar(0.8); }
      labPlane.position.y = -0.82 + 0.015 * Math.sin(t * 1.0 + 1.2);
      bars.forEach((b, i) => {
        const bp = easeOutBack(clamp01((t - 0.22 - i * 0.075) / 0.48), 1.05);
        b.mesh.scale.y = Math.max(0.001, bp);
        b.mesh.position.y = -1.35 + (b.h * bp) / 2;
        b.mesh.rotation.y = 0.28 * Math.sin(t * 0.7 + i * 0.8);
        b.mat.emissiveIntensity = 0.85 + 0.35 * Math.sin(t * 1.5 + i * 0.9);
      });
      dashes.forEach((d, i) => {
        const dp = easeOutCubic(clamp01((t - 0.26 - i * 0.09) / 0.42));
        d.position.x = -panelW / 2 - 0.25 - i * 0.10 + 0.35 * (1 - dp);
        d.position.y += 0.004 * Math.sin(t * 1.2 + i);
        d.scale.setScalar(Math.max(0.001, dp));
      });
      r1.scale.setScalar(Math.max(0.001, easeOutBack(clamp01((t - 0.12) / 0.6), 1.1)));
      r1.rotation.z = 0.55 * t + 0.4;
      r1.rotation.x = 0.4 * Math.sin(t * 0.55);
      r1.material.emissiveIntensity = 0.7 + 0.3 * Math.sin(t * 1.3);
      particles.forEach((pt) => {
        const pp = easeOutCubic(clamp01((t - 0.15 - pt.phase * 0.07) / 0.5));
        pt.mesh.position.set(pt.bx + 0.05 * Math.sin(t * pt.speed + pt.phase),
          pt.by + 0.07 * Math.cos(t * pt.speed * 0.8 + pt.phase), pt.bz + 0.08 * Math.sin(t * 0.6 + pt.phase));
        pt.mesh.rotation.set(t * 0.4 + pt.phase, t * 0.6 + pt.phase, 0);
        pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp));
      });
      const sw = clamp01((t - 0.42) / 0.82);
      if (sw > 0 && sw < 1) {
        sweep.mesh.position.x = -(panelW / 2 + 0.5) + (panelW + 1.0) * easeInOutSine(sw);
        sweep.mat.opacity = Math.sin(Math.PI * sw) * 0.30 * fade;
      } else sweep.mat.opacity = 0;
    },
  };
}

// ---- scene 3: diagram (A -> B flow) ---------------------------------------
function buildDiagram() {
  const g = new THREE.Group();
  const VERT = !LANDSCAPE;
  const nodeW = 2.25, nodeH = 1.18, nodeD = 0.20;
  const posA = VERT ? [0, 0.92] : [-1.58, 0.0];
  const posB = VERT ? [0, -0.72] : [1.58, 0.0];
  const fitTx = (txt) => makeTextTex({ text: txt, tw: 760, px: 88, minPx: 46, maxW: 620, maxLines: 2, padX: 46, padTop: 36, align: "center" });

  function node(label, pos, color) {
    const ng = new THREE.Group();
    const slab = slabMesh(nodeW, nodeH, nodeD, 0x0e1830, { opacity: 0.94, rough: 0.4, metal: 0.3, r: 0.2 });
    ng.add(slab);
    const face = new THREE.Mesh(
      new THREE.PlaneGeometry(nodeW - 0.18, nodeH - 0.18),
      new THREE.MeshStandardMaterial({ color: 0x162644, roughness: 0.5, metalness: 0.15, transparent: true, opacity: 0.75 }),
    );
    face.material.userData.baseOpacity = 0.75;
    face.position.z = nodeD / 2 + 0.012;
    ng.add(face);
    const fit = fitTx(label);
    addTextPlane(ng, fit, { x: 0, y: 0, z: nodeD / 2 + 0.06, order: 6 });
    const strip = addGlowBox(ng, nodeW * 0.62, 0.075, 0.08, color, 1, 1.5);
    strip.position.set(0, nodeH / 2 + 0.04, nodeD / 2 + 0.04);
    const strip2 = addGlowBox(ng, 0.30, 0.05, 0.06, color, 0.8, 1.2);
    strip2.position.set(0, -nodeH / 2 - 0.04, nodeD / 2 + 0.02);
    ng.position.set(pos[0], pos[1], 0.05);
    g.add(ng);
    return { group: ng, slab, face, strip, strip2, x: pos[0], y: pos[1] };
  }
  const nodeA = node(A_TEXT, posA, ACCENT);
  const nodeB = node(B_TEXT, posB, ACCENT2);

  // arrow: shaft box + cone head + 3 travelling dots, built along +X then rotated for portrait
  const arrowG = new THREE.Group();
  const shaftStart = VERT ? -0.25 : -0.40;
  const shaftLen = 0.92;
  const shaftMat = glowMat("#EAF3FF", 0.95, 1.1);
  const shaft = new THREE.Mesh(new THREE.BoxGeometry(shaftLen, 0.085, 0.085), shaftMat);
  shaft.position.set(shaftStart, 0, 0.22);
  shaft.castShadow = true;
  arrowG.add(shaft);
  const headMat = glowMat(ACCENT, 1, 1.4);
  const head = new THREE.Mesh(new THREE.ConeGeometry(0.21, 0.46, 4), headMat);
  head.rotation.z = -Math.PI / 2;
  head.rotation.x = Math.PI / 4;
  head.position.set(shaftStart + shaftLen + 0.17, 0, 0.22);
  head.castShadow = true;
  arrowG.add(head);
  const dots = [];
  for (let i = 0; i < 3; i += 1) {
    const dm = new THREE.MeshBasicMaterial({ color: new THREE.Color(i === 1 ? ACCENT2 : ACCENT), transparent: true, opacity: 0.95, toneMapped: false });
    dm.userData.baseOpacity = 0.95;
    const d = new THREE.Mesh(new THREE.SphereGeometry(0.065, 12, 12), dm);
    d.position.set(shaftStart, 0.16, 0.30);
    arrowG.add(d);
    dots.push(d);
  }
  if (VERT) arrowG.rotation.z = -Math.PI / 2;
  const arrowY = VERT ? 0.10 : 0.0;
  arrowG.position.y = arrowY;
  g.add(arrowG);

  const kFit = KICKER ? makeTextTex({ text: KICKER, tw: 1100, px: 58, minPx: 38, maxW: 880, maxLines: 1, padX: 50, padTop: 20, align: "center", kickerColor: ACCENT }) : null;
  let kPlane = null;
  if (kFit) {
    kPlane = addTextPlane(g, { ...kFit, h: kFit.h * 0.8 }, { x: 0, y: VERT ? 1.85 : 1.32, z: 0.12, order: 6 });
  }
  // tiny step chips under the title: 1 -> 2
  const stepMats = [glowMat(ACCENT, 0.85, 1.0), glowMat(ACCENT2, 0.85, 1.0)];
  const steps = stepMats.map((m, i) => {
    const d = new THREE.Mesh(new THREE.BoxGeometry(0.20, 0.055, 0.05), m);
    d.position.set((i === 0 ? -0.42 : 0.42), VERT ? 1.55 : 1.02, -0.15);
    g.add(d);
    return d;
  });
  const particles = addParticles(g, 14, 5.4, 2.6, { seed: 303, zBase: -0.35, geoSize: 0.045 });
  return {
    group: g, layers: ["node A slab + face + label", "node B slab + face + label",
      "accent strips on nodes", "arrow shaft + cone head", "3 travelling energy dots",
      "step chips", "title plane", "14 drifting particles", "shadow catcher"],
    cameraMode: "orbit-z", cameraMove: `push ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.46 rad orbit and slight descend`,
    entrance: 0.55, exit: 0.28, scale: (FULL ? 0.88 : 0.48) * PK, rise: 0.65,
    update(t, s, fade) {
      g.position.set(0, LAYOUT_CFG[LAYOUT].baseY - 0.62 * (1 - s.e) + 0.012 * Math.sin(t * 1.4) - 0.04 * (1 - s.eo) -
        (FULL ? 0.38 : 0.28), -0.28 * (1 - s.er));
      g.rotation.set(0.18 * (1 - s.er), -0.22 * (1 - s.er) + 0.022 * Math.sin(t * 0.8), 0.01 * Math.sin(t * 0.6));
      g.scale.setScalar(this.scale * (0.86 + 0.14 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      // nodes enter from their side, staggered, with a depth tilt
      const ap = easeOutBack(clamp01(t / 0.46), 1.2);
      const bp = easeOutBack(clamp01((t - 0.16) / 0.46), 1.2);
      const adx = VERT ? 0 : -0.85, bdx = VERT ? 0 : 0.85;
      const ady = VERT ? 0.45 : 0, bdy = VERT ? -0.45 : 0;
      nodeA.group.position.set(nodeA.x + adx * (1 - clamp01(t / 0.5)), nodeA.y + ady * (1 - clamp01(t / 0.5)),
        0.05 + 0.02 * Math.sin(t * 1.2));
      nodeA.group.rotation.y = 0.42 * (1 - clamp01(t / 0.5)) + 0.02 * Math.sin(t * 1.0);
      nodeA.group.rotation.x = 0.14 * Math.sin(t * 0.9);
      nodeB.group.position.set(nodeB.x + bdx * (1 - clamp01((t - 0.16) / 0.5)), nodeB.y + bdy * (1 - clamp01((t - 0.16) / 0.5)),
        0.05 + 0.02 * Math.sin(t * 1.2 + 1.4));
      nodeB.group.rotation.y = -0.42 * (1 - clamp01((t - 0.16) / 0.5)) - 0.02 * Math.sin(t * 1.0 + 1.2);
      nodeB.group.rotation.x = 0.14 * Math.sin(t * 0.9 + 1.1);
      [nodeA, nodeB].forEach((n, i) => {
        const p = easeOutCubic(clamp01((t - 0.12 - i * 0.12) / 0.4));
        n.strip.scale.x = Math.max(0.001, p);
        n.strip2.scale.x = Math.max(0.001, easeOutCubic(clamp01((t - 0.3 - i * 0.1) / 0.36)));
      });
      // arrow draws from A to B, head pops, dots stream along
      const arp = easeOutCubic(clamp01((t - 0.34) / 0.48));
      const hp = easeOutBack(clamp01((t - 0.55) / 0.40), 1.8);
      shaft.scale.x = Math.max(0.001, arp);
      shaft.position.x = shaftStart + (shaftLen * arp) / 2;
      head.scale.setScalar(Math.max(0.001, hp));
      head.position.x = shaftStart + shaftLen * arp + 0.17;
      head.rotation.z = -Math.PI / 2 + 0.03 * Math.sin(t * 1.8);
      dots.forEach((d, i) => {
        const tt = ((t * 0.85 + i / 3) % 1);
        const dp = easeInOutCubic(tt);
        d.position.x = shaftStart + shaftLen * dp;
        d.position.y = 0.17 + 0.05 * Math.sin(tt * Math.PI);
        d.material.opacity = (0.35 + 0.65 * Math.sin(tt * Math.PI)) * fade;
        d.scale.setScalar(0.6 + 0.7 * Math.sin(tt * Math.PI));
      });
      shaftMat.emissiveIntensity = 0.95 + 0.25 * Math.sin(t * 2.2);
      headMat.emissiveIntensity = 1.15 + 0.35 * Math.sin(t * 2.0 + 0.6);
      if (kPlane) kPlane.position.y = (VERT ? 1.85 : 1.32) + 0.015 * Math.sin(t * 1.2);
      steps.forEach((d, i) => {
        const sp = easeOutBack(clamp01((t - 0.25 - i * 0.12) / 0.4), 1.5);
        d.scale.setScalar(Math.max(0.001, sp));
        d.rotation.y = 0.6 * Math.sin(t * 1.4 + i * 1.5);
      });
      particles.forEach((pt) => {
        const pp = easeOutCubic(clamp01((t - 0.15 - pt.phase * 0.06) / 0.5));
        pt.mesh.position.set(pt.bx + 0.06 * Math.sin(t * pt.speed + pt.phase),
          pt.by + 0.05 * Math.cos(t * pt.speed * 0.8 + pt.phase), pt.bz + 0.08 * Math.sin(t * 0.6 + pt.phase));
        pt.mesh.rotation.set(t * 0.4 + pt.phase, t * 0.5 + pt.phase, 0);
        pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp));
      });
    },
  };
}

// ---- scene 4: source-card (credit / source) --------------------------------
function buildSource() {
  const g = new THREE.Group();
  const sheetW = 3.90, sheetH = 2.08, sheetD = 0.07;
  const sheets = [];
  const specs = [
    { x: 0.30, y: -0.20, z: -0.22, rz: -0.10, color: 0x0b1324, op: 0.82 },
    { x: -0.14, y: 0.11, z: -0.11, rz: -0.045, color: 0x101d36, op: 0.9 },
    { x: 0.0, y: 0.0, z: 0.0, rz: 0.0, color: 0x122340, op: 0.96 },
  ];
  specs.forEach((sp, i) => {
    const group = new THREE.Group();
    const slab = slabMesh(sheetW, sheetH, sheetD, sp.color, { opacity: sp.op, rough: 0.55, metal: 0.18, r: 0.14 });
    group.add(slab);
    if (i < 2) {
      // faint text lines on the sheets behind
      const lm = new THREE.MeshBasicMaterial({ color: 0x6f8fbd, transparent: true, opacity: 0.35, toneMapped: false });
      lm.userData.baseOpacity = 0.35;
      for (let k = 0; k < 3; k += 1) {
        const line = new THREE.Mesh(new THREE.BoxGeometry(sheetW * (0.55 - k * 0.08), 0.045, 0.02), lm);
        line.position.set(-sheetW * 0.32 + sheetW * (0.55 - k * 0.08) / 2, 0.42 - k * 0.24, sheetD / 2 + 0.02);
        group.add(line);
      }
    }
    group.position.set(sp.x, sp.y, sp.z);
    group.rotation.z = sp.rz;
    g.add(group);
    sheets.push({ group, ...sp, slab });
  });

  const kFit = makeTextTex({ text: KICKER || "स्रोत", tw: 1300, px: 64, minPx: 40, maxW: 1080, maxLines: 1, padX: 70, padTop: 16, kickerPx: 1, kicker: "", color: ACCENT, align: "left" });
  const kPlane = addTextPlane(g, { ...kFit, h: kFit.h * 0.72 }, { x: -0.02, y: sheetH / 2 - 0.34, z: sheetD / 2 + 0.10, order: 7 });
  const cFit = makeTextTex({ text: TEXT, tw: 1440, px: 84, minPx: 42, maxW: 1200, maxLines: 3, padX: 70, padTop: 30, color: "#F3F7FF", align: "left" });
  const cPlane = addTextPlane(g, { ...cFit, w: cFit.w * 0.94 }, { x: 0.0, y: -0.02, z: sheetD / 2 + 0.10, order: 7 });
  const rule = addGlowBox(g, sheetW * 0.78, 0.055, 0.04, ACCENT, 1, 1.4);
  rule.position.set(0, sheetH / 2 - 0.62, sheetD / 2 + 0.075);

  // official-looking seal coin at the lower right of the front sheet
  const seal = new THREE.Group();
  const sealMat = glowMat(ACCENT2, 0.95, 1.0);
  const coin = new THREE.Mesh(new THREE.CylinderGeometry(0.22, 0.22, 0.06, 32), sealMat);
  coin.rotation.x = Math.PI / 2;
  coin.castShadow = true;
  seal.add(coin);
  const sealRing = addRing(seal, 0.255, 0.018, ACCENT, 0, 0, 0.045, 0.9);
  seal.position.set(sheetW / 2 - 0.42, -sheetH / 2 + 0.38, 0.14);
  g.add(seal);

  // two decorative lines on the front sheet below the credit
  const lineMat = new THREE.MeshBasicMaterial({ color: 0x8faad4, transparent: true, opacity: 0.35, toneMapped: false });
  lineMat.userData.baseOpacity = 0.35;
  const lines = [0.62, 0.36].map((w, i) => {
    const m = new THREE.Mesh(new THREE.BoxGeometry(sheetW * w, 0.04, 0.02), lineMat);
    m.position.set(-sheetW / 2 + 0.30 + (sheetW * w) / 2, -sheetH / 2 + 0.46 - i * 0.14, sheetD / 2 + 0.09);
    g.add(m);
    return m;
  });
  const particles = addParticles(g, 14, sheetW + 1.2, sheetH + 0.9, { seed: 404, zBase: -0.3, geoSize: 0.045 });
  const sweep = addSweep(g, sheetW, sheetH, 0.20);
  return {
    group: g, layers: ["3 stacked document sheets", "front sheet lines", "kicker plane",
      "credit plane", "accent rule", "3D seal coin + ring", "14 drifting particles",
      "light sweep", "shadow catcher"],
    cameraMode: "orbit-tilt", cameraMove: `push ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.40 rad orbit and gentle roll`,
    entrance: 0.50, exit: 0.26, scale: (FULL ? 0.95 : 0.60) * PK, rise: 0.65,
    update(t, s, fade) {
      g.position.set(0.16 * (1 - s.er), LAYOUT_CFG[LAYOUT].baseY - 0.65 * (1 - s.e) + 0.012 * Math.sin(t * 1.4) - 0.04 * (1 - s.eo), -0.28 * (1 - s.er));
      g.rotation.set(0.16 * (1 - s.er), -0.28 * (1 - s.er) + 0.03 * Math.sin(t * 0.85), 0.018 * Math.sin(t * 0.7));
      g.scale.setScalar(this.scale * (0.84 + 0.16 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      sheets.forEach((sh, i) => {
        const sp = easeOutBack(clamp01((t - 0.08 - i * 0.11) / 0.48), 1.15);
        sh.group.position.x = sh.x + (i === 0 ? 0.8 : i === 1 ? 0.38 : 0) * (1 - clamp01((t - 0.06 - i * 0.11) / 0.5));
        sh.group.position.y = sh.y - 0.30 * (1 - clamp01((t - 0.06 - i * 0.11) / 0.5));
        sh.group.rotation.z = sh.rz + (i === 0 ? 1 : i === 1 ? 0.5 : 0) * 0.45 * (1 - clamp01((t - 0.06 - i * 0.11) / 0.56));
        sh.group.rotation.y = 0.05 * Math.sin(t * 0.8 + i * 0.8) * (i === 2 ? 1 : 0.5);
        sh.group.scale.setScalar(Math.max(0.001, 0.35 + 0.65 * sp));
      });
      kPlane.position.y = sheetH / 2 - 0.34 + 0.012 * Math.sin(t * 1.2);
      rule.scale.x = Math.max(0.001, easeOutCubic(clamp01((t - 0.24) / 0.40)));
      rule.position.x = -sheetW * 0.39 + (sheetW * 0.78 * easeOutCubic(clamp01((t - 0.24) / 0.40))) / 2;
      cPlane.position.y = -0.02 + 0.012 * Math.sin(t * 1.1 + 0.8);
      lines.forEach((ln, i) => {
        ln.scale.x = Math.max(0.001, easeOutCubic(clamp01((t - 0.34 - i * 0.09) / 0.38)));
      });
      const sealP = easeOutBack(clamp01((t - 0.30) / 0.48), 1.7);
      seal.scale.setScalar(Math.max(0.001, sealP));
      seal.rotation.z = 0.5 * t + 0.8 * (1 - clamp01((t - 0.3) / 0.7));
      seal.rotation.y = 0.25 * Math.sin(t * 1.1);
      sealMat.emissiveIntensity = 0.85 + 0.3 * Math.sin(t * 1.5);
      sealRing.material.emissiveIntensity = 0.8 + 0.3 * Math.sin(t * 1.3 + 0.8);
      particles.forEach((pt) => {
        const pp = easeOutCubic(clamp01((t - 0.14 - pt.phase * 0.07) / 0.5));
        pt.mesh.position.set(pt.bx + 0.05 * Math.sin(t * pt.speed + pt.phase),
          pt.by + 0.06 * Math.cos(t * pt.speed * 0.8 + pt.phase), pt.bz + 0.08 * Math.sin(t * 0.6 + pt.phase));
        pt.mesh.rotation.set(t * 0.4 + pt.phase, t * 0.5 + pt.phase, 0);
        pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp));
      });
      const sw = clamp01((t - 0.40) / 0.80);
      if (sw > 0 && sw < 1) {
        sweep.mesh.position.x = -(sheetW / 2 + 0.55) + (sheetW + 1.1) * easeInOutSine(sw);
        sweep.mat.opacity = Math.sin(Math.PI * sw) * 0.26 * fade;
      } else sweep.mat.opacity = 0;
    },
  };
}

// ---- scene 5: icon (symbol scene) -----------------------------------------
function buildIcon() {
  const g = new THREE.Group();
  const iconG = new THREE.Group();
  iconG.position.set(0, 0.56, 0.22);
  g.add(iconG);

  let hands = [];
  if (ICON === "alert") {
    const triShape = new THREE.Shape();
    triShape.moveTo(0, 0.72); triShape.lineTo(-0.72, -0.52); triShape.lineTo(0.72, -0.52); triShape.closePath();
    const tri = new THREE.Mesh(new THREE.ExtrudeGeometry(triShape, { depth: 0.18, bevelEnabled: true, bevelThickness: 0.04, bevelSize: 0.04, bevelSegments: 3 }),
      glowMat(ACCENT, 0.96, 1.0));
    tri.geometry.translate(0, 0, -0.09);
    tri.castShadow = true;
    iconG.add(tri);
    const bar = addGlowBox(iconG, 0.13, 0.38, 0.08, "#0b1220", 1, 0.2);
    bar.position.set(0, 0.06, 0.16);
    bar.material.color.set(0x0b1220); bar.material.emissive.set(0x0b1220);
    const dot = new THREE.Mesh(new THREE.SphereGeometry(0.085, 16, 16), new THREE.MeshBasicMaterial({ color: 0x0b1220, toneMapped: false }));
    dot.position.set(0, -0.30, 0.17);
    iconG.add(dot);
  } else if (ICON === "check") {
    const ring = addRing(iconG, 0.62, 0.075, ACCENT2, 0, 0, 0.0, 1);
    const disc = new THREE.Mesh(new THREE.CylinderGeometry(0.50, 0.50, 0.10, 40), glowMat("#0f2038", 0.9, 0.2));
    disc.rotation.x = Math.PI / 2;
    iconG.add(disc);
    const tickMat = glowMat("#F4FFF9", 1, 1.1);
    const c1 = new THREE.Mesh(new THREE.BoxGeometry(0.20, 0.52, 0.10), tickMat);
    c1.position.set(-0.16, -0.08, 0.20); c1.rotation.z = -0.72;
    const c2 = new THREE.Mesh(new THREE.BoxGeometry(0.20, 0.86, 0.10), tickMat);
    c2.position.set(0.22, 0.06, 0.22); c2.rotation.z = 0.78;
    c1.castShadow = true; c2.castShadow = true;
    iconG.add(c1, c2);
    ring.material.emissiveIntensity = 1.1;
  } else if (ICON === "clock") {
    const back = new THREE.Mesh(new THREE.CylinderGeometry(0.58, 0.58, 0.16, 44), glowMat("#0f1e36", 0.92, 0.2));
    back.rotation.x = Math.PI / 2; back.castShadow = true;
    iconG.add(back);
    addRing(iconG, 0.61, 0.065, ACCENT, 0, 0, 0.01, 1);
    for (let i = 0; i < 12; i += 1) {
      const a = (i / 12) * Math.PI * 2;
      const tick = addGlowBox(iconG, 0.035, i % 3 === 0 ? 0.11 : 0.065, 0.03, "#dff2ff", 0.9, 0.7);
      tick.position.set(Math.sin(a) * 0.45, Math.cos(a) * 0.45, 0.13);
      tick.rotation.z = -a;
    }
    const hourPivot = new THREE.Group(), minPivot = new THREE.Group();
    hourPivot.position.set(0, 0, 0.16); minPivot.position.set(0, 0, 0.19);
    const handMat = glowMat("#F7F8FB", 1, 0.6);
    const hHand = new THREE.Mesh(new THREE.BoxGeometry(0.075, 0.32, 0.045), handMat);
    hHand.position.y = 0.16;
    const mHand = new THREE.Mesh(new THREE.BoxGeometry(0.052, 0.46, 0.04), glowMat(ACCENT, 1, 1.2));
    mHand.position.y = 0.23;
    hourPivot.add(hHand); minPivot.add(mHand);
    const hub = new THREE.Mesh(new THREE.SphereGeometry(0.075, 16, 16), glowMat(ACCENT2, 1, 1.0));
    hub.position.z = 0.23;
    iconG.add(hourPivot, minPivot, hub);
    hands = [hourPivot, minPivot];
  } else if (ICON === "shield") {
    const shape = new THREE.Shape();
    shape.moveTo(0, 0.74);
    shape.lineTo(0.60, 0.48); shape.lineTo(0.56, -0.16);
    shape.quadraticCurveTo(0.46, -0.52, 0, -0.76);
    shape.quadraticCurveTo(-0.46, -0.52, -0.56, -0.16);
    shape.lineTo(-0.60, 0.48); shape.closePath();
    const sh = new THREE.Mesh(new THREE.ExtrudeGeometry(shape, { depth: 0.18, bevelEnabled: true, bevelThickness: 0.04, bevelSize: 0.04, bevelSegments: 3 }),
      glowMat(ACCENT2, 0.95, 0.9));
    sh.geometry.translate(0, 0, -0.09); sh.castShadow = true;
    iconG.add(sh);
    const innerShape = new THREE.Shape();
    innerShape.moveTo(0, 0.54); innerShape.lineTo(0.44, 0.35); innerShape.lineTo(0.40, -0.10);
    innerShape.quadraticCurveTo(0.32, -0.38, 0, -0.55);
    innerShape.quadraticCurveTo(-0.32, -0.38, -0.40, -0.10);
    innerShape.lineTo(-0.44, 0.35); innerShape.closePath();
    const inner = new THREE.Mesh(new THREE.ExtrudeGeometry(innerShape, { depth: 0.05, bevelEnabled: false }), glowMat("#0d1a30", 0.92, 0.2));
    inner.geometry.translate(0, 0, 0.075);
    iconG.add(inner);
    const checkMat = glowMat("#F7FBFF", 1, 1.0);
    const t1 = new THREE.Mesh(new THREE.BoxGeometry(0.14, 0.34, 0.07), checkMat);
    t1.position.set(-0.11, -0.05, 0.16); t1.rotation.z = -0.72;
    const t2 = new THREE.Mesh(new THREE.BoxGeometry(0.14, 0.58, 0.07), checkMat);
    t2.position.set(0.14, 0.06, 0.17); t2.rotation.z = 0.78;
    iconG.add(t1, t2);
  } else if (ICON === "rupee") {
    const coin = new THREE.Mesh(new THREE.CylinderGeometry(0.58, 0.58, 0.16, 44), glowMat(ACCENT, 0.95, 1.0));
    coin.rotation.x = Math.PI / 2; coin.castShadow = true;
    iconG.add(coin);
    addRing(iconG, 0.61, 0.055, "#FFE2A8", 0, 0, 0.0, 1);
    const glyph = makeGlyphTex("₹", 300, "#122033", 340, 340);
    const glyphMesh = addTextPlane(iconG, { ...glyph, w: 0.85, h: 0.85 }, { x: 0, y: 0, z: 0.12, order: 6 });
    glyphMesh.material.opacity = 1;
  } else {
    // question / default: ring, question mark, two orbiting dots
    const ring = addRing(iconG, 0.62, 0.07, ACCENT2, 0, 0, 0.0, 1);
    const disc = new THREE.Mesh(new THREE.CylinderGeometry(0.50, 0.50, 0.10, 40), glowMat("#101f3a", 0.92, 0.2));
    disc.rotation.x = Math.PI / 2;
    iconG.add(disc);
    const glyph = makeGlyphTex("?", 330, "#F7F8FB", 360, 420);
    addTextPlane(iconG, { ...glyph, w: 0.78, h: 0.92 }, { x: 0, y: 0.0, z: 0.14, order: 6 });
    ring.material.emissiveIntensity = 1.05;
  }

  // icon halo ring orbiting the symbol
  const halo = addRing(g, 0.95, 0.022, ACCENT, 0, 0.56, -0.15, 0.75);
  const orbitDots = [];
  for (let i = 0; i < 3; i += 1) {
    const m = new THREE.MeshBasicMaterial({ color: new THREE.Color(i === 1 ? ACCENT2 : ACCENT), transparent: true, opacity: 0.95, toneMapped: false });
    m.userData.baseOpacity = 0.95;
    const d = new THREE.Mesh(new THREE.SphereGeometry(0.06, 12, 12), m);
    d.position.set(0, 0.56, 0.30);
    g.add(d);
    orbitDots.push(d);
  }

  const labFit = makeTextTex({ text: TEXT, tw: 1400, px: 82, minPx: 44, maxW: 1160, maxLines: 2, padX: 70, padTop: 34, align: "center", color: "#F5F8FF" });
  const labW = Math.min(4.15, labFit.w + 0.36), labH = labFit.h + 0.28;
  const labSlab = slabMesh(labW, labH, 0.14, 0x0c1427, { opacity: 0.9, rough: 0.42, metal: 0.2, r: 0.24 });
  const labY = -0.78;
  labSlab.position.set(0, labY, 0.02);
  g.add(labSlab);
  const labPlane = addTextPlane(g, labFit, { x: 0, y: labY + 0.02, z: 0.12, order: 7 });
  const kFit = KICKER ? makeTextTex({ text: KICKER, tw: 1000, px: 56, minPx: 36, maxW: 840, maxLines: 1, padX: 50, padTop: 18, align: "center", kickerColor: ACCENT }) : null;
  let kPlane = null;
  if (kFit) kPlane = addTextPlane(g, { ...kFit, h: kFit.h * 0.8 }, { x: 0, y: 1.44, z: 0.1, order: 6 });
  const particles = addParticles(g, 16, 4.6, 3.0, { seed: 505, zBase: -0.4, geoSize: 0.05 });
  const sweep = addSweep(g, labW, 0.7, 0.16);
  sweep.mesh.position.y = labY;
  return {
    group: g, layers: [`3D ${ICON} symbol geometry`, "symbol halo ring", "3 orbiting dots",
      "floating label slab", "label text plane", "kicker plane", "16 drifting particles",
      "light sweep", "shadow catcher"],
    cameraMode: "orbit-up", cameraMove: `push ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.52 rad orbit and slight lift`,
    entrance: 0.48, exit: 0.26, scale: (FULL ? 0.96 : 0.52) * PK, rise: 0.72,
    update(t, s, fade) {
      g.position.set(0, LAYOUT_CFG[LAYOUT].baseY - 0.72 * (1 - s.e) + 0.012 * Math.sin(t * 1.5) - 0.04 * (1 - s.eo), -0.28 * (1 - s.er));
      g.rotation.set(0.16 * (1 - s.er), -0.30 * (1 - s.er) + 0.025 * Math.sin(t * 0.85), 0.01 * Math.sin(t * 0.6));
      g.scale.setScalar(this.scale * (0.80 + 0.20 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      // symbol spins in 3D, then keeps a slow wobble and gentle bob
      const ip = easeOutBack(clamp01(t / 0.52), 1.35);
      iconG.scale.setScalar(Math.max(0.001, 0.30 + 0.70 * ip));
      iconG.rotation.y = 1.35 * (1 - clamp01(t / 0.62)) + 0.14 * Math.sin(t * 1.1);
      iconG.rotation.x = 0.12 * Math.sin(t * 0.9 + 0.4);
      iconG.rotation.z = 0.28 * (1 - clamp01(t / 0.6)) + 0.02 * Math.sin(t * 1.2);
      iconG.position.y = 0.56 + 0.03 * Math.sin(t * 1.45);
      if (hands.length === 2) {
        // clock hands push forward in time
        const p = clamp01(t / DUR);
        hands[0].rotation.z = -1.35 * easeOutCubic(p);
        hands[1].rotation.z = -2.6 * easeInOutCubic(clamp01((t - 0.15) / (DUR * 0.85)));
      }
      halo.scale.setScalar(Math.max(0.001, easeOutBack(clamp01((t - 0.12) / 0.55), 1.15)));
      halo.rotation.x = 0.72 + 0.16 * Math.sin(t * 0.8);
      halo.rotation.y = 0.22 * Math.sin(t * 0.65);
      halo.rotation.z = 0.40 * t;
      halo.material.emissiveIntensity = 0.75 + 0.35 * Math.sin(t * 1.5);
      orbitDots.forEach((d, i) => {
        const a = t * (1.1 + i * 0.15) + i * (Math.PI * 2 / 3);
        d.position.set(Math.cos(a) * 0.95, 0.56 + Math.sin(a) * 0.33, 0.24 + Math.sin(a) * 0.20);
        d.scale.setScalar(Math.max(0.001, easeOutCubic(clamp01((t - 0.15 - i * 0.08) / 0.4))));
      });
      const lp = easeOutBack(clamp01((t - 0.20) / 0.46), 1.15);
      labSlab.position.y = labY - 0.28 * (1 - lp);
      labSlab.rotation.x = 0.25 * (1 - lp);
      labPlane.position.y = labY + 0.02 - 0.28 * (1 - lp) + 0.012 * Math.sin(t * 1.2);
      if (kPlane) kPlane.position.y = 1.44 + 0.015 * Math.sin(t * 1.15);
      sweep.mesh.position.y = labSlab.position.y;
      sweep.mesh.position.z = 0.16;
      particles.forEach((pt) => {
        const pp = easeOutCubic(clamp01((t - 0.14 - pt.phase * 0.07) / 0.5));
        pt.mesh.position.set(pt.bx + 0.05 * Math.sin(t * pt.speed + pt.phase),
          pt.by + 0.06 * Math.cos(t * pt.speed * 0.8 + pt.phase), pt.bz + 0.08 * Math.sin(t * 0.6 + pt.phase));
        pt.mesh.rotation.set(t * 0.4 + pt.phase, t * 0.5 + pt.phase, 0);
        pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp));
      });
      const sw = clamp01((t - 0.40) / 0.80);
      if (sw > 0 && sw < 1) {
        sweep.mesh.position.x = -(labW / 2 + 0.45) + (labW + 0.9) * easeInOutSine(sw);
        sweep.mat.opacity = Math.sin(Math.PI * sw) * 0.26 * fade;
      } else sweep.mat.opacity = 0;
    },
  };
}

// ---- scene 6: end-card (closing title) ------------------------------------
function buildEndCard() {
  const g = new THREE.Group();
  const kick = KICKER || "धन्यवाद";
  const fit = makeTextTex({ text: TEXT, kicker: kick, tw: 1500, px: 104, minPx: 54, maxW: 1340, maxLines: 2 });
  const planeW = fit.w, planeH = fit.h;
  const slabW = planeW + 0.34, slabH = planeH + 0.26, DEPTH = 0.19;
  const slab = slabMesh(slabW, slabH, DEPTH, 0x0c1220, { opacity: 0.92, rough: 0.36, metal: 0.28, r: 0.22 });
  g.add(slab);
  const inset = new THREE.Mesh(new THREE.PlaneGeometry(planeW + 0.10, planeH + 0.08),
    new THREE.MeshStandardMaterial({ color: 0x131e34, roughness: 0.5, metalness: 0.15, transparent: true, opacity: 0.85 }));
  inset.material.userData.baseOpacity = 0.85;
  inset.position.z = DEPTH / 2 + 0.006;
  g.add(inset);
  const title = addTextPlane(g, fit, { x: 0, y: 0, z: DEPTH / 2 + 0.065, order: 6 });
  const bar = addGlowBox(g, 0.95, 0.075, 0.075, ACCENT, 1, 1.5);
  bar.position.set(-slabW / 2 + 0.62, slabH / 2 - 0.13, DEPTH / 2 + 0.075);
  const chips = [];
  const chipSpecs = [
    { x: slabW / 2 + 0.05, y: slabH / 2 - 0.05, z: 0.16, s: [0.34, 0.095, 0.075], rot: 0.55, color: ACCENT },
    { x: -slabW / 2 - 0.06, y: -slabH / 2 + 0.10, z: 0.13, s: [0.26, 0.085, 0.07], rot: -0.48, color: ACCENT2 },
    { x: slabW / 2 - 0.35, y: -slabH / 2 - 0.05, z: -0.30, s: [0.42, 0.10, 0.07], rot: 0.28, color: ACCENT },
  ];
  chipSpecs.forEach((sp, i) => {
    const m = addGlowBox(g, ...sp.s, sp.color, i === 2 ? 0.7 : 1, i === 2 ? 0.7 : 1.15);
    m.position.set(sp.x, sp.y, sp.z); m.rotation.z = sp.rot;
    chips.push({ mesh: m, spec: sp });
  });
  const r1 = addRing(g, 0.52, 0.024, ACCENT, slabW * 0.36, slabH * 0.34, -0.42, 0.9);
  const r2 = addRing(g, 0.30, 0.017, ACCENT2, -slabW * 0.38, -slabH * 0.36, -0.52, 0.85);
  const particles = addParticles(g, 20, slabW + 0.9, slabH + 0.6, { seed: 20261224, zBase: -0.25 });
  const sweep = addSweep(g, slabW, slabH, DEPTH / 2 + 0.085);
  return {
    group: g, layers: ["extruded slab", "inset panel", "title plane", "accent bar", "3 floating chips",
      "2 accent rings", "20 drifting particles", "light sweep", "shadow catcher"],
    cameraMode: "orbit-wide", cameraMove: `push ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with wide 0.60 rad orbit`,
    entrance: 0.52, exit: 0.30, scale: (FULL ? 1.00 : 0.56) * PK, rise: 0.78,
    update(t, s, fade) {
      g.position.set(0.42 * (1 - s.er), LAYOUT_CFG[LAYOUT].baseY - 0.78 * (1 - s.e) + 0.012 * Math.sin(t * 1.7) - 0.03 * (1 - s.eo), -0.35 * (1 - s.er));
      g.rotation.set(0.34 * (1 - s.er), -0.44 * (1 - s.er) + 0.025 * Math.sin(t * 0.9), 0.018 * Math.sin(t * 0.65));
      g.scale.setScalar(this.scale * (0.86 + 0.14 * s.e) * (0.965 + 0.035 * s.eo));
      fadeGroup(g, fade);
      const bp = easeOutCubic(clamp01((t - 0.18) / 0.42));
      bar.scale.x = Math.max(0.001, bp);
      bar.position.x = -slabW / 2 + 0.15 + 0.475 * bp;
      chips.forEach((c, i) => {
        const cp = easeOutCubic(clamp01((t - 0.24 - i * 0.08) / 0.40));
        const sp = c.spec, dx = sp.x > 0 ? 0.28 : -0.28;
        c.mesh.position.x = sp.x + dx * (1 - cp);
        c.mesh.position.y = sp.y + 0.10 * Math.sin(t * 0.9 + i * 1.7) * cp;
        c.mesh.rotation.z = sp.rot + 0.25 * (1 - cp);
        c.mesh.scale.setScalar(Math.max(0.001, cp));
      });
      [r1, r2].forEach((r, i) => {
        const rp = easeOutBack(clamp01((t - 0.12 - i * 0.10) / 0.62), 1.1);
        r.scale.setScalar(Math.max(0.001, rp));
        r.rotation.z = (i === 0 ? 0.65 : -0.9) * t + 0.5 + 1.2 * (1 - clamp01((t - 0.1) / 0.9));
        r.rotation.x = 0.35 * Math.sin(t * 0.6 + i * 1.4);
        r.rotation.y = 0.25 * Math.cos(t * 0.5 + i);
        r.material.emissiveIntensity = 0.7 + 0.35 * Math.sin(t * 1.4 + i * 2.0);
      });
      particles.forEach((pt) => {
        const pp = easeOutCubic(clamp01((t - 0.16 - pt.phase * 0.08) / 0.55));
        pt.mesh.position.set(pt.bx + 0.06 * Math.sin(t * pt.speed + pt.phase),
          pt.by + 0.07 * Math.cos(t * pt.speed * 0.8 + pt.phase),
          pt.bz + 0.10 * Math.sin(t * 0.6 + pt.phase * 1.3));
        pt.mesh.rotation.set(t * 0.5 + pt.phase, t * 0.7 + pt.phase, 0);
        pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp * (0.82 + 0.18 * Math.sin(t * 1.8 + pt.phase))));
      });
      const sw = clamp01((t - 0.44) / 0.82);
      if (sw > 0 && sw < 1) {
        sweep.mesh.position.x = -(slabW / 2 + 0.55) + (slabW + 1.1) * easeInOutSine(sw);
        sweep.mat.opacity = Math.sin(Math.PI * sw) * 0.32 * fade;
      } else sweep.mat.opacity = 0;
    },
  };
}

const builders = { phrase: buildPhrase, "stat-card": buildStat, diagram: buildDiagram,
  "source-card": buildSource, icon: buildIcon, "end-card": buildEndCard };
const built = (builders[SCENE] || buildPhrase)();
const group = built.group;
scene.add(group);

function placeCamera(t, mode) {
  const p = easeInOutSine(clamp01(t / DUR));
  if (mode === "push-low") {
    const theta = -0.20 + 0.38 * p;
    camera.position.set(0.34 * Math.sin(theta), 0.02 + 0.06 * Math.sin(theta * 0.8), CAM_FAR + (CAM_NEAR - CAM_FAR) * p);
    camera.lookAt(0.04 * Math.sin(theta), -0.06, 0);
  } else if (mode === "orbit-z") {
    const theta = -0.24 + 0.46 * p;
    camera.position.set(0.40 * Math.sin(theta), 0.34 - 0.16 * p + 0.06 * Math.sin(theta), CAM_FAR + (CAM_NEAR - CAM_FAR) * p + 0.25);
    camera.lookAt(0.05 * Math.sin(theta), -0.18 - 0.20 * p, 0);
  } else if (mode === "orbit-tilt") {
    const theta = -0.22 + 0.40 * p;
    camera.position.set(0.36 * Math.sin(theta), 0.16 + 0.08 * Math.sin(theta * 1.3), CAM_FAR + (CAM_NEAR - CAM_FAR) * p);
    camera.lookAt(0.04 * Math.sin(theta), 0.0, 0);
  } else if (mode === "orbit-up") {
    const theta = -0.28 + 0.52 * p;
    camera.position.set(0.42 * Math.sin(theta), 0.16 + 0.22 * p, CAM_FAR + (CAM_NEAR - CAM_FAR) * p);
    camera.lookAt(0.04 * Math.sin(theta), 0.18, 0);
  } else if (mode === "orbit-wide") {
    const theta = -0.30 + 0.60 * p;
    camera.position.set(0.42 * Math.sin(theta), 0.22 + 0.10 * Math.sin(theta * 0.8), CAM_FAR + (CAM_NEAR - CAM_FAR) * p);
    camera.lookAt(0.05 * Math.sin(theta), 0.02, 0);
  } else {
    const theta = -0.32 + 0.64 * p;
    camera.position.set(0.42 * Math.sin(theta), 0.24 + 0.12 * Math.sin(theta * 0.8), CAM_FAR + (CAM_NEAR - CAM_FAR) * p);
    camera.lookAt(0.05 * Math.sin(theta), 0.04, 0);
  }
  camera.rotation.z += 0.004 * Math.sin(t * 0.8);
}

function setTime(t) {
  const s = entranceState(t, built.entrance, built.exit);
  built.update(t, s, s.fade);
  placeCamera(t, built.cameraMode);
  key.position.x = -3.2 + 0.55 * Math.sin(t * 0.55);
  key.position.y = 4.2 - 0.25 * Math.sin(t * 0.45);
  key.intensity = 2.1 + 0.18 * Math.sin(t * 1.1);
  rim.intensity = 1.35 + 0.35 * Math.sin(t * 1.3);
  fill.intensity = 0.72 + 0.20 * Math.sin(t * 0.9 + 0.8);
}

// ---- frames ----------------------------------------------------------------
fs.mkdirSync(OUT, { recursive: true });
for (const f of fs.readdirSync(OUT)) if (/^\d{4}\.png$/.test(f) || f === "marker.json") fs.rmSync(path.join(OUT, f));

const outCanvas = createCanvas(W, H);
const octx = outCanvas.getContext("2d");
const img = octx.createImageData(W, H);
const raw = new Uint8Array(W * H * 4);
const frames = Math.round(DUR * FPS);
const premultiplied = Boolean(renderer.getContextAttributes().premultipliedAlpha);
const started = Date.now();

function readRaw(rgba) {
  gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, rgba);
}

for (let i = 0; i < frames; i += 1) {
  const t = i / FPS;
  setTime(t);
  renderer.render(scene, camera);
  readRaw(raw);
  for (let y = 0; y < H; y += 1) {
    const src = (H - 1 - y) * W * 4;
    const dst = y * W * 4;
    if (premultiplied) {
      for (let x = 0; x < W * 4; x += 4) {
        const a = raw[src + x + 3];
        if (a === 0) { img.data[dst + x] = 0; img.data[dst + x + 1] = 0; img.data[dst + x + 2] = 0; img.data[dst + x + 3] = 0; continue; }
        const k = 255 / a;
        img.data[dst + x] = Math.min(255, Math.round(raw[src + x] * k));
        img.data[dst + x + 1] = Math.min(255, Math.round(raw[src + x + 1] * k));
        img.data[dst + x + 2] = Math.min(255, Math.round(raw[src + x + 2] * k));
        img.data[dst + x + 3] = a;
      }
    } else {
      img.data.set(raw.subarray(src, src + W * 4), dst);
    }
  }
  octx.putImageData(img, 0, 0);
  fs.writeFileSync(path.join(OUT, `${String(i + 1).padStart(4, "0")}.png`), outCanvas.toBuffer("image/png"));
}
const ms = Date.now() - started;

// measure the foreground only (hide the opaque backdrop) at the peak frame:
// gives the true content bbox for the safe-area and caption-band gates
const peakIdx = Math.max(0, Math.min(frames - 1, Math.floor(frames / 2)));
backdrop.visible = false;
setTime(peakIdx / FPS);
renderer.render(scene, camera);
readRaw(raw);
let minX = W, maxX = -1, minY = H, maxY = -1, alphaPx = 0;
for (let y = 0; y < H; y += 1) {
  const row = (H - 1 - y) * W * 4;           // readPixels is bottom-up -> top-down y
  for (let x = 0; x < W; x += 1) {
    if (raw[row + x * 4 + 3] > 8) {
      alphaPx += 1;
      if (x < minX) minX = x; if (x > maxX) maxX = x;
      if (y < minY) minY = y; if (y > maxY) maxY = y;
    }
  }
}
backdrop.visible = FULL;
const safeMargins = { top: Math.round(H * 0.08), bottom: Math.round(H * 0.08), side: Math.round(W * 0.06) };
const captionBandTop = Math.round(H * CAPTION_BAND_FRAC);
const bbox = alphaPx ? [minX, minY, maxX, maxY] : null;
const visible = alphaPx >= Math.round(W * H * 0.01);
const insideSafe = Boolean(bbox && bbox[0] >= safeMargins.side && bbox[2] <= W - safeMargins.side
  && bbox[1] >= safeMargins.top && bbox[3] <= H - safeMargins.bottom);
const aboveCaptionBand = Boolean(bbox && bbox[3] <= captionBandTop);

const marker = {
  scene: SCENE, layout: LAYOUT, opaque: FULL,
  engine: "three.js", revision: THREE.REVISION,
  webgl: gl.getParameter(gl.VERSION), renderer: "webgl-raub + glfw-raub (invisible window)",
  frames, fps: FPS, duration: DUR, width: W, height: H, alpha: !FULL,
  text: TEXT, kicker: KICKER, label: LABEL || undefined, a: A_TEXT, b: B_TEXT, icon: ICON,
  lines: (SCENE === "phrase" || SCENE === "end-card" || SCENE === "stat-card" || SCENE === "source-card") ? TEXT : undefined,
  font: family, render_ms: ms,
  out: OUT, marker: path.join(OUT, "marker.json"), generated: new Date().toISOString(),
  animation: {
    layers: built.layers,
    camera_move: built.cameraMove,
    entrance_s: built.entrance, exit_s: built.exit,
    readable_hold_s: Math.round(Math.max(0, DUR - built.entrance - built.exit) * 100) / 100,
    easing: ["easeOutBack entrance", "easeOutCubic stagger", "easeInOutCubic arrow/fill", "easeInOutSine camera/exit"],
  },
  safe: {
    source: "foreground alpha at peak frame", bbox, alpha_px: alphaPx,
    coverage: Math.round((alphaPx / (W * H)) * 10000) / 10000,
    visible, inside_safe: insideSafe, above_caption_band: aboveCaptionBand,
    caption_band_top: captionBandTop, safe: safeMargins,
  },
};
fs.writeFileSync(path.join(OUT, "marker.json"), JSON.stringify(marker, null, 2) + "\n");
doc.hide();
if (JSON_OUT) process.stdout.write(JSON.stringify(marker) + "\n");
else console.log(`motion3d: ${SCENE} [${LAYOUT}] ${frames} frames ${W}x${H}@${FPS} in ${ms} ms -> ${OUT}`);
process.exit(0);
