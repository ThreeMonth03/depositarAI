import { readFile } from "node:fs/promises";

import type { Locator, Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { previousQuestion, questionTexts } from "../src/search/question-texts";
import { expireWhenDue, pauseClock } from "./access-fixture";
import { composerReady, newSearch, searchEnded, submitWithEnter } from "./ask";
import {
  advance,
  conditions,
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";
import { sendOverview } from "./fixture-replies";
import { observeLateReply } from "./late-reply";

function hold() {
  const { promise, resolve } = Promise.withResolvers<void>();
  return { wait: promise, release: resolve };
}

const help = (page: Page) =>
  page.getByRole("banner").getByRole("link", { name: "Help" });

test("editing an empty linked search keeps the draft typed while waiting", async ({
  page,
}) => {
  const gate = hold();
  const question = "Where can I find river temperatures?";
  const draft = "What about lakes?";
  await fixture(page, async (route) => {
    await gate.wait;
    await reply(
      route,
      results({ cards: [], relevant_count: null, applied_conditions: null }),
    );
  });
  await page.goto("/?lang=en#q=" + encodeURIComponent(question));
  const box = advance(page);
  await expect(box).toHaveValue(question);
  const sent = page.waitForRequest("**/api/turn");
  await submitWithEnter(page);
  await sent;
  await box.fill(draft);
  gate.release();
  const edit = page.getByRole("button", { name: "Edit search", exact: true });
  await expect(edit).toBeEnabled();
  await expect(page.getByText("Try other words:")).toHaveCount(0);
  await expect(box).toHaveValue(draft);
  await edit.click();
  await expect(box).toBeFocused();
  await expect(box).toHaveValue(question);
  await edit.click();
  const switcher = page.getByRole("button", { name: /Edit draft/ });
  await expect(switcher).toContainText(draft);
  await switcher.click();
  await expect(box).toHaveValue(draft);
  await expect(
    page.getByRole("button", { name: /Edit previous question/ }),
  ).toContainText(question);
});

test("Edit search after removing CSV sends the current wording", async ({
  page,
}) => {
  const question = "River water quality, CSV only";
  await fixture(page, (route) => {
    const { edit } = route.request().postDataJSON();
    return reply(
      route,
      results({
        cards: [],
        relevant_count: null,
        applied_conditions: edit ? null : { ...conditions, time: null },
      }),
    );
  });
  await page.goto("/?lang=en");
  await search(page, question);
  const current = page.locator(".results").last();
  await current.getByRole("button", { name: "Remove filter: CSV" }).click();
  await searchEnded(page, 2);
  await expect(
    current.getByRole("button", { name: "Remove filter: CSV" }),
  ).toHaveCount(0);
  await current
    .getByRole("button", { name: "Edit search", exact: true })
    .click();
  await expect(advance(page)).toHaveValue("River water quality");
  const sent = page.waitForRequest("**/api/turn");
  await submitWithEnter(page);
  expect((await sent).postDataJSON().query).toBe("River water quality");
});

test("a busy plain search with no cards offers the submitted words", async ({
  page,
}) => {
  const question = "Find water samples from 2024";
  const plain = results({
    cards: [],
    relevant_count: null,
    applied_conditions: null,
  });
  plain.status = "degraded";
  plain.state.topic = question;
  plain.message = { code: "degraded", params: {} };
  await fixture(page, (route) => reply(route, plain));
  await page.goto("/?lang=en");
  await search(page, question);
  await expect(page.locator(".turn-notice")).toContainText("Search is busy.");
  await page.getByRole("button", { name: "Edit search", exact: true }).click();
  await expect(advance(page)).toHaveValue(question);
});

test("a title with no matches can be edited as written", async ({ page }) => {
  const question = "Where is the dataset “River survey on Mars”?";
  await fixture(page, (route) =>
    reply(
      route,
      results({ cards: [], relevant_count: 0, applied_conditions: null }),
    ),
  );
  await page.goto("/?lang=en");
  await search(page, question);
  await expect(page.locator(".message.assistant .message-text")).toHaveText(
    "No results found. Try a different search.",
  );
  await expect(
    page.getByRole("button", { name: "Remove quotation marks" }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Edit search", exact: true }).click();
  await expect(advance(page)).toHaveValue(question);
});

test("an incomplete keyword search offers a retry without rephrasing", async ({
  page,
}) => {
  const empty = results({
    cards: [],
    relevant_count: null,
    applied_conditions: null,
    warnings: ["vector_recall_unavailable"],
  });
  await fixture(page, (route) => reply(route, empty));
  await page.goto("/?lang=en");
  await search(page);
  const list = page.locator(".results");
  await expect(
    list.getByRole("button", { name: "Try this search again" }),
  ).toBeVisible();
  await expect(
    list.getByRole("button", { name: "Edit search", exact: true }),
  ).toHaveCount(0);
});

async function openHelpAt(page: Page, rank: number) {
  const card = page.locator(".result-card").nth(rank - 1);
  await card.evaluate((element) => element.scrollIntoView({ block: "start" }));
  const offset = await card.evaluate(
    (element) => element.getBoundingClientRect().top,
  );
  await help(page).evaluate((link) => link.focus({ preventScroll: true }));
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/help\?/);
  return async () => {
    await expect(card).toBeInViewport();
    await expect
      .poll(() =>
        card.evaluate((element) => element.getBoundingClientRect().top),
      )
      .toBeCloseTo(offset, 0);
  };
}

function summary(route: Route, text: string, sources: number[]) {
  return sendOverview(route, {
    version: route.request().postDataJSON().version,
    overview: { status: "ok", sentences: [{ text, sources }] },
  });
}

test("a late summary belongs only to its own open results", async ({
  page,
}) => {
  const first = hold();
  await fixture(page, (route) => {
    const a = route.request().postDataJSON().version === 0;
    const cards = sampleCards(a ? 2 : 3).map((card, index) => ({
      ...card,
      title: (a ? "River" : "Lake") + " " + (index + 1),
    }));
    return reply(route, results({ cards, relevant_count: cards.length }));
  });
  await page.route("**/api/overview", async (route) => {
    if (route.request().postDataJSON().version === 1) {
      await first.wait;
      return summary(route, "Rivers.", [2]);
    }
    return summary(route, "Lakes.", [1]);
  });
  await page.goto("/?lang=en");
  const requested = page.waitForRequest("**/api/overview");
  await search(page, "Rivers");
  await searchEnded(page, 1);
  await requested;
  await search(page, "Lakes");
  const current = page.locator(".message.assistant").last();
  const note = current.locator(".overview-note");
  await expect(note).toBeVisible();
  await page.locator(".previous-results > summary").click();
  const focus = current.locator(".overview-cite");
  await focus.focus();
  const announcement = page.locator(".turn-announcement");
  await expect(announcement).toHaveText("Found 3 close matches.");
  const live = page.locator(".overview > [aria-live]");
  await expect(current.locator(".overview > [aria-live]")).toHaveText(
    "AI summary is ready.",
  );
  first.release();
  const earlier = page.locator(".previous-results");
  await expect(earlier.locator(".overview-text")).toContainText("Rivers.");
  await expect(earlier.locator(".overview > [aria-live]")).toBeEmpty();
  await expect(current.locator(".overview-text")).toContainText("Lakes.");
  await expect(page.locator(".overview-note")).toHaveCount(1);
  await expect(note).toBeVisible();
  await expect(focus).toBeFocused();
  await expect(announcement).toHaveText("Found 3 close matches.");
  const ready = live.filter({ hasText: "AI summary is ready." });
  await expect(ready).toHaveCount(1);
  const citation = earlier.locator(".overview-cite");
  await expect(citation).toHaveAccessibleName("Source 2: River 2");
  await citation.click();
  await expect(earlier.locator(".result-card").nth(1)).toBeInViewport();
  const back = earlier.getByRole("link", { name: "Back to AI summary" });
  await expect(back).toHaveCount(1);
  await expect(
    earlier.locator(".result-card").nth(1).getByRole("link", {
      name: "Back to AI summary",
    }),
  ).toHaveCount(1);
  await expect(
    current.getByRole("link", { name: "Go to AI summary" }),
  ).toBeVisible();
  const target = await citation.getAttribute("href");
  await expect(earlier.locator(".result-card").nth(1)).toHaveAttribute(
    "id",
    target!.slice(1),
  );
});

test("a disappearing summary keeps the visible card in place", async ({
  page,
}) => {
  const release = hold();
  await fixture(page, (route) => reply(route, results()));
  await page.route("**/api/overview", async (route) => {
    await release.wait;
    await sendOverview(route, {
      version: route.request().postDataJSON().version,
      overview: { status: "none", sentences: [] },
    });
  });
  await page.setViewportSize({ width: 390, height: 640 });
  await page.goto("/?lang=en");
  await search(page);
  const card = page.locator(".result-card").first();
  await expect(page.locator(".overview-status")).toBeVisible();
  const top = await card.evaluate((element) => {
    document.documentElement.style.overflowAnchor = "none";
    element.scrollIntoView({ block: "start" });
    return element.getBoundingClientRect().top;
  });
  release.release();
  await expect(page.locator(".overview-status")).toHaveText(
    "No AI summary for this search.",
  );
  await expect(card).toBeInViewport();
  expect((await card.boundingBox())!.y).toBeCloseTo(top, 0);
});

test("a late failure leaves the newer answer and draft alone", async ({
  page,
}) => {
  const first = hold();
  const read = await observeLateReply(page, "POST", "/api/overview");
  await fixture(page, (route) => {
    const lake = route.request().postDataJSON().version === 1;
    const cards = sampleCards(1);
    cards[0].title = lake ? "Lake" : "River";
    return reply(route, results({ cards, relevant_count: 1 }));
  });
  await page.route("**/api/overview", async (route) => {
    if (route.request().postDataJSON().version === 2)
      return summary(route, "Lakes.", [1]);
    await first.wait;
    return route.fulfill({
      status: 429,
      json: { error: { code: "rate_limited" } },
    });
  });
  await page.goto("/?lang=en");
  const requested = page.waitForRequest("**/api/overview");
  await search(page, "Rivers");
  await searchEnded(page, 1);
  await requested;
  await search(page, "Lakes");
  await expect(page.locator(".overview-text")).toHaveText(/Lakes/);
  await page.locator(".previous-results > summary").click();
  const box = page.getByRole("textbox", { name: "Search or ask a follow-up" });
  await box.fill("Next question");
  first.release();
  await read();
  await expect(page.locator(".previous-results .overview")).toHaveCount(0);
  await expect(page.locator(".result-card").last()).toContainText("Lake");
  await expect(page.locator(".overview-note")).toHaveCount(1);
  await expect(page.locator(".overview-retry, .overview-status")).toHaveCount(
    0,
  );
  await expect(box).toHaveValue("Next question");
  await expect(box).toBeFocused();
});

test("load more rebinds every source and download to the new order", async ({
  page,
}) => {
  const cards = sampleCards(20).map((card, index) => ({
    ...card,
    title: "Station " + (index + 1),
    metadata_modified: "2025-01-01T00:00:00Z",
    presentation: index < 2 ? { duplicate_key: "a".repeat(64) } : undefined,
  }));
  // The first station now lacks coverage, so its twin leads the group.
  const reordered = [
    cards[1],
    {
      ...cards[0],
      condition_status: "unknown" as const,
      condition_parts: { time: "unknown" as const, formats: "match" as const },
      temporal_coverage: { start: null, end: null, status: "absent" as const },
    },
    ...cards.slice(2),
  ];
  await fixture(page, async (route) => {
    const expanded = route.request().postDataJSON().version === 1;
    if (expanded)
      expect(route.request().postDataJSON()).toMatchObject({
        edit: { op: "repeat" },
        top_k: 20,
      });
    const ordered = expanded ? reordered : cards.slice(0, 10);
    return reply(
      route,
      results({
        cards: ordered.map((card, index) => ({ ...card, rank: index + 1 })),
        relevant_count: ordered.length,
        parsed_conditions: conditions,
      }),
    );
  });
  await page.route("**/api/overview", (route) =>
    summary(route, "Stations.", [1, 2, 3]),
  );
  await page.goto("/?lang=en");
  await search(page);
  const links = page.locator(".overview-cite");
  await expect(links.first()).toHaveAccessibleName("Source 1: Station 1");
  const copy = page.locator(".result-card details .result-card");
  await expect(copy).toContainText("Station 2");
  await page.getByRole("button", { name: "Load more results" }).click();
  await expect(links.first()).toHaveAccessibleName("Source 1: Station 2");
  await expect(links).toHaveCount(3);
  const list = page.locator(".results");
  await expect(list.locator(".result-card")).toHaveCount(20);
  await expect(list.locator(".result-card:visible")).toHaveCount(19);
  for (const rank of [1, 2, 3]) {
    const link = links.nth(rank - 1);
    const title = reordered[rank - 1].title;
    await expect(link).toHaveAccessibleName("Source " + rank + ": " + title);
    const target = page.locator((await link.getAttribute("href"))!);
    // A card that leads a group also holds the card of its twin.
    await expect(target.locator(".card-title").first()).toContainText(title);
    await link.click();
    await expect(target).toBeInViewport();
  }
  await expect(copy).toContainText("Station 1");
  await page.locator(".result-export > summary").click();
  const download = page.waitForEvent("download");
  await page
    .getByRole("button", { name: "Download results list as JSON" })
    .click();
  const saved = JSON.parse(
    await readFile(await (await download).path(), "utf8"),
  );
  expect(saved.metadata).toMatchObject({
    turn_version: 2,
    requested_top_k: 20,
  });
  expect(saved.items).toMatchObject(
    reordered.map(({ dataset_id, title }, index) => ({
      dataset_id,
      title,
      rank: index + 1,
    })),
  );
});

async function expectUncovered(button: Locator) {
  await expect(button).toBeInViewport({ ratio: 1 });
  const blocked = () =>
    button.evaluate((element) => {
      const { left, right, top, bottom } = element.getBoundingClientRect();
      const [x, y] = [(left + right) / 2, (top + bottom) / 2];
      // The corners of a round button belong to what is below it.
      const points = [
        [x, y],
        [left + 4, y],
        [right - 4, y],
        [x, top + 4],
        [x, bottom - 4],
      ];
      return points.filter(
        ([across, down]) =>
          !element.contains(document.elementFromPoint(across, down)),
      );
    });
  // The page may still glide to the new search.
  await expect.poll(blocked).toEqual([]);
}

for (const width of [320, 768, 1280]) {
  test(`Stop waiting stays uncovered at ${width}px with a draft`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 800 });
    const gate = hold();
    await fixture(page, async (route) => {
      if (route.request().postDataJSON().version) await gate.wait;
      return reply(route);
    });
    await page.goto("/?lang=en");
    await search(page);
    await expect(page.locator(".overview-text")).toBeVisible();
    await composerReady(page);
    try {
      await search(page, "Find recent observations");
      const stop = page.getByRole("button", { name: "Stop waiting" });
      await expectUncovered(stop);
      await expect(page.locator(".search-progress")).toContainText(
        "You can draft your next question while you wait.",
      );
      // A growing draft can reach past the space reserved for an empty box.
      await advance(page).fill("River stations\n".repeat(7));
      await page.keyboard.down("Enter");
      await page.keyboard.down("Enter");
      await page.keyboard.up("Enter");
      await expect(advance(page)).toHaveValue("River stations\n".repeat(7));
      await expectUncovered(stop);
      await stop.click();
      await expect(stop).toHaveCount(0);
    } finally {
      gate.release();
    }
  });
}

