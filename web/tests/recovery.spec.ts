import { expect, test } from "@playwright/test";

import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import { privateAccess } from "./access-fixture";

const session = {
  token: "recovery-test-session",
  version: 0,
  expires_in: 1800,
  max_turns: 20,
} satisfies PublicSession;
const reply = {
  version: 1,
  context_used: { reference_date: "2026-10-19", timezone: "Asia/Taipei" },
  result: {
    status: "ok",
    message: { text: "搜尋完成" },
    state: {
      topic: "河川水質",
      time: null,
      formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
    },
    timing_ms: { total: 20 },
    search: {
      cards: [
        {
          dataset_id: "recovery-dataset",
          title: "河川水質資料",
          url: "https://data.depositar.io/dataset/recovery-dataset",
          snippet: "公開資料說明",
          organization_title: "測試機構",
          resource_formats: ["CSV"],
          resource_context: [],
          temporal_coverage: { start: null, end: null, status: "absent" },
          condition_status: "match",
          condition_parts: {},
        },
      ],
      relevant_count: null,
      warnings: [],
    },
  },
} satisfies PublicTurnReply;

for (const code of ["session_required", "unavailable"])
  test(`access 401 ${code} offers a manual check rather than a login route`, async ({
    page,
  }) => {
    const calls: string[] = [];
    await page.route("**/api/**", (route) => {
      calls.push(new URL(route.request().url()).pathname);
      return calls.length === 1
        ? route.fulfill({ status: 401, json: { error: { code } } })
        : route.fulfill({
            json: privateAccess,
          });
    });
    await page.goto("/");
    await expect(page.getByRole("alert")).toContainText("暫時無法確認使用狀態");
    await expect(
      page.getByRole("link", { name: "免費登入", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("textbox", { name: "搜尋或追問" }),
    ).toBeDisabled();
    expect(calls).toEqual(["/api/access"]);
    await page.getByRole("button", { name: "重新確認" }).click();
    await expect(
      page.getByRole("textbox", { name: "搜尋或追問" }),
    ).toBeEnabled();
    expect(calls).toEqual(["/api/access", "/api/access"]);
  });

test("invalid successful session replies never allocate a turn or arm an invalid expiry", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  let changed: Record<string, unknown> = {};
  const calls: string[] = [];
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    calls.push(`${route.request().method()} ${path}`);
    return route.fulfill({
      json:
        path === "/api/access"
          ? privateAccess
          : path === "/api/session"
            ? { ...session, ...changed }
            : reply,
    });
  });
  await page.goto("/");
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
  for (const invalid of [
    { token: null },
    { token: "" },
    { token: " " },
    { version: "0" },
    { version: -1 },
    { expires_in: null },
    { expires_in: 0 },
    { expires_in: 2 ** 31 },
    { max_turns: 0 },
    { max_turns: 1.5 },
  ]) {
    changed = invalid;
    calls.length = 0;
    await page.getByRole("textbox", { name: "搜尋或追問" }).fill("河川水質");
    await page.getByRole("button", { name: "送出搜尋" }).click();
    await expect(page.getByRole("alert")).toContainText("請開始新搜尋");
    await expect(
      page.getByRole("textbox", { name: "搜尋或追問" }),
    ).toBeDisabled();
    expect(calls).toEqual(["POST /api/session"]);
    await page.getByRole("button", { name: "＋ 新搜尋" }).click();
  }
  expect(errors).toEqual([]);
});

