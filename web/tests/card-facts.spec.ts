import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Card } from "../src/api/endpoints";
import {
  cardArea,
  cardFiles,
  cardPeriod,
  datasetLanguage,
  fileTitle,
  formatMatch,
} from "../src/card-facts";
import {
  columnPreview,
  firstNames,
  importGuide,
} from "../src/csv-preview-text";
import type { CsvResourceContext } from "../src/generated/public-types";
import site from "../src/generated/site";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { newSearch, submitWithEnter } from "./ask";
import {
  conditions,
  fixture,
  reply,
  results,
  sampleCards,
  turnBody,
} from "./english-fixture";
import { sendFutureNote } from "./fixture-replies";

test("missing names and inferred facts cannot replace known ones", () => {
  const card = sampleCards(1)[0];
  const m = zhTW("", "");
  expect(
    cardArea({ ...card, coverage_counties: ["99999"] }, m),
  ).toBeUndefined();
  const area = cardArea({ ...card, coverage_counties: ["63000", "65000"] }, m);
  expect(area?.short).toBe(area?.full);
  expect(datasetLanguage({ ...card, language: ["eng"] }, m)).toBe(
    datasetLanguage(
      { ...card, language: ["eng"], inferred_language: undefined },
      m,
    ),
  );
  const period = cardPeriod(
    { ...card, presentation: { filename_years: [2026] } },
    m,
  );
  expect(period.coverage).toContain(m.unconfirmedFileYears("2026"));
});

const csv: CsvResourceContext = {
  name: "readings.csv",
  resource_id: "11111111-1111-4111-8111-111111111111",
  url: "https://example.test/dataset/water-0/resource/11111111-1111-4111-8111-111111111111",
  format: "CSV",
  columns: [],
  excerpt: "",
};
test("the card names the file and translates only the server's reason", () => {
  const card = sampleCards(1)[0];
  const english = en("", "");
  const chinese = zhTW("", "");
  expect(formatMatch(card, english)).toBeUndefined();
  const file = { name: "boundaries", format: "ZIP", declared: "SHP" };
  card.format_match = { ...file, reason: "archive" };
  expect(formatMatch(card, english)).toEqual({
    name: file.name,
    text: "ZIP · the catalog says SHP",
  });
  expect(formatMatch(card, chinese)?.text).toBe("ZIP 壓縮檔，目錄標示 SHP");
  card.format_match = {
    name: "data.csv",
    reason: "conflict",
    format: "XLSX",
    declared: "CSV",
  };
  expect(formatMatch(card, english)?.text).toBe(
    "The catalog says CSV, the link suggests XLSX",
  );
  expect(formatMatch(card, chinese)?.text).toBe(
    "資料集目錄標示 CSV，從連結的副檔名看來是 XLSX",
  );
  card.format_match = { name: "", reason: "read", format: "CSV" };
  expect(formatMatch(card, english)).toEqual({
    name: "Unnamed file",
    text: "Read as CSV",
  });
  expect(formatMatch(card, chinese)).toEqual({
    name: "未命名檔案",
    text: "已讀出 CSV 內容",
  });
});

test("only the matching card explains the conflict until reset", async ({
  page,
}) => {
  await fixture(page, (route) => {
    const cards = sampleCards(2);
    for (const card of cards) card.resource_formats = ["XLSX"];
    const filtered = route.request().postDataJSON().query.includes("XLSX");
    if (filtered) {
      cards[1].format_match = {
        name: "stations.xlsx",
        reason: "conflict",
        format: "XLSX",
        declared: "CSV",
      };
      const applied_conditions = {
        ...conditions,
        formats: { mode: "any" as const, include: ["XLSX"], exclude: [] },
      };
      return reply(route, results({ cards, applied_conditions }));
    }
    for (const card of cards) card.condition_parts = {};
    return reply(route, results({ cards, applied_conditions: null }));
  });
  await page.goto("/?lang=en");
  await submitWithEnter(page, "River stations in XLSX");
  const cards = page.locator(".result-card");
  await expect(cards).toHaveCount(2);
  const match = cards.nth(1).locator(".format-match");
  const line = "stations.xlsx · The catalog says CSV, the link suggests XLSX";
  await expect(match).toBeVisible();
  await expect(match).toHaveText(line);
  await expect(match).toHaveAttribute("title", line);
  await expect(cards.first().locator(".format-match")).toHaveCount(0);

  await newSearch(page, "en").click();
  await expect(cards).toHaveCount(0);
  await submitWithEnter(page, "River stations");
  await expect(cards).toHaveCount(2);
  await expect(cards.locator(".format-match")).toHaveCount(0);
});

