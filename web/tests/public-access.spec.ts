import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import {
  activeAlert,
  anonymousAccess,
  expiredSession,
  newSession,
  privateAccess,
  rejectedReply,
  submitRivers,
} from "./access-fixture";
import { composerReady, searchEnded } from "./ask";
import { advance, fixture, reply } from "./english-fixture";

for (const change of ["none", "link", "new text", "composition"]) {
  test(`held Enter during access checking with ${change}`, async ({ page }) => {
    const gate = Promise.withResolvers<void>();
    const sent: string[] = [];
    await fixture(page, (route) => {
      sent.push(route.request().postDataJSON().query);
      return reply(route);
    });
    await page.route("**/api/access", async (route) => {
      await gate.promise;
      await route.fallback();
    });
    await page.goto("/?lang=en");
    const box = advance(page);
    await expect(page.locator(".access-status")).toBeVisible();
    await box.fill("Rivers");
    await page.keyboard.down("Enter");
    await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    await expect(box).toHaveValue("Rivers");
    if (change === "link") {
      await page.evaluate(() => {
        location.hash = "q=Lakes";
      });
      await expect(box).toHaveValue("Lakes");
    }
    if (change === "new text") await box.fill("Lakes");
    if (change === "composition") await box.dispatchEvent("compositionstart");
    gate.resolve();
    await composerReady(page);
    if (change === "none") {
      await expect(page.locator(".message.user")).toHaveCount(1);
      await searchEnded(page, 1);
      expect(sent).toEqual(["Rivers"]);
    } else {
      await expect(box).toHaveValue(
        change === "composition" ? "Rivers" : "Lakes",
      );
      expect(sent).toEqual([]);
    }
  });
}

test("typing during the access check waits for an explicit submission", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  const calls: string[] = [];
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    calls.push(path);
    if (path === "/api/access") {
      await gate.promise;
      return route.fulfill({ json: anonymousAccess });
    }
    return route.fulfill({
      json: path === "/api/session" ? newSession : rejectedReply,
    });
  });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  const submit = page.getByRole("button", { name: "送出搜尋" });
  await expect(page.locator(".access-status")).toBeVisible();
  const keyboard = await page.context().newCDPSession(page);
  const compose = (text: string) =>
    keyboard.send("Input.imeSetComposition", {
      text,
      selectionStart: text.length,
      selectionEnd: text.length,
    });
  // An input method takes the confirming key; the page sees code 229.
  const confirmCandidate = () =>
    input.dispatchEvent("keydown", {
      key: "Enter",
      keyCode: 229,
      isComposing: true,
    });
  await input.focus();
  await compose("河川");
  await expect(submit).toBeDisabled();
  await confirmCandidate();
  await expect(input).toHaveValue("河川");
  gate.resolve();
  await expect(submit).toBeEnabled();
  await confirmCandidate();
  await compose("河川水質");
  await keyboard.send("Input.insertText", { text: "河川水質" });
  await expect(input).toHaveValue("河川水質");
  expect(calls).toEqual(["/api/access"]);
  await submit.click();
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  expect(calls).toEqual(["/api/access", "/api/session", "/api/turn"]);
});