test("only a fresh Enter sends the draft after the answer", async ({
  page,
}) => {
  const gate = hold();
  const queries: string[] = [];
  await fixture(page, async (route) => {
    queries.push(route.request().postDataJSON().query);
    if (queries.length === 1) await gate.wait;
    return reply(route);
  });
  await page.goto("/?lang=en");
  await search(page, "Rivers");
  const box = advance(page);
  const send = page.locator(".composer button");
  await expect(page.locator(".search-progress")).toBeVisible();
  await expect(box).toBeEditable();
  await box.fill("CSV only");
  await expect(send).toBeDisabled();
  await box.press("Enter");
  await box.evaluate((input) => input.closest("form")?.requestSubmit());
  await expect(box).toHaveValue("CSV only");
  await box.dispatchEvent("compositionstart");
  gate.release();
  await expect(page.locator(".results")).toBeVisible();
  await expect(box).toBeFocused();
  await expect(box).toHaveValue("CSV only");
  await expect(send).toBeEnabled();
  await box.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  await box.dispatchEvent("compositionend");
  await box.dispatchEvent("keydown", { key: "Enter", keyCode: 229 });
  await expect(box).toHaveValue("CSV only");
  expect(queries).toEqual(["Rivers"]);
  await box.press("Enter");
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  expect(queries).toEqual(["Rivers", "CSV only"]);
});

