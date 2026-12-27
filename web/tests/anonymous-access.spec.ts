import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { requestAccess, safePublisherUrl } from "../src/api/endpoints";
import { ApiError, classifySearchError } from "../src/api/errors";
import { fetchApi } from "../src/api/http";
import { decodeReply, sendTurn } from "../src/api/turn";
import { getSiteAddress, localize } from "../src/locale";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import {
  activeAlert,
  anonymousAccess,
  newSession,
  privateAccess,
  rejectedReply,
  submitRivers,
} from "./access-fixture";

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
    return route.fulfill({
      json:
        path === "/api/access"
          ? anonymousAccess
          : path === "/api/session"
            ? newSession
            : rejectedReply,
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

for (const [code, retryAfter, message] of [
  [
    "guest_quota_exceeded",
    "120",
    "本小時的搜尋次數已用完，請約 2 分鐘後再試。",
  ],
  ["guest_quota_exceeded", null, "本小時的搜尋次數已用完，請稍後再試。"],
  ["rate_limited", "60", "送出搜尋的頻率較高。請約 1 分鐘後再試。"],
  [
    "network_quota_exceeded",
    "120",
    "你所在網路共用的搜尋次數已用完，同一網路（例如同一學校或公司）的訪客共用這個額度。請約 2 分鐘後再試。",
  ],
  [
    "global_quota_exceeded",
    "3000",
    "目前全站的搜尋次數已用完，所有訪客共用這個上限。請約 50 分鐘後再試。",
  ],
] as const)
  test(`anonymous ${code} ${retryAfter ? "names the reset" : "asks to wait"} without suggesting login`, async ({
    page,
  }) => {
    let turns = 0;
    await page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/access")
        return route.fulfill({ json: anonymousAccess });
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
    await expect(alert).toHaveText(new RegExp(`^${message}`));
    await expect(alert).not.toContainText("登入");
    await expectNoLogin(page);
    const button = alert.getByRole("button", { name: "重試這次搜尋" });
    if (retryAfter) await expect(button).toBeDisabled();
    else await expect(button).toBeEnabled();
    expect(turns).toBe(1);
  });

test("a failed search lookup shows the gateway reference", async ({ page }) => {
  await page.route("**/api/**", (route) => {
    const request = route.request();
    if (request.url().endsWith("/api/access"))
      return route.fulfill({ json: anonymousAccess });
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
    return route.fulfill({
      headers: { "X-Request-ID": "a".repeat(32) },
      json: path === "/api/access" ? anonymousAccess : newSession,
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

test("the search limit gives one retry instruction in each language", () => {
  for (const code of ["rate_limited", "quota_exceeded"] as const) {
    for (const seconds of [2, undefined]) {
      const error = new ApiError(429, code, seconds);
      const { message } = classifySearchError(error);
      const english = localize(message, en("Example", "Example"), "en");
      const chinese = localize(message, zhTW("Example", "Example"), "zh-TW");
      expect(english.match(/Try again/g)).toHaveLength(1);
      expect(chinese.match(/再試/g)).toHaveLength(1);
      if (seconds) {
        expect(english).toContain("about 2 seconds");
        expect(chinese).toContain("約 2 秒");
      }
      if (code === "quota_exceeded") {
        expect(english).toContain("Example");
        expect(chinese).toContain("Example");
      }
    }
  }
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

test("an unavailable session store requires a new search", () => {
  const error = new ApiError(503, "session_store_unavailable");
  expect(classifySearchError(error, anonymousAccess, true).recovery).toBe(
    "reset",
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
        ? route.fulfill({ json: anonymousAccess })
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
  await expect(activeAlert(page)).toContainText("請開始新搜尋");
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
  await expect(activeAlert(page)).toContainText("暫時無法確認使用狀態");
  await expectNoLogin(page);
});

test("a user principal never enables search", async ({ page }) => {
  const user = { kind: "user", id: "b".repeat(64) };
  await page.route("**/api/**", (route) =>
    route.fulfill({ json: { ...anonymousAccess, principal: user } }),
  );
  await page.goto("/");
  await expect(activeAlert(page)).toContainText("暫時無法確認使用狀態");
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
