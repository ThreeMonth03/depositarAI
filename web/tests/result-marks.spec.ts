import type { Locator } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { searchEnded } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

async function expectSameSize(card: Locator) {
  await card.page().evaluate(() => document.fonts.ready.then(() => undefined));
  const boxes = await card.evaluate((element) => {
    const sizes = () =>
      [...element.querySelectorAll(".card-title a, .excerpt")].map((node) => {
        const { width, height } = node.getBoundingClientRect();
        return { width, height };
      });
    const marked = sizes();
    for (const node of element.querySelectorAll("mark")) {
      node.replaceWith(node.textContent ?? "");
    }
    element.normalize();
    return { marked, plain: sizes() };
  });
  expect(boxes.marked).toEqual(boxes.plain);
}

test("cards use their own topic, preserve text and keep their size", async ({
  page,
}) => {
  const title = "河川水質\u{E0100}監測 <img src=x>";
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
  await expect(link.locator("mark")).toHaveText("水質\u{E0100}");
  await expect(card.locator("img")).toHaveCount(0);
  const description = card.locator(".excerpt");
  await expect(description).toHaveAttribute("lang", "zh-Hant-TW");
  await expect(description).toHaveCSS("text-autospace", "normal");
  const question = page.locator(".message.user .message-text");
  await expect(question).toHaveCSS("text-autospace", "normal");
  await expect(page.locator(".overview-text")).toHaveCSS(
    "text-autospace",
    "normal",
  );
  await expect(question).toHaveText("Find water quality records");
  await expect(description).toHaveText(snippet);
  await expect(description.locator("mark")).toHaveText("水質");
  const other = page.locator(".result-card").nth(1);
  await expect(other.locator("mark")).toHaveCount(0);
  const toggle = card.locator(".card-toggle");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(description).toHaveText(snippet);

  await page.emulateMedia({ forcedColors: "active" });
  const mark = link.locator("mark");
  await expect(mark).toHaveCSS("font-weight", "700");
  await expect(mark).toHaveCSS("text-decoration-line", "none");
  await expect(mark).not.toHaveCSS("background-color", "rgba(0, 0, 0, 0)");

  await expectSameSize(card);
});

test("excerpts use their own letters and the card's languages", async ({
  page,
}) => {
  const cases = [
    { language: ["zho"], snippet: "水質CSV資料", lang: "zh-Hant-TW" },
    { language: ["zho"], snippet: "東京の水質", lang: null },
    { language: ["zho", "jpn"], snippet: "東京水質", lang: null },
    { language: ["zho", "eng"], snippet: "Water quality", lang: null },
    { language: ["eng"], snippet: "Water quality", lang: "en" },
    { language: ["eng"], snippet: "水質資料", lang: null },
  ];
  const cards = sampleCards(cases.length);
  for (const [index, { language, snippet }] of cases.entries())
    Object.assign(cards[index], { language, snippet, presentation: undefined });
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: cards.length })),
  );
  await page.goto("/?lang=en");
  await search(page, "Find water quality records");
  const excerpts = page.locator(".result-card .excerpt");
  await expect(excerpts).toHaveCount(cases.length);
  for (const [index, { lang }] of cases.entries()) {
    const excerpt = excerpts.nth(index);
    if (lang) await expect(excerpt).toHaveAttribute("lang", lang);
    else await expect(excerpt).not.toHaveAttribute("lang");
  }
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
  await searchEnded(page, 1);
  await search(page, "rainfall");
  await expect(marks).toHaveText(["River", "rainfall"]);
});

function translatedResults(topic: string, translation: string, count = 1) {
  const cards = sampleCards(count);
  for (const card of cards) {
    card.title = translation;
    card.snippet = translation;
    card.presentation = undefined;
  }
  const answer = results({ cards, relevant_count: count });
  answer.state.topic = topic;
  answer.search_words = {
    your_words: topic,
    translation,
    also_looked_for: ["rainfall"],
    preferred_place: ["Taipei"],
    translation_unavailable: false,
    missing_phrases: [],
  };
  return { answer, cards };
}

for (const { topic, translation, title, snippet, fragment, language } of [
  {
    topic: "river water quality",
    translation: "河川水質",
    title: "每月河川水質監測紀錄與各測站的採樣資料",
    snippet: "湖泊水質監測。",
    fragment: "水質",
    language: "zho",
  },
  {
    topic: "河川水質",
    translation: "river water quality",
    title: "Monthly river water quality measurements at each station",
    snippet: "Water quality in lakes.",
    fragment: "quality",
    language: "eng",
  },
]) {
  test(`the card marks the searched translation of ${topic}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 800 });
    const { answer, cards } = translatedResults(topic, translation, 2);
    const url = "https://data.depositar.io/dataset/water";
    Object.assign(cards[0], { title, url, snippet, language: [language] });
    Object.assign(cards[1], { title: "Taipei rainfall", snippet: "Taipei" });
    await fixture(page, (route) => reply(route, answer));
    await page.goto("/?lang=en");
    await search(page, topic);

    const card = page.locator(".result-card").first();
    const link = card.locator(".card-title a");
    await expect(link).toHaveAccessibleName(title);
    await expect(link.locator("mark")).toHaveText(translation);
    await expect(card.locator(".excerpt")).toHaveText(snippet);
    await expect(card.locator(".excerpt mark")).toHaveText(fragment);
    await expect(
      page.locator(".result-card").last().locator("mark"),
    ).toHaveCount(0);
    await expectSameSize(card);
  });
}

test("a hidden original word gives way to a visible translation", async ({
  page,
}) => {
  const { answer, cards } = translatedResults(
    "river water quality",
    "河川水質",
  );
  cards[0].title = "河川水質 River";
  cards[0].snippet = "河川水質\n" + "每月監測紀錄。".repeat(30) + "Quality";
  await fixture(page, (route) => reply(route, answer));
  await page.goto("/?lang=en");
  await search(page);
  const card = page.locator(".result-card").first();
  await expect(card.locator(".card-title mark")).toHaveText("River");
  const mark = card.locator(".excerpt mark");
  await expect(mark).toHaveText("河川水質");
  const toggle = card.locator(".card-toggle");
  await toggle.click();
  await expect(mark).toHaveText("Quality");
  await toggle.click();
  await expect(mark).toHaveText("河川水質");
});

test("earlier and expanded lists use the translation in their own reply", async ({
  page,
}) => {
  const first = translatedResults("birds", "鳥類").answer;
  const second = translatedResults("river", "河川", 10).answer;
  const expanded = translatedResults("river", "河流", 11).answer;
  await fixture(page, (route) => {
    const { version, edit } = route.request().postDataJSON();
    return reply(route, edit ? expanded : version ? second : first);
  });
  await page.goto("/?lang=en");
  await search(page, "birds");
  await searchEnded(page, 1);
  await search(page, "river");
  const current = page.locator(".results").last();
  await expect(current.locator(".card-title mark").first()).toHaveText("河川");
  await current.getByRole("button", { name: "Load more results" }).click();
  await expect(current.locator(".card-title mark")).toHaveCount(11);
  await expect(current.locator(".card-title mark").last()).toHaveText("河流");
  const earlier = page.locator("details.previous-results").first();
  await earlier.locator("summary").first().click();
  await expect(earlier.locator(".card-title mark")).toHaveText("鳥類");
});
