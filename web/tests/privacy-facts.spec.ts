import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { TracePolicy } from "../src/api/endpoints";
import { periodOfDays } from "../src/privacy/facts";
import {
  promisedWords,
  wordsOfWork,
  wordsWithAgents,
  wordsWithService,
} from "./privacy-promises";

const operator = { name: "Example Operator", email: "privacy@example.test" };
const monitoring = {
  questions_days: 365,
  access_days: 180,
  metrics_days: 395,
  countries: true,
};
const records = { raw_questions: false, addresses: false, monitoring };
const policy: TracePolicy = {
  available: true,
  consent_version: "search-trace-v3",
  consent_versions: ["search-trace-v3", "search-trace-v4"],
  retention_days: 3,
  operator,
  records,
  ai_services: { answer: null, scope: null },
};
const locales = ["zh-TW", "en"] as const;
const features = {
  ai_summary: true,
  catalog_file: true,
  public_entry: true,
  sharing: true,
};
const withoutSummary = { features: { ...features, ai_summary: false } };
const withoutEntry = { features: { ...features, public_entry: false } };
const withoutSharing = {
  features: { ...features, sharing: false },
  available: false,
  unavailable_reason: "unavailable" as const,
};

// Each name is a sentence that visitors can rely on, in either language. If
// one goes or moves, this list has to say so. privacy-promises.ts has the words
// of the most important ones.
const promises = [
  "essentials operator",
  "records records-without-account",
  "records masked-before-saving",
  "records distress-left-out",
  "deletion deleted-when-over",
  "deletion deletion-on-request",
  "deletion shared-record-can-go",
  "connection address-not-kept",
  "connection cookies-only-for-access",
  "processing no-outside-service",
  "test-records ordinary-record-anyway",
  "test-records one-shared-search",
  "test-records shared-record-deleted-when-over",
  "test-records delete-while-active",
  "test-records delete-by-mail",
  "all-data deleted-early",
  "search-events only-masked-kept",
  "search-events summary-record",
  "sessions search-expires",
  "search-links link-leaves-no-record",
  "cookies check-only-in-memory",
  "quotas counters-without-address",
  "access-logs logs-without-address",
  "abuse-audit blocks-only-in-memory",
  "source-logs log-files-by-size",
  "source-logs last-log-file",
  "metrics metrics-without-persons",
  "country-counts country-totals-only",
];

const originalsKept = {
  "records masked-before-saving": "records originals-kept",
  "search-events only-masked-kept": "search-events masked-and-original-kept",
};
const addressesKept = {
  "records records-without-account": "records records-can-lead-to-address",
  "connection address-not-kept": "connection address-kept",
  "access-logs logs-without-address": "access-logs logs-without-questions",
  // The monitoring counts them from these logs, whatever its own setting is.
  "country-counts country-totals-only":
    "country-counts country-totals-beside-addresses",
};
const countriesUnknown = {
  "country-counts country-totals-only": "country-counts country-counts-unknown",
};
const servicesUnknown = {
  "processing no-outside-service":
    "processing outside-service-unknown,processing no-advertising",
  "sessions search-expires":
    "sessions search-expires,ai-services outside-service-unknown",
};
const outsideService = {
  "processing no-outside-service":
    "processing outside-service,processing outside-service-rules,processing no-advertising",
  "test-records ordinary-record-anyway":
    "test-records ordinary-record-anyway,test-records sent-outside-anyway",
  "sessions search-expires": [
    "sessions search-expires",
    "ai-services what-goes-outside",
    "ai-services outside-without-address",
    "ai-services rules-of-the-service",
  ].join(),
};
const entryMissing = {
  "test-records one-shared-search": "",
  "cookies check-only-in-memory": "cookies kept-in-the-browser",
  "quotas counters-without-address": "",
  "abuse-audit blocks-only-in-memory": "",
  "country-counts country-totals-only": "",
};
const units = { zh: "單位換算", en: "Unit converter" };
const places = { zh: "郵遞區號", en: "Postcodes" };
const answersOfAgents = {
  "records masked-before-saving":
    "records masked-before-saving,records answers-of-agents",
};
const nothingKnown = {
  instead: {
    ...originalsKept,
    ...addressesKept,
    ...countriesUnknown,
    ...servicesUnknown,
    "essentials operator": "",
    "deletion deletion-on-request": "",
    "test-records delete-by-mail": "test-records delete-without-address",
  },
  unknown: 4,
};

