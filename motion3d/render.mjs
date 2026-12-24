#!/usr/bin/env node
// Local 3D motion-graphics renderer: three.js on a headless WebGL context
// (webgl-raub + glfw-raub, an invisible window). One scene, one timeline,
// RGBA PNG frames with a transparent background.
//
//   node motion3d/render.mjs --scene end-card --text "भारत में भ्रष्टाचार" \
//        --kicker "" --duration 3 --out edit/work/3d/end-card --json
//
// The text is shaped with Skia (@napi-rs/canvas) on a 2D canvas, then mapped on
// a 3D plane in front of an extruded slab. Layers: inset panel, text, accent
// bar, floating chips, two accent rings, drifting particles, a light sweep and
// a soft shadow catcher, with an orbiting camera and eased entrance/exit.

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
const DUR = Number(args.duration || 3.0);
const SCENE = String(args.scene || "claim");
const TEXT = String(args.text || "यह एक टेस्ट है");
const KICKER = String(args.kicker || "");
const ACCENT = String(args.accent || "#FFB020");
const ACCENT2 = String(args.accent2 || "#5AC8FA");
const FONT = String(args.font || "Noto Sans Devanagari");
const OUT = path.resolve(String(args.out || path.join(repo, "edit", "work", "motion3d", SCENE)));
const FONTS_DIR = String(args.fonts || path.join(process.env.USERPROFILE || process.env.HOME || "", ".vfe", "fonts"));
const JSON_OUT = Boolean(args.json);

// ---- canvas + text ---------------------------------------------------------
const { createCanvas, GlobalFonts } = require("@napi-rs/canvas");
for (const dir of [FONTS_DIR, path.join(repo, "assets", "fonts")]) {
  if (!fs.existsSync(dir)) continue;
  for (const f of fs.readdirSync(dir)) {
    if (/\.(ttf|otf)$/i.test(f)) GlobalFonts.registerFromPath(path.join(dir, f));
  }
}
const family = GlobalFonts.has(FONT) ? FONT : (GlobalFonts.has("Noto Sans Devanagari") ? "Noto Sans Devanagari" : "Arial");

const TW = 1500;                       // texture width in pixels
const MAX_LINES = 2;
const MAX_TEXT_W = TW - 140;
function layoutAt(ctx, text, px) {
  ctx.font = `bold ${px}px "${family}"`;
  const words = String(text).split(/\s+/).filter(Boolean);
  const lines = [];
  let line = "";
  for (const w of words) {
    const tryLine = line ? `${line} ${w}` : w;
    if (line && ctx.measureText(tryLine).width > MAX_TEXT_W) {
      lines.push(line);
      line = w;
    } else line = tryLine;
  }
  if (line) lines.push(line);
  return lines;
}
// Fit the whole title: wrap to two lines, then shrink the font until every word
// fits inside the card width (no mid-phrase cut, no clipped edge).
function fitText(ctx, text, startPx) {
  const total = String(text).split(/\s+/).filter(Boolean).length;
  for (let px = startPx; px >= 56; px -= 4) {
    const ls = layoutAt(ctx, text, px);
    ctx.font = `bold ${px}px "${family}"`;
    const fitsWidth = ls.every((l) => ctx.measureText(l).width <= MAX_TEXT_W);
    const kept = ls.join(" ").split(/\s+/).filter(Boolean).length;
    if (ls.length > 0 && ls.length <= MAX_LINES && fitsWidth && kept === total) {
      return { lines: ls, px };
    }
  }
  return { lines: layoutAt(ctx, text, 56).slice(0, MAX_LINES), px: 56 };
}

const measure = createCanvas(TW, 10).getContext("2d");
const fitted = fitText(measure, TEXT, 104);
const bodyPx = fitted.px;
const lines = fitted.lines;
const kickerPx = KICKER ? 44 : 0;
const padX = 70;
const padTop = 64;
const kickerH = KICKER ? kickerPx + 26 : 0;
const lineH = Math.round(bodyPx * 1.34);
const TH = padTop + kickerH + lines.length * lineH + padTop;

