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
