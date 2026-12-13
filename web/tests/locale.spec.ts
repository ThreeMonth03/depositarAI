import { expect, test } from "@playwright/test";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { privateAccess } from "./access-fixture";
import { expectEnglish, fixture, reply } from "./english-fixture";

function catalogKeys(value: unknown): unknown {
  if (value !== null && typeof value === "object")
    return Object.fromEntries(
      Object.entries(value).map(([key, child]) => [key, catalogKeys(child)]),
    );
  return typeof value;
}

test("the English and Traditional Chinese catalogs have the same keys", () => {
  expect(catalogKeys(en)).toEqual(catalogKeys(zhTW));
});

test.describe("a Chinese browser", () => {
  test.use({ locale: "zh-HK" });

  test("switches by keyboard, carries the draft, and remembers the choice in Help", async ({
    page,
  }) => {
    const notice = "系統將於預定時間維護。";
    await page.route("**/api/access", (route) =>
      route.fulfill({
        json: {
          ...privateAccess,
          site_notice: {
            kind: "scheduled",
            start: "2099-01-15T13:00:00Z",
            end: "2099-01-15T14:00:00Z",
            text: notice,
          },
        },
      }),
    );
    const requestedCatalogs: string[] = [];
    page.on("request", (request) => {
      if (/\/locale-en[.-]/.test(request.url()))
        requestedCatalogs.push(request.url());
    });
    await page.goto("/");
    const html = page.locator("html");
    const search = page.getByRole("textbox");
    const query = "Find river water quality observations";
    await expect(search).toBeEnabled();
    await expect(html).toHaveAttribute("lang", "zh-TW");
    expect(requestedCatalogs).toEqual([]);
    await search.fill(query);
    await page
      .getByRole("button", { name: "English", exact: true })
      .press("Enter");
    const switchBack = page.getByRole("button", {
      name: "Chinese",
      exact: true,
    });
    await expect(switchBack).toBeFocused();
    await expect(html).toHaveAttribute("lang", "en");
    await expect(search).toHaveValue(query);
    const banner = page.getByRole("complementary", {
      name: "Site announcement",
    });
    await expect(banner.getByText("Scheduled maintenance")).toBeVisible();
    await expect(banner.getByText(notice, { exact: true })).toBeVisible();
    expect(requestedCatalogs).toHaveLength(1);
    await page.getByRole("link", { name: "Help", exact: true }).click();
    await expect(page).toHaveTitle("Help | depositar AI");
    await page.reload();
    await expect(html).toHaveAttribute("lang", "en");
    await expect(switchBack).toBeVisible();
    await switchBack.press("Enter");
    await expect(page).toHaveTitle("說明 | depositar AI");
    await page.getByRole("link", { name: "返回搜尋" }).click();
    await expect(html).toHaveAttribute("lang", "zh-TW");
  });
});

test("switching languages updates existing filter actions and result labels", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  await page.goto("/");
  const composer = page.getByRole("textbox");
  await composer.fill("Find river monitoring data");
  await composer.press("Enter");
  await page
    .getByRole("button", { name: "移除條件：CSV", exact: true })
    .click();
  await expect(page.locator(".message-text").last()).toHaveText(
    "移除條件：CSV",
  );
  await expect(composer).toBeEnabled();
  await page
    .getByRole("button", { name: "English", exact: true })
    .press("Enter");
  await expect(page.locator(".message-text").last()).toHaveText(
    "Remove filter: CSV",
  );
  await expectEnglish(page, "an in-progress search after switching languages");
});

test.describe("an English browser", () => {
  test.use({ locale: "en-US" });
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: privateAccess }),
    );
  });

  test("starts in English and honors an explicit preference on reload", async ({
    page,
  }) => {
    await page.goto("/");
    const html = page.locator("html");
    await expect(html).toHaveAttribute("lang", "en");
    await page.getByRole("button", { name: "Chinese", exact: true }).click();
    await page.reload();
    await expect(html).toHaveAttribute("lang", "zh-TW");
    await expect(
      page.getByRole("button", { name: "English", exact: true }),
    ).toBeVisible();
  });

  test("the toggle works with blocked storage", async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(window, "localStorage", {
        get() {
          throw new DOMException("Storage unavailable", "SecurityError");
        },
      });
    });
    await page.goto("/");
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await page.getByRole("button", { name: "Chinese", exact: true }).click();
    await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  });

  test("falls back to Traditional Chinese if the English chunk is unavailable", async ({
    page,
  }) => {
    await page.route(/\/locale-en[.-]/, (route) => route.abort());
    await page.goto("/");
    await expect(page.getByRole("textbox")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  });

  test("keeps a server answer in its source wording", async ({ page }) => {
    const message = "這段回覆使用伺服器原文。";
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
    await page.route("**/api/turn", (route) =>
      route.fulfill({
        json: {
          version: 1,
          context_used: {
            reference_date: "2026-10-14",
            timezone: "Asia/Taipei",
          },
          result: {
            status: "rejected",
            message,
            state: { topic: "", time: null, formats: null },
            revision: "fixture",
            timing_ms: {},
            search: null,
          },
        },
      }),
    );
    await page.goto("/");
    const query = page.getByRole("textbox");
    await query.fill("Find river water quality observations");
    await query.press("Enter");
    await expect(page.getByText(message, { exact: true })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
  });
});
