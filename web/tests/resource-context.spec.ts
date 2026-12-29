import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Card, ResourceContext, ResourceLink } from "../src/api/endpoints";
import { decodeReply } from "../src/api/turn";
import { comparisonRows } from "../src/comparison-rows";
import { firstNames, rowMeaning } from "../src/csv-preview-text";
import type {
  CsvLayout,
  PublicFileQuote,
  PublicTurnReply,
  PublicVersionResource,
} from "../src/generated/public-types";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { followUpPlaceholder, selectTurns } from "../src/search/turn-views";
import { activeAlert, newSession, privateAccess } from "./access-fixture";
import { newSearch, openDetails, submit, submitWithEnter } from "./ask";
import {
  fixture,
  reply as sendReply,
  response as textReply,
  results,
  sampleCards,
} from "./english-fixture";
import {
  sendAccess,
  sendDamagedResourceContext,
  sendOverview,
  sendSession,
  sendTurn,
} from "./fixture-replies";
import { installTrace } from "./trace-fixture";

const csv: ResourceContext = {
  resource_id: "11111111-1111-4111-8111-111111111111",
  name: "河川水質.csv",
  format: "CSV",
  url: "https://data.depositar.io/dataset/water/resource/11111111-1111-4111-8111-111111111111",
  columns: ["採樣日期", "測站", "<img src=x onerror=alert(1)>"],
  excerpt: "",
};
const pdf: ResourceContext = {
  resource_id: "22222222-2222-4222-8222-222222222222",
  name: "水質報告.pdf",
  format: "PDF",
  url: "https://data.depositar.io/dataset/water/resource/22222222-2222-4222-8222-222222222222",
  columns: [],
  excerpt: "河川水質採樣摘要。<script>alert(1)</script>",
};

test("the hint follows the newest visible first card", () => {
  const m = en("", "");
  const cards = sampleCards(2);
  cards[0].resource_context = [pdf, csv];
  const first = {
    id: "1",
    role: "assistant" as const,
    text: "",
    result: results({ cards }),
  };
  const hint = "Which columns does the first dataset have?";
  const view = selectTurns([first]);
  expect(followUpPlaceholder(view, m)).toBe(hint);
  expect(followUpPlaceholder(view, zhTW("", ""))).toBe(
    "第一筆資料有哪些欄位？",
  );

  const changed = { ...first, id: "2", result: results() };
  const expanded = { ...first, id: "3", expandedResults: "added" as const };
  const restored = { ...first, id: "4" };
  const turns = [first, changed, expanded];
  expect(followUpPlaceholder(selectTurns([first, changed]), m)).toBe(
    m.followUpPlaceholder,
  );
  expect(followUpPlaceholder(selectTurns(turns), m)).toBe(hint);
  for (const reply of [
    { ...first.result, search: null, catalog_count: true as const },
    { ...first.result, search: null, status: "rejected" as const },
    { ...first.result, status: "degraded" as const },
    { ...first.result, comparison_visible_count: 2 },
    results({ cards: [], relevant_count: null }),
    results({ cards, relevant_count: 0 }),
    results({
      cards: [{ ...cards[0], condition_status: "unknown" }, cards[1]],
    }),
    results({ cards: [cards[1], cards[0]] }),
    results({ cards: [{ ...cards[0], rank: 2 }] }),
    results({ cards: [{ ...cards[0], resource_context: [pdf] }] }),
    results({
      cards: [{ ...cards[0], resource_context: [{ ...csv, columns: [] }] }],
    }),
  ]) {
    const latest = { ...changed, result: reply };
    expect(followUpPlaceholder(selectTurns([first, latest]), m)).toBe(
      m.followUpPlaceholder,
    );
    expect(followUpPlaceholder(selectTurns([first, latest, restored]), m)).toBe(
      hint,
    );
  }
});

test("the preview says that there are more than its first three columns", () => {
  if (csv.format !== "CSV") throw new Error("Expected a CSV");
  const m = en("Example", "Example");
  const columns = Array.from({ length: 32 }, (_, i) => String(i));
  const file = {
    ...csv,
    columns,
    csv_layout: {
      encoding: "utf-8" as const,
      header_line: 1,
      separator: "," as const,
      column_count: 60,
      certain: true,
      positions: columns.map((_, i) => i + 1),
    },
  };
  expect(firstNames(file, m)).toBe("Column names: 0, 1, 2…");
  expect(m.showColumns(32, 60)).toBe("Show 32 of 60 columns");
  expect(m.showColumns(9, 9)).toBe("Show all columns (9)");
  expect(firstNames({ ...csv, columns: ["a", "b", "c"] }, m)).toBe(
    "Column names: a, b, c",
  );
});