test("a format match keeps an unnamed preview in English", () => {
  const name = "目錄未標示名稱";
  const card = {
    ...sampleCards(1)[0],
    matched_resources: [{ name, url: csv.url, format: csv.format }],
    resource_context: [{ ...csv, name: "" }],
  };
  const [file] = cardFiles(card);
  expect(file.name).toBe("");
  for (const label of [file.name, name]) {
    expect(fileTitle(label, file.url, en("", ""))).toBe("View source file");
  }
});

test("a preview keeps the place of its matched link", () => {
  const second = {
    ...csv,
    name: "second.csv",
    resource_id: csv.resource_id.slice(0, -1) + "2",
    url: csv.url.slice(0, -1) + "2",
    columns: ["depth"],
    matching_columns: [0],
  };
  const link = {
    name: "third.csv",
    url: csv.url.slice(0, -1) + "3",
    format: "CSV",
  };
  const card = {
    ...sampleCards(1)[0],
    matched_resources: [
      { name: second.name, url: second.url, format: second.format },
      link,
    ],
    resource_context: [{ ...csv, columns: ["date"] }, second],
  };
  expect(cardFiles(card)).toEqual([second, link, card.resource_context[0]]);
});

const checked = {
  encoding: "utf-8" as const,
  separator: "," as const,
  header_line: 1,
  certain: true,
};

const texts = {
  "zh-TW": {
    input: "搜尋或追問",
    facts: [
      "CC BY · 3 個檔案",
      "沒有標示授權 · 1 個檔案",
      "政府資料開放授權條款 · 0 個檔案",
      "其他授權 · 2 個檔案",
      "授權：<b>Terms</b> of the station · 2 個檔案",
    ],
  },
  en: {
    input: "Search or ask a follow-up",
    facts: [
      "CC BY · 3 files",
      "No licence listed · 1 file",
      "Taiwan OGDL · 0 files",
      "Another licence · 2 files",
      "Licence: <b>Terms</b> of the station · 2 files",
    ],
  },
};
type Language = keyof typeof texts;

const given: Partial<Card>[] = [
  { licence: { id: "cc-by" }, file_count: 3 },
  { licence: null, file_count: 1 },
  { licence: { id: "twogd" }, file_count: 0 },
  { licence: { id: "other" }, file_count: 2 },
  { licence: { text: "<b>Terms</b> of the station" }, file_count: 2 },
];

const bylines = (page: Page) => page.locator(".results .card-source");
// The last part of each line leads to the page of the dataset.
const pageLink = { "zh-TW": " · 完整度說明", en: " · Description check" };

async function show(
  page: Page,
  language: Language,
  changes: Partial<Card>[],
  futureNoteCard?: number,
) {
  const cards = sampleCards(changes.length).map((card, index) => ({
    ...card,
    ...changes[index],
  }));
  await fixture(page, (route) => {
    const result = results({ cards, relevant_count: cards.length - 1 });
    if (futureNoteCard === undefined) return reply(route, result);
    const { version } = route.request().postDataJSON();
    return sendFutureNote(route, turnBody(version, result), futureNoteCard);
  });
  await page.goto(`/?lang=${language}`);
  await submitWithEnter(page, "River water quality");
  await page.locator(".more-results > button").click();
  await expect(bylines(page)).toHaveCount(cards.length);
}

