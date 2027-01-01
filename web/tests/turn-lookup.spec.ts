import type { Page, Request } from "@playwright/test";
import { expect, test } from "@playwright/test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { sendTurn } from "../src/api/turn";
import { useConversation } from "../src/search/conversation";
import { resultLimit } from "../src/search/result-limits";
import type { ResumedSearch } from "../src/search/resume-after-reload";
import {
  activeAlert,
  anonymousAccess,
  newSession,
  pauseClock,
} from "./access-fixture";
import { composerReady, submit } from "./ask";
import { results } from "./english-fixture";
import { serveAccess } from "./fixture-replies";
import { observeRequests, reconnect } from "./late-reply";
import { reply as listReply } from "./result-export-fixture";

const submission = {
  query: "water",
  version: 0,
  timezone: "UTC",
  top_k: 10,
  attempt: "a".repeat(32),
};

test("only proof of non-admission authorizes another POST", async () => {
  const original = globalThis.fetch;
  try {
    for (const status of ["unknown", "failed", "not_admitted"]) {
      const calls: string[] = [];
      globalThis.fetch = async (_, init) => {
        calls.push(init!.method!);
        if (calls.length === 1) throw new TypeError("lost reply");
        if (init?.method === "POST") return Response.json({ version: 1 });
        if (status === "failed") return Response.json({ status });
        const headers =
          status === "unknown"
            ? undefined
            : {
                "X-Search-Turn-Status": status,
              };
        return new Response(null, { status: 204, headers });
      };
      const result = await sendTurn(
        { ...submission },
        "session",
        () => true,
        () => {},
      );
      if (status === "not_admitted") {
        expect(result).toMatchObject({ reply: { version: 1 } });
        expect(calls).toEqual(["POST", "GET", "POST"]);
      } else {
        expect(result).toMatchObject({ uncommitted: status });
        expect(calls).toEqual(["POST", "GET"]);
      }
    }
  } finally {
    globalThis.fetch = original;
  }
});

test("without protection, a lost question is never sent again", async () => {
  const original = globalThis.fetch;
  const calls: string[] = [];
  globalThis.fetch = async (_, init) => {
    calls.push(init!.method!);
    if (calls.length === 1)
      return Response.json(
        { error: { code: "attempt_capacity" } },
        { status: 409 },
      );
    if (init?.method === "POST") throw new TypeError("lost reply");
    return new Response(null, {
      status: 204,
      headers: { "X-Search-Turn-Status": "not_admitted" },
    });
  };
  try {
    const result = await sendTurn(
      { ...submission },
      "session",
      () => true,
      () => {},
    );
    expect(result).toMatchObject({ uncommitted: "unknown" });
    expect(calls).toEqual(["POST", "POST", "GET"]);
  } finally {
    globalThis.fetch = original;
  }
});

const wasMissing = new Response(null, {
  status: 204,
  headers: { "X-Search-Turn-Status": "not_admitted" },
});
const refusal = (status: number, code: string) =>
  Response.json(
    { error: { code } },
    { status, headers: { "Retry-After": "1" } },
  );
for (const [name, lookups, methods, outcome] of [
  [
    "still runs",
    [refusal(429, "busy"), Response.json({ version: 1 })],
    ["GET", "GET"],
    { reply: { version: 1 } },
  ],
  [
    "can't be looked up at first, and never arrived",
    [new TypeError("no connection"), wasMissing],
    ["GET", "GET", "POST"],
    { reply: { version: 2 } },
  ],
  [
    "failed",
    [Response.json({ status: "failed" })],
    ["GET", "POST"],
    { reply: { version: 2 } },
  ],
  [
    "had a reply that is gone",
    [new Response(null, { status: 204 })],
    ["GET"],
    { uncommitted: "unknown" },
  ],
  [
    "lost its place to another tab",
    [refusal(409, "session_changed")],
    ["GET"],
    { code: "session_changed" },
  ],
  [
    "belongs to a search that has ended",
    [refusal(410, "session_expired")],
    ["GET"],
    { code: "session_expired" },
  ],
] as const)
  test(`a retry of a question that ${name}`, async () => {
    const original = globalThis.fetch;
    const sent: string[] = [];
    const replies = lookups.values();
    globalThis.fetch = async (_, init) => {
      sent.push(init!.method!);
      if (init?.method === "POST") return Response.json({ version: 2 });
      const reply = replies.next().value!;
      if (reply instanceof Error) throw reply;
      return reply.clone();
    };
    try {
      const result: unknown = await sendTurn(
        { ...submission, attempt: "b".repeat(32), earlier: ["a".repeat(32)] },
        "session",
        () => true,
        () => {},
        undefined,
        undefined,
        false,
      ).catch((error: unknown) => error);
      expect(result).toMatchObject(outcome);
      expect(sent).toEqual(methods);
    } finally {
      globalThis.fetch = original;
    }
  });