test("the site can show one line below the summary", () => {
  const session = {
    token: "fixture",
    version: 0,
    expires_in: 60,
    max_turns: 5,
  };
  const reply = {
    version: 1,
    context_used: { reference_date: "2026-10-14", timezone: "UTC" },
    result: { ...results(), result_note: "Two publishers" },
  };
  expect(decodeReply(reply, session).result.result_note).toBe("Two publishers");
  expect(() =>
    decodeReply(
      { ...reply, result: { ...reply.result, result_note: 2 } },
      session,
    ),
  ).toThrow("invalid_turn_response");
});

test("card facts survive public validation with or without the new fields", () => {
  const session = {
    token: "fixture",
    version: 0,
    expires_in: 60,
    max_turns: 5,
  };
  const card = sampleCards(1)[0];
  const read = (fields: object) =>
    decodeReply(
      {
        version: 1,
        context_used: { reference_date: "2026-10-14", timezone: "UTC" },
        result: results({ cards: [{ ...card, ...fields }], relevant_count: 1 }),
      },
      session,
    ).result.search!.cards[0];

  expect(read({})).toEqual(card);
  const layout: CsvLayout = {
    encoding: "utf-8",
    separator: ",",
    header_line: 64,
    column_count: 3,
    positions: [1, 2, 3],
    certain: true,
  };
  const withLayout = (csv_layout: CsvLayout) => ({
    resource_context: [{ ...csv, csv_layout }],
  });
  expect(read(withLayout(layout)).resource_context).toEqual(
    withLayout(layout).resource_context,
  );
  expect(() => read(withLayout({ ...layout, header_line: 65 }))).toThrow(
    "invalid_turn_response",
  );
  const period = { start: "2024", end: null, status: "partial" };
  const partial = read({ temporal_coverage: period });
  expect(partial.temporal_coverage).toEqual(period);
  expect(() =>
    read({ temporal_coverage: { ...period, source: "title" } }),
  ).toThrow("invalid_turn_response");
  expect(() =>
    read({ presentation: { filename_years: [2024, 2024] } }),
  ).toThrow("invalid_turn_response");
  const facts = {
    snippet_truncated: true,
    file_access: "available",
    time_relation: "inside",
    presentation: { process_step: "逐月彙整。" },
    resource_context: [{ ...csv, matching_columns: [0, 2] }],
  };
  expect(read(facts)).toMatchObject(facts);
  const file = { name: "readings.csv", text: "河口逐日鹽度" };
  const presentation = { file_descriptions: [file] };
  expect(read({ presentation }).presentation).toEqual(presentation);
  for (const fields of [
    { presentation: { file_descriptions: [file, file, file] } },
    { presentation: { file_descriptions: [{ ...file, name: "" }] } },
    { snippet_truncated: false },
    { file_access: "unknown" },
    { time_relation: "unknown" },
    { presentation: { process_step: "" } },
    { presentation: { process_step: "字".repeat(321) } },
    ...[
      [1, 2],
      [1, 1, 3],
      [1, 3, 41],
    ].map((positions) => ({
      resource_context: [
        {
          ...csv,
          csv_layout: {
            encoding: "utf-8",
            separator: ",",
            header_line: 1,
            column_count: 40,
            positions,
            certain: true,
          },
        },
      ],
    })),
    ...[[], [-1], [1, 1], [2, 1], [3], [0, 1, 2, 3], [0.5]].map(
      (matching_columns) => ({
        resource_context: [{ ...csv, matching_columns }],
      }),
    ),
  ])
    expect(() => read(fields)).toThrow("invalid_turn_response");
});

