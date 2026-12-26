import { mock } from "node:test";

import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Card } from "../src/api/endpoints";
import { getLocale, setLocale } from "../src/locale";
import { newAttempt, newSubmission } from "../src/search/attempt";
import { downloadCitation } from "../src/search/export";
import { queryTooLong } from "../src/search/question-texts";
import { activeAlert, privateAccess } from "./access-fixture";
import { submitWithEnter } from "./ask";
import citations from "./citations.json" with { type: "json" };
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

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
    downloadCitation(card, card.url);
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

// Only a dataset of the site's own catalog can be cited.
const useSite = (page: Page) =>
  page.route("**/api/access", (route) =>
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

for (const [locale, name] of [
  ["en", "Cite 河川水質監測紀錄"],
  ["zh-TW", "引用「河川水質監測紀錄」"],
] as const) {
  test(`Cite downloads one dataset in ${locale}`, async ({ page }) => {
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
    const input = page.getByRole("textbox");
    await input.fill("River water quality");
    await submitWithEnter(page);
    const buttons = page.locator(".result-card .cite");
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
  await page.locator(".cite").first().press("Enter");
  await expect(activeAlert(page)).toHaveText(
    "Couldn’t download the citation. Try again.",
  );
});
