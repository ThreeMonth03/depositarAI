import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { activeAlert, anonymousAccess } from "./access-fixture";
import { composerReady, submitWithEnter } from "./ask";
import { results } from "./english-fixture";
import { sendTurn } from "./fixture-replies";
import { observeLateReply } from "./late-reply";
import { installTrace, noticeVersion, status } from "./trace-fixture";

function installAPI(page: Page) {
  const fixture = {
    operator: { name: "Example Operator", email: "privacy@example.test" },
  };
  return installTrace(page, fixture.operator);
}

async function submit(page: Page, text = "氣候資料") {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(text);
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

const completedReplies = (page: Page) =>
  page.locator(".assistant").filter({ hasText: "合成搜尋回覆" });

const choice = (page: Page) =>
  page.getByRole("checkbox", { name: "我已了解，並同意提供這次搜尋的紀錄" });

const traceDisclosure = (page: Page) => page.locator(".trace-choice > summary");

test("public opt-in continues the search when the recording allowance is used", async ({
  page,
}) => {
  const state = await installAPI(page);
  state.access = anonymousAccess;
  state.limitCapture = true;
  const access = page.waitForRequest("**/api/access");
  await page.goto("/");
  expect((await access).headers().accept).toBe(
    "application/json; depositar-access=3",
  );
  await traceDisclosure(page).click();
  await expect(choice(page)).not.toBeChecked();
  await choice(page).check();
  await submit(page, "尋找海岸潮位觀測資料");
  await expect(completedReplies(page)).toHaveCount(1);
  await expect(
    page.getByText("每 24 小時只能提供一次", { exact: false }),
  ).toBeVisible();
  expect(state.sessionBodies).toEqual([
    { capture: true, consent_version: noticeVersion },
  ]);
  expect(state.turns).toEqual([{ query: "尋找海岸潮位觀測資料", version: 0 }]);
  await expect(page.locator(".trace-id")).toHaveCount(0);
});

test("a server that doesn’t know the words of the page still searches", async ({
  page,
}) => {
  const state = await installAPI(page);
  await page.goto("/");
  await traceDisclosure(page).click();
  await choice(page).check();
  // The site goes back to its last release while this page is open.
  state.oldServer = true;
  await submit(page);
  await expect(completedReplies(page)).toHaveCount(1);
  await expect(page.getByText("目前無法提供搜尋紀錄。")).toBeVisible();
  await expect(page.locator(".trace-id")).toHaveCount(0);
  expect(state.sessionBodies).toEqual([
    { capture: true, consent_version: noticeVersion },
    {},
  ]);
  expect(state.turns).toHaveLength(1);
});

const openTrace = (page: Page) =>
  page.locator(".trace-choice:not([open]) > summary").click();

for (const [chosen, name] of [
  [false, "records without a choice"],
  [true, "doesn’t confirm the record"],
] as const)
  test(`a server that ${name} gets no question`, async ({ page }) => {
    const state = await installAPI(page);
    state.ignoreChoice = true;
    await page.goto("/");
    if (chosen) {
      await openTrace(page);
      await choice(page).check();
    }
    await submit(page);
    await expect(page.locator(".state-notice.error")).toBeVisible();
    expect(state.sessionBodies).toHaveLength(1);
    expect(state.turns).toEqual([]);
  });

test("public panel explains why capture is unavailable and searches without consent", async ({
  page,
}) => {
  const state = await installAPI(page);
  state.access = anonymousAccess;
  state.available = false;
  state.unavailableReason = "unavailable";
  await page.goto("/");
  await openTrace(page);
  await expect(page.locator(".trace-choice")).toContainText(
    "目前無法提供搜尋紀錄",
  );
  await expect(choice(page)).toHaveCount(0);
  await submit(page);
  await expect(completedReplies(page)).toHaveCount(1);
  expect(state.sessionBodies).toEqual([{}]);
});

test("a site where nobody can share a search has no panel for it", async ({
  page,
}) => {
  const state = await installAPI(page);
  state.access = anonymousAccess;
  state.available = false;
  state.unavailableReason = "unavailable";
  state.features = {
    ai_summary: true,
    catalog_file: true,
    public_entry: true,
    sharing: false,
  };
  await page.goto("/");
  await composerReady(page);
  await expect(page.locator(".trace-choice")).toHaveCount(0);
  await submit(page);
  await expect(completedReplies(page)).toHaveCount(1);
  await expect(page.locator(".trace-choice")).toHaveCount(0);
  expect(state.sessionBodies).toEqual([{}]);
});

for (const code of ["session_store_unavailable", "a_later_code"]) {
  test(`a session refused with ${code} retains the ordinary error and reports capture off`, async ({
    page,
  }) => {
    const state = await installAPI(page);
    state.access = anonymousAccess;
    state.storeDown = code;
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    await submit(page);
    await expect(activeAlert(page)).toContainText("這次無法提供紀錄");
    await expect(page.getByRole("button", { name: "＋ 新搜尋" })).toBeEnabled();
    await openTrace(page);
    await expect(choice(page)).not.toBeChecked();
    expect(state.turns).toEqual([]);
  });
}

test("notice precedes the default-off choice and an ordinary session cannot opt in later", async ({
  page,
}) => {
  const api = await installAPI(page);
  await page.setViewportSize({ width: 320, height: 780 });
  await page.goto("/");
  await expect(traceDisclosure(page)).toHaveAccessibleName("協助改進搜尋");
  await expect(choice(page)).toBeHidden();
  await traceDisclosure(page).focus();
  await page.keyboard.press("Enter");
  await expect(traceDisclosure(page)).toBeFocused();
  await expect(choice(page)).not.toBeChecked();
  const panel = page.locator(".trace-choice .header-panel");
  await expect(panel.locator("p").first()).toContainText("用來改進搜尋");
  await expect(panel).toContainText("3 天");
  await expect(panel).toContainText("請勿輸入密碼或其他機密資料");
  expect(api.sessionBodies).toEqual([]);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await expect(
    traceDisclosure(page).getByText("協助改進搜尋"),
  ).toBeInViewport();
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  await traceDisclosure(page).blur();
  await page.screenshot({
    path: "test-results/ui-preview/search-improvement-mobile-dark.png",
    fullPage: true,
  });
  await panel.getByRole("link", { name: "詳見資料與隱私" }).click();
  await expect(page.locator("h2#test-records")).toBeInViewport();
  await page.goBack();
  await submit(page);
  await expect(page.locator(".assistant")).toContainText("合成搜尋回覆");
  expect(api.sessionBodies).toEqual([{}]);
  await expect(traceDisclosure(page)).toHaveCount(0);
  await expect(page.getByRole("button", { name: /撤回並刪除/ })).toHaveCount(0);
  await page.getByRole("button", { name: "新搜尋" }).click();
  await openTrace(page);
  await expect(choice(page)).toBeEnabled();
  await expect(choice(page)).not.toBeChecked();
  expect(
    await page.evaluate(() => [localStorage.length, sessionStorage.length]),
  ).toEqual([0, 0]);
});

test("a search that removes the sharing panel leaves focus on Help", async ({
  page,
}) => {
  await installAPI(page);
  const pending = Promise.withResolvers<void>();
  await page.route("**/api/session", async (route) => {
    await pending.promise;
    await route.fallback();
  });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  await input.fill("氣候資料");
  await submitWithEnter(page);
  try {
    const trigger = traceDisclosure(page);
    await trigger.press("Enter");
    await expect(trigger).toBeFocused();
    await expect(choice(page)).toBeDisabled();
  } finally {
    pending.resolve();
  }
  await expect(traceDisclosure(page)).toHaveCount(0);
  await expect(completedReplies(page)).toHaveCount(1);
  await expect(page.locator(".help-link")).toBeFocused();
});

test("Tab out of the sharing panel uncovers the next control", async ({
  page,
}) => {
  await installAPI(page);
  await page.setViewportSize({ width: 320, height: 256 });
  await page.goto("/");
  const trigger = traceDisclosure(page);
  const panel = page.locator(".header-panel");
  await trigger.press("Enter");
  await panel.getByRole("link").focus();
  await page.keyboard.press("Tab");
  await expect(page.locator(".help-link")).toBeFocused();
  await expect(panel).toBeHidden();

  await trigger.press("Enter");
  await page.keyboard.press("Shift+Tab");
  await expect(page.locator(".wordmark")).toBeFocused();
  await expect(panel).toBeHidden();
});

test("the panel leads to the address of the operator", async ({ page }) => {
  await installAPI(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await page.goto("/");
  await openTrace(page);
  await traceDisclosure(page).blur();
  await page.screenshot({
    path: "test-results/ui-preview/search-improvement-desktop-light.png",
    fullPage: true,
  });
  await page.getByRole("link", { name: "詳見資料與隱私" }).click();
  await expect(
    page.locator('[data-promise="delete-by-mail"]').getByRole("link"),
  ).toHaveText("privacy@example.test");
});

for (const [server, versions] of [
  ["has no list of versions", undefined],
  ["lists only another one", ["search-trace-v3"]],
] as const)
  test(`a page doesn’t offer to share if the server ${server}`, async ({
    page,
  }) => {
    const api = await installAPI(page);
    api.versions = versions && [...versions];
    await page.goto("/");
    await expect(
      page.getByRole("textbox", { name: "搜尋或追問" }),
    ).toBeEnabled();
    await expect(traceDisclosure(page)).toHaveCount(0);
    await submit(page, "氣候 2024 CSV");
    await expect(completedReplies(page)).toHaveCount(1);
    expect(api.sessionBodies).toEqual([{}]);
  });

test("consent uses the agreed version and withdrawal distinguishes pending from deleted", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.deletion = "pending";
  await page.setViewportSize({ width: 320, height: 780 });
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page, "氣候 2024 CSV");
  await expect(traceDisclosure(page)).toHaveAccessibleName("已同意提供紀錄");
  const brand = page.getByRole("link", { name: "depositar AI 首頁" });
  await expect(brand).toHaveAccessibleName("depositar AI 首頁");
  await expect(brand.locator("img")).toBeInViewport({ ratio: 1 });
  await expect(traceDisclosure(page)).toBeInViewport({ ratio: 1 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await expect(page.locator(".trace-state")).toBeHidden();
  await openTrace(page);
  await expect(page.locator(".trace-state")).toBeVisible();
  await expect(page.locator(".trace-state")).toContainText("正在等待保存");
  await expect(page.locator(".trace-state")).not.toContainText(
    "先前提問的紀錄已保存",
  );
  await traceDisclosure(page).click();
  await submit(page, "改成 2023");
  await openTrace(page);
  await expect(completedReplies(page)).toHaveCount(2);
  expect(api.sessionBodies).toEqual([
    { capture: true, consent_version: noticeVersion },
  ]);
  await page.getByRole("button", { name: "撤回並刪除紀錄" }).press("Enter");
  await expect(page.locator(".trace-state")).toContainText("還在等候刪除");
  await expect(
    page.getByRole("button", { name: "查看刪除進度" }),
  ).toBeFocused();
  await expect(page.locator(".trace-state")).not.toContainText("已刪除");
  await expect(choice(page)).not.toBeChecked();
  expect(api.patches).toEqual([
    {
      body: { capture: false },
      authorization: "Bearer synthetic-session-1",
    },
  ]);
  api.deletion = "complete";
  await page.getByRole("button", { name: "查看刪除進度" }).press("Enter");
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  await expect(page.locator(".trace-state")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.locator(".trace-details-link")).toBeFocused();
  await traceDisclosure(page).click();
  await submit(page, "只要 CSV");
  await expect(completedReplies(page)).toHaveCount(3);
  await openTrace(page);
  await expect(choice(page)).toBeDisabled();
  expect(api.sessionBodies).toHaveLength(1);
  expect(api.turns.map((turn) => turn.version)).toEqual([0, 1, 2]);
});

for (const [deletion, text] of [
  ["pending", "還在等候刪除"],
  ["complete", "紀錄已刪除"],
] as const)
  test(`withdrawal remains available in flight and a late turn cannot restore capture (${deletion})`, async ({
    page,
  }) => {
    const api = await installAPI(page);
    const gate = Promise.withResolvers<void>();
    api.holdTurn = gate.promise;
    api.deletion = deletion;
    try {
      await page.goto("/");
      await openTrace(page);
      await choice(page).check();
      await submit(page);
      await openTrace(page);
      await expect(
        page.getByRole("button", { name: "撤回並刪除紀錄" }),
      ).toBeEnabled();
      await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
      await expect(page.locator(".trace-state")).toContainText(text);
      gate.resolve();
      await expect(page.locator(".assistant")).toContainText("合成搜尋回覆");
      await expect(page.locator(".trace-state")).toContainText(text);
      await expect(choice(page)).not.toBeChecked();
      await expect(
        page.getByRole("button", { name: "撤回並刪除紀錄" }),
      ).toHaveCount(0);
    } finally {
      gate.resolve();
    }
  });

test("withdrawing during a turn keeps its result but drops restore actions", async ({
  page,
}) => {
  const api = await installAPI(page);
  const gate = Promise.withResolvers<void>();

  await page.route("**/api/turn", async (route) => {
    const version = route.request().postDataJSON().version + 1;
    const trace = api.trace;
    if (version === 2) await gate.promise;
    return sendTurn(route, {
      version,
      trace,
      search_versions: version === 1 ? [1] : [1, 2],
      context_used: { reference_date: "2026-12-04", timezone: "UTC" },
      result: results({ relevant_count: null }),
    });
  });
  try {
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    await submit(page);
    await expect(page.locator(".results")).toHaveCount(1);
    const second = page.waitForRequest("**/api/turn");
    await submit(page, "只要 CSV");
    await second;
    const handle = () =>
      page.evaluate(() => sessionStorage.getItem("depositar.search"));
    expect(await handle()).toContain(":1:10:");
    await openTrace(page);
    await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
    await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
    expect(await handle()).toBeNull();
    gate.resolve();
    await expect(page.locator(".message.assistant")).toHaveCount(2);
    await expect(page.locator(".previous-results")).toHaveCount(1);
    await expect(
      page.getByRole("button", { name: /重新搜尋（算 1 次提問）/ }),
    ).toHaveCount(0);
    await composerReady(page);
  } finally {
    gate.resolve();
  }
});

test("a late withdrawal cannot unlock a newer withdrawal", async ({ page }) => {
  const api = await installAPI(page);
  const processed = await observeLateReply(page, "PATCH", "/api/session");
  const pending: (() => void)[] = [];
  await page.route("**/api/session", async (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    const gate = Promise.withResolvers<void>();
    pending.push(gate.resolve);
    await gate.promise;
    return route.fulfill({
      json: {
        trace: {
          ...status(true),
          enabled: false,
          capture_status: "revoked",
          deletion_status: "complete",
        },
      },
    });
  });
  const withdraw = async () => {
    await openTrace(page);
    await choice(page).check();
    await submit(page);
    await expect(completedReplies(page)).toHaveCount(1);
    await openTrace(page);
    await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
  };
  try {
    await page.goto("/");
    await withdraw();
    await expect.poll(() => pending.length).toBe(1);
    await page.evaluate(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    await composerReady(page);
    await withdraw();
    await expect.poll(() => pending.length).toBe(2);
    pending[0]();
    await processed();
    await expect(page.locator(".trace-withdraw")).toBeDisabled();
    await expect(page.getByRole("textbox")).toBeDisabled();
    pending[1]();
    await expect(page.getByRole("textbox")).toBeEnabled();
    expect(api.turns).toHaveLength(2);
  } finally {
    pending.forEach((release) => {
      release();
    });
  }
});

test("failed withdrawal pauses new turns until a successful retry", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.failWithdraw = true;
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page);
  await openTrace(page);
  await expect(completedReplies(page)).toHaveCount(1);
  await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
  await expect(page.locator(".trace-error")).toContainText(
    "無法確認是否已撤回",
  );
  await expect(
    page.getByRole("textbox", { name: "搜尋或追問" }),
  ).toBeDisabled();
  await expect(page.locator(".trace-state")).not.toContainText("已刪除");
  api.failWithdraw = false;
  await page.getByRole("button", { name: "重試撤回" }).click();
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
  expect(api.turns).toHaveLength(1);
});

test("New search deletes a late shared session without a turn", async ({
  page,
}) => {
  const api = await installAPI(page);
  const gate = Promise.withResolvers<void>();
  await page.route("**/api/session", async (route) => {
    if (route.request().method() === "POST") await gate.promise;
    return route.fallback();
  });
  try {
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    const opening = page.waitForRequest("**/api/session");
    await submit(page);
    await opening;
    await page.getByRole("button", { name: "新搜尋" }).click();
    await expect(page.locator(".message")).toHaveCount(0);
    await composerReady(page);
    gate.resolve();
    await expect.poll(() => api.deletes).toBe(1);
    expect(api.turns).toEqual([]);
    await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  } finally {
    gate.resolve();
  }
});

test("failed reset keeps withdrawal access without claiming deletion", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.failDelete = true;
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page);
  await openTrace(page);
  await expect(completedReplies(page)).toHaveCount(1);
  await page.getByRole("button", { name: "新搜尋" }).click();
  await openTrace(page);
  await expect(page.locator(".trace-error")).toContainText(
    "無法確認是否已停止記錄或刪除紀錄",
  );
  await expect(page.locator(".message")).toHaveCount(0);
  await expect(page.locator(".trace-id")).toContainText("a".repeat(32));
  await expect(page.locator(".trace-state")).not.toContainText("已刪除");
  await submit(page, "新的搜尋");
  await expect(completedReplies(page)).toHaveCount(1);
  await page.getByRole("button", { name: "新搜尋" }).click();
  await openTrace(page);
  await expect(page.locator(".trace-id")).toContainText("a".repeat(32));
  api.deletion = "pending";
  await page.getByRole("button", { name: "重試撤回" }).click();
  await expect(page.locator(".trace-error")).toHaveCount(0);
  expect(api.patches[0].authorization).toBe("Bearer synthetic-session-1");
  await expect(choice(page)).not.toBeChecked();
  await expect(choice(page)).toBeEnabled();
  await expect(page.locator(".trace-state")).toContainText("還在等候刪除");
  await expect(page.locator(".trace-state")).toContainText("請聯絡維護者");
  await expect(page.getByRole("button", { name: "查看刪除進度" })).toHaveCount(
    0,
  );
  expect(api.deletes).toBe(2);
});

