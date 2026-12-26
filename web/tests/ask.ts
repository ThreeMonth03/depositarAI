import type { Page } from "@playwright/test";
import { expect } from "@playwright/test";

export async function searchEnded(page: Page, timeout?: number) {
  await expect(page.locator(".search-progress")).toHaveCount(0, { timeout });
  const box = page.getByRole("search").getByRole("textbox");
  await expect(box).toBeEnabled({ timeout });
}

export async function ask(page: Page, question: string, timeout?: number) {
  const form = page.getByRole("search");
  await form.getByRole("textbox").fill(question);
  await form.getByRole("button").click();
  await searchEnded(page, timeout);
}
