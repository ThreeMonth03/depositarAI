import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { renderToStaticMarkup } from "react-dom/server";

import type { TracePolicy } from "../src/api/endpoints";
import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import startSite from "../src/generated/site";
import { examplesFor, getMessages, setSite } from "../src/locale";
import english from "../src/locale-en";
import chinese from "../src/locale-zh-tw";
import { readFacts } from "../src/privacy/facts";
import { anonymousAccess, privateAccess } from "./access-fixture";
import { submit } from "./ask";
import { serveAccess } from "./fixture-replies";

test("literal examples follow the catalog and its page settings", () => {
  try {
    setSite({ ...startSite, address: "https://example.org" });
    const m = getMessages();
    expect(examplesFor(m, true)).toEqual([]);
    m.searchExamples = ["Tides"];
    expect(examplesFor(m, true)).toEqual(m.searchExamples);
  } finally {
    setSite(startSite);
  }
});

test("only a site with filters offers a licence filter in Help", () => {
  for (const [texts, filter] of [
    [english, "For commercial use"],
    [chinese, "可以商用"],
  ] as const) {
    const m = texts("River Archive", "Search");
    for (const literal of [false, true]) {
      const sections = m.helpPage({ literal, usesTaiwan: true })[0].sections;
      const terms = sections.find(({ id }) => id === "terms");
      const text = renderToStaticMarkup(terms!.content);
      expect(text.includes(filter)).toBe(!literal);
    }
  }
});

test("literal help and recovery describe a search without follow-ups", () => {
  try {
    setSite(startSite, true);
    const m = getMessages();
    const sections = m.helpPage({ literal: true, usesTaiwan: true })[0]
      .sections;
    const help = sections.map(({ content }) => renderToStaticMarkup(content));
    expect(help.join(" ")).toMatch(/map|地圖/);
    expect(help.join(" ")).toContain(m.copyLink);
    expect(
      [m.resumedSearch, m.turnResultMissing, m.siteDescription].join(" "),
    ).not.toMatch(/follow|asking|提問|追問/);
  } finally {
    setSite(startSite);
  }
});

test("the help on using the page names the buttons as they are", () => {
  for (const texts of [english, chinese]) {
    const m = texts("depositar", "depositar AI");
    const { content } = m
      .helpPage({ usesTaiwan: true })[0]
      .sections.find(({ id }) => id === "page")!;
    const help = renderToStaticMarkup(content);
    for (const button of [
      m.previousResults(),
      m.restoreSearch,
      m.newSearch.slice(2),
      m.downloadShare,
      m.copyLink,
      m.showMore,
    ])
      expect(help).toMatch(new RegExp(`[“「]${button}[”」]`));
    // Only one of the two ways back costs a question.
    const answer = m.siteAnswers(readFacts(null))["help#page"];
    for (const text of [help, answer])
      expect(text).toMatch(/counts as one question|算一次提問/);
  }
});

const allowance = "每位訪客每 2 小時最多可以提問 173 次";
const accessWithAllowance = {
  ...anonymousAccess,
  limits: { turns: 173, window_seconds: 7200 },
};

test("the help link and browser Back restore the live search, draft, and scroll", async ({
  page,
}) => {
  const answer = "測試搜尋回覆";
  const documentPaths: string[] = [];
  page.on("request", (request) => {
    if (request.isNavigationRequest())
      documentPaths.push(new URL(request.url()).pathname);
  });
  await serveAccess(page);
  await page.route("**/api/session", (route) =>
    route.fulfill({
      json: {
        token: "search-help-fixture",
        version: 0,
        expires_in: 1800,
        max_turns: 20,
      } satisfies PublicSession,
    }),
  );
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      json: {
        version: 1,
        context_used: { reference_date: "2026-10-14", timezone: "Asia/Taipei" },
        result: {
          status: "rejected",
          message: { text: answer.repeat(220) },
          state: { topic: "", time: null, formats: null },
          timing_ms: {},
          search: null,
        },
      } satisfies PublicTurnReply,
    }),
  );
  await page.setViewportSize({ width: 1100, height: 650 });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  const link = page
    .getByRole("banner")
    .getByRole("link", { name: "使用說明", exact: true });
  await submit(page, "河川水質");
  await expect(page.locator(".assistant")).toContainText(answer);
  const draft = "草稿：只要 CSV";
  await input.fill(draft);

  for (const returnBy of ["link", "history"]) {
    const saved = await link.evaluate((element) => {
      window.scrollTo(0, 240);
      element.focus({ preventScroll: true });
      return window.scrollY;
    });
    expect(saved).toBeGreaterThan(100);
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/help$/);
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    await expect(input).toHaveCount(0);
    await expect(page.getByText("河川水質", { exact: true })).toBeHidden();
    await expect(page.locator('[data-value="clock"]')).toHaveText(
      "2026 年 10 月 14 日",
    );
    const tabs = page
      .getByRole("navigation", { name: "本頁主題" })
      .getByRole("link");
    await tabs.last().click();
    await expect(page).toHaveURL("/help#catalog");
    // It loads nothing, or the search behind Help would be lost.
    await link.click();
    await expect(page).toHaveURL("/help#usage");
    await expect(tabs.first()).toHaveAttribute("aria-current", "location");
    if (returnBy === "link")
      await page.getByRole("link", { name: "返回搜尋" }).click();
    else {
      await page.goBack();
      await expect(page).toHaveURL("/help#catalog");
      await page.goBack();
      await expect(page).toHaveURL("/help");
      await page.goBack();
    }
    await expect(page).toHaveURL(/\/$/);
    await expect(page.locator(".user")).toContainText("河川水質");
    await expect(page.locator(".assistant")).toContainText(answer);
    await expect(input).toHaveValue(draft);
    await expect(link).toBeFocused();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(saved);
  }
  expect(documentPaths).toEqual(["/"]);
});

