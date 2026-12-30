import { readFile } from "node:fs/promises";

import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Reply } from "../src/api/endpoints";
import type { ConditionEdit } from "../src/api/turn";
import { activeAlert, anonymousAccess, pauseClock } from "./access-fixture";
import {
  composerReady,
  openDetails,
  openRest,
  pressEnter,
  submit,
  submitWithEnter,
} from "./ask";
import {
  apply,
  byName,
  filterToggle,
  firstSearch,
  openList,
  revealFilters,
  toolbar,
  turn,
} from "./condition-fixture";
import { serveAccess } from "./fixture-replies";

const relax = (page: Page) => page.getByRole("group", { name: "放寬條件" });
const output = "test-results/ui-preview";

async function setYears(page: Page, first: string, last = first) {
  const start = toolbar(page).getByLabel("起始年份");
  const end = toolbar(page).getByLabel("結束年份");
  await start.selectOption(first);
  await end.selectOption(last);
  return apply(page);
}

async function followUp(page: Page, text: string) {
  return turn(page, () => submit(page, text));
}

test("an uncounted empty search leaves the filters to their own buttons", async ({
  page,
}) => {
  await firstSearch(page);
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    if (reply.result.search) delete reply.result.search.filter_suggestions;
    await route.fulfill({ response, json: reply });
  });
  await pressEnter(byName(page, "時間"));
  await setYears(page, "2090");
  await expect(page.locator(".message.assistant").last()).toContainText(
    "沒有資料集符合這些條件。",
  );
  await expect(relax(page)).toHaveCount(0);
  await expect(
    toolbar(page).getByRole("button", { name: "移除條件：2090 年" }),
  ).toBeVisible();
});

test("an uncertain empty page explains the count before offering a filter", async ({
  page,
}) => {
  await firstSearch(page);
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    const search = reply.result.search;
    if (search && !search.cards.length) {
      search.condition_counts = {
        match: 0,
        unknown: 1,
        outside: 0,
        not_checked: 0,
      };
      search.filter_suggestions = [{ group: "time", count: 2 }];
    }
    await route.fulfill({ response, json: reply });
  });
  await pressEnter(byName(page, "時間"));
  await setYears(page, "2090");
  await expect(page.locator(".message.assistant").last()).toContainText(
    "沒有確認符合條件的資料集，但有 1 筆可能符合。",
  );
  await expect(relax(page)).toContainText("放寬條件再試：");
  await expect(relax(page).getByRole("button")).toHaveText(
    "移除「2090 年」：2 筆",
  );
});

test("an empty suggestion list asks for other words", async ({ page }) => {
  await firstSearch(page);
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    if (reply.result.search) reply.result.search.filter_suggestions = [];
    await route.fulfill({ response, json: reply });
  });
  await pressEnter(byName(page, "時間"));
  await setYears(page, "2090");
  await expect(relax(page)).toHaveCount(0);
  await expect(page.locator(".message.assistant").last()).toContainText(
    "沒有資料集符合這些條件，請換個搜尋詞再試。",
  );
});

test("the topic-only offer clears all filters in one edit", async ({
  page,
}) => {
  const first = await firstSearch(page);
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    const search = reply.result.search;
    if (search && !search.cards.length)
      search.filter_suggestions = [
        {
          group: "all",
          count: 27,
          example: {
            title: "氣候觀測",
            url: "https://data.depositar.io/dataset/climate",
            resource_formats: ["CSV"],
            temporal_coverage: { start: null, end: null, status: "absent" },
            licence: null,
            coverage_counties: [], // At sea.
          },
        },
      ];
    await route.fulfill({ response, json: reply });
  });
  await byName(page, "格式").click();
  await toolbar(page)
    .getByRole("checkbox", { name: "CSV", exact: true })
    .check();
  await apply(page);
  await pressEnter(byName(page, "時間"));
  await setYears(page, "2090");
  const button = relax(page).getByRole("button");
  await expect(button).toHaveText("只搜尋「氣候」：27 筆");
  await expect(relax(page)).toContainText("有地理範圍");
  await expect(
    relax(page).getByRole("link", { name: "氣候觀測" }),
  ).toHaveAttribute("href", "https://data.depositar.io/dataset/climate");
  const restored = await turn(page, () => button.press("Enter"));
  expect(restored.result.state.topic).toEqual(first.result.state.topic);
  expect(restored.result.state.time).toBeNull();
  expect(restored.result.state.formats).toBeNull();
  expect(restored.result.search?.cards.length).toBeGreaterThan(0);
});

test("the suggested removal uses the current chip ID on Enter", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const datasetUrl = "https://data.depositar.io/dataset/typhoon-report";
  await firstSearch(page);
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    if (reply.result.search?.cards.length === 0) {
      reply.result.state.topic = "颱風";
      reply.result.state.place = "county:10002";
      reply.result.search.parsed_conditions!.place = "county:10002";
      reply.result.search.filter_suggestions = [
        {
          group: "formats_include",
          count: 6,
          example: {
            title: "颱風觀測",
            url: datasetUrl,
            resource_formats: ["PDF"],
            temporal_coverage: {
              start: "2019",
              end: "2021",
              status: "complete",
            },
            licence: { id: "cc-by" },
          },
        },
        { group: "time", count: 2 },
      ];
    }
    await route.fulfill({ response, json: reply });
  });
  await revealFilters(page);
  await byName(page, "格式").click();
  await toolbar(page)
    .getByRole("checkbox", { name: "CSV", exact: true })
    .check();
  await apply(page);
  await expect(byName(page, "修改條件：CSV")).toBeVisible();
  await revealFilters(page);
  await pressEnter(byName(page, "時間"));
  const empty = await setYears(page, "2090");
  const buttons = relax(page).getByRole("button");
  await expect(buttons).toHaveText([
    "移除「CSV」：6 筆",
    "移除「2090 年」：2 筆",
  ]);
  const remove = relax(page).getByRole("button", {
    name: "移除「CSV」：6 筆",
  });
  await expect(remove).toBeEnabled();
  const link = relax(page).getByRole("link", { name: "颱風觀測" });
  await expect(link).toHaveAttribute("href", datasetUrl);
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(relax(page)).toContainText("PDF、2019～2021 年");
  const [button, title] = await Promise.all([
    remove.boundingBox(),
    link.boundingBox(),
  ]);
  expect(title!.y).toBeGreaterThanOrEqual(button!.y + button!.height);
  expect(title!.height).toBeGreaterThanOrEqual(24);
  expect(title!.width).toBeGreaterThanOrEqual(24);
  expect(title!.x + title!.width).toBeLessThanOrEqual(390);
  const sent = page.waitForRequest(
    (request) =>
      request.method() === "POST" && request.url().endsWith("/api/turn"),
  );
  await turn(page, () => remove.press("Enter"));
  expect((await sent).postDataJSON().edit).toEqual({
    op: "remove",
    id: empty.condition_editor?.ids.formats_include,
  });
});

test("a month can be removed however the server writes it", async ({
  page,
}) => {
  await firstSearch(page);
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    reply.result.state.time = { start: "2024-2", end: "2024-2" };
    const applied = reply.result.search?.applied_conditions;
    if (applied?.time)
      Object.assign(applied.time, { start: "2024-02-01", end: "2024-02-29" });
    await route.fulfill({ response, json: reply });
  });
  await byName(page, "時間").click();
  await setYears(page, "2024");
  await expect(byName(page, "移除條件：2024 年 2 月")).toBeVisible();
});