for (const edited of [false, true]) {
  test(`Enter during the access check ${edited ? "waits after another edit" : "sends once the check is over"}`, async ({
    page,
  }) => {
    const gate = Promise.withResolvers<void>();
    const queries: string[] = [];
    await page.route("**/api/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/access") {
        await gate.promise;
        return route.fulfill({ json: anonymousAccess });
      }
      if (path === "/api/session") return route.fulfill({ json: newSession });
      queries.push(route.request().postDataJSON().query);
      return route.fulfill({ json: rejectedReply });
    });
    await page.goto("/");
    const input = page.getByRole("textbox", { name: "搜尋或追問" });
    const submit = page.getByRole("button", { name: "送出搜尋" });
    await expect(page.locator(".access-status")).toBeVisible();
    await input.fill("河川");
    await input.press("Enter");
    await input.press("Enter");
    await expect(page.locator(".access-status")).toHaveText(
      "確認完成後，會自動送出你的問題。",
    );
    await expect(input).toHaveValue("河川");
    if (edited) await input.fill("河川水質");
    gate.resolve();
    if (edited) {
      await expect(submit).toBeEnabled();
      await expect(input).toHaveValue("河川水質");
      expect(queries).toEqual([]);
      await input.press("Enter");
    }
    await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
    expect(queries).toEqual([edited ? "河川水質" : "河川"]);
    if (!edited) {
      // Observe the queue before another edit could clear it.
      const recheck = Promise.withResolvers<void>();
      await page.route("**/api/access", async (route) => {
        await recheck.promise;
        return route.fulfill({ json: anonymousAccess });
      });
      await page.evaluate(() => {
        window.dispatchEvent(
          new PageTransitionEvent("pageshow", {
            persisted: true,
          }),
        );
      });
      await expect(page.locator(".access-status")).toHaveText(
        "正在確認使用狀態…",
      );
      recheck.resolve();
      await composerReady(page);
      await input.fill("下一題");
      await expect(submit).toBeEnabled();
      await expect(input).toHaveValue("下一題");
      expect(queries).toEqual(["河川"]);
    }
  });
}

for (const initial of ["", " ", "水".repeat(513), "河川"])
  test(`a replacement after Enter on ${initial.length} characters waits`, async ({
    page,
  }) => {
    const gate = Promise.withResolvers<void>();
    await page.route("**/api/access", async (route) => {
      await gate.promise;
      return route.fulfill({ json: anonymousAccess });
    });
    const calls: string[] = [];
    await page.route("**/api/session", (route) => {
      calls.push("session");
      return route.fulfill({ json: newSession });
    });
    await page.goto("/");
    const input = page.getByRole("search").getByRole("textbox");
    await input.fill(initial);
    await input.press("Enter");
    if (initial === "河川") {
      await page.evaluate(() => {
        location.hash = "q=birds";
      });
      await expect(input).toHaveValue("birds");
    } else {
      await expect(page.locator(".access-status")).toHaveText(
        "正在確認使用狀態…",
      );
      await page.locator(".examples button").first().click();
    }
    gate.resolve();
    await expect(page.getByRole("search").getByRole("button")).toBeEnabled();
    await expect(input).not.toHaveValue("");
    expect(calls).toEqual([]);
  });

test("a failed check announces the unsent question and retries once", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  let checks = 0;
  await page.route("**/api/access", async (route) => {
    if (++checks > 1) return route.fulfill({ json: anonymousAccess });
    await gate.promise;
    return route.abort();
  });
  await page.route("**/api/session", (route) =>
    route.fulfill({ json: newSession }),
  );
  const turns: string[] = [];
  await page.route("**/api/turn", (route) => {
    turns.push(route.request().postDataJSON().query);
    return route.fulfill({ json: rejectedReply });
  });
  await page.goto("/?lang=en");
  const input = page.getByRole("search").getByRole("textbox");
  await input.fill("Rivers");
  await input.press("Enter");
  await expect(page.locator(".access-status[role=status]")).toHaveText(
    "We’ll send your question when the access check finishes.",
  );
  gate.resolve();
  await expect(activeAlert(page)).toContainText("Your question wasn’t sent.");
  await page.getByRole("button", { name: "Check again" }).click();
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  expect(turns).toEqual(["Rivers"]);
});

test("public guest requests send the same-origin guest cookie and keep the search token separate", async ({
  page,
  context,
  baseURL,
}) => {
  await context.addCookies([
    {
      name: "depositar-guest-fixture",
      value: "verified-cookie",
      url: baseURL!,
    },
  ]);
  const calls: { path: string; headers: Record<string, string> }[] = [];
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    calls.push({ path, headers: route.request().headers() });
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
  await composerReady(page);
  expect(calls.map((call) => call.path)).toEqual(["/api/access"]);
  await submitRivers(page);
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  expect(calls.map((call) => call.path)).toEqual([
    "/api/access",
    "/api/session",
    "/api/turn",
  ]);
  for (const call of calls)
    expect(call.headers.cookie).toContain(
      "depositar-guest-fixture=verified-cookie",
    );
  expect(calls[0].headers.authorization).toBeUndefined();
  expect(calls[1].headers.authorization).toBeUndefined();
  expect(calls[2].headers.authorization).toBe(`Bearer ${newSession.token}`);
  expect(
    await page.evaluate(() => [localStorage.length, sessionStorage.length]),
  ).toEqual([0, 0]);
});

