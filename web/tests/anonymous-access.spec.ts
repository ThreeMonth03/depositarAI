import { getEventListeners } from "node:events";

import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { decodeReply } from "../src/api/decode-replies";
import { requestAccess, safePublisherUrl } from "../src/api/endpoints";
import {
  ApiError,
  classifySearchError,
  messageWithWait,
} from "../src/api/errors";
import { fetchApi } from "../src/api/http";
import { sendTurn } from "../src/api/turn";
import type { LocalizedText } from "../src/locale";
import { getSiteAddress, localize } from "../src/locale";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import {
  activeAlert,
  anonymousAccess,
  newSession,
  pauseClock,
  privateAccess,
  rejectedReply,
  submitRivers,
} from "./access-fixture";
import { results } from "./english-fixture";
import { sendAccess } from "./fixture-replies";
import { reconnect } from "./late-reply";

async function expectNoLogin(page: Page) {
  await expect(page.getByRole("link", { name: /登入|登出/ })).toHaveCount(0);
  await expect(page.locator('a[href^="/auth/"]')).toHaveCount(0);
}

test("anonymous mode lets guests search without any login or logout link", async ({
  page,
}) => {
  const calls: string[] = [];
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    calls.push(path);
    if (path === "/api/access") return sendAccess(route, anonymousAccess);
    return route.fulfill({
      json: path === "/api/session" ? newSession : rejectedReply,
    });
  });
  await page.goto("/");
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
  await expect(page.locator('[data-value="allowance"]')).toHaveCount(0);
  await expectNoLogin(page);
  await submitRivers(page);
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  await expectNoLogin(page);
  expect(calls).toEqual(["/api/access", "/api/session", "/api/turn"]);
});

test("a guest clicks for each question after the protected ones run out", async ({
  page,
}) => {
  const attempts: string[] = [];
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/access") return sendAccess(route, anonymousAccess);
    if (path === "/api/session") return route.fulfill({ json: newSession });
    const attempt = route.request().headers()["x-search-turn"];
    attempts.push(attempt);
    return attempt.startsWith("v2:")
      ? route.fulfill({
          status: 409,
          json: { error: { code: "attempt_capacity" } },
        })
      : route.fulfill({ json: rejectedReply });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText(
    "自動重試已結束，你可以再試一次。",
  );
  // The entry counts each one that the page sends.
  expect(attempts).toEqual([expect.stringMatching(/^v2:0:/)]);
  await page.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  expect(attempts).toEqual([
    expect.stringMatching(/^v2:0:/),
    expect.stringMatching(/^0:/),
  ]);
});

for (const [code, retryAfter, message, wait] of [
  [
    "guest_quota_exceeded",
    "300",
    "本小時的搜尋次數已用完。",
    "約 5 分鐘後可以重試。",
  ],
  [
    "guest_quota_exceeded",
    null,
    "本小時的搜尋次數已用完。",
    /^(\d 秒後|現在)可以重試。$/,
  ],
  ["rate_limited", "60", "短時間內的搜尋太多。", /^\d+ 秒後可以重試。$/],
  [
    "network_quota_exceeded",
    "600",
    "你所在的網路（例如學校或公司）共用的搜尋次數已用完。",
    "約 10 分鐘後可以重試。",
  ],
  [
    "global_quota_exceeded",
    "3000",
    "所有訪客共用的搜尋次數已用完。",
    "約 50 分鐘後可以重試。",
  ],
] as const)
  test(`anonymous ${code} ${retryAfter ? "names the reset" : "asks to wait"} without suggesting login`, async ({
    page,
  }) => {
    let turns = 0;
    await page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/access") return sendAccess(route, anonymousAccess);
      if (path === "/api/session") return route.fulfill({ json: newSession });
      turns++;
      return route.fulfill({
        status: 429,
        headers: retryAfter ? { "Retry-After": retryAfter } : {},
        json: { error: { code } },
      });
    });
    await page.goto("/");
    await submitRivers(page);
    const alert = page.locator(".state-notice");
    const reason = alert.locator("> p").first();
    await expect(reason).toContainText(message);
    // On the screen, the wait stands only in the line below.
    await expect(reason.locator(".sr-only")).toHaveText(wait);
    await expect(alert.locator(".retry-countdown")).toHaveText(wait);
    await expect(alert).not.toContainText("登入");
    await expectNoLogin(page);
    const button = alert.getByRole("button", { name: "重試這次搜尋" });
    await expect(button).toBeDisabled();
    expect(turns).toBe(1);
  });