for (const moment of ["during", "at the end of"])
  test(`a retry that was given up ${moment} its lookup sends nothing`, async () => {
    const original = globalThis.fetch;
    const sent: string[] = [];
    const saved: string[][] = [];
    const earlier = ["a".repeat(32)];
    let isCurrent = true;
    globalThis.fetch = async (_, init) => {
      sent.push(init!.method!);
      if (moment === "during") isCurrent = false;
      return wasMissing.clone();
    };
    try {
      await sendTurn(
        { ...submission, attempt: "b".repeat(32), earlier },
        "session",
        () => isCurrent,
        (wait) => {
          if (!wait) isCurrent = false;
        },
        undefined,
        undefined,
        false,
        ({ ids }) => saved.push(ids),
      );
      expect(sent).toEqual(["GET"]);
      expect(saved).toEqual([earlier]);
    } finally {
      globalThis.fetch = original;
    }
  });

for (const [name, failure, methods, outcome] of [
  [
    "the website says that the search failed",
    refusal(503, "upstream_unavailable"),
    ["POST"],
    { code: "upstream_unavailable" },
  ],
  [
    "the gateway doesn’t reach the website",
    refusal(502, "bad_gateway"),
    ["POST", "GET"],
    { committedVersion: 1 },
  ],
] as const)
  test(`the page looks for a reply only if it can still come: ${name}`, async () => {
    const original = globalThis.fetch;
    const sent: string[] = [];
    globalThis.fetch = async (_, init) => {
      sent.push(init!.method!);
      return init?.method === "POST"
        ? failure.clone()
        : Response.json({ status: "committed", version: 1 });
    };
    try {
      const result: unknown = await sendTurn(
        { ...submission },
        "session",
        () => true,
        () => {},
      ).catch((error: unknown) => error);
      expect(result).toMatchObject(outcome);
      expect(sent).toEqual(methods);
    } finally {
      globalThis.fetch = original;
    }
  });

for (const [status, code] of [
  [429, "session_busy"],
  [409, "session_changed"],
  [409, "attempt_failed"],
] as const)
  test(`a guest whose question gets "${code}" has no lost connection`, async () => {
    const original = globalThis.fetch;
    const waits: (string | undefined)[] = [];
    globalThis.fetch = async (_, init) =>
      init?.method === "POST"
        ? refusal(status, code)
        : Response.json({ status: "committed", version: 1 });
    try {
      const result = await sendTurn(
        { ...submission },
        "session",
        () => true,
        (wait) => waits.push(wait?.kind),
        undefined,
        undefined,
        false,
      );
      expect(result).toEqual({ committedVersion: 1 });
      expect(waits).toEqual(["recover", undefined]);
    } finally {
      globalThis.fetch = original;
    }
  });

test("a lookup names the newest question first", async () => {
  // The site looks for a help text only for the first one.
  const original = globalThis.fetch;
  const sent: string[] = [];
  globalThis.fetch = async (_, init) => {
    const turn = new Headers(init?.headers).get("X-Search-Turn")!;
    const request = `${init!.method!} ${turn}`;
    // The page can repeat a lookup, but not the question.
    if (init?.method === "POST" || sent.at(-1) !== request) sent.push(request);
    if (init?.method === "POST") throw new TypeError("lost reply");
    return sent.length > 1
      ? Response.json({ status: "failed" })
      : wasMissing.clone();
  };
  const [first, second] = ["a", "b"].map((id) => id.repeat(32));
  try {
    await sendTurn(
      { ...submission, attempt: second, earlier: [first] },
      "session",
      () => true,
      () => {},
      undefined,
      undefined,
      false,
    );
    expect(sent).toEqual([
      `GET 0:${first}`,
      `POST v2:0:${second}`,
      `GET 0:${second},0:${first}`,
    ]);
  } finally {
    globalThis.fetch = original;
  }
});

