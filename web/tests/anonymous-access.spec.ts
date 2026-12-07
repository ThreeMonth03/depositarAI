import { anonymousAccess } from "./access-fixture";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

const session = {
  token: "test-search-session-token",
  version: 0,
  expires_in: 1800,
  max_turns: 20,
  revision: "test",
};
const reply = {
  version: 1,
  context_used: { reference_date: "2026-10-14", timezone: "Asia/Taipei" },
  result: {
    status: "rejected",
    message: "測試搜尋回覆",
    state: { topic: "", time: null, formats: null },
    reason: "test",
    revision: "test",
    timing_ms: {},
    search: null,
  },
};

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
  const summary = page.locator(".access-summary");
  await expect(summary).toContainText("訪客使用");
  await expect(summary).toContainText("每 1 小時最多 20 次搜尋");
  await expect(summary).not.toContainText("登入");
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
  [
    "pool_quota_exceeded",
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
    await expect(
      alert.getByRole("button", { name: "重試這次搜尋" }),
    ).toBeVisible();
    expect(turns).toBe(1);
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

test("anonymous access offering login or a user principal never enables search", async ({
  page,
}) => {
  let value: unknown = { ...anonymousAccess, login_url: "/auth/login" };
  await page.route("**/api/**", (route) => route.fulfill({ json: value }));
  await page.goto("/");
  await expect(page.getByRole("alert")).toContainText("暫時無法確認使用狀態");
  value = {
    ...anonymousAccess,
    principal: { kind: "user", id: "b".repeat(64) },
  };
  await page.getByRole("button", { name: "重新確認" }).click();
  await expect(page.getByRole("alert")).toContainText("暫時無法確認使用狀態");
  await expect(
    page.getByRole("textbox", { name: "搜尋或追問" }),
  ).toBeDisabled();
  await expectNoLogin(page);
});
