import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type {
  Card,
  FormatCondition,
  SearchConditions,
  TemporalCoverage,
  TurnResult,
} from "../src/api/endpoints";
import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import { getLocale, getMessages, setLocale } from "../src/locale";
import { gaps, gapSentence, yearsInFilter } from "../src/result-conditions";
import { privateAccess } from "./access-fixture";
import { ask, openDetails } from "./ask";
import { sendAccess } from "./fixture-replies";

async function mockSearch(page: Page, coverage: TemporalCoverage) {
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return sendAccess(route, privateAccess);
    if (path === "/api/session")
      return route.fulfill({
        json: {
          token: "coverage-test-session",
          version: 0,
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession,
      });
    const body = request.postDataJSON();
    const year = body.query.includes("2023") ? "2023" : "2024";
    return route.fulfill({
      json: {
        version: body.version + 1,
        context_used: { reference_date: "2026-10-21", timezone: "Asia/Taipei" },
        result: {
          status: "ok",
          message: { text: "搜尋完成" },
          state: {
            topic: "氣候",
            time: { start: year, end: year },
            formats: null,
          },
          timing_ms: { total: 10 },
          search: {
            cards: [
              {
                dataset_id: "coverage-fixture",
                title: "氣候資料",
                url: "https://data.depositar.io/dataset/coverage-fixture",
                snippet: "資料集原始說明",
                organization_title: "測試資料機構",
                resource_formats: ["CSV", "<img src=x onerror=alert(1)>"],
                resource_context: [],
                temporal_coverage: coverage,
                coverage_counties: ["63000", "65000", "68000"],
                metadata_modified: "2020-01-01",
                condition_status: "unknown",
                condition_parts: {},
              },
            ],
            relevant_count: null,
            warnings: [],
          },
        },
      } satisfies PublicTurnReply,
    });
  });
}

const cases: { name: string; coverage: TemporalCoverage; label: string }[] = [
  {
    name: "year range",
    coverage: { start: "2020", end: "2025", status: "complete" },
    label: "2020～2025 年",
  },
  {
    name: "same year",
    coverage: { start: "2024", end: "2024", status: "complete" },
    label: "2024 年",
  },
  {
    name: "same month",
    coverage: { start: "2024-03", end: "2024-03", status: "complete" },
    label: "2024 年 3 月",
  },
  {
    name: "day precision",
    coverage: { start: "2024-03-01", end: "2024-03-15", status: "complete" },
    label: "2024 年 3 月 1 日～2024 年 3 月 15 日",
  },
  {
    name: "missing end does not mean ongoing",
    coverage: { start: "2020", end: null, status: "partial" },
    label: "2020 年起（未註明結束）",
  },
  {
    name: "missing start",
    coverage: { start: null, end: "2025-02", status: "partial" },
    label: "（未註明起始）至 2025 年 2 月",
  },
  {
    name: "missing coverage does not use the modification date",
    coverage: { start: null, end: null, status: "absent" },
    label: "",
  },
  {
    name: "invalid dates do not become an asserted interval",
    coverage: {
      start: "<img src=x onerror=alert(1)>",
      end: null,
      status: "invalid",
    },
    label: "",
  },
];

for (const { name, coverage, label } of cases)
  test(`dataset tags show ${name} from metadata`, async ({ page }) => {
    await mockSearch(page, coverage);
    await page.goto("/");
    await ask(page, "找2024年的氣候資料");
    const card = page.locator(".result-card").last();
    const formats = "CSV、<img src=x onerror=alert(1)>";
    await expect(card.locator(".card-facts")).toHaveText(
      [
        "測試資料機構",
        formats,
        ...(label ? [label] : []),
        "臺北市、新北市等 3 處",
      ].join(" · "),
    );
    await openDetails(card);
    // The line above has said the period and the formats.
    await expect(card.locator("dt")).toHaveText(["地區"]);
    await expect(card.locator("dd")).toHaveText([
      "臺北市、新北市、桃園市在地圖上看▾",
    ]);
    await expect(card.locator("img, script")).toHaveCount(0);
  });

