import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { activeAlert, anonymousAccess, installClock } from "./access-fixture";
import { composerReady, earlierSearch as action, newSearch } from "./ask";
import {
  advance,
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";
import { sendTurn } from "./fixture-replies";
import { observeLateReply } from "./late-reply";

const trace = {
  enabled: false,
  shared_search_id: null,
  consent_version: "search-trace-v4",
  retention_days: 3,
  capture_status: "disabled",
  deletion_status: "none",
} as const;

async function earlier(
  page: Page,
  beforeResume?: () => Promise<number | void>,
  beforeOverview?: Promise<void>,
  topic = "River water quality",
) {
  const first = results();
  const fresh = results({ cards: sampleCards(5).slice(1) });
  first.state.topic = fresh.state.topic = topic;
  const second = results({ applied_conditions: null });
  second.state.topic = "Birds";
  const searches = [first, second].map(({ state }, index) => ({
    version: index + 1,
    state,
  }));
  await fixture(page, (route) => {
    const { version, edit } = route.request().postDataJSON();
    const question = version === 2 && !edit;
    const result = question
      ? {
          ...second,
          message: { text: "River water quality" },
          search: null,
          earlier_search_version: 1,
        }
      : version === 0
        ? first
        : edit?.version === 1
          ? fresh
          : second;
    return sendTurn(route, {
      version: version + 1,
      search_versions: question
        ? [1, 2]
        : version
          ? [1, 2, 3, 4, 5, 6].slice(Math.max(0, version - 4), version + 1)
          : undefined,
      context_used: { reference_date: "2026-12-25", timezone: "UTC" },
      result,
    });
  });
  if (beforeOverview)
    await page.route("**/api/overview", async (route) => {
      await beforeOverview;
      await route.fallback();
    });
  await page.route("**/api/session", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    if (route.request().headers()["x-search-turn"])
      return route.fulfill({ status: 204 });
    const version = (await beforeResume?.()) ?? 2;
    expect(route.request().headers().authorization).toBe(
      "Bearer english-fixture",
    );
    return route.fulfill({
      json: {
        trace,
        resume: { version, expires_in: 1700, max_turns: 20, searches },
      },
    });
  });
  await page.goto("/?lang=en");
  await search(page);
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(page.locator(".result-card").first()).toContainText(
    "河川水質監測紀錄",
  );
  await composerReady(page);
  await search(page, "Birds");
  await expect(page.locator(".previous-results")).toHaveCount(1);
  await expect(action(page, 1)).toBeEnabled();
  // Until the summary is there, a reload also asks for the last reply.
  const latest = page.locator(".message.assistant").last();
  if (!beforeOverview)
    await expect(latest.locator(".overview-text")).toBeVisible();
}

test("a restored saved topic keeps its help and cannot be shared", async ({
  page,
}) => {
  await earlier(page, undefined, undefined, "suicide rates");
  await page.reload();
  await action(page, 1).click();
  const answer = page.locator(".message.assistant").last();
  await expect(answer.locator(".help-note + .results")).toHaveCount(1);
  await expect(answer.locator('a[href^="tel:"]')).toHaveCount(4);
  await expect(
    page.getByRole("button", { name: "Copy current search" }),
  ).toHaveCount(0);
});

test("headings keep their own topic and filters after a late summary", async ({
  page,
}) => {
  const hold = Promise.withResolvers<void>();
  await earlier(page, undefined, hold.promise);
  const headings = page.locator(".turn-heading");
  // The browser puts a space before the part that only screen readers get.
  const first = "Search results : River water quality, 2020–2025, CSV";
  const last = "Search results : Birds";
  await expect(headings.first()).toHaveAccessibleName(first);
  await expect(headings.last()).toHaveAccessibleName(last);
  await expect(headings.first().locator(".sr-only")).toHaveCount(1);
  hold.resolve();
  await expect(page.locator(".overview-text:visible")).toHaveCount(1);
  await expect(headings.first()).toHaveAccessibleName(first);
  await expect(headings.last()).toHaveAccessibleName(last);
});

