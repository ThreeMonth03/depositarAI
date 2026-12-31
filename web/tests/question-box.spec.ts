import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { getMessages, joinSentences, localize } from "../src/locale";
import { useQuestionBox } from "../src/search/question-box";
import type { Question } from "../src/search/question-texts";
import { previousQuestion, unsentText } from "../src/search/question-texts";
import { turnLimit } from "../src/search/session-notices";
import {
  anonymousAccess,
  expireWhenDue,
  installClock,
  newSession,
  privateAccess,
  rejectedReply,
} from "./access-fixture";
import { ask, composerReady, keepQuestion, newSearch } from "./ask";
import { fixture, reply, results } from "./english-fixture";
import { sendLostAnswer } from "./late-reply";
import { status } from "./trace-fixture";

const start = new Date("2026-12-24T12:00:00Z");
const agents = [{ name: "units", title: { zh: "單位換算", en: "Units" } }];
const refusal = {
  status: 503,
  json: { error: { code: "upstream_unavailable" } },
};
const challenge = {
  status: 403,
  json: { error: { code: "challenge_required" } },
};

const box = (page: Page) => page.getByRole("search").getByRole("textbox");
const switcher = (page: Page) => page.locator(".switch-question");
const units = (page: Page) => page.getByRole("button", { name: "Units" });

/** Answer every question, unless a later route does. */
async function open(page: Page, access = privateAccess, maxTurns = 20) {
  const posts: { query: string; agent?: string }[] = [];
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: { ...access, agents } }),
  );
  await page.route("**/api/session", (route) => {
    const method = route.request().method();
    if (method === "DELETE") return route.fulfill({ status: 204 });
    return route.fulfill({ json: { ...newSession, max_turns: maxTurns } });
  });
  await page.route("**/api/turn", (route) => {
    const { version, query, agent } = route.request().postDataJSON();
    posts.push({ query, agent });
    return route.fulfill({ json: { ...rejectedReply, version: version + 1 } });
  });
  await page.goto("/?lang=en");
  await composerReady(page);
  return posts;
}

/** Hold the next question until the test lets the website answer. */
async function holdNext(page: Page, answer: typeof refusal) {
  const gate = Promise.withResolvers<void>();
  await page.route(
    "**/api/turn",
    async (route) => {
      await gate.promise;
      return route.fulfill(answer).catch(() => {});
    },
    { times: 1 },
  );
  return gate;
}

async function send(page: Page, question: string) {
  const posted = page.waitForRequest("**/api/turn");
  await box(page).fill(question);
  await box(page).press("Enter");
  await posted;
  await expect(page.locator(".search-progress")).toBeVisible();
}

/** The browser keeps the page and shows it again. */
async function leaveAndReturn(page: Page) {
  await page.evaluate(() => {
    for (const type of ["pagehide", "pageshow"])
      window.dispatchEvent(new PageTransitionEvent(type, { persisted: true }));
  });
  await expect(page.locator(".message")).toHaveCount(0);
}

const session = (resume: object) => ({
  json: {
    trace: status(),
    resume: {
      version: 1,
      max_turns: 20,
      expires_in: 1700,
      searches: [],
      ...resume,
    },
  },
});

test("a submission replaces the question and keeps the newest draft", () => {
  const question = ({ text, agent }: Question) => ({ text, agent });
  const a = { text: "A", agent: "maps" };
  const b = { text: "B" };
  const c = { text: "C" };
  const previous = previousQuestion(a);
  const edited = { ...previous, text: "A, edited" };
  const forNobody = { ...previous, agent: undefined };
  const sameWords = { ...previous, text: "B", agent: undefined };
  const unsent = { ...b, isDraft: true };
  for (const [typed, alternate, sent, expected] of [
    [b, previous, b, undefined],
    [b, edited, b, question(edited)],
    // The same words for somebody else are another text.
    [b, forNobody, b, question(forNobody)],
    [b, sameWords, b, undefined],
    [{ text: "A" }, null, a, { text: "A" }],
    [{ text: "B", agent: "search" }, null, b, undefined],
    [a, unsent, a, question(b)],
    [c, unsent, a, c],
    [c, unsent, b, c],
    [b, previous, a, b],
    [{ text: "" }, null, a, undefined],
  ] as const) {
    expect(unsentText(typed, alternate, sent)).toEqual(expected);
  }
});