test("private mode keeps the existing search flow without login or eager session creation", async ({
  page,
}) => {
  const calls: string[] = [];
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    calls.push(path);
    return route.fulfill({
      json:
        path === "/api/access"
          ? privateAccess
          : path === "/api/session"
            ? newSession
            : rejectedReply,
    });
  });
  await page.goto("/");
  await composerReady(page);
  await expect(
    page.getByRole("link", { name: "免費登入", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "登出", exact: true }),
  ).toHaveCount(0);
  expect(calls).toEqual(["/api/access"]);
  await submitRivers(page);
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  expect(calls).toEqual(["/api/access", "/api/session", "/api/turn"]);
});

for (const access of [privateAccess, anonymousAccess]) {
  test(`${access.mode} access survives restoring a page`, async ({ page }) => {
    const versions: (string | undefined)[] = [];
    await page.route("**/api/access", (route) => {
      versions.push(route.request().headers()["x-depositar-access-version"]);
      return route.fulfill({ json: access });
    });
    await page.goto("/");
    await composerReady(page);
    const rechecked = page.waitForResponse("**/api/access");
    await page.evaluate(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    await rechecked;
    await composerReady(page);
    await expect(activeAlert(page)).toHaveCount(0);
    expect(versions).toEqual(["3", "3"]);
  });
}

test("a lost search session requires reset without offering a login route in private mode", async ({
  page,
}) => {
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/turn")
      return route.fulfill({
        status: 401,
        json: { error: { code: "session_required" } },
      });
    return route.fulfill({
      json: path === "/api/access" ? privateAccess : newSession,
    });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText("請開始新搜尋");
  await expect(
    page.getByRole("link", { name: "免費登入", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("textbox", { name: "搜尋或追問" }),
  ).toBeDisabled();
  await page.getByRole("button", { name: "＋ 新搜尋" }).click();
  await composerReady(page);
});

for (const [code, message] of [
  ["quota_exceeded", "新搜尋的次數已達上限"],
  ["session_capacity", "目前開啟的搜尋太多，請稍後再試。"],
  ["session_busy", "先前的搜尋還在進行"],
] as const)
  test(`${code} is explained without automatic retries or allocating a session`, async ({
    page,
  }) => {
    const calls: string[] = [];
    await page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      calls.push(path);
      return path === "/api/access"
        ? route.fulfill({ json: anonymousAccess })
        : route.fulfill({ status: 429, json: { error: { code } } });
    });
    await page.goto("/");
    await submitRivers(page);
    await expect(activeAlert(page)).toContainText(message);
    await expect(page.getByRole("button", { name: "新搜尋" })).toBeEnabled();
    expect(calls).toEqual(["/api/access", "/api/session"]);
  });

test("access failure keeps a draft until the visitor checks again", async ({
  page,
}) => {
  let checks = 0;
  await page.route("**/api/**", (route) => {
    expect(new URL(route.request().url()).pathname).toBe("/api/access");
    checks++;
    return checks === 1
      ? route.fulfill({ status: 503, json: { error: { code: "unavailable" } } })
      : route.fulfill({ json: privateAccess });
  });
  await page.goto("/");
  await expect(activeAlert(page)).toContainText("暫時無法確認使用狀態");
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  const submit = page.getByRole("button", { name: "送出搜尋" });
  await input.fill("河川水質");
  await expect(submit).toBeDisabled();
  expect(checks).toBe(1);
  await page.getByRole("button", { name: "重新確認" }).click();
  await expect(submit).toBeEnabled();
  await expect(input).toHaveValue("河川水質");
  expect(checks).toBe(2);
});

test("maintenance on access offers a manual recheck before enabling search", async ({
  page,
}) => {
  let checks = 0;
  await page.route("**/api/access", (route) => {
    checks++;
    return checks === 1
      ? route.fulfill({
          status: 503,
          headers: { "Retry-After": "60" },
          json: { error: { code: "public_entry_maintenance" } },
        })
      : route.fulfill({ json: anonymousAccess });
  });
  await page.goto("/");
  const notice = page.locator(".state-notice");
  await expect(notice).toContainText("搜尋服務暫時無法使用，請稍後再試。");
  await expect(notice).toHaveCSS("border-left-color", "rgb(20, 100, 72)");
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  await expect(input).toBeDisabled();
  expect(checks).toBe(1);
  await page.getByRole("button", { name: "重新確認" }).click();
  await composerReady(page);
});

test("a guest can retry invalid input and unavailable service with the same session and version", async ({
  page,
}) => {
  let sessions = 0;
  const turns: { authorization: string; version: number }[] = [];
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access")
      return route.fulfill({
        json: anonymousAccess,
      });
    if (path === "/api/session") {
      expect(request.method()).toBe("POST");
      sessions++;
      return route.fulfill({ json: newSession });
    }
    turns.push({
      authorization: request.headers().authorization,
      version: request.postDataJSON().version,
    });
    return turns.length < 3
      ? route.fulfill({
          status: turns.length === 1 ? 422 : 503,
          json: { error: { code: "unavailable" } },
        })
      : route.fulfill({ json: rejectedReply });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText("無法讀取這個問題");
  await searchEnded(page, 1);
  expect(turns).toHaveLength(1);
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText("暫時無法完成搜尋");
  await expect(page.locator(".state-notice")).toHaveCSS(
    "border-left-color",
    "rgb(138, 48, 39)",
  );
  await searchEnded(page, 2);
  expect(turns).toHaveLength(2);
  await submitRivers(page);
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  await expect(activeAlert(page)).toHaveCount(0);
  expect(sessions).toBe(1);
  expect(turns).toEqual(
    Array.from({ length: 3 }, () => ({
      authorization: `Bearer ${newSession.token}`,
      version: 0,
    })),
  );
});

test("an unknown time zone keeps the question without a retry", async ({
  page,
}) => {
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      status: 422,
      json: { error: { code: "invalid_timezone" } },
    }),
  );
  await page.goto("/");
  await submitRivers(page);
  const alert = page.locator(".state-notice");
  await expect(alert).toContainText("網站無法辨識瀏覽器的時區。");
  await expect(alert.getByRole("button")).toHaveCount(0);
  await expect(page.getByRole("textbox")).toHaveValue("河川水質");
});

