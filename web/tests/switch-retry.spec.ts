import type { Page, Request, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { manualRetryUntil } from "../src/api/busy-retry";
import {
  ApiError,
  classifySearchError,
  isVerificationRequired,
} from "../src/api/errors";
import { sendTurn } from "../src/api/turn";
import {
  activeAlert,
  anonymousAccess,
  expiredSession,
  pauseClock,
} from "./access-fixture";
import { composerReady, submit } from "./ask";
import { serveAccess } from "./fixture-replies";
import { observeLateReply, observeRequests, reconnect } from "./late-reply";

test.describe.configure({ mode: "parallel" });

test("maintenance honors the full manual retry deadline", () => {
  const now = Date.now();
  const error = new ApiError(503, "public_entry_maintenance", 45);
  expect(manualRetryUntil(error)).toBeGreaterThanOrEqual(now + 45000);
  expect(
    manualRetryUntil(new ApiError(503, "upstream_unavailable", 45)),
  ).toBeNull();
  expect(
    manualRetryUntil(new ApiError(503, "public_entry_maintenance")),
  ).toBeNull();
});

const restart = (page: Page) =>
  page.getByRole("button", { name: "開始新搜尋並保留問題", exact: true });

const input = (page: Page) => page.getByRole("textbox", { name: "搜尋或追問" });

async function openAndSubmit(page: Page, waits?: number[]) {
  await page.goto("/");
  if (waits) {
    await page.exposeFunction("recordWait", (ms: number) => waits.push(ms));
    await page.evaluate(() => {
      const original = window.setTimeout;
      const record = (
        window as unknown as {
          recordWait: (ms: number) => Promise<void>;
        }
      ).recordWait;
      Object.defineProperty(window, "setTimeout", {
        value: (fn: TimerHandler, ms?: number, ...args: unknown[]) => {
          if (ms && ms >= 500 && ms < 3_000) void record(ms);
          return original(fn, ms, ...args);
        },
      });
    });
  }
  await submit(page, "氣候資料");
}

// Each response must reach the page before its next timer can run.
async function advance(page: Page, waits: number[], count: number) {
  for (let index = 0; index < count; index++) {
    await expect.poll(() => waits.length).toBeGreaterThan(index);
    await page.clock.runFor(waits[index]);
  }
}

function identity(request: Request) {
  return {
    token: request.headers().authorization,
    attempt: request.headers()["x-search-turn"]?.replace(/^v2:/, ""),
  };
}

for (const [outage, count] of [
  ["repeated 502s", 4],
  ["network reset", 1],
  ["lost reply", 2],
] as const) {
  test(`recovers a turn through the real website server after ${outage}`, async ({
    page,
  }) => {
    const exchanges: string[] = [];
    const lookups: ReturnType<typeof identity>[] = [];
    const posts: {
      identity: ReturnType<typeof identity>;
      body: string | null;
    }[] = [];
    const committed: number[] = [];
    await page.route("**/api/session", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      lookups.push(identity(route.request()));
      if (outage !== "network reset" && lookups.length === 1) {
        exchanges.push("GET 502");
        return route.fulfill({ status: 502, body: "Bad Gateway" });
      }
      const response = await route.fetch();
      exchanges.push(`GET ${response.status()}`);
      return route.fulfill({ response });
    });
    await page.route("**/api/turn", async (route) => {
      expect(route.request().headers()["x-search-turn"]).toMatch(/^v2:/);
      posts.push({
        identity: identity(route.request()),
        body: route.request().postData(),
      });
      if (outage === "repeated 502s" && posts.length <= 3) {
        exchanges.push("POST 502");
        return route.fulfill({ status: 502, body: "Bad Gateway" });
      }
      if (outage === "network reset" && posts.length === 1) {
        exchanges.push("POST reset");
        return route.abort("connectionreset");
      }
      const response = await route.fetch();
      expect(response.status()).toBe(200);
      committed.push((await response.json()).version);
      if (outage === "lost reply") {
        exchanges.push("POST reply lost");
        return route.abort("connectionreset");
      }
      exchanges.push("POST 200");
      return route.fulfill({ response });
    });

    await pauseClock(page);
    const waits: number[] = [];
    await openAndSubmit(page, waits);
    await advance(page, waits, count);
    await expect(page.locator(".results")).toHaveCount(1, { timeout: 12_000 });
    await composerReady(page);
    await expect(activeAlert(page)).toHaveCount(0);
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(posts[0].identity.attempt).toMatch(/^0:[a-f0-9]{32}$/);
    for (const post of posts) expect(post).toEqual(posts[0]);
    for (const lookup of lookups) expect(lookup).toEqual(posts[0].identity);
    expect(committed).toEqual([1]);
    expect(exchanges).toEqual(
      {
        "repeated 502s": [
          "POST 502",
          "GET 502",
          "GET 204",
          "POST 502",
          "GET 204",
          "POST 502",
          "GET 204",
          "POST 200",
        ],
        "network reset": ["POST reset", "GET 204", "POST 200"],
        "lost reply": ["POST reply lost", "GET 502", "GET 200"],
      }[outage],
    );
  });
}

