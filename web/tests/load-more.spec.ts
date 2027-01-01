import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Card } from "../src/api/endpoints";
import { ApiError } from "../src/api/errors";
import limits from "../src/generated/limits";
import {
  newAttempt,
  newSubmission,
  retryFor,
  returnsToBox,
} from "../src/search/attempt";
import { repeatResult, selectTurns } from "../src/search/turn-views";
import { activeAlert, pauseClock, privateAccess } from "./access-fixture";
import {
  ask,
  composerReady,
  openRest,
  pressEnter,
  submitWithEnter,
  summaryNews,
} from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  turnBody,
} from "./english-fixture";
import { sendTurn, serveAccess } from "./fixture-replies";
import { status } from "./trace-fixture";

test("a retry keeps the limit chosen before the map changed", () => {
  const edit = {
    op: "add",
    value: { group: "place", area: "county:63000" },
  } as const;
  const map = newAttempt("water", [], { edit });
  expect(map.topK).toBe(20);
  const first = newAttempt("water", [], {});
  const retry = retryFor(
    [],
    { ...first, id: "1", traceGeneration: 0, session: null },
    new Error("lost"),
  );
  const selected = newAttempt("water", [], { retry: retry!.query, edit });
  expect(selected.topK).toBe(10);
});

test("a retry before the first POST still names its agent", () => {
  const retry = { text: "3 feet", topK: 10, agent: "units" };
  const next = newAttempt(retry.text, [], { retry });
  expect(next.agent).toBe("units");
});

test("restoring a search uses its own map area for the result limit", () => {
  const state = results().state;
  const mapped = { ...state, place: "county:63000" };
  const edit = { op: "restore", version: 1 } as const;
  const choose = (earlier: typeof state, current: typeof state) =>
    newAttempt(
      "Restore",
      [
        {
          id: "1",
          role: "assistant",
          text: "",
          searchVersion: 1,
          savedSearch: { version: 1, state: earlier },
        },
        {
          id: "2",
          role: "assistant",
          text: "",
          result: { ...results(), state: current },
        },
      ],
      { edit },
    ).topK;
  expect(choose(mapped, state)).toBe(20);
  expect(choose(state, mapped)).toBe(10);
});

test("a follow-up after a reload keeps the result limit of the map", () => {
  const savedSearch = {
    version: 1,
    state: { ...results().state, place: "county:63000" },
  };
  const loaded = { id: "1", role: "assistant" as const, text: "", savedSearch };
  expect(newAttempt("Only CSV", [loaded], {}).topK).toBe(20);
});

test("a gateway failure without a code cannot confirm a failed turn", () => {
  const attempt = {
    ...newAttempt("water", [], {}),
    id: "1",
    traceGeneration: 0,
    session: null,
  };
  const unknown = new ApiError(503, "unavailable");
  unknown.hasErrorCode = false;
  expect(retryFor([], attempt, unknown)?.query.confirmedFailure).toBe(false);
  const refused = new ApiError(503, "upstream_unavailable");
  expect(retryFor([], attempt, refused)?.query.confirmedFailure).toBe(true);
  const timeout = new ApiError(504, "upstream_unavailable");
  expect(retryFor([], attempt, timeout)?.query.confirmedFailure).toBe(true);
});

test("a question that can’t go out again as it is returns to the box", () => {
  for (const [error, returns] of [
    [new Error("lost"), true],
    [new ApiError(503, "public_entry_maintenance"), true],
    [new ApiError(422, "invisible_characters"), true],
    [new ApiError(503, "upstream_unavailable"), false],
  ] as const)
    expect(returnsToBox(error)).toBe(returns);
});

test("a retry asks about no more lost questions than the site takes", () => {
  const lost = ["a", "b", "c", "d", "e"].map((id) => id.repeat(32));
  const retry = { text: "water", topK: 10, lost };
  const attempt = {
    ...newAttempt("water", [], { retry }),
    id: null,
    traceGeneration: 0,
    session: null,
  };
  // The question that goes out now is one of them.
  expect(newSubmission(attempt, 1, "UTC").earlier).toEqual(
    lost.slice(0, limits.lookupAttempts - 1),
  );
});