test("a period the title names is marked as coming from the title", async ({
  page,
}) => {
  const query = "找2025年5月的鳥類調查";
  const title = {
    start: "2025",
    end: "2025",
    status: "complete" as const,
    source: "title" as const,
  };
  await mockTurns(page, {
    [query]: {
      state: {
        topic: "鳥類調查",
        time: { start: "2025-05", end: "2025-05" },
        formats: null,
      },
      search: {
        applied_conditions: overlap("2025-05", "2025-05", []),
        cards: [
          {
            ...datasetCard(
              "title-year-1",
              "114年度鳥類監測",
              title,
              ["CSV"],
              "unknown",
            ),
            condition_parts: { time: "unknown" },
          },
          {
            ...datasetCard(
              "metadata-year-2",
              "鳥類監測",
              { ...title, source: "metadata" },
              ["CSV"],
              "unknown",
            ),
            condition_parts: { time: "unknown" },
          },
        ],
      },
    },
  });
  await page.goto("/");
  await ask(page, query);
  const cards = page.locator(".results").last().locator(".result-card");
  // Neither card is confirmed, so both appear without a disclosure.
  await expect(cards.filter({ visible: true })).toHaveCount(2);
  await expect(cards.locator(".card-facts")).toHaveText([
    /· 2025 年（取自標題）( ·|$)/,
    /· 2025 年( ·|$)/,
  ]);
  await expect(cards.locator(".unknown")).toHaveText([
    "只有標題寫了年份，不能確定有沒有 2025 年 5 月的資料。",
    "標示的時間不夠精確，不能確定有沒有 2025 年 5 月的資料。",
  ]);
});

test("only years in the period of the question explain an undated card", async ({
  page,
}) => {
  const card = datasetCard(
    "rain",
    "Rain",
    { start: null, end: null, status: "absent" },
    ["CSV"],
    "unknown",
  );
  card.presentation = { filename_years: [2018, 2020, 2022] };
  for (const [start, end, years] of [
    ["2019", "2019", []],
    ["2020-05", "2021", [2020]],
    ["2020", null, [2020, 2022]],
    [null, "2019", [2018]],
  ] as const)
    expect(yearsInFilter(card, overlap(start, end, []))).toEqual(years);

  const query = "找2020年雨量";
  const unknown = { ...card, condition_parts: { time: "unknown" as const } };
  await mockTurns(page, {
    [query]: {
      state: {
        topic: "雨量",
        time: { start: "2020", end: "2020" },
        formats: null,
      },
      search: {
        applied_conditions: overlap("2020", "2020", []),
        cards: [
          unknown,
          {
            ...unknown,
            ...{ dataset_id: "snow", url: card.url.replace("rain", "snow") },
            presentation: { filename_years: [2008] },
          },
        ],
      },
    },
  });
  await page.goto("/");
  await ask(page, query);
  const cards = page.locator(".results").last().locator(".result-card");
  const missing = "資料沒有標示時間，不能確定有沒有 2020 年的資料。";
  await expect(cards.nth(0).locator(".unknown")).toHaveText([
    missing,
    "檔名提到 2020 年。",
  ]);
  await expect(cards.nth(1).locator(".unknown")).toHaveText([missing]);
  // The details still list all of them.
  for (const [index, years] of ["2018、2020、2022", "2008"].entries()) {
    await openDetails(cards.nth(index));
    await expect(cards.nth(index).locator("dd").first()).toHaveText(years);
  }
});

test("the reason for an unconfirmed period in both languages", async () => {
  const card = datasetCard(
    "rain",
    "Rain",
    { start: "2019", end: "2020", status: "complete", source: "title" },
    ["CSV"],
    "unknown",
  );
  card.condition_parts = { time: "unknown" };
  const wanted = overlap("2023", "2023", []);
  const previous = getLocale();
  try {
    for (const [locale, expected] of [
      [
        "en",
        "Only the title gives a year, so we can’t tell whether it has data from 2023.",
      ],
      ["zh-TW", "只有標題寫了年份，不能確定有沒有 2023 年的資料。"],
    ] as const) {
      await setLocale(locale);
      const messages = getMessages();
      const sentence = gapSentence(card, "time", wanted);
      expect(messages.sentenceEnd(sentence)).toBe(expected);
      expect(gaps([card, card])).toBe(messages.timeTitleOnly);
    }
  } finally {
    await setLocale(previous);
  }
});

