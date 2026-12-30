import { readFile } from "node:fs/promises";
import { mock } from "node:test";

import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Card } from "../src/api/endpoints";
import { getLocale, setLocale } from "../src/locale";
import { newAttempt, newSubmission } from "../src/search/attempt";
import { downloadCitation, serializeCitations } from "../src/search/export";
import { queryTooLong } from "../src/search/question-texts";
import { activeAlert, privateAccess } from "./access-fixture";
import { ask, openDetails, submitWithEnter, switchCompared } from "./ask";
import citations from "./citations.json" with { type: "json" };
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";
import { sendTurn, serveAccess } from "./fixture-replies";
import { reply as listReply } from "./result-export-fixture";

// Capture the Blob at the browser's save boundary with a fixed local date.
async function downloadText(card: Card) {
  const files: Blob[] = [];
  const save = mock.method(URL, "createObjectURL", (blob: Blob) => {
    files.push(blob);
    return "";
  });
  mock.timers.enable({ apis: ["Date"], now: new Date(2026, 11, 24, 12) });
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    value: {
      createElement: () => ({ click() {}, remove() {} }),
      body: { append() {} },
    },
  });
  Object.defineProperty(globalThis, "window", {
    configurable: true,
    value: { setTimeout() {} },
  });
  try {
    downloadCitation(card);
    expect(files).toHaveLength(1);
    return await files[0].text();
  } finally {
    Reflect.deleteProperty(globalThis, "window");
    Reflect.deleteProperty(globalThis, "document");
    save.mock.restore();
    mock.timers.reset();
  }
}

test("downloaded citations match in both languages", async () => {
  const previous = getLocale();
  try {
    for (const locale of ["zh-TW", "en"] as const) {
      await setLocale(locale);
      for (const { card, text } of citations) {
        const downloaded = await downloadText(card as Card);
        expect(
          downloaded,
          "Update each text in web/tests/citations.json with the exact " +
            "download for its card on 2026-12-24 and rerun both tests.",
        ).toBe(text);
        expect(queryTooLong(downloaded)).toBe(false);
        const attempt = newAttempt(downloaded, [], {});
        const sent = newSubmission(
          { ...attempt, id: null, traceGeneration: 0, session: null },
          0,
          "UTC",
        );
        expect(sent).toMatchObject({ query: card.dataset_id });
      }
    }
  } finally {
    await setLocale(previous);
  }
});

test("one RIS file keeps two datasets, and a title can't start a third", () => {
  const [first, second] = sampleCards(2);
  first.title = "河川水質";
  first.organization_title = "研究室";
  first.citation = { author: "林小明", doi: "10.5555/lake(2)" };
  first.url = citations[2].card.url;
  first.presentation = undefined;
  second.title = "River, north\nER  - \nTY  - BOOK";
  second.organization_title = " ";
  mock.timers.enable({ apis: ["Date"], now: new Date(2026, 11, 24, 12) });
  try {
    const file = serializeCitations([first, second], "ris");
    expect(file.filename).toBe("citations.ris");
    expect(file.mime).toContain("charset=utf-8");
    const lines = [
      "TY  - DATA",
      "ID  - water-0",
      "TI  - 河川水質",
      "UR  - " + first.url,
      "AU  - 林小明",
      "PB  - 研究室",
      "DO  - 10.5555/lake(2)",
      "Y2  - 2026/12/24/",
      "ER  - ",
      "TY  - DATA",
      "ID  - water-1",
      "TI  - River, north ER  -  TY  - BOOK",
      "Y2  - 2026/12/24/",
      "ER  - ",
      "",
    ];
    expect(Buffer.from(file.content)).toEqual(Buffer.from(lines.join("\r\n")));
  } finally {
    mock.timers.reset();
  }
});

test("RIS gets one line for each author, and keeps an inverted name", () => {
  const card = sampleCards(1)[0];
  for (const [author, names] of [
    ["林小明, 陳大文、王小美", ["林小明", "陳大文", "王小美"]],
    ["Lin, Ming; Chen, Da W.", ["Lin, Ming", "Chen, Da W."]],
    ["Ming Lin, Da Chen, ", ["Ming Lin", "Da Chen"]],
    ["Sample Academy, River Center", ["Sample Academy", "River Center"]],
    ["Lin, Ming, Chen, Da", ["Lin, Ming, Chen, Da"]],
    ["林小明, NASA, ", ["林小明", "NASA"]],
    ["Ming Lin, Madonna, Da Chen", ["Ming Lin", "Madonna", "Da Chen"]],
    ["NASA, ESA, JAXA", ["NASA", "ESA", "JAXA"]],
  ] as const) {
    card.citation = { author };
    const { content } = serializeCitations([card], "ris");
    expect(content.match(/^AU.*(?=\r)/gm)).toEqual(
      names.map((name) => "AU  - " + name),
    );
  }
});

test("a missing title and an unsafe link leave the dataset in the file", () => {
  const card = sampleCards(1)[0];
  card.title = "  ";
  card.organization_title = "";
  card.url = "https://example.org/dataset/other";
  const { content } = serializeCitations([card], "ris");
  expect(content).toContain("ID  - water-0");
  expect(content).not.toMatch(/^(TI|PB|PY|UR) {2}- /m);
});