test("repeated gateway failures back off with jitter and stop within the recovery budget", async ({
  page,
}) => {
  await pauseClock(page);
  await page.addInitScript(() => {
    Math.random = () => 0.8;
  });
  const sent: number[] = [];
  const scheduled: number[] = [];
  const attempts: ReturnType<typeof identity>[] = [];
  let recovered = false;
  await page.route("**/api/turn", async (route) => {
    sent.push(await page.evaluate(() => performance.now()));
    attempts.push(identity(route.request()));
    return recovered ? route.continue() : route.fulfill({ status: 502 });
  });
  await openAndSubmit(page, scheduled);
  const notice = page.locator(".turn-announcement");
  await expect(notice).toContainText("正在重新連線");
  await expect(activeAlert(page)).toHaveCount(0);
  await advance(page, scheduled, 6);
  await expect(activeAlert(page)).toContainText(
    "網站沒有收到你的問題，請再送出一次",
    { timeout: 12_000 },
  );

  const stopped = await page.evaluate(() => performance.now());
  expect(stopped - sent[0]).toBeGreaterThanOrEqual(9_300);
  expect(sent.length).toBeGreaterThanOrEqual(5);
  expect(sent.length).toBeLessThanOrEqual(6);
  const delays = [600, 1_200, 2_400, 2_400, 2_400].slice(0, sent.length - 1);
  expect(scheduled.slice(0, delays.length)).toEqual(delays);
  for (const [index, delay] of delays.entries()) {
    const interval = sent[index + 1] - sent[index];
    expect(interval).toBeGreaterThanOrEqual(delay - 50);
  }

  recovered = true;
  await expect(input(page)).toHaveValue("氣候資料");
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.locator(".results")).toHaveCount(1);
  expect(attempts[0].attempt).toMatch(/^0:[a-f0-9]{32}$/);
  for (const attempt of attempts.slice(0, -1))
    expect(attempt).toEqual(attempts[0]);
  expect(attempts.at(-1)?.token).toBe(attempts[0].token);
  expect(attempts.at(-1)?.attempt).not.toBe(attempts[0].attempt);
});

for (const reply of ["delivered", "lost again"] as const) {
  test(`a slow replay uses the normal search timeout with the reply ${reply}`, async ({
    page,
  }) => {
    const posts: ReturnType<typeof identity>[] = [];
    const lookups: ReturnType<typeof identity>[] = [];
    let release = () => {};
    const hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/api/session", (route) => {
      if (route.request().method() === "GET")
        lookups.push(identity(route.request()));
      return route.continue();
    });
    await page.route("**/api/turn", async (route) => {
      posts.push(identity(route.request()));
      if (posts.length === 1) return route.abort("connectionreset");
      await hold;
      const response = await route.fetch();
      expect(response.status()).toBe(200);
      if (reply === "lost again") return route.abort("connectionreset");
      return route.fulfill({ response });
    });

    await openAndSubmit(page);
    try {
      await expect.poll(() => posts.length).toBe(2);
      await expect(page.locator(".turn-announcement")).toContainText(
        "正在處理你的搜尋",
      );
      // A native request timeout keeps running on the browser's clock.
      await new Promise((resolve) => setTimeout(resolve, 10_200));
      await expect(activeAlert(page)).toHaveCount(0);
      expect(lookups).toEqual([posts[0]]);
    } finally {
      release();
    }
    await expect(page.locator(".results")).toHaveCount(1);
    expect(posts).toEqual([posts[0], posts[0]]);
    expect(lookups).toEqual(
      reply === "lost again" ? [posts[0], posts[0]] : [posts[0]],
    );
  });
}

