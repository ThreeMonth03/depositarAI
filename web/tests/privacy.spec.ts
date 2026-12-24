import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import type { TracePolicy } from "../src/api/endpoints";
import { inUnit } from "../src/duration";
import { periodOfDays, retentionPeriods } from "../src/privacy/policy";
import { anonymousAccess } from "./access-fixture";
import { expectEnglish, switchToChinese } from "./english-fixture";

test("Search, Help and Privacy share the selected language", async ({
  page,
}) => {
  await page.goto("/help");
  await page
    .getByRole("contentinfo")
    .getByRole("link", { name: "資料與隱私", exact: true })
    .click();
  await expect(page).toHaveURL("/privacy");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "資料與隱私",
  );
  await page
    .getByRole("button", { name: "English", exact: true })
    .press("Enter");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "Data and privacy",
  );
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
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
    "資料與隱私",
  );
});

const operator = { name: "Example Operator", email: "privacy@example.test" };
const records = {
  raw_questions: false,
  addresses: false,
  monitoring: {
    questions_days: 365,
    access_days: 180,
    metrics_days: 395,
    countries: true,
  },
};
const policy: TracePolicy = {
  available: true,
  notice_version: "search-trace-v3",
  retention_days: 3,
  operator,
  records,
};

const sizes = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
};
const languages = {
  "zh-TW": {
    path: "/privacy",
    help: "使用說明",
    back: "返回搜尋",
    language: "English",
    title: "資料與隱私",
    intro: "測試站",
    country: "測試站會統計請求來自哪些國家或地區",
    defenseTotals: "依防禦層和類別分列的請求和事件總數",
    metricsPrivacy: "這些統計不含提問文字、IP 位址和訪客識別碼",
    noRawIp: "連線日誌不含原始 IP 位址",
    sourceExpiry: "沒有固定的天數上限",
    stoppedContainerLog:
      "容器停止後，最後一個日誌檔不在每日清理範圍內，會留到容器被替換，或所在的 Pod（一起執行的一組容器）被移除為止。",
    observability: {
      qaLoki: "1 年（365 天）",
      accessLoki: "6 個月（180 天）",
      prometheus: "13 個月（395 天）",
    },
  },
  en: {
    path: "/privacy?lang=en",
    help: "Help",
    back: "Back to search",
    language: switchToChinese,
    title: "Data and privacy",
    intro: "test site",
    country:
      "The test site counts which countries or regions requests come from",
    defenseTotals: "Request and event totals by defense layer and category",
    metricsPrivacy: "don’t include question text, IP addresses or visitor IDs",
    noRawIp: "these logs leave out raw IP addresses",
    sourceExpiry: "have no fixed age limit",
    stoppedContainerLog:
      "When a container stops, its last log file is not covered by the daily cleanup. It stays until the container is replaced or its Pod (a group of containers that run together) is removed.",
    observability: {
      qaLoki: "1 year (365 days)",
      accessLoki: "6 months (180 days)",
      prometheus: "13 months (395 days)",
    },
  },
};

for (const [locale, copy] of Object.entries(languages)) {
  test(`privacy describes stopped container log retention in ${locale}`, async ({
    page,
  }) => {
    await page.goto(`${copy.path}#source-logs`);
    await expect(
      page
        .locator('section[aria-labelledby="source-logs"]')
        .getByRole("listitem")
        .filter({ hasText: copy.stoppedContainerLog }),
    ).toHaveCount(1);
  });
}