const texCanvas = createCanvas(TW, TH);
const tx = texCanvas.getContext("2d");
tx.clearRect(0, 0, TW, TH);
tx.textBaseline = "middle";
tx.textAlign = "left";
if (KICKER) {
  tx.font = `bold ${kickerPx}px "${family}"`;
  tx.fillStyle = ACCENT;
  tx.fillText(KICKER.toUpperCase(), padX, padTop + kickerPx * 0.5);
}
tx.font = `bold ${bodyPx}px "${family}"`;
tx.fillStyle = "#F7F8FB";
tx.shadowColor = "rgba(0,0,0,0.55)";
tx.shadowBlur = 14;
tx.shadowOffsetY = 7;
lines.forEach((ln, i) => {
  tx.fillText(ln, padX, padTop + kickerH + lineH * i + lineH * 0.5);
});
tx.shadowColor = "transparent";
if (args.debug_text) fs.writeFileSync(String(args.debug_text), texCanvas.toBuffer("image/png"));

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

// lights: a key from top-left front (casts the shadow), an amber rim, a cool fill
const key = new THREE.DirectionalLight(0xffffff, 2.2);
key.position.set(-3.2, 4.2, 6.0);
key.castShadow = true;
key.shadow.mapSize.set(1024, 1024);
key.shadow.radius = 5;
key.shadow.bias = -0.0008;
const sc = key.shadow.camera;
sc.left = -5; sc.right = 5; sc.top = 4; sc.bottom = -4; sc.near = 0.5; sc.far = 20;
scene.add(key);
const rim = new THREE.DirectionalLight(new THREE.Color(ACCENT), 1.5);
rim.position.set(4.5, 1.8, -2.0);
scene.add(rim);
const fill = new THREE.DirectionalLight(new THREE.Color(ACCENT2), 0.75);
fill.position.set(-4.0, -1.2, 3.0);
scene.add(fill);
scene.add(new THREE.AmbientLight(0xffffff, 0.5));

// world scale: 300 texture px per world unit
const PX = 300;
// 16:9 talking heads keep the face in the middle: put the card in the lower third,
// between the chin and the caption band, and a little smaller. Vertical reels stay centred.
const LANDSCAPE = W > H;
const BASE_Y = LANDSCAPE ? -0.57 : 0.18;
// a portrait frame sees only ~2.4 world units across, so the same slab must shrink
// to fit inside the 9:16 width (1.0 clipped both edges of the title)
const CARD_SCALE = LANDSCAPE ? 0.58 : 0.42;
const planeW = TW / PX;
const planeH = TH / PX;
const slabW = planeW + 0.34;
const slabH = planeH + 0.26;
const DEPTH = 0.19;

function roundedRectShape(w, h, r) {
  const s = new THREE.Shape();
  const x = -w / 2, y = -h / 2;
  s.moveTo(x + r, y);
  s.lineTo(x + w - r, y); s.quadraticCurveTo(x + w, y, x + w, y + r);
  s.lineTo(x + w, y + h - r); s.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  s.lineTo(x + r, y + h); s.quadraticCurveTo(x, y + h, x, y + h - r);
  s.lineTo(x, y + r); s.quadraticCurveTo(x, y, x + r, y);
  return s;
}

// card group: extruded slab + inset panel + text plane + accent bar + chips
const card = new THREE.Group();
const slabGeo = new THREE.ExtrudeGeometry(roundedRectShape(slabW, slabH, 0.22), {
  depth: DEPTH, bevelEnabled: true, bevelThickness: 0.04, bevelSize: 0.04, bevelSegments: 3, curveSegments: 12,
});
slabGeo.translate(0, 0, -DEPTH / 2);
const slabMat = new THREE.MeshStandardMaterial({
  color: 0x0c1220, roughness: 0.36, metalness: 0.28, transparent: true, opacity: 0.9,
});
const slab = new THREE.Mesh(slabGeo, slabMat);
slab.castShadow = true;
card.add(slab);