test("comparison shows physical gaps and old files give only the name count", () => {
  const cards = sampleCards(2);
  const layout = {
    encoding: "utf-8" as const,
    separator: ";" as const,
    header_line: 4,
    column_count: 40,
    positions: [1, 39, 40],
    certain: true,
  };
  cards[0].resource_context = [{ ...csv, csv_layout: layout }];
  cards[1].resource_context = [csv];
  const m = en("", "");
  const row = comparisonRows(cards, m).find(
    ({ label }) => label === m.csvExcerpt,
  );
  expect(row?.values[0]).toContain("40 columns");
  expect(row?.values[0]).toContain("採樣日期, …, 測站");
  expect(row?.values[1]).toContain("3 names shown");
  expect(row?.values[1]).not.toContain("40 columns");
});

test("row evidence is suppressed only for the same displayed file", () => {
  if (csv.format !== "CSV") throw new Error("Expected a CSV");
  const one_row = "One row per station.";
  const file = { ...csv, one_row };
  const description = { name: file.name, text: "Water data. " + one_row };
  expect(rowMeaning(file, [description])).toBe("");
  expect(rowMeaning(file, [{ ...description, name: "other.csv" }])).toBe(
    one_row,
  );
  expect(rowMeaning(file, [{ ...description, text: "Water data." }])).toBe(
    one_row,
  );
  expect(rowMeaning(csv, [description])).toBe("");
});

test("opening a CSV gives a hint and only checked layouts offer code", async ({
  page,
}) => {
  const layout = {
    encoding: "utf-8-sig" as const,
    separator: ";" as const,
    header_line: 4,
    column_count: 40,
    positions: [1, 39, 40],
    certain: true,
  };
  await mockSearch(page, [
    {
      ...csv,
      csv_layout: layout,
      matching_columns: [1],
      one_row: "每列代表一筆觀測。",
    },
    {
      ...csv,
      resource_id: pdf.resource_id,
      url: pdf.url,
      csv_layout: { ...layout, certain: false },
    },
  ]);
  await ask(page);
  await openDetails(page.locator(".result-card"));
  const files = page.locator(".resource-contexts");
  await expect(files.getByText("每列代表一筆觀測。")).toBeVisible();
  const panels = files.getByText("怎麼讀取這個檔案");
  await expect(panels).toHaveCount(2);
  await panels.first().click();
  await panels.last().click();
  await expect(files).toContainText("第 4 行");
  await expect(files).toContainText("「測站」是第 39 欄");
  await expect(files).toContainText("可能");
  await expect(files.locator("pre")).toHaveCount(2);
  await expect(files.locator("pre").first()).toContainText("csv.reader");
  await expect(files.locator("pre").last()).toContainText("colClasses");
  await files.getByText("看其中 3 欄（共 40 欄）").first().click();
  await expect(files.locator(".resource-columns").first()).toContainText("…");
});

test("a pending CSV copy reports its outcome in the current language", async ({
  page,
}) => {
  await mockSearch(page, [
    {
      ...csv,
      csv_layout: {
        encoding: "utf-8-sig",
        separator: ";",
        header_line: 4,
        column_count: 40,
        positions: [1, 39, 40],
        certain: true,
      },
    },
  ]);
  await ask(page);
  await openDetails(page.locator(".result-card"));
  await page.getByText("怎麼讀取這個檔案").press("Enter");
  await page.evaluate(() => {
    navigator.clipboard.writeText = () =>
      new Promise<void>((resolve) => {
        document.documentElement.dataset.copying = "true";
        document.addEventListener("finish-copy", () => resolve(), {
          once: true,
        });
      });
  });
  const copy = page.getByRole("button", { name: "複製 Python 程式碼" });
  await copy.click();
  await expect(page.locator("html")).toHaveAttribute("data-copying", "true");
  // An older copy could end later and speak for the newer one.
  await expect(copy).toBeDisabled();
  await page.getByRole("button", { name: "English", exact: true }).click();
  const example = page.locator(".csv-example").first();
  await expect(example.getByRole("button")).toHaveText("Copy Python");
  await page.evaluate(() => document.dispatchEvent(new Event("finish-copy")));
  await expect(example.locator("[aria-live]")).toHaveText("Copied");
  await expect(example.getByRole("button")).toBeEnabled();
});

