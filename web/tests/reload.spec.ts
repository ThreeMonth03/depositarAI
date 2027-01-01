import { expect, type Page, test } from "@playwright/test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { openSession, sendTurn } from "../src/api/turn";
import { getMessages, localize } from "../src/locale";
import type { OverviewView } from "../src/search/messages";
import { useOverviews } from "../src/search/overview";
import {
  readReload,
  rememberForReload,
  resumeSearch,
} from "../src/search/resume-after-reload";
import { activeAlert } from "./access-fixture";
import { composerReady, earlierSearch, keepQuestion } from "./ask";
import {
  advance,
  fixture,
  results,
  search as sendQuestion,
} from "./english-fixture";
import { sendTurn as answerTurn } from "./fixture-replies";

const trace = {
  enabled: false,
  shared_search_id: null,
  consent_version: "search-trace-v4",
  retention_days: 3,
  capture_status: "disabled",
  deletion_status: "none",
};

test("the session clock starts before the successful POST", async () => {
  const original = globalThis.fetch;
  const clock = Date.now;
  const started = clock();
  let now = started;
  Date.now = () => now;
  globalThis.fetch = async () => {
    now += 3500;
    if (now === started + 3500)
      return Response.json({ error: { code: "invalid" } }, { status: 422 });
    return Response.json({
      token: "session",
      version: 0,
      expires_in: 1800,
      max_turns: 20,
    });
  };
  try {
    const opened = await openSession(true, new AbortController().signal);
    expect(opened.expiresAt).toBe(started + 3500 + 1800_000);
  } finally {
    Date.now = clock;
    globalThis.fetch = original;
  }
});

function installStorage(stored: Map<string, string>) {
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => stored.get(key),
      setItem: (key: string, value: string) => stored.set(key, value),
      removeItem: (key: string) => stored.delete(key),
    },
  });
  Object.defineProperty(globalThis, "location", {
    configurable: true,
    value: { pathname: "/" },
  });
}

function clearStorage() {
  Reflect.deleteProperty(globalThis, "sessionStorage");
  Reflect.deleteProperty(globalThis, "location");
}

test("each POST saves only the current lookup before fetch", async () => {
  const original = globalThis.fetch;
  const stored = new Map<string, string>();
  const attempts: string[] = [];
  const expiresAt = Date.now() + 60000;
  installStorage(stored);
  globalThis.fetch = async (_url, init) => {
    const header = new Headers(init?.headers).get("X-Search-Turn")!;
    attempts.push(header);
    expect(readReload(true)).toEqual({
      token: "session",
      expiresAt,
      lookup: {
        version: 0,
        topK: 10,
        protectedAttempt: true,
        ids: [header.split(":").at(-1)],
      },
    });
    expect(stored.get("depositar.search")).not.toContain("private question");
    return attempts.length === 1
      ? Response.json(
          { error: { code: "busy" } },
          { status: 429, headers: { "Retry-After": "1" } },
        )
      : Response.json({});
  };
  try {
    await sendTurn(
      {
        query: "private question",
        version: 0,
        timezone: "UTC",
        top_k: 10,
        attempt: "a".repeat(32),
      },
      "session",
      () => true,
      () => {},
      1,
      undefined,
      true,
      (lookup) => rememberForReload({ token: "session", expiresAt, lookup }),
    );
    expect(new Set(attempts).size).toBe(2);
  } finally {
    globalThis.fetch = original;
    clearStorage();
  }
});

