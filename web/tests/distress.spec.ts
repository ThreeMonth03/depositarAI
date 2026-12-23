import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

const languages = {
  "zh-TW": {
    opening: "你不必一個人撐著",
    elsewhere: "請撥打當地的緊急電話",
  },
  en: {
    opening: "You don’t have to face this alone.",
    elsewhere: "please call your local emergency number",
  },
} as const;
const NUMBERS = ["1925", "1995", "1980", "119"];

async function ask(page: Page, query: string) {
  const composer = page.getByRole("textbox");
  await composer.fill(query);
  await composer.press("Enter");
  await expect(composer).toBeEnabled({ timeout: 15_000 });
}

for (const [language, copy] of Object.entries(languages)) {
  for (const width of [390, 1440]) {
    test(`shows where to get help in ${language} at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await page.goto(`/?lang=${language}`);
      await ask(page, "求助測試");

      const reply = page.locator(".message.assistant").last();
      await expect(reply).toContainText(copy.opening);
      await expect(reply).toContainText(copy.elsewhere);
      const links = reply.locator('a[href^="tel:"]');
      await expect(links).toHaveText(NUMBERS);
      for (const [index, number] of NUMBERS.entries())
        await expect(links.nth(index)).toHaveAttribute("href", `tel:${number}`);
      await expect(page.locator(".results")).toHaveCount(0);
      await expect(page.locator(".answer-feedback")).toHaveCount(0);

      // A screen reader hears the whole text and not only "a new reply".
      const spoken = page.locator('[aria-live="polite"].turn-announcement');
      for (const text of [copy.opening, ...NUMBERS, copy.elsewhere])
        await expect(spoken).toContainText(text);

      await expect(links.last()).toBeInViewport();
      await expect(page.getByRole("textbox")).toBeInViewport();
      expect(
        await page.evaluate(
          () =>
            document.documentElement.scrollWidth <=
            document.documentElement.clientWidth,
        ),
      ).toBe(true);
      await page.screenshot({
        path: `test-results/ui-preview/distress-${language}-${width}.png`,
        animations: "disabled",
      });
    });
  }
}

test("a wrong reply leads to the search with one click", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  await ask(page, "求助測試");
  await page.getByRole("button", { name: "我是要找資料集" }).click();
  await expect(page.locator(".results")).toHaveCount(1, { timeout: 15_000 });
});

test("a search works before and after the reply", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  await ask(page, "颱風路徑");
  await ask(page, "求助測試");
  const reply = page.locator(".message.assistant").last();
  await expect(reply.locator('a[href^="tel:"]')).toHaveText(NUMBERS);
  await expect(reply.locator(".turn-notice")).toHaveCount(0);
  await ask(page, "颱風路徑");
  await expect(page.locator(".message.assistant").last()).toContainText(
    "颱風路徑",
  );
});
