// A visitor can type in every state. Only sending waits.
import type { Locator, Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import {
  activeAlert,
  anonymousAccess,
  expiredSession,
  pauseClock,
} from "./access-fixture";
import { composerReady, keepQuestion, searchEnded } from "./ask";
import { advance, fixture, results, search, turnBody } from "./english-fixture";
import { sendAccess, sendTurn } from "./fixture-replies";
import {
  completedReplies,
  installAPI,
  openTrace,
  shareSearch,
  status as traceStatus,
} from "./trace-fixture";

const draft = "Lake levels in 2024";

type Answer = (route: Route) => Promise<void>;

const refuse =
  (status: number, code: string): Answer =>
  (route) =>
    route.fulfill({ status, json: { error: { code } } });
const lose: Answer = (route) => route.abort();
const knowsNothing: Answer = (route) => route.fulfill({ status: 204 });
const servesGuests: Answer = (route) => sendAccess(route, anonymousAccess);

/** A site that answers as usual, except where a test gives it an answer. */
async function openSite(page: Page) {
  const site = {
    turns: [] as { query: string; version: number }[],
    // The version of the search that another tab or a reload finds.
    saved: 1,
    questions: 20,
    access: undefined as Answer | undefined,
    open: undefined as Answer | undefined,
    read: undefined as Answer | undefined,
    lookUp: undefined as Answer | undefined,
    turn: undefined as Answer | undefined,
  };
  await fixture(page, (route) => {
    const { query, version } = route.request().postDataJSON();
    site.turns.push({ query, version });
    return site.turn ? site.turn(route) : sendAnswer(route, version);
  });
  await page.route("**/api/access", (route) =>
    (site.access ?? ((usual) => usual.fallback()))(route),
  );
  await page.route("**/api/session", (route) => {
    const request = route.request();
    if (request.method() === "POST")
      return site.open
        ? site.open(route)
        : route.fulfill({
            json: {
              token: "typing",
              version: 0,
              expires_in: 1800,
              max_turns: site.questions,
            },
          });
    if (request.method() !== "GET") return route.fallback();
    if (request.headers()["x-search-turn"])
      return (site.lookUp ?? knowsNothing)(route);
    return site.read ? site.read(route) : sendSaved(route, site.saved);
  });
  return site;
}

/** The page can come back to the searches that the site names here. */
function sendAnswer(route: Route, version: number) {
  const search_versions = Array.from({ length: version + 1 }, (_, i) => i + 1);
  return sendTurn(route, { ...turnBody(version), search_versions });
}

type Site = Awaited<ReturnType<typeof openSite>>;

function sendSaved(route: Route, version: number) {
  const searches = Array.from({ length: version }, (_, index) => ({
    version: index + 1,
    state: results().state,
  }));
  return route.fulfill({
    json: {
      trace: traceStatus(),
      resume: { version, expires_in: 1700, max_turns: 20, searches },
    },
  });
}

const click = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true }).click();

async function searchOnce(page: Page) {
  await page.goto("/?lang=en");
  await search(page);
  await searchEnded(page, 1);
  // Until the summary is there, a reload also asks for the last reply.
  await expect(page.locator(".overview-text")).toBeVisible();
}

/** The site checks the browser from now on, until the visitor was there. */
async function checkBrowser(page: Page, site: Site) {
  const challenge = refuse(403, "challenge_required");
  site.access = site.open = site.turn = challenge;
  let visits = 0;
  await page.route(
    (url) => url.pathname === "/verify",
    (route) => {
      // The first visit happens by itself and doesn't help.
      if (++visits > 1) {
        site.access = servesGuests;
        site.open = site.turn = undefined;
      }
      return route.fulfill({
        status: 302,
        headers: { Location: "/?lang=en" },
      });
    },
  );
}

/** The box stays at the end of the window and could cover the button. */
async function expectAboveBox(page: Page, button: Locator) {
  await expect(button).toBeInViewport({ ratio: 1 });
  const area = await button.boundingBox();
  const form = await page.locator("form.composer").boundingBox();
  expect(area!.y + area!.height).toBeLessThanOrEqual(form!.y);
}

