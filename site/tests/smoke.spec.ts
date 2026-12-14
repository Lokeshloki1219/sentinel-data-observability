import { test, expect, type Page } from "@playwright/test";
import { BASE } from "./helpers";

// Resolve --sn-bg in the page itself, so the test never hard-codes the hex.
async function backgrounds(page: Page) {
  return page.evaluate(() => {
    const probe = document.createElement("div");
    probe.style.backgroundColor = "var(--sn-bg)";
    document.body.appendChild(probe);
    const expected = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return { actual: getComputedStyle(document.body).backgroundColor, expected };
  });
}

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
