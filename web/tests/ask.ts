import type { Locator, Page } from "@playwright/test";
import { expect } from "@playwright/test";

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
  await expect(page.locator(".message.user")).toHaveCount(question, {
    timeout,
  });
  await composerReady(page, timeout);
}

export async function composerReady(page: Page, timeout?: number) {
  await expect(page.locator(".search-progress")).toHaveCount(0, { timeout });
  const box = page.getByRole("search").getByRole("textbox");
  await expect(box).toBeEnabled({ timeout });
  await expect(page.locator(".access-status")).toHaveCount(0, { timeout });
}

export async function ask(page: Page, question: string, timeout?: number) {
  const form = page.getByRole("search");
  await form.getByRole("textbox").fill(question);
  const previous = await page.locator(".message.user").count();
  await form.getByRole("button").click();
  await searchEnded(page, previous + 1, timeout);
}
