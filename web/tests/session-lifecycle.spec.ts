import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Reply } from "../src/api/endpoints";
import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import {
  activeAlert,
  expiredSession,
  newSession,
  pauseClock,
  privateAccess,
} from "./access-fixture";
import { composerReady, newSearch, submit } from "./ask";
import { sendAccess, serveAccess } from "./fixture-replies";
import { reconnect, sendLostAnswer } from "./late-reply";

function reply(version: number, referenceDate: string): Reply {
  return {
    version,
    context_used: { reference_date: referenceDate, timezone: "Asia/Taipei" },
    result: {
      status: "ok",
      message: { text: "搜尋完成" },
      state: { topic: "河川水質", time: null, formats: null },
      timing_ms: { total: 20 },
      search: {
        cards: [
          {
            dataset_id: "session-lifecycle-test",
            title: "測試河川水質",
            url: "https://data.depositar.io/dataset/session-lifecycle-test",
            snippet: "測試資料說明",
            organization_title: "測試單位",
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
  };
}

test("a new search deletes the session and starts another at version zero", async ({
  page,
}) => {
  let sessions = 0;
  const turns: { query: string; version: number; authorization?: string }[] =
    [];
  const deleted: string[] = [];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return sendAccess(route, privateAccess);
    if (path === "/api/session" && request.method() === "POST")
      return route.fulfill({
        json: {
          token: `session-${++sessions}`,
          version: 0,
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession,
      });
    if (path === "/api/session" && request.method() === "DELETE") {
      deleted.push(request.headers().authorization);
      return route.fulfill({ status: 204 });
    }
    if (path !== "/api/turn")
      throw new Error(`unexpected request: ${request.method()} ${path}`);
    const { query, version } = request.postDataJSON();
    turns.push({
      query,
      version,
      authorization: request.headers().authorization,
    });
    return route.fulfill({ json: reply(version + 1, "2026-10-29") });
  });

  await page.goto("/");
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
  await submit(page, "河川水質");
  await expect(page.locator(".message")).toHaveCount(2);
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await composerReady(page);
  await submit(page, "只要 CSV");
  await expect(page.locator(".message")).toHaveCount(4);
  await composerReady(page);
  await newSearch(page).click();
  await expect(page.locator(".message")).toHaveCount(0);
  await expect(page.locator(".result-card")).toHaveCount(0);
  await expect.poll(() => deleted).toEqual(["Bearer session-1"]);
  await submit(page, "氣候");
  await expect(page.locator(".message")).toHaveCount(2);
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await composerReady(page);
  expect(sessions).toBe(2);
  expect(turns).toEqual([
    { query: "河川水質", version: 0, authorization: "Bearer session-1" },
    { query: "只要 CSV", version: 1, authorization: "Bearer session-1" },
    { query: "氣候", version: 0, authorization: "Bearer session-2" },
  ]);
});

for (const [path, outcome] of [
  ["/api/session", "sends no message with the old session"],
  ["/api/turn", "doesn't show the old reply"],
])
  test(`a page restored just after ${path} answers ${outcome}`, async ({
    page,
  }) => {
    let accessChecks = 0;
    await page.route("**/api/**", (route) => {
      switch (new URL(route.request().url()).pathname) {
        case "/api/access":
          accessChecks++;
          return sendAccess(route, privateAccess);
        case "/api/session":
          return route.fulfill({
            json: {
              token: "session-restored",
              version: 0,
              expires_in: 1800,
              max_turns: 20,
            } satisfies PublicSession,
          });
        default:
          return route.fulfill({ json: reply(1, "2026-10-29") });
      }
    });
    // Restoring clears the session. Do it one microtask later each time, so
    // that it also falls between two steps of the search.
    await page.addInitScript((answered) => {
      const { fetch } = window;
      const { json } = Response.prototype;
      let delay = 0;
      let restored = false;
      window.fetch = (input, init) => {
        if (input === "/api/session") restored = false;
        if (input === "/api/turn" && restored)
          document.documentElement.dataset.lateTurn = String(delay);
        return fetch(input, init);
      };
      Response.prototype.json = function () {
        const body = json.call(this);
        if (new URL(this.url).pathname === answered)
          void body.then(async () => {
            for (let i = 0; i < delay; i++) await undefined;
            delay++;
            restored = true;
            window.dispatchEvent(
              new PageTransitionEvent("pageshow", { persisted: true }),
            );
          });
        return body;
      };
    }, path);
    await page.goto("/");
    const input = page.getByRole("textbox", { name: "搜尋或追問" });
    for (let delay = 0; delay < 16; delay++) {
      await expect(input).toBeEnabled();
      await submit(page, "河川水質");
      await expect.poll(() => accessChecks).toBe(delay + 2);
      await expect(input).toBeEnabled();
      await expect(
        page.locator(".message"),
        `restored after ${delay} microtasks`,
      ).toHaveCount(0);
    }
    await expect(page.locator("html")).not.toHaveAttribute("data-late-turn");
  });

for (const outcome of ["success", "unavailable", "identity_refused"] as const)
  test(`local expiry discards a late ${outcome} response and a new search uses a fresh session`, async ({
    page,
  }) => {
    await page.clock.install({ time: new Date("2026-10-16T12:00:00Z") });
    await page.clock.pauseAt(new Date("2026-10-16T12:00:01Z"));

    let release = () => {};
    const hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    const answered = Promise.withResolvers<void>();
    const calls: string[] = [];
    let sessions = 0;
    const turns: {
      authorization: string | undefined;
      version: number;
      query: string;
    }[] = [];
    function sessionResponse(route: Route) {
      if (route.request().method() === "GET")
        return route.fulfill(expiredSession);
      return route.fulfill({
        json: {
          token: `session-lifecycle-${++sessions}`,
          version: 0,
          expires_in: 5,
          max_turns: 20,
        } satisfies PublicSession,
      });
    }
    await page.route("**/api/**", async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      calls.push(`${request.method()} ${path}`);
      if (path === "/api/access") return sendAccess(route, privateAccess);
      if (path === "/api/session") return sessionResponse(route);
      if (path !== "/api/turn")
        throw new Error(`unexpected request: ${request.method()} ${path}`);
      const body = request.postDataJSON();
      turns.push({
        authorization: request.headers().authorization,
        version: body.version,
        query: body.query,
      });
      if (turns.length === 2) {
        await hold;
        return route
          .fulfill(
            outcome === "success"
              ? { json: reply(2, "2026-10-18") }
              : {
                  status: outcome === "unavailable" ? 503 : 401,
                  json: {
                    error: {
                      code:
                        outcome === "unavailable"
                          ? "unavailable"
                          : "authentication_required",
                    },
                  },
                },
          )
          .finally(answered.resolve);
      }
      return route.fulfill({
        json: reply(1, sessions === 1 ? "2026-10-16" : "2026-10-17"),
      });
    });

    try {
      await page.goto("/");
      await expect(
        page.getByRole("textbox", { name: "搜尋或追問" }),
      ).toBeEnabled();
      await submit(page, "河川水質");
      await expect(page.locator(".result-card")).toHaveCount(1);
      const helpLink = page
        .getByRole("banner")
        .getByRole("link", { name: "使用說明", exact: true });
      const help = page.getByRole("main", { name: "使用說明" });
      const back = page.getByRole("link", { name: "返回搜尋" });
      const today = help.locator('[data-value="clock"]');
      await helpLink.click();
      await expect(today).toHaveText("2026 年 10 月 16 日");
      await back.click();

      const pendingTurn = page.waitForRequest(
        (request) =>
          new URL(request.url()).pathname === "/api/turn" &&
          request.postDataJSON().query === "只要 CSV",
      );
      await submit(page, "只要 CSV");
      await pendingTurn;
      await page.clock.runFor(5000);
      const expiryMessage = "先前的搜尋已到期，可以重新送出保留的問題。";
      const expired = page.locator(".state-notice");
      await expect(expired.locator("p").first()).toHaveText(expiryMessage);
      await expect(page.locator(".transcript")).not.toContainText(
        /河川水質|只要 CSV/,
      );
      await expect(page.locator(".result-card")).toHaveCount(0);
      const input = page.getByRole("textbox", { name: "搜尋或追問" });
      await expect(page.locator(".search-progress")).toHaveCount(0);
      expect(
        await page.evaluate(() => sessionStorage.getItem("depositar.search")),
      ).toBeNull();

      // The old answer is still on its way, and the box is open.
      await expect(input).toBeEnabled();
      await expect(input).toHaveValue("只要 CSV");
      await expect(page.locator("button.reset")).toHaveCount(0);
      await expect(expired.locator("p").first()).toHaveText(expiryMessage);
      await expect(page.locator(".message")).toHaveCount(0);
      await expect(page.locator(".result-card")).toHaveCount(0);
      await helpLink.click();
      await expect(help).toBeVisible();
      await expect(today).toHaveCount(0);
      await back.click();
      await expect(input).toHaveValue("只要 CSV");
      await expect(
        page.getByRole("link", { name: "免費登入", exact: true }),
      ).toHaveCount(0);
      expect(calls).toEqual([
        "GET /api/access",
        "POST /api/session",
        "POST /api/turn",
        "POST /api/turn",
        "GET /api/session",
      ]);

      await submit(page, "氣候");
      const expectNewSearch = async () => {
        await expect(activeAlert(page)).toHaveCount(0);
        await expect(page.locator(".message")).toHaveCount(2);
        await expect(page.locator(".message").first()).toContainText("氣候");
        await expect(page.locator(".result-card")).toHaveCount(1);
        await expect(input).toHaveValue("");
      };
      await expectNewSearch();
      release();
      await answered.promise;
      await expectNewSearch();
      await helpLink.click();
      await expect(today).toHaveText("2026 年 10 月 17 日");
      await back.click();
      expect(sessions).toBe(2);
      expect(turns).toEqual([
        {
          authorization: "Bearer session-lifecycle-1",
          version: 0,
          query: "河川水質",
        },
        {
          authorization: "Bearer session-lifecycle-1",
          version: 1,
          query: "只要 CSV",
        },
        {
          authorization: "Bearer session-lifecycle-2",
          version: 0,
          query: "氣候",
        },
      ]);
      expect(calls).toEqual([
        "GET /api/access",
        "POST /api/session",
        "POST /api/turn",
        "POST /api/turn",
        "GET /api/session",
        "POST /api/session",
        "POST /api/turn",
      ]);
    } finally {
      release();
    }
  });

type Result = Reply["result"];

// A valid, exportable reply, so a later turn shows the existing snapshot rule.
for (const next of ["reply", "message"] as const)
  test(`a session past its end accepts no ${next} before its timer fires`, async ({
    page,
  }) => {
    const opened = new Date("2026-10-16T12:00:00Z");
    await page.clock.install({ time: opened });
    const held = Promise.withResolvers<void>();
    const turns: { token?: string; version: number; query: string }[] = [];
    let sessions = 0;
    await serveAccess(page);
    await page.route("**/api/session", (route) =>
      route.fulfill(
        route.request().method() === "GET"
          ? expiredSession
          : { json: { ...newSession, token: `late-timer-${++sessions}` } },
      ),
    );
    await page.route("**/api/turn", async (route) => {
      const { version, query } = route.request().postDataJSON();
      const token = route.request().headers().authorization;
      turns.push({ token, version, query });
      if (next === "reply" && version === 1) await held.promise;
      await route.fulfill({ json: reply(version + 1, "2026-10-16") });
    });
    // The clock of a computer that slept moves on, but its timers don't.
    const wake = () =>
      page.clock.setSystemTime(new Date(opened.getTime() + 3_600_000));
    const cards = page.locator(".result-card");
    const input = page.getByRole("textbox", { name: "搜尋或追問" });

    await page.goto("/");
    await submit(page, "河川水質");
    await expect(cards).toHaveCount(1);
    await composerReady(page);
    if (next === "reply") {
      await submit(page, "只要 CSV");
      await expect.poll(() => turns.length).toBe(2);
      await wake();
      held.resolve();
    } else {
      await wake();
      await submit(page, "只要 CSV");
    }
    await expect(
      page.getByText("先前的搜尋已到期，可以重新送出保留的問題。"),
    ).toBeVisible();
    await expect(input).toHaveValue("只要 CSV");
    await expect(cards).toHaveCount(0);
    expect(turns).toHaveLength(next === "reply" ? 2 : 1);
    await page.getByRole("button", { name: "送出搜尋" }).click();
    await expect(cards).toHaveCount(1);
    expect(turns.at(-1)).toEqual({
      token: "Bearer late-timer-2",
      version: 0,
      query: "只要 CSV",
    });
  });

function appliedReply(
  version: number,
  time: { start: string; end: string },
  format: string,
): Reply {
  const conditions = {
    time: {
      ...time,
      field: "data_coverage" as const,
      relation: "overlaps" as const,
      endpoints: "inclusive" as const,
    },
    place: null,
    formats: { mode: "any" as const, include: [format], exclude: [] },
  };
  const base = reply(version, "2026-12-04");
  return {
    ...base,
    context_used: {
      ...base.context_used,
      reference_time: "2026-12-04T08:00:00+00:00",
    },
    result: {
      ...base.result,
      state: {
        topic: "河川水質",
        time,
        formats: { mode: "any" as const, include: [format], exclude: [] },
      },
      search: {
        ...base.result.search!,
        cards: [
          {
            ...base.result.search!.cards[0],
            rank: 1,
            metadata_modified: "2025-01-01T00:00:00Z",
            resource_formats: [format],
          },
        ],
        parsed_conditions: conditions,
        applied_conditions: conditions,
      },
    },
  };
}

function withoutSearch(
  status: "clarification_required" | "rejected",
  message: string,
  _reason: string,
  previous: Result,
): Result {
  return {
    status,
    message: { text: message },
    state: previous.state,
    timing_ms: { total: 5 },
    search: null,
  };
}

async function scriptTurns(
  page: Page,
  respond: (query: string, version: number) => Reply,
) {
  const turns: { query: string; version: number }[] = [];
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return sendAccess(route, privateAccess);
    if (path === "/api/session")
      return route.fulfill({
        json: {
          token: "conditions-session",
          version: 0,
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession,
      });
    const { query, version } = request.postDataJSON();
    turns.push({ query, version });
    return route.fulfill({
      headers: { "X-BFF-Revision": "test" },
      json: respond(query, version),
    });
  });
  return turns;
}

const RIVER = "找 2024 年河川水質資料，只要 CSV";

function riverTurns(query: string, version: number): Reply {
  const first = appliedReply(1, { start: "2024", end: "2024" }, "CSV");
  if (query === RIVER) return first;
  const base = (result: Result): Reply =>
    ({
      version: version + 1,
      context_used: { reference_date: "2026-12-04", timezone: "Asia/Taipei" },
      result,
    }) satisfies PublicTurnReply;
  if (query === "改成最近，只要 PDF")
    return base(
      withoutSearch(
        "clarification_required",
        "「最近」指多久？",
        "ambiguous_time",
        first.result,
      ),
    );
  if (query === "今天天氣如何")
    return base(
      withoutSearch(
        "rejected",
        "這個問題不在資料集搜尋範圍。",
        "off_topic",
        first.result,
      ),
    );
  if (query === "還是最近")
    return base(
      withoutSearch(
        "clarification_required",
        "可以指定「最近」的時間範圍嗎？",
        "ambiguous_time",
        first.result,
      ),
    );
  if (query === "最近一年")
    return appliedReply(
      version + 1,
      { start: "2025-12-04", end: "2026-12-04" },
      "PDF",
    );
  throw new Error(`unscripted query: ${query}`);
}

test("a clarification and a rejected reply keep the earlier result and its conditions", async ({
  page,
}) => {
  const turns = await scriptTurns(page, riverTurns);
  await page.goto("/");
  await submit(page, RIVER);
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  const csv = page.locator(".menu-item").filter({ hasText: "下載清單（CSV）" });
  await expect(csv).toBeEnabled();

  await submit(page, "改成最近，只要 PDF");
  const notice = page.locator(".turn-notice").first();
  await expect(notice).toContainText("新條件尚未套用");
  await expect(page.locator(".message.assistant").last()).toContainText(
    "「最近」指多久？",
  );
  // The earlier cards stay open and readable; export keeps its snapshot rule,
  // which this turn invalidates.
  await expect(page.locator(".previous-results")).toHaveCount(0);
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await expect(page.locator(".result-card")).toContainText("測試河川水質");
  await expect(csv).toBeDisabled();
  await expect(page.locator(".results .conditions")).toBeVisible();
  await expect(page.locator(".results .conditions")).toContainText(
    "資料涵蓋與 2024 年重疊",
  );
  await expect(page.locator(".results .conditions")).toContainText(
    "至少列有 CSV",
  );

  await submit(page, "今天天氣如何");
  await expect(page.locator(".message")).toHaveCount(6);
  const rejected = page.locator(".turn-notice").last();
  await expect(rejected).toHaveText("這次沒有套用新條件。");
  await expect(page.locator(".message.assistant").last()).toContainText(
    "這個問題不在資料集搜尋範圍。",
  );
  // The clarification text remains in the transcript beside the new reply.
  await expect(page.locator(".message.assistant").nth(1)).toContainText(
    "「最近」指多久？",
  );
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await expect(csv).toBeDisabled();

  await submit(page, "還是最近");
  await expect(page.locator(".message")).toHaveCount(8);
  const latestQuestion = page.locator(".message.assistant").last();
  await expect(latestQuestion).toContainText("可以指定「最近」的時間範圍嗎？");

  await submit(page, "最近一年");
  await expect(page.locator(".message")).toHaveCount(10);
  await expect(notice).toContainText("新條件尚未套用");
  await expect(page.locator(".message.assistant").nth(1)).toContainText(
    "「最近」指多久？",
  );
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await expect(csv).toBeEnabled();
  // The website server advances the version on every admitted turn, whatever its status.
  expect(turns).toEqual([
    { query: RIVER, version: 0 },
    { query: "改成最近，只要 PDF", version: 1 },
    { query: "今天天氣如何", version: 2 },
    { query: "還是最近", version: 3 },
    { query: "最近一年", version: 4 },
  ]);
});

test("a stale reply is a protocol error and never restores the old session", async ({
  page,
}) => {
  let stale = true;
  const turns = await scriptTurns(page, (query, version) => {
    const first = appliedReply(1, { start: "2024", end: "2024" }, "CSV");
    if (query === RIVER || query === "改成最近，只要 PDF")
      return riverTurns(query, version);
    if (stale) {
      stale = false;
      // The version repeats the request: a clarification that did not advance.
      return {
        ...first,
        version,
        result: withoutSearch(
          "clarification_required",
          "「最近」指多久？",
          "ambiguous_time",
          first.result,
        ),
      };
    }
    throw new Error(`unscripted query: ${query}`);
  });
  await page.goto("/");
  await submit(page, RIVER);
  await expect(page.locator(".result-card:visible")).toHaveCount(1);

  await submit(page, "改成最近，只要 PDF");
  const question = page.locator(".message.assistant").nth(1);
  await expect(question).toContainText("「最近」指多久？");

  await submit(page, "最近一年");
  await expect(activeAlert(page)).toContainText("無法讀取回覆");
  // The failed turn adds its question only; no assistant reply is committed.
  await expect(page.locator(".message")).toHaveCount(5);
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  await expect(
    page.getByRole("textbox", { name: "搜尋或追問" }),
  ).toBeDisabled();
  await expect(question).toContainText("「最近」指多久？");
  await expect(question).toContainText("新條件尚未套用");
  await expect(page.locator(".results .conditions")).toContainText(
    "資料涵蓋與 2024 年重疊",
  );

  await newSearch(page).click();
  await expect(page.locator(".message")).toHaveCount(0);
  await expect(page.locator(".result-card")).toHaveCount(0);
  await expect(activeAlert(page)).toHaveCount(0);

  await submit(page, RIVER);
  await expect(page.locator(".message")).toHaveCount(2);
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  expect(turns).toEqual([
    { query: RIVER, version: 0 },
    { query: "改成最近，只要 PDF", version: 1 },
    { query: "最近一年", version: 2 },
    { query: RIVER, version: 0 },
  ]);
});

test("a clarification is answered from the same input at 320 CSS px without a pointer", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  const turns = await scriptTurns(page, riverTurns);
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  await expect(input).toBeEnabled();
  const announcementSelector = ".turn-announcement";
  const announcement = page.locator(announcementSelector);
  // Record what the single polite region would announce.
  await page.evaluate((selector) => {
    const region = document.querySelector(selector)!;
    const spoken: string[] = [];
    Object.assign(window, { spoken });
    new MutationObserver(() => {
      const text = region.textContent?.trim();
      if (text && text !== "正在處理你的搜尋") spoken.push(text);
    }).observe(region, {
      childList: true,
      characterData: true,
      subtree: true,
    });
  }, announcementSelector);
  const spoken = () =>
    page.evaluate(() => (window as unknown as { spoken: string[] }).spoken);

  await input.focus();
  await page.keyboard.type(RIVER);
  await page.keyboard.press("Enter");
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await composerReady(page);
  await expect(page.getByRole("heading", { name: "搜尋結果" })).toBeFocused();
  await input.focus();
  await page.keyboard.type("改成最近，只要 PDF");
  await page.keyboard.press("Enter");
  const notice = page.locator(".turn-notice").last();
  await expect(notice).toContainText("新條件尚未套用");
  await composerReady(page);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  // The note is plain text: it adds no control and takes no focus.
  await expect(notice.locator("a, button, input, [tabindex]")).toHaveCount(0);
  await expect(announcement).toHaveText("「最近」指多久？ 新條件尚未套用。");
  // The menu of the list has its own empty region beside the announcement.
  await expect(page.locator("[aria-live], [role='status']")).toHaveCount(2);
  await expect(page.locator(".result-export [aria-live]")).toBeEmpty();
  await expect(page.getByRole("status")).toHaveCount(0);

  await expect(
    page.getByRole("heading", { name: "補充搜尋條件" }),
  ).toBeFocused();
  await input.focus();
  await page.keyboard.type("最近一年");
  await page.keyboard.press("Enter");
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await expect(page.locator(".result-card")).toHaveCount(2);
  const latest = page.locator(".results").last();
  await expect(latest).toContainText("至少列有 PDF");
  await expect(latest).toContainText(
    "資料涵蓋與 2025 年 12 月 4 日～2026 年 12 月 4 日重疊",
  );
  await expect(announcement).toHaveText("搜尋完成，1 筆符合條件。");
  expect(await spoken()).toEqual([
    "搜尋完成，1 筆符合條件。",
    "「最近」指多久？ 新條件尚未套用。",
    "搜尋完成，1 筆符合條件。",
  ]);
  expect(turns.map(({ query }) => query)).toEqual([
    RIVER,
    "改成最近，只要 PDF",
    "最近一年",
  ]);
});

