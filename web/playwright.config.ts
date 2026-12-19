import { defineConfig } from "@playwright/test";

const requestedWorkers = Number(process.env.CI_WEB_BROWSER_WORKERS);
const workers =
  requestedWorkers === 2 || requestedWorkers === 4 ? requestedWorkers : 1;
// This test holds the fixture's only search slot to exercise the busy path.
const searchSlotSpec = "**/degraded-search.spec.ts";

export default defineConfig({
  testDir: "./tests",
  timeout: 30_000,
  workers,
  projects:
    workers > 1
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
  reporter: [
    ["list"],
    ["json", { outputFile: "test-results/results.json" }],
    ["./playwright-proof.ts"],
  ],
});