test("the earlier list runs once by keyboard and moves focus to the new results", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  await page.emulateMedia({ colorScheme: "dark" });
  await earlier(page);
  await expect(action(page, 1)).toHaveAccessibleName(/River water quality/);
  await expect(action(page, 2)).toHaveCount(0);
  await expect(
    page.getByRole("button", {
      name: /^Search again · 1 question\b/,
    }),
  ).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  const pending = page.waitForRequest("**/api/turn");
  await action(page, 1).press("Enter");
  const body = (await pending).postDataJSON();
  expect(body).toMatchObject({
    version: 2,
    edit: { op: "restore", version: 1 },
  });
  expect(Object.keys(body).sort()).toEqual([
    "edit",
    "locale",
    "timezone",
    "top_k",
    "version",
  ]);
  await expect(page.locator(".turn-heading").last()).toBeFocused();
  await expect(page.locator(".turn-announcement")).not.toBeEmpty();
  await expect(page.locator(".results").last()).toContainText(
    "River water quality",
  );
  await expect(page.locator(".results").last()).not.toContainText(
    "河川水質監測紀錄",
  );
  await expect(action(page, 3)).toHaveCount(0);
  await action(page, 2).click();
  await expect(page.locator(".results").last()).toContainText("Birds");
  await expect(action(page, 4)).toHaveCount(0);
  await action(page, 1).click();
  await expect(page.locator(".results").last()).toContainText(
    "River water quality",
  );
  await action(page, 2).click();
  await expect(page.locator(".results").last()).toContainText("Birds");
  await expect(action(page, 1)).toHaveCount(0);
  await expect(action(page, 6)).toHaveCount(0);
  await expect(
    page.getByRole("button", {
      name: /^Search again · 1 question\b/,
    }),
  ).toHaveCount(4);
});

test("focus follows a restore until the visitor moves away", async ({
  page,
}) => {
  await earlier(page);
  const pending = Promise.withResolvers<void>();
  await page.route("**/api/turn", async (route) => {
    await pending.promise;
    await route.fallback();
  });
  const stop = page.getByRole("button", { name: "Stop waiting" });
  const help = page.locator(".help-link");
  try {
    await action(page, 1).press("Enter");
    await expect(stop).toBeFocused();
    await expect(action(page, 1)).toBeDisabled();
    await help.focus();
  } finally {
    pending.resolve();
  }
  await expect(page.locator(".turn-heading")).toHaveCount(3);
  await expect(stop).toHaveCount(0);
  await expect(help).toBeFocused();
});

test("a removed restore button leaves focus on its own heading", async ({
  page,
}) => {
  await earlier(page);
  const pending = Promise.withResolvers<void>();
  await page.route("**/api/turn", async (route) => {
    await pending.promise;
    await sendTurn(route, {
      version: 3,
      search_versions: [2, 3],
      context_used: { reference_date: "2026-12-25", timezone: "UTC" },
      result: results(),
    });
  });
  try {
    await search(page, "More stations");
    await expect(action(page, 1)).toBeDisabled();
    await action(page, 1).focus();
    await expect(action(page, 1)).toBeFocused();
  } finally {
    pending.resolve();
  }
  await expect(action(page, 1)).toHaveCount(0);
  await expect(page.locator(".turn-heading").first()).toBeFocused();
});

test("a question about an earlier list offers its own restore button", async ({
  page,
}) => {
  await earlier(page);
  await search(page, "What was the second river dataset about?");
  const answer = page.locator(".message.assistant").last();
  await expect(answer).toContainText(
    "If you mean the current list, add “on this page” to your question.",
  );
  await expect(answer).toContainText("River water quality");
  await expect(answer.locator(".result-card")).toHaveCount(0);
  const restore = answer.getByRole("button", {
    name: /^Search again · 1 question \(number 1\): River water quality/,
  });
  await expect(restore).toBeVisible();
  const request = page.waitForRequest("**/api/turn");
  await restore.click();
  expect((await request).postDataJSON()).toMatchObject({
    version: 3,
    edit: { op: "restore", version: 1 },
  });
  await expect(page.locator(".results").last()).toContainText(
    "River water quality",
  );
  await expect(restore).toHaveCount(0);
});

