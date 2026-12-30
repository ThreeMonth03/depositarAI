import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Access } from "../src/api/endpoints";
import type { AgentAnswer, PublicSession } from "../src/generated/public-types";
import { activeAlert, anonymousAccess, privateAccess } from "./access-fixture";
import { ask, askForError, composerReady } from "./ask";
import { sendAccess } from "./fixture-replies";
import { status } from "./trace-fixture";

const attack = "<img src=x onerror=alert(1)>";
const title = { zh: "單位換算", en: "Unit converter" };
const agents = [
  { name: "units", title },
  { name: "opening_hours", title: { zh: "開放時間", en: "Opening hours" } },
];
const table: AgentAnswer["displays"][number] = {
  kind: "table",
  columns: ["unit", "length"],
  rows: [
    ["metre", "0.914"],
    ["foot", "3.0"],
    ["mile", "0.001"],
  ],
};
const languages = {
  "zh-TW": {
    name: title.zh,
    question: "3 英尺是幾公尺？",
    reply: "3 英尺是 0.914 公尺。",
    searchInstead: "改為搜尋資料集",
    newSearch: "＋ 新搜尋",
  },
  en: {
    name: title.en,
    question: "3 feet in metres?",
    reply: "3 feet are 0.914 metres.",
    searchInstead: "Search for datasets instead",
    newSearch: "+ New search",
  },
} as const;

type Sent = { query: string; agent?: string; version: number; locale: string };

/** Answer for the website, and keep what the page sent. */
async function serve(
  page: Page,
  access: Access,
  displays: AgentAnswer["displays"] = [table],
  verified: (route: Route) => boolean = () => true,
) {
  const sent: Sent[] = [];
  await page.route("**/api/**", (route) => {
    if (!verified(route))
      return route.fulfill({
        status: 403,
        json: { error: { code: "challenge_required" } },
      });
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/access") return sendAccess(route, access);
    if (path === "/api/session")
      return route.fulfill({
        json: {
          token: "agents-session",
          version: 0,
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession,
      });
    const { query, agent, version, locale }: Sent = route
      .request()
      .postDataJSON();
    sent.push({ query, agent, version, locale });
    const english = locale === "en";
    const text = languages[english ? "en" : "zh-TW"].reply;
    const answered = agent !== "search";
    return route.fulfill({
      json: {
        version: version + 1,
        context_used: { reference_date: "2026-10-28", timezone: "Asia/Taipei" },
        result: {
          status: answered ? "ok" : "rejected",
          message: { text: answered ? text : "No datasets." },
          state: { topic: "", time: null, formats: null },
          timing_ms: { total: 10 },
          search: null,
          ...(answered && { answer: { agent: "units", title, displays } }),
        },
      },
    });
  });
  return sent;
}

const fitsTheScreen = (page: Page) =>
  page.evaluate(() => {
    const { scrollWidth, clientWidth } = document.documentElement;
    return scrollWidth <= clientWidth;
  });

for (const [language, copy] of Object.entries(languages)) {
  for (const width of [390, 1440]) {
    const picture = (page: Page, name: string) =>
      page.screenshot({
        path: `test-results/ui-preview/agents-${name}-${language}-${width}.png`,
        animations: "disabled",
      });

    test(`the visitor chooses an agent in ${language} at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      const sent = await serve(page, { ...privateAccess, agents });
      await page.goto(`/?lang=${language}`);
      const button = page.getByRole("button", { name: copy.name, exact: true });
      await expect(button).toHaveAttribute("aria-pressed", "false");
      await button.click();
      await expect(button).toHaveAttribute("aria-pressed", "true");
      await expect(button.locator('[aria-hidden="true"]')).toHaveText("✓");
      await expect(button).toHaveAccessibleName(copy.name);
      await expect(page.getByRole("textbox")).toHaveAttribute(
        "placeholder",
        new RegExp(copy.name),
      );
      await picture(page, "home");
      await ask(page, copy.question);
      await expect(page.getByText(copy.reply)).toBeVisible();
      await expect(page.getByRole("row")).toHaveCount(4);
      expect(await fitsTheScreen(page)).toBe(true);
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(violations.map(({ id }) => id)).toEqual([]);
      await picture(page, "chosen");

      await page
        .getByRole("button", { name: copy.newSearch, exact: true })
        .click();
      await expect(button).toHaveAttribute("aria-pressed", "false");
      await ask(page, copy.question);
      await expect(page.getByText(copy.reply)).toBeVisible();
      expect(sent.map(({ agent }) => agent)).toEqual(["units", undefined]);
    });

    test(`an answer leads to the search in ${language} at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      const sent = await serve(page, privateAccess);
      await page.goto(`/?lang=${language}`);
      await expect(page.locator(".agent-choice")).toHaveCount(0);
      await ask(page, copy.question);
      await expect(page.getByText(copy.reply)).toBeVisible();
      await expect(page.locator(".message.assistant")).toContainText(copy.name);
      await picture(page, "answer");
      await page.getByRole("button", { name: copy.searchInstead }).click();
      await expect(page.getByText("No datasets.")).toBeVisible();
      expect(sent).toEqual([
        {
          query: copy.question,
          agent: undefined,
          version: 0,
          locale: language,
        },
        { query: copy.question, agent: "search", version: 1, locale: language },
      ]);
      await expect(
        page.getByRole("button", { name: copy.searchInstead }),
      ).toHaveCount(0);
    });
  }
}