test("a lost replay keeps checking the running attempt after the resend window", async ({
  page,
}) => {
  const posts: ReturnType<typeof identity>[] = [];
  const lookups: ReturnType<typeof identity>[] = [];
  let lostAt: number | null = null;
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    lookups.push(identity(route.request()));
    if (lostAt !== null && performance.now() - lostAt < 11_000)
      return route.fulfill({
        status: 429,
        headers: { "Retry-After": "1" },
        json: { error: { code: "busy" } },
      });
    return route.continue();
  });
  await page.route("**/api/turn", async (route) => {
    posts.push(identity(route.request()));
    if (posts.length === 2) {
      expect((await route.fetch()).status()).toBe(200);
      lostAt = performance.now();
    }
    await route.abort("connectionreset");
  });
  await openAndSubmit(page);
  await expect(page.locator(".results")).toHaveCount(1, { timeout: 17_000 });
  expect(posts).toEqual([posts[0], posts[0]]);
  expect(lookups.length).toBeGreaterThan(2);
  for (const checked of lookups) expect(checked).toEqual(posts[0]);
});

test("a slow lookup after busy recovers the turn beyond the resend window", async ({
  page,
}) => {
  const posts: ReturnType<typeof identity>[] = [];
  const lookups: ReturnType<typeof identity>[] = [];
  const replies = [0, 1].map(() => Promise.withResolvers<void>());
  await pauseClock(page);
  const reads = await observeRequests(page, "GET", "/api/session");
  await page.route("**/api/turn", async (route) => {
    posts.push(identity(route.request()));
    expect((await route.fetch()).status()).toBe(200);
    await route.abort("connectionreset");
  });
  await page.route("**/api/session", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const sent = lookups.push(identity(route.request()));
    await replies[sent - 1]?.promise;
    return sent === 1
      ? route.fulfill({
          status: 429,
          headers: { "Retry-After": "1" },
          json: { error: { code: "busy" } },
        })
      : route.continue();
  });

  await openAndSubmit(page);
  await reconnect(page, 625);
  await expect.poll(() => lookups.length).toBe(1);
  await page.clock.runFor(6_500);
  replies[0].resolve();
  await reads.finished(1);
  await page.clock.runFor(1_250);
  await expect.poll(() => lookups.length).toBe(2);
  // Sending the search again was possible for ten seconds after the loss.
  await page.clock.runFor(3_500);
  await expect(input(page)).toBeEditable();
  await expect(page.locator(".composer button")).toBeDisabled();
  await expect(activeAlert(page)).toHaveCount(0);
  replies[1].resolve();
  await expect(page.locator(".results")).toHaveCount(1);
  await composerReady(page);
  expect(posts).toHaveLength(1);
  expect(lookups).toEqual([posts[0], posts[0]]);
});

test("a rejected protected attempt does not fall back to an unprotected POST", async ({
  page,
}) => {
  const attempts: string[] = [];
  await page.route("**/api/turn", (route) => {
    attempts.push(route.request().headers()["x-search-turn"]);
    return route.fulfill({
      status: 422,
      json: { error: { code: "invalid_request" } },
    });
  });
  await openAndSubmit(page);
  await expect(activeAlert(page)).toBeVisible();
  expect(attempts).toEqual([expect.stringMatching(/^v2:/)]);
});

