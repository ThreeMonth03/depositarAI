import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type {
  PublicConditionChanges,
  PublicConditionSet,
} from "../src/generated/public-types";
import { isPublicTurnReply } from "../src/generated/public-validators.mjs";
import { getLocale, setLocale } from "../src/locale";
import { conditionChanges } from "../src/result-conditions";
import { askForError, searchEnded } from "./ask";
import {
  fixture,
  reply as sendReply,
  results,
  sampleCards,
} from "./english-fixture";
import { sendTurn } from "./fixture-replies";

const NONE: PublicConditionSet = { time: null, formats: null };
const undo = (page: Page) => page.locator(".undo-change");
const line = (page: Page) =>
  page.locator(".message.assistant").last().locator(".condition-changes");

async function ask(page: Page, query: string) {
  const composer = page.getByRole("textbox");
  const previous = await page.locator(".message.user").count();
  await composer.fill(query);
  await composer.press("Enter");
  await expect(page.locator(".message.user").last()).toContainText(query);
  await searchEnded(page, previous + 1);
}

const copy = {
  "zh-TW": {
    first: "找臺南市的颱風路徑，2015 到 2020 年，只要 PDF",
    change: "改成 CSV",
    changed: "新增：CSV。移除：PDF。保留：2015～2020 年、臺南市（優先排序）。",
    same: "格式照舊",
    unchanged: "條件沒有變：2015～2020 年、臺南市（優先排序）、CSV",
    refused: "請用目前的主題幫我想一個咖啡店名",
    remove: /^移除.*CSV/,
    announced: /^找到 .+。 新增：CSV。/,
  },
  en: {
    first: "Find coastal erosion in Tainan, 2015 to 2020, PDF only",
    change: "Change to CSV",
    changed:
      "Added: CSV. Removed: PDF. Kept: 2015–2020, Tainan City (ranked first).",
    same: "Keep the format",
    unchanged: "Filters unchanged: 2015–2020, Tainan City (ranked first), CSV",
    refused: "Name a café after the current topic.",
    remove: /^Remove.*CSV/,
    announced: /^Found .+\. Added: CSV\./,
  },
};

const found = "Found 2 close matches and 3 possible matches.";
for (const [locale, expected] of [
  ["en", `${found} Not applied: spreadsheets.`],
  ["zh-TW", "找到 2 筆較相關，另有 3 筆可能相關。 未套用：試算表。"],
]) {
  test(`announces a dropped filter with the count (${locale})`, async ({
    page,
  }) => {
    await fixture(page, (route) => {
      const result = results({ applied_conditions: null });
      result.notices = [
        {
          code: "conditions_omitted",
          params: {
            labels: [{ kind: "literal", value: "spreadsheet_format" }],
          },
        },
      ];
      return sendReply(route, result);
    });
    await page.goto(`/?lang=${locale}`);
    await ask(page, locale === "en" ? "Spreadsheets only" : "只要試算表");
    await expect(page.locator(".turn-announcement")).toHaveText(expected);
  });
}

test("the announcement includes each refused place exclusion once", async ({
  page,
}) => {
  await fixture(page, (route) => {
    const result = results();
    const exclusion = {
      code: "place_exclusion_unapplied" as const,
      params: { labels: [{ kind: "excluded" as const, value: "Taipei" }] },
    };
    result.notices = [exclusion, exclusion];
    return sendReply(route, result);
  });
  await page.goto("/?lang=en");
  await ask(page, "Exclude Taipei");
  await expect(page.locator(".turn-announcement")).toHaveText(
    `${found} Not applied: exclude Taipei.`,
  );
  await expect(page.locator(".place-exclusion-notice")).toHaveCount(1);
});

test("replacing a box distinguishes both sets of coordinates", async () => {
  const previous = getLocale();
  const result = results();
  result.changes = {
    removed: {
      ...NONE,
      place: "bbox:120.0000000,23.0000000,121.0000000,24.0000000",
    },
    added: {
      ...NONE,
      place: "bbox:121.0000000,24.0000000,122.0000000,25.0000000",
    },
    kept: NONE,
  };
  try {
    await setLocale("en");
    expect(conditionChanges(result)).toContain(
      "Added: Map selection (West longitude 121",
    );
    expect(conditionChanges(result)).toContain(
      "Removed: Map selection (West longitude 120",
    );
    await setLocale("zh-TW");
    expect(conditionChanges(result)).toContain("新增：地圖框選（西界經度 121");
    expect(conditionChanges(result)).toContain("移除：地圖框選（西界經度 120");
  } finally {
    await setLocale(previous);
  }
});