test("a dropped list keeps its notice without the restore button", async ({
  page,
}) => {
  await earlier(page);
  await page.route("**/api/turn", (route) =>
    sendTurn(route, {
      version: 3,
      search_versions: [2],
      context_used: { reference_date: "2026-12-25", timezone: "UTC" },
      result: {
        ...results(),
        message: { text: "River water quality" },
        search: null,
        earlier_search_version: 1,
      },
    }),
  );
  await search(page, "What was the second river dataset about?");
  const answer = page.locator(".message.assistant").last();
  await expect(answer).toContainText("River water quality");
  await expect(action(page, 1)).toHaveCount(0);
});

for (const reload of [false, true]) {
  test(`edit a restored empty search after reload: ${String(reload)}`, async ({
    page,
  }) => {
    await earlier(page);
    if (reload) {
      await page.reload();
      await expect(action(page, 2)).toBeVisible();
    }
    await page.route("**/api/turn", (route) =>
      reply(
        route,
        results({ cards: [], applied_conditions: null, relevant_count: null }),
      ),
    );
    await action(page, 1).click();
    const edit = page.getByRole("button", { name: "Edit search", exact: true });
    await edit.click();
    await expect(advance(page)).toHaveValue(
      reload ? "River water quality" : "Find river monitoring data",
    );
  });
}

test("a failed question after reload does not announce missing cards", async ({
  page,
}) => {
  await earlier(page);
  await page.reload();
  await expect(action(page, 2)).toBeVisible();
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      status: 503,
      json: { error: { code: "upstream_unavailable" } },
    }),
  );
  await search(page, "Only CSV");
  await expect(page.locator(".state-notice")).toContainText(
    "We couldn’t complete your search.",
  );
  await expect(page.locator(".result-card")).toHaveCount(0);
});