test("attempt capacity allows one manual submission at a time", async ({
  page,
}) => {
  const protectedPosts: string[] = [];
  const singlePosts: string[] = [];
  await page.route("**/api/turn", (route) => {
    const key = route.request().headers()["x-search-turn"];
    if (key.startsWith("v2:")) {
      protectedPosts.push(key.slice(3));
      return route.fulfill({
        status: 409,
        json: { error: { code: "attempt_capacity" } },
      });
    }
    singlePosts.push(key);
    return singlePosts.length === 1
      ? route.fulfill({
          status: 429,
          headers: { "Retry-After": "1" },
          json: { error: { code: "busy" } },
        })
      : route.continue();
  });
  await openAndSubmit(page);
  const retry = page.getByRole("button", { name: "重試這次搜尋" });
  await expect(retry).toBeEnabled();
  expect(singlePosts).toHaveLength(1);
  await retry.click();
  await expect(page.locator(".results")).toHaveCount(1);
  expect(singlePosts).toHaveLength(2);
  expect(singlePosts).toEqual(protectedPosts);
  expect(singlePosts[1]).not.toBe(singlePosts[0]);
});

test("a confirmed upstream failure preserves the current search and manual retry", async ({
  page,
}) => {
  await openAndSubmit(page);
  await expect(page.locator(".results")).toHaveCount(1);

  const attempts: { token?: string; body: unknown }[] = [];
  const gate = Promise.withResolvers<void>();
  let lookups = 0;
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    lookups++;
    return route.fulfill({ status: 502 });
  });
  await page.route("**/api/turn", async (route) => {
    const request = route.request();
    attempts.push({
      token: identity(request).token,
      body: request.postDataJSON(),
    });
    await gate.promise;
    return attempts.length === 1
      ? route.fulfill({
          status: 503,
          json: { error: { code: "upstream_unavailable" } },
        })
      : route.continue();
  });

  await submit(page, "只要 CSV");
  await input(page).fill("限 2024 年");
  gate.resolve();
  const retry = page.getByRole("button", { name: "重試這次搜尋" });
  await expect(activeAlert(page)).toContainText("畫面上仍是先前的結果。", {
    timeout: 12_000,
  });
  await expect(retry).toBeVisible();
  await composerReady(page);
  await expect(page.locator(".results")).toHaveCount(1);

  const reply = page.waitForResponse("**/api/turn");
  await retry.click();
  const committed = await (await reply).json();
  expect(committed.version).toBe(2);
  expect(committed.result.state.formats.include).toEqual(["CSV"]);
  await expect(page.locator(".search-progress")).toHaveCount(0);
  await expect(input(page)).toHaveValue("限 2024 年");
  await expect(
    page.getByRole("button", { name: /編輯上一個問題/ }),
  ).toHaveCount(0);
  expect(attempts).toEqual([attempts[0], attempts[0]]);
  expect(lookups).toBe(0);
});

test("tabs spread their first reconnect lookup with jitter", async ({
  page,
}) => {
  const other = await page.context().newPage();
  const waits: number[][] = [[], []];
  await Promise.all(
    [page, other].map(async (tab, index) => {
      await pauseClock(tab);
      await tab.addInitScript((random) => {
        Math.random = () => random;
      }, index * 0.8);
      let posts = 0;
      await tab.route("**/api/turn", (route) =>
        ++posts === 1 ? route.abort("connectionreset") : route.continue(),
      );
      await tab.route("**/api/session", async (route) => {
        if (route.request().method() === "GET")
          expect(waits[index]).toEqual([index === 0 ? 500 : 600]);
        await route.continue();
      });
      await openAndSubmit(tab, waits[index]);
      await advance(tab, waits[index], 1);
      await expect(tab.locator(".results")).toHaveCount(1);
      expect(posts).toBe(2);
    }),
  );
});

test("a stalled first lookup times out without authorizing another POST", async ({
  page,
}) => {
  let started = 0;
  let lookups = 0;
  let posts = 0;
  let resume = () => {};
  const hold = new Promise<void>((resolve) => {
    resume = resolve;
  });
  await page.route("**/api/session", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    lookups++;
    started = performance.now();
    await hold;
    return route.abort().catch(() => {});
  });
  await page.route("**/api/turn", (route) => {
    posts++;
    return route.fulfill({ status: 503 });
  });
  await openAndSubmit(page);
  try {
    await expect(page.locator(".turn-announcement")).toContainText(
      "正在重新連線",
    );
    await expect(activeAlert(page)).toContainText(
      "無法確認網站是否已回覆上一個問題",
      { timeout: 12_000 },
    );
  } finally {
    resume();
  }
  expect(performance.now() - started).toBeGreaterThanOrEqual(9_800);
  expect(lookups).toBe(1);
  expect(posts).toBe(1);
  await expect(input(page)).toBeEnabled();
});

