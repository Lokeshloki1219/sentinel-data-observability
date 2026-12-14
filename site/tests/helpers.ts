import { readdirSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";

export const BASE = "/sentinel-data-observability";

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
