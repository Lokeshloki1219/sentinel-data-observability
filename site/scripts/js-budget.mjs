// Front-page JavaScript budget: every script the built index.html can run, gzipped, must total at most
// 60 KB. Counts <script src> files, inline <script> bodies, and astro-island component and renderer files.
// Run after `npm run build`: node scripts/js-budget.mjs
import { readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

const LIMIT = 60 * 1024;
const BASE = "/sentinel-data-observability/";
const html = readFileSync("dist/index.html", "utf8");

// Built URLs are under the base path; dist/ holds them without it.
const file = (url) => readFileSync(`dist/${url.startsWith(BASE) ? url.slice(BASE.length) : url.replace(/^\//, "")}`);
const scripts = new Map(); // name -> bytes, so a file named twice counts once
let inline = 0;
for (const [, attrs, body] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
  const src = attrs.match(/\bsrc="([^"]+)"/)?.[1];
  if (src) scripts.set(src, file(src));
  else if (!/type="application\/(ld\+)?json"/.test(attrs) && body.trim()) scripts.set(`inline script ${++inline}`, body);
}
for (const [, url] of html.matchAll(/\b(?:component|renderer)-url="([^"]+)"/g)) scripts.set(url, file(url));
// Islands import shared chunks; count each module they pull in once.
const seen = new Set();
const follow = (url) => {
  if (seen.has(url) || !url.endsWith(".js")) return;
  seen.add(url);
  const dir = url.slice(0, url.lastIndexOf("/") + 1);
  const code = scripts.get(url) ?? file(url);
  scripts.set(url, code);
  for (const [, spec] of String(code).matchAll(/(?:from|import)\s*\(?\s*"(\.{1,2}\/[^"]+)"/g))
    follow(new URL(spec, `http://x${dir}`).pathname);
};
for (const name of [...scripts.keys()]) if (name.startsWith("/")) follow(name);

let total = 0;
for (const [name, code] of scripts) {
  const size = gzipSync(code).length;
  total += size;
  console.log(`${String(size).padStart(7)}  ${name}`);
}
console.log(`${String(total).padStart(7)}  total gzipped bytes (limit ${LIMIT})`);
if (total > LIMIT) {
  console.error(`Over the front page's JavaScript budget by ${total - LIMIT} bytes.`);
  process.exit(1);
}