for (const language of ["zh-TW", "en"] as const)
  test(`each card names the licence and the number of files in ${language}`, async ({
    page,
  }) => {
    await show(page, language, given);
    await expect(bylines(page)).toHaveText(
      texts[language].facts.map(
        (facts) => `River Monitoring Center · ${facts}${pageLink[language]}`,
      ),
    );
    await expect(bylines(page).locator("b")).toHaveCount(0);
  });

for (const language of ["zh-TW", "en"] as const)
  test(`the card shows the last clause of a long licence in ${language}`, async ({
    page,
  }) => {
    const text =
      "These measurements from the river monitoring station may be used, " +
      "but not for commercial purposes.";
    const terms = [text, "水".repeat(512)];
    await show(
      page,
      language,
      terms.map((value) => ({ licence: { text: value }, file_count: 1 })),
    );
    await expect(bylines(page)).toContainText(terms);
  });

for (const [language, archive, conflict] of [
  [
    "en",
    "ZIP · the catalog says SHP",
    "The catalog says GEOTIFF, the link suggests GEOJSON",
  ],
  [
    "zh-TW",
    "ZIP 壓縮檔，目錄標示 SHP",
    "資料集目錄標示 GEOTIFF，從連結的副檔名看來是 GEOJSON",
  ],
] as const) {
  test(`only the file name is clipped at 320px in ${language}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 800 });
    const name = "station-".repeat(20);
    const cards = sampleCards(2);
    cards[0].resource_formats = ["ZIP"];
    cards[0].format_match = {
      name,
      reason: "archive",
      format: "ZIP",
      declared: "SHP",
    };
    cards[1].resource_formats = ["GEOJSON"];
    cards[1].format_match = {
      name,
      reason: "conflict",
      format: "GEOJSON",
      declared: "GEOTIFF",
    };
    const applied_conditions = {
      ...conditions,
      formats: {
        mode: "any" as const,
        include: ["ZIP", "GEOJSON"],
        exclude: [],
      },
    };
    await fixture(page, (route) =>
      reply(route, results({ cards, applied_conditions })),
    );
    await page.goto(`/?lang=${language}`);
    await submitWithEnter(page, "ZIP or GEOJSON");
    const shown = page.locator(".result-card");
    await expect(shown).toHaveCount(2);
    await page.evaluate(() => document.fonts.ready);
    for (const [index, reason] of [archive, conflict].entries()) {
      const card = shown.nth(index);
      const line = card.locator(".format-match");
      const text = `${name} · ${reason}`;
      await expect(line).toBeVisible();
      await expect(line).toHaveText(text);
      await expect(line).toHaveAttribute("title", text);
      const file = line.locator("span");
      await expect(file).toHaveCSS("text-overflow", "ellipsis");
      expect(
        await file.evaluate((node) => node.scrollWidth > node.clientWidth),
      ).toBe(true);
      const layout = await card.evaluate((node) => {
        const bounds = node.getBoundingClientRect();
        const row = node.querySelector(".format-match")!;
        return {
          fits: bounds.left >= 0 && bounds.right <= window.innerWidth,
          cardOverflow: node.scrollWidth - node.clientWidth,
          reasonOverflow: row.scrollWidth - row.clientWidth,
        };
      });
      expect.soft(layout, reason).toEqual({
        fits: true,
        cardOverflow: 0,
        reasonOverflow: 0,
      });
    }
  });
}

test("long titles, publishers and file names fit at 320px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 256 });
  const word = "Hydrometeorological".repeat(5);
  const title = "河川 " + word + " 2024";
  const publisher = "https://example.test/" + word;
  const url = site.address + "/dataset/water-0";
  const name = word + ".csv";
  await show(page, "en", [
    {
      title,
      organization_title: publisher,
      url,
      matched_resources: [
        { name, format: "CSV", url: url + "/resource/observations" },
        { name, format: "CSV", url: publisher },
      ],
    },
    {},
  ]);
  const card = page.locator(".result-card").first();
  const link = card.getByRole("link", { name: title, exact: true });
  await expect(link).toBeVisible();
  await expect(card.locator(".card-source")).toContainText(publisher);
  const files = card.locator(".resource-name");
  await expect(files).toHaveCount(2);
  await expect(files.first().getByRole("link")).toContainText(name);
  await expect(files.last().getByRole("link")).toHaveCount(0);
  await expect(files.last()).toContainText(name);

  const fields = [link, bylines(page).first(), ...(await files.all())];
  for (const size of ["100%", "200%"]) {
    await page.addStyleTag({ content: `:root { font-size: ${size} }` });
    await page.evaluate(() => document.fonts.ready);
    for (const field of fields) {
      const layout = await field.evaluate((node) => {
        const bounds = node.closest(".result-card")!.getBoundingClientRect();
        const range = document.createRange();
        range.selectNodeContents(node);
        const pieces = [...range.getClientRects()].filter((r) => r.width);
        return {
          lines: new Set(pieces.map((r) => r.top)).size,
          outside: pieces.filter(
            (r) => r.left < bounds.left - 1 || r.right > bounds.right + 1,
          ).length,
        };
      });
      expect.soft(layout.lines, size).toBeGreaterThan(1);
      expect.soft(layout.outside, size).toBe(0);
    }
    const spare = await card.evaluate(
      (node) => node.clientWidth - node.scrollWidth,
    );
    expect.soft(spare, size).toBe(0);
  }
});

test("a long publisher wraps but its file count stays together", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const publisher = "臺灣水資源觀測研究中心".repeat(5);
  await show(page, "zh-TW", [
    { organization_title: publisher, file_count: 3, licence: undefined },
    {},
  ]);
  const source = bylines(page).first();
  await expect(source).toHaveText(
    `${publisher} · 3 個檔案${pageLink["zh-TW"]}`,
  );
  await expect(source).toHaveCSS("word-break", "normal");
  const count = source.locator(".card-file-count");
  await expect(count).toHaveCSS("white-space", "nowrap");
  const lines = await source.evaluate(async (element) => {
    await document.fonts.ready;
    const name = document.createRange();
    name.selectNodeContents(element.firstChild!);
    const files = element.querySelector(".card-file-count")!;
    return {
      publisher: name.getClientRects().length,
      count: files.getClientRects().length,
      overflow: element.scrollWidth > element.clientWidth,
    };
  });
  expect(lines.publisher).toBeGreaterThan(1);
  expect(lines.count).toBe(1);
  expect(lines.overflow).toBe(false);
});

test("words of a publisher never pass as a licence that the site knows", async ({
  page,
}) => {
  await show(page, "en", [
    { licence: { text: "cc-by" }, file_count: 1 },
    { licence: { text: "open" }, file_count: 1 },
    { licence: { text: "cc-zero" }, file_count: 1 },
    // An open page can be older than the name of a licence.
    { licence: { id: "newer-licence" }, file_count: 1 },
  ]);
  await expect(bylines(page)).toHaveText(
    ["cc-by", "open", "cc-zero", "newer-licence"].map(
      (text) =>
        `River Monitoring Center · Licence: ${text} · 1 file${pageLink.en}`,
    ),
  );
});

test("a missing fact is left out, and only null means no licence", async ({
  page,
}) => {
  await show(page, "en", [
    { licence: undefined, file_count: undefined },
    { licence: undefined, file_count: 2 },
    { licence: null, file_count: undefined },
  ]);
  await expect(bylines(page)).toHaveText([
    `River Monitoring Center${pageLink.en}`,
    `River Monitoring Center · 2 files${pageLink.en}`,
    `River Monitoring Center · No licence listed${pageLink.en}`,
  ]);
});

test("the site sends both facts with a search", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  await submitWithEnter(page, "樣本觀測");
  await expect(bylines(page)).toContainText([
    " · CC BY · 1 個檔案",
    " · CC BY-NC-SA · 2 個檔案",
    " · 沒有標示授權 · 3 個檔案",
  ]);
});

const closed = {
  "zh-TW": {
    notes: ["檔案未公開，請洽發布者。 發布者的頁面 ↗", "沒有提供檔案。"],
    asked: "檔案未公開，請洽發布者。",
    names: "資料集列出的檔案",
    link: "發布者的頁面：River Monitoring Center",
    files: "1 個檔案",
  },
  en: {
    notes: [
      "Files not public. Ask the publisher. Publisher’s page ↗",
      "No files provided.",
    ],
    asked: "Files not public. Ask the publisher.",
    names: "Files that the dataset names",
    link: "Publisher’s page: River Monitoring Center",
    files: "1 file",
  },
};
const siteAddress = "https://data.depositar.io";
const publisher = `${siteAddress}/organization/river-center`;
const onRequest = { condition: "file_access", value: "on_request" } as const;

for (const language of ["zh-TW", "en"] as const)
  test(`a card without a file says so in ${language}`, async ({ page }) => {
    const text = closed[language];
    await show(
      page,
      language,
      [
        {
          file_count: 2,
          presentation: { missing_links: ["A", "B"] },
          notes: [{ ...onRequest, url: publisher }],
        },
        {
          file_count: 0,
          presentation: undefined,
          notes: [{ condition: "file_access", value: "none" }],
        },
        // One file of three has no link, so the others can be downloaded.
        { file_count: 3, presentation: { missing_links: ["A"] } },
        // An open page can be older than a condition.
        {
          file_count: 1,
          notes: [{ condition: "newer" as "file_access", value: "note" }],
        },
      ],
      3,
    );
    await expect(page.locator(".card-note")).toHaveText(text.notes);
    const cards = page.locator(".result-card");
    const link = cards.nth(0).getByRole("link", { name: text.link });
    await expect(link).toHaveAttribute("href", publisher);
    await expect(link).toHaveAttribute("rel", "noopener noreferrer");
    await expect(cards.nth(1).locator(".card-note a")).toHaveCount(0);
    // The names of the files still say what the dataset is made of.
    await cards.nth(0).getByText(text.names).click();
    await expect(cards.nth(0).getByRole("listitem")).toHaveText(["A", "B"]);
    // A number of files would say that there is something to download.
    await expect(bylines(page).nth(0)).not.toContainText("2");
    await expect(bylines(page).nth(1)).not.toContainText("0");
    await expect(bylines(page).nth(2)).toContainText("3");
    await expect(bylines(page).nth(3)).toContainText(text.files);
  });

test("a note links to a publisher of this site only", async ({ page }) => {
  await show(
    page,
    "en",
    [
      "https://example.org/organization/river-center",
      `${siteAddress}/dataset/river-center`,
      `${siteAddress}/organization/lab%2Fother`,
      `${siteAddress}/organization/lab/other`,
      undefined,
    ].map((url) => ({ notes: [{ ...onRequest, url }] })),
  );
  await expect(page.locator(".card-note")).toHaveText(
    Array(5).fill(closed.en.asked),
  );
  await expect(page.locator(".card-note a")).toHaveCount(0);
});

const sources = {
  "zh-TW": {
    city: "高雄市",
    files: "地區取自檔案中的座標。",
    text: "地區取自標題、說明或標籤。",
  },
  en: {
    city: "Kaohsiung City",
    files: "The area comes from coordinates in the files.",
    text: "The area comes from the title, the description or the tags.",
  },
};

for (const language of ["zh-TW", "en"] as const)
  for (const width of [390, 1280])
    test(`a card says where we read its location: ${language} ${width}`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 900 });
      const coverage_counties = ["64000"];
      await show(page, language, [
        { coverage_counties, coverage_source: "files" },
        { coverage_counties, coverage_source: "text" },
        { coverage_counties },
      ]);
      const { city, files, text } = sources[language];
      const cards = page.locator(".result-card");
      const places = cards.locator(".chip-details");
      await expect(places).toHaveCount(2);
      await expect(places.locator("summary")).toHaveText([city, city]);
      for (const [index, explanation] of [files, text].entries()) {
        const place = places.nth(index);
        await expect(place.getByText(explanation)).toBeHidden();
        await place.locator("summary").press("Enter");
        await expect(place.getByText(explanation)).toBeVisible();
      }
      // The publisher gave the third one.
      await expect(cards.nth(2).getByText(city, { exact: true })).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(width);
      await page.locator(".results").screenshot({
        path: `test-results/ui-preview/area-source-${language}-${width}.png`,
        animations: "disabled",
        style: ".composer { visibility: hidden }",
      });
    });

for (const language of ["zh-TW", "en"] as const)
  for (const width of [390, 1280])
    for (const colorScheme of ["light", "dark"] as const)
      test(`facts beside many chips: ${language} ${width} ${colorScheme}`, async ({
        page,
      }) => {
        await page.setViewportSize({ width, height: 900 });
        await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
        const full: Partial<Card> = {
          organization_title:
            language === "en"
              ? "Center for Geographic Information Science, Research Center for Humanities"
              : "中央研究院人文社會科學研究中心地理資訊科學研究專題中心",
          resource_formats: ["CSV", "GEOJSON", "KML", "PDF", "SHP", "XLSX"],
          coverage_counties: ["63000", "65000", "10002"],
          language: ["zho", "eng"],
        };
        await show(page, language, [
          { ...given[0], ...full },
          given[1],
          { ...given[2], organization_title: "" },
          { ...given[4], ...full },
        ]);
        const wide = await page.evaluate(
          () => document.documentElement.scrollWidth,
        );
        expect(wide).toBeLessThanOrEqual(width);
        await page.evaluate(() => document.fonts.ready.then(() => undefined));
        await page.locator(".results").screenshot({
          path: `test-results/ui-preview/card-facts-${language}-${width}-${colorScheme}.png`,
          animations: "disabled",
          style: ".composer { visibility: hidden }",
        });
      });

for (const language of ["zh-TW", "en"] as const)
  test(`period verdicts on a phone in ${language}`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    const periods = [
      ["covers", "1990", "2026"],
      ["inside", "2021", "2022"],
      ["partial", "2018", "2021"],
    ] as const;
    const cards = periods.map(([time_relation, start, end]) => ({
      time_relation,
      temporal_coverage: { start, end, status: "complete" as const },
    }));
    await show(page, language, [...cards, {}]);
    const verdicts = page.locator(".time-relation");
    await expect(verdicts).toHaveText(
      language === "en"
        ? ["Covers your period", "Within your period", "Partial overlap"]
        : ["涵蓋你選的期間", "在你選的期間內", "部分重疊"],
    );
  });

test("only a server cut changes the description action", async ({ page }) => {
  const snippet = "Water ".repeat(40) + "…";
  await show(page, "en", [{ snippet, snippet_truncated: true }, { snippet }]);
  const toggles = page.locator(".description-toggle");
  await expect(toggles).toHaveText([
    "Show full excerpt",
    "Show full description",
  ]);
  await expect(toggles.first()).toHaveAccessibleName(/^Show full excerpt:/);
  await toggles.first().press("Enter");
  await expect(toggles.first()).toHaveText("Show less");
});

test("a 33-column preview warns that a name is missing", () => {
  const positions = Array.from({ length: 33 }, (_, i) => i + 1).filter(
    (n) => n !== 30,
  );
  const file = {
    ...csv,
    columns: positions.map((n) => `field${String(n)}`),
    csv_layout: { ...checked, column_count: 33, positions },
  };
  const preview = columnPreview(file, en("", ""));
  expect(preview.count).toBe("33 columns · Only 32 names shown");
  expect(preview.names.slice(28)).toEqual([
    "field29",
    "…",
    "field31",
    "field32",
    "field33",
  ]);
  expect(columnPreview(file, zhTW("", "")).count).toBe(
    "共 33 欄 · 只顯示 32 個欄名",
  );
});

test("gaps and duplicate names preserve the matched header indices", () => {
  const columns = [
    "失業人數（千人）",
    "失業率（%）",
    "Flow (m3/s)",
    "Flow (m3/s)",
  ];
  const file = {
    ...csv,
    columns,
    matching_columns: [0, 3],
    csv_layout: {
      ...checked,
      column_count: 10,
      positions: [2, 3, 7, 8],
    },
  };
  for (const m of [en("", ""), zhTW("", "")]) {
    const preview = columnPreview(file, m);
    expect(preview.headings).toEqual([
      m.columnPosition(columns[0], 2),
      m.columnPosition(columns[3], 8),
    ]);
    const tentative = { ...file.csv_layout, certain: false };
    expect(
      columnPreview({ ...file, csv_layout: tentative }, m).headings,
    ).toEqual([columns[0], columns[3]]);
    expect(
      columnPreview({ ...file, csv_layout: undefined }, m).headings,
    ).toEqual([columns[0], columns[3]]);
    expect(preview.names).toEqual([
      "…",
      columns[0],
      columns[1],
      "…",
      columns[2],
      columns[3],
      "…",
    ]);
    expect(preview.matches).toEqual([1, 5]);
    expect(
      columnPreview({ ...file, csv_layout: undefined }, m).matches,
    ).toEqual([0, 3]);
    const plain = columnPreview({ ...file, matching_columns: undefined }, m);
    expect(plain.matches).toEqual([]);
    expect(plain.headings).toBeUndefined();
    const three = columnPreview({ ...file, matching_columns: [0, 2, 3] }, m);
    expect(three.headings).toEqual([
      m.columnPosition(columns[0], 2),
      m.columnPosition(columns[2], 7),
      m.columnPosition(columns[3], 8),
    ]);
    expect(firstNames(file, m)).toContain(columns[0]);
    expect(importGuide(file, m)?.text).toContain(columns[0]);
  }
});

test("opening a CSV brings the first marked column into view locally", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const columns = [
    ...Array.from({ length: 28 }, (_, i) => "測站".repeat(14) + String(i)),
    "失業人數（千人）",
    "失業率（%）",
    "Flow (m3/s)",
    "Flow (m3/s)",
  ];
  await show(page, "zh-TW", [
    {
      resource_context: [
        {
          ...csv,
          columns,
          matching_columns: [28, 31],
          csv_layout: {
            ...checked,
            column_count: 45,
            positions: columns.map((_, index) => index + (index < 28 ? 1 : 13)),
          },
        },
      ],
    },
    {},
  ]);
  const panel = page.locator(".resource-columns");
  const summary = page.locator(".resource-context summary").first();
  const headings = ["失業人數（千人）（第 41 欄）", "Flow (m3/s)（第 44 欄）"];
  await expect(summary.locator(".matching-columns")).toHaveText(
    headings.join("、"),
  );
  await summary.focus();
  const before = await page.evaluate(() => window.scrollY);
  await summary.press("Enter");
  const matches = panel.locator("mark");
  await expect(matches.locator("code")).toHaveText(headings);
  await expect(matches.first()).toContainText("符合搜尋的欄位");
  await expect(panel).toHaveAccessibleName("CSV 欄位節錄");
  await expect(summary).toBeFocused();
  await expect
    .poll(() =>
      panel.evaluate((el) => {
        const first = el.querySelector("mark")!.getBoundingClientRect();
        const box = el.getBoundingClientRect();
        return (
          el.scrollTop > 0 && first.top >= box.top && first.bottom <= box.bottom
        );
      }),
    )
    .toBe(true);
  expect(await page.evaluate(() => window.scrollY)).toBe(before);
  await page.keyboard.press("Tab");
  await expect(panel).toBeFocused();
  await page.keyboard.press("Home");
  await expect.poll(() => panel.evaluate((el) => el.scrollTop)).toBe(0);
  await summary.press("Space");
  await expect(panel).toBeHidden();
  await summary.click();
  await expect
    .poll(() => panel.evaluate((el) => el.scrollTop))
    .toBeGreaterThan(0);
  await expect(panel.locator("code")).toHaveText([
    ...columns.slice(0, 28),
    "…",
    headings[0],
    ...columns.slice(29, 31),
    headings[1],
    "…",
  ]);
});

test("matching headers stay beside each CSV on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const files = ["a.csv", "b.csv", "c.csv"].map((name, index) => {
    const resource_id = `11111111-1111-4111-8111-11111111111${index}`;
    return {
      name,
      resource_id,
      url: `https://example.test/dataset/water-0/resource/${resource_id}`,
      format: "CSV" as const,
      excerpt: "" as const,
      columns:
        index === 2
          ? ["Date", "Region", "Station", "Count", "Unit"]
          : ["Station_ID", "水質", "Depth", "Date"],
      matching_columns: [[0, 2], [1], undefined][index],
    };
  });
  await show(page, "en", [{ resource_context: files }, {}]);
  const resources = page.locator(".result-card").first();
  const previews = resources.locator(".matching-columns");
  await expect(previews).toHaveText(["Station_ID, Depth", "水質"]);
  const fallback = resources.locator(".resource-context").last();
  await expect(fallback.locator("summary")).toContainText(
    "Column names: Date, Region, Station +2 more",
  );
  await fallback.locator("summary").press("Enter");
  await expect(fallback.locator("code")).toHaveText(files[2].columns);
  const columns = resources.locator(".resource-columns").first();
  await expect(columns).toBeHidden();
  await resources.locator(".resource-context summary").first().click();
  await expect(columns.locator("code")).toHaveText(files[0].columns);
  await resources.locator(".resource-context summary").first().click();
});

