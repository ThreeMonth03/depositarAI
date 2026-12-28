import { expect, type Page, type Route, test } from "@playwright/test";

import type { PublicSession } from "../src/generated/public-types";
import {
  activeAlert,
  expireWhenDue,
  pauseClock,
  privateAccess,
} from "./access-fixture";
import { composerReady, searchEnded } from "./ask";
import {
  advance,
  conditions,
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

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
          cards: [{ ...sampleCards(1)[0], rank: 1, metadata_modified: "" }],
          relevant_count: null,
          warnings: [],
          parsed_conditions: conditions,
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
  await expect(keep).toBeFocused();
  await expect(warning).toContainText("這次搜尋無法再延長");
  await expect(warning).toContainText("你仍可下載清單");
  await keep.press("Enter");
  expect(counts).toEqual([0, 1, 2, 3, 4]);
  await warning.getByRole("link", { name: "下載清單" }).click();
  await expect(page.locator(".result-export summary")).toBeFocused();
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
    await searchEnded(page, 1);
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
      expect(await stored(page)).toBeNull();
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
  test(`one status read after ${scenario} respects New search`, async ({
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
    await searchEnded(page, 1);
    await box.fill("草稿");
    const cards = page.locator(".result-card");
    await expect(cards).toHaveCount(1);
    if (scenario === "hidden") await visibility(page, true);
    if (scenario === "wake")
      await page.clock.setSystemTime(start.getTime() + 2400_000);
    else
      await page.clock.fastForward(scenario === "hidden" ? 7200_000 : 1800_000);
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
      // The page may still be reading the reply: go on in steps that are
      // shorter than the two minutes of the notice.
      await expect(async () => {
        await page.clock.fastForward(100_000);
        const notice = page.locator(".result-expiry");
        await expect(notice).toBeVisible({ timeout: 100 });
      }).toPass({ intervals: [0] });
      await expect(cards).toHaveCount(1);
    }
    await expect(box).toHaveValue(scenario === "reset" ? "" : "更新的草稿");
    expect(reads).toEqual(["Bearer reading"]);
    expect(posts).toEqual(["POST"]);
  });
}

test("a hidden tab keeps a follow-up whose answer arrives after expiry", async ({
  page,
}) => {
  await pauseClock(page);
  const gate = Promise.withResolvers<void>();
  await fixture(page, async (route) => {
    if (route.request().postDataJSON().version) await gate.promise;
    await reply(route);
  });
  await expireWhenDue(page);
  await page.goto("/?lang=en");
  await search(page);
  await searchEnded(page, 1);
  // The page gives up on a question long before a search ends.
  await page.clock.fastForward(1790_000);
  const sent = page.waitForRequest("**/api/turn");
  await search(page, "What about lakes?");
  await sent;
  await visibility(page, true);
  await page.clock.fastForward(10_000);
  const checked = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/session") && response.status() === 410,
  );
  gate.resolve();
  await checked;
  await expect(page.locator(".search-progress")).toHaveCount(0);
  await visibility(page, false);
  await expect(activeAlert(page)).toContainText("expired");
  await expect(advance(page)).toHaveValue("What about lakes?");
});

for (const order of [
  "edit first",
  "status first",
  "success first",
  "question",
]) {
  test(`a deadline check preserves the visitor's action: ${order}`, async ({
    page,
  }) => {
    await pauseClock(page);
    const turn = Promise.withResolvers<void>();
    const status = Promise.withResolvers<void>();
    const posts: unknown[] = [];
    await fixture(page, async (route) => {
      posts.push(route.request().postDataJSON());
      if (posts.length === 1) return reply(route);
      await turn.promise;
      if (order === "question") return reply(route);
      if (order === "success first")
        return reply(
          route,
          results({
            applied_conditions: {
              place: null,
              time: null,
              formats: { mode: "any", include: ["PDF"], exclude: [] },
            },
          }),
        );
      return route.fulfill({
        status: 503,
        json: { error: { code: "unavailable" } },
      });
    });
    await page.route("**/api/session", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await status.promise;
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
    await page.goto("/?lang=en");
    await search(page);
    await searchEnded(page, 1);
    await page.clock.fastForward(1790_000);
    const bar = page.getByRole("group", { name: "Edit search filters" });
    const pdf = bar.getByRole("checkbox", { name: "PDF" });
    if (order !== "question") {
      await bar.getByRole("button", { name: "Format", exact: true }).click();
      await pdf.check();
      await bar.getByRole("button", { name: "Apply and search" }).click();
      await expect.poll(() => posts.length).toBe(2);
    }
    const reading = page.waitForRequest(
      (request) =>
        request.url().endsWith("/api/session") && request.method() === "GET",
    );
    await page.clock.fastForward(10_000);
    await reading;
    if (order === "question") {
      await search(page, "What about lakes?");
      turn.resolve();
      status.resolve();
      await expect.poll(() => posts.length).toBe(2);
      expect(posts[1]).toMatchObject({
        query: "What about lakes?",
        version: 1,
      });
      await composerReady(page);
      return;
    }
    if (order === "status first") {
      status.resolve();
      await expect(page.locator(".result-expiry")).toHaveCount(0);
    }
    const answered = page.waitForResponse("**/api/turn");
    turn.resolve();
    await answered;
    if (order !== "status first") {
      await expect(pdf).toBeChecked();
      status.resolve();
    }
    await composerReady(page);
    if (order === "success first") {
      await expect(bar.getByRole("form")).toHaveCount(0);
      await expect(page.locator(".message.assistant")).toHaveCount(2);
    } else {
      await expect(pdf).toBeChecked();
      await expect(bar.getByRole("alert")).toBeVisible();
      await expect(page.locator(".message.user")).toHaveCount(1);
    }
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