for (const [device, viewport] of Object.entries(sizes)) {
  for (const [locale, copy] of Object.entries(languages)) {
    test(`header and privacy screenshots on ${device} in ${locale}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({
        colorScheme: "light",
        reducedMotion: "reduce",
      });
      const capture = async (view: string) => {
        await page.evaluate(() => document.fonts.ready);
        await page.screenshot({
          path: `test-results/ui-preview/header-privacy-${device}-${locale}-${view}.png`,
          animations: "disabled",
        });
      };
      await page.goto(`/?lang=${locale}`);
      const trigger = page.locator(".trace-choice > summary");
      await expect(trigger).toBeVisible();
      await capture("search-closed");
      await trigger.press("Enter");
      await expect(page.locator(".header-panel")).toBeVisible();
      await capture("search-open");
      await page.goto(`/help?lang=${locale}`);
      const title = page.getByRole("heading", { level: 1 });
      await expect(title).toBeFocused();
      await capture("help-top");
      await page.goto(`/help?lang=${locale}#limits`);
      await expect(page.locator("h2#limits")).toBeVisible();
      await capture("help-limits");
      await page.goto(`/privacy?lang=${locale}`);
      await expect(title).toBeVisible();
      await capture("privacy-top");
      await page.evaluate(() =>
        window.scrollTo(0, document.documentElement.scrollHeight),
      );
      await capture("footer");
    });

    test(`shared header, footer and privacy name match on ${device} in ${locale}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      const header = page.getByRole("banner");
      const language = header.getByRole("button", {
        name: copy.language,
        exact: true,
      });
      let searchPosition: { x: number; y: number } | undefined;
      for (const path of ["/", "/help", "/privacy"]) {
        await page.goto(`${path}?lang=${locale}`);
        await page.evaluate(() => document.fonts.ready);
        const footer = page.getByRole("contentinfo");
        await expect(footer.getByRole("link")).toHaveCount(3);
        await expect(
          footer.getByRole("link", { name: copy.help, exact: true }),
        ).toHaveAttribute("href", `/help?lang=${locale}`);
        await expect(
          footer.getByRole("link", { name: copy.title, exact: true }),
        ).toHaveAttribute("href", `/privacy?lang=${locale}`);
        const external = footer.getByRole("link").last();
        await expect(external).toHaveAttribute(
          "href",
          "https://data.depositar.io",
        );
        await expect(external).toHaveAttribute("target", "_blank");
        await expect(external).toHaveAttribute("rel", "noopener noreferrer");
        await expect(header.getByRole("link").first()).toHaveAttribute(
          "href",
          `/?lang=${locale}`,
        );
        await expect(
          page.getByRole("button", { name: copy.language, exact: true }),
        ).toHaveCount(1);
        const actions = header.locator(".header-actions > :not(.sr-only)");
        await expect(actions.last()).toHaveAccessibleName(copy.language);
        if (path !== "/") {
          await expect(
            header.getByRole("link", { name: copy.back }),
          ).toHaveAttribute("href", `/?lang=${locale}`);
        } else {
          await expect(header.locator(".trace-choice summary")).toBeVisible();
        }
        const pills = header.locator(
          ".header-actions > :is(a, button), .header-actions > details > summary",
        );
        await expect(pills).toHaveCount(path === "/" ? 3 : 2);
        const border = await language.evaluate((pill) => {
          const style = getComputedStyle(pill);
          return [
            style.borderColor,
            style.paddingInline,
            style.backgroundColor,
          ];
        });
        expect(border[0]).not.toBe("rgba(0, 0, 0, 0)");
        await language.hover();
        const hoverColor = await language.evaluate(
          (pill) => getComputedStyle(pill).backgroundColor,
        );
        expect(hoverColor).not.toBe(border[2]);
        await header.getByRole("link").first().press("Tab");
        const position = (await language.boundingBox())!;
        searchPosition ??= position;
        expect(Math.abs(position.x - searchPosition.x)).toBeLessThanOrEqual(2);
        expect(Math.abs(position.y - searchPosition.y)).toBeLessThanOrEqual(2);
        for (const pill of await pills.all()) {
          const box = (await pill.boundingBox())!;
          expect(
            Math.abs(box.y + box.height / 2 - position.y - position.height / 2),
          ).toBeLessThanOrEqual(1);
          expect(box.height).toBe(44);
          await expect(pill).toHaveCSS("border-width", "1px");
          await expect(pill).toHaveCSS("border-style", "solid");
          await expect(pill).toHaveCSS("border-color", border[0]);
          await expect(pill).toHaveCSS("border-radius", "999px");
          await expect(pill).toHaveCSS("padding-inline", border[1]);
          await expect(pill).toBeFocused();
          await expect(pill).toHaveCSS("outline-style", "solid");
          await expect(pill).toHaveCSS("outline-width", "2px");
          await pill.hover();
          await expect(pill).toHaveCSS("background-color", hoverColor);
          await page.keyboard.press("Tab");
        }

        if (path === "/privacy") {
          await expect(page.getByRole("heading", { level: 1 })).toHaveText(
            copy.title,
          );
          await expect(page).toHaveTitle(`${copy.title} | depositar AI`);
        }
      }
    });

    test(`the test-record link names and opens its destination on ${device} in ${locale}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.goto(`/?lang=${locale}`);
      await page.locator(".trace-choice > summary").click();
      const details = page.locator(".header-panel").getByRole("link", {
        name: locale === "en" ? "See Data and privacy" : "詳見資料與隱私",
        exact: true,
      });
      await details.click();
      await expect(page).toHaveURL(`/privacy?lang=${locale}#test-records`);
      await expect(page.locator("h2#test-records")).toBeFocused();
      await expect(
        page.locator('.page-tabs [aria-current="location"]'),
      ).toHaveText(locale === "en" ? "Help improve search" : "協助改進搜尋");
      expect(await page.evaluate(() => window.scrollY)).toBe(0);
    });

    test(`privacy describes test-site collection and retention on ${device} in ${locale}`, async ({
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
            json: policy,
          });
        return route.continue();
      });
      const response = await page.goto(copy.path);
      expect(response?.status()).toBe(200);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        copy.title,
      );
      await expect(page.locator(".page-intro")).toContainText(copy.intro);
      const country = page.locator('section[aria-labelledby="country-counts"]');
      const metrics = page.locator('section[aria-labelledby="metrics"]');
      await expect(country).toContainText(copy.country);
      await expect(metrics).toContainText(copy.defenseTotals);
      await expect(metrics).toContainText(copy.metricsPrivacy);
      for (const section of [country, metrics]) {
        await expect(
          section.locator('[data-retention="prometheus"]'),
        ).toHaveText(copy.observability.prometheus);
      }
      await expect(
        page.locator('section[aria-labelledby="access-logs"]'),
      ).toContainText(copy.noRawIp);
      await expect(
        page.locator('section[aria-labelledby="source-logs"]'),
      ).toContainText(copy.sourceExpiry);

      await expect(page.locator('[data-retention="optInTrace"]')).toHaveCount(
        1,
      );
      const retention = retentionPeriods(records);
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
      for (const [key, value] of Object.entries({
        ...retention,
        optInTrace: { amount: 3, unit: "day" },
      })) {
        const { amount, unit } = value!;
        expected[key] =
          copy.observability[key as keyof typeof copy.observability] ??
          inUnit(locale, amount, unit);
      }
      for (const [key, renderedValue] of displayed) {
        expect(renderedValue, key!).toBe(expected[key!]);
      }

      const tabs = page.locator(".page-tabs a");
      await expect(tabs).toHaveCount(5);
      for (const tab of await tabs.all()) {
        await tab.click();
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBe(viewport.width);
        const audit = await new AxeBuilder({ page }).analyze();
        expect(audit.violations.map(({ id }) => id)).toEqual([]);
        if (locale === "en") await expectEnglish(page, "Data and privacy");
        const group = new URL(page.url()).hash.slice(1);
        await page.screenshot({
          path: `test-results/ui-preview/privacy-${group}-${device}-${locale}.png`,
          fullPage: true,
        });
      }
      expect(offOrigin).toEqual([]);
      expect(apiRequests).toEqual([]);
    });
  }
}