test("a screen reader hears each copy of the CSV example", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await mockSearch(page, [
    {
      ...csv,
      csv_layout: {
        encoding: "utf-8",
        separator: ",",
        header_line: 1,
        column_count: 3,
        positions: [1, 2, 3],
        certain: true,
      },
    },
  ]);
  await ask(page);
  await openDetails(page.locator(".result-card"));
  await page.getByText("怎麼讀取這個檔案").press("Enter");
  const example = page.locator(".csv-example").first();
  // It reads what changes, so the same word has to come again.
  const heard = await example
    .locator("[aria-live]")
    .evaluateHandle((region) => {
      const texts: string[] = [];
      new MutationObserver(() => texts.push(region.textContent)).observe(
        region,
        {
          childList: true,
          characterData: true,
          subtree: true,
        },
      );
      return texts;
    });
  const copy = example.getByRole("button", { name: "複製 Python 程式碼" });
  await copy.click();
  await expect.poll(() => heard.jsonValue()).toEqual(["已複製"]);
  await copy.click();
  await expect.poll(() => heard.jsonValue()).toEqual(["已複製", "", "已複製"]);

  // Without a clipboard, the browser refuses before the page can show anything.
  await page.evaluate(() =>
    Object.defineProperty(navigator, "clipboard", { value: undefined }),
  );
  const refused = "無法自動複製，請選取程式碼後自行複製。";
  await copy.click();
  await copy.click();
  await expect
    .poll(() => heard.jsonValue())
    .toEqual(["已複製", "", "已複製", "", refused, "", refused]);
});

test("a row sentence already shown in a file description appears once", async ({
  page,
}) => {
  const one_row = "每列代表一筆觀測。";
  await mockSearch(
    page,
    [{ ...csv, one_row }],
    undefined,
    undefined,
    undefined,
    {
      file_descriptions: [{ name: csv.name, text: "逐日水質。" + one_row }],
    },
  );
  await ask(page);
  await expect(page.getByText(one_row)).toHaveCount(1);
  await expect(page.locator(".card-text")).toContainText(
    `${csv.name} 的說明：逐日水質。`,
  );
});

async function mockSearch(
  page: Page,
  files: ResourceContext[] | { fault: string; context: unknown },
  versionResource?: PublicVersionResource,
  resource?: ResourceLink,
  quotes?: PublicFileQuote[],
  presentation?: Card["presentation"],
) {
  const context = Array.isArray(files) ? files : files.context;
  const matched = resource ? [resource] : undefined;
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return sendAccess(route, privateAccess);
    if (path === "/api/session") return sendSession(route, newSession);
    const version = request.postDataJSON().version + 1;
    const catalogAnswer = version > 1 && resource;
    const body = {
      version,
      context_used: { reference_date: "2026-10-28", timezone: "Asia/Taipei" },
      result: {
        status: "ok",
        message: {
          text: catalogAnswer
            ? "[1] 河川水質.csv · 大小（位元組） — 183120"
            : "搜尋完成",
        },
        catalog_sources: catalogAnswer ? [catalogAnswer] : undefined,
        quotes: catalogAnswer ? quotes : undefined,
        state: { topic: "河川水質", time: null, formats: null },
        timing_ms: { total: 10 },
        version_resource: versionResource,
        search: catalogAnswer
          ? null
          : {
              cards: [
                {
                  dataset_id: "water",
                  title: "河川水質資料集",
                  url: "https://data.depositar.io/dataset/water",
                  snippet: "公開資料集說明",
                  organization_title: "測試機構",
                  resource_formats: ["CSV", "PDF"],
                  temporal_coverage: {
                    start: null,
                    end: null,
                    status: "absent",
                  },
                  condition_status: "unknown",
                  condition_parts: {},
                  presentation,
                  matched_resources: matched,
                  resource_context: context,
                },
              ],
              relevant_count: null,
              warnings: [],
            },
      },
    } as PublicTurnReply;
    return Array.isArray(files)
      ? sendTurn(route, body)
      : sendDamagedResourceContext(route, body, files.fault);
  });
}

test("a selected version links to its resource without a content preview", async ({
  page,
}) => {
  await mockSearch(page, [], {
    name: "水質樣本_v20260801.csv",
    date: "2026-08-01",
    url: csv.url,
  });
  await ask(page);
  await expect(page.getByText(/檔案版本 2026-08-01/)).toBeVisible();
  await expect(
    page.getByRole("link", { name: "水質樣本_v20260801.csv" }),
  ).toHaveAttribute("href", csv.url);
  await expect(page.locator(".resource-contexts")).toHaveCount(0);
});

