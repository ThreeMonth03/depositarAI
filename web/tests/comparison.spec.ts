import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import {
  comparisonDescription,
  comparisonNotes,
  comparisonRows,
} from "../src/comparison-rows";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { privateAccess } from "./access-fixture";
import { fixture, reply, results, sampleCards } from "./english-fixture";

const labels = {
  en: {
    input: "Search or ask a follow-up",
    title: "Compare datasets",
    choice: "Compare 河川水質監測紀錄",
    view: "View comparison (2)",
    back: "Back to results",
    count: "2 of 3 selected",
    info: "Dataset information",
    licence: "Licence",
    unknown: "Unknown",
    publisher: "Publisher",
  },
  "zh-TW": {
    input: "搜尋或追問",
    title: "比較資料集",
    choice: "比較「河川水質監測紀錄」",
    view: "查看比較（2 筆）",
    back: "回到搜尋結果",
    count: "已選 2 筆，最多 3 筆",
    info: "資料集資訊",
    licence: "授權",
    unknown: "未知",
    publisher: "發布者",
  },
};

type Language = keyof typeof labels;

test("separators inside CSV names survive comparison and download", () => {
  for (const language of [en, zhTW]) {
    const m = language("Example", "Example");
    const join = m.listSeparator;
    const cards = sampleCards(2);
    const left = "a" + join + "b";
    const right = "b" + join + "c";
    const file = {
      resource_id: "11111111-1111-4111-8111-111111111111",
      name: "readings.csv",
      url: "https://example.org/dataset/other",
      format: "CSV" as const,
      excerpt: "" as const,
    };
    cards[0].resource_context = [{ ...file, columns: [left, "c"] }];
    cards[1].resource_context = [{ ...file, columns: ["a", right] }];
    const rows = comparisonRows(cards, m);
    const csv = rows.find(({ label }) => label === m.csvExcerpt);
    expect(csv).toMatchObject({ same: false, different: true });
    const notes = comparisonNotes(
      cards.map((card) => ({ card, weak: false })),
      rows,
      m,
      "today",
    );
    for (const name of [left, right]) {
      expect(csv?.values.join("\n")).toContain('"' + name + '"');
      expect(notes).toContain('"' + name + '"');
    }
  }
});

test("shared names use datasets, not duplicate files or preview gaps", () => {
  const cards = sampleCards(3);
  const file = {
    resource_id: "11111111-1111-4111-8111-111111111111",
    name: "readings.csv",
    url: "https://example.org/dataset/other",
    format: "CSV" as const,
    columns: ["Station", "Date", "Date"],
    excerpt: "" as const,
    one_row: "One station per day.",
  };
  cards[0].resource_context = [file, { ...file, name: "other.csv" }];
  cards[1].resource_context = [{ ...file, columns: ["date"] }];
  cards[0].presentation = { process_step: "Daily averages" };
  for (const language of [en, zhTW]) {
    const m = language("Example", "Example");
    const shared = (rows: ReturnType<typeof comparisonRows>) =>
      rows.find(({ label }) => label === m.comparison.shared);
    expect(shared(comparisonRows(cards, m))).toBeUndefined();
    cards[1].resource_context = [{ ...file, columns: ["date", "Station"] }];
    const rows = comparisonRows(cards, m);
    expect(shared(rows)?.values).toEqual([
      "readings.csv\nStation\n\nother.csv\nStation",
      "readings.csv\nStation",
      m.comparison.unknown,
    ]);
    const notes = comparisonNotes(
      cards.map((card) => ({ card, weak: false })),
      rows,
      m,
      "2026-01-01",
    );
    expect(notes).toContain("Daily averages");
    expect(notes).toContain(file.one_row);
    expect(notes).not.toContain(file.url);
    cards[1].resource_context = [{ ...file, columns: ["Date"] }];
    const repeated = comparisonRows(cards, m);
    expect(shared(repeated)?.values[0]).toContain(
      "Date" + m.listSeparator + "Date",
    );
    const preview = repeated.find(({ label }) => label === m.csvExcerpt);
    expect(preview?.values[0]).toContain(m.comparison.repeated);
    expect(preview?.values[1]).not.toContain(m.comparison.repeated);
    cards[1].resource_context = [{ ...file, columns: ["ＰＨ", "ph"] }];
    const widths = comparisonRows(cards, m);
    const csv = widths.find(({ label }) => label === m.csvExcerpt);
    expect(csv?.values[1]).toContain(
      language === en
        ? "Some columns in this file have the same name, or differ only in upper and lower case."
        : "這個檔案有欄位名稱相同，或只差在大小寫。",
    );
    cards[1].resource_context = [{ ...file, columns: ["date"] }];
  }
});