test("stopping a repeat leaves the earlier summary quiet", () => {
  const locale = "en" as const;
  const message = {
    id: "first",
    role: "assistant" as const,
    text: "",
    result: results(),
    overview: { state: "ready" as const, locale, sentences: [] },
  };
  expect(selectTurns([message]).results.get("first")?.announce).toBe(true);
  const stopped = { ...message, superseded: { overview: message.overview } };
  const turns = selectTurns([stopped]);
  expect(turns.announcing).toBeUndefined();
  expect(turns.results.get("first")?.announce).toBe(false);
  const updated = { ...stopped, overview: { ...message.overview } };
  const after = selectTurns([updated]);
  expect(after.announcing).toBeUndefined();
  expect(after.results.get("first")?.announce).toBe(true);
});

test("a retry after an empty list updates the results", () => {
  const before = [{ result: results({ cards: [], relevant_count: null }) }];
  expect(
    repeatResult(before, results(), { op: "repeat" }).expandedResults,
  ).toBe("updated");
});

test("a smaller list can still add a dataset", () => {
  const cards = sampleCards(10);
  const before = [{ result: results({ cards }) }];
  const six = results({ cards: cards.slice(0, 6) });
  const repeat = { op: "repeat" } as const;
  expect(repeatResult(before, six, repeat).expandedResults).toBe("updated");
  const changed = results({ cards: sampleCards(11).slice(5) });
  expect(repeatResult(before, changed, repeat).expandedResults).toBe("added");
});

test("a weak map card can leave a strong result for Load more", () => {
  const view = (
    more_relevant: boolean | undefined,
    requestedTopK = 10,
    relevant_count: number | null = 9,
    cards = sampleCards(10),
  ) =>
    selectTurns([
      {
        id: "map",
        role: "assistant",
        text: "",
        requestedTopK,
        result: results({
          cards,
          applied_conditions: {
            time: null,
            formats: null,
            place: "county:63000",
          },
          relevant_count,
          more_relevant,
        }),
      },
    ]).results.get("map")?.showMore;
  expect(view(true)).toBe(true);
  expect(view(false)).toBe(false);
  expect(view(true, 20)).toBe(false);
  expect(view(true, 10, 9, sampleCards(11))).toBe(false);
  expect(view(undefined)).toBe(false);
  expect(view(undefined, 10, null)).toBe(true);
  expect(view(undefined, 10, 10)).toBe(true);
  expect(view(false, 10, 10)).toBe(false);
});

const labels = {
  "zh-TW": {
    query: "河川水質",
    input: "搜尋或追問",
    lessRelevant: "看更多",
    unconfirmed: "看更多",
    load: "看更多結果",
  },
  en: {
    query: "River water quality",
    input: "Search or ask a follow-up",
    lessRelevant: "Show more",
    unconfirmed: "Show more",
    load: "Show more results",
  },
};
type Locale = keyof typeof labels;

async function showResults(
  page: Page,
  locale: Locale,
  count: number,
  relevant: number | null,
  includeUnknown = true,
  headers?: Record<string, string>,
) {
  const cards = sampleCards(count).map((card, index) => ({
    ...card,
    title:
      locale === "en" ? `Water station ${index + 1}` : `水質測站 ${index + 1}`,
    snippet:
      locale === "en" ? "River water quality records." : "河川水質監測紀錄。",
    ...(includeUnknown &&
      index >= 8 && {
        condition_status: "unknown" as const,
        condition_parts: { ...card.condition_parts, time: "unknown" as const },
        temporal_coverage: {
          start: null,
          end: null,
          status: "absent" as const,
        },
      }),
  }));
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: relevant }), {}, headers),
  );
  await page.goto(`/?lang=${locale}`);
  await submitWithEnter(page, labels[locale].query);
  const searchResults = page.locator(".results");
  await expect(searchResults.locator(".result-card")).toHaveCount(count);
  return searchResults;
}

