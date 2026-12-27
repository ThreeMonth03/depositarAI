import type { Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import {
  activeAlert,
  anonymousAccess,
  expiredSession,
  privateAccess,
} from "./access-fixture";
import { ask, askForError, composerReady, submitWithEnter } from "./ask";
import { observeLateReply } from "./late-reply";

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
    await expect(activeAlert(page)).toContainText("暫時無法確認使用狀態");
    await expect(
      page.getByRole("link", { name: "免費登入", exact: true }),
    ).toHaveCount(0);
    await expect(page.getByRole("button", { name: "送出搜尋" })).toBeDisabled();
    expect(calls).toEqual(["/api/access"]);
    await page.getByRole("button", { name: "重新確認" }).click();
    await composerReady(page);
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
    await expect(activeAlert(page)).toContainText("請開始新搜尋");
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
    ...[{}, { code: 7, text: "說明" }].map((notice) => ({
      ...reply,
      version: 2,
      result: { ...reply.result, notices: [notice] },
    })),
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
    await ask(page, "河川水質");
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    await page.getByRole("textbox", { name: "搜尋或追問" }).fill("河川水質");
    await page.getByRole("button", { name: "送出搜尋" }).click();
    await expect(activeAlert(page)).toContainText("請開始新搜尋");
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    await expect(
      page.getByRole("textbox", { name: "搜尋或追問" }),
    ).toBeDisabled();
    expect(turns).toHaveLength(2);
    expect(sessions).toBe(1);
    await page.getByRole("button", { name: "＋ 新搜尋" }).click();
    await expect(page.locator(".result-card")).toHaveCount(0);
    await ask(page, "河川水質");
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    expect(turns).toEqual([
      { version: 0, token: "Bearer session-1" },
      { version: 1, token: "Bearer session-1" },
      { version: 0, token: "Bearer session-2" },
    ]);
    expect(errors).toEqual([]);
    await page.getByRole("button", { name: "＋ 新搜尋" }).click();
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
      if (path === "/api/session" && request.method() === "GET")
        return route.fulfill(expiredSession);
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
            ? { status: 429, json: { error: { code: "quota_exceeded" } } }
            : { status: 410, json: { error: { code: "session_expired" } } },
        );
      return route.fulfill({ json: { ...reply, version: version + 1 } });
    });

    await page.goto("/");
    const input = page.getByRole("textbox", { name: "搜尋或追問" });
    await ask(page, "河川水質");
    await expect(page.locator(".result-card")).toHaveCount(1);
    if (end === "the website") {
      await askForError(page, "只要 CSV");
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

/** Add a field that this page doesn't know to every part of a reply. */
function withNewFields(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(withNewFields);
  if (typeof value !== "object" || value === null) return value;
  const known = Object.entries(value).map(([name, item]) => [
    name,
    withNewFields(item),
  ]);
  return { ...Object.fromEntries(known), newer_field: { include: ["open"] } };
}

async function answerAsNewerSite(route: Route) {
  const response = await route.fetch();
  const value = await response.json();
  const search = value.result?.search;
  if (search) {
    search.warnings.push("newer_warning");
    value.result.notices = [
      { code: "newer_notice", params: { value: 1 }, text: "新的說明。" },
      { code: "__proto__", text: "也是新的說明。" },
      {
        code: "conditions_omitted",
        params: {
          labels: [{ kind: "newer_kind", value: "CC BY-ND" }],
          explanation: "newer_reason",
        },
        text: "",
      },
    ];
  }
  await route.fulfill({ response, json: withNewFields(value) });
}

test("an open page reads the replies of a newer site", async ({ page }) => {
  await page.route("**/api/**", answerAsNewerSite);
  await page.goto("/");
  const question = page.getByRole("textbox", { name: "搜尋或追問" });
  const cards = page.locator(".results").last().locator(".result-card");
  await question.fill("氣候觀測樣本");
  await question.press("Enter");
  await expect(cards).toHaveCount(10);
  // It shows the text of a new notice, and names a condition without a reason.
  await expect(page.locator(".condition-caption")).toHaveText(
    "未套用：CC BY-ND",
  );
  await page.locator(".diagnostics > summary").click();
  await expect(page.locator(".calendar-note")).toHaveText([
    "新的說明。",
    "也是新的說明。",
    "未套用的條件：CC BY-ND。",
  ]);

  await page.getByRole("button", { name: "載入更多結果" }).click();
  await expect(cards).toHaveCount(20);
  const downloaded = page.waitForEvent("download");
  await page.locator(".result-export > summary").click();
  await page.getByRole("button", { name: "下載清單 JSON" }).click();
  await downloaded;

  await composerReady(page);
  await question.fill("只要 CSV");
  await question.press("Enter");
  const remove = page.getByRole("button", { name: "移除條件：CSV" });
  await remove.click();
  await expect(remove).toHaveCount(0);
  await composerReady(page);
  await expect(activeAlert(page)).toHaveCount(0);
  // The summary of the last search can still be on its way.
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("a condition without a name isn't called unchanged", async ({ page }) => {
  const none = { time: null, formats: null };
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const value = await response.json();
    value.result.changes = {
      added: { ...none, newer_field: { include: ["open"] } },
      removed: none,
      kept: {
        ...none,
        formats: { mode: "any", include: ["CSV"], exclude: [] },
      },
    };
    await route.fulfill({ response, json: value });
  });
  await page.goto("/");
  const question = page.getByRole("textbox", { name: "搜尋或追問" });
  await question.fill("氣候觀測樣本");
  await question.press("Enter");
  await expect(page.locator(".result-card").first()).toBeVisible();
  await expect(page.locator(".condition-changes")).toHaveCount(0);
});

test("a recovered reply with a new status field is still a full reply", async ({
  page,
}) => {
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return route.fulfill({ json: privateAccess });
    if (path !== "/api/session") return route.abort("connectionreset");
    return route.fulfill({
      json:
        request.method() === "POST"
          ? session
          : { ...reply, status: "committed" },
    });
  });
  await page.goto("/");
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill("河川水質");
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.locator(".result-card")).toHaveCount(1);
  await expect(activeAlert(page)).toHaveCount(0);
});

