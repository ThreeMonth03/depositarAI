import { expect, test } from "@playwright/test";

import { decodeOverview } from "../src/api/decode-replies";
import { getMessages, getSiteAddress } from "../src/locale";
import { summaryText } from "../src/search/export";
import { openDownloads, submitWithEnter } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";
import { sendOverview } from "./fixture-replies";

const first = "11111111-1111-4111-8111-111111111111";
const second = "22222222-2222-4222-8222-222222222222";

test("a summary cites each visible rank once and keeps its language", () => {
  const read = (sources: number[]) =>
    decodeOverview(
      {
        version: 1,
        overview: {
          status: "ok",
          output_language: "zh-TW",
          sentences: [{ text: "水位", sources }],
        },
      },
      1,
      2,
      "en",
    );
  expect(read([1, 2]).locale).toBe("zh-TW");
  for (const sources of [
    [1, 1],
    [2, 1],
    [1, 3],
  ])
    expect(() => read(sources)).toThrow("invalid_overview_response");
});

test("a break in a file name starts no new line in a copied summary", () => {
  const cards = sampleCards(1);
  const file = (resource_id: string, name: string) => ({
    resource_id,
    name,
    format: "CSV" as const,
    url: "",
    columns: ["Depth"],
    excerpt: "" as const,
  });
  cards[0].resource_context = [
    file(first, "A[1]\u2028[2].csv"),
    file(second, " A[1] [2].csv "),
  ];
  const copy = summaryText(
    [{ text: "Depth.", sources: [1], field: "column", resource_id: first }],
    cards,
  );
  expect(copy.split(/[\n\u2028]/)[1]).toBe("  A[1] [2].csv (1)");
});

test("copied sentences identify the specific file of the cited card", () => {
  const cards = sampleCards(2);
  const base = getSiteAddress() + "/dataset/water/resource/";
  const files = [first, second].map((resource_id) => ({
    resource_id,
    name: "water.csv",
    format: "CSV" as const,
    url: base + resource_id,
    columns: ["Depth"],
    excerpt: "" as const,
  }));
  cards[0].resource_context = files;
  const depth = { text: "Depth.", sources: [1], field: "column" as const };
  const copy = summaryText(
    [
      { ...depth, resource_id: second },
      { text: "River.", sources: [1] },
      { ...depth, resource_id: first },
      depth,
      { ...depth, sources: [2], resource_id: first },
    ],
    cards,
  );
  expect(copy.split("\n\n")[0]).toBe(
    [
      "Depth. [1]",
      "  water.csv",
      "  " + files[1].url,
      "River. [1]",
      "Depth. [1]",
      "  water.csv",
      "  " + files[0].url,
      "Depth. [1]",
      "Depth. [2]",
    ].join("\n"),
  );
  files[0].url = "https://example.test/unsafe";
  const unsafe = summaryText([{ ...depth, resource_id: first }], cards);
  expect(unsafe).toContain("Depth. [1]\n  water.csv (1)\n");
  expect(unsafe).not.toContain(files[0].url);
});

test("a file citation in a copy counts only equal displayed names", () => {
  const cards = sampleCards(1);
  const file = (resource_id: string, name: string, url = "") => ({
    resource_id,
    name,
    url,
    format: "CSV" as const,
    columns: ["Depth"],
    excerpt: "" as const,
  });
  const unnamed = "目錄未標示名稱";
  const base = getSiteAddress() + "/dataset/water/resource/";
  const third = "33333333-3333-4333-8333-333333333333";
  cards[0].resource_context = [
    file(first, unnamed, base + first),
    file(second, "A  B.csv"),
    file(third, "A B.csv"),
  ];
  const cite = (resource_id: string) => ({
    text: "Depth.",
    sources: [1],
    field: "column" as const,
    resource_id,
  });
  const copied = summaryText([cite(first), cite(third)], cards);
  expect(copied).toContain("  " + getMessages().openFileSource + "\n");
  expect(copied).toContain("  A B.csv (2)\n");
  cards[0].resource_context[1] = file(second, unnamed);
  const distinct = summaryText([cite(second), cite(third)], cards);
  expect(distinct).toContain("  " + getMessages().unnamedFile + "\n");
  expect(distinct).toContain("  A B.csv\n");
  cards[0].resource_context[0] = file(first, "A B.csv");
  cards[0].resource_context[1] = file(second, "A B.csv");
  expect(summaryText([cite(third)], cards)).toContain("  A B.csv (3)\n");
});

test("only one cited card can have a named source field", () => {
  const read = (sentence: unknown) =>
    decodeOverview(
      { version: 1, overview: { status: "ok", sentences: [sentence] } },
      1,
      2,
      "en",
    );
  const sentence = { text: "Water levels.", sources: [1] };
  expect(read(sentence).sentences).toEqual([sentence]);
  const marked = { ...sentence, field: "description" };
  expect(read(marked).sentences).toEqual([marked]);
  expect(() => read({ ...marked, sources: [1, 2] })).toThrow();
  expect(() => read({ ...marked, field: "a quote" })).toThrow();
  const file = {
    ...sentence,
    field: "column",
    resource_id: first,
  };
  expect(read(file).sentences).toEqual([file]);
  expect(() => read({ ...file, field: "title" })).toThrow();
  expect(() => read({ ...file, field: undefined })).toThrow();
  expect(() => read({ ...file, resource_id: "bad" })).toThrow();
});