type Site = {
  answer: Partial<TracePolicy> | null;
  /** What stands in the place of a promise, or "" if nothing does. */
  instead?: Record<string, string>;
  unknown?: number;
};
const sites: Record<string, Site> = {
  "with the usual settings": { answer: {} },
  "that keeps the original words": {
    answer: { records: { ...records, raw_questions: true } },
    instead: originalsKept,
  },
  "that keeps addresses": {
    answer: { records: { ...records, addresses: true } },
    instead: addressesKept,
  },
  "that counts no countries": {
    answer: {
      records: { ...records, monitoring: { ...monitoring, countries: false } },
    },
    instead: { "country-counts country-totals-only": "" },
  },
  "that counts countries only from its logs": {
    answer: {
      records: {
        ...records,
        addresses: true,
        monitoring: { ...monitoring, countries: false },
      },
    },
    instead: addressesKept,
  },
  "without monitoring": {
    answer: { records: { ...records, monitoring: null } },
    instead: {
      "metrics metrics-without-persons": "",
      "country-counts country-totals-only": "",
    },
  },
  "whose monitoring wrote a wrong number": {
    answer: {
      records: { ...records, monitoring: { ...monitoring, access_days: 0 } },
    },
    ...nothingKnown,
  },
  "that doesn’t know its monitoring": {
    answer: { records: { ...records, monitoring: undefined } },
    instead: countriesUnknown,
    unknown: 2,
  },
  "without an operator": {
    answer: {
      operator: undefined,
      available: false,
      unavailable_reason: "deletion_contact_missing",
    },
    instead: {
      "essentials operator": "",
      "test-records ordinary-record-anyway":
        "test-records sharing-is-off,test-records ordinary-record-anyway",
      "test-records delete-by-mail": "test-records delete-without-address",
    },
  },
  "whose answers come from outside": {
    answer: { ai_services: { answer: "Example Models", scope: null } },
    instead: outsideService,
  },
  "whose summary comes from outside": {
    answer: {
      ai_services: { answer: null, scope: null, summary: "Example Models" },
    },
    instead: outsideService,
  },
  "whose questions are checked outside": {
    answer: { ai_services: { answer: null, scope: "Example Models" } },
    instead: outsideService,
  },
  "that has all features": { answer: { features } },
  "without a summary": {
    answer: withoutSummary,
    instead: { "search-events summary-record": "" },
  },
  "without a public entry": {
    answer: withoutEntry,
    instead: {
      ...entryMissing,
      "connection address-not-kept": "",
      "connection cookies-only-for-access": "",
    },
  },
  "that has closed its public entry": {
    answer: { ...withoutEntry, records: { ...records, addresses: true } },
    instead: { ...addressesKept, ...entryMissing },
  },
  "where nobody can share a search": {
    answer: withoutSharing,
    instead: {
      "deletion shared-record-can-go": "",
      "test-records ordinary-record-anyway": "",
      "test-records one-shared-search": "",
      "test-records shared-record-deleted-when-over": "",
      "test-records delete-while-active": "",
      "test-records delete-by-mail": "",
    },
  },
  "that can’t offer to share a search now": {
    answer: { ...withoutSharing, features },
    instead: {
      "test-records ordinary-record-anyway":
        "test-records sharing-is-off,test-records ordinary-record-anyway",
    },
  },
  "whose agents use only services of its own": {
    answer: { agents: [{ title: units, providers: [] }] },
    instead: answersOfAgents,
  },
  "whose agents use a service outside": {
    answer: { agents: [{ title: units, providers: ["Example Maps"] }] },
    instead: { ...outsideService, ...answersOfAgents },
  },
  "that knows only the services of its agents": {
    answer: {
      ai_services: undefined,
      agents: [{ title: units, providers: ["Example Maps"] }],
    },
    instead: {
      ...outsideService,
      ...answersOfAgents,
      "processing no-outside-service": `processing outside-service-unknown,${outsideService["processing no-outside-service"]}`,
      "sessions search-expires": outsideService[
        "sessions search-expires"
      ].replace(
        "search-expires",
        "search-expires,ai-services outside-service-unknown",
      ),
    },
    unknown: 2,
  },
  "that doesn’t know who answers": {
    answer: { ai_services: undefined },
    instead: servicesUnknown,
    unknown: 2,
  },
  "that doesn’t answer": {
    answer: null,
    ...nothingKnown,
  },
};

async function openPage(
  page: Page,
  answer: Partial<TracePolicy> | null,
  locale: string,
) {
  await page.route("**/trace-policy.json", (route) =>
    answer
      ? route.fulfill({ json: { ...policy, ...answer } })
      : route.fulfill({ status: 503, json: {} }),
  );
  // In print, each part of the page is visible.
  await page.emulateMedia({ media: "print" });
  await page.goto(`/privacy?lang=${locale}`);
  await expect(page.locator("h2#all-data")).toBeVisible();
}

