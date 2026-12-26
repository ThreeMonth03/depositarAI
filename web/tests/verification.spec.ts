import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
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

async function stubVerification(
  page: Page,
  respond?: (route: Route) => Promise<void>,
) {
  const visits: string[] = [];
  await page.route(
    (url) => url.pathname === "/verify",
    (route) => {
      const url = new URL(route.request().url());
      visits.push(url.pathname + url.search);
      if (respond) return respond(route);
      return route.fulfill({
        status: 302,
        headers: {
          Location: url.search === "?lang=en" ? "/?lang=en" : "/",
          "Set-Cookie": "test_challenge=passed; Path=/; SameSite=Lax",
        },
      });
    },
  );
  return visits;
}

const input = (page: Page) => page.getByRole("textbox", { name: "搜尋或追問" });
const retryButton = (page: Page) =>
  page.getByRole("button", { name: "重新驗證", exact: true });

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
    } satisfies PublicSession,
  });
}

function reply(route: Route, version: number) {
  return route.fulfill({
    json: {
      version,
      context_used: { reference_date: "2026-10-14", timezone: "Asia/Taipei" },
      result: {
        status: "rejected",
        message: { text: replyMessage },
        state: { topic: "", time: null, formats: null },
        timing_ms: {},
        search: null,
      },
    } satisfies PublicTurnReply,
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
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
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

test("verification keeps the question and the draft while the box is locked", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  await page.addInitScript(() => {
    sessionStorage.setItem(
      "depositar.verification.redirectedAt",
      String(Date.now()),
    );
  });
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/session", async (route) => {
    await gate.promise;
    return requireVerification(route);
  });
  await stubVerification(page, (route) => route.fulfill({ status: 503 }));
  await page.goto("/");
  await search(page, "A");
  await input(page).fill("B");
  gate.resolve();
  await expect(page.locator(".switch-question")).toBeDisabled();
  await expect(input(page)).toHaveValue("B");
  await retryButton(page).click();
  await expect(page).toHaveURL(/\/verify$/);
  const saved = await page.evaluate(
    (key) => sessionStorage.getItem(key),
    queryKey,
  );
  expect(JSON.parse(saved!)).toMatchObject({ query: "A", followUp: "B" });
});

test("verification replays only the question and restores the draft", async ({
  page,
}) => {
  const visits = await stubVerification(page);
  const gate = Promise.withResolvers<void>();
  const turns: string[] = [];
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/session", async (route) => {
    if (visits.length) return session(route, "verification-test");
    await gate.promise;
    return requireVerification(route);
  });
  await page.route("**/api/turn", (route) => {
    turns.push(route.request().postDataJSON().query);
    return reply(route, 1);
  });
  await page.goto("/");
  await search(page, "河川水質");
  await input(page).fill("只要 CSV");
  gate.resolve();
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  await expect(input(page)).toHaveValue("只要 CSV");
  expect(turns).toEqual(["河川水質"]);
});

test("an explicit English URL survives first-visit verification", async ({
  page,
}) => {
  const visits = await stubVerification(page);
  await page.route("**/api/access", (route) =>
    route.request().headers().cookie?.includes("test_challenge=passed")
      ? route.fulfill({ json: anonymousAccess })
      : requireVerification(route),
  );

  await page.goto("/?lang=en");
  await expect(page.getByRole("textbox")).toBeEnabled();
  expect(visits).toEqual(["/verify?lang=en"]);
  await expect(page).toHaveURL(/\/\?lang=en$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
});

test("verification uses the language chosen in Help before Back", async ({
  page,
}) => {
  const visits = await stubVerification(page, (route) =>
    route.fulfill({ status: 302, headers: { Location: "/?lang=zh-TW" } }),
  );
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/session", (route) =>
    visits.length
      ? session(route, "verification-test")
      : requireVerification(route),
  );
  await page.route("**/api/turn", (route) => reply(route, 1));
  await page.goto("/?lang=en");
  await page.getByRole("banner").getByRole("link", { name: "Help" }).click();
  await page.getByRole("button", { name: /Switch to Chinese/ }).click();
  await page.goBack();
  await expect(input(page)).toBeEnabled();
  await search(page, "河川水質");
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  expect(visits).toEqual(["/verify?lang=zh-TW"]);
});

