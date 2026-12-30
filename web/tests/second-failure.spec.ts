import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import {
  anonymousAccess,
  privateAccess,
  rejectedReply,
} from "./access-fixture";
import {
  ask,
  askForError,
  composerReady,
  earlierSearch,
  pressEnter,
  submitWithEnter,
} from "./ask";
import { fixture, reply, results, sampleCards } from "./english-fixture";
import { sendTurn, serveAccess } from "./fixture-replies";
import { status } from "./trace-fixture";

const site = {
  address: "https://open.example.org/data",
  name: { zh: "開放資料", en: "Open Data" },
};
const fail = (route: Route) =>
  route.fulfill({
    status: 503,
    json: { error: { code: "upstream_unavailable" } },
  });

async function prepare(page: Page, language: string, firstSucceeds = false) {
  const turns: unknown[] = [];
  await fixture(page, (route) => {
    turns.push(route.request().postDataJSON());
    if (firstSucceeds && turns.length === 1)
      return reply(
        route,
        results({ cards: sampleCards(10), relevant_count: 10 }),
      );
    return fail(route);
  });
  await serveAccess(page, { ...privateAccess, site });
  await page.goto(`/?lang=${language}`);
  return turns;
}

const notice = (page: Page) => page.locator(".state-notice.error");
const retry = (page: Page) =>
  notice(page).getByRole("button", {
    name: "Try this search again",
  });

for (const [language, words] of Object.entries({
  en: {
    question: "Water quality & rain #1?",
    retry: "Try this search again",
    copy: "Copy question",
    catalog: "Go to the original catalog",
    copied: "Copied",
  },
  "zh-TW": {
    question: "宜蘭的水質 & 雨量？",
    retry: "重試這次搜尋",
    copy: "複製問題",
    catalog: "前往原始的資料集目錄",
    copied: "已複製",
  },
})) {
  test(`two failed searches offer a way out in ${language}`, async ({
    page,
    context,
  }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const turns = await prepare(page, language);
    const error = notice(page);
    const copy = error.getByRole("button", { name: words.copy });
    const catalog = error.getByRole("link", { name: words.catalog });
    const again = error.getByRole("button", { name: words.retry });
    await askForError(page, words.question);
    await expect(again).toBeEnabled();
    await expect(copy).toHaveCount(0);
    await expect(catalog).toHaveCount(0);
    await again.click();
    await expect(copy).toBeEnabled();
    await expect(catalog).toHaveAttribute("href", site.address);
    await expect(catalog).toHaveAttribute("rel", "noopener noreferrer");
    await copy.click();
    await expect(error.getByText(words.copied, { exact: true })).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      words.question,
    );

    await context.route(site.address, (route) =>
      route.fulfill({ contentType: "text/html", body: "<p>Catalog</p>" }),
    );
    const opened = context.waitForEvent("page");
    await catalog.click();
    const tab = await opened;
    await expect(tab).toHaveURL(site.address);
    await tab.close();
    await expect(again).toBeEnabled();
    expect(turns).toHaveLength(2);

    await askForError(page, "CSV");
    await expect(again).toBeEnabled();
    await expect(copy).toHaveCount(0);
    await expect(catalog).toHaveCount(0);
  });
}

test("keyboard copy keeps the follow-up, draft and list", async ({ page }) => {
  const turns = await prepare(page, "en", true);
  await ask(page, "River water quality");
  const cards = page.locator(".result-card");
  await expect(cards).toHaveCount(10);
  const box = page.getByRole("search").getByRole("textbox");
  await submitWithEnter(page, "Only CSV");
  await expect(retry(page)).toBeEnabled();
  await box.fill("A different question");
  await pressEnter(retry(page));
  const copy = notice(page).getByRole("button", { name: "Copy question" });
  await expect(copy).toBeEnabled();
  await page.evaluate(() => {
    navigator.clipboard.writeText = () => Promise.reject(new Error("refused"));
  });
  await retry(page).focus();
  await page.keyboard.press("Tab");
  await expect(copy).toBeFocused();
  await page.keyboard.press("Enter");
  const fallback = notice(page).getByRole("textbox");
  await expect(fallback).toBeFocused();
  await expect(fallback).toHaveValue("Only CSV");
  await expect(box).toHaveValue("A different question");
  await expect(cards).toHaveCount(10);
  expect(turns).toHaveLength(3);
});

