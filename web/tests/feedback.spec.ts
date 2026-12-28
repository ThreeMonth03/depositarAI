import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { reportInteraction } from "../src/api/endpoints";
import { privateAccess } from "./access-fixture";
import { composerReady, openDetails, submit } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";
import { serveAccess } from "./fixture-replies";

test("feedback waits for the site's decision on the proof", async () => {
  const original = globalThis.fetch;
  const proofs = { answer: "answer", cards: ["first", "second"] };
  let body: unknown;
  globalThis.fetch = async (_, init) => {
    body = JSON.parse(String(init?.body));
    return Response.json({ error: { code: "unavailable" } }, { status: 503 });
  };
  try {
    const action = {
      action: "not_relevant",
      rank: 2,
      dataset_id: "water-1",
    } as const;
    const sent = reportInteraction(action, "session", 3, proofs);
    await expect(sent).rejects.toMatchObject({ status: 503 });
    expect(body).toEqual({ ...action, version: 3, proof: "second" });
  } finally {
    globalThis.fetch = original;
  }
});

async function ask(page: Page, query: string) {
  const turn = page.waitForResponse("**/api/turn");
  await submit(page, query);
  return (await turn).json();
}

async function expectNoClipping(page: Page) {
  const overflowing = await page
    .locator(".answer-feedback:visible, .card-actions:visible")
    .evaluateAll(
      (rows) => rows.filter((row) => row.scrollWidth > row.clientWidth).length,
    );
  expect(overflowing).toBe(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    page.viewportSize()!.width,
  );
}

for (const [size, viewport] of Object.entries({
  desktop: { width: 1280, height: 900 },
  mobile: { width: 390, height: 844 },
})) {
  test(`sends first-party feedback and result clicks on ${size}`, async ({
    context,
    page,
    baseURL,
  }) => {
    const origin = new URL(baseURL!).origin;
    const externalRequests: string[] = [];
    const actions: string[] = [];
    await context.route("**/*", (route) => {
      const url = new URL(route.request().url());
      if (url.origin === origin) return route.continue();
      // Let the test activate the result link without contacting its host.
      if (!route.request().isNavigationRequest())
        externalRequests.push(url.origin);
      return route.abort();
    });
    page.on("request", (request) => {
      if (request.url() === `${origin}/api/interactions`)
        actions.push(request.postDataJSON().action);
    });

    await page.setViewportSize(viewport);
    await page.goto("/");
    const response = await ask(page, "颱風路徑");
    const answer = page.locator(".message.assistant").last();
    const card = answer.locator(".result-card").first();
    const overview = answer.getByRole("region", { name: "AI 摘要" });
    const feedback = overview.getByRole("group", {
      name: "這次結果有幫助嗎？",
    });
    const irrelevant = card.getByRole("button", {
      name: "這筆不相關",
    });
    const helpful = feedback.getByRole("button", {
      name: "有幫助",
      exact: true,
    });
    const notHelpful = feedback.getByRole("button", { name: "沒幫助" });
    await expect(feedback).toContainText("這次結果有幫助嗎？");
    await expect(
      overview.locator(".overview-footer > .answer-feedback"),
    ).toBeVisible();
    await openDetails(card);
    await expect(irrelevant).toHaveText("這筆不相關");
    await expectNoClipping(page);
    await answer.screenshot({
      path: `test-results/ui-preview/feedback-${size}.png`,
    });

    const interaction = () => page.waitForResponse("**/api/interactions");
    const action = size === "desktop" ? "helpful" : "not_helpful";
    const selected = action === "helpful" ? helpful : notHelpful;
    const other = action === "helpful" ? notHelpful : helpful;
    const vote = interaction();
    await selected.press("Enter");
    expect((await vote).status()).toBe(204);
    expect((await vote).request().postDataJSON()).toMatchObject({
      version: 1,
      action,
    });
    await expect(selected).toBeFocused();
    await expect(selected).toHaveCSS("outline-width", "2px");
    await expect(selected).toHaveAttribute("aria-pressed", "true");
    await expect(selected.locator('[aria-hidden="true"]')).toHaveText("✓");
    await expect(feedback.getByRole("status")).toHaveText("謝謝回饋");
    await expect(selected).toBeDisabled();
    await selected.press("Space");
    await expect(other).toBeEnabled();
    const changedVote = interaction();
    await other.press("Space");
    expect((await changedVote).status()).toBe(204);
    const replacement = action === "helpful" ? "not_helpful" : "helpful";
    expect((await changedVote).request().postDataJSON()).toMatchObject({
      version: 1,
      action: replacement,
    });
    await expect(other).toHaveAttribute("aria-pressed", "true");
    await expect(selected).toHaveAttribute("aria-pressed", "false");
    await expect(other.locator('[aria-hidden="true"]')).toHaveText("✓");
    await expect(selected.locator('[aria-hidden="true"]')).toHaveCount(0);
    await other.press("Space");

    const flag = interaction();
    await irrelevant.press("Space");
    expect((await flag).status()).toBe(204);
    expect((await flag).request().postDataJSON()).toMatchObject({
      version: 1,
      action: "not_relevant",
      dataset_id: response.result.search.cards[0].dataset_id,
      rank: 1,
    });
    const reported = card.getByRole("button", { name: "已回報" });
    await expect(reported).toBeDisabled();
    await expect(reported).toBeFocused();
    await expect(reported).toHaveCSS("outline-width", "2px");
    await reported.press("Space");
    await page.keyboard.press("Shift+Tab");
    await expect(
      card.getByRole("link", { name: /^完整度說明：/ }),
    ).toBeFocused();
    await expectNoClipping(page);
    await answer.screenshot({
      path: `test-results/ui-preview/feedback-${size}-submitted.png`,
    });

    const click = interaction();
    await card.getByRole("link").first().press("Enter");
    expect((await click).status()).toBe(204);
    expect((await click).request().postDataJSON()).toMatchObject({
      version: 1,
      action: "result_click",
      dataset_id: response.result.search.cards[0].dataset_id,
      rank: 1,
    });
    expect(actions).toEqual([
      action,
      replacement,
      "not_relevant",
      "result_click",
    ]);
    expect(externalRequests).toEqual([]);
    await ask(page, "改用 CSV");
    const previous = page.locator(".message.assistant").first();
    await previous.locator(".previous-results > summary").first().click();
    await expect(previous.getByText("謝謝回饋")).toBeVisible();
    const earlier = previous.locator(".result-card").first();
    await openDetails(earlier);
    await expect(
      earlier.getByRole("button", { name: "已回報" }),
    ).toBeDisabled();
  });
}