for (const cause of [
  "RAM migration",
  "schema mismatch",
  "Redis outage",
] as const)
  test(`retains the conversation and requires an explicit new search after ${cause}`, async ({
    page,
  }) => {
    let sessions = 0;
    let deletes = 0;
    const outage = cause === "Redis outage";
    let storeUnavailable = outage;
    const turns: { token: string; version: number; query: string }[] = [];

    function sessionResponse(route: Route) {
      const request = route.request();
      if (request.method() === "POST")
        return route.fulfill({
          json: {
            token: `cutover-fixture-${++sessions}`,
            version: 0,
            expires_in: 1800,
            max_turns: 20,
          } satisfies PublicSession,
        });
      if (request.method() === "DELETE") {
        deletes++;
        return storeUnavailable
          ? route.fulfill({
              status: 503,
              json: { error: { code: "session_store_unavailable" } },
            })
          : route.fulfill({ json: { status: "cleared", trace: null } });
      }
      if (request.method() === "GET") {
        expect(storeUnavailable).toBe(true);
        return route.fulfill({
          status: 503,
          json: { error: { code: "session_store_unavailable" } },
        });
      }
      return route.abort();
    }

    await page.route("**/api/**", async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === "/api/access") return sendAccess(route, privateAccess);
      if (path === "/api/session") return sessionResponse(route);
      if (path !== "/api/turn") throw new Error(`unexpected request: ${path}`);
      const { query, version } = request.postDataJSON();
      turns.push({ token: request.headers().authorization, version, query });
      if (version === 1)
        return storeUnavailable
          ? route.fulfill({
              status: 503,
              json: { error: { code: "session_store_unavailable" } },
            })
          : route.fulfill(expiredSession);
      return route.fulfill({ json: reply(1, "2026-10-29") });
    });

    await page.goto("/");
    const input = page.getByRole("textbox", { name: "搜尋或追問" });
    await expect(input).toBeEnabled();
    await submit(page, "河川水質");
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    await composerReady(page);
    await submit(page, "只要 CSV");
    await expect(
      page.getByText(
        storeUnavailable
          ? "無法確認網站是否已回覆這個問題。"
          : "本次搜尋已到期，請開始新搜尋。",
      ),
    ).toBeVisible({ timeout: 17_000 });
    await expect(input).toBeDisabled();
    await expect(page.locator(".message")).toHaveCount(3);
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    expect(sessions).toBe(1);
    expect(deletes).toBe(0);
    expect(turns).toEqual([
      { token: "Bearer cutover-fixture-1", version: 0, query: "河川水質" },
      { token: "Bearer cutover-fixture-1", version: 1, query: "只要 CSV" },
    ]);

    const reset = newSearch(page);
    if (storeUnavailable) {
      await reset.click();
      await expect(activeAlert(page)).toContainText("無法確認網站");
      await expect(page.locator(".message")).toHaveCount(0);
      expect(sessions).toBe(1);
      storeUnavailable = false;
    } else await reset.click();
    await expect(page.locator(".message")).toHaveCount(0);
    await expect(input).toBeEnabled();
    await submit(page, "氣候");
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    await composerReady(page);
    await expect(page.locator(".message")).toHaveCount(2);
    expect(sessions).toBe(2);
    // The page asks again for what the store couldn't delete.
    await expect.poll(() => deletes).toBe(outage ? 2 : 1);
    await expect(activeAlert(page)).toHaveCount(0);
    expect(turns).toHaveLength(3);
    expect(turns[2]).toEqual({
      token: "Bearer cutover-fixture-2",
      version: 0,
      query: "氣候",
    });
  });