type State = {
  arrive: (page: Page, site: Site) => Promise<void>;
  /** What the page says after Enter. */
  says: string;
  /** The button that goes on. The site answers as usual before it. */
  button: string;
  repair?: (site: Site) => void;
  /** The version of the search that gets the question. */
  version: number;
};

const notSent = "Your question wasn’t sent.";

const states: Record<string, State> = {
  "while the site can’t be reached": {
    async arrive(page, site) {
      site.access = lose;
      await page.goto("/?lang=en");
    },
    says: `Please try again shortly. ${notSent}`,
    button: "Check again",
    repair: (site) => (site.access = undefined),
    version: 0,
  },
  "during maintenance": {
    async arrive(page, site) {
      site.access = refuse(503, "public_entry_maintenance");
      await page.goto("/?lang=en");
    },
    says: `Please try again later. ${notSent}`,
    button: "Check again",
    repair: (site) => (site.access = undefined),
    version: 0,
  },
  "after a saved search didn’t load": {
    async arrive(page, site) {
      await searchOnce(page);
      site.read = refuse(503, "session_store_unavailable");
      await page.reload();
    },
    says: `We couldn’t load your search just now. ${notSent}`,
    button: "Try again",
    repair: (site) => (site.read = undefined),
    version: 1,
  },
  "after the visitor stopped loading a saved search": {
    async arrive(page, site) {
      await searchOnce(page);
      let reads = 0;
      site.read = async (route) => {
        if (++reads > 1) await route.abort();
      };
      await page.reload();
      await click(page, "Stop waiting");
    },
    says: `We couldn’t load your search just now. ${notSent}`,
    button: "Try again",
    repair: (site) => (site.read = undefined),
    version: 1,
  },
  "after another tab changed the search": {
    async arrive(page, site) {
      await searchOnce(page);
      site.turn = site.lookUp = refuse(409, "session_changed");
      site.read = lose;
      await search(page, "Only CSV");
      site.saved = 2;
    },
    says: notSent,
    button: "Try again",
    repair: (site) => (site.read = site.turn = undefined),
    version: 2,
  },
  "after the visitor stopped waiting for an answer": {
    async arrive(page, site) {
      await searchOnce(page);
      site.turn = async () => {};
      const sent = page.waitForRequest("**/api/turn");
      await search(page, "Only CSV");
      await sent;
      await click(page, "Stop waiting");
    },
    says: `Choose “Check for results” or “Start a new search and keep your question”. ${notSent}`,
    button: "Check for results",
    repair(site) {
      site.lookUp = (route) => sendAnswer(route, 1);
      site.turn = undefined;
    },
    version: 2,
  },
  "while the browser has to be checked": {
    async arrive(page, site) {
      await checkBrowser(page, site);
      await page.goto("/?lang=en");
    },
    says: notSent,
    button: "Verify again",
    version: 0,
  },
};

for (const [name, state] of Object.entries(states))
  test(`a question typed ${name} stays until the visitor sends it`, async ({
    page,
  }) => {
    const { button, repair, says, version } = state;
    const site = await openSite(page);
    await state.arrive(page, site);
    const goOn = page.getByRole("button", { name: button, exact: true });
    await expect(goOn).toBeEnabled();
    const sent = site.turns.length;
    const box = advance(page);
    await expect(box).toBeEnabled();
    await box.fill(draft);
    await box.press("Enter");
    await expect(activeAlert(page)).toContainText(says);
    await expect(box).toHaveValue(draft);
    await expect(goOn).toBeEnabled();
    await expectAboveBox(page, goOn);

    repair?.(site);
    await goOn.click();
    await expect(goOn).toHaveCount(0);
    await composerReady(page);
    await expect(box).toHaveValue(draft);
    await expect(page.getByText(notSent)).toHaveCount(0);
    expect(site.turns).toHaveLength(sent);

    await box.press("Enter");
    await expect(page.locator(".message-text").getByText(draft)).toBeVisible();
    await composerReady(page);
    await expect(page.locator(".result-card:visible").first()).toBeVisible();
    expect(site.turns.slice(sent)).toEqual([{ query: draft, version }]);
  });