test("a selected version without a name still has words to click", async ({
  page,
}) => {
  await mockSearch(page, [], { name: " ", date: "2026-08-01", url: csv.url });
  await ask(page);
  await expect(
    page.locator(".turn-notice").getByRole("link", { name: "查看檔案來源" }),
  ).toHaveAttribute("href", csv.url);
});

test("catalog answers retain the earlier card and link to verified resources", async ({
  page,
}) => {
  const { name, url, format } = csv;
  await mockSearch(page, [], undefined, { name, url, format });
  await ask(page);
  const card = page.locator(".result-card");
  await openDetails(card);
  await expect(
    card.locator(".resource-name").getByRole("link"),
  ).toHaveAttribute("href", url);
  await submit(page, "這張卡的資料表是幾個位元組？");
  await expect(page.getByText(/183120/)).toBeVisible();
  await expect(page.getByLabel("目錄來源").getByRole("link")).toHaveAttribute(
    "href",
    url,
  );
  await expect(page.locator(".result-card")).toHaveCount(1);
  await expect(page.locator(".turn-notice")).toHaveCount(0);
});

test("an answer shows each passage from the files as a quote", async ({
  page,
}, testInfo) => {
  const attack = "水溫以溫度計量測。<img src=x onerror=alert(1)>";
  const [table, report] = [csv, pdf].map(({ name, url, format }) => ({
    name,
    url,
    format,
  }));
  const quotes = [
    { file: report, text: attack, dataset_title: "河川水質資料集" },
    { file: table, text: "測站、水溫", dataset_title: "湖泊水質資料集" },
  ].map((quote, index) => ({ dataset_id: `${index}`, ...quote }));
  await mockSearch(page, [], undefined, report, quotes);
  await ask(page);
  await submit(page, "有水溫嗎？怎麼量的？");
  const figures = page.getByRole("figure");
  await expect(figures).toHaveCount(2);
  await expect(page.getByRole("blockquote").first()).toHaveCSS(
    "text-autospace",
    "normal",
  );
  await expect(page.getByRole("blockquote")).toHaveText([
    attack,
    "欄位名稱：測站、水溫",
  ]);
  await expect(page.locator(".turn-announcement")).toHaveText(
    "新的回覆引用了檔案裡的 2 段文字。",
  );
  await expect(figures.locator("img")).toHaveCount(0);
  await expect(figures.nth(0).getByRole("link")).toHaveAttribute(
    "href",
    pdf.url,
  );
  await expect(figures.nth(1)).toContainText("湖泊水質資料集");
  // The answer of the catalog names its files with numbers.
  await expect(page.getByText("[1] 河川水質.csv")).toBeVisible();
  await expect(page.getByLabel("目錄來源").getByRole("link")).toHaveAttribute(
    "href",
    pdf.url,
  );
  await page.screenshot({ path: testInfo.outputPath("file-quotes.png") });
});

function countPage() {
  return {
    ...results({
      cards: sampleCards(1),
      relevant_count: null,
    }),
    followup_notice: { text: "有 1 筆資料集符合：格式 CSV。" },
  };
}