test("a new result after reload offers just the current search", async ({
  page,
}) => {
  await earlier(page);
  await page.reload();
  await expect(action(page, 2)).toBeVisible();
  await page.route("**/api/turn", (route) => reply(route));
  await search(page, "Only CSV");
  const current = page.getByRole("button", { name: "Copy current search" });
  await expect(current).toHaveCount(1);
  await expect(
    page.locator(".message.assistant").last().getByRole("button", {
      name: "Copy current search",
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Copy link", exact: true }),
  ).toHaveCount(0);
  await current.click();
  await expect(page.locator(".copy-preview")).toContainText("CSV");
});

test("reload uses the server’s searches and a reset clears them", async ({
  page,
}) => {
  await earlier(page);
  await page.reload();
  await expect(page.locator(".state-notice")).toHaveText(
    "The page was reloaded. You can go on asking, or go back to an earlier search.",
  );
  await expect(page.locator(".previous-results").last()).toContainText("Birds");
  await expect(page.locator(".result-card")).toHaveCount(0);
  await expect(page.getByText("View previous results")).toHaveCount(0);
  await expect(page.locator(".previous-results > summary")).toHaveCount(0);
  await expect(action(page, 1)).toHaveText("Search again · 1 question");
  // The results of the last search are gone from the page too.
  await expect(action(page, 2)).toBeVisible();
  await action(page, 1).click();
  await expect(page.locator(".results").last()).toContainText(
    "River water quality",
  );
  await expect(action(page, 2)).toBeVisible();
  await newSearch(page, "en").click();
  await expect(page.locator(".message")).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("textbox")).toBeEnabled();
  await expect(page.locator(".message")).toHaveCount(0);
});

const handle = (page: Page) =>
  page.evaluate(() => sessionStorage.getItem("depositar.search"));

for (const navigation of ["reload", "discard", "back", "hidden reply"]) {
  test(`first reply survives ${navigation} without resending`, async ({
    page,
  }) => {
    const posted = Promise.withResolvers<string>();
    const release = Promise.withResolvers<void>();
    const result = results();
    const posts: string[] = [];
    await fixture(page, async (route) => {
      expect(route.request().headers().accept).toBe(
        "application/json; depositar-fields=1",
      );
      const header = route.request().headers()["x-search-turn"];
      posts.push(header);
      posted.resolve(header.replace(/^v2:/, ""));
      if (navigation === "hidden reply") return reply(route, result);
      await release.promise;
      return route.abort().catch(() => {});
    });
    await page.route("**/api/session", (route) => {
      const request = route.request();
      if (request.method() !== "GET") return route.fallback();
      const header = request.headers()["x-search-turn"];
      if (header)
        return sendTurn(route, {
          version: 1,
          context_used: { reference_date: "2026-12-25", timezone: "UTC" },
          result,
          search_versions: [1],
          trace,
        });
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
    await page.goto("/?lang=en");
    if (navigation === "hidden reply") {
      await page.evaluate(() => {
        Object.defineProperty(document, "hidden", { value: true });
        document.dispatchEvent(new Event("visibilitychange"));
      });
    }
    await search(page, "private question");
    try {
      const attempt = await posted.promise;
      if (navigation === "hidden reply")
        await expect(page.locator(".results")).toHaveCount(1);
      expect(await handle(page)).toContain(attempt.split(":")[1]);
      expect(await handle(page)).not.toContain("private question");
      const lookup = page.waitForRequest(
        (request) => request.headers()["x-search-turn"] === attempt,
      );
      if (navigation === "reload") await page.reload();
      if (navigation === "discard" || navigation === "hidden reply") {
        await page.addInitScript(() => {
          Object.defineProperty(document, "wasDiscarded", { value: true });
        });
        await page.goto("/?lang=en&discarded=1");
      }
      if (navigation === "back")
        await page.evaluate(() => {
          for (const event of ["pagehide", "pageshow"])
            window.dispatchEvent(
              new PageTransitionEvent(event, { persisted: true }),
            );
        });
      expect((await lookup).method()).toBe("GET");
      expect((await lookup).headers().accept).toBe(
        "application/json; depositar-fields=1",
      );
      await expect(page.locator(".result-card").first()).toContainText(
        "河川水質監測紀錄",
      );
      await expect(page.locator(".previous-results")).toHaveCount(0);
      // The summary can still be on its way.
      await expect.poll(() => handle(page)).toBeNull();
      expect(posts).toHaveLength(1);
    } finally {
      release.resolve();
    }
  });
}

test("discard during a follow-up keeps searches", async ({ page }) => {
  await earlier(page);
  const gate = Promise.withResolvers<void>();
  await page.route("**/api/turn", async (route) => {
    await gate.promise;
    await route.abort().catch(() => {});
  });
  const sent = page.waitForRequest("**/api/turn");
  await search(page, "New question");
  await sent;
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { value: true });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  try {
    expect(await handle(page)).toMatch(
      /^\d+:english-fixture:2:10:[0-9a-f]{32}:v2$/,
    );
    await page.reload();
    await expect(action(page, 2)).toBeVisible();
    expect(await handle(page)).toBeNull();
  } finally {
    gate.resolve();
  }
});

test("a turn finishing while hidden survives discard without a second POST", async ({
  page,
}) => {
  const posts: string[] = [];
  const reads: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path === "/api/turn") posts.push(request.method());
    if (path === "/api/session" && request.method() === "GET") reads.push(path);
  });
  await page.addInitScript(() => {
    Object.defineProperty(document, "wasDiscarded", { value: true });
  });
  // Hide the tab before the first reply and leave it hidden through the
  // second. The test never sends pagehide to trigger the save.
  await page.addInitScript(() => {
    Object.defineProperty(document, "hidden", {
      value: true,
      configurable: true,
    });
  });
  await earlier(page);
  await expect
    .poll(() => handle(page))
    .toMatch(/^\d+:english-fixture:1:10:[0-9a-f]{32}:v2$/);
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", {
      value: false,
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(await handle(page)).toBeNull();
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", {
      value: true,
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(await handle(page)).toMatch(/^\d+:english-fixture$/);
  await page.goto("/?lang=en&discarded=1");
  await expect(action(page, 2)).toBeVisible();
  expect(posts).toEqual(["POST", "POST"]);
  expect(reads).toEqual(["/api/session"]);
});

