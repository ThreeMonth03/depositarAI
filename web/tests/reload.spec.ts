import { expect, test } from "@playwright/test";

import { sendTurn } from "../src/api/turn";
import {
  readReload,
  rememberForReload,
  resumeSearch,
} from "../src/search/resume-after-reload";
import { results } from "./english-fixture";

const trace = {
  enabled: false,
  shared_search_id: null,
  consent_version: "search-trace-v4",
  retention_days: 3,
  capture_status: "disabled",
  deletion_status: "none",
};

test("each POST saves only the current lookup before fetch", async () => {
  const original = globalThis.fetch;
  const stored = new Map<string, string>();
  const attempts: string[] = [];
  const expiresAt = Date.now() + 60000;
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
  globalThis.fetch = async (_url, init) => {
    const header = new Headers(init?.headers).get("X-Search-Turn")!;
    attempts.push(header);
    expect(readReload(true)).toEqual({
      token: "session",
      expiresAt,
      lookup: {
        version: 0,
        topK: 10,
        ids: [header.split(":").at(-1), "b".repeat(32)],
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
      ["b".repeat(32)],
      1,
      undefined,
      true,
      (lookup) => rememberForReload({ token: "session", expiresAt, lookup }),
    );
    expect(new Set(attempts).size).toBe(2);
  } finally {
    globalThis.fetch = original;
    Reflect.deleteProperty(globalThis, "sessionStorage");
    Reflect.deleteProperty(globalThis, "location");
  }
});

for (const outcome of ["reply", "missing", "failed", "absent"]) {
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
            version: 1,
            expires_in: 1700,
            max_turns: 20,
            searches: [{ version: 1, state: answer.result.state }],
          },
        });
      if (outcome === "absent") return new Response(null, { status: 204 });
      if (outcome === "failed") return Response.json({ status: "failed" });
      if (outcome === "missing")
        return Response.json({ status: "committed", version: 1 });
      return Response.json(answer);
    };
    try {
      const saved = await resumeSearch(
        {
          token: "session",
          expiresAt: Date.now() + 60000,
          lookup: { version: 0, ids: [id], topK: 10 },
        },
        new AbortController().signal,
      );
      expect(calls).toEqual([`GET 0:${id}`, "GET status"]);
      expect(saved?.session.version).toBe(1);
      expect(saved?.reply?.result).toEqual(
        outcome === "reply" ? answer.result : undefined,
      );
    } finally {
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

test("a busy worker gets only reads until it returns the reply", async () => {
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
        { error: { code: "busy" } },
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

test("a first text reply needs no saved search", async () => {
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