test("a field can differ between two cards and be missing on a third", () => {
  const cards = sampleCards(3);
  delete cards[2].file_count;
  for (const catalog of [en, zhTW]) {
    const m = catalog("Example", "Example");
    const rows = comparisonRows(cards, m);
    const files = rows.find(({ label }) => label === m.resultFiles);
    expect(files).toMatchObject({ incomplete: true, different: true });
    const description = comparisonDescription(rows, m);
    expect(description.split(m.resultFiles)).toHaveLength(3);
    expect(
      comparisonDescription(comparisonRows([cards[0], cards[0]], m), m),
    ).toContain(m.comparison.incomplete(m.areaFilter).split(m.areaFilter)[0]);
  }
});

for (const [language, description] of [
  [
    "en",
    "Different: Dataset files, Language. Missing information: Licence, Area, Record updated.",
  ],
  ["zh-TW", "不同：資料檔案、語言。資料不全：授權、地區、目錄中的更新日期。"],
] as const) {
  test(`distinguishes differences from missing facts (${language})`, async ({
    page,
  }) => {
    await fixture(page, (route) => reply(route, results()));
    await page.goto(`/?lang=${language}`);
    const input = page.getByRole("textbox", { name: labels[language].input });
    await input.fill("River water quality");
    await input.press("Enter");
    const choices = page.locator(".compare-choice input");
    await choices.first().press("Space");
    await choices.nth(1).press("Space");
    await page
      .getByRole("button", { name: labels[language].view })
      .last()
      .press("Enter");
    await expect(page.getByRole("dialog")).toHaveAccessibleDescription(
      description,
    );
  });
}

async function showCards(page: Page, language: Language) {
  const cards = sampleCards(5);
  for (const card of cards.slice(0, 2)) {
    card.temporal_coverage = {
      start: "2019",
      end: "2025",
      status: "complete",
    };
  }
  cards[0].presentation = { filename_years: [2026] };
  cards[1].resource_formats.reverse();
  cards[0].metadata_modified = "2024-05-06T00:00:00";
  cards[1].metadata_modified = "2024-02-30";
  cards[3].url = "https://example.org/dataset/other";
  cards[2] = {
    ...cards[2],
    title: "Water".repeat(20),
    coverage_counties: ["64000"],
    licence: undefined,
    notes: [{ condition: "file_access", value: "on_request" }],
    presentation: { missing_links: ["A", "B", "C"] },
    resource_formats: [],
    condition_status: "unknown",
    condition_parts: { time: "unknown", formats: "unknown" },
    temporal_coverage: { start: null, end: null, status: "absent" },
  };
  cards[0].resource_context = [
    {
      resource_id: "11111111-1111-4111-8111-111111111111",
      name: "water.csv",
      url: cards[0].url,
      format: "CSV",
      columns: ["Station", "Date"],
      excerpt: "",
    },
  ];
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: 2 })),
  );
  const site = {
    address: "https://example.test",
    name: { zh: "開放資料", en: "Open Data" },
  };
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: { ...privateAccess, site } }),
  );
  await page.goto(`/?lang=${language}`);
  const input = page.getByRole("textbox", { name: labels[language].input });
  await input.fill("River water quality");
  await input.press("Enter");
  const panel = page.locator(".results").last();
  await expect(panel.locator(".overview-text")).toBeVisible();
  return panel;
}

