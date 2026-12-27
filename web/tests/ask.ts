import type { Locator, Page } from "@playwright/test";
import { expect } from "@playwright/test";

export function newSearch(page: Page, locale: "en" | "zh-TW" = "zh-TW") {
  return page.getByRole("button", {
    name: locale === "en" ? "+ New search" : "＋ 新搜尋",
    exact: true,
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

export async function submitWithEnter(page: Page) {
  const form = page.getByRole("search");
  await expect(form.getByRole("button")).toBeEnabled();
  await form.getByRole("textbox").press("Enter");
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

async function submit(page: Page, question: string) {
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
