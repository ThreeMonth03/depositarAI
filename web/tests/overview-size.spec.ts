import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { ask, stopScrollAnchoring, submitWithEnter, summaryNews } from "./ask";
import { fixture, reply, search } from "./english-fixture";

const shortSummaries = {
  "of one line": ["Rivers."],
  "of two lines": [`${"River stations ".repeat(10)}.`],
  "folded to two lines": [
    `${"River stations ".repeat(10)}.`,
    `${"Lake stations ".repeat(20)}.`,
  ],
};

for (const [name, texts] of Object.entries(shortSummaries))
  test(`a summary ${name} gives its rest back, but not under the pointer`, async ({
    page,
  }) => {
    const arrival = Promise.withResolvers<void>();
    await fixture(page, (route) => reply(route));
    await page.route("**/api/overview", async (route) => {
      await arrival.promise;
      const sentences = texts.map((text) => ({ text, sources: [1] }));
      await route.fulfill({
        json: { version: 1, overview: { status: "ok", sentences } },
      });
    });
    await page.goto("/?lang=en");
    await search(page);
    const card = page.locator(".result-card").first();
    // Its upper edge is in view. After a scroll, the rest could go at once.
    await card.hover({ position: { x: 20, y: 20 } });
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
    const before = (await card.boundingBox())!;
    arrival.resolve();
    await expect(page.locator(".overview-footer button").first()).toBeVisible();
    expect(await card.boundingBox()).toEqual(before);
    await page.mouse.move(0, 0);
    await expect
      .poll(async () => (await card.boundingBox())!.y)
      .toBeLessThan(before.y - 20);
    // The box ends below its buttons as it begins above its heading.
    const box = (await page.locator(".overview").boundingBox())!;
    const start = (await page.locator(".overview-header").boundingBox())!;
    const end = (await page.locator(".overview-footer").boundingBox())!;
    expect(box.y + box.height - end.y - end.height).toBeCloseTo(
      start.y - box.y,
      0,
    );
  });