test("a new search cannot bring back the draft behind the switch", () => {
  function Page() {
    const draftBox = useQuestionBox(() => "");
    if (!draftBox.draft) {
      const draft = { text: "Lakes", isDraft: true };
      draftBox.show({ text: "River" }, draft);
      draftBox.forget();
      draftBox.send({ text: "Rain" }, true);
    } else expect(draftBox.draft.text).toBe("");
    return null;
  }
  renderToStaticMarkup(createElement(Page));
});

test("a recovered answer leaves the other draft in the box", () => {
  const question = { text: "River" };
  const draft = { text: "Lakes", agent: "units" };
  let value = "";
  let received: Question | undefined;
  function Page() {
    const draftBox = useQuestionBox(() => value);
    if (!draftBox.draft) {
      draftBox.send(question, true);
      value = draft.text;
      draftBox.setAgent(draft.agent);
      draftBox.putBack();
      value = draftBox.swap();
      draftBox.answer();
    } else {
      received = { text: draftBox.draft.text, agent: draftBox.agent };
      expect(draftBox.alternate).toBeNull();
    }
    return null;
  }
  renderToStaticMarkup(createElement(Page));
  expect(received).toEqual(draft);
});

for (const current of ["River", "River flow"]) {
  test(`a recovered filter keeps "${current}" in the box`, () => {
    const text = "River";
    let value = text;
    function Page() {
      const draftBox = useQuestionBox(() => value);
      if (!draftBox.draft) {
        draftBox.send({ text }, true);
        draftBox.putBack();
        draftBox.sendFilter();
        value = current;
        draftBox.answer();
      } else expect(draftBox.draft.text).toBe(current);
      return null;
    }
    renderToStaticMarkup(createElement(Page));
  });
}

test("a question for an agent stays beside the same words for the search", async ({
  page,
}) => {
  const posts = await open(page);
  const gate = await holdNext(page, refusal);
  await send(page, "3 feet");
  gate.resolve();
  const retry = page.getByRole("button", { name: "Try this search again" });
  await expect(retry).toBeEnabled();
  await units(page).click();
  await box(page).fill("3 feet");
  await retry.click();
  await expect(page.locator(".message.assistant")).toHaveCount(1);
  await expect(box(page)).toHaveValue("3 feet");
  await expect(units(page)).toHaveAttribute("aria-pressed", "true");
  await box(page).press("Enter");
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  expect(posts).toEqual([
    { query: "3 feet", agent: undefined },
    { query: "3 feet", agent: "units" },
  ]);
});

test("a question keeps its agent while the page reads the deadline", async ({
  page,
}) => {
  await installClock(page, start);
  await open(page);
  await ask(page, "River");
  await page.route("**/api/session", (route) =>
    route.request().method() === "GET"
      ? route.fulfill(session({ extensions: 1 }))
      : route.fallback(),
  );
  const gate = await holdNext(page, refusal);
  await units(page).click();
  await send(page, "3 feet");
  await box(page).fill("Lakes");
  gate.resolve();
  await page.getByRole("button", { name: "Edit this question" }).click();
  await expect(box(page)).toHaveValue("3 feet");
  await expect(units(page)).toHaveAttribute("aria-pressed", "true");
  await box(page).fill("4 feet");
  await switcher(page).click();
  await units(page).click();
  await expect(units(page)).toHaveAttribute("aria-pressed", "false");
  await page.clock.setSystemTime(start.getTime() + 1_801_000);
  await box(page).press("Enter");
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  await expect(box(page)).toHaveValue("4 feet");
  await expect(units(page)).toHaveAttribute("aria-pressed", "true");
});

