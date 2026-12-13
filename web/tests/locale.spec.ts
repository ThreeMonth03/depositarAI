import { expect, test } from "@playwright/test";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { privateAccess } from "./access-fixture";

test("the English and Traditional Chinese catalogs have the same keys", () => {
  expect(Object.keys(en).sort()).toEqual(Object.keys(zhTW).sort());
  expect(Object.keys(en.counties).sort()).toEqual(
    Object.keys(zhTW.counties).sort(),
  );
});

test.describe("an English browser", () => {
  test.use({ locale: "en-US", colorScheme: "light" });

  test("uses Traditional Chinese without the test hook", async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem("depositar.locale", "en");
    });
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: privateAccess }),
    );
    const englishRequests: string[] = [];
    page.on("request", (request) => {
      if (/\/locale-en[.-]/.test(request.url())) {
        englishRequests.push(request.url());
      }
    });

    await page.goto("/");
    await expect(page.getByRole("textbox")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
    await expect(
      page.getByRole("button", { name: "English", exact: true }),
    ).toHaveCount(0);
    expect(englishRequests).toEqual([]);
  });

  test("falls back to Traditional Chinese if the English chunk is unavailable", async ({
    page,
  }) => {
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: privateAccess }),
    );
    await page.route(/\/locale-en[.-]/, (route) => route.abort());
    const failedCatalog = page.waitForEvent("requestfailed", {
      predicate: (request) => /\/locale-en[.-]/.test(request.url()),
    });

    await page.goto("/?lang=en");
    await failedCatalog;
    await expect(page.getByRole("textbox")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  });

  for (const [device, viewport] of Object.entries({
    desktop: { width: 1280, height: 900 },
    mobile: { width: 320, height: 844 },
  })) {
    test(`loads English only with the test hook on ${device}`, async ({
      page,
    }) => {
      const answer = "這段回覆使用伺服器原文。";
      const notice = "系統將於預定時間維護。";
      const turn = Promise.withResolvers<void>();
      await page.setViewportSize(viewport);
      await page.route("**/api/access", (route) =>
        route.fulfill({
          json: {
            ...privateAccess,
            trace_policy: {
              available: true,
              notice_version: "search-trace-v3",
              retention_days: 3,
            },
            site_notice: {
              kind: "scheduled",
              start: "2099-01-15T13:00:00Z",
              end: "2099-01-15T14:00:00Z",
              text: notice,
            },
          },
        }),
      );
      await page.route("**/api/session", (route) =>
        route.fulfill({
          json: {
            token: "locale-fixture",
            version: 0,
            expires_in: 1800,
            max_turns: 20,
            revision: "fixture",
          },
        }),
      );
      await page.route("**/api/turn", async (route) => {
        await turn.promise;
        await route.fulfill({
          json: {
            version: 1,
            context_used: {
              reference_date: "2026-10-14",
              timezone: "Asia/Taipei",
            },
            result: {
              status: "rejected",
              message: answer,
              state: { topic: "", time: null, formats: null },
              reason: "fixture",
              revision: "fixture",
              timing_ms: {},
              search: null,
            },
          },
        });
      });

      await page.goto("/?lang=en");
      await expect(page.locator("html")).toHaveAttribute("lang", "en");
      await expect(
        page.getByRole("button", { name: "繁體中文", exact: true }),
      ).toHaveCount(0);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(viewport.width);
      await expect(
        page.getByText("Scheduled maintenance", { exact: true }),
      ).toBeVisible();

      await expect(page.getByText(notice, { exact: true })).toBeVisible();

      const search = page.getByRole("textbox");
      try {
        await search.fill("Find river water quality observations");
        await search.press("Enter");
        await expect(
          page.getByRole("button", { name: "Stop waiting" }),
        ).toBeVisible();
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBe(viewport.width);
      } finally {
        turn.resolve();
      }
      await expect(page.getByText(answer, { exact: true })).toBeVisible();
      await page.goto("/");
      await expect(page.getByRole("textbox")).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
    });
  }
});
