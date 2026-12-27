import type { Page } from "@playwright/test";
import { expect } from "@playwright/test";

import type { Reply } from "../src/api/endpoints";
import { pressEnter } from "./ask";

export const toolbar = (page: Page) =>
  page.getByRole("group", { name: "調整搜尋條件" });
export const byName = (page: Page, name: string) =>
  toolbar(page).getByRole("button", { name, exact: true });
export const filterToggle = (page: Page) =>
  toolbar(page).getByRole("button", { name: /^篩選/ });

const moreToggle = (page: Page) => byName(page, "更多");

export async function revealFilters(page: Page) {
  await expect(toolbar(page)).toBeVisible();
  for (const toggle of [filterToggle(page), moreToggle(page)])
    if (
      (await toggle.isVisible()) &&
      (await toggle.getAttribute("aria-expanded")) === "false"
    )
      await toggle.click();
}

/** Open the list of a condition, which can be behind another button. */
export async function openList(page: Page, name: string) {
  await revealFilters(page);
  await pressEnter(byName(page, name));
}

export async function turn(
  page: Page,
  action: () => Promise<void>,
): Promise<Reply> {
  const pending = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/turn" &&
      response.request().method() === "POST",
  );
  await action();
  const response = await pending;
  expect(response.status()).toBe(200);
  const sent = response.request().postDataJSON();
  const reply: Reply = await response.json();
  expect(await response.headerValue("X-Search-Condition-Editor")).toBeNull();
  if (sent.edit) {
    expect(sent).not.toHaveProperty("query");
    expect(sent).not.toHaveProperty("state");
    expect(reply.result.timing_ms).not.toHaveProperty("scope");
    expect(reply.result.timing_ms).not.toHaveProperty("conversation_plan");
  }
  return reply;
}

export async function firstSearch(page: Page, query = "氣候") {
  await page.goto("/");
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  const reply = await turn(page, () =>
    page.getByRole("button", { name: "送出搜尋" }).click(),
  );
  await expect(toolbar(page)).toBeVisible();
  return reply;
}

export async function apply(page: Page) {
  const submit = byName(page, "套用並搜尋");
  await expect(submit).toBeEnabled();
  return turn(page, () => submit.press("Enter"));
}
