import { expect, test } from "@playwright/test";

import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import startSite from "../src/generated/site";
import englishTexts from "../src/locale-en";
import chineseTexts from "../src/locale-zh-tw";
import { noticeLabels } from "../src/search/notices";
import { privateAccess } from "./access-fixture";
import { searchEnded, submitWithEnter } from "./ask";
import {
  conditions,
  expectEnglish,
  fixture,
  reply,
  results,
  sampleCards,
  switchToChinese,
} from "./english-fixture";

const en = englishTexts(startSite.name.en, startSite.title);
const zhTW = chineseTexts(startSite.name.zh, startSite.title);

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

test("known condition labels follow the page language and literal values stay intact", () => {
  const labels = [
    { kind: "category", value: "region 東部" },
    { kind: "literal", value: "壓縮檔" },
    { kind: "category", value: "spreadsheet_format" },
    { kind: "literal", value: "潮汐資料集" },
  ] as const;
  expect(noticeLabels([...labels], en)).toEqual([
    "Eastern Taiwan",
    "archive files",
    "spreadsheets",
    "潮汐資料集",
  ]);
  expect(noticeLabels([...labels], zhTW)).toEqual([
    "東部",
    "壓縮檔",
    "試算表",
    "潮汐資料集",
  ]);
});

test("a filter name shared with Object still prints as text", () => {
  for (const catalog of [en, zhTW]) {
    expect(
      noticeLabels(
        [
          { kind: "literal", value: "constructor" },
          { kind: "category", value: "toString example" },
        ],
        catalog,
      ),
    ).toEqual(["constructor", "toString example"]);
  }
});

test("the possible-match disclosure uses the singular for one result", () => {
  expect(en.showPossibleMatches(1)).toBe("Show 1 more possible match");
  expect(en.showPossibleMatches(2)).toBe("Show 2 more possible matches");
  expect(zhTW.showPossibleMatches(1)).toBe("查看其他 1 筆可能相關的結果");
  expect(en.showUnconfirmedYears(1)).toBe(
    "Show 1 dataset with no confirmed year",
  );
  expect(zhTW.showUnconfirmedYears(1)).toBe("查看 1 筆年份待確認的資料集");
});

test("a failed switch shows the alert beside the language button", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await page.route(/\/locale-en[.-]/, (route) => route.abort());
  await page.goto("/?lang=zh-TW");
  const banner = page.getByRole("banner");
  const toggle = banner.getByRole("button", { name: "English", exact: true });
  await toggle.press("Enter");
  const alert = banner.getByRole("alert");
  await expect(alert).toHaveText(zhTW.languageLoadFailed);
  await expect(toggle).toBeFocused();
  await expect(alert).toBeInViewport({ ratio: 1 });
  await expect(alert).toHaveCSS("clip-path", "none");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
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
    const english = page.getByRole("button", { name: "English", exact: true });
    await expect(english.locator("span")).toHaveAttribute("lang", "en");
    await english.press("Enter");
    const switchBack = page.getByRole("button", {
      name: switchToChinese,
      exact: true,
    });
    await expect(switchBack).toBeFocused();
    await expect(switchBack).toHaveText("中文");
    await expect(switchBack.locator("span")).toHaveAttribute(
      "lang",
      "zh-Hant-TW",
    );
    await expect(html).toHaveAttribute("lang", "en");
    await expect(search).toHaveValue(query);
    const banner = page.getByRole("complementary", {
      name: "Site announcement",
    });
    await expect(banner.getByText("Scheduled maintenance")).toBeVisible();
    await expect(banner.getByText(notice, { exact: true })).toBeVisible();
    expect(requestedCatalogs).toHaveLength(1);
    await page
      .getByRole("banner")
      .getByRole("link", { name: "Help", exact: true })
      .click();
    await expect(page).toHaveTitle("Help | depositar AI");
    await page.reload();
    await expect(html).toHaveAttribute("lang", "en");
    await expect(switchBack).toBeVisible();
    await switchBack.press("Enter");
    await expect(page).toHaveTitle("使用說明 | depositar AI");
    await page.getByRole("link", { name: "返回搜尋" }).click();
    await expect(html).toHaveAttribute("lang", "zh-TW");
  });
});

