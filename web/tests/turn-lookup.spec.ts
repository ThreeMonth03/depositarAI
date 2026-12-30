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
import { reconnect } from "./late-reply";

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
    if (when === "during") await reconnect(page, 625);
    await expect(page.locator(".results")).toHaveCount(1);
    await composerReady(page);
    await expect(activeAlert(page)).toHaveCount(0);
    // Each question counts for a guest.
    expect(posts).toBe(when === "before" ? 1 : 2);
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
  await expect(page.getByRole("textbox")).toBeDisabled();
  await page.getByRole("button", { name: "查看搜尋結果" }).click();
  const answers = page.locator(".message.assistant");
  await expect(answers).toHaveCount(3);
  await expect(answers.nth(1)).toContainText("先前的搜尋");
  await expect(answers.nth(2)).toContainText("網站沒有保留");
  await composerReady(page);
  await answers.nth(1).getByRole("button", { name: "回到這次搜尋" }).click();
  await expect(answers).toHaveCount(4);
  await expect(answers.nth(3).locator(".results")).toBeVisible();
});