test("maintenance during a turn allows retry with the existing session and version", async ({
  page,
}) => {
  let sessions = 0;
  const turns: number[] = [];
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/access") return route.fulfill({ json: anonymousAccess });
    if (path === "/api/session") {
      sessions++;
      return route.fulfill({ json: newSession });
    }
    turns.push(route.request().postDataJSON().version);
    return turns.length === 1
      ? route.fulfill({
          status: 503,
          json: { error: { code: "public_entry_maintenance" } },
        })
      : route.fulfill({ json: rejectedReply });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText(
    "搜尋服務暫時無法使用，請稍後再試。",
  );
  expect(turns).toEqual([0]);
  await page.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  await expect(activeAlert(page)).toHaveCount(0);
  expect(sessions).toBe(1);
  expect(turns).toEqual([0, 0]);
});

const outage = {
  status: 503,
  headers: { "Retry-After": "Thu, 01 Jan 2099 04:30:00 GMT" },
  json: { error: { code: "public_entry_maintenance" } },
};

const maintenanceColors = {
  light: {
    background: "rgb(238, 242, 239)",
    border: "rgb(20, 100, 72)",
    text: "rgb(21, 42, 36)",
  },
  dark: {
    background: "rgb(41, 52, 46)",
    border: "rgb(160, 223, 191)",
    text: "rgb(239, 246, 241)",
  },
};