const retry = (page: Page) =>
  page.getByRole("button", { name: "Try again", exact: true });

for (const cause of ["offline", "503", "invalid", "timeout"])
  test(`reload (${cause}) retries only the read`, async ({ page }) => {
    let reads = 0;
    await earlier(page);
    await page.route("**/api/session", (route) => {
      if (route.request().method() !== "GET" || ++reads > 1)
        return route.fallback();
      if (cause === "offline") return route.abort("internetdisconnected");
      if (cause === "timeout") return route.abort("timedout");
      if (cause === "invalid") return route.fulfill({ json: {} });
      return route.fulfill({
        status: 503,
        json: { error: { code: "session_store_unavailable" } },
      });
    });
    const posts: unknown[] = [];
    await page.route("**/api/turn", (route) => {
      posts.push(route.request().postDataJSON());
      expect(route.request().headers().authorization).toBe(
        "Bearer english-fixture",
      );
      return route.fallback();
    });
    await page.reload();
    await expect(activeAlert(page)).toContainText("couldn’t load");
    await expect(advance(page)).toBeDisabled();
    expect(await handle(page)).toMatch(/^\d+:english-fixture$/);
    expect(reads).toBe(1);
    await retry(page).click();
    await expect(action(page, 1)).toHaveAccessibleName(/CSV/);
    await expect(action(page, 2)).toHaveAccessibleName(/Birds/);
    await expect(page.locator(".previous-results")).toHaveCount(2);
    expect(await handle(page)).toBeNull();
    expect(posts).toEqual([]);
    await search(page, "What was the second river dataset about?");
    await expect(page.locator(".message.assistant").last()).toContainText(
      "River water quality",
    );
    expect(reads).toBe(2);
    expect(posts).toEqual([
      expect.objectContaining({
        version: 2,
        query: "What was the second river dataset about?",
      }),
    ]);
  });

test("a saved search keeps the focus and the word typed across both reads", async ({
  page,
}) => {
  const access = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  await earlier(page, () => resume.promise);
  await page.route("**/api/access", async (route) => {
    await access.promise;
    return route.fallback();
  });
  await page.reload();
  const box = advance(page);
  await box.fill("Birds");
  const read = page.waitForRequest("**/api/session");
  access.resolve();
  await read;
  await expect(page.locator(".search-progress")).toBeVisible();
  await expect(box).toBeFocused();
  await page.keyboard.type(" and more");
  resume.resolve();
  await expect(action(page, 1)).toBeVisible();
  await expect(box).toBeFocused();
  await expect(box).toHaveValue("Birds and more");
});

test("stopping a reload before a session opens keeps the draft", async ({
  page,
}) => {
  const hold = Promise.withResolvers<void>();
  await earlier(page, () => hold.promise);
  await page.reload();
  const box = advance(page);
  await expect(page.locator(".search-progress")).toBeVisible();
  await box.fill("Birds");
  await page.getByRole("button", { name: "Stop waiting" }).click();
  await expect(box).toHaveValue("Birds");
  await expect(retry(page)).toBeVisible();
  hold.resolve();
  await retry(page).click();
  await expect(action(page, 1)).toBeVisible();
  await expect(box).toHaveValue("Birds");
});