test("a busy session is checked before repeating a turn", async () => {
  const original = globalThis.fetch;
  const methods: string[] = [];
  globalThis.fetch = async (_, init) => {
    methods.push(init!.method!);
    return init?.method === "POST"
      ? Response.json({ error: { code: "session_busy" } }, { status: 429 })
      : Response.json({ status: "committed", version: 1 });
  };
  try {
    const result = await sendTurn(
      { ...submission },
      "session",
      () => true,
      () => {},
    );
    expect(result).toEqual({ committedVersion: 1 });
    expect(methods).toEqual(["POST", "GET"]);
  } finally {
    globalThis.fetch = original;
  }
});

test("a conflict checks the attempt that got the refusal", async () => {
  const original = globalThis.fetch;
  const retry = "b".repeat(32);
  const reads: (string | null)[] = [];
  globalThis.fetch = async (_, init) => {
    if (init?.method === "POST")
      return Response.json(
        { error: { code: "session_changed" } },
        { status: 409 },
      );
    reads.push(new Headers(init?.headers).get("X-Search-Turn"));
    return Response.json({ status: "committed", version: 1 });
  };
  try {
    const result = await sendTurn(
      { ...submission, attempt: retry },
      "session",
      () => true,
      () => {},
    );
    expect(reads).toEqual([`0:${retry}`]);
    expect(result).toEqual({ committedVersion: 1 });
  } finally {
    globalThis.fetch = original;
  }
});

test("a late extension cannot replace the new search deadline", () => {
  const session = { ...newSession, expiresAt: Date.now() + 60_000 };
  const next = { ...session, expiresAt: session.expiresAt + 1000 };
  function Page() {
    const history = useConversation();
    if (!history.conversation.opened) {
      history.start(session, false);
      const deadline = session.expiresAt + 60_000;
      history.extend(history.current()!, deadline);
      const old = history.current()!;
      expect(old.expiresAt).toBe(deadline);
      history.clear();
      history.start(next, false);
      history.extend(old, session.expiresAt + 120_000);
      expect(history.current()?.session).toBe(next);
      expect(history.current()?.expiresAt).toBe(next.expiresAt);
    }
    return null;
  }
  renderToStaticMarkup(createElement(Page));
});

test("only the current list authorizes a download", () => {
  const source = { topK: 10, traceGeneration: 0 };
  const session = { ...newSession, expiresAt: Date.now() + 60_000 };
  let allowed: boolean[] = [];
  function Page() {
    const history = useConversation();
    const { messages } = history.conversation;
    if (!messages.length) {
      history.start(session, false);
      history.applyReply(source, session, listReply(2, 1), true);
    } else if (messages.length === 1) {
      history.applyReply(source, session, listReply(1, 2), true);
    } else if (messages.length === 2) {
      allowed = messages.map(({ exportSnapshot }) =>
        history.canExportSnapshot(exportSnapshot!),
      );
      history.applyReply(source, session, listReply(0, 3), true);
      allowed.push(history.canExportSnapshot(messages[1].exportSnapshot!));
    }
    return null;
  }
  renderToStaticMarkup(createElement(Page));
  expect(allowed).toEqual([false, true, false]);
});

test("after a lost answer, the page has the searches of the site", () => {
  const session = { ...newSession, version: 1 };
  const { state } = results();
  const saved: ResumedSearch = {
    session,
    searches: [{ version: 1, state }],
    extensions: 0,
    expiresAt: Date.now() + 60000,
    sent: undefined,
    topK: undefined,
    summary: undefined,
    reply: undefined,
    summaryOnRequest: false,
  };
  const map = { ...state, place: "county:66000" };
  for (const [searches, topK] of [
    // Another area, the same search once more, and an answer without a list.
    [[...saved.searches, { version: 2, state: map }], 20],
    [[{ version: 2, state }], 10],
    [saved.searches, 10],
  ] as const) {
    let found: ReturnType<typeof useConversation>["conversation"] | undefined;
    function Page() {
      const history = useConversation();
      if (!found) {
        history.restore({ ...saved, session: { ...session } });
        history.missing(session, 2, [...searches]);
      }
      found = history.conversation;
      return null;
    }
    renderToStaticMarkup(createElement(Page));
    const { messages, versions } = found!;
    const kept = searches.map(({ version }) => version);
    // The tab keeps a search for a reload only if there is a version left.
    expect(versions).toEqual(kept);
    // The note about the answer stands last, so that nothing undoes it.
    expect(messages.map(({ searchVersion }) => searchVersion)).toEqual(
      kept.includes(2) ? [1, 2, undefined] : [1, undefined],
    );
    expect(resultLimit(messages)).toBe(topK);
  }
});