test("a screen reader hears each copy", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await prepare(page, "en");
  await askForError(page, "River water quality");
  await pressEnter(retry(page));
  const copy = notice(page).getByRole("button", { name: "Copy question" });
  await expect(copy).toBeEnabled();
  // It reads what changes, so the same word has to come again.
  const heard = await notice(page)
    .locator(".copy-text [aria-live]")
    .evaluateHandle((region) => {
      const texts: string[] = [];
      new MutationObserver(() => texts.push(region.textContent)).observe(
        region,
        { childList: true, characterData: true, subtree: true },
      );
      return texts;
    });
  await copy.click();
  await expect.poll(() => heard.jsonValue()).toEqual(["Copied"]);
  await copy.click();
  await expect.poll(() => heard.jsonValue()).toEqual(["Copied", "", "Copied"]);

  // Without a clipboard, the browser refuses before the page can show anything.
  await page.evaluate(() =>
    Object.defineProperty(navigator, "clipboard", { value: undefined }),
  );
  const byHand = notice(page).getByRole("textbox");
  await copy.click();
  await expect(byHand).toBeFocused();
  // A second try starts again, and shows the question once more.
  await copy.focus();
  await copy.press("Enter");
  await expect(byHand).toBeFocused();
  await expect(byHand).toHaveValue("River water quality");
});

test("Load more copies the question behind the list", async ({ page }) => {
  const turns = await prepare(page, "en", true);
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  const question = "Where are the river stations?";
  await ask(page, question);
  await page.getByRole("button", { name: "Show more results" }).click();
  await pressEnter(retry(page));
  await notice(page).getByRole("button", { name: "Copy question" }).click();
  const copied = notice(page).getByText("Copied", { exact: true });
  await expect(copied).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    question,
  );
  await expect(page.locator(".result-card")).toHaveCount(10);
  expect(turns).toHaveLength(3);
});

test("an automatic retry after busy is still the first search", async ({
  page,
}) => {
  const turns = await prepare(page, "en");
  await page.route(
    "**/api/turn",
    (route) =>
      route.fulfill({
        status: 429,
        headers: { "Retry-After": "1" },
        json: { error: { code: "busy" } },
      }),
    { times: 1 },
  );
  await askForError(page, "Water quality");
  await expect(retry(page)).toBeEnabled();
  expect(turns).toHaveLength(1);
  await expect(notice(page).getByRole("link")).toHaveCount(0);
  await retry(page).click();
  await expect(notice(page).getByRole("link")).toBeVisible();
  expect(turns).toHaveLength(2);
});

test("after reload a new question has its own retry chain", async ({
  page,
}) => {
  const turns = await prepare(page, "en");
  const result = results();
  await page.route(
    "**/api/turn",
    (route) =>
      sendTurn(route, { ...rejectedReply, result, search_versions: [1] }),
    { times: 1 },
  );
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return route.fulfill({
      json: {
        trace: status(),
        resume: {
          version: 1,
          expires_in: 1700,
          max_turns: 20,
          searches: [{ version: 1, state: result.state }],
        },
      },
    });
  });
  await ask(page, "River water quality");
  await expect(page.locator(".result-card")).toHaveCount(5);
  await askForError(page, "Only CSV");
  await expect(retry(page)).toBeEnabled();
  await page.reload();
  const earlier = earlierSearch(page, 1);
  await expect(earlier).toBeEnabled();
  await askForError(page, "Only CSV");
  await expect(retry(page)).toBeEnabled();
  await expect(notice(page).getByRole("link")).toHaveCount(0);
  await retry(page).click();
  await expect(
    notice(page).getByRole("button", { name: "Copy question" }),
  ).toBeEnabled();
  await expect(earlier).toBeEnabled();
  expect(turns).toHaveLength(3);
});

for (const confirmed of [false, true]) {
  test(`a lookup counts only an explicit failure (${confirmed})`, async ({
    page,
  }) => {
    const turns = await prepare(page, "en");
    await serveAccess(page, anonymousAccess);
    await page.route("**/api/turn", (route) => {
      turns.push(route.request().postDataJSON());
      return route.fulfill({ status: 504 });
    });
    await page.route("**/api/session", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return confirmed
        ? route.fulfill({ json: { status: "failed" } })
        : route.fulfill({ status: 204 });
    });
    await submitWithEnter(page, "Water quality");
    const links = notice(page).getByRole("link");
    if (!confirmed) {
      await expect(notice(page)).toContainText(
        "We don’t know whether your previous question was answered.",
      );
      await expect(retry(page)).toHaveCount(0);
      await expect(links).toHaveCount(0);
      expect(turns).toHaveLength(1);
      return;
    }
    await expect(retry(page)).toBeEnabled();
    await retry(page).click();
    await composerReady(page);
    await expect(retry(page)).toBeEnabled();
    await expect(links).toHaveCount(1);
    expect(turns).toHaveLength(2);
  });
}