test("an expired search keeps the draft typed during access", async ({
  page,
}) => {
  await earlier(page);
  const gate = Promise.withResolvers<void>();
  await page.route("**/api/access", async (route) => {
    await gate.promise;
    return route.fallback();
  });
  await page.route("**/api/session", (route) =>
    route.fulfill({
      status: 410,
      json: { error: { code: "session_expired" } },
    }),
  );
  await page.reload();
  await advance(page).fill("Birds in 2024");
  gate.resolve();
  await expect(activeAlert(page)).toContainText("no longer kept");
  await expect(advance(page)).toHaveValue("Birds in 2024");
  await expect(page.getByRole("search").getByRole("button")).toBeEnabled();
  await expect(page.locator(".message")).toHaveCount(0);
});

test("a failed access check keeps the search for retry", async ({ page }) => {
  await earlier(page);
  await page.route("**/api/access", (route) => route.abort(), { times: 1 });
  await page.reload();
  await expect(retry(page)).toBeVisible();
  expect(await handle(page)).toMatch(/english-fixture$/);
  await retry(page).click();
  await expect(action(page, 1)).toHaveAccessibleName(/CSV/);
  expect(await handle(page)).toBeNull();
});

for (const outcome of ["expired", "empty", "abandon", "deadline", "identity"]) {
  test(`a reload clears the handle on ${outcome}`, async ({ page }) => {
    await installClock(page, new Date("2026-12-24T12:00:00Z"));
    await earlier(page);
    let reads = 0;
    const held = Promise.withResolvers<void>();
    await page.route("**/api/session", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      reads++;
      await held.promise;
      if (outcome === "empty") return route.fulfill({ json: { trace } });
      const [status, code] =
        outcome === "expired" ? [410, "session_expired"] : [503, "unavailable"];
      return route.fulfill({ status, json: { error: { code } } });
    });
    // The tab also keeps the last question until its summary is complete.
    await expect.poll(() => handle(page)).toBeNull();
    await page.reload();
    const next = outcome === "abandon" ? "Which stations measure rain?" : "";
    await advance(page).fill(next);
    held.resolve();
    if (outcome === "empty" || outcome === "expired") {
      await expect(activeAlert(page)).toContainText("no longer kept");
    } else await expect(retry(page)).toBeVisible();
    if (outcome === "abandon")
      await page.getByRole("button", { name: "Start a new search" }).click();
    if (outcome === "deadline") await page.clock.fastForward(10_800_000);
    if (outcome === "identity") {
      await page.route("**/api/access", (route) =>
        route.fulfill({ json: anonymousAccess }),
      );
      await retry(page).click();
      await expect(activeAlert(page)).toContainText("access was renewed");
    }
    if (outcome === "deadline")
      await expect(activeAlert(page)).toContainText("no longer kept");
    await expect(advance(page)).toBeEnabled();
    await expect(advance(page)).toHaveValue(next);
    expect(await handle(page)).toBeNull();
    expect(reads).toBe(1);
    await page.reload();
    await composerReady(page);
    expect(reads).toBe(1);
  });
}

test("stopping recovery keeps earlier searches and drops only the lookup", async ({
  page,
}) => {
  await earlier(page);
  const held = Promise.withResolvers<void>();
  await page.route("**/api/session", async (route) => {
    if (!route.request().headers()["x-search-turn"]) return route.fallback();
    await held.promise;
    return route.abort().catch(() => {});
  });
  await page.route("**/api/turn", () => {});
  const posted = page.waitForRequest("**/api/turn");
  await search(page, "Only CSV");
  await posted;
  try {
    await page.reload();
    await expect(
      page
        .locator(".search-progress")
        .getByText("Checking the status of your search. Please wait.", {
          exact: true,
        }),
    ).toHaveCount(1);
    await page.getByRole("button", { name: "Stop waiting" }).click();
    await expect(action(page, 1)).toBeVisible();
    await expect(action(page, 2)).toBeVisible();
    await expect(activeAlert(page)).toHaveText("Stopped waiting.");
    await expect(advance(page)).toBeEnabled();
    await page.reload();
    await expect(action(page, 2)).toBeVisible();
  } finally {
    held.resolve();
  }
});