test("the count, omitted filter and map coverage share one announcement", async ({
  page,
}) => {
  await fixture(page, (route) => {
    const cards = sampleCards(2);
    for (const card of cards) card.condition_parts = { place: "match" };
    const result = results({
      cards,
      applied_conditions: {
        time: null,
        formats: null,
        place: "bbox:120.0000000,23.0000000,121.0000000,24.0000000",
      },
    });
    result.notices = [
      {
        code: "conditions_omitted",
        params: {
          labels: [{ kind: "literal", value: "spreadsheet_format" }],
        },
      },
    ];
    return sendReply(route, result);
  });
  await page.goto("/?lang=en");
  await ask(page, "Spreadsheets in this area");
  await expect(page.locator(".turn-announcement")).toHaveText(
    "Found 2 close matches. Not applied: spreadsheets. " +
      "2 in the drawn area · 0 not clear",
  );
});

for (const [locale, words] of Object.entries(copy)) {
  test(`says what a follow-up did to the conditions (${locale})`, async ({
    page,
  }) => {
    const picture = async (name: string) => {
      for (const width of [1440, 390]) {
        await page.setViewportSize({ width, height: 900 });
        await line(page).evaluate((element) =>
          window.scrollTo(
            0,
            element.getBoundingClientRect().top + scrollY - 300,
          ),
        );
        await page.screenshot({
          path: `test-results/ui-preview/condition-changes-${name}-${locale}-${width}.png`,
          animations: "disabled",
        });
      }
    };
    await page.goto(`/?lang=${locale}`);
    await ask(page, words.first);
    await expect(page.locator(".results")).toHaveCount(1);
    await expect(line(page)).toHaveCount(0);

    await ask(page, words.change);
    await expect(line(page)).toHaveText(words.changed);
    await expect(page.locator(".turn-announcement")).toHaveText(
      words.announced,
    );
    await expect(page.locator(".turn-heading").last()).not.toContainText("CSV");
    await expect(page.locator(".turn-announcement")).toContainText(
      words.changed,
    );
    await picture("changed");
    // The line and the row that shows the conditions belong together.
    const row = page.locator(".condition-tools").last();
    const [above, below] = [
      await line(page).boundingBox(),
      await row.boundingBox(),
    ];
    const gap = below!.y - above!.y - above!.height;
    expect(gap).toBeGreaterThanOrEqual(0);
    expect(gap).toBeLessThan(24);

    await ask(page, words.same);
    await expect(line(page)).toHaveText(words.unchanged);
    await expect(undo(page)).toHaveCount(0);
    await picture("unchanged");

    // A reply without results has the line too, and no second remark.
    await ask(page, words.refused);
    await expect(line(page)).toHaveText(words.unchanged);
    await expect(undo(page)).toHaveCount(0);
    await expect(
      page.locator(".message.assistant").last().locator(".turn-notice"),
    ).toHaveCount(1);

    await page
      .locator(".condition-tools")
      .last()
      .getByRole("button", {
        name: words.remove,
      })
      .click();
    await expect(page.locator(".message.assistant")).toHaveCount(5);
    await expect(line(page)).toHaveCount(0);
  });
}

for (const [locale, words] of Object.entries({
  "zh-TW": {
    first: "找氣候觀測樣本，只要 PDF",
    change: "改成 CSV",
    line: "新增：CSV。移除：PDF。",
    more: "載入更多結果",
    remove: /^移除.*CSV/,
    kept: /^移除.*PDF/,
    failed: "無法更新這次搜尋，畫面上仍是先前的結果。",
    retry: "重試這次搜尋",
  },
  en: {
    first: "氣候觀測樣本 PDF only",
    change: "Change to CSV",
    line: "Added: CSV. Removed: PDF.",
    more: "Load more results",
    remove: /^Remove.*CSV/,
    kept: /^Remove.*PDF/,
    failed:
      "We couldn’t update your search. You still see your earlier results.",
    retry: "Try this search again",
  },
})) {
  test(`keeps the line when more results are loaded (${locale})`, async ({
    page,
  }) => {
    await page.goto(`/?lang=${locale}`);
    await ask(page, words.first);
    await ask(page, words.change);
    await expect(line(page)).toHaveText(words.line);
    await page.getByRole("button", { name: words.more }).click();
    await expect(page.locator(".message.assistant")).toHaveCount(3);
    await expect(line(page)).toHaveText(words.line);
    await expect(undo(page)).toHaveCount(0);
    // It was read out with the first ten results.
    await expect(page.locator(".turn-announcement")).not.toContainText("CSV");

    await page
      .locator(".condition-tools")
      .last()
      .getByRole("button", { name: words.remove })
      .click();
    await expect(page.locator(".message.assistant")).toHaveCount(4);
    await expect(line(page)).toHaveCount(0);
  });

  test(`one click repeats a message that the planner missed (${locale})`, async ({
    page,
  }) => {
    await page.goto(`/?lang=${locale}`);
    await ask(page, words.first);
    await page.route(
      "**/api/turn",
      (route) =>
        route.continue({
          postData: JSON.stringify({
            ...route.request().postDataJSON(),
            query: "規劃失敗",
          }),
        }),
      { times: 1 },
    );
    await askForError(page, words.change);
    const alert = page.locator(".state-notice");
    await expect(alert).toContainText(words.failed);
    // The search in force stays.
    await expect(
      page
        .locator(".condition-tools")
        .last()
        .getByRole("button", { name: words.kept }),
    ).toBeVisible();
    const sent = page.waitForRequest("**/api/turn");
    await alert.getByRole("button", { name: words.retry }).click();
    expect((await sent).postDataJSON()).toMatchObject({
      query: words.change,
      version: 1,
    });
    await expect(line(page)).toHaveText(words.line);
    await expect(alert).toHaveCount(0);
  });
}