for (const [outcome, expected] of [
  ["reply", { reply: { version: 1 }, summaryOnRequest: true }],
  ["missing", { committedVersion: 1 }],
  ["failed", { uncommitted: "failed" }],
  ["absent", { uncommitted: "unknown" }],
  ["unadmitted", { uncommitted: "not_admitted" }],
] as const) {
  test(`reload reads the first attempt by GET: ${outcome}`, async () => {
    const original = globalThis.fetch;
    const calls: string[] = [];
    const id = "a".repeat(32);
    const answer = {
      version: 1,
      context_used: { reference_date: "2026-12-25", timezone: "UTC" },
      result: results(),
      search_versions: [1],
      trace,
    };
    globalThis.fetch = async (_url, init) => {
      const header = new Headers(init?.headers).get("X-Search-Turn");
      calls.push(`${init?.method} ${header ?? "status"}`);
      if (!header)
        return Response.json({
          trace,
          resume: {
            ...(outcome === "reply" ? { extensions: 3 } : {}),
            version: 1,
            expires_in: 1700,
            max_turns: 20,
            searches: [{ version: 1, state: answer.result.state }],
          },
        });
      if (outcome === "absent" || outcome === "unadmitted")
        return new Response(null, {
          status: 204,
          headers: { "X-Search-Turn-Status": "not_admitted" },
        });
      if (outcome === "failed") return Response.json({ status: "failed" });
      if (outcome === "missing")
        return Response.json({ status: "committed", version: 1 });
      return Response.json(answer, {
        headers: { "X-Search-Summary": "manual" },
      });
    };
    try {
      const saved = await resumeSearch(
        {
          token: "session",
          expiresAt: Date.now() + 60000,
          lookup: {
            version: 0,
            ids: [id],
            topK: 10,
            protectedAttempt: outcome === "unadmitted",
          },
        },
        new AbortController().signal,
      );
      expect(calls).toEqual([`GET 0:${id}`, "GET status"]);
      expect(saved?.session.version).toBe(1);
      expect(saved?.sent).toMatchObject(expected);
      expect(saved?.extensions).toBe(outcome === "reply" ? 3 : undefined);
      expect(saved?.reply?.result).toEqual(
        outcome === "reply" ? answer.result : undefined,
      );
    } finally {
      globalThis.fetch = original;
    }
  });
}

for (const age of [
  0, 120_000, 600_000, 1_799_000, 1_800_000, 7_200_000, -3_600_000,
]) {
  test(`a copied handle after ${String(age)} ms`, async () => {
    const original = globalThis.fetch;
    const clock = Date.now;
    const now = clock();
    const stored = new Map<string, string>();
    installStorage(stored);
    const calls: string[] = [];
    Date.now = () => now;
    globalThis.fetch = async (_url, init) => {
      calls.push(init!.method!);
      Date.now = () => now + 3500;
      return Response.json({
        trace,
        resume: {
          version: 1,
          extensions: 1,
          expires_in: 1700,
          max_turns: 20,
          searches: [{ version: 1, state: results().state }],
        },
      });
    };
    try {
      const handle = { token: "session", expiresAt: now - age };
      rememberForReload(handle);
      const saved = readReload(true);
      expect(stored.size).toBe(0);
      expect(saved).toEqual(handle);
      const restored = await resumeSearch(saved!, new AbortController().signal);
      expect(calls).toEqual(["GET"]);
      expect(restored?.expiresAt).toBe(now + 1700_000);
      expect(restored?.extensions).toBe(1);
    } finally {
      Date.now = clock;
      globalThis.fetch = original;
      clearStorage();
    }
  });
}

for (const outcome of ["expired", "invalid", "elapsed"]) {
  test(`a stale handle gets no time from an ${outcome} status`, async () => {
    const original = globalThis.fetch;
    const clock = Date.now;
    const now = clock();
    const calls: string[] = [];
    Date.now = () => now;
    globalThis.fetch = async (_url, init) => {
      calls.push(init!.method!);
      if (outcome === "expired")
        return Response.json(
          { error: { code: "session_expired" } },
          { status: 410 },
        );
      Date.now = () => now + 2000;
      return Response.json({
        trace,
        resume: {
          version: 1,
          extensions: 1,
          max_turns: 20,
          searches: [],
          expires_in: outcome === "invalid" ? 2000 : 1,
        },
      });
    };
    try {
      const read = resumeSearch(
        { token: "session", expiresAt: now - 1000 },
        new AbortController().signal,
      );
      if (outcome === "expired")
        await expect(read).rejects.toMatchObject({ status: 410 });
      else if (outcome === "invalid")
        await expect(read).rejects.toThrow("invalid_session_response");
      else expect(await read).toBeNull();
      expect(calls).toEqual(["GET"]);
    } finally {
      Date.now = clock;
      globalThis.fetch = original;
    }
  });
}

test("reading an expired key removes it even without a reload", () => {
  const stored = new Map([["depositar.search", "1:expired"]]);
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => stored.get(key),
      removeItem: (key: string) => stored.delete(key),
    },
  });
  try {
    expect(readReload()).toBeUndefined();
    expect(stored.size).toBe(0);
  } finally {
    Reflect.deleteProperty(globalThis, "sessionStorage");
  }
});