test("site links carry the active language after returning to an older history entry", async ({
  page,
}) => {
  await page.goto("/?lang=en");
  await page.getByRole("banner").getByRole("link", { name: "Help" }).click();
  await page.getByRole("button", { name: switchToChinese }).click();
  await expect(page).toHaveURL("/help?lang=zh-TW");
  await page.getByRole("link", { name: "返回搜尋" }).click();
  await expect(page).toHaveURL("/?lang=en");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");

  await page
    .getByRole("contentinfo")
    .getByRole("link", { name: "資料與隱私" })
    .click();
  await expect(page).toHaveURL("/privacy?lang=zh-TW");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "資料與隱私",
  );
});

test("a full-length publisher name can be removed", async ({ page }) => {
  const publisher = {
    mode: "any" as const,
    include: ["研".repeat(512)],
    exclude: [],
  };
  const applied = { ...conditions, publisher };
  await fixture(page, (route) =>
    reply(
      route,
      results({
        applied_conditions: route.request().postDataJSON().edit
          ? conditions
          : applied,
      }),
    ),
  );
  await page.goto("/?lang=en");
  await page.getByRole("textbox").fill("Water quality");
  await expect(page.getByRole("search").getByRole("button")).toBeEnabled();
  await page.getByRole("textbox").press("Enter");
  const remove = page.getByRole("button", {
    name: /^Remove filter: Publisher/,
  });
  await expect(remove).toBeEnabled();
  await remove.press("Enter");
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  await expect(remove).toHaveCount(0);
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
  await searchEnded(page, 2);
  await page
    .getByRole("button", { name: "English", exact: true })
    .press("Enter");
  await expect(page.locator(".message-text").last()).toHaveText(
    "Remove filter: CSV",
  );
  await expectEnglish(page, "an in-progress search after switching languages");
});

test("derived summary prefixes separate each source from its text in both languages", async ({
  page,
}) => {
  const sources = [
    ["remarks", "摘自資料集備註：", "From dataset notes:"],
    [
      "resource_description",
      "摘自資源說明：",
      "From the resource description:",
    ],
    ["archived_extract", "摘自檔案內容：", "From file contents:"],
  ] as const;
  const text = "Includes station coordinates and dates.";
  const cards = sampleCards(sources.length).map((card, index) => ({
    ...card,
    presentation: { summary: { source: sources[index][0], text } },
  }));
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: cards.length })),
  );
  await page.goto("/");
  const composer = page.getByRole("textbox");
  await composer.fill("Find river monitoring data");
  await submitWithEnter(page);
  for (const [, chinese] of sources) {
    const label = page.getByText(chinese, { exact: true });
    await expect(label).toBeVisible();
    expect(
      await label.evaluate((node) => node.parentElement!.textContent),
    ).toBe(`${chinese} ${text}`);
  }
  await page.getByRole("button", { name: "English", exact: true }).click();
  for (const [, , english] of sources) {
    const label = page.getByText(english, { exact: true });
    await expect(label).toBeVisible();
    expect(
      await label.evaluate((node) => node.parentElement!.textContent),
    ).toBe(`${english} ${text}`);
  }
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
    await page
      .getByRole("button", { name: switchToChinese, exact: true })
      .click();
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
    await page
      .getByRole("button", { name: switchToChinese, exact: true })
      .click();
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
        } satisfies PublicSession,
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
            message: { text: message },
            state: { topic: "", time: null, formats: null },
            timing_ms: {},
            search: null,
          },
        } satisfies PublicTurnReply,
      }),
    );
    await page.goto("/");
    const query = page.getByRole("textbox");
    await query.fill("Find river water quality observations");
    await submitWithEnter(page);
    await expect(page.getByText(message, { exact: true })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
  });
});
