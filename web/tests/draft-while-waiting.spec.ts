// A visitor can type in every state. Only sending waits.
import type { Locator, Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import {
  activeAlert,
  anonymousAccess,
  expiredSession,
  pauseClock,
} from "./access-fixture";
import {
  composerReady,
  keepQuestion,
  noticeLine,
  searchEnded,
  submit,
} from "./ask";
import { advance, fixture, results, search, turnBody } from "./english-fixture";
import { sendAccess, sendTurn } from "./fixture-replies";
import { listen } from "./heard";
import {
  choice,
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
    // What the page asks about a search that it has already.
    asked: [] as ("answer" | "search" | "withdrawal")[],
    // The version of the search that another tab or a reload finds.
    saved: 1,
    questions: 20,
    access: undefined as Answer | undefined,
    open: undefined as Answer | undefined,
    read: undefined as Answer | undefined,
    lookUp: undefined as Answer | undefined,
    turn: undefined as Answer | undefined,
    withdraw: refuse(503, "unavailable"),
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
    if (request.method() === "PATCH") {
      site.asked.push("withdrawal");
      return site.withdraw(route);
    }
    if (request.method() !== "GET") return route.fallback();
    const isLookup = !!request.headers()["x-search-turn"];
    site.asked.push(isLookup ? "answer" : "search");
    if (isLookup) return (site.lookUp ?? knowsNothing)(route);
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

const sendArrow = (page: Page) =>
  page.getByRole("search").locator("button.primary-action");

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

const scrollTo = (page: Page, end: number) =>
  page.evaluate((y) => {
    window.scrollTo(0, y);
  }, end);

/** The box stays at the end of the window and could cover this part. */
async function expectAboveBox(page: Page, part: Locator) {
  await expect(part).toBeInViewport({ ratio: 1 });
  const area = await part.boundingBox();
  const box = await page.locator(".composer-area").boundingBox();
  expect(area!.y + area!.height).toBeLessThanOrEqual(box!.y);
}

type State = {
  arrive: (page: Page, site: Site) => Promise<void>;
  /** What the page says after Enter. */
  says: string;
  /** What Enter asks the site for. */
  asks?: "answer" | "search";
  /** The button that goes on. The site answers as usual before it. */
  button: string;
  repair?: (site: Site) => void;
  /** The version of the search that gets the question. */
  version: number;
};

const notSent = "The question in the box wasn’t sent.";

const states: Record<string, State> = {
  "while the site can’t be reached": {
    async arrive(page, site) {
      site.access = lose;
      await page.goto("/?lang=en");
    },
    says: `The search service can’t be reached right now. Please try again later. ${notSent}`,
    button: "Try again",
    repair: (site) => (site.access = undefined),
    version: 0,
  },
  "during maintenance": {
    async arrive(page, site) {
      site.access = refuse(503, "public_entry_maintenance");
      await page.goto("/?lang=en");
    },
    says: `Please try again later. ${notSent}`,
    button: "Try again",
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
    asks: "search",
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
    asks: "search",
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
    says: `We couldn’t load your search just now. ${notSent}`,
    asks: "search",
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
    says: `We don’t know whether your previous question was answered. ${notSent}`,
    asks: "answer",
    button: "Check for a reply",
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

/** The text of the notice, without its buttons. */
const visibleReason = (page: Page) =>
  page.locator(".state-notice").locator("> p[tabindex], > span").innerText();

/** One press of Enter is one announcement, and nothing in it comes twice. */
async function expectHeardOnce(
  heard: Awaited<ReturnType<typeof listen>>,
  says: string,
) {
  const words: string[] = [];
  await expect
    .poll(async () => {
      words.push(...(await heard(notSent)));
      return words.filter((text) => text.includes(says)).length;
    })
    .toBe(1);
  expect(new Set(words).size).toBe(words.length);
}

for (const [name, state] of Object.entries(states))
  test(`a question typed ${name} stays until the visitor sends it`, async ({
    page,
  }) => {
    const { asks, button, repair, says, version } = state;
    const site = await openSite(page);
    await state.arrive(page, site);
    const goOn = page.getByRole("button", { name: button, exact: true });
    await expect(goOn).toBeEnabled();
    const sent = site.turns.length;
    const asked = site.asked.length;
    const box = advance(page);
    await expect(box).toBeEnabled();
    await box.fill(draft);
    await expect(sendArrow(page)).toHaveAccessibleDescription(/./);
    const heard = await listen(page);
    for (const times of [1, 2, 3]) {
      await box.press("Enter");
      await expect(activeAlert(page)).toContainText(says);
      await expect(box).toHaveValue(draft);
      await expect(goOn).toBeEnabled();
      expect(site.asked.slice(asked)).toEqual(
        asks ? Array(times).fill(asks) : [],
      );
      await expectAboveBox(page, goOn);
      await expect(sendArrow(page)).toHaveAccessibleDescription(
        await visibleReason(page),
      );
      await expectHeardOnce(heard, says);
    }
    await box.press("End");
    await box.press("!");
    await expect(page.getByText(notSent)).toHaveCount(0);
    expect(await heard(says.replace(` ${notSent}`, ""))).toEqual([]);
    await box.fill(draft);
    await box.press("Enter");
    await expectHeardOnce(heard, says);
    await expect(goOn).toBeEnabled();

    repair?.(site);
    await goOn.click();
    await expect(goOn).toHaveCount(0);
    await composerReady(page);
    await expect(box).toHaveValue(draft);
    await expect(page.getByText(notSent)).toHaveCount(0);
    await expect(sendArrow(page)).toHaveAccessibleDescription("");
    expect(site.turns).toHaveLength(sent);

    await box.press("Enter");
    await expect(page.locator(".message-text").getByText(draft)).toBeVisible();
    await composerReady(page);
    await expect(page.locator(".result-card:visible").first()).toBeVisible();
    expect(site.turns.slice(sent)).toEqual([{ query: draft, version }]);
  });

test("a notice never offers to clear a question beside a way to keep it", async ({
  page,
}) => {
  const site = await openSite(page);
  await states["after a saved search didn’t load"]!.arrive(page, site);
  const buttons = page.locator(".notice-actions button");
  await expect(buttons).toHaveText(["Try again", "Start a new search"]);
  await advance(page).fill(draft);
  await expect(buttons).toHaveText([
    "Try again",
    "Start a new search and keep your question",
  ]);
  await advance(page).fill("");
  await expect(buttons).toHaveText(["Try again", "Start a new search"]);
});

/** A number is an answer too, and it has no list. */
const countOnly: Answer = (route) =>
  sendTurn(
    route,
    turnBody(0, {
      ...results(),
      message: { text: "There are 312 datasets." },
      search: null,
    }),
  );

const endings: Record<string, (page: Page, site: Site) => Promise<void>> = {
  "20 questions": async (page, site) => {
    site.questions = 1;
    await page.goto("/?lang=en");
    await search(page);
    await expect(page.locator(".results")).toBeVisible();
  },
  "20 questions without a list": async (page, site) => {
    site.questions = 1;
    site.turn = countOnly;
    await page.goto("/?lang=en");
    await search(page, "How many datasets are there?");
    await expect(page.getByText("There are 312 datasets.")).toBeVisible();
    site.turn = undefined;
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
  test(`Enter after ${name} keeps the answers and asks for a decision`, async ({
    page,
  }) => {
    const site = await openSite(page);
    await end(page, site);
    const sent = site.turns.length;
    const answers = page.locator(".message.assistant");
    const shown = await answers.count();
    const box = advance(page);
    await box.fill(draft);
    const line = noticeLine(page);
    const heard = await listen(page);
    const ended = "This search has ";
    for (let times = 0; times < 3; times++) {
      await box.press("Enter");
      await expect(line).toBeFocused();
      await expect(line).toContainText(new RegExp(`${ended}.+[.] ${notSent}`));
      await expectHeardOnce(heard, ended);
    }
    await box.press("End");
    await box.press("!");
    await expect(line).not.toContainText(notSent);
    expect(await heard(ended)).toEqual([]);
    await box.fill(draft);
    await box.press("Enter");
    await expect(line).toBeFocused();
    await expectHeardOnce(heard, ended);
    await expect(line).toHaveCSS("border-radius", "8px");
    await expectAboveBox(page, keepQuestion(page));
    // A key that is held down presses nothing.
    await page.keyboard.press("Enter");
    await expect(answers).toHaveCount(shown);
    await expect(answers.first()).toBeVisible();
    await expect(box).toHaveValue(draft);

    await keepQuestion(page).click();
    await expect(answers).toHaveCount(0);
    await expect(box).toHaveValue(draft);
    await expect(box).toBeFocused();
    expect(site.turns).toHaveLength(sent);
    await page.keyboard.press("Enter");
    await expect(page.locator(".result-card").first()).toBeVisible();
    expect(site.turns.slice(sent)).toEqual([{ query: draft, version: 0 }]);
  });

const besideAnswers = {
  ...endings,
  "another tab changed the search":
    states["after another tab changed the search"]!.arrive,
  "the visitor stopped waiting":
    states["after the visitor stopped waiting for an answer"]!.arrive,
  "the browser has to be checked": async (page: Page, site: Site) => {
    site.access = servesGuests;
    await searchOnce(page);
    site.turn = refuse(403, "challenge_required");
    await search(page, "Only CSV");
  },
  "a withdrawal failed": async (page: Page, site: Site) => {
    site.turn = (route) =>
      sendTurn(route, { ...turnBody(0), trace: traceStatus(true) });
    await searchOnce(page);
    await openTrace(page);
    await click(page, "Stop sharing and delete this record");
    await expect(page.locator(".trace-error")).toBeVisible();
    await page.locator(".trace-choice > summary").click();
  },
};

for (const [width, height] of [
  [390, 844],
  [1280, 720],
] as const)
  for (const [name, arrive] of Object.entries(besideAnswers))
    test(`the box doesn’t cover the notice after Enter when ${name} (${String(width)})`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height });
      const site = await openSite(page);
      await arrive(page, site);
      const box = advance(page);
      await expect(page.locator(".search-progress")).toHaveCount(0);
      await box.fill(draft);
      const notice = page.locator(".state-notice").filter({ hasText: notSent });
      const arrow = page.getByRole("search").getByRole("button");
      const { read = lose, lookUp = knowsNothing } = site;
      for (const end of [1e6, 0]) {
        const gate = Promise.withResolvers<void>();
        const slowly =
          (answer: Answer): Answer =>
          async (route) => {
            await gate.promise;
            return answer(route);
          };
        site.read = slowly(read);
        site.lookUp = slowly(lookUp);
        site.withdraw = slowly(refuse(503, "unavailable"));
        await scrollTo(page, end);
        const asked = site.asked.length;
        await box.press("Enter");
        if (!(await arrow.isEnabled())) {
          await expect.poll(() => site.asked.length).toBe(asked + 1);
          await expectAboveBox(page, notice);
        }
        gate.resolve();
        await expect(arrow).toBeEnabled();
        await expectAboveBox(page, notice);
      }
    });

test("a question after a search without an answer starts the next search", async ({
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
  const heard = await listen(page);
  for (let times = 0; times < 2; times++) {
    await box.press("Enter");
    await expect.poll(() => heard("We’ll send")).toHaveLength(1);
  }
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
  await expect(activeAlert(page)).toContainText("couldn’t save your question");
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
  // The page says nothing about it below the answer yet.
  await expect(sendArrow(page)).not.toHaveAttribute("aria-describedby");
  await box.press("Enter");
  // Enter also asks for the withdrawal again.
  await expect.poll(() => api.patches.length).toBe(2);
  const line = activeAlert(page).filter({ hasText: "後再搜尋" });
  await expect(line).toHaveText(
    "目前無法確認是否已撤回。請重試撤回後再搜尋。輸入框裡的問題還沒送出。",
  );
  await expect(sendArrow(page)).toHaveAccessibleDescription(/請重試撤回/);
  api.failWithdraw = false;
  await box.press("Enter");
  await expect(line).toHaveCount(0);
  await expect(activeAlert(page)).toHaveText("輸入框裡的問題還沒送出。");
  await expect(box).toHaveValue("湖泊水位");
  await openTrace(page);
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  expect(api.turns).toHaveLength(1);
  await box.press("Enter");
  await searchEnded(page, 2);
  expect(api.turns.at(-1)).toEqual({ query: "湖泊水位", version: 1 });
});

for (const hasAnswer of [false, true])
  test(`after a withdrawal from a search ${hasAnswer ? "with" : "without"} an answer that is gone, the next question starts another`, async ({
    page,
  }) => {
    const api = await installAPI(page);
    api.failTurn = !hasAnswer;
    await page.goto("/");
    await openTrace(page);
    await choice(page).check();
    await submit(page, "氣候資料");
    await expect(page.locator(".search-progress")).toHaveCount(0);
    api.failTurn = false;
    api.sessionLost = true;
    await openTrace(page);
    await click(page, "撤回並刪除紀錄");
    await expect(page.locator(".trace-error")).toContainText("無法確認");
    await expect(page.locator(".trace-id")).toContainText("a".repeat(32));
    const line = noticeLine(page);
    await expect(line).toHaveText("這次搜尋已到期。");
    await page.locator(".trace-choice > summary").click();

    const posts: { path: string; key?: string; body: object }[] = [];
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (request.method() !== "POST" || !/session|turn/.test(path)) return;
      const { version, capture } = request.postDataJSON();
      const key = request.headers().authorization;
      posts.push({ path, key, body: { version, capture } });
    });
    const box = page.getByRole("search").getByRole("textbox");
    await box.fill("湖泊水位");
    await box.press("Enter");
    if (hasAnswer) {
      await expect(line).toBeFocused();
      expect(posts).toEqual([]);
      await click(page, "開始新搜尋並保留問題");
      await expect(box).toHaveValue("湖泊水位");
      await box.press("Enter");
    }
    await expect(page.locator(".message.user .message-text")).toHaveText([
      "湖泊水位",
    ]);
    await expect(completedReplies(page)).toHaveCount(1);
    // It has another key, and the visitor doesn't share it.
    expect(posts).toEqual([
      { path: "/api/session", body: {} },
      {
        path: "/api/turn",
        key: "Bearer synthetic-session-2",
        body: { version: 0 },
      },
    ]);
  });

test("on a phone, a long question doesn’t cover the notice, and nothing moves later", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const site = await openSite(page);
  await searchOnce(page);
  site.turn = async () => {};
  const sent = page.waitForRequest("**/api/turn");
  await search(page, "Only CSV");
  await sent;
  const box = advance(page);
  await box.fill(
    "Lake levels of the last ten years for each county. ".repeat(4),
  );
  await click(page, "Stop waiting");
  await expect(page.locator(".search-progress")).toHaveCount(0);
  const line = activeAlert(page);
  for (const end of [0, 1e6]) {
    await scrollTo(page, end);
    await box.press("Enter");
    await expect(line).toContainText(notSent);
    await expect(line).toBeInViewport({ ratio: 1 });
    const check = page.getByRole("button", { name: "Check for a reply" });
    await expect(check).toBeEnabled();
    await expectAboveBox(page, check);
    await expectAboveBox(page, keepQuestion(page));
  }

  // Somebody who reads on in the meantime stays there.
  const gate = Promise.withResolvers<void>();
  site.lookUp = async (route) => {
    await gate.promise;
    return knowsNothing(route);
  };
  await box.press("Enter");
  await scrollTo(page, 100);
  gate.resolve();
  const arrow = page.getByRole("search").locator("button.primary-action");
  await expect(arrow).toBeEnabled();
  expect(await page.evaluate(() => scrollY)).toBe(100);

  // The answer comes after all. Another search leaves the page where it is.
  site.lookUp = (route) => sendAnswer(route, 1);
  site.turn = undefined;
  await box.press("Enter");
  await searchEnded(page, 2);
  await expect(line).toHaveText(notSent);
  await page
    .locator(".condition-tools")
    .getByRole("button", { name: /^Remove filter: .*CSV/ })
    .click();
  await searchEnded(page, 3);
  await expect(line).toHaveText(notSent);
  await expect(
    page.getByRole("heading", { name: "AI summary" }).last(),
  ).toBeInViewport();
});

test("the arrow keeps the focus while the page checks the site", async ({
  page,
}) => {
  const site = await openSite(page);
  site.access = lose;
  await page.goto("/?lang=en");
  await expect(activeAlert(page)).toBeVisible();
  const gate = Promise.withResolvers<void>();
  site.access = async (route) => {
    await gate.promise;
    return lose(route);
  };
  await advance(page).fill(draft);
  const arrow = page.getByRole("search").getByRole("button");
  await arrow.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator(".access-status")).toBeVisible();
  await expect(arrow).toBeDisabled();
  await expect(arrow).toHaveAccessibleDescription(/We’ll send your question/);
  await expect(arrow).toBeFocused();
  // A gray arrow does nothing, and the changed question isn’t sent later.
  await advance(page).fill("Rivers");
  await arrow.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator(".access-status")).toHaveText("Checking access…");
  await expect(arrow).toHaveAccessibleDescription("Checking access…");
  gate.resolve();
  await expect(activeAlert(page)).toBeVisible();
  await expect(arrow).toBeEnabled();
  await expect(arrow).toBeFocused();
});

