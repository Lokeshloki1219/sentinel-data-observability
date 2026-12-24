import type { Page } from "@playwright/test";
import { readdirSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";

export const BASE = "/sentinel-data-observability";
// The site's own pages. A page listed here gets the axe, link, 320px and old-content checks.
export const PAGES = ["/", "/how-it-works/", "/what-it-catches/", "/integrations/", "/web-app/", "/get-started/"].map((p) => BASE + p);

// Reads the built site (run `npm run build` first) and lists every docs page as a URL path.
export async function allDocPaths(): Promise<string[]> {
  const root = join(process.cwd(), "dist", "docs");
  const paths: string[] = [];
  const walk = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const full = join(dir, name);
      if (statSync(full).isDirectory()) walk(full);
      else if (name === "index.html") {
        const rel = relative(root, dir).split(sep).filter(Boolean).join("/");
        paths.push(`${BASE}/docs/${rel ? rel + "/" : ""}`);
      }
    }
  };
  walk(root);
  return paths.sort();
}

// Resolve --sn-bg in the page itself, so tests never hard-code the hex.
export async function backgrounds(page: Page) {
  return page.evaluate(() => {
    const probe = document.createElement("div");
    probe.style.backgroundColor = "var(--sn-bg)";
    document.body.appendChild(probe);
    const expected = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return { actual: getComputedStyle(document.body).backgroundColor, expected };
  });
}