test("a check after the end of the search keeps both texts and sends none", async ({
  page,
}) => {
  await installClock(page, start);
  const posts = await open(page, anonymousAccess);
  await expireWhenDue(page);
  await page.route("**/verify*", (route) =>
    route.fulfill({ status: 302, headers: { Location: "/?lang=en" } }),
  );
  await ask(page, "River");
  (await holdNext(page, refusal)).resolve();
  await units(page).click();
  await box(page).fill("3 feet");
  await box(page).press("Enter");
  const retry = page.getByRole("button", { name: "Try this search again" });
  await expect(retry).toBeEnabled();
  await units(page).click();
  await box(page).fill("Lakes");
  (await holdNext(page, challenge)).resolve();
  await retry.click();
  const verify = page.getByRole("button", { name: "Verify again" });
  await expect(verify).toBeVisible();
  await page.clock.fastForward(1_800_000);
  await expect(page.locator(".message")).toHaveCount(0);
  const returned = page.waitForEvent("load");
  await verify.click();
  await returned;
  await composerReady(page);
  await expect(box(page)).toHaveValue("Lakes");
  await expect(units(page)).toHaveAttribute("aria-pressed", "false");
  await switcher(page).click();
  await expect(box(page)).toHaveValue("3 feet");
  await expect(units(page)).toHaveAttribute("aria-pressed", "true");
  expect(posts.map(({ query }) => query)).toEqual(["River"]);
});

test("a check keeps the agent of the question and of the draft", async ({
  page,
}) => {
  const posts = await open(page, anonymousAccess);
  const gate = Promise.withResolvers<void>();
  await page.route(
    "**/api/session",
    async (route) => {
      await gate.promise;
      return route.fulfill(challenge);
    },
    { times: 1 },
  );
  await page.route("**/verify*", (route) =>
    route.fulfill({ status: 302, headers: { Location: "/?lang=en" } }),
  );
  await units(page).click();
  await box(page).fill("3 feet");
  await box(page).press("Enter");
  await expect(page.locator(".search-progress")).toBeVisible();
  await box(page).fill("4 feet");
  gate.resolve();
  await expect(page.locator(".message.assistant")).toHaveCount(1);
  await expect(box(page)).toHaveValue("4 feet");
  await expect(units(page)).toHaveAttribute("aria-pressed", "true");
  expect(posts).toEqual([{ query: "3 feet", agent: "units" }]);
});

test("a check promises to send only the question with its agent", async ({
  page,
}) => {
  await open(page, anonymousAccess);
  await ask(page, "River");
  (await holdNext(page, challenge)).resolve();
  await units(page).click();
  await box(page).fill("3 feet");
  await box(page).press("Enter");
  const notice = page.locator(".access-unavailable");
  await expect(notice).toBeVisible();
  await box(page).fill("3 feet");
  await box(page).press("Enter");
  await expect(notice).toContainText(
    "We’ll send your question after you verify again.",
  );
  await units(page).click();
  await box(page).press("Enter");
  await expect(notice).toContainText("The question in the box wasn’t sent.");
});

for (const [name, typed] of [
  ["its question", ""],
  ["its question behind a draft", "Lakes"],
  ["no question that was edited", "River 2024"],
] as const)
  test(`an answer that comes back removes ${name}`, async ({ page }) => {
    await open(page);
    const read = Promise.withResolvers<void>();
    await page.route("**/api/session", async (route) => {
      const request = route.request();
      if (request.method() !== "GET") return route.fallback();
      await read.promise;
      return route.fulfill(
        request.headers()["x-search-turn"]
          ? { json: rejectedReply }
          : session({}),
      );
    });
    const gate = await holdNext(page, refusal);
    await send(page, "River");
    if (typed === "Lakes") await box(page).fill(typed);
    await leaveAndReturn(page);
    if (typed !== "Lakes") {
      await expect(box(page)).toHaveValue("River");
      await box(page).fill(typed || "River");
    }
    read.resolve();
    await expect(page.locator(".message.assistant")).toHaveCount(1);
    await expect(box(page)).toHaveValue(typed);
    await expect(switcher(page)).toHaveCount(0);
    gate.resolve();
  });

