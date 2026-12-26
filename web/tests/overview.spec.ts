import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { decodeOverview } from "../src/api/turn";
import type { CsvResourceContext } from "../src/generated/public-types";
import { anonymousAccess, privateAccess } from "./access-fixture";
import { ask } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

function valueResults(header: string) {
  const cards = sampleCards(5);
  cards.forEach((card, index) => {
    const id = "11111111-1111-4111-8111-11111111111" + String(index);
    const file: CsvResourceContext = {
      resource_id: id,
      name: `water-${String(index)}.csv`,
      format: "CSV",
      url: `https://data.depositar.io/dataset/water/resource/${id}`,
      columns: ["Station", "Date", header],
      matching_columns: [1, 2],
      excerpt: "",
    };
    if (index < 2)
      file.csv_layout = {
        encoding: "utf-8",
        header_line: 1,
        separator: ",",
        column_count: 22,
        positions: [1, 4, 20],
        certain: index === 0,
      };
    card.resource_context = [file];
  });
  cards[0].title = "Field notes";
  return results({ cards, relevant_count: 4 });
}

for (const [lang, first, other, followup, title, column, button] of [
  [
    "en",
    "What was the average water temperature in Taipei in 2020?",
    "Find bird surveys",
    "Calculate the average water temperature in 2021",
    "Where to look",
    "Column 20",
    "Generate AI summary",
  ],
  [
    "zh-TW",
    "2020 年台北的平均水溫是多少？",
    "找鳥類調查資料",
    "幫我計算 2021 年的平均水溫",
    "你可以從這裡查",
    "第 20 欄",
    "產生 AI 摘要",
  ],
]) {
  test(`value searches offer a summary only on request in ${lang}`, async ({
    page,
  }) => {
    const header = lang === "en" ? "Water temperature" : "水溫";
    const requests: unknown[] = [];
    await fixture(page, (route) => {
      const { version } = route.request().postDataJSON();
      const result = valueResults(header);
      if (version === 1) return reply(route, result);
      result.notices = [{ code: "value_not_answered", params: {} }];
      result.followup_notice = {
        code:
          version === 3
            ? "file_contents_unavailable"
            : "direct_value_unavailable",
        params: {},
      };
      return reply(route, result);
    });
    await page.route("**/api/overview", async (route) => {
      requests.push(route.request().postDataJSON());
      await route.fulfill({
        json: {
          version: route.request().postDataJSON().version,
          overview: {
            status: "ok",
            sentences: [{ text: header, sources: [1] }],
          },
        },
      });
    });
    await page.goto("/?lang=" + lang);
    const panel = page.getByRole("region", { name: title });
    const offer = page.getByRole("button", { name: button });
    await ask(page, first);
    await expect(offer).toBeVisible();
    const links = panel.getByRole("link");
    await expect(links).toHaveCount(3);
    for (const [index, link] of (await links.all()).entries()) {
      const name = `water-${String(index)}.csv`;
      await expect(link).toContainText(name);
      const original = page.locator(".result-card").getByRole("link", {
        name,
      });
      const href = await original.getAttribute("href");
      expect(href).toBeTruthy();
      await expect(link).toHaveAttribute("href", href!);
    }
    await expect(panel).toContainText(column);
    await expect(panel.getByText(column, { exact: false })).toHaveCount(1);
    await expect(panel).not.toContainText("Station");
    await expect(panel).toContainText(header);
    await expect(panel).not.toContainText(
      lang === "en" ? "Column 3" : "第 3 欄",
    );
    expect(requests).toEqual([]);
    await ask(page, other);
    await expect(page.locator(".overview-cite")).toHaveCount(1);
    await expect(panel).toHaveCount(0);
    await ask(page, first);
    await expect(panel).toBeVisible();
    await ask(page, followup);
    await expect(panel).toBeVisible();
    await expect(offer).toBeVisible();
    expect(requests).toEqual([expect.objectContaining({ version: 2 })]);
    await offer.click();
    await expect(page.locator(".overview-cite:visible")).toHaveCount(1);
    expect(requests[1]).toMatchObject({ version: 4, manual: true });
  });
}