test("the reason names the file years that are outside the period", async () => {
  const previous = getLocale();
  try {
    for (const source of ["metadata", "title"] as const) {
      const card = datasetCard(
        "rain",
        "Rain",
        { start: "2015", end: "2016", status: "complete", source },
        ["CSV"],
        "unknown",
      );
      card.condition_parts = { time: "unknown" };
      for (const [locale, years, expected] of [
        [
          "en",
          [2020],
          "A file name says 2020, but the data period doesn’t include it",
        ],
        [
          "en",
          [2019, 2020],
          "File names say 2019, 2020, but the data period doesn’t include them",
        ],
        ["zh-TW", [2020], "檔名標示 2020 年，但資料期間不含這一年"],
        [
          "zh-TW",
          [2019, 2020],
          "檔名標示 2019、2020 年，但資料期間不含這些年份",
        ],
      ] as const) {
        await setLocale(locale);
        card.presentation = { filename_years: [...years] };
        const wanted = overlap("2019", "2020", []);
        expect(gapSentence(card, "time", wanted)).toBe(expected);
        expect(gaps([card])).toBe(expected);
      }
    }
  } finally {
    await setLocale(previous);
  }
});

test("a different year stays unconfirmed beside the title period", async ({
  page,
}) => {
  const query = "找2023年雨量";
  const card = datasetCard(
    "rain",
    "108 至 109 年雨量",
    { start: "2019", end: "2020", status: "complete", source: "title" },
    ["CSV"],
    "unknown",
  );
  await mockTurns(page, {
    [query]: {
      state: {
        topic: "雨量",
        time: { start: "2023", end: "2023" },
        formats: null,
      },
      search: {
        applied_conditions: overlap("2023", "2023", []),
        cards: [{ ...card, condition_parts: { time: "unknown" } }],
      },
    },
  });
  await page.goto("/");
  await ask(page, query);
  await expect(page.locator(".result-card .unknown")).toHaveText(
    "只有標題寫了年份，不能確定有沒有 2023 年的資料。",
  );
});

test("a file year stays unconfirmed beside the stated period", async ({
  page,
}) => {
  const card = datasetCard(
    "stations-1",
    "測站",
    { start: "2019", end: "2025", status: "complete" },
    ["CSV"],
    "unknown",
  );
  const turn = (year: string, result: Card): Turn => ({
    state: { topic: "測站", time: { start: year, end: year }, formats: null },
    search: {
      applied_conditions: overlap(year, year, []),
      cards: [result],
    },
  });
  await mockTurns(page, {
    找2026年測站: turn("2026", {
      ...card,
      condition_parts: { time: "unknown" },
      presentation: { filename_years: [2026] },
    }),
    改查2024年: turn("2024", {
      ...card,
      condition_status: "match",
      condition_parts: { time: "match" },
    }),
  });
  await page.goto("/");
  await ask(page, "找2026年測站");
  const shown = page.locator(".results").last().locator(".result-card");
  await expect(shown.locator(".card-facts")).toContainText("2019～2025 年");
  await expect(shown.locator(".unknown")).toHaveText([
    "檔名標示 2026 年，但資料期間不含這一年。",
  ]);
  await ask(page, "改查2024年");
  await expect(shown.locator(".card-facts")).toContainText("2019～2025 年");
  await expect(shown).not.toContainText("2026");
});

test("changing the requested year never rewrites the dataset coverage", async ({
  page,
}) => {
  await mockSearch(page, { start: "2020", end: "2025", status: "complete" });
  await page.goto("/");
  await ask(page, "找2024年的氣候資料");
  await ask(page, "改查2023年");
  const latest = page.locator(".results").last();
  await expect(latest.locator(".result-details")).toContainText("2023");
  const facts = latest.locator(".card-facts");
  await expect(facts).toContainText("2020～2025 年");
  await expect(facts).not.toContainText("2023");
});

