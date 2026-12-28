import type { Browser, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { topicLink } from "../src/copy-link";
import type { SearchMessage } from "../src/search/messages";
import { linkToSearch, takeLinkedQuestion } from "../src/search/question-link";
import { questionForSearch } from "../src/search/question-texts";
import { anonymousAccess, privateAccess } from "./access-fixture";
import { ask, composerReady, searchEnded, submitWithEnter } from "./ask";
import { conditions, fixture, reply, results } from "./english-fixture";
import { sendAccess } from "./fixture-replies";

test("a shared question stays in the fragment and leaves the language", () => {
  const origin = "https://example.test";
  const question = "水".repeat(511) + "𠮷";
  const page = new URL("/?lang=en", origin);
  const replaceState = (_state: unknown, _title: string, url: string) => {
    page.href = new URL(url, page).href;
  };
  const globals = { location: page, history: { state: null, replaceState } };
  try {
    for (const [key, value] of Object.entries(globals))
      Object.defineProperty(globalThis, key, { value, configurable: true });
    const link = new URL(linkToSearch(question));
    expect(link.search).toBe("");
    page.hash = link.hash;
    expect(takeLinkedQuestion(512)).toBe(question);
    expect(page.href).toBe(origin + "/?lang=en");
    expect(takeLinkedQuestion(512)).toBeNull();

    const id = "11111111-1111-4111-8111-111111111111";
    const citation = JSON.stringify([
      {
        id,
        type: "dataset",
        title: "水".repeat(512),
        URL: "https://example.org/dataset/water",
      },
    ]);
    expect(questionForSearch(citation)).toBe(id);
    page.hash = new URL(linkToSearch(citation)).hash;
    expect(takeLinkedQuestion(512)).toBe(id);
    expect(page.href).toBe(origin + "/?lang=en");
  } finally {
    for (const key of Object.keys(globals))
      Reflect.deleteProperty(globalThis, key);
  }
});

test("literal links belong only to typed messages without help", () => {
  const typed: SearchMessage = { id: "1", role: "user", text: "rain" };
  const edit: SearchMessage = {
    id: "2",
    role: "user",
    text: "CSV",
    localizedText: () => "CSV",
  };
  expect(topicLink(typed)).not.toBeNull();
  expect(topicLink(edit)).toBeNull();
  expect(topicLink({ ...typed, text: "suicide rates" })).toBeNull();
});

const texts = {
  "zh-TW": {
    question: "宜蘭 2024 年的水質 & 空氣（100%）#1 + C++？",
    input: "搜尋或追問",
    copy: "複製連結",
    current: "複製目前搜尋",
    copyDraft: "複製這個連結",
    draft: "雨量，只限宜蘭縣，2022 年，CSV，不含 PDF",
    copied: "已複製，連結裡有這個問題。",
    byHand: "瀏覽器不讓網站複製，請自己複製這個連結：",
  },
  en: {
    question: "Water quality in Yilan & “PM2.5”, 50% + more #1?",
    input: "Search or ask a follow-up",
    copy: "Copy link",
    current: "Copy current search",
    copyDraft: "Copy this link",
    draft: "rain, only in Yilan County, 2022, CSV, excluding PDF",
    copied: "Copied. The link contains this question.",
    byHand: "Your browser doesn’t let the site copy. Copy this link yourself:",
  },
};
type Language = keyof typeof texts;

const box = (page: Page, language: Language = "zh-TW") =>
  page.getByRole("textbox", { name: texts[language].input });

const linkTo = (question: string) =>
  `/#${new URLSearchParams({ q: question }).toString()}`;

/** Open the link as somebody else, and note each search that is sent. */
async function openElsewhere(
  browser: Browser,
  link: string,
  options: { locale: string; viewport: { width: number; height: number } },
) {
  const context = await browser.newContext(options);
  const page = await context.newPage();
  const searches: string[] = [];
  await page.route("**/api/**", (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/api/access") return sendAccess(route, privateAccess);
    searches.push(pathname);
    return route.abort();
  });
  await page.goto(link);
  return { context, page, searches };
}

for (const language of ["zh-TW", "en"] as const)
  for (const viewport of [
    { width: 1280, height: 800 },
    { width: 390, height: 844 },
  ])
    test(`a copied link brings the question: ${language}, ${viewport.width} px`, async ({
      page,
      context,
      browser,
      baseURL,
    }) => {
      const { question, copy, copied } = texts[language];
      await context.grantPermissions(["clipboard-read", "clipboard-write"]);
      await page.setViewportSize(viewport);
      await fixture(page, (route) => reply(route));
      await page.goto(`/?lang=${language}`);
      await submitWithEnter(page, question);
      await expect(page.locator(".results")).toHaveCount(1);
      await searchEnded(page, 1);
      await submitWithEnter(page, "CSV");
      await expect(page.locator(".message.user")).toHaveCount(2);
      const button = page.getByRole("button", { name: copy, exact: true });
      await expect(button).toHaveCount(1);
      const status = page.locator(
        '.message.user .copy-link [aria-live="polite"]',
      );
      await expect(status).toBeEmpty();
      const region = await status.elementHandle();
      await button.click();
      await expect(page.getByText(copied)).toBeVisible();
      expect(await region.evaluate((node) => node.textContent)).toBe(copied);
      const link = await page.evaluate(() => navigator.clipboard.readText());
      expect(link).toMatch(new RegExp(`^${baseURL}/#q=[^\\s]+$`));

      const other = await openElsewhere(browser, link, {
        locale: language,
        viewport,
      });
      await expect(box(other.page, language)).toBeEnabled();
      await expect(box(other.page, language)).toHaveValue(question);
      await expect(other.page).toHaveURL(`${baseURL}/`);
      expect(other.searches).toEqual([]);
      await other.context.close();
    });

for (const language of ["en", "zh-TW"] as const)
  test(`copy the committed search after a follow-up in ${language}`, async ({
    page,
    browser,
    context,
    baseURL,
  }) => {
    const { question, current, copyDraft, draft } = texts[language];
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await fixture(page, (route) => {
      const first = route.request().postDataJSON().version === 0;
      const result = results({
        applied_conditions: {
          ...conditions,
          place: "county:10002",
          time: {
            ...conditions.time!,
            start: first ? "2024-01-01" : "2022-01-01",
            end: first ? "2024-12-31" : "2022-12-31",
          },
          formats: { mode: "any", include: ["CSV"], exclude: ["PDF"] },
        },
      });
      result.state.topic = language === "en" ? "rain" : "雨量";
      return reply(route, result);
    });
    await page.goto(`/?lang=${language}`);
    await submitWithEnter(page, question);
    await expect(page.locator(".results")).toHaveCount(1);
    await searchEnded(page, 1);
    await submitWithEnter(page, "2022");
    await expect(page.locator(".message.assistant")).toHaveCount(2);
    await box(page, language).fill("Unsent");
    await page.getByRole("button", { name: current }).click();
    await expect(page.getByText(draft, { exact: true })).toBeVisible();
    await page.getByRole("button", { name: copyDraft }).click();
    await expect(page.getByText(texts[language].copied)).toBeVisible();
    const link = await page.evaluate(() => navigator.clipboard.readText());
    expect(link).toBe(baseURL + linkTo(draft));
    expect(await box(page, language).inputValue()).toBe("Unsent");
    const other = await openElsewhere(browser, link, {
      locale: language,
      viewport: { width: 390, height: 844 },
    });
    const input = box(other.page, language);
    await expect(input).toHaveValue(draft);
    await expect(input).toBeEditable();
    await input.fill(draft.replace("2022", "2023"));
    await expect(other.page).toHaveURL(`${baseURL}/`);
    expect(other.searches).toEqual([]);
    await other.context.close();
  });

test("the copy preview identifies the refused area", async ({ page }) => {
  await fixture(page, (route) => {
    const result = results({
      warnings: ["condition_filter_unavailable"],
      parsed_conditions: { ...conditions, place: "county:63000" },
    });
    result.state.place = "county:63000";
    return reply(route, result);
  });
  await page.goto("/?lang=en");
  await submitWithEnter(page, "rain");
  await page.getByRole("button", { name: "Copy current search" }).click();
  await expect(page.locator(".copy-preview p").first()).toHaveText(
    "River water quality, 2020–2025, CSV",
  );
  await expect(page.locator(".copy-preview")).toContainText(
    "Not applied: Taipei City.",
  );
});

test("a filter the question cannot carry is named before copying", async ({
  page,
}) => {
  await fixture(page, (route) => {
    const result = results({
      applied_conditions: {
        ...conditions,
        publisher: {
          mode: "any",
          include: ["Example"],
          exclude: [],
        },
      },
    });
    result.state.publisher = {
      mode: "any",
      include: ["Example"],
      exclude: [],
    };
    return reply(route, result);
  });
  await page.goto("/?lang=en");
  await submitWithEnter(page, "rain");
  await page.getByRole("button", { name: "Copy current search" }).click();
  await expect(page.locator(".copy-preview")).toContainText(
    /This question leaves out .*Example/,
  );
});

for (const [topic, why] of [
  ["", "There’s no question to copy."],
  ["水".repeat(500), "The question is too long to copy."],
])
  test(`a search that can’t be copied says so: ${why}`, async ({ page }) => {
    await fixture(page, (route) => {
      // A drawn area has no name that a question could carry.
      const place = "bbox:120.0000000,23.0000000,121.0000000,24.0000000";
      const drawn = { time: null, formats: null, place };
      const result = results({
        applied_conditions: topic ? conditions : drawn,
      });
      result.state.topic = topic;
      return reply(route, result);
    });
    await page.goto("/?lang=en");
    await submitWithEnter(page, "rain");
    await page.getByRole("button", { name: "Copy current search" }).click();
    await expect(page.getByText(why)).toBeVisible();
    await expect(page.locator(".copy-preview")).toHaveCount(0);
  });

test("the page shows the link if the browser refuses to copy it", async ({
  page,
  baseURL,
}) => {
  await page.addInitScript(() => {
    navigator.clipboard.writeText = () =>
      Promise.reject(new DOMException("refused", "NotAllowedError"));
  });
  await fixture(page, (route) => reply(route));
  await page.goto("/");
  await submitWithEnter(page, "河川水質");
  await page.getByRole("button", { name: "複製連結" }).click();
  const link = page.getByRole("textbox", { name: texts["zh-TW"].byHand });
  await expect(link).toBeFocused();
  await expect(link).toHaveValue(baseURL + linkTo("河川水質"));
  expect(
    await link.evaluate((field: HTMLInputElement) =>
      field.value.slice(field.selectionStart!, field.selectionEnd!),
    ),
  ).toBe(await link.inputValue());
});

for (const way of ["by itself", "by hand"] as const)
  test(`the question survives the check for browsers, started ${way}`, async ({
    page,
  }) => {
    const question = texts["zh-TW"].question;
    const calls: string[] = [];
    await page.route("**/verify*", (route) =>
      route.fulfill({
        status: 302,
        headers: { Location: "/", "Set-Cookie": "passed=yes; Path=/" },
      }),
    );
    await page.route("**/api/**", (route) => {
      calls.push(new URL(route.request().url()).pathname);
      return route.request().headers().cookie?.includes("passed=yes")
        ? sendAccess(route, anonymousAccess)
        : route.fulfill({
            status: 403,
            json: {
              error: {
                code: "challenge_required",
                verification_path: "/verify",
              },
            },
          });
    });
    if (way === "by hand")
      // The page goes to the check by itself only once in ten minutes.
      await page.addInitScript(() => {
        sessionStorage.setItem(
          "depositar.verification.redirectedAt",
          String(Date.now()),
        );
      });
    await page.goto(linkTo(question));
    if (way === "by hand") {
      await expect(box(page)).toHaveValue(question);
      await page.getByRole("button", { name: "重新驗證" }).click();
    }
    await composerReady(page);
    await expect(box(page)).toHaveValue(question);
    await expect(page).toHaveURL(/\/$/);
    expect(calls).toEqual(["/api/access", "/api/access"]);
  });

test("a search template fills the box without sending a question", async ({
  page,
}) => {
  const query = "「河川」 + # %";
  const turns: string[] = [];
  await fixture(page, (route) => {
    turns.push(route.request().url());
    return reply(route);
  });
  await page.goto("/#q=" + encodeURIComponent(query));
  await expect(page.locator('link[rel="search"]')).toHaveAttribute(
    "href",
    "/opensearch.xml",
  );
  await expect(box(page)).toHaveValue(query);
  await expect(page).toHaveURL(/\/$/);
  expect(turns).toEqual([]);
});

test("a link fills in at most what a search may have, and only as text", async ({
  page,
}) => {
  const markup = `<img src=x onerror="document.title='run'">`;
  await fixture(page, (route) => reply(route));
  await page.goto(linkTo(markup + "水".repeat(600)));
  await expect(box(page)).toHaveValue(
    markup + "水".repeat(512 - markup.length),
  );
  await expect(page.locator("#query-length-error")).toHaveCount(0);
  await expect(page.locator("img[src=x]")).toHaveCount(0);
  await expect(page).not.toHaveTitle("run");
});

test("a link keeps only whole characters within 512 code points", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  for (const end of ["禰\u{E0100}", "e\u0301", "🇹🇼", "👩‍🔬"]) {
    const prefix = "𠮷".repeat(511);
    await page.goto(linkTo(prefix + end));
    await expect(box(page)).toHaveValue(prefix);
    const fits = "水".repeat(512 - Array.from(end).length) + end;
    await page.goto(linkTo(fits + "質"));
    await expect(box(page)).toHaveValue(fits);
  }
});