test("no matching header leaves only the manual summary offer", async ({
  page,
}) => {
  await fixture(page, (route) => {
    const result = valueResults("Temperature");
    for (const card of result.search!.cards.slice(0, 4)) {
      const file = card.resource_context[0];
      if (file.format === "CSV") delete file.matching_columns;
    }
    result.notices = [{ code: "value_not_answered", params: {} }];
    return reply(route, result);
  });
  await page.goto("/?lang=en");
  await ask(page, "What was the average temperature?");
  await expect(
    page.getByRole("button", { name: "Generate AI summary" }),
  ).toBeVisible();
  await expect(page.getByRole("region", { name: "Where to look" })).toHaveCount(
    0,
  );
  await expect(page.locator(".result-card:visible")).toHaveCount(4);
});

// The CI fixture scores the first two "颱風路徑" results as relevant and returns
// one overview sentence citing both; "摘要失敗" makes the overview model fail.
// "火星探測影像" has no relevant result.
function overview(page: Page) {
  return page.getByRole("region", { name: "AI 摘要" });
}

test("a manual summary waits for a click and expires with the turn", async ({
  page,
}) => {
  const requests: unknown[] = [];
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      headers: { ...response.headers(), "X-Search-Summary": "manual" },
    });
  });
  await page.route("**/api/overview", async (route) => {
    requests.push(route.request().postDataJSON());
    await route.continue();
  });
  await page.goto("/");
  await ask(page, "颱風路徑");
  const button = overview(page).getByRole("button", { name: "產生 AI 摘要" });
  await expect(button).toBeVisible();
  await expect(page.getByRole("link", { name: "前往 AI 摘要" })).toHaveCount(0);
  expect(requests).toEqual([]);
  await ask(page, "颱風路徑");
  await expect(page.locator(".results")).toHaveCount(2);
  await expect(button).toHaveCount(1);
  expect(requests).toEqual([]);
  await button.press("Enter");
  await expect(overview(page).locator(".overview-title")).toBeFocused();
  await expect(overview(page).locator("[aria-live]")).toHaveText(
    "AI 摘要已就緒。",
  );
  await expect(overview(page).locator(".overview-title")).toBeFocused();
  await expect(overview(page).locator(".overview-cite")).toHaveCount(2);
  expect(requests).toEqual([
    expect.objectContaining({ version: 2, manual: true }),
  ]);
});

test("the offer keeps a button border in forced colours", async ({ page }) => {
  await page.emulateMedia({ forcedColors: "active" });
  await fixture(page, (route) =>
    reply(route, results(), {}, { "X-Search-Summary": "manual" }),
  );
  await page.goto("/?lang=zh-TW");
  await ask(page, "颱風路徑");
  const button = overview(page).getByRole("button", { name: "產生 AI 摘要" });
  await expect(button).toHaveCSS("border-top-width", "1px");
  expect(
    await button.evaluate((node) =>
      parseFloat(getComputedStyle(node).paddingLeft),
    ),
  ).toBeGreaterThan(0);
});

test("a focused citation has an inner ring in forced colours", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({
    forcedColors: "active",
    colorScheme: "dark",
    reducedMotion: "reduce",
  });
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await search(page);
  const panel = page.getByRole("region", { name: "AI summary" });
  const source = panel.getByRole("link", { name: /^Source 1:/ });
  await expect(source).toHaveText("1");
  await page.evaluate(() => document.fonts.ready);
  await panel.locator(".overview-title").focus();
  await page.keyboard.press("Tab");
  await expect(source).toBeFocused();
  await expect(source).toBeInViewport({ ratio: 1 });
  await expect(source).toHaveCSS("outline-style", "solid");
  await expect(source).toHaveCSS("outline-width", "2px");
  const ring = await source.evaluate((link) => {
    const style = getComputedStyle(link);
    return {
      inset: -parseFloat(style.outlineOffset),
      border: parseFloat(style.borderTopWidth),
      visible: style.outlineColor !== style.backgroundColor,
    };
  });
  expect(ring.inset).toBeGreaterThan(ring.border + 2);
  expect(ring.visible).toBe(true);
  // Include the clipping boundary and the space around the focused link.
  await panel.screenshot({
    path: "test-results/ui-preview/source-focus-forced-dark.png",
    animations: "disabled",
    caret: "hide",
    scale: "css",
  });
});

test("the first requested summary announces its start", async ({ page }) => {
  await fixture(page, (route) =>
    reply(route, results(), {}, { "X-Search-Summary": "manual" }),
  );
  const hold = Promise.withResolvers<void>();
  await page.route("**/api/overview", async (route) => {
    await hold.promise;
    await route.fallback();
  });
  await page.goto("/?lang=zh-TW");
  await ask(page, "颱風路徑");
  await overview(page).getByRole("button", { name: "產生 AI 摘要" }).click();
  await expect(overview(page).locator("[aria-live]")).toHaveText(
    "正在整理相關資料的重點…",
  );
  hold.resolve();
  await expect(overview(page).locator("[aria-live]")).toHaveText(
    "AI 摘要已就緒。",
  );
});

