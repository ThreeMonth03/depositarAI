// The page deletes a search that a new one replaces in the background. The
// visitor hears about it only if the site doesn't confirm the deletion.
import type { Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import {
  activeAlert,
  newSession as session,
  passTimeToAskAgain,
  pauseClock,
  privateAccess,
} from "./access-fixture";
import { ask, composerReady, newSearch, submitWithEnter } from "./ask";
import { results } from "./english-fixture";
import { sendTurn } from "./fixture-replies";
import { observeRequests } from "./late-reply";
import {
  choice,
  completedReplies,
  installAPI,
  openTrace,
  shareSearch,
  submit,
} from "./trace-fixture";

const answer = (route: Route) =>
  sendTurn(route, {
    version: 1,
    context_used: { reference_date: "2026-12-04", timezone: "UTC" },
    result: results({ relevant_count: null }),
  });
const deletionWarning = "We couldn’t confirm that the site deleted";
const badReply = { contentType: "application/json", body: '{"token":' };

for (const failure of ["refused", "lost", "unreadable"]) {
  test(`a deletion that was ${failure} survives another reset and is sent again`, async ({
    page,
  }) => {
    const deleted: string[] = [];
    let opened = 0;
    await pauseClock(page);
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: privateAccess }),
    );
    await page.route("**/api/session", (route) => {
      const request = route.request();
      if (request.method() === "POST")
        return route.fulfill({
          json: { ...session, token: `session-${++opened}` },
        });
      deleted.push(request.headers().authorization);
      if (deleted.length !== 1) return route.fulfill({ status: 204 });
      if (failure === "lost") return route.abort("connectionreset");
      if (failure === "unreadable") return route.fulfill(badReply);
      return route.fulfill({
        status: 503,
        json: { error: { code: "session_store_unavailable" } },
      });
    });
    await page.route("**/api/turn", answer);
    await page.goto("/?lang=en");
    const warning = page.getByText(deletionWarning, { exact: false });
    await ask(page, "Rain");
    await newSearch(page, "en").click();
    await expect(warning).toBeVisible();
    await ask(page, "Rivers");
    await newSearch(page, "en").click();
    await expect.poll(() => deleted).toHaveLength(2);
    await expect(warning).toBeVisible();
    await passTimeToAskAgain(page);
    await expect(warning).toHaveCount(0);
    await page.clock.runFor(300_000);
    expect(deleted).toEqual([
      "Bearer session-1",
      "Bearer session-2",
      "Bearer session-1",
    ]);
  });
}

test("a deletion that never succeeds is sent less often and ends with the search", async ({
  page,
}) => {
  await pauseClock(page);
  // Time in the page doesn't wait for a reply from the test.
  await page.addInitScript(() => {
    const original = window.fetch;
    const sent: number[] = [];
    window.fetch = async (input, init) => {
      if (init?.method !== "DELETE") return original(input, init);
      sent.push(Math.round(Date.now() / 1000));
      document.documentElement.dataset.sent = sent.join();
      return Response.json(
        { error: { code: "unavailable" } },
        { status: 503, headers: { "Retry-After": "2" } },
      );
    };
  });
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  await page.route("**/api/session", (route) =>
    route.fulfill({ json: session }),
  );
  await page.route("**/api/turn", answer);
  await page.goto("/?lang=en");
  await ask(page, "Rain");
  await newSearch(page, "en").click();
  const warning = page.getByText(deletionWarning, { exact: false });
  await expect(warning).toBeVisible();
  for (let time = 0; time < 1780; time += 10) await page.clock.runFor(10_000);
  await expect(warning).toBeVisible();
  await page.clock.runFor(30_000);
  await expect(warning).toHaveCount(0);
  const times = await page.locator("html").getAttribute("data-sent");
  const sent = times!.split(",").map(Number);
  const pauses = sent.slice(1).map((time, index) => time - sent[index]);
  expect(pauses[0]).toBeLessThan(15);
  expect(Math.min(...pauses.slice(5))).toBeGreaterThanOrEqual(60);
  expect(Math.max(...pauses)).toBeLessThan(75);
  await page.clock.runFor(600_000);
  await expect(page.locator("html")).toHaveAttribute("data-sent", times!);
});

for (const opening of ["lost", "cut short", "incomplete"]) {
  test(`an opening whose answer is ${opening} keeps its warning until the search has ended`, async ({
    page,
  }) => {
    await pauseClock(page);
    const gate = Promise.withResolvers<void>();
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: privateAccess }),
    );
    await page.route("**/api/session", async (route) => {
      await gate.promise;
      if (opening === "lost") return route.abort("connectionreset");
      if (opening === "cut short") return route.fulfill(badReply);
      return route.fulfill({ json: { token: session.token } });
    });
    try {
      await page.goto("/?lang=en");
      const sent = page.waitForRequest("**/api/session");
      await page.getByRole("textbox").fill("Rain");
      await submitWithEnter(page);
      await sent;
      await newSearch(page, "en").click();
      await composerReady(page);
      gate.resolve();
      const warning = page.getByText(deletionWarning, { exact: false });
      await expect(warning).toBeVisible();
      await page.clock.runFor(29 * 60_000);
      await expect(warning).toBeVisible();
      await page.clock.runFor(61_000);
      await expect(warning).toHaveCount(0);
    } finally {
      gate.resolve();
    }
  });
}