test.describe("office edge maintenance", () => {
  test.use({ timezoneId: "Asia/Taipei" });

  for (const [device, viewport] of Object.entries({
    desktop: { width: 1280, height: 900 },
    mobile: { width: 390, height: 844 },
  })) {
    for (const colorScheme of ["light", "dark"] as const) {
      test(`${device} ${colorScheme} retains the query and offers one-click retry`, async ({
        page,
      }) => {
        await page.clock.install({ time: new Date("2099-01-01T04:29:00Z") });
        await page.setViewportSize(viewport);
        await page.emulateMedia({ colorScheme });
        let sessions = 0;
        const turns: { query: string; version: number }[] = [];
        await page.route("**/api/**", (route) => {
          const path = new URL(route.request().url()).pathname;
          if (path === "/api/access")
            return route.fulfill({ json: anonymousAccess });
          if (path === "/api/session") {
            sessions++;
            return route.fulfill({ json: newSession });
          }
          const { query, version } = route.request().postDataJSON();
          turns.push({ query, version });
          return route.fulfill(
            turns.length === 1 ? outage : { json: rejectedReply },
          );
        });
        await page.goto("/");
        await submitRivers(page);
        const notice = page.locator(".state-notice");
        await expect(notice).toContainText("服務維護中，預計 12:30 恢復");
        const { background, border, text } = maintenanceColors[colorScheme];
        await expect(notice).toHaveCSS("background-color", background);
        await expect(notice).toHaveCSS("border-left-color", border);
        await expect(notice).toHaveCSS("color", text);
        const draft = page.getByRole("textbox", { name: "搜尋或追問" });
        await expect(draft).toHaveValue("河川水質");
        const audit = await new AxeBuilder({ page }).analyze();
        expect(audit.violations).toEqual([]);
        await page.screenshot({
          path: `test-results/ui-preview/maintenance-${device}-${colorScheme}.png`,
          animations: "disabled",
        });
        expect(turns).toEqual([{ query: "河川水質", version: 0 }]);
        const retry = page.getByRole("button", { name: "重試這次搜尋" });
        await expect(retry).toBeDisabled();
        await page.clock.fastForward(61_000);
        await retry.click();
        await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
        await expect(draft).toHaveValue("");
        expect(sessions).toBe(1);
        expect(turns).toEqual([
          { query: "河川水質", version: 0 },
          { query: "河川水質", version: 0 },
        ]);
      });
    }
  }

  test("a maintenance draft can be resent after the session expires", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date("2099-01-01T04:20:00Z") });
    let sessions = 0;
    let turns = 0;
    await page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/access")
        return route.fulfill({ json: anonymousAccess });
      if (path === "/api/session") {
        if (route.request().method() === "GET")
          return route.fulfill(expiredSession);
        sessions++;
        return route.fulfill({ json: { ...newSession, expires_in: 120 } });
      }
      expect(route.request().postDataJSON().query).toBe("河川水質");
      return route.fulfill(++turns === 1 ? outage : { json: rejectedReply });
    });
    await page.goto("/");
    await submitRivers(page);
    await expect(activeAlert(page)).toContainText("服務維護中");
    await page.clock.fastForward(121_000);
    await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toHaveValue(
      "河川水質",
    );
    expect(turns).toBe(1);
    const retry = page.getByRole("button", { name: "重試這次搜尋" });
    await expect(retry).toBeDisabled();
    await page.clock.fastForward(480_000);
    await retry.click();
    await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
    expect(sessions).toBe(2);
  });
});

test("an interrupted turn requires a new search before another model request", async ({
  page,
}) => {
  let sessions = 0;
  let turns = 0;
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access")
      return route.fulfill({
        json: privateAccess,
      });
    if (path === "/api/session") {
      if (request.method() === "POST") sessions++;
      else if (request.method() === "GET")
        return route.fulfill({ status: 409 });
      return route.fulfill({ json: newSession });
    }
    turns++;
    return turns === 1
      ? route.abort("connectionreset")
      : route.fulfill({ json: rejectedReply });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText(
    "搜尋已到期或狀態不同步，請開始新搜尋。",
  );
  await expect(
    page.getByRole("textbox", { name: "搜尋或追問" }),
  ).toBeDisabled();
  expect(turns).toBe(1);
  await page.getByRole("button", { name: "＋ 新搜尋" }).click();
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
  await submitRivers(page);
  await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
  expect(sessions).toBe(2);
  expect(turns).toBe(2);
});