test("the time editor keeps the month of a question", async ({ page }) => {
  await firstSearch(page, "找氣候資料，2024年2月");
  const start = toolbar(page).getByLabel("起始年份");
  const end = toolbar(page).getByLabel("結束年份");
  await pressEnter(byName(page, "修改條件：2024 年 2 月"));
  for (const bound of [start, end]) {
    await expect(bound).toHaveValue("2024-02");
    await expect(bound.locator("option:checked")).toHaveText("2024 年 2 月");
  }
  await capture(page, "month-editor", toolbar(page));

  await end.selectOption("2025");
  let changed = await apply(page);
  expect(changed.result.state.time).toEqual({
    start: "2024-02",
    end: "2025-12",
  });
  await pressEnter(byName(page, "修改條件：2024 年 2 月～2025 年 12 月"));

  // Whoever wants the whole year chooses it, as in a new filter.
  await start.selectOption("2024");
  changed = await apply(page);
  expectTime(changed, "2024", "2025");
  await pressEnter(byName(page, "修改條件：2024～2025 年"));
  const labels = await start.locator("option").allTextContents();
  expect(labels.slice(1).every((label) => /^\d{4}$/.test(label))).toBe(true);
});

test("area preference stays removable without becoming a filter", async ({
  page,
}) => {
  const first = await firstSearch(page, "找宜蘭縣的海岸侵蝕");
  const key = `prefer:${10002}`;
  const label = "宜蘭縣優先";
  expect(first.result.search?.applied_conditions?.place).toBe(key);
  expect(first.result.search?.parsed_conditions?.place).toBeNull();
  expect(
    first.result.search?.cards.every(
      (card) => card.condition_status === "not_checked",
    ),
  ).toBe(true);
  await expect(byName(page, `移除條件：${label}`)).toBeVisible();
  await expect(relax(page)).toHaveCount(0);
  const download = page.waitForEvent("download");
  await page.locator(".result-export > summary").last().click();
  await page.getByRole("button", { name: "下載清單（JSON）" }).last().click();
  const saved = JSON.parse(
    await readFile(await (await download).path(), "utf8"),
  );
  expect(saved.metadata.state.place).toBe(key);
  // A preference filters nothing.
  expect(saved.metadata.applied_conditions).toBeNull();

  await byName(page, "時間").click();
  const second = await setYears(page, "2090");
  expect(second.result.state.place).toBe(key);

  const remove = byName(page, `移除條件：${label}`);
  await expect(remove).toBeEnabled();
  const third = await turn(page, () => remove.press("Enter"));
  expect(third.result.state.place).toBeUndefined();
  await expect(remove).toHaveCount(0);
  expectTime(third, "2090");
});

function expectTime(reply: Reply, first: string, last = first) {
  expect(reply.result.state.time).toEqual({
    start: `${first}-01-01`,
    end: `${last}-12-31`,
  });
  expect(reply.result.search?.applied_conditions?.time).toMatchObject({
    ...reply.result.state.time!,
  });
}

function expectFormats(reply: Reply, include: string[], exclude: string[]) {
  const formats =
    include.length || exclude.length ? { mode: "any", include, exclude } : null;
  expect(reply.result.state.formats).toEqual(formats);
  if (formats)
    expect(reply.result.search?.applied_conditions?.formats).toEqual(formats);
  else
    expect(reply.result.search?.applied_conditions?.formats ?? null).toBeNull();
}

const languageViewports = [
  { name: "desktop", width: 1440, height: 1000 },
  { name: "390px", width: 390, height: 844 },
];

for (const { name, ...viewport } of languageViewports)
  test(`the year fields accept years before 1900 on ${name}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await firstSearch(page);
    await revealFilters(page);
    await byName(page, "時間").click();
    const years = toolbar(page).getByLabel("起始年份").locator("option");
    await expect(years.last()).toHaveText("1600");
    expectTime(await setYears(page, "1624", "1662"), "1624", "1662");
    await expect(byName(page, "修改條件：1624～1662 年")).toBeVisible();
  });

for (const { name, width, height } of languageViewports) {
  test(`built language evidence reaches the condition chip and cards at ${name}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height });
    const reply = await firstSearch(page, "找中文的水質資料");
    expect(reply.result.search?.applied_conditions?.language?.include).toEqual([
      "zho",
    ]);
    const cards = reply.result.search?.cards ?? [];
    const inferred = cards.find((card) => card.title === "河川水質監測紀錄");
    expect(inferred).toMatchObject({
      inferred_language: "zho",
      condition_status: "match",
      condition_parts: { language: "match" },
    });
    await expect(byName(page, "修改條件：語言 中文（含推測）")).toBeVisible();
    const card = (title: string) =>
      page.locator(".result-card").filter({ has: page.getByText(title) });
    for (const [title, label] of [
      ["河川水質監測紀錄", "中文（推測）"],
      ["湖泊水質採樣紀錄", "中文"],
    ]) {
      await openDetails(card(title));
      await expect(
        card(title).locator("dd").getByText(label, { exact: true }),
      ).toBeVisible();
    }
    await expect(card("海岸水質觀測紀錄")).toHaveCount(0);
    await expect(card("Station 42")).toBeHidden();
    await page.locator(".more-results-toggle").click();
    await expect(card("Station 42").locator(".unknown")).toHaveText(
      "資料沒有標示語言。",
    );
    await page.screenshot({
      path: `${output}/applied-language-${name}.png`,
      fullPage: true,
    });
  });
}

test("a typed language becomes a condition of the current search", async ({
  page,
}) => {
  await firstSearch(page, "水質資料");
  const reply = await followUp(page, "只要英文資料");
  expect(reply.result.search?.applied_conditions?.language?.include).toEqual([
    "eng",
  ]);
  await expect(byName(page, "修改條件：語言 英文（含推測）")).toBeVisible();
});

test("language exclusion names a different inferred language", async ({
  page,
}) => {
  await firstSearch(page, "水質資料");
  await openList(page, "語言");
  await toolbar(page)
    .getByRole("combobox", { name: "語言條件" })
    .selectOption("exclude");
  await toolbar(page)
    .getByRole("checkbox", { name: /^中文 / })
    .check();
  const reply = await apply(page);
  expect(reply.result.search?.applied_conditions?.language?.exclude).toEqual([
    "zho",
  ]);
  await expect(
    byName(page, "修改條件：排除語言 中文（含推測：英文）"),
  ).toBeVisible();
});