for (const draft of ["", "Lakes"])
  test(`a stopped filter offers to keep ${draft || "nothing"}`, async ({
    page,
  }) => {
    const gate = Promise.withResolvers<void>();
    await fixture(page, async (route) => {
      if (route.request().postDataJSON().edit) await gate.promise;
      return reply(route, results({ relevant_count: null }));
    });
    await page.goto("/?lang=en");
    await ask(page, "River");
    const posted = page.waitForRequest("**/api/turn");
    await page.getByRole("button", { name: "Remove filter: CSV" }).click();
    await posted;
    if (draft) await box(page).fill(draft);
    await page.getByRole("button", { name: "Stop waiting" }).click();
    const check = page.getByRole("button", { name: "Check for a reply" });
    await expect(check).toBeVisible();
    await expect(box(page)).toHaveValue(draft);
    await expect(keepQuestion(page)).toHaveCount(draft ? 1 : 0);
    gate.resolve();
  });

test("the limit of a search stands behind the notice about its last answer", () => {
  const m = getMessages();
  const last = { ...newSession, version: newSession.max_turns };
  const notice = { message: m.replyRecovered, tone: "info" } as const;
  expect(localize(turnLimit(last, notice)!.message)).toBe(
    joinSentences(m.replyRecovered, m.turnLimit),
  );
});

test("a last answer without its text leaves the question to keep", async ({
  page,
}) => {
  await open(page, privateAccess, 1);
  await page.route("**/api/session", (route) =>
    route.request().method() === "GET"
      ? sendLostAnswer(route, 1)
      : route.fallback(),
  );
  const gate = await holdNext(page, refusal);
  await send(page, "River");
  await page.getByRole("button", { name: "Stop waiting" }).click();
  gate.resolve();
  await page.getByRole("button", { name: "Check for a reply" }).click();
  await expect(page.locator(".message.assistant")).toHaveCount(1);
  await expect(box(page)).toHaveValue("River");
  await keepQuestion(page).click();
  await expect(page.locator(".message")).toHaveCount(0);
  await expect(box(page)).toHaveValue("River");
});

for (const name of ["+ New search", "Start a new search"])
  test(`“${name}” forgets every text`, async ({ page }) => {
    await open(page);
    const read = Promise.withResolvers<void>();
    await page.route("**/api/session", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await read.promise;
      return route.fulfill(refusal);
    });
    await holdNext(page, refusal);
    await send(page, "River");
    await box(page).fill("Lakes");
    await leaveAndReturn(page);
    if (name === "Start a new search") {
      read.resolve();
      await expect(switcher(page)).toContainText("River");
      await expect(keepQuestion(page)).toBeVisible();
      await page.getByRole("button", { name, exact: true }).click();
    } else await newSearch(page, "en").click();
    await composerReady(page);
    await expect(box(page)).toHaveValue("");
    await expect(switcher(page)).toHaveCount(0);
    await expect(keepQuestion(page)).toHaveCount(0);
  });

for (const [next, agent] of [
  ["agent", undefined],
  ["example", undefined],
  ["switch", "units"],
] as const)
  test(`changing the recipient cancels a question awaiting access (${next})`, async ({
    page,
  }) => {
    const words = "Typhoon tracks";
    const posts = await open(page, anonymousAccess);
    await page.route("**/api/access", (route) => route.abort(), { times: 1 });
    await box(page).fill(words);
    await page.evaluate(
      (saved) => {
        window.dispatchEvent(
          new PageTransitionEvent("pageshow", { persisted: true }),
        );
        // The draft that the page saved before a check of the browser.
        if (saved)
          sessionStorage.setItem("depositar.verification.query", saved);
      },
      agent && JSON.stringify({ draft: words, agent }),
    );
    await expect(page.locator(".access-unavailable")).toBeVisible();
    const gate = Promise.withResolvers<void>();
    await page.route("**/api/access", async (route) => {
      await gate.promise;
      await route.fallback();
    });
    if (!agent) await units(page).click();
    await box(page).press("Enter");
    await expect(page.locator(".access-status")).toContainText("We’ll send");
    const example = page.getByRole("button", { name: `${words}: use this` });
    await { agent: units(page), example, switch: switcher(page) }[next].click();
    await expect(page.locator(".access-status")).toHaveText("Checking access…");
    gate.resolve();
    await composerReady(page);
    await expect(box(page)).toHaveValue(words);
    await box(page).press("Enter");
    await expect(page.locator(".assistant")).toHaveCount(1);
    expect(posts).toEqual([{ query: words, agent }]);
  });
