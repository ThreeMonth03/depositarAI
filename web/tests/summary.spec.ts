import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import {
  getLocale,
  getMessages,
  getSiteAddress,
  setLocale,
} from "../src/locale";
import { summaryText } from "../src/search/export";
import { pauseClock } from "./access-fixture";
import {
  ask,
  newSearch,
  openDownloads,
  searchEnded,
  stopScrollAnchoring,
  submit,
  summaryNews,
} from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";
import { sendOverview, sendTurn } from "./fixture-replies";
import { observeLateReply } from "./late-reply";

function overview(page: Page) {
  return page.getByRole("region", { name: "AI 摘要" });
}

for (const outcome of ["ready", "failed"]) {
  test(`uncertain card at 320 px when the summary is ${outcome}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    const cards = sampleCards(5);
    for (const index of [0, 1, 3, 4])
      cards[index].presentation = {
        duplicate_key: (index < 2 ? "a" : "b").repeat(64),
      };
    for (const index of [3, 4]) {
      cards[index].condition_status = "unknown";
      cards[index].condition_parts.time = "unknown";
    }
    await fixture(page, (route) =>
      reply(route, results({ cards, relevant_count: 5 })),
    );
    const held = Promise.withResolvers<void>();
    await page.route("**/api/overview", async (route) => {
      await held.promise;
      if (outcome === "ready") {
        await route.fallback();
        return;
      }
      await sendOverview(route, {
        version: 1,
        overview: { status: "none", sentences: [] },
      });
    });
    await page.goto("/?lang=en");
    await search(page);
    const panel = page.getByRole("region", { name: "AI summary" });
    try {
      await expect(panel.locator(".overview-status")).toHaveText(
        "Summarizing relevant datasets…",
      );
      await expect(summaryNews(page)).toBeEmpty();
      await expect(page.locator(".result-card").nth(3)).toBeHidden();
      const card = page.locator(".result-card").first();
      const position = () =>
        card.evaluate((element) => ({
          top: element.getBoundingClientRect().top,
          scroll: window.scrollY,
          width: document.documentElement.scrollWidth,
          height: document
            .querySelector('[aria-label="AI summary"]')!
            .getBoundingClientRect().height,
        }));
      await page.evaluate(() => document.fonts.ready);
      if (outcome === "failed") {
        // A missing summary gives its space back. Test the page's own
        // correction with the browser's scroll anchoring switched off.
        await stopScrollAnchoring(page);
        await card.evaluate((element) =>
          element.scrollIntoView({ block: "start" }),
        );
        await expect(panel).not.toBeInViewport();
      } else {
        // The place of a short summary shrinks when the pointer leaves the list.
        await page.locator(".result-note").hover();
      }
      const before = await position();
      expect(before.width).toBe(320);
      held.resolve();
      await expect(summaryNews(page)).toHaveText(
        outcome === "ready"
          ? "AI summary is ready."
          : "No summary was written for this search.",
      );
      const after = await position();
      expect(Math.abs(after.top - before.top)).toBeLessThan(1);
      if (outcome === "ready") {
        expect(after).toEqual({ ...before, top: after.top });
      } else {
        expect(after.height).toBeLessThan(before.height);
        expect(after.scroll).toBeLessThan(before.scroll);
      }
    } finally {
      held.resolve();
    }
  });
}

test("a summary announces each wait once and stops for a new search", async ({
  page,
}) => {
  await pauseClock(page);
  const pending = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  const retries = [
    Promise.withResolvers<void>(),
    Promise.withResolvers<void>(),
  ];
  let attempts = 0;
  await fixture(page, async (route) => {
    if (route.request().postDataJSON().version) {
      pending.resolve();
      await release.promise;
    }
    await reply(route);
  });
  await page.route("**/api/overview", async (route) => {
    if (route.request().postDataJSON().manual)
      await retries[attempts++].promise;
    await route.fulfill({
      status: 429,
      headers: { "Retry-After": "60" },
      json: { error: { code: "rate_limited" } },
    });
  });
  await page.goto("/?lang=en");
  await submit(page, "Water");
  const panel = page.getByRole("region", { name: "AI summary" });
  const retry = panel.getByRole("button", { name: "Try again" });
  const live = panel.locator('.overview-status [aria-live="polite"]');
  const ready = "You can try the AI summary again now.";
  try {
    await panel.evaluate((node, message) => {
      let count = 0;
      let previous = "";
      const observer = new MutationObserver(() => {
        const region = node.querySelector(".overview-status [aria-live]");
        const current = region?.textContent ?? "";
        if (current === message && previous !== message)
          node.setAttribute("data-announcements", String(++count));
        previous = current;
      });
      observer.observe(node, {
        subtree: true,
        childList: true,
        characterData: true,
      });
    }, ready);
    for (let wait = 0; wait < 2; wait++) {
      await expect(retry).toBeDisabled();
      await expect(live).toBeEmpty();
      await page.clock.fastForward(60_000);
      await expect(live).toHaveText(ready);
      await page.clock.runFor(1000);
      if (wait === 0) {
        const toggle = page.locator(".locale-toggle");
        await toggle.click();
        await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
        await toggle.click();
        await expect(page.locator("html")).toHaveAttribute("lang", "en");
      }
      await expect(panel).toHaveAttribute(
        "data-announcements",
        String(wait + 1),
      );
      await retry.press("Enter");
      await expect(live).toHaveCount(0);
      retries[wait].resolve();
    }
    await expect(retry).toBeDisabled();
    await submit(page, "Rain");
    await pending.promise;
    await expect(page.locator(".search-progress")).toBeVisible();
    await page.clock.fastForward(60_000);
    await expect(retry).toBeEnabled();
    await expect(panel).not.toContainText(ready);
    await expect(panel).toHaveAttribute("data-announcements", "2");
  } finally {
    for (const retrying of retries) retrying.resolve();
    release.resolve();
  }
});

test("the copied sources use full ranks once and only safe URLs", () => {
  const cards = sampleCards(6);
  cards[0].url = "javascript:void(0)";
  cards[5].url = getSiteAddress() + "/dataset/river";
  const sentences = [
    { text: "Rivers. ", sources: [1, 6] },
    { text: "Stations.", sources: [6] },
  ];
  expect(summaryText(sentences, cards)).toBe(
    [
      "Rivers. [1] [6]",
      "Stations. [6]",
      "",
      "[1] 河川水質監測紀錄",
      "[6] Water quality station 6",
      cards[5].url,
      "",
      getMessages().overviewNote,
    ].join("\n"),
  );
});

test("a copied source needs a dataset page at the start of its URL", () => {
  const cards = sampleCards(1);
  cards[0].url =
    "https://example.test/?next=" + getSiteAddress() + "/dataset/a";
  const copied = summaryText([{ text: "Rivers.", sources: [1] }], cards);
  expect(copied).not.toContain(cards[0].url);
  expect(copied).toContain(cards[0].title);
});

test("blank source titles and the warning follow the page language", async () => {
  const previous = getLocale();
  const cards = sampleCards(2);
  cards[0].title = " \t ";
  cards[0].url = "javascript:void(0)";
  cards[1].title = " ";
  cards[1].url = getSiteAddress() + "/dataset/river";
  try {
    for (const locale of ["en", "zh-TW"] as const) {
      await setLocale(locale);
      const m = getMessages();
      const copied = summaryText([{ text: "Rivers.", sources: [1, 2] }], cards);
      expect(copied).toContain("[1] " + m.untitledDataset);
      expect(copied).toContain("[2] " + m.viewDataset);
      expect(copied.endsWith(m.overviewNote)).toBe(true);
    }
  } finally {
    await setLocale(previous);
  }
});

test("a late link copy cannot hide a refused summary", async ({ page }) => {
  await page.addInitScript(() => {
    const first = Promise.withResolvers<void>();
    navigator.clipboard.writeText = (text) =>
      text.includes("#q=") ? first.promise : Promise.reject(new Error());
    document.addEventListener("release-copy", () => first.resolve());
  });
  await fixture(page, (route) => reply(route, results()));
  await page.goto("/?lang=en");
  await search(page);
  await expect(page.locator(".overview-cite")).toHaveCount(1);
  const menu = await openDownloads(page);
  await menu.getByRole("button", { name: "Copy link to this search" }).click();
  await menu.getByRole("button", { name: "Copy summary and sources" }).click();
  const field = menu.getByRole("textbox");
  await expect(field).toBeVisible();
  await page.evaluate(async () => {
    document.dispatchEvent(new Event("release-copy"));
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
  });
  await expect(field).toHaveValue(/water quality/u);
});

for (const refused of [false, true]) {
  test(`copy keeps the answer language and rank (refused ${refused})`, async ({
    page,
  }) => {
    await page.addInitScript((deny) => {
      navigator.clipboard.writeText = async (text) => {
        if (deny) throw new DOMException("refused", "NotAllowedError");
        document.body.dataset.copied = text;
      };
    }, refused);
    const cards = sampleCards(6);
    cards[1].presentation = cards[5].presentation = {
      duplicate_key: "a".repeat(64),
    };
    cards[5].url = getSiteAddress() + "/dataset/six";
    await fixture(page, (route) =>
      reply(route, results({ cards, relevant_count: 6 })),
    );
    await page.route("**/api/overview", (route) =>
      sendOverview(route, {
        version: 1,
        overview: {
          status: "ok",
          sentences: [
            { text: "Rivers.", sources: [6] },
            { text: "Stations.", sources: [6] },
          ],
        },
      }),
    );
    await page.goto("/?lang=en");
    await search(page, "My private question");
    await expect(page.locator(".overview-cite")).toHaveCount(2);
    await expect(
      page.locator(".result-card details .result-card"),
    ).toBeHidden();
    await page.locator(".locale-toggle").click();
    await expect(overview(page)).toBeVisible();
    const menu = await openDownloads(page);
    await menu.getByRole("button", { name: "複製摘要與來源" }).press("Enter");
    const expected = [
      "Rivers. [6]",
      "Stations. [6]",
      "",
      "[6] Water quality station 6",
      cards[5].url,
      "",
      "由 AI 撰寫，可能有誤，請核對原始資料。",
    ].join("\n");
    if (refused) {
      const field = menu.getByRole("textbox", {
        name: "無法自動複製，請自行選取摘要並複製。",
      });
      await expect(field).toBeFocused();
      await expect(field).toHaveValue(expected);
      expect(
        await field.evaluate((node: HTMLTextAreaElement) =>
          node.value.slice(node.selectionStart, node.selectionEnd),
        ),
      ).toBe(expected);
    } else {
      await expect(page.locator("body")).toHaveAttribute(
        "data-copied",
        expected,
      );
      await expect(menu.locator("[aria-live]")).toHaveText(
        "已複製摘要與來源。",
      );
    }
  });
}

test("the second citation of a card resumes Tab at the next source", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  await page.route("**/api/overview", (route) =>
    sendOverview(route, {
      version: 1,
      overview: {
        status: "ok",
        sentences: [
          { text: "Rivers.", sources: [1] },
          { text: "Stations.", sources: [1, 2] },
        ],
      },
    }),
  );
  await page.goto("/?lang=en");
  await search(page);
  const links = page.locator(".overview-cite");
  await expect(links).toHaveCount(3);
  const first = links.first();
  const second = links.nth(1);
  const card = page.locator(".result-card").first();
  const back = card.getByRole("link", { name: "Back to AI summary" });
  await expect(back).toHaveCount(0);
  await first.press("Enter");
  await expect(card).toBeFocused();
  await expect(back).toHaveAttribute(
    "href",
    "#" + (await first.getAttribute("id")),
  );
  await page.goBack();
  await second.press("Enter");
  await expect(card).toBeFocused();
  const id = await second.getAttribute("id");
  expect(id).toBeTruthy();
  expect(id).not.toBe(await first.getAttribute("id"));
  await expect(back).toHaveAttribute("href", "#" + id);
  await back.press("Enter");
  await expect(second).toBeFocused();
  await expect(page).toHaveURL(new RegExp("#" + id + "$"));
  await page.keyboard.press("Tab");
  await expect(links.nth(2)).toBeFocused();
  await page.goBack();
  await expect(page).toHaveURL(/#result-/);
});

for (const manual of [false, true]) {
  test(`an extended search keeps the lookup through reload (${manual})`, async ({
    page,
  }) => {
    const result = results();
    const trace = {
      enabled: false,
      shared_search_id: null,
      consent_version: "search-trace-v4",
      retention_days: 3,
      capture_status: "disabled",
      deletion_status: "none",
    } as const;
    const turn = {
      version: 1,
      context_used: { reference_date: "2026-12-25", timezone: "UTC" },
      result,
      search_versions: [1],
      trace,
    };
    const granted = Promise.withResolvers<void>();
    const hold = Promise.withResolvers<void>();
    const time = new Date("2026-10-16T12:00:00Z");
    await pauseClock(page, time);
    await fixture(page, (route) =>
      sendTurn(route, turn, { "X-Search-Summary": "manual" }),
    );
    await page.route("**/api/session", async (route) => {
      const request = route.request();
      if (request.method() === "POST")
        return route.fulfill({
          json: {
            token: "reading",
            version: 0,
            extensions: 0,
            expires_in: 1800,
            max_turns: 20,
          },
        });
      if (request.method() === "PATCH") {
        granted.resolve();
        if (manual) await hold.promise;
        return route.fulfill({
          json: { extension: { extensions: 1, expires_in: 1801 } },
        });
      }
      if (request.headers()["x-search-turn"])
        return sendTurn(route, turn, { "X-Search-Summary": "manual" });
      return route.fulfill({
        json: {
          trace,
          resume: {
            extensions: 1,
            version: 1,
            expires_in: 1501,
            max_turns: 20,
            searches: [{ version: 1, state: result.state }],
          },
        },
      });
    });
    await page.goto("/?lang=en");
    await search(page);
    await searchEnded(page, 1);
    await page.clock.fastForward(1799_000);
    const warning = page.locator(".result-expiry");
    await warning.getByRole("button").click();
    await granted.promise;
    const readHandle = () =>
      page.evaluate(() => sessionStorage.getItem("depositar.search"));
    if (!manual) {
      await expect(warning).toBeHidden();
      await expect
        .poll(async () => Number((await readHandle())?.split(":")[0]))
        .toBeGreaterThan(time.getTime() + 3000_000);
    }
    expect(await readHandle()).toMatch(/:offered$/);
    await page.clock.fastForward(manual ? 2000 : 300_000);
    try {
      await page.reload();
      await expect(page.locator(".result-card")).toHaveCount(5);
      await expect(warning).toBeHidden();
    } finally {
      hold.resolve();
    }
  });

  test(`reload keeps cards after acceptance (manual ${manual})`, async ({
    page,
  }) => {
    const result = results();
    const headers = manual ? { "X-Search-Summary": "manual" } : undefined;
    const turn = {
      version: 1,
      context_used: { reference_date: "2026-12-25", timezone: "UTC" },
      result,
      search_versions: [1],
    };
    const trace = {
      enabled: false,
      shared_search_id: null,
      consent_version: "search-trace-v4",
      retention_days: 3,
      capture_status: "disabled",
      deletion_status: "none",
    } as const;
    const calls: number[] = [];
    const lookups: string[] = [];
    const accepted = Promise.withResolvers<void>();
    const held = Promise.withResolvers<void>();
    await fixture(page, (route) => sendTurn(route, turn, headers));
    await page.route("**/api/session", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      const lookup = route.request().headers()["x-search-turn"];
      if (lookup) {
        lookups.push(lookup);
        return sendTurn(route, { ...turn, trace }, headers);
      }
      return route.fulfill({
        json: {
          trace,
          resume: {
            version: 1,
            expires_in: 1700,
            max_turns: 20,
            searches: [{ version: 1, state: result.state }],
          },
        },
      });
    });
    await page.route("**/api/overview", async (route) => {
      const { version } = route.request().postDataJSON();
      if (calls.length) {
        await route.fulfill({
          status: 409,
          json: { error: { code: "overview_unavailable" } },
        });
        return;
      }
      calls.push(version);
      accepted.resolve();
      await held.promise;
      await route.abort();
    });
    await page.goto("/?lang=en");
    await search(page);
    if (manual)
      await page.getByRole("button", { name: "Generate AI summary" }).click();
    try {
      await accepted.promise;
      await expect(page.locator(".overview-status")).toBeVisible();
      await page.reload();
      held.resolve();
      await expect(page.locator(".result-card")).toHaveCount(5);
      await expect(page.locator(".result-card").first()).toContainText(
        "河川水質監測紀錄",
      );
      await expect(page.locator(".overview-status")).toHaveText(
        "The AI summary was lost when you reloaded the page.",
      );
      await expect(page.locator(".overview-retry")).toHaveCount(0);
      expect(lookups).toEqual([expect.stringMatching(/^0:[a-f0-9]{32}$/)]);
      expect(calls).toEqual([1]);
      expect(
        await page.evaluate(() => sessionStorage.getItem("depositar.search")),
      ).toBeNull();
    } finally {
      held.resolve();
    }
  });
}

async function checkSource(
  page: Page,
  list: Locator,
  title: string,
  locale: string,
  version: number,
  session: number,
) {
  const link = list.locator(".overview-cite");
  const sentence = list.locator(".overview-text > span");
  await expect(sentence).toHaveAttribute("lang", locale);
  await expect(sentence).toContainText(title);
  await expect(link).toHaveText("[1]");
  await expect(link).toHaveAccessibleName(new RegExp(title));
  const card = list.locator(".result-card").first();
  await expect(link).toHaveAttribute(
    "href",
    "#" + (await card.getAttribute("id")),
  );
  await link.press("Enter");
  await expect(card).toBeFocused();
  await expect(card.locator(".card-title")).toContainText(title);
  for (const [index, action] of ["helpful", "not_helpful"].entries()) {
    const vote = page.waitForRequest("**/api/interactions");
    const button = list.locator(".answer-feedback button").nth(index);
    await button.press("Enter");
    const request = await vote;
    expect(request.headers().authorization).toBe(`Bearer session-${session}`);
    expect(request.postDataJSON()).toMatchObject({ action, version });
    await expect(button).toHaveAttribute("aria-pressed", "true");
  }
}

for (const order of ["before", "after", "reset"]) {
  test(`late source 1 stays with its own turn and vote (${order})`, async ({
    page,
  }) => {
    const a = Promise.withResolvers<void>();
    const b = Promise.withResolvers<void>();
    const read = await observeLateReply(page, "POST", "/api/overview");
    let session = 0;
    const title = (version: number) =>
      session === 2 ? "Estuary" : version === 1 ? "River" : "Lake";
    await fixture(page, async (route) => {
      const version = route.request().postDataJSON().version + 1;
      const cards = sampleCards(1);
      cards[0].title = title(version);
      if (version === 2) await b.promise;
      await reply(route, results({ cards, relevant_count: 1 }));
    });
    await page.route("**/api/session", (route) =>
      route.request().method() === "DELETE"
        ? route.fulfill({ status: 204 })
        : route.fulfill({
            json: {
              token: `session-${++session}`,
              version: 0,
              expires_in: 1800,
              max_turns: 20,
            },
          }),
    );
    await page.route("**/api/overview", async (route) => {
      const { version, locale } = route.request().postDataJSON();
      const name = title(version);
      expect(locale).toBe(name === "River" ? "en" : "zh-TW");
      if (name === "River") await a.promise;
      await sendOverview(route, {
        version,
        overview: {
          status: "ok",
          sentences: [{ text: name + ".", sources: [1] }],
        },
      });
    });
    await page.goto("/?lang=en");
    const first = page.waitForRequest("**/api/overview");
    await search(page, "River");
    await first;
    await page.locator(".locale-toggle").click();
    await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
    const sent = page.waitForRequest("**/api/turn");
    await submit(page, "Lake");
    await sent;
    const lists = page.locator(".results");
    try {
      if (order === "before") {
        a.resolve();
        await expect(lists.first().locator(".overview-text")).toContainText(
          "River",
        );
      }
      b.resolve();
      await expect(lists.last().locator(".overview-text")).toContainText(
        "Lake",
      );
      if (order === "reset") {
        await newSearch(page).click();
        await expect(lists).toHaveCount(0);
        await ask(page, "Estuary");
        await expect(lists.locator(".overview-text")).toContainText("Estuary");
        a.resolve();
        await read();
        await expect(lists).toHaveCount(1);
        await checkSource(page, lists, "Estuary", "zh-TW", 1, 2);
        return;
      }
      await page.locator(".previous-results > summary").click();
      a.resolve();
      await read();
      await checkSource(page, lists.first(), "River", "en", 1, 1);
      await checkSource(page, lists.last(), "Lake", "zh-TW", 2, 1);
    } finally {
      a.resolve();
      b.resolve();
    }
  });
}