test("catalog languages use the same labels on cards and facet options", async ({
  page,
}) => {
  const labels = {
    zho: "中文",
    eng: "英文",
    jpn: "日文",
    tgl: "他加祿語",
    nld: "荷蘭文",
    nan: "閩南語",
    cmn: "華語",
    deu: "德文",
    spa: "西班牙文",
    ind: "印尼文",
    vie: "越南文",
    nut: "儂語",
    lha: "拉哈語",
    qaa: "qaa",
    bad_code: "bad_code",
  };
  const title = "海岸水質觀測紀錄";
  await page.route(
    "**/api/turn",
    async (route) => {
      const response = await route.fetch();
      const reply: Reply = await response.json();
      const search = reply.result.search!;
      const codes = Object.keys(labels);
      search.cards.find((card) => card.title === title)!.language = codes;
      search.facets = {
        ...search.facets,
        language: codes.map((value) => ({ value, count: 1 })),
      };
      await route.fulfill({ response, json: reply });
    },
    { times: 1 },
  );

  await firstSearch(page, "水質資料");
  const card = page
    .locator(".result-card")
    .filter({ has: page.getByRole("heading", { name: title }) });
  await openDetails(card);
  await expect(
    card.getByText(Object.values(labels).join("、"), { exact: true }),
  ).toBeVisible();

  await openList(page, "語言");
  const menu = toolbar(page).getByRole("group", { name: "要包含的語言" });
  for (const label of Object.values(labels)) {
    await expect(
      menu.getByRole("checkbox", { name: `${label} 1 筆`, exact: true }),
    ).toBeVisible();
  }
  // The box looks for what people read, not for the code behind it.
  const box = toolbar(page).getByRole("searchbox");
  await box.fill("荷蘭");
  await expect(menu.getByRole("checkbox")).toHaveCount(1);
  await menu
    .getByRole("checkbox", { name: "荷蘭文 1 筆", exact: true })
    .check();
  const result = await apply(page);
  expect(result.result.state.language?.include).toEqual(["nld"]);
  await expect(byName(page, "修改條件：語言 荷蘭文")).toBeVisible();
});

