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
const notice = (page: Page) =>
  latest(page).getByRole("note", { name: "條件確認說明" });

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
  // No reranker scores: the summary still names the unconfirmed results.
  await expect(answer(page)).toContainText(
    "這次找到 3 筆資料，看看有沒有適合你的。篩選條件方面，1 筆確定符合，2 筆待確認。",
  );
  await expect(latest(page).locator(".applied-item")).toHaveText([
    "資料涵蓋與 2022 年重疊",
    "· 至少列有 CSV",
  ]);
  await expect(notice(page)).toHaveCount(0);
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveText([
    "符合條件 1 筆",
    "條件待確認（有檔案無法判定格式、資料沒有標示涵蓋時間） 2 筆",
  ]);
  // Groups keep the ranked order, and each card is a level below its group.
  await expect(latest(page).locator(".card-rank")).toHaveText([
    "01",
    "02",
    "03",
  ]);
  await expect(latest(page).getByRole("heading", { level: 4 })).toHaveCount(3);
  const [confirmed, format, time] = await latest(page)
    .locator(".result-card")
    .all();
  await expect(confirmed.locator(".unknown")).toHaveCount(0);
  await expect(format.locator(".unknown")).toHaveText(
    "格式待確認：有檔案無法判定格式，不能確定是否至少列有 CSV。格式標籤只列出來源標示的格式。",
  );
  await expect(format.getByLabel("資料集資訊").locator("span")).toHaveText([
    "資料涵蓋：2020～2025 年",
    "PDF",
  ]);
  await expect(time.locator(".unknown")).toHaveText(
    "時間待確認：資料沒有標示涵蓋時間，不能確定是否涵蓋 2022 年。",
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
  await expect(answer(page)).toContainText(
    "找到 2 筆相關資料。篩選條件方面，列出的結果都還無法確認是否符合，原因見結果上方說明。",
  );
  await expect(notice(page).locator("strong")).toHaveText(
    "沒有結果能確認涵蓋 2035 年",
  );
  await expect(notice(page)).toContainText(
    "比對的 20 筆候選都缺少足夠資訊。原因：資料沒有標示涵蓋時間。缺少資訊不代表不符合",
  );
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveText([
    "條件待確認（資料沒有標示涵蓋時間） 2 筆",
  ]);
  // The notice comes before the results it explains.
  const order = await latest(page)
    .locator(".condition-notice, .result-group")
    .evaluateAll((items) => items.map((item) => item.className));
  expect(order).toEqual(["condition-notice", "result-group"]);

  await ask(page, "shown");
  await expect(notice(page).locator("strong")).toHaveText(
    "列出的結果都無法確認至少列有 CSV",
  );
  await expect(notice(page)).not.toContainText("比對的");
});

test("weaker groups collapse after the relevant ones and keep their headings", async ({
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
  await expect(answer(page)).toContainText(
    "找到 1 筆相關資料。另有 2 筆關聯較弱的結果，預設收合。篩選條件方面，2 筆確定符合，1 筆待確認。",
  );
  await expect(latest(page).locator(".applied-item")).toHaveText([
    "資料涵蓋與 2024 年 3 月重疊",
  ]);
  await expect(notice(page)).toHaveCount(0);
  // Only the relevant group is in view.
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveText([
    "符合條件 1 筆",
  ]);
  const toggle = latest(page).getByRole("button", {
    name: "顯示 2 筆關聯較弱的結果",
  });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(
    latest(page).getByRole("button", { name: "收合 2 筆關聯較弱的結果" }),
  ).toHaveAttribute("aria-expanded", "true");
  // Expanded, the weaker cards keep their condition groups, counts and ranks.
  const weak = latest(page).getByRole("group", { name: "關聯較弱的結果" });
  await expect(weak.getByRole("heading", { level: 3 })).toHaveText([
    "符合條件 1 筆",
    "條件待確認（資料沒有標示涵蓋時間） 1 筆",
  ]);
  await expect(weak.locator(".card-rank")).toHaveText(["02", "03"]);
  await expect(weak.locator(".weak-label")).toHaveCount(2);
  await expect(weak.locator(".unknown")).toHaveText(
    "時間待確認：資料沒有標示涵蓋時間，不能確定是否涵蓋 2024 年 3 月。",
  );
  await expect(
    latest(page).locator(".result-group").first().locator(".weak-label"),
  ).toHaveCount(0);
});

test("with nothing relevant, the honest notice and a filter hint come first", async ({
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
      ],
    },
  });
  await page.goto("/");
  await ask(page, "none");
  await expect(answer(page)).toContainText(
    "沒有找到和這次描述明顯相關的資料，可以換個說法再試。2 筆關聯較弱的結果預設收合。",
  );
  const relevance = latest(page).getByRole("note", { name: "相關性說明" });
  await expect(relevance).toContainText(
    "可以換個說法或改用更常見的名稱再試，也可以放寬時間、格式或副檔名條件。",
  );
  // The relevance notice precedes the condition notice and the results.
  const order = await latest(page)
    .locator(".relevance-notice, .condition-notice, .weak-results")
    .evaluateAll((items) => items.map((item) => item.className));
  expect(order).toEqual([
    "relevance-notice",
    "condition-notice",
    "weak-results",
  ]);
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveCount(0);
  await expect(latest(page).locator(".result-card:visible")).toHaveCount(0);
  await latest(page)
    .getByRole("button", { name: "顯示 2 筆關聯較弱的結果" })
    .click();
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveText([
    "條件待確認（資料沒有標示涵蓋時間） 2 筆",
  ]);
  await expect(latest(page).locator(".result-card:visible")).toHaveCount(2);
});

test("results without conditions are not grouped", async ({ page }) => {
  await mockTurns(page, {
    plain: {
      applied_conditions: applied(null, null),
      filter_scope: "none",
      cards: [card("i1", {}), card("j2", {})],
    },
  });
  await page.goto("/");
  await ask(page, "plain");
  await expect(answer(page)).toContainText(
    "這次找到 2 筆資料，看看有沒有適合你的。",
  );
  await expect(answer(page)).not.toContainText("篩選條件");
  await expect(latest(page).locator(".result-group")).toHaveCount(0);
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
  await expect(latest(page).locator(".result-group")).toHaveCount(1);

  await ask(page, "busy");
  await expect(answer(page)).toContainText("先顯示一般搜尋結果");
  await expect(answer(page)).not.toContainText("篩選條件");
  await expect(
    latest(page).getByRole("group", { name: "一般搜尋" }),
  ).toContainText("保留的條件河川水質 · 2022 年 · CSV（下一輪搜尋時沿用）");
  // Unchecked conditions are neither confirmed nor awaiting confirmation.
  await expect(latest(page).locator(".applied-item")).toHaveCount(0);
  await expect(latest(page).locator(".result-group")).toHaveCount(0);
  await expect(latest(page).locator(".unknown")).toHaveCount(0);
  await expect(notice(page)).toHaveCount(0);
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
    await expect(latest(page).locator(".applied-item")).toHaveText([label]);
  }
});
