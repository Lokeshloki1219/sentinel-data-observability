import { test, expect, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { BASE } from "./helpers";

const card = (page: Page) => page.locator("[data-incident-card]");
const chart = (page: Page) => page.locator("[data-ida-chart]");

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

test("chart marks each alert Sentinel raised, by shape and label", async ({ page }) => {
  await page.goto(`${BASE}/`);
  const marks = chart(page).locator("svg.mark");
  await expect(marks).toHaveCount(3);
  await expect(marks.first()).toHaveAccessibleName("Thu 2 Sep: 15,205 requests against 9,166 expected. Critical.");
  for (const mark of await marks.all()) await expect(mark.locator("path")).toHaveCount(1);
  await expect(chart(page).getByText("Real data from NYC Open Data")).toBeVisible();
});

test("every alert sits on the alerts row, and the storms are named", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(`${BASE}/`);
  const events = chart(page).locator(".events svg[role=img]");
  await expect(events).toHaveCount(5);
  await expect(events.nth(1)).toHaveAccessibleName("Mon 30 Aug: High alert on a contract rule.");
  await expect(chart(page).locator(".storm")).toHaveText(["Henri", "Ida"]);
  await expect(page.locator(".alerts ol > li")).toHaveCount(5);
});

test("chart has a table view", async ({ page }) => {
  await page.goto(`${BASE}/`);
  const table = chart(page).locator("table");
  await expect(table).toBeHidden();
  await chart(page).locator("summary", { hasText: "Show as table" }).focus();
  await page.keyboard.press("Enter");
  await expect(table).toBeVisible();
  await expect(table.locator("tbody tr")).toHaveCount(46);
  await expect(table.locator("tbody tr").last()).toContainText("Wed 8 Sep");
  await expect(table.getByRole("row", { name: /Fri 3 Sep/ })).toContainText("High: joined the 2 Sep alert");
});

test("chart does not move: the loop is the page's one animation", async ({ page }) => {
  await page.goto(`${BASE}/`);
  await chart(page).scrollIntoViewIfNeeded();
  await page.waitForTimeout(500);
  expect(await chart(page).evaluate((el) => el.getAnimations({ subtree: true }).length)).toBe(0);
});

test("chart data: marks are exactly the days outside their range, but for the one held back", () => {
  type Day = { date: string; requests: number; low?: number; high?: number; alert?: string };
  const { days } = JSON.parse(readFileSync("src/data/ida-2021.json", "utf8")) as { days: Day[] };
  const outside = days.filter((d) => d.low !== undefined && (d.requests < d.low || d.requests > d.high!));
  expect(days.filter((d) => d.alert).every((d) => outside.includes(d))).toBe(true);
  // A medium change must last two runs: 6 Sep was outside but held back (the chart's note says so).
  expect(outside.filter((d) => !d.alert).map((d) => d.date)).toEqual(["2021-09-06"]);
});

test("no JavaScript: chart, label and card still show", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();
  await page.goto(`${BASE}/`);
  await expect(chart(page).locator("svg.mark")).toHaveCount(3);
  await expect(chart(page).getByText("15,205 requests")).toBeVisible();
  await expect(card(page).getByRole("button", { name: "Approve", exact: true })).toBeVisible();
  await context.close();
});

test("no IntersectionObserver: the card still hydrates, no errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.addInitScript(() => {
    delete (window as { IntersectionObserver?: unknown }).IntersectionObserver;
  });
  await page.goto(`${BASE}/`);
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
