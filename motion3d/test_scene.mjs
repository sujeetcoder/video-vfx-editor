#!/usr/bin/env node
// Test scene for the 3D renderer: one 3 second claim card that rises and
// settles, with a soft shadow and a slow camera push. Run it alone:
//
//   npm run test-scene            (or: node motion3d/test_scene.mjs [outdir])
//
// It exits non-zero when the frame count is wrong, a frame has no alpha
// channel, or the last frame is blank.
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..");
const out = path.resolve(process.argv[2] || path.join(repo, "edit", "work", "motion3d", "test"));
const { loadImage, createCanvas } = require("@napi-rs/canvas");

const r = spawnSync(process.execPath, [
  path.join(here, "render.mjs"),
  "--scene", "claim",
  "--text", "भारत में भ्रष्टाचार के खिलाफ लड़ाई सिर्फ नारेबाजी से नहीं होती",
  "--kicker", "CLAIM", "--duration", "3", "--fps", "30", "--width", "1920", "--height", "1080",
  "--out", out, "--json",
], { encoding: "utf8" });
if (r.status !== 0) { console.error(r.stderr || r.stdout); process.exit(1); }
const info = JSON.parse(r.stdout.trim().split("\n").pop());

const files = fs.readdirSync(out).filter((f) => /^\d{4}\.png$/.test(f)).sort();
const last = path.join(out, files[files.length - 1]);
const img = await loadImage(last);
const canvas = createCanvas(img.width, img.height);
const ctx = canvas.getContext("2d");
ctx.drawImage(img, 0, 0);
const data = ctx.getImageData(0, 0, img.width, img.height).data;
let alphaPx = 0, transparentPx = 0;
for (let i = 3; i < data.length; i += 4) { if (data[i] > 8) alphaPx += 1; else transparentPx += 1; }
const hasAlpha = img.width === 1920 && data.some((v, i) => i % 4 === 3 && v > 0 && v < 255);
const blank = alphaPx < img.width * img.height * 0.01;
const ok = files.length === info.frames && info.frames === 90 && transparentPx > 0 && hasAlpha && !blank;
console.log(JSON.stringify({
  ok, out, frames: files.length, expected: info.frames, size: [img.width, img.height],
  alpha_px: alphaPx, transparent_px: transparentPx, soft_alpha: hasAlpha,
  last_frame: files[files.length - 1], blank, scene: info.scene, revision: info.revision,
  webgl: info.webgl, render_ms: info.render_ms,
}, null, 2));
process.exit(ok ? 0 : 1);