for (const action of ["button", "Enter"]) {
  test(action + " submits the value after blur once", async ({ page }) => {
    const queries: string[] = [];
    await fixture(page, (route) => {
      queries.push(route.request().postDataJSON().query);
      return reply(route);
    });
    await page.goto("/?lang=en");
    const box = advance(page);
    await box.fill("River");
    await box.dispatchEvent("compositionstart");
    await box.evaluate((input: HTMLTextAreaElement) => {
      input.addEventListener("blur", () => {
        input.value = " River stations ";
        input.dispatchEvent(new CompositionEvent("compositionend"));
      });
    });
    if (action === "button") {
      // A touch can submit the form without first moving focus.
      await page.locator(".composer button").dispatchEvent("click");
    } else {
      await box.dispatchEvent("keydown", { key: "a", isComposing: false });
      await box.dispatchEvent("keydown", { key: "Enter", isComposing: false });
    }
    await expect(page.locator(".message.assistant")).toHaveCount(1);
    expect(queries).toEqual([" River stations "]);
    await expect(box).toHaveValue("");
  });
}

test("a focused follow-up stays above the visible keyboard during a reply", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 640 });
  const gate = hold();
  await fixture(page, async (route) => {
    if (route.request().postDataJSON().version) await gate.wait;
    return reply(route);
  });
  await page.goto("/?lang=en");
  await search(page);
  await searchEnded(page, 1);
  await expect(page.locator(".results")).toBeVisible();
  await search(page, "Changes since 2021");
  await expect(page.locator(".search-progress")).toBeVisible();
  const input = advance(page);
  await input.fill("Next question");
  const area = page.locator(".composer-area");
  const viewport = async (height: number, offsetTop: number, scale = 1) =>
    page.evaluate(
      (visibleArea) => {
        const visible = window.visualViewport!;
        Object.defineProperties(visible, {
          height: { value: visibleArea.height, configurable: true },
          offsetTop: { value: visibleArea.offsetTop, configurable: true },
          scale: { value: visibleArea.scale, configurable: true },
        });
        visible.dispatchEvent(new Event("resize"));
        visible.dispatchEvent(new Event("scroll"));
      },
      { height, offsetTop, scale },
    );
  await viewport(340, 0);
  await expect(area).toHaveCSS("--keyboard-inset", "300px");
  gate.release();
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  await expect(input).toBeFocused();
  await expect(input).toHaveValue("Next question");
  await viewport(340, 80);
  await expect(area).toHaveCSS("--keyboard-inset", "220px");
  await expect
    .poll(async () => {
      const { y, height } = (await area.boundingBox())!;
      return y + height;
    })
    .toBeLessThanOrEqual(420);
  await viewport(340, 80, 2);
  await expect(area).toHaveCSS("--keyboard-inset", "0px");
  await viewport(640, 0);
  await expect(area).toHaveCSS("--keyboard-inset", "0px");
});

