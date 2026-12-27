import { expect, type Page, type Route, test } from "@playwright/test";

import type { PublicSession } from "../src/generated/public-types";
import { activeAlert, privateAccess } from "./access-fixture";
import { searchEnded } from "./ask";
import { reply, results, sampleCards } from "./english-fixture";

async function mockSearch(
  page: Page,
  scenario: string,
  counts: number[],
  hold: Promise<void>,
) {
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return route.fulfill({ json: privateAccess });
    if (path === "/api/turn")
      return reply(
        route,
        results({
          cards: [{ ...sampleCards(1)[0], rank: 1 }],
          relevant_count: null,
        }),
      );
    if (path === "/api/overview") return route.fulfill({ status: 204 });
    if (request.method() === "DELETE") return route.fulfill({ status: 204 });
    if (request.method() === "POST") {
      expect(request.headers().accept).toBe(
        "application/json; depositar-session=2",
      );
      return route.fulfill({
        json: {
          token: "reading",
          version: 0,
          ...(scenario === "old server" ? {} : { extensions: 0 }),
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession,
      });
    }
    if (request.method() === "GET")
      return route.fulfill({
        status: 410,
        json: { error: { code: "session_expired" } },
      });
    expect(request.method()).toBe("PATCH");
    expect(request.headers().authorization).toBe("Bearer reading");
    const { extensions } = request.postDataJSON();
    counts.push(extensions);
    return respond(route, scenario, counts, hold, extensions);
  });
}

async function respond(
  route: Route,
  scenario: string,
  counts: number[],
  hold: Promise<void>,
  extensions: number,
) {
  if (scenario === "lost" && counts.length === 1) return route.abort();
  if (scenario === "full" && counts.length === 1)
    return route.fulfill({
      status: 429,
      json: { error: { code: "session_capacity" } },
    });
  if (scenario === "expired")
    return route.fulfill({
      status: 410,
      json: { error: { code: "session_expired" } },
    });
  if (scenario === "invalid")
    return route.fulfill({
      json: { extension: { extensions: 2, expires_in: 1801 } },
    });
  await hold;
  return route.fulfill({
    json: {
      extension: { extensions: extensions + 1, expires_in: 1801 },
    },
  });
}

async function noExtension(
  page: Page,
  scenario: string,
  counts: number[],
  start: Date,
) {
  const warning = page.locator(".result-expiry");
  const keep = warning.getByRole("button", { name: "再保留 30 分鐘" });
  const box = page.getByRole("textbox", { name: "搜尋或追問" });
  if (scenario === "sleep") {
    await page.clock.setSystemTime(start.getTime() + 1802_000);
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect(page.locator(".result-card")).toHaveCount(0);
    await expect(box).toHaveValue("草稿");
    expect(counts).toEqual([]);
    return true;
  }
  if (scenario === "old server") {
    await expect(warning).toBeVisible();
    await expect(keep).toHaveCount(0);
    expect(counts).toEqual([]);
    return true;
  }
  if (scenario === "full") {
    await keep.click();
    await expect.poll(() => counts.length).toBe(1);
    await expect(warning).toContainText("暫時無法延長");
    await expect(keep).toBeFocused();
    await expect(keep).toBeEnabled();
    await expect(warning).toContainText("下載清單");
    await keep.press("Enter");
    await expect.poll(() => counts).toEqual([0, 0]);
    return true;
  }
  return false;
}

function stored(page: Page) {
  return page.evaluate(() => sessionStorage.getItem("depositar.search"));
}

async function reachLimit(page: Page, counts: number[]) {
  const warning = page.locator(".result-expiry");
  const keep = warning.getByRole("button", { name: "再保留 30 分鐘" });
  const box = page.getByRole("textbox", { name: "搜尋或追問" });
  for (let count = 1; count < 5; count++) {
    await page.clock.fastForward(count === 1 ? 1798_000 : 1800_000);
    await keep.click();
    await expect(warning).toHaveCount(0);
    expect(counts.at(-1)).toBe(count);
  }
  await page.clock.fastForward(1800_000);
  await expect(warning).toBeVisible();
  await expect(keep).toHaveAttribute("aria-disabled", "true");
  await page.clock.fastForward(1000);
  await expect(page.locator(".result-card")).toHaveCount(0);
  await expect(box).toHaveValue("草稿");
}