for (const width of [360, 768, 1280]) {
  for (const language of ["en", "zh-TW"] as const) {
    for (const colorScheme of ["light", "dark"] as const) {
      test.describe(`${width} ${language} ${colorScheme}`, () => {
        test.use({ viewport: { width, height: 800 }, colorScheme });

        test("compare with the keyboard and return to the same card", async ({
          page,
        }) => {
          const text = labels[language];
          const list = await showCards(page, language);
          const first = list.getByRole("checkbox", { name: text.choice });
          const second = list.locator(".compare-choice input").nth(1);
          const positions = () =>
            // A card that is still folded away has no position.
            list.locator(".result-card:visible").evaluateAll((cards) =>
              cards.map((card) => {
                const rect = card.getBoundingClientRect();
                return [rect.top + scrollY, rect.height];
              }),
            );
          const before = await positions();
          expect(before).toHaveLength(2);
          await first.press("Space");
          await expect(first).toBeChecked();
          await expect(list.locator(".comparison")).toHaveCount(0);
          await second.press("Space");
          await expect(list.locator(".comparison-status")).toHaveText(
            text.count,
          );
          expect(await positions()).toEqual(before);
          await page.keyboard.press("Tab");
          const view = list.getByRole("button", { name: text.view }).last();
          await expect(view).toBeFocused();
          const scroll = await page.evaluate(() => scrollY);
          await page.keyboard.press("Enter");
          const dialog = page.getByRole("dialog", { name: text.title });
          const back = dialog.getByRole("button", { name: text.back });
          await expect(back).toBeFocused();
          const table = dialog.getByRole("table", { name: text.title });
          await expect(table.getByRole("columnheader")).toHaveCount(3);
          const links = table.getByRole("link");
          await expect(links.first()).toHaveAttribute(
            "href",
            "https://example.test/dataset/water-0",
          );
          await expect(links.first()).toHaveAttribute("target", "_blank");
          await expect(links.first().locator("span[lang]")).toHaveAttribute(
            "lang",
            "zh-Hant-TW",
          );
          const row = table.getByRole("row").filter({ hasText: text.licence });
          const period = table.getByRole("row").filter({
            hasText: language === "en" ? "Time coverage" : "涵蓋期間",
          });
          await expect(period.getByRole("cell")).toHaveText(
            language === "en"
              ? [
                  "2019–2025 · File name mentions 2026 (unconfirmed)",
                  "2019–2025",
                ]
              : ["2019～2025 年 · 檔名提到 2026 年（待確認）", "2019～2025 年"],
          );
          await expect(row.getByRole("cell")).toHaveText([
            "CC BY",
            text.unknown,
          ]);
          await expect(
            table.locator("tr.same th").getByText(text.publisher),
          ).toBeVisible();
          const format = language === "en" ? "Format" : "格式";
          await expect(
            table.locator("tr.same th").getByText(format),
          ).toBeVisible();
          const updated =
            language === "en" ? "Record updated" : "目錄中的更新日期";
          const dates = table.getByRole("row").filter({ hasText: updated });
          const missing = dates.getByRole("cell").last();
          await expect(missing).toHaveText(text.unknown);
          const headers = await table.getByRole("rowheader").allTextContents();
          expect(headers.indexOf(text.licence)).toBeLessThan(
            headers.indexOf(text.publisher),
          );
          expect(await table.ariaSnapshot()).toContain(
            `rowheader "${text.licence}"`,
          );
          await page.keyboard.press("Tab");
          const region = dialog.getByRole("region", { name: text.info });
          await expect(region).toBeFocused();
          await page.keyboard.press("Tab");
          await expect(links.first()).toBeFocused();
          await page.keyboard.press("Escape");
          await expect(dialog).toBeHidden();
          await expect(view).toBeFocused();
          expect(await page.evaluate(() => scrollY)).toBe(scroll);
          await page.keyboard.press("Enter");
          await back.press("Enter");
          await expect(view).toBeFocused();
          await expect(second).toBeChecked();
          await page.keyboard.press("Shift+Tab");
          await expect(second).toBeFocused();
          await page.keyboard.press("Space");
          await expect(view).toHaveCount(0);
          await expect(dialog).toHaveCount(0);
          await expect(second).toBeFocused();
        });
      });
    }
  }
}

