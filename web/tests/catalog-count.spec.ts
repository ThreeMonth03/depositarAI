import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { activeAlert } from "./access-fixture";
import { newSearch, openDownloads, submit, submitWithEnter } from "./ask";
import {
  fixture,
  reply as sendReply,
  response as textReply,
  results,
  sampleCards,
} from "./english-fixture";
import { sendTurn } from "./fixture-replies";
import { installTrace } from "./trace-fixture";

async function ask(page: Page, query = "河川水質") {
  await page.goto("/");
  await submit(page, query);
}

function countPage() {
  return {
    ...results({
      cards: sampleCards(1),
      relevant_count: null,
    }),
    followup_notice: { text: "有 1 筆資料集符合：格式 CSV。" },
  };
}

test("load more repeats a count with its saved scope", async ({ page }) => {
  const notice = { text: "有 12 筆資料集符合：格式 CSV。" };
  await fixture(page, async (route) => {
    const body = route.request().postDataJSON();
    const first = body.version === 0;
    if (!first) expect(body.edit).toEqual({ op: "repeat" });
    await sendReply(route, {
      ...results({
        cards: sampleCards(first ? 10 : 12),
        relevant_count: null,
        more_relevant: first,
      }),
      followup_notice: notice,
    });
  });
  await page.setViewportSize({ width: 320, height: 780 });
  await ask(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card")).toHaveCount(10);
  await expect(page.locator(".turn-announcement")).toHaveText(notice.text);
  const reply = page.locator(".assistant").last();
  const answer = reply.getByRole("heading", {
    name: "12 筆資料集",
    exact: true,
  });
  const rule = reply.getByText("格式 CSV。", { exact: true });
  await expect(answer).toBeVisible();
  await expect(rule).toBeVisible();
  await page.getByRole("button", { name: "看更多結果" }).click();
  await expect(page.locator(".result-card")).toHaveCount(12);
  await expect(answer).toBeVisible();
  await expect(rule).toBeVisible();
  await expect(reply.getByText(/12 筆/)).toHaveCount(1);
  await expect(await openDownloads(page)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
});

test("an earlier count says one number, also beside equal datasets", async ({
  page,
}) => {
  const equal = sampleCards(3).map((card) => ({
    ...card,
    presentation: { ...card.presentation, duplicate_key: "a".repeat(64) },
  }));
  await fixture(page, (route) =>
    route.request().postDataJSON().version === 0
      ? sendReply(route, {
          ...results({ cards: equal, relevant_count: null }),
          followup_notice: { text: "有 3 筆資料集符合：格式 CSV。" },
        })
      : sendReply(route, results({ relevant_count: 2 })),
  );
  await ask(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await submitWithEnter(page, "河川水質");
  const earlier = page.locator(".assistant").first();
  const summary = earlier.locator(".previous-results > summary");
  await expect(summary).toHaveAccessibleName("先前的結果");
  await summary.click();
  await expect(earlier.getByText(/\d 筆.*符合/)).toHaveText(
    "有 3 筆資料集符合：格式 CSV。",
  );
  await expect(earlier.locator(".result-total")).toHaveCount(0);
});

test("a partial count keeps its answer and warning when it becomes earlier", async ({
  page,
}) => {
  const text = "12 datasets match: title or description contains “water”.";
  await fixture(page, (route) => {
    const { version } = route.request().postDataJSON();
    if (version) return sendReply(route, results({ relevant_count: 2 }));
    return sendReply(route, {
      ...results({
        cards: sampleCards(10),
        relevant_count: null,
        more_relevant: true,
      }),
      followup_notice: { text },
      notices: [
        {
          code: "conditions_omitted",
          params: {
            labels: [{ kind: "literal", value: "spreadsheet_format" }],
          },
        },
      ],
    });
  });
  await page.setViewportSize({ width: 320, height: 780 });
  await page.goto("/?lang=en");
  await submitWithEnter(page, "How many water datasets have spreadsheets?");
  const earlier = page.locator(".assistant").first();
  await expect(earlier.locator(".result-total")).toHaveText("12 datasets");
  await expect(earlier.locator(".count-rule")).toHaveText(
    "Title or description contains “water”.",
  );
  await expect(page.locator(".turn-announcement")).toHaveText(
    text + " Not applied: spreadsheets.",
  );
  await expect(await openDownloads(page)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  await page.keyboard.press("Escape");
  await submitWithEnter(page, "Find rivers");
  const summary = earlier.locator(".previous-results > summary");
  await expect(summary).toHaveAccessibleName("Earlier results");
  await summary.click();
  await expect(earlier.locator(".result-card:visible")).toHaveCount(10);
  await expect(earlier.locator(".result-total")).toHaveCount(0);
  await expect(earlier.getByText(text, { exact: true })).toHaveCount(1);
  await expect(earlier.getByText(/not applied/i)).toHaveText(
    "Not applied: spreadsheets",
  );
});

test("a longer count links back to the earlier weak list by keyboard", async ({
  page,
}) => {
  await fixture(page, (route) => {
    const { version } = route.request().postDataJSON();
    if (!version)
      return sendReply(
        route,
        results({
          cards: sampleCards(1),
          relevant_count: 0,
          applied_conditions: null,
        }),
      );
    return sendReply(route, {
      ...results({
        cards: sampleCards(version === 1 ? 10 : 12),
        relevant_count: null,
        more_relevant: version === 1,
      }),
      followup_notice: { text: "12 datasets match: format CSV." },
    });
  });
  await page.goto("/?lang=en");
  await submitWithEnter(page, "Find rivers");
  await expect(page.locator(".result-total")).toHaveText(
    "No exact match. This one comes close:",
  );
  await submitWithEnter(page, "How many CSV datasets?");
  await page.getByRole("button", { name: "Show more results" }).click();
  const current = page.locator(".assistant").last();
  await expect(current.locator(".result-card")).toHaveCount(12);
  const earlier = page.locator(".assistant").first();
  await expect(
    earlier.locator(".previous-results > summary"),
  ).toHaveAccessibleName("Earlier results (1 comes close)");
  await current.locator(".turn-heading").focus();
  for (const name of ["View previous results", "View next results"]) {
    const button = page.getByRole("button", { name });
    // The way back appears a moment after the list opens.
    await expect(button).toBeAttached();
    await page.keyboard.press("Tab");
    await expect(button).toBeFocused();
    await expect(button).toHaveCSS("clip-path", "none");
    await page.keyboard.press("Enter");
  }
  await expect(current.locator(".turn-heading")).toBeFocused();
});

test("a reader hears why nothing was counted, and that nothing fits", async ({
  page,
}) => {
  await fixture(page, (route) =>
    sendReply(route, {
      ...results({ relevant_count: 0, applied_conditions: null }),
      followup_notice: { text: "I searched without counting." },
    }),
  );
  await page.goto("/?lang=en");
  await submitWithEnter(page, "How many datasets are easy to read?");
  await expect(page.locator(".turn-announcement")).toHaveText(
    "I searched without counting. No exact match. These 5 come close:",
  );
});

test("a count shows the number and cards in one question", async ({ page }) => {
  let questions = 0;
  await fixture(page, async (route) => {
    questions++;
    expect(route.request().postDataJSON().version).toBe(0);
    await sendReply(route, countPage());
  });
  await ask(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card")).toHaveCount(1);
  await expect(page.locator(".assistant .result-total")).toHaveText(
    "1 筆資料集",
  );
  await expect(page.locator(".assistant").getByText(/1 筆/)).toHaveCount(1);
  await expect(page.getByRole("button", { name: "看這些資料集" })).toHaveCount(
    0,
  );
  expect(questions).toBe(1);
});

test("a failed follow-up keeps the count and its list", async ({ page }) => {
  await fixture(page, async (route) => {
    if (route.request().postDataJSON().version === 0) {
      await sendReply(route, countPage());
      return;
    }
    await route.fulfill({
      status: 503,
      json: { error: { code: "upstream_unavailable" } },
    });
  });
  await ask(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card")).toHaveCount(1);
  await submitWithEnter(page, "有幾筆在宜蘭？");
  await expect(activeAlert(page)).toContainText("仍是先前的結果");
  await expect(page.locator(".result-total")).toHaveText("1 筆資料集");
  await expect(page.locator(".result-card")).toHaveCount(1);
  await page.screenshot({
    path: "test-results/ui-preview/count-after-refusal.png",
  });
});

for (const [locale, action, answer] of [
  ["en", "Show these datasets", "There are two datasets."],
  ["zh-TW", "看這些資料集", "有兩筆資料集。"],
] as const) {
  test(`only the latest text count opens its datasets (${locale})`, async ({
    page,
  }) => {
    await fixture(page, async (route) => {
      const body = route.request().postDataJSON();
      if (body.version < 2) {
        await sendReply(route, {
          ...textReply("ok", body.version ? answer : "1"),
          catalog_count: true,
          count_version: body.version + 1,
        });
        return;
      }
      expect(body.edit).toEqual({ op: "restore", version: 2 });
      await sendReply(
        route,
        results({ cards: sampleCards(2), relevant_count: null }),
      );
    });
    await page.goto(`/?lang=${locale}`);
    await submitWithEnter(page, "How many datasets?");
    const button = page.getByRole("button", { name: action, exact: true });
    await expect(button).toBeVisible();
    await submitWithEnter(page, "How many rivers?");
    await expect(page.locator(".turn-announcement")).toHaveText(answer);
    await expect(button).toHaveCount(1);
    await expect(page.locator(".assistant").last().locator(".pill")).toHaveText(
      action,
    );
    await button.click();
    await expect(page.locator(".message.user .message-text").last()).toHaveText(
      action,
    );
    await expect(page.locator(".result-card")).toHaveCount(2);
    await expect(button).toHaveCount(0);
  });
}

test("withdrawing a shared count keeps the visible list", async ({ page }) => {
  const shared = await installTrace(page, {
    name: "Example Operator",
    email: "privacy@example.test",
  });
  await page.route("**/api/turn", (route) =>
    sendTurn(route, {
      version: 1,
      trace: shared.trace,
      context_used: { reference_date: "2026-12-04", timezone: "UTC" },
      result: countPage(),
    }),
  );
  await page.goto("/");
  const panel = page.locator(".trace-choice > summary");
  await panel.click();
  await page.getByRole("checkbox", { name: "並同意提供" }).check();
  await submitWithEnter(page, "有幾筆 CSV 資料集？");
  await expect(page.locator(".result-card")).toHaveCount(1);
  await panel.click();
  await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  await expect(page.locator(".result-total")).toHaveText("1 筆資料集");
  await expect(page.locator(".result-card")).toHaveCount(1);
});

test("deleting the previous search keeps the new count list", async ({
  page,
}) => {
  const shared = await installTrace(page, {
    name: "Example Operator",
    email: "privacy@example.test",
  });
  const deletion = Promise.withResolvers<void>();
  shared.holdDelete = deletion.promise;
  await page.route("**/api/turn", (route) =>
    sendTurn(route, {
      version: 1,
      trace: shared.trace,
      context_used: { reference_date: "2026-12-04", timezone: "UTC" },
      result: countPage(),
    }),
  );
  await page.goto("/");
  await page.locator(".trace-choice > summary").click();
  await page.getByRole("checkbox", { name: "並同意提供" }).check();
  for (const query of ["有幾筆 CSV 資料集？", "有幾筆 PDF 資料集？"]) {
    await submitWithEnter(page, query);
    await expect(page.locator(".result-card")).toHaveCount(1);
    if (query.includes("CSV")) await newSearch(page).click();
  }
  expect(shared.sessionBodies.map(({ capture }) => capture)).toEqual([
    true,
    undefined,
  ]);
  deletion.resolve();
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  await expect(page.locator(".result-card")).toHaveCount(1);
});

test("a list that stands in for a count keeps its own number", async ({
  page,
}) => {
  await fixture(page, (route) =>
    sendReply(route, {
      ...countPage(),
      followup_notice: { text: "這次為你搜尋資料集，沒有統計筆數。" },
    }),
  );
  await ask(page, "有幾筆 CSV 資料集？");
  const reply = page.locator(".assistant");
  await expect(reply.locator(".result-total")).toHaveText("1 筆符合條件");
  await expect(reply.locator(".turn-notice")).toHaveText(
    "這次為你搜尋資料集，沒有統計筆數。",
  );
});