for (const deleted of [false, true])
  test(`a new search goes on after a restart lost the session, and the record is ${deleted ? "" : "not "}called deleted`, async ({
    page,
  }) => {
    const api = await installAPI(page);
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    await submit(page);
    await openTrace(page);
    await expect(completedReplies(page)).toHaveCount(1);
    api.sessionLost = !deleted;
    await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
    await expect(
      page.locator(deleted ? ".trace-state" : ".trace-error"),
    ).toContainText(deleted ? "紀錄已刪除" : "無法確認是否已撤回");
    api.sessionLost = true;
    await page.getByRole("button", { name: "新搜尋" }).click();
    await expect(page.locator(".message")).toHaveCount(0);
    await openTrace(page);
    await expect(page.locator(".trace-state")).toContainText(
      deleted ? "紀錄已刪除" : "目前無法確認是否已刪除，請聯絡維護者",
    );
    await expect(page.locator(".trace-id")).toContainText("a".repeat(32));
    await traceDisclosure(page).click();
    await submit(page, "新的搜尋");
    await expect(completedReplies(page)).toHaveCount(1);
    expect(api.sessionBodies[1]).toEqual({});
  });

test("a withdrawal during a new search asks for no second deletion", async ({
  page,
}) => {
  const api = await installAPI(page);
  const gate = Promise.withResolvers<void>();
  api.holdDelete = gate.promise;
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page);
  await expect(completedReplies(page)).toHaveCount(1);
  await page.getByRole("button", { name: "新搜尋" }).click();
  await expect.poll(() => api.deletes).toBe(1);
  await expect(page.locator(".message")).toHaveCount(0);
  await openTrace(page);
  await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
  gate.resolve();
  await expect(page.locator(".message")).toHaveCount(0);
  expect(api.patches).toEqual([]);
});