test("a wrong committed version keeps the lookup reference", async () => {
  const original = globalThis.fetch;
  const requestId = "b".repeat(32);
  globalThis.fetch = async () =>
    Response.json(
      { status: "committed", version: 4 },
      { headers: { "X-Request-ID": requestId } },
    );
  try {
    const read = resumeSearch(
      {
        token: "session",
        expiresAt: Date.now() + 60_000,
        lookup: { version: 1, ids: ["a".repeat(32)], topK: 10 },
      },
      new AbortController().signal,
    );
    await expect(read).rejects.toMatchObject({ requestId });
  } finally {
    globalThis.fetch = original;
  }
});

test("a different visitor cannot read the saved attempt", async () => {
  const original = globalThis.fetch;
  const calls: string[] = [];
  globalThis.fetch = async (_url, init) => {
    calls.push(init!.method!);
    return Response.json(
      { error: { code: "session_required" } },
      { status: 401 },
    );
  };
  try {
    const read = resumeSearch(
      {
        token: "session",
        expiresAt: Date.now() + 60000,
        lookup: { version: 0, ids: ["a".repeat(32)], topK: 10 },
      },
      new AbortController().signal,
    );
    await expect(read).rejects.toMatchObject({ code: "session_required" });
    expect(calls).toEqual(["GET"]);
  } finally {
    globalThis.fetch = original;
  }
});

test("a rate-limited lookup gets only reads until the reply", async () => {
  const original = globalThis.fetch;
  const ids = ["a".repeat(32), "b".repeat(32)];
  const calls: string[] = [];
  const result = results();
  globalThis.fetch = async (_url, init) => {
    expect(init?.method).toBe("GET");
    const header = new Headers(init?.headers).get("X-Search-Turn");
    if (!header) return Response.json({ trace });
    calls.push(header);
    if (calls.length === 1)
      return Response.json(
        { error: { code: "rate_limited" } },
        { status: 429, headers: { "Retry-After": "1" } },
      );
    return Response.json({
      trace,
      version: 1,
      context_used: { reference_date: "2026-12-25", timezone: "UTC" },
      result,
    });
  };
  try {
    const saved = await resumeSearch(
      {
        token: "session",
        expiresAt: Date.now() + 60000,
        lookup: { version: 0, ids, topK: 10 },
      },
      new AbortController().signal,
    );
    expect(calls).toEqual(Array(2).fill(`0:${ids[0]},0:${ids[1]}`));
    expect(saved?.reply?.result).toEqual(result);
  } finally {
    globalThis.fetch = original;
  }
});

for (const outcome of ["failed", "not_admitted"] as const) {
  test(`first lookup keeps ${outcome} without earlier searches`, async () => {
    const original = globalThis.fetch;
    const calls: string[] = [];
    globalThis.fetch = async (_url, init) => {
      calls.push(String(init?.method));
      if (!new Headers(init?.headers).has("X-Search-Turn"))
        return Response.json({ trace });
      if (outcome === "failed")
        return Response.json({ status: outcome, trace });
      return new Response(null, {
        status: 204,
        headers: { "X-Search-Turn-Status": outcome },
      });
    };
    try {
      const saved = await resumeSearch(
        {
          token: "session",
          expiresAt: Date.now() + 60_000,
          lookup: {
            version: 0,
            ids: ["a".repeat(32)],
            topK: 10,
            protectedAttempt: true,
          },
        },
        new AbortController().signal,
      );
      expect(calls).toEqual(["GET", "GET"]);
      expect(saved?.sent).toMatchObject({ uncommitted: outcome });
      expect(saved?.session.version).toBe(0);
      expect(saved?.searches).toEqual([]);
      expect(saved?.reply).toBeUndefined();
    } finally {
      globalThis.fetch = original;
    }
  });
}