test("a long new field doesn't use up the budget of the filters", async ({
  page,
}) => {
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const value = await response.json();
    const { publisher } = value.result.state;
    if (publisher) publisher.note = "x".repeat(4000);
    await route.fulfill({ response, json: value });
  });
  await page.goto("/");
  const question = page.getByRole("textbox", { name: "搜尋或追問" });
  await question.fill("樣本觀測");
  await question.press("Enter");
  const filters = page.locator(".results").last();
  for (const [index, field] of ["發布者", "語言"].entries()) {
    await filters.getByRole("button", { name: "更多", exact: true }).click();
    await filters.getByRole("button", { name: field, exact: true }).click();
    const editor = filters.getByRole("form");
    await editor.getByRole("checkbox").first().check();
    await editor
      .getByRole("button", { name: "套用並搜尋", exact: true })
      .click();
    await expect(
      filters.getByRole("button", { name: /^移除條件：/ }),
    ).toHaveCount(index + 1);
  }
});

test("New search clears the tab before DELETE or a late answer", async ({
  page,
}) => {
  const answer = Promise.withResolvers<void>();
  await page.addInitScript(() => {
    Math.random = () => 0;
    const schedule = window.setTimeout;
    Object.defineProperty(window, "setTimeout", {
      value(handler: TimerHandler, delay: number, ...args: unknown[]) {
        if (delay === 2000) {
          document.documentElement.dataset.retry = String(delay);
          return schedule(handler, 0, ...args);
        }
        return schedule(handler, delay, ...args);
      },
    });
  });
  let deletes = 0;
  const deletion = Promise.withResolvers<void>();
  const processed = await observeLateReply(page, "POST", "/api/turn");
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  await page.route("**/api/session", async (route) => {
    if (route.request().method() === "POST")
      return route.fulfill({ json: session });
    expect(route.request().method()).toBe("DELETE");
    expect(route.request().headers().authorization).toBe(
      "Bearer " + session.token,
    );
    if (++deletes > 1) return route.fulfill({ status: 204 });
    await deletion.promise;
    return route.fulfill({
      status: 429,
      headers: { "Retry-After": "2" },
      json: { error: { code: "session_busy" } },
    });
  });
  await page.route("**/api/turn", async (route) => {
    await answer.promise;
    return route.fulfill({ json: reply });
  });
  try {
    await page.goto("/?lang=en");
    const input = page.getByRole("textbox");
    await expect(input).toHaveAttribute("autocomplete", "off");
    const sent = page.waitForRequest("**/api/turn");
    await input.fill("Private question");
    await submitWithEnter(page);
    await sent;
    await input.fill("Private draft");
    await page.evaluate(() => {
      sessionStorage.setItem("depositar.verification.query", "Private text");
    });
    const deleting = page.waitForRequest(
      (request) => request.method() === "DELETE",
    );
    await page.getByRole("button", { name: "New search" }).click();
    await deleting;
    await expect(input).toHaveValue("");
    await expect(page.locator(".message, .search-progress")).toHaveCount(0);
    expect(
      await page.evaluate(() => [
        sessionStorage.getItem("depositar.search"),
        sessionStorage.getItem("depositar.verification.query"),
      ]),
    ).toEqual([null, null]);
    answer.resolve();
    await processed();
    await expect(page.locator(".result-card")).toHaveCount(0);
    await composerReady(page);
    deletion.resolve();
    await expect(page.locator("html")).toHaveAttribute("data-retry", "2000");
    await expect.poll(() => deletes).toBe(2);
    await expect(activeAlert(page)).toHaveCount(0);
    await page.goto("/help");
    await page.goBack();
    await composerReady(page);
    await expect(input).toHaveValue("");
    await expect(page.locator(".message, .switch-question")).toHaveCount(0);
  } finally {
    answer.resolve();
    deletion.resolve();
  }
});