test("a middle click on the dataset or a file of a card counts as opening it", async ({
  page,
  context,
}) => {
  const dataset = "https://data.depositar.io/dataset/water-0";
  // An empty page: a new tab whose request is aborted crashes now and then.
  await context.route(dataset + "**", (route) =>
    route.fulfill({ contentType: "text/html", body: "" }),
  );
  const cards = sampleCards(1);
  cards[0].url = dataset;
  cards[0].matched_resources = [
    { name: "stations.pdf", format: "PDF", url: dataset + "/resource/a" },
  ];
  const id = "11111111-1111-4111-8111-111111111111";
  cards[0].resource_context = [
    {
      resource_id: id,
      name: "stations.csv",
      format: "CSV",
      url: `${dataset}/resource/${id}`,
      columns: ["Station"],
      excerpt: "",
    },
  ];
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: 1 })),
  );
  await page.goto("/?lang=en");
  await search(page);
  const card = page.locator(".result-card");
  const names = [cards[0].title, "stations.pdf", "stations.csv"];
  // The closed card has just the best file, and the details have all of them.
  await expect(card.getByRole("link", { name: names[2] })).toBeHidden();
  for (const name of [names[1], ...names]) {
    const sent = page.waitForRequest("**/api/interactions");
    await card
      .getByRole("link", { name, exact: name === cards[0].title })
      .click({ button: "middle" });
    expect((await sent).postDataJSON()).toMatchObject({
      action: "result_click",
      dataset_id: "water-0",
      rank: 1,
    });
    if (name === names[1] && !(await card.locator("dl").isVisible()))
      await openDetails(card);
  }
});

test("places answer feedback after the results when there is no overview", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "火星探測影像");
  const panel = page.locator(".message.assistant .results");
  await panel
    .getByRole("button", { name: "查看其他 5 筆可能相關的結果" })
    .press("Enter");
  await expect(panel.locator(".result-card").first()).toBeVisible();
  await expect(panel.getByRole("region", { name: "AI 摘要" })).toHaveCount(0);
  await expect(
    panel.locator(".more-results ~ .answer-feedback"),
  ).toHaveAttribute("aria-label", "這次結果有幫助嗎？");
});

