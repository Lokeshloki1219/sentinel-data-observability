// Checks design/tokens.css: every fixed token exists, and the colour pairs meet WCAG 2.2 AA
// in both themes. Plain Node, no dependencies. Exit 1 names each failing pair.
import { readFileSync } from "node:fs";

const css = readFileSync(new URL("./tokens.css", import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");

const COLOURS = ["bg", "surface", "text", "text-muted", "border", "accent", "focus",
  "sev-critical", "sev-high", "sev-medium", "sev-low", "ok",
  "chart-1", "chart-2", "chart-3", "chart-4", "chart-5", "chart-6"].map((n) => `--sn-${n}`);
const OTHERS = ["font-body", "font-display", "font-mono", "space-1", "space-2", "space-3", "space-4",
  "space-5", "space-6", "space-7", "space-8", "radius", "motion-fast", "motion-slow", "ease"].map((n) => `--sn-${n}`);

// Collect every declaration block with the chain of selectors / at-rules around it.
function rules(text) {
  const out = [], stack = [];
  let buf = "";
  for (const ch of text) {
    if (ch === "{") { stack.push(buf.trim()); buf = ""; }
    else if (ch === "}") { if (buf.trim()) out.push({ path: [...stack], body: buf }); stack.pop(); buf = ""; }
    else if (ch === ";" && stack.length === 0) buf = ""; // top-level @import etc.
    else buf += ch;
  }
  return out;
}

function decls(body) {
  const map = {};
  for (const m of body.matchAll(/(--[\w-]+)\s*:\s*([^;]+)/g)) map[m[1]] = m[2].trim();
  return map;
}

const all = rules(css);
const find = (pred) => all.filter((r) => pred(r.path)).reduce((acc, r) => ({ ...acc, ...decls(r.body) }), {});
const light = find((p) => p.length === 1 && p[0] === ":root");
const darkAttr = find((p) => p.length === 1 && p[0].includes('[data-theme="dark"]'));
const darkMedia = find((p) => p.length === 2 && /prefers-color-scheme:\s*dark/.test(p[0]));

function parseColour(v) {
  let m = v.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (m) {
    const h = m[1].length === 3 ? [...m[1]].map((c) => c + c).join("") : m[1];
    return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
  }
  m = v.match(/^rgb\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)\s*\)$/i);
  return m ? m.slice(1, 4).map(Number) : null; // alpha is rejected: contrast needs an opaque colour
}

const lum = (rgb) => {
  const [r, g, b] = rgb.map((c) => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
if (Math.abs(ratio([0, 0, 0], [255, 255, 255]) - 21) > 1e-9) throw new Error("luminance maths is wrong");

const failures = [];

for (const name of OTHERS) if (!light[name]) failures.push(`:root: missing ${name}`);

// Both dark selectors must carry the same values, or the toggle and the OS setting disagree.
for (const name of new Set([...Object.keys(darkAttr), ...Object.keys(darkMedia)])) {
  if (darkAttr[name] !== darkMedia[name])
    failures.push(`dark: ${name} differs between [data-theme="dark"] (${darkAttr[name]}) and prefers-color-scheme (${darkMedia[name]})`);
}

// Each dark block must define every colour, or dark silently falls back to light values unchecked.
for (const [label, block] of [['[data-theme="dark"]', darkAttr], ["prefers-color-scheme: dark", darkMedia]]) {
  const missing = COLOURS.filter((n) => !block[n]);
  if (missing.length) failures.push(`dark: ${label} block is missing ${missing.join(", ")}`);
}

const pairs = [
  ...["--sn-text", "--sn-text-muted"].flatMap((fg) => ["--sn-bg", "--sn-surface"].map((bg) => [fg, bg, 4.5])),
  // Accent is link text and the primary-button fill behind --sn-bg text, so it needs text contrast.
  ["--sn-accent", "--sn-bg", 4.5], ["--sn-accent", "--sn-surface", 4.5], ["--sn-bg", "--sn-accent", 4.5],
  // Marks sit on cards and chart plots as well as on the page, so check both grounds.
  ...COLOURS.filter((n) => /focus|border|sev-|ok|chart-/.test(n))
    .flatMap((fg) => ["--sn-bg", "--sn-surface"].map((bg) => [fg, bg, 3])),
];

for (const [theme, tokens] of [["light", light], ["dark", { ...light, ...darkAttr }]]) {
  const resolve = (name, depth = 0) => {
    const v = tokens[name];
    const ref = v && v.match(/^var\((--[\w-]+)\)$/);
    return ref && depth < 5 ? resolve(ref[1], depth + 1) : v;
  };
  const colours = {};
  for (const name of COLOURS) {
    const v = resolve(name);
    if (!v) { failures.push(`${theme}: missing ${name}`); continue; }
    colours[name] = parseColour(v);
    if (!colours[name]) failures.push(`${theme}: ${name} is not an opaque hex or rgb() colour: ${v}`);
  }
  for (const [fg, bg, min] of pairs) {
    if (!colours[fg] || !colours[bg]) continue;
    const r = ratio(colours[fg], colours[bg]);
    if (r < min) failures.push(`${theme}: ${fg} on ${bg} is ${r.toFixed(2)}:1, needs ${min}:1`);
  }
}

if (failures.length) {
  console.error(`contrast check failed (${failures.length}):\n  ${failures.join("\n  ")}`);
  process.exit(1);
}
console.log("contrast ok (light, dark)");