test("summarizes relevant results with citations to their cards", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  const panel = overview(page);
  await expect(panel).toContainText("兩筆資料都整理了颱風路徑的觀測紀錄。");
  await expect(panel).toContainText("可能有誤");
  const cards = page.locator(".results").last().locator(".result-card");
  const titles = await cards.locator("h3").allInnerTexts();
  const citations = panel.locator("a.overview-cite");
  await expect(citations).toHaveText(["1", "2"]);
  for (const rank of [1, 2]) {
    const citation = citations.nth(rank - 1);
    await expect(citation).toHaveAccessibleName(
      `來源：第 ${rank} 筆「${titles[rank - 1].replace("↗", "").trim()}」`,
    );
    const target = (await citation.getAttribute("href"))!.slice(1);
    await expect(cards.nth(rank - 1)).toHaveAttribute("id", target);
  }
  await citations.nth(1).click();
  await expect(cards.nth(1)).toBeInViewport();
});

test("sends the interface locale and renders the English overview", async ({
  page,
}) => {
  await page.goto("/?lang=en");
  const sent = page.waitForRequest(
    (request) => new URL(request.url()).pathname === "/api/overview",
  );
  await page
    .getByRole("textbox", { name: "Search or ask a follow-up" })
    .fill("颱風路徑");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  expect((await sent).postDataJSON()).toEqual({ version: 1, locale: "en" });
  const panel = page.getByRole("region", { name: "AI summary" });
  await expect(panel).toContainText(
    "Both datasets contain observations of typhoon tracks.",
  );
  await expect(panel.locator("a.overview-cite")).toHaveText(["1", "2"]);
});

for (const [device, viewport] of Object.entries({
  desktop: { width: 1280, height: 900 },
  mobile: { width: 390, height: 844 },
})) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`keeps the prior overview after an off-topic follow-up on ${device} in ${colorScheme} mode`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme });
      await page.goto("/");
      await ask(page, "颱風路徑");
      const cards = page.locator(".results").last().locator(".result-card");
      await expect(cards).toHaveCount(5);
      const titles = await cards.locator("h3").allInnerTexts();
      // The website writes a summary only for the newest message.
      await expect(overview(page)).toContainText("颱風路徑的觀測紀錄");
      const english = colorScheme === "dark";
      await ask(
        page,
        english
          ? "Name a café after the current topic."
          : "請用目前的主題幫我想一個咖啡店名",
      );
      const notice = page.locator(".turn-notice");
      await expect(notice).toHaveText("這次沒有套用新條件。");
      await expect(page.getByText("請描述你想找的公開資料集。")).toBeVisible();
      await expect(page.locator(".results")).toHaveCount(1);
      await expect(cards.locator("h3")).toHaveText(titles);
      await expect(overview(page)).toContainText("颱風路徑的觀測紀錄");
      await expect(page.getByText("可開啟資料集頁面查閱原始數值")).toHaveCount(
        0,
      );
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(viewport.width);
      // Frame the follow-up and composer from the same page position.
      await page.evaluate(() =>
        window.scrollTo(0, document.documentElement.scrollHeight),
      );
      await expect(notice).toBeInViewport();
      await page.screenshot({
        path: `test-results/ui-preview/followup-notice-${device}-${colorScheme}.png`,
        animations: "disabled",
      });
    });
  }
}

test("only one cited card can have a named source field", () => {
  const read = (sentence: unknown) =>
    decodeOverview(
      { version: 1, overview: { status: "ok", sentences: [sentence] } },
      1,
      2,
    );
  const sentence = { text: "Water levels.", sources: [1] };
  expect(read(sentence).sentences).toEqual([sentence]);
  const marked = { ...sentence, field: "description" };
  expect(read(marked).sentences).toEqual([marked]);
  expect(() => read({ ...marked, sources: [1, 2] })).toThrow();
  expect(() => read({ ...marked, field: "a quote" })).toThrow();
});