// inset face panel: a second plane in front of the slab for visible depth
const insetMat = new THREE.MeshStandardMaterial({
  color: 0x131e34, roughness: 0.5, metalness: 0.15, transparent: true, opacity: 0.9,
});
const inset = new THREE.Mesh(new THREE.PlaneGeometry(planeW + 0.10, planeH + 0.08), insetMat);
inset.position.z = DEPTH / 2 + 0.006;
card.add(inset);

// headless WebGL cannot take a foreign canvas object: upload the RGBA pixels
// as a DataTexture (flipY, because the 2D canvas has y down)
const srcPixels = tx.getImageData(0, 0, TW, TH).data;
const texPixels = new Uint8Array(TW * TH * 4);
for (let y = 0; y < TH; y += 1) {              // DataTexture ignores flipY: flip the rows here
  texPixels.set(srcPixels.subarray((TH - 1 - y) * TW * 4, (TH - y) * TW * 4), y * TW * 4);
}
const tex = new THREE.DataTexture(texPixels, TW, TH, THREE.RGBAFormat);
tex.flipY = false;
// no sRGB texture format on this WebGL 1 context: it would sample black;
// the output colour space is linear, so the drawn colours pass through exactly
// WebGL 1: a non-power-of-two texture samples black unless it clamps
tex.wrapS = THREE.ClampToEdgeWrapping;
tex.wrapT = THREE.ClampToEdgeWrapping;
tex.magFilter = THREE.LinearFilter;
tex.minFilter = THREE.LinearFilter;
tex.generateMipmaps = false;
tex.needsUpdate = true;
const textMat = new THREE.MeshBasicMaterial({
  map: tex, transparent: true, depthWrite: false, toneMapped: false,
});
const textMesh = new THREE.Mesh(new THREE.PlaneGeometry(planeW, planeH), textMat);
textMesh.position.z = DEPTH / 2 + 0.065;
card.add(textMesh);

const barMat = new THREE.MeshStandardMaterial({
  color: new THREE.Color(ACCENT), emissive: new THREE.Color(ACCENT), emissiveIntensity: 1.5,
  roughness: 0.28, transparent: true, opacity: 1,
});
const bar = new THREE.Mesh(new THREE.BoxGeometry(0.95, 0.075, 0.075), barMat);
bar.position.set(-slabW / 2 + 0.62, slabH / 2 - 0.13, DEPTH / 2 + 0.075);
bar.castShadow = true;
card.add(bar);

// floating accent chips (two in front, one behind): layered depth around the type
const chipMats = [
  new THREE.MeshStandardMaterial({ color: new THREE.Color(ACCENT), emissive: new THREE.Color(ACCENT),
    emissiveIntensity: 1.15, roughness: 0.3, transparent: true, opacity: 1 }),
  new THREE.MeshStandardMaterial({ color: new THREE.Color(ACCENT2), emissive: new THREE.Color(ACCENT2),
    emissiveIntensity: 1.05, roughness: 0.32, transparent: true, opacity: 1 }),
  new THREE.MeshStandardMaterial({ color: new THREE.Color(ACCENT), emissive: new THREE.Color(ACCENT),
    emissiveIntensity: 0.7, roughness: 0.4, transparent: true, opacity: 1 }),
];
const chipSpecs = [
  { x: slabW / 2 + 0.05, y: slabH / 2 - 0.05, z: 0.16, s: [0.34, 0.095, 0.075], rot: 0.55, mat: 0, front: 1 },
  { x: -slabW / 2 - 0.06, y: -slabH / 2 + 0.10, z: 0.13, s: [0.26, 0.085, 0.07], rot: -0.48, mat: 1, front: 1 },
  { x: slabW / 2 - 0.35, y: -slabH / 2 - 0.05, z: -0.30, s: [0.42, 0.10, 0.07], rot: 0.28, mat: 2, front: 0 },
];
const chips = chipSpecs.map((sp, idx) => {
  const m = new THREE.Mesh(new THREE.BoxGeometry(...sp.s), chipMats[sp.mat]);
  m.position.set(sp.x, sp.y, sp.z);
  m.rotation.z = sp.rot;
  if (sp.front) m.castShadow = true;
  card.add(m);
  return { mesh: m, spec: sp, phase: idx * 0.7 };
});