type Turn = {
  state: TurnResult["state"];
  search: Partial<NonNullable<TurnResult["search"]>>;
};

// Scripted by query so each case controls whether applied_conditions is
// omitted, null or an object; JSON keeps that distinction on the wire.
async function mockTurns(page: Page, turns: Record<string, Turn>) {
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return sendAccess(route, privateAccess);
    if (path === "/api/session")
      return route.fulfill({
        json: {
          token: "conditions-test-session",
          version: 0,
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession,
      });
    const body = request.postDataJSON();
    const turn = turns[body.query];
    if (!turn) throw new Error(`unscripted query: ${body.query}`);
    return route.fulfill({
      json: {
        version: body.version + 1,
        context_used: { reference_date: "2026-10-21", timezone: "Asia/Taipei" },
        result: {
          status: "ok",
          message: { text: "搜尋完成" },
          state: turn.state,
          timing_ms: { total: 10 },
          search: {
            cards: [],
            relevant_count: null,
            warnings: [],
            ...turn.search,
          },
        },
      } satisfies PublicTurnReply,
    });
  });
}

const anyOf = (...include: string[]): FormatCondition => ({
  mode: "any",
  include,
  exclude: [],
});

function overlap(
  start: string | null,
  end: string | null,
  formats: string[] | FormatCondition,
): SearchConditions {
  return {
    time: {
      start,
      end,
      field: "data_coverage",
      relation: "overlaps",
      endpoints: "inclusive",
    },
    place: null,
    formats: Array.isArray(formats)
      ? formats.length > 0
        ? anyOf(...formats)
        : null
      : formats,
  };
}

function datasetCard(
  id: string,
  title: string,
  coverage: TemporalCoverage,
  formats: string[],
  status: Card["condition_status"],
): Card {
  const rank = Number(id.slice(-1));
  return {
    ...(Number.isInteger(rank) && { rank }),
    dataset_id: id,
    title,
    url: `https://data.depositar.io/dataset/${id}`,
    snippet: "合成資料集說明",
    organization_title: "測試資料機構",
    resource_formats: formats,
    resource_context: [],
    temporal_coverage: coverage,
    condition_status: status,
    condition_parts: {},
  };
}

const conditions = (page: Page) =>
  page.locator(".results").last().locator(".conditions");

test("applied conditions are separate from dataset coverage and unknown status", async ({
  page,
}) => {
  const query = "找 2024 年河川水質資料，只要 CSV";
  await mockTurns(page, {
    [query]: {
      state: {
        topic: "河川水質",
        time: { start: "2024", end: "2024" },
        formats: anyOf("CSV"),
      },
      search: {
        applied_conditions: overlap("2024", "2024", ["CSV"]),
        cards: [
          datasetCard(
            "river-monthly-1",
            "河川水質月報",
            { start: "2020", end: "2025", status: "complete" },
            ["CSV", "PDF"],
            "match",
          ),
          datasetCard(
            "river-sampling-2",
            "河川水質採樣清單",
            { start: null, end: null, status: "absent" },
            ["CSV"],
            "unknown",
          ),
        ],
      },
    },
  });
  await page.goto("/");
  await ask(page, query);

  // The input stays in the existing user message, not in the result area.
  await expect(page.locator(".message.user")).toContainText(`你的搜尋${query}`);
  const applied = conditions(page);
  await expect(applied).toBeVisible();
  await expect(applied.locator(".applied-item")).toHaveText([
    "資料涵蓋與 2024 年重疊",
    "至少列有 CSV",
  ]);
  await expect(applied).not.toContainText("套用狀態未知");

  const [monthly, sampling] = await page.locator(".result-card").all();
  await expect(monthly.locator(".card-facts")).toHaveText(
    "測試資料機構 · CSV、PDF · 2020～2025 年",
  );
  await expect(monthly.locator(".unknown")).toHaveCount(0);
  await expect(sampling.locator(".card-facts")).toHaveText(
    "測試資料機構 · CSV",
  );
  await expect(sampling).toBeHidden();
  await page.locator(".more-results-toggle").click();
  await expect(
    sampling.getByText("資料的說明不完整，無法確認是否符合所有條件。"),
  ).toBeVisible();
  // Card wording never borrows the requested year or invents a per-card result.
  await expect(monthly).not.toContainText("重疊");
  await expect(monthly).not.toContainText("已套用");
});

