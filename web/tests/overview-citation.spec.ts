import { expect, test } from "@playwright/test";

import { decodeOverview } from "../src/api/turn";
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
  ["en", "Shows what we read in the file"],
  ["zh-TW", "顯示我們讀到的檔案內容"],
]) {
  test(`a file citation opens one preview and returns to its link in ${lang}`, async ({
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
      columns: ["水溫"],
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
    const box = page.getByRole("textbox").first();
    await box.fill("水質");
    await box.press("Enter");
    const links = page.locator(".overview-cite");
    const target = links.nth(1);
    await expect(target).toHaveAccessibleName(new RegExp(label));
    await target.press("Enter");
    const card = page.locator(".result-card");
    await expect(card).toBeFocused();
    const previews = card.locator(".resource-context details");
    const marks = card.locator("[data-source-field=column]");
    await expect(previews.first()).not.toHaveAttribute("open");
    await expect(previews.last()).toHaveAttribute("open", "");
    await expect(marks).toHaveCount(1);
    await expect(previews.last().locator("[data-source-field]")).toHaveCount(1);
    await card.locator(".card-marks a").press("Enter");
    await expect(target).toBeFocused();
    await expect(marks).toHaveCount(0);
    await links.last().press("Enter");
    await expect(card.locator("[data-source-field=filename]")).toHaveCount(1);
    await expect(previews.first()).toHaveAttribute("open", "");
    await card.locator(".card-marks a").press("Enter");
    await expect(links.last()).toBeFocused();
    await previews.first().locator("summary").press("Enter");
    await expect(previews.first()).not.toHaveAttribute("open");
    await links.first().press("Enter");
    await expect(marks).toHaveCount(2);
    await expect(previews.first()).toHaveAttribute("open", "");
  });
}

test("a focused citation has an inner ring in forced colours", async ({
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
  await expect(source).toHaveText("1");
  await page.evaluate(() => document.fonts.ready);
  await panel.locator(".overview-title").focus();
  await page.keyboard.press("Tab");
  await expect(source).toBeFocused();
  await expect(source).toBeInViewport({ ratio: 1 });
  await expect(source).toHaveCSS("outline-style", "solid");
  await expect(source).toHaveCSS("outline-width", "2px");
  const ring = await source.evaluate((link) => {
    const style = getComputedStyle(link);
    return {
      inset: -parseFloat(style.outlineOffset),
      border: parseFloat(style.borderTopWidth),
      visible: style.outlineColor !== style.backgroundColor,
    };
  });
  expect(ring.inset).toBeGreaterThan(ring.border + 2);
  expect(ring.visible).toBe(true);
  // Include the clipping boundary and the space around the focused link.
  await panel.screenshot({
    path: "test-results/ui-preview/source-focus-forced-dark.png",
    animations: "disabled",
    caret: "hide",
    scale: "css",
  });
});