for (const failure of [
  "before commit",
  "after commit",
  "after snapshot expiry",
  "during lookup",
  "with a gateway error",
]) {
  test(`reconciles a disconnected turn ${failure} using its original token`, async ({
    page,
  }) => {
    let sessions = 0;
    await pauseClock(page);
    let interrupted = 0;
    let attempt: string | undefined;
    const token = "Bearer interrupted-fixture";
    const uncommitted =
      failure === "before commit" || failure === "with a gateway error";
    const expired = failure === "after snapshot expiry";
    const lookups: { authorization: string; attempt: string }[] = [];
    const csvReply = appliedReply(2, { start: "2020", end: "2025" }, "CSV");
    csvReply.result.search!.cards[0].title = "本輪 CSV 搜尋結果";

    function sessionResponse(route: Route) {
      const request = route.request();
      const headers = request.headers();
      if (request.method() === "POST") {
        sessions++;
        return route.fulfill({
          json: {
            token: "interrupted-fixture",
            version: 0,
            expires_in: 1800,
            max_turns: 20,
          } satisfies PublicSession,
        });
      }
      if (request.method() === "GET") {
        lookups.push({
          authorization: headers.authorization,
          attempt: headers["x-search-turn"],
        });
        if (failure === "during lookup") return route.fulfill({ status: 409 });
        if (uncommitted)
          return route.fulfill({
            status: 204,
            headers: { "X-Search-Turn-Status": "not_admitted" },
          });
        if (expired) return sendLostAnswer(route, 2);
        return route.fulfill({
          headers: { "X-BFF-Revision": "b" },
          json: csvReply,
        });
      }
      return route.abort();
    }

    await page.route("**/api/**", async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      const headers = request.headers();
      if (path === "/api/access") return sendAccess(route, privateAccess);
      if (path === "/api/session") return sessionResponse(route);
      if (path !== "/api/turn") throw new Error(`unexpected request: ${path}`);
      const body = request.postDataJSON();
      expect(headers.authorization).toBe(token);
      if (body.version === 0)
        return route.fulfill({ json: reply(1, "2026-12-04") });
      if (expired && body.version === 2) {
        expect(body.query).toBe("查看目前結果");
        return route.fulfill({ json: reply(3, "2026-12-04") });
      }
      expect(body).toMatchObject({ query: "只要 CSV", version: 1, top_k: 10 });
      if (++interrupted === 1) {
        attempt = headers["x-search-turn"];
        if (failure === "with a gateway error")
          return route.fulfill({ status: 502, body: "Bad Gateway" });
        return route.abort("connectionreset");
      }
      expect(headers["x-search-turn"]).toBe(attempt);
      return route.fulfill({
        headers: { "X-BFF-Revision": "b" },
        json: csvReply,
      });
    });

    await page.goto("/");
    const input = page.getByRole("textbox", { name: "搜尋或追問" });
    await expect(input).toBeEnabled();
    await submit(page, "河川水質");
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    await submit(page, "只要 CSV");
    await reconnect(page, 625);
    const retry = page.getByRole("button", { name: "重試這次搜尋" });
    if (failure === "during lookup") {
      await expect(activeAlert(page)).toContainText(
        "搜尋已到期或狀態不同步，請開始新搜尋。",
      );
      await expect(input).toBeDisabled();
      await expect(page.locator(".result-card:visible")).toHaveCount(1);
    } else if (expired) {
      await expect(page.locator(".message").last()).toContainText(
        "這個問題已經有回覆，但網站沒有保留",
      );
      await expect(page.locator(".result-card:visible")).toHaveCount(1);
      await expect(retry).toHaveCount(0);
      await composerReady(page);
      await submit(page, "查看目前結果");
      await expect(page.locator(".message")).toHaveCount(6);
      await composerReady(page);
    } else {
      await expect(page.locator(".message")).toHaveCount(4);
      await expect(page.locator(".result-card:visible")).toContainText(
        "本輪 CSV 搜尋結果",
      );
      await composerReady(page);
    }
    await expect(retry).toHaveCount(0);
    expect(attempt).toMatch(/^v2:1:[a-f0-9]{32}$/);
    expect(lookups).toEqual([
      { authorization: token, attempt: attempt?.slice(3) },
      // Without the answer, the page reads what the site still has.
      ...(expired ? [{ authorization: token }] : []),
    ]);
    expect(sessions).toBe(1);
    expect(interrupted).toBe(uncommitted ? 2 : 1);
  });
}