test("new search clears both texts and the previous result actions", async ({
  page,
}) => {
  const gate = hold();
  await fixture(page, async (route) => {
    if (!route.request().postDataJSON().version) return reply(route);
    await gate.wait;
    return route.fulfill({
      status: 429,
      json: { error: { code: "quota_exceeded" } },
    });
  });
  await page.goto("/?lang=en");
  await search(page);
  await searchEnded(page, 1);
  await expect(page.locator(".results")).toBeVisible();
  await search(page, "Find stations");
  await expect(page.locator(".search-progress")).toBeVisible();
  await advance(page).fill("Only in 2024");
  gate.release();
  await expect(page.locator(".switch-question")).toContainText("Find stations");
  await newSearch(page, "en").click();
  await expect(advance(page)).toBeFocused();
  await expect(advance(page)).toHaveValue("");
  await expect(
    page.locator(".switch-question, .results, .copy-link"),
  ).toHaveCount(0);
  await expect(page.locator(".message")).toHaveCount(0);
});

test("a submission replaces the question and keeps the newest draft", () => {
  const a = { text: "A", agent: "maps" };
  const b = { text: "B" };
  const c = { text: "C" };
  const previous = previousQuestion(a);
  const edited = { ...previous, text: "A, edited" };
  const unsent = { ...b, isDraft: true };
  for (const [box, alternate, sent, submitting, expected] of [
    [b, previous, b, true, { box: undefined, alternate: null }],
    [b, edited, b, true, { box: edited, alternate: null }],
    [a, unsent, a, true, { box: unsent, alternate: null }],
    [a, unsent, a, false, { box: unsent, alternate: previous }],
    [c, unsent, a, false, { box: c, alternate: previous }],
    [c, unsent, b, false, { box: c, alternate: previousQuestion(b) }],
    [b, previous, a, true, { box: b, alternate: null }],
    [{ text: "" }, null, a, false, { box: a, alternate: null }],
  ] as const) {
    expect(questionTexts(box, alternate, sent, submitting)).toEqual(expected);
  }
});

