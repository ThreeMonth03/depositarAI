import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { ask, openDetails } from "./ask";

const datasets = { complete: 1, gaps: 2, long: 3 } as const;
const address = (number: number, locale: string) =>
  `/dataset/00000000-0000-0000-0000-${String(number).padStart(12, "0")}` +
  `?lang=${locale}`;

test.describe("without JavaScript", () => {
  test.use({ javaScriptEnabled: false });

  for (const [name, number] of Object.entries(datasets))
    for (const locale of ["zh-TW", "en"] as const)
      test(`the page of a dataset (${name}, ${locale})`, async ({ page }) => {
        const failed: string[] = [];
        page.on("requestfailed", (request) => failed.push(request.url()));
        page.on("response", (response) => {
          if (response.status() >= 400) failed.push(response.url());
        });
        await page.goto(address(number, locale));
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await expect(page.locator(".items li")).toHaveCount(10);
        const strip = page.locator(".strip i").first();
        await expect(strip).not.toHaveCSS("height", "0px");
        for (const width of [320, 390, 768, 1280]) {
          await page.setViewportSize({ width, height: 900 });
          // Nothing is wider than the page, whatever a file is called.
          const extra = await page
            .locator("html")
            .evaluate((html) => html.scrollWidth - html.clientWidth);
          expect(extra, `${String(width)} pixels`).toBeLessThanOrEqual(0);
        }
        expect(failed).toEqual([]);
      });
});

for (const colorScheme of ["light", "dark"] as const)
  test(`the page of a dataset is accessible (${colorScheme})`, async ({
    page,
  }) => {
    await page.emulateMedia({ colorScheme });
    for (const number of Object.values(datasets)) {
      await page.goto(address(number, "zh-TW"));
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(violations).toEqual([]);
    }
  });

test("a result leads to the page of its dataset", async ({ page }) => {
  await page.goto("/?lang=en");
  await ask(page, "氣候");
  await openDetails(page.locator(".result-card").first());
  const link = page.getByRole("link", { name: /^Description check: / }).first();
  const [opened] = await Promise.all([
    page.context().waitForEvent("page"),
    link.click(),
  ]);
  await expect(opened).toHaveURL(address(1, "en"));
  await opened.getByRole("link", { name: "中文" }).click();
  await expect(opened).toHaveURL(address(1, "zh-TW"));
  await expect(opened.getByText("分數只反映說明的完整程度")).toBeVisible();
  await opened.getByRole("link", { name: "搜尋資料集" }).click();
  await expect(opened).toHaveURL("/?lang=zh-TW");
});