test("a link that is opened in a tab with a search fills the box there", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=zh-TW");
  await submitWithEnter(page, "河川水質");
  await expect(page.locator(".results")).toHaveCount(1);
  await page.evaluate((address) => {
    location.hash = address.slice(1);
  }, linkTo("宜蘭的空氣品質"));
  await expect(box(page)).toHaveValue("宜蘭的空氣品質");
  await expect(page).toHaveURL(/\/\?lang=zh-TW$/);
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(page.locator(".message.user")).toHaveCount(1);
});

test("a same-tab link keeps the follow-up behind the switch", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await ask(page, "River flow");
  const input = box(page, "en");
  await input.fill("Only gauges");
  await page.evaluate((address) => {
    location.hash = address.slice(1);
  }, linkTo("Lake levels"));
  await expect(input).toHaveValue("Lake levels");
  await expect(page).toHaveURL(/\/\?lang=en$/);
  const draft = page.getByRole("button", { name: /Edit draft/ });
  await expect(draft).toContainText("Only gauges");
  await page.evaluate((address) => {
    location.hash = address.slice(1);
  }, linkTo("Rainfall"));
  await expect(input).toHaveValue("Rainfall");
  await expect(draft).toContainText("Only gauges");
  await draft.click();
  await expect(input).toHaveValue("Only gauges");
  await expect(
    page.getByRole("button", { name: /Edit previous question/ }),
  ).toContainText("Rainfall");
  await expect(page.locator(".message.user")).toHaveCount(1);
});