for (const flow of [
  "new search",
  "new search with 429",
  "resend",
  "edit and stop",
]) {
  test(`the newest question owns the switch after ${flow}`, async ({
    page,
  }) => {
    let gate = hold();
    let request = 0;
    const restart = flow.startsWith("new search");
    const limited = flow === "new search with 429";
    await fixture(page, async (route) => {
      request++;
      if (restart && request > 1) {
        if (request !== 2 || !limited) return reply(route);
      } else await gate.wait;
      return route.fulfill({
        status: 429,
        json: { error: { code: "quota_exceeded" } },
      });
    });
    await page.goto("/?lang=en");
    const box = advance(page);
    const previous = page.getByRole("button", {
      name: /Edit previous question/,
    });
    const attempt = async (question: string, draft: string, stop: boolean) => {
      const sent = page.waitForRequest("**/api/turn");
      await search(page, question);
      await sent;
      await box.fill(draft);
      if (stop) {
        await page.getByRole("button", { name: "Stop waiting" }).click();
        await page
          .getByRole("button", { name: /Start a new search and/ })
          .click();
      }
      gate.release();
      await composerReady(page);
      await expect(box).toHaveValue(draft);
      await expect(previous).toContainText(question);
      gate = hold();
    };
    await attempt("A", "B", restart);
    if (restart) {
      await box.press("Enter");
      if (limited)
        await page
          .getByRole("button", { name: "Try this search again" })
          .click();
      await expect(page.locator(".results")).toBeVisible();
      await page.getByRole("button", { name: "Remove filter: CSV" }).click();
      await expect(page.locator(".message.assistant")).toHaveCount(2);
      await expect(box).toHaveValue("");
      await expect(page.locator(".switch-question")).toHaveCount(0);
      return;
    }
    await previous.click();
    await expect(box).toHaveValue("A");
    const edited = flow === "edit and stop";
    await attempt(edited ? "Q2" : "A", "C", edited);
    await previous.click();
    await expect(box).toHaveValue(edited ? "Q2" : "A");
  });
}

