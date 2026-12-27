import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { searchEnded, submitWithEnter } from "./ask";

const latest = (page: Page) => page.locator(".message.assistant").last();

async function ask(page: Page, query: string) {
  const composer = page.getByRole("textbox");
  const previous = await page.locator(".message.user").count();
  await composer.fill(query);
  await submitWithEnter(page);
  await expect(page.locator(".message.user").last()).toContainText(query);
  await searchEnded(page, previous + 1);
}

const copy = {
  "zh-TW": {
    first: "找日本的潮位資料，只要 CSV",
    searched:
      "「日本」只當成搜尋文字，沒有當成篩選條件。要用來篩選，請用條件列。",
    place: "地區",
    overlooked: "改找沙丘，格式照舊",
    unchanged:
      "這次輸入沒有改變搜尋，主題和條件都和剛才一樣。想找別的主題，請按「新搜尋」再輸入。",
    button: "新搜尋",
    refused: "找氣候資料，不要 CC BY-SA",
    unset: "未套用：「CC BY-SA」（要依授權篩選，請用結果上方的「授權」按鈕）",
    licence: "授權",
    alone: "2021 年 2 月 29 日，不要臺北市",
    waiting: [
      "未套用的條件：2021 年 2 月 29 日。",
      "未套用的條件：排除臺北市。目前無法排除地區，結果可能包含這些地區。",
    ],
  },
  en: {
    first: "Find Japan tide levels, CSV only",
    searched:
      "“Japan” was only searched as text, not used as a filter. To filter by it, use the filter bar.",
    place: "Area",
    overlooked: "Look for sand dunes instead, keep the format",
    unchanged:
      "This message didn’t change the search: the topic and the filters are the same as before. To look for something else, start a new search.",
    button: "New search",
    refused: "Find noise measurements, no CC BY-SA",
    unset:
      "Not applied: “CC BY-SA” (to filter by licence, use the Licence button above the results)",
    licence: "Licence",
    alone: "2021-02-29, not in Taipei City",
    waiting: [
      "Filters not applied: 2021-02-29.",
      "Filters not applied: exclude Taipei City. Areas can’t be excluded yet. Results may include them.",
    ],
  },
};

for (const [locale, words] of Object.entries(copy)) {
  test(`says what a message did not do to the search (${locale})`, async ({
    page,
  }) => {
    const picture = async (name: string) => {
      for (const width of [1440, 390]) {
        await page.setViewportSize({ width, height: 900 });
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
    await expect(
      page.getByRole("button", { name: words.button }).first(),
    ).toBeVisible();
    await picture("search-unchanged");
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
