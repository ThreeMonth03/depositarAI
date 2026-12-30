import { expect, test } from "@playwright/test";

import {
  canPress,
  queuedQuestion,
  saysInAccess,
  sendingState,
} from "../src/search/sending";
import { openPanel, searchEnded } from "./ask";
import {
  advance,
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

for (const [list, body] of Object.entries({
  "a list": results({ cards: sampleCards(4), relevant_count: 2 }),
  "an empty list": results({
    cards: [],
    relevant_count: null,
    filter_suggestions: [
      { group: "all", count: 2 },
      { group: "formats_include", count: 1 },
    ],
  }),
}))
  test(`each button that waits for a search says so, with ${list}`, async ({
    page,
  }) => {
    const gate = Promise.withResolvers<void>();
    let turns = 0;
    await fixture(page, async (route) => {
      if (++turns > 1) await gate.promise;
      await reply(route, body);
    });
    await page.goto("/?lang=en");
    await search(page);
    await searchEnded(page, 1);
    const box = advance(page);
    const locked = page.locator(
      "main button:is(:disabled, [aria-disabled=true]):visible",
    );
    const tools = page.locator(".condition-tools").last();
    if (body.search?.cards.length)
      await tools.getByRole("button", { name: "Edit filter: CSV" }).click();
    else {
      await tools.getByRole("button", { name: "Place", exact: true }).click();
      const county = tools.getByLabel("Choose a city or county");
      await county.selectOption({ label: "Taipei City" });
    }
    await box.fill("Rivers");
    await expect(locked).toHaveCount(0);

    await box.press("Enter");
    await expect(page.locator(".search-progress")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Apply and search" }),
    ).toBeDisabled();
    expect(await locked.count()).toBeGreaterThan(5);
    for (const button of await locked.all())
      await expect(button).toHaveAccessibleDescription("Searching…");
    // The page has said it already to somebody who goes on typing.
    await expect(box).toHaveAccessibleDescription("");

    gate.resolve();
    await searchEnded(page, 2);
    await box.fill("Lakes");
    await expect(locked).toHaveCount(0);
    for (const button of await page.locator("main button:visible").all())
      await expect(button).toHaveAccessibleDescription("");
  });

test("the button that sends a filter names the reason in each state", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  let turns = 0;
  await fixture(page, async (route) => {
    if (++turns > 1) await gate.promise;
    await reply(route, results({ cards: sampleCards(4), relevant_count: 2 }));
  });
  await page.goto("/?lang=en");
  await search(page);
  await searchEnded(page, 1);
  const tools = page.locator(".condition-tools").last();
  const apply = tools.getByRole("button", { name: "Apply and search" });
  // A list without values says so itself.
  await openPanel(page, "Publisher");
  await expect(apply).toBeDisabled();
  await expect(apply).toHaveAccessibleDescription("No matching options.");
  await tools.getByRole("button", { name: "Edit filter: CSV" }).click();
  await tools.getByRole("checkbox", { name: "PDF" }).check();
  await expect(apply).toBeEnabled();
  await expect(apply).toHaveAccessibleDescription("");
  await apply.press("Enter");
  await expect(page.locator(".search-progress")).toBeVisible();
  await expect(apply).toBeFocused();
  await expect(apply).toHaveAttribute("aria-disabled", "true");
  await expect(apply).toHaveAccessibleDescription("Searching…");
  gate.resolve();
  await searchEnded(page, 2);
});

const ready = {
  isTurn: false,
  isLoading: false,
  isLookingUp: false,
  isConfirming: false,
  access: { status: "ready", verification: null },
  reset: undefined,
  messages: [],
  trace: { isWithdrawing: false, isBlocked: false },
} as const;

test("a saved search that can’t load yet names the notice about it", () => {
  const reload = { token: "session", expiresAt: 0 };
  for (const [status, reason] of [
    ["maintenance", "access-text"],
    ["ready", "notice-text"],
    // Without the site, the page only shows the notice about the saved search.
    ["unavailable", "notice-text"],
  ] as const) {
    const access = { status, verification: null };
    expect(sendingState({ ...ready, access, reload })).toEqual({
      sending: "load",
      reason,
    });
  }
});

test("a check of the browser needs a click only if it doesn’t begin by itself", () => {
  for (const [phase, sending] of [
    ["automatic", "busy"],
    ["leaving", "busy"],
    ["required", "verify"],
  ] as const) {
    const verification = { phase, interrupted: false, condition: false };
    const access = { status: "verify", verification } as const;
    expect(sendingState({ ...ready, access })).toEqual({
      sending,
      reason: "access-text",
    });
  }
});

test("a list from before a reload stays until the visitor decides, too", () => {
  const savedSearch = { version: 1, state: results().state };
  const list = { id: "1", role: "assistant", text: "", savedSearch } as const;
  const ended = { ...ready, reset: {}, messages: [list] };
  expect(sendingState(ended).sending).toBe("choose");
});

test("a question goes out later only if the page has said so", () => {
  const question = "Lake levels";
  expect(queuedQuestion({ question, goesOut: true })).toBe(question);
  expect(queuedQuestion({ question, goesOut: false })).toBeUndefined();
});

test("the arrow does nothing while a question waits for the site", () => {
  const access = { status: "checking", verification: null } as const;
  const { sending } = sendingState({ ...ready, access });
  expect(sending).toBe("queued");
  expect(canPress(sending)).toBe(false);
});

test("the notice about a check says that a question wasn’t sent, also after “New search”", () => {
  // The new search forgets the question of the check, and the check stays.
  const access = { status: "verify", verification: null } as const;
  const { sending } = sendingState({ ...ready, access });
  expect(saysInAccess({ sending, access })).toBe(true);
});
