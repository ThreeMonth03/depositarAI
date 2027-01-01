import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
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

for (const [locale, name, language] of [
  ["zh-TW", "English", "en"],
  ["en", "中文", "zh-Hant-TW"],
] as const)
  test(`the page of a dataset can be read aloud (${locale})`, async ({
    page,
  }) => {
    await page.goto(address(1, locale));
    const link = page.getByRole("link", { name, exact: true });
    await expect(link).toHaveAttribute("lang", language);
    // Without its marks, a list is only a list to Safari if it says so.
    const lists = page.locator(".group > ul");
    await expect(lists).toHaveCount(3);
    for (const list of await lists.all())
      await expect(list).toHaveAttribute("role", "list");
  });

/** How much of the left and the right half of a mark is drawn. */
async function drawnHalves(page: Page, state: string) {
  const mark = page.locator(`.${state} > .mark`).first();
  const picture = (await mark.screenshot()).toString("base64");
  return page.evaluate(async (data) => {
    const bytes = Uint8Array.from(atob(data), (byte) => byte.charCodeAt(0));
    const image = await createImageBitmap(new Blob([bytes]));
    const { width, height } = image;
    const context = new OffscreenCanvas(width, height).getContext("2d")!;
    context.drawImage(image, 0, 0);
    const half = Math.floor(width / 2);
    return [0, width - half].map((left) => {
      const pixels = context.getImageData(left, 0, half, height).data;
      let drawn = 0;
      for (let at = 0; at < pixels.length; at += 4)
        // The first point lies outside the circle.
        if (Math.abs(pixels[at] - pixels[left ? (half - 1) * 4 : 0]) > 128)
          drawn += 1;
      return drawn / (half * height);
    });
  }, picture);
}

test("high-contrast colours keep the three marks apart", async ({ page }) => {
  await page.emulateMedia({ forcedColors: "active" });
  await page.goto(address(datasets.gaps, "en"));
  const [full, half, empty] = await Promise.all(
    ["stated", "read", "missing"].map((state) => drawnHalves(page, state)),
  );
  expect(full[0]).toBeGreaterThan(0.6);
  expect(full[1]).toBeGreaterThan(0.6);
  expect(half[0]).toBeGreaterThan(0.6);
  expect(half[1]).toBeLessThan(0.5);
  expect(empty[0]).toBeLessThan(0.5);
  expect(empty[1]).toBeLessThan(0.5);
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

test("a long name without a logo leaves one row to the links", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto(address(1, "zh-TW"));
  const brand = page.locator(".wordmark");
  await brand.evaluate((link) => {
    const name = document.createElement("span");
    name.textContent = "研究資料".repeat(10);
    link.replaceChildren(name);
  });
  await expect(brand).toBeVisible();
  const links = page.getByRole("banner").getByRole("navigation").locator("a");
  await expect(links).toHaveCount(3);
  const tops = await links.evaluateAll((all) =>
    all.map((link) => link.getBoundingClientRect().top),
  );
  expect(new Set(tops).size).toBe(1);
  await expect(links.last()).toBeInViewport({ ratio: 1 });
});