test("a source opens its field and focuses only its card at 320px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.emulateMedia({ forcedColors: "active" });
  await fixture(page, (route) => reply(route, results()));
  await page.route("**/api/overview", (route) => {
    expect(route.request().headers().accept).toBe(
      "application/json; depositar-fields=1",
    );
    return route.fulfill({
      json: {
        version: 1,
        overview: {
          status: "ok",
          sentences: [
            {
              text: "The records include dates.",
              sources: [1],
              field: "description",
            },
            {
              text: "The station reports measurements.",
              sources: [2],
              field: "publisher",
            },
            { text: "Both cover water quality.", sources: [1, 2] },
          ],
        },
      },
    });
  });
  await page.goto("/?lang=en");
  await ask(page, "Water quality");
  const cards = page.locator(".result-card");
  const links = page.locator(".overview-cite");
  await expect(page.locator(".overview-note")).toHaveText(
    "AI can be wrong. Check the sources.",
  );
  const marks = page.locator("[data-source-field]");
  await expect(cards.first().locator(".description-toggle")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  await links.first().press("Enter");
  await expect(cards.first()).toBeFocused();
  await expect(cards.first().locator(".description-toggle")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(marks).toHaveCount(1);
  await expect(marks).toHaveAccessibleName("Source: Description");
  await expect(marks).toHaveCSS("outline-style", "solid");
  await expect(marks).toContainText("as a CSV file.");
  await expect(cards.first().locator(".clamped")).toHaveCount(0);
  await links.nth(1).press("Enter");
  await expect(cards.nth(1)).toBeFocused();
  await expect(marks).toHaveCount(1);
  await expect(marks).toHaveAccessibleName("Source: Publisher");
  await expect(marks).toHaveText("River Monitoring Center");
  await links.nth(3).press("Enter");
  await expect(cards.nth(1)).toBeFocused();
  await expect(marks).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  await links.first().press("Enter");
  await page.goBack();
  await expect(marks).toHaveCount(0);
});

test("browser Back restores the native scroll position after an overview citation", async ({
  page,
}) => {
  await page.setViewportSize({ width: 640, height: 520 });
  await page.goto("/");
  await ask(page, "颱風路徑");
  const citation = overview(page).locator("a.overview-cite").nth(1);
  await citation.scrollIntoViewIfNeeded();
  const original = await page.evaluate(() => window.scrollY);
  await citation.click();
  await expect(page).toHaveURL(/#result-/);
  await expect
    .poll(() => page.evaluate(() => window.scrollY))
    .toBeGreaterThan(original + 100);
  await page.goBack();
  await expect(page).toHaveURL(/\/$/);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(original);
});

test("the newest visible ready overview carries the single source note", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect(overview(page).locator(".overview-note")).toHaveText(
    "由 AI 撰寫，可能有誤，請核對原始資料。",
  );
  await ask(page, "颱風路徑");
  await expect(overview(page).locator(".overview-note")).toBeVisible();
  const earlier = page.locator(".previous-results > summary");
  await earlier.first().click();
  await expect(overview(page)).toHaveCount(2);
  await expect(overview(page).locator(".overview-note")).toHaveCount(1);
  await expect(overview(page).last().locator(".overview-note")).toBeVisible();
  await earlier.first().click();

  await ask(page, "颱風路徑 摘要失敗");
  await expect(overview(page).last()).toContainText("無法產生 AI 摘要。");
  await earlier.first().click();
  await expect(overview(page).first().locator(".overview-note")).toBeVisible();
  await earlier.nth(1).click();
  await expect(overview(page).locator(".overview-note")).toHaveCount(1);
  await expect(overview(page).nth(1).locator(".overview-note")).toBeVisible();
  await earlier.nth(1).click();
  await expect(overview(page).first().locator(".overview-note")).toBeVisible();
});

test("asks for no overview when nothing is clearly relevant", async ({
  page,
}) => {
  const overviews: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/overview")
      overviews.push(request.url());
  });
  await page.goto("/");
  await ask(page, "火星探測影像");
  await expect(
    page.locator(".results").last().locator(".result-card"),
  ).toHaveCount(5);
  await expect(overview(page)).toHaveCount(0);
  expect(overviews).toEqual([]);
});