test("different reasons for blank cells are visible by keyboard", async ({
  page,
}) => {
  const cards = sampleCards(3);
  for (const card of cards) {
    card.temporal_coverage = { start: null, end: null, status: "absent" };
    card.presentation = undefined;
    card.resource_formats = ["CSV"];
    card.licence = null;
  }
  cards[0].file_count = 0;
  cards[0].resource_formats = [];
  cards[1].resource_formats = ["PDF"];
  cards[1].temporal_coverage = {
    start: "2025",
    end: "2019",
    status: "invalid",
  };
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: 3 })),
  );
  await page.goto("/?lang=en");
  const input = page.getByRole("textbox", { name: labels.en.input });
  await input.fill("River water quality");
  await input.press("Enter");
  const choices = page.locator(".compare-choice input");
  for (const index of [0, 1, 2]) await choices.nth(index).press("Space");
  await page
    .getByRole("button", { name: "View comparison (3)" })
    .last()
    .press("Enter");
  const table = page.getByRole("table");
  const cells = (label: string) =>
    table.getByRole("row").filter({ hasText: label }).getByRole("cell");
  await expect(cells("Time coverage")).toHaveText([
    "Coverage dates are missing",
    "Coverage dates couldn’t be read",
    "Coverage dates are missing",
  ]);
  await expect(cells("CSV field preview")).toHaveText([
    "No files provided.",
    "No CSV listed",
    "No column preview",
  ]);
  await expect(cells("Licence")).toHaveText(["Unknown", "Unknown", "Unknown"]);
});

test("three columns scroll on a phone and a fourth choice is blocked", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const panel = await showCards(page, "en");
  await panel.locator(".more-results-toggle").press("Enter");
  const choices = panel.locator(".compare-choice input");
  await choices.nth(2).press("Space");
  await choices.nth(0).press("Space");
  await choices.nth(1).press("Space");
  await expect(choices.nth(3)).toBeDisabled();
  const status = panel.getByRole("status").filter({ hasText: "3 of 3" });
  await expect(status).toBeVisible();
  const view = panel.getByRole("button", { name: "View comparison (3)" });
  await view.last().press("Enter");
  const table = page.getByRole("table", { name: "Compare datasets" });
  await expect(table.getByRole("columnheader")).toHaveCount(4);
  await page.evaluate(() => document.fonts.ready);
  const heading = table.getByRole("columnheader", {
    name: "Dataset information",
  });
  expect(
    await heading.evaluate((cell) => {
      const text = document.createRange();
      text.setStart(cell.firstChild!, "Dataset ".length);
      text.setEndAfter(cell.firstChild!);
      return text.getClientRects().length;
    }),
  ).toBe(1);
  for (const field of ["Language", "Publisher"]) {
    const label = table.getByRole("rowheader", { name: field });
    await expect(label).toBeVisible();
    expect(
      await label.evaluate((cell) => {
        const text = document.createRange();
        text.selectNodeContents(cell);
        return text.getClientRects().length;
      }),
    ).toBe(1);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    360,
  );
  const links = table.getByRole("link");
  await expect(links).toHaveText([
    "Water".repeat(20) + "↗",
    "河川水質監測紀錄↗",
    "Water quality station 2↗",
  ]);
  const gap = (link: Locator) =>
    link.evaluate((element) => {
      const [title, arrow] = [...element.children].map((part) =>
        [...part.getClientRects()].at(-1)!,
      );
      return Math.round(arrow.left - title.right);
    });
  const cardLink = panel.locator(".card-title a").first();
  expect(await gap(links.nth(1))).toBe(8);
  expect(await gap(cardLink)).toBe(8);
  await expect(table.getByRole("columnheader").nth(1)).toContainText(
    "Unconfirmed: time, format",
  );
  const files = table.getByRole("row").filter({ hasText: "Dataset files" });
  await expect(files.getByRole("cell").first()).toHaveText(
    "Files not public. Ask the publisher.",
  );
  const csv = table.getByRole("row").filter({ hasText: "CSV field preview" });
  await expect(csv.getByRole("cell").first()).toHaveText(
    "Files not public. Ask the publisher.",
  );
  await expect(csv.getByRole("cell").last()).toHaveText("No column preview");
  await expect(csv.getByRole("cell").nth(1)).toContainText("Station");
  const region = page.getByRole("region", { name: "Dataset information" });
  await expect(region).toBeVisible();
  const overflow = await region.evaluate(
    (el) => el.scrollWidth > el.clientWidth,
  );
  expect(overflow).toBe(true);
  await region.press("End");
  await links.last().focus();
  await expect(links.last()).toBeInViewport();
  await expect(table.getByRole("rowheader").first()).toBeInViewport();
  await page.keyboard.press("Escape");
  await choices.nth(0).press("Space");
  await expect(choices.nth(3)).toBeEnabled();
  await choices.nth(3).press("Space");
  await expect(choices.nth(0)).toBeDisabled();
  await view.last().press("Enter");
  await expect(table.getByRole("columnheader").last()).toContainText(
    "Water quality station 4",
  );
  await expect(links).toHaveCount(2);
});