test("a failed search lookup shows the gateway reference", async ({ page }) => {
  await page.route("**/api/**", (route) => {
    const request = route.request();
    if (request.url().endsWith("/api/access"))
      return sendAccess(route, anonymousAccess);
    if (request.url().endsWith("/api/turn"))
      return route.fulfill({
        status: 504,
        headers: { "X-Request-ID": "0123456789abcdef".repeat(2) },
      });
    return route.fulfill({
      json: request.method() === "GET" ? { status: "failed" } : newSession,
    });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(page.locator(".state-notice")).toContainText(
    "參考編號 0123456789ab",
  );
});

test("the alert identifies the failed turn, not the open session", async ({
  page,
}) => {
  const id = "0123456789abcdef".repeat(2);
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/turn")
      return route.fulfill({
        status: 413,
        headers: { "X-Request-ID": id },
        json: { error: { code: "invalid_request" } },
      });
    if (path === "/api/access") return sendAccess(route, anonymousAccess);
    return route.fulfill({
      headers: { "X-Request-ID": "a".repeat(32) },
      json: newSession,
    });
  });
  await page.goto("/");
  await submitRivers(page);
  const alert = page.locator(".state-notice");
  await expect(alert).toContainText("你的問題太長");
  await expect(alert).toContainText("參考編號 0123456789ab");
  await expect(alert).not.toContainText(id);
  await expect(alert).not.toContainText("aaaaaaaaaaaa");
  await expect(
    alert.getByRole("button", { name: "重試這次搜尋" }),
  ).toBeEnabled();
});

const refusal = {
  ...rejectedReply.result,
  message: { code: "off_topic" as const, params: {} },
};
const nothing = { cards: [], relevant_count: null };
const unranked = results({
  warnings: ["rerank_fallback"],
  relevant_count: null,
});
const omitted = {
  code: "conditions_omitted" as const,
  params: { labels: [{ kind: "literal" as const, value: "免費" }] },
};
for (const [kind, result, found] of [
  ["a refusal", refusal, true],
  [
    "a question about the subject",
    {
      ...refusal,
      status: "clarification_required" as const,
      message: { code: "missing_topic" as const, params: {} },
    },
    true,
  ],
  ["an empty list", results(nothing), false],
  [
    "an empty list without a search by meaning",
    results({ ...nothing, warnings: ["vector_recall_unavailable"] }),
    true,
  ],
  ["a list", results(), false],
  [
    "a list with a filter left out",
    { ...results(), notices: [omitted] },
    false,
  ],
  ["a list in the order of the index", unranked, true],
  [
    "a plain search",
    {
      ...results({ applied_conditions: null, relevant_count: null }),
      status: "degraded" as const,
      message: { code: "degraded" as const, params: {} },
    },
    true,
  ],
  [
    "help in distress",
    { ...refusal, message: { code: "distress" as const, params: {} } },
    false,
  ],
  ["a recovered refusal", refusal, false],
  ["a recovered list in the order of the index", unranked, false],
] as const)
  test(`${kind} ${found ? "shows" : "has no"} reference to its log`, async ({
    page,
  }) => {
    const lookup = kind.startsWith("a recovered");
    if (lookup) await pauseClock(page);
    const reply = {
      ...rejectedReply,
      version: kind === "help in distress" ? 0 : 1,
      result,
    };
    const headers = { "X-Request-ID": "0123456789abcdef".repeat(2) };
    await page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/access") return sendAccess(route, anonymousAccess);
      if (path === "/api/turn")
        return lookup ? route.abort() : route.fulfill({ headers, json: reply });
      return route.request().method() === "GET"
        ? route.fulfill({ headers, json: reply })
        : route.fulfill({ json: newSession });
    });
    await page.goto("/");
    await submitRivers(page);
    if (lookup) await reconnect(page, 625);
    const text = page.locator(".assistant").locator(".message-text, .results");
    await expect(text.first()).not.toBeEmpty();
    await expect(page.getByText("參考編號")).toHaveCount(found ? 1 : 0);
    if (found)
      await expect(text.first()).toContainText("（參考編號 0123456789ab）");
  });