for (const outcome of ["deleted", "over"] as const)
  test(`the number of a shared search stays through other searches until it is ${outcome}`, async ({
    page,
  }) => {
    const api = await installAPI(page);
    const gate = Promise.withResolvers<void>();
    api.holdDelete = gate.promise;
    api.failDelete = true;
    await pauseClock(page);
    await shareSearch(page);
    await newSearch(page).click();
    await expect.poll(() => api.deletes).toBe(1);
    await submit(page, "新的搜尋");
    await expect(completedReplies(page)).toHaveCount(1);
    await newSearch(page).click();
    await expect.poll(() => api.deletes).toBe(2);
    await openTrace(page);
    const record = page.locator(".trace-state");
    await expect(record).toContainText("a".repeat(32));
    await expect(record).not.toContainText("已刪除");
    gate.resolve();
    const again = page.getByRole("button", { name: "重試撤回" });
    await expect(page.locator(".trace-error")).toBeVisible();
    await expect(again).toBeEnabled();
    await page.screenshot({
      path: `test-results/ui-preview/record-of-two-searches-ago-${outcome}.png`,
    });
    if (outcome === "deleted") {
      api.failDelete = false;
      await passTimeToAskAgain(page);
      await expect(record).toContainText("紀錄已刪除");
      await expect(activeAlert(page)).toHaveCount(0);
    } else {
      await page.clock.runFor(1_801_000);
      await expect(record).toContainText("無法確認是否已刪除，請聯絡維護者");
    }
    await expect(record).toContainText("a".repeat(32));
    await expect(page.locator(".trace-error")).toHaveCount(0);
    await expect(again).toHaveCount(0);
    await expect(choice(page)).toBeEnabled();
  });

test("the number of a shared search stays when the next search loads again", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.failDelete = true;
  await pauseClock(page);
  await shareSearch(page);
  await newSearch(page).click();
  await expect(activeAlert(page)).toContainText("無法確認網站是否已刪除");
  const conflict = {
    status: 409,
    json: { error: { code: "session_changed" } },
  };
  await page.route("**/api/turn", (route) => {
    const { version } = route.request().postDataJSON();
    if (version) return route.fulfill(conflict);
    return sendTurn(route, {
      version: 1,
      trace: api.trace,
      search_versions: [1],
      context_used: { reference_date: "2026-12-04", timezone: "UTC" },
      result: results({ relevant_count: null }),
    });
  });
  await page.route("**/api/session", (route) => {
    const request = route.request();
    if (request.method() !== "GET") return route.fallback();
    if (request.headers()["x-search-turn"]) return route.fulfill(conflict);
    const { state } = results();
    return route.fulfill({
      json: {
        trace: api.trace,
        resume: {
          version: 1,
          expires_in: 1700,
          max_turns: 20,
          searches: [{ version: 1, state }],
        },
      },
    });
  });
  await submit(page, "新的搜尋");
  await expect(page.locator(".results")).toHaveCount(1);
  await submit(page, "只要 CSV");
  await page.getByRole("button", { name: "再試一次", exact: true }).click();
  await expect(page.locator(".previous-results")).toHaveCount(1);
  await openTrace(page);
  await expect(page.locator(".trace-id")).toContainText("a".repeat(32));
  await expect(page.getByRole("button", { name: "重試撤回" })).toBeEnabled();
});

test("a withdrawal that the deletion overtakes doesn’t block the next search", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.failDelete = true;
  await pauseClock(page);
  const withdrawals = await observeRequests(page, "PATCH", "/api/session");
  await shareSearch(page);
  await newSearch(page).click();
  const withdrawing = Promise.withResolvers<void>();
  await page.route("**/api/session", async (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    await withdrawing.promise;
    return route.fulfill({
      status: 410,
      json: { error: { code: "session_expired" } },
    });
  });
  try {
    await openTrace(page);
    await page.getByRole("button", { name: "重試撤回" }).click();
    await expect(page.locator(".trace-withdraw")).toBeDisabled();
    api.failDelete = false;
    await passTimeToAskAgain(page);
    await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
    await composerReady(page);
    withdrawing.resolve();
    await withdrawals.finished(1);
    await page.clock.runFor(100);
    await expect(page.locator(".trace-error")).toHaveCount(0);
    await composerReady(page);
  } finally {
    withdrawing.resolve();
  }
});
