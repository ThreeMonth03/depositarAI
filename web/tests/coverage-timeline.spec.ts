import { expect, test } from "@playwright/test";

import { coverageAxis } from "../src/coverage-axis";
import { ask, openPanel, pressEnter } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  switchToChinese,
} from "./english-fixture";

const missing = { status: "absent", start: null, end: null } as const;

test("an open timeline follows the page language", async ({ page }) => {
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await ask(page, "River water quality");
  const timeline = await openPanel(page, "Timeline");
  await expect(timeline).toContainText("2020–2025 (from the title)");
  await page.getByRole("button", { name: switchToChinese }).click();
  const tools = page.locator(".condition-tools");
  const panel = tools.getByRole("group", { name: "時間軸", exact: true });
  await expect(panel.getByRole("button")).toHaveCount(5);
  const button = tools.getByRole("button", { name: "時間軸", exact: true });
  await expect(button).toHaveAttribute("aria-expanded", "true");
});

test("one year fills the axis even for a single day", () => {
  const day = "2019-12-31";
  const axis = coverageAxis([{ status: "complete", start: day, end: day }]);
  expect(axis).toEqual({
    first: 2019,
    last: 2019,
    marks: [{ index: 0, left: 0, width: 100, tick: false }],
    missing: [],
  });
});

test("either lone endpoint marks just its year at the original rank", () => {
  const axis = coverageAxis([
    { status: "partial", start: null, end: "1999-3" },
    missing,
    { status: "partial", start: "2000-01-01", end: null },
  ]);
  expect(axis).toEqual({
    first: 1999,
    last: 2000,
    marks: [
      { index: 0, left: 0, width: 50, tick: true },
      { index: 2, left: 50, width: 50, tick: true },
    ],
    missing: [1],
  });
});

test("missing and unreadable dates leave no axis", () => {
  expect(
    coverageAxis([
      missing,
      { status: "invalid", start: "1900, 2020", end: "2024" },
    ]),
  ).toEqual({ marks: [], missing: [0, 1] });
});

test("a day in the last of 300 years occupies one year", () => {
  const day = "2020-12-31";
  const { marks } = coverageAxis([
    { status: "complete", start: "1721", end: "2020" },
    { status: "complete", start: day, end: day },
  ]);
  expect(marks[0]).toMatchObject({ left: 0, width: 100 });
  expect(marks[1].width).toBeCloseTo(100 / 300);
  expect(marks[1].left + marks[1].width).toBeCloseTo(100);
});

test("a keyboard jump opens a folded duplicate at its original rank", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.emulateMedia({ colorScheme: "dark" });
  const cards = sampleCards(5);
  cards[0].temporal_coverage = missing;
  cards[0].presentation = { filename_years: [2099] };
  cards[1].temporal_coverage = {
    status: "partial",
    start: "2000",
    end: null,
  };
  cards[2].title = "River stations";
  cards[2].temporal_coverage = {
    status: "complete",
    start: "1950",
    end: "2020",
  };
  cards[3].title = "Water".repeat(20);
  cards[3].temporal_coverage = {
    status: "partial",
    start: null,
    end: "2005",
  };
  cards[4].temporal_coverage = {
    status: "invalid",
    start: "unknown",
    end: null,
  };
  cards[1].presentation = cards[2].presentation = {
    duplicate_key: "a".repeat(64),
  };
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: 1 })),
  );
  const summary = Promise.withResolvers<void>();
  await page.route("**/api/overview", async (route) => {
    await summary.promise;
    await route.fallback();
  });
  await page.goto("/?lang=en");
  await ask(page, "River water quality");
  const list = page.locator(".results");
  await expect(list.locator(".overview-status")).toBeVisible();
  const requested: string[] = [];
  page.on("request", (request) => {
    // The page may load the map now. It waits until the browser has time.
    if (request.url().includes("/api/")) requested.push(request.url());
  });
  const timeline = await openPanel(page, "Timeline");
  await expect(timeline).toBeFocused();
  const station = { name: "3. River stations", exact: true };
  const row = timeline.getByRole("button", station);
  await expect(
    timeline
      .locator(".coverage-row")
      .filter({ has: page.getByRole("button", station) }),
  ).toContainText("1950–2020");
  summary.resolve();
  await expect(list.locator(".overview-text")).toBeVisible();
  await expect(row).toBeVisible();
  await expect(timeline.getByRole("button")).toHaveCount(5);
  await expect(timeline.locator(".coverage-years")).toHaveText(/1950.*2020/);
  await expect(timeline.locator(".tick")).toHaveCount(2);
  await expect(timeline).toContainText("From 2000 (end unspecified)");
  await expect(timeline).toContainText("Through 2005 (start unspecified)");
  await expect(timeline).toContainText("2 without a clear date");
  await expect(timeline).toContainText("No dates given");
  await expect(timeline).toContainText("The dates couldn’t be read");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  const target = list.locator(".result-card").nth(2);
  await expect(target.locator(".card-rank")).toHaveText("3.");
  await expect(target).toBeHidden();
  await row.press("Enter");
  await expect(target).toBeFocused();
  await expect(target).toBeInViewport();
  await expect(list.locator(".conditions")).toContainText("2020–2025");
  expect(requested).toEqual([]);
});

test("load more recalculates the years and counts all loaded cards", async ({
  page,
}) => {
  const cards = sampleCards(20);
  cards[10].temporal_coverage = {
    status: "complete",
    start: "1900",
    end: "2020",
  };
  await fixture(page, (route) =>
    reply(route, results({ cards: cards.slice(0, 10), relevant_count: 10 })),
  );
  await page.goto("/?lang=en");
  await ask(page, "River water quality");
  const timeline = await openPanel(page, "Timeline");
  await expect(timeline.getByRole("button")).toHaveCount(10);
  await expect(timeline).toContainText("2020–2025 (from the title)");
  await page.route("**/api/turn", (route) =>
    reply(route, results({ cards, relevant_count: 10 })),
  );
  await pressEnter(page.getByRole("button", { name: "Show more results" }));
  await expect(page.locator(".turn-heading").last()).toBeFocused();
  await openPanel(page, "Timeline");
  await expect(timeline.getByRole("button")).toHaveCount(20);
  await expect(timeline.locator(".coverage-years")).toHaveText(/1900.*2025/);
  await expect(timeline.getByRole("button").nth(10)).toContainText(
    "11. Water quality station 11",
  );
});

test("all undated cards stay reachable in Chinese", async ({ page }) => {
  const cards = sampleCards(2);
  for (const card of cards) card.temporal_coverage = missing;
  await fixture(page, (route) => reply(route, results({ cards })));
  await page.goto("/?lang=zh-TW");
  await ask(page, "河川水質");
  const timeline = await openPanel(page, "時間軸");
  await expect(timeline).toContainText("2 筆沒有明確的日期");
  await expect(timeline.locator(".coverage-years")).toHaveCount(0);
  await expect(timeline.getByRole("button")).toHaveCount(2);
  await timeline.getByRole("button").first().click();
  await expect(page.locator(".result-card").first()).toBeFocused();
});
