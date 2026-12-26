import { expect, test } from "@playwright/test";

import type { TurnResult } from "../src/api/endpoints";
import { getLocale, getMessages, setLocale } from "../src/locale";
import { conditionChanges, resultChips } from "../src/result-conditions";
import { noticeLabels } from "../src/search/notices";

test("a failed county stays named and removable beside CSV", async () => {
  const place = "county:10002";
  const formats = { mode: "any" as const, include: ["CSV"], exclude: [] };
  const state = { topic: "", place, formats, time: null };
  const result: TurnResult = {
    status: "ok",
    state,
    message: { text: "" },
    timing_ms: {},
    changes: {
      kept: state,
      added: { time: null, formats: null },
      removed: { time: null, formats: null },
    },
    search: {
      cards: [],
      relevant_count: null,
      warnings: ["condition_filter_unavailable"],
      parsed_conditions: state,
      applied_conditions: { time: null, place: null, formats },
    },
  };
  const previous = getLocale();
  try {
    for (const [locale, name] of [
      ["en", "Yilan County"],
      ["zh-TW", "宜蘭縣"],
    ] as const) {
      await setLocale(locale);
      const { chips, appliedCount } = resultChips(result, { place: "p" });
      expect(appliedCount).toBe(1);
      const county = chips.find((chip) => chip.group === "place");
      expect(county?.id).toBe("p");
      const messages = getMessages();
      const label = messages.filtersOmitted(name);
      expect(county?.label()).toBe(label);
      expect(county?.descriptions).toEqual([label]);
      expect(conditionChanges(result)).toContain(label);
      expect(
        noticeLabels(
          [{ kind: "category", value: "place county:10002" }],
          messages,
        ),
      ).toEqual([name]);
    }
  } finally {
    await setLocale(previous);
  }
});