test("a long matched heading and its position fit a phone", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const heading = "station".repeat(18);
  const file = {
    ...csv,
    columns: [heading, "Depth"],
    matching_columns: [0, 1],
    csv_layout: { ...checked, positions: [255, 256], column_count: 256 },
  };
  await show(page, "en", [
    { resource_context: [file] },
    { resource_context: [{ ...file, csv_layout: undefined }] },
  ]);
  const previews = page.locator(".result-card .matching-columns");
  await expect(previews).toHaveText([
    heading + " (Column 255), Depth (Column 256)",
    heading + ", Depth",
  ]);
  await previews.first().click();
  const mark = page.locator(".resource-columns mark").first();
  await expect(mark.locator("code")).toHaveText(heading + " (Column 255)");
  await expect(mark).toBeVisible();
  for (const target of [previews.first(), mark]) {
    expect(
      await target.evaluate((element) => {
        const card = element.closest(".result-card")!;
        const box = card.getBoundingClientRect();
        const range = document.createRange();
        range.selectNodeContents(element.querySelector("code") ?? element);
        return (
          box.right <= window.innerWidth &&
          card.scrollWidth <= card.clientWidth &&
          Array.from(range.getClientRects()).every(
            (line) => line.left >= box.left && line.right <= box.right,
          )
        );
      }),
    ).toBe(true);
  }
});