for (const body of ['{"version":1}', "{"]) {
  test(`an unreadable successful reply keeps its check and reference (${body})`, async () => {
    const original = globalThis.fetch;
    const id = "0123456789abcdef".repeat(2);
    globalThis.fetch = async () =>
      new Response(body, { headers: { "X-Request-ID": id } });
    try {
      const sent = await sendTurn(
        {
          query: "climate",
          version: 0,
          timezone: "UTC",
          top_k: 10,
          attempt: "a".repeat(32),
        },
        "session",
        () => true,
        () => {},
      );
      if (!sent || !("reply" in sent)) throw new Error("expected reply");
      const session = {
        token: "session",
        version: 0,
        expires_in: 60,
        max_turns: 20,
      };
      let failure: unknown;
      try {
        decodeReply(sent.reply, session, sent.requestId);
      } catch (error) {
        failure = error;
      }
      expect(failure).toMatchObject({
        message: "invalid_turn_response",
        requestId: id,
      });
      const { message, recovery } = classifySearchError(failure);
      expect(recovery).toBe("reset");
      for (const m of [en("", ""), zhTW("", "")]) {
        expect(localize(message, m)).toBe(
          m.unreadableReply + m.requestReference(id.slice(0, 12)),
        );
      }
    } finally {
      globalThis.fetch = original;
    }
  });
}
test("a refusal shows only a valid short request reference", async () => {
  const original = globalThis.fetch;
  const id = "0123456789abcdef".repeat(2);
  try {
    for (const status of [400, 403, 413, 429, 503]) {
      for (const header of [id, "private", id.toUpperCase(), null]) {
        globalThis.fetch = async () =>
          new Response(
            JSON.stringify({
              error: { code: "busy", request_id: "b".repeat(32) },
            }),
            {
              status,
              headers: header ? { "X-Request-ID": header } : {},
            },
          );
        const error = await fetchApi(
          "/api/turn",
          {},
          undefined,
          "POST",
          5000,
        ).catch((reason: unknown) => reason);
        expect(error).toBeInstanceOf(ApiError);
        const { recovery, message } = classifySearchError(error);
        expect(recovery).toBe("retry");
        for (const text of [
          localize(message, en("Example", "Example"), "en"),
          localize(message, zhTW("Example", "Example"), "zh-TW"),
        ]) {
          expect(text).not.toMatch(/connection dropped|連線中斷|private/i);
          if (header === id) expect(text).toContain(id.slice(0, 12));
          else expect(text).not.toContain(id.slice(0, 12));
          expect(text).not.toContain(id);
          expect(text).not.toContain("bbbbbbbbbbbb");
        }
      }
    }
  } finally {
    globalThis.fetch = original;
  }
});

test("an answer of the site is never called a lost connection", () => {
  const m = en("Example", "Example");
  for (const [status, code, expected] of [
    [421, "misdirected_request", m.requestRefused],
    [404, "not_found", m.replyUnknown],
    [500, "unavailable", m.replyUnknown],
  ] as const) {
    const { message } = classifySearchError(new ApiError(status, code));
    expect(localize(message, m, "en")).toBe(expected);
  }
});

test("a search limit names the wait only without a countdown below it", () => {
  const inBoth = (message: LocalizedText) => [
    localize(message, en("Example", "Example"), "en"),
    localize(message, zhTW("Example", "Example"), "zh-TW"),
  ];
  for (const code of ["rate_limited", "quota_exceeded"] as const) {
    const { message } = classifySearchError(new ApiError(429, code, 300));
    for (const text of inBoth(message)) {
      expect(text).not.toMatch(/\d|try|再試/i);
      if (code === "quota_exceeded") expect(text).toContain("Example");
    }
  }
  const limited = new ApiError(429, "rate_limited", 300);
  expect(inBoth(messageWithWait(limited))).toEqual([
    "Too many searches in a short time. Try again in about 5 minutes.",
    "短時間內的搜尋太多。約 5 分鐘後可以再試。",
  ]);
});

test("a countdown changes from minutes to seconds in the last two", () => {
  const texts = [294, 120, 119, 51, 1].map((seconds) =>
    [en, zhTW].map((messages) => messages("", "").retryLater(seconds)),
  );
  expect(texts).toEqual([
    ["You can try again in about 5 minutes.", "約 5 分鐘後可以重試。"],
    ["You can try again in about 2 minutes.", "約 2 分鐘後可以重試。"],
    ["You can try again in 119 seconds.", "119 秒後可以重試。"],
    ["You can try again in 51 seconds.", "51 秒後可以重試。"],
    ["You can try again in 1 second.", "1 秒後可以重試。"],
  ]);
});

test("a session read stays fresh and stops with the visitor", async () => {
  const original = globalThis.fetch;
  const controller = new AbortController();
  let sent: RequestInit | undefined;
  globalThis.fetch = async (_, options) => {
    sent = options;
    return Response.json({});
  };
  try {
    await fetchApi(
      "/api/session",
      undefined,
      "session",
      "GET",
      5000,
      undefined,
      controller.signal,
    );
    expect(sent).toMatchObject({ cache: "no-store", redirect: "error" });
    controller.abort();
    expect(sent?.signal?.aborted).toBe(true);
  } finally {
    globalThis.fetch = original;
  }
});

