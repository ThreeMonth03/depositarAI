import { expect, test } from "@playwright/test";

import { getLocale, setLocale } from "../src/locale";
import { conditionChips, goal, stateParts } from "../src/result-conditions";
import { conditions } from "./english-fixture";

test("file chips keep each side independent across languages", async () => {
  const previous = getLocale();
  const state = {
    ...conditions,
    time: null,
    formats: {
      mode: "all" as const,
      include: ["PDF", "CSV"],
      exclude: ["ZIP"],
    },
    extensions: {
      mode: "any" as const,
      include: ["xls", "csv"],
      exclude: ["txt"],
    },
  };
  try {
    await setLocale("en");
    const chips = conditionChips(state);
    expect(chips.map(({ value }) => JSON.parse(value))).toEqual([
      ["all", "CSV", "PDF"],
      [null, "ZIP"],
      ["any", "csv", "xls"],
      [null, "txt"],
    ]);
    expect(chips.map(({ label }) => label())).toEqual([
      "PDF and CSV",
      "Excludes ZIP",
      "Extension .xls or .csv",
      "Excludes .txt",
    ]);
    expect(goal("formats", state)).toBe("Lists PDF and CSV, Excludes ZIP");
    expect(goal("extensions", state)).toBe(
      "Has extension .xls or .csv, Excludes extension .txt",
    );
    await setLocale("zh-TW");
    expect(chips.map(({ label }) => label())).toEqual([
      "PDF 且 CSV",
      "不含 ZIP",
      "副檔名 .xls 或 .csv",
      "不含 .txt",
    ]);
    expect(stateParts(state)).toEqual([
      "PDF 且 CSV · 不含 ZIP",
      "副檔名 .xls 或 .csv · 不含 .txt",
    ]);
    expect(conditionChips(state).map(({ value }) => value)).toEqual(
      chips.map(({ value }) => value),
    );
  } finally {
    await setLocale(previous);
  }
});