for (const language of ["zh-TW", "en"] as const)
  test(`a card without other text names its files in ${language}`, async ({
    page,
  }) => {
    const names = ["Daily water levels.csv", "Monthly salinity.csv"];
    await show(page, language, [
      { presentation: { file_names: names } },
      { presentation: undefined },
    ]);
    const line = page.locator(".excerpt").filter({ hasText: names[0] });
    await expect(line).toHaveText(
      language === "en"
        ? "Files: Daily water levels.csv, Monthly salinity.csv"
        : "檔案： Daily water levels.csv、Monthly salinity.csv",
    );
  });

for (const language of ["zh-TW", "en"] as const)
  test(`processing steps fold once in ${language}`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    const text = "逐月彙整。 <b>原文</b>";
    await show(page, language, [
      { presentation: { process_step: text } },
      { presentation: { summary: { source: "process_step", text } } },
      { presentation: undefined },
    ]);
    const rows = page.locator(".process-step");
    await expect(rows).toHaveCount(2);
    const label = language === "en" ? "How it was made" : "資料如何製作";
    await expect(rows.locator("summary")).toHaveText([label, label]);
    await expect(page.locator(".summary-source")).toHaveCount(0);
    await expect(rows.locator("p")).toHaveText([text, text]);
    const first = rows.first();
    await expect(first.locator("p")).toBeHidden();
    await first.locator("summary").click();
    await expect(first.locator("p")).toHaveText(text);
    await expect(first.locator("b")).toHaveCount(0);
    await first.locator("summary").click();
  });