for (const { name, count, relevant, visible } of [
  { name: "unknown relevance", count: 10, relevant: null, visible: true },
  { name: "fewer than ten cards", count: 9, relevant: 9, visible: false },
  { name: "no relevant cards", count: 10, relevant: 0, visible: false },
]) {
  test(`load more with ${name}`, async ({ page }) => {
    const searchResults = await showResults(page, "zh-TW", count, relevant);
    const end = searchResults.locator(".list-end");
    await expect(end).toHaveCount(0);
    if (relevant !== 0) await openRest(page);
    if (visible) await expect(end).toHaveText(labels["zh-TW"].load);
    else await expect(end).toHaveCount(0);
  });
}

test("the entry can refuse a repeat before the list grows", async ({
  page,
}) => {
  await pauseClock(page);
  await page.addInitScript(() => {
    Math.random = () => 0;
  });
  const list = await showResults(page, "en", 10, 10, false);
  const bodies: unknown[] = [];
  const ids: string[] = [];
  await page.route("**/api/turn", (route) => {
    bodies.push(route.request().postDataJSON());
    ids.push(route.request().headers()["x-search-turn"]);
    return ids.length === 1
      ? route.fulfill({
          status: 429,
          headers: { "Retry-After": "1" },
          json: { error: { code: "rate_limited" } },
        })
      : reply(route, results({ cards: sampleCards(11), relevant_count: 11 }));
  });
  await pressEnter(list.getByRole("button", { name: labels.en.load }));
  await expect(page.locator(".progress-hint")).toContainText("1 of 3");
  await expect(list).toBeVisible();
  await page.clock.runFor(1000);
  await expect(page.locator(".result-card")).toHaveCount(11);
  expect(bodies).toEqual([bodies[0], bodies[0]]);
  expect(new Set(ids).size).toBe(2);
});

test("withdrawals update the list without claiming growth", async ({
  page,
}) => {
  const list = await showResults(page, "en", 10, 10, false);
  await page.route("**/api/turn", (route) =>
    reply(route, results({ cards: sampleCards(6), relevant_count: null })),
  );
  await pressEnter(list.getByRole("button", { name: labels.en.load }));
  await expect(page.locator(".turn-announcement")).toHaveText(
    "Results updated. Search complete. 6 datasets match.",
  );
  await expect(page.locator(".transcript-action")).toHaveText(
    "Results updated",
  );
  await expect(page.locator(".result-card")).toHaveCount(6);
});

for (const locale of ["zh-TW", "en"] as const) {
  test(`load more announces an unchanged count: ${locale}`, async ({
    page,
  }) => {
    const list = await showResults(page, locale, 10, 10, false);
    const announcement = page.locator(".turn-announcement");
    const count =
      locale === "en"
        ? "Search complete. 10 good matches."
        : "搜尋完成，10 筆相關資料集。";
    await expect(announcement).toHaveText(count);
    await page.route("**/api/turn", (route) =>
      reply(route, results({ cards: sampleCards(20), relevant_count: 10 })),
    );
    await pressEnter(list.getByRole("button", { name: labels[locale].load }));
    await expect(page.locator(".turn-heading").last()).toBeFocused();
    await expect(announcement).toHaveText(
      locale === "en"
        ? "Loaded more results. Search complete. 10 good matches."
        : "已載入更多結果。 搜尋完成，10 筆相關資料集。",
    );
    await expect(page.locator(".more-results-toggle")).toHaveAccessibleName(
      locale === "en" ? "Show more" : "看更多",
    );
  });

  for (const [device, viewport] of Object.entries({
    desktop: { width: 1440, height: 900 },
    mobile: { width: 390, height: 844 },
  })) {
    for (const colorScheme of ["light", "dark"] as const) {
      test(`load more: ${locale} ${device} ${colorScheme}`, async ({
        page,
      }) => {
        await page.setViewportSize(viewport);
        await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });

        for (const relevant of [8, 10]) {
          const searchResults = await showResults(page, locale, 10, relevant);
          const disclosure = searchResults.getByRole("button", {
            name: labels[locale][
              relevant === 8 ? "lessRelevant" : "unconfirmed"
            ],
            exact: true,
          });
          await expect(disclosure).toHaveAttribute("aria-expanded", "false");

          const load = searchResults.locator(".list-end");
          await expect(load).toHaveCount(0);
          await pressEnter(disclosure);
          await expect(disclosure).toHaveAttribute("aria-expanded", "true");
          // Below eight good matches there is nothing more to load.
          await expect(load).toHaveText(
            relevant === 8 ? [] : [labels[locale].load],
          );

          await page.evaluate(() => document.fonts.ready.then(() => undefined));
          await disclosure.evaluate((button) =>
            button.scrollIntoView({ block: "center" }),
          );
          await page.screenshot({
            path: `test-results/ui-preview/load-more-${locale}-${device}-${colorScheme}-${relevant}-relevant.png`,
            animations: "disabled",
          });
        }
      });
    }
  }
}

