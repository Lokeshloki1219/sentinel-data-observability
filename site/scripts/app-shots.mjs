// Takes the website's pictures of the web app, on sample data, light and dark, into src/assets/app/.
// Needs a Python with Sentinel's web extra and a built app (npm run build in web/). From site/:
//   SENTINEL_PYTHON=../.venv/Scripts/python.exe node scripts/app-shots.mjs
import { chromium } from "@playwright/test";
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import sharp from "sharp";

const home = mkdtempSync(join(tmpdir(), "sentinel-shots-"));
const log = join(home, "server.out");
const server = spawn(process.env.SENTINEL_PYTHON ?? "python", ["scripts/app_sample.py", home], { stdio: ["ignore", "ignore", "inherit"] });
let link;
for (let i = 0; i < 90 && !link; i++) {
  await new Promise((r) => setTimeout(r, 1000));
  if (server.exitCode !== null) throw new Error("the sample app stopped");
  link = existsSync(log) && readFileSync(log, "utf8").match(/Open (http\S+\?key=\S+)/)?.[1];
}
if (!link) throw new Error("the sample app did not start within 90 s");
const origin = new URL(link).origin;
const browser = await chromium.launch();

async function save(target, name, options = {}) {
  const page = target.page?.() ?? target;
  await page.mouse.move(0, 0); // nothing hovered or focused in a picture
  await page.evaluate(() => document.activeElement?.blur?.());
  const png = await target.screenshot({ animations: "disabled", ...options });
  await sharp(png).webp({ quality: 88 }).toFile(`src/assets/app/${name}.webp`);
  console.log(name);
}
// A window as tall as its content, up to `max`, so a picture never ends in an empty half.
async function shoot(page, path, name, max) {
  await page.goto(origin + path);
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(400);
  await page.evaluate(() => document.activeElement?.blur?.());
  const height = max ? Math.min(max, await page.evaluate(() => {
    const main = document.querySelector("main");
    return Math.ceil(Math.max(...[...main.querySelectorAll("*")].map((e) => e.getBoundingClientRect().bottom)) + 32);
  })) : undefined;
  await save(page, name, height ? { clip: { x: 0, y: 0, width: page.viewportSize().width, height } } : {});
}

try {
  let incident;
  const screens = {};
  const preview = async (page) => {
    await page.goto(origin + incident);
    const decision = page.getByRole("region", { name: "Decision" });
    await decision.getByRole("button", { name: /^Preview/ }).click();
    const asked = await decision.getByText(/^Type \S+ to confirm/).first().innerText();
    await decision.getByRole("textbox").fill(asked.split(/\s+/)[1]);
  };
  for (const colorScheme of ["light", "dark"]) {
    const context = await browser.newContext({ colorScheme, viewport: { width: 1440, height: 960 }, deviceScaleFactor: 2 });
    const page = await context.newPage();
    await page.goto(link);
    await page.waitForURL(/\/incidents\//);
    incident = new URL(page.url()).pathname;
    screens[colorScheme] = page;
    await shoot(page, incident, `incident-${colorScheme}`);
    await page.setViewportSize({ width: 1440, height: 1200 });
    await shoot(page, "/health?dataset=orders", `data-${colorScheme}`, 900);
    await shoot(page, "/flow?dataset=orders", `pipeline-${colorScheme}`, 900);
    // The decision, once its fix is previewed.
    for (const [width, name] of [[1120, "decision"], [390, "decision-phone"]]) {
      await page.setViewportSize({ width, height: 1100 });
      await preview(page);
      await save(page.getByRole("region", { name: "Decision" }), `${name}-${colorScheme}`);
    }
    await page.setViewportSize({ width: 390, height: 780 });
    await shoot(page, incident, `incident-phone-${colorScheme}`);
    await shoot(page, "/health?dataset=orders", `data-phone-${colorScheme}`);
    await shoot(page, "/flow?dataset=orders", `pipeline-phone-${colorScheme}`);
  }
  // One approval, by the buttons, so the audit log has a whole story.
  const page = screens.light;
  await page.setViewportSize({ width: 1440, height: 1200 });
  await preview(page);
  await page.getByRole("region", { name: "Decision" }).getByRole("button", { name: /^Quarantine|^Approve/ }).click();
  await page.getByText(/set aside|quarantined/i).first().waitFor();
  for (const [colorScheme, p] of Object.entries(screens)) {
    await p.setViewportSize({ width: 1440, height: 1200 });
    await shoot(p, "/audit?dataset=orders", `audit-${colorScheme}`, 760);
    await p.setViewportSize({ width: 390, height: 780 });
    await shoot(p, "/audit?dataset=orders", `audit-phone-${colorScheme}`);
  }
} finally {
  await browser.close();
  // On Windows a virtual environment's python starts the real one as its child: stop both.
  if (process.platform === "win32") spawnSync("taskkill", ["/pid", String(server.pid), "/T", "/F"]);
  else server.kill();
  rmSync(home, { recursive: true, force: true, maxRetries: 20, retryDelay: 200 });
}
