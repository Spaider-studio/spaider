import { defineConfig } from "@playwright/test";

/**
 * Takes the pictures of the documentation. Not a test, and not part of the browser suite:
 *
 *   backend/.venv/bin/python backend/tests/rig/small.py --static -- --config pictures/playwright.config.ts
 *
 * The size is fixed, so that a new set of pictures looks like the one before.
 */
export default defineConfig({
  testDir: ".",
  testMatch: "*.pictures.ts",
  outputDir: "../test-results/pictures",
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 30_000 },
  reporter: [["list"]],
  use: {
    baseURL: process.env.RIG_STUDIO ?? "http://localhost:13000",
    viewport: { width: 1280, height: 800 },
    deviceScaleFactor: 1.25,
    colorScheme: "light",
    locale: "en-US",
    timezoneId: "UTC",
    reducedMotion: "reduce",
  },
});
