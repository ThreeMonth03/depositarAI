import type { Locator, Page } from "@playwright/test";
import { expect } from "@playwright/test";

export function newSearch(page: Page, locale: "en" | "zh-TW" = "zh-TW") {
  return page.getByRole("button", {
    name: locale === "en" ? "+ New search" : "＋ 新搜尋",
    exact: true,
  });
}

/** The only button for a new search that keeps the texts of the box. */
export function keepQuestion(page: Page) {
  return page.getByRole("button", {
    name: "Start a new search and keep your question",
  });
}

export function earlierSearch(page: Page, version: number) {
  return page.getByRole("button", {
    name: new RegExp(`^Search again · 1 question \\(number ${version}\\):`),
  });
}

export async function pressEnter(button: Locator) {
  await expect(button).toBeEnabled();
  await button.press("Enter");
}

/** Send this question, or the one in the box, with the Enter key. */
export async function submitWithEnter(page: Page, question?: string) {
  const form = page.getByRole("search");
  const box = form.getByRole("textbox");
  if (question !== undefined) await box.fill(question);
  await expect(form.getByRole("button")).toBeEnabled();
  await box.press("Enter");
}

export async function searchEnded(
  page: Page,
  question: number,
  timeout?: number,
) {
  const last = page.locator(".message").last();
  const users = page.locator(".message.user");
  await expect(users).toHaveCount(question, { timeout });
  await expect(last).toHaveClass(/\bassistant\b/, { timeout });
  await composerReady(page, timeout);
}

export async function composerReady(page: Page, timeout?: number) {
  await expect(page.locator(".search-progress")).toHaveCount(0, { timeout });
  const box = page.getByRole("search").getByRole("textbox");
  await expect(box).toBeEnabled({ timeout });
  await expect(page.locator(".access-status")).toHaveCount(0, { timeout });
}

/** Send a question with the button, and return its number on the page. */
export async function submit(page: Page, question: string) {
  const form = page.getByRole("search");
  await form.getByRole("textbox").fill(question);
  const previous = await page.locator(".message.user").count();
  await form.getByRole("button").click();
  return previous + 1;
}

export async function ask(page: Page, question: string, timeout?: number) {
  await searchEnded(page, await submit(page, question), timeout);
}

export async function askForError(page: Page, question: string) {
  const count = await submit(page, question);
  await expect(page.locator(".message.user")).toHaveCount(count);
  await composerReady(page);
}

/** Show all that a result knows about its dataset. */
export async function openDetails(card: Locator) {
  // A card can hold others with the same data.
  const toggle = card.locator(":scope > .card-toggle");
  await toggle.press("Enter");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
}

export const comparisonButton = (card: Locator) =>
  card.getByRole("button", {
    name: /^(Add to|Remove from) comparison:|^(加入|移出)比較：/,
  });

/** Add a result to the comparison, or take it out again. */
export async function switchCompared(card: Locator) {
  const toggle = card.locator(":scope > .card-toggle");
  if ((await toggle.getAttribute("aria-expanded")) === "false")
    await openDetails(card);
  const button = comparisonButton(card);
  const before = await button.textContent();
  await button.press("Enter");
  await expect(button).not.toHaveText(before!);
}
