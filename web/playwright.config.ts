import { defineConfig } from "@playwright/test";

/** The tests share one NEXUS with simulated agents (e2e/stage.py), so they run in order. */
export default defineConfig({
  testDir: "e2e",
  globalSetup: "./e2e/setup.ts",
  outputDir: "node_modules/.cache/e2e",
  workers: 1,
  timeout: 30_000,
  expect: { timeout: 10_000 },
  reporter: "list",
  use: { locale: "ru-RU", viewport: { width: 1440, height: 900 }, screenshot: "only-on-failure" },
});
