import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { fixture, results, sampleCards, search } from "./english-fixture";
import { observeLateReply } from "./late-reply";

const action = (page: Page, version: number) =>
  page.getByRole("button", {
    name: `Go back to this search (number ${version})`,
  });

async function earlier(page: Page, beforeResume?: () => Promise<void>) {
  const first = results();
  const fresh = results({ cards: sampleCards(5).slice(1) });
  const second = results({ applied_conditions: null });
  second.state.topic = "Birds";
  const searches = [first, second].map(({ state }, index) => ({
    version: index + 1,
    state,
  }));
  await fixture(page, (route) => {
    const { version, edit } = route.request().postDataJSON();
    const question = version === 2 && !edit;
    const result = question
      ? {
          ...second,
          message: { text: "River water quality" },
          search: null,
          earlier_search_version: 1,
        }
      : version === 0
        ? first
        : edit?.version === 1
          ? fresh
          : second;
    return route.fulfill({
      json: {
        version: version + 1,
        search_versions: question
          ? [1, 2]
          : version
            ? [1, 2, 3, 4, 5, 6].slice(Math.max(0, version - 4), version + 1)
            : undefined,
        context_used: { reference_date: "2026-12-25", timezone: "UTC" },
        result,
      },
    });
  });
  await page.route("**/api/session", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await beforeResume?.();
    expect(route.request().headers().authorization).toBe(
      "Bearer english-fixture",
    );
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
        resume: { version: 2, expires_in: 1700, max_turns: 20, searches },
      },
    });
  });
  await page.goto("/?lang=en");
  await search(page);
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(page.locator(".result-card").first()).toContainText(
    "河川水質監測紀錄",
  );
  await search(page, "Birds");
  await expect(page.locator(".previous-results")).toHaveCount(1);
}

test("the earlier list runs once by keyboard and moves focus to the new results", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  await page.emulateMedia({ colorScheme: "dark" });
  await earlier(page);
  await expect(action(page, 1)).toHaveAccessibleName(/River water quality/);
  await expect(action(page, 2)).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /Go back to this search/ }),
  ).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  const pending = page.waitForRequest("**/api/turn");
  await action(page, 1).press("Enter");
  const body = (await pending).postDataJSON();
  expect(body).toMatchObject({
    version: 2,
    edit: { op: "restore", version: 1 },
  });
  expect(Object.keys(body).sort()).toEqual([
    "edit",
    "timezone",
    "top_k",
    "version",
  ]);
  await expect(page.locator(".turn-heading").last()).toBeFocused();
  await expect(page.locator(".turn-announcement")).not.toBeEmpty();
  await expect(page.locator(".results").last()).toContainText(
    "River water quality",
  );
  await expect(page.locator(".results").last()).not.toContainText(
    "河川水質監測紀錄",
  );
  await expect(action(page, 3)).toHaveCount(0);
  await action(page, 2).click();
  await expect(action(page, 4)).toHaveCount(0);
  await expect(page.locator(".results").last()).toContainText("Birds");
  await action(page, 1).click();
  await expect(page.locator(".results").last()).toContainText(
    "River water quality",
  );
  await action(page, 2).click();
  await expect(page.locator(".results").last()).toContainText("Birds");
  await expect(action(page, 1)).toHaveCount(0);
  await expect(action(page, 6)).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /Go back to this search/ }),
  ).toHaveCount(4);
});

test("focus follows a restore until the visitor moves away", async ({
  page,
}) => {
  await earlier(page);
  const pending = Promise.withResolvers<void>();
  await page.route("**/api/turn", async (route) => {
    await pending.promise;
    await route.fallback();
  });
  const stop = page.getByRole("button", { name: "Stop waiting" });
  const help = page.locator(".help-link");
  try {
    await action(page, 1).press("Enter");
    await expect(stop).toBeFocused();
    await expect(action(page, 1)).toBeDisabled();
    await help.focus();
  } finally {
    pending.resolve();
  }
  await expect(page.locator(".turn-heading")).toHaveCount(3);
  await expect(stop).toHaveCount(0);
  await expect(help).toBeFocused();
});