for (const recovered of [true, false]) {
  test(`recovery at the turn limit keeps the outcome (${String(recovered)})`, async ({
    page,
  }) => {
    await earlier(page, async () => 20);
    await page.route("**/api/session", (route) => {
      if (!route.request().headers()["x-search-turn"]) return route.fallback();
      if (!recovered)
        return route.fulfill({ json: { status: "failed", trace } });
      return sendTurn(route, {
        version: 20,
        result: results(),
        context_used: { reference_date: "2026-12-25", timezone: "UTC" },
        trace,
      });
    });
    await page.addInitScript(() => {
      const key = "depositar.search";
      const expires = String(Date.now() + 1_000_000);
      sessionStorage.setItem(
        key,
        `${expires}:english-fixture:19:10:${"a".repeat(32)}`,
      );
    });
    await page.reload();
    await expect(activeAlert(page)).toContainText(
      recovered
        ? "This is the answer from before the reload"
        : "started but didn’t finish",
    );
    await expect(activeAlert(page)).toContainText("20-question limit");
    await expect(advance(page)).toBeDisabled();
  });
}

test("a reload during a question keeps the earlier searches", async ({
  page,
}) => {
  await earlier(page);
  await page.route("**/api/turn", () => {});
  const sent = page.waitForRequest("**/api/turn");
  await search(page, "Only CSV");
  await sent;
  await page.reload();
  await expect(page.locator(".state-notice")).toContainText(
    "don’t know whether your question was answered",
  );
  await expect(action(page, 1)).toBeVisible();
  await expect(action(page, 2)).toBeVisible();
});

test("reload checks after two extensions", async ({ page }) => {
  await installClock(page, new Date("2026-12-24T12:00:00Z"));
  await earlier(page);
  await page.clock.setSystemTime(new Date("2026-12-24T13:01:00Z"));
  await page.reload();
  await expect(action(page, 1)).toBeVisible();
  await composerReady(page);
  expect(await handle(page)).toBeNull();
});

for (const navigation of ["reload", "back"]) {
  test(`${navigation} during retry keeps one copy of the search`, async ({
    page,
  }) => {
    const hold = Promise.withResolvers<void>();
    let reads = 0;
    await earlier(page, async () => {
      if (++reads === 2) await hold.promise;
    });
    await page.route("**/api/session", (route) => {
      if (route.request().method() !== "GET" || reads) return route.fallback();
      reads++;
      return route.abort();
    });
    await page.reload();
    await retry(page).click();
    await expect.poll(() => reads).toBe(2);
    try {
      if (navigation === "reload") await page.reload();
      else
        await page.evaluate(() => {
          for (const event of ["pagehide", "pageshow"])
            window.dispatchEvent(
              new PageTransitionEvent(event, { persisted: true }),
            );
        });
      await expect(action(page, 1)).toBeVisible();
      expect(reads).toBe(3);
    } finally {
      hold.resolve();
    }
    await expect(page.locator(".previous-results")).toHaveCount(2);
    expect(await handle(page)).toBeNull();
  });
}

