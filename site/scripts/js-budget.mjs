// Front-page JavaScript budget: every script the built index.html can run, gzipped, must total at most
// 60 KB. Counts <script src> files, inline <script> bodies, astro-island component and renderer files,
// and every module any of them imports.
// Run after `npm run build`: node scripts/js-budget.mjs
import { readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

const LIMIT = 60 * 1024;
const BASE = "/sentinel-data-observability/";
const html = readFileSync("dist/index.html", "utf8");

// Built URLs are under the base path; dist/ holds them without it. Every module is keyed by its dist path,
// so one named both ways ("/sentinel-data-observability/_astro/x.js", "/_astro/x.js") counts once.
const distPath = (url) => (url.startsWith(BASE) ? url.slice(BASE.length) : url.replace(/^\//, ""));
// Static and dynamic imports of a built module: "./x.js", "../x.js" or "/x.js", resolved against `dir`.
const imports = (code, dir) =>
  [...code.matchAll(/(?:\bfrom|\bimport)\s*\(?\s*["'`]((?:\.{1,2})?\/(?!\/)[^"'`]+?\.m?js)["'`]/g)].map(([, spec]) =>
    distPath(new URL(spec, `http://x${dir}`).pathname),
  );
// Self-check: each specifier form and quote style, rooted with and without the base; not Array.from.
const probe = imports(`import"./a.js";import{b}from'../b.js';import(\`/sentinel-data-observability/_astro/c.js\`);import"/d.mjs";x.from("y")`, "/_astro/");
if (probe.join() !== "_astro/a.js,b.js,_astro/c.js,d.mjs") throw new Error(`budget import parser is broken: ${probe}`);
const scripts = new Map(); // dist path or "inline script n" -> code
const add = (path) => {
  if (scripts.has(path)) return;
  const code = readFileSync(`dist/${path}`, "utf8");
  scripts.set(path, code);
  for (const next of imports(code, `/${path.slice(0, path.lastIndexOf("/") + 1)}`)) add(next);
};
let inline = 0;
for (const [, attrs, body] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
  const src = attrs.match(/\bsrc="([^"]+)"/)?.[1];
  if (src) add(distPath(src));
  else if (!/type="application\/(ld\+)?json"/.test(attrs) && body.trim()) {
    scripts.set(`inline script ${++inline}`, body);
    imports(body, BASE).forEach(add); // inline scripts sit in index.html, at the base path
  }
}
for (const [, url] of html.matchAll(/\b(?:component|renderer)-url="([^"]+)"/g)) add(distPath(url));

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