for (const first of ["Stop", "timeout"]) {
  test(`without any, ${first} interrupts a pending body once`, async () => {
    const original = globalThis.fetch;
    const { any, timeout } = AbortSignal;
    const stop = new AbortController();
    const deadline = new AbortController();
    const reason = new Error(first);
    let combined: AbortSignal | undefined;
    Object.defineProperty(AbortSignal, "any", { value: undefined });
    AbortSignal.timeout = () => deadline.signal;
    globalThis.fetch = async (_, init) => {
      combined = init?.signal ?? undefined;
      return new Response(
        new ReadableStream({
          start(body) {
            combined!.addEventListener("abort", () => {
              body.error(combined!.reason);
            });
          },
        }),
      );
    };
    try {
      const response = await fetchApi(
        "/api/session",
        {},
        undefined,
        "POST",
        5000,
        undefined,
        stop.signal,
      );
      const read = response.json();
      const [winner, other] =
        first === "Stop" ? [stop, deadline] : [deadline, stop];
      winner.abort(reason);
      await expect(read).rejects.toBe(reason);
      for (const input of [stop, deadline])
        expect(getEventListeners(input.signal, "abort")).toHaveLength(0);
      other.abort();
      expect(combined!.reason).toBe(reason);
    } finally {
      globalThis.fetch = original;
      Object.defineProperty(AbortSignal, "any", { value: any });
      AbortSignal.timeout = timeout;
    }
  });
}

test("without any, an already stopped session keeps its reason", async () => {
  const original = globalThis.fetch;
  const { any } = AbortSignal;
  const reason = new Error("Stop");
  Object.defineProperty(AbortSignal, "any", { value: undefined });
  globalThis.fetch = async (_, init) => {
    init!.signal!.throwIfAborted();
    return Response.json({});
  };
  try {
    await expect(
      fetchApi(
        "/api/session",
        {},
        undefined,
        "POST",
        5000,
        undefined,
        AbortSignal.abort(reason),
      ),
    ).rejects.toBe(reason);
  } finally {
    globalThis.fetch = original;
    Object.defineProperty(AbortSignal, "any", { value: any });
  }
});

test("maintenance uses the server clock and displays its reopening", async () => {
  const original = globalThis.fetch;
  const clock = Date.now;
  const start = Date.UTC(2026, 0, 1);
  const reopening = start + 30_000;
  const date = new Date(start).toUTCString();
  try {
    for (const [server, offset, seconds] of [
      [date, 300_000, 30],
      [date, -300_000, 30],
      [undefined, 500, 30],
      ["invalid", 1500, 29],
      ["0", 1500, 29],
      [undefined, 300_000, 0],
    ] as const) {
      Date.now = () => start + offset;
      globalThis.fetch = async () =>
        Response.json(
          { error: { code: "public_entry_maintenance" } },
          {
            status: 503,
            headers: {
              "Retry-After": new Date(reopening).toUTCString(),
              ...(server ? { Date: server } : {}),
            },
          },
        );
      const error = await fetchApi(
        "/api/turn",
        {},
        undefined,
        "POST",
        5000,
      ).catch((reason: unknown) => reason);
      expect(error).toMatchObject({ retryAfterSeconds: seconds });
      if (server === date) {
        expect(error).toMatchObject({ maintenanceUntil: reopening });
        const { message } = classifySearchError(error);
        const strings = en("Example", "Example");
        const time = new Intl.DateTimeFormat("en", {
          hour: "2-digit",
          minute: "2-digit",
          hourCycle: "h23",
        }).format(reopening);
        expect(localize(message, strings, "en")).toBe(
          strings.maintenanceUntil(time),
        );
      }
    }
  } finally {
    Date.now = clock;
    globalThis.fetch = original;
  }
});

test("a fractional retry hint takes precedence over the body", async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () =>
    Response.json(
      { error: { code: "busy", retry_after_seconds: 1 } },
      { status: 429, headers: { "Retry-After": "2.1" } },
    );
  try {
    await expect(
      fetchApi("/api/turn", {}, undefined, "POST", 5000),
    ).rejects.toMatchObject({ retryAfterSeconds: 3 });
  } finally {
    globalThis.fetch = original;
  }
});