const searchReply = {
  ...rejectedReply,
  result: {
    ...rejectedReply.result,
    status: "ok",
    state: {
      topic: "河川水質",
      time: null,
      formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
    },
    timing_ms: { total: 25 },
    search: {
      cards: [
        {
          dataset_id: "public-water",
          title: "河川水質公開資料",
          url: "https://data.depositar.io/dataset/public-water",
          snippet: "河川觀測資料",
          organization_title: "測試資料機構",
          resource_formats: ["CSV"],
          resource_context: [],
          temporal_coverage: { start: null, end: null, status: "absent" },
          condition_status: "match",
          condition_parts: {},
        },
      ],
      applied_conditions: {
        time: null,
        place: null,
        formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
      },
      relevant_count: null,
      warnings: [],
    },
  },
};

test("guest mode lets visitors search immediately with a compact mobile layout", async ({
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
            : searchReply,
    });
  });
  await page.setViewportSize({ width: 320, height: 780 });
  await page.goto("/");
  await composerReady(page);
  await expect(page.locator('[data-value="allowance"]')).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "免費登入，取得較多額度" }),
  ).toHaveCount(0);
  expect(calls).toEqual(["/api/access"]);
  await submitRivers(page);
  await expect(page.locator(".result-card")).toHaveCount(1);
  expect(calls).toEqual(["/api/access", "/api/session", "/api/turn"]);
  await page.screenshot({
    path: "test-results/public-guest-mobile.png",
    fullPage: true,
  });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
});

for (const [code, message] of [
  ["guest_quota_exceeded", "本小時的搜尋次數已用完"],
  ["network_quota_exceeded", "你所在網路共用的搜尋次數已用完"],
  ["pool_quota_exceeded", "你所在網路共用的搜尋次數已用完"],
  ["global_quota_exceeded", "全站的搜尋次數已用完"],
] as const)
  test(`${code} preserves results and retries only the failed turn when requested`, async ({
    page,
  }) => {
    await page.clock.install();
    const turns: {
      query: string;
      version: number;
      token: string | undefined;
    }[] = [];
    let sessions = 0;
    await page.route("**/api/**", (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === "/api/access")
        return route.fulfill({ json: anonymousAccess });
      if (path === "/api/session") {
        sessions++;
        return route.fulfill({ json: newSession });
      }
      const body = request.postDataJSON();
      turns.push({
        query: body.query,
        version: body.version,
        token: request.headers().authorization,
      });
      if (turns.length === 2)
        return route.fulfill({
          status: 429,
          headers: {
            "Retry-After": "120",
            "X-Network-RateLimit-Reset": "3600",
          },
          json: { error: { code } },
        });
      return route.fulfill({
        json: { ...searchReply, version: turns.length === 1 ? 1 : 2 },
      });
    });
    await page.goto("/");
    await submitRivers(page);
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    await page
      .getByRole("textbox", { name: "搜尋或追問" })
      .fill("改成 2024 年");
    await page.getByRole("button", { name: "送出搜尋" }).click();
    const alert = page.locator(".state-notice");
    await expect(alert).toContainText(message);
    await expect(alert).toHaveCSS("border-left-color", "rgb(138, 48, 39)");
    await expect(alert).toContainText("約 2 分鐘後再試");
    await expect(
      alert.getByRole("link", { name: "免費登入，取得較多額度" }),
    ).toHaveCount(0);
    await expect(page.locator(".result-card:visible")).toHaveCount(1);
    const results = page.locator(".results").last();
    await expect(results.getByText("主題：河川水質")).toBeVisible();
    const conditions = results.getByRole("group", { name: "這次的搜尋條件" });
    await expect(conditions.getByText("至少列有 CSV")).toBeVisible();
    expect(turns).toHaveLength(2);
    const retry = alert.getByRole("button", { name: "重試這次搜尋" });
    await expect(retry).toBeDisabled();
    await page.clock.fastForward(120_000);
    await retry.click();
    await expect(activeAlert(page)).toHaveCount(0);
    await expect(page.locator(".assistant")).toHaveCount(2);
    await expect(page.locator(".message.user")).toHaveCount(2);
    expect(sessions).toBe(1);
    expect(turns).toEqual([
      { query: "河川水質", version: 0, token: `Bearer ${newSession.token}` },
      {
        query: "改成 2024 年",
        version: 1,
        token: `Bearer ${newSession.token}`,
      },
      {
        query: "改成 2024 年",
        version: 1,
        token: `Bearer ${newSession.token}`,
      },
    ]);
  });