test("keyword fallback cards show sourced metadata and expand duplicates at their original ranks", async ({
  page,
}) => {
  const query = "歷年河口資料";
  const missing = { start: null, end: null, status: "absent" as const };
  const make = (id: string, key: string) => ({
    ...datasetCard(id, "河口資料", missing, ["CSV"], "not_checked"),
    presentation: { duplicate_key: key },
  });
  const primary = make("archive-primary", "a".repeat(64));
  const duplicate = make("archive-duplicate", "a".repeat(64));
  const other = make("archive-other-edition", "b".repeat(64));
  const verifiedDuplicate = make("archive-verified-duplicate", "a".repeat(64));
  await mockTurns(page, {
    [query]: {
      state: { topic: query, time: null, formats: null },
      search: {
        warnings: ["vector_recall_unavailable"],
        applied_conditions: {
          time: null,
          place: null,
          formats: { mode: "any", include: ["CSV"], exclude: [] },
        },
        cards: [
          { ...duplicate, condition_status: "unknown" },
          {
            ...primary,
            condition_status: "match",
            snippet: "發布者說明",
            presentation: {
              ...primary.presentation,
              summary: { source: "archived_extract", text: "日期、水位" },
              filename_years: [2019, 2021],
              missing_links: ["早期測站資料", ""],
            },
          },
          { ...other, condition_status: "match" },
          { ...verifiedDuplicate, condition_status: "match" },
        ],
      },
    },
  });
  await page.goto("/");
  await ask(page, query);
  await expect(
    page.getByText("這次只比對了你輸入的詞，結果可能不完整。"),
  ).toBeVisible();
  const cards = page.locator(".result-card");
  await expect(cards.filter({ visible: true })).toHaveCount(2);
  await expect(page.locator(".result-total")).toContainText("2 筆符合條件");
  const first = cards.first();
  await expect(first.getByText("摘自檔案內容：日期、水位")).toBeVisible();
  await expect(first.getByText("發布者說明")).toBeVisible();
  await expect(first.locator(".card-facts").first()).toHaveText(
    "測試資料機構 · CSV",
  );
  await expect(first.getByText("早期測站資料")).toBeHidden();
  await openDetails(first);
  await expect(first.locator("dt:visible")).toHaveText([
    "檔名年份",
    "沒有連結的檔案",
  ]);
  await expect(first.locator("dd:visible").first()).toHaveText("2019、2021");
  await expect(first.getByText("早期測站資料")).toBeVisible();
  await expect(first.getByText("未命名檔案")).toBeVisible();
  await expect(first.getByRole("link", { name: "早期測站資料" })).toHaveCount(
    0,
  );
  await first.getByText("另有 2 筆相同的資料集").click();
  await expect(cards.filter({ visible: true })).toHaveCount(4);
  await expect(first.locator(":scope > .card-heading .card-rank")).toHaveText(
    "2.",
  );
  await expect(cards.nth(1).locator(".card-rank")).toHaveText("4.");
  await expect(cards.nth(2).locator(".card-rank")).toHaveText("1.");
  await expect(cards.nth(3).locator(".card-rank")).toHaveText("3.");
});

test("open-ended time and several formats keep their stated meaning", async ({
  page,
}) => {
  await mockTurns(page, {
    open: {
      state: {
        topic: "河川水質",
        time: { start: "2024", end: null },
        formats: anyOf("CSV", "PDF"),
      },
      search: { applied_conditions: overlap("2024", null, ["CSV", "PDF"]) },
    },
    "no filters": {
      state: { topic: "河川水質", time: null, formats: null },
      search: {
        applied_conditions: { time: null, place: null, formats: null },
      },
    },
  });
  await page.goto("/");
  await ask(page, "open");
  await expect(conditions(page).locator(".applied-item")).toHaveText([
    "資料涵蓋與 2024 年起的期間重疊",
    "至少列有 CSV 或 PDF",
  ]);
  await ask(page, "no filters");
  await expect(conditions(page)).toHaveCount(0);
});