for (const count of [0, 3])
  test(`a list of ${count} that is complete offers nothing more`, async ({
    page,
  }) => {
    const list = await showResults(page, "en", count, count);
    await expect(list.locator(".result-card")).toHaveCount(count);
    await expect(list.locator(".list-end, .more-results-toggle")).toHaveCount(
      0,
    );
  });

for (const { name, answer, stop, cards } of [
  {
    name: "plain results",
    answer: (route: Route) =>
      reply(route, {
        ...results({ cards: sampleCards(2), relevant_count: null }),
        status: "degraded",
        message: { code: "degraded", params: {} },
      }),
    cards: 2,
  },
  {
    name: "results found by keyword only",
    answer: (route: Route) =>
      reply(
        route,
        results({
          cards: sampleCards(2),
          relevant_count: 2,
          warnings: ["vector_recall_unavailable"],
        }),
      ),
    cards: 2,
  },
  {
    name: "a failed follow-up",
    answer: (route: Route) =>
      route.fulfill({ status: 500, json: { error: "internal" } }),
    cards: 3,
  },
  {
    name: "a stopped follow-up",
    answer: () => Promise.resolve(),
    stop: true,
    cards: 3,
  },
]) {
  test(`the last list stays open after ${name}`, async ({ page }) => {
    await showResults(page, "en", 3, 3);
    await page.route("**/api/turn", answer);
    await composerReady(page);
    await submitWithEnter(page, "Air quality");
    if (stop) await page.getByRole("button", { name: "Stop waiting" }).click();
    await expect(page.locator(".search-progress")).toHaveCount(0);
    // A failed or stopped follow-up leaves the older list open.
    await expect(
      page.locator(".results").last().locator(".result-card:visible"),
    ).toHaveCount(cards);
  });
}

test("a failed stopped edit can be tried again", async ({ page }) => {
  let posts = 0;
  const list = await showResults(page, "en", 10, 10, false);
  await page.route("**/api/turn", (route) =>
    ++posts > 1 ? route.fallback() : Promise.resolve(),
  );
  await page.route("**/api/session", (route) =>
    route.fulfill({ json: { status: "failed" } }),
  );
  await list.getByRole("button", { name: labels.en.load }).click();
  await page.getByRole("button", { name: "Stop waiting" }).click();
  await page.getByRole("button", { name: "Check for a reply" }).click();
  const notice = page.locator(".state-notice");
  // A button has no question that the visitor could send again.
  await expect(notice.locator("p")).toHaveText(
    "Your search started but didn’t finish.",
  );
  await expect(page.getByText("Stopped waiting")).toHaveCount(0);
  await notice.getByRole("button", { name: "Try this search again" }).click();
  await expect(notice).toHaveCount(0);
  await composerReady(page);
  expect(posts).toBe(2);
});