test("a late reset response cannot restore traces after account restoration", async ({
  page,
}) => {
  const api = await installAPI(page);
  const gate = Promise.withResolvers<void>();
  api.holdDelete = gate.promise;
  try {
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    await submit(page);
    await openTrace(page);
    await expect(completedReplies(page)).toHaveCount(1);
    await page.getByRole("button", { name: "新搜尋" }).click();
    await expect.poll(() => api.deletes).toBe(1);
    await page.evaluate(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    await openTrace(page);
    await expect(choice(page)).not.toBeChecked();
    gate.resolve();
    await composerReady(page);
    await expect(page.getByRole("button", { name: "新搜尋" })).toHaveCount(0);
    await expect(page.locator(".trace-state")).toHaveCount(0);
    await expect(page.locator(".message")).toHaveCount(0);
  } finally {
    gate.resolve();
  }
});

test("a new search after deletion starts with capture off", async ({
  page,
}) => {
  const api = await installAPI(page);
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page);
  await openTrace(page);
  await expect(completedReplies(page)).toHaveCount(1);
  await page.getByRole("button", { name: "新搜尋" }).click();
  await openTrace(page);
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  await expect(choice(page)).not.toBeChecked();
  await traceDisclosure(page).click();
  await submit(page, "新的搜尋");
  await expect(completedReplies(page)).toHaveCount(1);
  expect(api.sessionBodies).toEqual([
    { capture: true, consent_version: noticeVersion },
    {},
  ]);
});