for (const scenario of [
  "old server",
  "full",
  "last second",
  "lost",
  "reset",
  "expired",
  "limit",
  "sleep",
  "invalid",
]) {
  test(`the extension follows the server after ${scenario}`, async ({
    page,
  }) => {
    const start = new Date("2026-10-16T12:00:00Z");
    await page.clock.install({ time: start });
    await page.clock.pauseAt(new Date(start.getTime() + 1000));
    let release = () => {};
    const hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    const counts: number[] = [];
    await mockSearch(page, scenario, counts, hold);
    await page.goto("/?lang=zh-TW");
    await page.getByRole("textbox", { name: "搜尋或追問" }).fill("河川水質");
    await page.getByRole("button", { name: "送出搜尋" }).click();
    await searchEnded(page);
    const warning = page.locator(".result-expiry");
    const keep = warning.getByRole("button", { name: "再保留 30 分鐘" });
    const box = page.getByRole("textbox", { name: "搜尋或追問" });
    await box.fill("草稿");
    await page.clock.fastForward(1799_000);
    if (scenario === "full") release();
    if (await noExtension(page, scenario, counts, start)) return;
    await keep.click();
    await expect.poll(() => counts.length).toBe(scenario === "lost" ? 2 : 1);
    if (scenario === "expired") {
      await expect(page.locator(".result-card")).toHaveCount(0);
      await expect(box).toHaveValue("草稿");
      return;
    }
    if (scenario === "invalid") {
      await expect(warning).toContainText("無法確認是否已延長");
      await expect(keep).toBeFocused();
      await expect(keep).toBeEnabled();
      // The privacy page names what the tab keeps until it has an answer.
      expect(await stored(page)).toMatch(/:\+0$/);
      await page.clock.fastForward(1000);
      await expect(page.locator(".result-card")).toHaveCount(0);
      return;
    }
    if (scenario === "reset") {
      await page.getByRole("button", { name: "新搜尋" }).click();
      await expect(page.locator(".result-card")).toHaveCount(0);
      release();
      await page.clock.fastForward(1800_000);
      await expect(warning).toHaveCount(0);
      return;
    }
    await expect(keep).toHaveAttribute("aria-disabled", "true");
    await expect(keep).toBeFocused();
    await page.clock.fastForward(2000);
    release();
    await expect(warning).toHaveCount(0);
    await expect(page.locator(".result-extended[role=status]")).toContainText(
      "已延長 30 分鐘",
    );
    await expect(
      page.getByRole("button", { name: "再保留 30 分鐘" }),
    ).toBeFocused();
    await expect(page.locator(".result-card")).toHaveCount(1);
    await expect(box).toHaveValue("草稿");
    if (scenario === "lost") expect(counts).toEqual([0, 0]);
    expect(await stored(page)).toBeNull();
    if (scenario !== "limit") return;
    await reachLimit(page, counts);
  });
}

for (const scenario of ["timer", "wake", "hidden", "reset", "expired"]) {
  test(`one status read after ${scenario} keeps the draft`, async ({
    page,
  }) => {
    const start = new Date("2026-10-16T12:00:00Z");
    await page.clock.install({ time: start });
    await page.clock.pauseAt(new Date(start.getTime() + 1000));
    const hold = Promise.withResolvers<void>();
    const reads: string[] = [];
    const posts: string[] = [];
    await mockSearch(page, scenario, [], hold.promise);
    await page.route("**/api/session", async (route) => {
      const request = route.request();
      if (request.method() !== "GET") return route.fallback();
      reads.push(request.headers().authorization);
      expect(request.headers()["x-search-turn"]).toBeUndefined();
      await hold.promise;
      if (scenario === "expired") return route.fallback();
      return route.fulfill({
        json: {
          trace: {
            enabled: false,
            shared_search_id: null,
            consent_version: "search-trace-v4",
            retention_days: 3,
            capture_status: "disabled",
            deletion_status: "none",
          },
          resume: {
            version: 1,
            extensions: 1,
            expires_in: 900,
            max_turns: 20,
            searches: [{ version: 1, state: results().state }],
          },
        },
      });
    });
    page.on("request", (request) => {
      if (request.url().endsWith("/api/turn")) posts.push(request.method());
    });
    await page.goto("/?lang=zh-TW");
    const box = page.getByRole("textbox", { name: "搜尋或追問" });
    await box.fill("河川水質");
    await box.press("Enter");
    await searchEnded(page);
    await box.fill("草稿");
    const cards = page.locator(".result-card");
    await expect(cards).toHaveCount(1);
    if (scenario === "hidden") await visibility(page, true);
    if (scenario === "wake")
      await page.clock.setSystemTime(start.getTime() + 2400_000);
    else await page.clock.fastForward(1800_000);
    if (scenario === "hidden") {
      await page.evaluate(() => window.dispatchEvent(new Event("focus")));
      expect(reads).toEqual([]);
      await expect(cards).toHaveCount(1);
    }
    await visibility(page, false);
    await expect.poll(() => reads.length).toBe(1);
    await visibility(page, false);
    await expect(cards).toHaveCount(1);
    await box.fill("更新的草稿");
    if (scenario === "reset") {
      await page.getByRole("button", { name: "新搜尋" }).click();
      await expect(cards).toHaveCount(0);
    }
    hold.resolve();
    if (scenario === "expired") {
      await expect(activeAlert(page)).toContainText("先前的搜尋已到期");
      await expect(cards).toHaveCount(0);
    } else if (scenario !== "reset") {
      await expect(page.locator(".result-expiry")).toHaveCount(0);
      await page.clock.fastForward(780_000);
      await expect(page.locator(".result-expiry")).toBeVisible();
      await expect(cards).toHaveCount(1);
    }
    await expect(box).toHaveValue("更新的草稿");
    expect(reads).toEqual(["Bearer reading"]);
    expect(posts).toEqual(["POST"]);
  });
}

async function visibility(page: Page, hidden: boolean) {
  await page.evaluate((value) => {
    Object.defineProperty(document, "hidden", { value, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new PageTransitionEvent("pageshow"));
  }, hidden);
}
