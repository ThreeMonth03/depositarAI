import { expect, test } from "@playwright/test";

import type { TurnResult } from "../src/api/endpoints";
import { getLocale, setLocale } from "../src/locale";
import { resultSummary } from "../src/search/summary";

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
    const unverified = {
      ...search,
      warnings: ["file_browse_verification_unavailable"] as NonNullable<
        TurnResult["search"]
      >["warnings"],
    };
    expect(resultSummary(unverified)).toBe(
      "The catalog check couldn’t finish. Try again in a moment.",
    );
    await setLocale("zh-TW");
    expect(resultSummary(unverified)).toBe(
      "暫時無法完成目錄查核，請稍後再試。",
    );
  } finally {
    await setLocale(previous);
  }
});