test("a refused follow-up stays visible until the user chooses to verify and replays once", async ({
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
  await search(page, "河川水質");
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  await search(page, "只要 CSV");
  await expect(page.getByRole("alert")).toContainText(
    "需要重新完成瀏覽器驗證，驗證後會重新開始搜尋。",
  );
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  await expect(page.getByText("河川水質", { exact: true })).toBeVisible();
  // Wait past the automatic redirect delay while keeping real navigation timing.
  await page.waitForTimeout(1600);
  expect(visits).toEqual([]);
  expect(
    await page.evaluate((key) => sessionStorage.getItem(key), queryKey),
  ).toBeNull();
  await retryButton(page).click();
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

test("expiry while waiting for verification saves a manual draft", async ({
  page,
}) => {
  await page.clock.install({ time: new Date("2026-10-16T12:00:00Z") });
  await page.clock.pauseAt(new Date("2026-10-16T12:00:01Z"));
  await stubVerification(page);
  const turns: string[] = [];
  await page.route("**/api/access", (route) =>
    route.fulfill({
      json: {
        ...anonymousAccess,
        agents: [{ name: "units", title: { zh: "單位換算", en: "Units" } }],
      },
    }),
  );
  await page.route("**/api/session", (route) => session(route, "guest"));
  await page.route("**/api/turn", (route) => {
    turns.push(route.request().postDataJSON().query);
    return turns.length === 2
      ? requireVerification(route)
      : reply(route, turns.length);
  });
  await page.goto("/");
  await search(page, "水質");
  await expect(page.locator(".assistant")).toHaveCount(1);
  await page.clock.fastForward(1_799_000);
  const agent = page.getByRole("button", { name: "單位換算" });
  await agent.click();
  const question = "3 英尺是幾公尺？";
  await search(page, question);
  await expect(retryButton(page)).toBeVisible();
  await page.clock.runFor(1000);
  await expect(input(page)).toHaveValue(question);
  await expect(agent).toHaveAttribute("aria-pressed", "true");
  const visit = page.waitForRequest("**/verify");
  await retryButton(page).click();
  await visit;
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue(question);
  await expect(agent).toHaveAttribute("aria-pressed", "true");
  expect(turns).toEqual(["水質", question]);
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
  await expect(page.getByRole("alert")).toContainText(
    "無法完成瀏覽器驗證。請確認瀏覽器允許 cookie 與 JavaScript，再重新驗證。",
  );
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
    ([query, cooldown]) => {
      sessionStorage.setItem(query, "河川水質");
      sessionStorage.setItem(cooldown, String(Date.now()));
    },
    [queryKey, cooldownKey] as const,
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

async function refuseFirstSession(page: Page) {
  let sessions = 0;
  const turns: string[] = [];
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/session", (route) =>
    ++sessions === 1
      ? requireVerification(route)
      : session(route, "verification-test"),
  );
  await page.route("**/api/turn", (route) => {
    turns.push(route.request().postDataJSON().query);
    return reply(route, 1);
  });
  return turns;
}

test("new search cancels an imminent verification and forgets the refused query", async ({
  page,
}) => {
  const visits = await stubVerification(page);
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/session", (route) =>
    route.request().method() === "DELETE"
      ? route.fulfill({ status: 204 })
      : session(route, "verification-test"),
  );
  const turns: string[] = [];
  await page.route("**/api/turn", (route) => {
    turns.push(route.request().postDataJSON().query);
    return requireVerification(route);
  });
  await page.clock.install();
  await page.goto("/");
  await search(page, "取消的河川水質查詢");
  await expect(page.getByRole("status")).toContainText("正在驗證瀏覽器");
  await page.getByRole("button", { name: /新搜尋/ }).click();
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue("");
  await expect(retryButton(page)).toHaveCount(0);
  await page.clock.runFor(2000);
  expect(visits).toEqual([]);
  expect(turns).toEqual(["取消的河川水質查詢"]);
  expect(
    await page.evaluate((key) => sessionStorage.getItem(key), queryKey),
  ).toBeNull();
});

test("a new search that fails keeps the check, but no longer sends the question", async ({
  page,
}) => {
  const visits = await stubVerification(page);
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/session", (route) =>
    route.request().method() === "DELETE"
      ? route.fulfill({ status: 502 })
      : session(route, "verification-test"),
  );
  const turns: string[] = [];
  await page.route("**/api/turn", (route) => {
    turns.push(route.request().postDataJSON().query);
    return requireVerification(route);
  });
  await page.goto("/");
  // A second check soon after the first one waits for a click.
  await page.evaluate(
    (key) => sessionStorage.setItem(key, String(Date.now())),
    cooldownKey,
  );
  await search(page, "河川水質");
  await expect(retryButton(page)).toBeVisible();
  const refused = page.waitForResponse(
    (response) => response.request().method() === "DELETE",
  );
  await page.getByRole("button", { name: /新搜尋/ }).click();
  expect((await refused).status()).toBe(502);
  expect(visits).toEqual([]);

  await retryButton(page).click();
  await expect.poll(() => visits).toEqual(["/verify"]);
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue("河川水質");
  expect(turns).toEqual(["河川水質"]);
});

test("a search by hand ends the notice about a failed verification", async ({
  page,
}) => {
  await stubVerification(page, (route) =>
    route.fulfill({
      status: 503,
      contentType: "text/html; charset=utf-8",
      body: '<a href="/">回到搜尋</a>',
    }),
  );
  const turns = await refuseFirstSession(page);
  await page.goto("/");
  await search(page, "河川水質");
  await page.getByRole("link", { name: "回到搜尋" }).click();
  await expect(retryButton(page)).toBeVisible();
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  await expect(retryButton(page)).toHaveCount(0);
  expect(turns).toEqual(["河川水質"]);
});

test("a new blank search can verify automatically after an interrupted conversation", async ({
  page,
}) => {
  let accessNeedsVerification = false;
  const visits = await stubVerification(page, (route) => {
    accessNeedsVerification = false;
    return route.fulfill({ status: 302, headers: { Location: "/" } });
  });
  await page.route("**/api/access", (route) =>
    accessNeedsVerification
      ? requireVerification(route)
      : route.fulfill({ json: anonymousAccess }),
  );
  await page.route("**/api/session", (route) =>
    route.request().method() === "DELETE"
      ? route.fulfill({ status: 204 })
      : session(route, "verification-test"),
  );
  let turns = 0;
  await page.route("**/api/turn", (route) => {
    if (++turns === 1) return reply(route, 1);
    accessNeedsVerification = true;
    return requireVerification(route);
  });
  await page.goto("/");
  await search(page, "河川水質");
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  await search(page, "放棄這個追問");
  await expect(retryButton(page)).toBeVisible();
  expect(visits).toEqual([]);
  await page.getByRole("button", { name: /新搜尋/ }).click();
  await expect.poll(() => visits).toEqual(["/verify"]);
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue("");
  await expect(page.locator(".assistant")).toHaveCount(0);
  expect(turns).toBe(2);
});

test("retrying a failed verification preserves the edited draft for manual submission", async ({
  page,
}) => {
  let attempts = 0;
  const visits = await stubVerification(page, (route) => {
    if (++attempts === 1)
      return route.fulfill({
        status: 503,
        contentType: "text/html; charset=utf-8",
        body: '<a href="/">回到搜尋</a>',
      });
    return route.fulfill({ status: 302, headers: { Location: "/" } });
  });
  const turns = await refuseFirstSession(page);
  await page.goto("/");
  const query = "保留河川水質草稿";
  const edited = "找 2025 年的河川水質資料";
  const refused = page.waitForResponse("**/api/session");
  const failed = page.waitForResponse("**/verify");
  await search(page, query);
  expect((await refused).status()).toBe(403);
  expect((await failed).status()).toBe(503);
  await expect(page).toHaveURL(/\/verify$/);
  await page.getByRole("link", { name: "回到搜尋" }).click();
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue(query);
  await expect(page.getByRole("alert")).toContainText(
    "請確認瀏覽器允許 cookie 與 JavaScript",
  );
  expect(visits).toEqual(["/verify"]);
  expect(turns).toEqual([]);
  expect(
    await page.evaluate((key) => sessionStorage.getItem(key), queryKey),
  ).toBeNull();

  await input(page).fill(edited);
  const succeeded = page.waitForResponse("**/verify");
  await retryButton(page).click();
  expect((await succeeded).status()).toBe(302);
  await expect(page).toHaveURL(/\/$/);
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue(edited);
  expect(visits).toEqual(["/verify", "/verify"]);
  expect(turns).toEqual([]);

  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  expect(turns).toEqual([edited]);
});

/** page.clock would also hide that the visitor comes back from a check. */
async function holdTime(page: Page, start: number) {
  await page.addInitScript((time) => {
    Date.now = () => Number(sessionStorage.getItem("testTime") ?? time);
  }, start);
  return (time: number) =>
    page.evaluate((value) => {
      sessionStorage.setItem("testTime", String(value));
    }, time);
}

for (const delay of [119_000, 120_000, 601_000]) {
  test(`verification return after ${delay / 1000}s follows the two-minute replay window`, async ({
    page,
  }) => {
    const now = Date.now();
    const proof = "/.within.website/x/cmd/anubis/api/pass-challenge";
    const setTime = await holdTime(page, now);
    const visits = await stubVerification(page, (route) =>
      route.fulfill({
        status: 403,
        contentType: "text/html; charset=utf-8",
        body: `<a href="${proof}">驗證完成</a>`,
      }),
    );
    await page.route(`**${proof}`, (route) =>
      route.fulfill({ status: 302, headers: { Location: "/" } }),
    );
    const turns = await refuseFirstSession(page);
    await page.goto("/");
    const query = "河川水質暫存";
    await search(page, query);
    const proofLink = page.getByRole("link", { name: "驗證完成" });
    await expect(proofLink).toBeVisible();
    await setTime(now + delay);
    await proofLink.click();
    await expect(page).toHaveURL(/\/$/);
    await expect(input(page)).toBeEnabled();
    if (delay < 120_000) {
      await expect(page.locator(".assistant")).toContainText(replyMessage);
      expect(turns).toEqual([query]);
    } else {
      await expect(input(page)).toHaveValue(query);
      expect(turns).toEqual([]);
    }
    expect(visits).toEqual(["/verify"]);
    expect(
      await page.evaluate((key) => sessionStorage.getItem(key), queryKey),
    ).toBeNull();
  });
}

test("returning quickly still restores a draft when the access check refuses", async ({
  page,
}) => {
  let returned = false;
  const visits = await stubVerification(page, async (route) => {
    returned = true;
    await route.fulfill({ status: 302, headers: { Location: "/" } });
  });
  const turns = await refuseFirstSession(page);
  await page.route("**/api/access", (route) =>
    returned
      ? requireVerification(route)
      : route.fulfill({ json: anonymousAccess }),
  );
  await page.goto("/");
  await search(page, "尚未通過的草稿");
  await expect(retryButton(page)).toBeVisible();
  await expect(input(page)).toHaveValue("尚未通過的草稿");
  expect(turns).toEqual([]);
  expect(visits).toEqual(["/verify"]);
});

for (const blocked of ["storage disabled", "query write quota"]) {
  test(`${blocked} warns before leaving and lets the user cancel`, async ({
    page,
  }) => {
    await page.addInitScript(
      ([reason, storedKey]) => {
        const setItem = Storage.prototype.setItem;
        if (reason === "storage disabled") {
          Object.defineProperty(window, "sessionStorage", {
            get: () => {
              throw new DOMException("Disabled", "SecurityError");
            },
          });
        } else {
          Storage.prototype.setItem = function (key, value) {
            if (key === storedKey)
              throw new DOMException("Full", "QuotaExceededError");
            return setItem.call(this, key, value);
          };
        }
      },
      [blocked, queryKey] as const,
    );
    const visits = await stubVerification(page);
    const turns = await refuseFirstSession(page);
    await page.goto("/");
    await search(page, "這次查詢不能遺失");
    const warning = page.getByText("無法暫存這次的查詢，驗證後請重新輸入");
    const retry = retryButton(page);
    if (blocked === "storage disabled") await retry.click();
    await expect(warning).toBeVisible();
    expect(visits).toEqual([]);
    await expect(input(page)).toHaveValue("這次查詢不能遺失");
    await page.getByRole("button", { name: "取消", exact: true }).click();
    await expect(warning).toHaveCount(0);
    await expect(input(page)).toHaveValue("這次查詢不能遺失");
    expect(visits).toEqual([]);
    await retry.click();
    await expect(warning).toBeVisible();
    await page.getByRole("button", { name: "繼續驗證", exact: true }).click();
    await expect(input(page)).toBeEnabled();
    await expect(input(page)).toHaveValue("");
    expect(visits).toEqual(["/verify"]);
    expect(turns).toEqual([]);
  });
}

/** The page can be ready before the browser grants the lock for the replay. */
async function holdReplay(page: Page) {
  await page.addInitScript(() => {
    const { locks } = navigator;
    const claim = locks.request.bind(locks);
    const granted = new Promise((resolve) => {
      window.addEventListener("grant-replay", resolve);
    });
    Object.assign(locks, {
      request: async (...args: Parameters<typeof claim>) => {
        document.documentElement.dataset.replay = "waiting";
        await granted;
        const claimed: unknown = await claim(...args);
        document.documentElement.dataset.replay = "decided";
        return claimed;
      },
    });
  });
  return async () => {
    await page.evaluate(() => window.dispatchEvent(new Event("grant-replay")));
    await expect(page.locator("html")).toHaveAttribute(
      "data-replay",
      "decided",
    );
  };
}

test("the replay window can close while waiting for the lock", async ({
  page,
}) => {
  const decideReplay = await holdReplay(page);
  await stubVerification(page);
  const turns = await refuseFirstSession(page);
  const now = Date.now();
  const setTime = await holdTime(page, now);
  await page.goto("/");
  const visit = page.waitForRequest("**/verify");
  await search(page, "水質");
  await visit;
  await expect(page).toHaveURL(/\/$/);
  await expect(page.locator("html")).toHaveAttribute("data-replay", "waiting");
  await setTime(now + 121_001);
  await decideReplay();
  await expect(input(page)).toHaveValue("水質");
  expect(turns).toEqual([]);
});

test("opening a session can outlast the replay window", async ({ page }) => {
  const now = Date.now();
  const setTime = await holdTime(page, now);
  await stubVerification(page);
  const turns = await refuseFirstSession(page);
  let sessions = 0;
  await page.route("**/api/session", async (route) => {
    if (++sessions === 1) return requireVerification(route);
    await setTime(now + 120_000);
    return session(route, "verification-test");
  });
  await page.goto("/");
  const visit = page.waitForRequest("**/verify");
  await search(page, "水質");
  await visit;
  await expect(input(page)).toBeEnabled();
  await expect(input(page)).toHaveValue("水質");
  await expect(page.locator(".message.user")).toHaveCount(0);
  expect(sessions).toBe(2);
  expect(turns).toEqual([]);
});

for (const claimed of [false, true])
  test(`a returning query leaves the new draft and agent intact (claimed: ${claimed})`, async ({
    page,
  }) => {
    const decideReplay = await holdReplay(page);
    await stubVerification(page);
    const turns = await refuseFirstSession(page);
    await page.route("**/api/access", (route) =>
      route.fulfill({
        json: {
          ...anonymousAccess,
          agents: [{ name: "units", title: { zh: "單位換算", en: "Units" } }],
        },
      }),
    );
    await page.goto("/");
    const visit = page.waitForRequest("**/verify");
    await search(page, "驗證前的查詢");
    await visit;
    await expect(page).toHaveURL(/\/$/);
    const agent = page.getByRole("button", { name: "單位換算" });
    await agent.click();
    await input(page).fill("正在寫的下一題");
    // Without a permit, another copy of this tab has sent the query.
    if (!claimed) await page.evaluate(() => localStorage.clear());
    await decideReplay();
    if (claimed) await expect(page.locator(".assistant")).toHaveCount(1);
    await expect(page.getByRole("button", { name: "送出搜尋" })).toBeEnabled();
    await expect(input(page)).toHaveValue("正在寫的下一題");
    await expect(agent).toHaveAttribute("aria-pressed", "true");
    expect(turns).toEqual(claimed ? ["驗證前的查詢"] : []);
  });

test("a search by hand replaces a query that is still on its way back", async ({
  page,
}) => {
  const decideReplay = await holdReplay(page);
  await stubVerification(page);
  const turns = await refuseFirstSession(page);
  await page.route("**/api/turn", (route) => {
    turns.push(route.request().postDataJSON().query);
    return reply(route, turns.length);
  });
  await page.goto("/");
  const visit = page.waitForRequest("**/verify");
  await search(page, "驗證前的查詢");
  await visit;
  await expect(page).toHaveURL(/\/$/);
  await expect(input(page)).toBeEnabled();
  await search(page, "手動送出的查詢");
  await expect(page.locator(".assistant")).toHaveCount(1);
  await decideReplay();
  await expect(input(page)).toBeEnabled();
  await search(page, "接著追問");
  await expect(page.locator(".assistant").last()).toContainText(replyMessage);
  await expect.poll(() => turns).toEqual(["手動送出的查詢", "接著追問"]);
});

test("the same-origin opener copy cannot submit a second replay", async ({
  page,
  context,
}) => {
  const proof = "/.within.website/x/cmd/anubis/api/pass-challenge";
  await context.route(`**${proof}`, (route) =>
    route.fulfill({ status: 302, headers: { Location: "/" } }),
  );
  await context.route("**/verify", (route) =>
    route.fulfill({
      status: 403,
      headers: { "Referrer-Policy": "no-referrer" },
      contentType: "text/html; charset=utf-8",
      body: `<a href="${proof}">驗證完成</a>`,
    }),
  );
  let sessions = 0;
  const turns: string[] = [];
  await context.route("**/api/access", (route) =>
    route.fulfill({ json: anonymousAccess }),
  );
  await context.route("**/api/session", (route) =>
    ++sessions === 1
      ? requireVerification(route)
      : session(route, "verification-test"),
  );
  await context.route("**/api/turn", (route) => {
    turns.push(route.request().postDataJSON().query);
    return reply(route, 1);
  });

  await page.goto("/");
  const query = "只能重送一次的查詢";
  await search(page, query);
  const proofLink = page.getByRole("link", { name: "驗證完成" });
  await expect(proofLink).toBeVisible();
  const [copy] = await Promise.all([
    page.waitForEvent("popup"),
    page.evaluate(() => {
      window.open("/verify");
    }),
  ]);
  await expect(copy.getByRole("link", { name: "驗證完成" })).toBeVisible();
  expect(
    await copy.evaluate((key) => sessionStorage.getItem(key), queryKey),
  ).toBe(await page.evaluate((key) => sessionStorage.getItem(key), queryKey));
  await proofLink.click();
  await expect(page.locator(".assistant")).toContainText(replyMessage);
  await copy.getByRole("link", { name: "驗證完成" }).click();
  await expect(input(copy)).toBeEnabled();
  await expect(input(copy)).toHaveValue(query);
  expect(turns).toEqual([query]);
});

test("unverified visitors can read the direct help URL before verifying on return", async ({
  page,
}) => {
  const visits = await stubVerification(page);
  await page.route("**/api/access", (route) =>
    route.request().headers().cookie?.includes("test_challenge=passed")
      ? route.fulfill({ json: anonymousAccess })
      : requireVerification(route),
  );
  const preflight = page.waitForResponse("**/api/access");
  await page.goto("/help#limits");
  expect((await preflight).status()).toBe(403);
  const heading = page.locator("h2#limits");
  await expect(heading).toBeFocused();
  await expect(page).toHaveURL(/\/help#limits$/);
  await expect(page.getByRole("button", { name: "重新驗證" })).toHaveCount(0);
  expect(visits).toEqual([]);
  await page.getByRole("link", { name: "返回搜尋" }).click();
  await expect.poll(() => visits).toEqual(["/verify"]);
  await expect(input(page)).toBeEnabled();
});