test("load more repeats a count with its saved scope", async ({ page }) => {
  const notice = { text: "有 12 筆資料集符合：格式 CSV。" };
  await fixture(page, async (route) => {
    const body = route.request().postDataJSON();
    const first = body.version === 0;
    if (!first) expect(body.edit).toEqual({ op: "repeat" });
    await sendReply(route, {
      ...results({
        cards: sampleCards(first ? 10 : 12),
        relevant_count: null,
        more_relevant: first,
      }),
      followup_notice: notice,
    });
  });
  await ask(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card")).toHaveCount(10);
  // The cards are a part of the number, and a screen reader hears both.
  await expect(page.locator(".turn-announcement")).toHaveText(
    `${notice.text} 下方列出 10 筆符合條件。`,
  );
  await page.getByRole("button", { name: "看更多結果" }).click();
  await expect(page.locator(".result-card")).toHaveCount(12);
  await expect(page.locator(".assistant").last()).toContainText(notice.text);
});

test("a count shows the number and cards in one question", async ({ page }) => {
  let questions = 0;
  await fixture(page, async (route) => {
    questions++;
    expect(route.request().postDataJSON().version).toBe(0);
    await sendReply(route, countPage());
  });
  await ask(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card")).toHaveCount(1);
  await expect(page.locator(".assistant")).toContainText("有 1 筆資料集符合");
  await expect(page.getByRole("button", { name: "看這些資料集" })).toHaveCount(
    0,
  );
  expect(questions).toBe(1);
});

test("a failed follow-up keeps the count and its list", async ({ page }) => {
  await fixture(page, async (route) => {
    if (route.request().postDataJSON().version === 0) {
      await sendReply(route, countPage());
      return;
    }
    await route.fulfill({
      status: 503,
      json: { error: { code: "upstream_unavailable" } },
    });
  });
  await ask(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card")).toHaveCount(1);
  await submitWithEnter(page, "有幾筆在宜蘭？");
  await expect(activeAlert(page)).toContainText("仍是先前的結果");
  await expect(page.locator(".assistant")).toContainText("有 1 筆資料集");
  await expect(page.locator(".result-card")).toHaveCount(1);
  await page.screenshot({
    path: "test-results/ui-preview/count-after-refusal.png",
  });
});

test("a count that comes as text opens its datasets on request", async ({
  page,
}) => {
  await fixture(page, async (route) => {
    const body = route.request().postDataJSON();
    if (body.version === 0) {
      await sendReply(route, {
        ...textReply("ok", "There is one dataset."),
        catalog_count: true,
        count_version: 1,
      });
      return;
    }
    expect(body.edit).toEqual({ op: "restore", version: 1 });
    await sendReply(
      route,
      results({ cards: sampleCards(1), relevant_count: null }),
    );
  });
  await page.goto("/?lang=en");
  await submitWithEnter(page, "How many datasets?");
  await expect(page.locator(".assistant")).toContainText(
    "There is one dataset.",
  );
  await page.getByRole("button", { name: "Show these datasets" }).click();
  await expect(page.locator(".result-card")).toHaveCount(1);
});

test("withdrawing a shared count keeps the visible list", async ({ page }) => {
  const shared = await installTrace(page, {
    name: "Example Operator",
    email: "privacy@example.test",
  });
  await page.route("**/api/turn", (route) =>
    sendTurn(route, {
      version: 1,
      trace: shared.trace,
      context_used: { reference_date: "2026-12-04", timezone: "UTC" },
      result: countPage(),
    }),
  );
  await page.goto("/");
  const panel = page.locator(".trace-choice > summary");
  await panel.click();
  await page.getByRole("checkbox", { name: "並同意提供" }).check();
  await submitWithEnter(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card")).toHaveCount(1);
  await panel.click();
  await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  await expect(page.locator(".assistant")).toContainText("有 1 筆資料集");
  await expect(page.locator(".result-card")).toHaveCount(1);
});

test("deleting the previous search keeps the new count list", async ({
  page,
}) => {
  const shared = await installTrace(page, {
    name: "Example Operator",
    email: "privacy@example.test",
  });
  const deletion = Promise.withResolvers<void>();
  shared.holdDelete = deletion.promise;
  await page.route("**/api/turn", (route) =>
    sendTurn(route, {
      version: 1,
      trace: shared.trace,
      context_used: { reference_date: "2026-12-04", timezone: "UTC" },
      result: countPage(),
    }),
  );
  await page.goto("/");
  await page.locator(".trace-choice > summary").click();
  await page.getByRole("checkbox", { name: "並同意提供" }).check();
  for (const query of ["有幾筆 CSV 資料集？", "有幾筆 PDF 資料集？"]) {
    await submitWithEnter(page, query);
    await expect(page.locator(".result-card")).toHaveCount(1);
    if (query.includes("CSV")) await newSearch(page).click();
  }
  expect(shared.sessionBodies.map(({ capture }) => capture)).toEqual([
    true,
    undefined,
  ]);
  deletion.resolve();
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  await expect(page.locator(".result-card")).toHaveCount(1);
});

async function ask(page: Page, query = "河川水質") {
  await page.goto("/");
  await submit(page, query);
}

test("the hint fits an empty box and a late reply keeps the draft", async ({
  page,
}) => {
  await page.setViewportSize({ width: 640, height: 900 });
  await mockSearch(page, [csv]);
  await page.goto("/?lang=en");
  await page.addStyleTag({ content: "html { font-size: 200%; }" });
  const box = page.getByRole("textbox", { name: "Search or ask a follow-up" });
  await submitWithEnter(page, "Water quality");
  const hint = "Which columns does the first dataset have?";
  await expect(box).toHaveAttribute("placeholder", hint);
  await expect(box).toHaveValue("");
  const size = () =>
    box.evaluate((field) => [field.clientHeight, field.scrollHeight]);
  const [height, content] = await size();
  expect(content).toBe(height);
  const pending = Promise.withResolvers<void>();
  await page.route("**/api/turn", async (route) => {
    await pending.promise;
    await sendReply(route, {
      ...textReply("ok", "Two datasets"),
      catalog_count: true,
    });
  });
  await submitWithEnter(page, "How many datasets?");
  await expect(box).toHaveAttribute("placeholder", "");
  await expect(page.locator(".composer[data-hint]")).toHaveCount(0);
  await box.fill("My next question");
  pending.resolve();
  await expect(box).toHaveAttribute("placeholder", "Ask a follow-up…");
  await expect(box).toHaveValue("My next question");
  await box.clear();
  const [short, visible] = await size();
  expect(short).toBeLessThan(height);
  expect(visible).toBe(short);
});

test("a cited file keeps its accessible name", async ({ page }) => {
  const cards = sampleCards(1);
  cards[0].resource_context = [csv];
  await fixture(page, (route) =>
    sendReply(route, results({ cards, relevant_count: 1 })),
  );
  await page.route("**/api/overview", (route) =>
    sendOverview(route, {
      version: 1,
      overview: {
        status: "ok",
        sentences: [{ text: "水質紀錄。", sources: [1], field: "filename" }],
      },
    }),
  );
  await ask(page);
  const file = page.locator(".resource-name a");
  await expect(file).toBeHidden();
  await page.locator(".overview-cite").click();
  // The citation opens the details with the file.
  await expect(file).toBeInViewport();
  await expect(file).toHaveAccessibleName(csv.name);
  await expect(file.locator("span[data-source-field]")).toHaveAttribute(
    "aria-description",
    "來源：檔名",
  );
});

test("CSV columns and PDF excerpts keep one dataset card and escape source text", async ({
  page,
}) => {
  const { name, url, format } = csv;
  await mockSearch(page, [csv, pdf], undefined, { name, url, format });
  await ask(page);
  const card = page.locator(".result-card");
  await expect(card).toHaveCount(1);
  await expect(card.getByRole("heading", { level: 3 })).toHaveText(
    "河川水質資料集↗",
  );
  // The search asked for this file, so the closed card names it.
  await expect(card.locator(".fitting-file")).toHaveText(
    "符合的檔案：河川水質.csv ↗",
  );
  await openDetails(card);
  const files = card.locator(".resource-contexts");
  const link = files.getByRole("link", { name: /河川水質.csv/ });
  await expect(link).toHaveCount(1);
  await expect(link).toHaveAttribute("href", csv.url);
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(files.locator("code").first()).toBeHidden();
  const summary = files.locator("summary").first();
  await expect(files.locator(".column-names")).toHaveText(
    `欄位名稱：${csv.columns.join("、")}`,
  );
  await expect(summary).toHaveText("看 3 個欄名▾");
  await summary.press("Enter");
  await expect(files.locator("code")).toHaveText(csv.columns);
  await expect(files.getByText("怎麼讀取這個檔案")).toHaveCount(0);
  const excerpt = files.getByText(pdf.excerpt, { exact: true });
  await expect(excerpt).toBeHidden();
  await files.getByText("檔案摘錄").press("Enter");
  await expect(excerpt).toBeVisible();
  await expect(card.locator("img, script")).toHaveCount(0);
  await expect(card).not.toContainText("命中理由");
});

test("displays a plain snippet and marks a capped excerpt from the API", async ({
  page,
}) => {
  const reply = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/turn" && response.ok(),
  );
  await ask(page, "檔案呈現樣本");
  const { result } = await (await reply).json();
  const fromAPI = result.search.cards[0];
  expect(fromAPI.snippet).toMatch(/^研究摘要: 合成觀測資料 .*…$/u);
  expect(fromAPI.snippet_truncated).toBe(true);
  expect(fromAPI.resource_context[0].excerpt).toHaveLength(320);
  const card = page.locator(".result-card").first();
  await expect(card.locator(".excerpt")).toHaveText(fromAPI.snippet);
  await openDetails(card);
  await expect(card.locator(".excerpt")).toHaveText(fromAPI.snippet);
  const excerpt = card.getByText(/ report…$/u);
  await expect(excerpt).toBeHidden();
  await card.getByText("檔案摘錄").press("Enter");
  await expect(excerpt).toBeVisible();
});

test("metadata-only datasets keep their card without inventing file contents", async ({
  page,
}) => {
  await mockSearch(page, []);
  await ask(page);
  await expect(page.locator(".result-card")).toHaveCount(1);
  await openDetails(page.locator(".result-card"));
  await expect(page.locator("dt")).toHaveText(["格式"]);
});

test("resource source URLs cannot become script or external links", async ({
  page,
}) => {
  await mockSearch(page, [
    { ...csv, url: "javascript:alert(1)" },
    { ...pdf, url: "https://untrusted.example/report.pdf" },
  ]);
  await ask(page);
  await openDetails(page.locator(".result-card"));
  const files = page.locator(".resource-contexts");
  await expect(files).toContainText(csv.name);
  await expect(files).toContainText(pdf.name);
  await expect(files.getByRole("link")).toHaveCount(0);
});

test("bounded file context fits a narrow screen at the supported limits", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 760 });
  await mockSearch(page, [
    {
      ...csv,
      name: "檔".repeat(160),
      columns: Array(32).fill("欄".repeat(64)),
    },
    { ...pdf, excerpt: "字".repeat(320) },
    {
      ...csv,
      resource_id: "33333333-3333-4333-8333-333333333333",
      url: "https://data.depositar.io/dataset/water/resource/33333333-3333-4333-8333-333333333333",
      columns: ["第三個檔案欄位"],
    },
  ]);
  await ask(page);
  await openDetails(page.locator(".result-card"));
  const files = page.locator(".resource-contexts");
  await expect(files.locator(".resource-context")).toHaveCount(3);
  const summary = files.locator("summary").first();
  await expect(summary).toHaveText("看 32 個欄名▾");
  await summary.click();
  await expect(files.locator("code:visible")).toHaveCount(32);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: "test-results/resource-context-mobile.png",
    fullPage: true,
  });
});