for (const { name, width, height } of languageViewports) {
  test(`cards show published and inferred languages at ${name}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height });
    const reply = await firstSearch(page, "水質資料");
    const card = (title: string) =>
      page
        .locator(".result-card")
        .filter({ has: page.getByRole("heading", { name: title }) });
    for (const [title, label] of [
      ["河川水質監測紀錄", "中文（推測）"],
      ["湖泊水質採樣紀錄", "中文"],
      ["海岸水質觀測紀錄", "英文、荷蘭文"],
      ["River water observations", "英文（推測）"],
    ]) {
      await openDetails(card(title));
      await expect(
        card(title).locator("dd").getByText(label, { exact: true }),
      ).toBeVisible();
    }
    const unknown = reply.result.search?.cards.find(
      ({ title }) => title === "Station 42",
    );
    expect(unknown).toBeDefined();
    expect(unknown).not.toHaveProperty("language");
    expect(unknown).not.toHaveProperty("inferred_language");
    await openDetails(card("Station 42"));
    await expect(
      card("Station 42").getByText("語言", { exact: true }),
    ).toHaveCount(0);
    await page.screenshot({
      path: `${output}/card-language-${name}.png`,
      fullPage: true,
    });
  });
}

test("load more submits one structured search and exports the expanded list", async ({
  page,
}) => {
  const firstRequest = page.waitForRequest("**/api/turn");
  const first = await firstSearch(page, "氣候觀測樣本");
  expect((await firstRequest).postDataJSON().top_k).toBe(10);
  await expect(page.getByLabel("結果數")).toHaveCount(0);
  const more = page.getByRole("button", { name: "看更多結果" });
  const cards = page.locator(".results").last().locator(".result-card");
  await expect(cards).toHaveCount(10);
  await expect(more).toBeEnabled();

  const turns: unknown[] = [];
  let release!: () => void;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/turn", async (route) => {
    turns.push(route.request().postDataJSON());
    await held;
    await route.continue();
  });

  const expanded = await turn(page, async () => {
    try {
      await more.evaluate((button: HTMLButtonElement) => {
        button.click();
        button.click();
      });
      await expect(more).toBeDisabled();
      await expect(cards).toHaveCount(10);
      await expect(page.getByText("已載入更多結果")).toHaveCount(0);
      await expect(page.locator(".message.user")).toHaveCount(1);
    } finally {
      release();
    }
  });
  expect(expanded.result.state).toEqual(first.result.state);
  await expect(cards).toHaveCount(20);
  await expect(more).toHaveCount(0);
  await expect(page.locator(".previous-results")).toHaveCount(0);
  expect(turns).toEqual([
    {
      edit: { op: "repeat" },
      top_k: 20,
      version: first.version,
      locale: "zh-TW",
      timezone: expect.any(String),
    },
  ]);

  const downloaded = page.waitForEvent("download");
  await page.locator(".result-export > summary").click();
  await page.getByRole("button", { name: "下載清單（JSON）" }).click();
  const saved = JSON.parse(
    await readFile(await (await downloaded).path(), "utf8"),
  );
  expect(saved.metadata).toMatchObject({
    turn_version: expanded.version,
    requested_top_k: 20,
  });
  expect(
    saved.items.map((item: { dataset_id: string }) => item.dataset_id),
  ).toEqual(expanded.result.search!.cards.map((card) => card.dataset_id));
  await page.unroute("**/api/turn");
  const nextRequest = page.waitForRequest("**/api/turn");
  await followUp(page, "只要 CSV");
  expect((await nextRequest).postDataJSON().top_k).toBe(10);
  await expect(page.locator(".previous-results > summary")).toHaveText(
    `先前的結果（${expanded.result.search!.relevant_count} 筆相關資料集）▾`,
  );
  await followUp(page, "顯示更多結果");
  await expect(page.locator(".message.user").last()).toHaveText(
    "你的搜尋顯示更多結果修改",
  );
});

test("a different follow-up keeps the earlier search results available", async ({
  page,
}) => {
  const first = await firstSearch(page, "氣候觀測樣本");
  await followUp(page, "只要 CSV");

  const earlier = page.locator(".previous-results");
  const summary = earlier.locator(":scope > summary");
  const caption = `先前的結果（${first.result.search!.relevant_count} 筆相關資料集）▾`;
  await expect(summary).toHaveText(caption);
  const cards = earlier.locator(".result-card");
  await expect(cards.first()).toBeHidden();
  await summary.click();
  await expect(cards).toHaveCount(10);
  await expect(cards.first()).toBeVisible();

  await (await openRest(page)).click();
  await expect(page.getByText("已載入更多結果", { exact: true })).toBeVisible();
  await expect(summary).toHaveText(caption);
  await expect(cards.first()).toBeVisible();
});

test("load more belongs only to a full latest default search", async ({
  page,
}) => {
  const more = page.getByRole("button", { name: "看更多結果" });
  await firstSearch(page, "氣候");
  await expect(page.locator(".result-count")).toHaveText("5");
  await expect(more).toHaveCount(0);

  await firstSearch(page, "氣候觀測樣本");
  await expect(more).toBeVisible();
  const next = await followUp(page, "只要附近的資料");
  expect(next.result.status).toBe("ok");
  await expect(page.locator(".clarification")).toHaveCount(0);
  await expect(more).toHaveCount(1);
  await expect(
    page.locator(".results").last().getByRole("button", {
      name: "看更多結果",
    }),
  ).toBeVisible();
});

test("load more is offered once when an expanded search still returns ten", async ({
  page,
}) => {
  await firstSearch(page, "氣候觀測樣本");
  const more = page.getByRole("button", { name: "看更多結果" });
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    const search = reply.result.search!;
    search.cards = search.cards.slice(0, 10);
    search.relevant_count = 10;
    await route.fulfill({ response, json: reply });
  });
  const expanded = await turn(page, () => more.click());
  await expect(page.locator(".result-count").last()).toHaveText(
    String(expanded.result.search!.relevant_count),
  );
  await expect(more).toHaveCount(0);
});

test("a refused filter stays editable and waits before retrying", async ({
  page,
}) => {
  await pauseClock(page);
  await firstSearch(page);
  const edits: ConditionEdit[] = [];
  await page.route("**/api/turn", (route) => {
    edits.push(route.request().postDataJSON().edit);
    return edits.length > 1
      ? route.continue()
      : route.fulfill({
          status: 429,
          headers: { "Retry-After": "80" },
          json: { error: { code: "rate_limited" } },
        });
  });
  await openList(page, "時間");
  const form = toolbar(page).getByRole("form");
  await form.getByLabel("起始年份").selectOption("2024");
  const applyButton = byName(page, "套用並搜尋");
  await applyButton.click();
  const retry = form.getByRole("button", { name: "重試這次搜尋" });
  await expect(form.locator(".retry-countdown")).toContainText("80");
  const alert = form.getByRole("alert");
  await expect(alert).toHaveText("短時間內的搜尋太多。80 秒後可以重試。");
  await expect(alert.locator(".sr-only")).toHaveText("80 秒後可以重試。");
  for (const button of [retry, applyButton]) {
    await expect(button).toBeDisabled();
    await expect(button).toHaveAccessibleDescription(/秒後可以重試。$/);
  }
  await expect(page.locator(".message.user")).toHaveCount(1);
  await page.clock.runFor(79_000);
  await expect(form.locator(".retry-countdown")).toContainText("1");
  await expect(applyButton).toBeDisabled();
  await expect(retry).toBeDisabled();
  expect(edits).toHaveLength(1);
  await page.clock.runFor(1000);
  await expect(alert).toHaveText("短時間內的搜尋太多。");
  for (const button of [retry, applyButton]) {
    await expect(button).toBeEnabled();
    await expect(button).toHaveAccessibleDescription("");
  }
  await retry.click();
  await expect(form).toHaveCount(0);
  expect(edits).toEqual([edits[0], edits[0]]);
  await expect(page.locator(".message.user")).toHaveCount(2);
});

for (const move of [false, true]) {
  test(`a rejected year stays editable, focus moved: ${String(move)}`, async ({
    page,
  }) => {
    await firstSearch(page);
    const gate = Promise.withResolvers<void>();
    await page.route("**/api/turn", async (route) => {
      await gate.promise;
      await route.fulfill({
        status: 422,
        json: { error: { code: "invalid_condition_edit" } },
      });
    });
    await openList(page, "時間");
    const form = toolbar(page).getByRole("form");
    const year = form.getByLabel("起始年份");
    await year.selectOption("2024");
    const sent = page.waitForRequest("**/api/turn");
    await byName(page, "套用並搜尋").press("Enter");
    await sent;
    const box = page.getByRole("textbox", { name: "搜尋或追問" });
    if (move) await box.focus();
    gate.resolve();
    const error = form.getByRole("alert");
    await expect(error).toContainText("無法套用這項條件");
    await expect(year).toHaveValue("2024");
    await expect(move ? box : error).toBeFocused();
    await expect(page.locator(".state-notice")).toHaveCount(0);
    await year.selectOption("2023");
    await expect(error).toHaveCount(0);
    await page.unroute("**/api/turn");
    await apply(page);
    await expect(form).toHaveCount(0);
  });
}

test("a challenged condition edit keeps the result and selected years until re-verification", async ({
  page,
}) => {
  const visits: string[] = [];
  await serveAccess(page, anonymousAccess);
  await page.route("**/verify", (route) => {
    visits.push("/verify");
    return route.fulfill({ status: 302, headers: { Location: "/" } });
  });
  const sends: object[] = [];
  await page.route("**/api/turn", (route) => {
    const sent = route.request().postDataJSON();
    sends.push(sent);
    return sent.edit
      ? route.fulfill({
          status: 403,
          json: { error: { code: "challenge_required" } },
        })
      : route.continue();
  });

  await page.clock.install();
  await firstSearch(page);
  const result = page.locator(".result-card").first();
  const title = await result.locator("h3").innerText();
  await byName(page, "時間").click();
  const start = toolbar(page).getByLabel("起始年份");
  const end = toolbar(page).getByLabel("結束年份");
  await start.selectOption("2024");
  await end.selectOption("2024");
  await byName(page, "套用並搜尋").click();
  const alert = page.locator(".access-unavailable");
  await expect(alert).toContainText("條件維持原樣，剛才的變更沒有套用。");
  await expect(alert).toContainText("請重新完成瀏覽器驗證，才能開始新搜尋");
  await expect(start).toHaveValue("2024");
  await expect(end).toHaveValue("2024");
  await expect(result).toContainText(title);
  await expect(page).toHaveURL(/\/$/);
  await page.clock.runFor(2000);
  await page.screenshot({
    path: `${output}/verification-condition-edit.png`,
    fullPage: true,
  });
  expect(visits).toEqual([]);
  await alert.getByRole("button", { name: "重新驗證", exact: true }).click();
  await expect.poll(() => visits).toEqual(["/verify"]);
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
  await expect(result).toHaveCount(0);
  expect(sends).toHaveLength(2);
});

test("condition tools edit and rerun the committed search through both HTTP APIs", async ({
  page,
}) => {
  await firstSearch(page);
  await pressEnter(byName(page, "時間"));
  await expect(toolbar(page).getByLabel("起始年份")).toBeFocused();
  const empty = await setYears(page, "2090");
  expectTime(empty, "2090");
  expect(empty.result.search?.cards).toHaveLength(0);

  let removal: ConditionEdit | undefined;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/turn")
      removal = request.postDataJSON().edit;
  });
  const unlimited = byName(page, "移除條件：2090 年");
  await expect(unlimited).toBeEnabled();
  const relaxed = await turn(page, () => unlimited.press("Enter"));
  expect(removal).toEqual({
    op: "remove",
    id: empty.condition_editor?.ids.time,
  });
  expect(relaxed.result.state.time).toBeNull();
  expect(relaxed.result.search?.cards.length).toBeGreaterThan(0);
  await expect(relax(page)).toHaveCount(0);

  await byName(page, "時間").click();
  expectTime(await setYears(page, "2024"), "2024");
  await pressEnter(byName(page, "修改條件：2024 年"));
  await expect(toolbar(page).getByLabel("結束年份")).toHaveValue("2024");
  expectTime(await setYears(page, "2023"), "2023");

  await byName(page, "格式").click();
  await toolbar(page)
    .getByRole("checkbox", { name: "CSV", exact: true })
    .check();
  expectFormats(await apply(page), ["CSV"], []);

  const csv = byName(page, "修改條件：CSV");
  await pressEnter(csv);
  await expect(toolbar(page).getByLabel("格式條件")).toBeFocused();
  await expect(toolbar(page).getByLabel("符合方式")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(csv).toBeFocused();
  await csv.press("Enter");
  await toolbar(page)
    .getByRole("checkbox", { name: "CSV", exact: true })
    .uncheck();
  await toolbar(page)
    .getByRole("checkbox", { name: "JSON", exact: true })
    .check();
  expectFormats(await apply(page), ["JSON"], []);

  await byName(page, "修改條件：JSON").click();
  await toolbar(page)
    .getByRole("combobox", { name: /^格式條件/ })
    .selectOption("exclude");
  await toolbar(page)
    .getByRole("checkbox", { name: "PDF", exact: true })
    .check();
  expectFormats(await apply(page), ["JSON"], ["PDF"]);
  await pressEnter(byName(page, "修改條件：不含 PDF"));
  await toolbar(page)
    .getByRole("checkbox", { name: "PDF", exact: true })
    .uncheck();
  await toolbar(page)
    .getByRole("checkbox", { name: "ZIP", exact: true })
    .check();
  expectFormats(await apply(page), ["JSON"], ["ZIP"]);

  await byName(page, "修改條件：JSON").focus();
  await page.keyboard.press("Tab");
  const remove = byName(page, "移除條件：JSON");
  await expect(remove).toBeFocused();
  const removed = await turn(page, () => remove.press("Enter"));
  expectFormats(removed, [], ["ZIP"]);
  expectTime(removed, "2023");
  expect(removed.result.state.topic).toBe("氣候");
});

for (const operation of ["remove", "update"] as const) {
  test(`automatically retries a disconnected ${operation} and recovers its committed result`, async ({
    page,
  }) => {
    await firstSearch(page);
    await byName(page, "時間").click();
    const previous = await setYears(page, "2024");
    const firstId = previous.condition_editor?.ids.time;

    const attempts: string[] = [];
    const lookups: string[] = [];
    let committedTools: Reply["condition_editor"];
    page.on("request", (request) => {
      if (
        new URL(request.url()).pathname === "/api/session" &&
        request.method() === "GET"
      ) {
        lookups.push(request.headers()["x-search-turn"]);
      }
    });
    await page.route("**/api/turn", async (route) => {
      const request = route.request();
      const body = request.postDataJSON();
      expect(body.edit).toMatchObject({ op: operation, id: firstId });
      const attempt = request.headers()["x-search-turn"];
      attempts.push(attempt);
      if (attempts.length === 1) return route.abort("connectionreset");
      expect(lookups).toEqual([attempt.slice(3)]);
      expect(body.version).toBe(previous.version);
      const committed = await route.fetch();
      expect(committed.ok()).toBe(true);
      const saved: Reply = await committed.json();
      committedTools = saved.condition_editor;
      const repeated = await route.fetch();
      expect(repeated.status()).toBe(409);
      return route.fulfill({ response: repeated });
    });

    const reconciliation = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/session" &&
        response.request().method() === "GET" &&
        response.status() === 200,
    );
    if (operation === "remove") {
      await pressEnter(byName(page, "移除條件：2024 年"));
    } else {
      await pressEnter(byName(page, "修改條件：2024 年"));
      await toolbar(page).getByLabel("起始年份").selectOption("2023");
      await toolbar(page).getByLabel("結束年份").selectOption("2023");
      await pressEnter(byName(page, "套用並搜尋"));
    }
    const recovered = await reconciliation;
    const reply: Reply = await recovered.json();
    expect(reply.condition_editor).toEqual(committedTools);
    expect(reply.version).toBe(previous.version + 1);
    if (operation === "remove") {
      expect(reply.result.state.time).toBeNull();
      await expect(byName(page, "移除條件：2024 年")).toHaveCount(0);
    } else {
      expectTime(reply, "2023");
      await expect(byName(page, "修改條件：2023 年")).toBeVisible();
    }
    await expect(activeAlert(page)).toHaveCount(0);
    await composerReady(page);
    expect(attempts[0]).toMatch(/^v2:2:[a-f0-9]{32}$/);
    expect(attempts).toEqual([attempts[0], attempts[0]]);
    expect(lookups).toEqual(attempts.map((attempt) => attempt.slice(3)));
  });
}

test("a year added after resizing keeps the CSV search", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await firstSearch(page);
  await openList(page, "格式");
  await toolbar(page)
    .getByRole("checkbox", { name: "CSV", exact: true })
    .check();
  const csv = await apply(page);
  await expect(byName(page, "套用並搜尋")).toBeHidden();
  await expect(byName(page, "修改條件：CSV")).toBeVisible();

  await page.setViewportSize({ width: 390, height: 900 });
  await openList(page, "時間");
  const sent = page.waitForRequest(
    (request) =>
      request.method() === "POST" && request.url().endsWith("/api/turn"),
  );
  const result = await setYears(page, "2024");
  const body = (await sent).postDataJSON();
  expect(body.version).toBe(csv.version);
  expect(body.edit).toEqual({
    op: "add",
    value: { group: "time", start_year: 2024, end_year: 2024 },
  });
  expectTime(result, "2024");
  expectFormats(result, ["CSV"], []);
  await revealFilters(page);
  await expect(byName(page, "修改條件：CSV")).toBeVisible();
  await expect(byName(page, "移除條件：2024 年")).toBeVisible();
});

test("the toolbar combines flat format groups with one ordered time interval", async ({
  page,
}) => {
  await firstSearch(page);
  await byName(page, "時間").click();
  await expect(byName(page, "套用並搜尋")).toBeDisabled();
  await expect(toolbar(page).getByRole("combobox")).toHaveCount(2);
  await expect(toolbar(page).getByRole("checkbox")).toHaveCount(0);
  await toolbar(page).getByLabel("起始年份").selectOption("2024");
  await expect(
    toolbar(page).getByLabel("結束年份").getByRole("option", { name: "2023" }),
  ).toHaveAttribute("disabled", "");
  expectTime(await setYears(page, "2024"), "2024");
  await byName(page, "格式").click();
  for (const name of ["CSV", "JSON"])
    await toolbar(page).getByRole("checkbox", { name, exact: true }).check();
  const result = await apply(page);
  expectTime(result, "2024");
  expectFormats(result, ["CSV", "JSON"], []);
  const applied = page.getByRole("group", { name: "這次的搜尋條件" }).last();
  await expect(
    applied.getByRole("button", { name: "修改條件：2024 年" }),
  ).toBeVisible();
  await expect(byName(page, "修改條件：CSV 或 JSON")).toBeVisible();
  await byName(page, "修改條件：2024 年").click();
  await expect(toolbar(page).getByRole("form")).toHaveAccessibleName("時間");
  await expect(toolbar(page).getByLabel("起始年份")).toHaveValue("2024");
  await byName(page, "修改條件：CSV 或 JSON").click();
  await expect(toolbar(page).getByLabel("起始年份")).toHaveCount(0);
  await toolbar(page)
    .getByRole("combobox", { name: /^格式條件/ })
    .selectOption("exclude");
  await expect(
    toolbar(page).getByRole("checkbox", { name: "CSV", exact: true }),
  ).toHaveCount(0);
});

test("years of a mixed period and format request are named as unapplied", async ({
  page,
}) => {
  await firstSearch(page);
  const combined = await followUp(
    page,
    "同時查 2023 年的 PDF 和 2024 年的 CSV",
  );
  expect(combined.result.state.time).toBeNull();
  expectFormats(combined, ["PDF", "CSV"], []);
  expect(combined.result.search?.cards.length).toBeGreaterThan(0);
  const latest = page.locator(".results").last();
  await expect(latest.locator(".condition-caption")).toHaveText(
    "未套用：2023 年、2024 年",
  );
  await expect(latest.getByRole("button", { name: /^只看 20/ })).toHaveCount(0);
});

test("an excluded year is named beside the searched range", async ({
  page,
}) => {
  await firstSearch(page);
  await byName(page, "格式").click();
  for (const name of ["CSV", "JSON"])
    await toolbar(page).getByRole("checkbox", { name, exact: true }).check();
  await apply(page);
  await byName(page, "修改條件：CSV 或 JSON").click();
  await toolbar(page)
    .getByRole("combobox", { name: /^格式條件/ })
    .selectOption("exclude");
  await toolbar(page)
    .getByRole("checkbox", { name: "PDF", exact: true })
    .check();
  await apply(page);
  const result = await followUp(page, "2000–2010 但不要 2009");
  expect(result.result.search?.applied_conditions?.time).toMatchObject({
    start: "2000-01-01",
    end: "2010-12-31",
  });
  expectFormats(result, ["CSV", "JSON"], ["PDF"]);
  await expect(
    page.locator(".results").last().locator(".condition-caption"),
  ).toHaveText("未套用：排除2009");
  await expect(byName(page, "修改條件：2000～2010 年")).toBeVisible();
  await expect(byName(page, "修改條件：CSV 或 JSON")).toBeVisible();
  await expect(byName(page, "修改條件：不含 PDF")).toBeVisible();
  await capture(page, "year-exclusion", page.locator(".results").last());
});

async function capture(page: Page, name: string, region: Locator) {
  await page.evaluate(() => document.fonts.ready);
  await region.screenshot({
    path: `${output}/conditions-${name}.png`,
    animations: "disabled",
  });
}

for (const [device, viewport] of Object.entries({
  desktop: { width: 1280, height: 900 },
  mobile: { width: 360, height: 800 },
})) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`condition tools and zero-result suggestions on ${device} in ${colorScheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme });
      await page.route("**/api/turn", async (route) => {
        const response = await route.fetch();
        const reply: Reply = await response.json();
        const { search, state } = reply.result;
        if (search && !search.cards.length)
          search.filter_suggestions = [{ group: "time", count: 2 }];
        if (device === "mobile") state.topic = "臺灣各測站氣候變遷歷年觀測資料";
        await route.fulfill({ response, json: reply });
      });
      await firstSearch(page);
      const showFilters = async () => {
        if (device === "mobile") {
          await expect(byName(page, "格式")).toBeHidden();
          await revealFilters(page);
          await expect(filterToggle(page)).toHaveAttribute(
            "aria-expanded",
            "true",
          );
        }
      };
      await showFilters();
      await byName(page, "格式").click();
      await toolbar(page)
        .getByRole("checkbox", { name: "CSV", exact: true })
        .check();
      await apply(page);
      await expect(byName(page, "移除條件：CSV")).toBeVisible();
      const prefix = `${device}-${colorScheme}`;
      // Capture the resting toolbar. The field focus ring is checked below.
      await toolbar(page).evaluate((element) =>
        (element as HTMLElement).blur(),
      );
      await capture(page, `${prefix}-results`, page.locator(".results").last());
      await showFilters();
      await pressEnter(byName(page, "時間"));
      await setYears(page, "2090");
      await expect(page.locator(".message.assistant").last()).toContainText(
        "沒有資料集符合這些條件。",
      );
      await expect(relax(page)).toBeVisible();
      if (device === "mobile") {
        const metrics = await toolbar(page)
          .locator(".condition-row")
          .evaluate((row) => ({
            scrollWidth: row.scrollWidth,
            clientWidth: row.clientWidth,
            wrapped: Array.from(
              row.querySelectorAll(".condition-control"),
            ).some(
              (chip) =>
                chip.getBoundingClientRect().top >=
                row.querySelector(".search-topic")!.getBoundingClientRect()
                  .bottom,
            ),
            removeTargets: Array.from(
              row.querySelectorAll(".condition-remove"),
              (button) => {
                const { width, height } = button.getBoundingClientRect();
                return Math.min(width, height);
              },
            ),
          }));
        expect(metrics.scrollWidth).toBe(metrics.clientWidth);
        expect(metrics.wrapped).toBe(true);
        expect(metrics.removeTargets).toHaveLength(2);
        expect(metrics.removeTargets.every((size) => size >= 44)).toBe(true);
        await capture(page, `${prefix}-wrapped`, toolbar(page));
      }
      await pressEnter(byName(page, "修改條件：2090 年"));
      const editor = toolbar(page).getByRole("form");
      const start = editor.getByLabel("起始年份");
      await expect(start).toBeFocused();
      await expect(start).toHaveCSS("outline-width", "2px");
      await expect(editor.getByLabel("結束年份")).toHaveCSS(
        "outline-style",
        "none",
      );
      await expect(editor).toHaveCSS("outline-style", "none");
      await expect(editor).toHaveCSS("border-width", "1px");
      await expect(editor).toHaveCSS("box-shadow", "none");
      for (const label of await editor.locator("label").all())
        await expect(label).toHaveCSS("column-gap", "8px");
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(viewport.width);
      const audit = await new AxeBuilder({ page })
        .include(".results:last-of-type")
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
        .analyze();
      expect(audit.violations).toEqual([]);
      await capture(page, `${prefix}-empty`, page.locator(".results").last());
    });
  }
}

