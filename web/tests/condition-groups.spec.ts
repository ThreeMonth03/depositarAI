import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import type { Card, SearchConditions, TurnResult } from "../src/api";
import { privateAccess } from "./access-fixture";

type Search = NonNullable<TurnResult["search"]>;
// reply overrides the turn result around the search, e.g. its status.
type Turn = Partial<Search> & { cards: Card[]; reply?: Partial<TurnResult> };

// Scripted by query; applied time uses the API's whole-day endpoints.
async function mockTurns(page: Page, turns: Record<string, Turn>) {
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return route.fulfill({ json: privateAccess });
    if (path === "/api/session")
      return route.fulfill({
        json: {
          token: "groups-test-session",
          version: 0,
          expires_in: 1800,
          max_turns: 20,
          revision: "test",
        },
      });
    const body = request.postDataJSON();
    if (path === "/api/overview")
      return route.fulfill({
        json: {
          version: body.version,
          overview: { status: "none", sentences: [] },
        },
      });
    if (!turns[body.query]) throw new Error(`unscripted query: ${body.query}`);
    const { reply, ...turn } = turns[body.query];
    return route.fulfill({
      json: {
        version: body.version + 1,
        context_used: { reference_date: "2026-12-06", timezone: "Asia/Taipei" },
        result: {
          status: "ok",
          message: "搜尋完成",
          state: { topic: "河川水質", time: null, formats: null },
          reason: "none",
          revision: "test",
          timing_ms: { total: 10 },
          ...reply,
          search: {
            filter_scope: "index_prefilter",
            relevant_count: null,
            warnings: [],
            catalog_manifest_sha256: "test-snapshot",
            ...turn,
          },
        },
      },
    });
  });
}

function applied(
  start: string | null,
  end: string | null,
  csv = false,
): SearchConditions {
  return {
    time:
      start || end
        ? {
            start,
            end,
            field: "data_coverage",
            relation: "overlaps",
            endpoints: "inclusive",
          }
        : null,
    place: null,
    formats: csv ? { mode: "any", include: ["CSV"], exclude: [] } : null,
  };
}

function card(
  id: string,
  parts: Card["condition_parts"],
  {
    formats = ["CSV"],
    coverage = "complete",
  }: { formats?: string[]; coverage?: "complete" | "absent" } = {},
): Card {
  const values = Object.values(parts);
  return {
    dataset_id: id,
    title: `資料集 ${id}`,
    url: `https://data.depositar.io/dataset/${id}`,
    snippet: "合成資料集說明",
    organization_title: "測試資料機構",
    resource_formats: formats,
    resource_context: [],
    temporal_coverage:
      coverage === "complete"
        ? { start: "2020", end: "2025", status: "complete" }
        : { start: null, end: null, status: "absent" },
    condition_status:
      values.length === 0
        ? "not_checked"
        : values.includes("unknown")
          ? "unknown"
          : "match",
    condition_parts: parts,
  };
}

async function ask(page: Page, query: string) {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
}

const latest = (page: Page) => page.locator(".results").last();
const answer = (page: Page) => page.locator(".message.assistant").last();
const notice = (page: Page) => latest(page).locator(".condition-notice");
const reason = (page: Page) =>
  notice(page).locator(".result-details > p").last();