test("an entry limit on a summary leaves the cards usable", async ({
  page,
}) => {
  await page.clock.install();
  let calls = 0;
  await page.route("**/api/overview", (route) =>
    ++calls === 1
      ? route.fulfill({
          status: 429,
          headers: { "Retry-After": "60" },
          json: { error: { code: "rate_limited" } },
        })
      : route.continue(),
  );
  await page.goto("/");
  await ask(page, "颱風路徑");
  const panel = overview(page);
  await expect(panel).toContainText("送出搜尋的頻率較高。請約 1 分鐘後再試。");
  await expect(page.locator(".result-card").first()).toBeVisible();
  const retry = panel.getByRole("button", { name: "再試一次" });
  await expect(retry).toBeDisabled();
  await page.clock.fastForward(60_000);
  await expect(retry).toBeEnabled();
  expect(calls).toBe(1);
  await retry.click();
  await expect(panel.locator(".overview-cite")).toHaveCount(2);
});

test("an unavailable requested summary keeps the focused heading", async ({
  page,
}) => {
  await fixture(page, (route) =>
    reply(route, results(), {}, { "X-Search-Summary": "manual" }),
  );
  await page.route("**/api/overview", (route) =>
    route.fulfill({
      status: 409,
      json: { error: { code: "overview_unavailable" } },
    }),
  );
  await page.goto("/?lang=zh-TW");
  await ask(page, "颱風路徑");
  const panel = overview(page);
  await panel.getByRole("button", { name: "產生 AI 摘要" }).press("Enter");
  await expect(panel.locator("[aria-live]")).toHaveText("這次沒有 AI 摘要。");
  await expect(panel.locator(".overview-status")).toHaveText(
    "這次沒有 AI 摘要。",
  );
  await expect(panel.getByRole("heading")).toBeFocused();
  await expect(panel.getByRole("button")).toHaveCount(0);
});

test("a superseded summary leaves no panel", async ({ page }) => {
  await page.route("**/api/overview", (route) =>
    route.fulfill({
      status: 409,
      json: { error: { code: "overview_unavailable" } },
    }),
  );
  await page.goto("/");
  const response = page.waitForResponse("**/api/overview");
  await ask(page, "颱風路徑");
  await response;
  await expect(page.locator(".result-card").first()).toBeVisible();
  await expect(overview(page)).toHaveCount(0);
});

test("a failed overview leaves the results usable", async ({ page }) => {
  await page.goto("/");
  await ask(page, "颱風路徑 摘要失敗");
  await expect(overview(page)).toContainText("無法產生 AI 摘要。");
  await expect(
    overview(page).getByRole("button", { name: "再試一次" }),
  ).toHaveCount(0);
  await expect(
    page.locator(".results").last().locator(".result-card"),
  ).toHaveCount(5);
});

function busyOverview(route: Route) {
  return route.fulfill({
    status: 429,
    headers: { "Retry-After": "1" },
    contentType: "application/json",
    body: JSON.stringify({ error: { code: "busy" } }),
  });
}

// The website refuses a summary while another spec searches, and the page asks
// again. A test that counts the requests needs an answer of its own.
const summaryReply = {
  version: 1,
  overview: {
    status: "ok",
    sentences: [{ text: "颱風路徑", sources: [1] }],
  },
};

// Overviews never count toward public quota, so every mode retries them.
for (const access of [privateAccess, anonymousAccess])
  test(`${access.principal.kind} access: a busy overview is retried automatically`, async ({
    page,
  }) => {
    let calls = 0;
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: access }),
    );
    await page.route("**/api/overview", (route) =>
      ++calls > 1 ? route.fulfill({ json: summaryReply }) : busyOverview(route),
    );
    await page.goto("/");
    await ask(page, "颱風路徑");
    await expect(overview(page).locator(".overview-cite")).toHaveCount(1);
    await expect(
      overview(page).getByRole("button", { name: "再試一次" }),
    ).toHaveCount(0);
    expect(calls).toBe(2);
  });

test("a busy overview ends when a newer message is answered", async ({
  page,
}) => {
  const versions: number[] = [];
  let refuse = () => {};
  const answered = new Promise<void>((resolve) => {
    refuse = resolve;
  });
  await page.route("**/api/overview", async (route) => {
    versions.push(route.request().postDataJSON().version);
    await answered;
    await busyOverview(route);
  });
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect.poll(() => versions).toEqual([1]);
  await ask(page, "請用目前的主題幫我想一個咖啡店名");
  await expect(page.locator(".turn-notice")).toBeVisible();
  refuse();
  await expect(overview(page)).toHaveCount(0);
  expect(versions).toEqual([1]);
});

