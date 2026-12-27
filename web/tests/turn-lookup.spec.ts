import { expect, test } from "@playwright/test";

import { sendTurn } from "../src/api/turn";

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

test("a conflict checks the earlier attempt before the retry", async () => {
  const original = globalThis.fetch;
  const first = "a".repeat(32);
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
      [first],
    );
    expect(reads).toEqual([`0:${first},0:${retry}`]);
    expect(result).toEqual({ committedVersion: 1 });
  } finally {
    globalThis.fetch = original;
  }
});