test("shows one disclosure for omitted conditions and none for applied filters", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  const confirmed = {
    applied_conditions: applied("2020-01-01", "2025-12-31", true),
    cards: [card("confirmed", { time: "match", formats: "match" })],
  };
  await mockTurns(page, {
    applied: {
      ...confirmed,
      reply: {
        notices: ["民國109年已換算為西元 2020；月份與日期按國曆處理。"],
      },
    },
    partial: {
      ...confirmed,
      reply: {
        notices: [
          "未套用的條件：英文。目前不支援依語言篩選，結果可能包含其他語言。",
          "未套用的條件：排除台北市、排除新北市。目前不支援排除地點，結果可能包含這些地點。" +
            "未套用的條件：PDF。",
          "未套用的條件：偏好測站資料。偏好未作為篩選條件，可在資料集頁面確認。" +
            "未套用的條件：JSON。",
        ],
      },
    },
    literal: {
      ...confirmed,
      reply: {
        notices: ["未套用的條件：" + "VERY-LONG-FORMAT".repeat(10) + "。"],
      },
    },
  });
  await page.goto("/");
  await ask(page, "applied");
  await expect(notice(page)).toHaveCount(0);
  await expect(latest(page).locator(".unconfirmed-results")).toHaveCount(0);
  await expect(latest(page).locator(".condition-chip").first()).toBeVisible();
  await expect(latest(page).locator(".calendar-note")).toBeHidden();
  await latest(page).locator(".diagnostics summary").click();
  await expect(latest(page).locator(".calendar-note")).toContainText("2020");
  await expect(latest(page).locator(".applied-item").first()).toBeVisible();

  await ask(page, "partial");
  await expect(notice(page)).toHaveCount(1);
  const summary = notice(page).locator("summary");
  await expect(notice(page).locator(".condition-caption")).toHaveText(
    "未套用：英文、PDF、偏好測站資料、JSON",
  );
  await expect(
    latest(page).locator(".condition-chip > [aria-hidden]"),
  ).toHaveText(["2020～2025 年", "CSV"]);
  await expect(notice(page).locator(".calendar-note").first()).toBeHidden();
  await summary.focus();
  await page.keyboard.press("Enter");
  await expect(notice(page).locator(".calendar-note")).toHaveText([
    /目前不支援依語言篩選/,
    /結果可能包含這些地點/,
    /未套用的條件：JSON/,
  ]);
  await expect(latest(page).getByText("至少列有 CSV")).toBeVisible();
  await latest(page)
    .getByRole("button", { name: "清除未套用提示：排除台北市、排除新北市" })
    .click();
  await expect(notice(page).locator(".calendar-note")).toHaveText([
    /目前不支援依語言篩選/,
    "未套用的條件：PDF。",
    /未套用的條件：JSON/,
  ]);

  await ask(page, "literal");
  const longCaption = notice(page).locator(".condition-caption");
  await expect(longCaption).toHaveCSS("white-space", "nowrap");
  await expect(
    notice(page).getByText("關於這次結果", { exact: true }),
  ).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
});

test("mixed results are grouped, and the summary separates the filters", async ({
  page,
}) => {
  await mockTurns(page, {
    mixed: {
      applied_conditions: applied("2022-01-01", "2022-12-31", true),
      condition_counts: { match: 1, unknown: 2, outside: 0, not_checked: 0 },
      cards: [
        card("a1", { time: "match", formats: "match" }),
        // A declared PDF beside a resource whose format is unknown.
        card("b2", { time: "match", formats: "unknown" }, { formats: ["PDF"] }),
        card(
          "c3",
          { time: "unknown", formats: "match" },
          { coverage: "absent" },
        ),
      ],
    },
  });
  await page.goto("/");
  await ask(page, "mixed");
  await expect(answer(page)).not.toContainText("篩選條件方面");
  await expect(latest(page).locator(".applied-item")).toHaveText([
    "資料涵蓋與 2022 年重疊",
    "至少列有 CSV",
  ]);
  await expect(notice(page)).toHaveCount(0);
  await expect(latest(page).locator(".result-total")).toContainText(
    "1 筆確認符合",
  );
  const candidates = latest(page).getByText("查看 2 筆條件待確認的結果");
  await expect(latest(page).locator(".result-card:visible")).toHaveCount(1);
  await candidates.click();
  // Each candidate keeps its original rank after expansion.
  await expect(latest(page).locator(".card-rank")).toHaveText([
    "01",
    "02",
    "03",
  ]);
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveCount(3);
  const [confirmed, format, time] = await latest(page)
    .locator(".result-card")
    .all();
  await expect(confirmed.locator(".unknown")).toHaveCount(0);
  await expect(format.locator(".unknown p")).toBeHidden();
  await format.getByText("格式待確認", { exact: true }).click();
  await expect(format.locator(".unknown p")).toHaveText(
    "有檔案無法判定格式，不能確定是否至少列有 CSV。",
  );
  await expect(
    format.getByLabel("資料集資訊").locator(".dataset-chip"),
  ).toHaveText(["2020～2025 年", "地點待確認", "PDF"]);
  await time.getByText("時間待確認", { exact: true }).click();
  await expect(time.locator(".unknown p")).toHaveText(
    "資料沒有標示涵蓋時間，不能確定是否涵蓋 2022 年。",
  );
});