test("identity changes discard the old conversation and use a fresh session", async ({
  page,
}) => {
  let sessions = 0;
  const turns: { query: string; version: number; token: string | undefined }[] =
    [];
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access")
      return route.fulfill({
        json:
          turns.length < 2
            ? anonymousAccess
            : {
                ...anonymousAccess,
                principal: { kind: "guest", id: "d".repeat(64) },
              },
      });
    if (path === "/api/session")
      return route.fulfill({
        json: { ...newSession, token: `identity-session-${++sessions}` },
      });
    const body = request.postDataJSON();
    turns.push({
      query: body.query,
      version: body.version,
      token: request.headers().authorization,
    });
    return turns.length === 2
      ? route.fulfill({
          status: 410,
          json: { error: { code: "session_expired" } },
        })
      : route.fulfill({ json: searchReply });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(page.locator(".result-card")).toHaveCount(1);
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText("使用資格已更新");
  await expect(page.locator(".message")).toHaveCount(0);
  await expect(page.locator(".result-card")).toHaveCount(0);
  await submitRivers(page);
  await expect(page.locator(".result-card")).toHaveCount(1);
  expect(turns.map((turn) => [turn.token, turn.version])).toEqual([
    ["Bearer identity-session-1", 0],
    ["Bearer identity-session-1", 1],
    ["Bearer identity-session-2", 0],
  ]);
});

test("malformed access never enables search", async ({ page }) => {
  const calls: string[] = [];
  await page.route("**/api/**", (route) => {
    calls.push(new URL(route.request().url()).pathname);
    return route.fulfill({
      json: { auth_required: false, authenticated: false },
    });
  });
  await page.goto("/");
  await expect(activeAlert(page)).toContainText("暫時無法確認使用狀態");
  await page.getByRole("button", { name: "重新確認" }).click();
  await expect.poll(() => calls).toEqual(["/api/access", "/api/access"]);
  await expect(activeAlert(page)).toContainText("暫時無法確認使用狀態");
  await expect(page.getByRole("button", { name: "送出搜尋" })).toBeDisabled();
});

test("multiple reset headers are treated as hints and never trigger automatic retries", async ({
  page,
}) => {
  let sessions = 0;
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/access") return route.fulfill({ json: anonymousAccess });
    sessions++;
    return route.fulfill({
      status: 429,
      headers: {
        "X-Guest-RateLimit-Reset": "20",
        "X-Global-RateLimit-Reset": "120",
      },
      json: { error: { code: "rate_limited" } },
    });
  });
  await page.goto("/");
  await submitRivers(page);
  await expect(activeAlert(page)).toContainText("約 2 分鐘後再試");
  expect(sessions).toBe(1);
});

for (const [retryAfter, hint] of [
  [120, "約 2 分鐘後再試"],
  [-1, "約 10 分鐘後再試"],
  ["120", "約 10 分鐘後再試"],
] as const)
  test(`quota retry hint validates structured retry_after_seconds ${JSON.stringify(retryAfter)}`, async ({
    page,
  }) => {
    let sessions = 0;
    await page.route("**/api/**", (route) => {
      if (new URL(route.request().url()).pathname === "/api/access")
        return route.fulfill({ json: anonymousAccess });
      sessions++;
      return route.fulfill({
        status: 429,
        headers: { "X-Global-RateLimit-Reset": "600" },
        json: {
          error: {
            code: "global_quota_exceeded",
            retry_after_seconds: retryAfter,
          },
        },
      });
    });
    await page.goto("/");
    await submitRivers(page);
    await expect(activeAlert(page)).toContainText(hint);
    expect(sessions).toBe(1);
  });
