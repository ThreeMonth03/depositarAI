import { createRequire } from "node:module";

import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

const smoke = createRequire(import.meta.url)(
  "../../scripts/operations/public-entry-smoke.cjs",
);

/** Do what the command does for one question, on the site of these tests. */
async function visit(page: Page, query: string) {
  const entry = new URL(test.info().project.use.baseURL!);
  const report: Record<string, unknown> = { notices: [] };
  const outside: unknown[] = [];
  page.context().on("requestfailed", (request) => {
    outside.push([request.url(), request.failure()?.errorText]);
  });
  await smoke.search(page, entry, query, report);
  await smoke.useResults(page, entry, report);
  return { report, outside };
}

test("the smoke check uses the results as a visitor does", async ({ page }) => {
  const { report, outside } = await visit(page, "颱風路徑");
  expect(report).toEqual({
    notices: [],
    card_count: 5,
    default_visible_count: 2,
    interaction_request_id: expect.stringMatching(/^[a-f0-9]{32}$/),
    summary_source_opened: true,
  });
  const link = page.locator(".result-card .card-title a").first();
  // The check itself stopped this request. Nothing asked for the address.
  expect(outside).toEqual([
    [await link.getAttribute("href"), "net::ERR_FAILED"],
  ]);
  expect(page.context().pages()).toEqual([page]);
});

test("the smoke check types after the browser check", async ({ page }) => {
  let passed = false;
  await page.route("**/api/access", async (route) => {
    if (passed) return route.fallback();
    // The page can be used while it waits for this answer.
    await new Promise((resolve) => setTimeout(resolve, 500));
    return route.fulfill({
      status: 403,
      json: {
        error: { code: "challenge_required", verification_path: "/verify" },
      },
    });
  });
  await page.route("**/verify*", (route) => {
    passed = true;
    return route.fulfill({ status: 302, headers: { location: "/" } });
  });
  const { report } = await visit(page, "颱風路徑");
  expect(report).toMatchObject({ card_count: 5 });
});

test("the smoke check waits while the summary is written", async ({ page }) => {
  await page.route("**/api/overview", async (route) => {
    await page.waitForResponse("**/api/interactions");
    // The check has used a result, and now looks for the summary.
    await new Promise((resolve) => setTimeout(resolve, 1_000));
    await route.fallback();
  });
  const { report } = await visit(page, "颱風路徑");
  expect(report).toMatchObject({ summary_source_opened: true });
});

test("the smoke check needs no summary", async ({ page }) => {
  const { report } = await visit(page, "找河川水質");
  expect(report).toMatchObject({ summary_source_opened: false });
});

test("the smoke check reports a question without results at once", async ({
  page,
}) => {
  await expect(visit(page, "找 2090 年的氣候資料")).rejects.toThrow(
    "no_results",
  );
});
