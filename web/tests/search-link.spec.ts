import type { Browser, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { SearchMessage } from "../src/search/messages";
import { linkToSearch, takeLinkedQuestion } from "../src/search/question-link";
import { questionForSearch } from "../src/search/question-texts";
import { searchLink } from "../src/search/search-link";
import { anonymousAccess, privateAccess } from "./access-fixture";
import {
  ask,
  composerReady,
  openDownloads,
  searchEnded,
  submitWithEnter,
} from "./ask";
import {
  conditions,
  fixture,
  reply,
  results,
  sampleCards,
} from "./english-fixture";
import { sendAccess, sendOverview } from "./fixture-replies";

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

test("a site without a language model links to the typed words", () => {
  const typed: SearchMessage = {
    id: "1",
    role: "assistant",
    text: "",
    question: "rain",
  };
  const found = results({ applied_conditions: null });
  const link = (message: SearchMessage, result = found) =>
    searchLink(message, result, true);
  expect(link(typed)).toMatchObject({ text: "rain", leftOut: [] });
  expect(link(typed, results())?.leftOut).toHaveLength(2);
  expect(link({ ...typed, question: "suicide rates" })).toBeUndefined();
  expect(link({ ...typed, question: undefined })).toBeUndefined();
  // Of a pasted citation, the site searches for the ID alone.
  const id = "11111111-1111-4111-8111-111111111111";
  const address = "https://example.org/dataset/water";
  const fields = { id, type: "dataset", title: "Water", URL: address };
  const question = JSON.stringify([{ ...fields, note: "Read again" }]);
  expect(link({ ...typed, question })?.text).toBe(id);
});

test("a search that failed in part links to the typed words", () => {
  const message: SearchMessage = {
    id: "1",
    role: "assistant",
    text: "",
    question: "rain in 2024",
  };
  const degraded = { ...results(), status: "degraded" } as const;
  expect(searchLink(message, degraded)).toMatchObject({
    text: "rain in 2024",
    leftOut: [],
  });
  const edited = { ...message, editedFilters: true };
  const link = searchLink(edited, degraded);
  expect(link?.text).toBeTruthy();
  expect(link?.leftOut).not.toEqual([]);
});

const texts = {
  "zh-TW": {
    question: "宜蘭 2024 年的水質 & 空氣（100%）#1 + C++？",
    input: "搜尋或追問",
    copy: "複製搜尋連結",
    topic: "雨量（100%）#1 + C++",
    draft: "雨量（100%）#1 + C++，只限宜蘭縣，2022 年，CSV，不含 PDF",
    copied: (text: string) => `已複製「${text}」的搜尋連結。`,
    byHand: "無法自動複製，請自行複製這個連結：",
  },
  en: {
    question: "Water quality in Yilan & “PM2.5”, 50% + more #1?",
    input: "Search or ask a follow-up",
    copy: "Copy link to this search",
    topic: "rain & “PM2.5”, 50% + #1",
    draft:
      "rain & “PM2.5”, 50% + #1, only in Yilan County, 2022, CSV, excluding PDF",
    copied: (text: string) => `Copied a link to “${text}”.`,
    byHand: "Copying didn’t work. Please copy this link yourself:",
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

/** Copy the link of the latest list, and return it with what the page says. */
async function copyLink(page: Page, language: Language = "zh-TW") {
  const menu = await openDownloads(page);
  const outcome = menu.locator('[aria-live="polite"]');
  await expect(outcome).toBeEmpty();
  const region = (await outcome.elementHandle())!;
  await menu.getByRole("button", { name: texts[language].copy }).press("Enter");
  await expect(outcome).not.toBeEmpty();
  // A screen reader hears a change only inside the same live region.
  const said = await region.evaluate((node) => node.textContent);
  const link = await page.evaluate(() => navigator.clipboard.readText());
  return { said, link };
}

for (const [language, viewport] of [
  ["zh-TW", { width: 1280, height: 800 }],
  ["zh-TW", { width: 390, height: 844 }],
  ["en", { width: 1280, height: 800 }],
  ["en", { width: 390, height: 844 }],
] as const)
  test(`a copied link brings the search as it is now: ${language}, ${viewport.width} px`, async ({
    page,
    context,
    browser,
    baseURL,
  }) => {
    const { question, topic, draft, copied } = texts[language];
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.setViewportSize(viewport);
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
      result.state.topic = topic;
      return reply(route, result);
    });
    await page.goto(`/?lang=${language}`);
    await submitWithEnter(page, question);
    await searchEnded(page, 1);
    await submitWithEnter(page, "2022");
    await searchEnded(page, 2);
    await box(page, language).fill("Unsent");
    const { said, link } = await copyLink(page, language);
    expect(said).toBe(copied(draft));
    expect(link).toBe(baseURL + linkTo(draft));
    expect(await box(page, language).inputValue()).toBe("Unsent");

    const other = await openElsewhere(browser, link, {
      locale: language,
      viewport,
    });
    const input = box(other.page, language);
    await expect(input).toHaveValue(draft);
    await expect(input).toBeEditable();
    await input.fill(draft.replace("2022", "2023"));
    await expect(other.page).toHaveURL(`${baseURL}/`);
    expect(other.searches).toEqual([]);
    await other.context.close();
  });

for (const [kind, name] of [
  ["a refused area", "Taipei City"],
  ["a filter without words", "Example"],
])
  test(`the page names ${kind} that the link leaves out`, async ({
    page,
    context,
  }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await fixture(page, (route) => {
      const publisher = {
        mode: "any" as const,
        include: ["Example"],
        exclude: [],
      };
      const refused = name === "Taipei City";
      const result = refused
        ? results({
            warnings: ["condition_filter_unavailable"],
            parsed_conditions: { ...conditions, place: "county:63000" },
          })
        : results({ applied_conditions: { ...conditions, publisher } });
      if (refused) result.state.place = "county:63000";
      return reply(route, result);
    });
    await page.goto("/?lang=en");
    await submitWithEnter(page, "rain");
    await searchEnded(page, 1);
    const { said } = await copyLink(page, "en");
    expect(said).toMatch(
      new RegExp(`“River water quality, 2020–2025, CSV”, without .*${name}`),
    );
  });

for (const [topic, why] of [
  ["", "This search can’t be put into a link."],
  ["水".repeat(500), "This search is too long for a link."],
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
    const menu = await openDownloads(page);
    const copy = menu.getByRole("button", { name: texts.en.copy });
    await expect(copy).toBeDisabled();
    await expect(copy).toHaveAccessibleDescription(why);
  });

test("the page shows the link if the browser refuses to copy it", async ({
  page,
  baseURL,
}) => {
  await page.addInitScript(() => {
    navigator.clipboard.writeText = () =>
      Promise.reject(new DOMException("refused", "NotAllowedError"));
  });
  const publisher = { mode: "any" as const, include: ["Example"], exclude: [] };
  await fixture(page, (route) =>
    reply(route, results({ applied_conditions: { ...conditions, publisher } })),
  );
  await page.goto("/");
  await submitWithEnter(page, "河川水質");
  const menu = await openDownloads(page);
  await menu.getByRole("button", { name: texts["zh-TW"].copy }).press("Enter");
  await expect(menu.getByText("這個問題沒有寫出")).toContainText("Example");
  const link = page.getByRole("textbox", { name: texts["zh-TW"].byHand });
  await expect(link).toBeFocused();
  await expect(link).toHaveValue(
    baseURL + linkTo("River water quality，2020～2025 年，CSV"),
  );
  expect(
    await link.evaluate((field: HTMLInputElement) =>
      field.value.slice(field.selectionStart!, field.selectionEnd!),
    ),
  ).toBe(await link.inputValue());
});

test("a late answer to one copy says nothing about the next", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const first = Promise.withResolvers<undefined>();
    let isFirst = true;
    navigator.clipboard.writeText = () => {
      if (!isFirst)
        return Promise.reject(new DOMException("refused", "NotAllowedError"));
      isFirst = false;
      return first.promise;
    };
    addEventListener("copy-ends", () => {
      first.resolve(undefined);
    });
  });
  await fixture(page, (route) =>
    reply(route, results({ cards: sampleCards(2) })),
  );
  await page.route("**/api/overview", (route) =>
    sendOverview(route, {
      version: 1,
      overview: {
        status: "ok",
        sentences: [{ text: "Rivers.", sources: [1] }],
      },
    }),
  );
  await page.goto("/?lang=en");
  await submitWithEnter(page, "rain");
  await expect(page.locator(".overview")).toContainText("Rivers.");
  const menu = await openDownloads(page);
  await menu.getByRole("button", { name: texts.en.copy }).press("Enter");
  await menu.getByRole("button", { name: "Copy summary" }).press("Enter");
  const byHand = menu.getByRole("textbox");
  await expect(byHand).toHaveValue(/Rivers/);
  await page.evaluate(() => dispatchEvent(new Event("copy-ends")));
  await expect(byHand).toHaveValue(/Rivers/);
  await expect(menu.locator('[aria-live="polite"]')).toBeEmpty();
});

test("the menu on a line of its own stays on a narrow phone", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 844 });
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await submitWithEnter(page, "Rivers");
  const menu = await openDownloads(page);
  const count = await page.locator(".result-total").boundingBox();
  const button = await page.locator(".result-export > summary").boundingBox();
  expect(button!.y).toBeGreaterThanOrEqual(count!.y + count!.height);
  const { x, width } = (await menu.boundingBox())!;
  expect(x).toBeGreaterThanOrEqual(0);
  expect(x + width).toBeLessThanOrEqual(320);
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

test("the copy notice keeps the question as English loads", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const english = Promise.withResolvers<void>();
  await page.route(/\/locale-en[.-]/, async (route) => {
    await english.promise;
    await route.continue();
  });
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=zh-TW");
  await ask(page, "河川水質");
  await page.locator(".locale-toggle").click();
  const { link } = await copyLink(page);
  const question = new URLSearchParams(new URL(link).hash.slice(1)).get("q");
  english.resolve();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(page.locator(".menu-outcome")).toHaveText(
    texts.en.copied(question!),
  );
});