// Only a dataset of the site's own catalog can be cited.
const useSite = (page: Page) =>
  serveAccess(page, {
    ...privateAccess,
    site: {
      address: "https://example.test",
      name: { zh: "開放資料", en: "Open Data" },
    },
  });

for (const [locale, name] of [
  ["en", "Download citation: 河川水質監測紀錄"],
  ["zh-TW", "下載引用：河川水質監測紀錄"],
] as const) {
  test(`a card downloads its own citation in ${locale}`, async ({ page }) => {
    const cards = sampleCards(4);
    cards[0].citation = {
      author: "林小明, 水文研究室",
      version: "2.1",
      doi: "10.5555/Gauge(2)",
    };
    cards[2].url = "https://example.org/dataset/other";
    cards[3].title = "  ";
    await fixture(page, (route) =>
      reply(route, results({ cards, relevant_count: 4 })),
    );
    await useSite(page);
    await page.clock.setFixedTime(new Date(2026, 11, 24, 12));
    await page.goto(`/?lang=${locale}`);
    await submitWithEnter(page, "River water quality");
    await expect(page.locator(".result-card")).toHaveCount(4);
    for (const card of await page.locator(".result-card").all())
      await openDetails(card);
    const buttons = page.getByRole("button", {
      name: /^(Download citation|下載引用)[:：]/,
    });
    await expect(buttons).toHaveCount(2);
    await expect(buttons.first()).toHaveAccessibleName(name);

    const expected = cards.slice(0, 2).map((card) => ({
      id: card.dataset_id,
      type: "dataset",
      title: card.title,
      URL: card.url,
      publisher: card.organization_title,
      accessed: { "date-parts": [[2026, 12, 24]] },
    }));
    for (const [index, item] of expected.entries()) {
      const pending = page.waitForEvent("download");
      await buttons.nth(index).press("Enter");
      const file = await pending;
      expect(file.suggestedFilename()).toBe("citation.json");
      const stream = await file.createReadStream();
      const chunks: Buffer[] = [];
      for await (const chunk of stream) chunks.push(chunk as Buffer);
      const extra =
        index === 0
          ? {
              author: [{ literal: "林小明, 水文研究室" }],
              DOI: "10.5555/Gauge(2)",
              version: "2.1",
            }
          : {};
      expect(JSON.parse(Buffer.concat(chunks).toString())).toEqual([
        { ...item, ...extra },
      ]);
    }
  });
}

test("the list saves citations in rank order, including collapsed results", async ({
  page,
}) => {
  const input = listReply(3);
  const result = input.result.search!;
  const { cards } = result;
  result.relevant_count = 2;
  cards[0].citation = { author: "林小明" };
  cards[1].title = "";
  cards[2].url = "https://example.test/dataset/other";
  await fixture(page, (route) => sendTurn(route, input));
  await page.goto("/?lang=zh-TW");
  await ask(page, "氣候");
  const menu = page.locator(".result-export > summary");
  await menu.press("Enter");
  const save = page.getByRole("button", { name: "下載引用資料（RIS）" });
  await expect(save).toBeEnabled();
  const calls: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/")) calls.push(request.url());
  });
  const pending = page.waitForEvent("download");
  await save.press("Enter");
  const file = await pending;
  expect(file.suggestedFilename()).toBe("citations.ris");
  const text = await readFile(await file.path(), "utf8");
  expect(text.match(/^ID {2}- .+$/gm)).toEqual(
    cards.map((card) => "ID  - " + card.dataset_id),
  );
  expect(text).toContain("AU  - 林小明");
  expect(text).not.toContain("example.test");
  expect(calls).toHaveLength(0);
  await expect(menu).toBeFocused();
  await expect(save).toBeHidden();
});

test("comparison saves only the selected columns in their order", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const cards = sampleCards(3);
  cards[2].title = "";
  cards[2].organization_title = "";
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: 3 })),
  );
  await useSite(page);
  await page.goto("/?lang=en");
  await search(page);
  const shown = page.locator(".result-card");
  await switchCompared(shown.nth(2));
  await switchCompared(shown.first());
  await page.getByRole("button", { name: "Compare these 2" }).first().click();
  const dialog = page.getByRole("dialog");
  const save = dialog.getByRole("button", { name: "Download citations (RIS)" });
  await expect(save).toBeInViewport({ ratio: 1 });
  const pending = page.waitForEvent("download");
  await save.press("Enter");
  const file = await pending;
  expect(file.suggestedFilename()).toBe("citations.ris");
  const text = await readFile(await file.path(), "utf8");
  expect(text.match(/^ID {2}- .+$/gm)).toEqual([
    "ID  - water-2",
    "ID  - water-0",
  ]);
  expect(text).toContain("UR  - " + cards[2].url);
  expect(text.match(/^TI {2}- .+$/gm)).toEqual(["TI  - " + cards[0].title]);
  await expect(save).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("a citation that can't be saved says so", async ({ page }) => {
  await page.addInitScript(() => {
    URL.createObjectURL = () => {
      throw new Error("refused");
    };
  });
  await fixture(page, (route) => reply(route, results()));
  await useSite(page);
  await page.goto("/?lang=en");
  await search(page);
  await expect(activeAlert(page)).toHaveCount(0);
  await openDetails(page.locator(".result-card").first());
  await page
    .getByRole("button", { name: /^Download citation:/ })
    .press("Enter");
  await expect(activeAlert(page)).toHaveText(
    "Couldn’t download the citation. Try again.",
  );
});
