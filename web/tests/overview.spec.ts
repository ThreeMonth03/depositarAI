import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { decodeOverview } from "../src/api/turn";
import { getLocale, setLocale } from "../src/locale";
import {
  anonymousAccess,
  passTimeToAskAgain,
  pauseClock,
  privateAccess,
} from "./access-fixture";
import { ask, newSearch, submit, submitWithEnter, summaryNews } from "./ask";
import { fixture, reply, results, search } from "./english-fixture";
import { sendOverview, serveAccess } from "./fixture-replies";
import { observeRequests } from "./late-reply";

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
  await expect(summaryNews(page)).toHaveText("AI 摘要已就緒。");
  await expect(overview(page).locator(".overview-title")).toBeFocused();
  await expect(overview(page).locator(".overview-cite")).toHaveCount(2);
  expect(requests).toEqual([
    expect.objectContaining({ version: 2, manual: true }),
  ]);
});

test("the offer stays a control in forced colours", async ({ page }) => {
  await page.emulateMedia({ forcedColors: "active" });
  await fixture(page, (route) =>
    reply(route, results(), {}, { "X-Search-Summary": "manual" }),
  );
  await page.goto("/?lang=zh-TW");
  await ask(page, "颱風路徑");
  const button = overview(page).getByRole("button", { name: "產生 AI 摘要" });
  await expect(button).toHaveCSS("text-decoration-line", "underline");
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
  await expect(summaryNews(page)).toHaveText("正在整理相關資料的重點…");
  hold.resolve();
  await expect(summaryNews(page)).toHaveText("AI 摘要已就緒。");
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
  await expect(citations).toHaveText(["[1]", "[2]"]);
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

test("a late summary retains the language of its request", async () => {
  const previous = getLocale();
  try {
    await setLocale("zh-TW");
    const locale = getLocale();
    await setLocale("en");
    const sentences = [{ text: "河川。", sources: [1] }];
    const response = { version: 1, overview: { status: "ok", sentences } };
    expect(decodeOverview(response, 1, 2, locale)).toMatchObject({
      locale: "zh-TW",
      sentences,
    });
  } finally {
    await setLocale(previous);
  }
});

test("switching during and after a request keeps its language", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  const held = Promise.withResolvers<void>();
  await page.route("**/api/overview", async (route) => {
    await held.promise;
    await route.fallback();
  });
  await page.goto("/?lang=en");
  const request = page.waitForRequest("**/api/overview");
  await search(page);
  expect((await request).postDataJSON().locale).toBe("en");
  await page.locator(".locale-toggle").click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  held.resolve();
  const text = page.locator(".overview-text > span");
  await expect(text).toHaveAttribute("lang", "en");
  const citation = overview(page).getByRole("link", { name: /^來源/ });
  await expect(citation.locator("..")).toHaveAttribute("lang", "zh-TW");
  await page.locator(".locale-toggle").click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(text).toHaveAttribute("lang", "en");
  await expect(page.locator(".overview-cite")).toHaveAccessibleName(/^Source/);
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
  await expect(panel.locator("a.overview-cite")).toHaveText(["[1]", "[2]"]);
  await expect(panel.locator(".overview-text > span")).toHaveAttribute(
    "lang",
    "en",
  );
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
      await expect(
        page.getByText("這次沒有搜尋，因為這看起來不像在找資料"),
      ).toBeVisible();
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

test("the summary language and citation language can differ", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  await page.route("**/api/overview", (route) =>
    sendOverview(route, {
      version: 1,
      overview: {
        status: "ok",
        output_language: "en",
        sentences: [{ text: "River water.", sources: [1], field: "title" }],
      },
    }),
  );
  await page.goto("/?lang=zh-TW");
  await ask(page, "river water");
  await expect(page.locator(".overview-text > span")).toHaveAttribute(
    "lang",
    "en",
  );
  await expect(page.locator(".overview-citations")).toHaveAttribute(
    "lang",
    "zh-TW",
  );
  await page.locator(".overview-cite").click();
  await expect(page.locator("[data-source-field=title]")).toHaveAttribute(
    "aria-description",
    "來源：標題",
  );
  const card = page.locator(".result-card").first();
  for (const item of [card, card.locator(".card-title")])
    await expect(item).toHaveAccessibleName(/河川水質監測紀錄/);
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
    return sendOverview(route, {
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
    });
  });
  await page.goto("/?lang=en");
  await ask(page, "Water quality");
  const cards = page.locator(".result-card");
  const links = page.locator(".overview-cite");
  await expect(page.locator(".overview-note")).toHaveText(
    "Can be wrong. Check the original data.",
  );
  const marks = page.locator("[data-source-field]");
  await expect(cards.first().locator(".card-toggle")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  await links.first().press("Enter");
  await expect(cards.first()).toBeFocused();
  await expect(cards.first().locator(".card-toggle")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(marks).toHaveCount(1);
  await expect(marks).toHaveAccessibleDescription("Source: Description");
  await expect(marks).toHaveCSS("outline-style", "solid");
  await expect(marks).toContainText("as a CSV file.");
  await expect(cards.first().locator(".clamped")).toHaveCount(0);
  await links.nth(1).press("Enter");
  await expect(cards.nth(1)).toBeFocused();
  await expect(marks).toHaveCount(1);
  await expect(marks).toHaveAccessibleDescription("Source: Publisher");
  await expect(marks).toHaveText("River Monitoring Center");
  // The closed card shows the publisher, so nothing has to open.
  await expect(cards.nth(1).locator(".card-toggle")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  // Only the card that the citation opened leads back.
  const back = page.getByRole("link", { name: "Back to AI summary" });
  await expect(back).toHaveCount(1);
  expect((await back.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await expect(cards.nth(1).getByRole("link").first()).toHaveText(
    "Back to AI summary",
  );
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

test("each open summary says that it can be wrong", async ({ page }) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect(overview(page).locator(".overview-note")).toHaveText(
    "可能有誤，請核對原始資料",
  );
  await ask(page, "颱風路徑");
  await expect(overview(page).locator(".overview-note")).toBeVisible();
  const earlier = page.locator(".previous-results > summary");
  await earlier.first().click();
  await expect(overview(page)).toHaveCount(2);
  await expect(page.locator(".overview-note:visible")).toHaveCount(2);
  await earlier.first().click();

  await ask(page, "颱風路徑 摘要失敗");
  await expect(overview(page).last()).toContainText("無法產生 AI 摘要。");
  await earlier.first().click();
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
  await pauseClock(page);
  const requests = await observeRequests(page, "POST", "/api/overview");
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
  await expect(panel).toContainText("短時間內的搜尋太多，請約 1 分鐘後再試。");
  await expect(page.locator(".result-card").first()).toBeVisible();
  const retry = panel.getByRole("button", { name: "再試一次" });
  const live = panel.locator('.overview-status [aria-live="polite"]');
  await expect(retry).toBeDisabled();
  await expect(live).toBeEmpty();
  await page.clock.fastForward(59_000);
  await expect(live).toBeEmpty();
  await page.clock.fastForward(1_000);
  await expect(retry).toBeEnabled();
  await expect(live).toHaveText("現在可以重新產生 AI 摘要了。");
  await requests.expectStarted(1);
  expect(calls).toBe(1);
  await retry.click();
  await expect(panel.locator(".overview-cite")).toHaveCount(2);
  await expect(live).toHaveCount(0);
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
  await expect(summaryNews(page)).toHaveText("這次沒有 AI 摘要。");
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
    await pauseClock(page);
    const requests = await observeRequests(page, "POST", "/api/overview");
    await serveAccess(page, access);
    await page.route("**/api/overview", (route) =>
      ++calls > 1 ? route.fulfill({ json: summaryReply }) : busyOverview(route),
    );
    await page.goto("/");
    await ask(page, "颱風路徑");
    await requests.advance([1250]);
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
  const refused = Promise.withResolvers<void>();
  await page.route("**/api/overview", async (route) => {
    versions.push(route.request().postDataJSON().version);
    await refused.promise;
    await busyOverview(route);
  });
  await pauseClock(page);
  const requests = await observeRequests(page, "POST", "/api/overview");
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect.poll(() => versions).toEqual([1]);
  await ask(page, "請用目前的主題幫我想一個咖啡店名");
  await expect(page.locator(".turn-notice")).toBeVisible();
  refused.resolve();
  await requests.finished(1);
  await expect(overview(page)).toHaveCount(0);
  await passTimeToAskAgain(page);
  await requests.expectStarted(1);
  expect(versions).toEqual([1]);
});

test("a busy overview ends with its search", async ({ page }) => {
  let calls = 0;
  const refused = Promise.withResolvers<void>();
  await page.route("**/api/overview", async (route) => {
    calls++;
    await refused.promise;
    await busyOverview(route);
  });
  await pauseClock(page);
  const requests = await observeRequests(page, "POST", "/api/overview");
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect.poll(() => calls).toBe(1);
  await newSearch(page).click();
  await expect(overview(page)).toHaveCount(0);
  refused.resolve();
  await requests.finished(1);
  await passTimeToAskAgain(page);
  await requests.expectStarted(1);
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
  await expect(citations).toHaveText(["[1]", "[2]"]);
  await page.locator(".more-results-toggle").click();
  await expect(cards.locator(".card-rank")).toHaveText([
    "1.",
    "2.",
    "3.",
    "4.",
    "5.",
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
  const toggle = page.locator(".more-results-toggle");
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

for (const method of ["keyboard", "mouse"]) {
  test(`summary retry by ${method} respects focus`, async ({ page }) => {
    await page.setViewportSize({ width: 720, height: 450 });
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
    const live = summaryNews(page);
    const retry = panel.getByRole("button", { name: "再試一次" });
    await expect(retry).toBeEnabled();
    const request = page.waitForRequest("**/api/overview");
    if (method === "keyboard") await retry.press("Enter");
    else await retry.click();
    await request;
    const heading = panel.getByRole("heading");
    await expect(heading).toBeFocused();
    await expect(heading).toHaveCSS(
      "outline-style",
      method === "keyboard" ? "solid" : "none",
    );
    await expect(live).toHaveText("正在重新產生 AI 摘要。");
    await expect(retry).toHaveCount(0);
    const box = page.getByRole("textbox", { name: "搜尋或追問" });
    await box.focus();
    hold.resolve();
    await expect(panel.locator(".overview-cite")).toHaveCount(1);
    await expect(box).toBeFocused();
    expect(calls).toBe(2);
  });
}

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
  await serveAccess(page, anonymousAccess);
  await page.route("**/api/overview", (route) =>
    ++calls > 4 ? route.continue() : busyOverview(route),
  );
  await pauseClock(page);
  const requests = await observeRequests(page, "POST", "/api/overview");
  await page.goto("/?lang=en");
  await submit(page, "颱風路徑");
  const panel = page.getByRole("region", { name: "AI summary" });
  for (let sent = 1; sent <= 3; sent++) {
    await requests.finished(sent);
    // The page waits for one to two seconds and asks again.
    await page.clock.runFor(2000);
  }
  await expect(panel).toContainText("AI summaries are busy.");
  await requests.expectStarted(4);
  expect(calls).toBe(4);
  await page.clock.resume();
  const retry = panel.getByRole("button", { name: "Try again" });
  for (const [device, viewport] of Object.entries({
    desktop: { width: 1280, height: 900 },
    mobile: { width: 390, height: 844 },
  })) {
    await page.setViewportSize(viewport);
    if (device === "mobile")
      await expect(retry).toHaveCSS("min-height", "44px");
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

test("a short summary gives its rest back, but not under the pointer", async ({
  page,
}) => {
  const arrival = Promise.withResolvers<void>();
  await fixture(page, (route) => reply(route));
  await page.route("**/api/overview", async (route) => {
    await arrival.promise;
    await route.fallback();
  });
  await page.goto("/?lang=en");
  await search(page);
  const card = page.locator(".result-card").first();
  await card.hover();
  const before = (await card.boundingBox())!;
  arrival.resolve();
  await expect(page.locator(".overview-text")).toBeVisible();
  expect(await card.boundingBox()).toEqual(before);
  await page.mouse.move(0, 0);
  await expect
    .poll(async () => (await card.boundingBox())!.y)
    .toBeLessThan(before.y - 20);
  const box = (await page.locator(".overview").boundingBox())!;
  const end = (await page.locator(".overview-footer").boundingBox())!;
  expect(box.y + box.height - end.y - end.height).toBeLessThan(40);
});

test.describe("on a touch screen", () => {
  test.use({
    viewport: { width: 390, height: 640 },
    hasTouch: true,
    isMobile: true,
  });

  test("the place of a short summary stays until it is out of sight", async ({
    page,
  }) => {
    const arrival = Promise.withResolvers<void>();
    await fixture(page, (route) => reply(route));
    await page.route("**/api/overview", async (route) => {
      await arrival.promise;
      await route.fulfill({
        json: {
          version: 1,
          overview: {
            status: "ok",
            sentences: [{ text: "Rivers.", sources: [1] }],
          },
        },
      });
    });
    await page.goto("/?lang=en");
    await search(page);
    const card = page.locator(".result-card").first();
    const top = async () => (await card.boundingBox())!.y;
    const before = await top();
    arrival.resolve();
    await expect(page.locator(".overview-text")).toBeVisible();
    expect(await top()).toBe(before);
    // The room for a finger around the source is no hidden line.
    await expect(page.getByRole("button", { name: "Show more" })).toHaveCount(
      0,
    );
    await card.evaluate((element) => element.scrollIntoView());
    const read = await top();
    await expect(page.locator(".overview")).toHaveAttribute(
      "data-reserved",
      "false",
    );
    expect(Math.abs((await top()) - read)).toBeLessThan(1);
  });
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
    expand: "Show more",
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
      await submitWithEnter(page, "颱風路徑");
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
      expect(lines.shown).toBe(width === 390 ? 5 : 3);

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
      ).toBeLessThan(12);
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
      await submitWithEnter(page, "颱風路徑");
      const region = page.getByRole("region", { name: panel });
      const status = region.locator(".overview-status");
      await expect(status).toBeVisible();
      await expect(region).toBeInViewport();
      const waiting = (await region.boundingBox())!;
      arrival.resolve();
      await expect(summaryNews(page)).toHaveText(text);
      await expect(region).toBeHidden();
      const count = (await page.locator(".result-note").boundingBox())!;
      expect(waiting.height).toBeGreaterThan(150);
      expect(count.y - waiting.y).toBeLessThan(24);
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