test("save just the chosen datasets and their shared CSV fields", async ({
  page,
}) => {
  const cards = sampleCards(3);
  for (const [index, card] of cards.entries()) {
    const id = `11111111-1111-4111-8111-11111111111${String(index)}`;
    card.resource_context = [
      {
        resource_id: id,
        name: `water-${String(index)}.csv`,
        url: `${card.url}/resource/${id}`,
        format: "CSV",
        columns: index === 0 ? ["站號", "Date", "Date"] : ["站號", "date"],
        excerpt: "",
      },
    ];
  }
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: 3 })),
  );
  await page.route("**/api/access", (route) =>
    route.fulfill({
      json: {
        ...privateAccess,
        site: {
          address: "https://example.test",
          name: { zh: "開放資料", en: "Open Data" },
        },
      },
    }),
  );
  await page.goto("/?lang=en");
  const input = page.getByRole("textbox");
  await input.fill("River water quality");
  await input.press("Enter");
  const choices = page.locator(".compare-choice input");
  await choices.nth(1).check();
  await choices.first().check();
  await page.getByRole("button", { name: labels.en.view }).first().click();
  const dialog = page.getByRole("dialog");
  const shared = dialog.getByRole("row").filter({
    hasText: "Column names shared with other datasets",
  });
  await expect(shared.getByRole("cell")).toHaveText([
    "water-1.csv 站號",
    "water-0.csv 站號",
  ]);
  const pending = page.waitForEvent("download");
  await dialog
    .getByRole("button", { name: "Download comparison (.txt)" })
    .click();
  const file = await pending;
  await expect(
    dialog.getByRole("button", {
      name: "Download comparison (.txt)",
    }),
  ).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(
    page.getByRole("button", { name: labels.en.view }).first(),
  ).toBeFocused();
  const stream = await file.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream) chunks.push(chunk as Buffer);
  const saved = Buffer.concat(chunks).toString();
  const second = saved.indexOf(cards[1].url);
  expect(second).toBeGreaterThanOrEqual(0);
  expect(second).toBeLessThan(saved.indexOf(cards[0].url));
  expect(saved).toContain(cards[0].resource_context[0].url);
  expect(saved).not.toContain(cards[2].url);
  expect(saved).not.toContain("River water quality");
  expect(saved.match(/My notes/g)).toHaveLength(2);
});

test("a new search clears even selections of the same datasets", async ({
  page,
}) => {
  const panel = await showCards(page, "en");
  const choices = panel.locator(".compare-choice input");
  await choices.first().check();
  await choices.nth(1).check();
  const input = page.getByRole("textbox", { name: labels.en.input });
  await input.fill("River stations");
  await input.press("Enter");
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  await expect(choices).toHaveCount(5);
  await expect(page.locator(".compare-choice input:checked")).toHaveCount(0);
  await expect(page.locator(".comparison")).toHaveCount(0);
  const earlier = page.locator(".previous-list .compare-choice");
  await expect(earlier).toHaveCount(0);
});
