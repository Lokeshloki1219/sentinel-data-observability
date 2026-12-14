import { test, expect, type Page } from "@playwright/test";
import { BASE } from "./helpers";

const loop = (page: Page) => page.locator("section[data-loop]");
const steps = (page: Page) => page.locator("ol.sn-loop > li");
const pauseButton = (page: Page) => loop(page).getByRole("button", { name: "Pause" });
const replayButton = (page: Page) => loop(page).getByRole("button", { name: "Replay" });

// playState of every animation inside the loop section.
const playStates = (page: Page) =>
  page.evaluate(() =>
    document.querySelector<HTMLElement>("section[data-loop]")!.getAnimations({ subtree: true }).map((a) => a.playState),
  );

async function scrollToStage(page: Page) {
  await page.locator("[data-stage]").scrollIntoViewIfNeeded();
}

// After page.clock.install() fake time still follows real time; freeze it so only runFor moves the story.
async function freezeClock(page: Page) {
  await page.clock.pauseAt((await page.evaluate(() => Date.now())) + 1000);
}

async function expectAllPaused(page: Page) {
  const states = await playStates(page);
  expect(states.length).toBeGreaterThan(0);
  expect(states.every((s) => s === "paused")).toBe(true);
}

test("reduced motion: still steps, nothing animates", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(`${BASE}/`);
  await scrollToStage(page);
  await expect(steps(page)).toHaveCount(5);
  for (const li of await steps(page).all()) await expect(li).toBeVisible();
  await page.waitForTimeout(500);
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
  await expect(loop(page).getByRole("button")).toHaveCount(0);
});

test("pause stops every animation", async ({ page }) => {
  await page.clock.install();
  await page.goto(`${BASE}/`);
  await freezeClock(page);
  await scrollToStage(page);
  await expect(steps(page).first()).toHaveAttribute("aria-current", "step");
  // Start sequential focus at the loop's heading, then Tab to the control.
  await page.locator("#loop-heading").click();
  for (let i = 0; i < 10 && !(await pauseButton(page).evaluate((b) => b === document.activeElement)); i++)
    await page.keyboard.press("Tab");
  await expect(pauseButton(page)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(pauseButton(page)).toHaveAttribute("aria-pressed", "true");
  await expectAllPaused(page);
  // Timers stop too: time passes, the story does not move on, nothing new starts.
  await page.clock.runFor(5000);
  await expect(steps(page).first()).toHaveAttribute("aria-current", "step");
  await expectAllPaused(page);
  // Play continues where it left off.
  await page.keyboard.press("Enter");
  await expect(pauseButton(page)).toHaveAttribute("aria-pressed", "false");
  expect((await playStates(page)).some((s) => s === "running")).toBe(true);
  await page.clock.runFor(2500);
  await expect(steps(page).nth(1)).toHaveAttribute("aria-current", "step");
});

test("plays only on screen", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  await page.goto(`${BASE}/`);
  await expect(pauseButton(page)).toBeVisible();
  await page.waitForTimeout(500);
  expect((await playStates(page)).filter((s) => s === "running")).toEqual([]);
  await expect(loop(page).locator("[aria-current]")).toHaveCount(0);
  await scrollToStage(page);
  await expect(steps(page).first()).toHaveAttribute("aria-current", "step");
  expect((await playStates(page)).some((s) => s === "running")).toBe(true);
});

test("hidden tab pauses", async ({ page }) => {
  await page.goto(`${BASE}/`);
  await scrollToStage(page);
  await expect(steps(page).first()).toHaveAttribute("aria-current", "step");
  const setVisibility = (state: string) =>
    page.evaluate((value) => {
      Object.defineProperty(document, "visibilityState", { value, configurable: true });
      document.dispatchEvent(new Event("visibilitychange"));
    }, state);
  await setVisibility("hidden");
  await expectAllPaused(page);
  await setVisibility("visible");
  expect((await playStates(page)).some((s) => s === "running")).toBe(true);
});

test("no IntersectionObserver: static list stays", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(e.message));
  await page.addInitScript(() => {
    delete (window as { IntersectionObserver?: unknown }).IntersectionObserver;
  });
  await page.goto(`${BASE}/`);
  await scrollToStage(page);
  await expect(steps(page)).toHaveCount(5);
  for (const li of await steps(page).all()) await expect(li).toBeVisible();
  await expect(page.locator("[data-stage]")).toBeVisible();
  await expect(loop(page).getByRole("button")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("no JavaScript: the steps and a still final frame", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();
  await page.goto(`${BASE}/`);
  await expect(steps(page)).toHaveCount(5);
  for (const li of await steps(page).all()) await expect(li).toBeVisible();
  await expect(loop(page).getByText("Sample data")).toBeVisible();
  await expect(page.locator("[data-stage]")).toBeVisible();
  await expect(loop(page).getByRole("button")).toHaveCount(0);
  await context.close();
});

test("ends on the last frame with replay, about 12 s in", async ({ page }) => {
  await page.addInitScript(() => {
    (window as { cls?: number }).cls = 0;
    new PerformanceObserver((list) => {
      for (const e of list.getEntries() as (PerformanceEntry & { value: number; hadRecentInput: boolean })[])
        if (!e.hadRecentInput) (window as { cls?: number }).cls! += e.value;
    }).observe({ type: "layout-shift", buffered: true });
  });
  await page.clock.install();
  await page.goto(`${BASE}/`);
  await freezeClock(page);
  await scrollToStage(page);
  await expect(steps(page).first()).toHaveAttribute("aria-current", "step");
  const box = await loop(page).boundingBox();
  await page.clock.runFor(13_000);
  await expect(replayButton(page)).toBeVisible();
  await expect(pauseButton(page)).toBeHidden();
  await expect(steps(page).nth(4)).toHaveAttribute("aria-current", "step");
  await expect(loop(page).locator("[aria-current]")).toHaveCount(1);
  expect(await loop(page).boundingBox()).toEqual(box);
  expect(await page.evaluate(() => (window as { cls?: number }).cls)).toBe(0);
  await replayButton(page).click();
  await expect(steps(page).first()).toHaveAttribute("aria-current", "step");
  await expect(pauseButton(page)).toBeVisible();
  await expect(pauseButton(page)).toBeFocused();
});

test("pause holds across a resize past the phone breakpoint", async ({ page }) => {
  await page.clock.install();
  await page.goto(`${BASE}/`);
  await freezeClock(page);
  await scrollToStage(page);
  await expect(steps(page).first()).toHaveAttribute("aria-current", "step");
  await pauseButton(page).click();
  await expectAllPaused(page);
  // The rows switch from the vertical to the horizontal keyframes at 30rem: new animations, still paused.
  await page.setViewportSize({ width: 375, height: 720 });
  await expectAllPaused(page);
  await page.setViewportSize({ width: 1280, height: 720 });
  await expectAllPaused(page);
  await pauseButton(page).click();
  expect((await playStates(page)).some((s) => s === "running")).toBe(true);
});

test("starts on a stage taller than twice the viewport", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 256 });
  await page.goto(`${BASE}/`);
  await scrollToStage(page);
  await expect(steps(page).first()).toHaveAttribute("aria-current", "step");
  expect((await playStates(page)).some((s) => s === "running")).toBe(true);
});

test("paused is visible without colour: the glyph changes", async ({ page }) => {
  await page.goto(`${BASE}/`);
  await scrollToStage(page);
  const glyph = () => pauseButton(page).locator("svg:visible").getAttribute("data-glyph");
  expect(await glyph()).toBe("pause");
  await pauseButton(page).click();
  expect(await glyph()).toBe("play");
});