test("an older server returns a first text reply", async () => {
  const original = globalThis.fetch;
  const answer = {
    version: 1,
    context_used: { reference_date: "2026-12-25", timezone: "UTC" },
    result: { ...results(), search: null, message: { text: "No data" } },
    trace,
  };
  const expiresAt = Date.now() + 60000;
  globalThis.fetch = async (_url, init) => {
    expect(init?.method).toBe("GET");
    return Response.json(
      new Headers(init?.headers).has("X-Search-Turn") ? answer : { trace },
    );
  };
  try {
    const saved = await resumeSearch(
      {
        token: "session",
        expiresAt,
        lookup: { version: 0, ids: ["a".repeat(32)], topK: 10 },
      },
      new AbortController().signal,
    );
    expect(saved?.reply?.result.message).toEqual(answer.result.message);
    expect(saved?.searches).toEqual([]);
    expect(saved?.session.version).toBe(1);
    expect(saved?.expiresAt).toBe(expiresAt);
  } finally {
    globalThis.fetch = original;
  }
});

test("a help reply keeps the search of its version after a reload", async () => {
  const original = globalThis.fetch;
  const searches = [1, 2].map((version) => ({
    version,
    state: { ...results().state, topic: `Topic ${String(version)}` },
  }));
  const reply = {
    version: 2,
    context_used: { reference_date: "2026-12-25", timezone: "UTC" },
    result: {
      ...results(),
      status: "rejected",
      search: null,
      message: { code: "distress", params: {}, text: "Call" },
    },
    search_versions: [1, 2],
    trace,
  };
  globalThis.fetch = async (_url, init) =>
    Response.json(
      new Headers(init?.headers).has("X-Search-Turn")
        ? reply
        : {
            trace,
            resume: { version: 2, expires_in: 1200, max_turns: 20, searches },
          },
    );
  try {
    const saved = await resumeSearch(
      {
        token: "session",
        expiresAt: Date.now() + 60000,
        lookup: { version: 2, ids: ["a".repeat(32)], topK: 10 },
      },
      new AbortController().signal,
    );
    expect(saved?.reply?.version).toBe(2);
    expect(saved?.searches).toEqual(searches);
  } finally {
    globalThis.fetch = original;
  }
});

test("a reload keeps the full set of possible attempts", () => {
  const stored = new Map<string, string>();
  installStorage(stored);
  try {
    const handle = {
      token: "session",
      expiresAt: Date.now() + 60000,
      lookup: {
        version: 1,
        topK: 10,
        ids: ["a", "b", "c", "d"].map((id) => id.repeat(32)),
      },
    };
    rememberForReload(handle);
    expect(readReload(true)).toEqual(handle);
  } finally {
    clearStorage();
  }
});

test("a reload rejects two searches with the same version", async () => {
  const original = globalThis.fetch;
  const search = { version: 1, state: results().state };
  globalThis.fetch = async () =>
    Response.json({
      trace,
      resume: {
        version: 1,
        expires_in: 1200,
        max_turns: 20,
        searches: [search, search],
      },
    });
  try {
    const handle = { token: "session", expiresAt: Date.now() + 60000 };
    await expect(
      resumeSearch(handle, new AbortController().signal),
    ).rejects.toThrow("invalid_session_response");
  } finally {
    globalThis.fetch = original;
  }
});

test("cancelling during the final read discards its answer", async () => {
  const original = globalThis.fetch;
  const controller = new AbortController();
  globalThis.fetch = async () => {
    controller.abort();
    return Response.json({
      trace,
      resume: {
        version: 1,
        expires_in: 1200,
        max_turns: 20,
        searches: [{ version: 1, state: results().state }],
      },
    });
  };
  try {
    const handle = { token: "session", expiresAt: Date.now() + 60000 };
    const read = resumeSearch(handle, controller.signal);
    await expect(read).rejects.toMatchObject({ name: "AbortError" });
  } finally {
    globalThis.fetch = original;
  }
});