test("format groups and per-condition unknown badges keep their meaning", async ({
  page,
}) => {
  const query = "2024 年 CSV 和 JSON 都要，整個資料集不要 ZIP";
  const formats: FormatCondition = {
    mode: "all",
    include: ["CSV", "JSON"],
    exclude: ["ZIP"],
  };
  const complete = { start: "2024", end: "2024", status: "complete" as const };
  const absent = { start: null, end: null, status: "absent" as const };
  await mockTurns(page, {
    [query]: {
      state: {
        topic: "河川水質",
        time: { start: "2024", end: "2024" },
        formats,
      },
      search: {
        applied_conditions: overlap("2024", "2024", formats),
        cards: [
          {
            ...datasetCard(
              "format-gap-1",
              "格式未完整",
              complete,
              ["CSV", "JSON"],
              "unknown",
            ),
            condition_parts: { time: "match", formats: "unknown" },
          },
          {
            ...datasetCard(
              "date-gap-2",
              "時間未提供",
              absent,
              ["CSV", "JSON"],
              "unknown",
            ),
            condition_parts: { time: "unknown", formats: "match" },
          },
          {
            ...datasetCard(
              "both-gap-3",
              "兩者未確認",
              absent,
              ["CSV"],
              "unknown",
            ),
            condition_parts: { time: "unknown", formats: "unknown" },
          },
        ],
      },
    },
    "exclude only": {
      state: {
        topic: "河川水質",
        time: null,
        formats: { mode: "any", include: [], exclude: ["ZIP", "RAR"] },
      },
      search: {
        applied_conditions: {
          time: null,
          place: null,
          formats: { mode: "any", include: [], exclude: ["ZIP", "RAR"] },
        },
      },
    },
  });
  await page.goto("/");
  await ask(page, query);
  await expect(conditions(page).locator(".applied-item")).toHaveText([
    "資料涵蓋與 2024 年重疊",
    "同時列有 CSV 和 JSON",
    "不含 ZIP",
  ]);
  const notes = page
    .locator(".results")
    .last()
    .locator(".result-card .unknown");
  // Each note names what is missing and what it leaves unconfirmed.
  const time = "資料沒有標示時間，不能確定有沒有 2024 年的資料。";
  const format =
    "有檔案無法判定格式，不能確定是否同時列有 CSV 和 JSON、不含 ZIP。";
  await expect(notes).toHaveText([format, time, time, format]);
  await ask(page, "exclude only");
  await expect(conditions(page).locator(".applied-item")).toHaveText([
    "不含 ZIP、RAR",
  ]);
});

test("literal extension groups show their dot and their own badge", async ({
  page,
}) => {
  const query = "水質資料，副檔名 .abc123 或 .csv.gz，不要 .zip";
  const extensions: FormatCondition = {
    mode: "any",
    include: ["abc123", "csv.gz"],
    exclude: ["zip"],
  };
  const complete = { start: "2024", end: "2024", status: "complete" as const };
  await mockTurns(page, {
    [query]: {
      state: { topic: "水質", time: null, formats: null, extensions },
      search: {
        applied_conditions: {
          time: null,
          place: null,
          formats: anyOf("CSV"),
          extensions,
        },
        cards: [
          {
            ...datasetCard(
              "ext-gap-1",
              "副檔名未確認",
              complete,
              [],
              "unknown",
            ),
            condition_parts: { formats: "match", extensions: "unknown" },
          },
        ],
      },
    },
  });
  await page.goto("/");
  await ask(page, query);
  await expect(conditions(page).locator(".applied-item")).toHaveText([
    "至少列有 CSV",
    "副檔名有 .abc123 或 .csv.gz",
    "不含副檔名 .zip",
  ]);
  await expect(
    page.locator(".results").last().locator(".result-card .unknown"),
  ).toHaveText([
    "有檔案無法判定副檔名，不能確定是否副檔名有 .abc123 或 .csv.gz、不含副檔名 .zip。",
  ]);
});

