import AxeBuilder from "@axe-core/playwright";
import { test, expect } from "@playwright/test";
import { BASE } from "./helpers";

const PIP = 'pip install "sentinel-observability @ git+https://github.com/Lokeshloki1219/sentinel-data-observability"';
const INSTALL_COMMANDS = [
  PIP,
  "git clone https://github.com/Lokeshloki1219/sentinel-data-observability",
  "cd sentinel-data-observability/examples/nyc311_airflow_dbt",
  "docker compose up -d --build",
  "sentinel_airflow.observe(",
];
// Each "what it catches" example: its title and a value from its before/after lines.
const CATCHES = [
  ["A column goes blank", "100%"],
  ["A day arrives half-empty", "19,507"],
  ["A column is renamed", "complaint"],
  ["A job keeps retrying", "retries 6"],
  ["One of your rules breaks", "dest_balance_consistent"],
];

test("integration tabs work by keyboard", async ({ page }) => {
  await page.goto(`${BASE}/`);
  const tabs = page.getByRole("tab");
  await expect(tabs).toHaveCount(3);
  await tabs.first().focus();
  await page.keyboard.press("ArrowRight");
  const second = tabs.nth(1);
  await expect(second).toHaveAttribute("aria-selected", "true");
  await expect(second).toBeFocused();
  await expect(tabs.first()).toHaveAttribute("tabindex", "-1");
  await expect(page.locator(`#${await second.getAttribute("aria-controls")}`)).toBeVisible();
  await expect(page.locator(`#${await tabs.first().getAttribute("aria-controls")}`)).toBeHidden();
  await page.keyboard.press("End");
  await expect(tabs.nth(2)).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("ArrowRight");
  await expect(tabs.first()).toHaveAttribute("aria-selected", "true");
});

test("copy puts the exact command on the clipboard", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto(`${BASE}/`);
  const button = page.locator(".hero .words button.copy");
  await button.click();
  await expect(button).toHaveText("Copied");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(PIP);
});

test("copy without clipboard selects and tells how", async ({ page }) => {
  await page.addInitScript(() => {
    delete (Navigator.prototype as { clipboard?: unknown }).clipboard;
  });
  await page.goto(`${BASE}/`);
  await page.locator(".hero .words button.copy").click();
  await expect(page.getByText("Press Ctrl+C to copy")).toBeVisible();
  expect(await page.evaluate(() => getSelection()?.toString())).toBe(PIP);
});

test("no sideways scroll at 320px", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto(`${BASE}/`);
  for (const tab of await page.getByRole("tab").all()) {
    await tab.click();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  }
});

test("everything reads without JavaScript", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();
  await page.goto(`${BASE}/`);
  const main = page.locator("main");
  for (const command of INSTALL_COMMANDS) await expect(main).toContainText(command);
  for (const panel of await page.locator("[data-panel]").all()) await expect(panel).toBeVisible();
  // The front page shows the first few examples; What it catches shows them all.
  await page.goto(`${BASE}/what-it-catches/`);
  for (const [title, value] of CATCHES) {
    await expect(main).toContainText(title);
    await expect(main).toContainText(value);
  }
  await context.close();
});

for (const colorScheme of ["light", "dark"] as const) {
  test(`front and example pages pass axe (${colorScheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    for (const path of ["/", "/how-it-works/", "/what-it-catches/", "/integrations/", "/examples/nyc-311-ida/"]) {
      await page.goto(`${BASE}${path}`);
      await expect(page.locator("html")).toHaveAttribute("data-theme", colorScheme);
      const { violations } = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(violations.map((v) => `${path} ${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
    }
  });
}

test("front page follows the theme stored by the docs' switch", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => localStorage.setItem("starlight-theme", "dark"));
  await page.goto(`${BASE}/`);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

// Starlight stores "" for "auto".
for (const stored of ["", null]) {
  test(`stored theme ${stored === null ? "missing" : "auto"} follows the system`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await page.addInitScript((value) => {
      if (value === null) localStorage.removeItem("starlight-theme");
      else localStorage.setItem("starlight-theme", value);
    }, stored);
    await page.goto(`${BASE}/`);
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  });
}