test("says plainly when nothing can be confirmed, and why", async ({
  page,
}) => {
  const unknown = { time: "unknown" as const };
  await mockTurns(page, {
    "2035": {
      applied_conditions: applied("2035-01-01", "2035-12-31"),
      condition_counts: { match: 0, unknown: 20, outside: 0, not_checked: 0 },
      relevant_count: 2,
      cards: [
        card("d1", unknown, { coverage: "absent" }),
        card("e2", unknown, { coverage: "absent" }),
      ],
    },
    // A confirmed candidate exists but was not shown.
    shown: {
      applied_conditions: applied(null, null, true),
      condition_counts: { match: 3, unknown: 17, outside: 0, not_checked: 0 },
      cards: [card("f1", { formats: "unknown" }, { formats: ["PDF"] })],
    },
  });
  await page.goto("/");
  await ask(page, "2035");
  await expect(notice(page).locator(".condition-caption")).toContainText(
    "沒有結果能確認符合條件",
  );
  await expect(reason(page)).toBeHidden();
  await notice(page).locator("summary").click();
  await expect(reason(page)).toBeVisible();
  await expect(reason(page)).toContainText(
    "比對的 20 筆資料都缺少足夠資訊。待確認：涵蓋 2035 年。原因：資料沒有標示涵蓋時間。",
  );
  await expect(latest(page).locator(".result-total")).toContainText(
    "0 筆高度相關",
  );
  await expect(
    latest(page).getByText("查看 2 筆條件待確認的結果"),
  ).toBeVisible();
  // The notice comes before the results it explains.
  const order = await latest(page)
    .locator(".condition-notice, .unconfirmed-results")
    .evaluateAll((items) =>
      items.map((item) =>
        item.classList.contains("condition-notice")
          ? "condition-notice"
          : "unconfirmed-results",
      ),
    );
  expect(order).toEqual(["condition-notice", "unconfirmed-results"]);

  await ask(page, "shown");
  await expect(notice(page).locator(".condition-caption")).toContainText(
    "列出的資料仍待確認是否符合條件",
  );
  await notice(page).locator("summary").click();
  await expect(reason(page)).toContainText(
    "顯示的資料都缺少足夠資訊。待確認：至少列有 CSV",
  );
  await expect(reason(page)).not.toContainText("比對的");
});

