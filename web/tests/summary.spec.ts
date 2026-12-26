import { expect, test } from "@playwright/test";

import type { TurnResult } from "../src/api/endpoints";
import { getLocale, getMessages, setLocale } from "../src/locale";
import {
  resultSections,
  selectTurns,
  withShownChanges,
} from "../src/search/summary";
import { results, sampleCards } from "./english-fixture";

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
  const resultSummary = (value: typeof search) =>
    resultSections(value).emptyMessage;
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

test("views share one grouping and keep distinct newest turns", () => {
  const cards = sampleCards(3);
  let visits = 0;
  const presentation = cards[0].presentation;
  Object.defineProperty(cards[0], "presentation", {
    get() {
      visits++;
      return presentation;
    },
  });
  const result = results({ cards, relevant_count: 1 });
  result.comparison_visible_count = 2;
  const first = {
    id: "1",
    text: "",
    role: "assistant" as const,
    result,
    overview: { state: "ready" as const, sentences: [] },
  };
  const second = {
    ...first,
    id: "2",
    result: results({ cards, relevant_count: 1 }),
    overview: { state: "loading" as const },
  };
  const reply = { id: "3", text: "Reply", role: "assistant" as const };
  const latest = { id: "4", text: "Next", role: "user" as const };
  const messages = [first, second, reply, latest];
  const view = selectTurns(messages);
  expect(visits).toBe(2);
  expect(view.latest).toBe(latest);
  expect(view.conditionTurn).toBe(reply);
  expect(view.latestResult).toBe(second);
  expect(view.visibleOverview(new Set(["1"]))).toBe(first);
  const sections = view.sections.get("1")!;
  expect(sections.primary).toEqual([0, 1]);
  expect(sections.countLabel).toBe("2 " + getMessages().resultCountGeneral(2));
  expect(view.sections.get("2")!.primary).toEqual([0]);
  const expanded = { ...second, expandedResults: true };
  expect(
    selectTurns([first, expanded]).visibleOverview(new Set(["1"])),
  ).toBeUndefined();
  expect(view.visibleOverview(new Set())).toBeUndefined();
});
