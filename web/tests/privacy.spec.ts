import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { privacyPolicy, retention } from "../src/privacy/policy";
import type { Retention } from "../src/privacy/policy";

test("the privacy chapter in Help links to the privacy page", async ({
  page,
}) => {
  await page.goto("/help#privacy");
  await page.getByRole("link", { name: "隱私與資料", exact: true }).click();
  await expect(page).toHaveURL("/privacy");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "隱私與資料",
  );
  await page.getByRole("link", { name: "English" }).click();
  await expect(page).toHaveURL("/privacy?lang=en");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "Privacy and data",
  );
  await page.getByRole("link", { name: "Back to help" }).click();
  await expect(page).toHaveURL("/help#privacy");
});

const sizes = {
  desktop: { width: 1280, height: 900 },
  mobile: { width: 390, height: 844 },
};
const languages = {
  "zh-TW": {
    path: "/privacy",
    title: "隱私與資料",
    draft: "草稿：待單位確認",
    noExpiry: "不按時間到期",
    rotation: (files: number, size: number) =>
      `每個容器最多 ${files} 個檔案，每個 ${size} MB`,
  },
  en: {
    path: "/privacy?lang=en",
    title: "Privacy and data",
    draft: "Draft pending policy confirmation",
    noExpiry: "No time-based expiry",
    rotation: (files: number, size: number) =>
      `Up to ${files} files per container, ${size} MB each`,
  },
};

for (const [device, viewport] of Object.entries(sizes)) {
  for (const [locale, copy] of Object.entries(languages)) {
    test(`privacy renders the configured retention defaults on ${device} in ${locale}`, async ({
      page,
      baseURL,
    }) => {
      await page.setViewportSize(viewport);
      const offOrigin: string[] = [];
      const apiRequests: string[] = [];
      const origin = new URL(baseURL!).origin;
      await page.route("**/*", (route) => {
        const url = new URL(route.request().url());
        if (url.origin !== origin) {
          offOrigin.push(url.origin);
          return route.abort();
        }
        if (url.pathname.startsWith("/api/")) apiRequests.push(url.pathname);
        return route.continue();
      });
      const response = await page.goto(copy.path);
      expect(response?.status()).toBe(200);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        copy.title,
      );
      const banner = page.getByText(copy.draft, { exact: true });
      if (privacyPolicy.showDraftBanner) await expect(banner).toBeVisible();
      else await expect(banner).toHaveCount(0);

      const displayed = await page
        .locator("[data-retention]")
        .evaluateAll((elements) =>
          elements.map((element) => [
            element.getAttribute("data-retention"),
            element.textContent,
          ]),
        );
      expect(new Set(displayed.map(([key]) => key))).toEqual(
        new Set(Object.keys(retention)),
      );
      const expected: Record<string, string> = {};
      for (const [key, value] of Object.entries<Retention>(retention)) {
        if ("files" in value)
          expected[key] = copy.rotation(value.files, value.fileSizeMB);
        else if (value.amount === 0) expected[key] = copy.noExpiry;
        else {
          expected[key] = new Intl.NumberFormat(locale, {
            style: "unit",
            unit: value.unit,
            unitDisplay: "long",
          }).format(value.amount);
        }
      }
      for (const [key, renderedValue] of displayed) {
        expect(renderedValue, key!).toBe(expected[key!]);
      }

      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(viewport.width);
      const audit = await new AxeBuilder({ page }).analyze();
      expect(audit.violations.map(({ id }) => id)).toEqual([]);
      await page.screenshot({
        path: `test-results/ui-preview/privacy-${device}-${locale}.png`,
        fullPage: true,
      });
      expect(offOrigin).toEqual([]);
      expect(apiRequests).toEqual([]);
    });
  }
}
