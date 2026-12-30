import type { Locator, Page, Request } from "@playwright/test";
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
    name: new RegExp(`^Go back to this search \\(number ${version}\\):`),
  });
}

/** What a screen reader hears about the latest AI summary in this part. */
export const summaryNews = (part: Page | Locator) =>
  part
    .locator("[aria-live]:has(+ .overview), [aria-live]:has(+ .overview-line)")
    .last();

/** Unfold the latest list, and return the button at its end that loads more. */
export async function openRest(page: Page) {
  const list = page.locator(".results").last();
  await pressEnter(list.locator(".more-results-toggle"));
  return list.locator(".list-end");
}

/** Open the menu of the latest list that copies and downloads. */
export async function openDownloads(page: Page) {
  const menu = page.locator(".result-export").last();
  await menu.locator("summary").press("Enter");
  await expect(menu).toHaveAttribute("open", "");
  return menu.getByRole("group");
}

/** Open a panel about the latest list, such as its search words. */
export async function openPanel(page: Page, name: string) {
  const tools = page.locator(".results").last().locator(".condition-tools");
  const button = tools.getByRole("button", { name, exact: true });
  for (const folded of [".filter-disclosure", ".more-conditions"]) {
    if (await button.isVisible()) break;
    const opener = tools.locator(folded);
    if (await opener.isVisible()) await opener.press("Enter");
  }
  await button.press("Enter");
  return tools.getByRole("group", { name, exact: true });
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

/** The text of a notice below the answers. */
export const noticeLine = (page: Page) =>
  page.locator(".state-notice > p[tabindex]");

/** Only a new search can take the next question, and that takes the list away.
 * So Enter leads to the notice with this choice, and sends nothing.
 */
export async function expectDecision(page: Page) {
  const posts: string[] = [];
  const note = (request: Request) => {
    if (request.method() === "POST") posts.push(request.url());
  };
  page.on("request", note);
  const box = page.getByRole("search").getByRole("textbox");
  await box.fill("Another question");
  await box.press("Enter");
  await expect(noticeLine(page)).toBeFocused();
  await expect(box).toHaveValue("Another question");
  page.off("request", note);
  expect(posts).toEqual([]);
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

/**
 * Without this, the browser can hide that something moves. Safari has no such
 * help. The rule for `html` alone still lets Chromium hold on to the footer.
 */
export const stopScrollAnchoring = (page: Page) =>
  page.addStyleTag({ content: "* { overflow-anchor: none !important; }" });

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