const endings: Record<string, (page: Page, site: Site) => Promise<void>> = {
  "20 questions": async (page, site) => {
    site.questions = 1;
    await page.goto("/?lang=en");
    await search(page);
    await expect(page.locator(".results")).toBeVisible();
  },
  "its search had expired": async (page, site) => {
    await searchOnce(page);
    site.turn = (route) => route.fulfill(expiredSession);
    await search(page, "Only CSV");
    await expect(activeAlert(page)).toContainText("expired");
    site.turn = undefined;
  },
};

for (const [name, end] of Object.entries(endings))
  test(`Enter after ${name} keeps the list and asks for a decision`, async ({
    page,
  }) => {
    const site = await openSite(page);
    await end(page, site);
    const sent = site.turns.length;
    const box = advance(page);
    await box.fill(draft);
    await box.press("Enter");
    const line = activeAlert(page);
    await expect(line).toBeFocused();
    await expect(line).toContainText(`Start a new search. ${notSent}`);
    await expectAboveBox(page, keepQuestion(page));
    // A key that is held down presses nothing.
    await page.keyboard.press("Enter");
    await expect(page.locator(".result-card").first()).toBeVisible();
    await expect(box).toHaveValue(draft);

    await keepQuestion(page).click();
    await expect(page.locator(".result-card")).toHaveCount(0);
    await expect(box).toHaveValue(draft);
    await expect(box).toBeFocused();
    expect(site.turns).toHaveLength(sent);
    await page.keyboard.press("Enter");
    await expect(page.locator(".result-card").first()).toBeVisible();
    expect(site.turns.slice(sent)).toEqual([{ query: draft, version: 0 }]);
  });

test("a question after a search without a list starts the next search", async ({
  page,
}) => {
  const site = await openSite(page);
  site.turn = (route) => route.fulfill(expiredSession);
  await page.goto("/?lang=en");
  await search(page, "Rivers");
  await expect(activeAlert(page)).toContainText("expired");
  site.turn = undefined;
  const box = advance(page);
  await box.fill(draft);
  await box.press("Enter");
  await expect(page.locator(".result-card").first()).toBeVisible();
  await expect(page.locator(".message.user .message-text")).toHaveText([draft]);
  expect(site.turns).toEqual([
    { query: "Rivers", version: 0 },
    { query: draft, version: 0 },
  ]);
});

test("a question that never left can be changed and sent", async ({ page }) => {
  const site = await openSite(page);
  site.open = lose;
  await page.goto("/?lang=en");
  await search(page, "Rivers");
  await expect(activeAlert(page)).toHaveText(
    "The site didn’t get your question. You can send it again.",
  );
  const box = advance(page);
  await expect(box).toHaveValue("Rivers");
  site.open = undefined;
  await box.fill(draft);
  await box.press("Enter");
  await expect(page.locator(".result-card").first()).toBeVisible();
  expect(site.turns).toEqual([{ query: draft, version: 0 }]);
});

test("Enter checks a site that was away, and sends only its own question", async ({
  page,
}) => {
  const site = await openSite(page);
  site.access = lose;
  await page.goto("/?lang=en");
  const box = advance(page);
  await expect(activeAlert(page)).toBeVisible();
  await box.fill("Rivers");
  await box.press("Enter");
  await expect(activeAlert(page)).toContainText(notSent);

  const checked = Promise.withResolvers<void>();
  site.access = async (route) => {
    await checked.promise;
    return route.fallback();
  };
  await box.press("Enter");
  const line = page.locator(".access-status");
  await expect(line).toContainText("We’ll send your question");
  await box.fill(draft);
  await expect(line).toHaveText("Checking access…");
  checked.resolve();
  await composerReady(page);
  await expect(box).toHaveValue(draft);
  expect(site.turns).toEqual([]);

  site.access = lose;
  await page.reload();
  await expect(activeAlert(page)).toBeVisible();
  site.access = undefined;
  await box.fill(draft);
  await box.press("Enter");
  await expect(page.locator(".result-card").first()).toBeVisible();
  expect(site.turns).toEqual([{ query: draft, version: 0 }]);
});

