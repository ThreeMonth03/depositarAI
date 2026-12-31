import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { ask } from "./ask";

const latest = (page: Page) => page.locator(".message.assistant").last();

const copy = {
  "zh-TW": {
    first: "找日本的潮位資料，只要 CSV",
    searched:
      "「日本」只用於文字搜尋，沒有用來篩選。如需篩選，請使用結果上方的篩選條件。",
    place: "地區",
    overlooked: "改找沙丘，格式照舊",
    unchanged: "你的搜尋沒有變。想換個主題，請按「新搜尋」。",
    button: "新搜尋",
    narrower: "只要 2024 年",
    withHistory:
      "你的搜尋沒有變。想回到先前的搜尋，請按那則問題下方的「回到這個搜尋」。",
    back: "回到這個搜尋",
    refused: "找氣候資料，不要 CC BY-SA",
    unset: "未套用：「CC BY-SA」（要依授權篩選，請用結果上方的「授權」按鈕）",
    licence: "授權",
    alone: "2021 年 2 月 29 日，不要臺北市",
    waiting: [
      "未套用的條件：2021 年 2 月 29 日。",
      "目前無法排除地區，結果可能包含臺北市。",
    ],
  },
  en: {
    first: "Find Japan tide levels, CSV only",
    searched:
      "“Japan” was searched as text, not used as a filter. To filter, use the filters above the results.",
    place: "Place",
    overlooked: "Look for sand dunes instead, keep the format",
    unchanged:
      "Your search stayed the same. To change topics, select “New search”.",
    button: "New search",
    narrower: "only 2024",
    withHistory:
      "Your search stayed the same. To return to an earlier search, select “Go back to this search” below it.",
    back: "Go back to this search",
    refused: "Find noise measurements, no CC BY-SA",
    unset:
      "Not applied: “CC BY-SA” (to filter by licence, use the Licence button above the results)",
    licence: "Licence",
    alone: "2021-02-29, not in Taipei City",
    waiting: [
      "Filters not applied: 2021-02-29.",
      "This site can’t exclude places. Results may include Taipei City.",
    ],
  },
};

for (const [locale, words] of Object.entries(copy)) {
  test(`says what a message did not do to the search (${locale})`, async ({
    page,
  }) => {
    const picture = async (name: string, button?: Locator) => {
      for (const width of [1440, 390]) {
        await page.setViewportSize({ width, height: 900 });
        // The notice sends the reader to this button.
        if (button) await expect(button).toBeVisible();
        const notice = latest(page).locator(".result-notices .turn-notice");
        await notice.scrollIntoViewIfNeeded();
        await page.screenshot({
          path: `test-results/ui-preview/${name}-${locale}-${width}.png`,
          animations: "disabled",
        });
        const { scrollWidth, clientWidth } = await page.evaluate(
          () => document.documentElement,
        );
        expect(scrollWidth).toBe(clientWidth);
      }
    };
    const notices = latest(page).locator(".result-notices .turn-notice");
    await page.goto(`/?lang=${locale}`);
    await ask(page, words.first);
    await expect(notices).toHaveText([words.searched]);
    // The notice sends the reader to this row.
    await expect(
      latest(page)
        .locator(".condition-tools")
        .getByRole("button", { name: words.place }),
    ).toBeVisible();
    await picture("searched-as-text");

    await ask(page, words.overlooked);
    await expect(notices).toHaveText([words.unchanged]);
    const reset = page.getByRole("button").getByText(words.button);
    await picture("search-unchanged", reset);

    // Now there is an earlier search to go back to.
    await ask(page, words.narrower);
    await ask(page, words.overlooked);
    await expect(notices).toHaveText([words.withHistory]);
    const back = page
      .getByRole("button")
      .getByText(words.back, { exact: true });
    await picture("search-unchanged-with-history", back.first());
  });

  test(`points to the button that can exclude a licence (${locale})`, async ({
    page,
  }) => {
    await page.goto(`/?lang=${locale}`);
    await ask(page, words.refused);
    const caption = latest(page).locator(".condition-caption");
    await expect(caption).toHaveText(words.unset);
    await expect(
      latest(page)
        .locator(".condition-tools")
        .getByRole("button", { name: words.licence }),
    ).toBeVisible();
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await caption.scrollIntoViewIfNeeded();
      await page.screenshot({
        path: `test-results/ui-preview/licence-unset-${locale}-${width}.png`,
        animations: "disabled",
      });
    }
  });

  test(`names the conditions that wait for a subject (${locale})`, async ({
    page,
  }) => {
    await page.goto(`/?lang=${locale}`);
    await ask(page, words.alone);
    await expect(page.locator(".results")).toHaveCount(0);
    await expect(latest(page).locator(".turn-notice")).toHaveText(
      words.waiting,
    );
  });
}
