import { expect, test } from "@playwright/test";

import { sendingState } from "../src/search/sending";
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

test("a saved search that waits for the end of maintenance names the notice about it", () => {
  const state = (status: "maintenance" | "ready") =>
    sendingState({
      isTurn: false,
      isLoading: false,
      isLookingUp: false,
      isConfirming: false,
      access: { status, verification: null },
      reload: { token: "session", expiresAt: 0 },
      reset: undefined,
      messages: [],
      trace: { isWithdrawing: false, isBlocked: false },
    });
  expect(state("maintenance")).toEqual({
    sending: "load",
    reason: "access-text",
  });
  expect(state("ready")).toEqual({ sending: "load", reason: "notice-text" });
});
