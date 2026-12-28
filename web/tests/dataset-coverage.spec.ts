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
import { gap, gaps, goal } from "../src/result-conditions";
import { privateAccess } from "./access-fixture";
import { ask } from "./ask";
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
    await expect(
      card.getByLabel("資料集資訊").locator(".dataset-chip"),
    ).toHaveText([
      ...(label ? [label] : []),
      "臺北市、新北市，另有 1 處",
      "CSV",
      "<img src=x onerror=alert(1)>",
    ]);
    await expect(
      card.getByLabel("資料涵蓋地區：臺北市、新北市、桃園市"),
    ).toBeVisible();
    await expect(card.getByLabel("格式：CSV")).toBeVisible();
    if (label)
      await expect(card.getByLabel(`資料涵蓋時間：${label}`)).toBeVisible();
    else await expect(card.getByLabel(/^資料涵蓋時間：/)).toHaveCount(0);
    await expect(card).toContainText("測試資料機構");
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
  await expect(cards.first().getByLabel("資料集資訊")).toContainText(
    "2025 年（取自標題）",
  );
  await expect(cards.last().getByLabel("資料集資訊")).toContainText("2025 年");
  await expect(cards.last().getByLabel("資料集資訊")).not.toContainText(
    "取自標題",
  );
  await expect(cards.locator(".unknown p")).toHaveText([
    "2025 年（取自標題），不能確定是否涵蓋 2025 年 5 月。",
    "涵蓋時間不夠精確，不能確定是否涵蓋 2025 年 5 月。",
  ]);
});

test("only the card names the title years in both languages", async () => {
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
      ["en", "2019–2020 (from title). Match not confirmed: covers 2023."],
      ["zh-TW", "2019～2020 年（取自標題），不能確定是否涵蓋 2023 年。"],
    ] as const) {
      await setLocale(locale);
      const messages = getMessages();
      const reason = gap(card, "time");
      const request = messages.unknownWork(goal("time", wanted));
      expect(messages.sentenceEnd(reason + request)).toBe(expected);
      expect(gaps([card, card])).toBe(messages.timeTitleOnly);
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
  await expect(page.locator(".result-card .unknown p")).toHaveText(
    "2019～2020 年（取自標題），不能確定是否涵蓋 2023 年。",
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
  const info = page.locator(".results").last().getByLabel("資料集資訊");
  await expect(info).toContainText("2019～2025 年");
  await expect(info).toContainText("檔名提到 2026 年（待確認）");
  await ask(page, "改查2024年");
  await expect(info).toContainText("2019～2025 年");
  await expect(info).not.toContainText("2026");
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
  await expect(latest.getByLabel("資料集資訊")).toContainText("2020～2025 年");
  await expect(latest.getByLabel("資料集資訊")).not.toContainText("2023");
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
  await expect(
    monthly.getByLabel("資料集資訊").locator(".dataset-chip"),
  ).toHaveText(["2020～2025 年", "地區待確認", "CSV", "PDF"]);
  await expect(monthly).not.toContainText("部分條件待確認");
  await expect(
    sampling.getByLabel("資料集資訊").locator(".dataset-chip"),
  ).toHaveText(["地區待確認", "CSV"]);
  await expect(sampling).toBeHidden();
  await page.locator(".more-results-toggle").click();
  await expect(sampling.getByText("部分條件待確認")).toBeVisible();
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
  await expect(page.locator(".result-total")).toContainText("2 筆確認符合");
  const first = cards.first();
  await expect(first.getByText("摘自檔案內容： 日期、水位")).toBeVisible();
  await expect(first.getByText("發布者說明")).toBeVisible();
  await expect(
    first.getByLabel(/^資料涵蓋時間：/).filter({ visible: true }),
  ).toHaveCount(0);
  await first
    .getByLabel("資料涵蓋地區：地區待確認")
    .filter({ visible: true })
    .click();
  await expect(
    first.getByText("資料沒有標示可確認的地區。").filter({ visible: true }),
  ).toBeVisible();
  await expect(first.getByText("檔名年份：2019、2021")).toBeVisible();
  await first.getByText("此目錄未提供檔案連結").click();
  await expect(first.getByText("早期測站資料")).toBeVisible();
  await expect(first.getByText("未命名檔案")).toBeVisible();
  await expect(first.getByRole("link", { name: "早期測站資料" })).toHaveCount(
    0,
  );
  await first.getByText("另有 2 筆相同資料").click();
  await expect(cards.filter({ visible: true })).toHaveCount(4);
  await expect(first.locator(":scope > .card-byline .card-rank")).toHaveText(
    "02",
  );
  await expect(cards.nth(1).locator(".card-rank")).toHaveText("04");
  await expect(cards.nth(2).locator(".card-rank")).toHaveText("01");
  await expect(cards.nth(3).locator(".card-rank")).toHaveText("03");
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
  await expect(notes.locator("summary")).toHaveText([
    "格式待確認",
    "時間待確認",
    "時間與格式待確認",
  ]);
  // Each note names what is missing and what it leaves unconfirmed.
  await expect(notes.locator("p")).toHaveText([
    "有檔案無法判定格式，不能確定是否同時列有 CSV 和 JSON、不含 ZIP。",
    "資料沒有標示涵蓋時間，不能確定是否涵蓋 2024 年。",
    "資料沒有標示涵蓋時間，不能確定是否涵蓋 2024 年；有檔案無法判定格式，不能確定是否同時列有 CSV 和 JSON、不含 ZIP。",
  ]);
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
    page.locator(".results").last().locator(".result-card .unknown summary"),
  ).toHaveText(["副檔名待確認"]);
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
  const about = latest.getByText("關於這次結果", { exact: true });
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
  await expect(page.getByText("部分條件待確認")).toBeVisible();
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
    .locator(".condition-chip, .format-tags > span")
    .evaluateAll(
      (items) =>
        items.filter((item) => item.getBoundingClientRect().right > 320).length,
    );
  expect(overflow).toBe(0);
});