test("a stalled upload leaves the decision to send again to the visitor", async () => {
  const original = globalThis.fetch;
  const calls: string[] = [];
  globalThis.fetch = async (_, options) => {
    calls.push(options!.method!);
    return Response.json(
      { error: { code: "request_timeout" } },
      { status: 408 },
    );
  };
  try {
    const error = await sendTurn(
      {
        query: "water",
        version: 0,
        timezone: "UTC",
        top_k: 10,
        attempt: "a".repeat(32),
      },
      "session",
      () => true,
      () => {},
      3,
      undefined,
      false,
    ).catch((reason: unknown) => reason);
    expect(calls).toEqual(["POST"]);
    const { message, recovery } = classifySearchError(error);
    expect(recovery).toBe("retry");
    expect(localize(message, en("Example", "Example"), "en")).toBe(
      "The site didn’t get your question. You can send it again.",
    );
    expect(localize(message, zhTW("Example", "Example"), "zh-TW")).toBe(
      "網站沒有收到你的問題，請再送出一次。",
    );
  } finally {
    globalThis.fetch = original;
  }
});

test("a contract mismatch asks for time to update the site", () => {
  const error = new ApiError(409, "public_entry_contract_changed");
  const { message, recovery } = classifySearchError(error);
  expect(recovery).toBe("retry");
  expect(localize(message, en("Example", "Example"), "en")).toBe(
    "The site is being updated, or it isn’t set up correctly. Try again in a few minutes.",
  );
  expect(localize(message, zhTW("Example", "Example"), "zh-TW")).toBe(
    "網站正在更新，或設定有誤，請過幾分鐘再試。",
  );
});

test("an unavailable session store keeps the search", () => {
  const error = new ApiError(503, "session_store_unavailable");
  expect(classifySearchError(error, anonymousAccess, true).recovery).toBe(
    "retry",
  );
});

test("a publisher link must start at the catalog", () => {
  const publisher = getSiteAddress() + "/organization/river-center";
  expect(safePublisherUrl(publisher)).toBe(publisher);
  expect(
    safePublisherUrl("https://example.test/?next=" + publisher),
  ).toBeUndefined();
});

test("access cannot mix a private identity and guest limits", async () => {
  const original = globalThis.fetch;
  try {
    for (const access of [
      { ...privateAccess, principal: { kind: "private", id: "a".repeat(64) } },
      { ...anonymousAccess, limits: { turns: null, window_seconds: 3600 } },
    ]) {
      globalThis.fetch = async () => Response.json(access);
      await expect(requestAccess()).rejects.toThrow("invalid_access_response");
    }
  } finally {
    globalThis.fetch = original;
  }
});

test("an anonymous identity refusal starts over instead of asking for login", async ({
  page,
}) => {
  let accessChecks = 0;
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/access") {
      accessChecks++;
      return accessChecks === 1
        ? sendAccess(route, anonymousAccess)
        : route.fulfill({
            status: 401,
            json: { error: { code: "authentication_required" } },
          });
    }
    if (path === "/api/session") return route.fulfill({ json: newSession });
    return route.fulfill({
      status: 401,
      json: { error: { code: "authentication_required" } },
    });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText("已在其他分頁變更");
  await expect(
    page.getByRole("heading", { name: "免費登入後開始搜尋" }),
  ).toHaveCount(0);
  await expectNoLogin(page);
  // A later access check refused the same way reports the site unavailable.
  await page.evaluate(() =>
    window.dispatchEvent(
      new PageTransitionEvent("pageshow", { persisted: true }),
    ),
  );
  await expect(activeAlert(page)).toContainText("目前無法連線到搜尋服務");
  await expectNoLogin(page);
});

test("a user principal never enables search", async ({ page }) => {
  const user = { kind: "user", id: "b".repeat(64) };
  // The schema has no such principal, so `sendAccess` would refuse it.
  await page.route("**/api/**", (route) =>
    route.fulfill({ json: { ...anonymousAccess, principal: user } }),
  );
  await page.goto("/");
  await expect(activeAlert(page)).toContainText("目前無法連線到搜尋服務");
  await expect(page.getByRole("button", { name: "送出搜尋" })).toBeDisabled();
  await expectNoLogin(page);
});

for (const address of ["/auth/login", "https://attacker.example/login"])
  test(`search works and never links to the login address ${address}`, async ({
    page,
  }) => {
    const calls: string[] = [];
    await page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      calls.push(path);
      return route.fulfill({
        json:
          path === "/api/access"
            ? { ...anonymousAccess, login_url: address }
            : path === "/api/session"
              ? newSession
              : rejectedReply,
      });
    });
    await page.goto("/");
    await submitRivers(page);
    await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
    await expect(activeAlert(page)).toHaveCount(0);
    await expectNoLogin(page);
    expect(await page.content()).not.toContain(address);
    expect(calls).toEqual(["/api/access", "/api/session", "/api/turn"]);
  });