test("a busy overview ends with its search", async ({ page }) => {
  let calls = 0;
  let refuse = () => {};
  const left = new Promise<void>((resolve) => {
    refuse = resolve;
  });
  await page.route("**/api/overview", async (route) => {
    calls++;
    await left;
    await busyOverview(route);
  });
  await page.clock.install();
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect.poll(() => calls).toBe(1);
  await page.getByRole("button", { name: /新搜尋/ }).click();
  await expect(overview(page)).toHaveCount(0);
  const refused = page.waitForResponse("**/api/overview");
  refuse();
  await (await refused).finished();
  // The page would ask again after about a second.
  for (let second = 0; second < 5; second++) await page.clock.runFor(1000);
  expect(calls).toBe(1);
});

// The first dataset of this search doesn't confirm the format.
const unconfirmedFirst = "颱風路徑 CSV";

test("the page, the summary and a follow-up count the cards alike", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, unconfirmedFirst);
  const cards = page.locator(".result-card");
  const citations = overview(page).locator("a.overview-cite");
  await expect(citations).toHaveText(["1", "2"]);
  await page.getByRole("button", { name: /^查看其他/ }).click();
  await expect(cards.locator(".card-rank")).toHaveText([
    "01",
    "02",
    "03",
    "04",
    "05",
  ]);
  await expect(cards.nth(0)).toContainText("第 2 個氣候資料集");
  await expect(cards.nth(1)).toContainText("第 1 個氣候資料集");
  await expect(citations.nth(1)).toHaveAccessibleName(
    "來源：第 2 筆「第 1 個氣候資料集」",
  );
  await ask(page, "第二筆是什麼格式？");
  await expect(page.locator(".assistant").last()).toContainText(
    "第 1 個氣候資料集",
  );
});

test("a source link shows its card under the other possible matches", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, unconfirmedFirst);
  const citation = overview(page).locator("a.overview-cite").nth(1);
  const card = page.locator((await citation.getAttribute("href"))!);
  const toggle = page.getByRole("button", { name: /^查看其他/ });
  await expect(card).toBeHidden();
  await citation.click();
  await expect(card).toBeInViewport();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await citation.click();
  await expect(card).toBeInViewport();
});

for (const order of ["before", "after"] as const)
  test(`a failed summary ${order} a follow-up offers no retry for an old version`, async ({
    page,
  }) => {
    let release = () => {};
    const hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/api/overview", async (route) => {
      if (order === "after") await hold;
      return route.fulfill({
        status: 503,
        json: { error: { code: "public_entry_maintenance" } },
      });
    });
    try {
      await page.goto("/");
      const request = page.waitForRequest("**/api/overview");
      await ask(page, "颱風路徑");
      await request;
      const retry = overview(page).getByRole("button", { name: "再試一次" });
      if (order === "before") await expect(retry).toBeVisible();
      await ask(page, "請用目前的主題幫我想一個咖啡店名");
      await expect(page.locator(".turn-notice")).toBeVisible();
      release();
      await expect(overview(page)).toHaveCount(0);
      await expect(retry).toHaveCount(0);
    } finally {
      release();
    }
  });

test("retry focuses the summary and leaves later focus alone", async ({
  page,
}) => {
  const hold = Promise.withResolvers<void>();
  let calls = 0;
  await page.route("**/api/overview", async (route) => {
    if (++calls === 1)
      return route.fulfill({
        status: 503,
        json: { error: { code: "public_entry_maintenance" } },
      });
    await hold.promise;
    return route.fulfill({ json: summaryReply });
  });
  await page.goto("/");
  await ask(page, "颱風路徑");
  const panel = overview(page);
  const live = panel.locator('[aria-live="polite"]');
  const retry = panel.getByRole("button", { name: "再試一次" });
  await expect(retry).toBeEnabled();
  const request = page.waitForRequest("**/api/overview");
  await retry.press("Enter");
  await request;
  await expect(panel.getByRole("heading")).toBeFocused();
  await expect(live).toHaveText("正在重新產生 AI 摘要。");
  await expect(retry).toHaveCount(0);
  const box = page.getByRole("textbox", { name: "搜尋或追問" });
  await box.focus();
  hold.resolve();
  await expect(panel.locator(".overview-cite")).toHaveCount(1);
  await expect(box).toBeFocused();
  expect(calls).toBe(2);
});