test("weaker and unconfirmed cards have separate counts and controls", async ({
  page,
}) => {
  const match = { time: "match" as const };
  const unknown = { time: "unknown" as const };
  await mockTurns(page, {
    confirmed: {
      applied_conditions: applied("2024-03-01", "2024-03-31"),
      condition_counts: { match: 2, unknown: 1, outside: 0, not_checked: 0 },
      relevant_count: 1,
      cards: [
        card("g1", match),
        card("h2", match),
        card("i3", unknown, { coverage: "absent" }),
      ],
    },
  });
  await page.goto("/");
  await ask(page, "confirmed");
  await expect(latest(page).locator(".applied-item")).toHaveText([
    "資料涵蓋與 2024 年 3 月重疊",
  ]);
  await expect(notice(page)).toHaveCount(0);
  // Only the relevant group is in view.
  await expect(latest(page).locator(".result-total")).toContainText(
    "1 筆高度相關",
  );
  await expect(
    latest(page).locator(".result-card:visible .card-rank"),
  ).toHaveText(["01"]);
  const toggle = latest(page).getByRole("button", {
    name: "顯示 1 筆關聯較弱的結果",
  });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(
    latest(page).getByRole("button", { name: "收合 1 筆關聯較弱的結果" }),
  ).toHaveAttribute("aria-expanded", "true");
  const weak = latest(page).getByRole("group", { name: "關聯較弱的結果" });
  await expect(weak.locator(".card-rank")).toHaveText(["02"]);
  await expect(weak.locator(".weak-label")).toHaveCount(1);
  await latest(page).getByText("查看 1 筆條件待確認的結果").click();
  const pending = latest(page).locator(".unconfirmed-results");
  await expect(pending.locator(".card-rank")).toHaveText(["03"]);
  await pending.getByText("時間待確認", { exact: true }).click();
  await expect(pending.locator(".unknown p")).toHaveText(
    "資料沒有標示涵蓋時間，不能確定是否涵蓋 2024 年 3 月。",
  );
});

test("unconfirmed cards below the relevance band stay in the counted disclosure", async ({
  page,
}) => {
  const unknown = { time: "unknown" as const, formats: "match" as const };
  await mockTurns(page, {
    none: {
      applied_conditions: applied("2035-01-01", "2035-12-31", true),
      condition_counts: { match: 0, unknown: 20, outside: 0, not_checked: 0 },
      relevant_count: 0,
      cards: [
        card("n1", unknown, { coverage: "absent" }),
        card("o2", unknown, { coverage: "absent" }),
        card("p3", unknown, { coverage: "absent" }),
        card("q4", unknown, { coverage: "absent" }),
      ],
    },
  });
  await page.goto("/");
  await ask(page, "none");
  await expect(latest(page).locator(".result-total")).toContainText(
    "0 筆高度相關",
  );
  await expect(notice(page)).toHaveCount(1);
  const ranks = latest(page).locator(".result-card:visible .card-rank");
  await expect(ranks).toHaveCount(0);
  await latest(page).getByText("查看 4 筆條件待確認的結果").click();
  await expect(ranks).toHaveText(["01", "02", "03", "04"]);
  await expect(latest(page).locator(".weak-label:visible")).toHaveCount(4);
});

test("unscored results are visible without weaker labels", async ({ page }) => {
  await mockTurns(page, {
    plain: {
      applied_conditions: applied(null, null),
      filter_scope: "none",
      cards: [card("i1", {}), card("j2", {})],
    },
  });
  await page.goto("/");
  await ask(page, "plain");
  await expect(latest(page).locator(".result-count")).toHaveText("2");
  await expect(latest(page).locator(".unconfirmed-results")).toHaveCount(0);
  await expect(latest(page).locator(".weak-label, .weak-toggle")).toHaveCount(
    0,
  );
  await expect(answer(page).locator(".message-text")).toHaveCount(0);
  await expect(notice(page)).toHaveCount(0);
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveText([
    "資料集 i1↗",
    "資料集 j2↗",
  ]);
});

