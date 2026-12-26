import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Card } from "../src/api/endpoints";
import { fixture, reply, results, sampleCards } from "./english-fixture";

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

async function show(page: Page, language: Language, changes: Partial<Card>[]) {
  const cards = sampleCards(changes.length).map((card, index) => ({
    ...card,
    ...changes[index],
  }));
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: cards.length - 1 })),
  );
  await page.goto(`/?lang=${language}`);
  const input = page.getByRole("textbox", { name: texts[language].input });
  await input.fill("River water quality");
  await input.press("Enter");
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
        (facts) => `River Monitoring Center · ${facts}`,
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
      (text) => `River Monitoring Center · Licence: ${text} · 1 file`,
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
    "River Monitoring Center",
    "River Monitoring Center · 2 files",
    "River Monitoring Center · No licence listed",
  ]);
});

test("the site sends both facts with a search", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  const input = page.getByRole("textbox", { name: texts["zh-TW"].input });
  await input.fill("樣本觀測");
  await input.press("Enter");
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
    await show(page, language, [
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
    ]);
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
    files: "地點取自資料檔案中的座標。",
    text: "地點取自標題、說明或標籤。",
  },
  en: {
    city: "Kaohsiung City",
    files: "The location comes from coordinates in the files.",
    text: "The location comes from the title, the description or the tags.",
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