for (const code of ["rate_limited", "challenge_required", "lost"]) {
  test(`reset during opening ends the wait for ${code}`, async ({ page }) => {
    const gate = Promise.withResolvers<void>();
    const busy = code === "rate_limited";
    const processed = await observeLateReply(page, "POST", "/api/session");
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: privateAccess }),
    );
    await page.route("**/api/session", async (route) => {
      if (!busy) await gate.promise;
      if (code === "lost") {
        await route.abort("connectionreset");
        return;
      }
      await route.fulfill({
        status: busy ? 429 : 403,
        headers: { "Retry-After": "30" },
        json: { error: { code } },
      });
    });
    try {
      await page.goto("/?lang=en");
      const opening = page.waitForRequest("**/api/session");
      await page.getByRole("textbox").fill("Rain");
      await submitWithEnter(page);
      await opening;
      if (busy) await expect(page.locator(".progress-hint")).toBeVisible();
      await page.getByRole("button", { name: "New search" }).click();
      await composerReady(page);
      gate.resolve();
      if (code === "lost") {
        await expect(activeAlert(page)).toContainText("couldn’t confirm");
      } else {
        await processed();
        await expect(activeAlert(page)).toHaveCount(0);
      }
    } finally {
      gate.resolve();
    }
  });
}

for (const recovered of [true, false]) {
  test(`a lost deletion survives another reset and retries once, success=${recovered}`, async ({
    page,
  }) => {
    const deleted: string[] = [];
    let opened = 0;
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: privateAccess }),
    );
    await page.route("**/api/session", (route) => {
      const request = route.request();
      if (request.method() === "POST")
        return route.fulfill({
          json: { ...session, token: `session-${++opened}` },
        });
      deleted.push(request.headers().authorization);
      if (deleted.length === 1 || (!recovered && deleted.length === 3))
        return route.abort("connectionreset");
      return route.fulfill({ status: 204 });
    });
    await page.route("**/api/turn", (route) => route.fulfill({ json: reply }));
    await page.goto("/?lang=en");
    const reset = page.getByRole("button", { name: "New search" });
    const warning = page.getByText("We couldn’t confirm", { exact: false });
    await ask(page, "Rain");
    await reset.click();
    await expect(warning).toBeVisible();
    await ask(page, "Rivers");
    await reset.click();
    await expect.poll(() => deleted).toHaveLength(2);
    await expect(warning).toBeVisible();
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect.poll(() => deleted).toHaveLength(3);
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect(warning).toHaveCount(recovered ? 0 : 1);
    expect(deleted).toEqual([
      "Bearer session-1",
      "Bearer session-2",
      "Bearer session-1",
    ]);
    expect(
      await page.evaluate(() => sessionStorage.getItem("depositar.search")),
    ).toBeNull();
  });
}