test("“Edit this question” waits for a question that runs", async ({
  page,
}) => {
  const site = await openSite(page);
  await searchOnce(page);
  const edit = page.getByRole("button", { name: "Edit this question" });
  await expect(edit).toBeEnabled();
  site.turn = async () => {};
  const sent = page.waitForRequest("**/api/turn");
  await search(page, "Only CSV");
  await sent;
  await expect(edit).toBeDisabled();
  await click(page, "Stop waiting");
  await expect(edit).toBeEnabled();
});

test("a check of the browser below a list sends the question from before, and not the box", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const site = await openSite(page);
  site.access = servesGuests;
  await searchOnce(page);
  site.turn = refuse(403, "challenge_required");
  await search(page, "Only PDF");
  const again = page.getByRole("button", { name: "Verify again" });
  await expect(again).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Edit this question" }),
  ).toBeDisabled();
  const box = advance(page);
  await box.fill(draft);
  for (const end of [1e6, 0]) {
    await scrollTo(page, end);
    await box.press("Enter");
    await expect(activeAlert(page)).toContainText(notSent);
    await expectAboveBox(page, again);
  }

  site.turn = undefined;
  site.turns.length = 0;
  await page.route(
    (url) => url.pathname === "/verify",
    (route) =>
      route.fulfill({ status: 302, headers: { Location: "/?lang=en" } }),
  );
  await again.click();
  await expect(page.locator(".result-card:visible").first()).toBeVisible();
  await expect(box).toHaveValue(draft);
  expect(site.turns).toEqual([{ query: "Only PDF", version: 0 }]);
});

