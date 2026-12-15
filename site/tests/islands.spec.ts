import { test, expect, type Page } from "@playwright/test";
import { BASE } from "./helpers";

const card = (page: Page) => page.locator("[data-incident-card]");
const chart = (page: Page) => page.locator("[data-metric-chart]");

// client:onscreen: the card's island hydrates once it is on screen.
async function hydratedCard(page: Page) {
  await page.goto(`${BASE}/`);
  await card(page).scrollIntoViewIfNeeded();
  await expect(page.locator("astro-island:has([data-incident-card])")).not.toHaveAttribute("ssr", "");
}

test("card: each choice says what it does", async ({ page }) => {
  await hydratedCard(page);
  const live = card(page).locator('[aria-live="polite"]');
  await expect(live).toHaveCount(1);
  // Start sequential focus at the card's heading; from there on, only the keyboard.
  await card(page).locator("h3").click();
  const seen = new Set<string>();
  for (const [name, says] of [
    ["Approve", "type 3f9a1c2e"],
    ["Snooze", "24 hours"],
    ["Not a problem", "30-day rule"],
  ]) {
    const button = card(page).getByRole("button", { name, exact: true });
    for (let i = 0; i < 10 && !(await button.evaluate((b) => b === document.activeElement)); i++)
      await page.keyboard.press("Tab");
    await expect(button).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(live).toContainText(says);
    seen.add(await live.innerText());
    await page.keyboard.press("Shift+Tab"); // so the next Tab search starts before the next button
  }
  expect(seen.size).toBe(3);
});

test("card is labelled sample data", async ({ page }) => {
  await page.goto(`${BASE}/`);
  await expect(card(page).getByText("Sample data")).toBeVisible();
});

test("chart marks the anomaly by shape and label", async ({ page }) => {
  await page.goto(`${BASE}/`);
  const mark = chart(page).locator("svg[data-anomaly]");
  await expect(mark).toHaveCount(1);
  await expect(mark).toHaveAccessibleName(/0 of 41,382/);
  await expect(mark.locator("path")).toHaveCount(1); // the octagon, critical's shape
  await expect(chart(page).getByText("9 Dec: no row has a borough")).toBeVisible();
  await expect(chart(page).getByText("Sample data")).toBeVisible();
});

test("chart has a table view", async ({ page }) => {
  await page.goto(`${BASE}/`);
  const table = chart(page).locator("table");
  await expect(table).toBeHidden();
  await chart(page).locator("summary", { hasText: "Show as table" }).focus();
  await page.keyboard.press("Enter");
  await expect(table).toBeVisible();
  await expect(table.locator("tbody tr")).toHaveCount(14);
  await expect(table.locator("tbody tr").last()).toContainText("9 Dec");
});

test("chart is static under reduced motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(`${BASE}/`);
  await chart(page).scrollIntoViewIfNeeded();
  await page.waitForTimeout(500);
  expect(await chart(page).evaluate((el) => el.getAnimations({ subtree: true }).length)).toBe(0);
  await expect(chart(page).locator("svg[data-anomaly]")).toBeVisible();
});

test("chart draws on view, then rests on the full chart", async ({ page }) => {
  await page.goto(`${BASE}/`);
  await chart(page).scrollIntoViewIfNeeded();
  await expect.poll(() => chart(page).evaluate((el) => el.getAnimations({ subtree: true }).length)).toBeGreaterThan(0);
  await expect.poll(() => chart(page).evaluate((el) => el.getAnimations({ subtree: true }).length), { timeout: 5000 }).toBe(0);
  await expect(chart(page).locator("[data-armed]")).toHaveCount(0);
});

test("no JavaScript: chart, label and card still show", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();
  await page.goto(`${BASE}/`);
  await expect(chart(page).locator("svg[data-anomaly]")).toBeVisible();
  await expect(chart(page).getByText("9 Dec: no row has a borough")).toBeVisible();
  await expect(card(page).getByRole("button", { name: "Approve", exact: true })).toBeVisible();
  await context.close();
});

test("no IntersectionObserver: the chart shows in full, no errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.addInitScript(() => {
    delete (window as { IntersectionObserver?: unknown }).IntersectionObserver;
  });
  await page.goto(`${BASE}/`);
  await chart(page).scrollIntoViewIfNeeded();
  await expect(chart(page).locator("svg[data-anomaly]")).toBeVisible();
  await expect(chart(page).locator("[data-armed]")).toHaveCount(0);
  // The card still hydrates (client:onscreen falls back to hydrating at once).
  await card(page).getByRole("button", { name: "Snooze", exact: true }).click();
  await expect(card(page).locator('[aria-live="polite"]')).toContainText("24 hours");
  expect(errors).toEqual([]);
});

test("chart and card cause no layout shift", async ({ page }) => {
  await page.addInitScript(() => {
    (window as { cls?: number }).cls = 0;
    new PerformanceObserver((list) => {
      for (const e of list.getEntries() as (PerformanceEntry & { value: number; hadRecentInput: boolean })[])
        if (!e.hadRecentInput) (window as { cls?: number }).cls! += e.value;
    }).observe({ type: "layout-shift", buffered: true });
  });
  await hydratedCard(page);
  await chart(page).scrollIntoViewIfNeeded();
  await page.waitForTimeout(2500);
  expect(await page.evaluate(() => (window as { cls?: number }).cls)).toBe(0);
});
