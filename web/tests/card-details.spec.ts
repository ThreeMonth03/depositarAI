import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Card } from "../src/api/endpoints";
import site from "../src/generated/site";
import { ask, openDetails, submitWithEnter } from "./ask";
import {
  conditions,
  fixture,
  reply,
  results,
  sampleCards,
} from "./english-fixture";

const address = site.address + "/dataset/water-0";
const ids = ["1", "2"].map(
  (digit) => "11111111-1111-4111-8111-" + digit.repeat(12),
);

/** A dataset with everything that a card can tell. */
function fullCard(): Card {
  const [table, report] = ids.map((id) => ({
    resource_id: id,
    url: `${address}/resource/${id}`,
  }));
  return {
    ...sampleCards(1)[0],
    url: address,
    coverage_counties: ["63000", "65000", "68000"],
    coverage_source: "files",
    matched_resources: [{ name: "levels.csv", url: table.url, format: "CSV" }],
    resource_context: [
      {
        ...table,
        name: "levels.csv",
        format: "CSV",
        columns: ["Station", "Water level"],
        matching_columns: [1],
        one_row: "One row per hour.",
        excerpt: "",
        csv_layout: {
          encoding: "utf-8",
          separator: ",",
          header_line: 1,
          column_count: 2,
          positions: [1, 2],
          certain: true,
        },
      },
      {
        ...report,
        name: "stations.pdf",
        format: "PDF",
        columns: [],
        excerpt: "Where the stations stand.",
      },
    ],
    presentation: {
      filename_years: [2023, 2024],
      process_step: "Hourly means of the raw readings.",
      missing_links: ["old-levels.csv"],
    },
  };
}

/** Only a link has a line under it, and the title only below a pointer. */
async function expectUnderlines(card: Locator) {
  await card.page().mouse.move(0, 0);
  const title = card.locator(".card-title a");
  await expect(title).toHaveCSS("text-decoration-line", "none");
  const actions = card.locator(".text-action").filter({ visible: true });
  for (const action of await actions.all()) {
    await expect(action).toHaveCSS("text-decoration-line", "underline");
    await expect(action).toHaveCSS("text-decoration-thickness", "1px");
  }
  await actions.first().hover();
  await expect(actions.first()).toHaveCSS("text-decoration-thickness", "2px");
  await title.hover();
  await expect(title).toHaveCSS("text-decoration-line", "underline");
  await expect(title).toHaveCSS("text-decoration-thickness", "1px");
}

/** Everything that Tab reaches in the card, by its name. */
async function tabStops(card: Locator) {
  const { keyboard } = card.page();
  await card.locator(".card-title a").focus();
  // The focus ring comes with the first key.
  await keyboard.press("Tab");
  await keyboard.press("Shift+Tab");
  const names: string[] = [];
  for (;;) {
    const stop = card.locator(":focus");
    if (!(await stop.count())) return names;
    await expect(stop).toHaveCSS("outline-style", "solid");
    names.push((await stop.ariaSnapshot()).split("\n")[0]);
    await keyboard.press("Tab");
  }
}

const texts = {
  "zh-TW": {
    facts:
      "River Monitoring Center · CC BY · 1 個檔案（CSV、PDF） · 2020～2025 年（取自標題） · 臺北市、新北市等 3 處",
    fitting: "符合的檔案：levels.csv ↗，欄位：Water level（第 2 欄）",
    names: [
      "地區",
      "語言",
      "檔名年份",
      "資料如何製作",
      "檔案",
      "沒有連結的檔案",
    ],
    controls: [
      "詳細資料",
      "在地圖上看",
      "levels.csv",
      "看全部 2 欄",
      "stations.pdf",
      "檔案摘錄",
      "加入比較",
      "下載引用",
      "完整度說明",
      "這筆不相關",
    ],
  },
  en: {
    facts:
      "River Monitoring Center · CC BY · 1 file (CSV, PDF) · 2020–2025 (from the title) · Taipei City, New Taipei City and 1 more",
    fitting: "Matching file: levels.csv ↗, column: Water level (Column 2)",
    names: [
      "Place",
      "Language",
      "Years in file names",
      "How it was made",
      "Files",
      "Files without a link",
    ],
    controls: [
      "Details",
      "Show on a map",
      "levels.csv",
      "Show all columns (2)",
      "stations.pdf",
      "File excerpt",
      "Add to comparison",
      "Download citation",
      "Description check",
      "Not relevant",
    ],
  },
};

async function show(page: Page, language: string, changes: Partial<Card>[]) {
  const samples = sampleCards(changes.length);
  const cards = samples.map((card, index) => ({ ...card, ...changes[index] }));
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: cards.length })),
  );
  await page.goto(`/?lang=${language}`);
  await ask(page, "River water level");
}

