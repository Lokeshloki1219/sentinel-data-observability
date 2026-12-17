// A fixed zone, so the time tests pass on any machine. Set before Vitest starts its workers.
process.env.TZ = "Asia/Kolkata";

import { defineConfig, mergeConfig } from "vitest/config";
import vite from "./vite.config.ts";

export default mergeConfig(vite, defineConfig({
  test: { environment: "jsdom", setupFiles: ["src/test/setup.ts"], include: ["src/**/*.test.{ts,tsx}"] },
}));
