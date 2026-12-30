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
// A full-screen card covers the WHOLE frame (no split screen, no reserved band):
// captions are cut inside its span so the picture never looks half-covered.
// Inset cards are compact corner panels, never a half-frame split.
const RESERVE = 0;
const H_V = H;
// face box (x,y,w,h in full-frame pixels) from the caption stage's face boxes
const FACE_BOX = (() => {
  const p = String(args.face || "").split(",").map(Number);
  return p.length === 4 && p.every(Number.isFinite) ? p : null;
})();
// keep-out box (x0,y0,x1,y1 in full-frame pixels): the clear area around a
// presenter silhouette. Content shrinks and shifts to fit inside it while the
// opaque backdrop stays full-bleed behind the presenter.
const KEEPOUT = (() => {
  const p = String(args.keepout || "").split(",").map(Number);
  return p.length === 4 && p.every(Number.isFinite) && p[2] > p[0] && p[3] > p[1] ? p : null;
})();
const TEXT = String(args.text || "यह एक टेस्ट है");
const KICKER = String(args.kicker || "");
const A_TEXT = String(args.a || "पहले");
const B_TEXT = String(args.b || "बाद में");
const ICON = String(args.icon || "question").toLowerCase();
// local icon pack: an SVG from a local Iconify set (or a PNG from Kenney)
const ICON_SVG = String(args["icon-svg"] || "");
const ICON_SET = String(args["icon-set"] || "");
const ICON_NAME = String(args["icon-name"] || "");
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
const { createCanvas, GlobalFonts, loadImage } = require("@napi-rs/canvas");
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
  const kH = kicker ? kPx + 24 : 0;
  const lineH = Math.round(bodyPx * 1.38);
  const th = Math.round(padTop * 2 + kH + Math.max(1, lines.length) * lineH);
  const canvas = createCanvas(tw, th);
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, tw, th);
  ctx.textBaseline = "middle";
  ctx.textAlign = align;
  if ("letterSpacing" in ctx) ctx.letterSpacing = `${letterSpacing}px`;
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

// One independently animatable text plane: kicker, main title or detail line.
function makeLineTex({
  text, tw = 1400, px = 100, minPx = 42, maxLines = 1, maxW = 0, padX = 70,
  padTop = 26, color = "#F7F8FB", align = "left", maxChars = 0,
  letterSpacing = 0, shadow = true,
} = {}) {
  const width = maxW || (tw - padX * 2);
  const fit = fitText(text, px, { maxW: width, maxLines, minPx, maxChars });
  const lines = fit.lines, bodyPx = fit.px;
  const lineH = Math.round(bodyPx * 1.38);
  const th = Math.max(8, Math.round(padTop * 2 + Math.max(1, lines.length) * lineH));
  const canvas = createCanvas(tw, th);
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, tw, th);
  ctx.textBaseline = "middle";
  ctx.textAlign = align;
  if ("letterSpacing" in ctx) ctx.letterSpacing = `${letterSpacing}px`;
  const ax = align === "center" ? tw / 2 : padX;
  ctx.font = `bold ${bodyPx}px "${family}"`;
  ctx.fillStyle = color;
  if (shadow) {
    ctx.shadowColor = "rgba(0,0,0,0.55)";
    ctx.shadowBlur = 16;
    ctx.shadowOffsetY = 8;
  }
  lines.forEach((ln, i) => {
    ctx.fillText(ln, ax, padTop + lineH * i + lineH * 0.5);
  });
  ctx.shadowColor = "transparent";
  return { tex: dataTexture(canvas), w: tw / PX, h: th / PX, tw, th, px: bodyPx,
           lines, text: fit.text, canvas };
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

// ---- local icon image (Iconify SVG or Kenney PNG), loaded once --------
// No network: the file was already resolved to a local set by scripts/_icons.py.
let ICON_IMG = null;
let ICON_SRC = "built-in-shapes";
if (ICON_SVG && fs.existsSync(ICON_SVG)) {
  try {
    const buf = fs.readFileSync(ICON_SVG);
    if (/\.svg$/i.test(ICON_SVG)) {
      // stroke icons use currentColor: paint them white for the dark panel
      const tinted = Buffer.from(buf.toString("utf8").replace(/currentColor/g, "#ffffff"), "utf8");
      ICON_IMG = await loadImage(tinted);
    } else {
      ICON_IMG = await loadImage(buf);
    }
    ICON_SRC = ICON_SET ? `local:${ICON_SET}` : "local";
  } catch (err) {
    console.error(`WARN motion3d: icon image skipped (${ICON_SVG}): ${err && err.message ? err.message : err}`);
    ICON_IMG = null;
  }
}

function makeIconTex(img, tw = 430, th = 430) {
  const canvas = createCanvas(tw, th);
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, tw, th);
  const pad = 20;
  const scale = Math.min((tw - pad * 2) / img.width, (th - pad * 2) / img.height);
  const w = img.width * scale, h = img.height * scale;
  const dx = (tw - w) / 2, dy = (th - h) / 2;
  ctx.shadowColor = "rgba(90,200,250,0.85)";
  ctx.shadowBlur = 20;
  ctx.drawImage(img, dx, dy, w, h);
  ctx.shadowColor = "transparent";
  ctx.shadowBlur = 0;
  ctx.drawImage(img, dx, dy, w, h);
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
if (RESERVE > 0) renderer.setViewport(0, RESERVE, W, H_V);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.LinearSRGBColorSpace;

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(32, W / H_V, 0.1, 100);
const CAM_FAR = 9.3;
const CAM_NEAR = 7.0;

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