test("upstream errors preserve capture degradation and require manual retry", async ({
  page,
}) => {
  const api = await installAPI(page);
  const attempts: string[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/api/turn"))
      attempts.push(request.headers()["x-search-turn"]);
  });
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page);
  await openTrace(page);
  await expect(completedReplies(page)).toHaveCount(1);
  api.trace.capture_status = "queue_full";
  api.failTurn = true;
  await traceDisclosure(page).click();
  await submit(page, "改 2023");
  // The reply before had no results, so the page can't point to any.
  await expect(activeAlert(page)).toContainText("條件未修改");
  await openTrace(page);
  await expect(page.locator(".trace-state")).toContainText("有些紀錄沒能保存");
  expect(api.turns).toEqual([
    { query: "氣候資料", version: 0 },
    { query: "改 2023", version: 1 },
  ]);
  api.failTurn = false;
  await traceDisclosure(page).click();
  await page.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(completedReplies(page)).toHaveCount(2);
  expect(api.turns).toHaveLength(3);
  expect(api.turns[2]).toEqual(api.turns[1]);
  expect(attempts[1]).toMatch(/^v2:1:[a-f0-9]{32}$/);
  expect(attempts[2]).toMatch(/^v2:1:[a-f0-9]{32}$/);
  expect(attempts[2]).not.toBe(attempts[1]);
});