for (const when of ["before", "during"] as const)
  test(`a question that arrives ${when} its retry has one answer`, async ({
    page,
  }) => {
    let posts = 0;
    let arrive = () => Promise.resolve();
    await pauseClock(page);
    await serveAccess(page, anonymousAccess);
    await page.route("**/api/turn", async (route) => {
      if (++posts > 1) {
        await arrive();
        return route.continue();
      }
      const request = route.request();
      const headers = await request.allHeaders();
      arrive = async () => {
        const late = await page.request.fetch(request, { headers });
        expect(late.status()).toBe(200);
      };
      return route.abort("connectionreset");
    });
    await page.goto("/");
    await submit(page, "氣候資料");
    await reconnect(page, 625);
    await expect(activeAlert(page)).toContainText("網站沒有收到你的問題");
    if (when === "before") await arrive();
    await page.getByRole("button", { name: "重試這次搜尋" }).click();
    // The site refuses the second question, so the connection isn't lost.
    if (when === "during") await reconnect(page, 625, "正在確認這次搜尋");
    await expect(page.locator(".results")).toHaveCount(1);
    await composerReady(page);
    await expect(activeAlert(page)).toHaveCount(0);
    // Each question counts for a guest.
    expect(posts).toBe(when === "before" ? 1 : 2);
  });

test("a visitor can stop a retry and still get the first answer", async ({
  page,
}) => {
  const lookups: string[] = [];
  let posts = 0;
  let arrive = () => Promise.resolve();
  const isHeld = Promise.withResolvers<void>();
  await pauseClock(page);
  await serveAccess(page, anonymousAccess);
  await page.route("**/api/turn", async (route) => {
    posts++;
    const request = route.request();
    const headers = await request.allHeaders();
    arrive = async () => {
      const late = await page.request.fetch(request, { headers });
      expect(late.status()).toBe(200);
    };
    return route.abort("connectionreset");
  });
  await page.route("**/api/session", (route) => {
    const attempt = route.request().headers()["x-search-turn"];
    if (!attempt) return route.continue();
    if (lookups.push(attempt) !== 2) return route.continue();
    isHeld.resolve();
    return undefined;
  });
  await page.goto("/");
  await submit(page, "氣候資料");
  await reconnect(page, 625);
  await page.getByRole("button", { name: "重試這次搜尋" }).click();
  await isHeld.promise;
  await page.getByRole("button", { name: "停止等待" }).click();
  await expect(activeAlert(page)).toContainText("已停止等待");
  const check = page.getByRole("button", { name: "查看是否已有回覆" });
  await check.click();
  // The next retry asks for the lost question alone. No other was sent.
  await expect(activeAlert(page)).toContainText("網站沒有收到你的問題");
  await arrive();
  await page.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(page.locator(".results")).toHaveCount(1);
  await composerReady(page);
  expect(posts).toBe(1);
  expect(lookups).toEqual(Array.from({ length: 4 }, () => lookups[0]));
});

for (const [failure, words] of [
  ["connection", "連線中斷，正在重新連線"],
  ["website", "正在確認這次搜尋，請稍候"],
])
  test(`a check for the results says what it waits for (${failure})`, async ({
    page,
  }) => {
    const posted = Promise.withResolvers<void>();
    let isAway = true;
    await pauseClock(page);
    await serveAccess(page, anonymousAccess);
    await page.route("**/api/turn", async (route) => {
      expect((await route.fetch()).status()).toBe(200);
      posted.resolve();
    });
    const lookups = await observeRequests(page, "GET", "/api/session");
    await page.route("**/api/session", (route) => {
      if (!isAway || !route.request().headers()["x-search-turn"])
        return route.continue();
      if (failure === "connection") return route.abort("internetdisconnected");
      return route.fulfill({
        status: 503,
        json: { error: { code: "session_store_unavailable" } },
      });
    });
    await page.goto("/");
    await submit(page, "氣候資料");
    await posted.promise;
    await page.getByRole("button", { name: "停止等待" }).click();
    await page.getByRole("textbox").press("Enter");
    await lookups.advance([1250]);
    await lookups.finished(2);
    await expect(activeAlert(page)).toContainText(words);
    isAway = false;
    await page.clock.runFor(3000);
    await expect(page.locator(".results")).toHaveCount(1);
    await expect(activeAlert(page)).toHaveCount(0);
  });