test("a second click, an example and the search button lead to the search", async ({
  page,
}) => {
  const sent = await serve(page, { ...privateAccess, agents });
  await page.goto("/");
  const button = page.getByRole("button", { name: title.zh, exact: true });
  await button.click();
  await button.click();
  await expect(button).toHaveAttribute("aria-pressed", "false");
  await button.click();
  await page.getByRole("button", { name: /颱風路徑/ }).click();
  await expect(button).toHaveAttribute("aria-pressed", "false");
  await button.click();
  await ask(page, "3 英尺是幾公尺？");
  await page.getByRole("button", { name: "改為搜尋資料集" }).click();
  await expect(button).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByText("No datasets.")).toBeVisible();
  await composerReady(page);
  await ask(page, "台南雨量");
  await expect(page.locator(".message.assistant")).toHaveCount(3);
  expect(sent.map(({ agent }) => agent)).toEqual([
    "units",
    "search",
    undefined,
  ]);
});

test("the page language selects the agent reply across languages", async ({
  page,
}) => {
  const turns = await serve(page, { ...privateAccess, agents });
  await page.goto("/?lang=en");
  await page.getByRole("button", { name: title.en, exact: true }).click();
  await ask(page, "河川水質");
  await expect(page.locator(".assistant")).toContainText(languages.en.reply);
  expect(turns).toEqual([
    { query: "河川水質", agent: "units", version: 0, locale: "en" },
  ]);
});

test("an invalid question comes back for editing without a retry", async ({
  page,
}) => {
  const turns = await serve(page, { ...privateAccess, agents });
  await page.route(
    "**/api/turn",
    (route) =>
      route.fulfill({
        status: 422,
        json: { error: { code: "invalid_request" } },
      }),
    { times: 1 },
  );
  await page.goto("/");
  const question = "river\u200bwater";
  const button = page.getByRole("button", { name: title.zh, exact: true });
  await button.click();
  await askForError(page, question);
  await expect(activeAlert(page)).toContainText("請修改後再試");
  await expect(page.getByRole("textbox")).toHaveValue(question);
  await expect(page.getByRole("button", { name: "重試這次搜尋" })).toHaveCount(
    0,
  );
  await expect(button).toHaveAttribute("aria-pressed", "true");
  await ask(page, "river water");
  await expect(page.locator(".assistant")).toHaveCount(1);
  expect(turns).toEqual([
    { query: "river water", agent: "units", version: 0, locale: "zh-TW" },
  ]);
});

test("retry sends the old question to its own destination", async ({
  page,
}) => {
  const sent = await serve(page, { ...privateAccess, agents });
  await page.route(
    "**/api/turn",
    (route) =>
      route.fulfill({
        status: 429,
        json: { error: { code: "quota_exceeded" } },
      }),
    { times: 1 },
  );
  await page.goto("/");
  await askForError(page, "水質");
  const retry = page.getByRole("button", { name: "重試這次搜尋" });
  await expect(retry).toBeVisible();
  const button = page.getByRole("button", { name: title.zh, exact: true });
  await button.click();
  const box = page.getByRole("textbox");
  await box.fill(languages["zh-TW"].question);
  await retry.click();
  await expect(page.locator(".assistant")).toHaveCount(1);
  await expect(box).toHaveValue(languages["zh-TW"].question);
  await expect(button).toHaveAttribute("aria-pressed", "true");
  await composerReady(page);
  await box.press("Enter");
  await expect(page.locator(".assistant")).toHaveCount(2);
  expect(sent).toEqual([
    { query: "水質", agent: undefined, version: 0, locale: "zh-TW" },
    {
      query: languages["zh-TW"].question,
      agent: "units",
      version: 1,
      locale: "zh-TW",
    },
  ]);
});