test("malformed successful turns keep prior results and require an explicit new search", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const invalidResults = [
    {
      ...reply,
      version: 2,
      result: {
        ...reply.result,
        // conditions-v1: null means no format filter; a bare array is legacy.
        state: { ...reply.result.state, formats: ["CSV"] },
      },
    },
    { ...reply, version: "2" },
    { ...reply, version: 1 },
    { ...reply, version: 2, context_used: null },
    { ...reply, version: 2, result: null },
    {
      ...reply,
      version: 2,
      result: {
        ...reply.result,
        state: { ...reply.result.state, time: { start: 2024, end: null } },
      },
    },
    {
      ...reply,
      version: 2,
      result: {
        ...reply.result,
        search: {
          ...reply.result.search,
          cards: [{ ...reply.result.search.cards[0], title: {} }],
        },
      },
    },
    ...[
      undefined,
      null,
      { start: "2024", end: "2024", status: "estimated" },
      { start: null, end: null, status: "complete" },
      { start: null, end: null, status: "invalid" },
      { start: "2024", end: "2024", status: "partial" },
      { start: "2024", end: null, status: "absent" },
      { start: 2024, end: null, status: "partial" },
      { start: "", end: null, status: "partial" },
      { start: "2024", end: null, status: "partial", source: "title" },
      { start: "2024", end: "2024", status: "complete", source: "file" },
    ].map((temporal_coverage) => ({
      ...reply,
      version: 2,
      result: {
        ...reply.result,
        search: {
          ...reply.result.search,
          cards: [{ ...reply.result.search.cards[0], temporal_coverage }],
        },
      },
    })),
    { ...reply, version: 2, result: { ...reply.result, notices: [{}] } },
    {
      ...reply,
      version: 2,
      result: { ...reply.result, timing_ms: { total: "unknown" } },
    },
    { ...reply, version: 2, result: { ...reply.result, timing_ms: {} } },
    {
      ...reply,
      version: 2,
      result: {
        ...reply.result,
        search: { ...reply.result.search, warnings: {} },
      },
    },
    ...[
      {},
      { time: null, place: null, formats: ["CSV"] },
      {
        time: null,
        place: null,
        formats: { mode: "any", include: [1], exclude: [] },
      },
      {
        time: null,
        place: null,
        formats: { mode: "one", include: ["CSV"], exclude: [] },
      },
      {
        time: null,
        place: null,
        formats: { mode: "any", include: [], exclude: [] },
      },
      {
        time: {
          start: "2024",
          end: "2024",
          field: "publication",
          relation: "overlaps",
          endpoints: "inclusive",
        },
        place: null,
        formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
      },
    ].map((applied_conditions) => ({
      ...reply,
      version: 2,
      result: {
        ...reply.result,
        search: { ...reply.result.search, applied_conditions },
      },
    })),
  ];
  let invalid: unknown = null;
  let sessions = 0;
  const turns: { version: number; token: string | undefined }[] = [];
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access")
      return route.fulfill({
        json: privateAccess,
      });
    if (path === "/api/session") {
      if (request.method() === "POST") sessions++;
      return route.fulfill({
        json: {
          ...session,
          token: `session-${sessions}`,
        },
      });
    }
    turns.push({
      version: request.postDataJSON().version,
      token: request.headers().authorization,
    });
    return route.fulfill({
      json: turns.length === 2 ? invalid : reply,
    });
  });
  await page.goto("/");
  for (const changed of invalidResults) {
    invalid = changed;
    sessions = 0;
    turns.length = 0;
    const ask = async () => {
      await page.getByRole("textbox", { name: "搜尋或追問" }).fill("河川水質");
      await page.getByRole("button", { name: "送出搜尋" }).click();
    };
    await ask();
    await expect(
      page.getByRole("textbox", { name: "搜尋或追問" }),
    ).toBeEnabled();
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    await ask();
    await expect(page.getByRole("alert")).toContainText("請開始新搜尋");
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    await expect(
      page.getByRole("textbox", { name: "搜尋或追問" }),
    ).toBeDisabled();
    expect(turns).toHaveLength(2);
    expect(sessions).toBe(1);
    await page.getByRole("button", { name: "＋ 新搜尋" }).click();
    await expect(page.locator(".result-card")).toHaveCount(0);
    await ask();
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    expect(turns).toEqual([
      { version: 0, token: "Bearer session-1" },
      { version: 1, token: "Bearer session-1" },
      { version: 0, token: "Bearer session-2" },
    ]);
    expect(errors).toEqual([]);
    await page.getByRole("button", { name: "新搜尋" }).click();
  }
});

for (const end of ["the website", "the timer"] as const)
  test(`text that was typed stays in the box when ${end} ends the search`, async ({
    page,
  }) => {
    await page.clock.install({ time: new Date("2026-12-24T12:00:00Z") });
    const queries: string[] = [];
    let sessions = 0;
    await page.route("**/api/**", async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === "/api/access") return route.fulfill({ json: privateAccess });
      if (path === "/api/session")
        return route.fulfill({
          json:
            request.method() === "DELETE"
              ? { status: "cleared", trace: null }
              : { ...session, token: `typed-${++sessions}` },
        });
      const { query, version } = request.postDataJSON();
      queries.push(query);
      if (sessions === 1 && query === "只要 CSV")
        return route.fulfill(
          queries.length === 2
            ? { status: 429, json: { error: { code: "rate_limited" } } }
            : { status: 410, json: { error: { code: "session_expired" } } },
        );
      return route.fulfill({ json: { ...reply, version: version + 1 } });
    });

    await page.goto("/");
    const input = page.getByRole("textbox", { name: "搜尋或追問" });
    const submit = async (query: string) => {
      await input.fill(query);
      await input.press("Enter");
    };
    await submit("河川水質");
    await expect(page.locator(".result-card")).toHaveCount(1);
    if (end === "the website") {
      await submit("只要 CSV");
      const retry = page.getByRole("button", { name: "重試這次搜尋" });
      await expect(retry).toBeVisible();
      await input.fill("宜蘭的空氣品質");
      await retry.click();
      await expect(input).toBeDisabled();
      await page.getByRole("button", { name: "開始新搜尋並保留問題" }).click();
    } else {
      await input.fill("宜蘭的空氣品質");
      await page.clock.fastForward(1_800_000);
    }
    await expect(page.locator(".result-card")).toHaveCount(0);
    await expect(input).toBeEnabled();
    await expect(input).toHaveValue("宜蘭的空氣品質");
    await page.getByRole("button", { name: "送出搜尋" }).click();
    await expect(page.locator(".result-card")).toHaveCount(1);
    expect(queries.at(-1)).toBe("宜蘭的空氣品質");
    expect(sessions).toBe(2);
  });
