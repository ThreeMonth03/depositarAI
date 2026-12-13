import { defineConfig } from "@playwright/test";

const parallel = process.env.CI_WEB_BROWSER_WORKERS === "2";
// This test holds the fixture's only search slot to exercise the busy path.
const searchSlotSpec = "**/degraded-search.spec.ts";

export default defineConfig({
  testDir: "./tests",
  timeout: 30_000,
  workers: parallel ? 2 : 1,
  projects: parallel
    ? [
        { name: "search-slot", testMatch: searchSlotSpec },
        {
          name: "browser",
          testIgnore: searchSlotSpec,
          dependencies: ["search-slot"],
        },
      ]
    : undefined,
  use: {
    baseURL: "http://127.0.0.1:8080",
    browserName: "chromium",
    locale: "zh-TW",
    screenshot: "only-on-failure",
    trace: "off",
  },
  reporter: [["list"], ["json", { outputFile: "test-results/results.json" }]],
});