test("omitted, null and lunar applied conditions render differently", async ({
  page,
}) => {
  const base = { topic: "河川水質", time: null, formats: anyOf("CSV") };
  const lunar = {
    topic: "河川水質",
    time: null,
    formats: null,
    unapplied_time: { calendar: "lunar" as const, text: "農曆三月" },
  };
  await mockTurns(page, {
    omitted: { state: base, search: {} },
    null: { state: base, search: { applied_conditions: null } },
    lunar: { state: lunar, search: { applied_conditions: null } },
    "lunar csv": {
      state: { ...lunar, formats: anyOf("CSV") },
      search: {
        applied_conditions: { time: null, place: null, formats: anyOf("CSV") },
      },
    },
  });
  await page.goto("/");

  await ask(page, "omitted");
  const latest = page.locator(".results").last();
  const caption = latest.locator(".condition-caption");
  const about = latest.getByText("關於這次結果");
  await expect(caption).toContainText("無法確認這次套用了哪些條件");
  await about.click();
  await expect(latest.locator(".result-details")).toContainText(
    "目前保留：河川水質 · CSV",
  );
  await expect(conditions(page).locator(".applied-item")).toHaveCount(0);

  await ask(page, "null");
  await expect(caption).toHaveCount(0);
  await expect(conditions(page)).toHaveCount(0);

  await ask(page, "lunar");
  await expect(caption).toContainText("未套用：農曆日期");
  await about.click();
  await expect(latest.locator(".result-details")).toContainText(
    "農曆日期只作文字搜尋：農曆三月",
  );
  await expect(conditions(page)).toHaveCount(0);

  await ask(page, "lunar csv");
  await expect(caption).toContainText("未套用：農曆日期");
  await expect(conditions(page).locator(".applied-item")).toHaveText([
    "至少列有 CSV",
  ]);
});

test("conditions and dataset tags wrap in one column at 320 CSS px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  const longFormat = "VeryLongResourceFormatNameWithoutSpaces".repeat(3);
  const coverage = {
    start: "2020-01-15",
    end: "2024-12-20",
    status: "complete" as const,
  };
  await mockTurns(page, {
    narrow: {
      state: {
        topic: "河川水質",
        time: { start: "2020-01-15", end: "2024-12-20" },
        formats: anyOf("CSV", "PDF", "JSON", "XLSX"),
      },
      search: {
        applied_conditions: overlap("2020-01-15", "2024-12-20", [
          "CSV",
          "PDF",
          "JSON",
          "XLSX",
        ]),
        cards: [
          datasetCard(
            "narrow-card-1",
            "第一筆",
            coverage,
            [longFormat],
            "unknown",
          ),
          datasetCard(
            "narrow-card-2",
            "第二筆",
            coverage,
            ["CSV", "PDF"],
            "match",
          ),
        ],
      },
    },
  });
  await page.goto("/");
  await ask(page, "narrow");
  await expect(conditions(page)).toContainText(
    "資料涵蓋與 2020 年 1 月 15 日～2024 年 12 月 20 日重疊",
  );
  await page.locator(".more-results-toggle").click();
  await expect(
    page.locator(".result-card .unknown", {
      hasText: "資料的說明不完整，無法確認是否符合所有條件。",
    }),
  ).toBeVisible();
  for (const card of await page.locator(".result-card").all())
    await openDetails(card);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  const boxes = await page.locator(".result-card").evaluateAll((cards) =>
    cards.map((card) => {
      const { left, right, top } = card.getBoundingClientRect();
      return { left, right, top };
    }),
  );
  expect(boxes).toHaveLength(2);
  expect(boxes[1].left).toBe(boxes[0].left);
  expect(boxes[1].top).toBeGreaterThan(boxes[0].top);
  for (const { right } of boxes) expect(right).toBeLessThanOrEqual(320);
  const overflow = await page
    .locator(".condition-chip, .card-facts span, .card-details dd")
    .evaluateAll(
      (items) =>
        items.filter((item) => item.getBoundingClientRect().right > 320).length,
    );
  expect(overflow).toBe(0);
});