for (const reason of ["expiry", "account restoration"] as const)
  test(`${reason} clears the consent choice`, async ({ page }) => {
    const api = await installAPI(page);
    if (reason === "expiry") {
      api.expires = 5;
      await page.clock.install({ time: new Date("2026-11-12T12:00:00Z") });
    }
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    await submit(page);
    await openTrace(page);
    await expect(completedReplies(page)).toHaveCount(1);
    if (reason === "expiry") await page.clock.runFor(5000);
    else
      await page.evaluate(() => {
        window.dispatchEvent(
          new PageTransitionEvent("pageshow", { persisted: true }),
        );
      });
    await expect(page.locator(".message")).toHaveCount(0);
    await openTrace(page);
    await expect(choice(page)).not.toBeChecked();
  });

test("an unavailable trace policy offers no consent control and keeps ordinary search", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.available = false;
  await page.goto("/");
  await expect(choice(page)).toHaveCount(0);
  await expect(page.getByText("這次搜尋沒有提供紀錄。")).toHaveCount(0);
  await expect(traceDisclosure(page)).toHaveCount(0);
  await submit(page);
  await expect(completedReplies(page)).toHaveCount(1);
  expect(api.sessionBodies).toEqual([{}]);
});

test("authenticated status polling recognizes captured and stops after success", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.getStatuses = ["captured"];
  await page.clock.install();
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page);
  await openTrace(page);
  await expect(page.locator(".trace-state")).toContainText(
    "先前提問的紀錄已保存",
  );
  await expect(page.locator(".trace-state")).not.toContainText("沒能保存");
  for (let second = 0; second < 5; second++) await page.clock.runFor(1000);
  expect(api.gets).toEqual(["Bearer synthetic-session-1"]);
});