test("a plain search under load keeps the conditions but groups nothing", async ({
  page,
}) => {
  const kept = {
    topic: "河川水質",
    time: { start: "2022-01-01", end: "2022-12-31" },
    formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
  };
  await mockTurns(page, {
    filtered: {
      reply: { state: kept },
      applied_conditions: applied("2022-01-01", "2022-12-31", true),
      condition_counts: { match: 0, unknown: 1, outside: 0, not_checked: 0 },
      cards: [
        card(
          "k1",
          { time: "unknown", formats: "match" },
          { coverage: "absent" },
        ),
      ],
    },
    // The API checked no condition: every card is not_checked.
    busy: {
      reply: {
        status: "degraded",
        message:
          "目前使用人數多，先顯示一般搜尋結果；條件與 AI 摘要暫不套用，原搜尋條件維持不變。",
        state: kept,
      },
      applied_conditions: null,
      filter_scope: "none",
      condition_counts: { match: 0, unknown: 0, outside: 0, not_checked: 2 },
      cards: [
        card("l1", {}, { coverage: "absent" }),
        card("m2", {}, { formats: ["PDF"] }),
      ],
    },
  });
  await page.goto("/");
  await ask(page, "filtered");
  await expect(notice(page)).toHaveCount(1);
  await expect(latest(page).locator(".unconfirmed-results")).toHaveCount(1);

  await ask(page, "busy");
  await expect(notice(page)).toHaveCount(1);
  await expect(notice(page).locator(".condition-caption")).toContainText(
    "一般搜尋，未套用條件",
  );
  await notice(page).locator("summary").click();
  await expect(notice(page)).toContainText(
    "下次搜尋沿用：河川水質 · 2022 年 · CSV",
  );
  await expect(latest(page).locator(".applied-item")).toHaveCount(0);
  await expect(latest(page).locator(".unconfirmed-results")).toHaveCount(0);
  await expect(latest(page).locator(".unknown")).toHaveCount(0);
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveText([
    "資料集 l1↗",
    "資料集 m2↗",
  ]);
});

test("whole years and months read as such, other days stay exact", async ({
  page,
}) => {
  const cases: [string | null, string | null, string][] = [
    ["2035-01-01", "2035-12-31", "資料涵蓋與 2035 年重疊"],
    ["2020-01-01", "2025-12-31", "資料涵蓋與 2020～2025 年重疊"],
    ["2024-02-01", "2024-02-29", "資料涵蓋與 2024 年 2 月重疊"],
    ["2024-03-01", "2024-05-31", "資料涵蓋與 2024 年 3 月～2024 年 5 月重疊"],
    ["2024-01-01", null, "資料涵蓋與 2024 年起的期間重疊"],
    [null, "2024-06-30", "資料涵蓋與 截至 2024 年 6 月的期間重疊"],
    [
      "2024-03-02",
      "2024-03-31",
      "資料涵蓋與 2024 年 3 月 2 日～2024 年 3 月 31 日重疊",
    ],
    [
      "2023-02-01",
      "2023-02-27",
      "資料涵蓋與 2023 年 2 月 1 日～2023 年 2 月 27 日重疊",
    ],
  ];
  await mockTurns(
    page,
    Object.fromEntries(
      cases.map(([start, end]) => [
        `${start} ${end}`,
        { applied_conditions: applied(start, end), cards: [] },
      ]),
    ),
  );
  await page.goto("/");
  for (const [start, end, label] of cases) {
    await ask(page, `${start} ${end}`);
    await expect(answer(page).locator(".message-text")).toHaveText(
      "這組條件沒有找到資料。可以放寬條件再試。",
    );
    await expect(latest(page).locator(".applied-item")).toHaveText([label]);
  }
});

test("shows the applied area and the location gap on unconfirmed results", async ({
  page,
}) => {
  await mockTurns(page, {
    area: {
      applied_conditions: { ...applied(null, null), place: "region:北部" },
      cards: [
        card("inside", { place: "match" }),
        card("unknown-location", { place: "unknown" }),
      ],
      reply: {
        state: {
          topic: "潮汐",
          place: "region:北部",
          time: null,
          formats: null,
        },
        notices: ["已套用地區：北部（臺北市、宜蘭縣）。"],
      },
    },
  });
  await page.goto("/");
  await ask(page, "area");
  await expect(
    latest(page).getByText("已套用地區：北部（臺北市、宜蘭縣）。"),
  ).toBeVisible();
  const unknown = latest(page)
    .locator(".result-card")
    .filter({ hasText: "unknown-location" });
  await unknown.getByLabel("資料涵蓋地區：地點待確認").click();
  await expect(unknown.getByText("資料缺少可確認的地理範圍。")).toBeVisible();
});