test("two clicks in one task start only one overview retry", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const original = window.fetch;
    let calls = 0;
    window.fetch = (input, init) => {
      if (input === "/api/overview")
        document.documentElement.dataset.overviews = String(++calls);
      return original(input, init);
    };
  });
  let calls = 0;
  await page.route("**/api/overview", (route) =>
    ++calls === 1
      ? route.fulfill({
          status: 503,
          json: { error: { code: "public_entry_maintenance" } },
        })
      : route.fulfill({ json: summaryReply }),
  );
  await page.goto("/");
  await ask(page, "颱風路徑");
  const retry = overview(page).getByRole("button", { name: "再試一次" });
  await expect(retry).toBeVisible();
  await retry.evaluate((button: HTMLButtonElement) => {
    button.click();
    button.click();
  });
  await expect(overview(page).locator(".overview-cite")).toHaveCount(1);
  await expect(page.locator("html")).toHaveAttribute("data-overviews", "2");
});

test("a public overview that stays busy can be retried by hand", async ({
  page,
}) => {
  let calls = 0;
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/overview", (route) =>
    ++calls > 4 ? route.continue() : busyOverview(route),
  );
  await page.goto("/?lang=en");
  await page
    .getByRole("textbox", { name: "Search or ask a follow-up" })
    .fill("颱風路徑");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const panel = page.getByRole("region", { name: "AI summary" });
  await expect(panel).toContainText("AI summaries are busy.");
  expect(calls).toBe(4);
  // A summary can still arrive, so its place stays.
  expect((await panel.boundingBox())!.height).toBeGreaterThan(200);
  const retry = panel.getByRole("button", { name: "Try again" });
  await expect(retry).toHaveCSS("border-radius", "999px");
  for (const [device, viewport] of Object.entries({
    desktop: { width: 1280, height: 900 },
    mobile: { width: 390, height: 844 },
  })) {
    await page.setViewportSize(viewport);
    if (device === "mobile") {
      await expect(retry).toHaveCSS("min-width", "44px");
      await expect(retry).toHaveCSS("min-height", "44px");
    }
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await panel.screenshot({
        path: `test-results/ui-preview/overview-error-${device}-${colorScheme}.png`,
        animations: "disabled",
      });
    }
  }
  await expect(retry).toBeEnabled();
  await retry.press("Enter");
  await expect(panel).toContainText(
    "Both datasets contain observations of typhoon tracks.",
  );
});

const longSummaries = {
  "zh-TW": {
    path: "/",
    panel: "AI 摘要",
    expand: "展開完整摘要",
    texts: [
      "以下資料可能只符合部分需求：〈颱風路徑觀測〉收錄歷年颱風中心的位置與強度變化，可以依颱風名稱和日期比對不同年份的路徑，也能查看登陸前後的移動方向與速度（2020–2025 年，CSV）。",
      "〈颱風路徑逐時紀錄〉記錄每小時的颱風位置、觀測方式與缺值註記，並說明各年度資料採用的時間基準，方便比較不同年份的觀測結果，也附有欄位說明和讀取範例（2018–2024 年，CSV、PDF）。",
    ],
  },
  en: {
    path: "/?lang=en",
    panel: "AI summary",
    expand: "Show full summary",
    texts: [
      "These may only partly match your request: “臺灣颱風路徑觀測資料” contains the hourly position and strength of each typhoon centre, with the observation method and notes about missing values (2020–2025, CSV).",
      "“Typhoon track records” covers the direction and speed of each storm before and after landfall, and explains the time standard and the columns of every year (2018–2024, CSV, PDF).",
    ],
  },
};