for (const [lang, label] of [
  ["en", "Shows what this site read in the file"],
  ["zh-TW", "顯示網站讀到的檔案內容"],
]) {
  test(`a file citation opens the names of one file and returns to its link in ${lang}`, async ({
    page,
  }) => {
    await page.addInitScript(() => {
      const query = Element.prototype.querySelectorAll;
      Element.prototype.querySelectorAll = function (selector: string) {
        if (selector.includes(":has("))
          throw new DOMException("Unsupported selector", "SyntaxError");
        return query.call(this, selector);
      };
    });
    const cards = sampleCards(1);
    cards[0].file_count = 2;
    cards[0].resource_context = [first, second].map((resource_id) => ({
      resource_id,
      name: "water.csv",
      format: "CSV",
      url: `https://data.depositar.io/dataset/water/resource/${resource_id}`,
      // These names take more than two lines, so a button opens them.
      columns: Array.from({ length: 30 }, (_, index) => `水溫 ${index}`),
      excerpt: "",
    }));
    await fixture(page, (route) =>
      reply(route, results({ cards, relevant_count: 1 })),
    );
    const broad = {
      text: "水質紀錄。",
      sources: [1],
      field: "column" as const,
    };
    await page.route("**/api/overview", (route) =>
      sendOverview(route, {
        version: 1,
        overview: {
          status: "ok",
          sentences: [
            broad,
            { ...broad, resource_id: second },
            {
              text: "water.csv",
              sources: [1],
              field: "filename",
              resource_id: first,
            },
          ],
        },
      }),
    );
    await page.goto(`/?lang=${lang}`);
    await submitWithEnter(page, "水質");
    const links = page.locator(".overview-cite");
    await page.evaluate(() => {
      navigator.clipboard.writeText = async (text) => {
        document.body.dataset.copied = text;
      };
    });
    await expect(links.first()).toBeVisible();
    const menu = await openDownloads(page);
    await menu.locator(".menu-item").nth(1).press("Enter");
    const body = page.locator("body");
    await expect(body).toHaveAttribute("data-copied", /water[.]csv/);
    const copied = await body.getAttribute("data-copied");
    expect(copied?.split("\n\n")[0]).toBe(
      [
        "水質紀錄。 [1]",
        "水質紀錄。 [1]",
        "  water.csv",
        "  " + cards[0].resource_context[1].url,
        "water.csv [1]",
        "  water.csv",
        "  " + cards[0].resource_context[0].url,
      ].join("\n"),
    );
    const target = links.nth(1);
    await expect(target).toHaveAccessibleName(new RegExp(label));
    await target.press("Enter");
    const card = page.locator(".result-card");
    await expect(card).toBeFocused();
    await expect(card.locator(".card-toggle")).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    const names = card.locator(".resource-context > button");
    const marks = card.locator("[data-source-field=column]");
    const areOpen = async (...open: boolean[]) => {
      await expect(names).toHaveCount(open.length);
      for (const [index, isOpen] of open.entries())
        await expect(names.nth(index)).toHaveAttribute(
          "aria-expanded",
          String(isOpen),
        );
    };
    await areOpen(false, true);
    await expect(marks).toHaveCount(1);
    await expect(
      card.locator(".resource-context").last().locator("[data-source-field]"),
    ).toHaveCount(1);
    await card.locator(':scope > a[href^="#"]').press("Enter");
    await expect(target).toBeFocused();
    await expect(marks).toHaveCount(0);
    // The name of a file is there without its columns.
    await links.last().press("Enter");
    await expect(card.locator("[data-source-field=filename]")).toHaveCount(1);
    await areOpen(false, false);
    await card.locator(':scope > a[href^="#"]').press("Enter");
    await expect(links.last()).toBeFocused();
    await links.first().press("Enter");
    await expect(marks).toHaveCount(2);
    await areOpen(true, true);
  });
}

test("a focused citation has a whole ring in forced colours", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({
    forcedColors: "active",
    colorScheme: "dark",
    reducedMotion: "reduce",
  });
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await search(page);
  const panel = page.getByRole("region", { name: "AI summary" });
  const source = panel.getByRole("link", { name: /^Source 1:/ });
  await expect(source).toHaveText("[1]");
  await page.evaluate(() => document.fonts.ready);
  await panel.locator(".overview-title").focus();
  await page.keyboard.press("Tab");
  await expect(source).toBeFocused();
  await expect(source).toBeInViewport({ ratio: 1 });
  await expect(source).toHaveCSS("outline-style", "solid");
  await expect(source).toHaveCSS("outline-width", "2px");
  const ring = await source.evaluate((link) => {
    const style = getComputedStyle(link);
    const width =
      parseFloat(style.outlineOffset) + parseFloat(style.outlineWidth);
    const box = link.getBoundingClientRect();
    // A closed summary cuts off what stands out of it.
    const clip = link.closest(".overview-text")!.getBoundingClientRect();
    return {
      whole:
        box.top - width >= clip.top &&
        box.bottom + width <= clip.bottom &&
        box.left - width >= clip.left &&
        box.right + width <= clip.right,
      visible: style.outlineColor !== style.backgroundColor,
    };
  });
  expect(ring.whole).toBe(true);
  expect(ring.visible).toBe(true);
  // Include the clipping boundary and the space around the focused link.
  await panel.screenshot({
    path: "test-results/ui-preview/source-focus-forced-dark.png",
    animations: "disabled",
    caret: "hide",
    scale: "css",
  });
});