test("a second question waits while the site confirms the search", async ({
  page,
}) => {
  await pauseClock(page);
  const site = await openSite(page);
  await searchOnce(page);
  const gate = Promise.withResolvers<void>();
  site.read = async (route) => {
    await gate.promise;
    return sendSaved(route, 1);
  };
  await page.clock.fastForward(1_800_000);
  const box = advance(page);
  await box.fill("Rivers");
  await box.press("Enter");
  const arrow = page.getByRole("search").getByRole("button");
  await expect(arrow).toBeDisabled();
  await box.fill(draft);
  await expect(arrow).toBeDisabled();
  await expect(arrow).not.toHaveAttribute("aria-describedby");
  const heard = await listen(page);
  for (let times = 0; times < 2; times++) {
    await box.press("Enter");
    await expect.poll(() => heard(notSent)).toHaveLength(1);
  }
  await expect(activeAlert(page)).toHaveText(notSent);
  await expect(arrow).toHaveAccessibleDescription(notSent);
  gate.resolve();
  await searchEnded(page, 2);
  expect(site.turns.slice(1)).toEqual([{ query: "Rivers", version: 1 }]);
  await expect(box).toHaveValue(draft);
  await expect(activeAlert(page)).toHaveText(notSent);
  await box.press("Enter");
  await searchEnded(page, 3);
  expect(site.turns.slice(2)).toEqual([{ query: draft, version: 2 }]);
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
    "Filters can’t be changed right now. Try again in about 2 minutes.",
  );
  const remove = tools.getByRole("button", { name: /^Remove filter: .*CSV/ });
  await expect(remove).toBeDisabled();
  await expect(remove).toHaveAccessibleDescription(await wait.innerText());
  await expect(sendArrow(page)).toHaveAccessibleDescription("");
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

for (const held of ["access", "read"] as const)
  test(`a question sent before the page has ${held === "read" ? "loaded" : "asked for"} a saved search isn’t sent later`, async ({
    page,
  }) => {
    const site = await openSite(page);
    await searchOnce(page);
    const gate = Promise.withResolvers<void>();
    site.saved = 2;
    site[held] = async (route) => {
      await gate.promise;
      return held === "read" ? sendSaved(route, 2) : route.fallback();
    };
    await page.reload();
    const progress = held === "read" ? ".search-progress" : ".access-status";
    await expect(page.locator(progress)).toBeVisible();
    const box = advance(page);
    await box.fill(draft);
    await box.press("Enter");
    // The page says so at once, and not only when it is ready.
    await expect(activeAlert(page)).toHaveText(notSent);
    await expectAboveBox(page, activeAlert(page));
    gate.resolve();
    await composerReady(page);
    await expect(page.locator(".progress")).toHaveCount(0);
    await expect(activeAlert(page)).toContainText(notSent);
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