test("a changed visitor loses both pending texts on return", async ({
  page,
}) => {
  const answer = Promise.withResolvers<void>();
  let changed = false;
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: changed ? anonymousAccess : privateAccess }),
  );
  await page.route("**/api/session", (route) =>
    route.fulfill({ json: session }),
  );
  await page.route("**/api/turn", async (route) => {
    await answer.promise;
    await route.fulfill({ json: reply }).catch(() => {});
  });
  try {
    await page.goto("/?lang=en");
    const input = page.getByRole("textbox");
    const sent = page.waitForRequest("**/api/turn");
    await input.fill("Private question");
    await submitWithEnter(page);
    await sent;
    await input.fill("Private draft");
    changed = true;
    await page.evaluate(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    await expect(activeAlert(page)).toContainText("access was renewed");
    await expect(input).toHaveValue("");
    await expect(page.locator(".message, .switch-question")).toHaveCount(0);
  } finally {
    answer.resolve();
  }
});

test("a failed reset replaces the retry offer for the previous turn", async ({
  page,
}) => {
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  await page.route("**/api/session", (route) =>
    route.request().method() === "DELETE"
      ? route.fulfill({ status: 502 })
      : route.fulfill({ json: session }),
  );
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      status: 429,
      json: { error: { code: "quota_exceeded" } },
    }),
  );
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  await input.fill("河川水質");
  await submitWithEnter(page);
  const retry = page.getByRole("button", { name: "重試這次搜尋" });
  await expect(retry).toBeVisible();
  await page.getByRole("button", { name: "＋ 新搜尋" }).click();
  await expect(activeAlert(page)).toContainText("無法確認網站");
  await expect(retry).toHaveCount(0);
  await expect(input).toBeEnabled();
});

test("a restored page can search before the old turn finishes", async ({
  page,
}) => {
  let release = () => {};
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  const processed = await observeLateReply(page, "POST", "/api/turn");
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  await page.route("**/api/session", (route) =>
    route.fulfill({ json: session }),
  );
  await page.route("**/api/turn", async (route) => {
    if (route.request().postDataJSON().query === "舊問題") await hold;
    await route.fulfill({ json: reply });
  });
  try {
    await page.goto("/");
    const input = page.getByRole("textbox");
    const old = page.waitForRequest("**/api/turn");
    await input.fill("舊問題");
    await submitWithEnter(page);
    await old;
    await page.evaluate(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    await expect(input).toBeEnabled();
    const next = page.waitForRequest("**/api/turn");
    await input.fill("新問題");
    await input.press("Enter");
    expect((await next).postDataJSON().version).toBe(0);
    await expect(page.locator(".result-card")).toBeVisible();
    release();
    await processed();
    await expect(page.locator(".message")).toHaveCount(2);
    await expect(page.locator(".transcript")).not.toContainText("舊問題");
  } finally {
    release();
  }
});

test("a 204 without proof offers another read, never another POST", async ({
  page,
}) => {
  const calls: string[] = [];
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    calls.push("GET");
    return route.fulfill({ status: 204 });
  });
  await page.route("**/api/turn", (route) => {
    calls.push("POST");
    expect(route.request().headers()["x-search-turn"]).toMatch(/^v2:/);
    return route.abort("connectionreset");
  });
  await page.goto("/");
  const box = page.getByRole("textbox", { name: "搜尋或追問" });
  await box.fill("氣候資料");
  await box.press("Enter");
  await expect(activeAlert(page)).toContainText(
    "無法確認網站是否已回覆這個問題",
  );
  const check = page.getByRole("button", { name: "查看搜尋結果" });
  await check.click();
  await expect(check).toBeEnabled();
  await expect(box).toHaveValue("氣候資料");
  expect(calls).toEqual(["POST", "GET", "GET"]);
});
