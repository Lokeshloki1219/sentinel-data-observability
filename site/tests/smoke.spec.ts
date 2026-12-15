import { test, expect } from "@playwright/test";
import { BASE, backgrounds } from "./helpers";

test("front page and docs index load under the base path", async ({ page }) => {
  for (const path of [`${BASE}/`, `${BASE}/docs/`]) {
    const res = await page.goto(path);
    expect(res?.status(), path).toBe(200);
    const { actual, expected } = await backgrounds(page);
    expect(expected, `${path} resolves --sn-bg`).not.toBe("rgba(0, 0, 0, 0)");
    expect(actual, path).toBe(expected);
  }
});

test("404 page is styled", async ({ page }) => {
  await page.goto(`${BASE}/no-such-page/`);
  const { actual, expected } = await backgrounds(page);
  expect(expected).not.toBe("rgba(0, 0, 0, 0)");
  expect(actual).toBe(expected);
});

test("every link on the front and example pages goes somewhere", async ({ page, request }) => {
  for (const path of [`${BASE}/`, ...["how-it-works", "what-it-catches", "integrations", "examples/nyc-311-ida"].map((p) => `${BASE}/${p}/`)]) {
    await page.goto(path);
    const hrefs = await page.locator("a[href]").evaluateAll((as) => as.map((a) => (a as HTMLAnchorElement).href));
    for (const href of new Set(hrefs)) {
      const url = new URL(href);
      if (url.origin !== new URL(page.url()).origin) continue; // GitHub and NYC Open Data: outside this site
      const res = await request.get(url.pathname);
      expect(res.status(), `${path} -> ${url.pathname}`).toBe(200);
      if (url.hash) {
        await page.goto(href);
        await expect(page.locator(url.hash), `${path} -> ${href}`).toHaveCount(1);
        await page.goto(path);
      }
    }
  }
});