/** Read the rows of the only table in a section. */
const cells = (page: Page, section: string) =>
  page
    .locator(`section[aria-labelledby="${section}"] tbody tr`)
    .evaluateAll((rows) =>
      rows.map((row) => [...row.children].map((cell) => cell.textContent)),
    );

for (const [site, { answer, instead = {}, unknown = 0 }] of Object.entries(
  sites,
))
  for (const locale of locales)
    test(`the promises are right for a site ${site} in ${locale}`, async ({
      page,
    }) => {
      await openPage(page, answer, locale);
      const shown = await page
        .locator("[data-promise]:visible")
        .evaluateAll((elements) =>
          elements.map((element) => {
            const section = element.closest("section");
            const place = section?.getAttribute("aria-labelledby");
            return `${place} ${element.getAttribute("data-promise")}`;
          }),
        );
      const expected = promises
        .flatMap((promise) => (instead[promise] ?? promise).split(","))
        .filter(Boolean);
      expect(shown).toEqual(expected);
      await expect(page.locator('[data-value="unknown"]')).toHaveCount(unknown);
      const mails = expected.includes("test-records delete-by-mail") ? 3 : 2;
      await expect(page.locator('a[href^="mailto:"]')).toHaveCount(
        expected.includes("essentials operator") ? mails : 0,
      );
      const lost = await page
        .locator('main a[href^="#"]')
        .evaluateAll((links) =>
          links
            .map((link) => link.getAttribute("href") ?? "")
            .filter((address) => !document.querySelector(address)),
        );
      expect(lost).toEqual([]);
    });