// two accent rings floating behind the card
const ringSpecs = [
  { r: 0.52, tube: 0.024, x: slabW * 0.36, y: slabH * 0.34, z: -0.42, color: ACCENT, speed: 0.65 },
  { r: 0.30, tube: 0.017, x: -slabW * 0.38, y: -slabH * 0.36, z: -0.52, color: ACCENT2, speed: -0.9 },
];
const rings = ringSpecs.map((sp) => {
  const mat = new THREE.MeshStandardMaterial({
    color: new THREE.Color(sp.color), emissive: new THREE.Color(sp.color),
    emissiveIntensity: 0.85, roughness: 0.35, metalness: 0.2, transparent: true, opacity: 1,
  });
  const mesh = new THREE.Mesh(new THREE.TorusGeometry(sp.r, sp.tube, 12, 64), mat);
  mesh.position.set(sp.x, sp.y, sp.z);
  card.add(mesh);
  return { mesh, mat, spec: sp };
});

// drifting particles (two shared materials, deterministic seeded layout)
function lcg(seed) {
  let s = seed >>> 0;
  return () => {
    s = (1664525 * s + 1013904223) >>> 0;
    return s / 4294967296;
  };
}
const rand = lcg(20261224);
const partMats = [
  new THREE.MeshBasicMaterial({ color: new THREE.Color(ACCENT), transparent: true, opacity: 1, toneMapped: false }),
  new THREE.MeshBasicMaterial({ color: 0xdff2ff, transparent: true, opacity: 1, toneMapped: false }),
];
const partGeo = new THREE.IcosahedronGeometry(0.055, 0);
const particles = [];
for (let i = 0; i < 22; i += 1) {
  const mat = partMats[i % 2];
  const mesh = new THREE.Mesh(partGeo, mat);
  const bx = (rand() - 0.5) * (slabW + 0.9);
  const by = (rand() - 0.5) * (slabH + 0.55);
  const bz = -0.25 + rand() * 0.55;
  mesh.position.set(bx, by, bz);
  const baseScale = 0.55 + rand() * 0.9;
  mesh.scale.setScalar(baseScale);
  card.add(mesh);
  particles.push({ mesh, mat, bx, by, bz, baseScale, phase: rand() * Math.PI * 2, speed: 0.5 + rand() * 0.7 });
}

// light sweep: a soft additive strip that crosses the card once during the hold
const sweepMat = new THREE.MeshBasicMaterial({
  color: 0xfff4dc, transparent: true, opacity: 0, depthWrite: false,
  blending: THREE.AdditiveBlending, side: THREE.DoubleSide, toneMapped: false,
});
const sweep = new THREE.Mesh(new THREE.PlaneGeometry(0.42, slabH * 1.55), sweepMat);
sweep.position.set(0, 0.05, DEPTH / 2 + 0.085);
sweep.rotation.z = -0.32;
card.add(sweep);

scene.add(card);

// shadow catcher behind the card: gives the soft drop shadow under the alpha
const catcher = new THREE.Mesh(
  new THREE.PlaneGeometry(14, 9),
  new THREE.ShadowMaterial({ opacity: 0.32, transparent: true }),
);
catcher.position.set(0.25, -0.35, -1.15);
catcher.receiveShadow = true;
scene.add(catcher);

// ---- timeline --------------------------------------------------------------
const clamp01 = (v) => Math.min(1, Math.max(0, v));
const easeInOutSine = (p) => 0.5 - 0.5 * Math.cos(Math.PI * clamp01(p));
const easeOutCubic = (p) => 1 - Math.pow(1 - clamp01(p), 3);
function easeOutBack(p, s = 1.25) {
  const t = clamp01(p) - 1;
  return 1 + (s + 1) * t * t * t + s * t * t;
}