test("stopping Load more never repeats the first answer", async ({ page }) => {
  const list = await showResults(page, "en", 10, 10, false);
  const live = summaryNews(list);
  await expect(live).toHaveText("AI summary is ready.");
  const load = list.getByRole("button", { name: labels.en.load });
  await expect(load).toBeEnabled();
  const requested = page.waitForRequest("**/api/turn");
  await page.route("**/api/turn", () => Promise.resolve());
  await load.press("Enter");
  await requested;
  await page.getByRole("button", { name: "Stop waiting" }).click();
  await expect(page.locator(".search-progress")).toHaveCount(0);
  await expect(live).toBeEmpty();
  await expect(page.locator(".turn-announcement")).toBeEmpty();
  await expect(list.locator(".overview-text")).toBeVisible();
});

for (const action of ["stop", "fail"]) {
  test(`a requested summary speaks after a repeat ends in ${action}`, async ({
    page,
  }) => {
    const list = await showResults(page, "en", 10, 10, false, {
      "X-Search-Summary": "manual",
    });
    await page.route("**/api/turn", (route) =>
      action === "stop"
        ? Promise.resolve()
        : route.fulfill({
            status: 500,
            json: { error: { code: "unavailable" } },
          }),
    );
    const offer = list.getByRole("button", { name: "Generate AI summary" });
    await expect(offer).toBeEnabled();
    await list.getByRole("button", { name: labels.en.load }).click();
    if (action === "stop")
      await page.getByRole("button", { name: "Stop waiting" }).click();
    await expect(offer).toBeEnabled();
    await offer.press("Enter");
    await expect(summaryNews(list)).not.toBeEmpty();
    await expect(page.locator(".turn-announcement")).toBeEmpty();
  });
}

test("a failed only filter explains the empty list once", async ({ page }) => {
  const place = "county:10002";
  const result = results({
    cards: [],
    relevant_count: null,
    applied_conditions: null,
    parsed_conditions: { time: null, formats: null, place },
    warnings: ["condition_filter_unavailable"],
  });
  result.state.place = place;
  result.notices = [
    {
      code: "conditions_omitted",
      params: { labels: [{ kind: "category", value: "place county:10002" }] },
    },
  ];
  await fixture(page, (route) =>
    reply(route, result, { ids: { place: "d".repeat(64) } }),
  );
  await page.goto("/?lang=en");
  await ask(page, "Only in Yilan County");
  await expect(
    page.locator(".message.assistant").getByText("We can’t apply this filter"),
  ).toHaveCount(1);
  await expect(
    page.locator(".results").last().locator(".condition-caption"),
  ).toHaveText("Not applied: Yilan County");
});

for (const [warning, text] of [
  [
    "file_browse_verification_unavailable",
    "The catalog check couldn’t finish. Try again in a moment.",
  ],
  [
    "vector_recall_unavailable",
    "Only the search for words worked this time, and it found nothing. Please try again in a moment.",
  ],
] as const)
  test(`retry the same search with its filters after ${warning}`, async ({
    page,
  }) => {
    const failed = results({
      cards: [],
      relevant_count: null,
      warnings: [warning],
      data_version: "data-" + "a".repeat(24),
    });
    await fixture(page, (route) =>
      reply(route, route.request().postDataJSON().edit ? results() : failed),
    );
    await serveAccess(page, {
      ...privateAccess,
      trace_policy: {
        available: false,
        consent_version: "search-trace-v3",
        retention_days: 3,
        operator: {
          name: "Library",
          email: ["help", "example.test"].join("@"),
        },
      },
    });
    await page.goto("/?lang=en");
    await ask(page, "River temperatures");
    const answer = page.locator(".message.assistant");
    await expect(answer.locator(".message-text")).toHaveText(text);
    await expect(page.locator(".turn-announcement")).toHaveText(
      `Search complete. ${text}`,
    );
    await expect(answer.locator(".relax-conditions")).toHaveCount(0);
    await expect(answer.locator('a[href^="mailto:"]')).toHaveCount(0);
    const sent = page.waitForRequest("**/api/turn");
    await answer.getByRole("button", { name: "Try this search again" }).click();
    expect((await sent).postDataJSON().edit).toEqual({ op: "repeat" });
    const refreshed = page.locator(".results").last();
    await expect(refreshed.locator(".result-card").first()).toBeVisible();
    await expect(refreshed.locator(".conditions")).toContainText("CSV");
    await expect(refreshed.locator(".conditions")).toContainText("2020–2025");
    await expect(page.locator(".turn-announcement")).toContainText(
      "Results updated",
    );
  });