for (const locale of locales) {
  test(`the most important promises keep their words in ${locale}`, async ({
    page,
  }) => {
    await openPage(page, {}, locale);
    for (const [name, words] of Object.entries(promisedWords[locale]))
      await expect
        .soft(page.locator(`[data-promise="${name}"]`))
        .toHaveText(words);
  });

  test(`a service outside is named with what it gets in ${locale}`, async ({
    page,
  }) => {
    for (const site of wordsWithService[locale]) {
      const { answer = null, scope = null, words, rows, total } = site;
      const summary = "summary" in site ? { summary: site.summary } : {};
      const asked = { answer, scope, ...summary };
      await openPage(page, { ai_services: asked }, locale);
      for (const [name, text] of Object.entries(words))
        await expect
          .soft(page.locator(`[data-promise="${name}"]`))
          .toHaveText(text);
      const expected = rows.map(([work, provider]) => {
        const [purpose, sent] =
          wordsOfWork[locale][work as keyof (typeof wordsOfWork)["en"]];
        return [purpose, provider, sent];
      });
      expect.soft(await cells(page, "ai-services")).toEqual(expected);
      expect.soft(await cells(page, "all-data")).toContainEqual(total);
    }
  });

  test(`the page says who gets data from which agent in ${locale}`, async ({
    page,
  }) => {
    for (const site of wordsWithAgents[locale]) {
      const { answer, providers, words, rows } = site;
      const models = answer === undefined ? answer : { answer, scope: null };
      const agents = [units, places].map((title, index) => ({
        title,
        providers: providers[index],
      }));
      await openPage(page, { ai_services: models, agents }, locale);
      for (const [name, text] of Object.entries(words))
        await expect
          .soft(page.locator(`[data-promise="${name}"]`))
          .toHaveText(text);
      expect.soft(await cells(page, "ai-services")).toEqual(rows);
    }
  });

  test(`a site without monitoring claims nothing about it in ${locale}`, async ({
    page,
  }) => {
    await openPage(page, { records: { ...records, monitoring: null } }, locale);
    await expect(page.locator('[data-value^="days."]')).toHaveCount(0);
    await expect(page.locator("main")).not.toContainText(
      /Loki|Prometheus|monitoring|dashboard|statistics|get a notice|監控|統計|集中保存|通知維護者/i,
    );
  });

  test(`a site without a summary doesn’t speak of one in ${locale}`, async ({
    page,
  }) => {
    // The consent stays as people read it: its words have a version.
    const others = page.locator(
      'section:not([aria-labelledby="test-records"])',
    );
    for (const [answer, summary] of [
      [null, null],
      ["Example Models", "Example Models"],
      ["Example Models", "Other Models"],
      [null, "Other Models"],
    ]) {
      const services = { answer, scope: null, summary };
      await openPage(
        page,
        { ...withoutSummary, ai_services: services },
        locale,
      );
      const texts = (await others.allInnerTexts()).join();
      expect(texts).not.toMatch(/AI summary|AI 摘要|Other Models/);
      const { question } = wordsOfWork[locale];
      expect(await cells(page, "ai-services")).toEqual(
        answer ? [[question[0], answer, question[1]]] : [],
      );
    }
  });

  test(`a site without shared searches doesn’t speak of them in ${locale}`, async ({
    page,
  }) => {
    await openPage(page, withoutSharing, locale);
    const texts = [
      await page.locator("main").innerText(),
      ...(await page.locator("details").allTextContents()),
    ].join();
    expect(texts).toContain(locale === "en" ? "Redis" : "搜尋的編號。");
    expect(texts).not.toMatch(
      /Help improve search|shared? (a )?record|share (a|one) search|agree|opt in|協助改進|提供(搜尋)?紀錄|自願|同意/i,
    );
  });

  test(`without a public entry, the page speaks of no check in ${locale}`, async ({
    page,
  }) => {
    const unwatched = { records: { ...records, monitoring: null } };
    await openPage(page, { ...withoutEntry, ...unwatched }, locale);
    const others = page.locator(
      'section:not([aria-labelledby="test-records"])',
    );
    expect((await others.allInnerTexts()).join()).not.toMatch(
      /human|check|visitor code|network code|block|驗證|封鎖|訪客代碼|網路代碼|提問次數/i,
    );
  });

  test(`agents bring no words about what the site lacks in ${locale}`, async ({
    page,
  }) => {
    const nothing = Object.fromEntries(
      Object.keys(features).map((name) => [name, false]),
    ) as typeof features;
    const here = { answer: null, scope: null };
    const outside = { answer: "Example Models", scope: null };
    for (const [ai_services, providers] of [
      [here, []],
      [here, ["Example Maps"]],
      [outside, ["Example Models", "Example Maps"]],
      [undefined, ["Example Maps"]],
    ] as const) {
      const agents = [{ title: units, providers: [...providers] }];
      const lacks = {
        features: nothing,
        records: { ...records, monitoring: null },
      };
      await openPage(page, { ...lacks, ai_services, agents }, locale);
      const text = (await page.locator("main").textContent()) ?? "";
      expect(text).toContain(units[locale === "en" ? "en" : "zh"]);
      expect(text).not.toMatch(
        /summary|share|agree|opt in|human|check|block|AI 摘要|提供紀錄|自願|同意|驗證|封鎖/i,
      );
    }
  });

  test(`only the public entry fills the central connection logs in ${locale}`, async ({
    page,
  }) => {
    const period = page.locator('[data-value="days.access"]');
    await openPage(page, withoutEntry, locale);
    await expect(period).toHaveCount(0);
    const { row, words } = {
      en: { row: "Connection logs", words: "see Log files of the services" },
      "zh-TW": { row: "連線紀錄", words: "見服務的紀錄檔" },
    }[locale];
    const logs = (await cells(page, "all-data")).find(([name]) => name === row);
    expect(logs?.[1]).toBe(words);
    // Those with addresses stay for their time after the entry was closed.
    const before = { records: { ...records, addresses: true } };
    await openPage(page, { ...withoutEntry, ...before }, locale);
    await expect(period).toHaveCount(3);
  });

  test(`the periods are those of the site in ${locale}`, async ({ page }) => {
    const days = { questions_days: 200, access_days: 60, metrics_days: 730 };
    await openPage(
      page,
      { records: { ...records, monitoring: { ...monitoring, ...days } } },
      locale,
    );
    const texts = async (name: string) => [
      ...new Set(
        await page.locator(`[data-value="${name}"]`).allTextContents(),
      ),
    ];
    const expected =
      locale === "en"
        ? {
            "days.questions": ["200 days"],
            "days.access": ["2 months", "2 months (60 days)"],
            "days.metrics": ["2 years", "2 years (730 days)"],
            sharedRecordDays: ["3 days"],
          }
        : {
            "days.questions": ["200 天"],
            "days.access": ["2 個月", "2 個月，即 60 天"],
            "days.metrics": ["2 年", "2 年，即 730 天"],
            sharedRecordDays: ["3 天"],
          };
    for (const [name, values] of Object.entries(expected))
      expect(await texts(name), name).toEqual(values);
  });

  test(`a late answer still fills in the page in ${locale}`, async ({
    page,
  }) => {
    let answer = () => {};
    const answered = new Promise<void>((resolve) => (answer = resolve));
    await page.route("**/trace-policy.json", async (route) => {
      await answered;
      await route.fulfill({ json: policy });
    });
    await page.goto(`/privacy?lang=${locale}`);
    await expect(page.locator('[data-value="unknown"]').first()).toBeVisible();
    answer();
    await expect(page.locator('[data-value="unknown"]')).toHaveCount(0);
    await expect(page.locator('[data-promise="operator"]')).toBeVisible();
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