function setTime(t) {
  const p = clamp01(t / DUR);
  const enter = easeOutBack(clamp01(t / 0.52), 1.12);       // rise + settle, small overshoot
  const enterRot = easeOutCubic(clamp01(t / 0.66));
  const outro = clamp01((DUR - t) / 0.30);                    // fade and settle out
  const easeOut = easeInOutSine(outro);
  const fade = Math.min(clamp01(t / 0.20), easeOut);

  // card entrance: rises from below, un-tilts, settles; exit eases down and fades
  card.position.x = 0.42 * (1 - enterRot);
  card.position.y = BASE_Y - 0.78 * (1 - enter) + 0.012 * Math.sin(t * 1.7) * enterRot - 0.03 * (1 - easeOut);
  card.position.z = -0.35 * (1 - enterRot);
  card.rotation.x = 0.34 * (1 - enterRot);
  card.rotation.y = -0.44 * (1 - enterRot) + 0.025 * Math.sin(t * 0.9);
  card.rotation.z = 0.018 * Math.sin(t * 0.65);
  card.scale.setScalar((0.86 + 0.14 * enter) * CARD_SCALE * (0.965 + 0.035 * easeOut));

  slabMat.opacity = 0.9 * fade;
  insetMat.opacity = 0.9 * fade;
  textMat.opacity = fade;
  barMat.opacity = fade;

  // accent bar draws from the left, then holds steady
  const barP = easeOutCubic(clamp01((t - 0.18) / 0.42));
  bar.scale.x = Math.max(0.001, barP);
  bar.position.x = -slabW / 2 + 0.15 + 0.475 * barP;

  // chips: staggered slide-in from outside the card, almost no drift during the hold
  chips.forEach((c, i) => {
    const cp = easeOutCubic(clamp01((t - 0.24 - i * 0.08) / 0.40));
    const sp = c.spec;
    const dx = sp.x > 0 ? 0.28 : -0.28;
    c.mesh.position.x = sp.x + dx * (1 - cp);
    c.mesh.position.y = sp.y + 0.10 * Math.sin(t * 0.9 + i * 1.7) * cp;
    c.mesh.rotation.z = sp.rot + 0.25 * (1 - cp);
    c.mesh.scale.setScalar(Math.max(0.001, cp));
    chipMats[sp.mat].opacity = fade;
  });

  // rings: turn in with a stagger, then keep rotating slowly
  rings.forEach((r, i) => {
    const rp = easeOutBack(clamp01((t - 0.12 - i * 0.10) / 0.62), 1.1);
    r.mesh.scale.setScalar(Math.max(0.001, rp));
    r.mesh.rotation.z = r.spec.speed * t + 0.5 + 1.2 * (1 - clamp01((t - 0.1) / 0.9));
    r.mesh.rotation.x = 0.35 * Math.sin(t * 0.6 + i * 1.4);
    r.mesh.rotation.y = 0.25 * Math.cos(t * 0.5 + i);
    r.mat.opacity = fade;
    r.mat.emissiveIntensity = 0.7 + 0.35 * Math.sin(t * 1.4 + i * 2.0);
  });

  // particles: fade/scale in with a stagger, drift slowly + twinkle; exit fades them
  particles.forEach((pt) => {
    const pp = easeOutCubic(clamp01((t - 0.16 - pt.phase * 0.08) / 0.55));
    pt.mesh.position.x = pt.bx + 0.06 * Math.sin(t * pt.speed + pt.phase);
    pt.mesh.position.y = pt.by + 0.07 * Math.cos(t * pt.speed * 0.8 + pt.phase);
    pt.mesh.position.z = pt.bz + 0.10 * Math.sin(t * 0.6 + pt.phase * 1.3);
    pt.mesh.rotation.x = t * 0.5 + pt.phase;
    pt.mesh.rotation.y = t * 0.7 + pt.phase;
    pt.mesh.scale.setScalar(Math.max(0.001, pt.baseScale * pp * (0.82 + 0.18 * Math.sin(t * 1.8 + pt.phase))));
  });
  partMats[0].opacity = fade * (0.72 + 0.20 * Math.sin(t * 1.5));
  partMats[1].opacity = fade * (0.55 + 0.20 * Math.sin(t * 1.1 + 1.3));

  // one light sweep crosses the card while the title is readable
  const sw = clamp01((t - 0.44) / 0.82);
  if (sw > 0 && sw < 1) {
    sweep.position.x = -(slabW / 2 + 0.55) + (slabW + 1.1) * easeInOutSine(sw);
    sweepMat.opacity = Math.sin(Math.PI * sw) * 0.34 * fade;
  } else {
    sweepMat.opacity = 0;
  }

  // camera: slow push with a gentle orbit and breathing tilt
  const push = easeInOutSine(p);
  const theta = -0.30 + 0.60 * push;
  camera.position.set(0.40 * Math.sin(theta),
                      0.20 + 0.10 * Math.sin(theta * 0.8),
                      CAM_FAR + (CAM_NEAR - CAM_FAR) * push);
  camera.lookAt(0.05 * Math.sin(theta), 0.02, 0);
  camera.rotation.z += 0.004 * Math.sin(t * 0.8);

  // lights breathe with the card
  key.position.x = -3.2 + 0.55 * Math.sin(t * 0.55);
  key.position.y = 4.2 - 0.25 * Math.sin(t * 0.45);
  key.intensity = 2.1 + 0.18 * Math.sin(t * 1.1);
  rim.intensity = 1.35 + 0.35 * Math.sin(t * 1.3);
  fill.intensity = 0.72 + 0.20 * Math.sin(t * 0.9 + 0.8);
}

