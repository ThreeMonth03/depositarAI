import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { retention } from "../src/privacy/policy";
import type { Retention } from "../src/privacy/policy";
import { anonymousAccess } from "./access-fixture";
import { expectEnglish, switchToChinese } from "./english-fixture";

test("Search, Help and Privacy share the selected language", async ({
  page,
}) => {
  await page.goto("/help#privacy");
  await page.getByRole("link", { name: "隱私與資料", exact: true }).click();
  await expect(page).toHaveURL("/privacy");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "隱私與資料",
  );
  await page
    .getByRole("button", { name: "English", exact: true })
    .press("Enter");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "Privacy and data",
  );
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await page.getByRole("link", { name: "Back to help" }).click();
  await expect(page).toHaveURL("/help#privacy");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Help");
  await expect(
    page.getByRole("link", { name: "Privacy and data", exact: true }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Back to search" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
});

test("the direct privacy language link honors later explicit choices", async ({
  page,
}) => {
  await page.goto("/privacy?lang=en");
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await page
    .getByRole("button", { name: switchToChinese, exact: true })
    .press("Enter");
  await expect(page).toHaveURL("/privacy?lang=zh-TW");
  await page.reload();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "隱私與資料",
  );
});

const sizes = {
  desktop: { width: 1280, height: 900 },
  mobile: { width: 390, height: 844 },
};
const languages = {
  "zh-TW": {
    path: "/privacy",
    title: "隱私與資料",
    finite: "保存政策禁止永久保存資料",
    activation: "啟用集中收集後",
    planned: "待啟用",
    observability: {
      qaLoki: "1 年（365 天）",
      accessLoki: "6 個月（180 天）",
      prometheus: "13 個月（395 天）",
    },
    rotation: (files: number, size: number) =>
      `每個容器最多 ${files} 個檔案，每個 ${size} MB`,
  },
  en: {
    path: "/privacy?lang=en",
    title: "Privacy and data",
    finite: "Our retention policy prohibits permanent storage.",
    activation: "Once centralized collection is enabled",
    planned: "Pending activation",
    observability: {
      qaLoki: "1 year (365 days)",
      accessLoki: "6 months (180 days)",
      prometheus: "13 months (395 days)",
    },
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
        if (url.pathname === "/trace-policy.json")
          return route.fulfill({
            json: {
              available: true,
              notice_version: "search-trace-v3",
              retention_days: 3,
              deletion_contact: "trace-requests@example.test",
            },
          });
        return route.continue();
      });
      const response = await page.goto(copy.path);
      expect(response?.status()).toBe(200);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        copy.title,
      );
      await expect(page.locator(".privacy-intro")).toContainText(copy.finite);
      for (const id of ["central-logs", "metrics"]) {
        const section = page.locator(`section[aria-labelledby="${id}"]`);
        await expect(section).toContainText(copy.planned);
        await expect(section).toContainText(copy.activation);
      }

      await expect(page.locator('[data-retention="optInTrace"]')).toBeVisible();
      const displayed = await page
        .locator("[data-retention]")
        .evaluateAll((elements) =>
          elements.map((element) => [
            element.getAttribute("data-retention"),
            element.textContent,
          ]),
        );
      expect(new Set(displayed.map(([key]) => key))).toEqual(
        new Set([...Object.keys(retention), "optInTrace"]),
      );
      const expected: Record<string, string> = {};
      for (const [key, value] of Object.entries<Retention>({
        ...retention,
        optInTrace: { amount: 3, unit: "day" },
      })) {
        if ("files" in value)
          expected[key] = copy.rotation(value.files, value.fileSizeMB);
        else if ("days" in value)
          expected[key] =
            copy.observability[key as keyof typeof copy.observability];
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
      if (locale === "en") await expectEnglish(page, "Privacy and data");
      await page.screenshot({
        path: `test-results/ui-preview/privacy-${device}-${locale}.png`,
        fullPage: true,
      });
      expect(offOrigin).toEqual([]);
      expect(apiRequests).toEqual([]);
    });
  }
}

for (const locale of ["en", "zh-TW"] as const) {
  const en = locale === "en";
  const disclosure = {
    normalization: en
      ? "normalizes Unicode and whitespace"
      : "正規化 Unicode 與空白",
    redaction: en ? "without redaction" : "不會遮蔽內容",
    examples: en
      ? "addresses or credentials you type"
      : "你輸入的任何地址或認證資料",
    warning: en
      ? "Do not enter passwords or other secrets"
      : "請勿輸入密碼或其他秘密",
    overview: en ? "citations and validation metadata" : "引用資料與驗證資訊",
  };

  test(`both ${locale} disclosures describe normalized, unredacted questions and overview metadata`, async ({
    page,
  }) => {
    const policy = {
      available: true,
      notice_version: "search-trace-v3",
      retention_days: 3,
      deletion_contact: "trace-requests@example.test",
    };
    await page.route("**/api/access", (route) =>
      route.fulfill({ json: { ...anonymousAccess, trace_policy: policy } }),
    );
    await page.route("**/trace-policy.json", (route) =>
      route.fulfill({ json: policy }),
    );
    await page.goto(`/?lang=${locale}`);
    await page.locator(".trace-choice > summary").click();
    for (const text of Object.values(disclosure))
      await expect(page.locator(".trace-choice")).toContainText(text);
    await page.goto(`/privacy?lang=${locale}`);
    const privacy = page.locator('section[aria-labelledby="test-records"]');
    for (const text of Object.values(disclosure))
      await expect(privacy).toContainText(text);
    await expect(
      privacy.getByRole("link", { name: policy.deletion_contact }),
    ).toHaveAttribute("href", `mailto:${policy.deletion_contact}`);
  });

  test(`privacy reports when public deletion contact is missing in ${locale}`, async ({
    page,
  }) => {
    await page.route("**/trace-policy.json", (route) =>
      route.fulfill({
        json: {
          available: false,
          notice_version: "search-trace-v3",
          retention_days: 3,
          unavailable_reason: "deletion_contact_missing",
        },
      }),
    );
    await page.goto(`/privacy?lang=${locale}`);
    const records = page.locator('section[aria-labelledby="test-records"]');
    await expect(records).toContainText(
      en ? "no deletion contact is configured" : "尚未設定刪除聯絡方式",
    );
    await expect(records.locator('a[href^="mailto:"]')).toHaveCount(0);
  });
}