test("a removed restore button leaves focus on its own heading", async ({
  page,
}) => {
  await earlier(page);
  const pending = Promise.withResolvers<void>();
  await page.route("**/api/turn", async (route) => {
    await pending.promise;
    await route.fulfill({
      json: {
        version: 3,
        search_versions: [2, 3],
        context_used: { reference_date: "2026-12-25", timezone: "UTC" },
        result: results(),
      },
    });
  });
  try {
    await search(page, "More stations");
    await expect(action(page, 1)).toBeDisabled();
    await action(page, 1).focus();
    await expect(action(page, 1)).toBeFocused();
  } finally {
    pending.resolve();
  }
  await expect(action(page, 1)).toHaveCount(0);
  await expect(page.locator(".turn-heading").first()).toBeFocused();
});

test("a question about an earlier list offers its own restore button", async ({
  page,
}) => {
  await earlier(page);
  await search(page, "What was the second river dataset about?");
  const answer = page.locator(".message.assistant").last();
  await expect(answer).toContainText(
    "If you mean the current list, add “on this page” to your question.",
  );
  await expect(answer).toContainText("River water quality");
  await expect(answer.locator(".result-card")).toHaveCount(0);
  const restore = answer.getByRole("button", {
    name: /Go back to this search \(number 1\).*River water quality/,
  });
  await expect(restore).toBeVisible();
  const request = page.waitForRequest("**/api/turn");
  await restore.click();
  expect((await request).postDataJSON()).toMatchObject({
    version: 3,
    edit: { op: "restore", version: 1 },
  });
  await expect(page.locator(".results").last()).toContainText(
    "River water quality",
  );
  await expect(restore).toHaveCount(0);
});

test("a dropped list keeps its notice without the restore button", async ({
  page,
}) => {
  await earlier(page);
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      json: {
        version: 3,
        search_versions: [2],
        context_used: { reference_date: "2026-12-25", timezone: "UTC" },
        result: {
          ...results(),
          message: { text: "River water quality" },
          search: null,
          earlier_search_version: 1,
        },
      },
    }),
  );
  await search(page, "What was the second river dataset about?");
  const answer = page.locator(".message.assistant").last();
  await expect(answer).toContainText("River water quality");
  await expect(action(page, 1)).toHaveCount(0);
});

test("reload uses the server’s searches and a reset clears them", async ({
  page,
}) => {
  await earlier(page);
  await page.reload();
  await expect(page.locator(".state-notice")).toHaveText(
    "The page was reloaded. You can go on asking, or go back to an earlier search.",
  );
  await expect(page.locator(".previous-results").last()).toContainText("Birds");
  await expect(page.locator(".result-card")).toHaveCount(0);
  await expect(action(page, 1)).toBeVisible();
  // The results of the last search are gone from the page too.
  await expect(action(page, 2)).toBeVisible();
  await action(page, 1).click();
  await expect(page.locator(".results").last()).toContainText(
    "River water quality",
  );
  await expect(action(page, 2)).toBeVisible();
  await page.getByRole("button", { name: "New search" }).click();
  await expect(page.locator(".message")).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("textbox")).toBeEnabled();
  await expect(page.locator(".message")).toHaveCount(0);
});

test("a dropped search loses its button without offering a retry", async ({
  page,
}) => {
  await earlier(page);
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      status: 422,
      json: { error: { code: "earlier_search_unavailable" } },
    }),
  );
  await action(page, 1).press("Enter");
  await expect(page.getByRole("alert")).toContainText("no longer kept");
  await expect(action(page, 1)).toHaveCount(0);
  await expect(page.getByRole("button", { name: /retry/i })).toHaveCount(0);
  await expect(page.getByRole("textbox")).toBeEnabled();
  await expect(page.getByRole("textbox")).toBeFocused();
});

for (const reason of ["stop", "restore"] as const)
  test(`a late reload cannot bring back searches after ${reason}`, async ({
    page,
  }) => {
    let release = () => {};
    const hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    await earlier(page, () => hold);
    const processed = await observeLateReply(page, "GET", "/api/session");
    try {
      await page.reload();
      const stop = page.getByRole("button", { name: "Stop waiting" });
      await expect(stop).toBeVisible();
      if (reason === "stop") {
        await stop.press("Enter");
        await expect(page.getByRole("textbox")).toBeFocused();
      } else {
        await page.evaluate(() => {
          window.dispatchEvent(
            new PageTransitionEvent("pageshow", { persisted: true }),
          );
        });
      }
      await expect(page.getByRole("textbox")).toBeEnabled();
      release();
      await processed();
      await search(page, "Fresh search");
      await expect(page.locator(".result-card").first()).toBeVisible();
      await expect(page.locator(".previous-results")).toHaveCount(0);
      await expect(page.locator(".message")).toHaveCount(2);
    } finally {
      release();
    }
  });