test("a second link keeps the edited first link behind the switch", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  const input = box(page, "en");
  await input.fill("Old draft");
  await page.evaluate((address) => {
    location.hash = address.slice(1);
  }, linkTo("Lake levels"));
  await expect(input).toHaveValue("Lake levels");
  await input.fill("Lake levels in May");
  await page.evaluate((address) => {
    location.hash = address.slice(1);
  }, linkTo("Rainfall"));
  await expect(input).toHaveValue("Rainfall");
  await page.getByRole("button", { name: /Edit draft/ }).click();
  await expect(input).toHaveValue("Lake levels in May");
});

test("a shared question opened during a turn stays editable after its reply", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  const queries: string[] = [];
  await fixture(page, async (route) => {
    queries.push(route.request().postDataJSON().query);
    await gate.promise;
    return reply(route);
  });
  await page.goto("/?lang=en");
  await submitWithEnter(page, "Rivers");
  await expect(page.locator(".search-progress")).toBeVisible();
  const input = box(page, "en");
  await page.evaluate((address) => {
    location.hash = address.slice(1);
  }, linkTo("Lake levels"));
  await expect(input).toHaveValue("Lake levels");
  await input.fill("Lake levels in 2024");
  gate.resolve();
  await expect(page.locator(".results")).toBeVisible();
  await expect(input).toHaveValue("Lake levels in 2024");
  await expect(input).toBeFocused();
  expect(queries).toEqual(["Rivers"]);
});