test("direct help navigation serves the app while unknown and hidden routes stay 404", async ({
  page,
  request,
}) => {
  await serveAccess(page);
  const response = await page.goto("/help#limits");
  expect(response?.status()).toBe(200);
  expect(response?.headers()["cache-control"]).toBe("no-store");
  await expect(page).toHaveTitle("使用說明 | depositar AI");
  await expect(page.locator("h2#limits")).toBeFocused();
  await expect(page.locator('[data-value="allowance"]')).toHaveCount(0);
  expect((await request.head("/help")).status()).toBe(200);
  expect((await request.post("/help")).status()).toBe(405);
  for (const path of [
    "/help/missing",
    "/missing-help",
    "/help/.hidden",
    "/.hidden",
  ])
    expect((await request.get(path)).status()).toBe(404);
  await page.getByRole("link", { name: "返回搜尋" }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
});

test("the narrow conditions table keeps its column headings", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 256 });
  await page.goto("/help?lang=en#conditions");
  const table = page.getByRole("table").first();
  await expect(table.getByRole("columnheader")).toHaveText([
    "Filter",
    "Examples",
  ]);
  await expect(table.getByRole("rowheader", { name: "Period" })).toBeVisible();
  await expect(table.locator("thead")).toHaveCSS("height", "1px");
});

test("Help qualifies downloads in both languages", async ({ page }) => {
  for (const [lang, files] of [
    ["en", "If it has files"],
    ["zh-TW", "下載其中提供的檔案"],
  ]) {
    await page.goto(`/help?lang=${lang}#usage`);
    await expect(
      page.locator('section[aria-labelledby="usage"]'),
    ).toContainText(files);
  }
});

test("the help page leads to the catalog file and to its instructions", async ({
  page,
}) => {
  await serveAccess(page);
  await page.goto("/help#catalog");
  const links = page
    .locator('section[aria-labelledby="catalog"]')
    .getByRole("link");
  await expect(links).toHaveCount(3);
  await expect(links.nth(1)).toHaveAttribute(
    "href",
    "/skills/ckan-catalog/catalog.py",
  );
  await expect(links.first()).toHaveAttribute("href", "/catalog.sqlite.gz");
  await expect(links.nth(2)).toHaveAttribute(
    "href",
    /\/skills\/ckan-catalog\/SKILL\.md$/,
  );
  await page.screenshot({
    path: "test-results/ui-preview/help-catalog.png",
    fullPage: true,
  });
});

for (const [lang, button] of [
  ["en", "Generate AI summary"],
  ["zh-TW", "產生 AI 摘要"],
]) {
  test(`help names the manual summary button in ${lang}`, async ({ page }) => {
    await page.goto(`/help?lang=${lang}`);
    await expect(page.locator("h2#summary")).toBeVisible();
    await expect(page.getByText(button, { exact: false })).toBeVisible();
  });
}

test("help leaves out the summary and the file of a site without them", async ({
  page,
}) => {
  const features = {
    ai_summary: true,
    literal_search: undefined as true | undefined,
    catalog_file: true,
    public_entry: true,
    sharing: true,
  };
  const open = async (lacks: Partial<typeof features>) => {
    await serveAccess(page, {
      ...privateAccess,
      trace_policy: {
        available: false,
        consent_version: "search-trace-v3",
        retention_days: 3,
        features: { ...features, ...lacks },
      },
    });
    await page.goto("about:blank");
    // An old link to the file still opens the page at its beginning.
    await page.goto("/help#catalog");
    await expect(page.locator("h2#usage")).toHaveCount(1);
  };
  const summary = page.locator("h2#summary");
  const file = page.locator("h2#catalog");
  const tabs = page.locator(".page-tabs");

  await open({ ai_summary: false });
  await expect(summary).toHaveCount(0);
  await expect(file).toBeVisible();
  await expect(tabs).toBeVisible();

  await open({ catalog_file: false });
  await expect(file).toHaveCount(0);
  await expect(tabs).toBeHidden();
  await expect(summary).toBeVisible();
  await expect(page.locator("h2#usage")).toBeVisible();

  await open({ literal_search: true, ai_summary: false, sharing: false });
  await expect(page.locator("h2#contents, h2#conditions")).toHaveCount(0);
  await expect(page.locator(".page-example")).toContainText("水質");
  await page.goto("/?lang=en");
  await expect(
    page.getByRole("textbox", {
      name: "Search dataset titles and descriptions",
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: /^water quality/ }),
  ).toBeVisible();
});

