import { expect, test } from "@playwright/test";

import type { SearchState } from "../src/api/endpoints";
import { getLocale, setLocale } from "../src/locale";
import { questionFromFilters } from "../src/search/question-from-filters";
import cases from "./current-search.json" with { type: "json" };
import { conditions, results } from "./english-fixture";

test("the page writes the same questions the planner reads", async () => {
  const previous = getLocale();
  try {
    for (const locale of ["en", "zh-TW"] as const) {
      await setLocale(locale);
      for (const example of cases) {
        const draft = questionFromFilters(example.state as SearchState);
        expect(draft.omitted).toEqual([]);
        expect(draft.text).toBe(example[locale]);
      }
    }
  } finally {
    await setLocale(previous);
  }
});

test("copy applied filters and name a refused area", async () => {
  const previous = getLocale();
  const result = results({
    warnings: ["condition_filter_unavailable"],
    parsed_conditions: { ...conditions, place: "county:63000" },
  });
  result.state.place = "county:63000";
  try {
    for (const [locale, area] of [
      ["en", "Taipei City"],
      ["zh-TW", "臺北市"],
    ] as const) {
      await setLocale(locale);
      const draft = questionFromFilters(result.state, result.search);
      expect(draft.text).not.toContain(area);
      expect(draft.text).toContain("CSV");
      expect(draft.notApplied).toEqual([area]);
      const none = questionFromFilters(result.state, {
        ...result.search!,
        applied_conditions: null,
      });
      expect(none.text).toBe(result.state.topic);
      expect(none.notApplied).toContain(area);
    }
  } finally {
    await setLocale(previous);
  }
});

test("a map and catalog choices are named when they cannot travel", () => {
  const draft = questionFromFilters({
    topic: "rain",
    time: null,
    formats: null,
    place: "bbox:120.0000000,23.0000000,121.0000000,24.0000000",
    publisher: { mode: "any", include: ["Example"], exclude: [] },
    language: { mode: "any", include: [], exclude: ["en"] },
  });
  expect(draft.text).toBe("rain");
  expect(draft.omitted).toHaveLength(3);
  expect(draft.omitted.join(" ")).toContain("Example");
});

test("the complete question must fit before and after normalization", () => {
  const state = { time: null, formats: null };
  for (const topic of ["水".repeat(513), "ﬃ".repeat(171)]) {
    expect(questionFromFilters({ ...state, topic }).text).toBe("");
  }
  expect(
    questionFromFilters({ ...state, topic: "水".repeat(512) }).text,
  ).toHaveLength(512);
  expect(
    questionFromFilters({ ...state, topic: "", place: "bbox:x" }).text,
  ).toBe("");
});