test("the chosen agent survives the browser check", async ({ page }) => {
  let isVerified = true;
  const sent = await serve(
    page,
    { ...anonymousAccess, agents },
    [table],
    () => isVerified,
  );
  await page.route(
    (url) => url.pathname === "/verify",
    (route) => {
      isVerified = true;
      return route.fulfill({ status: 302, headers: { Location: "/" } });
    },
  );
  await page.goto("/");
  const button = page.getByRole("button", { name: title.zh, exact: true });
  await button.click();
  isVerified = false;
  await page.getByRole("textbox").fill("3 英尺是幾公尺？");
  await page.getByRole("textbox").press("Enter");
  await expect(page.getByText("3 英尺是 0.914 公尺。")).toBeVisible();
  await expect(button).toHaveAttribute("aria-pressed", "true");
  expect(sent.map(({ agent }) => agent)).toEqual(["units"]);
});

test("a table breaks no word beside a long text", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const hours = "Mon, Tue, Thu, Fri 08:00-12:00, 13:30-17:30; Wed 08:00-12:00";
  await serve(page, { ...anonymousAccess, agents }, [
    {
      kind: "table",
      columns: ["Office", "Floor", "Opening hours"],
      rows: [["Household Registration", "1", hours]],
    },
  ]);
  await page.goto("/?lang=en");
  await ask(page, languages.en.question);
  const heading = page.getByRole("columnheader", { name: "Floor" });
  await expect(heading).toBeVisible();
  const lines = await heading.evaluate((cell) => {
    const range = document.createRange();
    range.selectNodeContents(cell);
    return new Set([...range.getClientRects()].map(({ top }) => top)).size;
  });
  expect(lines).toBe(1);
  expect(await fitsTheScreen(page)).toBe(true);
  await page.screenshot({
    path: "test-results/ui-preview/agents-table-en-390.png",
    animations: "disabled",
  });
});

test("the result of a tool is text and never HTML", async ({ page }) => {
  await serve(page, privateAccess, [
    { ...table, rows: [[attack, "1"]] },
    {
      kind: "list",
      items: [
        { text: "雨量站", note: "臺南", url: "https://example.org/station" },
        { text: "沒有連結", note: "", url: "" },
      ],
    },
    { kind: "text", text: attack },
  ]);
  await page.goto("/");
  await ask(page, "有哪些測站？");
  await expect(page.getByRole("link", { name: "雨量站" })).toHaveAttribute(
    "href",
    "https://example.org/station",
  );
  await expect(page.getByText(attack)).toHaveCount(2);
  await expect(page.locator(".resource-contexts img")).toHaveCount(0);
});

test("a recovered agent answer has no action without its question", async ({
  page,
}) => {
  const sent = await serve(page, { ...privateAccess, agents });
  const state = { topic: "Rivers", time: null, formats: null };
  await page.route("**/api/session", (route) => {
    const request = route.request();
    if (request.headers()["x-search-turn"])
      return route.fulfill({
        json: {
          version: 2,
          context_used: { reference_date: "2026-10-28", timezone: "UTC" },
          result: {
            status: "ok",
            message: { text: languages.en.reply },
            state,
            timing_ms: { total: 10 },
            search: null,
            answer: { agent: "units", title, displays: [table] },
          },
          search_versions: [1],
        },
      });
    return route.fulfill({
      json: {
        trace: status(),
        resume: {
          version: 2,
          expires_in: 1200,
          max_turns: 20,
          searches: [{ version: 1, state }],
        },
      },
    });
  });
  await page.goto("/?lang=en");
  await page.addInitScript(() => {
    const expires = Date.now() + 60_000;
    const lookup = "a".repeat(32);
    sessionStorage.setItem(
      "depositar.search",
      `${expires}:session:1:10:${lookup}`,
    );
  });
  await page.reload();
  await expect(page.locator(".message.assistant").last()).toContainText(
    languages.en.reply,
  );
  await expect(page.getByText("Rivers", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("button", { name: languages.en.searchInstead }),
  ).toHaveCount(0);
  expect(sent).toEqual([]);
});