async function show(
  page: Page,
  locale: string,
  changes: PublicConditionChanges,
) {
  await page.route(
    "**/api/turn",
    async (route) => {
      const response = await route.fetch();
      const reply: unknown = await response.json();
      if (!isPublicTurnReply(reply)) throw new Error("Invalid public reply");
      reply.result.changes = changes;
      await route.fulfill({ response, json: reply });
    },
    { times: 1 },
  );
  await page.goto(`/?lang=${locale}`);
  await ask(page, "颱風路徑");
}

const group = (include: string[], exclude: string[] = []) => ({
  mode: "any" as const,
  include,
  exclude,
});

for (const [locale, label] of [
  ["en", "Undo · 1 question"],
  ["zh-TW", "復原（算 1 次提問）"],
]) {
  test(`undo restores the preceding search once on a phone (${locale})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 780 });
    const first = results({ applied_conditions: null });
    const changed = results();
    changed.changes = {
      added: { ...NONE, formats: group(["CSV"]) },
      removed: NONE,
      kept: NONE,
    };
    await fixture(page, (route) => {
      const { version } = route.request().postDataJSON();
      return sendTurn(route, {
        version: version + 1,
        search_versions: version === 1 ? [1, 2] : [version + 1],
        context_used: { reference_date: "2026-12-25", timezone: "UTC" },
        result: version === 1 ? changed : first,
      });
    });
    await page.goto(`/?lang=${locale}`);
    await ask(page, "River water quality");
    await expect(undo(page)).toHaveCount(0);
    await ask(page, "CSV only");
    await expect(undo(page)).toHaveText(label);
    await expect(undo(page)).toHaveAccessibleName(/CSV/);
    await expect(line(page)).toContainText("CSV");
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(320);
    const sent = page.waitForRequest("**/api/turn");
    await undo(page).press("Enter");
    expect((await sent).postDataJSON()).toMatchObject({
      version: 2,
      edit: { op: "restore", version: 1 },
    });
    await expect(page.locator(".turn-heading")).toHaveCount(3);
    await expect(page.locator(".turn-heading").last()).toBeFocused();
    await expect(undo(page)).toHaveCount(0);
    await expect(line(page)).toHaveCount(0);
  });
}

const EVERY: PublicConditionSet = {
  time: { start: null, end: "2020-06" },
  place: "region:北部",
  formats: group(["CSV", "PDF"], ["ZIP"]),
  extensions: group([], ["gpx"]),
  publisher: group(["Office A"]),
  language: group([], ["zho"]),
};

test("names every removed condition and shortens the others", async ({
  page,
}) => {
  await show(page, "zh-TW", { added: EVERY, removed: EVERY, kept: EVERY });
  const names = "截至 2020 年 6 月、北部、CSV 或 PDF、不含 ZIP";
  const rest = "不含 .gpx、發布者 Office A、排除語言 中文";
  await expect(line(page)).toHaveText(
    `新增：${names}，另有 3 項。移除：${names}、${rest}。保留：${names}，另有 3 項。`,
  );
  await show(page, "en", { added: EVERY, removed: EVERY, kept: EVERY });
  await expect(line(page)).toHaveText(
    "Added: Through Jun 2020, Northern Taiwan, CSV or PDF, Excludes ZIP, and 3 more. " +
      "Removed: Through Jun 2020, Northern Taiwan, CSV or PDF, Excludes ZIP, " +
      "Excludes .gpx, Publisher Office A, Exclude language Chinese. " +
      "Kept: Through Jun 2020, Northern Taiwan, CSV or PDF, Excludes ZIP, and 3 more.",
  );
});

test("says that a lunar date is only searched as text", async ({ page }) => {
  const lunar: PublicConditionSet = {
    ...NONE,
    unapplied_time: { calendar: "lunar", text: "農曆七月" },
  };
  await show(page, "zh-TW", { added: lunar, removed: NONE, kept: NONE });
  await expect(line(page)).toHaveText("新增：農曆七月（只作文字搜尋）。");
  await show(page, "en", { added: NONE, removed: lunar, kept: NONE });
  await expect(line(page)).toHaveText("Removed: 農曆七月 (searched as text).");
});