for (const outcome of ["queued", "unavailable", "unknown"] as const)
  test(`status polling is bounded and ${outcome} cannot change search state`, async ({
    page,
  }) => {
    const api = await installAPI(page);
    if (outcome === "unavailable") api.failGet = true;
    if (outcome === "unknown") api.getStatuses = ["unexpected-status"];
    await page.clock.install();
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    await submit(page);
    await openTrace(page);
    await expect(completedReplies(page)).toHaveCount(1);
    await expect.poll(() => api.gets.length).toBe(outcome === "queued" ? 3 : 1);
    await page.clock.runFor(10000);
    expect(api.gets).toHaveLength(outcome === "queued" ? 3 : 1);
    await expect(completedReplies(page)).toHaveCount(1);
    await composerReady(page);
    await expect(page.locator(".trace-state")).toContainText("正在等待保存");
    await expect(page.locator(".error")).toHaveCount(0);
  });

test("a late status poll cannot replace the next turn's degraded capture status", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.getStatuses = ["captured"];
  const gate = Promise.withResolvers<void>();
  api.holdGet = gate.promise;
  try {
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    await submit(page);
    await openTrace(page);
    await expect.poll(() => api.gets.length).toBe(1);
    api.trace.capture_status = "queue_full";
    await traceDisclosure(page).click();
    await submit(page, "改成 2023");
    await expect(completedReplies(page)).toHaveCount(2);
    await openTrace(page);
    await expect(page.locator(".trace-state")).toContainText("沒能保存");
    gate.resolve();
    await expect(page.locator(".trace-state")).toContainText("沒能保存");
    await expect(page.locator(".trace-state")).not.toContainText(
      "先前提問的紀錄已保存",
    );
  } finally {
    gate.resolve();
  }
});