for (const outcome of ["stop", "failure", "missing reply"]) {
  test(`editing either question after ${outcome} keeps both`, async ({
    page,
  }) => {
    const gate = hold();
    const original = "Find river data";
    const draft = "Only in 2024";
    await fixture(page, async (route) => {
      await gate.wait;
      if (outcome === "missing reply") return route.abort();
      return route.fulfill({
        status: 429,
        json: { error: { code: "quota_exceeded" } },
      });
    });
    if (outcome === "missing reply") {
      await page.route("**/api/session", (route) =>
        route.request().method() === "GET"
          ? route.fulfill({ json: { status: "committed", version: 1 } })
          : route.fallback(),
      );
    }
    await page.goto("/?lang=en");
    const posted = page.waitForRequest("**/api/turn");
    await search(page, original);
    await posted;
    const box = advance(page);
    await box.fill(draft);
    if (outcome === "stop") {
      await page.getByRole("button", { name: "Stop waiting" }).click();
      await expect(box).toBeDisabled();
      await expect(page.locator(".switch-question")).toBeDisabled();
      await page
        .getByRole("button", { name: /Start a new search and/ })
        .click();
    }
    gate.release();
    await expect(page.locator(".search-progress")).toHaveCount(0);
    await expect(box).toHaveValue(draft);
    const question = page.getByRole("button", {
      name: /Edit previous question/,
    });
    await expect(question).toContainText(original);
    // A key press doesn't wait until the new search has started.
    await expect(question).toBeEnabled();
    await question.press("Enter");
    await expect(box).toBeFocused();
    await expect(box).toHaveValue(original);
    await box.fill("Find lake data");
    const next = page.getByRole("button", { name: /Edit draft/ });
    await expect(next).toContainText(draft);
    await next.click();
    await expect(box).toHaveValue(draft);
    await expect(question).toContainText("Find lake data");
  });
}