for (const locale of ["en", "zh-TW"] as const) {
  const en = locale === "en";
  test(`the sheet has a heading and its close button returns focus to the trigger in ${locale}`, async ({
    page,
  }) => {
    await page.setViewportSize({ ...sizes.mobile, width: 640 });
    await page.goto(`/?lang=${locale}`);
    const trigger = page.locator(".trace-choice > summary");
    const panel = page.locator(".header-panel");
    const name = en ? "Help improve search" : "協助改進搜尋";
    const heading = panel.getByRole("heading", { name, exact: true });
    const close = panel.getByRole("button", {
      name: en ? "Close" : "關閉",
      exact: true,
    });
    await trigger.press("Enter");
    await expect(heading).toBeVisible();
    await expect(panel).toHaveAccessibleName(name);
    await expect(close).toBeVisible();
    const size = (await close.boundingBox())!;
    expect(size.width).toBeGreaterThanOrEqual(44);
    expect(size.height).toBeGreaterThanOrEqual(44);
    await close.click();
    await expect(panel).toBeHidden();
    await expect(trigger).toBeFocused();

    await page.setViewportSize({ ...sizes.mobile, width: 641 });
    await trigger.press("Enter");
    await expect(panel).toBeVisible();
    await expect(heading).toHaveCount(0);
    await expect(close).toHaveCount(0);
  });

  const disclosure = {
    normalization: en
      ? "standardizes character forms"
      : "統一全形半形等字元寫法",
    redaction: en ? "Nothing is redacted" : "任何內容都不會遮掉",
    examples: en
      ? "addresses or credentials you type"
      : "你輸入的地址或認證資料",
    warning: en
      ? "Don’t enter passwords or other secrets"
      : "請勿輸入密碼或其他機密資料",
    overview: en ? "citations and validation metadata" : "引用資料與驗證資訊",
    citations: en ? "which citations were kept" : "保留了哪些引用",
    stages: en
      ? "the datasets and scores considered at each step"
      : "每個步驟曾考慮的資料集和分數",
    filters: en ? "the filters before and after the search" : "搜尋前後的條件",
    warnings: en ? "replies and their status, and warnings" : "以及警告訊息",
  };

  for (const version of [
    "search-trace-v1",
    "search-trace-v2",
    "search-trace-v3",
  ] as const) {
    test(`full ${version} disclosure is reachable from the mobile notice in ${locale}`, async ({
      page,
    }) => {
      await page.setViewportSize(sizes.mobile);
      const shared = { ...policy, notice_version: version, retention_days: 7 };
      await page.route("**/api/access", (route) =>
        route.fulfill({ json: { ...anonymousAccess, trace_policy: shared } }),
      );
      await page.route("**/trace-policy.json", (route) =>
        route.fulfill({ json: shared }),
      );
      await page.goto(`/?lang=${locale}`);
      await page.locator(".trace-choice > summary").click();
      const panel = page.locator(".header-panel");
      await expect(panel.locator("p")).toHaveCount(3);
      await expect(panel).toContainText(disclosure.warning);
      await expect(panel).toContainText(en ? "7 days" : "7 天");
      await expect(panel).toBeInViewport({ ratio: 1 });
      await expect(panel.getByRole("checkbox")).toBeInViewport({ ratio: 1 });
      expect(await panel.evaluate((element) => element.scrollTop)).toBe(0);
      const details = panel.getByRole("link", {
        name: en ? "See Data and privacy" : "詳見資料與隱私",
        exact: true,
      });
      await expect(panel.getByRole("link")).toHaveCount(1);
      await expect(details).toBeInViewport({ ratio: 1 });
      await details.click();
      await expect(page).toHaveURL(`/privacy?lang=${locale}#test-records`);
      const privacy = page.locator('section[aria-labelledby="test-records"]');
      const heading = privacy.getByRole("heading", { level: 2 });
      await expect(heading).toBeFocused();
      await expect(heading).toBeInViewport();
      for (const text of Object.values(disclosure))
        await expect(privacy).toContainText(text);
      await expect(
        privacy.getByText(
          en
            ? /search text actually used to rank/
            : /重新排序：實際用來排序的搜尋文字/,
        ),
      ).toHaveCount(version === "search-trace-v3" ? 1 : 0);
      await expect(privacy).toContainText(operator.name);
      await expect(
        privacy.getByRole("link", { name: operator.email }),
      ).toHaveAttribute("href", `mailto:${operator.email}`);
    });
  }

  test(`privacy reports when public deletion contact is missing in ${locale}`, async ({
    page,
  }) => {
    await page.route("**/trace-policy.json", (route) =>
      route.fulfill({
        json: {
          ...policy,
          operator: undefined,
          available: false,
          unavailable_reason: "deletion_contact_missing",
        },
      }),
    );
    await page.goto(`/privacy?lang=${locale}#test-records`);
    const section = page.locator('section[aria-labelledby="test-records"]');
    await expect(section).toBeVisible();
    await expect(section).toContainText(
      en ? "no deletion contact is configured" : "尚未設定刪除聯絡方式",
    );
    await expect(section.locator('a[href^="mailto:"]')).toHaveCount(0);
    await expect(section).toContainText(
      en
        ? "Keep your record ID. If the search has expired or you’ve reloaded the page, give the record ID to the maintainers"
        : "請記下你的紀錄編號。搜尋到期或重新整理頁面後，可以把紀錄編號交給維護者",
    );
  });
}