test("a second publisher adds its 2024 dataset without clearing the first", async ({
  page,
}) => {
  await firstSearch(page, "樣本觀測");
  await byName(page, "時間").click();
  expectTime(await setYears(page, "2024"), "2024");
  await openList(page, "發布者");
  const options = toolbar(page).getByRole("checkbox");
  await toolbar(page)
    .getByRole("checkbox", {
      name: "測試氣候中心 2 筆",
      exact: true,
    })
    .check();
  const first = await apply(page);
  expect(first.result.search?.cards).toHaveLength(2);
  await byName(page, "修改條件：發布者 測試氣候中心").click();
  await expect(options).toHaveCount(2);
  await expect(toolbar(page).locator(".facet-count")).toHaveCount(0);
  await expect(
    toolbar(page).getByRole("checkbox", {
      name: "測試氣候中心",
      exact: true,
    }),
  ).toBeChecked();
  await toolbar(page)
    .getByRole("checkbox", {
      name: "觀測研究室",
      exact: true,
    })
    .check();
  const both = await apply(page);
  expectTime(both, "2024");
  expect(both.result.search?.applied_conditions?.publisher?.include).toEqual([
    "測試氣候中心",
    "觀測研究室",
  ]);
  expect(both.result.search?.cards).toHaveLength(3);
});