for (const sent of [false, true]) {
  test(
    "stop waiting " + (sent ? "after" : "before") + " the turn POST",
    async ({ page }) => {
      const gate = hold();
      const posts: string[] = [];
      const question = "Find lake measurements";
      const held = sent ? "/api/turn" : "/api/session";
      const first = page.waitForRequest(
        (request) =>
          request.method() === "POST" && request.url().endsWith(held),
      );
      await fixture(page, (route) => reply(route));
      await page.route("**/api/**", async (route) => {
        const request = route.request();
        if (request.method() !== "POST") return route.fallback();
        const path = new URL(request.url()).pathname;
        const holdFirst = path === held && !posts.includes(path);
        posts.push(path);
        if (!holdFirst) return route.fallback();
        await gate.wait;
        return route.abort().catch(() => {});
      });
      await page.goto("/?lang=en");
      await search(page, question);
      await first;
      const stop = page.getByRole("button", { name: "Stop waiting" });
      await stop.press("Enter");
      await expect(stop).toHaveCount(0);
      gate.release();
      const box = advance(page);
      await expect(box).toHaveValue(question);
      const restart = page.getByRole("button", {
        name: "Start a new search and keep your question",
      });
      expect(posts).toEqual(
        sent ? ["/api/session", "/api/turn"] : ["/api/session"],
      );
      if (sent) {
        await expect(box).toBeDisabled();
        await expect(restart).toBeFocused();
        await restart.press("Enter");
      } else {
        await expect(restart).toHaveCount(0);
      }
      await expect(box).toBeFocused();
      await expect(box).toHaveValue(question);
      const next = page.waitForRequest("**/api/turn");
      await box.press("Enter");
      expect((await next).postDataJSON()).toMatchObject({
        query: question,
        version: 0,
      });
      await expect(page.locator(".result-card")).toHaveCount(5);
      expect(posts.filter((path) => path === "/api/turn")).toHaveLength(
        sent ? 2 : 1,
      );
    },
  );
}