test("the example leads to a search, ready to send, and Back to Help", async ({
  page,
}) => {
  await serveAccess(page);
  await page.goto("/");
  const help = page
    .getByRole("banner")
    .getByRole("link", { name: "使用說明", exact: true });
  await help.click();
  const example = page.locator(".page-example").getByRole("link");
  const question = await example.innerText();
  await example.click();
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toHaveValue(
    question,
  );
  await expect(page.locator(".message")).toHaveCount(0);
  await page.goBack();
  await expect(example).toBeVisible();

  // A search in this tab would end, so then the example opens beside it.
  await page.goto("/");
  await submit(page, "水質");
  await expect(page.locator(".message")).toHaveCount(1);
  await help.click();
  await expect(example).toHaveAttribute("target", "_blank");
});

test("both pages and the record panel keep Chinese text together", async ({
  page,
}) => {
  const tracePolicy: TracePolicy = {
    available: true,
    consent_version: "search-trace-v3",
    consent_versions: ["search-trace-v3", "search-trace-v4"],
    retention_days: 3,
  };
  // innerText uses newlines to separate blocks such as headings and paragraphs.
  const unwantedSpace =
    /[、，。；：！？][^\S\t\r\n]|\p{Script=Han}[^\S\t\r\n]+\p{Script=Han}/u;
  await page.setViewportSize({ width: 1440, height: 900 });
  await serveAccess(page, accessWithAllowance);
  // In print, each part of a page is visible.
  await page.emulateMedia({ media: "print" });
  for (const path of ["/help", "/privacy"]) {
    await page.goto(path);
    const sections = page.locator(".page-card section");
    await expect(sections.first()).toBeVisible();
    for (const section of await sections.all())
      expect.soft(await section.innerText()).not.toMatch(unwantedSpace);
  }
  await page.emulateMedia({ media: "screen" });

  await page.unroute("**/api/access");
  await serveAccess(page, { ...privateAccess, trace_policy: tracePolicy });
  await page.goto("/");
  await page.locator(".trace-choice > summary").click();
  const panel = page.locator(".trace-choice[open] .header-panel");
  expect(await panel.innerText()).not.toMatch(unwantedSpace);
});

for (const [device, viewport] of [
  ["desktop", { width: 1440, height: 900 }],
  ["mobile", { width: 390, height: 844 }],
] as const) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`tabs, guest allowance, and axe on ${device} in ${colorScheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
      await serveAccess(page, accessWithAllowance);
      await page.goto("/");
      await expect(
        page.getByRole("textbox", { name: "搜尋或追問" }),
      ).toBeEnabled();
      const shownAllowance = page.locator('[data-value="allowance"]');
      await expect(shownAllowance).toHaveCount(0);
      const link = page
        .getByRole("banner")
        .getByRole("link", { name: "使用說明", exact: true });
      await link.focus();
      await page.keyboard.press("Enter");

      const heading = page.getByRole("heading", {
        name: "使用說明",
        exact: true,
      });
      await expect(heading).toBeFocused();
      const tabs = page.locator(".page-tabs a");
      const current = page.locator('.page-tabs [aria-current="location"]');
      await expect(current).toHaveText(await tabs.first().innerText());
      await expect(current).toHaveCSS("box-shadow", /inset/);
      await expect(shownAllowance).toHaveText(allowance);
      await expect(shownAllowance).toBeVisible();
      await page.keyboard.press("Tab");
      await expect(tabs.first()).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(tabs.last()).toBeFocused();
      await expect(tabs.last()).toHaveCSS("outline-style", "solid");
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL("/help#catalog");
      await expect(page.locator("h2#catalog")).toBeVisible();
      await expect(shownAllowance).toBeHidden();
      await tabs.first().click();
      await tabs.first().blur();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(viewport.width);
      const audit = await new AxeBuilder({ page }).analyze();
      expect(
        audit.violations.map(({ id, nodes }) => ({
          id,
          targets: nodes.map(({ target }) => target),
        })),
      ).toEqual([]);

      await page.screenshot({
        path: `test-results/ui-preview/help-${device}-${colorScheme}.png`,
        fullPage: true,
      });
      await page.getByRole("link", { name: "返回搜尋" }).click();
      await expect(link).toBeFocused();
      await expect(shownAllowance).toHaveCount(0);
    });
  }
}

for (const [seconds, time] of [
  [60, "分鐘"],
  [61, " 61 秒"],
] as const) {
  test(`the guest allowance uses the configured window of ${seconds} seconds`, async ({
    page,
  }) => {
    await serveAccess(page, {
      ...anonymousAccess,
      limits: { turns: 9, window_seconds: seconds },
    });
    await page.goto("/help#limits");
    await expect(page.locator('[data-value="allowance"]')).toHaveText(
      `每位訪客每${time}最多可以提問 9 次`,
    );
  });
}