test("withdrawal between reads wins over the recovered turn", async () => {
  const original = globalThis.fetch;
  const recording = {
    ...trace,
    enabled: true,
    shared_search_id: "b".repeat(32),
    capture_status: "captured",
  };
  const withdrawn = {
    ...recording,
    enabled: false,
    capture_status: "revoked",
    deletion_status: "complete",
  };
  const resume = { version: 1, expires_in: 1200, max_turns: 20, searches: [] };
  globalThis.fetch = async (_url, init) =>
    Response.json(
      new Headers(init?.headers).has("X-Search-Turn")
        ? {
            version: 1,
            context_used: { reference_date: "2026-12-25", timezone: "UTC" },
            result: {
              ...results(),
              search: null,
              catalog_count: true,
              count_version: 1,
            },
            search_versions: [1],
            trace: recording,
          }
        : { trace: withdrawn, resume },
    );
  try {
    const saved = await resumeSearch(
      {
        token: "session",
        expiresAt: Date.now() + 60000,
        lookup: { version: 0, ids: ["a".repeat(32)], topK: 10 },
      },
      new AbortController().signal,
    );
    expect(saved?.reply?.trace).toEqual(withdrawn);
    expect(saved?.reply?.search_versions).toBeUndefined();
    expect(saved?.reply?.result.count_version).toBeUndefined();
  } finally {
    globalThis.fetch = original;
  }
});

test("a later reply replaces just its own saved search", async () => {
  const original = globalThis.fetch;
  const result = results();
  const searches = [1, 2].map((version) => ({ version, state: result.state }));
  const lookup = { version: 1, ids: ["a".repeat(32)], topK: 20 };
  const handle = { token: "session", expiresAt: Date.now() + 60000, lookup };
  let version = 2;
  globalThis.fetch = async (_url, init) => {
    expect(init?.method).toBe("GET");
    if (new Headers(init?.headers).has("X-Search-Turn"))
      return Response.json({
        version: 2,
        context_used: { reference_date: "2026-12-25", timezone: "UTC" },
        result,
        search_versions: [1, 2],
        trace,
      });
    return Response.json({
      trace,
      resume: { version, expires_in: 1200, max_turns: 20, searches },
    });
  };
  try {
    const read = () => resumeSearch(handle, new AbortController().signal);
    const saved = await read();
    expect(saved?.reply?.version).toBe(2);
    expect(saved?.searches).toEqual([searches[0]]);
    expect(saved?.topK).toBe(20);
    version = 3;
    const advanced = await read();
    expect(advanced?.reply).toBeUndefined();
    expect(advanced?.searches).toEqual(searches);
    expect(advanced?.session.version).toBe(3);
  } finally {
    globalThis.fetch = original;
  }
});

for (const order of ["before", "between", "after"]) {
  for (const suffix of ["", ":+0"]) {
    test(`commit ${order} the reads with suffix "${suffix}"`, async () => {
      const original = globalThis.fetch;
      const clock = Date.now;
      const now = clock();
      const { state } = results();
      const id = "a".repeat(32);
      const key = "depositar.search";
      const stored = new Map([
        [key, `${now - 1000}:session:1:10:${id}${suffix}`],
      ]);
      installStorage(stored);
      const calls: string[] = [];
      let version = order === "before" ? 2 : 1;
      Date.now = () => now;
      globalThis.fetch = async (_url, init) => {
        expect(init?.method).toBe("GET");
        if (new Headers(init?.headers).has("X-Search-Turn")) {
          calls.push("lookup");
          Date.now = () => now + 3500;
          if (version === 2)
            return Response.json({ status: "committed", version });
          if (order === "between") version++;
          return new Response(null, { status: 204 });
        }
        calls.push("status");
        Date.now = () => now + 5000;
        const searches = [{ version: 1, state }];
        const resume = {
          version,
          extensions: 1,
          expires_in: 1200,
          max_turns: 20,
          searches,
        };
        version = 2;
        return Response.json({ trace, resume });
      };
      try {
        const handle = readReload(true);
        expect(handle?.lookup?.ids).toEqual([id]);
        const { signal } = new AbortController();
        const saved = await resumeSearch(handle!, signal);
        expect(calls).toEqual(["lookup", "status"]);
        expect(saved?.session.version).toBe(order === "after" ? 1 : 2);
        expect(saved?.extensions).toBe(1);
        // The remaining lifetime belongs to the status request.
        expect(saved?.expiresAt).toBe(now + 3500 + 1200_000);
        expect(saved?.searches).toEqual([{ version: 1, state }]);
      } finally {
        Date.now = clock;
        globalThis.fetch = original;
        clearStorage();
      }
    });
  }
}

