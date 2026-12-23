import { defineConfig } from "@playwright/test";

// scripts/ci/web/web-spec.sh sets this to test a build and its fixture without
// containers. Otherwise, the specs test the built images behind nginx.
const startsServer = process.env.WEB_SPEC === "1";
// This test holds the fixture's only search slot to exercise the busy path.
const searchSlotSpec = "**/degraded-search.spec.ts";
const nginxSpec = "**/gateway.spec.ts";

export default defineConfig({
  testDir: "./tests",
  timeout: 30_000,
  forbidOnly: true,
  workers: startsServer ? 4 : 1,
  projects: startsServer
    ? [
        { name: "search-slot", testMatch: searchSlotSpec },
        {
          name: "browser",
          testIgnore: [searchSlotSpec, nginxSpec],
          dependencies: ["search-slot"],
        },
      ]
    : [
        { name: "nginx", testMatch: nginxSpec },
        {
          name: "complete-search",
          testMatch: "**/search.spec.ts",
          grep: /real website and private API HTTP/,
        },
      ],
  // The server chooses a free port. Playwright puts the address that it prints
  // into WEB_SPEC_ORIGIN before a test starts.
  webServer: startsServer
    ? {
        command: "python3 -B -m tests.support.web_spec_server",
        cwd: "..",
        wait: { stdout: /Listening on (?<web_spec_origin>\S+)/ },
      }
    : undefined,
  use: {
    baseURL: process.env.WEB_SPEC_ORIGIN ?? "http://127.0.0.1:8080",
    // Local runs have no network, so nothing outside may answer on GitHub.
    launchOptions: startsServer
      ? {
          args: [
            "--no-proxy-server",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
          ],
        }
      : undefined,
    browserName: "chromium",
    locale: "zh-TW",
    screenshot: "only-on-failure",
    trace: "off",
  },
  reporter: [["list"], ["./playwright-proof.ts"]],
});