test("a title carries its language only if the card and its letters agree", async ({
  page,
}) => {
  const expected: (Partial<Card> & { title: string; lang: string | null })[] = [
    { title: "河川水質監測紀錄", language: ["zho"], lang: "zh-Hant-TW" },
    { title: "河川水質 CSV", inferred_language: "zho", lang: "zh-Hant-TW" },
    { title: "River water quality", language: ["eng"], lang: "en" },
    { title: "River stations", inferred_language: "eng", lang: "en" },
    { title: "Yilan 2024", language: ["zho"], lang: null },
    { title: "Tayal words", language: ["zho", "eng"], lang: null },
    { title: "東京の水質", language: ["zho"], lang: null },
    { title: "東京水質調査", language: ["zho", "jpn"], lang: null },
    { title: "河川水質", language: ["jpn"], lang: null },
    { title: "水質 Water", language: ["zho", "eng"], lang: "zh-Hant-TW" },
    { title: "河川", lang: null },
  ];
  const cards = sampleCards(expected.length).map((card, index) => {
    const { title, language, inferred_language } = expected[index];
    return { ...card, title, language, inferred_language };
  });
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: cards.length })),
  );
  await page.goto("/?lang=en");
  await submitWithEnter(page, labels.en.query);
  await expect(page.locator(".card-title")).toHaveCount(expected.length);
  for (const [index, { title, lang }] of expected.entries()) {
    // The words of the topic are marked within the title.
    const text = page.locator(".card-title").nth(index).locator("span").first();
    await expect(text).toHaveText(title);
    if (lang) await expect(text).toHaveAttribute("lang", lang);
    else await expect(text).not.toHaveAttribute("lang");
  }
});

for (const action of ["running", "stopped", "missed"])
  test(`a ${action} repeat keeps its own summary mode on reload`, async ({
    page,
  }) => {
    const first = results({ cards: sampleCards(10), relevant_count: 10 });
    const next = results({ cards: sampleCards(20), relevant_count: 20 });
    const held = Promise.withResolvers<void>();
    let hasArrived = false;
    await fixture(page, async (route) => {
      if (route.request().postDataJSON().version === 0)
        return reply(route, first, {}, { "X-Search-Summary": "manual" });
      await held.promise;
      return route.abort();
    });
    await page.route("**/api/session", (route) => {
      const request = route.request();
      if (request.method() === "POST")
        return route.fulfill({
          json: {
            token: "session",
            version: 0,
            expires_in: 1800,
            max_turns: 20,
          },
        });
      if (request.headers()["x-search-turn"])
        return hasArrived
          ? sendTurn(route, turnBody(1, next))
          : route.fulfill({
              status: 204,
              headers: { "X-Search-Turn-Status": "not_admitted" },
            });
      return route.fulfill({
        json: {
          trace: status(),
          resume: {
            version: 2,
            expires_in: 1700,
            max_turns: 20,
            searches: [{ version: 2, state: next.state }],
          },
        },
      });
    });
    await page.goto("/?lang=en");
    await ask(page, "Rivers");
    await expect(page.locator(".overview-retry")).toBeVisible();
    const sent = page.waitForRequest("**/api/turn");
    await page.locator(".list-end").click();
    await sent;
    if (action !== "running")
      await page.getByRole("button", { name: "Stop waiting" }).click();
    if (action === "missed") {
      await page.getByRole("button", { name: "Check for a reply" }).click();
      await expect(activeAlert(page)).toContainText("didn’t get");
    }
    hasArrived = true;
    await page.reload();
    held.resolve();
    await expect(page.locator(".result-card")).toHaveCount(20);
    await expect(page.locator(".overview-cite")).toBeVisible();
  });