for (const language of ["zh-TW", "en"] as const)
  for (const width of [390, 1280])
    test(`the keyboard reaches all of a card: ${language} ${width}`, async ({
      page,
    }) => {
      const text = texts[language];
      await page.setViewportSize({ width, height: 900 });
      const cards = [fullCard(), sampleCards(2)[1]];
      await fixture(page, (route) =>
        reply(route, results({ cards, relevant_count: 2 })),
      );
      await page.goto(`/?lang=${language}`);
      await ask(page, "River water level");
      const card = page.locator(".result-card").first();
      await expect(card.locator(".card-facts")).toHaveText(text.facts);
      await expect(card.locator(".fitting-file")).toHaveText(text.fitting);
      // Closed: the title, the file that fits and the one button.
      const [title, file, details, ...more] = await tabStops(card);
      expect(title).toContain(cards[0].title);
      expect(file).toContain("levels.csv");
      expect(details).toContain(text.controls[0]);
      expect(more).toEqual([]);

      await openDetails(card);
      await expect(card.locator("dt")).toHaveText(text.names);
      const stops = (await tabStops(card)).slice(1);
      expect(stops).toHaveLength(text.controls.length);
      for (const [index, name] of text.controls.entries())
        expect(stops[index]).toContain(name);
      // A link in the text has a line. All others are buttons in a row.
      const others = card.locator("a").filter({ visible: true });
      await expect(others.and(page.locator(".text-action"))).toHaveCount(2);
      await expect(others.and(page.locator(".pill"))).toHaveCount(1);
      await expect(card.locator(":is(button, summary):not(.pill)")).toHaveCount(
        0,
      );
      const actions = card.locator(".card-actions > :is(a, button)");
      const tops = await actions.evaluateAll((nodes) =>
        nodes.map((node) => node.getBoundingClientRect().top),
      );
      if (width === 1280) expect(new Set(tops).size).toBe(1);
      await expectUnderlines(card);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(width);

      const toggle = card.locator(".card-toggle");
      await toggle.focus();
      const { y } = (await toggle.boundingBox())!;
      await toggle.press("Space");
      await expect(card.locator("dl")).toBeHidden();
      await expect(toggle).toBeFocused();
      expect((await toggle.boundingBox())!.y).toBeCloseTo(y, 0);
    });

test("a file shows its format only if its name does not", async ({ page }) => {
  const names = [
    ["levels.csv", "CSV"],
    ["Stations", "PDF"],
    ["borders.zip", "SHP"],
  ];
  await show(page, "en", [
    {
      url: address,
      matched_resources: names.map(([name, format], index) => ({
        name,
        format,
        url: `${address}/resource/${String(index)}`,
      })),
    },
    {},
  ]);
  const card = page.locator(".result-card").first();
  await openDetails(card);
  await expect(card.locator(".resource-name")).toHaveText([
    /^levels\.csv\s↗$/,
    /^Stations\s↗PDF$/,
    /^borders\.zip\s↗SHP$/,
  ]);
});

test("a card without other facts opens in the same way", async ({ page }) => {
  const card = {
    ...sampleCards(2)[1],
    resource_formats: [],
    language: undefined,
    temporal_coverage: { start: null, end: null, status: "absent" as const },
  };
  await fixture(page, (route) =>
    reply(route, results({ cards: [card], relevant_count: 1 })),
  );
  await page.goto("/?lang=en");
  await ask(page, "River water level");
  const shown = page.locator(".result-card");
  await openDetails(shown);
  await expect(shown.locator("dt")).toHaveCount(0);
  // One dataset alone can't be compared.
  await expect(shown.locator(".card-actions :is(a, button)")).toHaveText([
    "Description check ↗",
    "Not relevant",
  ]);
});

test("a card says that its area is unknown only when the search has one", async ({
  page,
}) => {
  const card = sampleCards(2)[1];
  await fixture(page, (route) => {
    const place = route.request().postDataJSON().query.includes("Taipei");
    return reply(
      route,
      results({
        cards: [
          place
            ? {
                ...card,
                condition_status: "unknown",
                condition_parts: { place: "unknown" },
              }
            : card,
        ],
        relevant_count: 1,
        applied_conditions: {
          ...conditions,
          time: null,
          formats: null,
          place: place ? "county:63000" : null,
        },
      }),
    );
  });
  await page.goto("/?lang=en");
  await ask(page, "River water level");
  const cards = page.locator(".result-card");
  await expect(cards.locator(".unknown")).toHaveCount(0);
  await expect(cards.locator(".card-facts")).not.toContainText("area");
  await submitWithEnter(page, "River water level in Taipei");
  await expect(cards.last().locator(".unknown")).toHaveText(
    "No place is listed that could be confirmed.",
  );
});

for (const language of ["zh-TW", "en"] as const)
  test(`a card without other text names its files in ${language}`, async ({
    page,
  }) => {
    const names = ["Daily water levels.csv", "Monthly salinity.csv"];
    await show(page, language, [
      { presentation: { file_names: names } },
      { presentation: undefined },
    ]);
    const line = page.locator(".card-text p").filter({ hasText: names[0] });
    await expect(line).toHaveText(
      language === "en"
        ? "Files: Daily water levels.csv, Monthly salinity.csv"
        : "檔案：Daily water levels.csv、Monthly salinity.csv",
    );
  });

for (const language of ["zh-TW", "en"] as const)
  test(`the details show the processing steps in ${language}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    const text = "逐月彙整。 <b>原文</b>";
    await show(page, language, [
      { presentation: { process_step: text } },
      { presentation: { summary: { source: "process_step", text } } },
      { presentation: undefined },
    ]);
    const label = language === "en" ? "How it was made" : "資料如何製作";
    const names = page.locator("dt", { hasText: label });
    await expect(names).toHaveCount(2);
    await expect(page.locator(".summary-source")).toHaveCount(0);
    const cards = page.locator(".result-card");
    for (const card of [cards.nth(0), cards.nth(1)]) {
      const steps = card.locator("dt", { hasText: label }).locator("+ dd");
      await expect(steps).toBeHidden();
      await openDetails(card);
      await expect(steps).toHaveText(text);
      await expect(steps.locator("b")).toHaveCount(0);
    }
  });