for (const code of [
  "public_entry_maintenance",
  "quota_exceeded",
  "rate_limited",
  "anonymous",
]) {
  test(`does not replay a turn after 503 for ${code}`, async ({ page }) => {
    const exchanges: string[] = [];
    if (code === "anonymous") await serveAccess(page, anonymousAccess);
    await page.route("**/api/session", (route) => {
      if (route.request().method() !== "GET") return route.continue();
      exchanges.push("GET");
      return route.fulfill({ status: 204 });
    });
    await page.route("**/api/turn", (route) => {
      exchanges.push("POST");
      if (code === "anonymous")
        expect(identity(route.request()).attempt).toMatch(/^0:[a-f0-9]{32}$/);
      return route.fulfill({
        status: 503,
        json: { error: { code: code === "anonymous" ? "unavailable" : code } },
      });
    });
    await openAndSubmit(page);
    await expect(activeAlert(page)).toBeVisible();
    await expect(page.getByRole("status")).toHaveCount(0);
    expect(exchanges).toEqual(["POST"]);
  });
}

/** Let a guest search. `reply` and `lookup` decide what gets through. */
async function searchAsGuest(
  page: Page,
  {
    reply,
    lookup,
  }: Record<"reply" | "lookup", (route: Route) => Promise<void>>,
) {
  const exchanges: string[] = [];
  await serveAccess(page, anonymousAccess);
  await page.route("**/api/session", (route) => {
    const { attempt } = identity(route.request());
    if (route.request().method() !== "GET" || !attempt) return route.continue();
    exchanges.push(`GET ${attempt}`);
    return lookup(route);
  });
  await page.route("**/api/turn", (route) => {
    expect(route.request().headers()["x-search-turn"]).toMatch(/^v2:/);
    exchanges.push(`POST ${identity(route.request()).attempt}`);
    return reply(route);
  });
  await openAndSubmit(page);
  return exchanges;
}

/** The website finishes the search, but its reply never reaches the page. */
async function loseReply(route: Route) {
  expect((await route.fetch()).status()).toBe(200);
  await route.abort("connectionreset");
}

const attemptOf = (exchange: string) => exchange.split(" ")[1];