/** Another tab asks the same as the question after `version`. */
async function askInOtherTab(page: Page, request: Request, version: number) {
  const data: Record<string, unknown> = request.postDataJSON();
  const headers = {
    ...(await request.allHeaders()),
    "x-search-turn": `v2:${version}:${"c".repeat(32)}`,
  };
  const reply = await page.request.post("/api/turn", {
    headers,
    data: { ...data, version },
  });
  expect(reply.status()).toBe(200);
}

async function loadLatest(page: Page, version: number) {
  await expect(activeAlert(page)).toContainText("這次搜尋的內容已經變更");
  await page.getByRole("button", { name: "再試一次" }).click();
  await composerReady(page);
  const back = page.getByRole("button", { name: "回到這個搜尋" });
  await expect(back.first()).toBeVisible();
  await page.unroute("**/api/turn");
  const next = page.waitForRequest("**/api/turn");
  await submit(page, "只要 CSV");
  expect((await next).postDataJSON()).toMatchObject({ version });
}

for (const earlier of [0, 1])
  test(`a lost answer after ${earlier} searches doesn't hide a later one of another tab`, async ({
    page,
  }) => {
    let posts = 0;
    let search = () => Promise.resolve();
    await pauseClock(page);
    await page.goto("/");
    if (earlier) {
      await submit(page, "氣候資料");
      await expect(page.locator(".results")).toHaveCount(1);
      await composerReady(page);
    }
    const version = earlier + 1;
    await page.route("**/api/turn", async (route) => {
      posts++;
      expect((await route.fetch()).status()).toBe(200);
      search = () => askInOtherTab(page, route.request(), version);
      return route.abort("connectionreset");
    });
    await page.route("**/api/session", async (route) => {
      const request = route.request();
      if (request.headers()["x-search-turn"])
        return route.fulfill({ json: { status: "committed", version } });
      if (request.method() === "GET") {
        await search();
        search = () => Promise.resolve();
      }
      return route.continue();
    });
    await submit(page, "颱風路徑");
    await reconnect(page, 625);
    await loadLatest(page, version + 1);
    expect(posts).toBe(1);
  });

test("a retry of the first question loads what another tab has found", async ({
  page,
}) => {
  let posts = 0;
  let search = () => Promise.resolve();
  await pauseClock(page);
  await serveAccess(page, anonymousAccess);
  await page.route("**/api/turn", (route) => {
    posts++;
    search = () => askInOtherTab(page, route.request(), 0);
    return route.abort("connectionreset");
  });
  await page.goto("/");
  await submit(page, "氣候資料");
  await reconnect(page, 625);
  await expect(activeAlert(page)).toContainText("網站沒有收到你的問題");
  await search();
  await page.getByRole("button", { name: "重試這次搜尋" }).click();
  await loadLatest(page, 1);
  expect(posts).toBe(1);
});

test("a visitor can go back to the search whose answer got lost", async ({
  page,
}) => {
  let isLost = false;
  let reads = 0;
  await pauseClock(page);
  await page.goto("/");
  await submit(page, "氣候資料");
  await expect(page.locator(".results")).toHaveCount(1);
  await composerReady(page);
  await page.route("**/api/turn", async (route) => {
    if (isLost) return route.continue();
    isLost = true;
    expect((await route.fetch()).status()).toBe(200);
    return route.abort("connectionreset");
  });
  await page.route("**/api/session", (route) => {
    if (route.request().headers()["x-search-turn"])
      return route.fulfill({ json: { status: "committed", version: 2 } });
    // No follow-up can start until the page knows the searches of the site.
    return ++reads > 1 ? route.continue() : route.abort();
  });
  await submit(page, "只要 CSV");
  await reconnect(page, 625);
  await expect(activeAlert(page)).toContainText("無法確認網站是否已回覆");
  await expect(page.getByRole("textbox")).toBeEnabled();
  await page.getByRole("button", { name: "查看是否已有回覆" }).click();
  const answers = page.locator(".message.assistant");
  await expect(answers).toHaveCount(3);
  await expect(answers.nth(1)).toContainText("先前的搜尋");
  await expect(answers.nth(2)).toContainText("網站沒有保留");
  await composerReady(page);
  await answers.nth(1).getByRole("button", { name: "回到這個搜尋" }).click();
  await expect(answers).toHaveCount(4);
  await expect(answers.nth(3).locator(".results")).toBeVisible();
});
