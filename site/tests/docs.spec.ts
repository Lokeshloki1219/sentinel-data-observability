import AxeBuilder from "@axe-core/playwright";
import { test, expect } from "@playwright/test";
import { BASE, allDocPaths, backgrounds } from "./helpers";

test("every docs page returns 200 and has an h1", async ({ page }) => {
  const paths = await allDocPaths();
  expect(paths.length).toBeGreaterThanOrEqual(18);
  for (const path of paths) {
    const res = await page.goto(path);
    expect(res?.status(), path).toBe(200);
    await expect(page.locator("h1"), path).toHaveCount(1);
  }
});

test("docs read without JavaScript", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();
  await page.goto(`${BASE}/docs/quick-start/`);
  await expect(page.locator("main")).toContainText("sentinel-observability[all]");
  await context.close();
});

test("a deep link loads with styles", async ({ page }) => {
  const res = await page.goto(`${BASE}/docs/guides/dbt/`);
  expect(res?.status()).toBe(200);
  const { actual, expected } = await backgrounds(page);
  expect(expected).not.toBe("rgba(0, 0, 0, 0)");
  expect(actual).toBe(expected);
});

for (const colorScheme of ["light", "dark"] as const) {
  test(`no page fails axe in ${colorScheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    for (const path of await allDocPaths()) {
      await page.goto(path);
      const { violations } = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(violations.map((v) => `${v.id}: ${v.nodes[0]?.html}`), path).toEqual([]);
    }
  });
}

test("docs pages with wide tables or code never scroll sideways at 320px", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  for (const path of ["guides/dbt", "reference/cli", "guides/airflow"]) {
    await page.goto(`${BASE}/docs/${path}/`);
    expect(await page.evaluate(() => document.documentElement.scrollWidth), path).toBeLessThanOrEqual(320);
  }
});