for (const flag of ["manual", "auto", "offered"] as const) {
  test(`reload retains the ${flag} summary flag with the turn lookup`, () => {
    const stored = new Map<string, string>();
    installStorage(stored);
    const handle = {
      token: "session",
      expiresAt: Date.now() + 60_000,
      lookup: { version: 0, topK: 10, ids: ["a".repeat(32)] },
      summary: flag,
    };
    try {
      rememberForReload(handle);
      expect(readReload(true)).toEqual(handle);
      expect(stored.get("depositar.search")).toBe(
        `${handle.expiresAt}:session:0:10:${handle.lookup.ids[0]}:${flag}`,
      );
    } finally {
      clearStorage();
    }
  });
}

test("reload keeps a stopped automatic summary waiting for a click", async () => {
  const original = globalThis.fetch;
  const result = results();
  const answer = {
    version: 1,
    context_used: { reference_date: "2026-12-25", timezone: "UTC" },
    result,
    search_versions: [1],
    trace,
  };
  globalThis.fetch = async (_, init) =>
    Response.json(
      new Headers(init?.headers).has("X-Search-Turn")
        ? answer
        : {
            trace,
            resume: {
              version: 1,
              max_turns: 20,
              expires_in: 1700,
              searches: [{ version: 1, state: result.state }],
            },
          },
    );
  try {
    const saved = await resumeSearch(
      {
        token: "session",
        expiresAt: Date.now() + 60_000,
        lookup: { version: 0, topK: 10, ids: ["a".repeat(32)] },
        summary: "offered",
      },
      new AbortController().signal,
    );
    expect(saved?.reply?.result).toEqual(result);
    expect(saved?.summaryOnRequest).toBe(true);
  } finally {
    globalThis.fetch = original;
  }
});

test("a spent offer on reload reports the missing summary once", async () => {
  const original = globalThis.fetch;
  const finished = Promise.withResolvers<OverviewView | undefined>();
  const session = {
    token: "session",
    version: 1,
    max_turns: 20,
    expires_in: 60,
  };
  const target = { session, version: 1, cited: 2, recovery: "auto" as const };
  let calls = 0;
  globalThis.fetch = async () => {
    calls++;
    return Response.json(
      { error: { code: "overview_unavailable" } },
      { status: 409 },
    );
  };
  try {
    let begin: (() => void) | undefined;
    function Request() {
      const { request } = useOverviews(
        (current) => current === session,
        (id, view) => {
          expect(id).toBe("restored");
          if (view?.state !== "loading") finished.resolve(view);
        },
      );
      begin = () => request("restored", target, false);
      return null;
    }
    renderToStaticMarkup(createElement(Request));
    begin!();
    const view = await finished.promise;
    expect(view).toMatchObject({ state: "failed", retry: false });
    if (view?.state === "failed")
      expect(localize(view.message)).toBe(getMessages().overviewLost);
    expect(calls).toBe(1);
  } finally {
    globalThis.fetch = original;
  }
});

async function reloadHistory(page: Page, lookup: string) {
  await fixture(page, (route) => route.abort());
  await page.route("**/api/session", (route) => {
    const request = route.request();
    if (request.method() === "PATCH") {
      expect(request.postDataJSON()).toEqual({ extensions: 1 });
      return route.fulfill({
        json: { extension: { extensions: 2, expires_in: 1860 } },
      });
    }
    if (request.headers()["x-search-turn"]) {
      const broken = !lookup.endsWith(":offered");
      return route.fulfill({
        json: { status: "committed", version: broken ? 4 : 2 },
        headers: { "X-Request-ID": "b".repeat(32) },
      });
    }
    return route.fulfill({
      json: {
        trace,
        resume: {
          version: 2,
          extensions: 1,
          expires_in: 60,
          max_turns: 20,
          searches: [{ version: 2, state: results().state }],
        },
      },
    });
  });
  await page.goto("/?lang=en");
  // The page clears this key when it leaves, so write it for the reload.
  await page.addInitScript((suffix) => {
    const expires = String(Date.now() + 60_000);
    sessionStorage.setItem("depositar.search", `${expires}:session${suffix}`);
  }, lookup);
  await page.reload();
}