test("two Help visits keep their own card across a summary", async ({
  page,
}) => {
  await page.setViewportSize({ width: 820, height: 560 });
  const gate = hold();
  await fixture(page, (route) =>
    reply(route, results({ cards: sampleCards(8), relevant_count: 8 })),
  );
  await page.route("**/api/overview", async (route) => {
    await gate.wait;
    await summary(route, "River observations.", [1]);
  });
  await page.goto("/?lang=en");
  await search(page);
  await expect(page.locator(".overview-status")).toBeVisible();
  await page.evaluate(() => document.fonts.ready.then(() => undefined));
  const first = await openHelpAt(page, 2);
  gate.release();
  await expect(page.locator(".overview-cite")).toHaveCount(1);
  // The ready summary normally reserves its space. Reflow the list too,
  // so returning to the old pixel offset cannot satisfy the test.
  await page.setViewportSize({ width: 390, height: 680 });
  await page.getByRole("link", { name: "Back to search" }).click();
  await first();
  await page.locator(".overview-cite").click();
  await expect(page).toHaveURL(/#result-/);
  const second = await openHelpAt(page, 5);
  await page.goBack();
  await expect(page).toHaveURL(/#result-/);
  await second();
  await page.goBack();
  await expect(page).toHaveURL(/\?lang=en$/);
  await first();
});

for (const relevant_count of [2, 0]) {
  test(`the filter jump waits for cancellation (strong: ${String(relevant_count)})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 360, height: 640 });
    const turns: unknown[] = [];
    await fixture(page, (route) => {
      turns.push(route.request().postDataJSON());
      return reply(route, results({ relevant_count }));
    });
    await page.goto("/?lang=en");
    await search(page);
    const bar = page.locator(".condition-tools");
    const filters = bar.getByRole("button", { name: /^Filters/ });
    await filters.click();
    await bar.getByRole("button", { name: "Format", exact: true }).click();
    await bar.getByRole("checkbox", { name: "PDF" }).check();
    await advance(page).fill("Next question");
    const jump = bar.getByRole("button", { name: "Go to results" });
    await expect(jump).toHaveCount(0);
    await filters.click();
    await expect(filters).toHaveAttribute("aria-expanded", "true");
    await expect(bar.getByRole("checkbox", { name: "PDF" })).toBeChecked();
    await bar.getByRole("button", { name: "Cancel" }).click();
    await bar.getByRole("button", { name: "Go to results" }).press("Enter");
    await expect(bar.locator("form")).toHaveCount(0);
    await expect(bar.locator(".filter-disclosure")).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    await expect(page.locator(".result-card").first()).toBeFocused();
    await expect(page.locator(".result-card").first()).toBeInViewport();
    await expect(bar.locator(".conditions")).toContainText("CSV");
    await expect(advance(page)).toHaveValue("Next question");
    expect(turns).toHaveLength(1);
  });
}

test("a click in the box as a filter closes gets the next key", async ({
  page,
}) => {
  const gate = hold();
  await fixture(page, async (route) => {
    if (route.request().postDataJSON().edit) await gate.wait;
    await reply(route);
  });
  await page.goto("/?lang=en");
  await search(page);
  const tools = page.locator(".condition-tools");
  await expect(tools).toBeVisible();
  const filters = tools.locator(".filter-disclosure");
  if (await filters.isVisible()) await filters.click();
  await tools.getByRole("button", { name: "Format", exact: true }).click();
  await tools.getByRole("checkbox", { name: "PDF" }).check();
  const sent = page.waitForRequest("**/api/turn");
  await tools.getByRole("button", { name: "Apply and search" }).click();
  await sent;
  await tools.getByRole("button", { name: "Cancel" }).click();
  await expect(tools.locator(".condition-editor")).toHaveCount(0);
  const box = advance(page);
  await expect(box).toBeEditable();
  const { x, y, width, height } = (await box.boundingBox())!;
  await page.mouse.click(x + width / 2, y + height / 2);
  gate.release();
  await composerReady(page);
  await page.keyboard.type("a");
  await expect(box).toHaveValue("a");
  await expect(box).toBeFocused();
});

for (const scenario of ["timer", "wake", "unavailable", "too late"]) {
  test(`the results use the first deadline after ${scenario}`, async ({
    page,
  }) => {
    await pauseClock(page);
    const cards = sampleCards(2).map((card, index) => ({
      ...card,
      rank: index + 1,
      metadata_modified: "2026-10-14",
    }));
    await fixture(page, (route) =>
      reply(
        route,
        results({
          cards,
          parsed_conditions:
            scenario === "unavailable" ? undefined : conditions,
        }),
      ),
    );
    await expireWhenDue(page);
    await page.goto("/?lang=zh-TW");
    const box = page.getByRole("search").getByRole("textbox");
    await box.fill("氣候");
    await submitWithEnter(page);
    await searchEnded(page, 1);
    const warning = page.locator(".results .result-expiry").filter({
      hasText: "這次搜尋將在兩分鐘內到期，結果和條件也會一併消失。",
    });
    await page.clock.fastForward(27 * 60_000);
    await box.fill("再搜尋");
    await box.press("Enter");
    await searchEnded(page, 2);
    await box.fill("下一個問題");
    await expect(warning).toHaveCount(0);
    if (scenario === "timer") {
      await page.clock.fastForward(60_000);
    } else {
      const now = await page.evaluate(() => Date.now());
      const minutes = scenario === "too late" ? 4 : 2;
      await page.clock.setSystemTime(now + minutes * 60_000);
      await page.evaluate(() => {
        document.dispatchEvent(new Event("visibilitychange"));
        window.dispatchEvent(new PageTransitionEvent("pageshow"));
      });
    }
    if (scenario === "too late") {
      await expect(page.locator(".results")).toHaveCount(0);
      await expect(box).toHaveValue("下一個問題");
      return;
    }
    await expect(warning).toHaveCount(1);
    await expect(warning).toBeVisible();
    await expect(box).toBeFocused();
    const link = warning.getByRole("link", { name: "下載清單" });
    if (scenario === "unavailable") {
      await expect(link).toHaveCount(0);
    } else {
      await link.press("Enter");
      await expect(
        page.getByRole("button", { name: "下載清單 CSV" }),
      ).toBeVisible();
      await expect(page.locator(".result-export > summary")).toBeFocused();
    }
    await page.clock.fastForward(2 * 60_000);
    await expect(warning).toHaveCount(0);
    await expect(page.locator(".results")).toHaveCount(0);
    await expect(box).toHaveValue("下一個問題");
  });
}
