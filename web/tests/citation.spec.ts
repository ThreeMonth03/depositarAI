import { expect, test } from "@playwright/test";

import { privateAccess } from "./access-fixture";
import { fixture, reply, results, sampleCards } from "./english-fixture";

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
    const site = {
      address: "https://example.test",
      name: { zh: "開放資料", en: "Open Data" },
    };
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: { ...privateAccess, site } }),
    );
    await page.clock.setFixedTime(new Date(2026, 11, 24, 12));
    await page.goto(`/?lang=${locale}`);
    const input = page.getByRole("textbox");
    await input.fill("River water quality");
    await input.press("Enter");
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