test("a stale copy asks once and keeps the draft typed during reload", async ({
  page,
}) => {
  await fixture(page, (route) => route.abort());
  const gate = Promise.withResolvers<void>();
  const reads: string[] = [];
  await page.route("**/api/session", async (route) => {
    reads.push(route.request().method());
    await gate.promise;
    return route.fulfill({
      json: {
        trace,
        resume: {
          version: 1,
          expires_in: 1700,
          extensions: 1,
          max_turns: 20,
          searches: [{ version: 1, state: results().state }],
        },
      },
    });
  });
  await page.goto("/?lang=en");
  await page.addInitScript(() => {
    const expires = String(Date.now() - 120_000);
    sessionStorage.setItem("depositar.search", expires + ":session");
  });
  await page.reload();
  await expect.poll(() => reads.length).toBe(1);
  const box = page.getByRole("search").getByRole("textbox");
  await box.fill("Birds in 2024");
  gate.resolve();
  await expect(earlierSearch(page, 1)).toBeVisible();
  await expect(box).toHaveValue("Birds in 2024");
  expect(
    await page.evaluate(() => sessionStorage.getItem("depositar.search")),
  ).toBeNull();
  expect(reads).toEqual(["GET"]);
});

test("earlier searches alone can be extended after reload", async ({
  page,
}) => {
  await reloadHistory(page, "");
  const earlier = earlierSearch(page, 2);
  await expect(earlier).toBeVisible();
  const warning = page.locator(".result-expiry");
  await expect(warning).toContainText("This search expires");
  await expect(warning.getByText("Download and share")).toHaveCount(0);
  await warning
    .getByRole("button", { name: "Keep for 30 more minutes" })
    .click();
  await expect(page.locator(".result-extended")).toContainText(
    "30 more minutes",
  );
  await expect(earlier).toBeVisible();
});

test("an expired reply for an offered summary keeps the earlier searches", async ({
  page,
}) => {
  await reloadHistory(page, `:1:10:${"a".repeat(32)}:offered`);
  await expect(earlierSearch(page, 2)).toBeVisible();
  await expect(activeAlert(page)).toContainText("The page was reloaded");
  await expect(activeAlert(page)).not.toContainText("Please ask it again");
});

test("a malformed recovered answer shows its reference", async ({ page }) => {
  await reloadHistory(page, `:1:10:${"a".repeat(32)}`);
  await expect(activeAlert(page)).toContainText("Reference bbbbbbbbbbbb");
});

test("a question that another tab held up can move to a new search", async ({
  page,
}) => {
  const question = "Only stations in Yilan since 2020";
  const conflict = {
    status: 409,
    json: { error: { code: "session_changed" } },
  };
  await fixture(page, (route) =>
    route.request().postDataJSON().version
      ? route.fulfill(conflict)
      : answerTurn(route, {
          version: 1,
          search_versions: [1],
          context_used: { reference_date: "2026-12-25", timezone: "UTC" },
          result: results({ relevant_count: null }),
        }),
  );
  await page.route("**/api/session", (route) =>
    route.request().method() === "GET"
      ? route.fulfill(conflict)
      : route.fallback(),
  );
  await page.goto("/?lang=en");
  await sendQuestion(page, "Rain");
  await expect(page.locator(".results")).toHaveCount(1);
  await sendQuestion(page, question);
  const restart = keepQuestion(page);
  await expect(restart).toBeEnabled();
  await expect(advance(page)).toHaveValue(question);
  await restart.click();
  await expect(page.locator(".message")).toHaveCount(0);
  await expect(advance(page)).toHaveValue(question);
  await composerReady(page);
});

test("searches with the same line show their numbers", async ({ page }) => {
  const searches = ["Rivers", "Birds", "Rivers"].map((topic, index) => ({
    version: index + 1,
    state: { ...results().state, topic, time: null, formats: null },
  }));
  await fixture(page, (route) => route.abort());
  await page.route("**/api/session", (route) =>
    route.fulfill({
      json: {
        trace,
        resume: { version: 3, expires_in: 1700, max_turns: 20, searches },
      },
    }),
  );
  await page.goto("/?lang=en");
  await page.addInitScript(() => {
    const expires = Date.now() + 60_000;
    sessionStorage.setItem("depositar.search", `${expires}:session`);
  });
  await page.reload();
  await expect(page.locator(".previous-results p")).toHaveText([
    "Rivers (number 1)",
    "Birds",
    "Rivers (number 3)",
  ]);
});