test("a failed lookup keeps the original gateway reference", async () => {
  const original = globalThis.fetch;
  const id = "0123456789abcdef".repeat(2);
  globalThis.fetch = async (_url, options) =>
    options?.method === "POST"
      ? new Response(null, { status: 504, headers: { "X-Request-ID": id } })
      : Response.json({ status: "failed" });
  try {
    const result = await sendTurn(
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
    expect(result).toMatchObject({ uncommitted: "failed", requestId: id });
  } finally {
    globalThis.fetch = original;
  }
});

test("a guest looks up a lost reply without resending", async () => {
  const original = globalThis.fetch;
  const calls: RequestInit[] = [];
  globalThis.fetch = async (_url, options) => {
    calls.push(options!);
    if (options?.method === "POST") throw new TypeError("lost reply");
    if (calls.length === 2)
      return Response.json(
        { error: { code: "rate_limited" } },
        { status: 429, headers: { "Retry-After": "1" } },
      );
    return new Response(null, {
      status: 204,
      headers: { "X-Search-Turn-Status": "not_admitted" },
    });
  };
  const attempt = "a".repeat(32);
  try {
    const result = await sendTurn(
      { query: "climate", version: 0, timezone: "UTC", top_k: 10, attempt },
      "session",
      () => true,
      () => {},
      0,
      undefined,
      false,
    );
    expect(result).toMatchObject({ uncommitted: "not_admitted" });
    expect(calls.map(({ method }) => method)).toEqual(["POST", "GET", "GET"]);
    for (const { headers, method } of calls) {
      const prefix = method === "POST" ? "v2:" : "";
      expect(new Headers(headers).get("Authorization")).toBe("Bearer session");
      expect(new Headers(headers).get("X-Search-Turn")).toBe(
        `${prefix}0:${attempt}`,
      );
    }
  } finally {
    globalThis.fetch = original;
  }
});

test("a legacy quota refusal uses a short wait without Retry-After", async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () =>
    Response.json(
      { error: { code: "quota_exceeded", retry_after_seconds: 120 } },
      {
        status: 429,
        headers: {
          "X-RateLimit-Reset": "1767225620",
          "X-Guest-RateLimit-Reset": "8.5",
          "X-Depositar-Turn-Charged": "1",
        },
      },
    );
  try {
    const result = sendTurn(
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
    const failure: unknown = await result.catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(ApiError);
    expect(failure).toMatchObject({
      code: "quota_exceeded",
      retryAfterSeconds: 2,
      charged: true,
    });
  } finally {
    globalThis.fetch = original;
  }
});

for (const [status, code] of [
  [403, "challenge_required"],
  [503, "public_entry_maintenance"],
] as const) {
  test(`a refused lookup (${code}) requires a reset`, async () => {
    const original = globalThis.fetch;
    const methods: string[] = [];
    globalThis.fetch = async (_url, options) => {
      methods.push(options!.method!);
      if (options?.method === "POST") throw new TypeError("lost reply");
      return Response.json({ error: { code } }, { status });
    };
    try {
      const result = sendTurn(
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
        0,
        undefined,
        false,
      );
      const failure: unknown = await result.catch((error: unknown) => error);
      expect(methods).toEqual(["POST", "GET"]);
      expect(isVerificationRequired(failure)).toBe(false);
      expect(classifySearchError(failure, anonymousAccess).recovery).toBe(
        "reset",
      );
    } finally {
      globalThis.fetch = original;
    }
  });
}

for (const failure of ["connection", "entry"] as const)
  test(`a guest gets the reply after a lost ${failure}, without a second search`, async ({
    page,
  }) => {
    await pauseClock(page);
    const reads = await observeRequests(page, "GET", "/api/session");
    let lookups = 0;
    const exchanges = await searchAsGuest(page, {
      reply: async (route) => {
        if (failure === "connection") return loseReply(route);
        await route.fetch();
        // The public entry answers like this if its gateway goes away.
        return route.fulfill({
          status: 503,
          json: { error: { code: "service_unavailable" } },
        });
      },
      lookup: (route) =>
        ++lookups < 3 ? route.abort("internetdisconnected") : route.continue(),
    });
    await expect(page.locator(".turn-announcement")).toContainText("連線中斷");
    await page.clock.runFor(625);
    await reads.advance([1250, 2500]);
    await expect(page.locator(".results")).toHaveCount(1, { timeout: 15_000 });
    await expect(activeAlert(page)).toHaveCount(0);
    await composerReady(page);
    await expect(input(page)).toHaveValue("");
    const attempt = attemptOf(exchanges[0]);
    expect(attempt).toMatch(/^0:[a-f0-9]{32}$/);
    expect(exchanges).toEqual([
      `POST ${attempt}`,
      ...Array.from({ length: 3 }, () => `GET ${attempt}`),
    ]);
  });

async function stayAway(page: Page, isAway: () => boolean) {
  await pauseClock(page);
  const lookups = await observeRequests(page, "GET", "/api/session");
  const exchanges = await searchAsGuest(page, {
    reply: loseReply,
    lookup: (route) =>
      isAway() ? route.abort("internetdisconnected") : route.continue(),
  });
  const notice = page.locator(".turn-announcement");
  await expect(notice).toContainText("連線中斷");
  // The first wait is at most 625 ms. Each failed read schedules
  // another after 1, 2, 3, 4, then 5 seconds, plus up to 500 ms.
  let count = 0;
  for (const seconds of [1, 2, 3, 4, 5, 6, 519]) {
    await page.clock.fastForward(seconds * 1000);
    count++;
    await lookups.finished(count);
    await lookups.expectStarted(count);
  }
  await expect(notice).toContainText("連線中斷");
  return { exchanges, lookups };
}

test("a guest who is away for nine minutes still gets the reply", async ({
  page,
}) => {
  let away = true;
  const { exchanges } = await stayAway(page, () => away);
  away = false;
  await page.clock.runFor(10_000);
  await expect(page.locator(".results")).toHaveCount(1);
  expect(exchanges.filter((name) => name.startsWith("POST"))).toHaveLength(1);
});

test("a guest who stays away gets the question back in a new search", async ({
  page,
}) => {
  const { exchanges, lookups } = await stayAway(page, () => true);
  await page.clock.fastForward(120_000);
  await expect(activeAlert(page)).toContainText(
    "無法確認網站是否已回覆上一個問題",
  );
  await lookups.expectStarted(7);
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue("氣候資料");
  await restart(page).click();
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue("氣候資料");
  expect(exchanges.filter((name) => name.startsWith("POST"))).toHaveLength(1);
});

test("a guest whose reply is gone gets the question back", async ({ page }) => {
  await pauseClock(page);
  const exchanges = await searchAsGuest(page, {
    reply: loseReply,
    lookup: (route) =>
      route.fulfill({ json: { status: "committed", version: 1 } }),
  });
  await reconnect(page, 625);
  await expect(page.locator(".assistant").first()).toContainText("先前的搜尋");
  await expect(page.locator(".assistant").last()).toContainText("網站沒有保留");
  await composerReady(page);
  await expect(input(page)).toHaveValue("氣候資料");
  expect(exchanges).toHaveLength(2);
});

test("a guest goes on in the same search after a question never arrived", async ({
  page,
}) => {
  let isLost = true;
  await pauseClock(page);
  const exchanges = await searchAsGuest(page, {
    reply: (route) =>
      isLost ? route.abort("connectionreset") : route.continue(),
    lookup: (route) => route.continue(),
  });
  for (const [version, question] of ["氣候資料", "只要 CSV"].entries()) {
    if (version) await submit(page, question);
    await reconnect(page, 625);
    await expect(activeAlert(page)).toContainText("網站沒有收到你的問題");
    await expect(input(page)).toHaveValue(question);
    const lost = exchanges.splice(0);
    expect(lost).toEqual([lost[0], `GET ${attemptOf(lost[0])}`]);
    isLost = false;
    await page.getByRole("button", { name: "重試這次搜尋" }).click();
    await expect(page.locator(".assistant")).toHaveCount(version + 1);
    await composerReady(page);
    await expect(input(page)).toHaveValue("");
    expect(exchanges.splice(0)).toEqual([
      lost[1],
      expect.stringMatching(`^POST ${version}:[a-f0-9]{32}$`),
    ]);
    isLost = true;
  }
});

test("a guest whose search has ended keeps the question", async ({ page }) => {
  await searchAsGuest(page, {
    reply: (route) => route.fulfill(expiredSession),
    lookup: (route) => route.continue(),
  });
  await expect(activeAlert(page)).toContainText("這次搜尋已到期");
  await expect(input(page)).toBeEnabled();
  await restart(page).click();
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue("氣候資料");
});

test("a stopped search shows its answer later and empties the box", async ({
  page,
}) => {
  const sent = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  const committed = Promise.withResolvers<void>();
  const exchanges = await searchAsGuest(page, {
    reply: async (route) => {
      sent.resolve();
      await release.promise;
      expect((await route.fetch()).status()).toBe(200);
      committed.resolve();
      await route.abort().catch(() => {});
    },
    lookup: (route) => route.continue(),
  });
  await sent.promise;
  await page.getByRole("button", { name: "停止等待" }).click();
  const check = page.getByRole("button", { name: "查看是否已有回覆" });
  await expect(input(page)).toHaveValue("氣候資料");
  release.resolve();
  await committed.promise;
  await check.click();
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(input(page)).toHaveValue("");
  await expect(check).toHaveCount(0);
  expect(exchanges).toEqual([exchanges[0], `GET ${attemptOf(exchanges[0])}`]);
});

test("a stopped conflict without history offers the latest search", async ({
  page,
}) => {
  const posted = Promise.withResolvers<void>();
  await searchAsGuest(page, {
    reply: async () => {
      posted.resolve();
    },
    lookup: (route) =>
      route.fulfill({
        status: 409,
        json: { error: { code: "session_changed" } },
      }),
  });
  await posted.promise;
  await page.getByRole("button", { name: "停止等待" }).click();
  const check = page.getByRole("button", { name: "查看是否已有回覆" });
  await check.click();
  await expect(check).toHaveCount(0);
  await expect(page.getByRole("button", { name: "再試一次" })).toBeVisible();
  await expect(restart(page)).toBeVisible();
  await expect(input(page)).toBeEnabled();
});

const outcomes = ["ready", "failed", "reset", "reset refused"] as const;
for (const outcome of outcomes) {
  test(`checking a stopped search only reads the reply: ${outcome}`, async ({
    page,
  }) => {
    const post = Promise.withResolvers<void>();
    const lookup = Promise.withResolvers<void>();
    const started = Promise.withResolvers<void>();
    const late = await observeLateReply(page, "GET", "/api/session");
    const resetting = outcome === "reset" || outcome === "reset refused";
    const exchanges = await searchAsGuest(page, {
      reply: async (route) => {
        expect((await route.fetch()).status()).toBe(200);
        post.resolve();
        await lookup.promise;
        await route.abort().catch(() => {});
      },
      lookup: async (route) => {
        if (resetting) {
          const response = await route.fetch();
          started.resolve();
          await lookup.promise;
          return route.fulfill({ response });
        }
        started.resolve();
        if (outcome === "failed")
          return route.fulfill({ json: { status: "failed" } });
        return route.continue();
      },
    });
    await post.promise;
    await input(page).fill("只看去年");
    await page.getByRole("button", { name: "停止等待" }).click();
    const check = page.getByRole("button", { name: "查看是否已有回覆" });
    await expect(check).toBeEnabled();
    expect(exchanges).toHaveLength(1);
    await check.click();
    await started.promise;
    if (resetting) {
      const deleting = Promise.withResolvers<void>();
      const finishDelete = Promise.withResolvers<void>();
      await page.route("**/api/session", async (route) => {
        if (route.request().method() !== "DELETE") return route.fallback();
        deleting.resolve();
        await finishDelete.promise;
        if (outcome === "reset refused") return route.abort();
        return route.continue();
      });
      await restart(page).click();
      await deleting.promise;
      await expect(check).toHaveCount(0);
      await expect(page.getByText("正在確認這次搜尋")).toHaveCount(0);
      expect(
        await page.evaluate(() => sessionStorage.getItem("depositar.search")),
      ).toBeNull();
      finishDelete.resolve();
      if (outcome === "reset refused") {
        await expect(activeAlert(page)).toContainText("無法確認網站");
        await expect(check).toHaveCount(0);
        lookup.resolve();
        await late();
        await expect(page.locator(".results")).toHaveCount(0);
        expect(exchanges).toHaveLength(2);
        return;
      }
      await expect(input(page)).toBeEnabled();
      await input(page).fill("新的問題");
      lookup.resolve();
      await late();
      await expect(input(page)).toHaveValue("新的問題");
      await expect(page.locator(".results")).toHaveCount(0);
    } else {
      lookup.resolve();
      if (outcome === "ready") {
        await expect(page.locator(".results")).toHaveCount(1);
        await expect(page.getByText("已停止等待", { exact: true })).toHaveCount(
          0,
        );
      } else {
        await expect(activeAlert(page)).toContainText(
          "搜尋已經開始，但沒有完成",
        );
        await expect(page.locator(".message.user")).toContainText("氣候資料");
      }
      await expect(
        page.getByRole("button", { name: "修改這個問題" }),
      ).toBeEnabled();
      await expect(page.locator(".switch-question")).toHaveCount(0);
      await expect(input(page)).toHaveValue("只看去年");
    }
    expect(exchanges).toEqual([exchanges[0], `GET ${attemptOf(exchanges[0])}`]);
  });
}