test("a format can already be added from the site's list", async ({ page }) => {
  await firstSearch(page, "樣本觀測");
  await byName(page, "格式").click();
  await toolbar(page)
    .getByRole("checkbox", { name: "TIFF", exact: true })
    .check();
  const first = await apply(page);
  expect(first.result.search?.cards).toHaveLength(3);
  // The label of the format stands in place of the button.
  await expect(byName(page, "格式")).toHaveCount(0);
  await byName(page, "修改條件：TIFF").click();
  await toolbar(page)
    .getByRole("checkbox", { name: "CSV", exact: true })
    .check();
  const both = await apply(page);
  expectFormats(both, ["TIFF", "CSV"], []);
  expect(both.result.search?.cards).toHaveLength(4);
});

test("catalog filters show exact counts and combine with time and format", async ({
  page,
}) => {
  await firstSearch(page, "樣本觀測");

  await openList(page, "發布者");
  await expect(toolbar(page).getByRole("checkbox")).toHaveCount(3);
  await toolbar(page)
    .getByRole("checkbox", { name: "測試氣候中心 2 筆" })
    .check();
  const publisher = await apply(page);
  expect(publisher.result.search?.cards).toHaveLength(2);
  expect(publisher.result.search?.facets?.publisher).toEqual([
    { value: "測試氣候中心", count: 2 },
  ]);

  await byName(page, "格式").click();
  await expect(
    toolbar(page).getByRole("checkbox", { name: /^(PNG|DOCX|HEIC)$/ }),
  ).toHaveCount(3);
  await toolbar(page)
    .getByRole("checkbox", { name: "TIFF", exact: true })
    .check();
  expectFormats(await apply(page), ["TIFF"], []);
  await byName(page, "時間").click();
  expectTime(await setYears(page, "2024"), "2024");

  await openList(page, "資料類型");
  await toolbar(page)
    .getByRole("combobox", { name: "資料類型條件" })
    .selectOption("exclude");
  await toolbar(page).getByRole("checkbox", { name: "科學資料 1 筆" }).check();
  const dataType = await apply(page);
  expect(dataType.result.search?.cards).toHaveLength(1);
  expect(dataType.result.search?.facets?.data_type).toEqual([
    { value: "影像", count: 1 },
    { value: "科學資料", count: 0 },
  ]);

  await openList(page, "語言");
  await toolbar(page).getByRole("checkbox", { name: "英文 1 筆" }).check();
  const english = await apply(page);
  expectTime(english, "2024");
  expectFormats(english, ["TIFF"], []);
  expect(english.result.search?.applied_conditions).toMatchObject({
    publisher: { include: ["測試氣候中心"] },
    data_type: { exclude: ["科學資料"] },
    language: { include: ["英文"] },
  });
  expect(english.result.search?.cards).toHaveLength(1);
  await expect(byName(page, "修改條件：語言 英文")).toBeVisible();
  await expect(byName(page, "修改條件：排除資料類型 科學資料")).toBeVisible();

  await byName(page, "修改條件：排除資料類型 科學資料").click();
  const appliedValue = toolbar(page).getByRole("checkbox", {
    name: "科學資料 0 筆",
    exact: true,
  });
  await expect(appliedValue).toBeChecked();
  await appliedValue.uncheck();
  await toolbar(page).getByRole("checkbox", { name: "影像 1 筆" }).check();
  const empty = await apply(page);
  expect(empty.result.search?.cards).toHaveLength(0);
  expect(empty.result.search?.facets?.data_type).toEqual([
    { value: "影像", count: 0 },
  ]);
  const remove = byName(page, "移除條件：排除資料類型 影像");
  const restored = await turn(page, () => remove.click());
  expect(restored.result.state.data_type).toBeUndefined();
  expect(restored.result.search?.cards).toHaveLength(1);
});