for (const [locale, { path, panel, expand, texts }] of Object.entries(
  longSummaries,
)) {
  for (const width of [390, 1440]) {
    test(`a closed summary ends after a whole line in ${locale} at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 900 });
      const arrival = Promise.withResolvers<void>();
      await page.route("**/api/overview", async (route) => {
        await arrival.promise;
        const { version } = route.request().postDataJSON();
        const sentences = texts.map((text, index) => ({
          text,
          sources: [index + 1],
        }));
        await route.fulfill({
          json: { version, overview: { status: "ok", sentences } },
        });
      });
      await page.goto(path);
      await page.getByRole("textbox").first().fill("颱風路徑");
      await page.keyboard.press("Enter");
      const region = page.getByRole("region", { name: panel });
      await expect(region.locator(".overview-status")).toBeVisible();
      const waiting = await region.boundingBox();
      arrival.resolve();

      const summary = region.locator(".overview-text");
      await expect(region.getByRole("button", { name: expand })).toBeVisible();
      // The results below stay where they were.
      expect(await region.boundingBox()).toEqual(waiting);
      const lines = await summary.evaluate((text) => {
        const end = text.getBoundingClientRect().bottom + 1;
        const range = document.createRange();
        range.selectNodeContents(text);
        const words = [...range.getClientRects()].filter((r) => r.width > 1);
        const height = parseFloat(getComputedStyle(text).lineHeight);
        return {
          shown: Math.round(text.clientHeight / height),
          cut: words.filter((r) => r.top < end - 2 && r.bottom > end).length,
        };
      });
      expect(lines.cut).toBe(0);
      expect(lines.shown).toBe(width === 390 ? 5 : 4);

      // A screen reader gets the whole text, with the lead first.
      const read = await region.ariaSnapshot();
      const places = [...texts, "link"].map((part) => read.indexOf(part));
      expect(places[0]).toBeGreaterThan(-1);
      expect(places[1]).toBeGreaterThan(places[0]);
      expect(places[2]).toBeGreaterThan(places[0]);

      // The keyboard can reach a source after the last shown line.
      await region.getByRole("link").first().focus();
      await page.keyboard.press("Tab");
      const source = region.getByRole("link").nth(1);
      await expect(source).toBeFocused();
      await expect(source).toBeInViewport();
      expect(
        await summary.evaluate((text) => text.scrollHeight - text.clientHeight),
      ).toBe(0);
    });
  }
}

for (const [path, panel, text] of [
  ["/", "AI 摘要", "這次沒有 AI 摘要。"],
  ["/?lang=en", "AI summary", "No AI summary for this search."],
]) {
  for (const width of [390, 1440]) {
    test(`a search without a summary gives its place back on ${path} at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 900 });
      const arrival = Promise.withResolvers<void>();
      await page.route("**/api/overview", async (route) => {
        await arrival.promise;
        const { version } = route.request().postDataJSON();
        await route.fulfill({
          json: { version, overview: { status: "none", sentences: [] } },
        });
      });
      await page.goto(path);
      await page.getByRole("textbox").first().fill("颱風路徑");
      await page.keyboard.press("Enter");
      const region = page.getByRole("region", { name: panel });
      const status = region.locator(".overview-status");
      await expect(status).toBeVisible();
      const waiting = (await region.boundingBox())!;
      arrival.resolve();

      await expect(status).toHaveText(text);
      const box = (await region.boundingBox())!;
      const line = (await status.boundingBox())!;
      expect(waiting.height).toBeGreaterThan(200);
      expect(box.y).toBe(waiting.y);
      // One line of text, and only the padding below it.
      expect(line.height).toBeLessThan(30);
      expect(box.y + box.height - line.y - line.height).toBeLessThan(24);
      await region.screenshot({
        path: `test-results/ui-preview/overview-none-${panel}-${width}.png`,
        animations: "disabled",
      });
    });
  }
}

test("a long summary expands and collapses with the keyboard", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/overview", (route) =>
    route.fulfill({
      json: {
        version: route.request().postDataJSON().version,
        overview: {
          status: "ok",
          sentences: [
            {
              text: "The public observations include typhoon tracks across several seasons, with dates and positions recorded for each storm as it passed through the region.",
              sources: [1],
            },
            {
              text: "The first dataset links the positions to weather station records and describes how researchers selected and checked samples before releasing the archived reports.",
              sources: [1],
            },
            {
              text: "The second dataset provides a separate set of tracks and describes which observation periods have enough records for a comparison between the two datasets.",
              sources: [2],
            },
          ],
        },
      },
    }),
  );
  await page.goto("/");
  await ask(page, "颱風路徑");
  const panel = overview(page);
  const expand = panel.getByRole("button", { name: "展開完整摘要" });
  const preview = panel.locator(".overview-preview");
  await expect(expand).toBeVisible();
  const collapsed = (await preview.boundingBox())!.height;
  await expand.focus();
  await page.keyboard.press("Enter");
  const collapse = panel.getByRole("button", { name: "收合摘要" });
  await expect(collapse).toBeFocused();
  await expect(collapse).toHaveAttribute("aria-expanded", "true");
  expect((await preview.boundingBox())!.height).toBeGreaterThan(collapsed);
  await expect(
    panel.getByRole("link", { name: /^來源：第 2 筆/ }),
  ).toBeVisible();
  await page.keyboard.press("Space");
  await expect(expand).toBeFocused();
  await expect(expand).toHaveAttribute("aria-expanded", "false");
  expect((await preview.boundingBox())!.height).toBe(collapsed);
});
