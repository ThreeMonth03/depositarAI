import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import { timeEdit, wholeUnits } from "../src/result-conditions";
import { privateAccess } from "./access-fixture";
import { ask } from "./ask";
import { sendAccess } from "./fixture-replies";

type Time = { start: string | null; end: string | null } | null;

async function mockSearch(page: Page, times: Time[], versions?: number[]) {
  let turn = 0;
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return sendAccess(route, privateAccess);
    if (path === "/api/session")
      return route.fulfill({
        json: {
          token: "time-label-test-session",
          version: 0,
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession,
      });
    if (turn >= times.length) throw new Error("unexpected search request");
    return route.fulfill({
      json: {
        version: request.postDataJSON().version + 1,
        search_versions: versions?.slice(0, turn + 1),
        context_used: { reference_date: "2026-10-14", timezone: "Asia/Taipei" },
        result: {
          status: "ok",
          message: { text: "搜尋完成" },
          state: {
            topic: "河川水質",
            time: times[turn++],
            formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
          },
          timing_ms: { total: 10 },
          notices: [],
          search: {
            cards: [],
            relevant_count: null,
            warnings: [],
          },
        },
      } satisfies PublicTurnReply,
    });
  });
}

const retained = (page: Page) =>
  page
    .locator(".results")
    .last()
    .locator(".result-details")
    .getByText("目前保留：");

test("restore names and returns the period of the chosen search", async ({
  page,
}) => {
  const year = { start: "2024", end: "2024" };
  const month = { start: "2024-03", end: "2024-03" };
  await mockSearch(page, [year, month, year], [1, 2, 3]);
  await page.goto("/");
  await ask(page, "找2024年的河川水質");
  await expect(retained(page)).toContainText("2024 年");
  await ask(page, "改查2024年3月");
  await expect(retained(page)).toContainText("2024 年 3 月");
  const restore = page.getByRole("button", {
    name: "回到這個搜尋（第 1 次）：河川水質 · 2024 年 · CSV",
    exact: true,
  });
  const sent = page.waitForRequest("**/api/turn");
  await restore.click();
  expect((await sent).postDataJSON().edit).toEqual({
    op: "restore",
    version: 1,
  });
  await expect(retained(page)).toHaveText("目前保留：河川水質 · 2024 年 · CSV");
  await expect(page.locator(".restore-search").last()).toHaveAccessibleName(
    "回到這個搜尋（第 2 次）：河川水質 · 2024 年 3 月 · CSV",
  );
});

test("equal year, month and day endpoints display once at their original precision", async ({
  page,
}) => {
  const cases = [
    {
      time: { start: "2024", end: "2024" },
      query: "找2024年的河川水質",
      label: "2024 年",
    },
    {
      time: { start: "2024-03", end: "2024-03" },
      query: "改查2024年3月",
      label: "2024 年 3 月",
    },
    {
      time: { start: "2024-03-15", end: "2024-03-15" },
      query: "改查2024年3月15日",
      label: "2024 年 3 月 15 日",
    },
    {
      time: { start: "2024-3", end: "2024-03" },
      query: "只查同一個3月",
      label: "2024 年 3 月",
    },
    {
      time: { start: "2024-03", end: "2024-3" },
      query: "同一個3月的資料",
      label: "2024 年 3 月",
    },
    {
      time: { start: "2024-3-1", end: "2024-03-01" },
      query: "只查3月1日",
      label: "2024 年 3 月 1 日",
    },
    {
      time: { start: "2024-03-01", end: "2024-3-1" },
      query: "同一個3月1日的資料",
      label: "2024 年 3 月 1 日",
    },
  ];
  await mockSearch(
    page,
    cases.map(({ time }) => time),
  );
  await page.goto("/");
  for (const { query, label } of cases) {
    await ask(page, query);
    await expect(retained(page)).toHaveText(
      `目前保留：河川水質 · ${label} · CSV`,
    );
  }
  await page.locator(".previous-results summary").first().click();
  await expect(
    page.locator(".results").first().getByText("目前保留："),
  ).toHaveText("目前保留：河川水質 · 2024 年 · CSV");
  await expect(page.getByRole("note", { name: "時間條件變更" })).toHaveCount(0);
});

test("year ranges, mixed precision and open endpoints retain their meaning", async ({
  page,
}) => {
  await mockSearch(page, [
    { start: "2020", end: "2024" },
    { start: "2024-03", end: "2024-12" },
    { start: "2024-03", end: "2025-01-15" },
    { start: "2024", end: "2024-01-01" },
    { start: "2024-03", end: "2024-03-01" },
    { start: "2024", end: null },
    { start: null, end: "2024" },
    null,
  ]);
  await page.goto("/");
  for (const [query, label] of [
    ["找2020到2024年的河川水質", "2020～2024 年"],
    ["改查2024年3月到12月", "2024 年 3 月～2024 年 12 月"],
    ["改查2024年3月到2025年1月15日", "2024 年 3 月～2025 年 1 月 15 日"],
    ["改查2024年到1月1日", "2024 年～2024 年 1 月 1 日"],
    ["改查2024年3月到3月1日", "2024 年 3 月～2024 年 3 月 1 日"],
    ["改查2024年以後", "2024 年起"],
    ["改查截至2024年的資料", "截至 2024 年"],
  ]) {
    await ask(page, query);
    await expect(retained(page)).toHaveText(
      `目前保留：河川水質 · ${label} · CSV`,
    );
  }
  await ask(page, "取消時間限制");
  await expect(retained(page)).toHaveText("目前保留：河川水質 · CSV");
});

test("a catalog period retains the four digits of an early year", () => {
  expect(wholeUnits("0999-01-01", "0999-12-31")).toEqual(["0999", "0999"]);
  expect(wholeUnits("0999-2", "0999-02-28")).toEqual(["0999-02", "0999-02"]);
});

test("a chosen day stays exact beside an open end or a whole year", () => {
  for (const [start, end, sent] of [
    ["2024-02-17", "", { start: "2024-02-17", end: null }],
    ["", "2024-02-29", { start: null, end: "2024-02" }],
    ["2023", "2024-03-02", { start: "2023-01-01", end: "2024-03-02" }],
  ] as const)
    expect(timeEdit(start, end).period).toEqual(sent);
  // Whole years need no days.
  expect(timeEdit("2023", "2024-12")).toEqual({
    group: "time",
    start_year: 2023,
    end_year: 2024,
  });
});

test("a full date range fits narrow mobile screens without an extra change log", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  await mockSearch(page, [{ start: "2020-01-15", end: "2024-12-20" }]);
  await page.goto("/");
  await ask(page, "找2020年1月15日到2024年12月20日的河川水質");
  await page.getByText("關於這次結果").click();
  await expect(retained(page)).toHaveText(
    "目前保留：河川水質 · 2020 年 1 月 15 日～2024 年 12 月 20 日 · CSV",
  );
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await expect(page.getByRole("note", { name: "時間條件變更" })).toHaveCount(0);
});