test("a number of days is named in the longest unit that fits", () => {
  const names = [30, 180, 200, 365, 395, 400, 730].map((days) => {
    const { amount, unit } = periodOfDays(days);
    return `${amount} ${unit}`;
  });
  expect(names).toEqual([
    "1 month",
    "6 month",
    "200 day",
    "1 year",
    "13 month",
    "400 day",
    "2 year",
  ]);
});

const periods = {
  "the days of its own monitoring": {
    monitoring: { ...records.monitoring, questions_days: 200 },
    "zh-TW": "200 天",
    en: "200 days",
  },
  "that it doesn’t know the days": {
    monitoring: undefined,
    "zh-TW": "目前無法顯示保存期限，請稍後重新整理頁面，或來信詢問。",
    en: "We can’t show this period at the moment. Please reload the page later, or write to us.",
  },
  "no period without monitoring": { monitoring: null, "zh-TW": null, en: null },
};
for (const [what, { monitoring, ...texts }] of Object.entries(periods))
  for (const [language, text] of Object.entries(texts))
    test(`the privacy page shows ${what} in ${language}`, async ({ page }) => {
      await page.route("**/trace-policy.json", (route) =>
        route.fulfill({
          json: { ...policy, records: { ...records, monitoring } },
        }),
      );
      await page.goto(`/privacy?lang=${language}`);
      await expect(page.locator('[data-retention="optInTrace"]')).toHaveCount(
        1,
      );
      const period = page.locator('[data-retention="qaLoki"]');
      if (text) await expect(period).toHaveText(text);
      else await expect(period).toHaveCount(0);
    });
