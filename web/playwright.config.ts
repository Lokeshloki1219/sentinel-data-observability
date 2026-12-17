import { join } from "node:path";
import { defineConfig } from "@playwright/test";
import { HOME, PORT, PYTHON } from "./e2e/home";


export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  fullyParallel: false,
  workers: 1, // one server, one store, and the tests share its incident
  retries: 0,
  reporter: [["list"]],
  use: { baseURL: `http://127.0.0.1:${PORT}`, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
  webServer: {
    command: `"${PYTHON}" e2e/seed.py "${join(HOME, "data", "e2e.duckdb")}" --serve`,
    env: { SENTINEL_HOME: HOME, SENTINEL_DB_URL: join(HOME, "data", "e2e.duckdb"), PYTHONUNBUFFERED: "1" },
    url: `http://127.0.0.1:${PORT}/`,
    reuseExistingServer: false,
    timeout: 180_000,
  },
});
