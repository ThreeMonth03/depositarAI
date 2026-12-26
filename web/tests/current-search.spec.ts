import { expect, test } from "@playwright/test";

import type { SearchState } from "../src/api/endpoints";
import { getLocale, setLocale } from "../src/locale";
import { currentQuestion } from "../src/search/current-question";
import cases from "./current-search.json" with { type: "json" };

test("the page writes the same questions the planner reads", async () => {
  const previous = getLocale();
  try {
    for (const locale of ["en", "zh-TW"] as const) {
      await setLocale(locale);
      for (const example of cases) {
        const draft = currentQuestion(example.state as SearchState);
        expect(draft.omitted).toEqual([]);
        expect(draft.text).toBe(example[locale]);
      }
    }
  } finally {
    await setLocale(previous);
  }
});

test("a map and catalog choices are named when they cannot travel", () => {
  const draft = currentQuestion({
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
    expect(currentQuestion({ ...state, topic }).text).toBe("");
  }
  expect(
    currentQuestion({ ...state, topic: "水".repeat(512) }).text,
  ).toHaveLength(512);
  expect(currentQuestion({ ...state, topic: "", place: "bbox:x" }).text).toBe(
    "",
  );
});
