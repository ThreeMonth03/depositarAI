import { expect, test } from "@playwright/test";

import type { TurnResult } from "../src/api/endpoints";
import { getLocale, setLocale } from "../src/locale";
import { resultSummary, withShownChanges } from "../src/search/summary";

test("only loading more keeps the changes from the last search", () => {
  const empty = { time: null, formats: null };
  const changes = {
    added: { ...empty, time: { start: "2024", end: "2024" } },
    kept: empty,
    removed: empty,
  };
  const result: TurnResult = {
    status: "ok",
    state: { ...empty, topic: "rain" },
    message: { text: "" },
    timing_ms: { total: 1 },
    notices: [],
    search: { cards: [], relevant_count: null, warnings: [] },
  };
  const messages = [
    { result: { ...result, changes } },
    { result: { ...result, status: "rejected" as const, search: null } },
  ];
  expect(withShownChanges(result, messages, { op: "repeat" }).changes).toEqual(
    changes,
  );
  expect(withShownChanges(result, messages).changes).toBeUndefined();
});

test("empty filtered searches distinguish unavailable catalog verification", async () => {
  const search: NonNullable<TurnResult["search"]> = {
    cards: [],
    warnings: [],
    relevant_count: null,
    applied_conditions: {
      place: null,
      time: null,
      formats: { mode: "any", include: ["PDF"], exclude: [] },
    },
  };
  const previous = getLocale();
  try {
    await setLocale("en");
    expect(resultSummary(search)).toBe(
      "No results match these filters. Try removing a filter.",
    );
    expect(
      resultSummary({
        ...search,
        applied_conditions: {
          place: null,
          time: null,
          formats: null,
          extensions: { mode: "any", include: ["pdf"], exclude: [] },
        },
      }),
    ).toBe(resultSummary(search));
    const unverified = {
      ...search,
      warnings: ["file_browse_verification_unavailable"] as NonNullable<
        TurnResult["search"]
      >["warnings"],
    };
    expect(resultSummary(unverified)).toBe(
      "The catalog check couldn’t finish. Try again in a moment.",
    );
    expect(
      resultSummary({
        ...unverified,
        warnings: ["rerank_fallback", ...unverified.warnings],
      }),
    ).toBe(resultSummary(unverified));
    await setLocale("zh-TW");
    expect(resultSummary(unverified)).toBe(
      "暫時無法完成目錄查核，請稍後再試。",
    );
  } finally {
    await setLocale(previous);
  }
});