for (const action of ["withdraw", "reset", "restore"] as const)
  test(`a late status poll cannot restore capture after ${action}`, async ({
    page,
  }) => {
    const api = await installAPI(page);
    api.getStatuses = ["captured"];
    const gate = Promise.withResolvers<void>();
    api.holdGet = gate.promise;
    try {
      await page.goto("/");
      await openTrace(page);
      await choice(page).check();
      await submit(page);
      await openTrace(page);
      await expect.poll(() => api.gets.length).toBe(1);
      if (action === "withdraw")
        await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
      else if (action === "reset")
        await page.getByRole("button", { name: "新搜尋" }).click();
      else
        await page.evaluate(() =>
          window.dispatchEvent(
            new PageTransitionEvent("pageshow", { persisted: true }),
          ),
        );
      if (action !== "withdraw") await openTrace(page);
      await expect(choice(page)).not.toBeChecked();
      gate.resolve();
      if (action === "restore")
        await expect(page.locator(".trace-state")).toHaveCount(0);
      else
        await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
    } finally {
      gate.resolve();
    }
  });

for (const locale of ["zh-TW", "en"])
  test(`the header fits at 200% text size in ${locale}`, async ({ page }) => {
    const api = await installAPI(page);
    const title = (locale === "en" ? "W" : "研").repeat(40);
    api.access = {
      ...api.access,
      site: {
        address: "https://example.test",
        name: { zh: "資料", en: "Data" },
        title,
      },
    };
    await page.setViewportSize({ width: 320, height: 900 });
    await page.goto(`/?lang=${locale}`);
    await page.locator("html").evaluate((html) => {
      html.style.fontSize = "200%";
    });
    const header = page.getByRole("banner");
    const controls = header.locator(":is(a, button, summary):visible");
    const check = async () => {
      await header.scrollIntoViewIfNeeded();
      for (const control of await controls.all()) {
        await expect(control).toBeInViewport({ ratio: 1 });
        expect(
          await control.evaluate(
            (item) => item.scrollWidth <= item.clientWidth,
          ),
        ).toBe(true);
      }
      expect(
        await header.evaluate((item) => item.scrollWidth),
      ).toBeLessThanOrEqual(await header.evaluate((item) => item.clientWidth));
    };
    await expect(header.locator(".wordmark")).toHaveText(title);
    await expect(traceDisclosure(page)).toBeVisible();
    await check();
    await page.locator("textarea[name=input]").fill("氣候資料");
    await submitWithEnter(page);
    await expect(header.locator(".reset")).toBeVisible();
    await check();
  });