// ---- frames ----------------------------------------------------------------
fs.mkdirSync(OUT, { recursive: true });
for (const f of fs.readdirSync(OUT)) if (/^\d{4}\.png$/.test(f) || f === "marker.json") fs.rmSync(path.join(OUT, f));

const out = createCanvas(W, H);
const octx = out.getContext("2d");
const img = octx.createImageData(W, H);
const raw = new Uint8Array(W * H * 4);
const frames = Math.round(DUR * FPS);
const premultiplied = Boolean(renderer.getContextAttributes().premultipliedAlpha);
const started = Date.now();

for (let i = 0; i < frames; i += 1) {
  const t = i / FPS;
  setTime(t);
  renderer.render(scene, camera);
  gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, raw);
  // readPixels is bottom-up: flip rows into the 2D canvas, un-premultiply alpha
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
  fs.writeFileSync(path.join(OUT, `${String(i + 1).padStart(4, "0")}.png`), out.toBuffer("image/png"));
}
const ms = Date.now() - started;

const marker = {
  scene: SCENE, engine: "three.js", revision: THREE.REVISION,
  webgl: gl.getParameter(gl.VERSION), renderer: "webgl-raub + glfw-raub (invisible window)",
  frames, fps: FPS, duration: DUR, width: W, height: H, alpha: true,
  text: TEXT, kicker: KICKER, lines, font: family, render_ms: ms,
  out: OUT, marker: path.join(OUT, "marker.json"), generated: new Date().toISOString(),
  animation: {
    layers: ["extruded slab", "inset panel", "title plane", "accent bar", "3 floating chips",
             "2 accent rings", "22 drifting particles", "light sweep", "shadow catcher"],
    camera_move: "push " + CAM_FAR.toFixed(2) + " -> " + CAM_NEAR.toFixed(2) + " with 34 deg orbit",
    entrance_s: 0.52, exit_s: 0.30,
    readable_hold_s: Math.round(Math.max(0, DUR - 0.22 - 0.30) * 100) / 100,
    easing: ["easeOutBack entrance", "easeOutCubic stagger", "easeInOutSine camera/sweep/exit"],
  },
};
fs.writeFileSync(path.join(OUT, "marker.json"), JSON.stringify(marker, null, 2) + "\n");
doc.hide();
if (JSON_OUT) process.stdout.write(JSON.stringify(marker) + "\n");
else console.log(`motion3d: ${SCENE} ${frames} frames ${W}x${H}@${FPS} in ${ms} ms -> ${OUT}`);
process.exit(0);
