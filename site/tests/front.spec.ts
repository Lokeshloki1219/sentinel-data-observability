import AxeBuilder from "@axe-core/playwright";
import { test, expect } from "@playwright/test";
import { BASE, PAGES } from "./helpers";

const PIP = 'pip install "sentinel-observability"';
const START = `${BASE}/get-started/`;

test("integration tabs work by keyboard", async ({ page }) => {
  await page.goto(START);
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
  const button = page.locator(".hero button.copy");
  await button.click();
  await expect(button).toHaveText("Copied");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(PIP);
});

test("copy without clipboard selects and tells how", async ({ page }) => {
  await page.addInitScript(() => {
    delete (Navigator.prototype as { clipboard?: unknown }).clipboard;
  });
  await page.goto(`${BASE}/`);
  await page.locator(".hero button.copy").click();
  await expect(page.getByText("Press Ctrl+C to copy")).toBeVisible();
  expect(await page.evaluate(() => getSelection()?.toString())).toBe(PIP);
});

test("no page scrolls sideways at 320px", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  for (const path of PAGES) {
    await page.goto(path);
    await page.locator("summary", { hasText: "Menu" }).click();
    // body clips what sticks out, so look for the elements themselves; code may scroll in its own box.
    const wide = await page.evaluate(() =>
      [...document.querySelectorAll("main *, header *, footer *")]
        .filter((e) => !e.closest("pre, svg, .sn-card-said") && e.getBoundingClientRect().right > 321)
        .map((e) => e.outerHTML.slice(0, 90)));
    expect(wide, path).toEqual([]);
  }
});

test("the contract on Get started is the one in the Python guide", async ({ page }) => {
  await page.goto(START);
  const contract = (await page.locator("#step-contract").textContent())!.trim();
  await page.goto(`${BASE}/docs/guides/plain-python/`);
  await expect(page.locator("main")).toContainText(contract.split("\n").at(1)!);
  const guide = await page.locator("main pre").first().innerText();
  for (const line of contract.split("\n")) expect(guide).toContain(line);
});

test("everything reads without JavaScript", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false, viewport: { width: 390, height: 800 } });
  const page = await context.newPage();
  await page.goto(START);
  for (const command of ['pip install "sentinel-observability[all]"', "observe_run(", "sentinel observe-dbt", "sentinel_airflow.observe(", "sentinel web"])
    await expect(page.locator("main")).toContainText(command);
  for (const panel of await page.locator("[data-panel]").all()) await expect(panel).toBeVisible();
  // The phone menu is a native disclosure.
  await page.locator("summary", { hasText: "Menu" }).click();
  await page.getByRole("navigation", { name: "Site" }).getByRole("link", { name: "What it catches" }).click();
  await expect(page).toHaveURL(`${BASE}/what-it-catches/`);
  await context.close();
});

test("the menu marks the page you are on", async ({ page }) => {
  for (const path of PAGES.slice(1)) {
    await page.goto(path);
    await expect(page.getByRole("navigation", { name: "Site" }).locator('[aria-current="page"]')).toHaveAttribute("href", path);
  }
});

test("no NYC 311 on the site's own pages, and its old address still lands", async ({ page }) => {
  for (const path of PAGES) {
    await page.goto(path);
    expect(await page.locator("body").innerText(), path).not.toMatch(/\b311\b|NYC/);
  }
  await page.goto(`${BASE}/examples/nyc-311-ida/`);
  await expect(page).toHaveURL(`${BASE}/what-it-catches/`);
});

test("app pictures: one shows, in the page's theme and size, with a description", async ({ page }) => {
  for (const [colorScheme, width, name] of [["light", 1280, "incident-light"], ["dark", 1280, "incident-dark"], ["light", 390, "incident-phone-light"]] as const) {
    await page.emulateMedia({ colorScheme });
    await page.setViewportSize({ width, height: 900 });
    await page.goto(`${BASE}/`);
    const shown = page.locator(".stage img").filter({ visible: true });
    await expect(shown).toHaveCount(1);
    await expect(shown).toHaveAttribute("alt", /customer_id/);
    await expect.poll(() => shown.evaluate((i: HTMLImageElement) => i.currentSrc)).toContain(`${name}.`);
  }
});

for (const colorScheme of ["light", "dark"] as const) {
  test(`the site's own pages pass axe (${colorScheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    for (const path of PAGES) {
      await page.goto(path);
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