test("the website server rejects a catalog value absent from the sealed vocabulary without advancing the turn", async ({
  page,
}) => {
  await firstSearch(page, "樣本觀測");
  let forged: unknown;
  await page.route("**/api/turn", async (route) => {
    const request = route.request();
    const body = request.postDataJSON();
    const headers = request.headers();
    const denied = await route.fetch({
      headers: {
        ...headers,
        "x-search-turn": headers["x-search-turn"].replace(
          /[0-9a-f]{32}$/,
          "f".repeat(32),
        ),
      },
      postData: {
        ...body,
        edit: {
          ...body.edit,
          value: { ...body.edit.value, values: ["未知機構"] },
        },
      },
    });
    expect(denied.status()).toBe(422);
    forged = await denied.json();
    const committed = await route.fetch();
    await route.fulfill({ response: committed });
  });
  await openList(page, "發布者");
  await toolbar(page)
    .getByRole("checkbox", { name: "測試氣候中心 2 筆" })
    .check();
  const result = await apply(page);
  expect(forged).toMatchObject({ error: { code: "invalid_condition_edit" } });
  expect(JSON.stringify(forged)).not.toContain("未知機構");
  expect(result.version).toBe(2);
  expect(result.result.search?.cards).toHaveLength(2);
});

for (const [field, label, value, count, operator] of [
  ["publisher", "發布者", "測試氣候中心", 2, "exclude"],
  ["data_type", "資料類型", "影像", 2, "include"],
  ["language", "語言", "英文", 3, "exclude"],
] as const) {
  test(`${label} can ${operator} a displayed value at its exact count`, async ({
    page,
  }) => {
    const first = await firstSearch(page, "樣本觀測");
    const total = first.result.search?.cards.length ?? 0;
    expect(total).toBe(5);
    await openList(page, label);
    await toolbar(page)
      .getByRole("combobox", { name: `${label}條件` })
      .selectOption(operator);
    await toolbar(page)
      .getByRole("checkbox", { name: `${value} ${count} 筆` })
      .check();
    const { result } = await apply(page);
    const hits = operator === "include" ? count : total - count;
    expect(result.search?.cards).toHaveLength(hits);
    expect(result.search?.applied_conditions?.[field]?.[operator]).toEqual([
      value,
    ]);
    expect(
      result.search?.facets?.[field]?.find((option) => option.value === value)
        ?.count,
    ).toBe(operator === "include" ? hits : 0);
  });
}

for (const [locale, name, open, chip, possible, missing, messages] of [
  [
    "zh-TW",
    "授權",
    "開放（可商用） 3 筆",
    "修改條件：授權 開放（可商用）",
    "看更多",
    "資料沒有標示授權。",
    ["不限授權", "也要可以商用的"],
  ],
  [
    "en",
    "Licence",
    "Open (commercial use allowed) 3 results",
    "Edit filter: Licence Open (commercial use allowed)",
    "Show more",
    "No licence is listed.",
    ["any license is fine", "only what I may use commercially"],
  ],
] as const) {
  test(`open licences can be picked and typed in ${locale}`, async ({
    page,
  }) => {
    await page.goto(`/?lang=${locale}`);
    await turn(page, () => submit(page, "樣本觀測"));
    const tools = page.locator(".condition-tools");
    await expect(tools).toBeVisible();
    const button = (label: string) =>
      tools.getByRole("button", { name: label, exact: true });
    await button(name).click();
    await tools.getByRole("checkbox", { name: open, exact: true }).check();
    const applyButton = tools.locator(".primary-action");
    await expect(applyButton).toBeEnabled();
    const { result } = await turn(page, () => applyButton.press("Enter"));
    expect(result.state.licence?.include).toEqual(["open"]);
    expect(
      result.search?.cards.map((card) => card.condition_parts.licence),
    ).toEqual(["match", "match", "match", "unknown"]);
    await expect(button(chip)).toBeVisible();
    // The page says that the site names no licence for the last dataset.
    await page.getByRole("button", { name: possible }).click();
    const note = page.locator(".result-card .unknown");
    await expect(note).toHaveText(missing);

    for (const [index, message] of messages.entries()) {
      await composerReady(page);
      const reply = await turn(page, () => submitWithEnter(page, message));
      expect(reply.result.state.licence?.include).toEqual(
        index ? ["open"] : undefined,
      );
      await expect(button(chip)).toHaveCount(index);
    }
  });
}