for (const locale of ["zh-TW", "en"])
  for (const width of [320, 390, 430, 460])
    test(`header controls fit a ${width} px screen in ${locale}`, async ({
      page,
    }) => {
      await installAPI(page);
      await page.setViewportSize({ width, height: 700 });
      await page.goto(`/?lang=${locale}`);
      const header = page.getByRole("banner");
      const help = header.getByRole("link", {
        name: locale === "en" ? "Help" : "使用說明",
        exact: true,
      });
      const sharing = header.locator(".trace-choice > summary");
      const checkControls = async () => {
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBe(width);
        const controls = [
          ...(await header.locator(".header-actions > :is(a, button)").all()),
          sharing,
        ];
        const boxes = [];
        for (const control of controls) {
          await expect(control).toBeInViewport({ ratio: 1 });
          expect(
            await control.evaluate(
              (element) => element.scrollWidth <= element.clientWidth,
            ),
          ).toBe(true);
          boxes.push((await control.boundingBox())!);
        }
        for (const box of boxes) expect(box.height).toBeLessThanOrEqual(46);
        for (const [index, a] of boxes.entries())
          for (const b of boxes.slice(index + 1))
            expect(
              a.x + a.width <= b.x ||
                b.x + b.width <= a.x ||
                a.y + a.height <= b.y ||
                b.y + b.height <= a.y,
            ).toBe(true);
      };

      await expect(help).toBeVisible();
      await checkControls();
      await sharing.click();
      await page.getByRole("checkbox").check();
      await page.keyboard.press("Escape");
      await page.locator("textarea[name=input]").fill("氣候資料");
      await page.locator("textarea[name=input]").press("Enter");
      await expect(header.locator(".reset")).toBeVisible();
      await expect(sharing).toBeVisible();
      await checkControls();
      await sharing.click();
      const panel = header.locator(".header-panel");
      await expect(panel).toBeInViewport({ ratio: 1 });
      await page.screenshot({
        path: `test-results/ui-preview/header-sharing-${width}-${locale}.png`,
      });
    });

test("reading about the data doesn’t end a shared search", async ({ page }) => {
  await installAPI(page);
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page);
  await expect(completedReplies(page)).toHaveCount(1);
  await openTrace(page);
  const footer = (name: string) =>
    page.getByRole("contentinfo").getByRole("link", { name });
  const opensBeside = async (link: Locator, address: string) => {
    const opened = page.waitForEvent("popup");
    await link.click();
    const other = await opened;
    await expect(other).toHaveURL(address);
    await other.close();
  };
  await opensBeside(
    page.locator(".trace-details-link"),
    "/privacy#test-records",
  );
  await opensBeside(footer("資料與隱私"), "/privacy");
  // Help covers the search, and its own footer may not end the search either.
  await footer("使用說明").click();
  await expect(page).toHaveURL("/help");
  await opensBeside(footer("資料與隱私"), "/privacy");
  await opensBeside(footer("使用說明"), "/help");
  await page.goBack();
  await expect(page.locator(".trace-id")).toHaveCount(1);
  await expect(completedReplies(page)).toHaveCount(1);
});