test("the rest goes without moving the card that has the focus", async ({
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
  await stopScrollAnchoring(page);
  const button = page.locator(".result-card button").first();
  await button.focus();
  await page.mouse.move(0, 0);
  const place = page.locator(".overview");
  const { height } = (await place.boundingBox())!;
  await page.evaluate((y) => {
    window.scrollTo(0, y);
  }, height);
  await expect(place).toBeInViewport();
  const before = (await button.boundingBox())!.y;
  arrival.resolve();
  await expect(place).toHaveAttribute("data-reserved", "false");
  expect((await place.boundingBox())!.height).toBeLessThan(height - 20);
  expect(Math.abs((await button.boundingBox())!.y - before)).toBeLessThan(1);
});

test.describe("on a touch screen", () => {
  test.use({
    viewport: { width: 390, height: 640 },
    hasTouch: true,
    isMobile: true,
  });

  /** Search, and return how to let the short summary arrive. */
  async function waitForSummary(page: Page) {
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
    const arrive = async () => {
      arrival.resolve();
      await expect(page.locator(".overview-text")).toBeVisible();
    };
    return { top, arrive };
  }

  test("the rest of a short summary goes when the list can stay", async ({
    page,
  }) => {
    const { top, arrive } = await waitForSummary(page);
    await stopScrollAnchoring(page);
    const place = page.locator(".overview");
    const { height } = (await place.boundingBox())!;
    await page.evaluate((y) => {
      window.scrollTo(0, y);
    }, height);
    await expect(place).toBeInViewport();
    const before = await top();
    await arrive();
    await expect(place).toHaveAttribute("data-reserved", "false");
    expect((await place.boundingBox())!.height).toBeLessThan(height - 40);
    await expect(place).toBeInViewport();
    expect(Math.abs((await top()) - before)).toBeLessThan(1);
  });

  test("a finger can choose between two sources", async ({ page }) => {
    await fixture(page, (route) => reply(route));
    await page.route("**/api/overview", (route) =>
      route.fulfill({
        json: {
          version: 1,
          overview: {
            status: "ok",
            sentences: [{ text: "Rivers.", sources: [1, 2] }],
          },
        },
      }),
    );
    await page.goto("/?lang=en");
    await search(page);
    const sources = page.locator(".overview-cite");
    await expect(sources).toHaveCount(2);
    const boxes = await Promise.all(
      (await sources.all()).map(
        async (source) => (await source.boundingBox())!,
      ),
    );
    const centers = boxes.map(({ x, width }) => x + width / 2);
    expect(centers[1] - centers[0]).toBeGreaterThanOrEqual(44);
    // Beside a number, the nearest one gets the touch.
    const { y, height } = boxes[1];
    await page.touchscreen.tap(centers[1] - 20, y + height / 2);
    await expect(page.locator(".result-card").nth(1)).toBeInViewport();
    await expect(page).toHaveURL(/-2$/);
  });

  test("at the top of the page it goes after a short scroll", async ({
    page,
  }) => {
    const { top, arrive } = await waitForSummary(page);
    const before = await top();
    await arrive();
    expect(await top()).toBe(before);
    // The room for a finger around the source is no hidden line.
    await expect(
      page.getByRole("button", { name: "Show full summary" }),
    ).toHaveCount(0);
    const place = page.locator(".overview");
    const { height } = (await place.boundingBox())!;
    await page.emulateMedia({ media: "print" });
    expect((await place.boundingBox())!.height).toBeLessThan(height - 40);
    await page.emulateMedia({ media: "screen" });
    await expect(place).toHaveAttribute("data-reserved", "true");
    await stopScrollAnchoring(page);
    await page.evaluate((y) => {
      window.scrollTo(0, y);
    }, height);
    await expect(place).toHaveAttribute("data-reserved", "false");
    await expect(place).toBeInViewport();
    expect(Math.abs((await top()) - (before - height))).toBeLessThan(1);
  });
});

const longSummaries = {
  "zh-TW": {
    path: "/",
    panel: "AI 摘要",
    expand: "看完整摘要",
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
    test(`a closed summary ends after a sentence in ${locale} at ${width} px`, async ({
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
      // On a wide page, the results below stay where they were. A phone keeps
      // three lines free, and more come with a long sentence.
      const { y, height: full } = (await region.boundingBox())!;
      expect(y).toBe(waiting!.y);
      const grown = full - waiting!.height;
      const line = await summary.evaluate((text) =>
        parseFloat(getComputedStyle(text).lineHeight),
      );
      expect(Math.abs(grown - (width === 390 ? 2 * line : 0))).toBeLessThan(1);
      const seen = await summary.evaluate((text) => {
        const end = text.getBoundingClientRect().bottom + 1;
        const range = document.createRange();
        range.selectNodeContents(text);
        const words = [...range.getClientRects()].filter((r) => r.width > 1);
        const height = parseFloat(getComputedStyle(text).lineHeight);
        return {
          lines: Math.round(text.clientHeight / height),
          cut: words.filter((r) => r.top < end - 2 && r.bottom > end).length,
          sentences: [...text.children].map((sentence) => {
            const { bottom } = sentence.getBoundingClientRect();
            return getComputedStyle(sentence).opacity === "1" && bottom < end;
          }),
        };
      });
      expect(seen.cut).toBe(0);
      expect(seen.sentences).toEqual([true, false]);
      expect(seen.lines).toBeLessThanOrEqual(width === 390 ? 5 : 3);
      // Only somebody who has read all of it can say whether it helps.
      const votes = region.locator(".answer-feedback");
      await expect(votes).toHaveCount(0);
      const rest = summary.locator(":scope > span").last();
      await page.emulateMedia({ media: "print" });
      await expect(rest).toHaveCSS("opacity", "1");
      await expect(summary).toHaveCSS("max-height", "none");
      await page.emulateMedia({ media: null });
      await expect(rest).toHaveCSS("opacity", "0");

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
      await expect(votes).toHaveCount(1);
    });
  }
}

for (const [path, panel, text] of [
  ["/", "AI 摘要", "這次沒有產生摘要。"],
  ["/?lang=en", "AI summary", "No summary was written for this search."],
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
  const panel = page.getByRole("region", { name: "AI 摘要" });
  const expand = panel.getByRole("button", { name: "看完整摘要" });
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
