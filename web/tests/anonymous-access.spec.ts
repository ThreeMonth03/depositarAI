import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { ApiError, classifySearchError } from "../src/api/errors";
import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import { localize } from "../src/locale";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { anonymousAccess } from "./access-fixture";

const session = {
  token: "test-search-session-token",
  version: 0,
  expires_in: 1800,
  max_turns: 20,
} satisfies PublicSession;
const reply = {
  version: 1,
  context_used: { reference_date: "2026-10-14", timezone: "Asia/Taipei" },
  result: {
    status: "rejected",
    message: { text: "測試搜尋回覆" },
    state: { topic: "", time: null, formats: null },
    timing_ms: {},
    search: null,
  },
} satisfies PublicTurnReply;

async function submit(page: Page) {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill("河川水質");
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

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
            ? session
            : reply,
    });
  });
  await page.goto("/");
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
  await expect(page.locator('[data-value="allowance"]')).toHaveCount(0);
  await expectNoLogin(page);
  await submit(page);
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
  ["rate_limited", "5", "送出搜尋的頻率較高。請約 5 秒後再試。"],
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
      if (path === "/api/session") return route.fulfill({ json: session });
      turns++;
      return route.fulfill({
        status: 429,
        headers: retryAfter ? { "Retry-After": retryAfter } : {},
        json: { error: { code } },
      });
    });
    await page.goto("/");
    await submit(page);
    const alert = page.getByRole("alert");
    await expect(alert).toHaveText(new RegExp(`^${message}`));
    await expect(alert).not.toContainText("登入");
    await expectNoLogin(page);
    const button = alert.getByRole("button", { name: "重試這次搜尋" });
    if (retryAfter) await expect(button).toBeDisabled();
    else await expect(button).toBeEnabled();
    expect(turns).toBe(1);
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
    if (path === "/api/session") return route.fulfill({ json: session });
    return route.fulfill({
      status: 401,
      json: { error: { code: "authentication_required" } },
    });
  });
  await page.goto("/");
  await submit(page);
  await expect(page.getByRole("alert")).toContainText("請開始新搜尋");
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
  await expect(page.getByRole("alert")).toContainText("暫時無法確認使用狀態");
  await expectNoLogin(page);
});

test("a user principal never enables search", async ({ page }) => {
  const user = { kind: "user", id: "b".repeat(64) };
  await page.route("**/api/**", (route) =>
    route.fulfill({ json: { ...anonymousAccess, principal: user } }),
  );
  await page.goto("/");
  await expect(page.getByRole("alert")).toContainText("暫時無法確認使用狀態");
  await expect(
    page.getByRole("textbox", { name: "搜尋或追問" }),
  ).toBeDisabled();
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
              ? session
              : reply,
      });
    });
    await page.goto("/");
    await submit(page);
    await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expectNoLogin(page);
    expect(await page.content()).not.toContain(address);
    expect(calls).toEqual(["/api/access", "/api/session", "/api/turn"]);
  });