// full-screen opaque backdrop (child of the camera so it always fills the frame).
// A shader animated by uTime moves the gradient, glows and diagonal light bands.
const backdropMat = new THREE.ShaderMaterial({
  transparent: false, depthTest: false, depthWrite: false,
  uniforms: {
    uTime: { value: 0 },
    uAccent: { value: new THREE.Color(ACCENT) },
    uAccent2: { value: new THREE.Color(ACCENT2) },
  },
  vertexShader: `varying vec2 vUv;
    void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
  fragmentShader: `precision highp float;
    varying vec2 vUv; uniform float uTime; uniform vec3 uAccent; uniform vec3 uAccent2;
    void main() {
      vec2 p = vUv; float t = uTime;
      vec3 base = mix(vec3(0.022,0.036,0.085), vec3(0.070,0.108,0.215), smoothstep(0.0,1.0,p.y));
      base += 0.030 * vec3(0.25,0.45,0.85) * sin((p.x + p.y) * 3.2 + t * 0.45);
      base += 0.018 * vec3(0.9,0.55,0.2) * sin((p.x - p.y) * 4.0 - t * 0.32);
      vec2 c1 = vec2(0.72 + 0.08*sin(t*0.33), 0.76 + 0.06*cos(t*0.27));
      vec2 c2 = vec2(0.18 + 0.07*cos(t*0.29), 0.20 + 0.06*sin(t*0.36));
      float g1 = exp(-dot(p-c1,p-c1) * 7.5);
      float g2 = exp(-dot(p-c2,p-c2) * 8.5);
      base += uAccent * g1 * 0.42 + uAccent2 * g2 * 0.32;
      float band = smoothstep(0.965, 1.0, sin((p.x*0.75 + p.y)*5.0 + t*0.55)*0.5+0.5);
      base += vec3(0.55,0.75,1.0) * band * 0.035;
      vec2 grid = abs(fract(p * vec2(14.0, 14.0)) - 0.5);
      base += vec3(0.55,0.75,1.0) * (1.0 - smoothstep(0.0, 0.022, min(grid.x, grid.y))) * 0.022;
      float vig = smoothstep(0.34, 0.92, length((p - 0.5) * vec2(1.08, 1.0)));
      base *= 1.0 - 0.30 * vig;
      gl_FragColor = vec4(base, 1.0);
    }`,
});
const backdrop = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), backdropMat);
backdrop.position.set(0, 0, -5);
backdrop.renderOrder = -100;
const bgH = 2 * 5 * Math.tan((32 * Math.PI / 180) / 2) * 1.06;
backdrop.scale.set(bgH * (W / H_V), bgH, 1);
backdrop.visible = FULL;
scene.add(camera);
camera.add(backdrop);

// soft edge vignette over the finished full-frame picture (never over inset alpha)
const vigCanvas = createCanvas(256, 256);
{
  const c = vigCanvas.getContext("2d");
  const rg = c.createRadialGradient(128, 128, 62, 128, 128, 178);
  rg.addColorStop(0, "rgba(0,0,0,0)");
  rg.addColorStop(0.72, "rgba(0,0,0,0.06)");
  rg.addColorStop(1, "rgba(0,0,0,0.58)");
  c.fillStyle = rg; c.fillRect(0, 0, 256, 256);
}
const vigMat = new THREE.MeshBasicMaterial({
  map: dataTexture(vigCanvas), transparent: true, depthTest: false, depthWrite: false,
  toneMapped: false, opacity: 1,
});
const vignette = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), vigMat);
vignette.position.set(0, 0, -4.55);
vignette.scale.set(bgH * (W / H_V), bgH, 1);
vignette.renderOrder = 900;
vignette.visible = FULL;
camera.add(vignette);

// soft radial glow sprite used as a warm halo behind panels
const haloTex = (() => {
  const c = createCanvas(256, 256);
  const x = c.getContext("2d");
  const g = x.createRadialGradient(128, 128, 4, 128, 128, 128);
  g.addColorStop(0, "rgba(255,255,255,0.95)");
  g.addColorStop(0.42, "rgba(255,255,255,0.32)");
  g.addColorStop(1, "rgba(255,255,255,0)");
  x.fillStyle = g; x.fillRect(0, 0, 256, 256);
  return dataTexture(c);
})();

function addHalo(group, { x = 0, y = 0, z = -0.42, w = 5.8, h = 4.2, color = ACCENT, opacity = 0.24 } = {}) {
  const mat = new THREE.MeshBasicMaterial({
    map: haloTex, color: new THREE.Color(color), transparent: true, opacity,
    blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false,
  });
  mat.userData.baseOpacity = opacity;
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), mat);
  mesh.position.set(x, y, z);
  mesh.renderOrder = -5;
  group.add(mesh);
  return mesh;
}

function addAccentLines(group, count, spreadX, spreadY, { z = -0.55, seed = 77 } = {}) {
  let s = seed >>> 0;
  const rand = () => { s = (1664525 * s + 1013904223) >>> 0; return s / 4294967296; };
  const out = [];
  for (let i = 0; i < count; i += 1) {
    const color = i % 2 ? ACCENT2 : ACCENT;
    const len = 0.55 + rand() * 0.85;
    const mesh = addGlowBox(group, len, 0.022, 0.03, color, 0.55, 1.2);
    const bx = (rand() - 0.5) * spreadX;
    const by = (rand() - 0.5) * spreadY;
    const rot = (rand() - 0.5) * 0.5;
    mesh.position.set(bx, by, z + rand() * 0.2);
    mesh.rotation.z = rot;
    out.push({ mesh, bx, by, len, rot, phase: rand() * Math.PI * 2, speed: 0.4 + rand() * 0.5 });
  }
  return out;
}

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

function entranceState(t, entrance, exit, hold = false) {
  const e = easeOutBack(clamp01(t / entrance), 1.05);
  const er = easeOutCubic(clamp01(t / (entrance + 0.10)));
  // an end card holds to the last frame: no exit fade that would flash the
  // presenter for the last fraction of a second
  const out = hold ? 1 : clamp01((DUR - t - 1 / FPS) / exit);
  const eo = easeInOutSine(out);
  // visible from the very first frame, but clearly small: the pop finishes at `entrance`
  const fade = Math.min(0.55 + 0.45 * clamp01(t / Math.max(0.08, entrance * 0.45)), eo);
  return { e, er, out, eo, fade };
}
// uniform entrance pop on the whole scene group: frame 1 is about half size
const POP_FROM = 0.56;
const popScale = (s) => POP_FROM + (1 - POP_FROM) * s.e;

// Numbers ALWAYS render as ASCII digits (1, 2, 3): Devanagari digits in the
// input are converted, never shown, and the count-up stays ASCII.
const DEV_DIGITS = "०१२३४५६७८९";
function digitsToAscii(s) {
  return String(s || "").replace(/[०-९]/g, (ch) => String(DEV_DIGITS.indexOf(ch)));
}
function parseCount(text) {
  const clean = digitsToAscii(String(text || ""));
  const m = clean.match(/([0-9]+(?:\.[0-9]+)?)/);
  if (!m) return null;
  const raw = m[1];
  const to = Number(raw);
  if (!Number.isFinite(to)) return null;
  const dec = (raw.split(".")[1] || "").length;
  return { prefix: clean.slice(0, m.index), suffix: clean.slice(m.index + raw.length),
           to, dec, raw, asciiOnly: true };
}

const LAYOUT_CFG = {
  full: { baseY: 0.0 },
  inset: { baseY: LANDSCAPE ? 0.30 : 0.38 },
};

// ---- scene 1: phrase (word/phrase emphasis) --------------------------------
function buildPhrase() {
  const g = new THREE.Group();
  const fit = makeLineTex({ text: TEXT, tw: 1440, px: 132, maxW: 1280, maxLines: 2, minPx: 58,
    padX: 70, padTop: 26, color: "#F7F8FB", letterSpacing: 1 });
  const kFit = KICKER ? makeLineTex({ text: KICKER, tw: 1000, px: 46, minPx: 32, maxW: 900,
    maxLines: 1, padX: 60, padTop: 18, color: ACCENT, letterSpacing: 2 }) : null;
  const kickH = kFit ? kFit.h * 0.72 : 0;
  const planeW = fit.w, planeH = fit.h + kickH;
  const panelW = Math.max(planeW + 0.55, 3.5), panelH = planeH + 0.5;
  const mainY = -kickH * 0.25;
  const halo = addHalo(g, { x: 0, y: mainY, z: -0.42, w: panelW + 2.0, h: panelH + 1.5,
    color: ACCENT, opacity: 0.26 });
  const accentLines = addAccentLines(g, 4, panelW + 1.5, panelH + 1.2, { seed: 101, z: -0.55 });

  const back = slabMesh(panelW, panelH, 0.10, 0x0c1426, { opacity: 0.72, rough: 0.42, metal: 0.16, r: 0.22 });
  g.add(back);
  const edge = addGlowBox(g, 0.11, panelH * 0.86, 0.08, ACCENT, 0.95, 1.8);
  edge.position.set(-panelW / 2 + 0.02, 0.02, 0.16);

  const title = addTextPlane(g, fit, { x: 0, y: mainY, z: 0.22, order: 6 });
  let kick = null;
  if (kFit) kick = addTextPlane(g, kFit, { x: 0, y: panelH / 2 - 0.30, z: 0.24, order: 7 });

  // oversized quote glyphs in depth: 3D punctuation around the type
  const q1 = makeGlyphTex("“", 280, ACCENT);
  const q2 = makeGlyphTex("”", 280, ACCENT2);
  const quote1 = addTextPlane(g, q1, { x: -planeW / 2 - 0.32, y: mainY + fit.h / 2 + 0.14, z: 0.34, order: 4 });
  const quote2 = addTextPlane(g, q2, { x: planeW / 2 + 0.32, y: mainY - fit.h / 2 - 0.24, z: 0.30, order: 4 });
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
  const underY = mainY - fit.h / 2 - 0.04;
  under1.position.set(-planeW * 0.27, underY, 0.26);
  under2.position.set(planeW * 0.20, underY, 0.25);

  const r1 = addRing(g, 0.62, 0.026, ACCENT, panelW * 0.44, panelH * 0.38, -0.5, 0.9);
  const r2 = addRing(g, 0.34, 0.018, ACCENT2, -panelW * 0.45, -panelH * 0.40, -0.62, 0.85);
  const particles = addParticles(g, 18, panelW + 1.0, panelH + 0.8, { seed: 101, zBase: -0.2 });
  const sweep = addSweep(g, panelW, panelH, 0.32);
  return {
    group: g, layers: ["animated gradient backdrop", "soft accent halo", "soft back panel",
      "staggered kicker plane", "big title plane", "accent edge bar", "4 moving accent lines",
      "3D quote glyphs", "2 accent plates", "2 underline draw bars", "2 accent rings",
      "18 drifting particles", "light sweep", "shadow catcher", "edge vignette"],
    planes: ["kicker", "main", "detail underline"],
    accentLines: 4, particles: 18, stagger: 0.16,
    cameraMode: "orbit", cameraMove: `dolly ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.66 rad orbit`,
    entrance: 0.30, exit: 0.30, scale: (FULL ? 1.04 : 0.42) * PK, rise: 0.75,
    tiltX: 0.30, tiltY: -0.34, sweepSpeed: 0.86,
    update(t, s, fade) {
      g.position.set(0.34 * (1 - s.er), LAYOUT_CFG[LAYOUT].baseY - 0.75 * (1 - s.e) + 0.014 * Math.sin(t * 1.6) - 0.04 * (1 - s.eo), -0.35 * (1 - s.er));
      g.rotation.set(0.30 * (1 - s.er), -0.34 * (1 - s.er) + 0.024 * Math.sin(t * 0.9), 0.015 * Math.sin(t * 0.7));
      g.scale.setScalar(this.scale * (0.84 + 0.16 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      // staggered reveal: kicker slides in first, main title lands next, detail bars draw last
      const mp = easeOutBack(clamp01((t - 0.20) / 0.52), 1.1);
      const mo = easeOutCubic(clamp01((t - 0.16) / 0.34));
      title.scale.setScalar(Math.max(0.001, 0.88 + 0.12 * mp));
      title.position.y = mainY + 0.025 * Math.sin(t * 1.25) - 0.22 * (1 - mo);
      title.material.opacity = mo * fade;
      if (kick) {
        const kp = easeOutCubic(clamp01((t - 0.04) / 0.42));
        kick.position.y = panelH / 2 - 0.30 + 0.012 * Math.sin(t * 1.1) + 0.16 * (1 - kp);
        kick.position.x = -0.28 * (1 - kp);
        kick.scale.setScalar(Math.max(0.001, 0.86 + 0.14 * kp));
        kick.material.opacity = kp * fade;
      }
      halo.scale.set(1.0 + 0.05 * Math.sin(t * 0.9), 1.0 + 0.04 * Math.cos(t * 0.8), 1);
      halo.material.opacity = halo.material.userData.baseOpacity * (0.8 + 0.2 * Math.sin(t * 1.1)) * fade;
      accentLines.forEach((ln, i) => {
        const lp = easeOutCubic(clamp01((t - 0.18 - i * 0.09) / 0.46));
        ln.mesh.position.set(ln.bx + 0.16 * Math.sin(t * ln.speed + ln.phase), ln.by + 0.04 * Math.cos(t * 0.7 + i), ln.mesh.position.z);
        ln.mesh.rotation.z = ln.rot + 0.06 * Math.sin(t * 0.55 + i);
        ln.mesh.scale.set(Math.max(0.001, lp), 1, 1);
      });
      // underline bars draw one after the other
      const u1 = easeOutCubic(clamp01((t - 0.24) / 0.42));
      const u2 = easeOutCubic(clamp01((t - 0.42) / 0.38));
      under1.scale.x = Math.max(0.001, u1);
      under1.position.x = -panelW * 0.44 + (planeW * 0.44) * 0.5 * u1 + 0.11 * u1;
      under2.scale.x = Math.max(0.001, u2);
      under2.position.x = planeW * 0.08 + (planeW * 0.24) * 0.5 * u2;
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
  const numFit = makeTextTex({ text: TEXT, tw: 1200, px: 400, minPx: 180, maxW: 1040, maxLines: 1, padX: 80, padTop: 26, align: "center", letterSpacing: 2 });
  const kFit = KICKER ? makeLineTex({ text: KICKER, tw: 1200, px: 62, minPx: 40, maxW: 1000, maxLines: 1, padX: 60, padTop: 22, align: "center", color: ACCENT, letterSpacing: 2 }) : null;
  const labFit = makeLineTex({ text: LABEL || TEXT, tw: 1300, px: 74, minPx: 44, maxW: 1120, maxLines: 2, padX: 70, padTop: 24, align: "center", color: "#DCE7F8" });
  const count = parseCount(TEXT);
  const countCache = new Map();
  function numTex(shown) {
    if (countCache.has(shown)) return countCache.get(shown);
    const canvas = createCanvas(numFit.tw, numFit.th);
    const x = canvas.getContext("2d");
    x.clearRect(0, 0, numFit.tw, numFit.th);
    x.textAlign = "center"; x.textBaseline = "middle";
    x.font = `bold ${numFit.px}px "${family}"`;
    x.fillStyle = "#F7F8FB";
    x.shadowColor = "rgba(0,0,0,0.55)"; x.shadowBlur = 16; x.shadowOffsetY = 8;
    x.fillText(shown, numFit.tw / 2, numFit.th / 2);
    const tex = dataTexture(canvas);
    countCache.set(shown, tex);
    return tex;
  }
  let lastShown = "";
  const halo = addHalo(g, { x: 0, y: 0, z: -0.45, w: 5.6, h: 4.0, color: ACCENT, opacity: 0.24 });
  const accentLines = addAccentLines(g, 4, 5.6, 3.4, { seed: 202, z: -0.55 });

  const panelW = 4.25, panelH = 2.72;
  const panel = slabMesh(panelW, panelH, 0.18, 0x0b1325, { opacity: 0.90, rough: 0.30, metal: 0.38, r: 0.26 });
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
  if (kFit) kPlane = addTextPlane(g, kFit, { x: 0, y: 0.98, z: 0.22, order: 6 });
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
    group: g, layers: ["animated gradient backdrop", "soft accent halo", "number panel",
      "inset face", "counting number plane", "staggered kicker plane", "context label plane",
      "4 moving accent lines", "5 staggered 3D bars", "3 accent dashes", "accent ring",
      "16 drifting particles", "light sweep", "shadow catcher", "edge vignette"],
    planes: ["kicker", "counting number", "context label"],
    countUp: count ? { from: 0, to: count.to, decimals: count.dec, duration_s: 0.85 } : null,
    accentLines: 4, particles: 16, stagger: 0.14,
    cameraMode: "push-low", cameraMove: `low dolly ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.38 rad orbit`,
    entrance: 0.30, exit: 0.28, scale: (FULL ? 0.98 : 0.42) * PK, rise: 0.70,
    update(t, s, fade) {
      g.position.set(0.0, LAYOUT_CFG[LAYOUT].baseY - 0.70 * (1 - s.e) + 0.012 * Math.sin(t * 1.5) - 0.05 * (1 - s.eo), -0.30 * (1 - s.er));
      g.rotation.set(0.26 * (1 - s.er), -0.26 * (1 - s.er) + 0.028 * Math.sin(t * 0.85), 0.012 * Math.sin(t * 0.6));
      g.scale.setScalar(this.scale * (0.82 + 0.18 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      // count-up number: eased 0 -> target over 0.85 s, then holds the real value
      if (count) {
        const cp = easeOutCubic(clamp01((t - 0.10) / 0.85));
        const val = count.to * cp;
        const numStr = count.dec ? val.toFixed(count.dec) : String(Math.round(val));
        const shown = count.prefix + numStr + count.suffix;
        if (shown !== lastShown) {
          numPlane.material.map = numTex(shown);
          numPlane.material.needsUpdate = true;
          lastShown = shown;
        }
      }
      // the number owns the beat: pops from small with an overshoot, then breathes
      const np = easeOutBack(clamp01((t - 0.10) / 0.46), 1.6);
      const no = easeOutCubic(clamp01((t - 0.06) / 0.28));
      numPlane.scale.setScalar(Math.max(0.001, 0.35 + 0.65 * np));
      numPlane.rotation.y = 0.55 * (1 - clamp01((t - 0.08) / 0.62)) + 0.05 * Math.sin(t * 1.1);
      numPlane.position.y = 0.22 + 0.025 * Math.sin(t * 1.3) - 0.18 * (1 - no);
      numPlane.material.opacity = no * fade;
      if (kPlane) {
        const kp = easeOutCubic(clamp01((t - 0.02) / 0.38));
        kPlane.position.y = 0.98 + 0.02 * Math.sin(t * 1.1 + 0.7) + 0.14 * (1 - kp);
        kPlane.material.opacity = kp * fade;
      }
      const lp = easeOutCubic(clamp01((t - 0.34) / 0.44));
      labPlane.position.y = -0.82 + 0.015 * Math.sin(t * 1.0 + 1.2) - 0.20 * (1 - lp);
      labPlane.material.opacity = lp * fade;
      halo.scale.set(1.0 + 0.05 * Math.sin(t * 0.9), 1.0 + 0.04 * Math.cos(t * 0.85), 1);
      halo.material.opacity = halo.material.userData.baseOpacity * (0.8 + 0.2 * Math.sin(t * 1.2)) * fade;
      accentLines.forEach((ln, i) => {
        const ap = easeOutCubic(clamp01((t - 0.16 - i * 0.08) / 0.44));
        ln.mesh.position.set(ln.bx + 0.14 * Math.sin(t * ln.speed + ln.phase), ln.by + 0.04 * Math.cos(t * 0.7 + i), ln.mesh.position.z);
        ln.mesh.rotation.z = ln.rot + 0.05 * Math.sin(t * 0.55 + i);
        ln.mesh.scale.set(Math.max(0.001, ap), 1, 1);
      });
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

// ---- scene 3: diagram (3-5 connected nodes) --------------------------------
function buildDiagram() {
  const g = new THREE.Group();
  const VERT = !LANDSCAPE;
  let labels = String(args.steps || "").split("|").map((s) => s.trim()).filter(Boolean);
  if (labels.length < 3) labels = [A_TEXT || "पहले", "बदलाव", B_TEXT || "आगे"];
  if (labels.length > 5) labels = labels.slice(0, 5);
  const n = labels.length;
  const panelW = VERT ? 3.9 : 5.55, panelH = VERT ? 5.5 : 3.85;
  const headerY = panelH / 2 - 0.40;
  const nodeW = VERT ? 2.55 : (n === 3 ? 1.50 : (n === 4 ? 2.10 : 1.38));
  const nodeH = VERT ? 1.00 : (n === 3 ? 1.30 : 0.90);
  let pos;
  if (VERT) {
    const span = n === 3 ? 1.55 : (n === 4 ? 1.70 : 1.85);
    pos = labels.map((_, i) => [0, 0.55 - (i - (n - 1) / 2) * span * 0.75]);
  } else if (n === 3) {
    pos = [[-1.72, -0.10], [0, -0.10], [1.72, -0.10]];
  } else if (n === 4) {
    pos = [[-1.34, 0.56], [1.34, 0.56], [1.34, -0.80], [-1.34, -0.80]];
  } else {
    pos = [[-1.70, 0.56], [0, 0.56], [1.70, 0.56], [0.85, -0.80], [-0.85, -0.80]];
  }
  const halo = addHalo(g, { x: 0, y: -0.05, z: -0.5, w: panelW + 1.3, h: panelH + 0.5,
    color: ACCENT2, opacity: 0.25 });
  const accentLines = addAccentLines(g, 5, panelW + 1.6, panelH + 1.3, { seed: 303, z: -0.6 });
  const panel = slabMesh(panelW, panelH, 0.16, 0x0a1222, { opacity: 0.92, rough: 0.32, metal: 0.36, r: 0.26 });
  g.add(panel);
  const inset = new THREE.Mesh(new THREE.PlaneGeometry(panelW - 0.22, panelH - 0.22),
    new THREE.MeshStandardMaterial({ color: 0x13223d, roughness: 0.55, metalness: 0.15, transparent: true, opacity: 0.52 }));
  inset.material.userData.baseOpacity = 0.52;
  inset.position.z = 0.092;
  g.add(inset);

  const kFit = KICKER ? makeLineTex({ text: KICKER, tw: 1400, px: 64, minPx: 40, maxW: 1100,
    maxLines: 1, padX: 70, padTop: 16, align: "center", color: ACCENT, letterSpacing: 2 }) : null;
  let kPlane = null;
  if (kFit) kPlane = addTextPlane(g, kFit, { x: 0, y: headerY, z: 0.26, order: 9 });
  const headBar = addGlowBox(g, 1.15, 0.060, 0.05, ACCENT, 0.95, 1.4);
  headBar.position.set(0, headerY - 0.34, 0.16);
  const headBar2 = addGlowBox(g, 0.42, 0.045, 0.045, ACCENT2, 0.85, 1.2);
  headBar2.position.set(0, headerY - 0.45, 0.15);

  const nodes = [];
  labels.forEach((label, i) => {
    const color = i === 0 ? ACCENT2 : (i === n - 1 ? ACCENT : (i % 2 ? ACCENT : ACCENT2));
    const ng = new THREE.Group();
    const slab = slabMesh(nodeW, nodeH, 0.16, 0x0d1931, { opacity: 0.96, rough: 0.38, metal: 0.30, r: 0.18 });
    ng.add(slab);
    const face = new THREE.Mesh(new THREE.PlaneGeometry(nodeW - 0.14, nodeH - 0.14),
      new THREE.MeshStandardMaterial({ color: 0x182b4c, roughness: 0.52, metalness: 0.16, transparent: true, opacity: 0.72 }));
    face.material.userData.baseOpacity = 0.72;
    face.position.z = 0.092;
    ng.add(face);
    const fit = makeTextTex({ text: label, tw: Math.max(380, Math.round(nodeW * 300)),
      px: n === 3 ? 66 : (n === 4 ? 64 : 54), minPx: 34,
      maxW: Math.round((nodeW - 0.34) * 300), maxLines: 2, padX: 26, padTop: 18,
      align: "center", color: "#F6F9FF" });
    addTextPlane(ng, fit, { x: 0, y: -0.06, z: 0.155, order: 8 });
    const chip = addGlowBox(ng, 0.34, 0.24, 0.05, color, 1, 1.3);
    chip.position.set(-nodeW / 2 + 0.20, nodeH / 2 - 0.02, 0.13);
    const chipGlyph = makeGlyphTex(DEV_DIGITS[i % 10], 130, "#071120", 160, 160);
    const chipNum = addTextPlane(ng, { ...chipGlyph, w: 0.22, h: 0.22 },
      { x: -nodeW / 2 + 0.20, y: nodeH / 2 - 0.02, z: 0.175, order: 9 });
    chipNum.material.opacity = 1;
    const strip = addGlowBox(ng, nodeW * 0.52, 0.060, 0.06, color, 1, 1.5);
    strip.position.set(0, -nodeH / 2 - 0.02, 0.14);
    ng.position.set(pos[i][0], pos[i][1], 0.10);
    g.add(ng);
    nodes.push({ group: ng, slab, face, strip, chip, fit, x: pos[i][0], y: pos[i][1], color, delay: 0.04 + i * 0.10 });
  });

  const linkZ = 0.145;
  const links = [];
  const edgeDist = (w, h, ux, uy) => Math.min(w / 2 / Math.max(Math.abs(ux), 1e-6),
    h / 2 / Math.max(Math.abs(uy), 1e-6));
  for (let i = 0; i < n - 1; i += 1) {
    const x0 = pos[i][0], y0 = pos[i][1], x1 = pos[i + 1][0], y1 = pos[i + 1][1];
    const dx = x1 - x0, dy = y1 - y0, dist = Math.hypot(dx, dy);
    const ux = dx / dist, uy = dy / dist;
    const e0 = edgeDist(nodeW, nodeH, ux, uy) + 0.06;
    const e1 = edgeDist(nodeW, nodeH, ux, uy) + 0.07;
    const sx = x0 + ux * e0, sy = y0 + uy * e0;
    const ex = x1 - ux * e1, ey = y1 - uy * e1;
    const len = Math.hypot(ex - sx, ey - sy);
    const lx = (sx + ex) / 2, ly = (sy + ey) / 2, ang = Math.atan2(ey - sy, ex - sx);
    const lg = new THREE.Group();
    lg.position.set(lx, ly, linkZ);
    lg.rotation.z = ang;
    const color = i % 2 ? ACCENT2 : ACCENT;
    const shaftMat = glowMat("#EAF3FF", 0.95, 1.1);
    const shaftGeo = new THREE.BoxGeometry(len, 0.072, 0.055);
    shaftGeo.translate(len / 2, 0, 0);
    const shaft = new THREE.Mesh(shaftGeo, shaftMat);
    shaft.position.x = -len / 2;
    shaft.castShadow = true;
    lg.add(shaft);
    const arrowMat = glowMat(color, 1, 1.5);
    const head = new THREE.Mesh(new THREE.ConeGeometry(0.13, 0.30, 4), arrowMat);
    head.rotation.z = -Math.PI / 2;
    head.rotation.x = Math.PI / 4;
    head.position.x = -len / 2;
    head.castShadow = true;
    lg.add(head);
    const dots = [];
    for (let k = 0; k < 2; k += 1) {
      const dm = new THREE.MeshBasicMaterial({ color: new THREE.Color(k ? ACCENT2 : ACCENT),
        transparent: true, opacity: 0.95, toneMapped: false });
      dm.userData.baseOpacity = 0.95;
      const dot = new THREE.Mesh(new THREE.SphereGeometry(0.055, 12, 12), dm);
      dot.position.set(-len / 2, 0.0, 0.10);
      lg.add(dot);
      dots.push(dot);
    }
    g.add(lg);
    links.push({ group: lg, shaft, shaftMat, head, arrowMat, dots, len, delay: 0.34 + i * 0.17 });
  }

  const chips = [];
  [[-1, 0.18], [1, -0.16], [1, 0.22]].forEach(([side, yy], i) => {
    const d = addGlowBox(g, 0.34, 0.060, 0.05, i === 1 ? ACCENT2 : ACCENT, 0.9, 1.2);
    d.position.set(side * (panelW / 2 + 0.18 + i * 0.06), panelH * 0.22 + yy * 2.0, -0.05 - i * 0.10);
    d.rotation.z = side * 0.35;
    chips.push(d);
  });
  const r1 = addRing(g, 0.62, 0.026, ACCENT, panelW * 0.43, panelH * 0.34, -0.42, 0.75);
  const r2 = addRing(g, 0.32, 0.018, ACCENT2, -panelW * 0.44, -panelH * 0.36, -0.38, 0.7);
  const particles = addParticles(g, 18, panelW + 1.1, panelH + 0.9, { seed: 303, zBase: -0.25, geoSize: 0.045 });
  return {
    group: g, layers: ["animated gradient backdrop", "soft accent halo", "diagram panel + inset",
      `${n} connected node cards`, "numbered step chips (Devanagari)", `${n - 1} animated connector arrows`,
      "travelling energy dots", "kicker plane", "accent header bars", "2 accent rings",
      "5 moving accent lines", "18 drifting particles", "shadow catcher", "edge vignette"],
    planes: ["kicker", `${n} node labels`],
    accentLines: 5, particles: 18, stagger: 0.14,
    cameraMode: "orbit-z", cameraMove: `dolly ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.46 rad orbit and slight descend`,
    entrance: 0.30, exit: 0.30, scale: (FULL ? 0.73 : 0.42) * PK, rise: 0.65,
    update(t, s, fade) {
      g.position.set(0, LAYOUT_CFG[LAYOUT].baseY - 0.105 - 0.55 * (1 - s.e) + 0.012 * Math.sin(t * 1.4) - 0.04 * (1 - s.eo), -0.20 * (1 - s.er));
      g.rotation.set(0.16 * (1 - s.er), -0.22 * (1 - s.er) + 0.020 * Math.sin(t * 0.8), 0.008 * Math.sin(t * 0.6));
      g.scale.setScalar(this.scale * (0.86 + 0.14 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      halo.scale.set(1.0 + 0.05 * Math.sin(t * 0.9), 1.0 + 0.04 * Math.cos(t * 0.8), 1);
      halo.material.opacity = halo.material.userData.baseOpacity * (0.8 + 0.2 * Math.sin(t * 1.15)) * fade;
      accentLines.forEach((ln, i) => {
        const ap = easeOutCubic(clamp01((t - 0.18 - i * 0.08) / 0.46));
        ln.mesh.position.set(ln.bx + 0.14 * Math.sin(t * ln.speed + ln.phase), ln.by + 0.04 * Math.cos(t * 0.7 + i), ln.mesh.position.z);
        ln.mesh.rotation.z = ln.rot + 0.05 * Math.sin(t * 0.55 + i);
        ln.mesh.scale.set(Math.max(0.001, ap), 1, 1);
      });
      const hp = easeOutCubic(clamp01((t - 0.04) / 0.42));
      headBar.scale.x = Math.max(0.001, hp);
      headBar2.scale.x = Math.max(0.001, easeOutCubic(clamp01((t - 0.18) / 0.36)));
      if (kPlane) {
        const kp = easeOutCubic(clamp01((t - 0.02) / 0.42));
        kPlane.position.y = headerY + 0.012 * Math.sin(t * 1.2) + 0.10 * (1 - kp);
        kPlane.material.opacity = kp * fade;
      }
      const active = Math.floor(t * 0.85) % n;
      nodes.forEach((nd, i) => {
        const p = easeOutBack(clamp01((t - nd.delay) / 0.46), 1.25);
        nd.group.scale.setScalar(Math.max(0.001, 0.72 + 0.28 * p));
        nd.group.position.set(nd.x, nd.y + 0.08 * (1 - clamp01((t - nd.delay) / 0.5)) + 0.012 * Math.sin(t * 1.3 + i), 0.10);
        nd.group.rotation.y = 0.24 * (1 - clamp01((t - nd.delay) / 0.5)) + 0.02 * Math.sin(t * 1.0 + i);
        nd.group.rotation.x = 0.06 * Math.sin(t * 0.9 + i * 0.8);
        const pulse = i === active && t > 0.55 ? 0.5 + 0.5 * Math.sin(t * 5.0) : 0;
        nd.strip.scale.x = Math.max(0.001, easeOutCubic(clamp01((t - nd.delay - 0.16) / 0.38)) * (1.0 + 0.18 * pulse));
        nd.strip.material.emissiveIntensity = 1.2 + 0.6 * pulse;
        nd.chip.material.emissiveIntensity = 1.1 + 0.8 * pulse;
        if (nd.face.material) nd.face.material.opacity = (0.62 + 0.20 * pulse) * fade;
      });
      links.forEach((lk, i) => {
        const ap = easeOutCubic(clamp01((t - lk.delay) / 0.42));
        lk.shaft.scale.x = Math.max(0.001, ap);
        lk.arrowMat.emissiveIntensity = 1.2 + 0.4 * Math.sin(t * 2.0 + i);
        const hpp = easeOutBack(clamp01((t - lk.delay - 0.30) / 0.30), 1.6);
        lk.head.scale.setScalar(Math.max(0.001, hpp));
        lk.head.position.x = -lk.len / 2 + lk.len * ap;
        lk.dots.forEach((d, k) => {
          if (ap < 0.6) { d.scale.setScalar(0.001); return; }
          const tt = ((t * 0.9 + k * 0.5 + i * 0.2) % 1);
          d.position.x = -lk.len / 2 + lk.len * tt;
          d.position.y = 0.09 * Math.sin(tt * Math.PI);
          d.material.opacity = (0.25 + 0.75 * Math.sin(tt * Math.PI)) * fade;
          d.scale.setScalar(0.55 + 0.55 * Math.sin(tt * Math.PI));
        });
      });
      chips.forEach((d, i) => {
        const sp = easeOutBack(clamp01((t - 0.22 - i * 0.10) / 0.4), 1.4);
        d.scale.setScalar(Math.max(0.001, sp));
        d.rotation.y = 0.6 * Math.sin(t * 1.3 + i * 1.4);
      });
      [r1, r2].forEach((r, i) => {
        const rp = easeOutBack(clamp01((t - 0.10 - i * 0.10) / 0.62), 1.1);
        r.scale.setScalar(Math.max(0.001, rp));
        r.rotation.z = (i === 0 ? 0.5 : -0.7) * t + 0.4;
        r.rotation.x = 0.32 * Math.sin(t * 0.55 + i);
        r.material.emissiveIntensity = 0.7 + 0.3 * Math.sin(t * 1.3 + i);
      });
      particles.forEach((pt) => {
        const pp = easeOutCubic(clamp01((t - 0.14 - pt.phase * 0.07) / 0.5));
        pt.mesh.position.set(pt.bx + 0.06 * Math.sin(t * pt.speed + pt.phase),
          pt.by + 0.06 * Math.cos(t * pt.speed * 0.8 + pt.phase), pt.bz + 0.08 * Math.sin(t * 0.6 + pt.phase));
        pt.mesh.rotation.set(t * 0.4 + pt.phase, t * 0.5 + pt.phase, 0);
        pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp));
      });
    },
  };
}

// ---- scene 4: source-card (credit / source) --------------------------------
function buildSource() {
  const g = new THREE.Group();
  const sheetW = 4.20, sheetH = 2.15, sheetD = 0.07;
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

  // Layout from the real text heights: kicker at the top, the yellow rule below
  // it, and the credit plane below the rule. The rule never crosses the credit.
  const kFit = makeTextTex({ text: KICKER || "स्रोत", tw: 1200, px: 64, minPx: 40, maxW: 980, maxLines: 1, padX: 90, padTop: 16, kickerPx: 1, kicker: "", color: ACCENT, align: "left" });
  const cFit = makeTextTex({ text: TEXT, tw: 1200, px: 72, minPx: 42, maxW: 980, maxLines: 2, padX: 90, padTop: 30, color: "#F3F7FF", align: "left" });
  const kH = kFit.h * 0.72;
  const KICK_Y = sheetH / 2 - 0.20 - kH / 2;
  const RULE_Y = KICK_Y - kH / 2 - 0.10;
  const cH = cFit.h;
  const CREDIT_TOP = RULE_Y - 0.15;
  const CREDIT_Y = CREDIT_TOP - cH / 2;
  const kPlane = addTextPlane(g, { ...kFit, h: kH }, { x: 0.0, y: KICK_Y, z: sheetD / 2 + 0.30, order: 7 });
  const cPlane = addTextPlane(g, cFit, { x: 0.0, y: CREDIT_Y, z: sheetD / 2 + 0.30, order: 7 });
  const rule = addGlowBox(g, sheetW * 0.74, 0.055, 0.04, ACCENT, 1, 1.4);
  rule.position.set(0, RULE_Y, sheetD / 2 + 0.28);
  const sourceLayout = (() => {
    const ruleBox = { x0: -sheetW * 0.37, x1: sheetW * 0.37, y0: RULE_Y - 0.0275, y1: RULE_Y + 0.0275 };
    const creditBox = { x0: -cFit.w / 2, x1: cFit.w / 2, y0: CREDIT_Y - cH / 2, y1: CREDIT_Y + cH / 2 };
    const gapY = Math.max(ruleBox.y0 - creditBox.y1, creditBox.y0 - ruleBox.y1);
    return { ok: gapY >= 0.02, rule: ruleBox, credit: creditBox,
             gap_y: Math.round(gapY * 1000) / 1000,
             credit_size_ratio: Math.round((cH / cFit.h) * 1000) / 1000 };
  })();

  // official-looking seal coin at the lower right of the front sheet
  const seal = new THREE.Group();
  const sealMat = glowMat(ACCENT2, 0.95, 1.0);
  const coin = new THREE.Mesh(new THREE.CylinderGeometry(0.22, 0.22, 0.06, 32), sealMat);
  coin.rotation.x = Math.PI / 2;
  coin.castShadow = true;
  seal.add(coin);
  const sealRing = addRing(seal, 0.255, 0.018, ACCENT, 0, 0, 0.045, 0.9);
  seal.position.set(sheetW / 2 - 0.42, -sheetH / 2 + 0.26, 0.30);
  g.add(seal);

  // two decorative lines on the front sheet below the credit
  const lineMat = new THREE.MeshBasicMaterial({ color: 0x8faad4, transparent: true, opacity: 0.35, toneMapped: false });
  lineMat.userData.baseOpacity = 0.35;
  const lines = [0.62, 0.36].map((w, i) => {
    const m = new THREE.Mesh(new THREE.BoxGeometry(sheetW * w, 0.04, 0.02), lineMat);
    m.position.set(-sheetW / 2 + 0.30 + (sheetW * w) / 2, -sheetH / 2 + 0.46 - i * 0.14, sheetD / 2 + 0.28);
    g.add(m);
    return m;
  });
  const particles = addParticles(g, 14, sheetW + 1.2, sheetH + 0.9, { seed: 404, zBase: -0.3, geoSize: 0.045 });
  const glow = addHalo(g, { x: 0, y: 0, z: -0.5, w: sheetW + 2.0, h: sheetH + 1.8,
    color: ACCENT, opacity: 0.24 });
  const accentLines = addAccentLines(g, 4, sheetW + 1.4, sheetH + 1.0, { seed: 404, z: -0.6 });
  return {
    group: g, layers: ["animated gradient backdrop", "soft accent halo", "3 stacked document sheets",
      "front sheet lines", "staggered kicker plane", "credit plane", "accent rule",
      "4 moving accent lines", "3D seal coin + ring", "14 drifting particles",
      "shadow catcher", "edge vignette"],
    planes: ["kicker", "credit", "detail lines"],
    source_layout: sourceLayout,
    accentLines: 4, particles: 14, stagger: 0.14,
    cameraMode: "orbit-tilt", cameraMove: `dolly ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.40 rad orbit and gentle roll`,
    entrance: 0.30, exit: 0.28, scale: (FULL ? 0.95 : 0.40) * PK, rise: 0.65,
    update(t, s, fade) {
      // scale and fade in place: no horizontal slide across the panel, so no
      // frame ever shows the credit text cut at its edge
      g.position.set(0, LAYOUT_CFG[LAYOUT].baseY - 0.45 * (1 - s.e) + 0.012 * Math.sin(t * 1.4) - 0.035 * (1 - s.eo), -0.12 * (1 - s.er));
      g.rotation.set(0.12 * (1 - s.er), -0.20 * (1 - s.er) + 0.025 * Math.sin(t * 0.85), 0.012 * Math.sin(t * 0.7));
      g.scale.setScalar(this.scale * (0.94 + 0.06 * s.e) * (0.98 + 0.02 * s.eo));
      fadeGroup(g, fade);
      glow.scale.set(1.0 + 0.05 * Math.sin(t * 0.9), 1.0 + 0.04 * Math.cos(t * 0.8), 1);
      glow.material.opacity = glow.material.userData.baseOpacity * (0.8 + 0.2 * Math.sin(t * 1.15)) * fade;
      accentLines.forEach((ln, i) => {
        const ap = easeOutCubic(clamp01((t - 0.18 - i * 0.09) / 0.46));
        ln.mesh.position.set(ln.bx + 0.16 * Math.sin(t * ln.speed + ln.phase), ln.by + 0.04 * Math.cos(t * 0.7 + i), ln.mesh.position.z);
        ln.mesh.rotation.z = ln.rot + 0.06 * Math.sin(t * 0.55 + i);
        ln.mesh.scale.set(Math.max(0.001, ap), 1, 1);
      });
      sheets.forEach((sh, i) => {
        const sp = easeOutBack(clamp01((t - 0.02 - i * 0.06) / 0.44), 1.08);
        // sheets pop in place with a small rise and tilt, never a sideways slide
        sh.group.position.set(sh.x, sh.y - 0.12 * (1 - clamp01((t - 0.02 - i * 0.06) / 0.44)), sh.z);
        sh.group.rotation.z = sh.rz + (i === 0 ? 1 : i === 1 ? 0.5 : 0) * 0.10 * (1 - clamp01((t - 0.02 - i * 0.06) / 0.50));
        sh.group.rotation.y = 0.05 * Math.sin(t * 0.8 + i * 0.8) * (i === 2 ? 1 : 0.5);
        sh.group.scale.setScalar(Math.max(0.001, 0.90 + 0.10 * sp));
      });
      const kp = easeOutCubic(clamp01(t / 0.42));
      kPlane.position.y = KICK_Y + 0.012 * Math.sin(t * 1.2);
      kPlane.scale.setScalar(0.97 + 0.03 * kp);
      kPlane.material.opacity = kp * fade;
      const rlp = easeOutCubic(clamp01((t - 0.16) / 0.42));
      rule.scale.x = Math.max(0.001, rlp);
      rule.position.x = -sheetW * 0.37 + (sheetW * 0.74 * rlp) / 2;
      const crp = easeOutCubic(clamp01((t - 0.06) / 0.46));
      cPlane.position.y = CREDIT_Y + 0.012 * Math.sin(t * 1.1 + 0.8);
      cPlane.scale.setScalar(0.96 + 0.04 * crp);
      cPlane.material.opacity = crp * fade;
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
    },
  };
}

// ---- scene 5: icon (large symbol scene) -----------------------------------
function buildIcon() {
  const g = new THREE.Group();
  const panelW = 4.55, panelH = 3.60, DEPTH = 0.18;
  const halo = addHalo(g, { x: 0, y: 0.10, z: -0.5, w: panelW + 1.2, h: panelH + 0.4,
    color: ACCENT2, opacity: 0.28 });
  const accentLines = addAccentLines(g, 5, panelW + 1.6, panelH + 1.2, { seed: 505, z: -0.6 });
  const panel = slabMesh(panelW, panelH, DEPTH, 0x0b1325, { opacity: 0.93, rough: 0.30, metal: 0.36, r: 0.26 });
  g.add(panel);
  const inset = new THREE.Mesh(new THREE.PlaneGeometry(panelW - 0.22, panelH - 0.22),
    new THREE.MeshStandardMaterial({ color: 0x13223d, roughness: 0.55, metalness: 0.15, transparent: true, opacity: 0.55 }));
  inset.material.userData.baseOpacity = 0.55;
  inset.position.z = DEPTH / 2 + 0.006;
  g.add(inset);

  const iconG = new THREE.Group();
  iconG.position.set(0, 0.26, DEPTH / 2 + 0.16);
  g.add(iconG);
  let hands = [];
  if (ICON_IMG) {
    // local icon set artwork (Iconify SVG or Kenney PNG) on a lit plane
    const plane = addTextPlane(iconG, makeIconTex(ICON_IMG), { x: 0, y: 0, z: 0.0, order: 4 });
    plane.material.userData.baseOpacity = 1;
    addRing(iconG, 0.96, 0.026, ACCENT2, 0, 0, -0.10, 0.8);
  } else if (ICON === "alert") {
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
    const ring = addRing(iconG, 0.62, 0.07, ACCENT2, 0, 0, 0.0, 1);
    const disc = new THREE.Mesh(new THREE.CylinderGeometry(0.50, 0.50, 0.10, 40), glowMat("#101f3a", 0.92, 0.2));
    disc.rotation.x = Math.PI / 2;
    iconG.add(disc);
    const glyph = makeGlyphTex("?", 330, "#F7F8FB", 360, 420);
    addTextPlane(iconG, { ...glyph, w: 0.78, h: 0.92 }, { x: 0, y: 0.0, z: 0.14, order: 6 });
    ring.material.emissiveIntensity = 1.05;
  }

  const ring1 = addRing(g, 0.96, 0.026, ACCENT, 0, 0.26, 0.14, 0.82);
  const ring2 = addRing(g, 1.12, 0.016, ACCENT2, 0, 0.26, 0.09, 0.55);
  const orbitDots = [];
  for (let i = 0; i < 3; i += 1) {
    const m = new THREE.MeshBasicMaterial({ color: new THREE.Color(i === 1 ? ACCENT2 : ACCENT),
      transparent: true, opacity: 0.95, toneMapped: false });
    m.userData.baseOpacity = 0.95;
    const d = new THREE.Mesh(new THREE.SphereGeometry(0.065, 12, 12), m);
    d.position.set(0, 0.26, 0.34);
    g.add(d);
    orbitDots.push(d);
  }

  const kFit = KICKER ? makeLineTex({ text: KICKER, tw: 1200, px: 60, minPx: 38, maxW: 960,
    maxLines: 1, padX: 70, padTop: 16, align: "center", color: ACCENT, letterSpacing: 2 }) : null;
  let kPlane = null;
  if (kFit) kPlane = addTextPlane(g, kFit, { x: 0, y: panelH / 2 - 0.38, z: DEPTH / 2 + 0.075, order: 8 });
  const labFit = makeTextTex({ text: LABEL || TEXT, tw: 1320, px: 88, minPx: 44, maxW: 1120,
    maxLines: 2, padX: 80, padTop: 24, align: "center", color: "#F5F8FF" });
  const labY = -1.02;
  const labPlane = addTextPlane(g, labFit, { x: 0, y: labY, z: DEPTH / 2 + 0.075, order: 8 });
  const barY = labY - Math.min(0.62, labFit.h * 0.5 + 0.16);
  const underBar = addGlowBox(g, 1.25, 0.065, 0.05, ACCENT, 1, 1.5);
  underBar.position.set(-0.625, barY, DEPTH / 2 + 0.06);
  const underBar2 = addGlowBox(g, 0.40, 0.045, 0.045, ACCENT2, 0.9, 1.2);
  underBar2.position.set(0.22, barY, DEPTH / 2 + 0.05);
  const r1 = addRing(g, 0.55, 0.026, ACCENT, panelW * 0.34, panelH * 0.28, -0.32, 0.75);
  const r2 = addRing(g, 0.30, 0.018, ACCENT2, -panelW * 0.36, -panelH * 0.30, -0.30, 0.7);
  const dashes = [];
  for (let i = 0; i < 3; i += 1) {
    const d = addGlowBox(g, 0.34, 0.055, 0.05, i === 1 ? ACCENT2 : ACCENT, 0.9, 1.3);
    d.position.set(-panelW / 2 - 0.18 - i * 0.07, panelH / 2 - 0.34 - i * 0.22, 0.10 - i * 0.12);
    d.rotation.z = 0.35;
    dashes.push(d);
  }
  const particles = addParticles(g, 18, panelW + 1.0, panelH + 0.9, { seed: 505, zBase: -0.25, geoSize: 0.05 });
  return {
    group: g, layers: ["animated gradient backdrop", "soft accent halo", "icon panel + inset",
      `large 3D ${ICON} symbol`, "two orbited glow rings", "3 orbiting dots", "staggered kicker plane",
      "large label plane", "accent underline bars", "3 accent dashes", "2 accent rings",
      "5 moving accent lines", "18 drifting particles", "shadow catcher", "edge vignette"],
    planes: ["kicker", "label", "accent underline"],
    accentLines: 5, particles: 18, stagger: 0.14,
    cameraMode: "orbit-up", cameraMove: `dolly ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with 0.52 rad orbit and slight lift`,
    entrance: 0.30, exit: 0.28, scale: (FULL ? 0.86 : 0.38) * PK, rise: 0.72,
    update(t, s, fade) {
      g.position.set(0, LAYOUT_CFG[LAYOUT].baseY + 0.29 - 0.62 * (1 - s.e) + 0.012 * Math.sin(t * 1.5) - 0.04 * (1 - s.eo), -0.20 * (1 - s.er));
      g.rotation.set(0.16 * (1 - s.er), -0.28 * (1 - s.er) + 0.025 * Math.sin(t * 0.85), 0.01 * Math.sin(t * 0.6));
      g.scale.setScalar(this.scale * (0.82 + 0.18 * s.e) * (0.97 + 0.03 * s.eo));
      fadeGroup(g, fade);
      halo.scale.set(1.0 + 0.05 * Math.sin(t * 0.9), 1.0 + 0.04 * Math.cos(t * 0.8), 1);
      halo.material.opacity = halo.material.userData.baseOpacity * (0.8 + 0.2 * Math.sin(t * 1.15)) * fade;
      accentLines.forEach((ln, i) => {
        const ap = easeOutCubic(clamp01((t - 0.18 - i * 0.08) / 0.46));
        ln.mesh.position.set(ln.bx + 0.16 * Math.sin(t * ln.speed + ln.phase), ln.by + 0.04 * Math.cos(t * 0.7 + i), ln.mesh.position.z);
        ln.mesh.rotation.z = ln.rot + 0.06 * Math.sin(t * 0.55 + i);
        ln.mesh.scale.set(Math.max(0.001, ap), 1, 1);
      });
      const ip = easeOutBack(clamp01(t / 0.52), 1.35);
      iconG.scale.setScalar(Math.max(0.001, (0.30 + 0.70 * ip) * 1.22));
      iconG.rotation.y = 1.25 * (1 - clamp01(t / 0.62)) + 0.14 * Math.sin(t * 1.1);
      iconG.rotation.x = 0.12 * Math.sin(t * 0.9 + 0.4);
      iconG.rotation.z = 0.22 * (1 - clamp01(t / 0.6)) + 0.02 * Math.sin(t * 1.2);
      iconG.position.y = 0.26 + 0.025 * Math.sin(t * 1.45);
      if (hands.length === 2) {
        const p = clamp01(t / DUR);
        hands[0].rotation.z = -1.35 * easeOutCubic(p);
        hands[1].rotation.z = -2.6 * easeInOutCubic(clamp01((t - 0.15) / (DUR * 0.85)));
      }
      const hp = easeOutBack(clamp01((t - 0.10) / 0.56), 1.15);
      ring1.scale.setScalar(Math.max(0.001, hp));
      ring1.rotation.set(0.62 + 0.10 * Math.sin(t * 0.8), 0.16 * Math.sin(t * 0.65), 0.35 * t);
      ring1.material.emissiveIntensity = 0.8 + 0.3 * Math.sin(t * 1.5);
      const hp2 = easeOutBack(clamp01((t - 0.18) / 0.58), 1.1);
      ring2.scale.setScalar(Math.max(0.001, hp2));
      ring2.rotation.set(-0.52 + 0.08 * Math.sin(t * 0.7 + 1.0), 0.14 * Math.sin(t * 0.6), -0.28 * t);
      orbitDots.forEach((d, i) => {
        const a = t * (1.05 + i * 0.14) + i * (Math.PI * 2 / 3);
        d.position.set(Math.cos(a) * 1.02, 0.26 + Math.sin(a) * 0.36, 0.26 + Math.sin(a) * 0.16);
        d.scale.setScalar(Math.max(0.001, easeOutCubic(clamp01((t - 0.15 - i * 0.08) / 0.4))));
      });
      const lp = easeOutBack(clamp01((t - 0.16) / 0.44), 1.15);
      labPlane.scale.setScalar(Math.max(0.001, 0.90 + 0.10 * lp));
      labPlane.position.y = labY + 0.012 * Math.sin(t * 1.2) + 0.07 * (1 - clamp01((t - 0.16) / 0.46));
      labPlane.material.opacity = easeOutCubic(clamp01((t - 0.12) / 0.40)) * fade;
      const b1 = easeOutCubic(clamp01((t - 0.28) / 0.42));
      const b2 = easeOutCubic(clamp01((t - 0.40) / 0.36));
      underBar.scale.x = Math.max(0.001, b1);
      underBar.position.x = -0.625 + 0.625 * b1;
      underBar2.scale.x = Math.max(0.001, b2);
      if (kPlane) {
        const kp = easeOutCubic(clamp01(t / 0.42));
        kPlane.position.y = panelH / 2 - 0.38 + 0.012 * Math.sin(t * 1.15) + 0.10 * (1 - kp);
        kPlane.scale.setScalar(0.97 + 0.03 * kp);
        kPlane.material.opacity = kp * fade;
      }
      dashes.forEach((d, i) => {
        const dp = easeOutCubic(clamp01((t - 0.20 - i * 0.09) / 0.42));
        d.position.x = -panelW / 2 - 0.18 - i * 0.07 + 0.24 * (1 - dp);
        d.scale.setScalar(Math.max(0.001, dp));
      });
      [r1, r2].forEach((r, i) => {
        const rp = easeOutBack(clamp01((t - 0.10 - i * 0.10) / 0.62), 1.1);
        r.scale.setScalar(Math.max(0.001, rp));
        r.rotation.z = (i === 0 ? 0.55 : -0.75) * t + 0.4;
        r.rotation.x = 0.35 * Math.sin(t * 0.6 + i * 1.4);
        r.material.emissiveIntensity = 0.7 + 0.35 * Math.sin(t * 1.4 + i * 2.0);
      });
      particles.forEach((pt) => {
        const pp = easeOutCubic(clamp01((t - 0.14 - pt.phase * 0.07) / 0.5));
        pt.mesh.position.set(pt.bx + 0.05 * Math.sin(t * pt.speed + pt.phase),
          pt.by + 0.06 * Math.cos(t * pt.speed * 0.8 + pt.phase), pt.bz + 0.08 * Math.sin(t * 0.6 + pt.phase));
        pt.mesh.rotation.set(t * 0.4 + pt.phase, t * 0.5 + pt.phase, 0);
        pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp));
      });
    },
  };
}

// ---- scene 6: end-card (closing title) ------------------------------------
function buildEndCard() {
  const g = new THREE.Group();
  const kickText = KICKER || "धन्यवाद";
  const fit = makeLineTex({ text: TEXT, tw: 1500, px: 108, minPx: 54, maxW: 1340, maxLines: 2,
    padX: 70, padTop: 26, color: "#F7F8FB", letterSpacing: 1 });
  const kFit = makeLineTex({ text: kickText, tw: 900, px: 52, minPx: 34, maxW: 780, maxLines: 1,
    padX: 50, padTop: 18, color: ACCENT, letterSpacing: 2 });
  const kickH = kFit.h * 0.72;
  const planeW = fit.w, planeH = fit.h + kickH;
  const mainY = -kickH * 0.24;
  const slabW = planeW + 0.34, slabH = planeH + 0.26, DEPTH = 0.19;
  const halo = addHalo(g, { x: 0, y: 0, z: -0.45, w: slabW + 2.0, h: slabH + 1.5,
    color: ACCENT, opacity: 0.26 });
  const accentLines = addAccentLines(g, 4, slabW + 1.5, slabH + 1.2, { seed: 606, z: -0.55 });
  const slab = slabMesh(slabW, slabH, DEPTH, 0x0c1220, { opacity: 0.93, rough: 0.34, metal: 0.32, r: 0.22 });
  g.add(slab);
  const inset = new THREE.Mesh(new THREE.PlaneGeometry(planeW + 0.10, planeH + 0.08),
    new THREE.MeshStandardMaterial({ color: 0x131e34, roughness: 0.5, metalness: 0.15, transparent: true, opacity: 0.85 }));
  inset.material.userData.baseOpacity = 0.85;
  inset.position.z = DEPTH / 2 + 0.006;
  g.add(inset);
  const title = addTextPlane(g, fit, { x: 0, y: mainY, z: DEPTH / 2 + 0.065, order: 6 });
  const kickPlane = addTextPlane(g, kFit, { x: 0, y: slabH / 2 - 0.31, z: DEPTH / 2 + 0.072, order: 7 });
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
    group: g, layers: ["animated gradient backdrop", "soft accent halo", "extruded slab",
      "inset panel", "staggered kicker plane", "main title plane", "accent detail bar",
      "4 moving accent lines", "3 floating chips", "2 accent rings", "20 drifting particles",
      "light sweep", "shadow catcher", "edge vignette"],
    planes: ["kicker", "main", "detail accent bar"],
    accentLines: 4, particles: 20, stagger: 0.16,
    cameraMode: "orbit-wide", cameraMove: `dolly ${CAM_FAR.toFixed(2)} -> ${CAM_NEAR.toFixed(2)} with wide 0.60 rad orbit`,
    entrance: 0.30, exit: 0.32, scale: (FULL ? 1.00 : 0.42) * PK, rise: 0.78, hold: true,
    update(t, s, fade) {
      g.position.set(0.42 * (1 - s.er), LAYOUT_CFG[LAYOUT].baseY - 0.78 * (1 - s.e) + 0.012 * Math.sin(t * 1.7) - 0.03 * (1 - s.eo), -0.35 * (1 - s.er));
      g.rotation.set(0.34 * (1 - s.er), -0.44 * (1 - s.er) + 0.025 * Math.sin(t * 0.9), 0.018 * Math.sin(t * 0.65));
      g.scale.setScalar(this.scale * (0.86 + 0.14 * s.e) * (0.965 + 0.035 * s.eo));
      fadeGroup(g, fade);
      // staggered reveal: kicker first, main title second, accent detail last
      const kp = easeOutCubic(clamp01((t - 0.04) / 0.42));
      kickPlane.position.y = slabH / 2 - 0.31 + 0.13 * (1 - kp) + 0.012 * Math.sin(t * 1.1);
      kickPlane.position.x = -0.22 * (1 - kp);
      kickPlane.material.opacity = kp * fade;
      const tp = easeOutBack(clamp01((t - 0.20) / 0.56), 1.1);
      const to = easeOutCubic(clamp01((t - 0.16) / 0.36));
      title.scale.setScalar(Math.max(0.001, 0.86 + 0.14 * tp));
      title.position.y = mainY - 0.24 * (1 - to) + 0.022 * Math.sin(t * 1.2);
      title.material.opacity = to * fade;
      halo.scale.set(1.0 + 0.05 * Math.sin(t * 0.9), 1.0 + 0.04 * Math.cos(t * 0.8), 1);
      halo.material.opacity = halo.material.userData.baseOpacity * (0.8 + 0.2 * Math.sin(t * 1.15)) * fade;
      accentLines.forEach((ln, i) => {
        const ap = easeOutCubic(clamp01((t - 0.18 - i * 0.09) / 0.46));
        ln.mesh.position.set(ln.bx + 0.16 * Math.sin(t * ln.speed + ln.phase), ln.by + 0.04 * Math.cos(t * 0.7 + i), ln.mesh.position.z);
        ln.mesh.rotation.z = ln.rot + 0.06 * Math.sin(t * 0.55 + i);
        ln.mesh.scale.set(Math.max(0.001, ap), 1, 1);
      });
      const bp = easeOutCubic(clamp01((t - 0.34) / 0.42));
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
  camera.rotation.z += 0.006 * Math.sin(t * 0.8);
}

let currentAdj = null;   // adaptive placement for an inset card (face clear / safe area)
function setTime(t) {
  const s = entranceState(t, built.entrance, built.exit, Boolean(built.hold));
  built.update(t, s, s.fade);
  group.scale.multiplyScalar(popScale(s));
  if (currentAdj) {
    group.position.x += currentAdj.dx;
    group.position.y += currentAdj.dy;
    group.scale.multiplyScalar(currentAdj.scale);
  }
  placeCamera(t, built.cameraMode);
  backdropMat.uniforms.uTime.value = t;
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

// render the current time; a full card with a reserved caption band clears the
// whole buffer first and draws only the top W x H_V region
function drawFrame() {
  if (RESERVE > 0) {
    renderer.setViewport(0, RESERVE, W, H_V);
    gl.disable(gl.SCISSOR_TEST);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  }
  renderer.render(scene, camera);
}

const safeMargins = { top: Math.round(H * 0.08), bottom: Math.round(H * 0.08), side: Math.round(W * 0.06) };
const captionBandTop = Math.round(H * CAPTION_BAND_FRAC);

function boxOverlapArea(a, b) {
  if (!a || !b) return 0;
  const ox = Math.min(a[2], b[2]) - Math.max(a[0], b[0]);
  const oy = Math.min(a[3], b[3]) - Math.max(a[1], b[1]);
  return ox > 0 && oy > 0 ? ox * oy : 0;
}

// measure the foreground only (hide the opaque backdrop/vignette)
function measureFg(t, adj, alphaMin = 8) {
  const savedAdj = currentAdj;
  currentAdj = adj;
  const bd = backdrop.visible, vg = vignette.visible;
  backdrop.visible = false;
  vignette.visible = false;
  setTime(t);
  drawFrame();
  readRaw(raw);
  backdrop.visible = bd;
  vignette.visible = vg;
  currentAdj = savedAdj;
  let mnX = W, mxX = -1, mnY = H, mxY = -1, alphaPx = 0;
  for (let y = 0; y < H; y += 1) {
    const row = (H - 1 - y) * W * 4;
    for (let x = 0; x < W; x += 1) {
      if (raw[row + x * 4 + 3] > alphaMin) {
        alphaPx += 1;
        if (x < mnX) mnX = x;
        if (x > mxX) mxX = x;
        if (y < mnY) mnY = y;
        if (y > mxY) mxY = y;
      }
    }
  }
  return { bbox: alphaPx ? [mnX, mnY, mxX, mxY] : null, alphaPx };
}

// Adaptive inset placement: keep the whole panel clear of the face box and
// inside the safe area above the caption band (shift first, then shrink).
const peakIdx = Math.max(0, Math.min(frames - 1, Math.floor(frames / 2)));
const peakT = peakIdx / FPS;
let placement = null;
if (LAYOUT === "inset") {
  const pad = 28;
  const face = FACE_BOX ? [FACE_BOX[0] - pad, FACE_BOX[1] - pad,
    FACE_BOX[0] + FACE_BOX[2] + pad, FACE_BOX[1] + FACE_BOX[3] + pad] : null;
  const lim = [safeMargins.side, safeMargins.top, W - safeMargins.side,
    Math.min(H - safeMargins.bottom, captionBandTop - 10)];
  // compact corner panel: never a half-frame split over the a-roll
  const compact = (bb) => Boolean(bb && (bb[2] - bb[0]) <= W * 0.36 && (bb[3] - bb[1]) <= H * 0.42);
  const fits = (bb, f) => Boolean(bb && bb[0] >= lim[0] && bb[1] >= lim[1] && bb[2] <= lim[2]
    && bb[3] <= lim[3] && compact(bb) && (!f || boxOverlapArea(bb, f) === 0));
  const base = measureFg(peakT, null);
  let chosen = null;
  let probes = 1;
  if (fits(base.bbox, face)) {
    chosen = { dx: 0, dy: 0, scale: 1, bbox: base.bbox };
  } else if (base.bbox) {
    const px = measureFg(peakT, { dx: 0.5, dy: 0, scale: 1 });
    const py = measureFg(peakT, { dx: 0, dy: 0.5, scale: 1 });
    probes += 2;
    const kx = px.bbox ? Math.max(40, (px.bbox[0] - base.bbox[0]) / 0.5) : 220;
    const ky = py.bbox ? Math.max(40, (base.bbox[3] - py.bbox[3]) / 0.5) : 220;
    for (const sc of [1, 0.92, 0.84, 0.76, 0.68, 0.60, 0.52, 0.44, 0.36]) {
      if (chosen) break;
      const m0 = sc === 1 ? base : measureFg(peakT, { dx: 0, dy: 0, scale: sc });
      if (sc !== 1) probes += 1;
      if (!m0.bbox) continue;
      if (fits(m0.bbox, face)) {
        chosen = { dx: 0, dy: 0, scale: sc, bbox: m0.bbox };
        break;
      }
      if (!face) continue;
      const shiftPx = [
        { x: (face[2] - m0.bbox[0]) + 2, y: 0 },     // right of the face
        { x: (face[0] - m0.bbox[2]) - 2, y: 0 },     // left of the face
        { x: 0, y: (face[3] - m0.bbox[1]) + 2 },     // below the face
        { x: 0, y: (face[1] - m0.bbox[3]) - 2 },     // above the face
      ];
      for (const sp of shiftPx) {
        const dx = sp.x / kx;
        const dy = -sp.y / ky;
        const pred = [m0.bbox[0] + sp.x, m0.bbox[1] + sp.y, m0.bbox[2] + sp.x, m0.bbox[3] + sp.y];
        if (!fits(pred, face)) continue;
        const adj = { dx, dy, scale: sc };
        const mv = measureFg(peakT, adj);
        probes += 1;
        if (fits(mv.bbox, face)) {
          chosen = { ...adj, bbox: mv.bbox };
          break;
        }
      }
    }
  }
  if (!chosen) chosen = { dx: 0, dy: 0, scale: 0.34, bbox: base.bbox };
  currentAdj = { dx: chosen.dx, dy: chosen.dy, scale: chosen.scale };
  const maxBox = { max_width_frac: 0.36, max_height_frac: 0.42 };
  placement = {
    face_box: FACE_BOX, max_box: maxBox,
    clear_of_face: Boolean(face && chosen.bbox && boxOverlapArea(chosen.bbox, face) === 0),
    adjust: { dx: Math.round(chosen.dx * 1000) / 1000, dy: Math.round(chosen.dy * 1000) / 1000,
              scale: chosen.scale },
    fg_bbox: chosen.bbox, probes,
  };
} else if (KEEPOUT) {
  // Fit the whole foreground (all labels and nodes) inside the clear box
  // around the presenter silhouette. The backdrop stays full-bleed, so the
  // card still plays behind the presenter while no label is hidden by it.
  const pad = 14;
  const box = [KEEPOUT[0] + pad, KEEPOUT[1] + pad, KEEPOUT[2] - pad, KEEPOUT[3] - pad];
  const probeTimes = [DUR * 0.18, DUR * 0.5, DUR * 0.82];
  // only solid content (panel, labels, chips) has to fit: the soft shadow and
  // glow may slip under the presenter without hiding any text
  const SOLID = 140;
  const unionBox = (adj, alphaMin = SOLID) => {
    let u = null;
    for (const tt of probeTimes) {
      const m = measureFg(tt, adj, alphaMin);
      if (!m.bbox) continue;
      u = u ? [Math.min(u[0], m.bbox[0]), Math.min(u[1], m.bbox[1]),
               Math.max(u[2], m.bbox[2]), Math.max(u[3], m.bbox[3])] : m.bbox;
    }
    return u;
  };
  let probes = 0;
  const baseUnion = unionBox(null);
  const basePeak = measureFg(peakT, null, SOLID);
  probes += probeTimes.length + 1;
  if (baseUnion && basePeak.bbox) {
    const bw = box[2] - box[0], bh = box[3] - box[1];
    const sc = Math.min(1, (bw / Math.max(1, baseUnion[2] - baseUnion[0])),
      (bh / Math.max(1, baseUnion[3] - baseUnion[1]))) * 0.94;
    // calibrate world dx/dy against the peak frame (same time as the probe)
    const px = measureFg(peakT, { dx: 0.5, dy: 0, scale: 1 }, SOLID);
    const py = measureFg(peakT, { dx: 0, dy: 0.5, scale: 1 }, SOLID);
    probes += 2;
    const kx = px.bbox ? Math.max(40, (px.bbox[0] - basePeak.bbox[0]) / 0.5) : 220;
    const ky = py.bbox ? Math.max(40, (basePeak.bbox[3] - py.bbox[3]) / 0.5) : 220;
    let adj = { dx: 0, dy: 0, scale: sc };
    let bb = unionBox(adj);
    probes += probeTimes.length;
    for (let pass = 0; pass < 6 && bb; pass += 1) {
      const inside = bb[0] >= box[0] - 2 && bb[1] >= box[1] - 2
        && bb[2] <= box[2] + 2 && bb[3] <= box[3] + 2;
      if (inside) break;
      // shrink if the moving camera makes the content larger at another time
      const fw = bw / Math.max(1, bb[2] - bb[0]);
      const fh = bh / Math.max(1, bb[3] - bb[1]);
      const fac = Math.min(1, fw, fh);
      if (fac < 0.995) {
        adj = { dx: adj.dx, dy: adj.dy, scale: adj.scale * fac * 0.97 };
        bb = unionBox(adj);
        probes += probeTimes.length;
        if (!bb) break;
      }
      const sx = (box[0] + box[2]) / 2 - (bb[0] + bb[2]) / 2;
      const sy = (box[1] + box[3]) / 2 - (bb[1] + bb[3]) / 2;
      adj = { dx: adj.dx + sx / kx, dy: adj.dy - sy / ky, scale: adj.scale };
      bb = unionBox(adj);
      probes += probeTimes.length;
    }
    if (bb) {
      const inside = bb[0] >= box[0] - 2 && bb[1] >= box[1] - 2
        && bb[2] <= box[2] + 2 && bb[3] <= box[3] + 2;
      currentAdj = { dx: adj.dx, dy: adj.dy, scale: adj.scale };
      placement = {
        keepout: KEEPOUT, keepout_safe: box, clear_of_presenter: inside,
        adjust: { dx: Math.round(adj.dx * 1000) / 1000, dy: Math.round(adj.dy * 1000) / 1000,
                  scale: Math.round(adj.scale * 1000) / 1000 },
        fg_bbox: bb, probes,
      };
    }
  }
}

for (let i = 0; i < frames; i += 1) {
  const t = i / FPS;
  setTime(t);
  drawFrame();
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

// measure the foreground only at the peak frame (for safe-area/band gates) and
// at the first frame (proof of the entrance pop: frame 1 is not full size)
const peak = measureFg(peakT, currentAdj);
const firstFg = measureFg(0, currentAdj);
const bbox = peak.bbox;
const alphaPx = peak.alphaPx;
const visible = alphaPx >= Math.round(W * H * 0.01);
const insideSafe = Boolean(bbox && bbox[0] >= safeMargins.side && bbox[2] <= W - safeMargins.side
  && bbox[1] >= safeMargins.top && bbox[3] <= H - safeMargins.bottom);
const aboveCaptionBand = Boolean(bbox && bbox[3] <= captionBandTop);
const firstFrame = {
  t: 0, bbox: firstFg.bbox, alpha_px: firstFg.alphaPx,
  coverage: Math.round((firstFg.alphaPx / (W * H)) * 10000) / 10000,
  visible: firstFg.alphaPx >= Math.round(W * H * 0.004),
  size_ratio: peak.alphaPx ? Math.round(Math.sqrt(firstFg.alphaPx / peak.alphaPx) * 1000) / 1000 : 0,
  scale_from: POP_FROM,
};

const marker = {
  scene: SCENE, layout: LAYOUT, opaque: FULL, reserve_bottom: 0, full_bleed: FULL,
  content_height: H_V,
  engine: "three.js", revision: THREE.REVISION,
  webgl: gl.getParameter(gl.VERSION), renderer: "webgl-raub + glfw-raub (invisible window)",
  frames, fps: FPS, duration: DUR, width: W, height: H, alpha: !FULL,
  text: TEXT, kicker: KICKER, label: LABEL || undefined, a: A_TEXT, b: B_TEXT, icon: ICON,
  icon_set: ICON_SET || undefined, icon_name: ICON_NAME || undefined,
  icon_source: ICON_IMG ? ICON_SRC : "built-in-shapes",
  icon_file: ICON_IMG ? ICON_SVG : undefined,
  lines: (SCENE === "phrase" || SCENE === "end-card" || SCENE === "stat-card" || SCENE === "source-card") ? TEXT : undefined,
  font: family, render_ms: ms,
  out: OUT, marker: path.join(OUT, "marker.json"), generated: new Date().toISOString(),
  animation: {
    layers: built.layers,
    camera_move: built.cameraMove,
    entrance_s: built.entrance, exit_s: built.exit,
    readable_hold_s: Math.round(Math.max(0, DUR - built.entrance - built.exit) * 100) / 100,
    easing: ["easeOutBack entrance", "easeOutCubic stagger", "easeInOutCubic arrow/fill", "easeInOutSine camera/exit"],
    text_planes: built.planes || ["title"], stagger_s: built.stagger || 0,
    count_up: built.countUp || null,
    parallax: "layers at different z depths shift differently under the dolly/orbit camera",
    backdrop_motion: FULL ? "animated gradient shader (moving glows, bands and grid)" : "none (inset alpha)",
    rim_light: "animated key / rim / fill lights + soft additive halo",
    vignette: FULL ? "soft edge vignette over the finished frame" : "none outside the inset panel",
    accent_particles: built.particles || 0, accent_lines: built.accentLines || 0,
  },
  placement: placement || undefined,
  source_layout: built.source_layout || undefined,
  first_frame: firstFrame,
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