test("a second card needs its own proof after a later search", async ({
  page,
}) => {
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await search(page);
  const first = page.locator(".message.assistant").first();
  await expect(first.locator(".result-card:visible")).toHaveCount(2);
  await search(page, "Find lake data");
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  await first.locator(".previous-results > summary").press("Enter");
  const card = first.locator(".result-card").nth(1);
  const posted = page.waitForResponse("**/api/interactions");
  await openDetails(card);
  await card.getByRole("button", { name: "Not relevant" }).click();
  const response = await posted;
  expect(response.request().postDataJSON()).toMatchObject({
    version: 1,
    rank: 2,
    dataset_id: "water-1",
    action: "not_relevant",
  });
  expect(response.status()).toBe(204);
});

test("a count under manual summaries is announced once as text", async ({
  page,
}) => {
  const text = "The catalog has 5 datasets.";
  const count = {
    ...results(),
    catalog_count: true as const,
    state: { topic: "", time: null, formats: null },
    message: { text },
    search: null,
  };
  const requests: string[] = [];
  await fixture(page, (route) =>
    reply(route, count, {}, { "X-Search-Summary": "manual" }),
  );
  page.on("request", (request) => {
    if (request.url().endsWith("/api/overview")) requests.push(request.url());
  });
  await page.goto("/?lang=en");
  await search(page, "How many datasets?");
  await expect(page.locator(".message-text").last()).toHaveText(text);
  await expect(page.locator(".turn-announcement")).toHaveText(text);
  await expect(
    page.locator(".overview, .results, .answer-feedback"),
  ).toHaveCount(0);
  expect(requests).toEqual([]);
});

test("a missing dataset draft includes the version alone", async ({ page }) => {
  const data_version = "data-" + "b".repeat(24);
  await fixture(page, (route) =>
    reply(route, results({ cards: [], relevant_count: 0, data_version })),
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
  await search(page, "private words & body=secret");
  const link = page.locator(".results").getByRole("link", {
    name: "Is a dataset missing here?",
  });
  await expect(link).toBeVisible();
  const draft = new URL((await link.getAttribute("href"))!);
  expect(draft.pathname).toBe(["help", "example.test"].join("@"));
  expect(draft.searchParams.get("body")).toBe(
    "Catalog version: " + data_version,
  );
  expect(draft.href).not.toContain("secret");
});

test("empty lists each accept their own vote", async ({ page }) => {
  await fixture(page, (route) =>
    reply(route, results({ cards: [], relevant_count: 0 })),
  );
  await page.goto("/?lang=en");
  const answers = page.locator(".message.assistant");
  for (const version of [1, 2]) {
    await composerReady(page);
    await search(page);
    await expect(answers).toHaveCount(version);
    const answer = answers.last();
    await expect(answer.locator(".result-card")).toHaveCount(0);
    await expect(answer.locator(".answer-feedback")).toHaveCount(1);
    const feedback = answer.getByRole("group", {
      name: "Were these results helpful?",
    });
    await expect(feedback).toBeVisible();
    const vote = page.waitForRequest("**/api/interactions");
    await feedback.getByRole("button", { name: "No" }).press("Enter");
    expect((await vote).postDataJSON()).toMatchObject({
      version,
      action: "not_helpful",
    });
    await expect(feedback.getByRole("status")).toHaveText(
      "Thank you for your feedback",
    );
  }
  await answers.first().locator(".previous-results > summary").press("Enter");
  await expect(page.locator(".answer-feedback:visible")).toHaveCount(2);
});

test("a late summary keeps the vote and its keyboard focus", async ({
  page,
}) => {
  const pending = Promise.withResolvers<void>();
  await fixture(page, (route) => reply(route));
  await page.route("**/api/overview", async (route) => {
    await pending.promise;
    await route.fallback();
  });
  await page.goto("/?lang=en");
  await search(page);
  const answer = page.locator(".message.assistant");
  const feedback = answer.locator(".answer-feedback");
  const yes = feedback.getByRole("button", { name: "Yes" });
  try {
    await expect(answer.locator(".overview-status")).toBeVisible();
    await yes.press("Enter");
    await expect(yes).toHaveAttribute("aria-pressed", "true");
  } finally {
    pending.resolve();
  }
  await expect(answer.locator(".overview-text")).toBeVisible();
  await expect(feedback).toHaveCount(1);
  await expect(yes).toBeFocused();
  await expect(yes).toHaveAttribute("aria-pressed", "true");
});