const invalidContexts: { name: string; context: unknown }[] = [
  { name: "missing field from wire3", context: undefined },
  { name: "null", context: null },
  { name: "more than three files", context: [csv, pdf, csv, pdf] },
  { name: "duplicate resources", context: [csv, csv] },
  { name: "unsorted resources", context: [pdf, csv] },
  {
    name: "invalid resource identity",
    context: [{ ...csv, resource_id: "bad" }],
  },
  { name: "long filename", context: [{ ...csv, name: "名".repeat(161) }] },
  {
    name: "too many columns",
    context: [{ ...csv, columns: Array(33).fill("欄") }],
  },
  { name: "long column", context: [{ ...csv, columns: ["欄".repeat(129)] }] },
  {
    name: "total column limit",
    context: [{ ...csv, columns: Array(17).fill("欄".repeat(128)) }],
  },
  { name: "long excerpt", context: [{ ...pdf, excerpt: "字".repeat(321) }] },
  { name: "CSV with prose", context: [{ ...csv, excerpt: "不是欄位" }] },
  { name: "out of range match", context: [{ ...csv, matching_columns: [3] }] },
  { name: "duplicate match", context: [{ ...csv, matching_columns: [1, 1] }] },
  { name: "CSV without columns", context: [{ ...csv, columns: [] }] },
  { name: "blank column", context: [{ ...csv, columns: [" "] }] },
  { name: "PDF without excerpt", context: [{ ...pdf, excerpt: " " }] },
  {
    name: "PDF with columns",
    context: [{ ...pdf, columns: ["不是 PDF 欄位"] }],
  },
];

for (const { name, context } of invalidContexts)
  test(`invalid resource context ${name} rejects the turn before committing UI state`, async ({
    page,
  }) => {
    await mockSearch(page, { fault: name, context });
    await ask(page);
    await expect(activeAlert(page)).toContainText("請開始新搜尋");
    await expect(page.locator(".result-card")).toHaveCount(0);
    await expect(
      page.getByRole("textbox", { name: "搜尋或追問" }),
    ).toBeDisabled();
  });