test("a check of the browser never sends a question that was edited", async ({
  page,
}) => {
  const site = await openSite(page);
  site.access = servesGuests;
  await page.goto("/?lang=en");
  await composerReady(page);
  await checkBrowser(page, site);
  site.access = servesGuests;
  // The first check happens by itself, and the question comes back with it.
  await search(page, "Rivers");
  const again = page.getByRole("button", { name: "Verify again" });
  await expect(again).toBeVisible();
  const box = advance(page);
  await expect(box).toHaveValue("Rivers");
  await box.fill(draft);
  await again.click();
  await expect(again).toHaveCount(0);
  await composerReady(page);
  await expect(box).toHaveValue(draft);
  expect(site.turns).toEqual([]);
  await box.press("Enter");
  await expect(page.locator(".result-card").first()).toBeVisible();
  expect(site.turns).toEqual([{ query: draft, version: 0 }]);
});

test("a browser that can’t save the question leaves it in the box", async ({
  page,
}) => {
  const site = await openSite(page);
  await page.addInitScript(() => {
    Storage.prototype.setItem = () => {
      throw new DOMException("No storage", "QuotaExceededError");
    };
  });
  await checkBrowser(page, site);
  const typed = Promise.withResolvers<void>();
  site.access = async (route) => {
    await typed.promise;
    return refuse(403, "challenge_required")(route);
  };
  await page.goto("/?lang=en");
  const again = page.getByRole("button", { name: "Verify again" });
  const box = advance(page);
  await box.fill(draft);
  typed.resolve();
  await expect(activeAlert(page)).toContainText("couldn’t save your search");
  await box.press("Enter");
  await expect(activeAlert(page)).toContainText(notSent);
  await click(page, "Cancel");
  await expect(again).toBeVisible();
  await expect(box).toHaveValue(draft);
  await expect(box).toBeEnabled();
  expect(site.turns).toEqual([]);
});

test("a question typed during a withdrawal waits until it is confirmed", async ({
  page,
}) => {
  const api = await installAPI(page);
  api.failWithdraw = true;
  await shareSearch(page);
  const box = page.getByRole("search").getByRole("textbox");
  await click(page, "撤回並刪除紀錄");
  await expect(page.locator(".trace-error")).toBeVisible();
  await page.locator(".trace-choice > summary").click();
  await box.fill("湖泊水位");
  await box.press("Enter");
  // Enter also asks for the withdrawal again.
  await expect.poll(() => api.patches.length).toBe(2);
  const line = activeAlert(page).filter({ hasText: "後再搜尋" });
  await expect(line).toHaveText(
    "目前無法確認是否已撤回。請重試撤回後再搜尋。 你的問題還沒送出。",
  );
  api.failWithdraw = false;
  await box.press("Enter");
  await expect(line).toHaveCount(0);
  await expect(activeAlert(page)).toHaveText("你的問題還沒送出。");
  await expect(box).toHaveValue("湖泊水位");
  await openTrace(page);
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  expect(api.turns).toHaveLength(1);
  await box.press("Enter");
  await searchEnded(page, 2);
  expect(api.turns.at(-1)).toEqual({ query: "湖泊水位", version: 1 });
});

