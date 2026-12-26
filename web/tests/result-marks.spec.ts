import { expect, test } from "@playwright/test";

import { searchEnded } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

test("cards use their own topic, preserve text and keep their size", async ({
  page,
}) => {
  const title = "河川水質監測 <img src=x>";
  const snippet = "每月水質監測。".repeat(30);
  const cards = sampleCards(2);
  Object.assign(cards[0], {
    title,
    url: "https://data.depositar.io/dataset/water",
    snippet,
    language: ["zho"],
    presentation: undefined,
  });
  const answer = results({ cards, relevant_count: 2 });
  answer.state.topic = "水質";
  await fixture(page, (route) => reply(route, answer));
  await page.goto("/?lang=en");
  await search(page, "Find water quality records");

  const card = page.locator(".result-card").first();
  const link = card.getByRole("link", { name: title, exact: true });
  await expect(link.locator("[lang]")).toHaveAttribute("lang", "zh-Hant-TW");
  await expect(link.locator("mark")).toHaveText("水質");
  await expect(card.locator("img")).toHaveCount(0);
  const description = card.locator(".excerpt");
  await expect(description).toHaveText(snippet);
  await expect(description.locator("mark")).toHaveText("水質");
  const other = page.locator(".result-card").nth(1);
  await expect(other.locator("mark")).toHaveCount(0);
  const toggle = card.locator(".description-toggle");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(description).toHaveText(snippet);

  await page.emulateMedia({ forcedColors: "active" });
  const mark = link.locator("mark");
  await expect(mark).toHaveCSS("text-decoration-line", "underline");
  await expect(mark).not.toHaveCSS("background-color", "rgba(0, 0, 0, 0)");

  await page.evaluate(() => document.fonts.ready.then(() => undefined));
  const boxes = await card.evaluate((element) => {
    const heights = () =>
      [...element.querySelectorAll(".card-title, .excerpt")].map(
        (node) => node.getBoundingClientRect().height,
      );
    const marked = heights();
    for (const node of element.querySelectorAll("mark")) {
      node.replaceWith(node.textContent ?? "");
    }
    element.normalize();
    return { marked, plain: heights() };
  });
  expect(boxes.marked).toEqual(boxes.plain);
});

test("a later search cannot mark an earlier result", async ({ page }) => {
  const cards = sampleCards(1);
  cards[0].title = "River rainfall";
  const answer = results({ cards, relevant_count: 1 });
  await fixture(page, (route) => {
    const { query: topic } = route.request().postDataJSON();
    return reply(route, { ...answer, state: { ...answer.state, topic } });
  });
  await page.goto("/?lang=en");
  await search(page, "River");
  const marks = page.locator(".card-title mark");
  await expect(marks).toHaveText(["River"]);
  await searchEnded(page);
  await search(page, "rainfall");
  await expect(marks).toHaveText(["River", "rainfall"]);
});
