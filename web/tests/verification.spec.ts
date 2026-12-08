import { expect, test } from "@playwright/test";
import type { Page, Route } from "@playwright/test";
import { anonymousAccess, privateAccess } from "./access-fixture";

const queryKey = "depositar.verification.query";
const cooldownKey = "depositar.verification.redirectedAt";
const cooldownMs = 10 * 60 * 1000;
const replyMessage = "測試搜尋回覆";

function requireVerification(route: Route) {
  return route.fulfill({
    status: 403,
    json: {
      error: {
        code: "challenge_required",
        verification_path: "https://untrusted.example/",
      },
    },
  });
}

async function stubVerification(page: Page) {
  const visits: string[] = [];
  await page.route("**/verify", (route) => {
    const url = new URL(route.request().url());
    visits.push(url.pathname + url.search);
    return route.fulfill({
      status: 302,
      headers: {
        Location: "/",
        "Set-Cookie": "test_challenge=passed; Path=/; SameSite=Lax",
      },
    });
  });
  return visits;
}

const input = (page: Page) => page.getByRole("textbox", { name: "搜尋或追問" });

async function search(page: Page, query: string) {
  await input(page).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

function session(route: Route, token: string) {
  return route.fulfill({
    json: {
      token,
      version: 0,
      expires_in: 1800,
      max_turns: 20,
      revision: "test",
    },
  });
}

function reply(route: Route, version: number) {
  return route.fulfill({
    json: {
      version,
      context_used: { reference_date: "2026-10-14", timezone: "Asia/Taipei" },
      result: {
        status: "rejected",
        message: replyMessage,
        state: { topic: "", time: null, formats: null },
        reason: "test",
        revision: "test",
        timing_ms: {},
        search: null,
      },
    },
  });
}

test("first access verifies in the same tab and accepts the first search", async ({
  page,
  context,
}) => {
  const visits = await stubVerification(page);
  const calls: string[] = [];
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    calls.push(path);
    if (!route.request().headers().cookie?.includes("test_challenge=passed"))
      return requireVerification(route);
    if (path === "/api/access") return route.fulfill({ json: anonymousAccess });
    if (path === "/api/session") return session(route, "verification-test");
    return reply(route, 1);
  });

  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  expect(visits).toEqual(["/verify"]);
  expect(calls).toEqual(["/api/access", "/api/access"]);
  expect(context.pages()).toEqual([page]);
  await expect(page).toHaveURL(/\/$/);
  await expect(
    page.getByRole("button", { name: /重新確認|重新驗證/ }),
  ).toHaveCount(0);
  expect(
    await page.evaluate((key) => sessionStorage.getItem(key), queryKey),
  ).toBeNull();
  await search(page, "河川水質");
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  expect(calls).toEqual([
    "/api/access",
    "/api/access",
    "/api/session",
    "/api/turn",
  ]);
  expect(context.pages()).toEqual([page]);
});

test("a refused follow-up resumes once in a fresh search and clears the stored query", async ({
  page,
  context,
}) => {
  const visits = await stubVerification(page);
  let sessions = 0;
  const turns: { query: string; version: number; authorization: string }[] = [];
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/session", (route) =>
    session(route, `verification-test-${++sessions}`),
  );
  await page.route("**/api/turn", (route) => {
    const { query, version } = route.request().postDataJSON();
    turns.push({
      query,
      version,
      authorization: route.request().headers().authorization,
    });
    return turns.length === 2
      ? requireVerification(route)
      : reply(route, version + 1);
  });

  await page.goto("/");
  await page.addInitScript((key) => {
    Object.assign(window, { queryAtLoad: sessionStorage.getItem(key) });
  }, queryKey);
  await search(page, "河川水質");
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  await search(page, "只要 CSV");
  await expect(page.getByRole("status")).toContainText(
    "驗證後會開始新的搜尋對話",
  );
  await expect.poll(() => turns.length).toBe(3);
  await expect(page.locator(".assistant")).toHaveCount(1);
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  await expect(page.locator(".message.user")).toHaveText(/只要 CSV/);
  await expect(page.getByText("河川水質", { exact: true })).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /重新確認|重新驗證/ }),
  ).toHaveCount(0);
  expect(context.pages()).toEqual([page]);
  expect(visits).toEqual(["/verify"]);
  expect(await page.evaluate(() => Reflect.get(window, "queryAtLoad"))).toBe(
    "只要 CSV",
  );
  expect(sessions).toBe(2);
  expect(turns).toEqual([
    {
      query: "河川水質",
      version: 0,
      authorization: "Bearer verification-test-1",
    },
    {
      query: "只要 CSV",
      version: 1,
      authorization: "Bearer verification-test-1",
    },
    {
      query: "只要 CSV",
      version: 0,
      authorization: "Bearer verification-test-2",
    },
  ]);
  expect(await page.evaluate(() => Object.keys(sessionStorage))).toEqual([
    cooldownKey,
  ]);
  await page.reload();
  await expect(input(page)).toBeEnabled();
  expect(turns).toHaveLength(3);
});

