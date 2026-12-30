import type { Locator } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Card } from "../src/api/endpoints";
import { addedFormat, otherYears } from "../src/card-facts";
import { layoutNote } from "../src/csv-preview-text";
import type {
  CsvLayout,
  CsvResourceContext,
} from "../src/generated/public-types";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { openDetails } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";
import { sendOverview } from "./fixture-replies";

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

test("years in file names only stand beside a period that lacks them", () => {
  const card = sampleCards(1)[0];
  const known = card.temporal_coverage;
  for (const [temporal_coverage, filename_years, shown] of [
    [known, [2020, 2025], []],
    [known, [2024, 2026], [2024, 2026]],
    [{ ...known, status: "partial", end: null }, [2023], [2023]],
    [{ ...known, status: "invalid" }, [2023], [2023]],
    [{ ...known, status: "absent", start: null, end: null }, [2023], [2023]],
    [known, undefined, []],
  ] as [Card["temporal_coverage"], number[] | undefined, number[]][])
    expect(
      otherYears({
        ...card,
        temporal_coverage,
        presentation: { filename_years },
      }),
    ).toEqual(shown);
});

test("a long excerpt shows three lines, and a cited one all of them", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const pdf = (excerpt: string) => ({
    ...csv,
    name: "report",
    format: "PDF" as const,
    columns: [],
    excerpt,
  });
  const long = "Water samples of the river. ".repeat(11);
  const excerpts = [long, "Where the stations stand.", long];
  const found = sampleCards(3).map((card, index) => ({
    ...card,
    resource_context: [pdf(excerpts[index])],
  }));
  await fixture(page, (route) =>
    reply(route, results({ cards: found, relevant_count: 3 })),
  );
  await page.route("**/api/overview", (route) =>
    sendOverview(route, {
      version: 1,
      overview: {
        status: "ok",
        sentences: [
          { text: "Samples.", sources: [3], field: "excerpt" as const },
        ],
      },
    }),
  );
  await page.goto("/?lang=en");
  await search(page);
  const cards = page.locator(".result-card");
  const text = (card: Locator) => card.locator(".resource-context > p");
  const button = (card: Locator) =>
    card.getByRole("button", { name: "Show the whole excerpt" });
  const isCut = (card: Locator) =>
    text(card).evaluate((node) => node.scrollHeight > node.clientHeight + 12);

  await openDetails(cards.nth(0));
  await expect(button(cards.nth(0))).toBeVisible();
  expect(await isCut(cards.nth(0))).toBe(true);
  // Paper has no button, so it gets the whole text.
  await page.emulateMedia({ media: "print" });
  await expect.poll(() => isCut(cards.nth(0))).toBe(false);
  await page.emulateMedia({ media: null });
  await button(cards.nth(0)).click();
  expect(await isCut(cards.nth(0))).toBe(false);

  await openDetails(cards.nth(1));
  await expect(text(cards.nth(1))).toHaveText(
    "Excerpt: Where the stations stand.",
  );
  await expect(button(cards.nth(1))).toHaveCount(0);

  await page.locator(".overview-cite").click();
  await expect(button(cards.nth(2))).toHaveAttribute("aria-expanded", "true");
  expect(await isCut(cards.nth(2))).toBe(false);

  // Who closes it keeps it closed, until the next visit of the same source.
  await button(cards.nth(2)).click();
  const toggle = cards.nth(2).locator(".card-toggle");
  for (const open of ["false", "true"]) {
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", open);
  }
  await expect(button(cards.nth(2))).toHaveAttribute("aria-expanded", "false");
  expect(await isCut(cards.nth(2))).toBe(true);
  await page.locator(".overview-cite").click();
  await expect(button(cards.nth(2))).toHaveAttribute("aria-expanded", "true");
  expect(await isCut(cards.nth(2))).toBe(false);
});
