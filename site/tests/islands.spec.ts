import { test, expect, type Page } from "@playwright/test";
import { BASE } from "./helpers";

const card = (page: Page) => page.locator("[data-incident-card]");
const consoleBox = (page: Page) => page.locator("[data-console]");
const HOW = `${BASE}/how-it-works/`;

// client:onscreen: the card's island hydrates once it is on screen.
async function hydratedCard(page: Page) {
  await page.goto(HOW);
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
    ["Not a problem", "for 30 days"],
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

test("console is labelled sample data", async ({ page }) => {
  await page.goto(HOW);
  await expect(consoleBox(page).getByText("Sample data")).toBeVisible();
});

test("no JavaScript: the console still shows", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();
  await page.goto(HOW);
  await expect(consoleBox(page).locator(".sn-rail li")).toHaveCount(5);
  await expect(consoleBox(page).locator('[aria-current="step"]')).toContainText("You decide");
  await expect(card(page).getByRole("button", { name: "Approve", exact: true })).toBeVisible();
  await context.close();
});

test("console: your choice completes the loop, the pipeline and the audit log", async ({ page }) => {
  await hydratedCard(page);
  const step5 = consoleBox(page).locator(".sn-rail li").last();
  const stages = consoleBox(page).locator(".sn-pipe li");
  const audit = consoleBox(page).locator(".sn-audit li").last();
  await expect(audit).toContainText("Waiting for your decision");
  for (const [name, done, cleaned, enriched, log] of [
    ["Approve", "3 clean runs", "Set aside", "Set aside", "approved quarantine_batch"],
    ["Snooze", "24 hours", "Critical", "Built from it", "snoozed"],
    ["Not a problem", "30-day rule", "Accepted", "OK", "not a problem"],
  ]) {
    const button = card(page).getByRole("button", { name, exact: true });
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await expect(step5).toContainText(done);
    await expect(stages.nth(1)).toContainText(cleaned);
    await expect(stages.nth(2)).toContainText(enriched);
    await expect(audit).toContainText(log);
  }
  await expect(consoleBox(page).locator('[aria-current="step"]')).toHaveCount(0);
});

test("console: nothing moves before you choose", async ({ page }) => {
  await hydratedCard(page);
  await page.waitForTimeout(500);
  expect(await consoleBox(page).evaluate((el) => el.getAnimations({ subtree: true }).length)).toBe(0);
});

test("no IntersectionObserver: the card still hydrates, no errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.addInitScript(() => {
    delete (window as { IntersectionObserver?: unknown }).IntersectionObserver;
  });
  await page.goto(HOW);
  // The card still hydrates (client:onscreen falls back to hydrating at once).
  await card(page).getByRole("button", { name: "Snooze", exact: true }).click();
  await expect(card(page).locator('[aria-live="polite"]')).toContainText("24 hours");
  expect(errors).toEqual([]);
});

test("the console causes no layout shift", async ({ page }) => {
  await page.addInitScript(() => {
    (window as { cls?: number }).cls = 0;
    new PerformanceObserver((list) => {
      for (const e of list.getEntries() as (PerformanceEntry & { value: number; hadRecentInput: boolean })[])
        if (!e.hadRecentInput) (window as { cls?: number }).cls! += e.value;
    }).observe({ type: "layout-shift", buffered: true });
  });
  await hydratedCard(page);
  await page.waitForTimeout(1500);
  expect(await page.evaluate(() => (window as { cls?: number }).cls)).toBe(0);
});