test("two tabs recover the current version without resending a turn", async ({
  page,
  context,
}) => {
  const other = await context.newPage();
  await earlier(page);
  let current = 2;
  await earlier(other, async () => current);
  await page.reload();
  await other.reload();
  await expect(action(page, 2)).toBeVisible();
  await expect(action(other, 2)).toBeVisible();
  await search(page, "What was the second river dataset about?");
  await expect(page.locator(".message.assistant").last()).toContainText(
    "River water quality",
  );

  current = 3;
  const turns: number[] = [];
  const conflict = {
    status: 409,
    json: { error: { code: "session_changed" } },
  };
  await other.route("**/api/turn", (route) => {
    const { version } = route.request().postDataJSON();
    turns.push(version);
    return version === 2 ? route.fulfill(conflict) : route.fallback();
  });
  await other.route("**/api/session", (route) => {
    if (route.request().headers()["x-search-turn"])
      return route.fulfill(conflict);
    return route.fallback();
  });
  await search(other, "Only CSV");
  await expect(retry(other)).toBeVisible();
  await retry(other).click();
  await composerReady(other);
  await expect(action(other, 2)).toBeVisible();
  await expect(advance(other)).toHaveValue("Only CSV");
  await expect(other.locator(".state-notice")).toHaveText(
    "This is the latest version of your search.",
  );
  expect(turns).toEqual([2]);
  await advance(other).press("Enter");
  await expect(other.locator(".result-card").first()).toBeVisible();
  expect(turns).toEqual([2, 3]);
});

test("a stopped conflict loads the latest search with both drafts", async ({
  page,
}) => {
  let version = 2;
  await earlier(page, async () => version);
  const sent = Promise.withResolvers<void>();
  const turns: number[] = [];
  await page.route("**/api/turn", async (route) => {
    turns.push(route.request().postDataJSON().version);
    sent.resolve();
  });
  await page.route("**/api/session", (route) =>
    route.request().headers()["x-search-turn"]
      ? route.fulfill({
          status: 409,
          json: { error: { code: "session_changed" } },
        })
      : route.fallback(),
  );
  await search(page, "Only CSV");
  await sent.promise;
  await advance(page).fill("More stations");
  await page.getByRole("button", { name: "Stop waiting" }).click();
  version = 3;
  const check = page.getByRole("button", { name: "Check for results" });
  await check.click();
  await expect(retry(page)).toBeVisible();
  await expect(check).toHaveCount(0);
  await retry(page).click();
  await expect(page.locator(".state-notice")).toHaveText(
    "This is the latest version of your search.",
  );
  await expect(advance(page)).toHaveValue("More stations");
  await expect(page.locator(".switch-question")).toContainText("Only CSV");
  expect(turns).toEqual([2]);
});

test("a dropped search loses its button without offering a retry", async ({
  page,
}) => {
  await earlier(page);
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      status: 422,
      json: { error: { code: "earlier_search_unavailable" } },
    }),
  );
  await action(page, 1).press("Enter");
  await expect(activeAlert(page)).toContainText("no longer kept");
  await expect(action(page, 1)).toHaveCount(0);
  await expect(page.getByRole("button", { name: /retry/i })).toHaveCount(0);
  await composerReady(page);
  await expect(page.getByRole("textbox")).toBeFocused();
});

for (const reason of ["stop", "restore"] as const)
  test(`a late reload cannot bring back searches after ${reason}`, async ({
    page,
  }) => {
    let release = () => {};
    const hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    await earlier(page, () => hold);
    const processed = await observeLateReply(page, "GET", "/api/session");
    try {
      await page.reload();
      const stop = page.getByRole("button", { name: "Stop waiting" });
      await expect(stop).toBeVisible();
      if (reason === "stop") {
        await advance(page).fill("Fresh search");
        await stop.press("Enter");
        await expect(retry(page)).toBeVisible();
        await page.getByRole("button", { name: "Start a new search" }).click();
        await expect(advance(page)).toHaveValue("Fresh search");
      } else {
        await page.evaluate(() => {
          window.dispatchEvent(
            new PageTransitionEvent("pageshow", { persisted: true }),
          );
        });
      }
      await expect(page.getByRole("textbox")).toBeEnabled();
      release();
      await processed();
      await search(page, "Fresh search");
      await expect(page.locator(".result-card").first()).toBeVisible();
      await expect(page.locator(".previous-results")).toHaveCount(0);
      await expect(page.locator(".message")).toHaveCount(2);
    } finally {
      release();
    }
  });