test("a second challenge offers same-tab verification and the automatic cooldown expires", async ({
  page,
  context,
}) => {
  const visits = await stubVerification(page);
  let verified = false;
  await page.route("**/api/access", (route) =>
    verified
      ? route.fulfill({ json: anonymousAccess })
      : requireVerification(route),
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const retry = page.getByRole("button", { name: "重新驗證" });
  await expect(retry).toBeVisible();
  await expect(input(page)).toBeDisabled();
  await expect(page.getByRole("alert")).toContainText("無法完成瀏覽器驗證");
  await expect(page.getByRole("button", { name: /重新確認/ })).toHaveCount(0);
  expect(visits).toEqual(["/verify"]);
  for (const [device, viewport] of [
    ["mobile", { width: 390, height: 844 }],
    ["desktop", { width: 1440, height: 900 }],
  ] as const) {
    await page.setViewportSize(viewport);
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
      await page.screenshot({
        path: `test-results/ui-preview/verification-required-${device}-${colorScheme}.png`,
      });
    }
  }

  const firstRedirect = await page.evaluate(
    (key) => Number(sessionStorage.getItem(key)),
    cooldownKey,
  );
  await page.clock.setFixedTime(firstRedirect + cooldownMs - 1);
  await page.reload();
  await expect(retry).toBeVisible();
  expect(visits).toEqual(["/verify"]);

  await page.clock.setFixedTime(firstRedirect + cooldownMs);
  await page.reload();
  await expect.poll(() => visits.length).toBe(2);
  await expect(retry).toBeVisible();
  verified = true;
  await retry.click();
  await expect(input(page)).toBeEnabled();
  expect(visits).toEqual(["/verify", "/verify", "/verify"]);
  expect(context.pages()).toEqual([page]);
  expect(
    await page.evaluate((key) => sessionStorage.getItem(key), queryKey),
  ).toBeNull();
});

for (const code of ["challenge_required", "busy"] as const) {
  test(`verification replay sends one turn even when it gets ${code}`, async ({
    page,
  }) => {
    const visits = await stubVerification(page);
    let sessions = 0;
    let turns = 0;
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: anonymousAccess }),
    );
    await page.route("**/api/session", (route) =>
      ++sessions === 1
        ? requireVerification(route)
        : session(route, "verification-test"),
    );
    await page.route("**/api/turn", (route) => {
      turns++;
      return code === "challenge_required"
        ? requireVerification(route)
        : route.fulfill({
            status: 429,
            headers: { "Retry-After": "1" },
            json: { error: { code } },
          });
    });
    await page.goto("/");
    await search(page, "河川水質");
    if (code === "challenge_required") {
      await expect(
        page.getByRole("button", { name: "重新驗證" }),
      ).toBeVisible();
    } else {
      await expect(
        page.getByRole("button", { name: "重試這次搜尋" }),
      ).toBeVisible();
      await expect(page.getByRole("alert")).toContainText(
        "服務正在處理其他搜尋",
      );
    }
    expect(visits).toEqual(["/verify"]);
    expect(turns).toBe(1);
    expect(
      await page.evaluate((key) => sessionStorage.getItem(key), queryKey),
    ).toBeNull();
  });
}

test("a private access reply drops a pending guest query without creating a session", async ({
  page,
}) => {
  const calls: string[] = [];
  await page.addInitScript(
    ({ queryKey, cooldownKey }) => {
      sessionStorage.setItem(queryKey, "河川水質");
      sessionStorage.setItem(cooldownKey, String(Date.now()));
    },
    { queryKey, cooldownKey },
  );
  const visits = await stubVerification(page);
  await page.route("**/api/**", (route) => {
    calls.push(new URL(route.request().url()).pathname);
    return route.fulfill({ json: privateAccess });
  });
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  expect(calls).toEqual(["/api/access"]);
  expect(visits).toEqual([]);
  expect(
    await page.evaluate((key) => sessionStorage.getItem(key), queryKey),
  ).toBeNull();
});