for (const [device, viewport] of Object.entries({
  desktop: { width: 1280, height: 900 },
  mobile: { width: 360, height: 800 },
})) {
  test(`long publisher labels stay within scrollable options on ${device}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await page.emulateMedia({ colorScheme: "light" });
    const publisher = "跨區域流域監測與開放觀測資料研究計畫".repeat(18);
    const options = [
      { value: publisher, count: 1 },
      ...Array.from({ length: 12 }, (_, index) => ({
        value: `測試觀測中心 ${index + 1}`,
        count: 1,
      })),
    ];
    await page.route("**/api/turn", async (route) => {
      const response = await route.fetch();
      const reply: Reply = await response.json();
      reply.result.search!.facets = { publisher: options };
      await route.fulfill({ response, json: reply });
    });
    await firstSearch(page, "樣本觀測");
    await openList(page, "發布者");
    const menu = toolbar(page).getByRole("group", { name: "要包含的發布者" });
    const rows = menu.locator("label");
    await expect(rows).toHaveCount(options.length);
    expect(
      await menu.evaluate((list) => list.scrollHeight > list.clientHeight),
    ).toBe(true);
    await page.evaluate(() => document.fonts.ready);

    const bounds = await rows.evaluateAll((labels) =>
      labels.map((label) => {
        const row = label.getBoundingClientRect();
        const text = label.querySelector("span")!.getBoundingClientRect();
        return {
          top: Math.min(row.top, text.top),
          bottom: Math.max(row.bottom, text.bottom),
        };
      }),
    );
    for (let index = 1; index < bounds.length; index++)
      expect(bounds[index - 1].bottom).toBeLessThanOrEqual(bounds[index].top);

    const longRow = rows.first();
    const metrics = await longRow
      .locator("span")
      .first()
      .evaluate((text) => ({
        height: text.getBoundingClientRect().height,
        lineHeight: Number.parseFloat(getComputedStyle(text).lineHeight),
      }));
    expect(metrics.height).toBeLessThanOrEqual(2 * metrics.lineHeight + 0.5);
    await expect(longRow).toHaveAttribute("title", publisher);
    await expect(longRow.getByRole("checkbox")).toHaveAccessibleName(
      `${publisher} 1 筆`,
    );
    await capture(page, `${device}-long-publisher`, toolbar(page));
    await longRow.getByRole("checkbox").focus();
    const label = longRow.locator("span").first();
    await expect(label).toHaveCSS("overflow", "visible");
    expect(
      await label.evaluate((text) => text.scrollHeight <= text.clientHeight),
    ).toBe(true);
    await page.keyboard.press("Tab");
    await expect(rows.nth(1).getByRole("checkbox")).toBeFocused();
    await expect(label).toHaveCSS("overflow", "hidden");
  });

  for (const colorScheme of ["light", "dark"] as const) {
    test(`catalog filter budget updates its live region on ${device} in ${colorScheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme });
      await firstSearch(page, "長標籤樣本");
      await openList(page, "發布者");
      const editor = toolbar(page).getByRole("form");
      const status = editor.getByRole("status");
      const message = "選取的條件太多，請移除幾項。";
      await expect(status).toHaveText("");
      await expect(status).toHaveAttribute("aria-atomic", "true");
      const mountedStatus = await status.elementHandle();

      const label = (index: number, suffix = "") =>
        `${index}${"研".repeat(287)}${suffix}`;
      const option = (index: number, suffix?: string) =>
        editor.getByRole("checkbox", {
          name: `${label(index, suffix)} 1 筆`,
          exact: true,
        });
      for (const index of [1, 2, 3]) await option(index).press("Space");

      // The quote costs an extra byte when the API serializes the value.
      await option(5, '"').press("Space");
      await expect(status).toHaveText(message);
      await expect(status).toBeVisible();
      expect(
        await status.evaluate(
          (node, mounted) => node === mounted,
          mountedStatus,
        ),
      ).toBe(true);
      const applyButton = byName(page, "套用並搜尋");
      await expect(applyButton).toBeDisabled();
      await expect(applyButton).toHaveAccessibleDescription(message);
      await capture(page, `${device}-${colorScheme}-over-budget`, editor);

      await option(5, '"').press("Space");
      await option(4, "x").press("Space");
      await expect(status).toHaveText("已達選取上限。請先移除一項。");
      const { result } = await apply(page);
      expect(result.state.publisher?.include).toEqual([
        label(1),
        label(2),
        label(3),
        label(4, "x"),
      ]);

      await openList(page, "語言");
      await expect(status).toHaveText("");
      await editor.getByRole("checkbox", { name: "英文 4 筆" }).check();
      await expect(status).toHaveText(message);
      await expect(byName(page, "套用並搜尋")).toBeDisabled();
    });

    test(`expanded catalog filters on ${device} in ${colorScheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme });
      await firstSearch(page, "樣本觀測");
      await revealFilters(page);
      for (const [field, name] of [
        ["publisher", "發布者"],
        ["type", "資料類型"],
        ["language", "語言"],
      ]) {
        await byName(page, name).click();
        const editor = toolbar(page).getByRole("form", { name });
        await expect(editor).toBeVisible();
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBeLessThanOrEqual(viewport.width);
        const audit = await new AxeBuilder({ page })
          .include(".condition-tools")
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
          .analyze();
        expect(audit.violations).toEqual([]);
        await capture(page, `${device}-${colorScheme}-${field}`, toolbar(page));
      }
    });
  }
}

for (const width of [360, 1280]) {
  test(`search-first notices and editable filters at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 900 });
    const first = await firstSearch(page, "pdf");
    expect(first.result.status).toBe("ok");
    expectFormats(first, ["PDF"], []);
    expect(first.result.notices).toEqual([]);
    expect(first.result.search?.cards.map((card) => card.rank)).toEqual([
      1, 2, 3, 4,
    ]);
    await expect(byName(page, "修改條件：PDF")).toBeVisible();
    await capture(
      page,
      `search-first-pdf-${width}`,
      page.locator(".results").last(),
    );

    const repaired = await followUp(
      page,
      "找氣候資料，2025年3月到2020年，只要 PDF",
    );
    expect(repaired.result.status).toBe("ok");
    const results = page.locator(".results").last();
    await expect(
      results.getByText("期間已改為 2020 年～2025 年 3 月。", { exact: true }),
    ).toBeVisible();
    await expect(
      results.getByRole("group", { name: "調整搜尋條件" }),
    ).toBeVisible();
    await expect(page.locator(".clarification")).toHaveCount(0);
    await capture(page, `search-first-notice-${width}`, results);
  });
}

test("dropped conditions appear beside editable filters before opening diagnostics", async ({
  page,
}) => {
  await firstSearch(page, "氣候觀測");
  for (const [query, pattern] of [
    ["找氣候觀測，只要 CSV，檔案大小不得超過 9 MB", /無法依.*9 MB.*篩選/],
    ["找座標(24,120)半徑0公尺的氣候觀測，只要 CSV", /未套用.*半徑0公尺/],
  ] as const) {
    const reply = await followUp(page, query);
    expect(reply.result.status).toBe("ok");
    expect(
      reply.result.notices?.some((notice) => pattern.test(notice.text ?? "")),
    ).toBe(true);
    const results = page.locator(".results").last();
    await expect(
      results.getByText(pattern).filter({ visible: true }),
    ).toHaveCount(1);
    await expect(
      results.getByRole("group", { name: "調整搜尋條件" }),
    ).toBeVisible();
    await expect(results.locator(".diagnostics[open]")).toHaveCount(0);
  }
});