test("a withdrawal from a search that is gone doesn’t hold up the next one", async ({
  page,
}) => {
  const api = await installAPI(page);
  await shareSearch(page);
  api.sessionLost = true;
  await click(page, "撤回並刪除紀錄");
  await expect(page.locator(".trace-error")).toContainText("無法確認");
  await page.locator(".trace-choice > summary").click();
  await page.route("**/api/turn", (route) => route.fulfill(expiredSession), {
    times: 1,
  });
  const box = page.getByRole("search").getByRole("textbox");
  await box.fill("湖泊水位");
  await box.press("Enter");
  await click(page, "開始新搜尋並保留問題");
  await expect(box).toHaveValue("湖泊水位");
  await box.press("Enter");
  await expect(completedReplies(page)).toHaveCount(1);
  expect(api.turns.at(-1)).toEqual({ query: "湖泊水位", version: 0 });
  // The visitor doesn't share the next search any more.
  expect(api.sessionBodies[1]).toEqual({});
});

test("a refused filter leaves the buttons that send nothing", async ({
  page,
}) => {
  await pauseClock(page);
  const site = await openSite(page);
  await searchOnce(page);
  site.turn = (route) =>
    route.fulfill({
      status: 429,
      headers: { "Retry-After": "80" },
      json: { error: { code: "rate_limited" } },
    });
  const tools = page.locator(".condition-tools");
  const chip = tools.getByRole("button", { name: /^Edit filter: .*CSV/ });
  await chip.click();
  const form = tools.getByRole("form");
  await form.getByRole("checkbox", { name: "PDF" }).check();
  await form.getByRole("button", { name: "Apply and search" }).click();
  await expect(form.locator(".retry-countdown")).toBeVisible();
  await form.getByRole("button", { name: "Cancel" }).click();
  await expect(form).toHaveCount(0);
  const wait = tools.locator(".retry-countdown");
  await expect(wait).toHaveText(
    "You can change filters again in about 2 minutes.",
  );
  const remove = tools.getByRole("button", { name: /^Remove filter: .*CSV/ });
  await expect(remove).toBeDisabled();
  await chip.click();
  await expect(form).toBeVisible();
  await expect(wait).toHaveCount(1);
  await click(page, "Edit this question");
  await expect(advance(page)).toHaveValue("Find river monitoring data");
  await page.clock.runFor(80_000);
  await expect(wait).toHaveCount(0);
  await expect(remove).toBeEnabled();
  expect(site.turns).toHaveLength(2);
});

test("a question sent while a saved search loads isn’t sent later", async ({
  page,
}) => {
  const site = await openSite(page);
  await searchOnce(page);
  const gate = Promise.withResolvers<void>();
  site.saved = 2;
  site.read = async (route) => {
    await gate.promise;
    return sendSaved(route, site.saved);
  };
  await page.reload();
  await expect(page.locator(".search-progress")).toBeVisible();
  const box = advance(page);
  await box.fill(draft);
  await box.press("Enter");
  gate.resolve();
  await expect(activeAlert(page)).toContainText(notSent);
  await composerReady(page);
  await expect(box).toHaveValue(draft);
  expect(site.turns).toHaveLength(1);
  await box.press("Enter");
  await expect(page.locator(".result-card:visible").first()).toBeVisible();
  expect(site.turns.slice(1)).toEqual([{ query: draft, version: 2 }]);
});

test("a question sent together with a filter stays in the box", async ({
  page,
}) => {
  const site = await openSite(page);
  await searchOnce(page);
  const box = advance(page);
  await box.fill(draft);
  // Both happen before the page can show that it is busy.
  await page.evaluate(() => {
    document.querySelector<HTMLElement>(".condition-remove")!.click();
    document.querySelector<HTMLFormElement>("form.composer")!.requestSubmit();
  });
  await searchEnded(page, 2);
  await expect(box).toHaveValue(draft);
  expect(site.turns).toHaveLength(2);
  await page.evaluate(() => {
    const form = document.querySelector<HTMLFormElement>("form.composer")!;
    form.requestSubmit();
    form.requestSubmit();
  });
  await searchEnded(page, 3);
  expect(site.turns.slice(2)).toEqual([{ query: draft, version: 2 }]);
});
