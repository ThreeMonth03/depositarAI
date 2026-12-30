import { expect, test } from "@playwright/test";

import { addedFormat } from "../src/card-facts";
import { layoutNote } from "../src/csv-preview-text";
import type {
  CsvLayout,
  CsvResourceContext,
} from "../src/generated/public-types";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";

const id = "11111111-1111-4111-8111-111111111111";
const csv: CsvResourceContext = {
  name: "levels.csv",
  resource_id: id,
  url: `https://example.test/dataset/water-0/resource/${id}`,
  format: "CSV",
  columns: ["Date", "Station", "Level"],
  excerpt: "",
};
const usual: CsvLayout = {
  encoding: "utf-8",
  separator: ",",
  header_line: 1,
  column_count: 3,
  positions: [1, 2, 3],
  certain: true,
};

test("a format stands beside a name that does not end in it", () => {
  for (const [name, format, shown] of [
    ["levels.csv", "CSV", ""],
    ["LEVELS.CSV ", "csv", ""],
    ["水質資料CSV", "CSV", ""],
    ["stations", "PDF", "PDF"],
    ["a.zip", "SHP", "SHP"],
    ["levels.csv.gz", "CSV", "CSV"],
    ["methods", "ODS", "ODS"],
    ["", "CSV", "CSV"],
    ["levels.csv", "", ""],
  ])
    expect(addedFormat(name, format), name).toBe(shown);
});

test("a note names only what is unusual about a CSV", () => {
  const big5 = { encoding: "cp950" as const, certain: false };
  for (const [changes, chinese, english] of [
    [{}, "", ""],
    [{ encoding: "utf-8-sig" }, "", ""],
    [{ certain: false }, "", ""],
    [{ separator: null, certain: false }, "", ""],
    [{ header_line: 3 }, "欄名在第 3 列", "Column names on line 3"],
    [{ separator: "\t" }, "以定位字元分隔", "Separated by tabs"],
    [
      { separator: ";", header_line: 4 },
      "以分號分隔，欄名在第 4 列",
      "Separated by semicolons, column names on line 4",
    ],
    // The reader can't confirm Big5.
    [
      { ...big5, header_line: 3 },
      "Big5 編碼，欄名在第 3 列（推測）",
      "Big5 encoding, column names on line 3 (inferred)",
    ],
  ] as [Partial<CsvLayout>, string, string][]) {
    const file = { ...csv, csv_layout: { ...usual, ...changes } };
    expect(layoutNote(file, zhTW("", ""))).toBe(chinese);
    expect(layoutNote(file, en("", ""))).toBe(english);
  }
  // Older cards don't have a layout.
  expect(layoutNote(csv, en("", ""))).toBe("");
});
