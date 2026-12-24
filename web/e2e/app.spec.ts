import AxeBuilder from "@axe-core/playwright";
import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { HOME, PYTHON } from "./home";

const TAGS = ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"];

/** The private link `sentinel web` printed; seed.py copied the server's output to this file. */
function privateLink(): string {
  const out = readFileSync(join(HOME, "data", "server.out"), "utf8");
  const link = out.match(/Open (http\S+\?key=\S+)/)?.[1];
  if (!link) throw new Error(`no private link in the server output:\n${out}`);
  return link;
}

const found = join(HOME, "data", "incident.txt"); // the seeded incident's path, kept for the tests after a restarted worker

function incidentPath(): string {
  return readFileSync(found, "utf8");
}

// every test but the account one starts a fresh browser, signed in by the private link
test.beforeEach(async ({ page }, info) => {
  if (!info.title.startsWith("sign-out")) await page.goto(privateLink());
});

const DATA_PAGES = ["/health", "/flow", "/health?dataset=transactions", "/flow?dataset=transactions&step=raw_transactions"];

test("link signs in, approve a fix end to end", async ({ page }) => {
  await page.goto(privateLink());
  await expect(page).toHaveURL(/^[^?]*$/); // no key= left in the address
  expect(page.url()).not.toContain("key=");
  await page.getByRole("link", { name: /Critical|High|Medium|Low/ }).first().click();
  await expect(page).toHaveURL(/\/incidents\//);
  writeFileSync(found, new URL(page.url()).pathname);

  await page.getByRole("button", { name: /^Preview/ }).click();
  const typed = page.getByLabel(/^Type .* to confirm$/);
  if (await typed.count()) {
    const phrase = (await page.locator("label[for=decide-typed]").innerText()).replace(/^Type (.*) to confirm$/, "$1");
    await typed.fill(phrase);
  }
  await page.locator(".decide-go .button-primary").click();

  const result = page.locator(".decide-result p");
  await expect(result).toBeVisible();
  await expect(result).toBeFocused();
  await expect(page.getByRole("list", { name: "Timeline" })).toContainText("e2e");
  await page.goto("/?view=confirming"); // approved: now waiting for clean runs
  await expect(page.locator(`.rows a[href^="${incidentPath()}"]`)).toBeVisible();
});

for (const colorScheme of ["light", "dark"] as const) {
  test(`every page passes axe, ${colorScheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme }); // the theme is picked when a page loads
    for (const path of ["/", incidentPath(), ...DATA_PAGES, "/audit", "/settings/ai"]) {
      await page.goto(path);
      await expect(page.locator("html")).toHaveAttribute("data-theme", colorScheme);
      await expect(page.locator("main")).toBeVisible();
      await expect(page.locator('[data-state="loading"]')).toHaveCount(0);
      const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
      expect(violations.map((v) => `${path}: ${v.id} (${v.nodes.length}) ${v.nodes[0]?.target}`), path).toEqual([]);
    }
  });
}

test("from an incident to its data and its place on the pipeline, and back", async ({ page }) => {
  await page.goto(incidentPath());
  await page.getByRole("link", { name: "See it on the pipeline" }).click();
  const map = page.getByRole("group", { name: "Pipeline map" });
  const step = map.getByRole("button", { name: /^raw_transactions/ });
  await expect(step).toHaveAttribute("aria-pressed", "true");
  await expect(step).toContainText("Started here");
  await expect(map.locator(".edge-hot")).not.toHaveCount(0); // the demo records what feeds what
  await page.getByRole("link", { name: "Check this step's data" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Data in transactions" })).toBeVisible();
  await page.getByRole("region", { name: /Row count, outside/ }).getByRole("link", { name: "Open incident" }).click();
  // the first test's re-run broke the same way, so the newest run may have an incident of its own
  await expect(page).toHaveURL(/\/incidents\/[^/]+\?dataset=transactions$/);
  await expect(page.getByRole("link", { name: "See it on the pipeline" })).toBeVisible();
  // a fix can be made on another step of the run
  const decision = page.getByRole("region", { name: "Decision" });
  await decision.locator("summary").click();
  await decision.getByLabel("Fix another step of this run").selectOption("cleaned_typed");
  await expect(decision.getByRole("button", { name: /^Preview/ })).toBeVisible();
  await expect(decision).toContainText(/(Rerun|Quarantine) cleaned_typed/);
});

test("400% zoom reflows", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  for (const path of ["/", incidentPath(), "/audit", "/settings/ai", ...DATA_PAGES]) {
    await page.goto(path);
    await expect(page.locator("main")).toBeVisible();
    await expect(page.locator('[data-state="loading"]')).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth), path).toBeLessThanOrEqual(320);
  }
});

test("narrow screens get a slim top bar with a Menu button", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto("/");
  const bar = page.locator("header.bar");
  await expect(bar).toBeVisible();
  expect((await bar.boundingBox())!.height).toBeLessThan(90);
  const menu = page.getByRole("button", { name: "Menu" });
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden();
  await menu.click();
  await expect(menu).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("link", { name: "Audit" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
  expect(violations.map((v) => v.id)).toEqual([]);
});

test("wide screens keep the nav in the bar and the scrolling panes reachable by keyboard", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 400 });
  await page.goto(incidentPath());
  await expect(page.locator(".incident[data-state=ready]")).toBeVisible();
  await expect(page.getByRole("button", { name: "Menu" })).toBeHidden();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  for (const name of ["Incidents", "Incident"]) {
    const pane = page.getByRole("region", { name, exact: true });
    await expect(pane).toHaveAttribute("tabindex", "0");
    if (name === "Incident") expect(await pane.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true); // it really scrolls here
  }
  const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
  expect(violations.map((v) => v.id)).toEqual([]);
});

test("sign-out in one tab sends the other to sign-in and back", async ({ page }) => {
  const path = incidentPath();
  // a first account turns the app from the private link to sign-in; the link sessions end with it
  const password = randomBytes(18).toString("base64url");
  execFileSync(PYTHON, ["-c", "import sys; from sentinel.cli import main; sys.exit(main(['web', 'add-user', 'e2e-user', '--password-stdin']))"], {
    input: password, env: { ...process.env, SENTINEL_HOME: HOME }, cwd: resolve(import.meta.dirname, "../.."),
  });
  async function signIn(p: Page) {
    await p.getByLabel("Name").fill("e2e-user");
    await p.getByLabel("Password").fill(password);
    await p.getByRole("button", { name: "Sign in" }).click();
  }

  await page.goto(path);
  await expect(page).toHaveURL(/\/sign-in\?next=/);
  await signIn(page);
  await expect(page).toHaveURL(path);
  const other = await page.context().newPage();
  await other.goto(path);
  await expect(other.locator("h1")).toBeVisible();

  await page.getByRole("button", { name: /^Account/ }).click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/sign-in/);
  await expect(other).toHaveURL(/\/sign-in\?next=%2Fincidents%2F/, { timeout: 11_000 });
  await signIn(other);
  await expect(other).toHaveURL(path);
});
